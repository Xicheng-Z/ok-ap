"""Approved preset flow. No startup hooks, replay input or persistent inventory."""

from dataclasses import dataclass, replace
from time import perf_counter

import cv2

from . import warehouse_pending
from .category_plan import QUANTITY_LABELS, valid_seed_tier
from .pending_batch_native import (
    MAX_REFILL_EXTRAS,
    _claim,
    _read_removed_tail,
    _same_target,
    _valid_extra_limit,
    dispatch_confirmed_minus,
    execute_batch_withdrawal,
)
from .pending_minus_readonly import bridge_pending_minus
from .pending_replacement import BatchGrid, _batch_grid_key
from .pending_replacement_flow import ClearResult, RemovalNotSent, Returned
from .preset_fill import MAX_AUTO_STORES, draft_from_preview, vacancy_candidates
from .quantity_input import verified_input
from .seed_categories import OFFICIAL_TO_PLANNER
from .seed_coverage import IncompleteBackpack
from .seed_presets import Seed, Stack
from .seed_swipe_card_geometry import has_placeholder_gutter
from .warehouse_native_apply import NativeSession, StoreBeforeFence
from .warehouse_pending import (
    CENTERS,
    MAX_PLANTING_DRIFT,
    PendingCell,
    UnconfirmedGrid,
    confirm_pending_grid,
    head_count_only,
    observed_tail_arrival,
    queue_progress,
    read_stable_pending_pair,
    same_pending_cells,
)
from .warehouse_reader import WarehouseReader
from .warehouse_role import read_role
from .warehouse_scan.bound_capture import FrameBoundary
from .warehouse_scan.window_preview import WindowScope
from .warehouse_store_readback import OneStackObservation, StoreReceipt
from .warehouse_store_sequence import checked_store
from .warehouse_visible_source import STORE_PIXEL_TOLERANCE, near_pixels

_STORE_COMPLETE_PROCESSING_SECONDS = 7


def inspect_for_approval(task, port):
    """Bind the offer to this role and the 12 pending cells, including an empty grid."""
    binding = port.binding
    scope = WindowScope(binding, "种子仓库")
    reader = WarehouseReader("assets/templates", task.ocr, port.recognize)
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
        boundary.capture,
        reader=reader,
        recognize=port.recognize,
        same_scope=lambda: scope.binding if current() else None,
        clock=perf_counter,
        wait=port.wait,
        observe_role=observe_role,
    )
    if not current() or not role:
        raise IncompleteBackpack("未确认同一角色，未操作待播格")
    grid = BatchGrid(binding, round(last[1] * 10_000_000), confirm_pending_grid(first[2], last[2]), role)
    _batch_grid_key(grid)
    return grid


@dataclass(frozen=True)
class Result:
    clear: ClearResult
    status: str
    receipts: tuple = ()
    draft: object = None
    inventory: object = None
    detail: str = ""
    skipped: tuple = ()
    occupied: int | None = None
    extra_cleared: int = 0


def _unique_slice(stock, rows):
    starts = [i for i in range(len(stock) - len(rows) + 1) if stock[i : i + len(rows)] == rows]
    if len(starts) != 1:
        raise IncompleteBackpack("当前卡片与全仓位置不能唯一对应")
    return starts[0]


class IncompleteReceiptStrip(IncompleteBackpack):
    """One visible card is unreadable; not an observed contradiction."""

    motion: str
    pending: tuple[Stack | None, ...]
    neighbor: int
    extra: tuple[int, Stack]
    candidates: dict[int, tuple[Stack | None, ...]]


def _strip(session, stock, frame=None, *, needed=None):
    # A local observation must never be published as a new whole-inventory scan.
    if frame is None:
        frame = session.latest
    cards = session.reader.decode_confirmed(frame.snapshot)
    if not cards or not session.ready() or frame.scope.binding is not session.scope.binding:
        raise IncompleteBackpack("来源卡行未确认")
    offset = 0
    if needed:
        from .warehouse_visible_source import matching_rows

        starts = matching_rows(stock, cards)
        if not starts:
            raise IncompleteBackpack("来源附近已读字段与库存冲突")
        if len(starts) != 1:
            raise IncompleteReceiptStrip("来源附近卡行位置无法唯一对应")
        start = starts[0]
        offset, end = min(needed), max(needed) + 1
        if not start <= offset < end <= start + len(cards):
            raise IncompleteReceiptStrip("必要的来源或邻卡未进入画面")
        cards = cards[offset - start : end - start]
        stock = stock[offset:end]
    rows = []
    for card in cards:
        kind = OFFICIAL_TO_PLANNER.get(card.icon)
        if kind is None or not valid_seed_tier(kind, card.tier) or type(card.quantity) is not int or card.quantity <= 0:
            # Missing fields cannot hide a conflicting quantity/identity.
            from .pending_replacement import stack_key

            def compatible(c, item):
                return (
                    (c.icon is None or OFFICIAL_TO_PLANNER.get(c.icon) == stack_key(item).split(":")[0])
                    and (c.tier is None or c.tier == item.seed.stars)
                    and (c.quantity is None or c.quantity == item.count)
                )

            if not any(
                all(compatible(c, stock[i + j]) for j, c in enumerate(cards))
                for i in range(len(stock) - len(cards) + 1)
            ):
                raise IncompleteBackpack("来源附近已读字段与库存冲突")
            missing = "/".join(
                name
                for name, value in (("品类", card.icon), ("星级", card.tier), ("数量", card.quantity))
                if value is None
            )
            raise IncompleteReceiptStrip(f"来源附近读数不全（横坐标 {card.x}，缺{missing or '有效字段'}）")
        rows.append(Stack(Seed(QUANTITY_LABELS[kind], card.tier), card.quantity))
    start = _unique_slice(stock, tuple(rows))
    return offset + start, tuple(rows), tuple(c.x for c in cards)


def _right_end_visible(snapshot, x, *, allow_placeholder):
    if abs(x - 1549) <= STORE_PIXEL_TOLERANCE:
        return True
    if not allow_placeholder or snapshot is None or snapshot.shape != (1080, 1920, 3):
        return False
    return has_placeholder_gutter(cv2.cvtColor(snapshot[930:1016, 259:1612], cv2.COLOR_BGR2GRAY), x - 259)


def _compatible_partial_grids(before, planned, rows):
    """Filter possible landings using partial facts, never manufacture a receipt."""
    if not isinstance(rows, tuple) or len(rows) != 2 or not any(len(row) < len(before) for row in rows):
        return {}
    for row in rows:
        if (
            not isinstance(row, tuple)
            or not row
            or any(
                not isinstance(c, PendingCell)
                or type(c.slot) is not int
                or not 1 <= c.slot <= len(before)
                or (c.stack is not None and not isinstance(c.stack, Stack))
                for c in row
            )
            or len({c.slot for c in row}) != len(row)
        ):
            return {}
    candidates = {}
    for j, cell in enumerate(before):
        if cell is not None:
            continue
        nominal = (*before[:j], planned, *before[j + 1 :])
        latest = nominal
        for row in rows:
            known = {c.slot: c.stack for c in row}
            observed = tuple(known.get(i, value) for i, value in enumerate(latest, 1))
            if not head_count_only(latest, observed) or not head_count_only(nominal, observed):
                break
            latest = observed
        else:
            candidates[j] = latest
    return candidates


def _credited_slot(before, planned, grid):
    """Strip the one new stack; check the old queue and ONE planting budget."""
    if len(grid) != len(before) or len(grid) != len(CENTERS) or any(s and s.seed == planned.seed for s in before):
        return None
    matches = [k for k, item in enumerate(grid) if item and item.seed == planned.seed]
    if len(matches) != 1:
        return None
    k = matches[0]
    remaining = (*grid[:k], None, *grid[k + 1 :])
    if not queue_progress(before, remaining):
        return None
    if before[k] is not None and (k != sum(x is not None for x in remaining) or any(x is None for x in remaining[:k])):
        return None
    if not head_count_only((*remaining[:k], planned, *remaining[k + 1 :]), grid):
        return None
    consumed = sum(s.count for s in before if s) + planned.count - sum(s.count for s in grid if s)
    return k if 0 <= consumed <= MAX_PLANTING_DRIFT else None


def _motion_witness(before, planned, rows):
    """Constrain one passive reread, never issue a receipt from conflicting rows."""
    if not isinstance(rows, tuple) or len(rows) != 2:
        return None
    try:
        a, b = (confirm_pending_grid(row, row) for row in rows)
    except UnconfirmedGrid:
        return None
    diff = [i for i, (x, y) in enumerate(zip(a, b, strict=False)) if x != y]
    if len(diff) != 1:
        return None
    k = diff[0]
    i, j = _credited_slot(before, planned, a), _credited_slot(before, planned, b)
    if a[k] is None and b[k] == planned and j == k:
        # Arrival in flight: never accept the reverse (an apparent disappearance).
        return b, "arrival", k + 1
    if (i is None) == (j is None):
        return None
    slot, valid, other = (i, a, b) if i is not None else (j, b, a)
    head = next(t for t, x in enumerate(valid) if x is not None)
    if k in (slot, head) or a[k] is None or b[k] is None or other[k].seed == planned.seed or valid[slot] != planned:
        return None
    # One established, non-head stack flickered. Pin the entire valid row
    # through the fresh pair, including the disputed stack at this position.
    return valid, "neighbor", k + 1


def _separate_extra(before, planned, grid):
    """One unrelated new stack in a second former vacancy; never infer its origin."""
    if len(before) != 12 or len(grid) != 12:
        return None
    added = [i for i, (a, b) in enumerate(zip(before, grid, strict=False)) if a is None and b is not None]
    if len(added) != 2 or sum(grid[i] == planned for i in added) != 1:
        return None
    j, k = added if grid[added[0]] == planned else added[::-1]
    extra = grid[k]
    clean = (*grid[:k], None, *grid[k + 1 :])
    if (
        extra.seed.name == planned.seed.name
        or any(x and x.seed == extra.seed for x in before)
        or not any(clean[:k])
        or _credited_slot(before, planned, clean) != j
        or not head_count_only(before, (*clean[:j], None, *clean[j + 1 :]))
    ):
        return None
    return (k + 1, extra), clean


def _arrival_during_credit(before, planned, rows):
    # Both frames must already show the actual target, only the extra differs.
    try:
        a, b = (confirm_pending_grid(row, row) for row in rows)
    except UnconfirmedGrid:
        return None
    for occupied, other in ((a, b), (b, a)):
        split = _separate_extra(before, planned, occupied)
        if split and split[1] == other:
            return split
    return None


def _neighbor_reconfirmed(prior, current, number):
    # queue_progress(prior,current) already proved prefix-only movement.
    # If the disputed stack has gone, or is now being planted, it cannot
    # independently corroborate the earlier disagreement.
    shift = sum(s is not None for s in prior) - sum(s is not None for s in current)
    index = number - 1 - shift
    return index > 0 and any(current[:index]) and current[index] == prior[number - 1]


def _verify_debit(
    before, source, previous, expected, remainder, strips, frames, *, allow_head, local_only, before_right_end
):
    i = before.stock.index(source)
    first, (start, rows, centers) = strips
    if first[:2] != (start, rows) or not near_pixels(first[2], centers):
        raise IncompleteBackpack("存入后两次读取的来源卡行不一致")
    if local_only and (start != 0 or rows != expected or not near_pixels(centers, previous[2])):
        raise IncompleteBackpack("存入后可见库存卡的位置或数量变化不符")
    if remainder:
        if (
            not start <= i < start + len(rows)
            or expected.count(remainder[0]) != 1
            or any(
                abs(xs[i - start] - previous[2][i - previous[0]]) > STORE_PIXEL_TOLERANCE for xs in (first[2], centers)
            )
        ):
            raise IncompleteBackpack("未确认来源余量")
    else:
        # A missing card alone is never evidence. Its neighbours must have
        # closed the gap, or the same measured edge must now show its neighbour.
        prev_start, old, old_x = previous

        def spans(a, n, j):
            return a <= j < a + n

        if i == 0:
            closed = (
                prev_start == start == 0
                and len(old) >= 2
                and old[1] == rows[0]
                and abs(old_x[0] - 356) <= STORE_PIXEL_TOLERANCE
                and abs(centers[0] - 356) <= STORE_PIXEL_TOLERANCE
            )
        elif i == len(before.stock) - 1:
            closed = (
                start + len(rows) == len(expected)
                and len(old) >= 2
                and old[-2] == rows[-1]
                and (abs(old_x[-1] - 1549) <= STORE_PIXEL_TOLERANCE or (allow_head and before_right_end))
                and all(
                    _right_end_visible(frame.snapshot, x, allow_placeholder=allow_head and before_right_end)
                    for frame, x in ((frames[0], first[2][-1]), (frames[1], centers[-1]))
                )
            )
        else:
            closed = (
                spans(prev_start, len(old), i - 1)
                and spans(prev_start, len(old), i + 1)
                and spans(start, len(rows), i - 1)
                and spans(start, len(rows), i)
            )
        if not closed or source in rows:
            raise IncompleteBackpack("整卡扣除后没有连续邻卡证据")


def _receipt_ignore_old_counts(before, planned, grids):
    """Project only old quantity badges; never project the newly credited cell."""
    if len(grids) != 2 or len(before) != len(CENTERS) or any(len(g) != len(CENTERS) for g in grids):
        return None
    if any(s and s.seed == planned.seed for s in before):
        return None
    added = [i for i, cell in enumerate(grids[-1]) if before[i] is None and cell is not None]
    if len(added) != 1:
        return None
    i = added[0]
    if any(g[i] != planned or not same_pending_cells(before, (*g[:i], None, *g[i + 1 :])) for g in grids):
        return None
    return (*before[:i], planned, *before[i + 1 :])


def _reconcile(
    session,
    before,
    source,
    amount,
    previous,
    fence,
    *,
    local_only=False,
    allow_head=False,
    before_right_end=False,
    prior_pending=None,
    prior_candidates=None,
    prior_neighbor=None,
    prior_extra=None,
    receipt_deadline=None,
):
    """Prove a local debit and the actual new slot without guessing unseen stock."""
    frames = []
    fence = max(fence, session.commit_tick)
    index = before.stock.index(source)
    needed = None
    if allow_head:
        needed = (
            (index,)
            if amount < source.count
            else tuple(k for k in (index - 1, index) if 0 <= k < len(before.stock) - 1)
        )
    grids = []
    options = {"allow_head": True, "grids_out": grids} if allow_head else {}
    if receipt_deadline is not None:
        if not allow_head or session.committed is not True:
            raise IncompleteBackpack("未派发存入，不能使用回执补读")
        options["store_receipt_read"] = True

    def timing_issue(now):
        if len(frames) != 2:
            return "pair_count"
        first, last = (f.stamp for f in frames)
        if receipt_deadline is None:
            return None if 0 <= now - first <= 4 else "legacy_first_age"
        if now > receipt_deadline:
            return "total_deadline"
        if not 0 < last - first <= 4:
            return "frame_gap"
        return "future_stamp" if now < last else None

    def in_time():
        return timing_issue(session.clock()) is None

    def require_receipt_time(stage):
        if receipt_deadline is None:
            return
        now = session.clock()
        issue = timing_issue(now)
        if issue is None:
            if not session.ready() or session.committed is not True:
                issue = "scope_or_authorization"
            elif not fence < round(frames[0].stamp * 10_000_000) < round(frames[1].stamp * 10_000_000):
                issue = "dispatch_fence"
            elif any(f.scope.binding is not session.scope.binding for f in frames):
                issue = "binding"
        if issue is not None:
            from ok import Logger

            Logger.get_logger(__name__).info(
                f"warehouse_apply_receipt_rejected reason={issue} stage={stage} "
                f"elapsed={now - session.commit_tick / 10_000_000:.2f}"
            )
            raise IncompleteBackpack("存入后双帧或库存读回超时、窗口变化，未重发")
        return now

    planned = Stack(source.seed, amount)
    ignore_old_counts = (
        allow_head
        and getattr(getattr(getattr(session, "request", None), "intent", None), "refill_per_slot", False) is True
        and session.committed is True
        and all(value is None for value in (prior_pending, prior_candidates, prior_neighbor, prior_extra))
    )

    def normalized(rows):
        if (
            not ignore_old_counts
            or len(frames) != 2
            or not session.ready()
            or not in_time()
            or not fence < round(frames[0].stamp * 10_000_000) < round(frames[1].stamp * 10_000_000)
            or any(f.scope.binding is not session.scope.binding for f in frames)
        ):
            return None
        return _receipt_ignore_old_counts(before.pending, planned, rows)

    def receipt_pair():
        try:
            current = session.grid(fence, frames_out=frames, **options)
        except UnconfirmedGrid as exc:
            motion = getattr(exc, "motion_rows", None)
            if not ignore_old_counts or not motion or len(motion) != 2 or grids:
                raise
            complete = [confirm_pending_grid(row, row) for row in motion]
            proof = normalized(complete)
            if proof is None:
                raise
            grids[:] = [proof, proof]
            return proof, complete[-1]
        proof = normalized(grids)
        if proof is None or grids[-1] != current:
            return current, current
        grids[:] = [proof, proof]
        return proof, current

    try:
        cells, actual = receipt_pair()
    except UnconfirmedGrid as exc:
        motion = getattr(exc, "motion_rows", None)
        if motion is not None:
            from ok import Logger

            log = Logger.get_logger(__name__)
        if (
            not allow_head
            or len(frames) != 2
            or not session.ready()
            or round(frames[0].stamp * 10_000_000) <= fence
            or frames[1].stamp <= frames[0].stamp
            or not in_time()
            or any(
                f.scope.binding is not session.scope.binding or session.verify_role(f.snapshot) is not True
                for f in frames
            )
        ):
            if motion is not None:
                log.info("warehouse_receipt_disputed stop=frame_or_scope")
            raise
        if motion is not None:
            if prior_pending is not None or prior_candidates is not None or session.committed is not True:
                raise
            witness = _motion_witness(before.pending, Stack(source.seed, amount), motion)
            extra = None
            if witness is None and getattr(session, "allow_extra", False) is True:
                split = _arrival_during_credit(before.pending, Stack(source.seed, amount), motion)
                if split:
                    extra, base = split
                    witness = base, "possible_extra", extra[0]
            if witness is None:

                def label(s):
                    return "empty" if s is None else ("target" if s.seed == source.seed else "other")

                # Only structural facts, no screen data, account or inventory.
                for left, right in zip(*motion, strict=False):
                    if left != right:
                        old = before.pending[left.slot - 1]
                        log.info(
                            f"warehouse_receipt_disputed slot={left.slot} prior={label(old)} "
                            f"frames={label(left.stack)}/{label(right.stack)} stop=conflict"
                        )
                raise
            anchor, mode, number = witness
        else:
            candidates = _compatible_partial_grids(
                before.pending, Stack(source.seed, amount), getattr(exc, "partial_rows", None)
            )
            if not candidates:
                raise
        i = before.stock.index(source)
        rest = (Stack(source.seed, source.count - amount),) if source.count > amount else ()
        expected = before.stock[:i] + rest + before.stock[i + 1 :]
        strips = []
        for f in frames:
            try:
                strips.append(_strip(session, expected, f, needed=needed))
            except IncompleteReceiptStrip:
                if motion is not None:
                    raise IncompleteBackpack("待播变化时来源扣减未读清，未重发") from exc
                pass  # A gap is allowed, but a known contradiction still propagates.
        if motion is not None:
            _verify_debit(
                before,
                source,
                previous,
                expected,
                rest,
                strips,
                frames,
                allow_head=allow_head,
                local_only=local_only,
                before_right_end=before_right_end,
            )
        elif len(strips) == 2 and (strips[0][:2] != strips[1][:2] or not near_pixels(strips[0][2], strips[1][2])):
            raise IncompleteBackpack("待播缺读期间来源发生变化") from exc
        require_receipt_time("partial")
        missing = IncompleteReceiptStrip(
            "待播格读数不全" if motion is None else f"待播格{number}两帧不一致，仅读取新画面复核"
        )
        if motion is not None:
            missing.motion = mode
            missing.pending = anchor
            if mode == "neighbor":
                missing.neighbor = number
            if extra is not None:
                missing.extra = extra
        else:
            missing.candidates = candidates
        raise missing from exc
    if len(frames) != 2 or not all(session.verify_role(f.snapshot) is True for f in frames):
        raise IncompleteBackpack("存入后的角色未确认")
    require_receipt_time("pending")
    tick = round(session.latest.stamp * 10_000_000)
    extra = None
    if (
        allow_head
        and getattr(session, "allow_extra", False) is True
        and len(grids) == 2
        and grids[-1] == cells
        and session.committed is True
    ):
        split = [_separate_extra(before.pending, planned, g) for g in grids]
        if any(split):
            if (
                not all(split)
                or split[0][0] != split[1][0]
                or not head_count_only(*grids)
                or (prior_extra is not None and split[0][0] != prior_extra)
                or (prior_pending is not None and prior_extra is None)
                or prior_candidates is not None
            ):
                raise IncompleteBackpack("额外新种子未稳定确认，未重发")
            extra = split[-1][0]
            grids = [s[1] for s in split]
            cells = grids[-1]
        if prior_extra is not None and not all(head_count_only(prior_pending, g) for g in grids):
            raise IncompleteBackpack("补读时原空格或新落位有变化")
    changed = [i for i, item in enumerate(cells) if item and item.seed == source.seed]
    if tick <= fence or len(changed) != 1 or any(s and s.seed == source.seed for s in before.pending):
        raise IncompleteBackpack("待播落位或数量未确认")
    j = changed[0]
    nominal = (*before.pending[:j], planned, *before.pending[j + 1 :])
    if not allow_head:
        if before.pending[j] is not None or cells != nominal:
            raise IncompleteBackpack("待播落位或数量未确认")
    else:
        if (
            len(grids) != 2
            or grids[-1] != cells
            or not queue_progress(*grids)
            or any(_credited_slot(before.pending, planned, g) is None for g in grids)
        ):
            raise IncompleteBackpack("待播落位或数量未确认")
    i = before.stock.index(source)
    remainder = (Stack(source.seed, source.count - amount),) if source.count > amount else ()
    expected = before.stock[:i] + remainder + before.stock[i + 1 :]
    if prior_candidates is not None and (
        j not in prior_candidates or not all(head_count_only(prior_candidates[j], g) for g in grids)
    ):
        raise IncompleteBackpack("补读结果与之前已辨认的待播格冲突")
    if prior_pending is not None and not all(queue_progress(prior_pending, g) for g in grids):
        raise IncompleteBackpack("补读时待播落位或数量变化")
    if prior_neighbor is not None and not all(_neighbor_reconfirmed(prior_pending, g, prior_neighbor) for g in grids):
        raise IncompleteBackpack("补读时未再次确认有争议的原待播格")
    strips = []
    missing = None
    for f in frames:
        try:
            strips.append(_strip(session, expected, f, needed=needed))
        except IncompleteReceiptStrip as exc:
            missing = exc  # Inspect the other frame for a definite conflict too.
    if missing is not None:
        require_receipt_time("missing_strip")
        missing.pending = actual
        raise missing
    _verify_debit(
        before,
        source,
        previous,
        expected,
        remainder,
        strips,
        frames,
        allow_head=allow_head,
        local_only=local_only,
        before_right_end=before_right_end,
    )
    if not session.ready():
        raise IncompleteBackpack("核对时窗口或授权变化")
    decided = require_receipt_time("post_debit")
    if decided is not None:
        age = decided - frames[-1].stamp
        if age > _STORE_COMPLETE_PROCESSING_SECONDS:
            # Both exact proofs were evaluated. Never turn an expired pair
            # into a receipt, but retain any evidence as a retry constraint.
            slow = IncompleteReceiptStrip("存入后最近一帧处理超时，仅读新画面")
            slow.pending = actual
            slow.motion = "last_frame_timeout"
            if extra is not None:
                slow.extra = extra
            raise slow
        if age > 4:
            from ok import Logger

            Logger.get_logger(__name__).info(f"warehouse_apply_receipt_complete_processing age={age:.2f}")
    if extra is not None:
        session.post_store_extra = extra
    return StoreReceipt(j + 1, planned, tick, cells[j].count if cells[j] != planned else None), expected, actual


def _reconcile_with_strip_retry(
    session, before, source, amount, previous, fence, *, allow_head=False, before_right_end=False
):
    """At most two passive groups for missing evidence; never re-send input."""
    options = {"allow_head": allow_head, "before_right_end": before_right_end}
    timed = allow_head and session.committed is True
    if timed:
        options["receipt_deadline"] = session.commit_tick / 10_000_000 + 12

    def may_reread(attempt):
        return (
            attempt == 0
            and allow_head
            and session.ready()
            and (not timed or (session.committed is True and session.clock() + 0.28 < options["receipt_deadline"]))
        )

    from ok import Logger

    log = Logger.get_logger(__name__)
    for attempt in range(2):
        try:
            return _reconcile(session, before, source, amount, previous, fence, **options)
        except StoreBeforeFence:
            if not timed or not may_reread(attempt):
                raise
            # A discarded pre-commit cache contains no evidence, positive or
            # contradictory. Leave the original dispatch/refresh fence in force.
            log.info("warehouse_apply_receipt_passive_reread reason=before_fence")
        except IncompleteReceiptStrip as exc:
            if not may_reread(attempt) or session.latest is None:
                raise
            fence = max(fence, round(session.latest.stamp * 10_000_000))
            candidates = getattr(exc, "candidates", None)
            reason = getattr(exc, "motion", None) or (
                "missing_pending_cells" if candidates is not None else "missing_card_fields"
            )
            log.info(f"warehouse_apply_receipt_passive_reread reason={reason} {exc}")
            options["prior_pending"] = getattr(exc, "pending", None)
            options["prior_candidates"] = candidates
            options["prior_neighbor"] = getattr(exc, "neighbor", None)
            options["prior_extra"] = getattr(exc, "extra", None)
        getattr(session.port, "wait", session.task.sleep)(0.28)
    raise IncompleteBackpack("存入读回没有有效证据，未重发")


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
        and observed_tail_arrival(before.pending, event[1], counts_may_change=per_slot) == slot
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


def withdraw_refill_extra(session, baseline, *, claim, record, after_store=None, credited=None, scan_arrival=False):
    """Withdraw exactly one authorized pending item. No retry after dispatch."""
    confirmed = getattr(session, "confirmed_extra", None)
    if not isinstance(confirmed, tuple) or len(confirmed) != 3:
        return None
    slot, grid, tick = confirmed
    if (
        session.committed
        or not session.ready()
        or session.latest is None
        or tick <= baseline.frame_number
        or round(session.latest.stamp * 10_000_000) != tick
        or baseline.scope != session.scope.binding
    ):
        return None
    if scan_arrival:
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
        check_current=same_target if after_store is not None or scan_arrival or protect else None,
    )
    proof = BatchGrid(session.scope.binding, round(hit.frame_stamp * 10_000_000), hit.grid, session.request.role)
    middle = after_store is not None and any(grid[slot:])
    if middle:
        after, tick = _read_middle_clear(session, grid, slot, credited, fence)
    else:
        result, _ = _read_removed_tail(session, proof, hit.slot, fence)
        after, tick = result.pending, result.frame_number
    # The new vacancy is the only receipt for this minus. Do not launch
    # a new traversal or assume the item was credited to any particular stack.
    record(_ExtraClear(hit.slot, hit.item, tick, empty_pair=not middle))
    return OneStackObservation(baseline.scope, tick, baseline.stock, after)


def _source_after_return(source, stock, returns):
    """The original request never grows. Only a fresh, unique larger pile can replace its source."""
    if not returns or stock.count(source) == 1:
        return source
    matches = [s for s in stock if s.seed == source.seed]
    if any(r.item.seed == source.seed for r in returns) and len(matches) == 1 and matches[0].count > source.count:
        return matches[0]
    return None


def _skip_partial_limit(rows, pending, witness):
    """A constraint on the next complete read, never a replacement grid."""
    from .warehouse_pending import PendingCell

    if not isinstance(rows, tuple) or len(rows) != 2 or None not in pending:
        return None
    head = next((i for i, item in enumerate(pending, 1) if item is not None), None)
    protected = {head, pending.index(None) + 1, witness}
    slots = set(range(1, len(CENTERS) + 1))
    missing = set()
    limit = pending
    for row in rows:
        if not isinstance(row, tuple) or any(
            not isinstance(c, PendingCell)
            or type(c.slot) is not int
            or c.slot not in slots
            or (c.stack is not None and not isinstance(c.stack, Stack))
            for c in row
        ):
            return None
        seen = {c.slot: c.stack for c in row}
        missing.update(slots - seen.keys())
        if len(seen) != len(row) or len(missing) > 1 or missing & protected:
            return None
        # No inferred shift through an unread cell. Only the visible head may
        # decrease, and its previous low remains binding on both new frames.
        known = tuple(seen.get(i, item) for i, item in enumerate(limit, 1))
        if not head_count_only(limit, known) or not head_count_only(pending, known):
            return None
        limit = known
    return limit if len(missing) == 1 else None


def _fresh_after_unsubmitted(session, before, controls, *, opened):
    """Re-read actual pending; never turn the skipped plan into a receipt."""
    from ok import Logger

    report = Logger.get_logger(__name__).info
    wait = getattr(session.port, "wait", session.task.sleep)
    fence = max(before.frame_number, round(session.clock() * 10_000_000))
    if before.scope != session.scope.binding:
        return None
    popup_seen = False
    for _ in range(2):
        observed = []
        for _ in range(2):
            wait(0.08)
            if session.committed or not session.ready():
                return None
            f = session.take()
            tick = round(f.stamp * 10_000_000)
            if (
                f.scope.binding is not session.scope.binding
                or tick <= fence
                or not 0 <= session.clock() - f.stamp <= 0.8
                or not session.reader.is_warehouse(f.snapshot)
                or not session.verify_role(f.snapshot)
                or not session.ready()
            ):
                report("warehouse_skip_unverified reason=scope_or_frame")
                return None
            fence = tick
            if opened and not controls.dismissal_restored(f.snapshot):
                popup_seen = True
                break  # Animation or persistent popup: re-read, never click it again.
            rows = warehouse_pending.read_visible_pending(
                f.snapshot, session.reader, session.port.recognize, modal_boxes=()
            )
            try:
                grid = confirm_pending_grid(rows, rows)
            except UnconfirmedGrid:
                grid = None
            observed.append((f.stamp, grid))
        if len(observed) != 2:
            continue
        (first_stamp, first), (last_stamp, last) = observed
        if (
            session.ready()
            and not session.committed
            and 0 < last_stamp - first_stamp <= 4
            and 0 <= session.clock() - last_stamp <= 4
            and first is not None
            and last is not None
            and (same_pending_cells(first, last) or queue_progress(first, last))
        ):
            return last, fence
    reason = "popup_not_proven_closed" if popup_seen else "fresh_vacancy_grid_unreadable"
    report(f"warehouse_skip_unverified reason={reason}")
    return None


def _skip_evidence(session, before, source, controls, *, fresh_start=False):
    """An unsubmitted move may be skipped only on an independently clear page."""
    if session.committed or not session.ready():
        return None
    if fresh_start and controls is not None and controls.dismiss_attempted:
        return None
    opened = controls is not None and controls.open_attempted
    if opened and not controls.dismiss_unsubmitted(session, source):
        return None
    if fresh_start:
        return _fresh_after_unsubmitted(session, before, controls, opened=opened)

    def clear_frames(frames, rechecking):
        if not opened and not rechecking:
            return True
        for f in frames:
            if not session.reader.is_warehouse(f.snapshot):
                return False
            if not opened:
                # An unlocated source may be off-screen. Verify the visible
                # stock still matches the previous scan at a unique offset.
                from .warehouse_visible_source import matching_rows

                cards = session.reader.decode_confirmed(f.snapshot)
                if not cards or len(matching_rows(before.stock, cards)) != 1:
                    return False
                continue
            position = before.stock.index(source)
            current = _strip(session, before.stock, f, needed=(position,))
            if current[1] != (source,) or abs(current[2][0] - session.reader.confirmed_x) > STORE_PIXEL_TOLERANCE:
                return False
            # OCR can miss the button. Also reject the actual popup surface.
            from .warehouse_store_dialog import _store_surface

            x = current[2][0]
            if _store_surface(f.snapshot[700:835, x - 155 : x + 155]).mean() > 0.45:
                return False
            labels = controls.ocr_boxes(f.snapshot[360:900, max(0, x - 285) : x + 285])
            if any("存入" in label for _, (label, _) in labels):
                return False
        return True

    fence = max(before.frame_number, round(session.clock() * 10_000_000))
    limit = before.pending
    for attempt in range(2):
        if session.committed or not session.ready():
            return None
        getattr(session.port, "wait", session.task.sleep)(0.08)
        frames, grids = [], []
        try:
            pending = session.grid(fence, allow_head=True, frames_out=frames, grids_out=grids)
            if not isinstance(pending, tuple):
                return None
        except UnconfirmedGrid as exc:
            # The pending reader currently reports conflicting digit votes
            # only in its diagnostic, not as a field in partial_rows.
            reason = getattr(controls, "last_check", "") or ""
            if (
                attempt
                or grids
                or "数量冲突" in str(exc)
                or getattr(exc, "motion_rows", None) is not None
                or any(s in reason for s in ("冲突", "已被占用", "角色", "失焦", "窗口", "过期", "位置变化", "不唯一"))
            ):
                return None
            limit = _skip_partial_limit(
                getattr(exc, "partial_rows", None), before.pending, getattr(controls, "_witness", None)
            )
            if limit is None:
                return None
            pending = None
        if (
            session.committed
            or not session.ready()
            or len(frames) != 2
            or session.scope.binding != before.scope
            or any(f.scope.binding is not session.scope.binding for f in frames)
            or not fence < round(frames[0].stamp * 10_000_000) < round(frames[1].stamp * 10_000_000)
            or not 0 <= session.clock() - frames[0].stamp <= 4
        ):
            return None
        rechecking = pending is None or attempt == 1
        if (
            (rechecking and not all(session.verify_role(f.snapshot) for f in frames))
            or not clear_frames(frames, rechecking)
            or session.committed
            or not session.ready()
        ):
            return None
        tick = round(frames[-1].stamp * 10_000_000)
        if pending is None:
            fence = max(tick, round(session.clock() * 10_000_000))
            continue
        if (
            len(grids) != 2
            or pending != grids[-1]
            or not queue_progress(*grids)
            or not all(queue_progress(before.pending, g) and queue_progress(limit, g) for g in grids)
        ):
            return None
        return pending, tick


def fill_cleared(clear, owner, permitted, *, claim_extra=None, prior_extra=()):
    """One full planning scan, then scoped source and grid readbacks per debit."""
    initial = owner.last_readback
    from .seed_inventory_display import InventoryDisplay

    inventory = InventoryDisplay.from_stock(initial.stock)
    draft = draft_from_preview(initial, clear.new_plan)
    receipts, extra_returns, skipped = [], list(prior_extra), []
    intent = owner.request.intent
    allow_head = getattr(intent, "operation_mode", None) == "default"
    top_up = allow_head and getattr(intent, "fill_vacancies", False) is True
    fresh_refill = allow_head and getattr(intent, "refill_per_slot", False) is True
    detail = ""

    def result(status):
        logged_clear = replace(clear, returned=clear.returned + tuple(extra_returns)) if extra_returns else clear
        count = sum(s is not None for s in pending) if top_up and status in ("verified", "verified_partial") else None
        return Result(
            logged_clear, status, tuple(receipts), draft, inventory, detail, tuple(skipped), count, len(extra_returns)
        )

    def new_occupant(slot, item, event=None):
        nonlocal detail
        detail = _extra_block(intent, extra_returns, receipts, before, slot, item, event)
        if detail:
            from ok import Logger

            Logger.get_logger(__name__).info(
                f"warehouse_extra_guard slot={slot} cleared={len(extra_returns)} sent=0 reason={detail}"
            )
        return not detail

    if draft.block or any(x is not None for x in initial.pending):
        return result("source_ambiguous")
    stock, pending, tick = initial.stock, initial.pending, initial.frame_number
    normal = draft.moves + draft.omitted if allow_head else draft.moves

    def ordered_moves():
        nonlocal draft
        yield from normal
        if top_up:
            for candidate in vacancy_candidates(
                initial.stock, draft, intent.preset, intent.priority, receipts=receipts
            ):
                draft = replace(draft, reserve=(*draft.reserve, candidate))
                yield candidate

    def record_skip(reason):
        nonlocal detail
        skipped.append((ordinal, reason))
        detail = ""
        from ok import Logger

        Logger.get_logger(__name__).info(f"warehouse_refill_skipped planned={ordinal + 1} reason={reason}")

    def skip(reason, controls=None):
        nonlocal pending, tick
        if not allow_head or not permitted() or session is None or session.committed:
            return False
        try:
            if not session.ready() and not session.restore_for_read():
                return False
            observed = _skip_evidence(session, before, source, controls, fresh_start=fresh_refill)
        except Exception:
            return False
        if observed is None:
            return False
        pending, tick = observed
        record_skip(reason)
        return True

    for ordinal, move in enumerate(ordered_moves()):
        recenter_available = True

        def claim_recenter():
            nonlocal recenter_available
            if not recenter_available or not permitted():
                return False
            recenter_available = False
            return True

        if not permitted():
            return result("scope_changed")
        if None not in pending or len(receipts) >= (MAX_AUTO_STORES if top_up else 12):
            return result("verified_partial")
        if not owner.ready():
            try:
                if not allow_head or not owner.restore_for_read():
                    return result("scope_changed")
            except Exception:
                return result("scope_changed")
        # Each move has a new one-use commit guard and fresh source association.
        source = _source_after_return(move.source, stock, extra_returns)
        duplicate = source is not None and any(s and s.seed == source.seed for s in pending)
        if duplicate and fresh_refill:
            record_skip("待播已有同品同星，避免合并，未打开来源")
            continue
        if source is None or stock.count(source) != 1 or duplicate:
            if top_up and ordinal >= len(normal):
                skipped.append((ordinal, "补格来源不可唯一确认"))
                continue
            return result("source_unverified")
        session = None
        try:
            skip_move = False
            while True:
                # A new confirmed occupant can arrive in the same cell after
                # the first one disappeared. Never reuse an old minus proof.
                session = NativeSession(owner.task, owner.port, owner.request, permitted, clock=owner.clock)
                session.allow_extra = allow_head and claim_extra is not None
                if allow_head and hasattr(session.reader, "recover_local_crops"):
                    session.reader.recover_local_crops = True
                before = OneStackObservation(initial.scope, tick, stock, pending)
                options = {"allow_head": True, "need_neighbors": move.amount == source.count} if allow_head else {}
                if fresh_refill:
                    options["claim_recenter"] = claim_recenter
                if extra_returns:
                    session.cleared_seeds = frozenset(r.item.seed for r in extra_returns)
                located = session.locate_vacant(before, source, pending.index(None) + 1, **options)
                if extra_returns and (confirmed_order := getattr(session, "confirmed_order", None)) is not None:
                    stock, source = confirmed_order
                    before = OneStackObservation(initial.scope, tick, stock, pending)
                if located:
                    break
                if getattr(session, "pending_unverified", False) is not True:
                    if not skip("未定位来源，未打开弹窗"):
                        return result("source_unverified")
                    skip_move = True
                    break
                event = getattr(session, "confirmed_extra", None)
                if not session.allow_extra or not isinstance(event, tuple):
                    return result("pending_before_store_unverified")
                slot, observed, _ = event
                if not new_occupant(slot, observed[slot - 1], event):
                    return result("extra_not_attempted")
                try:
                    recovered = withdraw_refill_extra(session, before, claim=claim_extra, record=extra_returns.append)
                except RemovalNotSent:
                    return result("remove_not_dispatched")
                except Exception:
                    return result("extra_withdraw_unverified")
                if recovered is None:
                    return result("pending_before_store_unverified")
                pending, tick = recovered.pending, recovered.frame_number
            if skip_move:
                continue

            if allow_head:
                assert session.prepared_pending is not None  # locate_vacant succeeded.
                pending = session.prepared_pending
                before = OneStackObservation(initial.scope, tick, stock, pending)
                # A normal seed of this grade can merge with an unrelated
                # arrival. Keep that slot untouched; no popup has been sent.
                if fresh_refill and any(s and s.seed == source.seed for s in pending):
                    if skip("待播已有同品同星，避免合并，未打开来源"):
                        continue
                    return result("source_unverified")
            needed = None
            if allow_head:
                i = stock.index(source)
                needed = (
                    (i,) if move.amount < source.count else tuple(k for k in (i - 1, i, i + 1) if 0 <= k < len(stock))
                )
            try:
                previous = _strip(session, stock, needed=needed)
            except IncompleteReceiptStrip:
                if not allow_head or not session.ready():
                    raise
                getattr(owner.port, "wait", owner.task.sleep)(0.12)
                try:
                    previous = _strip(session, stock, session.take(), needed=needed)
                except IncompleteReceiptStrip:
                    if skip("必要来源读数仍不全"):
                        continue
                    raise
            offset, rows, centers = previous
            if rows.count(source) != 1:
                return result("source_unverified")
            index = rows.index(source)
            if allow_head:
                session.reader.confirmed_x = centers[index]
            assert session.latest is not None  # _strip verified this frame.
            right_end = False
            if move.amount == source.count:
                if index == len(rows) - 1 and offset + len(rows) == len(stock):
                    right_end = _right_end_visible(session.latest.snapshot, centers[-1], allow_placeholder=allow_head)
                if (
                    (index == 0 and (offset or abs(centers[0] - 356) > STORE_PIXEL_TOLERANCE))
                    or (index == len(rows) - 1 and not right_end)
                    or len(rows) < 2
                ):
                    from ok import Logger

                    Logger.get_logger(__name__).info(
                        "warehouse_apply_source_edge_unverified side=%s source_x=%s",
                        "left" if index == 0 else "right",
                        centers[index],
                    )
                    if skip("整叠相邻卡未完整显示"):
                        continue
                    return result("source_edge_unverified")
            # Store has no slot selector. Use the most distant verified empty
            # cell as a visible precommit witness, never as an asserted receipt.
            witness = max(
                (j for j, cell in enumerate(pending, 1) if cell is None),
                key=lambda j: abs(round(CENTERS[j - 1][0] * 0.75) - centers[index]),
            )

            def readback(
                fence,
                *,
                session=session,
                before=before,
                source=source,
                move=move,
                previous=previous,
                right_end=right_end,
            ):
                # This callback runs only after store_once got a successful dispatch.
                try:
                    return _reconcile_with_strip_retry(
                        session,
                        before,
                        source,
                        move.amount,
                        previous,
                        fence,
                        allow_head=allow_head,
                        before_right_end=right_end,
                    )
                except UnconfirmedGrid as exc:
                    why = str(exc).removeprefix("未确认全部待播格，未撤回种子").lstrip("；")
                    raise IncompleteBackpack(
                        "存入指令已发送，结果未确认，未重发" + ("；" + why if why else "")
                    ) from exc

            controls = session.controls(locate=lambda *_, session=session: session.ready(), readback=readback)

            def commit(dialog, *, controls=controls, session=session):
                nonlocal stock, pending, tick, detail
                try:
                    proof = controls.store_once(dialog)
                except Exception as exc:
                    from ok import Logger

                    reason = str(exc) if isinstance(exc, IncompleteBackpack) else type(exc).__name__
                    Logger.get_logger(__name__).info(f"warehouse_apply_receipt_failed {reason}")
                    if isinstance(exc, IncompleteBackpack):
                        detail = reason
                    return "store_outcome_unknown" if session.committed else "precommit_unverified"
                if not proof:
                    return "store_outcome_unknown" if session.committed else "precommit_unverified"
                receipt, stock, pending = proof
                tick = receipt.frame_number
                receipts.append(receipt)
                return "stored_verified"

            observed = OneStackObservation(initial.scope, round(session.latest.stamp * 10_000_000), rows, pending)
            status = checked_store(
                controls,
                observed,
                source,
                witness,
                requested=move.amount,
                remaining_limit=move.amount,
                commit=commit,
                slot_is_witness=allow_head,
            )
            if status in ("amount_unverified", "dialog_unverified", "precommit_unverified"):
                from ok import Logger

                detail = controls.last_check or ""
                reason = controls.last_check or "no_matching_amount_proof"
                Logger.get_logger(__name__).info(
                    f"warehouse_apply_store_check status={status} requested={move.amount} "
                    f"source_count={source.count} reason={reason}"
                )
                if skip(reason, controls):
                    continue
            if status == "amount_unverified" and controls.no_caret_limit:
                return result("quantity_control_limited")
            if status != "stored_verified":
                return result(status)
            extra = getattr(session, "post_store_extra", None)
            if extra is not None:
                if not session.allow_extra or not new_occupant(*extra):
                    return result("extra_not_attempted")
                try:
                    recovered = _post_store_occupant(
                        owner,
                        permitted,
                        receipt=receipts[-1],
                        stock=stock,
                        pending=pending,
                        extra=extra,
                        claim=claim_extra,
                        record=extra_returns.append,
                    )
                except RemovalNotSent:
                    return result("remove_not_dispatched")
                except Exception:
                    return result("extra_withdraw_unverified")
                if recovered is None:
                    return result("extra_withdraw_unverified")
                pending, tick = recovered.pending, recovered.frame_number
        except Exception as exc:
            from ok import Logger

            reason = str(exc) if isinstance(exc, IncompleteBackpack) else type(exc).__name__
            Logger.get_logger(__name__).info(f"warehouse_apply_source_failed {reason}")
            return result("store_outcome_unknown" if session and session.committed else "source_unverified")
    return result(
        "verified_partial" if skipped or draft.preview.remaining_deficit or len(receipts) < len(normal) else "verified"
    )


REPLACEMENT_HOLD = "精确调量尚未通过实机验证。为避免撤空后填不回，已保留现有待播，未修改库存。"


def replacement_hold(preset, initial, executor=None):
    # The initial snapshot is immutable. An empty snapshot cannot later
    # authorize withdrawal: the scan must reconfirm all 12 cells are empty.
    return (
        preset is not None
        and any(item is not None for item in initial.pending)
        and verified_input(executor, initial) is None
    )


def run_approved(task, grant, *, active, journal_dir):
    if getattr(grant, "operation_mode", "regular") != "default" and replacement_hold(
        grant.preset, grant.initial, task.executor
    ):
        status = "replacement_quantity_unverified"
        return Result(ClearResult(status, attempts=0), status)
    extra_serial = 0
    per_slot_serial = {}
    prefill = []

    def claim_new_occupant(slot=None):
        nonlocal extra_serial
        if getattr(grant, "refill_per_slot", False) is True:
            if type(slot) is not int or not 1 <= slot <= 12:
                return False
            ordinal = per_slot_serial.get(slot, 0) + 1
            if not _claim(journal_dir, grant, slot, refill=True, ordinal=ordinal):
                return False
            per_slot_serial[slot] = ordinal
            return True
        extra_serial += 1
        return _claim(journal_dir, grant, refill=True, ordinal=extra_serial)

    def on_arrivals(session, observed):
        return _clear_scan_arrivals(session, observed, claim=claim_new_occupant, record=prefill.append)

    def after_clear(clear, session, permitted):
        extra = grant.allow_refill_extra is True and grant.operation_mode == "default"
        return fill_cleared(
            clear, session, permitted, prior_extra=prefill, claim_extra=claim_new_occupant if extra else None
        )

    outcome = execute_batch_withdrawal(
        task,
        grant,
        active=active,
        journal_dir=journal_dir,
        after_clear=after_clear if grant.preset is not None else None,
        **({"on_scan_arrivals": on_arrivals} if getattr(grant, "allow_scan_end_extra", False) is True else {}),
    )
    if isinstance(outcome, Result):
        result = outcome
    else:
        if prefill:
            outcome = replace(outcome, returned=outcome.returned + tuple(prefill))
        result = Result(outcome, outcome.status, inventory=outcome.inventory, extra_cleared=len(prefill))
    # Record settled counts only. Never use this local summary to resume a run.
    try:
        from ok import Logger

        Logger.get_logger(__name__).info(
            f"warehouse_refill_result status={result.status} returned={len(result.clear.returned)} "
            f"stored={len(result.receipts)} kinds={len({r.item.seed.name for r in result.receipts})} "
            f"scanned={int(result.inventory is not None)} occupied={result.occupied} extra_cleared={result.extra_cleared}"
        )
    except Exception:
        pass  # A logging failure must not hide a completed operation.
    return result


def describe_result(result):
    def label(stack):
        grade = f"{stack.seed.stars} 星" if stack.seed.stars else "无星"
        return f"{stack.seed.name} · {grade} × {stack.count}"

    count = len(result.receipts)
    unit = "格" if result.occupied == count or (result.occupied is None and count <= 12) else "笔"
    returned = result.clear.returned
    withdrawal_unit = "次" if len({row.slot for row in returned}) < len(returned) else "格"
    lines = [f"已确认撤回 {len(returned)} {withdrawal_unit}，已对账存入 {count} {unit}。"]
    if result.extra_cleared:
        lines.append(f"其中额外清理 {result.extra_cleared} 次；按格空或有序前移确认，不重扫库存。")
    reserve = getattr(result.draft, "reserve", ())
    supplements = {m.source.seed for m in reserve}
    if result.occupied is not None:
        lines.append(f"最后核对待播 {result.occupied}/12 格，共成功存入 {count} 笔。")
    for row in returned:
        observed = "撤回已确认" if isinstance(row, _ExtraClear) and not row.empty_pair else "已空"
        lines.append(f"撤回 · 第 {row.slot} 格{observed}（操作前：{label(row.item)}）")
    for receipt in result.receipts:
        left = receipt.pending_count
        detail = f"（核对时待播剩 {left} 颗）" if left is not None else ""
        prefix = "补格" if receipt.item.seed in supplements else "存入"
        if result.draft and prefix == "存入":
            parts = [c for c in result.draft.preview.source_cards if c.seed == receipt.item.seed]
            if len(parts) == 1 and parts[0].fallback:
                detail += f"（原选 {parts[0].primary} + 补位 {parts[0].fallback}）"
        lines.append(f"{prefix} · 第 {receipt.target_slot} 格   {label(receipt.item)}" + detail)
    missing = 0
    if result.draft is not None:
        plan = result.draft.preview
        requested = sum(n for _, n in plan.shortages) + sum(s.count for s in plan.selected)
        missing = requested - sum(r.item.count for r in result.receipts if r.item.seed not in supplements)
        lines.append(f"配额共 {requested} 颗，尚未对账 {missing} 颗，按库存及星级规则缺 {plan.remaining_deficit} 颗。")
        if plan.shortages:
            lines.append("补位前原选缺口  " + "、".join(f"{k} × {n}" for k, n in plan.shortages))
        normal = result.draft.moves + result.draft.omitted
        attempts = count + len(result.skipped)
        # Only report optional reserves actually reached or in doubt.
        moves = normal + reserve[: max(0, attempts - len(normal) + int(result.status == "store_outcome_unknown"))]
        for index, reason in result.skipped:
            move = moves[index]
            lines.append(f"跳过 · {label(Stack(move.source.seed, move.amount))}（{reason}，未提交）")
        for i, move in enumerate(moves[len(result.receipts) + len(result.skipped) :]):
            state = "结果未确认" if not i and result.status == "store_outcome_unknown" else "未执行"
            lines.append(f"{state} · {label(Stack(move.source.seed, move.amount))}")
    stops = {
        "replacement_quantity_unverified": REPLACEMENT_HOLD,
        "clear_and_stock_verified": "待播已清空，库存扫描完成。",
        "verified": "预设已完成，所有存入均已核对。",
        "verified_partial": "库存或空格不足，保留已确认的结果。",
        "quantity_control_limited": "未确认数字输入焦点，按钮无法核实目标数量。加减最多 3 次，MAX 必须与配额一致，本笔未提交。",
        "amount_unverified": "输入焦点或数量双帧核对未通过，未提交本笔。",
        "dialog_unverified": "数量弹窗与来源卡未同时确认，未提交本笔。",
        "source_ambiguous": "来源卡无法唯一确定，未存入。",
        "extra_not_attempted": "新增占位未点击。",
        "extra_withdraw_unverified": "新增占位清理未确认，已停止，请勿重复操作。",
        "pending_before_store_unverified": "已找到来源，但待播格复核未通过，未提交本笔。",
        "source_edge_unverified": "整叠来源所在的仓库边缘未核实，未提交本笔。",
        "source_unverified": "来源、窗口或待播状态已变化，未继续。",
        "precommit_unverified": "提交前的来源、空格或数量未通过检查。",
        "remove_not_dispatched": "未能确认当前格减号或鼠标位置，本格未点击。",
        "remove_outcome_unknown": "撤回结果未确认，请核对游戏，勿重复操作。",
        "store_outcome_unknown": "存入结果未确认，请核对游戏，勿重复操作。",
        "rescan_unverified": "待播区或整仓扫描未确认，未存入。",
    }
    if result.status == "rescan_unverified" and result.clear.detail:
        lines.insert(0, "扫描详情：" + result.clear.detail)
    reason = stops.get(result.status, f"已停止（{result.status}），未重试。")
    if result.status == "rescan_unverified" and "未开始整仓扫描" in result.clear.detail:
        reason = result.clear.detail + "。"
    if result.status == "remove_outcome_unknown" and result.clear.detail:
        reason = f"撤回结果未确认：{result.clear.detail}，未补点，请核对游戏。"
    if result.occupied == 12:
        reason = f"待播格已满，配额仍差 {missing} 颗。" if missing else "待播格已满，正常结束。"
    elif result.occupied is not None:
        end = "已达本轮存入上限" if count >= MAX_AUTO_STORES else "无更多可安全补入的种子"
        reason = f"待播 {result.occupied}/12 格，{end}。" + (f"配额仍差 {missing} 颗。" if missing else "预设已完成。")
    if result.skipped:
        reason += f" 已跳过 {len(result.skipped)} 笔未提交项。"
    if result.detail:
        reason += " " + result.detail
    lines.insert(0, reason)
    return "\n".join(lines)
