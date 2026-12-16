"""Trace actual Qt settlement and deferred activation; never uses real Win32."""
from concurrent.futures import Future
from threading import Event
from types import ModuleType, SimpleNamespace as NS
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QWidget

from src.gui.farm_result_focus import return_to_farm_results
from src.gui.farm_withdraw_action import FarmWithdrawAction


class MainWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.brought = 0

    def isVisible(self):
        return True

    def isActiveWindow(self):
        return bool(self.brought)

    def bring_to_front(self):
        self.brought += 1


def executor():
    return NS(
        current_job=None, current_task=None, exclusive_owner=None, exit_event=Event(),
        blocked_by_pause=lambda: False,
        device_manager=NS(hwnd_window=NS(hwnd=310, top_hwnd=311), capture_method=object()),
    )


def status_case(change, *, before=False, allowed=True):
    app = QApplication.instance() or QApplication([])
    host = MainWindow()
    state = NS(executor=executor())
    old_executor = state.executor
    focus = NS(hwnd=310)
    ok = ModuleType("ok")
    ok.og = NS(app=NS(main_window=host))
    win32 = ModuleType("win32gui")
    win32.GetForegroundWindow = lambda: focus.hwnd
    action = FarmWithdrawAction(lambda: state.executor)
    job = NS(future=Future())
    job.future.set_result(NS(status="clear_verified", returned=(object(),)))
    def target(ex):
        dm = ex.device_manager
        return (dm.hwnd_window.hwnd, id(dm.capture_method), 17)

    with (
        patch.dict("sys.modules", {"ok": ok, "win32gui": win32}),
        patch.object(QApplication, "alert") as alert,
        patch.object(action, "_target", side_effect=target),
        patch.object(action, "_new_task", return_value=NS(executor=old_executor)),
        patch.object(action, "_submit"),
    ):
        # Run the actual start handler to acquire the original game binding.
        action._begin()
        token = action._token
        assert token is not None
        action._job = old_executor, job, lambda f: action._show_result(f, old_executor, token)
        if before:
            change(state, old_executor, focus)
        action._settle()
        assert host.brought == 0  # queued Qt work has not yet run
        assert action.status.text() == "待播 12 格已核对为空，本次确认清空 1 格。未扫仓或回填。"
        if not before:
            change(state, old_executor, focus)
        app.processEvents()
        assert host.brought == int(allowed)
        assert not alert.called


def test_existing_okap_results_focus_when_same_idle_executor():
    status_case(lambda *_: None)


def test_old_result_cannot_take_focus_after_successor_is_already_running():
    status_case(lambda _, ex, __: setattr(ex, "current_job", object()), before=True, allowed=False)


def test_successor_starts_between_result_and_qt_callback():
    for attr in ("current_job", "current_task"):
        status_case(lambda _, ex, __: setattr(ex, attr, object()), allowed=False)


def test_executor_replaced_between_result_and_callback():
    status_case(lambda state, _, __: setattr(state, "executor", executor()), allowed=False)


def test_old_action_cannot_take_focus_after_capture_connection_replaced():
    status_case(lambda _, ex, __: setattr(ex.device_manager, "capture_method", object()), allowed=False)


def test_a_read_only_call_keeps_existing_default_behavior():
    app = QApplication.instance() or QApplication([])
    host = MainWindow()
    ex = executor()
    ex.current_job = object()
    ok = ModuleType("ok")
    ok.og = NS(app=NS(main_window=host))
    win32 = ModuleType("win32gui")
    win32.GetForegroundWindow = lambda: 310
    with patch.dict("sys.modules", {"ok": ok, "win32gui": win32}):
        return_to_farm_results(ex)
        app.processEvents()
    assert host.brought == 1


def test_previous_result_does_not_focus_new_window_when_rebound_before_settle():
    def rebind(_, ex, foreground):
        ex.device_manager.hwnd_window = NS(hwnd=410, top_hwnd=411)
        ex.device_manager.capture_method = object()
        foreground.hwnd = 410
    status_case(rebind, before=True, allowed=False)


def test_previous_result_does_not_focus_same_window_with_new_capture_before_settle():
    status_case(
        lambda _, ex, __: setattr(ex.device_manager, "capture_method", object()),
        before=True, allowed=False
    )


def test_previous_result_does_not_focus_new_hwnd_on_same_wrapper_before_settle():
    def reuse_wrapper(_, ex, foreground):
        ex.device_manager.hwnd_window.hwnd = 420
        ex.device_manager.hwnd_window.top_hwnd = 421
        foreground.hwnd = 420
    status_case(reuse_wrapper, before=True, allowed=False)
