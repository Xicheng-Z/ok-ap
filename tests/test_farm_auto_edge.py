import unittest
from unittest.mock import Mock, patch

import numpy as np

from src.tasks.farm.warehouse_scan.horizontal_scroll import (
    HorizontalScroll,
    forward_rebound_shift,
    settled_forward_probe,
    stationary_edge_retry,
)
from src.tasks.farm.warehouse_scan.seed_swipe_motion import SwipeFrame
from src.tasks.farm.warehouse_scan.seed_swipe_scan import Observation
from src.tasks.farm.warehouse_scan.seed_swipe_slots import Card, shared_card_shift


class OutboundRecovery(unittest.TestCase):
    """W25 logged x432..1528 -> 481..1421 after a 511 drag. No source
    images were saved. Paint several different worlds with those same rims."""

    def _case(self, mode="normal"):
        from dataclasses import replace
        from types import SimpleNamespace as NS

        import src.tasks.farm.warehouse_scan.horizontal_scroll as mod
        from src.tasks.farm.seed_coverage import IncompleteBackpack
        from src.tasks.farm.warehouse_reader import WarehouseCard
        from src.tasks.farm.warehouse_scan.bound_capture import FrameBoundary, collect_frame_bound
        from src.tasks.farm.warehouse_scan.window_preview import LocalWindowPreview, WindowScope

        self.commands, self.log, self.grants, self.evidence = [], [], [], []
        probe = mode in ("short", "no_budget", "bad_short", "no_anchor")
        dist = 421 if probe else (-49 if mode == "back" else 577)
        xs = (432, 589, 745, 902, 1058, 1215, 1371, 1528, 1685, 1842, 1998, 2155, 2311, 2468)
        rng = np.random.default_rng(83632)
        world = rng.integers(0, 256, (86, 2600), dtype=np.uint8)
        world[:9] = world[70:74] = world[78:82] = 24
        for x in xs:
            world[:9, x - 56 : x + 56] = world[70:74, x - 56 : x + 56] = 196
        self.t = 1.0
        self.stage = 0
        first = 3 if probe else (0 if mode == "back" else 4)
        coords = {
            0: (0, None, range(-3, 5)),
            1: (0, 0, range(8)),
            2: (dist, first, range(first, first + 7)),
            3: (541, 3, range(3, 11)),
            4: (919, 6, range(6, 14)),
        }
        strips = {}
        rows = {}
        for k, (d, _start, ids) in coords.items():
            strip = world[:, 259 + d : 1612 + d].copy()
            if k == 2 and dist > 0:
                strip[:, :130] = 24  # mask clipped neighbour in the 8 -> 7 case
            if (k == 2 and (probe or mode == "weak")) or (k == 3 and mode == "no_anchor"):
                strip[10:69] = rng.integers(0, 256, (59, 1353), dtype=np.uint8)
            strips[k] = strip

            def row(i):
                x = 356 + round((i + 3) * 156.6) if k == 0 else xs[i] - d
                if k == 2 and i == first + 6:
                    x = 1421
                j = i + 3
                return WarehouseCard(x, ("pie", "tomato", "corn", "wheat")[j // 5], j % 5 + 1, 130 + j)

            rows[k] = tuple(row(i) for i in ids)
        if mode == "bad_short":
            # A later stack common to B and C but not A changed quantity.
            rows[3] = (*rows[3][:5], replace(rows[3][5], quantity=9), *rows[3][6:])
        if mode == "count":
            rows[2] = (replace(rows[2][0], quantity=10), *rows[2][1:])
        if mode == "identity":
            rows[2] = (replace(rows[2][0], icon="melon"), *rows[2][1:])
        samples = []

        def capture(_):
            self.t += 0.014
            im = np.zeros((1080, 1920, 3), np.uint8)
            im[0, 0, 0] = self.stage
            im[930:1016, 259:1612] = strips[self.stage][:, :, None]
            if self.stage == 2:
                samples.append(self.t)
                if mode == "settle" and len(samples) == 15:
                    im[930:1016, 259:1612] = np.roll(strips[2], 6, axis=1)[:, :, None]
                if mode == "changed" and len(samples) > 16:
                    im[0, 0, 1] = 1
            return im, self.t

        def decode(im, *, with_quantity=True):
            k = int(im[0, 0, 0])
            items = rows[k]
            if k == 1 and not with_quantity:
                # Motion-only labels can miss what a full local read resolves.
                return tuple(replace(r, icon=None) if i >= 3 else r for i, r in enumerate(items))
            if mode == "changed" and im[0, 0, 1]:
                return (replace(items[0], quantity=10), *items[1:])
            if mode == "missing" and k == 2:
                return (replace(items[0], tier=None), *items[1:])
            return items

        def sleep(delay):
            self.t += delay

        def permit():
            self.grants.append(True)
            return len(self.grants) == 1 and mode != "no_budget"

        reader = NS(is_warehouse=lambda _: True, decode_confirmed=decode)
        motion = HorizontalScroll(
            hwnd=3,
            focused=lambda: True,
            reader=reader,
            move=None,
            mouse=None,
            wait=sleep,
            clock=lambda: self.t,
            wider_forward=True,
            report_motion=self.log.append,
        )
        for t, dx in ((456, -536), (511, -573), (511, -537)):
            motion.stride["left"].observe(t, dx)
        motion.claim_forward_probe = permit if mode != "old_grant" else None
        motion.edge_reprobed.add("right")  # original start-retry budget already spent
        deltas = []

        def drag(hwnd, strip, a, b, **kw):
            self.assertTrue(kw["ready"]())
            self.commands.append((a[0], b[0]))
            if len(self.commands) == 1:
                self.stage = 2
                deltas[:] = [-100] + [0] * 15
            elif self.stage == 2 and a[0] - b[0] == 96:
                self.stage = 3
                deltas[:] = [-120] * 13
            elif self.stage != 4:
                distance = coords[self.stage][0] - 919
                self.stage = 4
                deltas[:] = [distance] * 16
            else:
                deltas[:] = [-31] + [0] * 12 if mode != "no_end" else [0] * 13
            return True

        offset = mod.horizontal_offset

        def measure(a, b):
            # Only synthetic motion aliases. Geometry, art, residual image
            # alignment, fresh captures, stitching and edge classifier are real.
            if a.shape == (86, 1278) and deltas:
                return deltas.pop(0)
            return offset(a, b)

        scope = WindowScope((3, 7), "warehouse")
        boundary = FrameBoundary(None, lambda: scope, capture, reader.is_warehouse, decode)
        lab = LocalWindowPreview(lambda: scope, lambda: self.t)

        def step(i, d, take):
            if i == 1:
                return Observation("returned", None, (), (), "start"), take()
            if i == 2:
                self.stage = 1
                return Observation("verified", -394, (), ()), take()
            evidence, last = motion(i, d, take)
            self.evidence.append((evidence.status, evidence.dx, evidence.edge))
            return evidence, last

        with (
            patch.object(mod, "drag_seed_strip", side_effect=drag),
            patch.object(mod, "horizontal_offset", side_effect=measure),
            patch.object(mod, "chain_offsets", return_value=None),
        ):
            try:
                collect_frame_bound(lab, boundary, step, clock=lambda: self.t, budget=6)
            except IncompleteBackpack as e:
                return str(e)
        ordered = lab.current_inventory()[2]
        self.assertEqual([q for _, _, q in ordered], list(range(130, 147)))
        return "ok"

    def test_8_to_7_real_collector_and_next_page_require_end(self):
        self.assertEqual(self._case(), "ok", self.log)
        self.assertEqual(self.commands[0], (1371, 860))
        self.assertIn("cards=8/7 right_x=1528/1421 left_x=432/481", self.log[0])
        self.assertEqual(self.evidence, [("verified", -577, None), ("verified", -342, None), ("returned", None, "end")])
        self.assertFalse(self.grants)

    def test_tail_recovers_from_single_unsettled_sample(self):
        self.assertEqual(self._case("settle"), "ok", self.log)
        self.assertEqual(self.evidence[0], ("verified", -577, None))
        self.assertFalse(self.grants)

    def test_short_joins_to_original_not_intermediate(self):
        self.assertEqual(self._case("short"), "ok", self.log)
        self.assertEqual(self.grants, [True])
        self.assertEqual(self.commands[1][0] - self.commands[1][1], 96)
        self.assertEqual(self.evidence, [("verified", -541, None), ("verified", -378, None), ("returned", None, "end")])

    def test_missing_end_never_publishes(self):
        self.assertNotEqual(self._case("no_end"), "ok")
        self.assertEqual(self.evidence[0], ("verified", -577, None))
        self.assertTrue(all(e[-1] is None for e in self.evidence))

    def test_reject_opposite_ambiguous_and_inconsistent(self):
        for mode in (
            "old_grant",
            "back",
            "missing",
            "identity",
            "count",
            "weak",
            "no_budget",
            "bad_short",
            "no_anchor",
            "changed",
        ):
            with self.subTest(mode=mode):
                self.assertNotEqual(self._case(mode), "ok")
                self.assertEqual(self.evidence, [("returned", None, None)], self.log)
                self.assertEqual(len(self.commands), 2 if mode in ("bad_short", "no_anchor") else 1, self.log)


class WideInterior(unittest.TestCase):
    def test_guided_return_1435_1510_requires_both_art_and_identity(self):
        from src.tasks.farm.warehouse_scan.horizontal_scroll import interpret_motion

        # Logged 511px right drag, 8/8, rightmost 1435 -> 1510. No original
        # images. Synthetic cards have shifted by 3 pitches + 75, not just 75.
        rng = np.random.default_rng(75)
        world = rng.integers(0, 256, (86, 2100), dtype=np.uint8)
        world[:9] = world[70:74] = world[78:82] = 24
        for i in range(12):
            x = 159 + 156 * i
            world[:9, x - 56 : x + 56] = world[70:74, x - 56 : x + 56] = 196
        start = world[:, 543 : 543 + 1353].copy()
        end = world[:, :1353].copy()
        old = tuple(Card(343 + 156 * i, str(i + 3)) for i in range(8))
        new = tuple(Card(418 + 156 * i, str(i)) for i in range(8))
        self.assertEqual((old[-1].center_x, new[-1].center_x), (1435, 1510))

        def check(direction="right", guided=True, art=end, labels=new):
            a, b, aa, bb = (start, art, old, labels) if direction == "right" else (art, start, labels, old)
            full = []
            for strip in (a, b):
                img = np.zeros((1080, 1920, 3), np.uint8)
                img[930:1016, 259:1612] = strip[:, :, None]
                full.append(img)
            frames = [
                SwipeFrame(t, d)
                for t, d in zip(
                    (500, 900, 1400, 1900, 2900), (100 if direction == "right" else -100, 0, 0, 0, 0), strict=False
                )
            ]
            replay = [a[:, 45:1323]] + [b[:, 45:1323]] * 5
            with patch("src.tasks.farm.warehouse_scan.horizontal_scroll.chain_offsets", return_value=None):
                step, edge = interpret_motion(
                    direction, replay, frames, aa, bb, 511, False, True, False, gutters=full, guided_rebound=guided
                )
            return (step.status, step.dx, edge)

        self.assertEqual(check(guided=False), ("returned", None, None))
        self.assertEqual(check(), ("verified", -543, None))
        self.assertEqual(check(direction="left"), ("verified", -543, None))
        self.assertEqual(check(labels=tuple(Card(c.center_x, "?") for c in new)), ("returned", None, None))
        bad = end.copy()
        bad[12:70] = rng.integers(0, 256, (58, 1353), dtype=np.uint8)
        self.assertEqual(check(art=bad), ("returned", None, None))

    def _full_margin_scan(self, *, damage=None, recover=True):
        from src.tasks.farm.warehouse_scan.horizontal_scroll import interpret_motion, verified_slot_pairs

        # Observed 7 -> 8 cards, rightmost x1397 -> x1447, 511px drag.
        # -576 is one possible identity shift, NOT a measured live offset.
        rng = np.random.default_rng(1447)
        world = rng.integers(0, 256, (86, 2150), dtype=np.uint8)
        world[:9] = world[70:74] = world[78:82] = 24
        xs = [round(1397 - 259 + (i - 6) * 156.6) for i in range(13)]
        for x in xs:
            world[:9, x - 56 : x + 56] = world[70:74, x - 56 : x + 56] = 196
        a, b = world[:, :1353].copy(), world[:, 576 : 576 + 1353].copy()
        a[:, 1331:] = 24  # partial right rim of the next, uncounted card
        old = tuple(Card(x + 259, str(i + 3)) for i, x in enumerate(xs[:7]))
        new = tuple(Card(xs[i] + 259 - 576, str(i + 3)) for i in range(3, 11))
        self.assertEqual((old[-1].center_x, new[-1].center_x), (1397, 1447))
        if damage == "identity":
            new = (Card(new[0].center_x, "conflict"), *new[1:])
        if damage == "art":
            b[12:70] = rng.integers(0, 256, (58, 1353), dtype=np.uint8)
        full = []
        for strip in (a, b):
            image = np.zeros((1080, 1920, 3), np.uint8)
            image[930:1016, 259:1612] = strip[:, :, None]
            full.append(image)
        frames = [SwipeFrame(t, d) for t, d in zip((500, 900, 1400, 1900, 2900), (-100, 0, 0, 0, 0), strict=False)]
        replay = [a[:, 45:1323]] + [b[:, 45:1323]] * 5
        self.assertEqual(len(verified_slot_pairs(replay[0], replay[-1], -576, max_shift=636)), 3)
        self.assertEqual(len(verified_slot_pairs(a, b, -576, max_shift=636)), 4)
        if damage == "settling":
            replay[-2] = np.roll(replay[-2], 5, axis=1)
        step, edge = interpret_motion(
            "left", replay, frames, old, new, 511, False, True, False, gutters=full, recover_forward_rebound=recover
        )
        return Observation(step.status, step.dx, old, new, edge)

    def test_scan_margin_1397_1447_continues_until_separate_endpoint(self):
        from src.tasks.farm.warehouse_scan.seed_swipe_scan import run_scan

        current = self._full_margin_scan()
        self.assertEqual((current.status, current.dx, current.edge), ("verified", -576, None))
        # Independent start and end observations; the recovered move alone
        # cannot certify the terminal, and overlapping slots are counted once.
        start = tuple(Card(round(356 + 156.6 * i), str(i)) for i in range(8))
        end = tuple(Card(round(1549 + 156.6 * (i - 7)), str(8 + i)) for i in range(8))
        pages = [
            Observation("returned", None, start, start, "start"),
            Observation("verified", -369, start, current.before),
            current,
            Observation("verified", -211, current.after, end),
            Observation("returned", None, end, end, "end"),
        ]
        result = run_scan(lambda i, d: pages[i - 1], budget=len(pages))
        self.assertEqual((result.status, result.confirmed_slots, result.known_slots), ("coverage_verified", 16, 16))
        self.assertEqual(run_scan(lambda i, d: pages[i - 1], budget=3).status, "scan_budget")

    def test_scan_margin_1397_1447_never_covers_unknown_or_conflicting_motion(self):
        for damage in ("identity", "art", "settling", None):
            obs = self._full_margin_scan(damage=damage, recover=damage is not None)
            self.assertEqual((obs.status, obs.dx, obs.edge), ("returned", None, None), damage)

    def test_no_fast_edge_drift_or_rebound(self):
        from src.tasks.farm.warehouse_scan.horizontal_scroll import wide_interior_shift

        # A 520-pixel movement with five identities in common.
        before = tuple(Card(370 + 156 * i, str(i)) for i in range(8))
        after = tuple(Card(370 + 156 * i - 520, str(i)) for i in range(3, 11))
        crop = np.zeros((86, 1353), np.uint8)
        stamps = [0.80, 1.04, 1.30, 1.55]
        frames = [SwipeFrame(round(t * 1000), -520) for t in stamps]
        trace = [(t, crop, -520) for t in stamps]

        def check(a=before, b=after, samples=trace, direction="left"):
            return wide_interior_shift(direction, a, b, crop, crop, frames, samples)

        module = "src.tasks.farm.warehouse_scan.horizontal_scroll."
        self.enterContext(patch(module + "short_link", return_value=0))
        drift = self.enterContext(patch(module + "horizontal_offset", return_value=0))
        slots = self.enterContext(patch(module + "verified_slot_pairs", return_value=range(5)))
        gutter = self.enterContext(patch(module + "has_placeholder_gutter", return_value=False))
        self.assertEqual(check(), -520)
        self.assertEqual(check(after, before, [(t, crop, 520) for t in stamps], "right"), -520)
        self.assertIsNone(check(samples=[*trace[:-1], trace[-2]]))
        self.assertIsNone(check(samples=[*trace[:-1], (1.55, crop, 0)]))
        self.assertIsNone(check(b=(*after[:-1], Card(1549, "other"))))
        self.assertIsNone(check(b=before))
        gutter.return_value = True
        self.assertIsNone(check())
        gutter.return_value = False
        drift.return_value = 6
        self.assertIsNone(check())
        drift.return_value = 0
        slots.return_value = range(3)
        self.assertIsNone(check())


class RetryEvidence(unittest.TestCase):
    def setUp(self):
        self.cards = (Card(356, "corn:3"), Card(512, "wheat:1"))
        self.trace = ((1, object(), 0), (2, object(), 0), (3, object(), 0))

    @patch("src.tasks.farm.warehouse_scan.horizontal_scroll.short_link", return_value=0)
    def test_unchanged_ids_geometry_and_three_distinct_frames(self, _):
        self.assertTrue(stationary_edge_retry(self.cards, self.cards, self.trace, None))
        self.assertFalse(stationary_edge_retry(self.cards, self.cards, (*self.trace[:2], self.trace[1]), None))
        for bad in (
            (Card(361, "corn:3"), self.cards[1]),
            (Card(356, "?"), self.cards[1]),
            (Card(356, "corn:4"), self.cards[1]),
        ):
            self.assertFalse(stationary_edge_retry(self.cards, bad, self.trace, None))

    @patch("src.tasks.farm.warehouse_scan.horizontal_scroll.short_link", side_effect=[0, 1])
    def test_reject_asymmetric_pixels(self, _):
        self.assertFalse(stationary_edge_retry(self.cards, self.cards, self.trace, None))

    def test_single_retry_per_direction_never_certifies_static_frame(self):
        no = Observation("no_motion", None, self.cards, self.cards)
        verified = Observation("returned", None, self.cards, self.cards, "end")
        swipe = Mock(side_effect=[(no, 1, True), (no, 2, False), (no, 3, True), (no, 4, True), (verified, 5, False)])
        motion = HorizontalScroll(hwnd=1, focused=lambda: True, reader=None, move=None, mouse=None, clock=lambda: 1)
        motion.deadline = 85
        motion._swipe = swipe
        self.assertEqual(motion(1, "right", None), (no, 2))
        self.assertEqual(motion(2, "right", None), (no, 3))
        self.assertEqual(motion(3, "left", None), (verified, 5))
        self.assertEqual(
            [c.kwargs for c in swipe.call_args_list],
            [{}, {"probe_from": self.cards}, {}, {}, {"probe_from": self.cards}],
        )

    @patch("src.tasks.farm.warehouse_scan.horizontal_scroll.short_link", return_value=0)
    def test_forward_return_allows_small_rest_offset_but_not_a_different_page(self, link):
        before = tuple(Card(904 + 156 * i, key) for i, key in enumerate(("a", "b", "c", "d")))
        after = tuple(Card(c.center_x - 4, c.key) for c in before)
        self.assertFalse(stationary_edge_retry(before, after, self.trace, None))
        self.assertTrue(settled_forward_probe(before, after, self.trace))
        self.assertFalse(settled_forward_probe(before, after[1:], self.trace))
        self.assertFalse(settled_forward_probe(before, (*after[:-1], Card(after[-1].center_x, "e")), self.trace))
        self.assertFalse(settled_forward_probe(before, after, (*self.trace[:2], self.trace[1])))
        link.return_value = 3
        self.assertFalse(settled_forward_probe(before, after, self.trace))

    def _home_return(
        self, *, held=True, changed=False, drift=2, stale=False, guided=False, missing=False, interior=False
    ):
        # The log only contained 8/8 and 1457 -> 1459. Leftmost positions,
        # image texture and displacement traces here are deliberately synthetic.
        from types import SimpleNamespace as NS

        import src.tasks.farm.warehouse_scan.horizontal_scroll as mod

        rng = np.random.default_rng(1903)
        original = rng.integers(0, 255, (86, 1278), dtype=np.uint8)
        reports, commands = [], []
        motion = HorizontalScroll(
            hwnd=1,
            focused=lambda: True,
            reader=NS(is_warehouse=lambda _: True),
            move=None,
            mouse=None,
            wider_forward=True,
            report_motion=reports.append,
            wait=lambda d: now.__setitem__(0, now[0] + d),
            clock=lambda: now[0],
        )
        motion.guided = guided
        if interior:
            motion.retry_short()
        now = [1.0]
        phase, released = [0], []

        def take():
            now[0] += 0.012
            offset = 0 if phase[0] == 0 else drift
            if phase[0] == 2 and held:
                offset += 31
            # A 9px bounce produces "returned" but is below the 12px
            # independent boundary requirement. Let the real classifier decide.
            if phase[0] == 1 and len(commands) == 1:
                if not released:
                    offset = 9
                released.append(now[0])
            frame = np.roll(original, offset, axis=1)
            stamp = released[0] if stale and released else now[0]
            return NS(snapshot=frame, stamp=stamp)

        def cards(frame):
            return tuple(
                Card(
                    (436 if interior else 359) + round(i * 1098 / 7) + (drift if phase[0] else 0),
                    "changed"
                    if changed and phase[0] and i == 0
                    else "?"
                    if missing and phase[0] and len(commands) == 1 and i == 2
                    else str(i),
                )
                for i in range(8)
            )

        def drag(hwnd, strip, a, b, **kw):
            self.assertTrue(kw["ready"]())
            commands.append(b[0] - a[0])
            if len(commands) == 2:
                phase[0] = 2
                self.assertTrue(kw["settle_before_release"](now[0] + 0.75))
            phase[0] = 1
            return True

        motion._crop = lambda frame: frame
        motion._cards = cards
        with patch.object(mod, "drag_seed_strip", side_effect=drag):
            observed, _ = motion(1, "right", take)
        return observed, commands, reports

    def test_interior_return_justifies_one_short_probe_never_an_edge(self):
        for stale in (False, True):
            evidence, commands, reports = self._home_return(interior=True, held=False, stale=stale)
            self.assertEqual(commands, [215] if stale else [215, 96], reports)
            self.assertIn("status=returned", reports[0])
            self.assertIsNone(evidence.edge)
            self.assertIsNone(evidence.dx)

    def test_return_then_short_positive_left_proof_starts_coverage(self):
        from src.tasks.farm.warehouse_scan.seed_swipe_scan import run_scan

        evidence, commands, reports = self._home_return()
        self.assertEqual(commands, [129, 96])
        self.assertIn("right_x=1457/1459", reports[0])
        self.assertIn("status=returned", reports[0])
        self.assertIn("edge=None", reports[0])
        self.assertIn("will_probe=True", reports[0])
        self.assertIn("short_probe=True", reports[1])
        self.assertEqual(evidence.edge, "start")
        last = (*tuple(Card(c.center_x, c.key) for c in evidence.after[1:]), Card(1616, "8"))
        last = tuple(Card(c.center_x - 157, c.key) for c in last)
        edits = [
            evidence,
            Observation("verified", -157, evidence.after, last),
            Observation("returned", None, last, last, "end"),
        ]
        r = run_scan(lambda i, d: edits[i - 1], budget=3)
        self.assertEqual((r.status, r.confirmed_slots), ("coverage_verified", 9))

    def test_small_drift_is_not_endpoint_or_retry_on_changed_row(self):
        evidence, commands, _ = self._home_return(missing=True)
        self.assertEqual(commands, [129, 96])
        self.assertNotIn("?", [c.key for c in evidence.after])
        for damage in ({"held": False}, {"changed": True}, {"drift": 6}, {"guided": True}, {"stale": True}):
            with self.subTest(damage=damage):
                evidence, commands, _ = self._home_return(**damage)
                self.assertIsNone(evidence.edge)
                self.assertEqual(commands, [129, 96] if "held" in damage else [129])

    def _w17_end(
        self,
        *,
        drift=-5,
        held=True,
        changed=False,
        stale=False,
        guided=False,
        extra=0,
        blank=False,
        return_after=False,
        weak=False,
        rounding=False,
        few=False,
        no_gap=False,
    ):
        """Synthetic images; only the 8/8 endpoints and 129px command are logged."""
        from types import SimpleNamespace as NS

        import src.tasks.farm.warehouse_scan.horizontal_scroll as mod

        rng = np.random.default_rng(2032)
        strip = rng.integers(0, 255, (86, 1353), dtype=np.uint8)
        if few and not no_gap:
            strip[:, 1079 + 70 - 259 :] = 24
        elif blank:
            strip[:, 1392 + 70 - 259 :] = 24
        now, stage, seen, returned = [1.0], [0], [], []
        reports, commands = [], []
        motion = HorizontalScroll(
            hwnd=1,
            focused=lambda: True,
            reader=NS(is_warehouse=lambda _: True),
            move=None,
            mouse=None,
            wider_forward=True,
            report_motion=reports.append,
            wait=lambda d: now.__setitem__(0, now[0] + d),
            clock=lambda: now[0],
        )
        motion.guided = guided

        def take():
            now[0] += 0.012
            offset = 0 if stage[0] == 0 else drift
            if stage[0] == 1:
                if not seen:
                    offset = -9
                seen.append(now[0])
            if stage[0] == 2 and held:
                offset -= 31
            if stage[0] == 3:
                offset += extra
                if return_after and not returned:
                    offset -= 28
                returned.append(now[0])
            frame = np.zeros((1080, 1920, 3), np.uint8)
            frame[930:1016, 259:1612] = np.roll(strip, offset, axis=1)[:, :, None]
            stamp = seen[0] if stale and seen else now[0]
            return NS(snapshot=frame, stamp=stamp)

        def cards(frame):
            offset = 0 if stage[0] == 0 else drift + (extra if stage[0] == 3 else 0)
            if few:
                return tuple(Card(x + offset, str(i + 2)) for i, x in enumerate((453, 610, 766, 923, 1079)))
            return tuple(
                Card(
                    452 + round(i * 1096 / 7) + offset + ((0, 0, 0, 1, -1, 0, 1, 0)[i] if rounding and stage[0] else 0),
                    "?"
                    if weak and i >= 3 and stage[0]
                    else "conflict"
                    if changed and i == 3 and stage[0]
                    else str(i + 2),
                )
                for i in range(7 if blank else 8)
            )

        def drag(hwnd, strip, a, b, **kw):
            self.assertTrue(kw["ready"]())
            commands.append(b[0] - a[0])
            if len(commands) == 2:
                stage[0] = 2
                self.assertTrue(kw["settle_before_release"](now[0] + 0.75))
                stage[0] = 3
            else:
                stage[0] = 1
            return True

        motion._cards = cards
        with patch.object(mod, "drag_seed_strip", side_effect=drag):
            observed, _ = motion(7, "left", take)
        return observed, commands, reports

    def test_five_visible_real_geometry_grips_last_not_gutter(self):
        from src.tasks.farm.warehouse_scan.seed_swipe_scan import run_scan

        for held in (True, False):
            evidence, commands, reports = self._w17_end(few=True, drift=0, held=held)
            self.assertEqual(commands, [-129, -96])
            self.assertIn("from_x=1079 to_x=950", reports[0])
            self.assertIn("from_x=1079 to_x=983", reports[1])
            self.assertEqual(evidence.edge, "end" if held else None)
            first = tuple(Card(464 + round(i * 156.5), str(i)) for i in range(7))
            pages = [
                Observation("returned", None, first, first, "start"),
                Observation("verified", -325, first, evidence.before),
                evidence,
            ]
            simulation = run_scan(lambda i, d: pages[i - 1], budget=3)
            self.assertEqual(simulation.status, "coverage_verified" if held else "end_unconfirmed")
            self.assertEqual((simulation.confirmed_slots, simulation.known_slots), (7, 7))

    def test_five_visible_opaque_margin_still_allows_drag_not_end(self):
        evidence, commands, reports = self._w17_end(few=True, drift=0, no_gap=True)
        self.assertEqual(commands, [-129, -96])
        self.assertIn("from_x=1079", reports[0])
        self.assertIsNone(evidence.edge)

    def test_five_visible_legitimate_progress_not_terminal(self):
        evidence, commands, _ = self._w17_end(few=True, drift=0, extra=-96)
        self.assertEqual(commands, [-129, -96])
        self.assertEqual((evidence.status, evidence.dx, evidence.edge), ("verified", -96, None))

    def test_right_1548_to_1543_needs_actual_rebound_and_original_page(self):
        from src.tasks.farm.warehouse_scan.seed_swipe_scan import run_scan

        evidence, commands, reports = self._w17_end()
        self.assertEqual(commands, [-129, -96])
        for entry in ("right_x=1548/1543", "left_x=452/447", "status=returned", "edge=None", "will_probe=True"):
            self.assertIn(entry, reports[0])
        self.assertIn("short_probe=True", reports[1])
        self.assertEqual((evidence.edge, evidence.before[-1].center_x), ("end", 1548))
        start = tuple(Card(356 + round(i * 156.6), str(i)) for i in range(8))
        pages = [
            Observation("returned", None, start, start, "start"),
            Observation("verified", -217, start, evidence.before),
            evidence,
        ]
        result = run_scan(lambda i, d: pages[i - 1], budget=3)
        self.assertEqual((result.status, result.confirmed_slots, result.known_slots), ("coverage_verified", 10, 10))
        original = pages[1].after
        for bad, reason in (
            (Card(1549, "9"), "terminal_geometry_conflict"),
            (Card(1548, "other"), "terminal_identity_conflict"),
        ):
            pages[1] = Observation("verified", -217, start, (*original[:-1], bad))
            self.assertEqual(run_scan(lambda i, d: pages[i - 1], budget=3).status, reason)

    def test_measured_minus_five_with_quantized_edges(self):
        from dataclasses import replace

        from src.tasks.farm.warehouse_scan.seed_swipe_scan import rounded_rest, run_scan

        evidence, commands, _ = self._w17_end(rounding=True)
        self.assertEqual(commands, [-129, -96])
        self.assertEqual((evidence.edge, evidence.terminal_shift), ("end", -5))
        start = tuple(Card(356 + round(i * 156.6), str(i)) for i in range(8))
        pages = [
            Observation("returned", None, start, start, "start"),
            Observation("verified", -217, start, evidence.before),
            evidence,
        ]
        self.assertEqual(run_scan(lambda i, d: pages[i - 1], budget=3).status, "coverage_verified")
        for dx in (None, -6, -4, 5):
            pages[-1] = replace(evidence, terminal_shift=dx)
            self.assertEqual(run_scan(lambda i, d: pages[i - 1], budget=3).status, "terminal_geometry_conflict")
        self.assertFalse(rounded_rest((0,) * 8, (-6,) * 8, -5))
        self.assertFalse(rounded_rest((0,) * 8, (-5,) * 7 + (-7,), -5))
        self.assertFalse(rounded_rest((0,) * 8, (-5,) * 7, -5))
        self.assertFalse(rounded_rest((0,) * 8, (-5,) * 7 + (5,), -5))
        self.assertTrue(rounded_rest((0,) * 8, (5, 5, 5, 4, 6, 5, 4, 5), 5))
        self.assertIsNone(self._w17_end(rounding=True, held=False)[0].edge)

    def test_requires_independent_forward_and_reverse_pixels_on_rounding(self):
        import src.tasks.farm.warehouse_scan.horizontal_scroll as mod

        a = tuple(Card(452 + round(i * 1096 / 7), str(i)) for i in range(8))
        b = tuple(Card(c.center_x - dx, c.key) for c, dx in zip(a, (5, 5, 5, 4, 6, 5, 4, 5), strict=False))
        for links in ((-5, 4), (-6, 6), (-5, None), (None, None)):
            with patch.object(mod, "short_link", side_effect=links):
                self.assertIsNone(mod._right_rest_shift(a, b, None, None))

    def test_post_release_rebound_without_held_measurement(self):
        evidence, commands, _ = self._w17_end(held=False, return_after=True)
        self.assertEqual((commands, evidence.edge), ([-129, -96], "end"))

    def test_no_end_from_static_conflicting_unsettled_or_off_page(self):
        for damage in (
            {"held": False},
            {"stale": True},
            {"drift": -6},
            {"changed": True},
            {"guided": True},
            {"weak": True},
            {"extra": -1},
        ):
            with self.subTest(damage=damage):
                evidence, commands, _ = self._w17_end(**damage)
                self.assertIsNone(evidence.edge)
                self.assertEqual(commands, [-129, -96] if "held" in damage or "extra" in damage else [-129])

    def test_blank_gutter_still_needs_rebound(self):
        for held in (False, True):
            evidence, commands, _ = self._w17_end(blank=True, drift=0, held=held)
            self.assertEqual(commands[-1], -96)
            self.assertEqual(evidence.edge, "end" if held else None)

    def test_real_probe_advance_includes_preprobe_drift(self):
        evidence, commands, _ = self._w17_end(extra=-96)
        self.assertEqual(commands, [-129, -96])
        self.assertEqual((evidence.status, evidence.dx, evidence.edge), ("verified", -101, None))

    def test_focus_loss_never_reprobes(self):
        no = Observation("no_motion", None, self.cards, self.cards)
        motion = HorizontalScroll(hwnd=1, focused=lambda: False, reader=None, move=None, mouse=None, clock=lambda: 1)
        motion.deadline = 85
        motion._swipe = Mock(return_value=(no, 1, True))
        self.assertEqual(motion(1, "left", None), (no, 1))
        motion._swipe.assert_called_once()


class PartialAdvance(unittest.TestCase):
    def test_eight_to_eight_can_advance_with_rightmost_center_moving_right(self):
        # Same geometry as the log; -94 is a synthetic example, not a measured live shift.
        before = tuple(Card(385 + 156 * i, str(i)) for i in range(8))
        after = tuple(Card(447 + 156 * i, str(i + 1)) for i in range(8))
        rng = np.random.default_rng(42)
        base = rng.integers(0, 256, (86, 1600), dtype=np.uint8)
        base[:9] = 24
        base[70:74] = 24
        base[78:82] = 24
        for i in range(10):
            center = 81 + 156 * i
            base[:9, center - 56 : center + 56] = 196
            base[70:74, center - 56 : center + 56] = 196
        a = base[:, :1278].copy()
        b = base[:, 94:1372].copy()
        frames = [SwipeFrame(t, 0) for t in (600, 900, 1200, 1500)]
        dx = shared_card_shift(before, after, "left")
        self.assertEqual(dx, -94)
        self.assertEqual(forward_rebound_shift([a, b, b, b, b], frames, before, after, dx, 511), -94)
        self.assertIsNone(forward_rebound_shift([a, b, b, b, b], frames, before, after, -250, 511))
        self.assertIsNone(forward_rebound_shift([a, b, b, b, b], frames, before, after, None, 511))
        self.assertIsNone(forward_rebound_shift([a, b, np.roll(b, 5, axis=1), b, b], frames, before, after, dx, 511))
