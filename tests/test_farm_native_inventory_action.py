"""The native Home Terminal action, with local game events replaced during tests."""

from concurrent.futures import Future
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtWidgets import QApplication

from src.data.feature_list import FeatureList
from src.data.page import page_home, page_home_farm_hut, page_home_seed_storage
from src.gui.home_terminal_tab import HomeTerminalTab
from src.gui.warehouse_inventory_action import WarehouseInventoryAction
from src.tasks.farm import hut_navigation
from src.tasks.farm.seed_coverage import IncompleteBackpack
from src.tasks.farm.warehouse_scan.preview_runtime import preview_provider


class HomeTerminalSeedScan(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.executor = SimpleNamespace(current_task=None, current_job=None, exclusive_owner=None, exit_event=Event(),
                                        is_executor_thread=lambda: True, blocked_by_pause=lambda: False)
        self.executor.submit = Mock(side_effect=self.enqueue)
        self.executor.cancel_job = Mock()
        self.pending = []
        self.worker = SimpleNamespace(executor=self.executor, scan_error="", requested_window=None, run=Mock())

    def enqueue(self, callback, *, owner, name):
        job = SimpleNamespace(future=Future(), owner=owner, cancel_requested=False)
        self.pending.append((callback, job))
        return job

    def terminal(self):
        with patch.object(HomeTerminalTab, "_tick"):
            terminal = HomeTerminalTab(store=SimpleNamespace())
        action = terminal.seed_inventory
        self.assertIs(type(action), WarehouseInventoryAction)
        action._executor = lambda: self.executor
        return terminal, action

    def finish(self, action, *, run=True):
        callback, job = self.pending[-1]
        self.executor.current_job = job
        if run:
            try:
                job.future.set_result(callback())
            except Exception as exc:
                job.future.set_exception(exc)
        self.executor.current_job = None
        action._finish()

    def test_click_runs_navigation_then_native_worker_and_displays_inventory(self):
        terminal, action = self.terminal()
        target = (191, 7, 13)
        ordered = [("tomato", 2, 20), ("tomato", 2, 30), ("moon_hemp", 0, 5)]
        with (
            patch.object(action, "_target", return_value=target),
            patch.object(action, "_new_task", return_value=self.worker),
            patch("src.gui.warehouse_inventory_action.navigate_to_warehouse") as navigate,
            patch.object(preview_provider, "display_rows", return_value=ordered),
            patch("src.gui.warehouse_inventory_action.return_to_farm_results") as focus,
        ):
            action.start_button.click()
            action.start_button.click()
            self.finish(action)
            self.assertEqual(self.executor.submit.call_count, 1)
            self.assertEqual(self.worker.requested_window, target)
            self.worker.run.assert_called_once()
            navigate.assert_called_once()
            focus.assert_called_once_with(self.executor)
            self.assertEqual(
                action.result.toPlainText().splitlines(),
                ["番茄类 · 2 星 × 20", "番茄类 · 2 星 × 30", "月麻 · 无星 × 5"],
            )
            self.assertRegex(action.status.text(), r"^本次扫描 [0-9]{2}:[0-9]{2}:[0-9]{2}：3 个卡位$")
        terminal.close()

    def test_another_job_is_not_interrupted(self):
        terminal, action = self.terminal()
        self.executor.current_job = object()
        action.start_button.click()
        self.executor.submit.assert_not_called()
        self.executor.cancel_job.assert_not_called()
        terminal.close()

    def test_window_change_after_queue_prevents_navigation_or_scan(self):
        terminal, action = self.terminal()
        with (
            patch.object(action, "_target", side_effect=((191, 7, 13), (192, 7, 13))),
            patch.object(action, "_new_task", return_value=self.worker),
            patch("src.gui.warehouse_inventory_action.navigate_to_warehouse") as navigate,
            patch.object(preview_provider, "display_rows") as result,
        ):
            action.start_button.click()
            self.finish(action)
            self.worker.run.assert_not_called()
            navigate.assert_not_called()
            result.assert_not_called()
            self.assertEqual(action.result.toPlainText(), "")
        terminal.close()

    def test_missing_connection_and_win32_failure_do_not_queue(self):
        import pywintypes

        terminal, action = self.terminal()
        window = SimpleNamespace(hwnd=77)

        class Capture:
            hwnd_window = window

            def __init__(self):
                self.connected = Mock(return_value=False)

        capture = Capture()
        self.executor.device_manager = SimpleNamespace(hwnd_window=window, capture_method=capture)
        with (
            patch("ok.device.capture_methods.windows_graphics.WindowsGraphicsCaptureMethod", Capture),
            patch("src.interaction.child_session.is_child_session_window", return_value=False),
            patch("win32gui.IsIconic", side_effect=pywintypes.error(1400, "IsIconic", "invalid window")) as iconic,
        ):
            action.start_button.click()
            self.executor.submit.assert_not_called()
            iconic.assert_not_called()
            self.assertIn("WGC", action.status.text())
            capture.connected.return_value = True
            action.start_button.click()
            self.assertIn("Windows 无法确认", action.status.text())
            iconic.assert_called_once_with(77)
            self.executor.submit.assert_not_called()
        terminal.close()

    def test_initialization_failure_is_shown_and_not_queued(self):
        terminal, action = self.terminal()
        with (
            patch.object(action, "_target", return_value=(191, 7, 13)),
            patch.object(action, "_new_task", side_effect=ImportError("fixture startup error")),
        ):
            action.start_button.click()
            self.assertIn("初始化失败", action.status.text())
            self.executor.submit.assert_not_called()
        terminal.close()

    def test_cancel_cannot_publish_or_call_worker(self):
        terminal, action = self.terminal()
        with (
            patch.object(action, "_target", return_value=(191, 7, 13)),
            patch.object(action, "_new_task", return_value=self.worker),
            patch("src.gui.warehouse_inventory_action.navigate_to_warehouse") as navigate,
            patch.object(preview_provider, "display_rows") as result,
        ):
            action.start_button.click()
            action.stop_button.click()
            self.finish(action)
            self.executor.cancel_job.assert_called_once()
            navigate.assert_not_called()
            result.assert_not_called()
            self.worker.run.assert_not_called()
            self.assertIn("取消", action.status.text())
        terminal.close()


class CanonicalWarehouseNavigation(unittest.TestCase):
    def test_native_home_template_and_current_frame_choose_intrinsic_click_center(self):
        frame = object()
        view = SimpleNamespace(capture=lambda cap: cap)
        host = SimpleNamespace(
            is_loading_screen=lambda _: False,
            _ui_page_appear_in_frame=lambda page, current: page is page_home and current is frame,
            find_feature=Mock(return_value=[SimpleNamespace(center=lambda: (120, 180))]),
            click=Mock(return_value=True),
        )
        observe = hut_navigation.HutNavigationTask.recognize(host, frame, view)
        host.find_feature.assert_called_once_with(FeatureList.home_farm_hut, frame=frame, limit=2)
        self.assertEqual(observe, hut_navigation.Observation(2, (120, 180)))
        self.assertTrue(hut_navigation.HutNavigationTask.dispatch(host, observe))
        host.click.assert_called_once_with(120, 180, interval=0, name="seed_open_farming_hut")

    def test_hut_uses_the_official_manage_icon(self):
        frame = object()
        view = SimpleNamespace(capture=lambda cap: cap)
        host = SimpleNamespace(
            is_loading_screen=lambda _: False,
            _ui_page_appear_in_frame=lambda page, _: page is page_home_farm_hut,
            find_feature=Mock(return_value=[SimpleNamespace(center=lambda: (121, 181))]),
        )
        observe = hut_navigation.HutNavigationTask.recognize(host, frame, view)
        self.assertEqual(observe, hut_navigation.Observation(3, (121, 181)))
        host.find_feature.assert_called_once_with(FeatureList.home_seed_manage, frame=frame, limit=2)

    def test_storage_requires_existing_independent_ocr_and_emits_no_click(self):
        frame = object()
        view = SimpleNamespace(capture=lambda cap: cap)
        host = SimpleNamespace(
            is_loading_screen=lambda _: False,
            _ui_page_appear_in_frame=lambda page, _: page is page_home_seed_storage,
            ocr=Mock(), find_feature=Mock(), click=Mock(),
        )
        with patch.object(hut_navigation, "is_warehouse", return_value=False):
            self.assertIsNone(hut_navigation.HutNavigationTask.recognize(host, frame, view))
        with patch.object(hut_navigation, "is_warehouse", return_value=True):
            observe = hut_navigation.HutNavigationTask.recognize(host, frame, view)
        self.assertEqual(observe, hut_navigation.Observation(hut_navigation.WAREHOUSE))
        self.assertFalse(hut_navigation.HutNavigationTask.dispatch(host, observe))
        host.find_feature.assert_not_called()
        host.click.assert_not_called()

    def test_presentation_provider_has_no_inventory_write_seal(self):
        self.assertFalse(hasattr(preview_provider, "sealed_snapshot"))
        with self.assertRaises(IncompleteBackpack):
            preview_provider.collect(None, current_scope=None, capture_timed=None, reader=None, scroll_attempt=None)
