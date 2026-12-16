"""Wire the read-only scanner to one explicitly selected native task/window."""

import contextlib
from math import isfinite
from pathlib import Path
from time import perf_counter

from ..seed_coverage import IncompleteBackpack
from ..seed_coverage_diagnostics import CoverageTrace
from ..warehouse_page_reader import WarehousePageReader
from ..warehouse_role import ReadOnlyRoleContinuity, read_role, valid_role_tag
from .horizontal_scroll import HorizontalScroll
from .window_preview import AFTER_CLEAR_SCAN_LIMIT, SCAN_LIMIT, WindowScope


class _ScanFocusLost(IncompleteBackpack):
    """Signal only. Activation is forbidden inside focus checks or a drag."""


class _ReleaseGuard:
    """The existing drag adapter owns the one and only mouse-up in its finally."""

    def __init__(self, mouse):
        self.mouse = mouse
        self.smooth_drag = mouse.smooth_drag
        self.released = True

    def click_down(self, *args, **kwargs):
        result = self.mouse.click_down(*args, **kwargs)
        if result is not False:
            self.released = False
        return result

    def click_up(self, *args, **kwargs):
        result = self.mouse.click_up(*args, **kwargs)
        self.released = result is None or result is True
        if not self.released:
            raise IncompleteBackpack("未确认拖动已松开，不恢复扫描")
        return result


def collect_native(
    task,
    provider,
    *,
    recognize_digits,
    client,
    capture_timed,
    input_layer,
    template_dir=Path("assets/templates"),
    report_observation=None,
    binding_current=None,
    confirm_role=None,
    manual=False,
    wait=None,
    report_motion=None,
    recover_edges=False,
    scan_permitted=None,
    presentation_current=None,
):
    """Automatic recovery restarts only the read-only inventory pass.

    client implements is_window, is_minimized, client_size and foreground_handle.
    Capture and movement remain routed to the existing framework.
    """
    if manual:
        raise IncompleteBackpack("请使用自动扫描种子库存。")
    timeout_seconds = AFTER_CLEAR_SCAN_LIMIT if recover_edges and not manual else SCAN_LIMIT
    device = task.executor.device_manager
    window = getattr(device, "hwnd_window", None)
    method = getattr(device, "capture_method", None)
    hwnd = getattr(window, "hwnd", 0)
    root = getattr(window, "top_hwnd", 0) or hwnd
    from .bound_capture import WarehouseViewport

    viewport = getattr(client, "viewport", WarehouseViewport())
    scope = WindowScope((hwnd, id(method)), "种子仓库")

    recover = getattr(client, "recover_focus", None)
    guarded = not manual and recover_edges and callable(recover) and callable(scan_permitted)
    deadline = perf_counter() + timeout_seconds
    coverage_trace = CoverageTrace(report_motion) if callable(report_motion) else None
    readonly = presentation_current is not None
    role_continuity = ReadOnlyRoleContinuity(recognize_digits) if readonly and confirm_role is None else None
    guard = _ReleaseGuard(input_layer) if guarded else None
    active = collecting = False
    fence = anchor = None
    failures = (_ScanFocusLost,)
    if guarded:
        focus_error = getattr(input_layer, "InputFocusError", None)
        if isinstance(focus_error, type) and issubclass(focus_error, Exception):
            failures += (focus_error,)

    def same_window():
        return not (
            not hwnd
            or method is None
            or device.hwnd_window is not window
            or device.capture_method is not method
            or window.hwnd != hwnd
            or (getattr(window, "top_hwnd", 0) or hwnd) != root
            or getattr(method, "hwnd_window", None) is not window
            or not client.is_window(hwnd)
            or client.is_minimized(root)
            or client.client_size(hwnd) != viewport.size
            or not getattr(window, "pos_valid", False)
        )

    def current():
        if not same_window():
            return None
        if active and guarded:
            if perf_counter() >= deadline or scan_permitted is None or scan_permitted() is not True:
                raise IncompleteBackpack("扫描超时或已取消")
            if client.foreground_handle() not in (hwnd, root):
                raise _ScanFocusLost("扫描时游戏失去前台")
        return scope if binding_current is None or binding_current() else None

    def presentation_scope():
        # No focus request, active job or input. A changed native binding invalidates
        # the completed display even if a new task attached to the same HWND.
        try:
            return scope if same_window() and presentation_current and presentation_current() is True else None
        except Exception:
            return None

    def focused():
        return current() is scope and client.foreground_handle() in (hwnd, root)

    def scan_role(frame):
        # Standalone inspection has no grant. Remember the original role if
        # readable; without it a normal scan may finish but cannot be resumed.
        nonlocal anchor
        if fence is not None:
            expected = role_continuity.anchor if role_continuity is not None else anchor
            return valid_role_tag(expected) and read_role(frame, recognize_digits) == expected
        if role_continuity is not None:
            # Motion frames must not choose the role. Only ordered pages do.
            return True
        if anchor is None:
            with contextlib.suppress(ValueError, TypeError, IndexError, RuntimeError):
                anchor = read_role(frame, recognize_digits)
        return True

    def capture(device):
        image, stamp = capture_timed(device)
        if type(stamp) not in (int, float) or not stamp > fence or not 0 <= perf_counter() - stamp <= 0.8:
            raise IncompleteBackpack("恢复后未取得新的仓库帧")
        return image, stamp

    forward_probe_used = False

    def claim_forward_probe():
        # Same scan deadline and permission even if a focus recovery has
        # re-created HorizontalScroll. Homing never consumes this one shot.
        nonlocal forward_probe_used
        if (
            not active
            or not collecting
            or forward_probe_used
            or perf_counter() >= deadline
            or not focused()
            or scan_permitted is None
            or scan_permitted() is not True
        ):
            return False
        forward_probe_used = True
        return True

    left_home_used = False

    @contextlib.contextmanager
    def left_home_measurement():
        # One replacement per invocation, independent of forward recovery.
        # A failed probe may never fall into a fresh focus-recovery pass.
        nonlocal left_home_used
        try:
            if (left_home_used or not active or not collecting or perf_counter() >= deadline
                    or not focused() or scan_permitted is None or scan_permitted() is not True):
                raise IncompleteBackpack("左端复核许可无效或已用尽")
            left_home_used = True
            yield
        except failures as exc:
            raise IncompleteBackpack("左端复核失焦，未重复拖动") from exc

    def collect_once(timeout_seconds):
        nonlocal collecting
        if not focused():
            raise IncompleteBackpack("请将符合 OK-AP 分辨率的游戏种子仓库置于前台")
        role_check = scan_role if guarded and confirm_role is None else confirm_role
        if readonly:
            reader_type = WarehousePageReader
        else:
            # Later approved coordinator only; scan-only never imports mutation support.
            from ..warehouse_reader import WarehouseReader

            reader_type = WarehouseReader
        reader = reader_type(template_dir, task.ocr, recognize_digits, confirm_role=role_check)
        if hasattr(reader, "resampled_badges"):
            reader.resampled_badges = viewport.size != (1920, 1080)
        if recover_edges and not manual and hasattr(reader, "recover_local_crops"):
            reader.recover_local_crops = True
        if not focused():
            raise IncompleteBackpack("扫描前游戏窗口已变化")
        move, mouse = viewport.swipe(task.move, guard or input_layer)
        scroll = HorizontalScroll(
            hwnd=hwnd,
            focused=focused,
            reader=reader,
            move=move,
            mouse=mouse,
            wait=wait,
            report_motion=report_motion,
            timeout_seconds=timeout_seconds,
            wider_forward=recover_edges,
        )
        if (
            recover_edges
            and callable(scan_permitted)
            and callable(confirm_role)
            and valid_role_tag(getattr(provider, "cleared_role", None))
        ):
            scroll.claim_forward_probe = claim_forward_probe
            if guarded:
                scroll.left_home_measurement = left_home_measurement
        if guarded:
            scroll.deadline = deadline
        roles = []

        def observe_role(snap):
            try:
                roles.append(read_role(snap.snapshot, recognize_digits))
            except (ValueError, TypeError, IndexError, RuntimeError):
                roles.append(None)

        def role_result():
            return roles[0] if len(roles) == 2 and roles[0] == roles[1] else None

        def pending_pair(take):
            from ..warehouse_pending import read_pending_pair

            cleared = getattr(provider, "cleared_role", None) is not None
            if cleared:
                roles.clear()
            return read_pending_pair(
                take,
                reader=reader,
                recognize=recognize_digits,
                same_scope=lambda: scope.binding if focused() else None,
                clock=perf_counter,
                wait=wait,
                observe_role=observe_role,
                allow_head=cleared,
            )

        collecting = True
        return provider.collect(
            device,
            current_scope=current,
            capture_timed=capture if fence is not None else capture_timed,
            reader=reader,
            scroll_attempt=scroll,
            report_observation=report_observation,
            pending_pair=None if readonly else pending_pair,
            role_result=role_result,
            presentation_scope=presentation_scope if presentation_current is not None else None,
            recover_edges=recover_edges,
            timeout_seconds=timeout_seconds,
            **({"coverage_trace": coverage_trace} if coverage_trace is not None else {}),
            **({"publication_check": role_continuity.check} if role_continuity is not None else {}),
        )

    provider.invalidate()
    wait = wait or task.sleep
    active = True
    try:
        for attempt in range(3):
            try:
                return collect_once(deadline - perf_counter() if guarded else timeout_seconds)
            except failures as exc:
                # We are outside provider.collect, after drag_seed_strip's
                # finally. Never reinterpret an unrelated page/permission error.
                if (
                    not guarded
                    or guard is None
                    or attempt == 2
                    or not guard.released
                    or (confirm_role is None and not valid_role_tag(
                        role_continuity.anchor if role_continuity is not None else anchor
                    ))
                    or client.foreground_handle() in (hwnd, root)
                ):
                    raise
                # The provider clears its generation on explicit cancellation.
                # A loss before its first collect has no ticket yet.
                ticket = getattr(provider, "_generation", True)

                def permitted(ticket=ticket):
                    return (
                        (not collecting or ticket is not None)
                        and getattr(provider, "_generation", True) is ticket
                        and perf_counter() < deadline
                        and same_window()
                        and scan_permitted() is True
                    )

                if not permitted():
                    raise IncompleteBackpack("原扫描已取消或窗口已变化") from exc
                started = perf_counter()
                fence = recover(permitted)
                if (
                    type(fence) not in (int, float)
                    or not isfinite(fence)
                    or fence <= 0
                    or not started <= fence <= perf_counter()
                    or not permitted()
                    or not focused()
                ):
                    raise IncompleteBackpack("未确认原窗口已恢复，未继续扫描") from exc
                wait(0.08)
                if not permitted() or not focused():
                    raise IncompleteBackpack("恢复期间原扫描已取消") from exc
                # New provider generation, horizontal controller, home pass,
                # role pair and capture boundary. The deadline never slides.
    finally:
        active = False
        if coverage_trace is not None:
            coverage_trace.flush()
