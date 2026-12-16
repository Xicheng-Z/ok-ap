"""Read two scoped pending-grid frames for a standalone clear request."""

from time import perf_counter

from .pending_replacement import BatchGrid, _batch_grid_key
from .seed_coverage import IncompleteBackpack
from .warehouse_pending import confirm_pending_grid, read_stable_pending_pair
from .warehouse_pending_reader import WarehousePendingReader
from .warehouse_role import read_role
from .warehouse_scan.bound_capture import FrameBoundary
from .warehouse_scan.window_preview import WindowScope


def inspect_for_approval(task, port):
    binding = port.binding
    scope = WindowScope(binding, "种子仓库")
    reader = WarehousePendingReader("assets/templates", task.ocr, port.recognize)
    reader.pending_feature = getattr(task, "find_feature", None)

    def current():
        return port.current() and port.client.foreground_handle() == port.front

    boundary = FrameBoundary.for_warehouse(
        task.executor.device_manager, lambda: scope if current() else None, port.capture, reader
    )
    role = None

    def observe_role(snap):
        nonlocal role
        observed = read_role(snap.snapshot, port.recognize)
        if not observed or (role is not None and observed != role):
            raise IncompleteBackpack("未确认同一角色，未操作待播格")
        role = observed

    first, last = read_stable_pending_pair(
        boundary.capture, reader=reader, recognize=port.recognize,
        same_scope=lambda: scope.binding if current() else None,
        clock=perf_counter, wait=port.wait, observe_role=observe_role,
    )
    if not current() or not role:
        raise IncompleteBackpack("未确认同一角色，未操作待播格")
    grid = BatchGrid(binding, round(last[1] * 10_000_000), confirm_pending_grid(first[2], last[2]), role)
    _batch_grid_key(grid)
    return grid
