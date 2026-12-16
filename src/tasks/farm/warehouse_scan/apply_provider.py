"""Private after-clear scan custody. Nothing here dispatches game input."""

from time import perf_counter

from ..seed_categories import OFFICIAL_TO_PLANNER
from ..seed_coverage import IncompleteBackpack
from ..warehouse_apply_preflight import sealed_baseline
from ..warehouse_pending import CENTERS, PendingCell, UnconfirmedGrid, confirm_pending_grid, queue_progress
from ..warehouse_role import valid_role_tag
from .preview_provider import _WarehouseScanCustody
from .window_preview import SCAN_LIMIT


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



class _ApplyScanProvider(_WarehouseScanCustody):
    """Seal only this operation's native scan and new pending-grid reads."""

    def __init__(self, expected_role, *, clock=perf_counter, post_clear=False, allow_scan_end_extra=False):
        if not valid_role_tag(expected_role):
            raise IncompleteBackpack("仓库角色未绑定")
        super().__init__(clock=clock)
        self._expected_role = expected_role
        self._cleared_role = expected_role if post_clear is True else None
        self._allow_scan_end_extra = allow_scan_end_extra is True and self._cleared_role is not None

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

    def collect(
        self, device, *, current_scope, capture_timed, reader, scroll_attempt,
        budget=22, report_observation=None, pending_pair=None, role_result=None,
        recover_edges=False, timeout_seconds=SCAN_LIMIT, presentation_scope=None,
        coverage_trace=None, publication_check=None,
    ):
        if presentation_scope is not None or not callable(pending_pair) or not callable(role_result):
            raise IncompleteBackpack("完整的待播格和库存尚未确认")

        def seal(ticket, lab, inventory, terminal, scan_reader, capture):
            try:
                if self.cleared_role is None:
                    first, last = pending_pair(capture)
                else:
                    first, last = self._cleared_pair(
                        ticket, lab, inventory, terminal, scan_reader, capture, pending_pair, role_result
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
            except UnconfirmedGrid as exc:
                raise IncompleteBackpack("完整的待播格和库存尚未确认") from exc
            if self.cleared_role is not None and any(baseline.pending) and not self._allow_scan_end_extra:
                raise IncompleteBackpack("撤回后待播区仍有种子")
            role = role_result()
            if role != self._expected_role:
                raise IncompleteBackpack("复扫时窗口或角色发生变化")
            return baseline, role

        # No presentation_scope: exercise strict terminal-tail coverage, not
        # the display-only suffix exception, on the exact same scanner.
        return self._collect(
            device, current_scope=current_scope, capture_timed=capture_timed, reader=reader,
            scroll_attempt=scroll_attempt, budget=budget, report_observation=report_observation,
            recover_edges=recover_edges, timeout_seconds=timeout_seconds, presentation_scope=None,
            coverage_trace=coverage_trace, publication_check=publication_check, finalizer=seal,
        )

    def sealed_snapshot(self):
        inventory = self._checked_inventory(presenting=False)
        with self._lock:
            if inventory is not self._inventory or self._sealed is None:
                raise IncompleteBackpack("完整的待播格和库存尚未确认")
            baseline, role = self._sealed
            return inventory, baseline, role
