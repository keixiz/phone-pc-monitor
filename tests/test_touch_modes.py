"""v4.14 触控三档模式与摄像头画面禁触控回归测试。"""
import asyncio
import pathlib
import re

REPO = pathlib.Path(__file__).resolve().parents[1]


def test_dispatch_blocks_mouse_in_camera_source(mon, monkeypatch):
    seen = []
    released = []
    monkeypatch.setattr(mon, "do_mouse", lambda d: seen.append(d))
    monkeypatch.setattr(mon, "release_all", lambda: released.append(1) or ["left"])

    async def run():
        state_cam = {"source": "camera"}
        # 摄像头画面下：移动、点击、滚动、按下全部被拦截，不进入 do_mouse
        for msg in (
            {"type": "mouse", "x": 100, "y": 200, "click": "left"},
            {"type": "mouse", "dx": 10, "dy": -5},
            {"type": "mouse", "btn": "left", "action": "down"},
            {"type": "mouse", "btn": "left", "action": "up"},
            {"type": "mouse", "scroll": [0, 3]},
        ):
            await mon.dispatch(None, state_cam, None, None, msg)
        assert seen == []

        # 但 release:"all" 放行，保证切源前按住的键能松开
        await mon.dispatch(None, state_cam, None, None, {"type": "mouse", "release": "all"})
        assert released == [1]

        # 屏幕画面下：鼠标指令正常透传到 do_mouse
        await mon.dispatch(None, {"source": "screen"}, None, None, {"type": "mouse", "dx": 3, "dy": 4})
        assert len(seen) == 1 and seen[0]["dx"] == 3

    asyncio.run(run())


def test_app_version_is_414():
    src = (REPO / "lan" / "monitor-lan.py").read_text(encoding="utf-8")
    assert 'APP_VERSION = "4.18"' in src


def test_frontend_three_modes_and_no_legacy_tp_down():
    html = (REPO / "lan" / "static" / "index.html").read_text(encoding="utf-8")
    # 分段按钮三档齐全
    assert 'data-mode="touchpad"' in html
    assert 'data-mode="direct"' in html
    assert 'data-mode="off"' in html
    # 提示徽标与开关接口存在
    assert 'id="touch-off-badge"' in html
    assert "window.__pcmToggleTouch" in html
    assert "window.__pcmSetViewSource" in html
    assert "function canSendMouse()" in html

    # 旧 merge.py 补丁造成的「触控板一碰屏幕就发 left down」标识 gs.downSent 必须彻底消失
    assert "gs.downSent" not in html
    assert "gs.rightDown" not in html

    # pointerdown 手势函数体内：按下阶段只允许直触发纯定位 x/y，绝不能在按下时发 btn:left action:down
    pd_start = html.index("img.addEventListener('pointerdown', function (e) {")
    pm_start = html.index("img.addEventListener('pointermove', function (e) {")
    pd_body = html[pd_start:pm_start]
    assert "action: 'down'" not in pd_body, "pointerdown 阶段不应立即按下鼠标左键（会导致触控板变拖拽/长按误触左键）"
