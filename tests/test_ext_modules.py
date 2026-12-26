"""本批新增四个独立后端模块单元测试：adaptive / ledger / sys_tools / cli_remote。

全部直接加载仓库 lan/ 目录下的模块文件（纯标准库 + 本地逻辑，不依赖真实屏幕/网络外网）。
"""
import importlib.util
import json
import math
import os
import sys
import time

import pytest

LAN_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "lan")
if LAN_DIR not in sys.path:
    sys.path.insert(0, LAN_DIR)


def _load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(LAN_DIR, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


adaptive = _load("adaptive")
ledger = _load("ledger")
sys_tools = _load("sys_tools")
cli_remote = _load("cli_remote")


# --------------------------- adaptive.py --------------------------- #

def test_adaptive_degrades_under_high_rtt():
    ac = adaptive.AdaptiveController(base_fps=10, base_quality=80, base_max_dim=1600)
    t = 1000.0
    ac.tick(now=t)  # 首次建立基准，无样本 pressure=0
    last = None
    # 每 2.5s 一个窗口喂高 RTT 600ms 并 tick 一次
    for i in range(8):
        t += 2.5
        for _ in range(6):
            ac.update_feedback(rtt_ms=650, now=t, recv_fps=2, kbps=600)
        last = ac.tick(now=t)
    assert last["changed"] or last["level"] < 0
    assert last["level"] < 0
    assert last["quality"] < 80
    assert last["rtt_p50"] >= 600


def test_adaptive_min_interval_throttles_scoring():
    ac = adaptive.AdaptiveController(base_fps=10, base_quality=80, base_max_dim=1600)
    t = 2000.0
    for _ in range(6):
        ac.update_feedback(rtt_ms=800)
    first = ac.tick(now=t)
    # 立即在同一节流窗口内再 tick，不应重复扣分
    second = ac.tick(now=t + 0.3)
    assert second["level"] == first["level"]
    assert second["changed"] is False


def test_adaptive_recovers_to_baseline_and_disable_resets():
    ac = adaptive.AdaptiveController(base_fps=8, base_quality=75, base_max_dim=1280)
    t = 3000.0
    for _ in range(4):
        t += 2.5
        for _ in range(6):
            ac.update_feedback(rtt_ms=900, recv_fps=1)
        ac.tick(now=t)
    degraded_q = ac.tick(now=t)["quality"]
    assert degraded_q < 75

    # 持续良好网络缓慢回升
    for _ in range(40):
        t += 2.5
        for _ in range(3):
            ac.update_feedback(rtt_ms=30, recv_fps=8)
        st = ac.tick(now=t)
    assert st["level"] == 0.0
    assert st["quality"] == 75 and st["fps"] == 8

    # 关闭自适应立即回基准且不再降级
    ac.set_enabled(False)
    for _ in range(6):
        ac.update_feedback(rtt_ms=1500, recv_fps=1)
    t += 5
    st = ac.tick(now=t)
    assert st["quality"] == 75 and st["fps"] == 8


def test_adaptive_ignores_invalid_rtt_and_configure_resets():
    ac = adaptive.AdaptiveController(base_fps=5, base_quality=70, base_max_dim=1280)
    for bad in (None, -5, True, float("nan"), float("inf"), "bad"):
        ac.update_feedback(rtt_ms=bad)
    st = ac.tick(now=10.0)
    assert st["rtt_p50"] == 0 and st["level"] == 0.0

    ac.configure(12, 85, 1920)
    st = ac.tick(now=20.0)
    assert (st["fps"], st["quality"], st["max_dim"]) == (12, 85, 1920)


def test_stream_stats_counts_frames_skips_and_rtt():
    ss = adaptive.StreamStats(window=50)
    now = time.time()
    for i in range(10):
        ss.record_frame(size_bytes=20000, cap_ms=40 + i, now=now - (10 - i) * 0.1)
    for _ in range(3):
        ss.record_skipped()
    ss.record_dropped()
    for r in (20, 30, 40, 100):
        ss.record_rtt(r, now=now - 0.05)
    ss.set_recv(8.5)
    snap = ss.snapshot(now=now, target_fps=10, quality=80, max_dim=1280)
    assert snap["skipped"] == 3 and snap["dropped"] == 1 and snap["recv_fps"] == 8.5
    assert snap["rtt_p50"] > 0 and snap["rtt_p95"] >= snap["rtt_p50"]
    assert "cap_ms_p50" in snap and "cap_ms_p95" in snap


def test_diagnose_advice_returns_tuple_of_str():
    hint, lvl = adaptive.diagnose_advice({
        "fps": 1, "target_fps": 10, "recv_fps": 1, "kbps": 100,
        "skipped": 0, "dropped": 0, "rtt_p50": 500, "rtt_p95": 900,
        "cap_ms_p50": 30, "cap_ms_p95": 60,
    })
    assert isinstance(hint, str) and isinstance(lvl, str) and hint


# --------------------------- ledger.py --------------------------- #

def test_device_ledger_online_offline_note_persist(tmp_path):
    path = str(tmp_path / "ledger.json")
    dl = ledger.DeviceLedger(path)
    dl.upsert_seen("PC-书房", os_name="Windows", addr="192.168.1.5")
    dl.upsert_seen("PC-客厅", os_name="macOS", addr="192.168.1.6")
    items = dl.list_items(online_names=["PC-书房"])
    by_name = {i["name"]: i for i in items}
    assert by_name["PC-书房"]["online"] is True
    assert by_name["PC-客厅"]["online"] is False

    assert dl.set_note("PC-客厅", "给妈妈用") is True
    assert dl.get_note("PC-客厅") == "给妈妈用"
    dl.save()
    assert os.path.isfile(path)

    dl2 = ledger.DeviceLedger(path)
    assert dl2.get_note("PC-客厅") == "给妈妈用"

    assert dl2.remove("PC-客厅") is True
    assert dl2.get_note("PC-客厅") == ""
    dl2.save()
    dl3 = ledger.DeviceLedger(path)
    names = [i["name"] for i in dl3.list_items()]
    assert "PC-客厅" not in names and "PC-书房" in names


def test_device_ledger_corrupt_file_tolerated(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text("{not valid json", encoding="utf-8")
    dl = ledger.DeviceLedger(str(path))
    dl.upsert_seen("A", os_name="Linux")
    assert isinstance(dl.list_items(), list)


# --------------------------- sys_tools.py --------------------------- #

def test_clipboard_validation_and_fnv1a():
    ok, msg = sys_tools.validate_clip_text("正常中文文本")
    assert ok is True and msg == ""
    for bad in ("", None, 123, "a\x00b"):
        ok, msg = sys_tools.validate_clip_text(bad)
        assert ok is False and msg

    # 字符数不超 65536 但 UTF-8 字节数超 64KB 同样拒绝
    ok, msg = sys_tools.validate_clip_text("中" * 30000)
    assert ok is False
    assert len("中" * 30000) < 65536
    assert sys_tools.fnv1a_64("a") == "af63dc4c8601ec8c"
    assert sys_tools.fnv1a_64("") == "cbf29ce484222325"
    assert len(sys_tools.fnv1a_64("中文测试")) == 16


def test_diagnostics_format_redacts_token():
    secret = "SUPER_SECRET_TOKEN_998877"
    diag = sys_tools.collect_diagnostics(
        {"token": secret, "port": 8000, "host": "0.0.0.0"}, LAN_DIR, check_server_health=False)
    assert isinstance(diag, dict)
    text = sys_tools.format_diag_text(diag, ["INFO 连接 ws://x/ws?token=" + secret + " ok"])
    assert isinstance(text, str) and len(text) > 50
    assert secret not in text


def test_window_list_and_focus_invalid_id_safe():
    wins = sys_tools.list_windows()
    assert isinstance(wins, list)
    for w in wins[:5]:
        assert isinstance(w, dict)
    ok, msg = sys_tools.focus_window("__nonexistent_window_id_999999__")
    assert isinstance(ok, bool) and isinstance(msg, str)
    assert ok is False


# --------------------------- cli_remote.py --------------------------- #

def test_cli_doctor_writes_report_and_json(tmp_path, capsys):
    out = str(tmp_path / "report.txt")
    rc = cli_remote.main(["--doctor", "--out", out])
    assert rc == 0
    assert os.path.isfile(out) and os.path.getsize(out) > 20

    rc = cli_remote.main(["--doctor", "--json"])
    assert rc == 0
    captured = capsys.readouterr()
    obj = json.loads(captured.out.strip().splitlines()[-1])
    assert obj.get("ok") is True and "report" in obj


def test_cli_requires_action_and_never_raises_systemexit():
    rc = cli_remote.main([])
    assert isinstance(rc, int) and rc != 0


def test_cli_unreachable_server_returns_nonzero_quickly():
    rc = cli_remote.main([
        "--devices", "--url=http://127.0.0.1:1", "--token=t", "--timeout=2", "--json"])
    assert isinstance(rc, int) and rc != 0


# --------------------- 剪贴板防回环状态机（主程序 dispatch + 轮询） --------------------- #

def test_clipboard_manual_write_always_executes_and_aligns(mon, monkeypatch):
    import asyncio

    written = []
    sent = []
    monkeypatch.setattr(mon, "set_clipboard", lambda t: written.append(t))
    async def fake_send(link, payload):
        sent.append(payload)
    monkeypatch.setattr(mon, "link_send", fake_send)
    monkeypatch.setattr(mon, "_to_bool", lambda v, d=False: bool(v))

    async def scenario():
        # 模拟此前电脑自动同步过 "A" 给手机，手机手动点「发送剪贴板 A」必须仍然执行写入！
        mon._CLIP_SYNC["last_sent_hash"] = sys_tools.fnv1a_64("A")
        mon._CLIP_SYNC["last_applied_hash"] = ""
        await mon.dispatch(None, None, None, None, {"type": "clipboard", "text": "A"})
        await mon.dispatch(None, None, None, None, {"type": "clipboard", "text": "A"})
        # 非法文本拒绝并回提示
        await mon.dispatch(None, None, None, None, {"type": "clipboard", "text": ""})

    asyncio.run(scenario())
    assert written == ["A", "A"]
    assert any(m.get("type") == "toast" and "剪贴板" in m.get("text", "") for m in sent)
    assert mon._CLIP_SYNC["last_sent_hash"] == sys_tools.fnv1a_64("A")


def test_clipboard_poll_no_loop_and_no_missing_repush(mon, monkeypatch):
    import asyncio

    board = {"text": "X"}
    sent = []
    monkeypatch.setattr(mon, "_read_clipboard_for_poll", lambda: board["text"])
    monkeypatch.setattr(mon, "set_clipboard", lambda t: board.__setitem__("text", t))
    async def fake_send(link, payload):
        sent.append(payload)
    monkeypatch.setattr(mon, "link_send", fake_send)

    async def _noop_run(fn, *a, **kw):
        return fn(*a, **kw)

    monkeypatch.setattr(mon, "run_blocking", _noop_run)
    monkeypatch.setitem(mon.CFG, "clipboard_auto_sync", True)

    async def scenario():
        # 1) 初始清零哈希，电脑当前 X 推给手机一次
        mon._CLIP_SYNC.update({"last_sent_hash": "", "last_applied_hash": "", "last_apply_ts": 0.0})
        assert await mon._clipboard_poll_once(None) is True
        assert sent[-1]["type"] == "clipboard_sync" and sent[-1]["text"] == "X"

        # 2) 紧接着再轮询，同一内容不重复推
        assert await mon._clipboard_poll_once(None) is False

        # 3) 手机发来 Y 写入电脑 → 2.5s 落盘宽限期内不反推 Y
        await mon.dispatch(None, None, None, None, {"type": "clipboard", "text": "Y"})
        assert board["text"] == "Y"
        assert await mon._clipboard_poll_once(None) is False

        # 4) 过了落盘宽限期再轮询：Y 仍不应反推给手机
        mon._CLIP_SYNC["last_apply_ts"] = 0.0
        assert await mon._clipboard_poll_once(None) is False

        # 5) 用户在电脑本地把剪贴板复制回旧文本 X：必须能识别为新变化再次推送（不漏推）！
        board["text"] = "X"
        assert await mon._clipboard_poll_once(None) is True
        assert sent[-1]["type"] == "clipboard_sync" and sent[-1]["text"] == "X"

        # 6) 关闭自动同步后，本地再改内容不推送
        monkeypatch.setitem(mon.CFG, "clipboard_auto_sync", False)
        board["text"] = "Z"
        assert await mon._clipboard_poll_once(None) is False

    asyncio.run(scenario())
    sync_msgs = [m for m in sent if m.get("type") == "clipboard_sync"]
    assert [m["text"] for m in sync_msgs] == ["X", "X"]


def test_pyinstaller_packaging_includes_dynamic_modules():
    """防回归：走 _ext_mod 动态加载的模块必须写进 PyInstaller 打包参数，否则 exe 里缺失。"""
    root = os.path.dirname(LAN_DIR)
    need = ("adaptive", "ledger", "sys_tools", "cli_remote", "vdisplay", "vdisplay_setup",
            "quality_presets", "audio_codec", "lan_discovery", "ime_probe", "service_install")
    yml = open(os.path.join(root, ".github", "workflows", "build-windows-exe.yml"), encoding="utf-8").read()
    bat = open(os.path.join(root, "lan", "打包exe.bat"), encoding="utf-8").read()
    for mod in need:
        assert ("--hidden-import " + mod) in yml, "CI workflow 缺少 " + mod
        assert ("--hidden-import " + mod) in bat, "打包exe.bat 缺少 " + mod


def test_privacy_linkage_blackout_and_lock(mon, monkeypatch):
    import asyncio

    calls = []
    monkeypatch.setattr(mon, "set_blackout", lambda on: calls.append(("blackout", bool(on))))
    monkeypatch.setattr(mon, "run_action", lambda act: calls.append(("action", act)))
    sent = []
    async def fake_send(link, payload):
        sent.append(payload)
    monkeypatch.setattr(mon, "link_send", fake_send)

    async def scenario():
        # 默认两个开关都关：viewer 0→2 不黑屏，2→0 不锁屏
        mon.CFG["privacy_auto_blackout"] = False
        mon.CFG["privacy_lock_disconnect"] = False
        mon._PRIVACY_LAST_COUNT["n"] = 0
        await mon._privacy_on_viewer_count(2)
        await mon._privacy_on_viewer_count(0)
        assert calls == []

        # 开启两个开关后：0→2 开黑遮罩，2→0 锁屏并关黑遮罩
        mon.CFG["privacy_auto_blackout"] = True
        mon.CFG["privacy_lock_disconnect"] = True
        await mon._privacy_on_viewer_count(1)
        await mon._privacy_on_viewer_count(0)
        # 纯查询不改配置、只回 privacy_state
        mon.CFG["privacy_auto_blackout"] = False
        await mon.dispatch(None, None, None, None, {"type": "privacy_config", "query": True})

    asyncio.run(scenario())
    assert ("blackout", True) in calls
    assert ("action", "lock") in calls
    assert calls[-1] == ("blackout", False)
    ps = [m for m in sent if m.get("type") == "privacy_state"]
    assert ps and ps[-1]["auto_blackout"] is False
