"""IMA ADPCM 4:1 音频压缩、线性插值重采样与静音门控（纯标准库）。

线协议（与前端 JS 解码器逐字节一致）：
  每个压缩包 = 4 字节头 + (n_samples // 2) 字节 ADPCM nibble 流。
  byte0 = 初始 index (0..88)，byte1 = 0，byte2..3 = 初始 predictor 的小端 int16。
  每个 ADPCM 字节先低 4 位（第 1 个样本）后高 4 位（第 2 个样本）。
"""
from __future__ import annotations

import math
import struct

# 标准 IMA ADPCM 89 级步长表（首项 7，末项 32767，索引 0..88）
# 注：契约文档 §2.1 列表漏写了开头 7..14 共 8 个值（误写成 81 项），此处按标准 89 项完整表实现。
STEP_TABLE = (
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37,
    41, 45, 50, 55, 60, 66, 73, 80, 88, 97, 107, 118, 130, 143, 157, 173,
    190, 209, 230, 253, 279, 307, 337, 371, 408, 449, 494, 544, 598, 658,
    724, 796, 876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272,
    2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358, 5894, 6484, 7132,
    7845, 8630, 9493, 10442, 11487, 12635, 13899, 15289, 16818, 18500, 20350,
    22385, 24623, 27086, 29794, 32767,
)

INDEX_ADJ = (-1, -1, -1, -1, 2, 4, 6, 8)

QUALITY_MODES = {
    "high": {"sr": 48000, "ch": 2},
    "standard": {"sr": 32000, "ch": 2},
    "saver": {"sr": 24000, "ch": 1},
}

_SUPPORTED_SR = (24000, 32000, 48000)
_SUPPORTED_CH = (1, 2)


def _advance(predictor: int, index: int, code: int) -> tuple[int, int]:
    """按标准 IMA ADPCM 公式推进一步状态，返回 (新 predictor, 新 index)。"""
    step = STEP_TABLE[index]
    diff = step >> 3
    if code & 1:
        diff += step >> 2
    if code & 2:
        diff += step >> 1
    if code & 4:
        diff += step
    predictor = predictor - diff if (code & 8) else predictor + diff
    predictor = max(-32768, min(32767, predictor))
    index = max(0, min(88, index + INDEX_ADJ[code & 7]))
    return predictor, index


def _encode_sample(sample: int, predictor: int, index: int) -> tuple[int, int, int]:
    """为一个样本选码并用 _advance 更新内部状态，返回 (code, predictor, index)。"""
    diff = sample - predictor
    code = 0
    if diff < 0:
        code = 8
        diff = -diff
    step = STEP_TABLE[index]
    if diff >= step:
        code |= 4
        diff -= step
    if diff >= (step >> 1):
        code |= 2
        diff -= (step >> 1)
    if diff >= (step >> 2):
        code |= 1
    predictor, index = _advance(predictor, index, code)
    return code, predictor, index


def encode_adpcm(pcm_bytes: bytes, predictor: int = 0, index: int = 40) -> bytes:
    """把偶数个小端 int16 样本编码为带 4 字节状态头的 IMA ADPCM 包。"""
    raw = bytes(pcm_bytes)
    if len(raw) == 0:
        return b""
    if len(raw) % 4 != 0:
        raise ValueError("encode_adpcm 要求字节长度为 4 的倍数（偶数个 int16 样本）")

    idx = max(0, min(88, int(index)))
    pred = max(-32768, min(32767, int(predictor)))
    n_samples = len(raw) // 2
    samples = struct.unpack(f"<{n_samples}h", raw)

    out = bytearray(4 + (n_samples // 2))
    out[0] = idx
    out[1] = 0
    out[2:4] = pred.to_bytes(2, "little", signed=True)

    pos = 4
    for i in range(0, n_samples, 2):
        code_first, pred, idx = _encode_sample(samples[i], pred, idx)
        code_second, pred, idx = _encode_sample(samples[i + 1], pred, idx)
        out[pos] = (code_first & 0x0F) | ((code_second & 0x0F) << 4)
        pos += 1
    return bytes(out)


def decode_adpcm(pkt: bytes) -> bytes:
    """解码 encode_adpcm 产生的字节包；空包返回 b''，不足 4 字节抛 ValueError。"""
    raw = bytes(pkt)
    if not raw:
        return b""
    if len(raw) < 4:
        raise ValueError("ADPCM 包长度小于 4 字节头部")

    index = max(0, min(88, raw[0]))
    predictor = int.from_bytes(raw[2:4], "little", signed=True)
    out = bytearray()
    pack = struct.Struct("<h").pack
    for byte in raw[4:]:
        predictor, index = _advance(predictor, index, byte & 0x0F)
        out += pack(predictor)
        predictor, index = _advance(predictor, index, (byte >> 4) & 0x0F)
        out += pack(predictor)
    return bytes(out)


def resample_pcm16(pcm_bytes: bytes, in_sr: int, in_ch: int, out_sr: int, out_ch: int) -> bytes:
    """先做声道转换（2→1 平均、1→2 复制），再做线性插值重采样，返回 4 字节对齐 PCM。"""
    if in_sr not in _SUPPORTED_SR or out_sr not in _SUPPORTED_SR:
        raise ValueError(f"采样率仅支持 {_SUPPORTED_SR}: in_sr={in_sr}, out_sr={out_sr}")
    if in_ch not in _SUPPORTED_CH or out_ch not in _SUPPORTED_CH:
        raise ValueError(f"声道数仅支持 {_SUPPORTED_CH}: in_ch={in_ch}, out_ch={out_ch}")

    raw = bytes(pcm_bytes)
    # 相同采样率与声道：不重采样，仅截掉尾部不足 2 个样本（4 字节）的残余字节
    if in_sr == out_sr and in_ch == out_ch:
        return raw[: len(raw) & ~3]

    frame_bytes = 2 * in_ch
    n_frames = len(raw) // frame_bytes
    if n_frames == 0:
        return b""

    samples = struct.unpack(f"<{n_frames * in_ch}h", raw[: n_frames * frame_bytes])
    # 先转换声道，得到每帧长度 out_ch 的元组
    if in_ch == out_ch:
        src_frames = [samples[i * in_ch: (i + 1) * in_ch] for i in range(n_frames)]
    elif out_ch == 1:  # 2 -> 1 平均并夹紧 int16
        src_frames = []
        for i in range(n_frames):
            l, r = samples[2 * i], samples[2 * i + 1]
            avg = max(-32768, min(32767, (l + r) // 2))
            src_frames.append((avg,))
    else:  # 1 -> 2 复制
        src_frames = [(samples[i], samples[i]) for i in range(n_frames)]

    n_out = int(round(n_frames * out_sr / in_sr))
    if out_ch == 1:
        n_out &= ~1  # 保证单声道时样本数为偶数，输出字节数 %4 == 0
    if n_out <= 0:
        return b""

    out = bytearray()
    pack = struct.Struct("<h").pack
    last_idx = n_frames - 1
    for k in range(n_out):
        pos = k * in_sr / out_sr
        i0 = int(pos)
        if i0 >= last_idx:
            row0 = row1 = src_frames[last_idx]
            frac = 0.0
        else:
            row0 = src_frames[i0]
            row1 = src_frames[i0 + 1]
            frac = pos - i0
        for c in range(out_ch):
            v0, v1 = row0[c], row1[c]
            val = int(round(v0 + (v1 - v0) * frac))
            val = max(-32768, min(32767, val))
            out += pack(val)

    result = bytes(out)
    return result[: len(result) & ~3]


def rms_level(pcm_bytes: bytes) -> float:
    """计算 int16 PCM 样本的均方根（范围 0~32768.0），空输入返回 0.0。"""
    raw = bytes(pcm_bytes)
    n = len(raw) // 2
    if n == 0:
        return 0.0
    samples = struct.unpack(f"<{n}h", raw[: n * 2])
    sq_sum = sum(s * s for s in samples)
    return math.sqrt(sq_sum / n)


class SilenceGate:
    """静音门控：保留 hold_ms 尾音，持续静音后 skip，静音期每 keepalive_sec 发一次保活。"""

    def __init__(self, threshold: float = 100.0, hold_ms: int = 300, keepalive_sec: float = 2.0):
        self.threshold = float(threshold)
        self.hold_ms = hold_ms
        self.keepalive_sec = float(keepalive_sec)
        self.enabled: bool = True
        self.silent: bool = False
        self._quiet_since: float | None = None
        self._last_keepalive: float | None = None

    def feed(self, pcm_bytes: bytes, now: float) -> tuple[str, bool]:
        """输入一块 PCM 与单调时间秒 now，返回 (动作, just_resumed)。

        动作取值："send"（正常发送）、"skip"（抑制）、"keepalive"（发送静音保活）。
        just_resumed 仅在刚解除静音的第一包为 True，前端据此重置音频播放时钟。
        """
        if not self.enabled:
            self.silent = False
            self._quiet_since = None
            self._last_keepalive = None
            return ("send", False)

        now = float(now)
        if rms_level(pcm_bytes) >= self.threshold:
            self._quiet_since = None
            if self.silent:
                self.silent = False
                return ("send", True)
            return ("send", False)

        # 本块静音
        if self._quiet_since is None:
            self._quiet_since = now

        eps = 1e-9  # 消除十进制时刻（如 0.3、2.0）浮点减法误差
        if self.silent:
            if self._last_keepalive is None or (now - self._last_keepalive) >= self.keepalive_sec - eps:
                self._last_keepalive = now
                return ("keepalive", False)
            return ("skip", False)

        if (now - self._quiet_since) >= (self.hold_ms / 1000.0) - eps:
            self.silent = True
            self._last_keepalive = now
            return ("skip", False)
        return ("send", False)
