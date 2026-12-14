"""Task-to-panel handoff; neither starts a task nor sends game input."""

import contextlib
from threading import Lock
from time import perf_counter

from ..seed_categories import OFFICIAL_TO_PLANNER
from ..seed_coverage import IncompleteBackpack
from ..warehouse_apply_preflight import sealed_baseline
from ..warehouse_pending import CENTERS, PendingCell, UnconfirmedGrid, confirm_pending_grid, queue_progress
from ..warehouse_role import valid_role_tag
from .bound_capture import FrameBoundary, collect_frame_bound
from .window_preview import SCAN_LIMIT, LocalWindowPreview


def _single_empty_gap(exc):
    """Only a missing marker, never a changing or occupied queue."""
    rows = getattr(exc, "partial_rows", None)
    if (
        not isinstance(rows, tuple)
        or len(rows) != 2
        or getattr(exc, "motion_rows", None) is not None
        or any(word in str(exc) for word in ("数量", "数字", "星级", "冲突"))
    ):
        return False
    slots = set(range(1, len(CENTERS) + 1))
    missing = set()
    for row in rows:
        if not isinstance(row, tuple) or any(
            not isinstance(c, PendingCell) or type(c.slot) is not int or c.slot not in slots or c.stack is not None
            for c in row
        ):
            return False
        seen = {c.slot for c in row}
        if len(seen) != len(row):
            return False
        missing.update(slots - seen)
    return len(missing) == 1


class WarehousePreviewProvider:
    """Publish only a completed scan; invalidating cancels the pending publication."""

    def __init__(self, *, clock=perf_counter, cleared_role=None, allow_scan_end_extra=False):
        self._allow_scan_end_extra = allow_scan_end_extra is True and cleared_role is not None
        self._cleared_role = cleared_role
        self._clock = clock
        self._lock = Lock()
        self._running = self._generation = self._ready = self._inventory = self._baseline = self._role = None
        self._presentation_only = False

    @property
    def cleared_role(self):
        return self._cleared_role

    def _cleared_pair(self, ticket, lab, inventory, terminal, reader, capture, pending_pair, role_result):
        """One passive retry only for a verified post-clear scan. Never re-scan."""
        scope, stamp, ordered = inventory
        frames = []
        if not valid_role_tag(self.cleared_role) or not callable(role_result):
            raise IncompleteBackpack("撤回后角色未绑定")

        def take():
            with self._lock:
                if self._generation is not ticket:
                    raise IncompleteBackpack("当前仓库扫描已取消")
            frame = capture()
            frames.append(frame)
            return frame

        def verify_pair(fence, check_stock):
            if (
                len(frames) != 2
                or role_result() != self.cleared_role
                or any(f.scope.binding is not scope for f in frames)
                or not fence < frames[0].stamp < frames[1].stamp <= self._clock()
                or self._clock() - frames[0].stamp > 4
                or lab.current_inventory() != inventory
            ):
                raise IncompleteBackpack("待播复核时原仓库、角色或帧已改变")
            if check_stock:
                # Compare these same frozen frames to the original terminal
                # suffix, not a second inventory or a refreshed snapshot time.
                for f in frames:
                    cards = tuple(reader.decode_confirmed(f.snapshot))
                    stock = tuple((OFFICIAL_TO_PLANNER.get(c.icon), c.tier, c.quantity) for c in cards)
                    if (
                        not cards
                        or len(cards) != len(terminal)
                        or stock != ordered[-len(cards) :]
                        or any(abs(a.x - b.x) > 5 for a, b in zip(cards, terminal, strict=False))
                    ):
                        raise IncompleteBackpack("待播补读时末页库存不一致")

        def grids(pair):
            if len(pair) != 2 or any(r[0] is not scope or r[1] != f.stamp for r, f in zip(pair, frames, strict=False)):
                raise IncompleteBackpack("待播读数不属于当前采集帧")
            return tuple(confirm_pending_grid(r[2], r[2]) for r in pair)

        try:
            pair = pending_pair(take)
        except UnconfirmedGrid as exc:
            if not _single_empty_gap(exc):
                raise
            verify_pair(stamp, True)
            stamp = frames[-1].stamp
            frames.clear()
            pair = pending_pair(take)
            verify_pair(stamp, True)
        else:
            verify_pair(stamp, False)
            if self._allow_scan_end_extra:
                a, b = grids(pair)
                if any(a) or any(b):
                    verify_pair(stamp, True)
                    if a != b:
                        # The sealing rule stays exact. Take at most one newer
                        # pair for an actively consumed queue, never synthesize it.
                        if not queue_progress(a, b):
                            raise IncompleteBackpack("扫仓末尾新增占位身份未确认")
                        stamp = frames[-1].stamp
                        frames.clear()
                        pair = pending_pair(take)
                        verify_pair(stamp, True)
                        if not all(queue_progress(a, g) and queue_progress(b, g) for g in grids(pair)):
                            raise IncompleteBackpack("扫仓末尾待播变动超出范围")
        grids(pair)
        return pair

    def invalidate(self):
        with self._lock:
            self._generation = self._ready = self._inventory = self._baseline = self._role = None
            self._presentation_only = False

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
    ):
        """Call from the queued scanner task, not from the Qt button.

        scroll_attempt supplies measured movement and the exact final frame.
        The same wrapper can be injected with a replay, but no replay is
        installed in the actual game task.
        """
        ticket = object()
        with self._lock:
            if self._running is not None:
                raise IncompleteBackpack("种子仓库正在扫描")
            self._running = self._generation = ticket
            self._ready = self._inventory = self._baseline = self._role = None
            self._presentation_only = presentation_scope is not None
        try:
            lab = LocalWindowPreview(
                current_scope,
                self._clock,
                scan_limit=timeout_seconds,
                terminal_suffix=recover_edges,
                presentation_scope=presentation_scope,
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

            boundary = FrameBoundary(device, current_scope, capture_timed, reader.is_warehouse, decode)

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
            )
            inventory = lab.current_inventory()
            baseline = None
            if pending_pair is not None:
                try:
                    if self.cleared_role is None:
                        first, last = pending_pair(boundary.capture)
                    else:
                        first, last = self._cleared_pair(
                            ticket, lab, inventory, terminal, reader, boundary.capture, pending_pair, role_result
                        )
                    scope, stamp, ordered = inventory
                    baseline = sealed_baseline(
                        scope=scope,
                        ordered_inventory=ordered,
                        inventory_stamp=stamp,
                        read_first=first,
                        read_last=last,
                        now=self._clock(),
                    )
                    if self.cleared_role is not None and any(baseline.pending) and not self._allow_scan_end_extra:
                        raise IncompleteBackpack("撤回后待播区仍有种子")
                except UnconfirmedGrid:
                    # Stock remains previewable. An unknown cell can never be a target.
                    baseline = None
                lab.current_inventory()
            with self._lock:
                if self._generation is not ticket:
                    raise IncompleteBackpack("当前仓库扫描已取消")
                self._ready = lab
                self._inventory = inventory
                self._baseline = baseline
                self._role = role_result() if baseline and role_result else None
            return result
        finally:
            with self._lock:
                if self._running is ticket:
                    self._running = None

    def _checked_inventory(self, *, presenting=False):
        with self._lock:
            ready, inventory = self._ready, self._inventory
            if not presenting and self._presentation_only:
                raise IncompleteBackpack("只读扫描结果不能用于取放")
        if ready is None or inventory is None or not isinstance(inventory[0], tuple):
            raise IncompleteBackpack("没有同一仓库的当前原生库存")
        if ready.current_inventory(presenting=presenting) != inventory:
            raise IncompleteBackpack("库存快照已变化")
        with self._lock:
            if self._ready is not ready or self._inventory is not inventory:
                raise IncompleteBackpack("库存快照已变化")
        return inventory

    def current_native_inventory(self):
        """A write/session baseline still requires the active owner job."""
        return self._checked_inventory()

    def display_rows(self):
        """Completed inventory rows only: no role, scope, grant or native baseline."""
        return self._checked_inventory(presenting=True)[2]

    def preview(self, preset, *, priority=()):
        with self._lock:
            ready = self._ready
        if ready is None:
            raise IncompleteBackpack("没有完成的当前扫描")
        plan = ready.preview(preset, priority=priority, presenting=True)
        with self._lock:
            if self._ready is not ready:
                raise IncompleteBackpack("当前预览已改变")
        return plan

    def replacement(self, preset, *, priority=()):
        from ..pending_replacement import preview_replacement

        inventory = self._checked_inventory(presenting=True)
        with self._lock:
            baseline = self._baseline
            if inventory is not self._inventory or baseline is None:
                raise IncompleteBackpack("完整的待播格和库存尚未确认")
        result = preview_replacement(baseline, preset, priority=priority)
        if self._checked_inventory(presenting=True) is not inventory:
            raise IncompleteBackpack("\u5f85\u64ad\u683c\u7684\u5e93\u5b58\u5df2\u53d8\u5316")
        return result

    def sealed_snapshot(self):
        inventory = self.current_native_inventory()
        with self._lock:
            if inventory is not self._inventory or self._baseline is None:
                raise IncompleteBackpack("完整的待播格和库存尚未确认")
            return inventory, self._baseline, self._role

    def owns_snapshot(self, inventory):
        # A long-running authorized sweep may outlive the display TTL. It must
        # still own this generation and re-read every row before any commit.
        with self._lock:
            return not self._presentation_only and inventory is not None and self._inventory is inventory
