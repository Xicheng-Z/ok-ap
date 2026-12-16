from dataclasses import replace
from types import SimpleNamespace
import unittest

import numpy as np

from src.tasks.farm import seed_coverage as stock
from src.tasks.farm.seed_coverage_terminal_tail import prove_terminal_tail
from src.tasks.farm.warehouse_card import WarehouseCard
from src.tasks.farm.warehouse_gate import HINT_TEXT
from src.tasks.farm.warehouse_page_reader import WarehouseCard as ReaderCard
from src.tasks.farm.warehouse_page_reader import WarehousePageReader


def sample(start, stop, *, first=False, terminal=False):
    cards = tuple(stock.Card(i, "wheat", 3, 10) for i in range(start, stop + 1))
    return stock.Page("test-role", "test-hut", first, terminal, cards, True, forward_verified=not first and not terminal)


class TerminalTailTest(unittest.TestCase):
    def setUp(self):
        self.pages = (
            sample(1, 8, first=True),
            sample(5, 12),
            sample(6, 12),
            sample(8, 12),
            sample(8, 12, terminal=True),
        )
        self.ticket = object()
        self.scope = SimpleNamespace(hut="test-hut", binding=object())

    def proof(self, pages=None, *, last_kind="terminal", stale=False):
        pages = self.pages if pages is None else pages
        kinds = ("first", "forward", "forward", "forward", last_kind)
        return prove_terminal_tail(tuple(
            (kind, SimpleNamespace(page=page, captured_at=(i - 1 if stale and i == 4 else i),
                                   scope=self.scope, ticket=self.ticket))
            for i, (kind, page) in enumerate(zip(kinds, pages, strict=True))
        ))

    def test_only_independent_terminal_witness_certifies_narrowing(self):
        for proof in (self.proof(), self.proof(stale=True), self.proof(last_kind="forward")):
            with self.subTest(verified=proof is not None):
                pages = (*self.pages[:3], self.pages[-1])
                if proof is None:
                    with self.assertRaises(stock.IncompleteBackpack):
                        stock.inspect_coverage(pages, terminal_suffix=True, terminal_tail=proof)
                else:
                    report = stock.inspect_coverage(pages, terminal_suffix=True, terminal_tail=proof)
                    self.assertEqual(report.positions, tuple(range(1, 13)))
                    self.assertEqual(len(report.verified_cards), 12)

    def test_a_dropped_middle_ordinal_never_hides_read_conflict(self):
        disputed = replace(self.pages[2], cards=(replace(self.pages[2].cards[0], quantity=11), *self.pages[2].cards[1:]))
        raws = (*self.pages[:2], disputed, *self.pages[3:])
        proof = self.proof(raws)
        self.assertIsNotNone(proof)
        with self.assertRaises(stock.IncompleteBackpack):
            stock.inspect_coverage((*raws[:3], raws[-1]), terminal_suffix=True, terminal_tail=proof)

    def test_wider_page_during_narrowing_never_becomes_endpoint(self):
        self.assertIsNone(self.proof((*self.pages[:3], sample(8, 13), sample(8, 13, terminal=True))))


class PageReaderTest(unittest.TestCase):
    def setUp(self):
        self.frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        self.frame.setflags(write=False)
        self.reader = object.__new__(WarehousePageReader)
        self.reader._last_frame = None
        self.reader._confirm_role = lambda frame: frame is self.frame

    def test_known_marker_consumes_the_exact_immutable_frame(self):
        calls = []
        title = "种子仓库"

        def read(*roi, frame):
            calls.append(frame)
            return [SimpleNamespace(name=title if len(calls) == 1 else HINT_TEXT)]

        self.reader._ocr = read
        self.assertTrue(self.reader.is_warehouse(self.frame))
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(item is self.frame for item in calls))
        self.assertFalse(self.reader.is_warehouse(self.frame.copy()))

    def test_blank_or_mutable_does_not_create_stock(self):
        self.assertIs(ReaderCard, WarehouseCard)
        self.assertEqual(self.reader.decode_confirmed(self.frame), ())
        self.assertEqual(self.reader.decode_confirmed(self.frame.copy()), ())
        self.assertEqual(self.reader.decode_confirmed(self.frame[:, :800]), ())
