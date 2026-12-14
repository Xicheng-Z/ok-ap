"""Focus the specifically selected game once, within the user's task request."""

import contextlib
from math import isfinite
from time import perf_counter

from ..seed_coverage import IncompleteBackpack


def confirm_task_foreground(*, hwnd, top, binding_current, foreground, request_focus, wait, manual=False):
    """Use one standard foreground request and obey Windows if it is refused."""
    if not hwnd or not top or binding_current() is not True:
        raise IncompleteBackpack("游戏窗口未确认")
    if foreground() not in (hwnd, top):
        with contextlib.suppress(OSError):
            request_focus(top)
        for _ in range(120 if manual else 8):
            if binding_current() is not True:
                raise IncompleteBackpack("游戏窗口已变化，未扫描")
            if foreground() in (hwnd, top):
                break
            wait(0.05)
    if binding_current() is not True or foreground() not in (hwnd, top):
        if manual:
            raise IncompleteBackpack("手动翻仓等待前台超时，请在 6 秒内自行切回已选游戏窗口")
        raise IncompleteBackpack("Windows 未允许切回游戏，未扫描")


def make_focus_recovery(
    *, hwnd, top, front, binding_current, foreground, request_focus, wait, can_activate, clock=perf_counter
):
    """Explicit safe point only. The port and all its sessions share two requests.

    None means there was no loss. A timestamp invalidates all earlier evidence:
    recheck the page, role and target on newer captures before continuing.
    """
    remaining = 2

    def recover_focus(permitted):
        nonlocal remaining

        def current():
            return permitted() is True and binding_current() is True

        def eligible():
            return current() and can_activate() is True

        def request(confirmed):
            nonlocal remaining
            if confirmed != top or remaining <= 0 or not eligible():
                raise IncompleteBackpack("不允许切回原游戏窗口")
            # Count attempts, not just successes. No retries from a failed call.
            remaining -= 1
            if request_focus(confirmed) is False:
                raise IncompleteBackpack("Windows 未允许切回原游戏窗口")

        try:
            if front not in (hwnd, top) or not current():
                raise IncompleteBackpack("原游戏窗口或授权已变化")
            if foreground() == front:
                return None
            if remaining <= 0:
                raise IncompleteBackpack("本轮已尝试切回游戏两次")
            confirm_task_foreground(
                hwnd=hwnd, top=top, binding_current=eligible, foreground=foreground, request_focus=request, wait=wait
            )
            if not eligible() or foreground() != front:
                raise IncompleteBackpack("未能确认原游戏窗口已恢复前台")
            fence = clock()
            if type(fence) not in (float, int) or not isfinite(fence) or fence <= 0:
                raise IncompleteBackpack("无法确认恢复前台时间")
            return fence
        except IncompleteBackpack:
            raise
        except Exception as exc:
            raise IncompleteBackpack("核对游戏前台失败") from exc

    return recover_focus
