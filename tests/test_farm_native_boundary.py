"""Public-source input ownership tests; native input is never called."""

from unittest import TestCase
from unittest.mock import Mock, patch

from src.interaction import mouse
from src.tasks.farm.warehouse_scan.native_collect import _ReleaseGuard
from src.tasks.farm.warehouse_scan.seed_swipe_adapter import Strip, drag_seed_strip


class FarmPressOwnership(TestCase):
    def _drag(self, guarded):
        return drag_seed_strip(
            hwnd=7,
            strip=Strip(259, 921, 1612, 1029),
            start=(900, 960),
            end=(700, 960),
            direction="left",
            duration=0.3,
            ready=lambda: True,
            move=Mock(),
            mouse=guarded,
        )

    def test_refused_down_does_not_release_a_user_button(self):
        backend = Mock()
        backend.click_down.return_value = False
        guarded = _ReleaseGuard(backend)
        self.assertFalse(self._drag(guarded))
        backend.click_up.assert_not_called()
        self.assertTrue(guarded.released)
        backend.click_down.side_effect = mouse.InputFocusError("focus moved before input")
        with self.assertRaises(mouse.InputFocusError):
            self._drag(guarded)
        backend.click_up.assert_not_called()
        self.assertTrue(guarded.released)

    def test_lost_focus_after_down_releases_only_once(self):
        backend = Mock()
        backend.click_down.return_value = None
        backend.click_up.return_value = None
        backend.smooth_drag.side_effect = mouse.InputFocusError("focus moved after input")
        guarded = _ReleaseGuard(backend)
        with self.assertRaises(mouse.InputFocusError):
            self._drag(guarded)
        backend.click_up.assert_called_once_with(7, key="left")
        self.assertTrue(guarded.released)

    def test_scoped_physical_press_wont_steal_an_already_held_mouse_button(self):
        with (
            patch.object(mouse, "user32") as native,
            patch.object(mouse, "require_foreground"),
            patch.object(mouse, "require_pointer_target"),
            patch.object(mouse.win32gui, "ClientToScreen", return_value=(2, 3)),
            patch.object(mouse.win32api, "GetAsyncKeyState", return_value=0x8000),
            mouse.require_current_foreground(),
        ):
            with self.assertRaises(mouse.InputFocusError):
                mouse.click_down(7, 2, 3)
            native.mouse_event.assert_not_called()
