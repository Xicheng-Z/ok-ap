"""Return to the existing ok-ap window when a farm operation finishes."""

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid


def _game_handles(executor):
    window = getattr(getattr(executor, "device_manager", None), "hwnd_window", None)
    return frozenset(
        h for h in (getattr(window, "hwnd", None), getattr(window, "top_hwnd", None)) if type(h) is int and h > 0
    )


def _restore(window, allowed, foreground, alert, still_idle=None):
    try:
        if not isValid(window) or (not window.isVisible() and not window.isMinimized()):
            return
        if window.isActiveWindow():
            return
        from_game = foreground() in allowed
        if still_idle is not None and still_idle() is not True:
            return
        if from_game:
            window.bring_to_front()
        # Windows may decline activation, or the user may be in another app.
        # In either case do not repeatedly steal focus; signal completion once.
        if not window.isActiveWindow():
            alert(window)
    except Exception:
        return


def return_to_farm_results(executor, *, still_idle=None):
    """Queue one Qt callback; never send keys or create/reopen a window."""
    try:
        import win32gui
        from ok import og

        app = QApplication.instance()
        window = getattr(getattr(og, "app", None), "main_window", None)
        if app is None or window is None or not isValid(window):
            return
        allowed = _game_handles(executor)
        QTimer.singleShot(
            0,
            window,
            lambda: _restore(
                window, allowed, win32gui.GetForegroundWindow, lambda w: QApplication.alert(w, 3500), still_idle
            ),
        )
    except (RuntimeError, TypeError, ImportError):
        return
