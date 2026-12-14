"""Use the real presets tab, with synthetic warehouse frames and no Windows input."""

from concurrent.futures import Future
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

import cv2
import numpy as np
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox

from src.tasks.farm.category_plan import CategoryPreset
from src.tasks.farm.hut_navigation import NavigationError, Result
from src.tasks.farm.local_seed_presets import LOCAL_SCOPE, local_category_store
from src.tasks.farm.seed_coverage import IncompleteBackpack
from src.tasks.farm.seed_presets import Seed, Stack
from src.tasks.farm.warehouse_pending import PendingCell
from src.tasks.farm.warehouse_reader import WarehouseCard
from src.tasks.farm.warehouse_scan.seed_swipe_scan import Observation


class PresetControls(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from typing import cast

        from ok import TaskExecutor

        from src.gui.farm_seed_tab import FarmSeedTab
        from src.tasks.onetime.farm_warehouse_preview_task import FarmWarehousePreviewTask

        self.find_window = self.enterContext(patch("src.core.game_window.find_game_hwnd", return_value=1))
        self.dir = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch("src.core.user_data.USER_DATA", self.dir))
        self.store = local_category_store(self.dir / "local.json")
        self.preset = CategoryPreset("两种", ("玉米类", "小麦类"), (("玉米类", 100), ("小麦类", 100)))
        self.store.save_slot(LOCAL_SCOPE, 1, self.preset, expected=None)
        self.enterContext(patch("src.gui.farm_seed_tab.CategoryStore", return_value=self.store))
        self.focus = self.enterContext(patch("src.gui.farm_result_focus.return_to_farm_results"))
        self.navigate = self.enterContext(patch("src.gui.farm_seed_tab.navigate_to_warehouse", return_value=Result(0)))
        self.ask = self.enterContext(patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes))
        self.scans, self.events, self.typed = 0, [], []
        self.modal: int | None = None
        self.amount, self.bad_credit = 1, False
        self.stock = [150, 160]
        self.tier, self.single = 3, False
        self.buttons, self.capacity, self.step = False, 100, 1
        self.initials, self.prefix = (1, 1), "卓越"
        self.popup_shift = 0
        self.pending = [None] * 12
        self.uid = "10000000"
        self.window = NS(hwnd=1, top_hwnd=1, pos_valid=True)
        from ok.device.capture_methods.windows_graphics import WindowsGraphicsCaptureMethod

        self.method = Mock(spec=WindowsGraphicsCaptureMethod)
        self.method.hwnd_window = self.window
        self.method.get_abs_cords = lambda *pt: pt
        self.method.connected.return_value = True
        self.enterContext(patch("win32gui.IsIconic", return_value=False))
        self.enterContext(patch("src.interaction.child_session.is_child_session_window", return_value=False))
        self.device = NS(hwnd_window=self.window, capture_method=self.method)
        self.client = NS(
            is_window=lambda _: True,
            is_minimized=lambda _: False,
            client_size=lambda _: (1920, 1080),
            foreground_handle=lambda: 1,
        )
        self.port = NS(
            current=lambda: True,
            presentation_current=lambda: True,
            manual=False,
            capture=self.capture,
            binding=(1, id(self.method)),
            client=self.client,
            front=1,
            mouse=Mock(),
            recognize=lambda _: [("UID:" + self.uid, 0.99)],
            engine=NS(ocr=self.boxes),
            wait=lambda _: None,
        )
        self.port.mouse.click_down.side_effect = self.press
        self.port.mouse.run_at_window_pos.side_effect = lambda hwnd, fn, x, y, sleep_time: fn()
        self.executor = NS(
            current_job=None,
            current_task=None,
            exclusive_owner=None,
            method=self.method,
            interaction=NS(hwnd_window=self.window),
            device_manager=self.device,
            is_executor_thread=lambda: True,
            exit_event=NS(is_set=lambda: False),
            blocked_by_pause=lambda: False,
            submit=Mock(side_effect=self.submit),
        )
        self.bind = Mock(return_value=self.port)
        self.task = cast(
            FarmWarehousePreviewTask,
            NS(
                executor=self.executor,
                enabled=False,
                running=False,
                exit_after_task=False,
                config={},
                sleep=lambda _: None,
                ocr=Mock(),
                first_run_alert=False,
                find_feature=Mock(),
                click=self.click,
                input_text=self.write,
                move=Mock(side_effect=AssertionError),
                info_set=Mock(),
                _bind=self.bind,
            ),
        )
        # Only replace the device boundary. Use the real run/approval path.
        self.task.run = lambda: FarmWarehousePreviewTask.run(self.task)
        self.task._scan = lambda: FarmWarehousePreviewTask._scan(self.task)
        self.task._run_preview = lambda: FarmWarehousePreviewTask._run_preview(self.task)
        self.enterContext(patch.object(FarmWarehousePreviewTask, "_bind", return_value=self.port))
        self.enterContext(patch.object(FarmSeedTab, "_new_task", return_value=self.task))
        self.enterContext(patch("win32gui.WindowFromPoint", return_value=1))
        self.enterContext(patch("win32api.GetAsyncKeyState", return_value=0))
        self.enterContext(patch("win32gui.ClientToScreen", side_effect=lambda hwnd, point: point))
        self.get_pid = self.enterContext(patch("win32process.GetWindowThreadProcessId", return_value=(11, 12)))
        self.enterContext(patch("src.tasks.farm.pending_batch_native.same_integrity", return_value=True))
        self.caret = self.enterContext(
            patch("src.tasks.farm.warehouse_native_apply.quantity_has_focus", return_value=True)
        )
        for mod in ("pending_minus_readonly", "pending_batch_native"):
            self.enterContext(patch(f"src.tasks.farm.{mod}.minus_point", side_effect=lambda _, f, slot: (slot, 1)))
        for mod in ("warehouse_store_controls", "warehouse_pending"):
            self.enterContext(patch(f"src.tasks.farm.{mod}.read_visible_pending", side_effect=self.cells))
        for mod in ("preset_operation", "warehouse_native_apply", "warehouse_scan.native_collect"):
            self.enterContext(patch(f"src.tasks.farm.{mod}.WarehouseReader", side_effect=self.reader))
        self.enterContext(
            patch(
                "src.tasks.farm.warehouse_scan.horizontal_scroll.HorizontalScroll.__call__",
                lambda scroll, i, d, take: self.scroll(i, take),
            )
        )
        self.tab = FarmSeedTab()
        self.tab.executor = cast(TaskExecutor, self.executor)
        self.panel = self.tab.panel
        self.addCleanup(self.tab.close)
        self.assertFalse(self.events)
        self.executor.submit.assert_not_called()

    def capture(self, device):
        image = np.zeros((1080, 1920, 3), np.uint8)
        if self.modal is not None:
            x = self.centers[self.modal]
            image[416:851, x - 190 : x + 190] = 255
            if self.buttons:
                for dx, active in ((-105, self.amount > 1), (111, self.amount < self.capacity)):
                    u = x + dx
                    cv2.circle(image, (u, 750), 18, (100, 100, 100), -1)
                    color = 255 if active else 189
                    image[749:752, u - 7 : u + 8] = color
                    if dx > 0:
                        image[743:758, u - 1 : u + 2] = color
        self.method.frame_timestamp = perf_counter()
        return image, self.method.frame_timestamp

    centers = (734, 890)
    kinds = ("corn", "wheat")
    titles = ("丰盈玉米种子", "金麦种子")

    def reader(self, *_, confirm_role=None):
        def rows(f, **kwargs):
            self.assertIsNone(self.modal, "Popup frames must not reread unrelated stock badges")
            return tuple(
                WarehouseCard(self.centers[i], kind, self.tier, self.stock[i]) for i, kind in enumerate(self.kinds)
            )

        def popup(f, panel):
            i = self.modal
            if i is None:
                self.fail("missing quantity dialog")
            return (WarehouseCard(self.centers[i] + self.popup_shift, self.kinds[i], self.tier, self.stock[i]),)

        return NS(
            is_warehouse=lambda f: self.modal is None and (confirm_role is None or confirm_role(f)),
            decode_confirmed=rows,
            popup_cards=popup,
        )

    def scroll(self, i, take):
        if i == 1:
            if not self.single:
                self.assertFalse(any(self.pending))
            self.scans += 1
            self.events.append("scan")
        return Observation("returned", None, (), (), "start" if i == 1 else "end"), take()

    def cells(self, frame, reader, recognize, *, modal_boxes, only_slot=None, issues=None):
        pending = self.pending
        return tuple(PendingCell(i, s) for i, s in enumerate(pending, 1) if only_slot in (None, i))

    def boxes(self, img, **kw):
        def row(label, x, y):
            return ((x - 10, y - 5), (x + 10, y - 5), (x + 10, y + 5), (x - 10, y + 5)), (label, 0.99)

        if kw["det"]:
            if self.modal is None:
                return [[]]
            title = self.prefix + self.titles[self.modal]
            obscure = getattr(self, "obscure_used_max", False) and self.events[-1:] == ["MAX"]
            self.labels = iter((title, "MIN", "" if obscure else "MAX", str(self.amount)))
            return [[row("存入", 285, 450)]]
        if img.shape[:2] == (42, 96):
            return [[(str(self.amount), 0.99)]]
        return [[(next(self.labels), 0.99)]]

    def press(self, hwnd, x, y, **kwargs):
        self.assertEqual(hwnd, 1)
        if self.modal is None:
            self.fail("quantity input without a dialog")
        delta = x - self.centers[self.modal]
        name = {(150, 749): "MAX", (-148, 749): "MIN", (111, 750): "+", (-105, 750): "-"}[delta, y]
        self.events.append(name)
        self.amount = {"MAX": self.capacity, "MIN": 1, "+": self.amount + self.step, "-": self.amount - self.step}[name]

    def write(self, text):
        self.typed.append(text)
        self.amount = int(text)

    def click(self, x, y, *, name, **kw):
        self.events.append(name)
        if name == "seed_batch_unload_once":
            self.assertIsNotNone(self.pending[x - 1])
            self.pending[x - 1] = None
        elif name == "seed_open":
            self.modal = self.centers.index(x)
            self.amount = self.initials[self.modal]
        elif self.modal is None:
            self.fail("unexpected input without source dialog")
        elif name == "seed_quantity":
            self.assertEqual((x, y), (self.centers[self.modal], 750))
        elif name == "seed_store":
            self.assertEqual((x, y), (self.centers[self.modal], 810))
            i = self.modal
            self.stock[i] -= self.amount
            from src.tasks.farm.category_plan import QUANTITY_LABELS

            self.pending[len(self.kinds) - i] = Stack(
                Seed(QUANTITY_LABELS[self.kinds[i]], self.tier), self.amount + int(self.bad_credit)
            )
            self.modal = None
        else:
            self.fail("unexpected action")
        return True

    def submit(self, fn, *, owner, name, **kwargs):
        self.executor.current_job = job = NS(owner=owner, cancel_requested=False, future=Future())
        try:
            job.future.set_result(fn())
        except Exception as exc:
            job.future.set_exception(exc)
        finally:
            self.executor.current_job = None
        return job

    def occupy(self):
        self.pending[0] = Stack(Seed("月麻", 0), 8)
        self.pending[3] = Stack(Seed("云棉", 0), 5)

    def verified_method(self):
        self.caret.return_value = False
        self.enterContext(patch("src.tasks.farm.warehouse_native_apply.same_integrity", return_value=True))
        interaction = self.executor.interaction
        interaction.hwnd = 1

        def input_text(digits, *, activate):
            self.assertFalse(activate)
            self.write(digits)

        interaction.input_text = Mock(side_effect=input_text)

        def replace_numeric(digits):
            interaction.input_text(digits, activate=False)
            return True

        interaction.replace_numeric_field_text = Mock(side_effect=replace_numeric)

    def _menu(self):
        menu = self.panel.advanced.menu()
        menu.aboutToShow.emit()
        return {a.text(): a for a in menu.actions() if not a.isSeparator()}

    def test_product_menu_readonly_mode_and_no_hidden_actions(self):
        p = self.panel
        actions = self._menu()
        self.assertEqual(
            list(actions),
            ["预览方案…", "补位顺序…", "手动翻仓（只读）", "翻仓说明…", "按默认方案填充…", "删除当前预设…"],
        )
        self.assertEqual(len([a for a in p.advanced.menu().actions() if not a.isSeparator()]), 6)

        from PySide6.QtWidgets import QPushButton

        self.assertFalse(
            any("验收" in b.text() or "模拟" in b.text() or "验证存入" in b.text() for b in p.findChildren(QPushButton))
        )
        self.assertEqual(
            [p.start_button.text(), p.scan_button.text(), p.clear_button.text()],
            ["按预设开始", "扫描库存", "撤回全部待播"],
        )
        self.assertTrue(actions["预览方案…"].isEnabled())
        with patch.object(QMessageBox, "information") as info:
            actions["翻仓说明…"].trigger()
            info.assert_called_once()
        actions["手动翻仓（只读）"].trigger()
        self.assertFalse(self._menu()["按默认方案填充…"].isEnabled())
        self.assertFalse(p.start_button.isEnabled() or p.clear_button.isEnabled())
        self.assertEqual(p.scan_button.text(), "手动扫描")
        actions["手动翻仓（只读）"].trigger()
        self.assertTrue(self._menu()["按默认方案填充…"].isEnabled())
        self.assertTrue(p.start_button.isEnabled() and p.clear_button.isEnabled())
        self.ask.return_value = QMessageBox.StandardButton.No
        actions["删除当前预设…"].trigger()
        self.ask.assert_called_once()
        self.assertEqual(self.store.load(LOCAL_SCOPE).presets[0], self.preset)
        p.slot.setCurrentIndex(1)
        self._menu()
        self.assertFalse(actions["预览方案…"].isEnabled() or actions["删除当前预设…"].isEnabled())
        self.assertTrue(actions["按默认方案填充…"].isEnabled())
        self.executor.submit.assert_not_called()
        self.bind.assert_not_called()
        self.assertFalse(self.events)

    def test_single_readonly_preview_combines_order_and_replacement(self):
        p = self.panel
        stack = Stack(Seed("玉米类", 3), 12)
        plan = NS(
            selected=(stack,), shortages=(), fallback=(), minimum_target_slots=1, remaining_deficit=0, source_cards=()
        )
        draft = NS(return_to_stock=((2, stack),), install=(stack,), omitted=(), deficit=0)
        p.local_preview = Mock()
        p.local_preview.preview.return_value = plan
        p.local_preview.replacement.return_value = draft
        with patch.object(p, "_show_details") as show:
            self._menu()["预览方案…"].trigger()
            show.assert_called_once()
            text = p.result.toPlainText()
            for label in ("数量预览", "清空待播后的估算", "预计撤回 2", "预计放入"):
                self.assertIn(label, text)
            p.local_preview.replacement.side_effect = IncompleteBackpack("未确认")
            self._menu()["预览方案…"].trigger()
            self.assertIn("仅显示本次库存方案", p.result.toPlainText())
            self.assertNotIn("预计撤回", p.result.toPlainText())
        self.executor.submit.assert_not_called()
        self.bind.assert_not_called()
        self.assertFalse(self.events)

    def test_default_action_warns_and_cancel_does_not_write(self):
        self.verified_method()
        self.ask.return_value = QMessageBox.StandardButton.No
        self._menu()["按默认方案填充…"].trigger()
        QApplication.processEvents()
        self.ask.assert_called_once()
        text = self.ask.call_args.args[2]
        self.assertIn("12 类种子每类先取 100 颗", text)
        self.assertIn("忽略所选预设，包括设为 0 的品类", text)
        self.assertIn("派派 → 西红柿 → 狼椒 → 小麦", text)
        self.assertFalse(self.events)
        self.executor.submit.assert_called_once()
        self.assertEqual(self.executor.submit.call_args.kwargs["name"], "种子预设 · 只读核对")

    def test_actual_menu_and_primary_controls_layout(self):
        # Exercise the actual tab with an offscreen Qt platform, no game.
        if QApplication.platformName() != "offscreen":
            self.skipTest("layout probe requires the offline platform")
        from PySide6.QtCore import QPoint, QRect

        p = self.panel
        self.tab.show()
        for width, height in ((308, 385), (535, 430), (536, 430), (620, 510)):
            self.tab.resize(width + 24, height + 20)
            QApplication.processEvents()
            QApplication.processEvents()
            menu = p.advanced.menu()
            menu.popup(p.advanced.mapToGlobal(QPoint(0, 0)))
            QApplication.processEvents()
            items = [a for a in menu.actions() if not a.isSeparator()]
            self.assertTrue(menu.isVisible() and len(items) == 6)
            for action in items:
                area = menu.actionGeometry(action)
                self.assertTrue(
                    menu.rect().contains(area) and area.width() >= menu.fontMetrics().horizontalAdvance(action.text())
                )
            menu.hide()
            self.assertEqual(p._narrow, p.width() < 536)
            self.assertLessEqual(abs(width - p.width()), 3)
            boxes = []
            for widget in (
                p.advanced,
                p.rename,
                p.save_button,
                p.slot,
                p.account,
                p.start_button,
                p.scan_button,
                p.clear_button,
                p.details,
                p.open_button,
                p.rows,
            ):
                self.assertTrue(widget.isVisible())
                rect = QRect(widget.mapTo(p, QPoint(0, 0)), widget.size())
                self.assertTrue(p.rect().contains(rect), rect)
                self.assertFalse(any(rect.intersects(other) for other in boxes), rect)
                boxes.append(rect)
            for i in (0, 11):
                row = p.rows.item(i)
                p.rows.scrollToItem(row)
                QApplication.processEvents()
                self.assertTrue(
                    p.rows.viewport().rect().contains(p.rows.visualItemRect(row)), p.rows.visualItemRect(row)
                )
        self.executor.submit.assert_not_called()
        self.bind.assert_not_called()
        self.assertFalse(self.events)

    @patch("src.tasks.farm.seed_categories.DEFAULT_PRIORITY", ("wheat", "corn"))
    def test_default_replacement_clears_scans_once_and_fills_in_priority_order(self):
        self.occupy()
        self.verified_method()
        self._menu()["按默认方案填充…"].trigger()
        QApplication.processEvents()
        report = self.panel.result.toPlainText()
        self.assertIn("已确认撤回 2 格，已对账存入 2 格", report)
        self.assertLess(report.index("小麦类"), report.index("玉米类"))
        self.assertEqual(self.typed, ["100", "100"])
        self.assertEqual(
            self.events, ["seed_batch_unload_once"] * 2 + ["scan"] + ["seed_open", "seed_quantity", "seed_store"] * 2
        )

    def test_regular_registration(self):
        from ok import TaskDisabledException

        from src.config import config
        from src.tasks.onetime.farm_warehouse_preview_task import FarmWarehousePreviewTask

        entry = ["src.tasks.onetime.farm_warehouse_preview_task", "FarmWarehousePreviewTask"]
        self.assertNotIn(entry, config["onetime_tasks"])
        self.assertEqual(config["custom_tabs"].count(["src.gui.farm_seed_tab", "FarmSeedTab"]), 1)
        self.assertTrue(config["custom_tasks"])
        self.assertFalse(self.find_window.called)
        self.assertIn(["src.tasks.onetime.daily_task", "DailyTask"], config["onetime_tasks"])
        self.assertIn(["src.gui.farm_seed_tab", "FarmSeedTab"], config["custom_tabs"])
        self.assertTrue(config["trigger_tasks"])
        self.assertNotIn(entry, config["trigger_tasks"])
        self.task.requested_window = None
        with self.assertRaises(TaskDisabledException):
            FarmWarehousePreviewTask.run(self.task)
        self.bind.assert_not_called()
        self.executor.submit.assert_not_called()

    def test_start_on_missing_window_does_not_launch_or_write(self):
        self.find_window.return_value = 0
        self.panel.start_button.click()
        self.assertIn("种子仓库", self.panel.result.toPlainText())
        self.bind.assert_not_called()
        self.executor.submit.assert_not_called()
        self.ask.assert_not_called()

    def test_disconnected_and_busy_do_not_submit(self):
        with patch.object(self.method, "connected", return_value=False):
            self.panel.start_button.click()
            self.panel.scan_button.click()
        for attr in ("current_task", "current_job", "exclusive_owner"):
            with patch.object(self.executor, attr, object()):
                self.panel.start_button.click()
        self.executor.submit.assert_not_called()
        self.ask.assert_not_called()
        self.assertFalse(self.events)

    def test_target_replaced_while_waiting_stops_before_input(self):
        self.find_window.side_effect = (1, 2)
        self.panel.start_button.click()
        self.executor.submit.assert_called_once()
        self.assertFalse(self.events)
        self.ask.assert_not_called()
        self.assertTrue(self.panel.isEnabled())

    def test_pid_changes_after_read_and_before_write_stops_without_dispatch(self):
        self.occupy()
        self.verified_method()

        def submit(fn, *, owner, name, **kwargs):
            if "本次授权" in name:
                self.get_pid.return_value = (11, 99)
            return self.submit(fn, owner=owner, name=name, **kwargs)

        self.executor.submit.side_effect = submit
        self.panel.start_button.click()
        QApplication.processEvents()
        self.assertEqual(self.executor.submit.call_count, 2)
        self.assertFalse(self.events)
        self.assertIn("未执行", self.panel.result.toPlainText())

    def test_nonwarehouse_fails_before_input(self):
        self.task._scan = Mock(side_effect=IncompleteBackpack("当前不是种子仓库"))
        self.panel.start_button.click()
        self.executor.submit.assert_called_once()
        self.assertIn("不是种子仓库", self.panel.result.toPlainText())
        self.ask.assert_not_called()
        self.assertFalse(self.events)

    def test_saved_direct_click_submits_only_one_write_job(self):
        self.occupy()
        self.verified_method()
        self.ask.return_value = QMessageBox.StandardButton.No
        self.panel.start_button.click()
        QApplication.processEvents()
        self.ask.assert_not_called()
        self.assertEqual(
            [i.kwargs["name"] for i in self.executor.submit.call_args_list],
            ["种子预设 · 只读核对", "种子预设 · 本次授权"],
        )
        self.assertEqual(self.events.count("scan"), 1, self.panel.result.toPlainText())
        self.assertEqual(self.events.count("seed_store"), 2, self.panel.result.toPlainText())

    def test_navigation_button_stops_after_navigation_and_never_reads_or_grants_stock_write(self):
        self.navigate.return_value = Result(4)
        self.panel.open_button.click()
        QApplication.processEvents()
        self.navigate.assert_called_once()
        self.bind.assert_not_called()
        self.ask.assert_not_called()
        self.assertEqual([i.kwargs["name"] for i in self.executor.submit.call_args_list], ["种子预设 · 只导航"])
        self.assertIn("只导航", self.panel.result.toPlainText())
        self.assertEqual(self.events, [])

    def test_nav_error_never_reaches_grid_or_inventory(self):
        self.navigate.side_effect = NavigationError("未能确认种子仓库")
        self.panel.start_button.click()
        QApplication.processEvents()
        self.navigate.assert_called_once()
        self.bind.assert_not_called()
        self.ask.assert_not_called()
        self.executor.submit.assert_called_once()
        self.assertEqual(self.events, [])
        self.assertIn("未能确认种子仓库", self.panel.result.toPlainText())

    def test_finished_scan_displays_and_saves_after_job_released_without_write_baseline(self):
        from src.tasks.farm.seed_inventory_display import InventoryDisplay
        from src.tasks.farm.warehouse_scan.preview_runtime import preview_provider

        self.port.current = lambda: self.executor.current_job is not None
        self.focus.side_effect = lambda executor: self.assertIsNone(executor.current_job)
        self.panel.scan_button.click()
        QApplication.processEvents()
        self.assertIn("全仓库存", self.panel.result.toPlainText())
        self.assertEqual(self.panel.stock_labels["corn"].text(), "150 颗")
        saved = InventoryDisplay.load(self.store, LOCAL_SCOPE)
        assert saved is not None
        self.assertEqual(saved.counts["wheat"], {3: 160})
        self.assertEqual(self.executor.submit.call_count, 1)
        self.assertNotIn("seed_store", self.events)
        with self.assertRaisesRegex(IncompleteBackpack, "只读"):
            preview_provider.sealed_snapshot()
        self.assertEqual(preview_provider.display_rows(), (("corn", 3, 150), ("wheat", 3, 160)))

    def test_finished_scan_rejects_changed_capture_binding_before_display(self):
        from src.tasks.farm.seed_inventory_display import InventoryDisplay

        self.port.current = lambda: self.executor.current_job is not None

        def switch(executor):
            self.assertIsNone(executor.current_job)
            self.device.capture_method = object()

        self.focus.side_effect = switch
        self.panel.scan_button.click()
        QApplication.processEvents()
        self.assertIn("采集窗口或仓库已改变", self.panel.result.toPlainText())
        self.assertIsNone(InventoryDisplay.load(self.store, LOCAL_SCOPE))

    def test_finished_scan_respects_invalidated_generation_before_display(self):
        from src.tasks.farm.seed_inventory_display import InventoryDisplay
        from src.tasks.farm.warehouse_scan.preview_runtime import preview_provider

        self.port.current = lambda: self.executor.current_job is not None
        self.focus.side_effect = lambda _: preview_provider.invalidate()
        self.panel.scan_button.click()
        QApplication.processEvents()
        self.assertIn("未完成扫描", self.panel.result.toPlainText())
        self.assertIsNone(InventoryDisplay.load(self.store, LOCAL_SCOPE))

    def test_finished_scan_respects_original_completion_ttl(self):
        from src.tasks.farm.seed_inventory_display import InventoryDisplay
        from src.tasks.farm.warehouse_scan.preview_runtime import preview_provider

        self.port.current = lambda: self.executor.current_job is not None
        clock = Mock(side_effect=perf_counter)

        def delay(executor):
            self.assertIsNone(executor.current_job)
            clock.side_effect = lambda: perf_counter() + 31

        self.focus.side_effect = delay
        with patch.object(preview_provider, "_clock", clock):
            self.panel.scan_button.click()
            QApplication.processEvents()
        self.assertIn("预览已过期", self.panel.result.toPlainText())
        self.assertIsNone(InventoryDisplay.load(self.store, LOCAL_SCOPE))

    def test_manual_inventory_scan_does_not_nav_or_write(self):
        self.panel.manual.setChecked(True)
        self.panel.scan_button.click()
        QApplication.processEvents()
        self.navigate.assert_not_called()
        self.assertNotIn("seed_store", self.events)
        self.assertNotIn("seed_batch_unload_once", self.events)

    def test_navigated_window_pid_change_rejects_before_reading(self):
        def change(*args):
            self.get_pid.return_value = (11, 99)
            return Result(4)

        self.navigate.side_effect = change
        self.panel.start_button.click()
        QApplication.processEvents()
        self.assertFalse(self.events)
        self.bind.assert_not_called()
        self.executor.submit.assert_called_once()
        self.assertIn("连接", self.panel.result.toPlainText())

    def test_cancel_during_nav_does_not_grant_or_read(self):
        def cancel(executor, owner, target):
            owner.set()
            return Result(4)

        self.navigate.side_effect = cancel
        self.panel.start_button.click()
        QApplication.processEvents()
        self.assertFalse(self.events)
        self.bind.assert_not_called()
        self.executor.submit.assert_called_once()

    def test_saved_preset_changes_during_nav_rejects_before_reading(self):
        updated = CategoryPreset("改名", self.preset.kinds, self.preset.amounts)

        def change(*args):
            self.store.save_slot(LOCAL_SCOPE, 1, updated, expected=self.preset)
            return Result(4)

        self.navigate.side_effect = change
        self.panel.start_button.click()
        QApplication.processEvents()
        self.assertFalse(self.events)
        self.bind.assert_not_called()
        self.executor.submit.assert_called_once()
        self.assertIn("预设发生变化", self.panel.result.toPlainText())

    def test_navigated_role_changed_between_preflight_and_write_rejected(self):
        self.occupy()
        self.verified_method()

        def submit(fn, *, owner, name, **kwargs):
            if "本次授权" in name:
                self.uid = "10000001"
            return self.submit(fn, owner=owner, name=name, **kwargs)

        self.executor.submit.side_effect = submit
        self.panel.start_button.click()
        QApplication.processEvents()
        self.assertEqual(self.executor.submit.call_count, 2)
        self.assertFalse(self.events)

    def test_clear_still_asks(self):
        self.occupy()
        self.ask.return_value = QMessageBox.StandardButton.No
        self.panel.clear_button.click()
        self.ask.assert_called_once()
        self.executor.submit.assert_called_once()
        self.assertFalse(self.events)

    def test_close_cancels_queued_read_and_does_not_repeat(self):
        job = NS(future=Future())
        self.executor.submit.side_effect = None
        self.executor.submit.return_value = job
        self.executor.cancel_job = Mock(side_effect=lambda j: j.future.cancel())
        self.panel.start_button.click()
        self.panel.start_button.click()
        self.tab.close()
        self.tab._finish_job()
        self.executor.cancel_job.assert_called_once_with(job)
        self.executor.submit.assert_called_once()
        self.ask.assert_not_called()
        self.assertFalse(self.events)

    def test_scoped_focus_does_not_activate_another_window(self):
        from src.interaction import mouse

        with (
            patch.object(mouse.win32gui, "GetForegroundWindow", return_value=3),
            patch.object(mouse.win32gui, "IsWindow", return_value=False) as valid,
            patch.object(mouse.win32gui, "SetForegroundWindow") as focus,
        ):
            with mouse.require_current_foreground():
                with mouse.require_current_foreground():
                    self.assertFalse(mouse.ensure_foreground(1))
                self.assertFalse(mouse.ensure_foreground(1))
            valid.assert_not_called()
            self.assertFalse(mouse.ensure_foreground(1))
            valid.assert_called_once()
            focus.assert_not_called()

    def test_saved_preset_zero_stays_excluded(self):
        self.panel.slot.setCurrentIndex(1)
        self.panel.amount_fields["tomato"].setValue(0)
        self.panel.save_button.click()
        saved = self.store.load(LOCAL_SCOPE).presets[1]
        self.assertNotIn("番茄类", saved.kinds)
        self.assertNotIn("番茄类", saved.ordered_priority(("番茄类", "玉米类")))
        self.panel.slot.setCurrentIndex(0)
        self.panel.slot.setCurrentIndex(1)
        self.assertEqual(self.panel.amount_fields["tomato"].value(), 0)
        self.executor.submit.assert_not_called()


class FrameworkIntegration(TestCase):
    def test_native_task_injection_and_no_launcher(self):
        from threading import Event
        from unittest.mock import MagicMock

        from ok import og
        from ok.util.config import Config

        from src.config import config
        from src.gui.farm_seed_tab import FarmSeedTab
        from src.tasks.onetime.farm_warehouse_preview_task import FarmWarehousePreviewTask

        executor = MagicMock(paused=True, exclusive_owner=None, exit_event=Event())
        app = NS(tr=str, debug=False, locale="zh_CN", start_controller=Mock())
        entries = ([list(item) for item in config["onetime_tasks"]], [list(item) for item in config["trigger_tasks"]])
        with (
            TemporaryDirectory() as folder,
            patch.object(Config, "config_folder", folder),
            patch.object(og, "app", app),
            patch.object(og, "config", {}),
        ):
            task = FarmSeedTab._new_task(executor)
            self.assertIsInstance(task, FarmWarehousePreviewTask)
            self.assertIs(task.executor, executor)
            self.assertIs(task.scene, executor.scene)
            self.assertFalse(task.enabled or task.running or task.visible or task.enable_after_start)
            self.assertFalse(task.support_schedule_task or task.should_ensure_main_on_start())
            self.assertFalse(app.start_controller.mock_calls)
            executor.submit.assert_not_called()
        self.assertEqual((config["onetime_tasks"], config["trigger_tasks"]), entries)
        for initial in entries:
            self.assertFalse(any(cls == "FarmWarehousePreviewTask" for _, cls in initial))


class CorruptAccountEntry(TestCase):
    def test_preset_tab_survives_loader_backup_without_switching_to_local(self):
        from shiboken6 import delete

        from src.gui.farm_seed_tab import FarmSeedTab
        from src.tasks.account import account_scope_store as account

        qt = QApplication.instance() or QApplication([])
        self.assertIsNotNone(qt)
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "account_overrides.json"
            bad = b'{"accounts":'
            source.write_bytes(bad)
            prior_backup = source.with_suffix(".json.corrupt")
            prior_backup.write_bytes(b"older recovery")
            with (
                patch.object(account, "_STORE_PATH", str(source)),
                patch.object(account, "_LEGACY_STORE_PATH", str(root / "legacy.json")),
                patch.object(account, "_CACHE_MTIME", account._UNSET),
                patch.object(account, "_CACHE_DATA", account._CACHE_DATA),
                patch("src.tasks.farm.local_seed_presets.local_category_store") as local,
            ):
                tab = FarmSeedTab()
                try:
                    tab.show()
                    QApplication.processEvents()
                    self.assertTrue(tab.isVisible())
                    self.assertFalse(tab.panel.isEnabled())
                    self.assertEqual(tab.panel.account.count(), 1)
                    self.assertTrue(any("种子预设已暂停" in q.text() for q in tab.findChildren(QLabel)))
                    self.assertIn("账号覆盖配置文件损坏", tab.panel.result.toPlainText())
                    local.assert_not_called()
                    self.assertFalse(
                        source.exists(), "the existing loader should preserve the corrupt file as a backup"
                    )
                    self.assertEqual(prior_backup.read_bytes(), b"older recovery")
                    self.assertEqual([f.read_bytes() for f in root.glob("*.corrupt-*")], [bad])
                    self.assertCountEqual(
                        [f.name for f in root.iterdir()],
                        [prior_backup.name, *[f.name for f in root.glob("*.corrupt-*")]],
                    )
                finally:
                    tab.close()
                    delete(tab)
