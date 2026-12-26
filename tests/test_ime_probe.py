"""ime_probe 独立单元测试。"""
from __future__ import annotations

import ctypes
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


def _load_mod():
    path = Path(__file__).resolve().parent.parent / "lan" / "ime_probe.py"
    spec = importlib.util.spec_from_file_location("ime_probe_standalone_test", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


ime = _load_mod()


def test_non_windows_unsupported(monkeypatch):
    for plat in ("linux", "darwin", "freebsd"):
        monkeypatch.setattr(sys, "platform", plat)
        assert ime.probe_foreground_edit() == (False, "unsupported")


@pytest.mark.parametrize("spec,exp_key,exp_mods", [
    ("Ctrl+Shift+Esc", "esc", ["ctrl", "shift"]),
    ("alt+f4", "f4", ["alt"]),
    ("Win+D", "d", ["win"]),
    ("win+d", "d", ["win"]),
    ("F5", "f5", []),
    ("a", "a", []),
    ("Z", "z", []),
    ("0", "0", []),
    ("control+return", "enter", ["ctrl"]),
    ("cmd+space", "space", ["win"]),
    ("super+Tab", "tab", ["win"]),
    ("shift+pgup", "pageup", ["shift"]),
    ("alt+del", "delete", ["alt"]),
    ("ctrl+arrowup", "up", ["ctrl"]),
    ("Ctrl+Alt+Shift+Win+F12", "f12", ["ctrl", "alt", "shift", "win"]),
    ("  ctrl + shift + pagedown ", "pagedown", ["ctrl", "shift"]),
    ("caps_lock", "caps_lock", []),
    ("print_screen", "print_screen", []),
])
def test_parse_hotkey_valid(spec, exp_key, exp_mods):
    ok, val = ime.parse_hotkey_spec(spec)
    assert ok is True
    assert val == {"key": exp_key, "modifiers": exp_mods}


@pytest.mark.parametrize("spec", [
    "",
    "   ",
    "ctrl+",
    "ctrl+shift+",
    "+a",
    "ctrl++a",
    "ctrl+a+b",
    "a+b",
    "unknownkey",
    "ctrl+unknownkey",
    "f13",
    "f0",
    "ctrl+alt+shift+win+alt+b",  # 5 个修饰键
    "x" * 65,
    "x" * 200,
    None,
    123,
])
def test_parse_hotkey_invalid(spec):
    ok, val = ime.parse_hotkey_spec(spec)  # type: ignore[arg-type]
    assert ok is False
    assert isinstance(val, str) and len(val) > 0
    assert any("\u4e00" <= ch <= "\u9fff" for ch in val)  # 中文原因说明


def _make_fake_user32(class_name: str, focus_hwnd: int = 222):
    class FakeUser32:
        def GetForegroundWindow(self):
            return 111

        def GetWindowThreadProcessId(self, hwnd, pid_ptr):
            assert hwnd == 111
            return 777

        def GetGUIThreadInfo(self, tid, info_ptr):
            assert tid == 777
            info_ptr._obj.hwndFocus = focus_hwnd
            return 1

        def GetClassNameW(self, hwnd, buf, n):
            buf.value = class_name if hwnd == focus_hwnd else "TopLevelFrame"
            return len(buf.value)

        def FindWindowExW(self, hwnd, prev, cls, title):
            return 0

    return FakeUser32()


@pytest.mark.parametrize("cls,expected", [
    ("Edit", True),
    ("RichEdit20W", True),
    ("RICHEDIT50W", True),
    ("Chrome_TextboxContainer", True),
    ("Qt5QWindowInput", True),
    ("Chrome_WidgetWin_1", False),
    ("CabinetWClass", False),
])
def test_win32_fake_ctypes_class_detection(monkeypatch, cls, expected):
    monkeypatch.setattr(sys, "platform", "win32")
    fake_user32 = _make_fake_user32(cls)
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=fake_user32), raising=False)
    in_edit, got_cls = ime.probe_foreground_edit()
    assert in_edit is expected and got_cls == cls


def test_win32_fake_ctypes_error_and_empty_hwnd(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")

    class BoomUser32:
        def GetForegroundWindow(self):
            raise RuntimeError("boom")

    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=BoomUser32()), raising=False)
    assert ime.probe_foreground_edit() == (False, "error")

    class ZeroHwndUser32:
        def GetForegroundWindow(self):
            return 0

    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=ZeroHwndUser32()), raising=False)
    ok, cls = ime.probe_foreground_edit()
    assert ok is False
