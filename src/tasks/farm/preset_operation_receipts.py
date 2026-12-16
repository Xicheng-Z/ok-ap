"""Native Store receipt proofs extracted from the preset coordinator.

This module does not dispatch an action. The caller supplies a committed
session and two freshly sampled sides of the same warehouse observation.
"""

import cv2

from .category_plan import QUANTITY_LABELS, valid_seed_tier
from .seed_categories import OFFICIAL_TO_PLANNER
from .seed_coverage import IncompleteBackpack
from .seed_presets import Seed, Stack
from .seed_store_receipt_diagnostics import emit_pending_failure
from .seed_swipe_card_geometry import has_placeholder_gutter
from .warehouse_native_apply import StoreBeforeFence
from .warehouse_pending import (
    CENTERS,
    MAX_PLANTING_DRIFT,
    PendingCell,
    UnconfirmedGrid,
    confirm_pending_grid,
    head_count_only,
    queue_progress,
    same_pending_cells,
)
from .warehouse_store_readback import StoreReceipt
from .warehouse_visible_source import STORE_PIXEL_TOLERANCE, near_pixels

_STORE_COMPLETE_PROCESSING_SECONDS = 7
_RECEIPT_LOGGER_NAME = f"{__package__}.preset_operation"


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


def _credited_slot(before, planned, grid, *, issues=None):
    """Strip the one new stack; check the old queue and ONE planting budget."""
    def reject(reason):
        if issues is not None:
            issues.append(reason)
        return None

    if len(grid) != len(before) or len(grid) != len(CENTERS):
        return reject("slot_grid_size")
    if any(s and s.seed == planned.seed for s in before):
        return reject("slot_same_grade_already_pending")
    matches = [k for k, item in enumerate(grid) if item and item.seed == planned.seed]
    if len(matches) != 1:
        return reject("slot_target_absent" if not matches else "slot_target_multiple")
    k = matches[0]
    remaining = (*grid[:k], None, *grid[k + 1 :])
    if not queue_progress(before, remaining):
        return reject("slot_old_queue_progress")
    if before[k] is not None and (k != sum(x is not None for x in remaining) or any(x is None for x in remaining[:k])):
        return reject("slot_occupied_not_valid_tail")
    if not head_count_only((*remaining[:k], planned, *remaining[k + 1 :]), grid):
        return reject("slot_credit_quantity_or_head")
    consumed = sum(s.count for s in before if s) + planned.count - sum(s.count for s in grid if s)
    return k if 0 <= consumed <= MAX_PLANTING_DRIFT else reject("slot_combined_planting_drift")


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
    receipt_target=None,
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
    raw_projection = None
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

            Logger.get_logger(_RECEIPT_LOGGER_NAME).info(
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
        nonlocal raw_projection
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
            raw_projection = tuple(complete)
            grids[:] = [proof, proof]
            return proof, complete[-1]
        proof = normalized(grids)
        if proof is None or grids[-1] != current:
            return current, current
        raw_projection = tuple(grids)
        grids[:] = [proof, proof]
        return proof, current

    try:
        cells, actual = receipt_pair()
    except UnconfirmedGrid as exc:
        motion = getattr(exc, "motion_rows", None)
        if motion is not None:
            from ok import Logger

            log = Logger.get_logger(_RECEIPT_LOGGER_NAME)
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
    raw_grids = grids if raw_projection is None else raw_projection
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
    def reject_pending(reason, *, failed_pair=None):
        emit_pending_failure(
            _RECEIPT_LOGGER_NAME, reason=reason, before=before.pending, planned=planned,
            frames=frames, fence=fence, grids=raw_grids, actual=actual,
            effective=cells, projected=raw_projection is not None, latest_tick=tick,
            target=receipt_target,
            failed_pair=failed_pair,
        )
        raise IncompleteBackpack("待播落位或数量未确认")

    changed = [i for i, item in enumerate(cells) if item and item.seed == source.seed]
    if tick <= fence:
        reject_pending("receipt_tick_not_new")
    if len(changed) != 1:
        reject_pending("target_absent" if not changed else "target_multiple")
    if any(s and s.seed == source.seed for s in before.pending):
        reject_pending("same_grade_already_pending")
    j = changed[0]
    nominal = (*before.pending[:j], planned, *before.pending[j + 1 :])
    if not allow_head:
        if before.pending[j] is not None:
            reject_pending("legacy_target_occupied")
        if cells != nominal:
            reject_pending("legacy_row_not_expected")
    else:
        if len(grids) != 2:
            reject_pending("pending_pair_count")
        if grids[-1] != cells:
            reject_pending("last_grid_not_effective")
        if not queue_progress(*grids):
            reject_pending("pair_queue_progress")
        for pair, grid in enumerate(grids, 1):
            issues = []
            if _credited_slot(before.pending, planned, grid, issues=issues) is None:
                reject_pending(issues[0] if issues else "credit_unconfirmed", failed_pair=pair)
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

            Logger.get_logger(_RECEIPT_LOGGER_NAME).info(f"warehouse_apply_receipt_complete_processing age={age:.2f}")
    if extra is not None:
        session.post_store_extra = extra
    return StoreReceipt(j + 1, planned, tick, cells[j].count if cells[j] != planned else None), expected, actual


def _reconcile_with_strip_retry(
    session, before, source, amount, previous, fence, *, allow_head=False, before_right_end=False,
    receipt_target=None,
):
    """At most two passive groups for missing evidence; never re-send input."""
    options = {"allow_head": allow_head, "before_right_end": before_right_end}
    if receipt_target is not None:
        options["receipt_target"] = receipt_target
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

    log = Logger.get_logger(_RECEIPT_LOGGER_NAME)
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
