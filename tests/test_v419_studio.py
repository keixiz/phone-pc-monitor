"""v4.19 菜单分类折叠、电源操作修复、屏幕横幅/气泡自定义与双向对话聊天测试。

覆盖：
1. screen_notice 参数规范化、8 套模板、颜色与透明度边界、自动折行、7 位置气泡与横幅几何（防未赋值崩溃）；
2. 电源动作安全与真实结果回执（demo 零真实子进程、1190 旧计划冲突清理、权限提权重试、取消关机无任务不误报）；
3. 横幅/气泡 demo 隔离（只记录规范化参数与 _NOTICE_LAST、绝不弹真实 Tk 窗）与闹钟取消、聊天历史记录；
4. PyInstaller / CI / 打包 bat / conftest 的 screen_notice 打包自检契约与 APP_VERSION；
5. 前端零原生 confirm/prompt、全量 id 唯一且旧 id 零丢失、原 17 个死按钮全部有绑定、分类卡片归位；
6. 真起 --demo 子进程连 WS：电源/横幅/气泡/清屏/TTS/闹钟/聊天历史全部收到真实回执，全程零 toast 且进程存活
   （回归锁死「弹一次气泡后 X11 多线程崩溃把整个后端进程杀死，后续按钮全部点了没反应」的根因）。
"""
import asyncio
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "lan"))

import screen_notice as sn  # noqa: E402

HTML = (REPO / "lan" / "static" / "index.html").read_text(encoding="utf-8")


# --------------------------------------------------------------------- 1. screen_notice 纯函数


def test_notice_templates_and_normalization():
    assert len(sn.TEMPLATES) >= 8
    for key, tpl in sn.TEMPLATES.items():
        p = sn.normalize_notice_params({"text": "你好", "template": key}, "overlay")
        assert p["template"] == key
        assert p["mode"] in ("static", "marquee")
        assert 12 <= p["font_size"] <= 96
        assert 0.05 <= p["alpha"] <= 1.0

    # 颜色：#RGB 展开、中文颜色名、非法值回退
    p = sn.normalize_notice_params({"text": "测试", "color": "#abc", "bg": "红色", "alpha": 99, "font_size": 999}, "popup")
    assert p["color"].lower() == "#aabbcc"
    assert p["bg"].startswith("#")
    assert p["alpha"] <= 1.0
    assert p["font_size"] <= 96

    p2 = sn.normalize_notice_params({"text": "测试", "color": "not-a-color", "pos": "nowhere", "duration": -50}, "popup")
    assert re.match(r"^#[0-9a-fA-F]{6}$", p2["color"])
    assert p2["pos"] == "top-right"
    assert p2["duration"] >= 0
    assert sn.run_self_test() is True


def test_wrap_text_handles_long_and_multiline():
    fs, max_px = 20, 160
    lines = sn.wrap_text("第一行很长的内容用来测试自动折行效果是否正常工作不被截断\n第二行", fs, max_px)
    assert len(lines) >= 3
    assert any("第二行" in ln for ln in lines)
    assert all(sum(sn._char_width(ch, fs) for ch in ln) <= max_px + 1 for ln in lines if ln)


def test_overlay_geometry_all_positions_return_valid_rect():
    # 回归：早期实现 pos='top'/'bottom' 时只给 x,y 赋值导致 w,h UnboundLocalError
    for pos in sn.OVERLAY_POS:
        for mode in ("marquee", "static"):
            x, y, w, h = sn.overlay_geometry("多行测试文案\n第二行内容", 30, pos, 1920, 1080, 2, mode)
            assert isinstance(x, int) and isinstance(y, int) and isinstance(w, int) and isinstance(h, int)
            assert 0 <= x and 0 <= y and w > 0 and h > 0
            assert y + h <= 1080 + 2
    # 位置语义锁死：top 贴顶、middle 垂直居中、bottom 贴底
    _, y_top, _, _ = sn.overlay_geometry("测试", 30, "top", 1920, 1080, 2, "marquee")
    _, y_mid, _, h_mid = sn.overlay_geometry("测试", 30, "middle", 1920, 1080, 2, "marquee")
    _, y_bot, _, h_bot = sn.overlay_geometry("测试", 30, "bottom", 1920, 1080, 2, "marquee")
    assert y_top == 0
    assert abs((y_mid + h_mid / 2) - 540) <= 2
    assert y_bot + h_bot == 1080


def test_popup_geometry_seven_positions_and_stacking():
    for pos in sn.POPUP_POS:
        x, y, w, h = sn.popup_geometry("测试气泡内容", "🔔", 22, pos, 1920, 1080, 2, stack_index=0)
        assert 0 <= x and x + w <= 1920, (pos, x, w)
        assert 0 <= y and y + h <= 1080, (pos, y, h)
    # 同一位置堆叠不重叠
    a = sn.popup_geometry("第一条消息", "", 22, "top-right", 1920, 1080, 2, stack_index=0)
    b = sn.popup_geometry("第二条消息", "", 22, "top-right", 1920, 1080, 2, stack_index=1)
    assert b[1] >= a[1] + a[3] - 2


# --------------------------------------------------------------------- 2. 电源动作真实与安全


def _no_real_proc(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("测试中禁止真实调用 subprocess.run 执行系统命令！")
    monkeypatch.setattr(subprocess, "run", boom)


def test_run_action_demo_never_touches_real_commands(mon, monkeypatch):
    _no_real_proc(monkeypatch)
    monkeypatch.setitem(mon.CFG, "demo", True)
    for act in ("lock", "display_off", "sleep", "logout", "shutdown", "reboot", "cancel_shutdown"):
        ok, msg = mon.run_action(act, 15)
        assert ok is True and "演示模式" in msg, (act, ok, msg)
    # 未知动作返回 False 而不是抛异常
    ok, msg = mon.run_action("format_disk")
    assert ok is False and msg


def test_shutdown_windows_clears_old_plan_and_passes_delay(mon, monkeypatch):
    monkeypatch.setitem(mon.CFG, "demo", False)
    monkeypatch.setattr(sys, "platform", "win32")
    calls = []

    def fake_run(args):
        calls.append(list(args))
        # 第一次模拟 1190 之外的普通成功，验证先 /a 再 /s /t 30
        return 0, ""

    monkeypatch.setattr(mon, "_run_shutdown_proc", fake_run)
    ok, msg = mon.run_action("shutdown", 30)
    assert ok is True and "30 秒" in msg
    assert calls[0] == ["/a"], "关机前必须先取消旧的关机计划防 1190 冲突"
    assert calls[1][0] == "/s" and "/t" in calls[1] and "30" in calls[1]
    assert "5" not in calls[1][calls[1].index("/t") + 1]  # 不再是硬编码 /t 5


def test_shutdown_retry_after_privilege_and_error_hint(mon, monkeypatch):
    monkeypatch.setitem(mon.CFG, "demo", False)
    monkeypatch.setattr(sys, "platform", "win32")
    seq = iter([
        (0, ""),          # /a
        (5, "拒绝访问"),   # 第一次 /r 权限不足
        (0, ""),          # 提权后重试成功
    ])
    priv_called = []
    monkeypatch.setattr(mon, "_run_shutdown_proc", lambda args: next(seq))
    monkeypatch.setattr(mon, "_enable_shutdown_privilege", lambda: priv_called.append(1) or True)
    ok, msg = mon.run_action("reboot", 15)
    assert ok is True and "15 秒" in msg
    assert priv_called == [1], "返回码非 0 时应尝试启用关机特权并重试"

    # 持续失败返回中文原因且不抛异常
    monkeypatch.setattr(mon, "_run_shutdown_proc", lambda args: (1190 if args != ["/a"] else 0, "已有另一个关机正在进行中"))
    ok2, msg2 = mon.run_action("shutdown", 15)
    assert ok2 is False and "关机" in msg2


def test_cancel_shutdown_when_nothing_scheduled_is_success(mon, monkeypatch):
    monkeypatch.setitem(mon.CFG, "demo", False)
    monkeypatch.setattr(sys, "platform", "win32")
    for rc, txt in [(0, ""), (1116, "没有正在进行的关机"), (1117, ""), (2, "")]:
        monkeypatch.setattr(mon, "_run_shutdown_proc", lambda args, r=rc, t=txt: (r, t))
        ok, msg = mon.run_action("cancel_shutdown")
        assert ok is True, (rc, txt, msg)


def test_run_quick_unknown_app_returns_failure_text(mon, monkeypatch):
    monkeypatch.setitem(mon.CFG, "demo", False)
    monkeypatch.setitem(mon.CFG, "quick_apps", {"记事本": "notepad.exe"})
    ok, msg = mon.run_quick("app", "不存在的软件xyz")
    assert ok is False and "快捷软件" in msg
    # 配置的快捷软件调用 open_path（monkeypatch 掉避免真启动）
    monkeypatch.setattr(mon, "open_path", lambda target: (True, "已打开：" + target))
    ok2, msg2 = mon.run_quick("app", "记事本")
    assert ok2 is True and "记事本" in msg2


# --------------------------------------------------------------------- 3. 横幅/气泡/闹钟/聊天后端


def test_overlay_popup_demo_isolation_and_params(mon, monkeypatch):
    monkeypatch.setitem(mon.CFG, "demo", True)
    # _post 在 demo 短路后不应被调用；monkeypatch _post 抛错确保没有碰真实 Tk 队列
    monkeypatch.setattr(mon, "_post", lambda fn: (_ for _ in ()).throw(AssertionError("demo 模式不应投递真实 Tk 任务")))
    mon.show_overlay(text="欢迎溪溪", mode="static", template="cyber_blue", font_size=400, alpha=0.8, pos="top", duration=0)
    ov = mon._NOTICE_LAST["overlay"]
    assert ov["text"] == "欢迎溪溪" and ov["mode"] == "static" and ov["template"] == "cyber_blue"
    assert ov["font_size"] <= 96 and ov["duration"] == 0

    mon.do_popup("角落提醒", duration=8, template="neon_pink", pos="bottom-left", icon="💬", sound=False)
    pp = mon._NOTICE_LAST["popup"]
    assert pp["template"] == "neon_pink" and pp["pos"] == "bottom-left" and pp["icon"] == "💬" and pp["sound"] is False

    mon.handle_chat("在吗？", sender_name="溪溪", bubble=False)
    assert mon._CHAT_LOG[-1]["text"] == "在吗？" and mon._CHAT_LOG[-1]["name"] == "溪溪"
    mon.handle_chat("   ", sender_name="空消息不应记录")
    assert mon._CHAT_LOG[-1]["text"] == "在吗？"


def test_alarm_timer_can_be_cancelled(mon):
    mon.cancel_all_alarms()
    mon.do_alarm(60, "该休息了")
    with mon._ALARM_LOCK:
        assert len(mon._ALARM_TIMERS) == 1
    n = mon.cancel_all_alarms()
    assert n == 1
    with mon._ALARM_LOCK:
        assert len(mon._ALARM_TIMERS) == 0


def test_chat_log_capped_at_200_and_pc_send(mon, monkeypatch):
    monkeypatch.setitem(mon.CFG, "demo", True)
    for i in range(210):
        mon.handle_chat("消息%d" % i, sender_name="测试者")
    assert len(mon._CHAT_LOG) == 200
    assert mon._CHAT_LOG[-1]["text"] == "消息209"

    sent = []
    monkeypatch.setattr(mon, "_ws_ref", object())
    monkeypatch.setattr(mon, "_loop", object())  # 确保非空走 run_coroutine_threadsafe 分支

    async def fake_link_send(link, payload):
        sent.append((link, payload))

    monkeypatch.setattr(mon, "link_send", fake_link_send)

    import asyncio as _aio

    def drive_rct(coro, loop):
        loop_obj = _aio.new_event_loop()
        try:
            loop_obj.run_until_complete(coro)
        finally:
            loop_obj.close()
        return object()

    monkeypatch.setattr(_aio, "run_coroutine_threadsafe", drive_rct)
    mon._chat_send("电脑回复一条")
    assert sent and sent[-1][1]["type"] == "chat" and sent[-1][1]["text"] == "电脑回复一条"
    assert sent[-1][1]["from"] == "agent"


# --------------------------------------------------------------------- 4. 打包与版本契约


def test_packaging_and_version_contract():
    assert 'APP_VERSION = "4.19"' in (REPO / "lan" / "monitor-lan.py").read_text(encoding="utf-8")
    yml = (REPO / ".github" / "workflows" / "build-windows-exe.yml").read_text(encoding="utf-8")
    assert "--hidden-import screen_notice" in yml
    assert "notice_module_ok" in yml
    bat = (REPO / "lan" / "打包exe.bat").read_text(encoding="utf-8")
    assert "--hidden-import screen_notice" in bat
    conf = (REPO / "tests" / "conftest.py").read_text(encoding="utf-8")
    assert '"screen_notice.py"' in conf


# --------------------------------------------------------------------- 5. 前端静态契约


def test_frontend_no_native_confirm_or_prompt_and_pcm_confirm():
    assert not re.search(r"(?<![\w.])confirm\s*\(", HTML), "合并 HTML 中仍残留原生 confirm()（手机浏览器会静默拦截）"
    assert not re.search(r"(?<![\w.])prompt\s*\(", HTML), "合并 HTML 中仍残留原生 prompt()"
    assert "window.pcmConfirm = function" in HTML or "function pcmConfirm" in HTML
    assert "window.pcmCloseConfirm" in HTML


def test_frontend_preserves_baseline_ids_and_unique():
    ids = re.findall(r'id="([A-Za-z0-9_-]+)"', HTML)
    assert len(ids) == len(set(ids)), "存在重复 HTML id"
    # v4.18 关键功能卡与按钮全部保留
    must_have = [
        "sec-inputlock", "pv-auto-bo", "pv-lock-dc", "pv-hint", "clip-auto-zone", "clip-auto-sw",
        "act-lock", "act-display-off", "act-sleep", "act-reboot", "act-shutdown", "act-cancel",
        "act-blackout", "act-privacy", "act-logout", "act-open", "act-clip", "input-lock-btn",
        "cam-probe-btn", "act-resync", "audio-upload", "talk-btn", "audio-pause", "audio-stop",
        "audio-loop", "audio-force-stop", "tts-send", "popup-send", "chat-panel", "chat-log", "chat-input", "chat-send",
    ]
    for cid in must_have:
        assert HTML.count(f'id="{cid}"') == 1, cid


def test_former_17_dead_buttons_now_have_js_handlers():
    scripts = "\n".join(re.findall(r"<script[^>]*>(.*?)</script>", HTML, re.S))
    dead17 = [
        "act-lock", "act-cancel", "act-reboot", "act-shutdown", "act-blackout",
        "act-open", "act-clip", "input-lock-btn", "cam-probe-btn", "act-resync",
        "audio-upload", "talk-btn", "audio-pause", "audio-stop", "audio-loop",
        "audio-force-stop", "tts-send",
    ]
    for bid in dead17:
        # 按钮 id 出现在 $('xxx') / byId('xxx') / getElementById('xxx') 或 bindTap('xxx') 中
        assert re.search(rf"['\"]{re.escape(bid)}(?::[a-z_]+)?['\"]", scripts), f"{bid} 在 JS 中没有任何引用（死按钮）"


def test_category_layout_structure():
    # 系统页五个分类按钮（无 data-scroll，避免基线锚点冲突）
    m = re.search(r'<div id="sys-subnav"[^>]*>(.*?)</div>\s*<button[^>]*id="sys-collapse"', HTML, re.S)
    assert m, "未找到系统页分类栏 #sys-subnav"
    tabs_block = m.group(1)
    cats = re.findall(r'data-syscat-tab="([a-z]+)"', tabs_block)
    assert cats == ["common", "interact", "files", "record", "manage"]
    assert "data-scroll" not in tabs_block

    for tab_id in ("view-system", "view-control", "view-sound"):
        sm = re.search(rf'<section id="{tab_id}"[^>]*>(.*?)</section>', HTML, re.S)
        assert sm, tab_id
    sys_block = re.search(r'<section id="view-system"[^>]*>(.*?)</section>', HTML, re.S).group(1)
    for bid in ("tts-send", "alarm-1", "popup-send", "chat-inline-send"):
        assert bid in sys_block, f"{bid} 应在系统页中"

    sound_block = re.search(r'<section id="view-sound"[^>]*>(.*?)</section>', HTML, re.S).group(1)
    for bid in ("tts-send", "alarm-1", "popup-send"):
        assert f'id="{bid}"' not in sound_block, f"{bid} 不应继续留在声音页"


# --------------------------------------------------------------------- 6. 真 --demo 子进程 WS 端到端


def test_ws_demo_all_actions_ack_zero_toast_and_server_survives(lan_copy):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from test_smoke_demo import demo_server

    async def _run(port, token):
        import aiohttp
        texts = []
        acks = []

        async def drain_until(want_kinds, timeout_s=4.0):
            end = asyncio.get_event_loop().time() + timeout_s
            while asyncio.get_event_loop().time() < end:
                left = max(0.05, end - asyncio.get_event_loop().time())
                try:
                    m = await asyncio.wait_for(ws.receive(), timeout=left)
                except asyncio.TimeoutError:
                    break
                if m.type == aiohttp.WSMsgType.TEXT:
                    try:
                        d = json.loads(m.data)
                    except Exception:
                        continue
                    if d.get("type") == "toast":
                        texts.append(d.get("text"))
                    if d.get("type") == "action_ack":
                        acks.append(d)
                        if not want_kinds:
                            return True
                        key = (d.get("kind"), d.get("action"))
                        if d.get("kind") in want_kinds or key in want_kinds:
                            return True
                    elif d.get("type") == "chat_history":
                        acks.append(d)
                        if "chat_history" in want_kinds:
                            return True
                elif m.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                    raise AssertionError("WS 连接被服务端断开（可能后端进程已崩溃！）")
            return False

        async with aiohttp.ClientSession() as s:
            async with s.ws_connect(f"ws://127.0.0.1:{port}/ws?role=viewer&token={token}") as ws:
                # 电源：取消关机、息屏、锁屏、关机（demo 模拟）
                for act in ("cancel_shutdown", "display_off", "lock", "shutdown", "cancel_shutdown"):
                    before = len(acks)
                    await ws.send_json({"type": "exec", "action": act, "delay": 15})
                    ok = await drain_until({("power", act)})
                    assert ok, f"电源动作 {act} 未收到 action_ack"
                    assert acks[-1]["ok"] is True and "演示模式" in acks[-1]["text"]
                    assert len(acks) > before

                # 横幅：固定、滚动、7 位置之一
                for mode, pos in (("static", "top"), ("marquee", "bottom"), ("static", "center")):
                    await ws.send_json({"type": "overlay", "text": "今晚 8 点见", "mode": mode, "pos": pos, "template": "cyber_blue"})
                    ok = await drain_until({"overlay"})
                    assert ok, f"横幅 {mode}/{pos} 未收到回执"

                # 角落气泡（含模板/图标/透明度/声音参数透传）
                await ws.send_json({"type": "popup", "text": "提醒溪溪喝水", "template": "neon_pink", "pos": "bottom-left", "icon": "💬", "alpha": 0.88})
                assert await drain_until({"popup"}), "气泡未收到回执"

                # 一键清屏
                await ws.send_json({"type": "notice_clear", "kind": "all"})
                assert await drain_until({"notice"}), "清空浮窗未收到回执"

                # TTS 与闹钟（demo 环境无语音引擎也可能返回已尝试/失败文本，关键是收到回执且进程不死）
                await ws.send_json({"type": "tts", "text": "测试语音"})
                assert await drain_until({"tts"}), "TTS 未收到回执"
                await ws.send_json({"type": "alarm", "delay": 600, "text": "休息提醒"})
                assert await drain_until({"alarm"}), "闹钟未收到回执"
                await ws.send_json({"type": "alarm_cancel"})
                assert await drain_until({"alarm"}), "取消闹钟未收到回执"

                # 手机发聊天消息（demo 不弹窗但记录历史） + 拉取聊天历史
                await ws.send_json({"type": "chat", "text": "今晚一起看电影吗", "nick": "手机"})
                await asyncio.sleep(0.3)
                await ws.send_json({"type": "chat_history"})
                ok = await drain_until({"chat_history"}, timeout_s=3.0)
                assert ok, "chat_history 未收到历史包"

        assert not texts, f"后端不应推送遮挡画面的中央 toast 气泡: {texts}"

    with demo_server(lan_copy) as (port, token):
        # 从 demo_server 内部取进程不可达，这里直接通过再确认服务仍响应 HTTP 判断进程未崩溃
        asyncio.run(_run(port, token))
        import urllib.request
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health?token={token}", timeout=3) as r:
            health = json.loads(r.read().decode("utf-8"))
        assert health.get("ok") is True and health.get("agents", 0) >= 1
