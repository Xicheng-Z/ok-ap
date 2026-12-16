from dataclasses import replace
import unittest

from src.tasks.farm import seed_coverage as stock
from src.tasks.farm.warehouse_scan import seed_swipe_scan as scan
from src.tasks.farm.warehouse_scan import seed_swipe_slots as slots


def cards(items):
    return tuple(slots.Card(350 + 157 * i, key) for i, key in enumerate(items))


def page(start, end, first, last, **kw):
    return stock.Page("account", "warehouse", start, end,
                      tuple(stock.Card(i, "wheat", 3, 5) for i in range(first, last + 1)),
                      True, **kw)


class StockCoverage(unittest.TestCase):
    def test_continuous_with_overlap_keeps_duplicate_stacks(self):
        result = stock.inspect_coverage([page(True, False, 1, 8), page(False, True, 5, 12)])
        self.assertEqual(result.positions, tuple(range(1, 13)))
        self.assertEqual(len(result.verified_cards), 12)

    def test_requires_both_endpoints(self):
        for item in (page(False, True, 1, 8), page(True, False, 1, 8)):
            with self.subTest(item=item), self.assertRaises(stock.IncompleteBackpack):
                stock.certify([item])

    def test_gap_and_disagreement(self):
        first = page(True, False, 1, 8)
        good = page(False, True, 5, 12)
        changed = replace(good, cards=(replace(good.cards[0], quantity=6), *good.cards[1:]))
        shifted = replace(good, hut="other")
        for bad in (page(False, True, 9, 12), changed, shifted):
            with self.subTest(bad=bad), self.assertRaises(stock.IncompleteBackpack):
                stock.certify([first, bad])

    def test_pure_suffix_does_not_count_as_new_identification(self):
        first, suffix, final = page(True, False, 1, 8), page(False, False, 2, 8), page(False, True, 5, 12)
        verified = replace(suffix, forward_verified=True)
        self.assertEqual(len(stock.inspect_coverage([first, verified, final], forward_suffix=True).positions), 12)
        with self.assertRaises(stock.IncompleteBackpack):
            stock.inspect_coverage([first, suffix, final], forward_suffix=True)

    def test_do_not_combine_partial_card_reads(self):
        first, final = page(True, False, 1, 8), page(False, True, 8, 12)
        first = replace(first, cards=(*first.cards[:-1], replace(first.cards[-1], quantity=None)))
        final = replace(final, cards=(replace(final.cards[0], seed=None, stars=None), *final.cards[1:]))
        report = stock.inspect_coverage([first, final])
        self.assertEqual(report.missing_complete_view, (8,))
        with self.assertRaises(stock.IncompleteBackpack):
            stock.certify([first, final])

    def test_verified_empty_vs_failed_reader(self):
        item = stock.Page("account", "warehouse", True, True, (), True)
        with self.assertRaises(stock.IncompleteBackpack):
            stock.certify([item])
        self.assertEqual(stock.certify([replace(item, empty_verified=True)]), ())

    def test_clipped_edge(self):
        for key in ("clipped_left", "clipped_right"):
            with self.subTest(key=key), self.assertRaises(stock.IncompleteBackpack):
                stock.certify([page(True, True, 1, 5, **{key: True})])


class OrderedScan(unittest.TestCase):
    start = cards(["A", "A", "B", "C"])
    end = cards(["B", "C", "A", "D"])

    def good(self):
        return [
            scan.Observation("returned", None, self.start, self.start, "start", 1),
            scan.Observation("verified", -314, self.start, self.end, after_captured_at=2),
            scan.Observation("returned", None, self.end, self.end, "end", 3),
        ]

    def timed(self, *frames):
        counter = iter([0] + [10] * 60); frames = iter(frames); calls = []; reports = []
        def attempt(index, direction):
            calls.append((index, direction))
            return next(frames)
        result = scan.run_scan(attempt, clock=lambda: next(counter), pitch=157, on_observation=reports.append)
        return result, calls, reports

    def test_full_order_and_callback_positions(self):
        result, calls, reports = self.timed(*self.good())
        self.assertEqual(result, scan.ScanResult("coverage_verified", 6, 6))
        self.assertEqual(calls, [(1, "right"), (2, "left"), (3, "left")])
        self.assertEqual([r.kind for r in reports], ["first", "forward", "terminal"])
        self.assertEqual([i for i, _ in reports[-1].cards], [2, 3, 4, 5])

    def test_stale_accepted_frame(self):
        first, moved, _ = self.good()
        result, _, reports = self.timed(first, replace(moved, after_captured_at=1))
        self.assertEqual(result.status, "capture_time_unverified")
        self.assertEqual(len(reports), 1)

    def test_terminal_identity_conflict(self):
        first, moved, final = self.good()
        result, _, reports = self.timed(first, moved, replace(final, after=cards(["B", "C", "A", "X"])))
        self.assertEqual(result.status, "terminal_identity_conflict")
        self.assertEqual(len(reports), 2)

    def test_unknown_card_is_not_certified(self):
        first, moved, final = self.good(); partial = cards(["B", "C", "A", "?"])
        result, _, _ = self.timed(first, replace(moved, after=partial), replace(final, after=partial))
        self.assertEqual(result, scan.ScanResult("unknown_cards", 6, 5))

    def test_homing_result_is_not_start_evidence(self):
        result, calls, reports = self.timed(scan.Observation("returned", None, self.start, self.start))
        self.assertEqual(result.status, "start_unconfirmed")
        self.assertEqual((calls, reports), ([(1, "right")], []))

    def test_terminal_geometry_conflict(self):
        first, moved, final = self.good()
        last = (*self.end[:-1], replace(self.end[-1], center_x=self.end[-1].center_x + 7))
        result, calls, reports = self.timed(first, moved, replace(final, after=last))
        self.assertEqual(result.status, "terminal_geometry_conflict")
        self.assertEqual(len(calls), 3)
        self.assertEqual([r.kind for r in reports], ["first", "forward"])
