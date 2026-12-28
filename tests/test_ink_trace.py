"""书写痕迹记录与回放 + v4.18 首页精简/存图修复测试。

覆盖：
1. 彩色笔迹差分（按 RGB 最大通道差）与脏矩形分簇（邻近合并、远端分离）；
2. 慢速细微书写「参考帧不更新」不漏笔，PNG 补丁回放像素级精确还原；
3. 静止画面零事件、全屏变化自动整帧 JPEG、关键帧随机乱序跳转一致性；
4. 会话列表、路径穿越防护、录制中禁删、离线自包含 HTML 导出；
5. CI/本地 PyInstaller hidden-import 与 exe 自检契约；
6. 真起 --demo 子进程端到端（WS 录停 + ink_state 到达 + 全程零 toast + HTTP 鉴权/元数据/图片/HTML/删除）；
7. 首页存图按钮真实绑定、破图与「实时画面」根除、关闭触控零提示、画质文案精简。
"""
import io
import json
import os
import sys
import time
import zipfile
from pathlib import Path

import pytest
from PIL import Image, ImageChops, ImageDraw

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "lan"))

import ink_trace as it_mod  # noqa: E402

HTML = (REPO / "lan" / "static" / "index.html").read_text(encoding="utf-8")


# --------------------------------------------------------------------- 辅助重放

def _load_im(zf, name, cache):
    if name not in cache:
        cache[name] = Image.open(io.BytesIO(zf.read(name))).convert("RGB").copy()
    return cache[name]


def replay_ink_at(zf, manifest, events, target_ms, start_from_keyframe=True):
    """用与前端一致的规则重建 target_ms 时刻的画面（先找最近 keyframe，否则从底图起贴补丁）。"""
    w, h = manifest["width"], manifest["height"]
    cache = {}
    k_idx = -1
    if start_from_keyframe:
        for i, ev in enumerate(events):
            if ev["t"] <= target_ms and ev.get("keyframe"):
                k_idx = i
    if k_idx >= 0:
        canvas = _load_im(zf, events[k_idx]["keyframe"], cache).copy().resize((w, h))
        start = k_idx + 1
    else:
        canvas = _load_im(zf, manifest["base_file"], cache).resize((w, h))
        start = 0
    for ev in events[start:]:
        if ev["t"] > target_ms:
            break
        if ev.get("keyframe"):
            canvas = _load_im(zf, ev["keyframe"], cache).copy().resize((w, h))
            continue
        for it in ev.get("items", []):
            key, x, y, rw, rh = it
            patch = _load_im(zf, key, cache)
            canvas.paste(patch, (x, y))
    return canvas


# --------------------------------------------------------------------- 1. 差分算法


def test_diff_mask_captures_saturated_color_strokes():
    bg = Image.new("RGB", (400, 300), (40, 20, 20))
    fg = bg.copy()
    d = ImageDraw.Draw(fg)
    d.line([(50, 50), (90, 90)], fill=(170, 25, 25), width=3)  # 亮度变化小、R通道变化大
    mask = it_mod.compute_diff_mask(bg, fg, threshold=30)
    assert mask.getbbox() is not None, "纯红笔迹不应被灰度亮度加权漏掉"
    rects = it_mod.find_dirty_rects(mask, cell_size=32)
    assert len(rects) == 1
    area = sum(r[2] * r[3] for r in rects)
    assert area < 0.08 * 400 * 300, "局部笔画补丁面积应远小于全屏"


def test_dirty_rects_merge_nearby_and_separate_distant():
    mask = Image.new("L", (640, 400), 0)
    d = ImageDraw.Draw(mask)
    # 左上一片连续笔画（跨几个相邻格，应合并成少量块）
    d.rectangle([10, 10, 85, 40], fill=255)
    # 右下角孤立一点（距离很远，绝不能和左上塞进同一个大框）
    d.rectangle([600, 360, 612, 372], fill=255)
    rects = it_mod.find_dirty_rects(mask, cell_size=32, merge_gap=1)
    assert len(rects) == 2, f"期望分成 2 个独立区域，实际 {rects}"
    total = sum(r[2] * r[3] for r in rects)
    assert total < 0.15 * 640 * 400, "脏矩形总面积不应把中间空白算进去"


# --------------------------------------------------------------------- 2. 录制会话


def test_static_screen_produces_zero_events_and_valid_package(tmp_path):
    def grabber():
        return Image.new("RGB", (640, 360), (245, 245, 242))

    sess = it_mod.InkTraceSession(grabber, str(tmp_path), fps=25, max_dim=640)
    ok, msg = sess.start()
    assert ok, msg
    time.sleep(0.35)
    ok2, info = sess.stop()
    assert ok2, info
    assert os.path.isfile(sess.final_path)
    assert info["event_count"] == 0
    assert info["size_bytes"] < 60 * 1024, "静止画面只存底图，体积应极小"

    with zipfile.ZipFile(sess.final_path) as zf:
        mf = json.loads(zf.read("manifest.json"))
        ev = json.loads(zf.read("events.json"))
        assert mf["format"] == it_mod.FORMAT_TAG
        assert ev == []
        im = replay_ink_at(zf, mf, ev, mf["duration_ms"])
        assert im.size == (640, 360)


def test_slow_faint_stroke_accumulates_without_losing_pixels(tmp_path):
    """模拟单步变化低于阈值（每步亮度仅降 6，阈值 20）的慢写，累积后必须被完整捕捉。"""
    W, H = 640, 400
    canvas = Image.new("RGB", (W, H), (255, 255, 255))

    def grabber():
        return canvas.copy()

    sess = it_mod.InkTraceSession(grabber, str(tmp_path), fps=30, max_dim=640,
                                  threshold=20, cell_size=16, keyframe_events=500)
    ok, _ = sess.start()
    assert ok
    d = ImageDraw.Draw(canvas)
    # 模拟手写一行逐渐延伸加深的字迹：每一步只加深 6（< threshold=20）
    levels = [255, 249, 243, 237, 231, 225, 219, 213, 207, 201, 195, 189]
    for i in range(1, len(levels)):
        shade = levels[i]
        d.rectangle([40 + (i - 1) * 12, 80, 40 + i * 12 + 8, 150], fill=(shade, shade, shade))
        time.sleep(0.065)

    time.sleep(0.2)
    ok_stop, info = sess.stop()
    assert ok_stop, info
    assert info["event_count"] >= 1, "累积微弱笔迹必须被捕捉（若每帧更新参考帧会全漏）"

    with zipfile.ZipFile(sess.final_path) as zf:
        mf = json.loads(zf.read("manifest.json"))
        ev = json.loads(zf.read("events.json"))
        final_replay = replay_ink_at(zf, mf, ev, mf["duration_ms"] + 500)
        # 检查笔迹区域像素与最终画布一致（补丁为 PNG 无损；取整块均值防底图 JPEG 轻微量化）
        r1 = sum(final_replay.crop((40, 80, 200, 150)).convert("L").getdata()) / (160 * 70)
        r2 = sum(canvas.crop((40, 80, 200, 150)).convert("L").getdata()) / (160 * 70)
        assert abs(r1 - r2) <= 2.0, f"慢写笔迹未被完整还原：replay={r1:.1f} vs true={r2:.1f}"
        # 中间空白区域也应保持底图（局部补丁不会把无关区域刷坏）
        assert sum(final_replay.crop((450, 280, 600, 380)).convert("L").getdata()) / (150 * 100) > 245


def test_fullscreen_change_uses_full_frame_patch(tmp_path):
    state = {"dark": False}

    def grabber():
        return Image.new("RGB", (640, 360), (25, 28, 35) if state["dark"] else (245, 245, 245))

    sess = it_mod.InkTraceSession(grabber, str(tmp_path), fps=25, max_dim=640)
    sess.start()
    time.sleep(0.18)
    state["dark"] = True
    time.sleep(0.3)
    sess.stop()

    with zipfile.ZipFile(sess.final_path) as zf:
        mf = json.loads(zf.read("manifest.json"))
        ev = json.loads(zf.read("events.json"))
        has_full = any(
            (not e.get("keyframe")) and any(it[2] == 0 and it[3] == mf["width"] and it[4] == mf["height"] for it in e.get("items", []))
            or e.get("keyframe")
            for e in ev
        )
        assert has_full
        im = replay_ink_at(zf, mf, ev, mf["duration_ms"] + 100)
        mean_l = sum(im.convert("L").getdata()) / (im.width * im.height)
        assert mean_l < 40, "全屏变黑后末帧回放应接近全黑"


def test_keyframes_make_out_of_order_seek_pixel_identical(tmp_path):
    canvas = Image.new("RGB", (480, 320), (252, 252, 250))

    def grabber():
        return canvas.copy()

    # keyframe_events 最小为 20，设为 20 并通过足够多的笔画触发多张关键帧
    sess = it_mod.InkTraceSession(grabber, str(tmp_path), fps=30, max_dim=640,
                                  keyframe_events=20, keyframe_ms=60000)
    sess.start()
    d = ImageDraw.Draw(canvas)
    pts = []
    # 画约 75 小段连续笔迹（含长横、斜折、竖、撇捺区域），触发 >= 3 张关键帧
    segments = [
        ((60, 60), (410, 60)), ((235, 35), (235, 270)), ((70, 130), (210, 130)),
        ((205, 130), (150, 210)), ((270, 120), (400, 120)), ((275, 125), (330, 230)),
    ]
    k = 0
    for (x1, y1), (x2, y2) in segments:
        steps = 13
        for s in range(1, steps + 1):
            nx = x1 + (x2 - x1) * s / steps
            ny = y1 + (y2 - y1) * s / steps
            px = x1 + (x2 - x1) * (s - 1) / steps
            py = y1 + (y2 - y1) * (s - 1) / steps
            d.line([(px, py), (nx, ny)], fill=(30, 30, 34), width=7)
            k += 1
            time.sleep(0.028)
    time.sleep(0.12)
    sess.stop()

    with zipfile.ZipFile(sess.final_path) as zf:
        mf = json.loads(zf.read("manifest.json"))
        ev = json.loads(zf.read("events.json"))
        kf_count = sum(1 for e in ev if e.get("keyframe"))
        assert kf_count >= 2, f"长录制应自动穿插关键帧，实际 {kf_count} 张（events={len(ev)}）"

        # 乱序时间点序列：末帧 -> 开头 -> 中间偏后 -> 很靠前 -> 接近结尾
        targets = [mf["duration_ms"] + 50, 0, int(mf["duration_ms"] * 0.72),
                   int(mf["duration_ms"] * 0.15), int(mf["duration_ms"] * 0.45),
                   mf["duration_ms"] + 50]
        for t in targets:
            via_kf = replay_ink_at(zf, mf, ev, t, start_from_keyframe=True)
            from_base = replay_ink_at(zf, mf, ev, t, start_from_keyframe=False)
            diff = ImageChops.difference(via_kf, from_base).convert("L")
            max_diff = max(diff.getdata())
            assert max_diff == 0, f"t={t} 处关键帧跳转变了像素：max_diff={max_diff}"


def test_session_self_test_helper_passes(tmp_path):
    assert it_mod.run_self_test(str(tmp_path)) is True


# --------------------------------------------------------------------- 3. 列表 / 安全 / 导出


def _write_fake_ink(path, cid, created, duration_ms=1200):
    base = Image.new("RGB", (320, 200), (255, 255, 255))
    patch = Image.new("RGB", (30, 20), (20, 20, 20))
    buf_b = io.BytesIO()
    base.save(buf_b, "JPEG", quality=88)
    buf_p = io.BytesIO()
    patch.save(buf_p, "PNG")
    mf = {
        "format": it_mod.FORMAT_TAG, "version": 1, "id": cid, "created_at": created,
        "width": 320, "height": 200, "duration_ms": duration_ms, "event_count": 1,
        "base_file": "base.jpg",
    }
    ev = [{"t": 300, "items": [["patches/p0.png", 50, 60, 30, 20]]}]
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("manifest.json", json.dumps(mf).encode("utf-8"))
        zf.writestr("events.json", json.dumps(ev).encode("utf-8"))
        zf.writestr("base.jpg", buf_b.getvalue())
        zf.writestr("patches/p0.png", buf_p.getvalue())


def test_list_meta_images_html_export_and_path_safety(tmp_path):
    _write_fake_ink(tmp_path / "ink_20261228_120000_aaaa.ink", "ink_20261228_120000_aaaa", "2026-12-28 12:00:00")
    _write_fake_ink(tmp_path / "ink_20261228_130000_bbbb.ink", "ink_20261228_130000_bbbb", "2026-12-28 13:00:00")
    # 放一个非 .ink 垃圾文件应被忽略
    (tmp_path / "junk.txt").write_text("hi")

    lst = it_mod.list_sessions(str(tmp_path))
    assert len(lst) == 2
    assert lst[0]["id"] == "ink_20261228_130000_bbbb", "应按创建时间倒序"
    assert lst[0]["duration_ms"] == 1200 and lst[0]["size_bytes"] > 0

    p = str(tmp_path / "ink_20261228_120000_aaaa.ink")
    meta = it_mod.read_meta(p)
    assert meta["width"] == 320 and meta["event_count"] == 1 and len(meta["events"]) == 1

    imgs = it_mod.read_images_b64(p, ["patches/p0.png", "../manifest.json", "/etc/passwd", "missing.png"])
    assert list(imgs.keys()) == ["patches/p0.png"], "目录穿越与不存在文件应被过滤"
    assert imgs["patches/p0.png"].startswith("data:image/png;base64,")

    html = it_mod.build_standalone_html(p)
    assert "<canvas" in html and 'id="seek"' in html and "data:image/" in html
    assert "<script src=" not in html and "http://" not in html and "https://" not in html, "导出 HTML 必须完全离线自包含"

    assert it_mod.safe_session_id("../abc") is None
    assert it_mod.safe_session_id("a/b") is None
    assert it_mod.safe_session_id("") is None
    assert it_mod.safe_session_id('ink_1"onload=') is None


def test_manager_protects_active_recording_from_delete(tmp_path):
    mgr = it_mod.InkTraceManager(
        out_dir_getter=lambda: str(tmp_path),
        grabber_factory=lambda: (lambda: Image.new("RGB", (320, 200), (240, 240, 240))),
    )
    ok, st = mgr.start(fps=10, max_dim=640)
    assert ok and st["running"]
    sid = st["id"]
    ok_del, msg_del = mgr.delete(sid)
    assert not ok_del and "停止" in msg_del
    mgr.stop()
    assert not mgr.status()["running"]
    ok_del2, _ = mgr.delete(sid)
    assert ok_del2
    assert mgr.list_sessions() == []


# --------------------------------------------------------------------- 4. 打包契约与前端静态契约


def test_packaging_scripts_and_selftest_include_ink_module():
    wf = (REPO / ".github" / "workflows" / "build-windows-exe.yml").read_text(encoding="utf-8")
    bat = (REPO / "lan" / "打包exe.bat").read_text(encoding="utf-8")
    mon = (REPO / "lan" / "monitor-lan.py").read_text(encoding="utf-8")
    conftest = (REPO / "tests" / "conftest.py").read_text(encoding="utf-8")
    assert "--hidden-import ink_trace" in wf
    assert "--hidden-import ink_trace" in bat
    assert "ink_module_ok" in wf and "ink_module_ok" in mon and "run_self_test" in mon
    assert '"ink_trace.py"' in conftest
    assert '"ink_state"' in mon and '"ink_start", "ink_stop", "ink_status"' in mon


def test_frontend_v418_home_clean_and_snap_works():
    # 存图按钮绑定真实保存函数（而非空按钮转发）
    assert 'id="inkm-export"' in HTML
    assert "prevLocked && !window.__pcmInputLockPrev" in HTML
    assert "$('act-snap').onclick = function" in HTML
    assert "function saveCurrentScreenToDevice()" in HTML
    assert "cv.toBlob" in HTML
    assert 'id="act-snap-text"' in HTML

    # 破图图标与「实时画面」文字根除：空 alt + 1×1 透明占位 src + CSS 兜底
    assert '<img id="screen" alt="实时画面">' not in HTML
    assert 'alt="实时画面"' not in HTML
    assert 'id="screen" alt="" src="data:image/gif;base64,' in HTML
    assert '#screen[src=""], #screen:not([src]) { opacity: 0 !important; }' in HTML

    # 关闭触控零提示：胶囊隐藏、文案不在 JS 中
    assert "#touch-off-badge { display: none !important; }" in HTML
    assert "触控已关 · 仅观看" not in HTML
    sh_start = HTML.index("function syncTouchHint() {")
    sh_end = HTML.index("function notifyTouchBlocked()", sh_start)
    assert "remove('hidden')" not in HTML[sh_start:sh_end]

    # 首页简洁文案与去重：标题精简、无重复 stage-meta 生成、折叠文案同步
    assert 'class="section-title q2-qm-title">画质<span' in HTML
    assert 'id="q2-collapse-label"' in HTML
    assert "document.createElement('div');\n    meta.id = 'stage-meta'" not in HTML

    # 书写痕迹卡片与全屏回放器存在且 id 唯一
    for cid in ("sec-ink", "ink-toggle-btn", "ink-list", "ink-modal", "inkm-canvas",
                "inkm-seek", "inkm-play", "inkm-speed", "inkm-snap", "inkm-close"):
        assert HTML.count(f'id="{cid}"') == 1, cid
    seg = HTML[HTML.index("/* ===== p2/inktrace.js ===== */"):]
    assert "toast(" not in seg, "书写痕迹所有交互均不得弹中央 toast 气泡"


# --------------------------------------------------------------------- 5. 真子进程 E2E


def test_demo_server_ink_ws_http_e2e_zero_toast(lan_copy):
    import asyncio
    from test_smoke_demo import demo_server  # noqa: E402

    async def _run(port, token):
        import aiohttp
        toasts = []
        ink_states = []
        saved_id = None

        async with aiohttp.ClientSession() as s:
            # 未带 token 访问应返回 401
            for u in (f"/ink_list", f"/ink_meta?id=x", f"/ink_export_html?id=x"):
                async with s.get(f"http://127.0.0.1:{port}{u}") as r:
                    assert r.status == 401, f"{u} 未鉴权应返回 401，实际 {r.status}"

            async with s.ws_connect(
                    f"ws://127.0.0.1:{port}/ws?role=viewer&token={token}") as ws:
                await ws.send_str(json.dumps({"type": "ink_start", "fps": 20, "max_dim": 1280}))
                deadline = asyncio.get_event_loop().time() + 6.0
                started = False
                while asyncio.get_event_loop().time() < deadline and not started:
                    left = max(0.05, deadline - asyncio.get_event_loop().time())
                    msg = await asyncio.wait_for(ws.receive(), timeout=left)
                    if msg.type == aiohttp.WSMsgType.TEXT:
                        d = json.loads(msg.data)
                        if d.get("type") == "toast":
                            toasts.append(d.get("text"))
                        elif d.get("type") == "ink_state":
                            ink_states.append(d)
                            if d.get("running"):
                                started = True
                assert started, f"ink_start 未进入记录状态：{ink_states[-2:]}"
                nonlocal_saved = [x for x in ink_states if x.get("running")][-1].get("id")

                # 录制约 1.2 秒让 demo 画面产生变化事件，期间查询静默状态
                t_end = asyncio.get_event_loop().time() + 1.2
                await ws.send_str(json.dumps({"type": "ink_status"}))
                while asyncio.get_event_loop().time() < t_end:
                    try:
                        msg = await asyncio.wait_for(ws.receive(), timeout=max(0.05, t_end - asyncio.get_event_loop().time()))
                    except asyncio.TimeoutError:
                        break
                    if msg.type == aiohttp.WSMsgType.TEXT:
                        d = json.loads(msg.data)
                        if d.get("type") == "toast":
                            toasts.append(d.get("text"))
                        elif d.get("type") == "ink_state":
                            ink_states.append(d)

                await ws.send_str(json.dumps({"type": "ink_stop"}))
                deadline = asyncio.get_event_loop().time() + 8.0
                stopped = False
                while asyncio.get_event_loop().time() < deadline and not stopped:
                    left = max(0.05, deadline - asyncio.get_event_loop().time())
                    try:
                        msg = await asyncio.wait_for(ws.receive(), timeout=left)
                    except asyncio.TimeoutError:
                        break
                    if msg.type == aiohttp.WSMsgType.TEXT:
                        d = json.loads(msg.data)
                        if d.get("type") == "toast":
                            toasts.append(d.get("text"))
                        elif d.get("type") == "ink_state":
                            ink_states.append(d)
                            if not d.get("running"):
                                stopped = True
                                if d.get("last_saved"):
                                    nonlocal_saved = d["last_saved"].get("id") or nonlocal_saved
                assert stopped, "ink_stop 后应收到 running=False 的 ink_state"
                saved_id = nonlocal_saved

            assert saved_id, "停止后应产生会话 id"
            assert not toasts, f"书写痕迹全流程不得推送 toast 气泡: {toasts}"

            base = f"http://127.0.0.1:{port}"
            async with s.get(f"{base}/ink_list?token={token}") as r:
                assert r.status == 200
                lj = await r.json()
            ids = [x["id"] for x in lj["sessions"]]
            assert saved_id in ids, f"列表应包含刚保存的会话 {saved_id}，实际 {ids}"

            async with s.get(f"{base}/ink_meta?token={token}&id={saved_id}") as r:
                assert r.status == 200
                meta = await r.json()
            assert meta["width"] > 0 and meta["height"] > 0
            assert meta["event_count"] >= 1, "demo 画面有动态元素，录制应至少产生 1 个变化事件"

            files = []
            for ev in meta["events"][:6]:
                if ev.get("keyframe"):
                    files.append(ev["keyframe"])
                for it in ev.get("items", []):
                    files.append(it[0])
            async with s.post(f"{base}/ink_images?token={token}",
                              json={"id": saved_id, "files": files[:10]}) as r:
                assert r.status == 200
                ij = await r.json()
            assert ij["images"], "应按需返回补丁图片 dataURL"
            assert all(v.startswith("data:image/") for v in ij["images"].values())

            async with s.get(f"{base}/ink_export_html?token={token}&id={saved_id}") as r:
                assert r.status == 200
                assert "text/html" in r.headers.get("Content-Type", "")
                html = await r.text()
            assert "<canvas" in html and "data:image/" in html

            async with s.post(f"{base}/ink_delete?token={token}",
                              json={"id": saved_id}) as r:
                assert r.status == 200
                dj = await r.json()
            assert dj.get("ok") is True

    with demo_server(lan_copy) as (port, token):
        asyncio.run(_run(port, token))
