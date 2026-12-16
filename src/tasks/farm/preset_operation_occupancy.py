"""Isolate verified new-occupant withdrawal from replacement planning."""

from dataclasses import dataclass

from .pending_batch_native import _read_removed_tail, _same_target, dispatch_confirmed_minus
from .pending_minus_readonly import bridge_pending_minus
from .pending_replacement import BatchGrid
from .pending_replacement_flow import Returned
from .preset_operation_grant import MAX_REFILL_EXTRAS, _valid_extra_limit
from .refill_target_occupancy import RefillTargetArrival, observed_refill_target, refill_target_clear_mode
from .seed_coverage import IncompleteBackpack
from .warehouse_native_apply import NativeSession, WithdrawalBeforeFence
from .warehouse_pending import (
    PendingCell,
    UnconfirmedGrid,
    confirm_pending_grid,
    head_count_only,
    observed_tail_arrival,
    queue_progress,
    same_pending_cells,
)
from .warehouse_store_readback import OneStackObservation

def _post_store_occupant(owner, permitted, receipt, stock, pending, extra, *, claim, record):
    # The store session stays committed forever. This second session is for
    # the explicitly authorized, independently claimed minus only.
    slot, item = extra
    if not permitted() or pending[slot - 1] != item or slot == receipt.target_slot:
        return None
    cleanup = NativeSession(owner.task, owner.port, owner.request, permitted, clock=owner.clock)
    grids = []
    last = cleanup.grid(receipt.frame_number, allow_head=True, grids_out=grids)
    if (
        len(grids) != 2
        or grids[-1] != last
        or not cleanup.ready()
        or not all(head_count_only(pending, g) and g[slot - 1] == item for g in grids)
    ):
        return None
    assert cleanup.latest is not None  # The two verified grids came from this capture session.
    tick = round(cleanup.latest.stamp * 10_000_000)
    clean = (*pending[: slot - 1], None, *pending[slot:])
    baseline = OneStackObservation(owner.last_readback.scope, receipt.frame_number, stock, clean)
    cleanup.confirmed_extra = slot, last, tick
    return withdraw_refill_extra(
        cleanup, baseline, claim=claim, record=record, after_store=extra, credited=receipt.target_slot
    )


def _read_middle_clear(session, grid, slot, credited, fence):
    """Verify a dispatched middle minus. Never infer a debit from a moving queue."""
    hole = (*grid[: slot - 1], None, *grid[slot:])

    def compact(row):
        return tuple(s for s in row if s is not None) + (None,) * row.count(None)

    packed = compact(hole)
    target = grid[credited - 1]

    def advanced(row):
        # Cumulative from the original grid minus the ONE new occupant.
        # Keep the actual credited stack. If natural planting alone could
        # also explain the missing extra, do not assume that the minus worked.
        return target in row and queue_progress(packed, row) and not queue_progress(grid, row)

    previous = None
    for attempt in range(2):
        pair, frames = [], []
        try:
            last = session.grid(fence, allow_head=True, grids_out=pair, frames_out=frames)
        except UnconfirmedGrid as exc:
            # During compaction the first frame can have a hole and the next
            # can have the ordered suffix shifted left. This proves nothing
            # until a NEW pair verifies the same progression without a gap.
            motion = getattr(exc, "motion_rows", None)
            if (
                attempt
                or not motion
                or len(motion) != 2
                or len(frames) != 2
                or not session.ready()
                or session.clock() - frames[0].stamp > 4
                or not fence < round(frames[0].stamp * 10_000_000) < round(frames[1].stamp * 10_000_000)
                or any(f.scope.binding is not session.scope.binding for f in frames)
            ):
                raise
            a, b = (confirm_pending_grid(row, row) for row in motion)
            if not (head_count_only(hole, a) and advanced(b) and queue_progress(compact(a), b)):
                raise
            previous = b
            fence = round(frames[-1].stamp * 10_000_000)
            continue
        if (
            len(pair) == 2
            and last == pair[-1]
            and session.ready()
            and queue_progress(*pair)
            and (
                (previous is None and any(all(head_count_only(want, g) for g in pair) for want in (hole, packed)))
                or all(advanced(g) and (previous is None or queue_progress(previous, g)) for g in pair)
            )
        ):
            return last, round(session.latest.stamp * 10_000_000)
        raise IncompleteBackpack("额外种子撤回后原队列未确认")


def _clear_scan_arrivals(session, observed, *, claim, record):
    """Only after independently proving all-empty, before any store in this job.

    Reuse the confirmed scan for planning only. Every actual source must
    still be resolved again against live cards, including inserted piles.
    """
    grant = session.request.intent
    if (
        grant.operation_mode != "default"
        or not grant.allow_scan_end_extra
        or not grant.allow_refill_extra
        or not _valid_extra_limit(grant)
        or session.committed
        or observed.scope != session.scope.binding
        or not session.ready()
    ):
        raise IncompleteBackpack("未授权清理扫仓新增占位")
    limit = 12 if getattr(grant, "refill_per_slot", False) is True else grant.extra_limit
    if sum(item is not None for item in observed.pending) > limit:
        raise IncompleteBackpack("扫仓时新增占位超过本轮清理上限，未点击")
    # No growing the set of eligible arrivals here. Reconfirm the live tail
    # of this precise queue; permit one extra passive pair for head motion.
    current = observed
    for _ in range(limit + 1):
        if not any(current.pending):
            break
        rows = []
        grid = session.grid(current.frame_number, allow_head=True, grids_out=rows)
        if (
            len(rows) != 2
            or rows[-1] != grid
            or not queue_progress(*rows)
            or not all(queue_progress(current.pending, row) for row in rows)
        ):
            raise IncompleteBackpack("扫仓新增占位前移未确认，未再点击")
        tick = round(session.latest.stamp * 10_000_000)
        if not any(grid):
            current = OneStackObservation(current.scope, tick, current.stock, grid)
            break
        slot = max(i for i, item in enumerate(grid, 1) if item is not None)
        if rows[0][slot - 1] != grid[slot - 1]:
            current = OneStackObservation(current.scope, tick, current.stock, grid)
            continue
        session.confirmed_extra = slot, grid, tick
        try:
            current = withdraw_refill_extra(session, current, claim=claim, record=record, scan_arrival=True)
        except Exception as exc:
            raise IncompleteBackpack("扫仓新增占位清理未确认，未补点") from exc
        if current is None:
            raise IncompleteBackpack("扫仓新增占位未能重新定位，未点击")
    # A tail readback may have inferred missing neighbours. Require two
    # actual empty grids before admitting the plan, never a second sweep.
    if any(current.pending):
        raise IncompleteBackpack("扫仓新增占位仍在变化，未补点")
    pending = session._cleared_for_sweep(current.frame_number)
    tick = round(session.latest.stamp * 10_000_000)
    return OneStackObservation(current.scope, tick, observed.stock, pending)


@dataclass(frozen=True)
class _ExtraClear(Returned):
    # A compacted middle row can prove a removal but NOT that this position
    # was observed empty. Only the explicit two-frame tail receipt can do so.
    empty_pair: bool


def _extra_block(intent, cleared, receipts, before, slot, item, event):
    limit = getattr(intent, "extra_limit", 1)
    per_slot = getattr(intent, "refill_per_slot", False) is True
    used = sum(r.slot == slot for r in cleared) if per_slot else len(cleared)
    if used >= limit:
        return (
            f"待播第 {slot} 格已达 {limit} 次额外清理上限，未再点击。"
            if per_slot
            else "已达本轮额外清理上限，未再点击。"
        )
    previous = next((r for r in reversed(cleared) if r.slot == slot and r.item.seed == item.seed), None)
    paid = [r for r in receipts if r.item.seed == item.seed]
    target_only = isinstance(event, RefillTargetArrival)
    if target_only and paid:
        return "待存格新增种子与本轮已存入种子同品同星，未点击。"
    if previous is None and not paid:
        return ""
    # Retain the earlier agreement for old grants. 'event' is the live
    # same-scope four-frame tail witness, not an estimate of queue motion.
    fresh = (
        limit == MAX_REFILL_EXTRAS
        and _valid_extra_limit(intent)
        and event is not None
        and event[0] == slot
        and before.frame_number < event[2]
        and (observed_refill_target(before.pending, event[1], slot) if target_only
             else observed_tail_arrival(before.pending, event[1], counts_may_change=per_slot) == slot)
        and event[1][slot - 1] == item
    )
    if previous and not (
        fresh
        and isinstance(previous, _ExtraClear)
        and previous.empty_pair
        and 0 < previous.frame <= before.frame_number
    ):
        return "同格同星占位未证实先清空再出现，未重复点击。"
    if paid:
        # Do not remove a moved credit, even if its old position now looks empty.
        # Its original cell must still be uniquely identifiable in the old row.
        indices = [i for i, v in enumerate(before.pending, 1) if v and v.seed == item.seed]
        if not (fresh and len(paid) == 1 and indices == [paid[0].target_slot] and paid[0].target_slot < slot):
            return "新增种子与已存入种子无法区分，未点击。"
    return ""


def _read_refill_target_clear(session, before, slot, fence):
    """One dispatched minus; newer pending observations only, never a stock sweep."""
    deadline = session.clock() + 12
    target_seed = before[slot - 1].seed
    absent = False
    compacted = None

    def keeps_compact_prefix(old, new):
        retained = tuple(s for s in old if s is not None)
        pad = (None,) * (12 - len(retained))
        return same_pending_cells(retained + pad, new[:len(retained)] + pad)

    for attempt in range(2):
        frames, rows = [], []
        animation = False
        try:
            last = session.grid(fence, allow_head=True, frames_out=frames, grids_out=rows, withdrawal_read=True)
        except WithdrawalBeforeFence:
            if attempt or not session.ready() or session.clock() + .12 >= deadline:
                raise
            session.task.sleep(.12)
            continue
        except UnconfirmedGrid as exc:
            motion = getattr(exc, "motion_rows", None)
            if attempt or rows or not motion or len(motion) != 2:
                raise
            # Both underlying observations must be complete; unknown slots
            # or a guessed compacted row never establish a cleanup receipt.
            rows = [confirm_pending_grid(r, r) for r in motion]
            last = rows[-1]
            animation = True
        now = session.clock()
        if (
            len(rows) != 2 or len(frames) != 2 or rows[-1] != last
            or not session.ready() or session.committed
            or any(f.scope.binding is not session.scope.binding for f in frames)
            or not fence < round(frames[0].stamp * 10_000_000) < round(frames[1].stamp * 10_000_000)
            or not 0 <= now - frames[-1].stamp <= 4 or frames[-1].stamp - frames[0].stamp > 4 or now > deadline
        ):
            raise IncompleteBackpack("待存格清理的原生读回未确认，未补点")
        for row in rows:
            matches = [i for i, item in enumerate(row, 1) if item is not None and item.seed == target_seed]
            if matches != [] and (absent or matches != [slot]):
                raise IncompleteBackpack("待存格原种疑似移位或再次出现，未补点")
            if not matches:
                absent = True
        modes = tuple(refill_target_clear_mode(before, row, slot) for row in rows)
        if animation:
            if modes != ("empty", "compacted") or not keeps_compact_prefix(*rows):
                raise IncompleteBackpack("待存格清理前移未确认，未补点")
            # The mixed pair is not credit. Verify only its one-way,
            # same-identity compaction against two complete newer frames.
            compacted = last
        elif compacted is not None:
            if modes != ("compacted", "compacted") or not all(keeps_compact_prefix(compacted, row) for row in rows):
                raise IncompleteBackpack("待存格清理前移补读不一致，未补点")
            return last, round(frames[-1].stamp * 10_000_000), False
        elif modes[0] is not None and modes[0] == modes[-1]:
            return last, round(frames[-1].stamp * 10_000_000), modes[-1] == "empty"
        if attempt or now + .12 >= deadline:
            break
        fence = round(frames[-1].stamp * 10_000_000)
        session.task.sleep(.12)
    raise IncompleteBackpack("待存格已派发清理，结果未确认，未补点")


def withdraw_refill_extra(session, baseline, *, claim, record, after_store=None, credited=None, scan_arrival=False):
    """Withdraw exactly one authorized pending item. No retry after dispatch."""
    confirmed = getattr(session, "confirmed_extra", None)
    if not isinstance(confirmed, tuple) or len(confirmed) != 3:
        return None
    slot, grid, tick = confirmed
    target_only = isinstance(confirmed, RefillTargetArrival)
    if (
        session.committed
        or not session.ready()
        or session.latest is None
        or tick <= baseline.frame_number
        or round(session.latest.stamp * 10_000_000) != tick
        or baseline.scope != session.scope.binding
    ):
        return None
    if target_only:
        if (
            scan_arrival or after_store is not None or credited is not None
            or getattr(session.request.intent, "operation_mode", None) != "default"
            or getattr(session.request.intent, "refill_per_slot", False) is not True
            or not observed_refill_target(baseline.pending, grid, slot)
        ):
            return None
    elif scan_arrival:
        if (
            after_store is not None
            or credited is not None
            or not 1 <= slot <= 12
            or not grid[slot - 1]
            or any(grid[slot:])
            or not queue_progress(baseline.pending, grid)
        ):
            return None
    elif after_store is None:
        if (
            observed_tail_arrival(
                baseline.pending,
                grid,
                counts_may_change=getattr(session.request.intent, "refill_per_slot", False) is True,
            )
            != slot
        ):
            return None
    elif (
        after_store != (slot, grid[slot - 1])
        or baseline.pending[slot - 1] is not None
        or not any(grid[: slot - 1])
        or not head_count_only(baseline.pending, (*grid[: slot - 1], None, *grid[slot:]))
    ):
        return None
    protect = (
        not scan_arrival and after_store is None and any(s and s.seed == grid[slot - 1].seed for s in baseline.pending)
    )

    def same_target(image):
        if not _same_target(session, image, slot, grid[slot - 1]):
            return False
        if scan_arrival or protect:
            from .warehouse_pending import read_visible_pending

            row = read_visible_pending(image, session.reader, session.port.recognize, modal_boxes=())
            actual = confirm_pending_grid(row, row)
            # Audited pixels changed: recheck the separate original credited
            # stack in place at the bridge and again after the durable claim.
            if protect:
                # No provisional head change in this short click bridge: a
                # changed then restored count must not inherit an old proof.
                return actual == grid
            return actual[slot - 1] == grid[slot - 1] and queue_progress(grid, actual)
        if after_store is None:
            return True
        # On changed images guard the actual credit and a predecessor too,
        # both before the claim and again on the fresh post-claim frame.
        from .warehouse_pending import read_visible_pending

        assert credited is not None  # An after-store event carries its verified receipt slot.
        left = max(i for i in range(1, slot) if grid[i - 1])
        for i in {left, credited}:
            row = read_visible_pending(image, session.reader, session.port.recognize, modal_boxes=(), only_slot=i)
            if len(row) != 1 or row[0].slot != i or row[0].stack is None:
                return False
            if not head_count_only(grid, (*grid[: i - 1], row[0].stack, *grid[i:])):
                return False
        return True

    try:
        hit = bridge_pending_minus(
            session.take,
            session.latest,
            grid,
            slot,
            find_feature=session.task.find_feature,
            same_scope=lambda: session.scope.binding if session.ready() else None,
            clock=session.clock,
            wait=session.task.sleep,
            current_target=same_target,
        )
    except IncompleteBackpack:
        # No dispatch. A changing queue alone is not a failed withdrawal.
        return None
    if (
        hit is None
        or hit.binding is not session.scope.binding
        or round(hit.frame_stamp * 10_000_000) <= tick
        or hit.slot != slot
        or hit.grid != grid
        or hit.item != grid[slot - 1]
    ):
        return None
    fence = dispatch_confirmed_minus(
        session,
        hit,
        hit.slot,
        (lambda: claim(hit.slot)) if getattr(session.request.intent, "refill_per_slot", False) is True else claim,
        after_sleep=0.35,
        clock=session.clock,
        check_current=same_target if target_only or after_store is not None or scan_arrival or protect else None,
    )
    proof = BatchGrid(session.scope.binding, round(hit.frame_stamp * 10_000_000), hit.grid, session.request.role)
    middle = after_store is not None and any(grid[slot:])
    empty_pair = not middle
    if target_only:
        after, tick, empty_pair = _read_refill_target_clear(session, grid, slot, fence)
    elif middle:
        after, tick = _read_middle_clear(session, grid, slot, credited, fence)
    else:
        result, _ = _read_removed_tail(session, proof, hit.slot, fence)
        after, tick = result.pending, result.frame_number
    # The new vacancy is the only receipt for this minus. Do not launch
    # a new traversal or assume the item was credited to any particular stack.
    record(_ExtraClear(hit.slot, hit.item, tick, empty_pair=empty_pair))
    return OneStackObservation(baseline.scope, tick, baseline.stock, after)
