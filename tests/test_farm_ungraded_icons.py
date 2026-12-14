"""Synthetic warehouse crops derived only from the upstream shop icons."""

from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock

import numpy as np

from src.tasks.farm.warehouse_art import corroborate, warehouse_box
from src.tasks.farm.warehouse_reader import WarehouseReader


class UngradedIcons(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reader = WarehouseReader(Path(__file__).resolve().parents[1] / "assets/templates", None, None)

    def test_only_flax_and_cotton_recover_without_visible_stars(self):
        center = 512
        x = round(center / 0.75)
        frame = np.zeros((1080, 1920, 3), np.uint8)
        left, top, right, bottom = warehouse_box(frame, x + 2, 1407 - 64, x + 73, 1407 - 13)
        for icon, templates in self.reader._templates.items():
            sample = templates[2][9:-9, 9:-9]
            h, w = sample.shape[:2]
            y = (top + bottom - h) // 2
            for dx in (-3, 3):
                with self.subTest(icon=icon, dx=dx):
                    frame.fill(0)
                    start = (left + right - w) // 2 + dx
                    frame[y : y + h, start : start + w] = sample
                    expected = (icon, 0) if icon in ("flax", "cotton") else (None, None)
                    self.assertEqual(self.reader._identity(frame, center), expected)

    def test_missing_or_conflicting_evidence_is_not_tier_zero(self):
        frame = np.zeros((1080, 1920, 3), np.uint8)
        rejected = Mock(side_effect=AssertionError)
        self.assertEqual(corroborate(frame, 512, None, None, None, rejected), (None, None))
        frame[950:960] = 255
        for best, other in ((0.849, 0.4), (0.99, 0.78), (0.9, 0.9)):
            scores = Mock(return_value=[(best, "flax"), (other, "wheat")])
            self.assertEqual(corroborate(frame, 512, None, None, None, scores), (None, None))
            scores.assert_called_once()
        scores = Mock(return_value=[(0.9, "flax"), (0.4, "wheat")])
        self.assertEqual(corroborate(frame, 512, None, "cotton", None, scores), ("cotton", None))
        self.assertEqual(corroborate(frame, 512, 2, "corn", None, rejected), ("corn", 2))
