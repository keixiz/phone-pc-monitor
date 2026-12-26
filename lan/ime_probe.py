"""前台输入框（IME 目标）探测与自定义快捷键规格解析。"""
from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

# 修饰键别名归一
_MODIFIER_ALIASES = {
    "ctrl": "ctrl",
    "control": "ctrl",
    "alt": "alt",
    "shift": "shift",
    "win": "win",
    "cmd": "win",
    "super": "win",
    "meta": "win",
    "windows": "win",
}

# 非单字符主键及别名归一
_KEY_ALIASES = {
    "escape": "esc",
    "esc": "esc",
    "enter": "enter",
    "return": "enter",
    "space": "space",
    "spacebar": "space",
    "tab": "tab",
    "backspace": "backspace",
    "bs": "backspace",
    "delete": "delete",
    "del": "delete",
    "insert": "insert",
    "ins": "insert",
    "home": "home",
    "end": "end",
    "pageup": "pageup",
    "pgup": "pageup",
    "page_up": "pageup",
    "pagedown": "pagedown",
    "pgdown": "pagedown",
    "pgdn": "pagedown",
    "page_down": "pagedown",
    "up": "up",
    "arrowup": "up",
    "down": "down",
    "arrowdown": "down",
    "left": "left",
    "arrowleft": "left",
    "right": "right",
    "arrowright": "right",
    "print_screen": "print_screen",
    "printscreen": "print_screen",
    "prtsc": "print_screen",
    "prtscn": "print_screen",
    "snapshot": "print_screen",
    "capslock": "caps_lock",
    "caps_lock": "caps_lock",
    "numlock": "num_lock",
    "num_lock": "num_lock",
    "scrolllock": "scroll_lock",
    "scroll_lock": "scroll_lock",
    "menu": "menu",
    "apps": "menu",
}

_EXTRA_SINGLE_KEYS = set("-=[]\\;',./`")


class _GUITHREADINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("hwndActive", wintypes.HWND),
        ("hwndFocus", wintypes.HWND),
        ("hwndCapture", wintypes.HWND),
        ("hwndMenuOwner", wintypes.HWND),
        ("hwndMoveSize", wintypes.HWND),
        ("hwndCaret", wintypes.HWND),
        ("rcCaret", wintypes.RECT),
    ]


def _set_proto(fn, restype=None, argtypes=None):
    """尽量设置 WinAPI 原型（64 位句柄防截断），测试 fake 对象不支持时安全忽略。"""
    try:
        if restype is not None:
            fn.restype = restype
        if argtypes is not None:
            fn.argtypes = argtypes
    except Exception:
        pass


def probe_foreground_edit() -> tuple[bool, str]:
    """探测前台焦点控件是否为文本输入框，返回 (是否在输入框, 窗口类名或状态标记)。"""
    if sys.platform != "win32":
        return (False, "unsupported")
    try:
        user32 = ctypes.windll.user32  # 仅在 win32 分支访问，非 Windows 绝不触碰

        get_fg = user32.GetForegroundWindow
        _set_proto(get_fg, wintypes.HWND, [])
        hwnd = get_fg()
        if not hwnd:
            return (False, "")

        get_tid = user32.GetWindowThreadProcessId
        _set_proto(get_tid, wintypes.DWORD, [wintypes.HWND, ctypes.c_void_p])
        thread_id = get_tid(hwnd, None)

        target = hwnd
        try:
            get_gui = user32.GetGUIThreadInfo
            _set_proto(get_gui, wintypes.BOOL, [wintypes.DWORD, ctypes.c_void_p])
            info = _GUITHREADINFO()
            info.cbSize = ctypes.sizeof(_GUITHREADINFO)
            if get_gui(thread_id, ctypes.byref(info)) and info.hwndFocus:
                target = info.hwndFocus
        except Exception:
            target = hwnd  # 焦点信息不可用时退化为前台顶层窗口句柄

        buf = ctypes.create_unicode_buffer(256)
        get_cls = user32.GetClassNameW
        _set_proto(get_cls, ctypes.c_int, [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int])
        n = get_cls(target, buf, 256)
        cls_name = buf.value if n else (buf.value or "")

        low = cls_name.lower()
        is_edit = (
            "edit" in low
            or "textbox" in low
            or "input" in low
            or low in ("richedit", "richedit20w", "richedit50w")
        )
        if not is_edit and low == "combobox":
            # ComboBox 的文本子控件是 Edit；找不到子控件时按非纯文本编辑处理
            try:
                find_child = user32.FindWindowExW
                _set_proto(find_child, wintypes.HWND, [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPVOID])
                child_edit = find_child(target, None, "Edit", None)
                is_edit = bool(child_edit)
            except Exception:
                is_edit = False
        return (bool(is_edit), cls_name)
    except Exception:
        return (False, "error")


def parse_hotkey_spec(spec: str) -> tuple[bool, dict | str]:
    """解析如 'Ctrl+Shift+Esc' 的快捷键字符串为 {'key':..., 'modifiers':[...]}。

    成功返回 (True, dict)，失败返回 (False, 中文原因)。
    """
    if not isinstance(spec, str):
        return (False, "快捷键规格必须是字符串")
    text = spec.strip()
    if not text:
        return (False, "快捷键不能为空")
    if len(text) > 64:
        return (False, "快捷键字符串过长（最多 64 个字符）")

    parts = [p.strip() for p in text.split("+")]
    if any(not p for p in parts):
        return (False, "快捷键中存在空键名或缺少主键")

    mod_parts = parts[:-1]
    key_part = parts[-1].lower()
    if len(mod_parts) > 4:
        return (False, "修饰键最多 4 个")

    modifiers: list[str] = []
    for p in mod_parts:
        m = _MODIFIER_ALIASES.get(p.lower())
        if m is None:
            return (False, f"不支持的修饰键或存在多个主键：{p}")
        if m not in modifiers:
            modifiers.append(m)

    if len(key_part) == 1 and (("a" <= key_part <= "z") or ("0" <= key_part <= "9") or key_part in _EXTRA_SINGLE_KEYS):
        key = key_part
    elif key_part in _KEY_ALIASES:
        key = _KEY_ALIASES[key_part]
    elif len(key_part) in (2, 3) and key_part[0] == "f" and key_part[1:].isdigit() and 1 <= int(key_part[1:]) <= 12:
        key = key_part
    else:
        return (False, f"不支持的主键：{parts[-1]}")

    return (True, {"key": key, "modifiers": modifiers})
