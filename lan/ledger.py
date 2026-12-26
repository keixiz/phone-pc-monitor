"""设备台账（契约 §2.1）：记住连过的电脑，断线不清除。

标准 JSON 格式::

    {"devices": {"<name>": {"name", "note", "os", "addr", "first_seen", "last_seen"}}}

兼容两种旧/异常格式：
1. 顶层直接是 ``{name: {...}}``（没有 ``"devices"`` 键的普通 dict）；
2. ``"devices"`` 值不是 dict，或条目不是 dict 时跳过坏条目。

文件不存在 → 空表；JSON 解析失败或顶层类型非法（非 dict）→ 视为空表，
并把损坏文件 ``shutil.copy2`` 为 ``<path>.bad``（复制失败吞掉异常不崩溃）。

仅使用标准库，不 import ``monitor-lan``。
"""

import json
import os
import shutil
import threading
import time
import unicodedata


def _coerce_float(value, default):
    """把时间戳规整成 float；非法值回退到 default。"""
    if value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _clean_note(note):
    """清洗备注：None→""，非 str 转 str，去控制字符，strip，截断 60 字。"""
    if note is None:
        note = ""
    if not isinstance(note, str):
        note = str(note)
    kept = []
    for ch in note:
        # 去掉 Cc/Cf/Cs/Co/Cn 等所有控制/不可见字符（含 \r \n \t）
        if unicodedata.category(ch).startswith("C"):
            continue
        kept.append(ch)
    note = "".join(kept).strip()
    if len(note) > 60:
        note = note[:60].strip()
    return note


class DeviceLedger:
    """内存维护设备台账，可持久化到 JSON 文件，支持 autosave。"""

    def __init__(self, path, autosave=False):
        self._path = os.fspath(path)
        self._autosave = bool(autosave)
        self._lock = threading.RLock()
        self._devices = {}
        self._load()

    # ---------- 加载 ----------

    def _load(self):
        if not self._path or not os.path.isfile(self._path):
            return
        try:
            with open(self._path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError, UnicodeDecodeError):
            self._backup_bad()
            return
        if not isinstance(data, dict):
            self._backup_bad()
            return

        if "devices" in data:
            devices = data["devices"]
            if isinstance(devices, dict):
                source = devices
            else:
                # "devices" 值不是 dict：跳过整组坏条目
                source = {}
        else:
            # 旧格式：顶层直接是 {name: {...}}
            source = data

        now = time.time()
        for key, entry in source.items():
            name = str(key).strip()
            if not name:
                continue
            if not isinstance(entry, dict):
                continue

            note = entry.get("note")
            note = "" if note is None else str(note)

            os_name = entry.get("os")
            os_name = "unknown" if os_name is None or str(os_name) == "" else str(os_name)

            addr = entry.get("addr")
            addr = "" if addr is None else str(addr)

            last_seen = _coerce_float(entry.get("last_seen"), now)
            first_seen = entry.get("first_seen")
            if first_seen is None:
                first_seen = last_seen
            else:
                first_seen = _coerce_float(first_seen, last_seen)

            self._devices[name] = {
                "name": name,
                "note": note,
                "os": os_name,
                "addr": addr,
                "first_seen": first_seen,
                "last_seen": last_seen,
            }

    def _backup_bad(self):
        """把损坏文件复制为 <path>.bad；任何异常都吞掉，不崩溃。"""
        try:
            bad_path = self._path + ".bad"
            shutil.copy2(self._path, bad_path)
        except Exception:
            pass

    # ---------- 变更（autosave 包裹） ----------

    def _maybe_save(self):
        if self._autosave:
            try:
                self.save()
            except Exception:
                # 保存失败不抛给调用方崩溃
                pass

    def upsert_seen(self, name, os_name="unknown", addr="", online=True, ts=None):
        """记录一次在线见闻；已存在则刷新 last_seen，保留 note/first_seen。"""
        name = str(name).strip() if name is not None else ""
        if not name:
            return
        if ts is None:
            ts = time.time()
        ts = _coerce_float(ts, time.time())

        with self._lock:
            if os_name is None:
                os_name = ""
            os_name = str(os_name)

            rec = self._devices.get(name)
            if rec is None:
                self._devices[name] = {
                    "name": name,
                    "note": "",
                    "os": os_name or "unknown",
                    "addr": addr or "",
                    "first_seen": ts,
                    "last_seen": ts,
                }
            else:
                rec["last_seen"] = ts
                # 原则：不要用 "unknown"/空 覆盖已知有效 os
                cur_os = rec.get("os") or "unknown"
                if os_name and os_name != "unknown":
                    rec["os"] = os_name
                elif cur_os in ("", "unknown"):
                    rec["os"] = os_name or "unknown"
                if addr:
                    rec["addr"] = str(addr)
            self._maybe_save()

    def mark_offline(self, name, ts=None):
        """仅更新已存在记录的 last_seen；记录不存在不新建。"""
        name = str(name).strip() if name is not None else ""
        if not name:
            return
        if ts is None:
            ts = time.time()
        ts = _coerce_float(ts, time.time())

        with self._lock:
            rec = self._devices.get(name)
            if rec is not None:
                rec["last_seen"] = ts
                self._maybe_save()

    def set_note(self, name, note) -> bool:
        """写入备注；记录不存在时创建骨架记录。返回是否成功。"""
        name = str(name).strip() if name is not None else ""
        if not name:
            return False

        clean = _clean_note(note)
        now = time.time()

        with self._lock:
            rec = self._devices.get(name)
            if rec is None:
                self._devices[name] = {
                    "name": name,
                    "note": clean,
                    "os": "unknown",
                    "addr": "",
                    "first_seen": now,
                    "last_seen": now,
                }
            else:
                rec["note"] = clean
            self._maybe_save()
        return True

    def remove(self, name) -> bool:
        """存在则删除并返回 True；不存在（或 name 空）返回 False。"""
        name = str(name).strip() if name is not None else ""
        if not name:
            return False
        with self._lock:
            if name in self._devices:
                del self._devices[name]
                self._maybe_save()
                return True
            return False

    def get_note(self, name) -> str:
        name = str(name).strip() if name is not None else ""
        with self._lock:
            rec = self._devices.get(name)
            return rec["note"] if rec is not None else ""

    # ---------- 读取 ----------

    def list_items(self, online_names=()) -> list:
        """返回台账列表；online 严格以入参 online_names 为准。

        排序：在线的在前（同组按 last_seen 倒序），离线在后（同组按 last_seen 倒序）。
        """
        online_set = set(online_names)
        items = []
        with self._lock:
            for rec in self._devices.values():
                items.append({
                    "name": rec["name"],
                    "note": rec["note"],
                    "os": rec["os"],
                    "addr": rec["addr"],
                    "first_seen": rec["first_seen"],
                    "last_seen": rec["last_seen"],
                    "online": rec["name"] in online_set,
                })

        items.sort(key=lambda x: (0 if x["online"] else 1, -x["last_seen"]))
        return items

    # ---------- 持久化 ----------

    def save(self):
        """原子落盘：先写 <path>.tmp（UTF-8、ensure_ascii=False），再 os.replace。"""
        if not self._path:
            return
        abs_path = os.path.abspath(self._path)
        parent = os.path.dirname(abs_path)
        if parent:
            os.makedirs(parent, exist_ok=True)

        tmp_path = self._path + ".tmp"
        with self._lock:
            payload = {"devices": self._devices}
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, self._path)
