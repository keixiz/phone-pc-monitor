"""v4.15 H.264 视频流编码、fMP4 封装、防花屏与自动降档修复测试。

注意：本文件仅使用 Python 标准库与 pytest，顶层绝不 import av / numpy / cv2，
以便在无第三方重型依赖的 GitHub「测试」CI（仅 aiohttp / Pillow / pytest）中全绿通过。
"""
import asyncio
import time
import json
import pathlib
import struct

REPO = pathlib.Path(__file__).resolve().parents[1]


def _load_h264_pure():
    """直接按文件路径加载 h264_stream.py 顶层纯标准库部分（不触发惰性 PyAV 导入）。"""
    import importlib.util
    import sys
    p = str(REPO / "lan" / "h264_stream.py")
    name = "h264_stream_pure_test"
    spec = importlib.util.spec_from_file_location(name, p)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _iter_boxes(buf, start=0, end=None):
    if end is None:
        end = len(buf)
    out = []
    pos = start
    while pos + 8 <= end:
        size, btype = struct.unpack(">I4s", buf[pos:pos + 8])
        hdr = 8
        if size == 1:
            size = struct.unpack(">Q", buf[pos + 8:pos + 16])[0]
            hdr = 16
        elif size == 0:
            size = end - pos
        assert size >= hdr, f"非法 box 大小: {size} at {pos}"
        assert pos + size <= end, f"box {btype} 越界"
        out.append((btype.decode("latin1"), pos, size, hdr))
        pos += size
    assert pos == end, "box 拼接后未对齐末尾"
    return out


def _find_box(buf, path):
    parts = path.split(".")
    s, e = 0, len(buf)
    box = None
    for part in parts:
        found = None
        for btype, p, size, hdr in _iter_boxes(buf, s, e):
            if btype == part:
                found = (btype, p, size, hdr)
                break
        assert found is not None, f"找不到 box 路径 {path} 中的 {part}"
        _, p, size, hdr = found
        # 容器类型的内容起点（跳过 fullbox 或特定头）
        content_start = p + hdr
        if part in ("mvhd", "tkhd", "mdhd", "hdlr", "vmhd", "dref", "stts", "stsc", "stsz",
                    "stco", "trex", "tfhd", "tfdt", "trun"):
            content_start = p + hdr + 4  # version + flags
        elif part in ("stsd",):
            content_start = p + hdr + 8  # version/flags(4) + entry_count(4)
        elif part in ("avc1",):
            content_start = p + hdr + 78  # VisualSampleEntry 固定头部 78 字节后才是 avcC
        s, e = content_start, p + size
        box = (btype, p, size, hdr)
    return box, buf[s:e]


# ---------- 1. Annex-B / AVCC 纯封装 ----------

def test_split_annexb_and_avcc_filter():
    hs = _load_h264_pure()
    sps = b"\x67\x64\x00\x1f\xac\xd9\x40\x50"
    pps = b"\x68\xee\x06\xf2\xc0"
    sei = b"\x06\x05\x04hello"
    idr_slice1 = b"\x65\x88\x84\x00\x11\x00\x00\x03\x00\x22"  # 含 emulation prevention 00 00 03
    idr_slice2 = b"\x65\x99\xaa"
    aud = b"\x09\x10"
    filler = b"\x0c\x80"
    annexb = (b"\x00\x00\x00\x01" + aud + b"\x00\x00\x01" + sps + b"\x00\x00\x00\x01" + pps +
              b"\x00\x00\x00\x01" + sei + b"\x00\x00\x00\x01" + idr_slice1 +
              b"\x00\x00\x01" + idr_slice2 + b"\x00\x00\x00\x01" + filler)
    nals = hs.split_annexb(annexb)
    assert sps in nals and pps in nals and idr_slice1 in nals and idr_slice2 in nals
    # emulation prevention 内部字节不能被错误拆断
    assert any(b"\x00\x00\x03" in n for n in nals)

    es, pp = hs.extract_sps_pps(annexb)
    assert es == sps and pp == pps
    assert hs.codec_string_from_sps(sps) == "avc1.64001F"

    avcc = hs.annexb_to_avcc(annexb)
    # 解析 avcc 长度前缀列表：AUD(9) 和 filler(12) 必须被滤除
    got_nals = []
    pos = 0
    while pos + 4 <= len(avcc):
        ln = struct.unpack(">I", avcc[pos:pos + 4])[0]
        pos += 4
        assert pos + ln <= len(avcc)
        got_nals.append(avcc[pos:pos + ln])
        pos += ln
    assert pos == len(avcc)
    assert len(got_nals) == 5  # sps, pps, sei, idr_slice1, idr_slice2
    assert all(hs.nal_type(n) not in (9, 12) for n in got_nals)
    assert idr_slice1 in got_nals and idr_slice2 in got_nals


# ---------- 2. fMP4 box 结构与 trun 偏移 ----------

def test_fmp4_init_and_media_boxes_wellformed():
    hs = _load_h264_pure()
    sps = b"\x67\x64\x00\x1f\xac\xd9\x40\x50"
    pps = b"\x68\xee\x06\xf2\xc0"
    init = hs.build_init_segment(sps, pps, 1920, 1080)
    top_types = [b[0] for b in _iter_boxes(init)]
    assert "ftyp" in top_types and "moov" in top_types

    # mvex / trex 必须存在（PyAV 和 Chromium MSE 依赖）
    mvex_box, _ = _find_box(init, "moov.mvex")
    assert mvex_box[0] == "mvex"
    trex_box, trex_body = _find_box(init, "moov.mvex.trex")
    track_id = struct.unpack(">I", trex_body[4:8])[0]
    assert track_id == 1

    # avcC 里包含我们的 SPS/PPS 且宽高正确写入 tkhd/avc1
    avcc_box, avcc_body = _find_box(init, "moov.trak.mdia.minf.stbl.stsd.avc1.avcC")
    assert sps in avcc_body and pps in avcc_body

    # 媒体分片：关键帧 + 非关键帧
    sample = b"\x00\x00\x00\x05" + b"\x65abcde"  # 长度字段 + 数据（模拟 AVCC sample）
    muxer = hs.FMP4Muxer(fps=30)
    muxer.make_init(sps, pps, 1920, 1080)
    seg1 = muxer.pack(sample, True)
    seg2 = muxer.pack(sample, False)

    for seg, exp_key, exp_seq, exp_dts in ((seg1, True, 1, 0), (seg2, False, 2, 3000)):
        tops = _iter_boxes(seg)
        assert [t[0] for t in tops] == ["moof", "mdat"]
        moof_size = tops[0][2]
        # trun 的 data_offset 必须恰好等于 len(moof) + 8（跳过 mdat 头指向 sample 首字节）
        trun_box, trun_body = _find_box(seg, "moof.traf.trun")
        # _find_box 对 trun 已跳过 4 字节 version/flags，故 trun_body 从 sample_count 开始
        sample_count = struct.unpack(">I", trun_body[0:4])[0]
        assert sample_count == 1
        # trun flags = 0x000701（data-offset-present | duration | size | flags）
        flags = int.from_bytes(seg[trun_box[1] + 9:trun_box[1] + 12], "big")
        assert flags & 0x000701 == 0x000701
        data_offset, duration, size, sflags = struct.unpack(">IIII", trun_body[4:20])
        assert data_offset == moof_size + 8, f"data_offset={data_offset} != moof_size+8={moof_size + 8}"
        assert duration == 3000 and size == len(sample)
        assert sflags == (0x02000000 if exp_key else 0x01010000)
        # tfdt version 1（u64 baseMediaDecodeTime）
        tfdt_box, tfdt_body = _find_box(seg, "moof.traf.tfdt")
        ver = seg[tfdt_box[1] + 8]
        assert ver == 1
        base_dts = struct.unpack(">Q", tfdt_body[0:8])[0]
        assert base_dts == exp_dts, f"base_dts={base_dts} 期望 {exp_dts}"
        # mdat 内容恰好等于 sample
        mdat_type, mdat_pos, mdat_size, mdat_hdr = tops[1]
        assert seg[mdat_pos + mdat_hdr:mdat_pos + mdat_size] == sample


# ---------- 3. ViewerOut 防花屏 Drop-until-IDR ----------

class _FakeWs:
    def __init__(self):
        self.sent = []

    async def send_str(self, s):
        self.sent.append(("json", json.loads(s)))

    async def send_bytes(self, b):
        self.sent.append(("bin", b))


def test_viewerout_drop_until_idr_and_new_init(mon):
    async def run():
        ws = _FakeWs()
        out = mon.ViewerOut(ws)
        try:
            out.needs_keyframe = True
            # 等 IDR 期间：P 帧一律丢弃，不进队列
            out.enqueue_frame({"type": "frame", "codec": "h264", "key": False}, b"p1")
            assert len(out.vqueue) == 0 and out.needs_keyframe is True

            # 关键帧到达：清空标记并作为队首入队
            out.enqueue_frame({"type": "frame", "codec": "h264", "key": True}, b"idr1")
            assert out.needs_keyframe is False and len(out.vqueue) == 1
            assert out.vqueue[0][1] == b"idr1"

            # 正常发送速度跟得上：后续 P 帧按序完整入队，不被随意丢弃（保护 30/60fps 满帧率）
            out.enqueue_frame({"type": "frame", "codec": "h264", "key": False}, b"p2")
            out.enqueue_frame({"type": "frame", "codec": "h264", "key": False}, b"p3")
            assert [x[1] for x in out.vqueue] == [b"idr1", b"p2", b"p3"]

            # 严重拥塞（积压 >= 5 帧）才清积压进入等 IDR 模式，且后续 P 帧不破坏参考链
            out.enqueue_frame({"type": "frame", "codec": "h264", "key": False}, b"p4")
            out.enqueue_frame({"type": "frame", "codec": "h264", "key": False}, b"p5")
            assert len(out.vqueue) == 5 and out.needs_keyframe is False
            out.enqueue_frame({"type": "frame", "codec": "h264", "key": False}, b"p6_overflow")
            assert out.needs_keyframe is True and len(out.vqueue) == 0
            out.enqueue_frame({"type": "frame", "codec": "h264", "key": False}, b"p7")
            assert len(out.vqueue) == 0  # 等 IDR 不插 P 帧

            # 新 video_init 清空队列并强制等紧随的新 IDR
            out.enqueue_frame({"type": "frame", "codec": "h264", "key": True}, b"idr2")
            out.enqueue_json({"type": "video_init", "codec": "avc1.640028", "init": "AAAA"})
            assert out.needs_keyframe is True and len(out.vqueue) == 0 and out.latest_frame is None

            # JPEG 独立帧正常直通并清标志
            out.enqueue_frame({"type": "frame", "source": "screen"}, b"\xff\xd8jpeg")
            assert out.needs_keyframe is False and out.latest_frame[1] == b"\xff\xd8jpeg"
        finally:
            out.closed = True
            out.wake.set()
            out.task.cancel()
            try:
                await out.task
            except BaseException:
                pass

    asyncio.run(run())


# ---------- 4. 静止低码率不误判自动降档，弱网高延迟正常降档 ----------

def test_quality_static_low_kbps_not_downgrade_but_high_rtt_downgrades(mon):
    import copy
    saved_qeng = copy.deepcopy(mon._QENG)
    saved_cfg_q = copy.deepcopy(mon.CFG.get("quality"))
    try:
        mon.CFG["quality"] = {"res": "auto", "fps": 0, "mbps": 0, "yuv444": False}
        st = mon.new_stream_state()
        mon.apply_quality_set(st, {
            "res": "auto", "fps": 0, "mbps": 0, "yuv444": False,
            "fit_w": 2560, "fit_h": 1440, "fit_hz": 60, "save": False,
        })
        lvl0 = mon._QENG["level"]
        assert mon._QENG["steps_total"] > 1

        # A. 画面静止 → 手机实测接收码率极低（80kbps），但 RTT=20ms 且收帧满 60fps：绝不降档！
        for _ in range(5):
            mon._QENG["last_step_ts"] = 0.0
            if mon._QENG["stepper"] is not None:
                mon._QENG["stepper"]._last_ts = time.monotonic() - 3.5
            mon._qeng_on_feedback(st, {"rtt": 20, "kbps": 80, "recv_fps": 60})
        assert mon._QENG["level"] == lvl0, "静止低码率不应被误判为网络饥饿而降分辨率！"

        # B. 真正弱网：高 RTT 900ms + 低收帧 + 低码率持续反馈 → 正常触发自动降档
        for _ in range(3):
            mon._QENG["last_step_ts"] = 0.0
            if mon._QENG["stepper"] is not None:
                mon._QENG["stepper"]._last_ts = time.monotonic() - 3.5
            mon._qeng_on_feedback(st, {"rtt": 900, "kbps": 300, "recv_fps": 10})
        assert mon._QENG["level"] > lvl0 or mon._QENG["downgraded"], "高延迟弱网反馈应正常触发降档"
    finally:
        mon._QENG.clear()
        mon._QENG.update(saved_qeng)
        mon.CFG["quality"] = saved_cfg_q


# ---------- 5. 抓屏 return_image 支持与前端产物检查 ----------

def test_grab_raw_capability_and_frontend_assets(mon):
    assert mon._h264_grab_supports_raw(lambda: b"jpeg") is False
    assert mon._h264_grab_supports_raw(lambda return_image=False: None) is True

    html = (REPO / "lan" / "static" / "index.html").read_text(encoding="utf-8")
    assert 'id="screen-video"' in html
    assert "window.__pcmH264" in html
    assert "lastHeader = m;" in html
    assert "lastHeader.codec === 'h264'" in html
    assert 'APP_VERSION = "4.17"' in (REPO / "lan" / "monitor-lan.py").read_text(encoding="utf-8")
