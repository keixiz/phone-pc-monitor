"""虚拟屏管理器单测：插槽状态机、断线宽限回收、拓扑断开安全规则、消息协议。

策略：所有「要不要断开物理屏 / 什么时候回收 / 失败后怎么回滚」都是纯 Python 状态机，
用一个内存假后端（FakeBackend）跑真实逻辑；Win32 CCD 调用不在这里假装测真机。
"""
import asyncio
import time

import pytest


class FakeTimer:
    """手动触发的定时器，测试里不靠 sleep 等待。"""
    instances = []

    def __init__(self, delay, fn, args=()):
        self.delay = delay
        self.fn = fn
        self.args = args
        self.cancelled = False
        self.started = False
        FakeTimer.instances.append(self)

    def start(self):
        self.started = True

    def cancel(self):
        self.cancelled = True

    def fire(self):
        if not self.cancelled:
            self.fn(*self.args)


@pytest.fixture
def timer_env(monkeypatch):
    FakeTimer.instances = []
    yield FakeTimer


class FakeBackend:
    """模拟已装好驱动的 Windows：1 块物理屏 + 2 台虚拟屏输出。"""

    def __init__(self, supported=True):
        self.supported = supported
        self.outputs = [
            {"name": r"\\.\DISPLAY1", "is_virtual": False, "active": True,
             "width": 2560, "height": 1440, "refresh": 60, "x": 0, "y": 0},
            {"name": r"\\.\DISPLAY2", "is_virtual": True, "active": False,
             "width": 0, "height": 0, "refresh": 0, "x": 2560, "y": 0},
            {"name": r"\\.\DISPLAY3", "is_virtual": True, "active": False,
             "width": 0, "height": 0, "refresh": 0, "x": 0, "y": 0},
        ]
        self.mode_fail = False
        self.disconnect_fail = False
        self.modes_applied = []
        self.disconnected_calls = []
        self.restored_snapshots = []
        self.snap_counter = 0

    def available(self):
        return (True, "") if self.supported else (False, "未安装虚拟显示驱动")

    def list_outputs(self):
        return [dict(o) for o in self.outputs]

    def apply_mode(self, name, w, h, refresh, pos=None):
        if self.mode_fail:
            return False, "驱动不支持该刷新率"
        for o in self.outputs:
            if o["name"] == name:
                o.update(active=True, width=w, height=h, refresh=refresh)
        self.modes_applied.append((name, w, h, refresh))
        return True, ""

    def capture_topology(self):
        self.snap_counter += 1
        return {"snap_id": self.snap_counter, "outputs": self.list_outputs()}

    def restore_topology(self, snap):
        self.restored_snapshots.append(snap)
        for o in self.outputs:
            if o["name"] == r"\\.\DISPLAY1":
                o["active"] = True
        return True, ""

    def disconnect_outputs(self, names, keep_name):
        if self.disconnect_fail:
            return False, "驱动拒绝拓扑变更"
        self.disconnected_calls.append((list(names), keep_name))
        for o in self.outputs:
            if o["name"] in names:
                o["active"] = False
        return True, ""

    def find_mss_index(self, name):
        mapping = {r"\\.\DISPLAY2": 2, r"\\.\DISPLAY3": 3}
        return mapping.get(name)


@pytest.fixture
def env(mon, timer_env):
    be = FakeBackend()
    events = {"blackout": [], "switch": []}
    mgr = mon._vd.VDisplayManager(
        backend=be, grace_seconds=30, auto_reclaim=True,
        auto_disconnect_physical=False,
        on_blackout=lambda on: events["blackout"].append(on),
        on_monitor_switch=lambda idx: events["switch"].append(idx),
        timer_factory=timer_env,
    )
    return mgr, be, events


# ---------------- 参数与识别 ----------------

@pytest.mark.parametrize("w,h,r,ok", [
    (1920, 1080, 60, True),
    (1280, 800, 120, True),
    (640, 480, 30, True),
    (7680, 4320, 240, True),
    (639, 480, 60, False),
    (7681, 4320, 60, False),
    (1919, 1080, 60, False),     # 奇数宽
    (1920, 1081, 60, False),     # 奇数高
    (1920, 1080, 61, False),     # 非支持刷新率
    (1920, 1080, 0, False),
    ("abc", 1080, 60, False),
])
def test_validate_mode(mon, w, h, r, ok):
    good, msg, parsed = mon._vd.validate_mode(w, h, r)
    assert good is ok, msg
    if ok:
        assert parsed == (w, h, r)
    else:
        assert parsed is None and msg


@pytest.mark.parametrize("text,is_v", [
    ("IddCx Virtual Monitor", True),
    (r"ROOT\IddCx", True),
    ("SudoVDA", True),
    ("USBMMIDD_V2", True),
    (r"MONITOR\MTTVDD", True),
    ("Generic PnP Monitor", False),
    (r"MONITOR\DELU008", False),
    ("", False),
])
def test_looks_virtual(mon, text, is_v):
    assert mon._vd.looks_virtual(text) is is_v


# ---------------- 物理屏拓扑断开安全规则 ----------------

def test_disconnect_plan_basic(mon):
    outs = [
        {"name": "P1", "is_virtual": False, "active": True},
        {"name": "V1", "is_virtual": True, "active": True},
        {"name": "P2", "is_virtual": False, "active": True},
        {"name": "P3", "is_virtual": False, "active": False},
    ]
    ok, msg, targets = mon._vd.plan_physical_disconnect(outs, "V1")
    assert ok and set(targets) == {"P1", "P2"}  # 不动已断开的 P3，也不动其它虚拟屏


def test_disconnect_plan_rejects_when_virtual_not_active(mon):
    """最重要的安全红线：虚拟屏还没亮，绝不允许先断开物理屏（否则用户电脑全黑无输出）。"""
    outs = [
        {"name": "P1", "is_virtual": False, "active": True},
        {"name": "V1", "is_virtual": True, "active": False},
    ]
    ok, msg, targets = mon._vd.plan_physical_disconnect(outs, "V1")
    assert not ok and targets == [] and "全黑" in msg


def test_disconnect_plan_rejects_unknown_keep(mon):
    outs = [{"name": "P1", "is_virtual": False, "active": True}]
    ok, _, _ = mon._vd.plan_physical_disconnect(outs, "NOPE")
    assert not ok


# ---------------- 插槽状态机 ----------------

def test_enable_happy_path_without_physical_disconnect(env):
    mgr, be, ev = env
    ok, msg = mgr.enable_slot("vd1", 1920, 1080, 60)
    assert ok, msg
    st = mgr.status()
    s1 = [s for s in st["slots"] if s["id"] == "vd1"][0]
    assert s1["state"] == "active" and s1["device"] == r"\\.\DISPLAY2"
    assert (s1["width"], s1["height"], s1["refresh"]) == (1920, 1080, 60)
    assert be.disconnected_calls == []  # 默认不动物理屏
    assert st["supported"] is True


def test_enable_invalid_mode_does_not_touch_driver(env):
    mgr, be, _ = env
    ok, _ = mgr.enable_slot("vd1", 999, 99, 61)
    assert not ok
    assert be.modes_applied == []
    assert mgr.status()["slots"][0]["state"] == "idle"


def test_unsupported_backend_returns_reason(mon):
    vd = mon._vd
    m = vd.VDisplayManager(backend=vd.NullVDisplayBackend("未装驱动"))
    ok, msg = m.enable_slot("vd1")
    assert not ok and msg == "未装驱动"
    assert m.status()["supported"] is False


def test_enable_mode_failure_marks_error_without_blackout(env):
    mgr, be, ev = env
    mgr.configure(auto_disconnect_physical=True)
    be.mode_fail = True
    ok, msg = mgr.enable_slot("vd1")
    assert not ok and "刷新率" in msg
    assert mgr.status()["slots"][0]["state"] == "error"
    assert be.disconnected_calls == []  # 模式都没设成，绝不能去断物理屏


def test_physical_disconnect_and_restore_on_last_slot_disable(env):
    mgr, be, ev = env
    mgr.configure(auto_disconnect_physical=True)
    assert mgr.enable_slot("vd1")[0]
    assert mgr.status()["physical_disconnected"] is True
    assert be.disconnected_calls[0][1] == r"\\.\DISPLAY2"
    assert ev["blackout"] == [True]

    # 开两个插槽，只关第一个：物理屏应保持断开，不能提前恢复
    assert mgr.enable_slot("vd2", 1280, 720, 60)[0]
    mgr.disable_slot("vd1")
    assert mgr.status()["physical_disconnected"] is True
    assert be.restored_snapshots == []

    # 关掉最后一个：恢复拓扑 + 关黑遮罩，且只回放最早那份快照
    mgr.disable_slot("vd2")
    assert mgr.status()["physical_disconnected"] is False
    assert len(be.restored_snapshots) == 1
    assert be.restored_snapshots[0]["snap_id"] == 1
    assert ev["blackout"] == [True, False]


# ---------------- 断线宽限回收 ----------------

def test_grace_period_keeps_screen_then_reclaims(env, timer_env):
    mgr, be, _ = env
    mgr.enable_slot("vd1")
    mgr.note_viewers(1)
    mgr.note_viewers(0)  # 全部断开
    s = mgr.status()["slots"][0]
    assert s["state"] == "grace" and s["grace_remaining"] > 0

    # 宽限内回来：取消回收
    mgr.note_viewers(1)
    assert mgr.status()["slots"][0]["state"] == "active"
    assert all(t.cancelled for t in timer_env.instances)
    for t in timer_env.instances:
        t.fire()  # 被取消的 timer 即使意外触发也不该回收
    assert mgr.status()["slots"][0]["state"] == "active"


def test_grace_expiry_reclaims_and_restores_topology(env):
    mgr, be, _ = env
    mgr.configure(auto_disconnect_physical=True)
    mgr.enable_slot("vd1")
    mgr.note_viewers(1)
    mgr.note_viewers(0)
    deadline = mgr._slots["vd1"]["grace_deadline"]
    # 没到期前 tick 不回收
    mgr.tick(now=deadline - 1)
    assert mgr.status()["slots"][0]["state"] == "grace"
    # 到期后 tick 回收并恢复物理屏
    mgr.tick(now=deadline + 0.1)
    assert mgr.status()["slots"][0]["state"] == "idle"
    assert mgr.status()["physical_disconnected"] is False
    assert len(be.restored_snapshots) == 1


def test_real_timer_fires_reclaim(mon, timer_env, monkeypatch):
    clock = {"now": time.time()}
    monkeypatch.setattr(mon._vd.time, "time", lambda: clock["now"])
    mgr = mon._vd.VDisplayManager(backend=FakeBackend(), grace_seconds=5,
                                  auto_reclaim=True, timer_factory=timer_env)
    mgr.enable_slot("vd1")
    mgr.note_viewers(1)
    mgr.note_viewers(0)
    t = timer_env.instances[-1]
    assert t.started and 4 < t.delay <= 5
    # 时钟没走到期就误触发：不该回收，而是重排剩余时间
    clock["now"] += 2.0
    t.fire()
    assert mgr.status()["slots"][0]["state"] == "grace"
    t2 = timer_env.instances[-1]
    assert t2 is not t and 2.9 < t2.delay <= 3.05
    # 走到到期时刻再触发：回收
    clock["now"] += 3.1
    t2.fire()
    assert mgr.status()["slots"][0]["state"] == "idle"


def test_auto_reclaim_disabled_never_enters_grace(env):
    mgr, _, _ = env
    mgr.configure(auto_reclaim=False)
    mgr.enable_slot("vd1")
    mgr.note_viewers(0)
    assert mgr.status()["slots"][0]["state"] == "active"


def test_slot_reuses_its_own_output(env):
    mgr, be, _ = env
    mgr.enable_slot("vd1")
    mgr.enable_slot("vd2")
    mgr.disable_slot("vd2")
    # vd1 已经认领 DISPLAY2，重新启用 vd1 不该去抢 vd2 的 DISPLAY3
    mgr.enable_slot("vd1")
    assert mgr._slots["vd1"]["device"] == r"\\.\DISPLAY2"


# ---------------- 配置校验 ----------------

def test_configure_validates_grace_seconds(env):
    mgr, _, _ = env
    assert not mgr.configure(grace_seconds=-1)[0]
    assert not mgr.configure(grace_seconds=99999)[0]
    assert not mgr.configure(grace_seconds="abc")[0]
    assert mgr.configure(grace_seconds=45)[0]
    assert mgr.status()["grace_seconds"] == 45


def test_config_defaults_and_validation_in_main(mon):
    cfg = dict(mon.DEFAULT_CONFIG)
    assert cfg["vdisplay_grace_seconds"] == 30
    assert cfg["vdisplay_auto_reclaim"] is True
    assert cfg["vdisplay_disconnect_physical"] is False
    fixed, _ = mon._validate_config(dict(cfg, vdisplay_grace_seconds=9999, vdisplay_auto_reclaim="false"))
    assert fixed["vdisplay_grace_seconds"] == 600
    assert fixed["vdisplay_auto_reclaim"] is False


# ---------------- 主程序协议集成 ----------------

class FakeLink:
    def __init__(self):
        self.sent = []

    async def agent_send_json(self, obj):
        self.sent.append(obj)


def test_dispatch_vdisplay_flow(mon, monkeypatch, timer_env):
    be = FakeBackend()
    mgr = mon._vd.VDisplayManager(backend=be, grace_seconds=30, auto_reclaim=True,
                                  timer_factory=timer_env)
    monkeypatch.setattr(mon, "_vd_mgr", mgr)
    monkeypatch.setattr(mon, "save_config", lambda cfg: None)
    monkeypatch.setattr(mon, "set_blackout", lambda on: None)
    monkeypatch.setattr(mon, "list_monitors", lambda: [
        {"index": 1, "width": 2560, "height": 1440, "left": 0, "top": 0},
        {"index": 2, "width": 1920, "height": 1080, "left": 2560, "top": 0},
    ])
    monkeypatch.setattr(be, "find_mss_index", lambda name: 2 if name == r"\\.\DISPLAY2" else None)
    CFG_BAK = dict(mon.CFG)
    try:
        async def go():
            state = {"source": "screen", "restart_at": 0}
            link = FakeLink()
            await mon.dispatch(link, state, None, None, {"type": "vdisplay_status"})
            await mon.dispatch(link, state, None, None, {
                "type": "vdisplay_enable", "id": "vd1", "width": 1920, "height": 1080, "refresh": 60})
            await mon.dispatch(link, state, None, None, {
                "type": "vdisplay_config", "grace_seconds": 60})
            await mon.dispatch(link, state, None, None, {"type": "vdisplay_disable", "id": "vd1"})
            return state, link.sent

        state, sent = asyncio.run(go())
        types = [m["type"] for m in sent]
        assert "vdisplay_state" in types and "toast" in types
        states = [m for m in sent if m["type"] == "vdisplay_state"]
        assert states[0]["slots"][0]["state"] == "idle"
        assert states[1]["slots"][0]["state"] == "active"
        # 启用后推流切到了 mss 显示器 2
        assert mon.CFG["monitor_index"] == 2 and state["restart_at"] > 0
        assert any(m["type"] == "monitors" and m.get("current") == 2 for m in sent)
        # 关掉后插槽回 idle，配置保存成功
        assert states[-1]["slots"][0]["state"] == "idle"
        assert states[-1]["grace_seconds"] == 60
    finally:
        mon.CFG.clear()
        mon.CFG.update(CFG_BAK)


def test_win32_struct_sizes_match_sdk(mon):
    """防止以后加字段时用错 wintypes.DWORD（Linux 下是 8 字节）导致 64 位 Win32 结构体错位。"""
    import ctypes
    assert ctypes.sizeof(mon._vd._PATH_INFO) == 72
    assert mon._vd.MODE_INFO_SIZE == 64


# ---------------- 端到端路由测试（真实子进程 hub + agent + viewer WebSocket） ----------------
# 防止「dispatch 单测全过，但消息根本没通过 hub 双向白名单」这种假绿。

def test_vdisplay_and_input_messages_roundtrip_over_websocket(lan_copy):
    import aiohttp
    from test_smoke_demo import demo_server

    async def _roundtrip(port, token):
        url = "ws://127.0.0.1:%s/ws?role=viewer&token=%s" % (port, token)
        got = []
        async with aiohttp.ClientSession() as sess:
            async with sess.ws_connect(url, timeout=aiohttp.ClientWSTimeout(ws_close=10)) as ws:
                async def wait_for(want_type, timeout=8):
                    end = time.time() + timeout
                    while time.time() < end:
                        msg = await asyncio.wait_for(ws.receive(), timeout=max(0.2, end - time.time()))
                        if msg.type == aiohttp.WSMsgType.TEXT:
                            d = __import__("json").loads(msg.data)
                            got.append(d)
                            if d.get("type") == want_type:
                                return d
                    raise AssertionError("超时未收到 %s，已收到类型: %s" % (
                        want_type, sorted({x.get("type") for x in got})))

                # 1) 虚拟屏查询：必须经 hub 转发给 agent、agent 处理后回传 vdisplay_state 给 viewer
                await ws.send_json({"type": "vdisplay_status"})
                st = await wait_for("vdisplay_state")
                assert "supported" in st and "slots" in st

                # 2) 输入状态查询：同样走双向白名单
                await ws.send_json({"type": "input_state"})
                ist = await wait_for("input_state")
                assert "held" in ist and set(ist["held"]) == {"buttons", "modifiers"}

    with demo_server(lan_copy) as (port, token):
        asyncio.run(_roundtrip(port, token))
