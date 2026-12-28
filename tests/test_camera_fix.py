"""v4.13 摄像头稳定性修复回归测试（仅用 Pillow + 标准库，兼容 CI 无 cv2/numpy 环境）。

覆盖：
- Camera 全方法 RLock 互斥：并发 grab / release / _ensure 绝不同时进入同一个 VideoCapture 实例
  （防范 Windows DirectShow 0xC0000374 堆损坏硬崩溃）；
- 默认锁定 camera_index，打不开不擅自跳到虚拟摄像头编号（防「请切换至实体摄像头」占位图）；
- 显式自动寻找模式（camera_index=-1 / camera_auto_scan）跳过持续完全静止的虚拟占位设备；
- 换编号强制释放重开、手动 force 绕过 5 秒冷却、偶发读帧失败容忍窗口；
- DSHOW 请求 MJPG 与预览分辨率、set_source 失败自动回滚屏幕并回推 camera_state、
  编号持久化到 config.json（不污染内部字段）、Hub 路由透传 camera_index/reopen/camera_query、
  诊断报告包含摄像头运行状态。
"""
import asyncio
import io
import json
import sys
import threading
import time
import types

import pytest
from PIL import Image, ImageDraw


def _pil_mean_l(img_l):
    vals = list(img_l.getdata())
    return (sum(vals) / float(len(vals))) if vals else 0.0


class _FakeFrame:
    """模拟 ndarray 帧：提供 .shape / .mean() / .flatten().tolist() 接口。"""

    def __init__(self, im):
        self.im = im
        self.shape = (im.height, im.width, 3) if im.mode != "L" else (im.height, im.width)

    def mean(self):
        gray = self.im.convert("L") if self.im.mode != "L" else self.im
        return _pil_mean_l(gray)

    def flatten(self):
        img = self.im
        if img.mode == "RGB":
            img = img.convert("L")
        vals = list(img.getdata())
        return types.SimpleNamespace(tolist=lambda: vals)


class _Scalar:
    def __init__(self, v):
        self.v = float(v)

    def mean(self):
        return self.v


class _EncodedBuf:
    def __init__(self, b):
        self._b = b

    def tobytes(self):
        return self._b


class _FakeCV2:
    """只含 Camera 用到的 cv2 接口，图像处理全部用真实 Pillow 执行。"""

    CAP_DSHOW = 700
    CAP_MSMF = 1400
    CAP_ANY = 0
    CAP_PROP_FOURCC = 6
    CAP_PROP_FRAME_WIDTH = 3
    CAP_PROP_FRAME_HEIGHT = 4
    CAP_PROP_BUFFERSIZE = 38
    COLOR_BGR2GRAY = 6
    IMWRITE_JPEG_QUALITY = 1

    def __init__(self, specs):
        self.specs = specs
        self.instances = []
        self.open_log = []
        self.race_violations = []

    def VideoWriter_fourcc(self, *chars):
        return ord(chars[0]) + 100

    def VideoCapture(self, idx, backend=None):
        self.open_log.append((int(idx), backend))
        spec = self.specs.get(int(idx), {"can_open": False})
        cap = _FakeCap(self, int(idx), spec)
        self.instances.append(cap)
        return cap

    def resize(self, frame, size):
        return _FakeFrame(frame.im.resize(size, Image.BILINEAR))

    def cvtColor(self, frame, code):
        return _FakeFrame(frame.im.convert("L"))

    def absdiff(self, a, b):
        da = list(a.im.convert("L").getdata())
        db = list(b.im.convert("L").getdata())
        n = min(len(da), len(db))
        avg = (sum(abs(da[i] - db[i]) for i in range(n)) / float(n)) if n else 0.0
        return _Scalar(avg)

    def imencode(self, ext, frame, params):
        bio = io.BytesIO()
        frame.im.convert("RGB").save(bio, format="JPEG", quality=80)
        return True, _EncodedBuf(bio.getvalue())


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
        self._in_method = None  # 同实例非重入指示器：被另一线程并发进入则记 race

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
            time.sleep(self.spec.get("read_delay", 0.006))
            if self.released or self.spec.get("permanent_fail_read"):
                return False, None
            self.read_count += 1
            if self.spec.get("fail_first_reads", 0) >= self.read_count:
                return False, None
            for lo, hi in self.spec.get("fail_ranges", []):
                if lo <= self.read_count <= hi:
                    return False, None
            if self.spec.get("placeholder"):
                im = Image.new("RGB", (640, 360), (52, 52, 52))
                d = ImageDraw.Draw(im)
                d.rectangle((80, 165, 560, 195), fill=(235, 235, 235))
                return True, _FakeFrame(im)
            base = 120 + (self.read_count % 3)
            im = Image.new("RGB", (640, 360), (base, base, base))
            d = ImageDraw.Draw(im)
            x = (self.read_count * 13) % 420
            if self.spec.get("color") == "blue":
                d.rectangle((x, 100, x + 150, 250), fill=(10, 10, 230))
            else:
                d.rectangle((x, 100, x + 150, 250), fill=(230, 20, 10))
            return True, _FakeFrame(im)
        finally:
            self._exit()

    def release(self):
        self._enter("release")
        try:
            time.sleep(0.004)
            self.released = True
            self.opened = False
            self.release_count += 1
        finally:
            self._exit()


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
    fake = _FakeCV2({0: {"can_open": True, "read_delay": 0.008}})
    cam = _make_cam(mon, fake)
    assert cam._ensure(force=True) is True

    errors = []

    def worker(kind):
        try:
            for _ in range(30):
                if kind == 0:
                    jpg = cam.grab()
                    if jpg is not None:
                        assert jpg[:2] == b"\xff\xd8"
                elif kind == 1:
                    cam.release()
                    time.sleep(0.002)
                else:
                    cam._ensure(force=True)
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(i % 3,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)
    assert errors == []
    assert fake.race_violations == [], f"检测到并发进入同一 VideoCapture 实例: {fake.race_violations[:5]}"
    cam.release()
    assert cam.cap is None and cam.state == "idle"


def test_locked_index_never_falls_back_to_virtual_camera(env):
    mon, _, _, _ = env
    fake = _FakeCV2({
        0: {"can_open": False},
        1: {"can_open": True, "placeholder": True, "read_delay": 0.002},
    })
    cam = _make_cam(mon, fake)
    cam.last_fail = time.time()
    ok = cam._ensure(force=True)
    assert ok is False
    tried_indices = {i for i, _ in fake.open_log}
    assert tried_indices == {0}, f"严格锁定模式下不该尝试其它编号，实际尝试了: {tried_indices}"
    assert cam.cap is None and cam.state == "unavailable"
    assert "0" in cam.fail_reason

    n_before = len(fake.open_log)
    assert cam._ensure(force=False) is False
    assert len(fake.open_log) == n_before


def test_manual_force_bypasses_5s_cooldown_and_recovers(env):
    mon, _, _, _ = env
    fake = _FakeCV2({0: {"can_open": True, "read_delay": 0.002}})
    cam = _make_cam(mon, fake)
    cam.last_fail = time.time()
    assert cam._ensure(force=False) is False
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
    assert cam.index_in_use == 1
    assert cam.backend_label in ("DSHOW", "默认")


def test_switch_camera_index_reopens_different_device(env):
    mon, monkeypatch, _, _ = env
    fake = _FakeCV2({0: {"can_open": True}, 1: {"can_open": True}})
    cam = _make_cam(mon, fake)
    assert cam._ensure(force=True) is True
    first_cap = cam.cap
    assert cam.index_in_use == 0

    monkeypatch.setitem(mon.CFG, "camera_index", 1)
    assert cam._ensure(force=True) is True
    assert cam.cap is not first_cap
    assert first_cap.released is True
    assert cam.index_in_use == 1


def test_transient_read_failure_tolerated_not_released(env):
    mon, _, _, _ = env
    fake = _FakeCV2({0: {"can_open": True, "read_delay": 0.001, "fail_ranges": [(2, 5)]}})
    cam = _make_cam(mon, fake)
    assert cam._ensure(force=True) is True
    assert cam.grab() is None
    assert cam.cap is not None and cam._read_errs == 1
    jpg = cam.grab()
    assert jpg is not None and jpg[:2] == b"\xff\xd8"
    assert cam._read_errs == 0

    fake2 = _FakeCV2({0: {"can_open": True, "read_delay": 0.001}})
    cam2 = _make_cam(mon, fake2)
    assert cam2._ensure(force=True) is True
    fake2.specs[0]["permanent_fail_read"] = True
    for _ in range(4):
        assert cam2.grab() is None
    assert cam2.cap is None and cam2.state == "unavailable"


def test_mjpg_and_resolution_requested_on_dshow(env):
    mon, _, _, _ = env
    fake = _FakeCV2({0: {"can_open": True, "read_delay": 0.002}})
    cam = _make_cam(mon, fake)
    assert cam._ensure(force=True) is True
    cap = cam.cap
    assert cap.props_set.get(fake.CAP_PROP_FOURCC) is not None
    assert cap.props_set.get(fake.CAP_PROP_FRAME_WIDTH) == 1280
    assert cap.props_set.get(fake.CAP_PROP_FRAME_HEIGHT) == 720


def test_dispatch_set_source_rollback_switch_persist_and_query(env):
    mon, _, _, cfg_path = env
    fake = _FakeCV2({
        0: {"can_open": False},
        2: {"can_open": True, "read_delay": 0.002},
    })
    cam = _make_cam(mon, fake)
    state = {"source": "screen"}
    link = _FakeLink()

    async def run():
        await mon.dispatch(link, state, None, cam, {"type": "set_source", "source": "camera"})
        assert state["source"] == "screen"
        cs = link.last_type("camera_state")
        assert cs is not None and cs["state"] == "unavailable" and cs["source"] == "screen"
        assert link.last_type("toast") is not None
        assert all(m.get("source") == "screen" for m in link.types("camera_state") if m.get("state") != "opening")

        await mon.dispatch(link, state, None, cam, {
            "type": "set_source", "source": "camera", "camera_index": 2, "reopen": True})
        assert state["source"] == "camera"
        assert cam.index_in_use == 2 and cam.state == "on"
        cs = link.last_type("camera_state")
        assert cs["state"] == "on" and cs["source"] == "camera" and cs["used_index"] == 2
        assert mon.CFG["camera_index"] == 2
        saved = json.loads(cfg_path.read_text(encoding="utf-8"))
        assert saved.get("camera_index") == 2
        assert "_camera_index_used" not in saved

        link.sent.clear()
        await mon.dispatch(link, state, None, cam, {"type": "camera_query"})
        assert link.last_type("camera_state")["used_index"] == 2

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
    got = 0
    for _ in range(30):
        if cam.grab():
            got += 1
    assert got == 30
    assert cam.placeholder_suspect is True
    assert cam.status_info("camera")["placeholder_suspect"] is True


def test_camera_probe_lists_all_available_indices(env, monkeypatch):
    mon, _, _, _ = env
    fake = _FakeCV2({
        0: {"can_open": True, "placeholder": True, "read_delay": 0.001},
        1: {"can_open": False},
        2: {"can_open": True, "read_delay": 0.001},
    })
    mod = types.ModuleType("cv2")
    mod.__version__ = "5.1.0"
    mod.VideoCapture = fake.VideoCapture
    mod.CAP_DSHOW = fake.CAP_DSHOW
    mod.CAP_MSMF = fake.CAP_MSMF
    mod.CAP_ANY = fake.CAP_ANY
    monkeypatch.setitem(sys.modules, "cv2", mod)
    rep = mon.camera_probe(exclude_active_index=2)
    assert rep["count"] == 2
    assert sorted(rep["ok_indices"]) == [0, 2]
    assert any(r.get("index") == 2 and r.get("active") for r in rep["results"])
    assert "0" in rep["hint"] and "2" in rep["hint"]


def test_hub_forwarding_wiring_for_camera_messages(mon):
    import inspect
    src = inspect.getsource(mon)
    i_cp = src.index('"camera_probe"')
    i_begin = src.rindex("elif name is not None and t in (", 0, i_cp)
    i_end = src.index("for v in viewer_targets(name):", i_cp)
    assert '"camera_state"' in src[i_begin:i_end]

    vs = src[src.index("async def viewer_session"):]
    ss_branch = vs[vs.index('elif t == "set_source":'):vs.index('elif t == "stream_mode":')]
    assert '"camera_index" in data' in ss_branch
    assert '"reopen"' in ss_branch
    assert 'elif t == "camera_query":' in vs


def test_sys_tools_diag_includes_camera_info(env):
    mon, _, _, _ = env
    import sys_tools
    cfg = dict(mon.CFG, camera_index=3, camera_auto_scan=False)
    diag = sys_tools.collect_diagnostics(cfg, ".", check_server_health=False)
    diag["camera_runtime"] = {
        "source": "camera", "state": "on", "used_index": 3, "backend": "DSHOW",
        "last_frame_ago_sec": 0.2, "placeholder_suspect": False, "message": "无",
    }
    text = sys_tools.format_diag_text(diag, [])
    assert "摄像头配置编号：3" in text
    assert "## 摄像头运行状态" in text
    assert "实际打开编号：3" in text and "DSHOW" in text
