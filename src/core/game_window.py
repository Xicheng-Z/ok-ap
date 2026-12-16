import time
from collections.abc import Mapping
from contextlib import contextmanager
from math import isfinite

import numpy as np
import psutil
import pywintypes
import win32gui
import win32process
from ok.device.capture import CAPTURE_BUSY_WAIT
from ok.task.exceptions import CaptureException

from src.interaction.child_session import child_session_window_id, is_child_session_window
from src.interaction.cloud_game import CloudCapture


class ManualCaptureError(RuntimeError):
    """本次截图未取得当前游戏窗口的可用画面。"""


def local_capture_hwnd(window) -> int:
    """仅检查本机捕获目标。最小化时不恢复窗口，也不使用可能停留的旧帧。"""
    hwnd = getattr(window, "hwnd", 0)
    try:
        if hwnd and win32gui.IsWindow(hwnd) and not win32gui.IsIconic(getattr(window, "top_hwnd", 0) or hwnd):
            return hwnd
    except pywintypes.error:
        pass
    return 0


def _child_in_front(window) -> bool:
    info = window.info()
    return bool(window.exists and window.is_foreground() and not info.get("iconic"))


def _focus_child_window(window) -> bool:
    window.do_update_window_size()
    if not window.exists:
        return False
    if _child_in_front(window):
        return True
    if not window.bring_to_front():
        return False
    for _ in range(5):
        window.do_update_window_size()
        if _child_in_front(window):
            return True
        time.sleep(0.02)
    return _child_in_front(window)


def _timed_source_matches_window(method, child: bool) -> bool:
    if child:
        from ok.device.capture_methods.child_session import ChildSessionCaptureMethod

        return isinstance(method, ChildSessionCaptureMethod)
    from ok.device.capture_methods.windows_graphics import WindowsGraphicsCaptureMethod

    return isinstance(method, WindowsGraphicsCaptureMethod)


def _local_in_front(window) -> bool:
    try:
        front = win32gui.GetForegroundWindow()
        return bool(front and front in (window.hwnd, window.top_hwnd))
    except (OSError, pywintypes.error):
        return False


@contextmanager
def capture_window(device, method, *, require_timed_foreground=False):
    """取帧前后核对连接和窗口。只有子会话需要激活并复核远端焦点。"""
    if isinstance(method, CloudCapture):
        if require_timed_foreground:
            raise ManualCaptureError("云游戏画面暂不提供经过确认的原始帧时间。")
        window = method.hwnd_window
        hwnd = window.hwnd

        def same_stream_window():
            return (
                device.capture_method is method
                and method.hwnd_window is window
                and window.hwnd == hwnd
                and method.connected()
            )

        if not hwnd or not same_stream_window():
            raise ManualCaptureError("请先连接云游戏窗口。")
        yield method
        if not same_stream_window():
            raise ManualCaptureError("截图时云游戏连接已断开。")
        return

    window = getattr(device, "hwnd_window", None)
    if method is None or window is None or device.capture_method is not method:
        raise ManualCaptureError("请先连接游戏窗口，再截图。")

    def still_connected():
        return device.capture_method is method and device.hwnd_window is window and method.hwnd_window is window

    child = is_child_session_window(window)
    if require_timed_foreground and not _timed_source_matches_window(method, child):
        raise ManualCaptureError("当前捕获方式未提供经过确认的原始帧时间。")
    if child or require_timed_foreground:
        try:
            if child:
                focused = _child_in_front(window) if require_timed_foreground else _focus_child_window(window)
            else:
                focused = _local_in_front(window)
        except (OSError, pywintypes.error):
            focused = False
        if not focused:
            raise ManualCaptureError("无法将游戏窗口置于前台，已取消截图。")

    window_id = child_session_window_id if child else local_capture_hwnd
    hwnd = window_id(window)
    if not hwnd or not still_connected():
        raise ManualCaptureError("未能获取游戏画面，请重试。")
    yield method
    if child:
        window.do_update_window_size()
        if not _child_in_front(window):
            raise ManualCaptureError("截图时游戏窗口已失去焦点，请重试。")
    if not still_connected() or window_id(window) != hwnd:
        raise ManualCaptureError("未能获取游戏画面，请重试。")
    if require_timed_foreground and not child and not _local_in_front(window):
        raise ManualCaptureError("截图时游戏窗口已失去焦点，请重试。")


def capture_manual_frame(device):
    """从当前连接请求新帧，不使用执行器缓存。"""
    with capture_window(device, getattr(device, "capture_method", None)) as method:
        try:
            frame = method.get_frame(busy_wait=CAPTURE_BUSY_WAIT)
        except CaptureException as exc:
            raise ManualCaptureError("未能获取游戏画面，请重试。") from exc
    if frame is None:
        raise ManualCaptureError("未能获取游戏画面，请重试。")
    return frame


def _native_stamp_is_ready(stamp, method):
    """Wait once for a real WGC clock lead; never rewrite the original stamp."""
    if type(stamp) not in (int, float) or not isfinite(stamp) or stamp < 0:
        return False
    started = time.perf_counter()
    lead = stamp - started
    if lead <= 0:
        return True
    # A native compositor frame may lead an immediate QPC reading by ~1-2 ms.
    # Limit both the requested sleep and how late a scheduled wake can certify it.
    from ok.device.capture_methods.windows_graphics import WindowsGraphicsCaptureMethod

    if not isinstance(method, WindowsGraphicsCaptureMethod) or lead > 0.004:
        return False
    time.sleep(lead)
    return stamp <= time.perf_counter() <= started + 0.012


def capture_manual_timed_frame(device) -> tuple[np.ndarray, float]:
    """仅限已置前的 WGC 或子会话；返回同一帧的像素与原生 QPC 秒。"""
    with capture_window(device, getattr(device, "capture_method", None), require_timed_foreground=True) as method:
        try:
            frame = method.get_frame(busy_wait=CAPTURE_BUSY_WAIT)
        except CaptureException as exc:
            raise ManualCaptureError("未能获取游戏画面，请重试。") from exc
        if frame is None:
            raise ManualCaptureError("未能获取游戏画面，请重试。")
        # The timestamp belongs to this get_frame call on the current thread.
        # Read before exit callbacks can invalidate or replace the observation.
        stamp = getattr(method, "frame_timestamp", None)
        if stamp is None or not _native_stamp_is_ready(stamp, method):
            raise ManualCaptureError("未能确认截图原始时间，请重试。")
    return frame, stamp


def matches_window_sample(previous: tuple[int | None, np.ndarray] | None, hwnd: int | None, pixels: np.ndarray) -> bool:
    """窗口相同、采样像素也相同时，画面仍停在上次中断的位置。"""
    return previous is not None and previous[0] == hwnd and np.array_equal(previous[1], pixels)


def find_game_hwnd(
    window_config: Mapping[str, object],
    timeout: float = 10.0,
    interval: float = 0.2,
    *,
    preferred_hwnd: int | None = None,
) -> int:
    """Find the visible top-level game window matching the configured features."""
    exe_config = window_config.get("exe", ())
    if isinstance(exe_config, str):
        exe_items: tuple[object, ...] = (exe_config,)
    elif isinstance(exe_config, (list, tuple, set)):
        exe_items = tuple(exe_config)
    else:
        exe_items = ()
    exe_names = {str(name).casefold() for name in exe_items if name}

    class_config = window_config.get("hwnd_class", ())
    if isinstance(class_config, str):
        class_items: tuple[object, ...] = (class_config,)
    elif isinstance(class_config, (list, tuple, set)):
        class_items = tuple(class_config)
    else:
        class_items = ()
    class_names = {str(name) for name in class_items if name}

    if not exe_names and not class_names:
        return 0

    deadline = time.monotonic() + timeout

    while True:
        candidates = []
        foreground_hwnd = win32gui.GetForegroundWindow()

        def collect(hwnd, _, candidates=candidates, foreground_hwnd=foreground_hwnd):
            """Collect candidate window handles matching the configured criteria."""
            try:
                if not win32gui.IsWindowVisible(hwnd):
                    return True

                if class_names and win32gui.GetClassName(hwnd) not in class_names:
                    return True

                if exe_names:
                    _, pid = win32process.GetWindowThreadProcessId(hwnd)
                    if psutil.Process(pid).name().casefold() not in exe_names:
                        return True

                left, top, right, bottom = win32gui.GetWindowRect(hwnd)
                area = max(0, right - left) * max(0, bottom - top)
                candidates.append((hwnd == preferred_hwnd, hwnd == foreground_hwnd, area, hwnd))
            except (OSError, psutil.Error, pywintypes.error):
                pass
            return True

        win32gui.EnumWindows(collect, None)

        if candidates:
            return max(candidates)[-1]

        if time.monotonic() >= deadline:
            return 0

        time.sleep(interval)
