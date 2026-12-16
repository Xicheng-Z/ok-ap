"""Task-to-panel handoff; neither starts a task nor sends game input."""

import contextlib
from threading import Lock
from time import perf_counter

from ..seed_coverage import IncompleteBackpack
from .bound_capture import FrameBoundary, collect_frame_bound
from .window_preview import SCAN_LIMIT, LocalWindowPreview


class _WarehouseScanCustody:
    """Private common sweep; display rows and transaction seals never share a provider."""

    def __init__(self, *, clock=perf_counter):
        self._clock = clock
        self._lock = Lock()
        self._running = self._generation = self._ready = self._inventory = self._sealed = None

    def invalidate(self):
        with self._lock:
            self._generation = self._ready = self._inventory = self._sealed = None

    def _collect(
        self, device, *, current_scope, capture_timed, reader, scroll_attempt, budget,
        report_observation, recover_edges, timeout_seconds, presentation_scope,
        coverage_trace, publication_check, finalizer=None,
    ):
        ticket = object()
        with self._lock:
            if self._running is not None:
                raise IncompleteBackpack("种子仓库正在扫描")
            self._running = self._generation = ticket
            self._ready = self._inventory = self._sealed = None
        try:
            lab = LocalWindowPreview(
                current_scope,
                self._clock,
                scan_limit=timeout_seconds,
                terminal_suffix=recover_edges,
                presentation_scope=presentation_scope,
                coverage_trace=coverage_trace,
            )

            terminal = ()

            def decode(frame):
                nonlocal terminal
                rows = tuple(reader.decode_confirmed(frame))
                terminal = rows
                if report_observation is not None:
                    # Optional telemetry cannot invalidate real scan evidence.
                    with contextlib.suppress(Exception):
                        report_observation(
                            {
                                "cards": len(rows),
                                "missing_kind": sum(c.icon is None for c in rows),
                                "missing_tier": sum(c.tier is None for c in rows),
                                "missing_quantity": sum(c.quantity is None for c in rows),
                            }
                        )
                return rows

            boundary = FrameBoundary(
                device, current_scope, capture_timed, reader.is_warehouse, decode,
                publication_check=publication_check,
            )

            def active_attempt(index, direction, capture):
                with self._lock:
                    if self._generation is not ticket:
                        raise IncompleteBackpack("当前仓库扫描已取消")
                return scroll_attempt(index, direction, capture)

            result = collect_frame_bound(
                lab,
                boundary,
                active_attempt,
                clock=self._clock,
                budget=budget,
                retry_short=getattr(scroll_attempt, "retry_short", None),
                recover_edges=recover_edges,
                timeout_seconds=timeout_seconds,
                on_retry=getattr(scroll_attempt, "on_retry", None),
                coverage_trace=coverage_trace,
            )
            inventory = lab.current_inventory()
            sealed = None
            if finalizer is not None:
                sealed = finalizer(ticket, lab, inventory, terminal, reader, boundary.capture)
                if lab.current_inventory() != inventory:
                    raise IncompleteBackpack("库存快照已变化")
            with self._lock:
                if self._generation is not ticket:
                    raise IncompleteBackpack("当前仓库扫描已取消")
                self._ready = lab
                self._inventory = inventory
                self._sealed = sealed
            return result
        finally:
            with self._lock:
                if self._running is ticket:
                    self._running = None

    def _checked_inventory(self, *, presenting):
        with self._lock:
            ready, inventory = self._ready, self._inventory
        if ready is None or inventory is None or not isinstance(inventory[0], tuple):
            raise IncompleteBackpack("没有同一仓库的当前原生库存")
        if ready.current_inventory(presenting=presenting) != inventory:
            raise IncompleteBackpack("库存快照已变化")
        with self._lock:
            if self._ready is not ready or self._inventory is not inventory:
                raise IncompleteBackpack("库存快照已变化")
        return inventory


class WarehousePreviewProvider(_WarehouseScanCustody):
    """Display-only publication, never a transaction baseline."""

    @property
    def cleared_role(self):
        return None

    def collect(
        self,
        device,
        *,
        current_scope,
        capture_timed,
        reader,
        scroll_attempt,
        budget=22,
        report_observation=None,
        pending_pair=None,
        role_result=None,
        recover_edges=False,
        timeout_seconds=SCAN_LIMIT,
        presentation_scope=None,
        coverage_trace=None,
        publication_check=None,
    ):
        """Call from the queued scanner task, not from the Qt button.

        scroll_attempt supplies measured movement and the exact final frame.
        The same wrapper can be injected with a replay, but no replay is
        installed in the actual game task.
        """
        if pending_pair is not None or presentation_scope is None:
            raise IncompleteBackpack("种子库存只接受已绑定的显示扫描。")
        return self._collect(
            device, current_scope=current_scope, capture_timed=capture_timed, reader=reader,
            scroll_attempt=scroll_attempt, budget=budget, report_observation=report_observation,
            recover_edges=recover_edges, timeout_seconds=timeout_seconds,
            presentation_scope=presentation_scope, coverage_trace=coverage_trace,
            publication_check=publication_check,
        )

    def display_rows(self):
        """Completed inventory rows only: no role, scope, grant or native baseline."""
        return self._checked_inventory(presenting=True)[2]
