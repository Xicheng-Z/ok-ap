import unittest
from dataclasses import replace

from src.tasks.farm.seed_presets import Seed, Stack
from src.tasks.farm.warehouse_store_readback import OneStackObservation, receipt_from_readback


class ReconcileMultiple(unittest.TestCase):
    def setUp(self):
        self.corn = Stack(Seed("corn", 3), 200)
        self.wheat = Stack(Seed("wheat", 2), 50)
        self.credit = Stack(self.corn.seed, 100)
        self.baseline = OneStackObservation((4, 5), 1, (self.corn, self.wheat), (None,) * 12)
        self.first = replace(
            self.baseline, frame_number=3, stock=(self.wheat, self.credit), pending=(None, self.credit) + (None,) * 10
        )
        self.second = replace(
            self.first, frame_number=5, stock=(self.credit,), pending=(self.wheat, self.credit) + (None,) * 10
        )

    def test_receipts_log_observed_order_and_actual_amount(self):
        a = receipt_from_readback(self.baseline, self.first, self.corn, amount=100)
        b = receipt_from_readback(self.first, self.second, self.wheat, amount=50)
        self.assertEqual((a.target_slot, a.item, a.frame_number), (2, self.credit, 3))
        self.assertEqual((b.target_slot, b.item, b.frame_number), (1, self.wheat, 5))
        self.assertIsNone(receipt_from_readback(self.baseline, self.first, self.corn, amount=100, expected_slot=1))

    def test_never_make_receipt_from_ambiguous_or_unrelated_change(self):
        for bad in (
            replace(self.first, scope=(4, 6)),
            replace(self.first, frame_number=1),
            replace(self.first, stock=(self.wheat, self.corn)),
            replace(self.first, pending=(self.wheat, self.credit) + (None,) * 10),
            replace(self.first, pending=(None,) * 12),
        ):
            self.assertIsNone(receipt_from_readback(self.baseline, bad, self.corn, amount=100))

    def test_verified_prefix_survives_uncertain_next_step(self):
        verified = [receipt_from_readback(self.baseline, self.first, self.corn, amount=100)]
        incomplete = replace(self.second, pending=self.first.pending)
        self.assertIsNone(receipt_from_readback(self.first, incomplete, self.wheat, amount=50))
        self.assertEqual(verified[0].target_slot, 2)
        self.assertEqual(len(verified), 1)
