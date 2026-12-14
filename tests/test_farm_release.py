"""Public preset-tab acceptance using generated warehouse frames and no game input."""

from time import perf_counter
from types import SimpleNamespace as NS
from unittest import TestSuite
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from src.tasks.farm.category_plan import QUANTITY_LABELS
from src.tasks.farm.seed_categories import DEFAULT_PRIORITY, OFFICIAL_TO_PLANNER
from src.tasks.farm.seed_presets import Seed, Stack
from src.tasks.farm.warehouse_native_apply import NativeSession
from src.tasks.farm.warehouse_reader import WarehouseCard
from src.tasks.farm.warehouse_scan.seed_swipe_scan import Observation
from tests import test_farm_preset_tab as ui


class FarmReleaseReplay(ui.PresetControls):
    centers = (332, 488, 645, 801, 958, 1114)
    icons = (
        "pie",
        "tomato",
        "pepper",
        "wheat",
        "potato",
        "corn",
        "melon",
        "carrot",
        "pumpkin",
        "cabbage",
        "flax",
        "cotton",
    )
    shop_names = (
        "派派种子",
        "红茄种子",
        "狼椒种子",
        "金麦种子",
        "新月薯种子",
        "丰盈玉米种子",
        "水灵瓜种子",
        "脆心红萝种子",
        "金沙南瓜种子",
        "糖心包菜种子",
        "月麻种子",
        "云棉种子",
    )

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["test", "-platform", "offscreen"])

    def setUp(self):
        self.offset = 0
        self.now = self.final_dispatch = None
        self.late_debit = False
        self.after_frames, self.after_pending, self.after_strips = [], [], []
        super().setUp()
        self.initials = (1,) * len(self.centers)
        self.stock = [150 + i for i in range(len(self.icons))]
        self.seeds = tuple(
            Seed(QUANTITY_LABELS[OFFICIAL_TO_PLANNER[key]], 0 if key in ("flax", "cotton") else 1) for key in self.icons
        )

    def clock(self):
        return self.now if self.now is not None else perf_counter()

    def capture(self, device):
        image, stamp = super().capture(device)
        image[-1, -2, 0] = self.offset
        if self.final_dispatch is not None:
            i = len(self.after_frames)
            self.assertLess(i, 4, "No third post-Store pair")
            self.now = max(self.clock() + 0.01, self.final_dispatch + (0.30, 2.00, 7.00, 8.70)[i])
            stamp = self.now
            self.method.frame_timestamp = stamp
            self.after_frames.append(stamp)
            image[-1, -1, 0] = i + 1
            image[509:512, 566:571] = (i + 1) * 24
        return image, stamp

    def reader(self, *args, confirm_role=None, **kwargs):
        def row(frame, i):
            idx = int(frame[-1, -2, 0]) + i
            return WarehouseCard(self.centers[i], self.icons[idx], self.seeds[idx].stars, self.stock[idx])

        def decode(frame, **options):
            code = int(frame[-1, -1, 0])
            if code:
                self.after_strips.append(code)
                timing = (4.90, 4.87) if self.late_debit else (1.60, 1.52)
                self.now = self.clock() + timing[(code - 1) % 2]
            return tuple(row(frame, i) for i in range(len(self.centers)))

        def popup(frame, panel):
            assert self.modal is not None
            return (row(frame, self.modal),)

        return NS(
            confirmed_x=None,
            is_warehouse=lambda frame: self.modal is None and (confirm_role is None or confirm_role(frame)),
            decode_confirmed=decode,
            popup_cards=popup,
        )

    def boxes(self, img, **kw):
        if not kw["det"] or self.modal is None:
            return super().boxes(img, **kw)
        index = self.offset + self.modal
        prefix = "普通" if self.seeds[index].stars else ""
        self.labels = iter((prefix + self.shop_names[index], "MIN", "MAX", str(self.amount)))
        return [[(((275, 445), (295, 445), (295, 455), (275, 455)), ("存入", 0.99))]]

    def replay(self, *, wrong_credit=False, late_debit=False):
        self.late_debit = late_debit
        panel = self.panel
        self.assertEqual(
            [b.text() for b in (panel.start_button, panel.scan_button, panel.clear_button)],
            ["按预设开始", "扫描库存", "撤回全部待播"],
        )
        self.verified_method()
        self.occupy()
        panel.slot.setCurrentIndex(1)
        for icon in self.icons:
            panel.amount_fields[OFFICIAL_TO_PLANNER[icon]].setValue(83 if icon == "pie" else 100)
        panel.save_button.click()
        order = {kind: i for i, kind in enumerate(DEFAULT_PRIORITY)}
        icons = sorted(self.icons, key=lambda icon: order[OFFICIAL_TO_PLANNER[icon]])
        wanted = tuple(Stack(self.seeds[self.icons.index(icon)], 83 if icon == "pie" else 100) for icon in icons)
        debits = []
        expected_stock = self.stock.copy()
        for item in self.pending:
            if item:
                expected_stock[self.seeds.index(item.seed)] += item.count
        for item in wanted:
            expected_stock[self.seeds.index(item.seed)] -= item.count

        def page(scroll, i, direction, take):
            if not scroll.guided and i == 1:
                self.scans += 1
                self.events.append("scan")
                self.assertFalse(any(self.pending))
            old = self.offset
            self.offset = max(0, min(6, old + (2 if direction == "left" else -2)))
            if self.offset == old:
                return Observation("returned", None, (), (), "start" if direction == "right" else "end"), take()
            return Observation("verified", round((old - self.offset) * 156.6), (), ()), take()

        def send(x, y, *, name, **kwargs):
            if name == "seed_batch_unload_once":
                item = self.pending[x - 1]
                assert item is not None
                self.stock[self.seeds.index(item.seed)] += item.count
            if name != "seed_store":
                return self.click(x, y, name=name, **kwargs)
            self.assertIsNone(self.final_dispatch, "A dispatched Store cannot be resent")
            assert self.modal is not None
            self.assertEqual((x, y), (self.centers[self.modal], 810))
            index = self.offset + self.modal
            item = Stack(self.seeds[index], self.amount)
            self.assertEqual(item, wanted[len(debits)])
            debits.append(item)
            self.events.append(name)
            self.stock[index] -= self.amount
            if len(debits) == 12:
                self.final_dispatch = self.now = self.clock()
                if wrong_credit:
                    item = Stack(Seed(item.seed.name, item.seed.stars + 1), item.count)
            self.pending[self.pending.index(None)] = item
            self.modal = None
            return True

        init = NativeSession.__init__

        def init_timed(session, *args, **kwargs):
            return init(session, *args, **{**kwargs, "clock": self.clock})

        def pending(frame, reader, recognize, *, modal_boxes, only_slot=None, issues=None):
            code = int(frame[-1, -1, 0])
            if code and not modal_boxes and only_slot is None:
                self.after_pending.append(code)
                self.now = self.clock() + (1.60, 1.65, 1.60, 1.60)[code - 1]
            return self.cells(frame, reader, recognize, modal_boxes=modal_boxes, only_slot=only_slot, issues=issues)

        self.enterContext(patch("src.tasks.farm.warehouse_scan.horizontal_scroll.HorizontalScroll.__call__", page))
        self.enterContext(patch.object(NativeSession, "__init__", init_timed))
        self.enterContext(patch("src.tasks.farm.warehouse_pending.read_visible_pending", side_effect=pending))
        self.enterContext(patch.object(self.task, "click", new=send))
        from src.tasks.farm.hut_navigation import Observation as NavPage
        from src.tasks.farm.hut_navigation import confirm_once

        walked = []
        current = 0
        now = 1.0

        def next_state(state):
            nonlocal current
            self.assertEqual(self.events, [], "No stock operation can run while navigating")
            self.assertEqual(state.page, current)
            current += 1
            walked.append(state.page)
            return True

        def wait_nav(delay):
            nonlocal now
            now += delay

        self.navigate.side_effect = lambda *_: confirm_once(
            lambda frame: NavPage(frame, {2: (1285, 964), 3: (1582, 962)}.get(frame)),
            lambda: (current, now),
            lambda: True,
            wait_nav,
            next_state,
            clock=lambda: now,
            timeout=2,
        )
        with patch.object(panel, "show_outcome", wraps=panel.show_outcome) as render:
            panel.start_button.click()
            QApplication.processEvents()
            message = panel.result.toPlainText()
            render.assert_called_once()
            result = render.call_args.args[0]
        self.assertEqual(walked, [0, 1, 2, 3], message)
        self.assertEqual(self.events[:3], ["seed_batch_unload_once", "seed_batch_unload_once", "scan"], message)
        self.assertEqual(self.events.count("seed_batch_unload_once"), 2, message)
        self.assertEqual(self.events.count("scan"), 1, message)
        self.assertEqual(self.events.count("seed_open"), 12, message)
        self.assertEqual(self.events.count("seed_store"), 12, message)
        self.assertEqual(tuple(debits), wanted, message)
        self.assertEqual(self.stock, expected_stock, message)
        self.assertEqual(self.pending[:11], list(wanted[:11]), message)
        self.assertFalse(result.skipped, message)
        return result, wanted, message

    def test_main_toolbar_fills_twelve_and_certifies_last_store_without_reread(self):
        result, wanted, message = self.replay()
        assert self.final_dispatch is not None
        self.assertAlmostEqual(self.clock() - self.final_dispatch, 6.77, places=2, msg=message)
        self.assertAlmostEqual(self.clock() - self.after_frames[-1], 4.77, places=2, msg=message)
        self.assertEqual(self.after_pending, [1, 2], message)
        self.assertEqual(self.after_strips, [1, 2], message)
        self.assertEqual([(r.target_slot, r.item) for r in result.receipts], list(enumerate(wanted, 1)), message)
        self.assertEqual(result.occupied, 12, message)

    def test_perfect_but_over_deadline_keeps_eleven_receipts_and_never_resends(self):
        result, wanted, message = self.replay(late_debit=True)
        self.assertEqual(result.status, "store_outcome_unknown", message)
        self.assertEqual([(r.target_slot, r.item) for r in result.receipts], list(enumerate(wanted[:11], 1)), message)
        self.assertEqual(self.after_pending, [1, 2], message)
        self.assertEqual(self.after_strips, [1, 2], message)
        assert self.final_dispatch is not None
        self.assertAlmostEqual(self.clock() - self.final_dispatch, 13.42, places=2, msg=message)

    def test_wrong_last_credit_keeps_eleven_receipts_and_never_resends(self):
        result, wanted, message = self.replay(wrong_credit=True)
        self.assertEqual(result.status, "store_outcome_unknown", message)
        self.assertEqual([(r.target_slot, r.item) for r in result.receipts], list(enumerate(wanted[:11], 1)), message)
        self.assertEqual(self.after_pending, [1, 2], message)
        self.assertFalse(self.after_strips, message)


def load_tests(loader, tests, pattern):
    del loader, tests, pattern
    return TestSuite(
        FarmReleaseReplay(name)
        for name in (
            "test_main_toolbar_fills_twelve_and_certifies_last_store_without_reread",
            "test_wrong_last_credit_keeps_eleven_receipts_and_never_resends",
            "test_perfect_but_over_deadline_keeps_eleven_receipts_and_never_resends",
        )
    )
