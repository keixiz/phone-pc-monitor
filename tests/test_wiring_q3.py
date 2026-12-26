"""第三批主程序接线综合测试：四维画质 / 推流节奏 / 音频压缩门控 / 有声录屏 / 发现与快捷键。

运行方式：普通同步 test 函数内 asyncio.run(...)，不依赖 pytest-asyncio。
注意 mon 是 session 级共享模块，所有改动全局状态处必须 try/finally 恢复干净。
"""
import asyncio
import base64
import io
import json
import os
import queue as pyqueue
import shutil
import struct
import subprocess
import sys
import time
import types

import pytest
from PIL import Image, JpegImagePlugin


class _FakeLink:
    def __init__(self):
        self.sent = []
        self.frames = []

    async def agent_send_json(self, obj):
        self.sent.append(obj)

    async def agent_send_frame(self, header, data, important=False):
        self.frames.append((time.monotonic(), header, data))

    def types(self, t):
        return [m for m in self.sent if isinstance(m, dict) and m.get("type") == t]

    def last_type(self, t):
        items = self.types(t)
        return items[-1] if items else None


@pytest.fixture
def clean_qeng(mon, tmp_path, monkeypatch):
    """隔离四维引擎全局状态，测试后完整还原。"""
    monkeypatch.setattr(mon, "CFG", dict(mon.CFG))  # 本测试内浅拷贝 CFG，改动不串其它测试
    monkeypatch.setitem(mon.CFG, "demo", True)
    monkeypatch.setattr(mon, "_QENG", {
        "v2": False, "choice": None,
        "fit_w": 0, "fit_h": 0, "fit_hz": 0,
        "target_w": 0, "target_h": 0, "target_fps": 0, "max_kbps": 0,
        "level": 0, "steps_total": 1, "downgraded": False, "reason": "steady",
        "last_link_kb": 0.0, "last_rtt": 0.0, "last_step_ts": 0.0,
        "native_cache": (0, 0, 0.0), "host_hz_cache": (0, 0.0),
        "stepper": None, "limiter": None, "prefs": None,
        "device_key": "", "quality_gen": 0,
    })
    # prefs 指向临时目录，避免污染真实质量偏好文件
    qp = mon._ext_mod("quality_presets")
    store = qp.QualityPrefsStore(str(tmp_path / "quality_prefs.json"))
    monkeypatch.setattr(mon, "_qprefs", lambda: store)
    old_stream = dict(mon.STREAM)
    yield mon
    mon.STREAM.clear()
    mon.STREAM.update(old_stream)


def test_quality_set_query_incremental_and_subsampling(clean_qeng):
    mon = clean_qeng

    async def run():
        link = _FakeLink()
        state = mon.new_stream_state()
        await mon.dispatch(link, state, None, None, {
            "type": "quality_set", "res": 1080, "fps": 60, "mbps": 20, "yuv444": True,
            "fit_w": 1170, "fit_h": 2532, "fit_hz": 120, "device": "TEST-PC", "save": True,
        })
        qs = link.last_type("quality_state")
        assert qs is not None
        assert qs["choice"] == {"res": 1080, "fps": 60, "mbps": 20, "yuv444": True}
        # 短边=1080，宽高偶数，不超过原生 2560×1440
        assert min(qs["target_w"], qs["target_h"]) == 1080
        assert qs["target_w"] % 2 == 0 and qs["target_h"] % 2 == 0
        assert qs["target_fps"] == 60 and qs["max_kbps"] == 20000
        assert qs["yuv444"] is True and qs["can444"] is True and qs["subsampling"] == 0
        assert mon.STREAM["subsampling"] == 0 and mon.STREAM["target_h"] == 1080

        # 增量修改 fps/mbps，不影响 res 与 yuv444
        await mon.dispatch(link, state, None, None, {
            "type": "quality_set", "fps": 0, "mbps": 0, "device": "TEST-PC",
        })
        qs2 = link.last_type("quality_state")
        assert qs2["choice"]["res"] == 1080 and qs2["choice"]["yuv444"] is True
        assert qs2["choice"]["fps"] == 0 and qs2["auto_fps"] is True and qs2["auto_res"] is False
        assert qs2["choice"]["mbps"] == 0 and qs2["max_kbps"] > 2000

        # quality_query 主动查询一致
        link.sent.clear()
        await mon.dispatch(link, state, None, None, {"type": "quality_query"})
        assert link.last_type("quality_state")["choice"]["res"] == 1080

        # 按设备记忆持久化恢复：清空内存 choice 后模拟另一设备查不到、原设备能恢复
        assert mon._qprefs().get("TEST-PC") == qs2["choice"]
        mon._QENG["choice"] = None
        mon.handle_quality_query(state, {"device": "ANOTHER-PC"})
        # ANOTHER-PC 没有记忆，用默认 CFG quality（默认全 auto）
        assert mon._QENG["choice"]["fps"] == 0

    asyncio.run(run())


def test_quality_weak_network_feedback_downgrades_only_auto(clean_qeng):
    mon = clean_qeng
    state = mon.new_stream_state()
    mon.apply_quality_set(state, {
        "res": "auto", "fps": "0" if False else 0, "mbps": 0,
        "fit_w": 2560, "fit_h": 1440, "fit_hz": 60, "save": False,
    })
    # 人为连续喂入「链路码率不足」反馈并拨动内部时间戳模拟持续 3s 以上
    for _ in range(2):
        mon._QENG["stepper"]._last_ts = time.monotonic() - 3.2
        mon._qeng_on_feedback(state, {"rtt": 900, "kbps": 300, "recv_fps": 10})
    qs = mon.build_quality_state(state)
    assert qs["downgraded"] is True and qs["level"] > 0 and qs["hint"]
    # 用户手动锁定 1080p + 60fps 后，阶梯只有一档，弱网也不降手动锁定的项
    mon.apply_quality_set(state, {"res": 1080, "fps": 60, "save": False})
    for _ in range(3):
        mon._QENG["stepper"]._last_ts = time.monotonic() - 4.0
        mon._qeng_on_feedback(state, {"rtt": 950, "kbps": 200, "recv_fps": 5})
    qs2 = mon.build_quality_state(state)
    assert qs2["level"] == 0 and qs2["target_fps"] == 60
    assert min(qs2["target_w"], qs2["target_h"]) == 1080


def test_legacy_stream_mode_still_compatible_after_v2(clean_qeng):
    mon = clean_qeng
    link = _FakeLink()

    async def run():
        state = mon.new_stream_state()
        await mon.dispatch(link, state, None, None, {"type": "quality_set", "res": 1080, "fps": 60})
        assert mon._QENG["v2"] is True and mon.STREAM["target_h"] == 1080
        # 旧客户端发 stream_mode 平滑回退到三档兼容模式
        await mon.dispatch(link, state, None, None, {"type": "stream_mode", "mode": "saver"})
        assert mon._QENG["v2"] is False
        assert mon.STREAM["target_w"] == 0 and mon.STREAM["target_h"] == 0
        assert mon.STREAM["quality"] == mon.STREAM_MODES["saver"]["quality"]
        assert link.last_type("quality_state") is not None

    asyncio.run(run())


def test_demo_grabber_resolution_and_real_jpeg_chroma(clean_qeng):
    mon = clean_qeng
    state = mon.new_stream_state()
    # 未开 v2 时旧默认保持 1280×720
    assert Image.open(io.BytesIO(mon.make_demo_grabber()())).size == (1280, 720)

    # v2 下 720p 短边 + 4:2:0（subsampling=2）
    mon.apply_quality_set(state, {"res": 720, "fps": 30, "yuv444": False, "save": False})
    jpg420 = mon.make_demo_grabber()()
    im420 = Image.open(io.BytesIO(jpg420))
    assert im420.size == (1280, 720)
    assert JpegImagePlugin.get_sampling(im420) == 2  # Pillow: 2 = 4:2:0

    # 1080p 短边 + 4:4:4（subsampling=0）
    mon.apply_quality_set(state, {"res": 1080, "yuv444": True, "save": False})
    jpg444 = mon.make_demo_grabber()()
    im444 = Image.open(io.BytesIO(jpg444))
    assert im444.size == (1920, 1080)
    assert JpegImagePlugin.get_sampling(im444) == 0  # Pillow: 0 = 4:4:4


def test_stream_period_compensation_no_fps_loss_and_skip_no_double_sleep(clean_qeng, monkeypatch):
    mon = clean_qeng
    monkeypatch.setattr(mon, "_ensure_clip_poll_task", lambda link: None)
    # 预造一张合法 JPEG 供 grab 返回
    im = Image.new("RGB", (320, 180), (40, 60, 90))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=70)
    jpg_bytes = buf.getvalue()

    async def run_high_fps():
        link = _FakeLink()
        state = mon.new_stream_state()
        state["stream_fps"] = 30
        state["stream_on"] = True
        state["source"] = "screen"
        monkeypatch.setitem(mon.CFG, "skip_still_frames", False)

        def slow_grab():
            time.sleep(0.015)  # 模拟采集+编码耗时 15ms（若末尾睡满 33.3ms 只能跑 ~20fps）
            return jpg_bytes

        t = asyncio.create_task(mon.stream(link, state, slow_grab, None))
        try:
            await asyncio.sleep(0.85)
        finally:
            t.cancel()
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass
        # 0.85s * 30fps ≈ 25.5 帧；旧双睡只能 ~17 帧，周期补偿后应 >= 22 帧
        assert len(link.frames) >= 22, "周期补偿后 0.85s 仅发出 %d 帧（存在双睡掉帧）" % len(link.frames)

    async def run_skip():
        link = _FakeLink()
        state = mon.new_stream_state()
        state["stream_fps"] = 20
        state["stream_on"] = True
        state["source"] = "screen"
        monkeypatch.setitem(mon.CFG, "skip_still_frames", True)
        monkeypatch.setitem(mon.CFG, "frame_keepalive_seconds", 10.0)
        n_calls = {"n": 0}

        def static_grab():
            n_calls["n"] += 1
            time.sleep(0.002)
            return jpg_bytes

        t = asyncio.create_task(mon.stream(link, state, static_grab, None))
        try:
            await asyncio.sleep(0.6)
        finally:
            t.cancel()
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass
        # 静止画面只发首帧（或极少数首帧），其余被跳过；且循环按 20Hz 轮询而非死循环空转
        assert len(link.frames) <= 2, "静止画面未正确跳帧: %d 帧" % len(link.frames)
        assert 3 <= n_calls["n"] <= 20, "跳帧轮询频率异常（疑似未 sleep 空转）: %d 次" % n_calls["n"]

    asyncio.run(run_high_fps())
    asyncio.run(run_skip())


def _pcm_sine(sr=48000, ch=2, ms=100, amp=9000):
    import math
    n = int(sr * ms / 1000)
    out = bytearray()
    for i in range(n):
        v = int(amp * math.sin(2 * math.pi * 300.0 * (i / float(sr))))
        for _ in range(ch):
            out += struct.pack("<h", v)
    return bytes(out)


def test_loopback_sender_adpcm_pcm_modes_and_silence_gate(clean_qeng, monkeypatch):
    mon = clean_qeng
    ac = mon._ext_mod("audio_codec")

    async def collect_for(seconds):
        out = []

        async def fake_send(_link, obj):
            out.append(obj)

        monkeypatch.setattr(mon, "link_send", fake_send)
        t = asyncio.create_task(mon._loopback_sender(object()))
        try:
            await asyncio.sleep(seconds)
        finally:
            t.cancel()
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass
        return out

    lb = mon._LOOPBACK
    old_lb = dict(lb)
    try:
        # 1) 省流模式 (24kHz 单声道) + ADPCM 压缩：100ms 输入应为 2400 样本 -> 4 + 1200 = 1204 字节
        lb.update({"on": True, "status": "on", "mode": "saver", "compress": True, "gate": True,
                   "silent": False, "queue": pyqueue.Queue(maxsize=50)})
        lb["queue"].put(_pcm_sine(48000, 2, 100))
        msgs = asyncio.run(collect_for(0.2))
        chunks = [m for m in msgs if m.get("type") == "audio_chunk"]
        assert chunks, "未收到 audio_chunk"
        m0 = chunks[0]
        assert m0["codec"] == "ima_adpcm" and m0["sr"] == 24000 and m0["ch"] == 1
        pkt = base64.b64decode(m0["data"])
        assert len(pkt) == 1204, "ADPCM 包长 %d != 1204（4:1 压缩不成立）" % len(pkt)
        assert len(ac.decode_adpcm(pkt)) == 4800  # 解码后 2400 int16 样本 = 4800 字节

        # 2) 关闭压缩 -> PCM 模式，saver 仍 24kHz 单声道（4800 字节/100ms）
        lb["queue"] = pyqueue.Queue(maxsize=50)
        lb.update({"compress": False, "mode": "saver"})
        lb["queue"].put(_pcm_sine(48000, 2, 100))
        msgs2 = asyncio.run(collect_for(0.2))
        pcm_chunks = [m for m in msgs2 if m.get("type") == "audio_chunk"]
        assert pcm_chunks and pcm_chunks[0]["codec"] == "pcm"
        assert pcm_chunks[0]["sr"] == 24000 and pcm_chunks[0]["ch"] == 1
        assert len(base64.b64decode(pcm_chunks[0]["data"])) == 4800

        # 3) 静音门控：持续静音 >0.4s 后停发 audio_chunk（silent=True），恢复有声第一包 resync=True
        async def gate_scenario():
            out = []

            async def fake_send2(_link, obj):
                out.append((time.monotonic(), obj))

            monkeypatch.setattr(mon, "link_send", fake_send2)
            lb["queue"] = pyqueue.Queue(maxsize=50)
            lb.update({"on": True, "status": "on", "compress": True, "gate": True, "mode": "standard"})
            lb["queue"].put(_pcm_sine())  # 先发一块有声
            task = asyncio.create_task(mon._loopback_sender(object()))
            try:
                t0 = time.monotonic()
                # 连续 0.7s 每 60ms 喂静音块（48k/2ch）
                silence = b"\x00" * (4800 * 4)
                while time.monotonic() - t0 < 0.7:
                    lb["queue"].put(silence)
                    await asyncio.sleep(0.06)
                t_sil = time.monotonic()
                # 静音期再观察 0.25s，不应再有任何新 audio_chunk 发出
                before = len([1 for ts, o in out if o.get("type") == "audio_chunk" and ts >= t_sil])
                await asyncio.sleep(0.25)
                during = [o for ts, o in out if ts >= t_sil]
                assert not [o for o in during if o.get("type") == "audio_chunk"], "静音门控期间仍在发音频包"
                assert mon._LOOPBACK["silent"] is True
                # 恢复有声：第一包 resync 必须为 True
                out.clear()
                lb["queue"].put(_pcm_sine())
                await asyncio.sleep(0.2)
            finally:
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
            return out

        out3 = asyncio.run(gate_scenario())
        resume_chunks = [o for _, o in out3 if o.get("type") == "audio_chunk"]
        assert resume_chunks and resume_chunks[0]["resync"] is True
    finally:
        lb.clear()
        lb.update(old_lb)
        lb["on"] = False
        lb["silent"] = False


def test_recording_with_audio_ffmpeg_mux_real_mp4(clean_qeng, tmp_path):
    mon = clean_qeng
    if not mon._find_ffmpeg() or not shutil.which("ffprobe"):
        pytest.skip("当前环境无 ffmpeg/ffprobe")
    try:
        import cv2  # noqa: F401
    except ImportError:
        pytest.skip("当前环境无 cv2")

    rec = mon.RECORDER
    if rec.recording:
        rec.stop()
    old_dir = mon.CFG.get("recordings_dir")
    monkeypatch_rec_dir = str(tmp_path)
    mon.CFG["recordings_dir"] = monkeypatch_rec_dir
    grab = mon.make_demo_grabber()
    try:
        # A. with_audio=True（demo 非 win32 自动合成测试音轨，走真实 ffmpeg 合成 AAC 到 mp4）
        ok, msg = rec.start(20, with_audio=True)
        assert ok is True and rec.status()["with_audio"] is True
        end = time.time() + 1.3
        while time.time() < end:
            rec.feed(grab())
            time.sleep(0.04)
        ok, msg = rec.stop()
        st = rec.status()
        assert st["recording"] is False and st["frames"] > 5
        assert st["with_audio"] is True, "录屏未带音轨: %s" % st
        assert "已混入" in st["audio_note"], st["audio_note"]

        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name",
             "-of", "json", rec.path], capture_output=True, text=True, timeout=30)
        info = json.loads(probe.stdout)
        kinds = {s.get("codec_type") for s in info.get("streams", [])}
        acodecs = [s.get("codec_name") for s in info.get("streams", []) if s.get("codec_type") == "audio"]
        assert kinds == {"video", "audio"}, "mp4 缺少视频或音频流: %s" % info
        assert acodecs == ["aac"], "音轨编码非 AAC: %s" % acodecs
        # 临时 .pcm 已清理
        assert not list(tmp_path.glob(".rec_audio_*.pcm")), "残留临时 PCM 文件"

        # B. with_audio=False 明确无声录制
        ok2, _ = rec.start(15, with_audio=False)
        assert ok2 and rec.status()["with_audio"] is False
        end = time.time() + 0.6
        while time.time() < end:
            rec.feed(grab())
            time.sleep(0.05)
        rec.stop()
        probe2 = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "json", rec.path],
            capture_output=True, text=True, timeout=30)
        info2 = json.loads(probe2.stdout)
        assert [s["codec_type"] for s in info2["streams"]] == ["video"]
    finally:
        if rec.recording:
            rec.stop()
        mon.CFG["recordings_dir"] = old_dir


def test_lan_discover_ime_throttle_and_hotkey_dispatch(clean_qeng, monkeypatch):
    mon = clean_qeng

    async def run():
        link = _FakeLink()
        state = mon.new_stream_state()

        ld = mon._ext_mod("lan_discovery")
        orig_disc = ld.discover_lan

        async def fake_discover(**kw):
            # 确认请求里携带 token 用于 HMAC 校验，但结果报文绝不能带 token
            assert "token" in kw
            return [{"name": "PC-NB", "os": "windows", "port": 8000,
                     "version": "4.12", "ip": "192.168.1.88"}]

        ld.discover_lan = fake_discover
        try:
            await mon.dispatch(link, state, None, None, {"type": "lan_discover"})
        finally:
            ld.discover_lan = orig_disc
        res = link.last_type("lan_discover_result")
        assert res and res["error"] == "" and len(res["list"]) == 1
        assert res["list"][0]["ip"] == "192.168.1.88" and res["list"][0]["self"] is False
        assert "token" not in json.dumps(res)

        # IME ≥1s 节流缓存：1 秒内两次查询只触发一次真实系统探测
        ip = mon._ext_mod("ime_probe")
        calls = {"n": 0}

        def fake_probe():
            calls["n"] += 1
            return (True, "Edit")

        monkeypatch.setattr(ip, "probe_foreground_edit", fake_probe)
        # 把缓存时间戳清零以触发第一次
        for k in list(vars(mon)):
            if k == "_IME_CACHE":
                getattr(mon, k).update({"ts": 0.0, "in_edit": False, "window_class": ""})
        link.sent.clear()
        await mon.dispatch(link, state, None, None, {"type": "ime_query"})
        await mon.dispatch(link, state, None, None, {"type": "ime_query"})
        states = link.types("ime_state")
        assert len(states) == 2 and states[0]["in_edit"] is True and states[1]["in_edit"] is True
        assert calls["n"] == 1, "IME 探测未做 1s 节流缓存"

        # hotkey spec 解析执行组合键
        keys_got = []
        monkeypatch.setattr(mon, "do_key", lambda d: keys_got.append(d))
        await mon.dispatch(link, state, None, None, {"type": "hotkey", "spec": "Ctrl+Shift+Esc"})
        assert keys_got and keys_got[0]["key"] == "esc"
        assert set(keys_got[0]["modifiers"]) == {"ctrl", "shift"}

    asyncio.run(run())


def test_mouse_rel_falls_back_on_non_win32_and_uses_mouse_event_on_win32(mon, monkeypatch):
    class FakeM:
        def __init__(self):
            self.position = (100, 200)

        def scroll(self, *a):
            pass

        def click(self, *a):
            pass

    fake_m = FakeM()
    monkeypatch.setattr(mon, "get_mouse", lambda: fake_m)

    # Linux/macOS 下 rel=True 回退坐标累加
    monkeypatch.setattr(sys, "platform", "linux")
    mon.do_mouse({"dx": 30, "dy": -15, "rel": True})
    assert fake_m.position == (130, 185)

    # 模拟 Windows 分支：mouse_event 收到 MOUSEEVENTF_MOVE(0x0001) 与相对位移，且不改 pynput 绝对坐标
    import ctypes
    calls = []
    fake_windll = types.SimpleNamespace(user32=types.SimpleNamespace(
        mouse_event=lambda *a: calls.append(a)))
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "windll", fake_windll, raising=False)
    mon.do_mouse({"dx": 25, "dy": 40, "rel": True})
    assert len(calls) == 1 and calls[0][0] == 1 and calls[0][1] == 25 and calls[0][2] == 40
    assert fake_m.position == (130, 185)


def test_mouse_event_wiring_via_dispatch_mouse(mon):
    # dispatch 中 mouse 分支直通 do_mouse
    import asyncio
    seen = []
    orig = mon.do_mouse
    mon.do_mouse = lambda d: seen.append(d)
    try:
        asyncio.run(mon.dispatch(_FakeLink(), {}, None, None, {"type": "mouse", "dx": 5, "dy": 6, "rel": True}))
    finally:
        mon.do_mouse = orig
    assert seen and seen[0].get("rel") is True and seen[0].get("dx") == 5


def test_shaper_throttle_never_corrupts_still_hash_or_starves_frames(clean_qeng, monkeypatch):
    """复现隐藏 bug：若 shaper 拦截的帧提前提交 last_jpg_hash，拦截期内出现的静止目标帧在恢复放行后会被永久误判已发送。"""
    mon = clean_qeng
    monkeypatch.setattr(mon, "_ensure_clip_poll_task", lambda link: None)

    # 预生成 40 张内容各异的 1280x720 JPEG（底部灰度条不同 => JPEG 字节互不相同）
    imgs = []
    for i in range(40):
        im = Image.new("RGB", (640, 360), (20 + i * 5, 40, 80))
        b = io.BytesIO()
        im.save(b, "JPEG", quality=85, subsampling=0)
        imgs.append(b.getvalue())
    target_jpg = imgs[-1]
    t0 = time.monotonic()

    class WindowShaper:
        """0.6s ~ 1.25s 之间全部拦截（目标帧在 0.8s 后出现并被拦截），之后恢复放行。"""

        def allow(self, n, now, mk):
            t = now - t0
            return not (0.6 <= t <= 1.25)

        def reset(self):
            pass

    def grab_varying_then_still():
        t = time.monotonic() - t0
        if t < 0.8:
            return imgs[int(t * 120) % 39]  # 画面高速变化
        return target_jpg  # 0.8s 后停在新画面 target_jpg

    async def run():
        link = _FakeLink()
        state = mon.new_stream_state()
        state["stream_fps"] = 30
        state["stream_on"] = True
        state["source"] = "screen"
        monkeypatch.setitem(mon.CFG, "skip_still_frames", True)
        monkeypatch.setitem(mon.CFG, "frame_keepalive_seconds", 60.0)  # 拉长 keepalive，若哈希提前提交后面绝不会补发
        monkeypatch.setattr(mon, "_QENG", dict(mon._QENG, v2=True, shaper=WindowShaper(), max_kbps=100000))

        t = asyncio.create_task(mon.stream(link, state, grab_varying_then_still, None))
        try:
            await asyncio.sleep(1.7)
        finally:
            t.cancel()
            try:
                await t
            except BaseException:
                pass
        sent_jpegs = [d for _, _, d in link.frames]
        assert target_jpg in sent_jpegs, "shaper 恢复放行后仍未发出目标静止帧（被拦截帧错误提交了静态跳帧哈希）"

    asyncio.run(run())
