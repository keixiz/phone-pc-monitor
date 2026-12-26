"""虚拟显示器管理（Windows，配合现成 IddCx 虚拟显示驱动）。

我们不做驱动（那是 SudoVDA / MikeTheTech VDD 这类开源驱动的活，对标项目为此专门维护了一条
驱动编译+签名流水线），我们做的是驱动之上的「管理器」这一层：

  1. 插槽持久化：固定最多 4 个虚拟屏插槽（vd1..vd4），各自记住分辨率 / 刷新率 / 摆放位置，
     用户调好一次，以后一键启用就是这个参数。
  2. 状态机与断线宽限回收：idle → active ⇄ grace → idle。
     所有手机端都断开时，虚拟屏先进入 grace 保留 grace_seconds 秒（人切后台回微信、
     网络抖一下再回来，画面现场还在）；超时再回收，并恢复之前的物理屏拓扑。
  3. 拓扑级物理熄屏（比 Toplevel 黑遮罩彻底）：启用虚拟屏后，把物理显示器在显示拓扑里
     设为「断开」，屏幕是真黑、鼠标移动也唤不醒、旁边的人看不到。
     做法：断开前完整抓取当前激活拓扑快照（QueryDisplayConfig），恢复时原样回放；
     若插槽回收失败也保证至少保留一台激活显示器，绝不把用户电脑搞成黑屏无输出。
  4. 纯逻辑与 Win32 分离：VDisplayManager 不 import ctypes / 不 import monitor-lan，
     所有系统调用走注入的 backend、钩子走回调，因此状态机和拓扑规划都能在 Linux CI 上测。
"""
import ctypes
import logging
import os
import struct
import sys
import threading
import time
from ctypes import wintypes

log = logging.getLogger(__name__)

# ---- 参数边界（越界一律拒绝并给出中文原因，不静默夹值，避免「设了 240Hz 结果悄悄变 60」） ----
MIN_W, MAX_W = 640, 7680
MIN_H, MAX_H = 480, 4320
ALLOWED_REFRESH = (30, 60, 75, 90, 120, 144, 165, 240)
MIN_GRACE_SECONDS, MAX_GRACE_SECONDS = 0, 600
MAX_SLOTS = 4
SLOT_IDS = tuple("vd%d" % i for i in range(1, MAX_SLOTS + 1))
DEFAULT_SLOT_MODE = (1920, 1080, 60)

# 常见虚拟显示驱动的硬件 ID / 名称关键词（用于在系统显示器里认出哪台是虚拟屏）
VIRTUAL_DRIVER_KEYWORDS = (
    "iddcx", "sudovda", "mttvdd", "usbmmidd", "virtual display",
    "parsec vdd", "itsmikethetech", "vdd", "indirect display",
)

DRIVER_GUIDE = (
    "虚拟屏需要先在电脑上装一次开源虚拟显示驱动（二选一）："
    "① MikeTheTech 的 Virtual Display Driver（IddCx，GitHub: VirtualDrivers/Virtual-Display-Driver）；"
    "② SudoVDA（GitHub: SudoMaker/SudoVDA）。装好后这里会自动识别，无需重启本程序。"
)


def validate_mode(width, height, refresh):
    """校验分辨率与刷新率，返回 (ok, message, (w, h, r))。"""
    try:
        w, h, r = int(width), int(height), int(refresh)
    except Exception:
        return False, "分辨率或刷新率不是整数", None
    if not (MIN_W <= w <= MAX_W) or not (MIN_H <= h <= MAX_H):
        return False, "分辨率需在 %d×%d ~ %d×%d 之间（收到 %d×%d）" % (
            MIN_W, MIN_H, MAX_W, MAX_H, w, h), None
    if w % 2 != 0 or h % 2 != 0:
        return False, "宽和高都必须是偶数（收到 %d×%d）" % (w, h), None
    if r not in ALLOWED_REFRESH:
        return False, "刷新率仅支持 %s Hz（收到 %d）" % (
            "/".join(str(x) for x in ALLOWED_REFRESH), r), None
    return True, "", (w, h, r)


def looks_virtual(text):
    """按名称 / 硬件 ID 判断是否虚拟显示驱动。"""
    low = str(text or "").lower()
    return any(k in low for k in VIRTUAL_DRIVER_KEYWORDS)


# ======================================================================
# 拓扑断开规划（纯函数，输入普通 dict，方便单测）
# ======================================================================

def plan_physical_disconnect(outputs, keep_name):
    """计算「断开所有物理屏、只保留 keep_name」需要关掉哪些显示器。

    outputs: [{"name","is_virtual","active", ...}]
    安全规则（任一不满足直接拒绝，返回 (False, reason, [])）：
      - keep_name 必须在列表里且当前 active（先确认虚拟屏真的亮了，才动物理屏）
      - keep_name 自身不能被断开
      - 断开之后至少要剩下 1 台激活显示器
    返回 (True, "", [需要断开的 name 列表])
    """
    keep = None
    for o in outputs:
        if o.get("name") == keep_name:
            keep = o
            break
    if keep is None:
        return False, "目标虚拟屏 %s 不在系统显示器列表中" % keep_name, []
    if not keep.get("active"):
        return False, "虚拟屏 %s 尚未激活，拒绝先断开物理屏（防止全黑无输出）" % keep_name, []
    targets = []
    remaining = 0
    for o in outputs:
        if o.get("name") == keep_name:
            remaining += 1
            continue
        if o.get("active") and not o.get("is_virtual"):
            targets.append(o.get("name"))
        elif o.get("active"):
            remaining += 1
    if remaining < 1:
        return False, "断开后没有任何激活显示器，已取消", []
    return True, "", [t for t in targets if t and t != keep_name]


# ======================================================================
# 管理器（平台无关，状态机在这里）
# ======================================================================

class VDisplayManager:
    """虚拟屏插槽与生命周期。

    backend 需实现：
      available() -> (ok, reason)
      list_outputs() -> [ {name, is_virtual, active, width, height, refresh, x, y}, ... ]
      apply_mode(name, w, h, refresh, x=None, y=None) -> (ok, msg)
      capture_topology() -> 可回放的拓扑快照（任意对象）
      restore_topology(snap) -> (ok, msg)
      disconnect_outputs(names, keep_name) -> (ok, msg)   # names 为空时视为成功
      find_mss_index(name) -> int | None                  # 该显示器对应的 mss 编号
    钩子（可选）：
      on_blackout(on: bool)     联动全屏黑遮罩（物理屏拓扑断开前后的双保险）
      on_monitor_switch(idx)    让推流切到虚拟屏（内部会重启采集）
    """

    def __init__(self, backend=None, grace_seconds=30, auto_reclaim=True,
                 auto_disconnect_physical=False, on_blackout=None,
                 on_monitor_switch=None, max_slots=MAX_SLOTS, timer_factory=None):
        self.backend = backend
        self.grace_seconds = max(0, int(grace_seconds))
        self.auto_reclaim = bool(auto_reclaim)
        self.auto_disconnect_physical = bool(auto_disconnect_physical)
        self.on_blackout = on_blackout
        self.on_monitor_switch = on_monitor_switch
        self.max_slots = min(MAX_SLOTS, max(1, int(max_slots)))
        self._timer_factory = timer_factory or _default_timer
        self._lock = threading.RLock()
        self._slots = {}          # slot_id -> {"mode": (w,h,r), "pos": (x,y)|None, "state", "device", "grace_deadline", "last_error"}
        for sid in SLOT_IDS[:self.max_slots]:
            self._slots[sid] = {
                "mode": DEFAULT_SLOT_MODE, "pos": None, "state": "idle",
                "device": None, "grace_deadline": 0.0, "last_error": "",
            }
        self._topology_snapshot = None   # 物理屏断开前的拓扑，用于回收时恢复
        self._blackout_on = False
        self._timers = {}                # slot_id -> Timer

    # ---------- 内部工具 ----------

    def _cancel_timer(self, sid):
        t = self._timers.pop(sid, None)
        if t is not None:
            try:
                t.cancel()
            except Exception:
                pass

    def _schedule_reclaim(self, sid, delay):
        self._cancel_timer(sid)
        if delay <= 0:
            # 立刻回收也放到锁外执行（timer 回调自然在锁外）
            self._run_timer_now(sid)
            return
        t = self._timer_factory(max(0.05, float(delay)), self._timer_fire, args=(sid,))
        try:
            t.daemon = True
        except Exception:
            pass
        self._timers[sid] = t
        try:
            t.start()
        except Exception as e:
            log.warning("启动虚拟屏回收定时器失败: %s", e)

    def _run_timer_now(self, sid):
        self._timer_fire(sid)

    def _timer_fire(self, sid):
        with self._lock:
            slot = self._slots.get(sid)
            if not slot or slot["state"] != "grace":
                return
            if slot["grace_deadline"] and time.time() < slot["grace_deadline"] - 0.05:
                # 定时器提前触发（比如手动 tick 更新过 deadline），重新排
                self._schedule_reclaim(sid, slot["grace_deadline"] - time.time())
                return
        self.disable_slot(sid, reason="viewer 全部断开超过宽限期，自动回收")

    def _virtual_outputs(self):
        if self.backend is None:
            return []
        try:
            outs = self.backend.list_outputs()
        except Exception as e:
            log.warning("读取显示器失败: %s", e)
            return []
        return [o for o in outs if o.get("is_virtual")]

    def _pick_output_for_slot(self, sid):
        """优先绑定本插槽已经认领的设备名，其次找空闲的虚拟显示器输出。"""
        slot = self._slots[sid]
        vouts = self._virtual_outputs()
        if slot["device"] and any(o["name"] == slot["device"] for o in vouts):
            return slot["device"]
        claimed = {s["device"] for k, s in self._slots.items() if k != sid and s["device"]}
        for o in vouts:
            if o["name"] not in claimed:
                return o["name"]
        # 没有空闲虚拟输出口时，若驱动只支持「启用即扩展」，没有设备名就返回 None
        return None

    # ---------- 对外查询 ----------

    def status(self):
        with self._lock:
            ok, reason = (False, "后端未初始化") if self.backend is None else self.backend.available()
            outputs = []
            try:
                outputs = self.backend.list_outputs() if self.backend else []
            except Exception as e:
                reason = reason or ("读取显示器失败: %s" % e)
            slots_out = []
            for sid, s in self._slots.items():
                m = s["mode"]
                slots_out.append({
                    "id": sid, "state": s["state"],
                    "width": m[0], "height": m[1], "refresh": m[2],
                    "pos": list(s["pos"]) if s["pos"] else None,
                    "device": s["device"],
                    "grace_remaining": (max(0, round(s["grace_deadline"] - time.time(), 1))
                                        if s["state"] == "grace" else 0),
                    "last_error": s["last_error"],
                })
            return {
                "type": "vdisplay_state",
                "supported": bool(ok), "reason": "" if ok else (reason or DRIVER_GUIDE),
                "grace_seconds": self.grace_seconds, "auto_reclaim": self.auto_reclaim,
                "auto_disconnect_physical": self.auto_disconnect_physical,
                "physical_disconnected": self._topology_snapshot is not None,
                "slots": slots_out,
                "outputs": outputs,
            }

    def configure(self, grace_seconds=None, auto_reclaim=None, auto_disconnect_physical=None):
        with self._lock:
            if grace_seconds is not None:
                try:
                    g = int(grace_seconds)
                except Exception:
                    return False, "宽限时间必须是整数秒"
                if not (MIN_GRACE_SECONDS <= g <= MAX_GRACE_SECONDS):
                    return False, "宽限时间需在 %d-%d 秒之间" % (MIN_GRACE_SECONDS, MAX_GRACE_SECONDS)
                self.grace_seconds = g
            if auto_reclaim is not None:
                self.auto_reclaim = bool(auto_reclaim)
            if auto_disconnect_physical is not None:
                self.auto_disconnect_physical = bool(auto_disconnect_physical)
            return True, ""

    # ---------- 核心动作 ----------

    def enable_slot(self, sid, width=None, height=None, refresh=None, auto_switch=True):
        """启用插槽：校验参数 → 驱动可用性 → 应用模式 → （可选）断开物理屏 → 切换推流。"""
        with self._lock:
            if sid not in self._slots:
                return False, "未知虚拟屏插槽 %s（可用 %s）" % (sid, "/".join(SLOT_IDS[:self.max_slots]))
            slot = self._slots[sid]
            cur = slot["mode"]
            ok_m, msg, mode = validate_mode(
                cur[0] if width is None else width,
                cur[1] if height is None else height,
                cur[2] if refresh is None else refresh,
            )
            if not ok_m:
                return False, msg
            if self.backend is None:
                return False, "当前环境不支持虚拟屏（仅 Windows）"
            av_ok, av_msg = self.backend.available()
            if not av_ok:
                return False, av_msg or DRIVER_GUIDE

            self._cancel_timer(sid)
            target = self._pick_output_for_slot(sid)
            slot["device"] = target
            if target is None:
                # 驱动还没把虚拟显示器暴露给系统
                slot["state"] = "error"
                slot["last_error"] = "系统里还没出现可用的虚拟显示器，请先安装驱动并确认驱动已启用"
                return False, slot["last_error"]

            ok, msg = self.backend.apply_mode(target, mode[0], mode[1], mode[2], slot["pos"])
            if not ok:
                slot["state"] = "error"
                slot["last_error"] = msg or "设置分辨率失败"
                return False, slot["last_error"]

            # 应用模式后目标一定处于激活；不满足就先恢复，再报错（不做物理屏断开）
            slot.update(mode=mode, state="active", grace_deadline=0.0, last_error="")
            slot["device"] = target

            if self.auto_disconnect_physical:
                self._enter_topology_blackout_locked(keep_name=target)

            if auto_switch and self.on_monitor_switch:
                idx = self._mss_index_safe(target)
                if idx:
                    try:
                        self.on_monitor_switch(idx)
                    except Exception as e:
                        log.warning("切换到虚拟屏推流失败: %s", e)

            if self.on_blackout and (self.auto_disconnect_physical):
                self._set_blackout_locked(True)
            return True, ""

    def _mss_index_safe(self, name):
        if not hasattr(self.backend, "find_mss_index"):
            return None
        try:
            return self.backend.find_mss_index(name)
        except Exception as e:
            log.warning("查找虚拟屏采集序号失败: %s", e)
            return None

    def _enter_topology_blackout_locked(self, keep_name):
        """断开物理屏前先抓快照；已抓过则沿用最早的快照（保证回得去）。"""
        ok_all, _, names = plan_physical_disconnect(self.backend.list_outputs(), keep_name)
        if not ok_all or not names:
            return
        try:
            if self._topology_snapshot is None:
                self._topology_snapshot = self.backend.capture_topology()
        except Exception as e:
            log.warning("抓取显示拓扑快照失败，取消物理屏断开: %s", e)
            self._topology_snapshot = None
            return
        ok, msg = self.backend.disconnect_outputs(names, keep_name)
        if not ok:
            log.warning("断开物理显示器失败（虚拟屏仍可用）: %s", msg)
            # 拓扑没改成，快照作废；恢复交给 restore 时的兜底
            if not any(s["state"] == "active" for k, s in self._slots.items()):
                self._restore_topology_locked()

    def _restore_topology_locked(self):
        if self._topology_snapshot is None:
            return True, ""
        snap = self._topology_snapshot
        self._topology_snapshot = None
        try:
            ok, msg = self.backend.restore_topology(snap)
        except Exception as e:
            ok, msg = False, str(e)
        if not ok:
            log.warning("恢复物理屏拓扑失败: %s", msg)
        return ok, msg

    def _set_blackout_locked(self, on):
        on = bool(on)
        if on == self._blackout_on or self.on_blackout is None:
            return
        try:
            self.on_blackout(on)
            self._blackout_on = on
        except Exception as e:
            log.warning("联动黑屏失败: %s", e)

    def disable_slot(self, sid, reason="手动关闭"):
        with self._lock:
            if sid not in self._slots:
                return False, "未知插槽 %s" % sid
            slot = self._slots[sid]
            self._cancel_timer(sid)
            slot.update(state="idle", grace_deadline=0.0, last_error="")
            any_active = any(s["state"] == "active" for s in self._slots.values())
            if not any_active:
                # 恢复顺序很重要：先把物理屏拓扑放回来，再关黑遮罩，最后才让用户看到桌面
                self._restore_topology_locked()
                self._set_blackout_locked(False)
            return True, ""

    def set_slot_mode(self, sid, width, height, refresh):
        ok_m, msg, mode = validate_mode(width, height, refresh)
        if not ok_m:
            return False, msg
        with self._lock:
            if sid not in self._slots:
                return False, "未知插槽 %s" % sid
            slot = self._slots[sid]
            slot["mode"] = mode
            if slot["state"] in ("active", "grace") and slot["device"] and self.backend is not None:
                ok, msg = self.backend.apply_mode(slot["device"], mode[0], mode[1], mode[2], slot["pos"])
                if not ok:
                    return False, msg
            return True, ""

    # ---------- viewer 连接状态驱动宽限回收 ----------

    def note_viewers(self, count, now=None):
        """告诉管理器当前有几个 viewer。viewer 从有到无：进入 grace；从无到有：取消 grace。"""
        now = time.time() if now is None else now
        with self._lock:
            for sid, slot in self._slots.items():
                if count > 0:
                    if slot["state"] == "grace":
                        slot["state"] = "active"
                        slot["grace_deadline"] = 0.0
                        self._cancel_timer(sid)
                elif self.auto_reclaim:
                    if slot["state"] == "active":
                        slot["state"] = "grace"
                        slot["grace_deadline"] = now + self.grace_seconds
                        if self.grace_seconds <= 0:
                            # 0 秒宽限：不在持锁状态下同步调驱动，交给定时器下一轮立刻收
                            self._schedule_reclaim(sid, 0.05)
                        else:
                            self._schedule_reclaim(sid, self.grace_seconds)

    def tick(self, now=None):
        """主动推进一次到期检查（测试和兜底巡检用；定时器本身也会触发）。"""
        now = time.time() if now is None else now
        due = []
        with self._lock:
            for sid, slot in self._slots.items():
                if slot["state"] == "grace" and now >= slot["grace_deadline"]:
                    due.append(sid)
        for sid in due:
            self.disable_slot(sid, reason="宽限期到，回收")


def _default_timer(seconds, fn, args=()):
    return threading.Timer(seconds, fn, args=args)


# ======================================================================
# Windows 实现（ctypes 调 CCD + ChangeDisplaySettingsEx）
# 注意：以下常量和结构体按 Windows SDK wingdi.h / winuser.h 定义
# ======================================================================

if sys.platform == "win32":
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
else:
    _user32 = None

# ---- CCD 常量（wingdi.h / winuser.h） ----
QDC_ALL_PATHS = 0x00000001
QDC_ONLY_ACTIVE_PATHS = 0x00000002
DISPLAYCONFIG_PATH_ACTIVE = 0x00000001
DISPLAYCONFIG_PATH_MODE_IDX_INVALID = 0xFFFFFFFF
DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME = 1
SDC_APPLY = 0x00000080
SDC_USE_SUPPLIED_DISPLAY_CONFIG = 0x00000020
SDC_SAVE_TO_DATABASE = 0x00000200
SDC_VALIDATE = 0x00000040

# DEVMODE 常量
DM_POSITION = 0x00000020
DM_PELSWIDTH = 0x00080000
DM_PELSHEIGHT = 0x00100000
DM_DISPLAYFREQUENCY = 0x00400000
CDS_UPDATEREGISTRY = 0x00000001
ENUM_CURRENT_SETTINGS = -1
ENUM_REGISTRY_SETTINGS = -2


class _LUID(ctypes.Structure):
    _fields_ = [("LowPart", ctypes.c_uint32), ("HighPart", ctypes.c_int32)]


class _DISPLAYCONFIG_DEVICE_INFO_HEADER(ctypes.Structure):
    _fields_ = [("type", ctypes.c_uint32), ("size", ctypes.c_uint32),
                ("adapterId", _LUID), ("id", ctypes.c_uint32)]


class _PATH_SOURCE(ctypes.Structure):
    _fields_ = [("adapterId", _LUID), ("id", ctypes.c_uint32),
                ("modeInfoIdx", ctypes.c_uint32), ("statusFlags", ctypes.c_uint32)]


class _RATIONAL(ctypes.Structure):
    _fields_ = [("Numerator", ctypes.c_uint32), ("Denominator", ctypes.c_uint32)]


class _PATH_TARGET(ctypes.Structure):
    _fields_ = [("adapterId", _LUID), ("id", ctypes.c_uint32),
                ("modeInfoIdx", ctypes.c_uint32), ("outputTechnology", ctypes.c_uint32),
                ("rotation", ctypes.c_uint32), ("scaling", ctypes.c_uint32),
                ("refreshRate", _RATIONAL), ("scanLineOrdering", ctypes.c_uint32),
                ("targetAvailable", ctypes.c_int32), ("statusFlags", ctypes.c_uint32)]


class _PATH_INFO(ctypes.Structure):
    _fields_ = [("sourceInfo", _PATH_SOURCE), ("targetInfo", _PATH_TARGET),
                ("flags", ctypes.c_uint32)]


class _SRC_MODE(ctypes.Structure):
    _fields_ = [("width", ctypes.c_uint32), ("height", ctypes.c_uint32),
                ("pixelFormat", ctypes.c_uint32), ("pos_x", ctypes.c_int32), ("pos_y", ctypes.c_int32)]


class _TGT_SIGNAL_INFO(ctypes.Structure):
    _fields_ = [("pixelRate", ctypes.c_uint64), ("hSyncFreq", _RATIONAL), ("vSyncFreq", _RATIONAL),
                ("active_w", ctypes.c_uint32), ("active_h", ctypes.c_uint32),
                ("total_w", ctypes.c_uint32), ("total_h", ctypes.c_uint32),
                ("videoStandard", ctypes.c_uint32), ("scanLineOrdering", ctypes.c_uint32)]


class _TGT_MODE(ctypes.Structure):
    _fields_ = [("targetVideoSignalInfo", _TGT_SIGNAL_INFO)]


class _MODE_UNION(ctypes.Union):
    _fields_ = [("targetMode", _TGT_MODE), ("sourceMode", _SRC_MODE), ("raw", ctypes.c_byte * 48)]


class _MODE_INFO(ctypes.Structure):
    _fields_ = [("infoType", ctypes.c_uint32), ("id", ctypes.c_uint32),
                ("adapterId", _LUID), ("u", _MODE_UNION)]


MODE_INFO_SIZE = ctypes.sizeof(_MODE_INFO)


class _DEVMODE(ctypes.Structure):
    _fields_ = [
        ("dmDeviceName", wintypes.WCHAR * 32),
        ("dmSpecVersion", ctypes.c_uint16), ("dmDriverVersion", ctypes.c_uint16),
        ("dmSize", ctypes.c_uint16), ("dmDriverExtra", ctypes.c_uint16),
        ("dmFields", ctypes.c_uint32),
        ("dmPosition_x", ctypes.c_int32), ("dmPosition_y", ctypes.c_int32),
        ("dmDisplayOrientation", ctypes.c_uint32), ("dmDisplayFixedOutput", ctypes.c_uint32),
        ("dmColor", ctypes.c_int16), ("dmDuplex", ctypes.c_int16),
        ("dmYResolution", ctypes.c_int16), ("dmTTOption", ctypes.c_int16),
        ("dmCollate", ctypes.c_int16), ("dmFormName", wintypes.WCHAR * 32),
        ("dmLogPixels", ctypes.c_uint16), ("dmBitsPerPel", ctypes.c_uint32),
        ("dmPelsWidth", ctypes.c_uint32), ("dmPelsHeight", ctypes.c_uint32),
        ("dmDisplayFlags", ctypes.c_uint32), ("dmDisplayFrequency", ctypes.c_uint32),
        ("dmICMMethod", ctypes.c_uint32), ("dmICMIntent", ctypes.c_uint32),
        ("dmMediaType", ctypes.c_uint32), ("dmDitherType", ctypes.c_uint32),
        ("dmReserved1", ctypes.c_uint32), ("dmReserved2", ctypes.c_uint32),
        ("dmPanningWidth", ctypes.c_uint32), ("dmPanningHeight", ctypes.c_uint32),
    ]


class _DISPLAY_DEVICEW(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_uint32),
        ("DeviceName", wintypes.WCHAR * 32),
        ("DeviceString", wintypes.WCHAR * 128),
        ("StateFlags", ctypes.c_uint32),
        ("DeviceID", wintypes.WCHAR * 128),
        ("DeviceKey", wintypes.WCHAR * 128),
    ]


class WindowsVDisplayBackend:
    """真实 Windows 后端。只在 Windows 上实例化（非 Windows 用 NullBackend）。"""

    def __init__(self, list_monitors_fn=None):
        self._list_monitors_fn = list_monitors_fn
        self._bind()

    def _bind(self):
        """显式声明 WinAPI 参数/返回类型，杜绝 ctypes 默认 int 截断 64 位句柄/指针。"""
        if _user32 is None:
            return
        u = _user32
        u.EnumDisplayDevicesW.argtypes = [wintypes.LPCWSTR, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32]
        u.EnumDisplayDevicesW.restype = ctypes.c_int32
        u.EnumDisplaySettingsW.argtypes = [wintypes.LPCWSTR, ctypes.c_uint32, ctypes.c_void_p]
        u.EnumDisplaySettingsW.restype = ctypes.c_int32
        u.ChangeDisplaySettingsExW.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p, wintypes.HWND, ctypes.c_uint32, ctypes.c_void_p]
        u.ChangeDisplaySettingsExW.restype = ctypes.c_int32
        u.GetDisplayConfigBufferSizes.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32)]
        u.GetDisplayConfigBufferSizes.restype = ctypes.c_int32
        u.QueryDisplayConfig.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p,
                                        ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p, ctypes.c_void_p]
        u.QueryDisplayConfig.restype = ctypes.c_int32
        u.SetDisplayConfig.argtypes = [ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32]
        u.SetDisplayConfig.restype = ctypes.c_int32
        u.DisplayConfigGetDeviceInfo.argtypes = [ctypes.c_void_p]
        u.DisplayConfigGetDeviceInfo.restype = ctypes.c_int32

    # ---- 基础探测 ----

    def available(self):
        if sys.platform != "win32" or _user32 is None:
            return False, "虚拟屏仅支持 Windows 10 2004+ / Windows 11（当前系统不支持）"
        try:
            vouts = [o for o in self.list_outputs() if o.get("is_virtual")]
            if vouts:
                return True, ""
            return False, DRIVER_GUIDE
        except Exception as e:
            return False, "枚举显示器失败: %s" % e

    def _gdi_names(self):
        """返回 [(device_name, monitor_string, hw_id, active)]"""
        res = []
        if _user32 is None:
            return res
        idx = 0
        while idx < 64:
            dd = _DISPLAY_DEVICEW()
            dd.cb = ctypes.sizeof(_DISPLAY_DEVICEW)
            if not _user32.EnumDisplayDevicesW(None, idx, ctypes.byref(dd), 0):
                break
            dev_name = dd.DeviceName
            md = _DISPLAY_DEVICEW()
            md.cb = ctypes.sizeof(_DISPLAY_DEVICEW)
            hw = ""
            if _user32.EnumDisplayDevicesW(dev_name, 0, ctypes.byref(md), 0):
                hw = md.DeviceID
            active = bool(int(dd.StateFlags) & 0x1)  # DISPLAY_DEVICE_ACTIVE
            if hw or active:
                res.append((dev_name, dd.DeviceString, hw, active))
            idx += 1
        return res

    def list_outputs(self):
        out = []
        for dev_name, mon_str, hw, active in self._gdi_names():
            is_v = looks_virtual(mon_str) or looks_virtual(hw)
            dm = _DEVMODE()
            dm.dmSize = ctypes.sizeof(_DEVMODE)
            w = h = r = 0
            pos = (0, 0)
            if active and _user32.EnumDisplaySettingsW(dev_name, ENUM_CURRENT_SETTINGS, ctypes.byref(dm)):
                w, h, r = int(dm.dmPelsWidth), int(dm.dmPelsHeight), int(dm.dmDisplayFrequency)
                pos = (int(dm.dmPosition_x), int(dm.dmPosition_y))
            out.append({
                "name": dev_name, "device_string": mon_str,
                "hw_id": hw, "is_virtual": is_v, "active": active,
                "width": w, "height": h, "refresh": r, "x": pos[0], "y": pos[1],
            })
        return out

    def find_mss_index(self, name):
        if self._list_monitors_fn is None:
            return None
        target = None
        for o in self.list_outputs():
            if o["name"] == name:
                target = o
                break
        if not target or not target.get("active"):
            return None
        try:
            mons = self._list_monitors_fn() or []
        except Exception:
            return None
        for m in mons:
            if int(m.get("index", 0)) == 0:
                continue  # 0 是全部合并画面，不作为单屏推流目标
            if int(m.get("left", -999999)) == target["x"] and int(m.get("top", -999999)) == target["y"]:
                return m["index"]
        for m in mons:
            if (int(m.get("width", 0)) == target["width"] and int(m.get("height", 0)) == target["height"]
                    and int(m.get("index", 0)) > 0):
                return m["index"]
        return None

    # ---- 模式设置 ----

    def apply_mode(self, name, width, height, refresh, pos=None):
        if _user32 is None:
            return False, "非 Windows 系统"
        dm = _DEVMODE()
        dm.dmSize = ctypes.sizeof(_DEVMODE)
        # 刚装好驱动的虚拟屏还没 attach 到桌面时，ENUM_CURRENT_SETTINGS(-1) 会失败，
        # 必须先退回注册表模式(-2)拿基础 DEVMODE，再设位置把它挂到桌面右侧。
        if not _user32.EnumDisplaySettingsW(name, ENUM_CURRENT_SETTINGS, ctypes.byref(dm)):
            dm.dmSize = ctypes.sizeof(_DEVMODE)
            if not _user32.EnumDisplaySettingsW(name, ENUM_REGISTRY_SETTINGS, ctypes.byref(dm)):
                dm = _DEVMODE()
                dm.dmSize = ctypes.sizeof(_DEVMODE)
        cur_active = False
        for o in self.list_outputs():
            if o["name"] == name and o.get("active"):
                cur_active = True
                break
        dm.dmFields = DM_PELSWIDTH | DM_PELSHEIGHT | DM_DISPLAYFREQUENCY
        dm.dmPelsWidth, dm.dmPelsHeight, dm.dmDisplayFrequency = int(width), int(height), int(refresh)
        flags = CDS_UPDATEREGISTRY
        if pos is not None:
            dm.dmFields |= DM_POSITION
            dm.dmPosition_x, dm.dmPosition_y = int(pos[0]), int(pos[1])
        elif not cur_active:
            # 未激活的显示器要 attach 到桌面，必须给一个不重叠的 dmPosition（放在现有桌面最右侧）
            right = 0
            for o in self.list_outputs():
                if o.get("active"):
                    right = max(right, int(o.get("x", 0)) + int(o.get("width", 0)))
            dm.dmFields |= DM_POSITION
            dm.dmPosition_x, dm.dmPosition_y = int(right), 0
        rc = _user32.ChangeDisplaySettingsExW(name, ctypes.byref(dm), None, flags, None)
        if rc == 0:  # DISP_CHANGE_SUCCESSFUL
            _user32.ChangeDisplaySettingsExW(None, None, None, 0, None)  # 广播使配置立即生效
            return True, ""
        if rc == 1:  # DISP_CHANGE_RESTART
            return False, "系统要求重启电脑后该显示模式才生效"
        return False, "设置显示模式失败（DISP_CHANGE=%d，多半是驱动不支持该分辨率/刷新率）" % rc

    # ---- CCD 拓扑快照 / 断开 / 恢复 ----

    def _query_paths(self, flags=QDC_ONLY_ACTIVE_PATHS):
        """返回 (snapshot_dict, 原始路径列表, 错误信息)。

        snapshot_dict 里的 paths 是带 GDI 名标注的普通 dict 列表，回放时原样交给 SetDisplayConfig。
        """
        if _user32 is None:
            return None, "非 Windows"
        num_paths = ctypes.c_uint32(0)
        num_modes = ctypes.c_uint32(0)
        rc = _user32.GetDisplayConfigBufferSizes(flags, ctypes.byref(num_paths), ctypes.byref(num_modes))
        if rc != 0:
            return None, "GetDisplayConfigBufferSizes 失败 rc=%d" % rc
        arr = (_PATH_INFO * max(1, num_paths.value))()
        marr = (_MODE_INFO * max(1, num_modes.value))()
        npaths = ctypes.c_uint32(num_paths.value)
        nmodes = ctypes.c_uint32(num_modes.value)
        # QueryDisplayConfig 固定 6 个参数（第 6 个 currentTopologyId 仅数据库查询用，这里传 NULL）
        rc = _user32.QueryDisplayConfig(flags, ctypes.byref(npaths), arr,
                                        ctypes.byref(nmodes), marr, None)
        if rc != 0:
            return None, "QueryDisplayConfig 失败 rc=%d" % rc
        nmode_used = int(nmodes.value)
        gdi = self._path_gdi_names(arr, npaths.value)
        p_list = []
        for i in range(npaths.value):
            p = arr[i]
            p_list.append({
                "src_adapter": (int(p.sourceInfo.adapterId.HighPart), int(p.sourceInfo.adapterId.LowPart)),
                "src_id": int(p.sourceInfo.id), "src_mode_idx": int(p.sourceInfo.modeInfoIdx),
                "dst_adapter": (int(p.targetInfo.adapterId.HighPart), int(p.targetInfo.adapterId.LowPart)),
                "dst_id": int(p.targetInfo.id), "dst_mode_idx": int(p.targetInfo.modeInfoIdx),
                "flags": int(p.flags), "gdi_name": gdi.get(i, ""),
            })
        snap = {
            "paths": p_list,
            "modes_bytes": ctypes.string_at(marr, MODE_INFO_SIZE * nmode_used) if nmode_used else b"",
            "num_modes": nmode_used,
        }
        return snap, "", ""

    def _path_gdi_names(self, arr, count):
        names = {}
        if _user32 is None:
            return names

        class _SRC_NAME(ctypes.Structure):
            _fields_ = [("header", _DISPLAYCONFIG_DEVICE_INFO_HEADER),
                        ("viewGdiDeviceName", wintypes.WCHAR * 32)]

        for i in range(count):
            req = _SRC_NAME()
            req.header.type = DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME
            req.header.size = ctypes.sizeof(_SRC_NAME)
            req.header.adapterId = arr[i].sourceInfo.adapterId
            req.header.id = arr[i].sourceInfo.id
            if _user32.DisplayConfigGetDeviceInfo(ctypes.byref(req)) == 0:
                names[i] = req.viewGdiDeviceName
        return names

    def _apply_paths(self, path_dicts, modes_bytes, num_modes):
        if _user32 is None:
            return False, "非 Windows"
        arr = (_PATH_INFO * max(1, len(path_dicts)))()
        active_paths = 0
        for i, d in enumerate(path_dicts):
            arr[i].sourceInfo.adapterId = _LUID(d["src_adapter"][1], d["src_adapter"][0])
            arr[i].sourceInfo.id = d["src_id"]
            arr[i].sourceInfo.statusFlags = 0
            arr[i].targetInfo.adapterId = _LUID(d["dst_adapter"][1], d["dst_adapter"][0])
            arr[i].targetInfo.id = d["dst_id"]
            arr[i].flags = d["flags"]
            if d["flags"] & DISPLAYCONFIG_PATH_ACTIVE:
                arr[i].sourceInfo.modeInfoIdx = d["src_mode_idx"]
                arr[i].targetInfo.modeInfoIdx = d["dst_mode_idx"]
                active_paths += 1
            else:
                # 微软文档要求：非激活 path 的 modeInfoIdx 必须是无效索引，否则 SetDisplayConfig 报参数错误
                arr[i].sourceInfo.modeInfoIdx = DISPLAYCONFIG_PATH_MODE_IDX_INVALID
                arr[i].targetInfo.modeInfoIdx = DISPLAYCONFIG_PATH_MODE_IDX_INVALID
        if active_paths < 1:
            return False, "拒绝应用没有任何激活显示器的拓扑（会导致电脑黑屏）"
        modes_ptr = None
        buf = None
        if num_modes and modes_bytes:
            buf = ctypes.create_string_buffer(modes_bytes, len(modes_bytes))
            modes_ptr = buf
        flags_common = SDC_USE_SUPPLIED_DISPLAY_CONFIG
        rc = _user32.SetDisplayConfig(len(path_dicts), arr, num_modes, modes_ptr, flags_common | SDC_VALIDATE)
        if rc != 0:
            return False, "拓扑校验未通过 rc=%d（显卡驱动不接受这组显示器配置）" % rc
        rc = _user32.SetDisplayConfig(len(path_dicts), arr, num_modes, modes_ptr,
                                      flags_common | SDC_APPLY | SDC_SAVE_TO_DATABASE)
        if rc != 0:
            return False, "拓扑应用失败 rc=%d" % rc
        return True, ""

    def capture_topology(self):
        snap, err = self._query_paths(QDC_ONLY_ACTIVE_PATHS)
        if snap is None:
            raise RuntimeError(err)
        return snap

    def restore_topology(self, snap):
        return self._apply_paths(snap["paths"], snap["modes_bytes"], snap["num_modes"])

    def disconnect_outputs(self, names, keep_name):
        snap, err = self._query_paths(QDC_ONLY_ACTIVE_PATHS)
        if snap is None:
            return False, err
        name_set = set(names)
        changed = 0
        for p in snap["paths"]:
            g = p.get("gdi_name", "")
            if g in name_set and g != keep_name and (p["flags"] & DISPLAYCONFIG_PATH_ACTIVE):
                p["flags"] &= ~DISPLAYCONFIG_PATH_ACTIVE
                changed += 1
        if changed == 0:
            return True, ""
        ok, msg = self._apply_paths(snap["paths"], snap["modes_bytes"], snap["num_modes"])
        if not ok:
            # 应用失败时系统一般未改变状态，再显式回放一次快照保底
            self.restore_topology(snap)
            return False, msg + "（已尝试回滚）"
        return True, ""


class NullVDisplayBackend:
    """非 Windows / 无驱动时的安全空实现：所有查询返回空，所有写操作返回明确原因。"""

    def __init__(self, reason=None):
        self._reason = reason or ("非 Windows 系统，虚拟屏不可用" if sys.platform != "win32" else DRIVER_GUIDE)

    def available(self):
        return False, self._reason

    def list_outputs(self):
        return []

    def apply_mode(self, name, w, h, refresh, pos=None):
        return False, self._reason

    def capture_topology(self):
        return None

    def restore_topology(self, snap):
        return True, ""

    def disconnect_outputs(self, names, keep_name):
        return False, self._reason

    def find_mss_index(self, name):
        return None


def create_backend(list_monitors_fn=None):
    if sys.platform == "win32" and _user32 is not None:
        return WindowsVDisplayBackend(list_monitors_fn=list_monitors_fn)
    return NullVDisplayBackend()
