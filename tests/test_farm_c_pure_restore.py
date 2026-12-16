"""Pure C recovery checks with synthetic rows; no game or native input."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from src.tasks.farm import pending_replacement as replacement
from src.tasks.farm import warehouse_page_reader, warehouse_pending
from src.tasks.farm.category_plan import QUANTITY_LABELS
from src.tasks.farm.pending_batch_readonly import observe_batch_grid
from src.tasks.farm.pending_grid_model import PendingCell, UnconfirmedGrid, confirm_pending_grid, queue_progress
from src.tasks.farm.pending_replacement_flow import RemovalNotSent, clear_grid_then_plan
from src.tasks.farm.pending_withdrawal_receipts import BatchGrid, RefreshedWithdrawal, confirm_batch_step
from src.tasks.farm.seed_coverage import IncompleteBackpack
from src.tasks.farm.seed_presets import Seed, Stack
from src.tasks.farm.seed_stack_identity import stack_key
from src.tasks.farm.warehouse_store_readback import OneStackObservation, receipt_from_readback

SCOPE = (100, 200)
ROLE = b"r" * 32
WHEAT = Stack(Seed(QUANTITY_LABELS["wheat"], 1), 10)
CORN = Stack(Seed(QUANTITY_LABELS["corn"], 2), 9)


def row(*items):
    return items + (None,) * (12 - len(items))


def cells(items):
    return tuple(PendingCell(i, item) for i, item in enumerate(items, 1))


def grid(tick, items, *, scope=SCOPE, role=ROLE):
    return BatchGrid(scope, tick, items, role)


class PureCRecovery(TestCase):
    def test_reexport_does_not_require_a_second_type_or_ocr(self):
        self.assertIs(warehouse_pending.PendingCell, PendingCell)
        self.assertIs(warehouse_pending._star_votes, warehouse_page_reader._star_votes)
        self.assertIs(replacement.BatchGrid, BatchGrid)
        self.assertEqual(stack_key(CORN), "corn:2")

    def test_two_positive_empty_rows_are_required(self):
        valid = cells(row())
        self.assertEqual(confirm_pending_grid(valid, valid), row())
        for second in (valid[:11], (*valid[:11], PendingCell(11, None)), cells(row(CORN))):
            with self.subTest(second=second), self.assertRaises(UnconfirmedGrid):
                confirm_pending_grid(valid, second)

    def test_only_ordered_head_progress(self):
        first = row(WHEAT, CORN)
        self.assertTrue(queue_progress(first, row(CORN)))
        self.assertTrue(queue_progress(first, row(Stack(WHEAT.seed, 8), CORN)))
        for changed in (row(WHEAT), row(Stack(WHEAT.seed, 11), CORN), row(CORN, WHEAT)):
            with self.subTest(changed=changed):
                self.assertFalse(queue_progress(first, changed))

    def test_verified_tail_and_stale_or_foreign_evidence(self):
        before = grid(100, row(WHEAT, CORN))
        self.assertEqual(confirm_batch_step(before, grid(200, row(WHEAT))), 2)
        for after in (grid(100, row(WHEAT)), grid(200, row(WHEAT), scope=(100, 201)),
                      grid(200, row(WHEAT), role=b"x" * 32), grid(200, row(CORN))):
            with self.subTest(after=after), self.assertRaises(ValueError):
                confirm_batch_step(before, after)

    def test_empty_tail_does_not_prove_removed_identity(self):
        before = grid(100, row(WHEAT, CORN))
        wrong = RefreshedWithdrawal(SCOPE, 200, row(CORN), ROLE, row(CORN), 150)
        with self.assertRaises(ValueError):
            confirm_batch_step(before, wrong)
        good = RefreshedWithdrawal(SCOPE, 200, row(WHEAT), ROLE, row(WHEAT), 150)
        self.assertEqual(confirm_batch_step(before, good), 2)

    def test_readonly_checkpoint_needs_both_frames_new_same_role(self):
        observations = [(10.01, ROLE), (10.09, ROLE)]
        def read(after):
            captures = iter(SimpleNamespace(
                scope=SimpleNamespace(binding=SCOPE), stamp=stamp, snapshot=role
            ) for stamp, role in observations)
            with patch("src.tasks.farm.warehouse_pending.read_visible_pending", return_value=cells(row())):
                return observe_batch_grid(
                    SimpleNamespace(capture=lambda: next(captures)),
                    reader=SimpleNamespace(is_warehouse=lambda f: True), recognize=None,
                    read_role=lambda f: f, expected_role=ROLE, same_scope=lambda: SCOPE,
                    after_tick=after, clock=lambda: 10.10, wait=lambda seconds: None,
                )
        self.assertEqual(read(100000000).pending, row())
        with self.assertRaises(IncompleteBackpack):
            read(100100000)
        observations[1] = (10.09, b"x" * 32)
        with self.assertRaises(IncompleteBackpack):
            read(100000000)

    def test_withdraw_before_scan_and_only_once(self):
        initial = grid(100, row(WHEAT, CORN))
        actions = []
        def preflight(g, _slot):
            return grid(g.frame_number + 1, g.pending)
        def remove(g, slot, _item):
            actions.append(slot)
            return grid(g.frame_number + 1, (*g.pending[:slot-1], None, *g.pending[slot:]))
        def scan(g):
            self.assertEqual(g.pending, row())
            actions.append("scan")
            return OneStackObservation(SCOPE, g.frame_number + 1, (WHEAT, CORN), g.pending), ROLE
        result = clear_grid_then_plan(initial, None, priority=(), still_current=lambda: True,
                                      confirm_before=preflight, remove_once=remove, scan_final=scan)
        self.assertEqual(result.status, "clear_and_stock_verified")
        self.assertEqual(tuple(r.slot for r in result.returned), (2, 1))
        self.assertEqual(actions, [2, 1, "scan"])

    def test_no_second_action_after_uncertain_dispatch(self):
        initial = grid(100, row(WHEAT, CORN))
        actions = []
        def remove(g, slot, _item):
            actions.append(slot)
            if slot == 1:
                raise RuntimeError("synthetic unknown after dispatch")
            return grid(g.frame_number + 1, row(WHEAT))
        result = clear_grid_then_plan(initial, None, priority=(), still_current=lambda: True,
                                      confirm_before=lambda g, _s: grid(g.frame_number+1, g.pending),
                                      remove_once=remove, scan_final=lambda g: self.fail("scan"))
        self.assertEqual(actions, [2, 1])
        self.assertEqual(result.status, "remove_outcome_unknown")
        self.assertEqual(tuple(r.slot for r in result.returned), (2,))

    def test_known_unsent_and_cancel_do_not_scan_or_credit(self):
        initial = grid(100, row(WHEAT))
        def declined(*_):
            raise RemovalNotSent("synthetic not dispatched")
        for permitted, expected in ((True, "remove_not_dispatched"), (False, "scope_changed")):
            with self.subTest(permitted=permitted):
                result = clear_grid_then_plan(initial, None, priority=(), still_current=lambda: permitted,
                                              confirm_before=lambda g, _s: grid(g.frame_number+1, g.pending),
                                              remove_once=declined, scan_final=lambda g: self.fail("scan"))
                self.assertEqual(result.status, expected)
                self.assertEqual(result.returned, ())

    def test_distinguish_observed_store_from_planned_witness(self):
        before = OneStackObservation(SCOPE, 100, (WHEAT,), row())
        after = OneStackObservation(SCOPE, 200, (Stack(WHEAT.seed, 6),), row(Stack(WHEAT.seed, 4)))
        self.assertEqual(receipt_from_readback(before, after, WHEAT, amount=4).target_slot, 1)
        self.assertIsNone(receipt_from_readback(before, after, WHEAT, amount=4, expected_slot=2))
        self.assertIsNone(receipt_from_readback(before, after, WHEAT, amount=3))
