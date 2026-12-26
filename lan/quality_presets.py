"""对标四维画质引擎核心（纯标准库、纯内存、可独立测试）。

参数维度与产品语义参考行业高刷远控（分辨率 / 帧率 / 码率上限 / 色度 4:4:4 四维独立选择，
弱网自动降档只动用户选了「自动」的维度，手动锁定的帧率/分辨率绝不偷改；按设备记忆画质偏好）。
本文件全部代码为本仓库独立实现的 Python 代码（MIT）。
"""
from __future__ import annotations

import collections
import json
import math
import os
import sys
import time

RES_PRESETS = ("auto", "native", 1440, 1080, 720)
FPS_PRESETS = (0, 30, 60, 90, 120, 144)
BITRATE_PRESETS_MBPS = (0, 2, 5, 10, 20, 40, 80)

AUTO_FPS_MAX = 144
AUTO_FPS_FLOOR = 30
SHORT_MIN = 240
SHORT_MAX = 2160
FIT_MAX = 7680
FIT_HZ_MAX = 500

# 自动阶梯降档参数（思路与行业自动 ABR 阶梯一致，阈值在此显式可调）
NEED_SHARE = 0.18            # 当前档位清晰所需码率占自动码率的比例
SHRINK_SEC = 3.0             # 链路不足持续多久降一级
GROW_MARGIN = 1.25           # 升档要求链路码率高于目标档需求的比例
GROW_SEC = 5.0               # 恢复条件需持续秒数
GROW_GAP_SEC = 8.0           # 两次变档最小间隔秒数
GROW_GRACE_SEC = 0.5         # 升档等待期允许累计的短暂抖动秒数
ENC_MIN_SAMPLES = 6          # 编码耗时样本达到该数后才判断过载
ENC_SHRINK_RATIO = 0.85      # 采集+编码耗时超过帧预算该比例判过载
ENC_GROW_RATIO = 0.60        # 预估目标档编码耗时低于帧预算该比例才允许升档

DEFAULT_CHOICE = {"res": "auto", "fps": 0, "mbps": 0, "yuv444": False}


def _to_bool(v, default=False):
    if isinstance(v, bool):
        return v
    if v is None:
        return default
    if isinstance(v, (int, float)):
        return v != 0
    s = str(v).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off", ""):
        return False
    return default


def normalize_choice(raw: dict | None, base: dict | None = None) -> dict:
    """增量合并并规范化四维画质选择，返回 {res, fps, mbps, yuv444}。

    res: "auto" | "native" | int(240..2160 短边像素)
    fps: 0(自动) 或 15..240 整数
    mbps: 0(自动) 或 1..200 整数（兼容 kbps 入参）
    """
    out = dict(DEFAULT_CHOICE)
    if isinstance(base, dict):
        try:
            out = normalize_choice(base, None)
        except Exception:
            out = dict(DEFAULT_CHOICE)
    if not isinstance(raw, dict):
        return out

    if "res" in raw and raw["res"] is not None:
        r = raw["res"]
        if isinstance(r, str):
            rs = r.strip().lower()
            if rs in ("auto", "native"):
                out["res"] = rs
            else:
                try:
                    v = int(float(rs))
                    if SHORT_MIN <= v <= SHORT_MAX:
                        out["res"] = v
                except Exception:
                    pass
        elif isinstance(r, (int, float)) and not isinstance(r, bool):
            v = int(r)
            if SHORT_MIN <= v <= SHORT_MAX:
                out["res"] = v

    if "fps" in raw and raw["fps"] is not None:
        try:
            f = int(float(raw["fps"]))
            if f == 0:
                out["fps"] = 0
            elif 15 <= f <= 240:
                out["fps"] = f
        except Exception:
            pass

    mbps_key = "mbps" if "mbps" in raw else ("kbps" if "kbps" in raw else None)
    if mbps_key is not None and raw[mbps_key] is not None:
        try:
            val = float(raw[mbps_key])
            if mbps_key == "kbps":
                val = round(val / 1000.0)
            m = int(val)
            if m == 0:
                out["mbps"] = 0
            elif 1 <= m <= 200:
                out["mbps"] = m
        except Exception:
            pass

    if "yuv444" in raw and raw["yuv444"] is not None:
        out["yuv444"] = _to_bool(raw["yuv444"], out["yuv444"])
    return out


def normalize_fit(raw: dict | None, base=(0, 0, 0)) -> tuple[int, int, int]:
    """规范化 (fit_w, fit_h, fit_hz)。"""
    fw, fh, fhz = base if isinstance(base, tuple) and len(base) == 3 else (0, 0, 0)
    if not isinstance(raw, dict):
        return int(fw), int(fh), int(fhz)

    def _clamp_int(v, lo, hi, cur):
        try:
            iv = int(float(v))
            return iv if lo <= iv <= hi else cur
        except Exception:
            return cur

    if "fit_w" in raw:
        fw = _clamp_int(raw["fit_w"], 0, FIT_MAX, fw)
    if "fit_h" in raw:
        fh = _clamp_int(raw["fit_h"], 0, FIT_MAX, fh)
    if "fit_hz" in raw:
        fhz = _clamp_int(raw["fit_hz"], 0, FIT_HZ_MAX, fhz)
    return int(fw), int(fh), int(fhz)


def auto_kbps(w: float, h: float, fps: float) -> int:
    """自动码率上限（kbps），以 1080p@30fps=10Mbps、1080p@60fps=20Mbps 为基准随像素和帧率比例伸缩。

    帧率超过 60 后按平方根放缓增长，避免高刷屏码率平方级爆炸；夹在 2~150 Mbps 之间。
    """
    try:
        pixels = max(1.0, float(w) * float(h)) / (1920.0 * 1080.0)
        f = max(1.0, float(fps))
    except Exception:
        return 20000
    per_fps = (f / 30.0) if f <= 60.0 else (math.sqrt(f / 60.0) * 2.0)
    kbps = 10000.0 * pixels * per_fps
    return int(round(max(2000.0, min(150000.0, kbps))))


def auto_fps_target(fps_req: int, fit_hz: int, host_hz: int) -> int:
    """求自动或手动帧率的实际目标 fps。

    自动：取主控屏幕刷新率（fit_hz>0 时用，否则用被控刷新率或 60）与被控刷新率、上限 144 的最小值；
    手动：取用户所选 fps，同时不超过被控屏幕物理刷新率（若已知且在 24~500Hz 合理区间）。
    """
    hh = int(host_hz or 0)
    fh = int(fit_hz or 0)
    host_cap = hh if 24 <= hh <= 500 else 0
    if fps_req == 0:
        base = fh if fh > 1 else (hh if hh > 1 else 60)
        target = min(base, AUTO_FPS_MAX)
        if host_cap:
            target = min(target, host_cap)
        return max(15, int(target))
    target = int(fps_req)
    if host_cap:
        target = min(target, host_cap)
    return max(1, int(target))


def _even(v: float) -> int:
    return max(2, int(round(v)) & ~1)


def fit_size(full_w: int, full_h: int, res_choice, fit_w: int = 0, fit_h: int = 0) -> tuple[int, int]:
    """按分辨率选择求编码尺寸：绝不放大超过原生尺寸，宽高取偶数对齐。

    - native：保持原生分辨率。
    - auto：装进主控屏幕框 fit_w×fit_h（横竖屏方向自动对齐被控，上限 4K），弱网允许后续阶梯缩小。
    - 整数短边 s：短边不超过 s，长边按原比例缩放（不受 fit 框限制）。
    """
    w0 = max(2, int(full_w or 0))
    h0 = max(2, int(full_h or 0))
    scale = 1.0
    if res_choice == "native":
        return _even(w0), _even(h0)
    if res_choice == "auto":
        fw, fh = int(fit_w or 0), int(fit_h or 0)
        if fw > 0 and fh > 0:
            if (w0 < h0) != (fw < fh):
                fw, fh = fh, fw
            fw = min(fw, 3840)
            fh = min(fh, 2160)
            scale = min(1.0, fw / float(w0), fh / float(h0))
    else:
        try:
            s = int(res_choice)
            if s > 0:
                scale = min(1.0, float(s) / float(min(w0, h0)))
        except Exception:
            pass
    return _even(w0 * scale), _even(h0 * scale)


def max_kbps_for(choice: dict, w: int, h: int, fps: int) -> int:
    m = int(choice.get("mbps", 0) or 0)
    return m * 1000 if m > 0 else auto_kbps(w, h, fps)


def resolve_target(choice: dict, full_w: int, full_h: int, fit_w: int = 0, fit_h: int = 0,
                   fit_hz: int = 0, host_hz: int = 60) -> dict:
    choice = normalize_choice(choice)
    w, h = fit_size(full_w, full_h, choice["res"], fit_w, fit_h)
    auto_fps = choice["fps"] == 0
    fps_eff = auto_fps_target(choice["fps"], fit_hz, host_hz)
    return {
        "w": w, "h": h, "fps": fps_eff,
        "auto_res": choice["res"] == "auto", "auto_fps": auto_fps,
        "max_kbps": max_kbps_for(choice, w, h, fps_eff),
    }


def build_steps(choice: dict, full_w: int, full_h: int, fit_w: int = 0, fit_h: int = 0,
                fit_hz: int = 0, host_hz: int = 60) -> list[tuple[int, int, int]]:
    """生成弱网自动阶梯（从最好到最保守）。

    只有「自动分辨率」才允许插入更小分辨率阶梯（1080p→720p 短边，像素至少缩小 20% 才列入）；
    只有「自动帧率」才允许在最小分辨率上插入 60fps 与 30fps 下限档；手动锁定项绝不列入阶梯。
    """
    choice = normalize_choice(choice)
    base = resolve_target(choice, full_w, full_h, fit_w, fit_h, fit_hz, host_hz)
    steps = [(base["w"], base["h"], base["fps"])]
    if choice["res"] == "auto":
        for short in (1080, 720):
            sw, sh = fit_size(full_w, full_h, short, 0, 0)
            lw, lh = steps[-1][0], steps[-1][1]
            if (sw * sh) * 10 < (lw * lh) * 8:
                steps.append((sw, sh, base["fps"]))
    if choice["fps"] == 0:
        sw, sh = steps[-1][0], steps[-1][1]
        if base["fps"] > 60 and (sw, sh, 60) not in steps:
            steps.append((sw, sh, 60))
        if base["fps"] > AUTO_FPS_FLOOR and (sw, sh, AUTO_FPS_FLOOR) not in steps:
            steps.append((sw, sh, AUTO_FPS_FLOOR))
    return steps


class QualityAutoStepper:
    """慢链路/编码过载自动降档阶梯状态机（只调自动维度，尊重手动锁定项）。

    用法：每次画质选择或显示器尺寸变化调用 pick() 得到当前档位；
    每帧编码后调用 observe(cap_ms)；每次收到链路反馈（如每 0.5~2s）调用 step(link_kbps, rtt_ms, now)。
    """

    def __init__(self):
        self.level = 0
        self.last_reason = "steady"
        self._key = None
        self._full = None
        self._steps: list[tuple[int, int, int]] = []
        self._choice = dict(DEFAULT_CHOICE)
        self._adaptive = True
        self._pending = None
        self._last_ts = None
        self._last_change = 0.0
        self._enc_ewma = 0.0
        self._enc_samples = 0

    def _fingerprint(self, choice, full_w, full_h, fit_w, fit_h, fit_hz, host_hz):
        # 故意不包含 mbps：用户改码率上限只原地调整，不应把已经降下去的档位弹回重抖（行业惯例）
        fw = fit_w if choice["res"] == "auto" else 0
        fh = fit_h if choice["res"] == "auto" else 0
        fhz = fit_hz if choice["fps"] == 0 else 0
        return (choice["res"], choice["fps"], choice["yuv444"], fw, fh, fhz, int(full_w), int(full_h))

    def pick(self, choice, full_w, full_h, fit_w=0, fit_h=0, fit_hz=0, host_hz=60,
             adaptive=True, now=None) -> dict:
        choice = normalize_choice(choice)
        ts = time.monotonic() if now is None else float(now)
        key = self._fingerprint(choice, full_w, full_h, fit_w, fit_h, fit_hz, host_hz)
        if key != self._key or self._last_ts is None:
            self._key = key
            self._steps = build_steps(choice, full_w, full_h, fit_w, fit_h, fit_hz, host_hz)
            self.level = 0
            self._pending = None
            self._enc_ewma = 0.0
            self._enc_samples = 0
            self.last_reason = "steady"
            self._last_change = ts
        else:
            # 自动模式配置（adaptive）变化时更新
            pass
        self._last_ts = ts
        self._choice = choice
        self._adaptive = bool(adaptive)
        self._full = (int(full_w), int(full_h))
        self._extra = {"fit_w": fit_w, "fit_h": fit_h, "fit_hz": fit_hz, "host_hz": host_hz}
        if not self._adaptive:
            eff_level = 0
            w, h, fps = self._steps[0]
            reason = "locked" if self._choice["fps"] != 0 or self._choice["res"] != "auto" else "adaptive_off"
        else:
            eff_level = self.level
            w, h, fps = self._steps[min(self.level, len(self._steps) - 1)]
            reason = self.last_reason
        return {
            "w": w, "h": h, "fps": fps,
            "level": eff_level, "steps_total": len(self._steps),
            "max_kbps": max_kbps_for(choice, w, h, fps),
            "downgraded": eff_level > 0, "reason": reason,
        }

    def observe(self, cap_ms: float):
        try:
            v = float(cap_ms)
        except Exception:
            return
        if v < 0 or v > 60000:
            return
        if self._enc_samples == 0:
            self._enc_ewma = v
        else:
            self._enc_ewma = 0.8 * self._enc_ewma + 0.2 * v
        self._enc_samples += 1

    def _need_kbps(self, i: int) -> float:
        w, h, f = self._steps[i]
        return auto_kbps(w, h, f) * NEED_SHARE

    def _enc_can_grow(self, i: int) -> bool:
        if self._enc_samples < ENC_MIN_SAMPLES:
            return True
        cur_w, cur_h, _ = self._steps[self.level]
        tw, th, tf = self._steps[i]
        cur_px = max(1.0, cur_w * cur_h)
        est_ms = self._enc_ewma * ((tw * th) / cur_px)
        budget_ms = 1000.0 / max(1, tf)
        return est_ms <= budget_ms * ENC_GROW_RATIO

    def step(self, link_kbps: float, rtt_ms: float, now: float) -> tuple[bool, dict]:
        ts = float(now)
        if self._last_ts is None:
            self._last_ts = ts
        dt = max(0.0, min(30.0, ts - self._last_ts))
        self._last_ts = ts

        if not self._adaptive or not self._steps:
            self._pending = None
            return False, self._current_info("adaptive_off")

        steps = self._steps
        level = min(self.level, len(steps) - 1)
        self.level = level
        cur_w, cur_h, cur_fps = steps[level]
        budget_ms = 1000.0 / max(1, cur_fps)
        manual_cap = self._choice["mbps"] > 0

        # 编码过载：采集+编码耗时超预算比例，跨级找能胜任的更低档
        enc_overloaded = (self._enc_samples >= ENC_MIN_SAMPLES
                          and self._enc_ewma > budget_ms * ENC_SHRINK_RATIO)
        # 链路喂不饱：未设手动码率上限时按实际发送码率判断；手动限了码率时改看高延迟避免死循环误判
        try:
            lk = float(link_kbps or 0)
            rt = float(rtt_ms or 0)
        except Exception:
            lk, rt = 0.0, 0.0
        if manual_cap:
            link_starved = (lk > 0 and rt >= 150.0)
        else:
            link_starved = (lk > 0 and lk < self._need_kbps(level))

        want = None  # (target_level, after_sec, reason)
        if level + 1 < len(steps) and enc_overloaded:
            target = len(steps) - 1
            for i in range(level + 1, len(steps)):
                tw, th, tf = steps[i]
                est_ms = self._enc_ewma * ((tw * th) / max(1.0, cur_w * cur_h))
                if est_ms <= (1000.0 / max(1, tf)) * ENC_SHRINK_RATIO:
                    target = i
                    break
            want = (target, SHRINK_SEC, "encoder")
        elif level + 1 < len(steps) and link_starved:
            want = (level + 1, SHRINK_SEC, "link")
        elif level > 0 and (ts - self._last_change) >= GROW_GAP_SEC:
            for i in range(0, level):
                rate_ok = (rt < 100.0) if manual_cap else (lk >= GROW_MARGIN * self._need_kbps(i))
                if rate_ok and self._enc_can_grow(i):
                    want = (i, GROW_SEC, "recover")
                    break

        if want is None:
            p = self._pending
            if p is not None and p["level"] < self.level:
                # 恢复升档等待期遇到短暂抖动：累计宽限不超过 GROW_GRACE_SEC 不打断计时
                p["interrupted"] = True
                p["interrupt_time"] += dt
                if p["grace_used"] + p["interrupt_time"] > GROW_GRACE_SEC:
                    self._pending = None
            else:
                self._pending = None
            return False, self._current_info()

        target_level, after_sec, reason = want
        p = self._pending
        if p is None or p["level"] != target_level:
            p = {"level": target_level, "after": after_sec, "elapsed": 0.0,
                 "grace_used": 0.0, "interrupted": False, "interrupt_time": 0.0, "reason": reason}
            self._pending = p
        elif p["interrupted"]:
            # 从短暂中断恢复
            p["grace_used"] += p["interrupt_time"]
            p["interrupt_time"] = 0.0
            p["interrupted"] = False
            if p["grace_used"] > GROW_GRACE_SEC:
                p["elapsed"] = 0.0
                p["grace_used"] = 0.0
        p["elapsed"] += dt

        if p["elapsed"] + 1e-9 >= after_sec:
            if reason == "recover" and (ts - self._last_change) < GROW_GAP_SEC:
                return False, self._current_info()
            self.level = target_level
            self.last_reason = reason
            self._last_change = ts
            self._pending = None
            return True, self._current_info()

        return False, self._current_info()

    def _current_info(self, reason=None) -> dict:
        lv = self.level if self._adaptive else 0
        lv = min(lv, max(0, len(self._steps) - 1)) if self._steps else 0
        if self._steps:
            w, h, fps = self._steps[lv]
            mk = max_kbps_for(self._choice, w, h, fps)
        else:
            w, h, fps, mk = 0, 0, 0, 0
        return {
            "w": w, "h": h, "fps": fps, "level": lv,
            "steps_total": len(self._steps), "max_kbps": mk,
            "downgraded": lv > 0, "reason": reason or (self.last_reason if self._adaptive else "adaptive_off"),
        }


class BitrateLimiter:
    """JPEG 码率上限执行器：通过滑动窗口字节统计微调实际 JPEG quality，使发送码率收敛到上限内。"""

    def __init__(self, base_quality: int = 80, window: float = 1.2):
        self.base_quality = float(max(25, min(95, base_quality)))
        self.q = self.base_quality
        self.window = float(window)
        self._samples = collections.deque()
        self._started = None

    def set_max_kbps(self, max_kbps: int):
        self._max_kbps = max(0, int(max_kbps or 0))

    def set_base_quality(self, q: float):
        self.base_quality = float(max(25, min(95, q)))
        self.q = min(self.q, self.base_quality)

    def on_sent(self, nbytes: int, now: float, max_kbps: int, active: bool = False) -> int:
        if self._started is None:
            self._started = now
            self._max_kbps = max(0, int(max_kbps or 0))
        self._max_kbps = max(0, int(max_kbps or 0))
        self._samples.append((float(now), max(0, int(nbytes))))
        while self._samples and self._samples[0][0] < now - self.window:
            self._samples.popleft()

        floor = 40.0 if active else 25.0
        base = self.base_quality
        if self._max_kbps <= 0 or not self._samples:
            self.q = base
            return int(round(self.q))

        total = sum(b for _, b in self._samples)
        span = min(self.window, max(0.25, now - self._started))
        kbps = (total * 8.0) / span / 1000.0
        mk = float(self._max_kbps)

        if kbps > mk * 1.05:
            ratio = min(4.0, kbps / mk)
            drop = max(0.8, self.q * 0.05 * ratio)
            self.q = max(floor, self.q - drop)
        elif kbps < mk * 0.70 and self.q < base:
            self.q = min(base, self.q + 0.4)
        elif kbps < mk * 0.85 and self.q < base:
            self.q = min(base, self.q + 0.15)
        # 0.85~1.05 为稳态死区，保持不动防振荡
        return int(round(max(floor, min(base, self.q))))


class QualityPrefsStore:
    """按被控设备名持久化画质偏好（原子写，损坏备份 .bad）。"""

    def __init__(self, path: str, autosave: bool = False):
        self.path = str(path)
        self.autosave = bool(autosave)
        self._data = {}
        self.load()

    def load(self):
        try:
            if not os.path.exists(self.path):
                return
            with open(self.path, "r", encoding="utf-8") as f:
                obj = json.load(f)
            if isinstance(obj, dict):
                dev = obj.get("devices", obj)
                if isinstance(dev, dict):
                    out = {}
                    for k, v in dev.items():
                        if isinstance(v, dict) and isinstance(k, str) and k:
                            c = v.get("choice", v)
                            out[k] = normalize_choice(c)
                    self._data = out
        except Exception:
            try:
                import shutil
                shutil.copyfile(self.path, self.path + ".bad")
            except Exception:
                pass
            self._data = {}

    def save(self):
        folder = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(folder, exist_ok=True)
        tmp = "%s.tmp.%d" % (self.path, os.getpid())
        payload = {"version": 1, "devices": self._data}
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    def get(self, device: str) -> dict | None:
        v = self._data.get(str(device or ""))
        return dict(v) if v is not None else None

    def set(self, device: str, choice: dict, save: bool | None = None) -> dict:
        name = str(device or "").strip()
        c = normalize_choice(choice)
        if not name:
            return c
        self._data[name] = dict(c)
        if self.autosave or save:
            try:
                self.save()
            except Exception:
                pass
        return c

    def remove(self, device: str):
        if self._data.pop(str(device or ""), None) is not None:
            try:
                self.save()
            except Exception:
                pass

    def all(self) -> dict:
        return {k: dict(v) for k, v in self._data.items()}


def get_host_refresh_hz(monitor_index: int = 1) -> int:
    """尽力获取被控主显示器刷新率 Hz（Windows 用 EnumDisplaySettingsW；失败或其它平台返回 0）。"""
    if sys.platform != "win32":
        return 0
    try:
        import ctypes
        from ctypes import wintypes

        class _DEVMODE(ctypes.Structure):
            _fields_ = [
                ("dmDeviceName", wintypes.WCHAR * 32),
                ("dmSpecVersion", wintypes.WORD),
                ("dmDriverVersion", wintypes.WORD),
                ("dmSize", wintypes.WORD),
                ("dmDriverExtra", wintypes.WORD),
                ("dmFields", wintypes.DWORD),
                ("dmPositionX", ctypes.c_long),
                ("dmPositionY", ctypes.c_long),
                ("dmDisplayOrientation", wintypes.DWORD),
                ("dmDisplayFixedOutput", wintypes.DWORD),
                ("dmColor", ctypes.c_short),
                ("dmDuplex", ctypes.c_short),
                ("dmYResolution", ctypes.c_short),
                ("dmTTOption", ctypes.c_short),
                ("dmCollate", ctypes.c_short),
                ("dmFormName", wintypes.WCHAR * 32),
                ("dmLogPixels", wintypes.WORD),
                ("dmBitsPerPel", wintypes.DWORD),
                ("dmPelsWidth", wintypes.DWORD),
                ("dmPelsHeight", wintypes.DWORD),
                ("dmDisplayFlags", wintypes.DWORD),
                ("dmDisplayFrequency", wintypes.DWORD),
            ]

        dm = _DEVMODE()
        dm.dmSize = ctypes.sizeof(_DEVMODE)
        ok = ctypes.windll.user32.EnumDisplaySettingsW(None, -1, ctypes.byref(dm))  # ENUM_CURRENT_SETTINGS=-1
        hz = int(dm.dmDisplayFrequency) if ok else 0
        return hz if 24 <= hz <= 500 else 0
    except Exception:
        return 0


class TokenBucketShaper:
    """发送侧令牌桶流量整形（外环硬上限）：确保实际发送码率严格不超 max_kbps。

    与内环 BitrateLimiter（调 JPEG quality）配合：内环看编码器原始输出字节调画质，
    外环在 quality 压到 floor 仍超带宽时按预算抽帧限流，避免帧率/画质振荡或上限失守。
    采用透支记账：超大单帧不会因桶容量上限而永久卡死，而是欠账后靠时间补回，长期平均码率收敛到 max_kbps。
    """

    def __init__(self, burst_sec: float = 0.5):
        self.burst_sec = max(0.1, min(2.0, float(burst_sec)))
        self._tokens = None
        self._last_ts = None

    def reset(self):
        self._tokens = None
        self._last_ts = None

    def allow(self, nbytes: int, now: float, max_kbps: int) -> bool:
        mk = int(max_kbps or 0)
        now = float(now)
        if mk <= 0:
            # 不限制码率：清空欠账直通
            self._tokens = None
            self._last_ts = now
            return True
        rate_bytes = mk * 1000.0 / 8.0  # 字节/秒（Mbps 标准 10^6 bit 定义，与 nbytes 单位一致）
        cap = max(64 * 1024.0, rate_bytes * self.burst_sec)
        if self._tokens is None or self._last_ts is None:
            # 初始令牌从 0 起步：首帧零延迟透支放行，但不白送整桶突发额度，首窗口起码率即精准收敛
            self._tokens = 0.0
            self._last_ts = now
        else:
            dt = max(0.0, min(5.0, now - self._last_ts))
            self._last_ts = now
            self._tokens = min(cap, self._tokens + dt * rate_bytes)
        if self._tokens < 0.0:
            # 仍在偿还上一帧超大包欠账：本帧跳过不发送
            return False
        self._tokens -= max(0, int(nbytes))
        return True
