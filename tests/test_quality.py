"""lan/quality_presets.py 单元测试（纯标准库，不 import monitor-lan）。"""
import importlib.util
import math
import random
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("quality_presets_test", ROOT / "lan" / "quality_presets.py")
qp = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = qp
spec.loader.exec_module(qp)


def test_normalize_choice_incremental_and_aliases():
    c = qp.normalize_choice({"res": "1080", "fps": 60, "mbps": 20, "yuv444": True})
    assert c == {"res": 1080, "fps": 60, "mbps": 20, "yuv444": True}
    # 增量更新其它键保留，传 0 不被当成 falsy 漏掉
    c2 = qp.normalize_choice({"fps": 0, "mbps": 0, "yuv444": False}, c)
    assert c2 == {"res": 1080, "fps": 0, "mbps": 0, "yuv444": False}
    # kbps 别名转换
    c3 = qp.normalize_choice({"kbps": 5000}, c2)
    assert c3["mbps"] == 5
    # 越界值忽略，保留 base
    c4 = qp.normalize_choice({"fps": 999, "res": 99999, "mbps": 500}, c3)
    assert c4 == {"res": 1080, "fps": 0, "mbps": 5, "yuv444": False}
    assert qp.normalize_choice(None) == qp.DEFAULT_CHOICE


def test_auto_kbps_reference_points():
    # 1080p@30 = 10 Mbps，1080p@60 = 20 Mbps
    assert qp.auto_kbps(1920, 1080, 30) == 10000
    assert qp.auto_kbps(1920, 1080, 60) == 20000
    # 720p@60 = 8.89 Mbps 左右
    assert 8800 <= qp.auto_kbps(1280, 720, 60) <= 9000
    # 低帧率/小分辨率不低于 2Mbps，超大超高帧率不超过 150Mbps
    assert qp.auto_kbps(320, 180, 10) == 2000
    assert qp.auto_kbps(7680, 4320, 240) == 150000
    # 帧率 >60 开根号增长：144fps 增长远小于线性 4.8 倍
    r144 = qp.auto_kbps(1920, 1080, 144)
    assert r144 < 20000 * 4.8
    assert r144 > 20000


def test_fit_size_short_edge_even_and_orientation():
    # 2560×1440 原生
    assert qp.fit_size(2560, 1440, "native") == (2560, 1440)
    # 短边限制 1080p 在 2560×1440 上 -> 1920×1080
    assert qp.fit_size(2560, 1440, 1080) == (1920, 1080)
    # 21:9 带鱼屏 3440×1440 短边 1080 -> 按比例 2580×1080（偶数）
    w, h = qp.fit_size(3440, 1440, 1080)
    assert h == 1080 and w % 2 == 0 and 2576 <= w <= 2580
    # 绝不放大：1280×720 选 1440p 仍是 1280×720
    assert qp.fit_size(1280, 720, 1440) == (1280, 720)
    # 手机竖屏框 1170×2532 装进横屏电脑 1920×1080：方向自动对齐交换，按 2532/1920 与 1170/1080 更严者缩放
    w, h = qp.fit_size(1920, 1080, "auto", 1170, 2532)
    assert w % 2 == 0 and h % 2 == 0
    assert w <= 1920 and h <= 1080 and w > 1800  # 横屏框变成 2532×1170，1170/1080≈1.08>1，不放大 -> 1920×1080
    # 若主控框比被控小（如 fit 1600×900）则缩小到 1600×900
    assert qp.fit_size(1920, 1080, "auto", 1600, 900) == (1600, 900)
    # native 不受 fit 框限制
    assert qp.fit_size(1920, 1080, "native", 800, 600) == (1920, 1080)


def test_auto_fps_target_semantics():
    # 自动：主控手机 120Hz 被控 144Hz -> 120；主控 60Hz 被控 144Hz -> 60；未知 fit_hz 用被控 144 -> 144
    assert qp.auto_fps_target(0, 120, 144) == 120
    assert qp.auto_fps_target(0, 60, 144) == 60
    assert qp.auto_fps_target(0, 0, 144) == 144
    assert qp.auto_fps_target(0, 240, 240) == 144  # 上限 144
    # 手动：锁定所选帧率，且不超过被控屏幕刷新率
    assert qp.auto_fps_target(120, 60, 144) == 120
    assert qp.auto_fps_target(120, 120, 60) == 60
    assert qp.auto_fps_target(30, 60, 144) == 30


def test_steps_only_touch_auto_dimensions():
    # 全手动：原生 + 144fps -> 阶梯只有 1 档，绝不自动降分辨率也不降帧率
    steps = qp.build_steps({"res": "native", "fps": 144, "mbps": 0}, 2560, 1440, fit_w=1920, fit_h=1080, host_hz=144)
    assert steps == [(2560, 1440, 144)]
    # 手动短边 1080p + 手动 60fps -> 只有一档
    steps2 = qp.build_steps({"res": 1080, "fps": 60}, 2560, 1440, fit_w=1280, fit_h=720, host_hz=144)
    assert len(steps2) == 1 and steps2[0][2] == 60
    # 全 auto：2560×1440、fit 3840×2160、fit_hz 144 -> 阶梯先降短边 1080p、720p（保持 144），再降 60、30
    steps3 = qp.build_steps({"res": "auto", "fps": 0}, 2560, 1440, fit_w=3840, fit_h=2160, fit_hz=144, host_hz=144)
    assert steps3[0] == (2560, 1440, 144)
    fps_list = [s[2] for s in steps3]
    assert fps_list[-1] == 30 and fps_list[-2] == 60
    assert len(steps3) == len(set(steps3))
    # 1080p 分辨率如果已在首档（原生 1920×1080），不会重复加 1080p
    assert sum(1 for s in steps3 if s[1] == 1080) <= 1


def test_stepper_link_downgrade_and_respect_manual_lock():
    s = qp.QualityAutoStepper()
    info = s.pick({"res": "native", "fps": 144, "mbps": 0}, 1920, 1080, host_hz=144, now=0.0)
    assert info["steps_total"] == 1 and info["level"] == 0
    # 原生+手动144：链路再差也不降
    for t in range(1, 20):
        changed, info = s.step(100, 999, t * 1.0)
        assert not changed and info["fps"] == 144

    # 全 auto（2560×1440 fit 3840×2160 fps 自动）-> 链路长期只有 2Mbps 不足需求，每 3s 降一级
    s2 = qp.QualityAutoStepper()
    s2.pick({"res": "auto", "fps": 0, "mbps": 0}, 2560, 1440, fit_w=3840, fit_h=2160, fit_hz=144, host_hz=144, now=0.0)
    changed, info = s2.step(1500, 50, 1.0)
    assert not changed
    changed, info = s2.step(1500, 50, 2.0)
    assert not changed
    changed, info = s2.step(1500, 50, 3.05)
    assert changed and info["level"] == 1 and info["downgraded"]


def test_stepper_recover_timing_gap_and_grace():
    s = qp.QualityAutoStepper()
    s.pick({"res": "auto", "fps": 30, "mbps": 0}, 1920, 1080, fit_w=1920, fit_h=1080, fit_hz=30, host_hz=60, now=0.0)
    # 档位链为 (1920,1080,30) 与 (1280,720,30)；链路 500kbps 饥饿降档
    for t in (0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.05):
        s.step(500, 60, t)
    assert s.level == 1
    assert s._last_change < 5.0

    # 8s 最小间隔保护：降档后 t=4~6（距上次变档 <8s）链路突然变好也不升
    for t in (4.0, 5.0, 6.0):
        s.step(50000, 20, t)
    assert s.level == 1

    # 喂平衡码率（>need(1)=800 不继续降，<1.25*need(0)=2250 不升）到 t=12.0，已超过 8s 间隔
    t = 6.5
    while t <= 12.01:
        s.step(1000, 20, t)
        t += 0.5

    # t=12.0 起拉满链路：持续 3s 不升（未满 5s）
    for dt in (0.5, 1.0, 1.5, 2.0, 2.5, 3.0):
        s.step(50000, 20, 12.0 + dt)
    assert s.level == 1
    # 短暂抖动 0.4s（在 0.5s 宽限内），随后再恢复 2.0s：有效恢复时长 3+2=5s -> 升回 level=0
    s.step(100, 300, 15.4)
    for dt in (0.5, 1.0, 1.5, 2.0):
        s.step(50000, 20, 15.4 + dt)
    assert s.level == 0, "宽限内短暂抖动后累计恢复满 5s 应升回高档"

    # 对照组：超过宽限（0.6s > 0.5s）的抖动 -> 恢复计时清零
    s2 = qp.QualityAutoStepper()
    s2.pick({"res": "auto", "fps": 30, "mbps": 0}, 1920, 1080, fit_w=1920, fit_h=1080, fit_hz=30, host_hz=60, now=0.0)
    for t in (0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.05):
        s2.step(500, 60, t)
    t = 3.5
    while t <= 12.01:
        s2.step(1000, 20, t)
        t += 0.5
    for dt in (1.0, 2.0, 3.0):
        s2.step(50000, 20, 12.0 + dt)
    s2.step(100, 300, 15.6)  # 中断 0.6s
    for dt in (0.5, 1.0, 1.5, 2.0, 2.5):
        s2.step(50000, 20, 15.6 + dt)
    assert s2.level == 1, "超宽限抖动应清零恢复计时，2.5s 尚不应升档"


def test_stepper_bitrate_change_does_not_reset_tier():
    s = qp.QualityAutoStepper()
    s.pick({"res": "auto", "fps": 60, "mbps": 0}, 1920, 1080, fit_w=1920, fit_h=1080, fit_hz=60, host_hz=60, now=0.0)
    for t in range(1, 5):
        s.step(200, 50, float(t))
    assert s.level >= 1
    lv = s.level
    # 仅改码率上限（mbps 变了，其它不变）调用 pick，当前档位索引保持不重置！
    info = s.pick({"res": "auto", "fps": 60, "mbps": 2}, 1920, 1080, fit_w=1920, fit_h=1080, fit_hz=60, host_hz=60, now=10.0)
    assert info["level"] == lv and info["max_kbps"] == 2000
    # 改帧率选择则重置回 level=0
    info2 = s.pick({"res": "auto", "fps": 30, "mbps": 2}, 1920, 1080, fit_w=1920, fit_h=1080, fit_hz=60, host_hz=60, now=11.0)
    assert info2["level"] == 0


def test_stepper_encoder_overload_skips_tier():
    s = qp.QualityAutoStepper()
    s.pick({"res": "auto", "fps": 0}, 2560, 1440, fit_w=3840, fit_h=2160, fit_hz=144, host_hz=144, now=0.0)
    # 单帧采集编码耗时高达 90ms（144fps 预算仅 6.9ms，严重过载），码率却充足 -> 因编码过载降档
    for _ in range(12):
        s.observe(90.0)
    t = 0.0
    changed_any = False
    for _ in range(10):
        t += 0.5
        ch, info = s.step(50000, 10, t)
        changed_any = changed_any or ch
    assert changed_any and info["level"] > 0


def test_bitrate_limiter_converges_to_cap():
    import math as _m
    # 模拟 JPEG：quality 越高字节数越大（近似 bytes = 4000 + q^2 * 55），测试码率上限是否真被压住
    def fake_jpeg_bytes(q):
        # 标定：q=50 约 35KB（30fps 下约 8.4Mbps），q=25 约 10.6KB（约 2.5Mbps），符合 1080p JPEG 量级
        return int(2500 + (max(1.0, float(q)) / 50.0) ** 2 * 32500)

    lim = qp.BitrateLimiter(base_quality=85, window=1.2)
    t = 0.0
    q = 85
    sent_window = []
    for i in range(600):
        t += 1.0 / 30.0  # 30fps
        b = fake_jpeg_bytes(q)          # 用上一帧返回的建议 quality 编码
        q = lim.on_sent(b, t, max_kbps=8000, active=False)  # 回报本帧字节，获取下一帧建议 quality
        sent_window.append((t, b))

    # 统计最后 5 秒平均码率应收敛在 8Mbps 附近（< 8.5 Mbps，且不会过低估算）
    tail = [b for ts, b in sent_window if ts >= t - 5.0]
    avg_kbps = sum(tail) * 8 / 5.0 / 1000.0
    assert avg_kbps < 8500, "平均码率 %s kbps 超上限过多" % avg_kbps
    assert avg_kbps > 3000

    # 不设上限（max_kbps=0）时 quality 回到基准
    for i in range(30):
        q = lim.on_sent(10000, t + i * 0.1, max_kbps=0)
    assert q == 85


def test_prefs_store_atomic_roundtrip_and_corruption(tmp_path):
    p = tmp_path / "quality_prefs.json"
    st = qp.QualityPrefsStore(str(p), autosave=True)
    assert st.get("PC-A") is None
    st.set("PC-A", {"res": 1080, "fps": 60, "mbps": 20, "yuv444": True})
    assert not list(tmp_path.glob("*.tmp*")), "不应残留临时文件"
    # 重新加载持久化数据
    st2 = qp.QualityPrefsStore(str(p))
    assert st2.get("PC-A") == {"res": 1080, "fps": 60, "mbps": 20, "yuv444": True}
    # 损坏 JSON 备份 .bad 并从空表启动
    p.write_text("{bad json", encoding="utf-8")
    st3 = qp.QualityPrefsStore(str(p))
    assert st3.get("PC-A") is None
    assert (tmp_path / "quality_prefs.json.bad").exists()


def test_token_bucket_shaper_caps_rate_and_never_starves_oversize_frame():
    sh = qp.TokenBucketShaper(burst_sec=0.5)
    # 无上限直通
    assert sh.allow(10_000_000, 0.0, 0) is True
    # 10Mbps = 1.25MB/s：模拟 10 秒内每 10ms 尝试发 100KB 帧，统计放行字节数
    sh.reset()
    sent = 0
    for i in range(1000):
        t = i * 0.01
        if sh.allow(100 * 1024, t, 10000):
            sent += 100 * 1024
    mbps = (sent * 8) / 10.0 / 1e6
    assert 8.0 <= mbps <= 11.5, "令牌桶长期码率 %.2f Mbps 未收敛到 10Mbps" % mbps

    # 超大单帧（2MB）远超桶容量，但首帧可发、后续靠时间偿还欠账，绝不永久卡死且长期不超上限
    sh2 = qp.TokenBucketShaper(burst_sec=0.5)
    assert sh2.allow(2 * 1024 * 1024, 0.0, 20000) is True  # 2MB 大帧首帧立即发出
    blocked = sum(0 if sh2.allow(2 * 1024 * 1024, 0.001 * k, 20000) else 1 for k in range(1, 200))
    assert blocked > 100, "大帧透支后未进入欠账限流"
    # 偿还 2MB 欠账在 20Mbps(2.5MB/s) 下约需 ~0.6s，1.5s 后必然能再次发送（不死锁）
    assert sh2.allow(2 * 1024 * 1024, 1.5, 20000) is True
