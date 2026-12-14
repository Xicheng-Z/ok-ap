from unittest import TestCase

from src.tasks.farm import preset_operation as op
from src.tasks.farm.seed_presets import Seed, Stack
from src.tasks.farm.warehouse_pending import PendingCell


class QueueReceipts(TestCase):
    head = Stack(Seed("小麦类", 1), 20)
    old = Stack(Seed("番茄类", 2), 8)
    prior = Stack(Seed("新月薯种子", 2), 90)
    planned = Stack(Seed("玉米类", 1), 100)

    @staticmethod
    def row(*items):
        return tuple(items) + (None,) * (12 - len(items))

    @staticmethod
    def pair(*grids):
        return tuple(tuple(PendingCell(i, v) for i, v in enumerate(g, 1)) for g in grids)

    def test_one_budget_when_incoming_becomes_head(self):
        for old, used, allow in (
            (1, 29, True),
            (20, 10, True),
            (30, 0, True),
            (29, 2, False),
            (30, 30, False),
            (31, 0, False),
        ):
            with self.subTest(old=old, used=used):
                before = self.row(Stack(self.head.seed, old))
                current = self.row(Stack(self.planned.seed, 100 - used))
                self.assertEqual(op._credited_slot(before, self.planned, current), 0 if allow else None)

    def test_shift_then_arrival_requires_observed_new_slot(self):
        before = self.row(self.head, self.old, self.prior)
        first = self.row(self.old, self.prior)
        second = self.row(self.old, self.prior, self.planned)
        result = op._motion_witness(before, self.planned, self.pair(first, second))
        self.assertEqual(result, (second, "arrival", 3))
        self.assertIsNone(op._motion_witness(before, self.planned, self.pair(second, first)))

    def test_same_neighbor_after_natural_move_does_not_depend_on_old_index(self):
        before = self.row(self.head, self.old, self.prior)
        first = self.row(self.old, Stack(self.prior.seed, 91), self.planned)
        second = self.row(self.old, self.prior, self.planned)
        for pair in ((first, second), (second, first)):
            result = op._motion_witness(before, self.planned, self.pair(*pair))
            self.assertEqual(result, (second, "neighbor", 2))

    def test_never_convert_known_unsafe_motion_to_a_receipt(self):
        before = self.row(self.head, self.old)
        ok = self.row(self.head, self.old, self.planned)
        for bad in (
            self.row(self.head, None, self.planned),
            self.row(self.head, self.planned, self.planned),
            self.row(self.old, self.head, self.planned),
            self.row(Stack(self.head.seed, 21), self.old, self.planned),
            self.row(self.head, self.old, Stack(self.planned.seed, 101)),
            self.row(self.head, self.old, Stack(Seed("玉米类", 2), 100)),
            self.row(self.head, self.old, None, self.planned),
            self.row(self.head, self.old, self.planned, self.prior),
        ):
            with self.subTest(bad=bad):
                self.assertIsNone(op._motion_witness(before, self.planned, self.pair(ok, bad)))

    def test_follow_disputed_stack_only_if_it_survived(self):
        old = self.row(self.head, self.old, self.prior, self.planned)
        moved = self.row(self.old, self.prior, self.planned)
        now_head = self.row(self.prior, self.planned)
        gone = self.row(self.planned)
        self.assertTrue(op._neighbor_reconfirmed(old, moved, 3))
        self.assertFalse(op._neighbor_reconfirmed(old, now_head, 3))
        self.assertFalse(op._neighbor_reconfirmed(old, gone, 3))
        self.assertFalse(op._neighbor_reconfirmed(old, self.row(self.old, self.old, self.planned), 3))

    def test_sources_and_target_must_be_unique(self):
        before = self.row(self.head, self.old)
        for bad in (
            self.row(self.head, self.planned),
            self.row(self.head, self.old),
            self.row(self.head, self.old, self.planned, self.planned),
        ):
            self.assertIsNone(op._credited_slot(before, self.planned, bad))
        self.assertIsNone(op._credited_slot(before, self.old, before))
