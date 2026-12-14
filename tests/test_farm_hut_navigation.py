import unittest
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np

from src.tasks.farm import hut_navigation as nav
from src.tasks.farm.warehouse_scan.bound_capture import WarehouseViewport


def textbox(text, x=1578, y=1020, width=87, height=27):
    return SimpleNamespace(name=text, width=width, height=height, center=lambda: (x, y))


class GeometryTests(unittest.TestCase):
    def point(self, rows, size=(1920, 1080), title="耕作小屋"):
        ocr = Mock(side_effect=[[textbox(title)], rows])
        return nav.management_point(ocr, np.empty((size[1], size[0], 3), dtype=np.uint8), WarehouseViewport.bind(size))

    def test_same_xy_as_historical_icon_interior(self):
        self.assertEqual(self.point([textbox("种子管理")]), (True, (1582, 962)))

    def test_normalized_1440p_and_2160p_not_text_hits(self):
        for size, xy, wh, expected in (
            ((2560, 1440), (2106, 1360), (124, 40), (2111, 1283)),
            ((3840, 2160), (3158, 2039), (185, 61), (3166, 1923)),
        ):
            with self.subTest(size=size):
                self.assertEqual(self.point([textbox("种子管理", *xy, *wh)], size), (True, expected))

    def test_wrong_or_blank_hut_label_gets_zero_click(self):
        self.assertEqual(self.point([textbox("设置种子管理")]), (True, None))
        self.assertEqual(self.point([], title="家园中枢"), (False, None))
        self.assertEqual(self.point([]), (True, None))

    def test_duplicate_is_not_resolved_by_proximity(self):
        with self.assertRaises(nav.NavigationError):
            self.point([textbox("种子管理"), textbox("种子管理", x=1582)])

    def test_shifted_layout_not_used(self):
        for hit in (textbox("种子管理", x=1592), textbox("种子管理", y=1040), textbox("种子管理", width=200)):
            self.assertEqual(self.point([hit]), (True, None))


class Flow:
    def __init__(self, state=0):
        self.now = 1.0
        self.state = state
        self.allowed = True
        self.moves = []
        self.seen = (0, 0)
        self.script = None
        self.capture_stamp = None
        self.advance = True

    def clock(self):
        return self.now

    def capture(self):
        if self.script is not None:
            return next(self.script, (None, self.now))
        stamp = self.now if self.capture_stamp is None else self.capture_stamp
        return self.state, stamp

    def recognize(self, frame):
        point = {2: (1285, 964), 3: (1582, 962)}.get(frame)
        return nav.Observation(frame, point)

    def send(self, state):
        self.moves.append((state.page, state.point))
        self.state += int(self.advance)
        return True

    def wait(self, delta):
        self.now += delta
        return False

    def run(self, recognize=None):
        return nav.confirm_once(
            recognize or self.recognize,
            self.capture,
            lambda: self.allowed,
            self.wait,
            self.send,
            clock=self.clock,
            timeout=1.5,
        )


class FlowTests(unittest.TestCase):
    def test_four_moves_then_two_fresh_warehouse_proofs(self):
        flow = Flow()
        self.assertEqual(flow.run().actions, 4)
        self.assertEqual(flow.moves, [(0, None), (1, None), (2, (1285, 964)), (3, (1582, 962))])

    def test_already_in_warehouse_two_frames_zero_moves(self):
        flow = Flow(4)
        self.assertEqual(flow.run().actions, 0)
        self.assertEqual(flow.moves, [])

    def test_stale_repeat_does_not_become_second_frame(self):
        flow = Flow(3)
        flow.capture_stamp = 1.0
        with self.assertRaises(nav.NavigationError):
            flow.run()
        self.assertEqual(flow.moves, [])

    def test_after_dispatch_same_page_no_repeat(self):
        flow = Flow(3)
        flow.advance = False
        with self.assertRaisesRegex(nav.NavigationError, "种子仓库"):
            flow.run()
        self.assertEqual(flow.moves, [(3, (1582, 962))])

    def test_window_changes_during_second_read_no_click(self):
        flow = Flow(3)
        count = 0

        def change(frame):
            nonlocal count
            count += 1
            if count >= 2:
                flow.allowed = False
            return flow.recognize(frame)

        with self.assertRaisesRegex(nav.NavigationError, "窗口"):
            flow.run(change)
        self.assertEqual(flow.moves, [])

    def test_motion_different_position_does_not_click(self):
        flow = Flow(3)

        def move(frame):
            pos = (1582, 962) if round((flow.now - 1) / 0.08) % 2 else (1575, 962)
            return nav.Observation(frame, pos)

        with self.assertRaises(nav.NavigationError):
            flow.run(move)
        self.assertEqual(flow.moves, [])

    def test_before_dispatch_timestamp_dropped_even_if_next_is_expected(self):
        flow = Flow(3)
        flow.script = iter(((3, 1.0), (3, 1.08), (4, 1.07), (4, 1.10)))
        with self.assertRaisesRegex(nav.NavigationError, "种子仓库"):
            flow.run()
        self.assertEqual(flow.moves, [(3, (1582, 962))])
