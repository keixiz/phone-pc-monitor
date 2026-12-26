"""输入注入单测：按下/抬起分离、粘滞修饰键、整段文字、断连兜底释放。

为什么这些必须测：这批改动都是「错了不会报错，只会在真机上表现成怪现象」——
拖拽变成框选、组合键粘住不放、几百字中文输到一半断开。
这里用假 Controller 顶替 pynput，跑在无显示器的 CI 上也能验。
"""
import sys
import pytest


class FakeMouse:
    def __init__(self):
        self.pos = (100, 100)
        self.calls = []

    @property
    def position(self):
        return self.pos

    @position.setter
    def position(self, value):
        self.pos = tuple(value)
        self.calls.append(("pos", self.pos))

    def press(self, button):
        self.calls.append(("press", button))

    def release(self, button):
        self.calls.append(("release", button))

    def click(self, button, count=1):
        self.calls.append(("click", button, count))

    def scroll(self, dx, dy):
        self.calls.append(("scroll", dx, dy))

    def ops(self):
        return [c[0] for c in self.calls]


class FakeKeyboard:
    def __init__(self):
        self.calls = []

    def type(self, text):
        self.calls.append(("type", text))

    def press(self, key):
        self.calls.append(("press", key))

    def release(self, key):
        self.calls.append(("release", key))


BUTTONS = {"left": "BTN_LEFT", "right": "BTN_RIGHT", "middle": "BTN_MIDDLE"}
MODS = {"ctrl": "KEY_CTRL", "alt": "KEY_ALT", "shift": "KEY_SHIFT", "win": "KEY_WIN"}


@pytest.fixture
def fake_input(mon, monkeypatch):
    mouse, kbd = FakeMouse(), FakeKeyboard()
    monkeypatch.setattr(mon, "get_mouse", lambda: mouse)
    monkeypatch.setattr(mon, "get_keyboard", lambda: kbd)
    monkeypatch.setattr(mon, "_button_map", lambda: dict(BUTTONS))
    monkeypatch.setattr(mon, "_mod_map", lambda: dict(MODS))
    monkeypatch.setattr(mon, "_mouse", mouse)
    monkeypatch.setattr(mon, "_kbd", kbd)
    mon._held_buttons.clear()
    mon._held_mods.clear()
    yield mouse, kbd
    mon._held_buttons.clear()
    mon._held_mods.clear()


# ---------- 鼠标：旧格式仍然有效 ----------

def test_click_left_keeps_legacy_behaviour(mon, fake_input):
    mouse, _ = fake_input
    mon.do_mouse({"x": 10, "y": 20, "click": "left"})
    assert mouse.pos == (10, 20)
    assert ("click", "BTN_LEFT", 1) in mouse.calls


def test_double_click_and_right_click(mon, fake_input):
    mouse, _ = fake_input
    mon.do_mouse({"click": "double"})
    mon.do_mouse({"click": "right"})
    assert ("click", "BTN_LEFT", 2) in mouse.calls
    assert ("click", "BTN_RIGHT", 1) in mouse.calls


def test_relative_move_and_scroll(mon, fake_input):
    mouse, _ = fake_input
    mon.do_mouse({"dx": 5, "dy": -3})
    mon.do_mouse({"scroll": [0, 2]})
    assert mouse.pos == (105, 97)
    assert ("scroll", 0, 2) in mouse.calls


# ---------- 鼠标：按下 / 抬起分离（拖拽、框选的前提） ----------

def test_press_then_release_is_two_commands(mon, fake_input):
    mouse, _ = fake_input
    mon.do_mouse({"x": 50, "y": 60, "btn": "left", "action": "down"})
    assert ("press", "BTN_LEFT") in mouse.calls
    assert mon.held_state()["buttons"] == ["left"]

    mon.do_mouse({"x": 150, "y": 160, "btn": "left", "action": "up"})
    assert ("release", "BTN_LEFT") in mouse.calls
    assert mon.held_state()["buttons"] == []


def test_drag_keeps_button_held_while_moving(mon, fake_input):
    """按下后连续移动：位置一直变，但中间绝不能出现 release（否则拖拽断成多段）。"""
    mouse, _ = fake_input
    mon.do_mouse({"x": 0, "y": 0, "btn": "left", "action": "down"})
    for i in range(1, 6):
        mon.do_mouse({"x": i * 10, "y": i * 10})
    assert mon.held_state()["buttons"] == ["left"]
    assert "release" not in mouse.ops()
    assert mouse.pos == (50, 50)


def test_unknown_button_is_ignored_not_crashing(mon, fake_input):
    mouse, _ = fake_input
    mon.do_mouse({"btn": "back", "action": "down"})
    assert mon.held_state()["buttons"] == []
    assert "press" not in mouse.ops()


def test_release_all_clears_buttons_and_modifiers(mon, fake_input):
    mouse, kbd = fake_input
    mon.do_mouse({"btn": "left", "action": "down"})
    mon.do_key({"mod_action": "down", "modifiers": ["ctrl", "shift"]})
    released = mon.release_all()
    assert "mouse:left" in released
    assert "key:ctrl" in released and "key:shift" in released
    assert mon.held_state() == {"buttons": [], "modifiers": []}
    assert ("release", "BTN_LEFT") in mouse.calls
    assert ("release", "KEY_CTRL") in kbd.calls


def test_release_all_is_idempotent(mon, fake_input):
    _, _ = fake_input
    assert mon.release_all() == []
    assert mon.release_all() == []


def test_mouse_release_all_message(mon, fake_input):
    """前端兜底消息 {release:"all"}：不该动坐标，只负责松开。"""
    mouse, _ = fake_input
    mon.do_mouse({"btn": "left", "action": "down"})
    mouse.calls.clear()
    mon.do_mouse({"release": "all"})
    assert mouse.ops() == ["release"]


# ---------- 键盘：整段注入 ----------

def test_text_injected_in_one_call(mon, fake_input):
    _, kbd = fake_input
    mon.do_key({"text": "把这三行中文一次发过去，不要逐字发"})
    assert kbd.calls == [("type", "把这三行中文一次发过去，不要逐字发")]


def test_text_is_truncated_to_limit(mon, fake_input):
    _, kbd = fake_input
    mon.do_key({"text": "字" * (mon.TEXT_INJECT_MAX + 500)})
    assert len(kbd.calls[0][1]) == mon.TEXT_INJECT_MAX


def test_empty_text_does_nothing(mon, fake_input):
    _, kbd = fake_input
    mon.do_key({"text": ""})
    assert kbd.calls == []


def test_single_char_still_works(mon, fake_input):
    """旧前端还在逐字发 char，必须继续可用。"""
    _, kbd = fake_input
    mon.do_key({"char": "a"})
    assert kbd.calls == [("type", "a")]


# ---------- 键盘：粘滞修饰键 ----------

def test_sticky_modifier_down_up(mon, fake_input):
    _, kbd = fake_input
    mon.do_key({"mod_action": "down", "modifiers": ["ctrl"]})
    assert ("press", "KEY_CTRL") in kbd.calls
    assert mon.held_state()["modifiers"] == ["ctrl"]

    mon.do_key({"mod_action": "up", "modifiers": ["ctrl"]})
    assert ("release", "KEY_CTRL") in kbd.calls
    assert mon.held_state()["modifiers"] == []


def test_sticky_modifier_then_click_is_combo(mon, fake_input):
    """粘滞 Ctrl 之后点鼠标：修饰键保持按下，电脑端就是 Ctrl+点击。"""
    mouse, kbd = fake_input
    mon.do_key({"mod_action": "down", "modifiers": ["ctrl"]})
    mon.do_mouse({"x": 5, "y": 5, "btn": "left", "action": "click"})
    assert ("click", "BTN_LEFT", 1) in mouse.calls
    assert mon.held_state()["modifiers"] == ["ctrl"], "点击不该顺手松开 Ctrl"
    assert ("release", "KEY_CTRL") not in kbd.calls


def test_unknown_modifier_ignored(mon, fake_input):
    _, kbd = fake_input
    mon.do_key({"mod_action": "down", "modifiers": ["hyper"]})
    assert kbd.calls == []
    assert mon.held_state()["modifiers"] == []


# ---------- 状态契约 ----------

def test_held_state_shape_is_stable(mon, fake_input):
    _, _ = fake_input
    st = mon.held_state()
    assert set(st) == {"buttons", "modifiers"}
    assert isinstance(st["buttons"], list) and isinstance(st["modifiers"], list)


class _FakeKeyEnum:
    def __init__(self):
        for name in ("right", "left", "up", "down", "esc", "space", "enter", "backspace",
                     "tab", "delete", "insert", "caps_lock", "num_lock", "print_screen",
                     "menu", "home", "end", "page_up", "page_down", "media_volume_up",
                     "media_volume_down", "media_volume_mute", "ctrl", "cmd", "alt", "shift"):
            setattr(self, name, "K_" + name)
        self.ctrl_l = "K_ctrl_l"
        for i in range(1, 13):
            setattr(self, "f%d" % i, "K_f%d" % i)


@pytest.fixture
def fake_pynput_key(monkeypatch):
    import types
    kb_mod = types.ModuleType("pynput.keyboard")
    kb_mod.Key = _FakeKeyEnum()
    pkg = types.ModuleType("pynput")
    pkg.keyboard = kb_mod
    monkeypatch.setitem(sys.modules, "pynput", pkg)
    monkeypatch.setitem(sys.modules, "pynput.keyboard", kb_mod)
    return kb_mod.Key


def test_all_f1_to_f12_and_navigation_keys_work(mon, fake_input, fake_pynput_key):
    """回归 bug：前端功能键面板发 f1-f12，服务端曾只映射 f5 导致其余 11 个键被静默丢弃。"""
    _, kbd = fake_input
    for i in range(1, 13):
        mon.do_key({"key": "f%d" % i})
    pressed = [c[1] for c in kbd.calls if c[0] == "press"]
    assert pressed == ["K_f%d" % i for i in range(1, 13)]
    # 别名与大小写兼容：Del / PgUp / PgDn / F5(大写)
    kbd.calls.clear()
    for k in ("Del", "PgUp", "PgDn", "F5"):
        mon.do_key({"key": k})
    pressed = [c[1] for c in kbd.calls if c[0] == "press"]
    assert pressed == ["K_delete", "K_page_up", "K_page_down", "K_f5"]


def test_mac_keymap_swaps_ctrl_and_win(mon, fake_input, fake_pynput_key, monkeypatch):
    """输-22：被控端是 macOS 时 Ctrl→cmd、Win→ctrl。"""
    _, kbd = fake_input
    monkeypatch.setattr(sys, "platform", "darwin")
    mon.do_key({"key": "c", "modifiers": ["ctrl"]})
    assert kbd.calls[0] == ("press", "K_cmd")
    kbd.calls.clear()
    mon.do_key({"key": "r", "modifiers": ["win"]})
    assert kbd.calls[0] == ("press", "K_ctrl")


def test_mouse_side_buttons(mon, fake_input, monkeypatch):
    """输-2：侧键 x1/x2 走统一 _button_map。"""
    mouse, _ = fake_input
    monkeypatch.setattr(mon, "_button_map", lambda: {
        "left": "BTN_LEFT", "right": "BTN_RIGHT", "middle": "BTN_MIDDLE",
        "x1": "BTN_X1", "x2": "BTN_X2", "back": "BTN_X1", "forward": "BTN_X2",
    })
    mon.do_mouse({"btn": "x1", "action": "click"})
    mon.do_mouse({"btn": "x2", "action": "down"})
    mon.do_mouse({"btn": "x2", "action": "up"})
    mon.do_mouse({"btn": "middle", "action": "click"})
    assert ("click", "BTN_X1", 1) in mouse.calls
    assert ("press", "BTN_X2") in mouse.calls and ("release", "BTN_X2") in mouse.calls
    assert ("click", "BTN_MIDDLE", 1) in mouse.calls


def test_tunnel_reconnect_backoff(mon):
    """网-7：连续失败指数退避封顶 30s；稳定连接 >=30s 后掉线重置为 2s。"""
    cur = 2.0
    seq = []
    for _ in range(7):
        cur = mon.next_tunnel_backoff(cur, None, now=1000.0)
        seq.append(cur)
    assert seq == [4.0, 8.0, 16.0, 30.0, 30.0, 30.0, 30.0]
    assert mon.next_tunnel_backoff(cur, connected_at=950.0, now=1000.0) == 2.0
    # 闪断（连上 5 秒就掉）不重置退避
    assert mon.next_tunnel_backoff(16.0, connected_at=995.0, now=1000.0) == 30.0


def test_win32_unicode_type_batches_surrogates(mon, monkeypatch):
    """输-16：中文 + emoji 按 UTF-16 码元拆成 down/up 对，一次 SendInput 提交。"""
    import ctypes
    monkeypatch.setattr(sys, "platform", "win32")
    captured = {}

    def fake_send_input(n, arr, size):
        captured["n"] = n
        captured["wScans"] = [arr[i].ki.wScan for i in range(n)]
        captured["flags"] = [arr[i].ki.dwFlags for i in range(n)]
        captured["size"] = size
        return n

    fake_user32 = types.SimpleNamespace(SendInput=fake_send_input) if 'types' in dir() else None
    import types as _t
    fake_user32 = _t.SimpleNamespace(SendInput=fake_send_input)
    fake_windll = _t.SimpleNamespace(user32=fake_user32)
    monkeypatch.setattr(ctypes, "windll", fake_windll, raising=False)
    assert mon._win32_unicode_type("中😀") is True
    assert captured["n"] == 6  # '中' 1 码元 + '😀' 2 码元 = 3 码元 = 6 次事件
    assert captured["wScans"][0] == ord("中")
    assert captured["flags"][0::2] == [0x0004, 0x0004, 0x0004]
    assert captured["flags"][1::2] == [0x0006, 0x0006, 0x0006]
