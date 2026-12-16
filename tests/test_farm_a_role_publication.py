"""The actual native collect/bridge/provider with synthetic captures and measured motion."""

from time import perf_counter
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from src.tasks.farm.seed_coverage import IncompleteBackpack
from src.tasks.farm.warehouse_card import WarehouseCard
from src.tasks.farm.warehouse_scan import native_collect as native
from src.tasks.farm.warehouse_scan.preview_provider import WarehousePreviewProvider
from src.tasks.farm.warehouse_scan.reader_bridge import PageRead
from src.tasks.farm.warehouse_scan.seed_swipe_scan import Observation
from src.tasks.farm.warehouse_scan.seed_swipe_slots import Card


def cards(spec):
    return tuple(WarehouseCard(356 + i * 157, *args) for i, args in enumerate(spec))


FIRST = cards((("corn", 2, 10), ("wheat", 1, 11), ("tomato", 3, 20), ("pepper", 1, 14)))
LAST = cards((("tomato", 3, 20), ("pepper", 1, 14), ("melon", 1, 40), ("flax", 0, 1)))
VIEWS = {1: FIRST, 2: LAST}
VISIBLE = {
    i: tuple(Card(row.x, PageRead.key(row)) for row in rows)
    for i, rows in VIEWS.items()
}


class PublicationRoleTests(unittest.TestCase):
    def collect(self, first, forward, terminal, *, change_scope_on=None, guarded=True):
        # For every attempt, make multiple dissimilar motion captures before
        # the adopted frame; a scratch frame must never bind/poll the role.
        samples = iter(
            x for view, uid in [(1, first), (2, forward), (2, terminal)]
            for x in [(view, 90), (view, 91), (view, uid)]
        )
        self.ocr, self.steps, self.motion_calls = [], [], 0
        self.provider = WarehousePreviewProvider()
        win = SimpleNamespace(hwnd=1, top_hwnd=1, pos_valid=True)
        method = SimpleNamespace(hwnd_window=win)
        device = SimpleNamespace(hwnd_window=win, capture_method=method)
        task = SimpleNamespace(executor=SimpleNamespace(device_manager=device), ocr=None, move=None, sleep=lambda *_: None)

        def capture(_):
            view, role = next(samples)
            image = np.zeros((1080, 1920, 3), dtype=np.uint8)
            image[0, 0, :] = view
            image[1050:1080, 124:293] = role
            return image, perf_counter()

        def digits(enlarged):
            # Same positive OCR label for two different visible light levels;
            # a different label or disagreement between scales is not accepted.
            level = int(enlarged[0, 0, 0])
            self.ocr.append((level, enlarged.shape[0]))
            if level == change_scope_on:
                device.capture_method = object()
            if level in (10, 12):
                return [("UID 123456", 0.98)]
            if level in (20, 90, 91):
                return [("UID 654321", 0.98)]
            if level == 21 and enlarged.shape[0] == 90:
                return [("UID 123456", 0.98)]
            return []

        class Reader:
            def __init__(self, *_, confirm_role):
                self.role = confirm_role

            def is_warehouse(self, frame):
                return self.role is None or self.role(frame)

            def decode_confirmed(self, frame):
                return VIEWS[int(frame[0, 0, 0])]

        def scroll(index, direction, take):
            self.steps.append((index, direction))
            for _ in range(2):
                motion = take()
                self.assertTrue(self.reader.is_warehouse(motion.snapshot))
                self.motion_calls += 1
            snap = take()
            observations = {
                1: Observation("returned", None, VISIBLE[1], VISIBLE[1], "start"),
                2: Observation("verified", -314, VISIBLE[1], VISIBLE[2]),
                3: Observation("returned", None, VISIBLE[2], VISIBLE[2], "end"),
            }
            return observations[index], snap

        def get_reader(*args, **kwargs):
            self.reader = Reader(*args, **kwargs)
            return self.reader

        recover = Mock(side_effect=AssertionError("did not lose window focus"))
        client = SimpleNamespace(
            is_window=lambda h: h == 1, is_minimized=lambda h: False,
            client_size=lambda h: (1920, 1080), foreground_handle=lambda: 1, recover_focus=recover,
        )
        with patch.object(native, "WarehousePageReader", side_effect=get_reader), patch.object(native, "HorizontalScroll", return_value=scroll):
            result = native.collect_native(
                task, self.provider, recognize_digits=digits, client=client, capture_timed=capture,
                input_layer=SimpleNamespace(smooth_drag=None), recover_edges=guarded, scan_permitted=lambda: True,
                presentation_current=lambda: True,
            )
        recover.assert_not_called()
        return result

    def assert_not_published(self):
        with self.assertRaisesRegex(IncompleteBackpack, "当前原生库存"):
            self.provider.display_rows()

    def test_same_role_normal_pixels_then_light_change_and_unchanged_terminal(self):
        result = self.collect(10, 12, 12)
        self.assertEqual(result.status, "coverage_verified")
        self.assertEqual(result.confirmed_slots, 6)
        self.assertEqual(self.ocr, [(10, 90), (10, 120), (12, 90), (12, 120)])
        self.assertEqual(self.motion_calls, 6)
        self.assertEqual(self.provider.display_rows()[-1], ("moon_hemp", 0, 1))
        self.assertFalse(hasattr(self.provider, "sealed_snapshot"))

    def test_unchanged_role_hud_uses_only_first_pair_including_unprotected_display(self):
        self.assertEqual(self.collect(10, 10, 10, guarded=False).confirmed_slots, 6)
        self.assertEqual(self.ocr, [(10, 90), (10, 120)])
        self.assertEqual(self.motion_calls, 6)

    def test_changed_known_role_forward_invalidates_entire_scan(self):
        with self.assertRaisesRegex(IncompleteBackpack, "角色"):
            self.collect(10, 20, 20)
        self.assertEqual(self.steps, [(1, "right"), (2, "left")])
        self.assert_not_published()

    def test_terminal_also_checks_exact_adopted_pixels(self):
        with self.assertRaisesRegex(IncompleteBackpack, "角色"):
            self.collect(10, 10, 20)
        self.assertEqual(self.steps, [(1, "right"), (2, "left"), (3, "left")])
        self.assert_not_published()

    def test_two_scales_disagree_after_changed_pixels(self):
        with self.assertRaisesRegex(IncompleteBackpack, "角色"):
            self.collect(10, 21, 21)
        self.assert_not_published()

    def test_anonymous_is_display_only_and_cannot_change_pixels(self):
        self.assertEqual(self.collect(0, 0, 0).confirmed_slots, 6)
        self.assertEqual(self.ocr, [(0, 90), (0, 120)])
        self.assertFalse(hasattr(self.provider, "sealed_snapshot"))
        with self.assertRaisesRegex(IncompleteBackpack, "角色"):
            self.collect(0, 10, 10)
        self.assert_not_published()

    def test_role_recheck_does_not_bypass_same_scope_fence(self):
        with self.assertRaisesRegex(IncompleteBackpack, "采集窗口或仓库"):
            self.collect(10, 12, 12, change_scope_on=12)
        self.assert_not_published()


if __name__ == "__main__":
    unittest.main()
