"""v4.13 摄像头稳定性修复回归测试（不依赖真实物理摄像头，假 cv2.VideoCapture 注入）。

覆盖：
- Camera 全方法 RLock 互斥：并发 grab / release / _ensure 绝不同时进入同一个 VideoCapture 实例
  （防范 Windows DirectShow 0xC0000374 堆损坏硬崩溃）；
- 默认锁定 camera_index，打不开不擅自跳到虚拟摄像头编号（防「请切换至实体摄像头」占位图）；
- 显式自动寻找模式（camera_index=-1 / camera_auto_scan）跳过持续完全静止的虚拟占位设备；
- 换编号强制释放重开、手动 force 绕过 5 秒冷却、偶发读帧失败容忍窗口；
- DSHOW 请求 MJPG 与预览分辨率、set_source 失败自动回滚屏幕并回推 camera_state、
  编号持久化到 config.json（不污染内部字段）、Hub 路由透传 camera_index/reopen/camera_query。
"""
import asyncio
import json
import threading
import time
import types

import cv2
import numpy as np
import pytest


class _FakeCap:
    def __init__(self, factory, index, spec):
        self.factory = factory
        self.index = index
        self.spec = spec
        self.opened = bool(spec.get("can_open", True))
        self.released = False
        self.release_count = 0
        self.read_count = 0
        self.props_set = {}
        self._in_method = None  # 非重入并发指示器：若被同实例另一线程踩入则记 race

    def _enter(self, name):
        if self._in_method is not None:
            self.factory.race_violations.append(
                f"index={self.index}: {name} while {self._in_method} in progress")
        self._in_method = name

    def _exit(self):
        self._in_method = None

    def isOpened(self):
        return self.opened and not self.released

    def set(self, prop, value):
        self.props_set[prop] = value
        return True

    def read(self):
        self._enter("read")
        try:
            time.sleep(self.spec.get("read_delay", 0.008))
            if self.released or self.spec.get("permanent_fail_read"):
                return False, None
            self.read_count += 1
            if self.spec.get("fail_first_reads", 0) >= self.read_count:
                return False, None
            # 模拟偶发连续几帧失败（fail_windows: 第几次到第几次 read 返回 False）
            for lo, hi in self.spec.get("fail_ranges", []):
                if lo <= self.read_count <= hi:
                    return False, None
            if self.spec.get("placeholder"):
                # 虚拟摄像头固定提示图：像素级完全不变
                fr = np.full((720, 1280, 3), 52, dtype=np.uint8)
                cv2.putText(fr, "SWITCH TO PHYSICAL CAMERA", (120, 360),
                            cv2.FONT_HERSHEY_SIMPLEX, 1.2, (235, 235, 235), 2)
                return True, fr
            # 真实传感器：随帧号变化的图案 + 少量噪点，保证相邻帧非字节级静止
            fr = np.full((720, 1280, 3), 120, dtype=np.uint8)
            x = (self.read_count * 11) % 900
            fr[200:420, x:x + 220] = (40, 150, 220)
            noise = np.random.randint(0, 4, size=(720, 1280, 1), dtype=np.uint8)
            fr = np.clip(fr.astype(np.int16) + noise, 0, 255).astype(np.uint8)
            return True, fr
        finally:
            self._exit()

    def release(self):
        self._enter("release")
        try:
            time.sleep(0.005)
            self.released = True
            self.opened = False
            self.release_count += 1
        finally:
            self._exit()


class _FakeCV2:
    """复用真实 cv2 的图像处理/编码函数，只替换 VideoCapture 工厂。"""

    def __init__(self, specs):
        self.specs = specs
        self.instances = []
        self.open_log = []
        self.race_violations = []

    def __getattr__(self, name):
        return getattr(cv2, name)

    def VideoCapture(self, idx, backend=None):
        self.open_log.append((int(idx), backend))
        spec = self.specs.get(int(idx), {"can_open": False})
        cap = _FakeCap(self, int(idx), spec)
        self.instances.append(cap)
        return cap


class _FakeLink:
    def __init__(self):
        self.sent = []

    async def agent_send_json(self, obj):
        self.sent.append(obj)

    async def agent_send_frame(self, header, data, important=False):
        pass

    def types(self, t):
        return [m for m in self.sent if isinstance(m, dict) and m.get("type") == t]

    def last_type(self, t):
        items = self.types(t)
        return items[-1] if items else None


@pytest.fixture
def env(mon, monkeypatch, tmp_path):
    cfg_copy = dict(mon.CFG)
    cfg_copy.update({
        "camera_index": 0,
        "camera_auto_scan": False,
        "camera_mjpg": True,
        "camera_width": 1280,
        "camera_height": 720,
    })
    monkeypatch.setattr(mon, "CFG", cfg_copy)
    cfg_path = tmp_path / "config.json"
    monkeypatch.setattr(mon, "CONFIG_PATH", str(cfg_path))
    return mon, monkeypatch, tmp_path, cfg_path


def _make_cam(mon, fake_cv2):
    cam = mon.Camera()
    cam.cv2 = fake_cv2
    return cam


def test_concurrent_grab_release_ensure_serialized(env):
    mon, _, _, _ = env
    fake = _FakeCV2({0: {"can_open": True, "read_delay": 0.012}})
    cam = _make_cam(mon, fake)
    assert cam._ensure(force=True) is True

    stop = threading.Event()
    errors = []

    def worker(kind):
        try:
            for _ in range(35):
                if kind == 0:
                    jpg = cam.grab()
                    if jpg is not None:
                        assert jpg[:2] == b"\xff\xd8"  # JPEG SOI
                elif kind == 1:
                    cam.release()
                    time.sleep(0.003)
                else:
                    cam._ensure(force=True)
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(i % 3,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)
    stop.set()
    assert errors == []
    assert fake.race_violations == [], f"检测到并发进入同一 VideoCapture 实例: {fake.race_violations[:5]}"
    cam.release()
    assert cam.cap is None and cam.state == "idle"


def test_locked_index_never_falls_back_to_virtual_camera(env):
    mon, _, _, _ = env
    # 0 号实体摄像头暂时打不开，1 号虚拟摄像头能出「请切换至实体摄像头」占位图
    fake = _FakeCV2({
        0: {"can_open": False},
        1: {"can_open": True, "placeholder": True, "read_delay": 0.002},
    })
    cam = _make_cam(mon, fake)
    # 模拟刚失败过（还在 5 秒冷却窗口内），手动 force 必须立刻重试
    cam.last_fail = time.time()
    ok = cam._ensure(force=True)
    assert ok is False
    tried_indices = {i for i, _ in fake.open_log}
    assert tried_indices == {0}, f"严格锁定模式下不该尝试其它编号，实际尝试了: {tried_indices}"
    assert cam.cap is None and cam.state == "unavailable"
    assert "#0" in cam.fail_reason or "0" in cam.fail_reason

    # 未 force 且在冷却期内：直接返回 False，不反复打开设备
    n_before = len(fake.open_log)
    assert cam._ensure(force=False) is False
    assert len(fake.open_log) == n_before


def test_manual_force_bypasses_5s_cooldown_and_recovers(env):
    mon, _, _, _ = env
    fake = _FakeCV2({0: {"can_open": True, "read_delay": 0.002}})
    cam = _make_cam(mon, fake)
    # 模拟上次失败时间戳为刚刚
    cam.last_fail = time.time()
    assert cam._ensure(force=False) is False
    # 手动点击立即重试：绕过冷却成功打开
    assert cam._ensure(force=True) is True
    assert cam.index_in_use == 0 and cam.state == "on"


def test_auto_scan_skips_static_placeholder_device(env):
    mon, monkeypatch, _, _ = env
    monkeypatch.setitem(mon.CFG, "camera_index", -1)
    fake = _FakeCV2({
        0: {"can_open": True, "placeholder": True, "read_delay": 0.002},
        1: {"can_open": True, "placeholder": False, "read_delay": 0.002},
    })
    cam = _make_cam(mon, fake)
    assert cam._ensure(force=True) is True
    # 0 号持续输出静态提示图被自动跳过，选中 1 号真实传感器画面
    assert cam.index_in_use == 1
    assert cam.backend_label == ("DSHOW" if mon.sys.platform == "win32" else "默认")


def test_switch_camera_index_reopens_different_device(env):
    mon, monkeypatch, _, _ = env
    fake = _FakeCV2({0: {"can_open": True}, 1: {"can_open": True}})
    cam = _make_cam(mon, fake)
    assert cam._ensure(force=True) is True
    first_cap = cam.cap
    assert cam.index_in_use == 0

    monkeypatch.setitem(mon.CFG, "camera_index", 1)
    # 即便 self.cap 仍然 isOpened，只要目标编号变了也必须释放旧设备重开
    assert cam._ensure(force=True) is True
    assert cam.cap is not first_cap
    assert first_cap.released is True
    assert cam.index_in_use == 1
    assert 1 in [i for i, _ in fake.open_log]


def test_transient_read_failure_tolerated_not_released(env):
    mon, _, _, _ = env
    # 预热用第 1 次 read；随后第 2~5 次失败（不足 2 轮 grab 的容忍阈值），第 6 次恢复
    fake = _FakeCV2({0: {"can_open": True, "read_delay": 0.001, "fail_ranges": [(2, 5)]}})
    cam = _make_cam(mon, fake)
    assert cam._ensure(force=True) is True
    assert cam.grab() is None  # grab 内部最多读 3 次：第 2、3 次 read 仍失败
    assert cam.cap is not None and cam._read_errs == 1  # 第 1 轮失败不释放
    jpg = cam.grab()  # 新一轮从第 6 次 read 开始，恢复正常
    assert jpg is not None and jpg[:2] == b"\xff\xd8"
    assert cam._read_errs == 0

    # 连续 4 轮全部失败才释放句柄
    fake2 = _FakeCV2({0: {"can_open": True, "read_delay": 0.001}})
    cam2 = _make_cam(mon, fake2)
    assert cam2._ensure(force=True) is True
    fake2.specs[0]["permanent_fail_read"] = True  # 打开后设备被独占/掉线
    for _ in range(4):
        assert cam2.grab() is None
    assert cam2.cap is None and cam2.state == "unavailable"


def test_mjpg_and_resolution_requested_on_dshow(env):
    mon, _, _, _ = env
    fake = _FakeCV2({0: {"can_open": True, "read_delay": 0.002}})
    cam = _make_cam(mon, fake)
    assert cam._ensure(force=True) is True
    cap = cam.cap
    assert cv2.CAP_PROP_FOURCC in cap.props_set
    assert cap.props_set.get(cv2.CAP_PROP_FRAME_WIDTH) == 1280
    assert cap.props_set.get(cv2.CAP_PROP_FRAME_HEIGHT) == 720


def test_dispatch_set_source_rollback_switch_persist_and_query(env):
    mon, _, _, cfg_path = env
    fake = _FakeCV2({
        0: {"can_open": False},                        # 配置默认 0 号打不开
        2: {"can_open": True, "read_delay": 0.002},     # 2 号是实体摄像头
    })
    cam = _make_cam(mon, fake)
    state = {"source": "screen"}
    link = _FakeLink()

    async def run():
        # 1) 默认 0 号打不开：回滚 screen，回推 camera_state(unavailable, source=screen) 和原因 toast
        await mon.dispatch(link, state, None, cam, {"type": "set_source", "source": "camera"})
        assert state["source"] == "screen"
        cs = link.last_type("camera_state")
        assert cs is not None and cs["state"] == "unavailable" and cs["source"] == "screen"
        assert link.last_type("toast") is not None
        # 中间态允许 opening 提示，但最终落定必须是 source=screen（不能停留在打不开的 camera 源）
        assert all(m.get("source") == "screen" for m in link.types("camera_state") if m.get("state") != "opening")

        # 2) 下拉框选择 2 号 + 手动重连：成功切到 2 号并持久化到 config.json
        await mon.dispatch(link, state, None, cam, {
            "type": "set_source", "source": "camera", "camera_index": 2, "reopen": True})
        assert state["source"] == "camera"
        assert cam.index_in_use == 2 and cam.state == "on"
        cs = link.last_type("camera_state")
        assert cs["state"] == "on" and cs["source"] == "camera" and cs["used_index"] == 2
        assert mon.CFG["camera_index"] == 2
        saved = json.loads(cfg_path.read_text(encoding="utf-8"))
        assert saved.get("camera_index") == 2
        assert "_camera_index_used" not in saved  # 不把内存临时键写进配置文件

        # 3) camera_query 返回当前运行状态
        link.sent.clear()
        await mon.dispatch(link, state, None, cam, {"type": "camera_query"})
        assert link.last_type("camera_state")["used_index"] == 2

        # 4) 切回屏幕：释放摄像头，推送 idle 状态，source=screen
        link.sent.clear()
        await mon.dispatch(link, state, None, cam, {"type": "set_source", "source": "screen"})
        assert state["source"] == "screen" and cam.cap is None
        cs = link.last_type("camera_state")
        assert cs["state"] == "idle" and cs["source"] == "screen"

    asyncio.run(run())


def test_placeholder_suspect_marked_without_interrupting_stream(env):
    mon, _, _, _ = env
    fake = _FakeCV2({0: {"can_open": True, "placeholder": True, "read_delay": 0.001}})
    cam = _make_cam(mon, fake)
    assert cam._ensure(force=True) is True
    # 连续 30 帧完全静止：标记 placeholder_suspect=True，但帧依然正常编码返回（绝不私自断流）
    got = 0
    for _ in range(30):
        jpg = cam.grab()
        if jpg:
            got += 1
    assert got == 30
    assert cam.placeholder_suspect is True
    assert cam.status_info("camera")["placeholder_suspect"] is True


def test_camera_probe_lists_all_available_indices(env):
    mon, _, _, _ = env
    fake = _FakeCV2({
        0: {"can_open": True, "placeholder": True, "read_delay": 0.001},
        1: {"can_open": False},
        2: {"can_open": True, "read_delay": 0.001},
    })
    import cv2 as _cv2
    orig_vc = _cv2.VideoCapture
    _cv2.VideoCapture = fake.VideoCapture
    try:
        rep = mon.camera_probe(exclude_active_index=2)
    finally:
        _cv2.VideoCapture = orig_vc
    # 0 号可出图，2 号是当前正在使用的摄像头（标记 active 不重复抢占），1 号不可用
    assert rep["count"] == 2
    assert sorted(rep["ok_indices"]) == [0, 2]
    assert any(r.get("index") == 2 and r.get("active") for r in rep["results"])
    assert "0" in rep["hint"] and "2" in rep["hint"]


def test_hub_forwarding_wiring_for_camera_messages(mon):
    import inspect
    src = inspect.getsource(mon)
    # 1) agent -> viewer 白名单包含 camera_state
    i_cp = src.index('"camera_probe"')
    i_begin = src.rindex("elif name is not None and t in (", 0, i_cp)
    i_end = src.index("for v in viewer_targets(name):", i_cp)
    hub_block = src[i_begin:i_end]
    assert '"camera_state"' in hub_block
    # 2) viewer -> agent 的 set_source 分支透传 camera_index / reopen，且支持 camera_query
    vs = src[src.index("async def viewer_session"):]
    ss_branch = vs[vs.index('elif t == "set_source":'):vs.index('elif t == "stream_mode":')]
    assert '"camera_index" in data' in ss_branch
    assert '"reopen"' in ss_branch
    assert 'elif t == "camera_query":' in vs


def test_sys_tools_diag_includes_camera_info(env):
    mon, _, _, _ = env
    import sys_tools
    cfg = dict(mon.CFG, camera_index=3, camera_auto_scan=False)
    # check_server_health=False 避免真连本机端口，纯函数快测
    diag = sys_tools.collect_diagnostics(cfg, ".", check_server_health=False)
    diag["camera_runtime"] = {
        "source": "camera", "state": "on", "used_index": 3, "backend": "DSHOW",
        "last_frame_ago_sec": 0.2, "placeholder_suspect": False, "message": "无",
    }
    text = sys_tools.format_diag_text(diag, [])
    assert "摄像头配置编号：3" in text
    assert "## 摄像头运行状态" in text
    assert "实际打开编号：3" in text and "DSHOW" in text
