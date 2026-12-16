"""E-only sweep for an already authorized native session; no task entry."""

from .pending_withdrawal_receipts import BatchGrid
from .seed_coverage import IncompleteBackpack
from .warehouse_native_apply import NativeSession
from .warehouse_pending import UnconfirmedGrid, queue_progress
from .warehouse_withdraw_session import WithdrawalSession
from .warehouse_scan.apply_provider import _ApplyScanProvider
from .warehouse_scan.native_collect import collect_native


class ApplyScanSession(NativeSession):
    """Keep sweep logic out of the stand-alone D source-and-Store adapter."""

    observe_batch_pending = WithdrawalSession.observe_batch_pending

    def _cleared_for_sweep(self, newer_than):
        for attempt in range(3):
            grids = []
            try:
                pending = self.grid(newer_than, allow_head=True, grids_out=grids)
            except UnconfirmedGrid as exc:
                rows = getattr(exc, "partial_rows", None)
                if (
                    not rows
                    or attempt == 2
                    or not self.ready()
                    or any(c.stack is not None for row in rows for c in row)
                ):
                    raise IncompleteBackpack("撤回后未确认待播区全空，未开始整仓扫描") from exc
                self.task.sleep(0.08)
                continue
            if grids != [(None,) * 12, (None,) * 12]:
                raise IncompleteBackpack("待播格仍有种子，未开始整仓扫描")
            return pending

    def sweep(self, newer_than, *, on_confirmed_grid=None, allow_head=False, require_empty=False):
        # Require a closed popup and a fully observable grid before any drag.
        if require_empty:
            # Independently prove all twelve after the last local withdrawal.
            # A carried neighbour expectation never authorizes a stock sweep.
            pending = self._cleared_for_sweep(newer_than)
        else:
            pending = (
                self.grid(newer_than, on_confirmed_grid=on_confirmed_grid, allow_head=True)
                if allow_head
                else self.grid(newer_than, on_confirmed_grid=on_confirmed_grid)
            )
        default = getattr(self.request.intent, "operation_mode", None) in ("default", "clear")
        on_arrivals = (
            getattr(self, "on_scan_arrivals", None)
            if (
                require_empty
                and getattr(self.request.intent, "operation_mode", None) == "default"
                and getattr(self.request.intent, "allow_scan_end_extra", False) is True
            )
            else None
        )
        fresh = _ApplyScanProvider(
            self.request.role, clock=self.clock,
            post_clear=require_empty and default,
            allow_scan_end_extra=callable(on_arrivals),
        )
        from ok import Logger

        log = Logger.get_logger(__name__)
        collect_native(
            self.task,
            fresh,
            recognize_digits=self.port.recognize,
            client=self.port.client,
            capture_timed=self.port.capture,
            input_layer=self.port.mouse,
            binding_current=self.ready,
            confirm_role=self.verify_role,
            recover_edges=default,
            scan_permitted=self.authorized if default else None,
            wait=getattr(self.port, "wait", self.task.sleep),
            report_observation=lambda counts: log.info(f"warehouse_apply_scan_page {counts}"),
            report_motion=log.info,
        )
        snapshot, result, role = fresh.sealed_snapshot()
        if (
            snapshot[0] != self.scope.binding
            or result.scope != self.scope.binding
            or role != self.request.role
            or result.frame_number <= newer_than
            or not self.ready()
        ):
            raise IncompleteBackpack("复扫时窗口或角色发生变化")
        if callable(on_arrivals) and any(result.pending):
            # Only the combined flow has proved all-empty BEFORE this sweep.
            # The provider is read-only. Never count this arrival as inventory.
            log.info(f"warehouse_scan_arrivals count={sum(bool(s) for s in result.pending)}")
            cleared = on_arrivals(self, result)
            if (
                cleared.scope != result.scope
                or cleared.frame_number <= result.frame_number
                or cleared.stock != result.stock
                or not self.ready()
            ):
                raise IncompleteBackpack("扫仓后新增占位复核未通过")
            result = cleared
        if pending != result.pending and not (allow_head and queue_progress(pending, result.pending)):
            raise IncompleteBackpack("复扫时角色、仓库或待播格发生变化")
        self.last_readback = result
        return result

    def scan_cleared_batch_stock(self, last):
        """One sweep. Only an independently approved combined job may clear new arrivals."""
        if (
            not isinstance(last, BatchGrid)
            or last.scope != self.scope.binding
            or last.role != self.request.role
            or not self.ready()
            or type(last.frame_number) is not int
            or last.frame_number <= 0
            or last.pending != (None,) * 12
        ):
            raise IncompleteBackpack("Batch pending cells not confirmed clear")
        final = self.sweep(last.frame_number, require_empty=True)
        if (
            final.scope != last.scope
            or final.frame_number <= last.frame_number
            or final.pending != last.pending
            or not self.ready()
        ):
            raise IncompleteBackpack("Batch inventory scope, frames or pending grid changed")
        return final, self.request.role
