"""画质自适应闭环 + 推流统计 + 卡顿诊断（接口契约 §1.3 / §1.4）。

仅使用 Python 标准库；不 import ``monitor-lan``。

模块职责：
- :class:`AdaptiveController`：根据近 12 条 RTT 样本与手机回传 recv_fps 计算降级
  压力（pressure），按 0.5 档步进维护 score，映射到 fps / quality / max_dim。
- :class:`StreamStats`：滑动窗口统计出帧 fps、码率、跳帧/丢帧、RTT 与出帧耗时。
- :func:`diagnose_advice`：按固定优先级给出中文诊断短句与级别。
"""

import collections
import math
import time


# --------------------------------------------------------------------------- #
# 数值校验与统计小工具
# --------------------------------------------------------------------------- #

def _is_number(x):
    """bool 不是合法数字（契约明确排除 bool）。"""
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _valid_nonneg(x):
    """合法、非负、非 NaN、非 inf 的数字。"""
    if not _is_number(x):
        return False
    if math.isnan(x) or math.isinf(x):
        return False
    return x >= 0


def _median(values):
    """中位数；空列表返回 0。"""
    n = len(values)
    if n == 0:
        return 0
    s = sorted(values)
    mid = n // 2
    if n % 2 == 1:
        return s[mid]
    return (s[mid - 1] + s[mid]) / 2.0


def _percentile_nearest_rank(values, p):
    """近秩百分位，p ∈ (0, 1]；空列表返回 0。"""
    n = len(values)
    if n == 0:
        return 0
    if n == 1:
        return values[0]
    rank = math.ceil(p * n)
    rank = max(1, min(n, rank))
    return sorted(values)[rank - 1]


# --------------------------------------------------------------------------- #
# 自适应控制器
# --------------------------------------------------------------------------- #

class AdaptiveController:
    """根据网络压力自动在基准档与降级档之间切换。

    参数:
        base_fps: 基准目标 fps。
        base_quality: 基准 JPEG 质量（0–100）。
        base_max_dim: 基准长边像素。
        enabled: 是否开启自适应；关闭时 tick 恒输出基准参数。
    """

    def __init__(self, base_fps=3, base_quality=70, base_max_dim=1280, enabled=True):
        self.base_fps = base_fps
        self.base_quality = base_quality
        self.base_max_dim = base_max_dim
        self.enabled = bool(enabled)

        self.score = 0.0
        self.min_interval = 2.0
        self._last_tick = 0.0
        self._first_tick = True
        self.rtts = collections.deque(maxlen=12)

        self._recv_fps = None
        self._kbps = None
        self._last_params = (base_fps, base_quality, base_max_dim)

    # ----------------------------- 外部配置 ----------------------------- #

    def set_enabled(self, enabled):
        """开关自适应。关闭后 score 立即复位为 0，后续 tick 输出基准参数。"""
        self.enabled = bool(enabled)
        if not self.enabled:
            self.score = 0.0

    def configure(self, base_fps, base_quality, base_max_dim):
        """切换推流模式时重置基准：清空旧样本与降级残留，下一次 tick 立即计分。"""
        self.base_fps = base_fps
        self.base_quality = base_quality
        self.base_max_dim = base_max_dim
        self.score = 0.0
        self.rtts.clear()
        self._recv_fps = None
        self._kbps = None
        self._first_tick = True
        self._last_tick = 0.0
        self._last_params = (base_fps, base_quality, base_max_dim)

    def update_feedback(self, rtt_ms, now=None, recv_fps=None, kbps=None):
        """记录一条手机回传反馈。

        非法 RTT（None / 非数字 / bool / NaN / inf / 负值）被忽略；
        recv_fps / kbps 非空且合法时记录最近值供 tick 参考。
        """
        if _valid_nonneg(rtt_ms):
            self.rtts.append(float(rtt_ms))
        if recv_fps is not None and _valid_nonneg(recv_fps):
            self._recv_fps = float(recv_fps)
        if kbps is not None and _valid_nonneg(kbps):
            self._kbps = float(kbps)

    # ----------------------------- 内部计算 ----------------------------- #

    @staticmethod
    def _quantize(score):
        """按 0.5 档向下量化；接近 0（>= -1e-6）直接归 0。"""
        if score >= -1e-6:
            return 0.0
        return math.floor(score * 2 + 1e-6) / 2.0

    def _map_params(self, score_q):
        """把量化档位 score_q 映射为 (fps, quality, max_dim)。"""
        if score_q >= 0:
            fps = self.base_fps
            quality = min(92, self.base_quality)
            max_dim = self.base_max_dim
        else:
            d = -score_q  # 0.5 .. 6.0

            quality = max(40, int(round((self.base_quality - d * 7) / 5.0)) * 5)
            quality = min(95, quality)

            if d <= 3.5:
                fps = self.base_fps
            else:
                fps = max(1, int(round(self.base_fps - (d - 3.5))))
            fps = max(1, fps)

            if d < 5.0:
                max_dim = self.base_max_dim
            else:
                m = self.base_max_dim
                if m >= 1600:
                    mapped = 1280
                elif m >= 1440:
                    mapped = 1280
                elif m >= 1280:
                    mapped = 960
                elif m >= 1024:
                    mapped = 960
                else:
                    mapped = 720
                # 保证不大于基准长边、不小于 720。
                mapped = max(720, min(mapped, m))
                max_dim = mapped

        return int(fps), int(quality), int(max_dim)

    def _pressure(self, vals):
        """根据 RTT 中位数档位 + recv_fps 过低惩罚计算 pressure。"""
        pressure = 0.0
        if len(vals) >= 3:
            p50 = _median(vals)
            if p50 <= 200:
                pressure = 0.0
            elif p50 <= 350:
                pressure = 0.3
            elif p50 <= 600:
                pressure = 1.0
            elif p50 <= 1000:
                pressure = 2.5
            else:
                pressure = 4.0

        # 手机实际收到帧率明显低于当前目标 fps 时，追加一档压力。
        if self._recv_fps is not None and self._recv_fps > 0:
            target_fps, _, _ = self._map_params(self._quantize(self.score))
            if target_fps >= 3 and self._recv_fps < target_fps * 0.55:
                pressure += 1.0
        return pressure

    # ------------------------------- tick ------------------------------- #

    def tick(self, now=None) -> dict:
        """返回当前档位参数。

        节流窗口内的重复 tick 不重复计分、不刷新 ``_last_tick``，
        直接按当前已量化的 score_q 计算并返回 ``changed=False``。
        """
        if now is None:
            now = time.monotonic()

        vals = sorted(self.rtts)
        rtt_p50 = int(round(_median(vals))) if vals else 0
        rtt_p95 = int(round(_percentile_nearest_rank(vals, 0.95))) if vals else 0

        score_q_current = self._quantize(self.score)

        throttled = (
            not self._first_tick
            and now - self._last_tick < self.min_interval - 1e-9
        )
        if throttled:
            fps, quality, max_dim = self._map_params(score_q_current)
            return {
                "changed": False,
                "fps": fps,
                "quality": quality,
                "max_dim": max_dim,
                "level": score_q_current,
                "rtt_p50": rtt_p50,
                "rtt_p95": rtt_p95,
            }

        pressure = self._pressure(vals)

        if not self.enabled:
            self.score = 0.0
        elif pressure >= 2.0:
            self.score = max(-6.0, self.score - 1.0)
        elif pressure >= 0.8:
            self.score = max(-6.0, self.score - 0.5)
        elif pressure == 0.0:
            # 只恢复到 0 基准，宁稳勿飙。
            self.score = min(0.0, self.score + 0.2)
        # 0 < pressure < 0.8：score 保持不变

        score_q = self._quantize(self.score)
        fps, quality, max_dim = self._map_params(score_q)

        changed = (fps, quality, max_dim) != self._last_params
        self._last_params = (fps, quality, max_dim)
        self._last_tick = now
        self._first_tick = False

        return {
            "changed": changed,
            "fps": fps,
            "quality": quality,
            "max_dim": max_dim,
            "level": score_q,
            "rtt_p50": rtt_p50,
            "rtt_p95": rtt_p95,
        }


# --------------------------------------------------------------------------- #
# 推流统计
# --------------------------------------------------------------------------- #

class StreamStats:
    """滑动窗口统计出帧与网络指标。

    参数:
        window: 最多保留的帧样本数（默认 120）；RTT 样本固定保留最近 30 条。
    """

    def __init__(self, window=120):
        self.window = window
        self.frames = collections.deque(maxlen=window)  # (ts, size_bytes, cap_ms)
        self.rtts = collections.deque(maxlen=30)        # (ts, rtt_ms)
        self.skipped = 0
        self.dropped = 0
        self.recv_fps = 0

    def record_frame(self, size_bytes, cap_ms=0.0, now=None):
        if now is None:
            now = time.time()
        self.frames.append((float(now), float(size_bytes), float(cap_ms)))

    def record_skipped(self, n=1):
        self.skipped += int(n)

    def record_dropped(self, n=1):
        self.dropped += int(n)

    def record_rtt(self, rtt_ms, now=None):
        if now is None:
            now = time.time()
        if _valid_nonneg(rtt_ms):
            self.rtts.append((float(now), float(rtt_ms)))

    def set_recv(self, recv_fps):
        if _valid_nonneg(recv_fps):
            self.recv_fps = float(recv_fps)
        else:
            self.recv_fps = 0

    def snapshot(self, now=None, target_fps=3, quality=70, max_dim=1280) -> dict:
        """生成最近 2.0s 出帧 / 码率、15s 内 RTT、最近 60 帧出帧耗时快照。"""
        if now is None:
            now = time.time()

        # 清理过老样本，防止内存膨胀。
        while self.frames and self.frames[0][0] < now - 15.0:
            self.frames.popleft()
        while self.rtts and self.rtts[0][0] < now - 15.0:
            self.rtts.popleft()

        recent = [f for f in self.frames if now - 2.0 <= f[0] <= now]
        count = len(recent)
        fps = round(count / 2.0, 1)
        total_bytes = sum(f[1] for f in recent)
        kbps = int(total_bytes * 8 / 1000 / 2.0)

        rtt_vals = sorted(r for ts, r in self.rtts if now - 15.0 <= ts <= now)
        rtt_p50 = int(round(_median(rtt_vals))) if rtt_vals else 0
        rtt_p95 = int(round(_percentile_nearest_rank(rtt_vals, 0.95))) if rtt_vals else 0

        cap_vals = sorted(c for _, _, c in list(self.frames)[-60:])
        cap_p50 = int(round(_median(cap_vals))) if cap_vals else 0
        cap_p95 = int(round(_percentile_nearest_rank(cap_vals, 0.95))) if cap_vals else 0

        return {
            "fps": fps,
            "kbps": kbps,
            "skipped": self.skipped,
            "dropped": self.dropped,
            "rtt_p50": rtt_p50,
            "rtt_p95": rtt_p95,
            "cap_ms_p50": cap_p50,
            "cap_ms_p95": cap_p95,
            "recv_fps": self.recv_fps,
        }


# --------------------------------------------------------------------------- #
# 诊断结论
# --------------------------------------------------------------------------- #

def diagnose_advice(stats: dict) -> tuple[str, str]:
    """按固定优先级返回 ``(hint 中文短句, hint_level)``。

    字段缺失或类型异常时按 0 处理，绝不抛异常。
    """
    s = stats if isinstance(stats, dict) else {}

    def _num(key, default=0.0):
        v = s.get(key, default)
        try:
            if v is None:
                return default
            return float(v)
        except (TypeError, ValueError):
            return default

    rtt_p95 = _num("rtt_p95")
    cap_p95 = _num("cap_ms_p95")
    fps = _num("fps")
    target_fps = _num("target_fps", 3.0)

    if rtt_p95 >= 600:
        return ("网络延迟很高（RTT p95 %dms），已尝试自动降画质" % int(rtt_p95), "bad")
    if rtt_p95 >= 280:
        return ("网络抖动偏大（RTT p95 %dms），如卡顿可切省流档" % int(rtt_p95), "warn")
    if cap_p95 >= 120:
        return ("电脑出帧耗时偏高（p95 %dms），可能被 CPU/显卡负载拖累" % int(cap_p95), "warn")
    if target_fps >= 3 and 0 < fps < target_fps * 0.5:
        return ("出帧低于目标（%.1f / %dfps）" % (fps, int(target_fps)), "warn")
    return ("推流链路正常", "ok")
