# -*- coding: utf-8 -*-
"""H.264 视频编码与 fragmented MP4 (fMP4) 封装模块（供 MSE 浏览器硬解播放）。

设计要点：
1. fMP4 box 封装 / Annex-B 拆包 / SPS-PPS 解析全部只用 Python 标准库实现，
   便于在无 cv2/numpy/av 的最小测试环境（CI 单测）直接跑完整单元测试。
2. PyAV（内置 FFmpeg 与 libx264）在 H264Encoder 内部惰性 import：
   编码器内嵌在 exe 中，不依赖外部 ffmpeg.exe，热更新替换 exe 即可生效。
3. 码率控制默认使用 ABR 平均码率（cc.bit_rate = max_kbps，不启用 VBV maxrate/bufsize 虚拟缓冲，避免强制整帧跳帧导致画面冻结）。
4. 按需秒出关键帧：x264 参数不变时重建 CodecContext，第一帧必为 IDR 且 SPS/PPS
   字节完全一致（已实测验证），前端 MSE sequence 模式可无缝续播无需重建解码器。
"""

from __future__ import annotations

import re
import struct

# 起始码匹配：00 00 00 01 或 00 00 01
_START_CODE_RE = re.compile(b"\x00\x00\x01")

AVC_TIMESCALE = 90000


# ======================================================================
# 纯标准库：Annex-B 码流处理与 H.264 SPS/PPS 解析
# ======================================================================

def split_annexb(buf: bytes) -> list[bytes]:
    """把 Annex-B 字节流拆成 NALU 列表（不含起始码，去掉尾部对齐零字节）。"""
    if not buf:
        return []
    n = len(buf)
    positions = [m.start() for m in _START_CODE_RE.finditer(buf)]
    if not positions:
        return [buf]  # 调用方给了裸 NALU
    nals: list[bytes] = []
    for idx, pos in enumerate(positions):
        start = pos + 3
        if idx + 1 < len(positions):
            nxt = positions[idx + 1]
            end = nxt - 1 if (nxt > 0 and buf[nxt - 1] == 0) else nxt
        else:
            end = n
        while end > start and buf[end - 1] == 0:
            end -= 1
        nal = buf[start:end]
        if nal:
            nals.append(nal)
    return nals


def nal_type(nal: bytes) -> int:
    return nal[0] & 0x1F if nal else -1


def extract_sps_pps(annexb: bytes) -> tuple[bytes, bytes]:
    """从关键帧 Annex-B 数据里提取 SPS(7) 与 PPS(8)。"""
    sps = None
    pps = None
    for nal in split_annexb(annexb):
        t = nal_type(nal)
        if t == 7 and sps is None:
            sps = nal
        elif t == 8 and pps is None:
            pps = nal
        if sps is not None and pps is not None:
            break
    if not sps or not pps:
        raise ValueError("码流中未找到 SPS/PPS")
    return sps, pps


def codec_string_from_sps(sps: bytes) -> str:
    """由 SPS 的 profile_idc / constraint flags / level_idc 生成 RFC 6381 codec 字符串。"""
    if len(sps) < 4:
        raise ValueError("SPS 长度不足")
    return "avc1." + bytes(sps[1:4]).hex().upper()


def annexb_to_avcc(annexb: bytes) -> bytes:
    """把一帧 Annex-B 数据转成 MP4 sample 用的 AVCC（每个 NALU 前 4 字节大端长度）。

    过滤 AUD(type 9) 与 filler(type 12)；保留 SPS/PPS/SEI/Slice，保证一帧内的所有
    slice 放在同一个 sample 里（绝不可把一帧切成多个 sample 喂给解码器）。
    """
    out = bytearray()
    for nal in split_annexb(annexb):
        t = nal_type(nal)
        if t in (9, 12):
            continue
        out += struct.pack(">I", len(nal))
        out += nal
    return bytes(out)


# ======================================================================
# 纯标准库：ISO BMFF / fragmented MP4 box 构造
# ======================================================================

def _box(btype: bytes, payload: bytes = b"") -> bytes:
    return struct.pack(">I4s", 8 + len(payload), btype) + payload


def _full_box(btype: bytes, version: int, flags: int, payload: bytes = b"") -> bytes:
    vf = ((int(version) & 0xFF) << 24) | (int(flags) & 0xFFFFFF)
    return _box(btype, struct.pack(">I", vf) + payload)


# 标准视频显示矩阵（单位阵，16.16 / 2.30 定点）
_MATRIX = struct.pack(
    ">9i",
    0x00010000, 0, 0,
    0, 0x00010000, 0,
    0, 0, 0x40000000,
)


def build_avcc(sps: bytes, pps: bytes) -> bytes:
    """构造 AVCDecoderConfigurationRecord。"""
    return (
        b"\x01"
        + bytes(sps[1:4])
        + b"\xff"          # 6 位 reserved + lengthSizeMinusOne=3（4 字节长度前缀）
        + b"\xe1"          # 3 位 reserved + numOfSequenceParameterSets=1
        + struct.pack(">H", len(sps))
        + sps
        + b"\x01"          # numOfPictureParameterSets = 1
        + struct.pack(">H", len(pps))
        + pps
    )


def build_init_segment(sps: bytes, pps: bytes, width: int, height: int) -> bytes:
    """生成 MSE addSourceBuffer 后首次 append 的初始化段（ftyp + moov）。"""
    width = max(2, int(width))
    height = max(2, int(height))

    ftyp = _box(b"ftyp", b"iso5" + struct.pack(">I", 1) + b"iso5iso6mp41")

    mvhd = _full_box(
        b"mvhd", 0, 0,
        struct.pack(">IIII", 0, 0, 1000, 0)
        + struct.pack(">I", 0x00010000)   # rate = 1.0
        + struct.pack(">H", 0x0100)       # volume = 1.0
        + b"\x00" * 10                    # reserved
        + _MATRIX
        + b"\x00" * 24                    # pre_defined (6 * u32)
        + struct.pack(">I", 2),           # next_track_ID
    )

    tkhd = _full_box(
        b"tkhd", 0, 7,  # enabled | in_movie | in_preview
        struct.pack(">IIIII", 0, 0, 1, 0, 0)
        + b"\x00" * 8
        + struct.pack(">hhhh", 0, 0, 0, 0)
        + _MATRIX
        + struct.pack(">II", width << 16, height << 16),
    )

    mdhd = _full_box(
        b"mdhd", 0, 0,
        struct.pack(">IIII", 0, 0, AVC_TIMESCALE, 0)
        + struct.pack(">HH", 0x55C4, 0),  # 'und'
    )

    hdlr = _full_box(
        b"hdlr", 0, 0,
        struct.pack(">I", 0)
        + b"vide"
        + b"\x00" * 12
        + b"VideoHandler\x00",
    )

    vmhd = _full_box(b"vmhd", 0, 1, struct.pack(">H3H", 0, 0, 0, 0))
    url = _full_box(b"url ", 0, 1, b"")
    dref = _full_box(b"dref", 0, 0, struct.pack(">I", 1) + url)
    dinf = _box(b"dinf", dref)

    avcc = _box(b"avcC", build_avcc(sps, pps))
    avc1_entry = (
        b"\x00" * 6
        + struct.pack(">H", 1)            # data_reference_index
        + b"\x00" * 16                    # pre_defined / reserved
        + struct.pack(">HH", width, height)
        + struct.pack(">II", 0x00480000, 0x00480000)  # 72 dpi
        + struct.pack(">I", 0)
        + struct.pack(">H", 1)            # frame_count
        + b"\x00" * 32                    # compressorname
        + struct.pack(">HH", 0x0018, 0xFFFF)  # depth=24, pre_defined=-1
        + avcc
    )
    avc1 = _box(b"avc1", avc1_entry)

    stsd = _full_box(b"stsd", 0, 0, struct.pack(">I", 1) + avc1)
    stts = _full_box(b"stts", 0, 0, struct.pack(">I", 0))
    stsc = _full_box(b"stsc", 0, 0, struct.pack(">I", 0))
    stsz = _full_box(b"stsz", 0, 0, struct.pack(">II", 0, 0))
    stco = _full_box(b"stco", 0, 0, struct.pack(">I", 0))
    stbl = _box(b"stbl", stsd + stts + stsc + stsz + stco)
    minf = _box(b"minf", vmhd + dinf + stbl)
    mdia = _box(b"mdia", mdhd + hdlr + minf)
    trak = _box(b"trak", tkhd + mdia)
    # fragmented MP4 必需的 mvex/trex（声明默认 sample 参数为 0，由 trun 显式给出）
    trex = _full_box(b"trex", 0, 0, struct.pack(">IIIII", 1, 1, 0, 0, 0))
    mvex = _box(b"mvex", trex)
    moov = _box(b"moov", mvhd + trak + mvex)
    return ftyp + moov


def build_media_segment(seq: int, base_dts: int, duration: int,
                        avcc_sample: bytes, is_keyframe: bool) -> bytes:
    """把一帧 AVCC sample 封装为独立可 append 的 (moof + mdat) 媒体段。"""
    seq = max(1, int(seq))
    base_dts = max(0, int(base_dts))
    duration = max(1, int(duration))
    sample_flags = 0x02000000 if is_keyframe else 0x01010000

    mfhd = _full_box(b"mfhd", 0, 0, struct.pack(">I", seq))
    # default-base-is-moof (0x020000)：data_offset 相对本 moof 起点计算
    tfhd = _full_box(b"tfhd", 0, 0x020000, struct.pack(">I", 1))
    tfdt = _full_box(b"tfdt", 1, 0, struct.pack(">Q", base_dts))

    trun_flags = 0x000001 | 0x000100 | 0x000200 | 0x000400  # data-offset + duration + size + flags

    def make_trun(data_offset: int) -> bytes:
        return _full_box(
            b"trun", 0, trun_flags,
            struct.pack(">Ii", 1, int(data_offset))
            + struct.pack(">III", duration, len(avcc_sample), sample_flags),
        )

    traf_placeholder = _box(b"traf", tfhd + tfdt + make_trun(0))
    moof_placeholder = _box(b"moof", mfhd + traf_placeholder)
    data_offset = len(moof_placeholder) + 8  # + mdat box header(8 字节)

    traf = _box(b"traf", tfhd + tfdt + make_trun(data_offset))
    moof = _box(b"moof", mfhd + traf)
    mdat = _box(b"mdat", avcc_sample)
    return moof + mdat


class FMP4Muxer:
    """无 B 帧低延迟 H.264 流的增量 fMP4 封装器（sequence 模式逐段喂给 SourceBuffer）。"""

    def __init__(self, fps: int = 30, timescale: int = AVC_TIMESCALE):
        self.timescale = int(timescale)
        self.fps = max(1, int(fps or 30))
        self.duration = max(1, int(round(float(self.timescale) / self.fps)))
        self._dts = 0
        self._seq = 0

    def make_init(self, sps: bytes, pps: bytes, width: int, height: int) -> bytes:
        # 只生成 init 段，绝不重置增量时间轴 _dts/_seq：
        # 编码器同参强插 IDR 或重发 init 时，moof 的 tfdt 时间戳必须保持连续单调递增！
        return build_init_segment(sps, pps, width, height)

    def reset_timeline(self):
        self._dts = 0
        self._seq = 0

    def pack(self, avcc_sample: bytes, is_keyframe: bool, duration: int | None = None) -> bytes:
        if not avcc_sample:
            raise ValueError("avcc_sample 不能为空")
        dur = max(1, int(duration)) if duration else self.duration
        self._seq += 1
        seg = build_media_segment(self._seq, self._dts, dur,
                                  avcc_sample, is_keyframe)
        self._dts += dur
        return seg


# ======================================================================
# 惰性加载 PyAV 的 H.264 编码器（编码参数不变时重建上下文可强出 IDR 且 SPS 不变）
# ======================================================================

import os
import sys


def _ensure_av_dll_dir():
    """PyInstaller --onefile 环境下确保 av.libs 中的 FFmpeg DLL 可被 Windows 加载器找到。"""
    mp = getattr(sys, "_MEIPASS", None)
    if mp and os.path.isdir(mp):
        cand = os.path.join(mp, "av.libs")
        if os.path.isdir(cand):
            try:
                if hasattr(os, "add_dll_directory"):
                    os.add_dll_directory(cand)
            except Exception:
                pass
            try:
                cur = os.environ.get("PATH", "")
                if cand.lower() not in cur.lower():
                    os.environ["PATH"] = cand + os.pathsep + cur
            except Exception:
                pass


def probe_availability() -> tuple[bool, str]:
    """探测内嵌 PyAV 与 libx264 是否可用，返回 (ok, reason)。"""
    try:
        _ensure_av_dll_dir()
        import av  # type: ignore
    except Exception as e:
        return False, "未安装 PyAV 视频编码组件（%s），已回退兼容模式" % (e or type(e).__name__)
    try:
        codecs = set(av.codecs_available)
    except Exception:
        codecs = set()
    if "libx264" not in codecs:
        return False, "PyAV 内未包含 libx264 编码器，已回退兼容模式"
    return True, ""


def _even(v: int) -> int:
    v = int(v or 2)
    if v < 2:
        v = 2
    return v if v % 2 == 0 else v - 1


class H264Encoder:
    """基于 PyAV libx264 的低延迟 H.264 编码器。"""

    def __init__(self, width: int, height: int, fps: int = 30,
                 max_kbps: int = 12000, crf: int | None = None, preset: str = "veryfast"):
        self.width = _even(width)
        self.height = _even(height)
        self.fps = max(1, min(144, int(fps or 30)))
        self.max_kbps = max(500, int(max_kbps or 12000))
        # crf=None 时使用 cc.bit_rate 的 ABR 平均码率模式（码率随画质档可控，
        # 且不会像 options maxrate/bufsize 那样触发 VBV 缓冲强制整帧跳帧）。
        self.crf = None if crf is None else max(14, min(38, int(crf)))
        self.preset = str(preset or "veryfast")

        self._av = None
        self._np = None
        self._cc = None
        self._pts = 0
        self._fresh = True
        self._sps_pps = None

        self.codec = ""
        self.init_bytes = b""
        self._init_dirty = False
        self.sps_pps = None

        self._open_context()
        muxer_init_ts = self.fps
        self._muxer = FMP4Muxer(fps=muxer_init_ts)

    def _open_context(self):
        if self._av is None:
            _ensure_av_dll_dir()
            import av  # type: ignore
            self._av = av
        if self._np is None:
            import numpy as np  # type: ignore
            self._np = np
        from fractions import Fraction

        av = self._av
        cc = av.CodecContext.create("libx264", "w")
        cc.width = self.width
        cc.height = self.height
        cc.pix_fmt = "yuv420p"
        cc.time_base = Fraction(1, self.fps)
        cc.gop_size = max(self.fps, 15)
        cc.options = {
            "preset": self.preset,
            "tune": "zerolatency",
            "sc_threshold": "0",
        }
        if self.crf is not None:
            cc.options["crf"] = str(self.crf)
        else:
            cc.bit_rate = int(self.max_kbps) * 1000
        cc.open()
        self._cc = cc
        # 保留 self._pts 连续递增（强插 IDR 重建上下文时编码器输入 pts 不回退，时间轴不断裂）
        self._fresh = True

    def set_bitrate(self, max_kbps: int):
        """原地平滑调整目标码率（ABR），不重建编码上下文、不中断参考链、不触发新 init。"""
        self.max_kbps = max(500, int(max_kbps or 12000))
        if self._cc is not None and self.crf is None:
            try:
                self._cc.bit_rate = int(self.max_kbps) * 1000
            except Exception:
                pass

    def pop_init_segment(self) -> bytes | None:
        """若 SPS/PPS 发生变化（或首次拿到），返回新的 fMP4 init segment 供下发。"""
        if self._init_dirty and self.init_bytes:
            self._init_dirty = False
            return self.init_bytes
        return None

    def encode_pil(self, img, force_idr: bool = False) -> bytes | None:
        """把 PIL.Image 编码为一段 fMP4 media segment（moof+mdat）；返回 None 表示本帧未出包。

        返回的 (segment, is_keyframe, sps_changed) 三元组通过 encode_packet 获取更方便；
        这里保留 encode_packet 作为主接口。
        """
        res = self.encode_packet(img, force_idr=force_idr)
        return res[0] if res else None

    def encode_packet(self, img, force_idr: bool = False, dt_sec: float | None = None):
        """编码一张 PIL 图，返回 (fmp4_segment_bytes, is_keyframe, is_new_init)。

        - 若 force_idr=True 且当前上下文已出过帧：重建编码上下文，首帧必为 IDR；
          参数不变时 SPS/PPS 与之前字节一致，前端无需重建解码器即可无缝恢复。
        - 若分辨率变化请先在外部创建新尺寸 H264Encoder（此时 init 会变，is_new_init=True）。
        """
        if (img.width, img.height) != (self.width, self.height):
            from PIL import Image
            img = img.resize((self.width, self.height), getattr(Image, "Resampling", Image).BILINEAR)
        if img.mode != "RGB":
            img = img.convert("RGB")

        if force_idr and not self._fresh:
            self._open_context()

        np = self._np
        av = self._av
        arr = np.asarray(img, dtype=np.uint8)
        frame = av.VideoFrame.from_ndarray(arr, format="rgb24")
        frame.pts = self._pts
        self._pts += 1

        pkts = list(self._cc.encode(frame))
        if not pkts:
            return None
        raw = b"".join(bytes(p) for p in pkts)
        is_key = any(bool(p.is_keyframe) for p in pkts)
        self._fresh = False

        is_new_init = False
        if is_key:
            try:
                sps, pps = extract_sps_pps(raw)
            except ValueError:
                sps, pps = None, None
            if sps is not None and pps is not None:
                cur = (bytes(sps), bytes(pps))
                if self._sps_pps != cur or not self.init_bytes:
                    self._sps_pps = cur
                    self.sps_pps = cur
                    self.codec = codec_string_from_sps(sps)
                    self.init_bytes = self._muxer.make_init(sps, pps, self.width, self.height)
                    self._init_dirty = False
                    is_new_init = True

        if not self.init_bytes:
            # 非关键帧且还没拿到 SPS/PPS（正常不会发生，首帧必为关键帧）：无法独立封装，丢弃等关键帧
            return None

        avcc = annexb_to_avcc(raw)
        if not avcc:
            return None
        dur = None
        if dt_sec is not None and dt_sec > 0:
            # 实时推流时间戳法则：以真实采集间隔（夹紧防异常）作为该帧显示时长，保证播放时钟与墙钟 1:1 推进
            ts = float(self._muxer.timescale)
            dur = int(round(min(max(float(dt_sec), 1.0 / 240.0), 0.5) * ts))
        seg = self._muxer.pack(avcc, is_key, duration=dur)
        return seg, is_key, is_new_init

    def close(self):
        self._cc = None
