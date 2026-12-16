"""Direct full-module D1 tests. Fakes replace all Win32/framework/keyboard imports."""
import argparse
import importlib.util
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace as NS
from unittest.mock import patch

CTRL, SHIFT, ALT, A = 0x11, 0x10, 0x12, 0x41


class FocusLost(RuntimeError):
    pass


class Interrupted(RuntimeError):
    pass


def fake_module(name, **attrs):
    module = ModuleType(name)
    module.__dict__.update(attrs)
    return module


def prohibited(*args, **kwargs):
    raise AssertionError("unexpected UI/game/capture/keyboard controller action")


class Base:
    def __init__(self, window):
        self.hwnd_window = window
        self.hwnd = window.hwnd
        self.capture = None

    input_text = prohibited


def tap(key):
    return [("down", key), ("up", key)]


SELECT = [("down", CTRL), *tap(A), ("up", CTRL)]


class Fixture:
    def __init__(self, path, *, lost_on=None, blocked=None, interrupt=None):
        self.focuses, self.sleep, self.emit = [], [], []
        instance = None

        def foreground(hwnd, *, activate):
            self.focuses.append((hwnd, activate))
            assert hwnd == 42 and not activate and instance.input_lock._is_owned()
            if len(self.focuses) == lost_on:
                raise FocusLost()

        def pressed(key):
            return 0x8000 if blocked and blocked(key, len(self.focuses)) else 0

        def sleep(seconds):
            self.sleep.append(seconds)
            if seconds == interrupt:
                raise Interrupted()

        def down(key):
            assert instance.input_lock._is_owned()
            assert key in (CTRL, A, *range(48, 58))  # No Enter or other native input.
            self.emit.append(("down", key))

        def up(key):
            assert instance.input_lock._is_owned()
            self.emit.append(("up", key))

        key = NS(**{s: s for s in (
            "shift_l", "shift_r", "ctrl_r", "alt_l", "alt_r", "page_up", "page_down",
            "caps_lock", "num_lock", "scroll_lock", "print_screen",
        )}, ctrl_l=CTRL)
        imports = {
            "win32api": fake_module("win32api", GetAsyncKeyState=pressed),
            "win32con": fake_module("win32con", VK_CONTROL=CTRL, VK_SHIFT=SHIFT, VK_MENU=ALT),
            "win32gui": fake_module("win32gui", PostMessage=prohibited, SetForegroundWindow=prohibited),
            "ok.device.interaction": fake_module("ok.device.interaction", BaseInteraction=Base,
                                                PostMessageInteraction=Base),
            "pynput.keyboard": fake_module("pynput.keyboard", Controller=lambda: NS(press=down, release=up),
                                          Key=key, KeyCode=NS(from_vk=lambda code: code)),
            "src.interaction.key_mapping": fake_module("src.interaction.key_mapping",
                                                       KEYS={}, key_mapping={}, normalize_key=prohibited),
            "src.interaction.mouse": fake_module("src.interaction.mouse", require_foreground=foreground,
                                                  require_pointer_target=prohibited),
        }
        spec = importlib.util.spec_from_file_location("_isolated_d1_input", path)
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, imports):
            spec.loader.exec_module(module)
        module.time = NS(sleep=sleep)
        instance = module.GameInteraction(NS(hwnd=42))
        instance.click = instance.post = instance.input_text = prohibited
        self.d = instance


class InputBridgeTests(unittest.TestCase):
    path = Path(__file__).resolve().parents[1] / "src/interaction/game_interaction.py"

    def f(self, **options):
        return Fixture(self.path, **options)

    def test_100_exactly_once(self):
        f = self.f()
        self.assertIs(f.d.replace_numeric_field_text("100"), True)
        self.assertEqual(f.emit, SELECT + tap(49) + tap(48) + tap(48))
        self.assertEqual(f.focuses, [(42, False)] * 5)
        self.assertEqual(f.sleep, [.04, .13] + [.035, .035] * 3)

    def test_999999_ceiling(self):
        f = self.f()
        self.assertIs(f.d.replace_numeric_field_text("999999"), True)
        self.assertEqual(f.emit, SELECT + tap(57) * 6)

    def test_invalid_values_never_attempt_input(self):
        f = self.f()
        for value in ("0", "00", "000001", "１２３", "٧", "+1", "1.2", "1234567", "", None, 1, True):
            with self.subTest(value=value):
                self.assertIs(f.d.replace_numeric_field_text(value), False)
        self.assertEqual((f.focuses, f.sleep, f.emit), ([], [], []))

    def test_physical_modifiers_or_a_already_pressed(self):
        for key in (CTRL, ALT, SHIFT, A):
            with self.subTest(key=key):
                f = self.f(blocked=lambda k, _: k == key)
                self.assertIs(f.d.replace_numeric_field_text("100"), False)
                self.assertEqual(f.emit, [])

    def test_logical_mouse_or_keyboard_already_held(self):
        for state in ("_held_buttons", "_pressed_keys"):
            with self.subTest(state=state):
                f = self.f()
                getattr(f.d, state)["held"] = 1
                self.assertIs(f.d.replace_numeric_field_text("100"), False)
                self.assertEqual(f.emit, [])

    def test_focus_loss_never_activates_or_sends_after_it(self):
        for n, expected in ((1, []), (2, tap(CTRL)), (3, SELECT), (4, SELECT + tap(49)),
                            (5, SELECT + tap(49) + tap(48))):
            with self.subTest(focus_check=n):
                f = self.f(lost_on=n)
                with self.assertRaises(FocusLost):
                    f.d.replace_numeric_field_text("100")
                self.assertEqual(f.emit, expected)

    def test_modifier_appears_mid_digit_sequence(self):
        f = self.f(blocked=lambda k, n: k == ALT and n >= 4)
        self.assertIs(f.d.replace_numeric_field_text("100"), False)
        self.assertEqual(f.emit, SELECT + tap(49))

    def test_interrupt_releases_in_flight_keys(self):
        for ms, expected in ((.04, SELECT), (.035, SELECT + tap(49))):
            with self.subTest(sleep=ms):
                f = self.f(interrupt=ms)
                with self.assertRaises(Interrupted):
                    f.d.replace_numeric_field_text("100")
                self.assertEqual(f.emit, expected)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, nargs="?", default=InputBridgeTests.path)
    InputBridgeTests.path = parser.parse_args().source.resolve(strict=True)
    unittest.main(argv=[sys.argv[0]], verbosity=2)
