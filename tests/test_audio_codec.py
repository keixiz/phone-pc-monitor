"""audio_codec 独立单元测试（不依赖 conftest / monitor-lan）。

模块级 FIXED_VECTOR_* 常量供前端 JS IMA ADPCM 解码器做逐字节交叉验证。
"""
from __future__ import annotations

import importlib.util
import math
import random
import struct
from pathlib import Path

import pytest

# ---- 前端交叉验证固定向量（16 个 int16 小端样本 -> ADPCM -> Python 解码 PCM）----
FIXED_VECTOR_INPUT_PCM_HEX = "0000e80318fca00f60f0e02e20d1ff7f00800000fa0006ff401fc0e03930c7cf"
FIXED_VECTOR_ADPCM_HEX = "28000000707f7f7d4f88a1c3"
FIXED_VECTOR_DECODED_PCM_HEX = "2a00680297fdeb07c5f142219cd6a76b0080fe0fffff73f11f1903dd852918d0"

# 标准 IMA ADPCM 89 级完整步长表（首 7，末 32767）
STANDARD_89_STEP_TABLE = [
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37,
    41, 45, 50, 55, 60, 66, 73, 80, 88, 97, 107, 118, 130, 143, 157, 173,
    190, 209, 230, 253, 279, 307, 337, 371, 408, 449, 494, 544, 598, 658,
    724, 796, 876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272,
    2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358, 5894, 6484, 7132,
    7845, 8630, 9493, 10442, 11487, 12635, 13899, 15289, 16818, 18500, 20350,
    22385, 24623, 27086, 29794, 32767,
]


def _load_audio_codec():
    path = Path(__file__).resolve().parent.parent / "lan" / "audio_codec.py"
    spec = importlib.util.spec_from_file_location("audio_codec_standalone_test", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


ac = _load_audio_codec()


def _pearson(a, b):
    n = len(a)
    assert n > 0
    ma, mb = sum(a) / n, sum(b) / n
    num = sum((x - ma) * (y - mb) for x, y in zip(a, b))
    den = math.sqrt(sum((x - ma) ** 2 for x in a) * sum((y - mb) ** 2 for y in b))
    return num / den if den else 0.0


def _pcm_from_ints(vals):
    return struct.pack(f"<{len(vals)}h", *vals)


def _ints_from_pcm(raw):
    return list(struct.unpack(f"<{len(raw) // 2}h", raw))


# ---------------------------------------------------------------------------
# 常量、长度与边界
# ---------------------------------------------------------------------------

def test_tables_and_modes_exact():
    assert len(ac.STEP_TABLE) == 89
    assert ac.STEP_TABLE[0] == 7 and ac.STEP_TABLE[-1] == 32767
    assert list(ac.STEP_TABLE) == STANDARD_89_STEP_TABLE
    assert ac.INDEX_ADJ == (-1, -1, -1, -1, 2, 4, 6, 8)
    assert ac.QUALITY_MODES == {
        "high": {"sr": 48000, "ch": 2},
        "standard": {"sr": 32000, "ch": 2},
        "saver": {"sr": 24000, "ch": 1},
    }


@pytest.mark.parametrize("n_samples", [0, 2, 4, 10, 100, 1024])
def test_encode_decode_lengths(n_samples):
    pcm = _pcm_from_ints([(i * 137) % 2000 - 1000 for i in range(n_samples)])
    pkt = ac.encode_adpcm(pcm)
    assert len(pkt) == (0 if n_samples == 0 else 4 + n_samples // 2)
    decoded = ac.decode_adpcm(pkt)
    assert len(decoded) == 2 * n_samples


def test_odd_samples_and_bad_packets():
    # 奇数样本数（1/3/5 个 int16，即 2/6/10 字节）必须抛 ValueError
    for raw in (b"\x01\x00", b"\x01\x00\x02\x00\x03\x00", b"\x00" * 8 + b"\x01\x00"):
        with pytest.raises(ValueError):
            ac.encode_adpcm(raw)
    # 奇数但不足 2 样本也非 4 倍数
    with pytest.raises(ValueError):
        ac.encode_adpcm(b"\x00" * 5)

    assert ac.encode_adpcm(b"") == b""
    assert ac.decode_adpcm(b"") == b""
    for bad in (b"\x00", b"\x28\x00", b"\x28\x00\x00"):
        with pytest.raises(ValueError):
            ac.decode_adpcm(bad)

    # (len-4) 任意整数按每字节 2 个样本解码，长度恒为 (len-4)*4
    pkt5 = bytes([200, 0, 0, 0, 0x12])  # index=200 应夹紧到 88
    dec = ac.decode_adpcm(pkt5)
    assert len(dec) == (5 - 4) * 4 == 4


def test_custom_initial_predictor_and_index_first_sample():
    pcm = _pcm_from_ints([3000, -2500, 800, -100])
    init_pred, init_idx = -1234, 7
    pkt = ac.encode_adpcm(pcm, predictor=init_pred, index=init_idx)
    assert pkt[0] == init_idx and pkt[1] == 0
    assert int.from_bytes(pkt[2:4], "little", signed=True) == init_pred

    # 手动用与契约完全一致的公式独立推进首样本，验证解码器起始状态一致
    first_code = pkt[4] & 0x0F
    step = STANDARD_89_STEP_TABLE[init_idx]
    diff = step >> 3
    if first_code & 1:
        diff += step >> 2
    if first_code & 2:
        diff += step >> 1
    if first_code & 4:
        diff += step
    manual_pred = init_pred - diff if (first_code & 8) else init_pred + diff
    manual_pred = max(-32768, min(32767, manual_pred))
    dec = _ints_from_pcm(ac.decode_adpcm(pkt))
    assert dec[0] == manual_pred


# ---------------------------------------------------------------------------
# 多信号 roundtrip 质量
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["sine_1k", "silence", "square_full", "noise_seed", "chirp_jump"])
def test_roundtrip_quality(kind):
    sr = 48000
    n = 16000
    if kind == "sine_1k":
        sig = [int(12000 * math.sin(2 * math.pi * 1000 * i / sr)) for i in range(n)]
    elif kind == "silence":
        sig = [0] * n
    elif kind == "square_full":
        sig = [32000 if (i // 24) % 2 == 0 else -32000 for i in range(n)]
    elif kind == "noise_seed":
        rng = random.Random(20261226)
        sig = [rng.randint(-16000, 16000) for _ in range(n)]
    else:  # 幅值突变 + 频率扫频
        sig = []
        phase = 0.0
        for i in range(n):
            amp = 4000 if (i // 2000) % 2 == 0 else 20000
            freq = 300 + 2500 * i / n
            phase += 2 * math.pi * freq / sr
            sig.append(int(amp * math.sin(phase)))

    pkt = ac.encode_adpcm(_pcm_from_ints(sig))
    dec = _ints_from_pcm(ac.decode_adpcm(pkt))
    assert len(dec) == len(sig)

    if kind == "silence":
        # 零序列方差为 0 不宜算相关系数，验证解码能量足够小
        assert ac.rms_level(_pcm_from_ints(dec)) < 5.0
        assert max(abs(x) for x in dec) < 100
    elif kind == "square_full":
        # 满幅方波跳过起始收敛段后相关性 > 0.85
        assert _pearson(sig[32:], dec[32:]) > 0.85
    else:
        assert _pearson(sig, dec) > 0.90


# ---------------------------------------------------------------------------
# 固定测试向量锁定（前端读取这 3 个常量做 bit-exact 验证）
# ---------------------------------------------------------------------------

def test_fixed_vectors_locked_and_bit_exact():
    in_raw = bytes.fromhex(FIXED_VECTOR_INPUT_PCM_HEX)
    assert len(in_raw) == 32 and len(in_raw) % 4 == 0
    enc = ac.encode_adpcm(in_raw)
    assert enc.hex() == FIXED_VECTOR_ADPCM_HEX
    assert len(enc) == 4 + 16 // 2
    dec = ac.decode_adpcm(enc)
    assert dec.hex() == FIXED_VECTOR_DECODED_PCM_HEX
    assert len(dec) == len(in_raw)
    # 重复编码确定性（bit-exact）
    assert ac.encode_adpcm(in_raw).hex() == FIXED_VECTOR_ADPCM_HEX


# ---------------------------------------------------------------------------
# 重采样与 RMS
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("in_sr", [24000, 32000, 48000])
@pytest.mark.parametrize("out_sr", [24000, 32000, 48000])
@pytest.mark.parametrize("in_ch,out_ch", [(1, 1), (1, 2), (2, 1), (2, 2)])
def test_resample_lengths_and_alignment(in_sr, out_sr, in_ch, out_ch):
    n_frames = 480
    vals = []
    for i in range(n_frames):
        base = int(8000 * math.sin(2 * math.pi * 1000 * i / in_sr))
        if in_ch == 1:
            vals.append(base)
        else:
            vals.extend((base, base // 2))
    pcm = _pcm_from_ints(vals)
    out = ac.resample_pcm16(pcm, in_sr, in_ch, out_sr, out_ch)
    assert len(out) % 4 == 0
    exp_frames = n_frames * out_sr / in_sr
    got_frames = len(out) // (2 * out_ch)
    assert abs(got_frames - exp_frames) <= 4


def test_resample_same_rate_and_channel_trims_and_channel_mix():
    pcm = b"\x01\x00\x02\x00\x03\x00\x04\x00\x99\x99"  # 5 样本 + 1 残余字节 = 12B，非 4 倍数? 12%4==0
    pcm_odd = b"\x01\x00\x02\x00\x03\x00\x04\x00\x05\x00\x06\x00\x07\x00"  # 14B -> 12B
    out = ac.resample_pcm16(pcm_odd, 48000, 2, 48000, 2)
    assert len(out) % 4 == 0 and out == pcm_odd[:12]
    assert len(ac.resample_pcm16(pcm[:5], 48000, 2, 48000, 2)) == 4

    # 2->1 平均（同采样率）：(1000 + -200)//2 = 400；1->2 复制
    stereo = _pcm_from_ints([1000, -200, -1001, 500])
    mono = ac.resample_pcm16(stereo, 48000, 2, 48000, 1)
    assert len(mono) % 4 == 0
    assert _ints_from_pcm(mono) == [400, -251]  # (-1001+500)//2 = -251
    back = ac.resample_pcm16(mono, 48000, 1, 48000, 2)
    assert _ints_from_pcm(back) == [400, 400, -251, -251]


def test_resample_pure_tone_frequency_stable():
    in_sr, n_frames = 48000, 9600  # 0.2s
    freq = 1000
    vals = []
    for i in range(n_frames):
        s = int(10000 * math.sin(2 * math.pi * freq * i / in_sr))
        vals.extend((s, s))
    for out_sr, out_ch in ((24000, 2), (32000, 1), (24000, 1)):
        out = ac.resample_pcm16(_pcm_from_ints(vals), in_sr, 2, out_sr, out_ch)
        assert len(out) % 4 == 0
        samples = _ints_from_pcm(out)
        ch_samples = samples[::out_ch] if out_ch == 2 else samples
        # 正向过零计数估算频率
        crossings = sum(1 for i in range(1, len(ch_samples)) if ch_samples[i - 1] <= 0 < ch_samples[i])
        duration = len(ch_samples) / out_sr
        est_freq = crossings / duration
        assert abs(est_freq - freq) < 80


def test_rms_level():
    assert ac.rms_level(b"") == 0.0
    assert ac.rms_level(_pcm_from_ints([0, 0, 0, 0])) == 0.0
    assert ac.rms_level(_pcm_from_ints([-32768, -32768, -32768, -32768])) == pytest.approx(32768.0)
    assert ac.rms_level(_pcm_from_ints([3000, -3000, 3000, -3000])) == pytest.approx(3000.0)


# ---------------------------------------------------------------------------
# SilenceGate 状态机（人工单调时间戳）
# ---------------------------------------------------------------------------

def test_silence_gate_state_machine():
    gate = ac.SilenceGate(threshold=100.0, hold_ms=300, keepalive_sec=2.0)
    loud = _pcm_from_ints([10000] * 960)
    quiet = _pcm_from_ints([0] * 960)
    assert gate.enabled is True and gate.silent is False

    # 有声 -> send False
    assert gate.feed(loud, 0.5) == ("send", False)
    assert gate.silent is False

    # 静音 200ms 仍发，不足 300ms 保留尾音；满 300ms 进 silent 并 skip（首帧也 skip）
    assert gate.feed(quiet, 1.0) == ("send", False)
    assert gate.feed(quiet, 1.2) == ("send", False)
    assert gate.feed(quiet, 1.29) == ("send", False)
    assert gate.silent is False
    assert gate.feed(quiet, 1.3) == ("skip", False)
    assert gate.silent is True

    # 静音中：未满 2s skip，满 2s 给 keepalive，之后重新计时
    assert gate.feed(quiet, 2.3) == ("skip", False)
    assert gate.feed(quiet, 3.3) == ("keepalive", False)
    assert gate.feed(quiet, 4.5) == ("skip", False)
    assert gate.feed(quiet, 5.3) == ("keepalive", False)

    # 突然有声：第一包 just_resumed=True，后续 send False；随后静音重新累计 300ms
    assert gate.feed(loud, 5.4) == ("send", True)
    assert gate.silent is False
    assert gate.feed(quiet, 5.5) == ("send", False)
    assert gate.feed(loud, 5.6) == ("send", False)
    assert gate.silent is False

    # enabled=False 永远 ("send", False) 且退出静音态
    gate.enabled = False
    assert gate.feed(quiet, 10.0) == ("send", False)
    assert gate.feed(quiet, 11.0) == ("send", False)
    gate.silent = True
    assert gate.feed(quiet, 12.0) == ("send", False)
    assert gate.silent is False
    assert gate.feed(quiet, 20.0) == ("send", False)


def test_silence_gate_exact_boundaries_and_defaults():
    gate = ac.SilenceGate()
    loud = _pcm_from_ints([500] * 960)
    quiet = _pcm_from_ints([0] * 960)
    assert gate.feed(quiet, 0.0) == ("send", False)
    assert gate.feed(quiet, 0.299) == ("send", False)
    assert gate.feed(quiet, 0.3) == ("skip", False)
    assert gate.feed(quiet, 2.3) == ("keepalive", False)
    assert gate.feed(loud, 2.31) == ("send", True)
    assert gate.feed(loud, 2.32) == ("send", False)
