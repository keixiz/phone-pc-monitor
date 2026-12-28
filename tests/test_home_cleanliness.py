"""首页整洁与关闭触控免打扰测试（v4.17）：

1. 关闭触控（切到 off 档、底部拇指栏切关、关闭后手指触碰画面）均不弹中央 toast 气泡遮挡画面；
2. 首页画质选择面板支持折叠且默认收起，保留实时参数摘要与编码小徽标，所有原始控件 id 完整保留。
"""
import json
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
HTML = (REPO / "lan" / "static" / "index.html").read_text(encoding="utf-8")


def test_switching_touch_mode_does_not_pop_center_toast():
    start = HTML.index("function setMode(mode, silent) {")
    end = HTML.index("function cycleMode()", start)
    body = HTML[start:end]
    assert "toast(" not in body, "setMode 内不应再调用中央 toast 气泡"
    assert "mode !== 'off'" in body, "关闭触控时也不触发震动提示"
    assert "'触控已关 · 仅观看'" not in HTML, "关闭触控不应再出现任何文字提示"
    assert "#touch-off-badge { display: none !important; }" in HTML


def test_touching_screen_while_touch_disabled_does_not_pop_toast():
    start = HTML.index("function notifyTouchBlocked() {")
    end = HTML.index("function setMode(", start)
    body = HTML[start:end]
    assert "toast(" not in body, "关闭触控后触碰屏幕不应弹气泡遮挡画面"


def test_quality_panel_collapsible_default_collapsed_and_preserves_all_controls():
    assert HTML.count('id="q2-collapse-btn"') == 1
    assert HTML.count('id="q2-collapsed-codec"') == 1
    assert "#q2-quality-card.q2-collapsed > #q2-seg-host" in HTML
    assert "#q2-quality-card.q2-collapsed > .q2-qm-ops" in HTML
    assert "var savedOpen = false;" in HTML
    assert 'id="q2-collapse-label"' in HTML
    assert "pcm_q2_panel_open" in HTML
    # 所有原始画质控件 DOM 必须原样保留，确保 quality2.js / h264player.js 绑定不受影响
    for cid in ("q2-seg-host", "q2-adaptive-sw", "q2-hud-sw", "q2-reset-btn", "qm-now", "q2-summary-main", "q2-down-badge"):
        assert HTML.count(f'id="{cid}"') == 1, cid


def test_ws_vdisplay_status_query_and_touch_off_send_no_toast_push(lan_copy):
    """真起 --demo 进程连 WS：查询虚拟屏状态、发送关闭触控时的 release:all 均不推 toast 气泡，

    且 vdisplay_status 依然正常回 vdisplay_state 供前端刷新插槽/倒计时。
    """
    import asyncio
    import os
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from test_smoke_demo import demo_server  # noqa: E402

    async def _run(port, token):
        import aiohttp
        texts = []
        got_state = False
        async with aiohttp.ClientSession() as s:
            async with s.ws_connect(
                    "ws://127.0.0.1:%s/ws?role=viewer&token=%s" % (port, token)) as ws:
                # 连续多次模拟前端初始化与定时轮询查询
                for _ in range(3):
                    await ws.send_str('{"type":"vdisplay_status"}')
                    await ws.send_str('{"type":"mouse","release":"all"}')
                deadline = asyncio.get_event_loop().time() + 2.5
                while asyncio.get_event_loop().time() < deadline:
                    left = max(0.05, deadline - asyncio.get_event_loop().time())
                    try:
                        msg = await asyncio.wait_for(ws.receive(), timeout=left)
                    except asyncio.TimeoutError:
                        break
                    if msg.type == aiohttp.WSMsgType.TEXT:
                        try:
                            d = json.loads(msg.data)
                        except Exception:
                            continue
                        if d.get("type") == "vdisplay_state":
                            got_state = True
                        if d.get("type") == "toast":
                            texts.append(d.get("text"))
        assert got_state, "vdisplay_status 查询应正常返回 vdisplay_state 供前端渲染"
        assert not texts, "只读状态查询或关闭触控 release:all 不应推送 toast 气泡: %r" % texts

    with demo_server(lan_copy) as (port, token):
        asyncio.run(_run(port, token))
