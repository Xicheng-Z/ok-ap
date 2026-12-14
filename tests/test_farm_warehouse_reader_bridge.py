import unittest
from dataclasses import replace

from src.tasks.farm.category_plan import CategoryPreset
from src.tasks.farm.seed_coverage import IncompleteBackpack
from src.tasks.farm.warehouse_scan.reader_bridge import PageRead, Row
from src.tasks.farm.warehouse_scan.scanner_preview import collect_preview
from src.tasks.farm.warehouse_scan.seed_swipe_scan import Observation
from src.tasks.farm.warehouse_scan.window_preview import LocalWindowPreview, WindowScope


class Bridge(unittest.TestCase):
    def setUp(self):
        self.now = 100.0
        self.scope = WindowScope(object(), "warehouse")
        self.session = object()
        self.lab = LocalWindowPreview(lambda: self.scope, lambda: self.now)
        self.want = CategoryPreset("sample", ("玉米类",), (("玉米类", 100),))
        left = (Row(355, "corn", 3, 65), Row(512, "corn", 3, 35))
        right = (Row(355, "corn", 3, 35), Row(512, "cotton", 0, 20))
        self.pages = [
            PageRead(self.scope, self.session, 101, left),
            PageRead(self.scope, self.session, 104, right),
            PageRead(self.scope, self.session, 107, right),
        ]

    def execute(self, mode=None):
        pages = self.pages
        steps = [
            Observation("returned", None, pages[0].cards(), pages[0].cards(), "start", 101),
            Observation("verified", -157, pages[0].cards(), pages[1].cards(), None, 104),
            Observation("returned", None, pages[1].cards(), pages[2].cards(), "end", 107),
        ]
        if mode == "no_end":
            steps = steps[:1]
        it = iter(steps)

        def attempt(*args):
            s = next(it)
            assert s.after_captured_at is not None
            self.now = s.after_captured_at
            return s

        def read(event, ticket):
            p = pages[["first", "forward", "terminal"].index(event.kind)]
            if mode == "timestamp":
                p = replace(p, native_stamp=103)
            if mode == "other_scan":
                p = replace(p, session=object())
            if mode == "different_x":
                p = replace(p, rows=(replace(p.rows[0], x=p.rows[0].x + 1), *p.rows[1:]))
            return p.bind(event, session=self.session, bridge_ticket=ticket)

        return collect_preview(self.lab, attempt, read, clock=lambda: self.now, budget=len(steps))

    def test_same_seed_tier_distinct_stacks_and_overlap(self):
        self.assertEqual(self.execute().confirmed_slots, 3)
        plan = self.lab.preview(self.want)
        self.assertEqual([(row.position, row.primary) for row in plan.source_cards if row.primary], [(1, 65), (2, 35)])

    def closed(self, mode=None):
        with self.assertRaises(IncompleteBackpack):
            self.execute(mode)
        with self.assertRaisesRegex(IncompleteBackpack, "没有完成"):
            self.lab.preview(self.want)

    def test_invalid_fragment_or_session_is_not_published(self):
        for mode in ("no_end", "timestamp", "other_scan", "different_x"):
            self.closed(mode)

    def test_unreadable_stays_unknown_never_zero(self):
        p = self.pages[0]
        self.pages[0] = replace(p, rows=(replace(p.rows[0], quantity=None), *p.rows[1:]))
        self.closed()

    def test_same_slot_changed_quantity_refused(self):
        p = self.pages[0]
        self.pages[0] = replace(p, rows=(p.rows[0], replace(p.rows[1], quantity=34)))
        self.closed()

    def test_unmapped_official_type_never_guesses_a_broad_family(self):
        p = self.pages[0]
        self.pages[0] = replace(p, rows=(replace(p.rows[0], icon="unmapped-fixture"), *p.rows[1:]))
        self.assertEqual(self.pages[0].cards()[0].key, "?")
        self.closed()

    def test_missing_star_does_not_create_tier_zero(self):
        p = self.pages[1]
        self.assertEqual(p.key(replace(p.rows[1], tier=None)), "?")
        self.assertEqual(p.key(p.rows[1]), "cloud_cotton:0")

    def test_duplicate_or_revived_slot_and_zero_rejected(self):
        p = self.pages[0]
        for rows in ((p.rows[0], p.rows[0]), tuple(reversed(p.rows)), (replace(p.rows[0], quantity=0),)):
            with self.assertRaises(IncompleteBackpack):
                replace(p, rows=rows)


if __name__ == "__main__":
    unittest.main()
