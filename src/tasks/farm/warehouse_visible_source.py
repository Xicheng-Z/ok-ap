"""Find a uniquely identified, fully visible source in fresh warehouse frames."""

import itertools
from dataclasses import dataclass, field
from math import isfinite

from .category_plan import QUANTITY_LABELS, valid_seed_tier
from .seed_categories import OFFICIAL_TO_PLANNER
from .seed_presets import Seed, Stack


@dataclass(frozen=True)
class VisibleSource:
    stack: Stack
    box: tuple[int, int, int, int]
    frame_stamp: float
    binding: tuple[int, int]


@dataclass
class PopupEvidence:
    """Transient card facts; missing is never proof of identity."""

    original: VisibleSource
    missing: bool = False
    local: bool = False
    reason: str = ""
    icons: set = field(default_factory=set)
    tiers: set = field(default_factory=set)
    quantities: set = field(default_factory=set)
    edge_gap: bool = False  # only a missing final rectangle; never proof for a Store


def find_visible_source(frame, reader, *, source, binding, captured_at, now, modal_boxes=(), evidence=None, trace=None):
    """Do not treat a preview's ordinal as a click position."""
    if (
        not isinstance(source, Stack)
        or not isinstance(binding, tuple)
        or len(binding) != 2
        or any(type(i) is not int or i <= 0 for i in binding)
        or type(now) not in (float, int)
        or type(captured_at) not in (float, int)
        or not isfinite(now)
        or not isfinite(captured_at)
        or not 0 <= now - captured_at <= 0.8
        or not isinstance(modal_boxes, tuple)
    ):
        if trace is not None:
            trace["reason"] = "source_frame_or_geometry_unverified"
            if type(now) in (int, float) and type(captured_at) in (int, float) and isfinite(now) and isfinite(captured_at):
                age = now - captured_at
                if not 0 <= age <= 0.8:
                    trace.update(reason="source_frame_age", age_s=round(age, 3), limit_s=0.8)
        return None
    # In the normal page the title/hint gate is required. When a modal is
    # present the caller must have already verified its entire measured panel.
    if not modal_boxes and not reader.is_warehouse(frame):
        if trace is not None:
            trace["reason"] = "warehouse_page_or_role_unverified"
        return None
    if any(
        (
            not isinstance(rect, tuple)
            or len(rect) != 4
            or any(type(x) is not int for x in rect)
            or not 0 <= rect[0] < rect[2] <= 1920
            or not 0 <= rect[1] < rect[3] <= 1080
        )
        for rect in modal_boxes
    ):
        return None
    found = []
    if modal_boxes:
        if len(modal_boxes) != 1:
            return None
        # A popup follows the card we clicked. Identify its single aligned
        # card in this fresh frame; other badges may be dimmed by the popup.
        # The caller still compares the exact box with its pre-click proof.
        from .warehouse_reader import WarehouseReader

        extra = {"evidence": evidence} if evidence is not None and isinstance(reader, WarehouseReader) else {}
        rows = reader.popup_cards(frame, modal_boxes[0], **extra)
        if len(rows) != 1:
            if evidence is not None and not evidence.reason:
                evidence.reason = "弹窗来源卡不唯一" if rows else "弹窗来源卡未读到"
                evidence.missing = not rows
            return None
        if evidence is not None:
            card = rows[0]
            if type(card.x) is not int or abs(card.x - 52 - evidence.original.box[0]) > STORE_PIXEL_TOLERANCE:
                evidence.reason = "弹窗来源卡位置变化"
                return None
            if card.icon is not None:
                evidence.icons.add(card.icon)
            if card.tier is not None:
                evidence.tiers.add(card.tier)
            if card.quantity is not None:
                evidence.quantities.add(str(card.quantity))
            if (
                any(QUANTITY_LABELS.get(OFFICIAL_TO_PLANNER.get(k)) != source.seed.name for k in evidence.icons)
                or evidence.tiers - {source.seed.stars}
                or evidence.quantities - {str(source.count)}
            ):
                evidence.reason = "弹窗来源卡品种、星级或数量冲突"
                return None
            missing = [k for k, v in (("品种", card.icon), ("星级", card.tier), ("数量", card.quantity)) if v is None]
            if missing:
                evidence.missing = True
                evidence.reason = "弹窗来源卡缺读：" + "/".join(missing)
                return None
    else:
        candidates = getattr(type(reader), "source_candidates", None)
        options = {}
        if trace is not None:
            from .warehouse_reader import WarehouseReader

            if candidates is WarehouseReader.source_candidates:
                options = {"trace": trace}
        rows = candidates(reader, frame, source.count, **options) if candidates else reader.decode_confirmed(frame)
    for card in rows:
        kind = OFFICIAL_TO_PLANNER.get(card.icon)
        if kind is None or not valid_seed_tier(kind, card.tier) or card.quantity != source.count:
            continue
        if Seed(QUANTITY_LABELS[kind], card.tier) != source.seed:
            if trace is not None:
                anchor = getattr(reader, "confirmed_x", None)
                if type(anchor) is int and type(card.x) is int and abs(card.x - anchor) <= STORE_PIXEL_TOLERANCE:
                    trace.update(reason="anchored_kind_or_grade_mismatch", observed_grade=card.tier)
            continue
        left_px, t, r, b = card.x - 52, 921, card.x + 52, 1029
        if not 259 <= left_px < r <= 1612 or any(
            a < r and left_px < c and u < b and t < v for a, u, c, v in modal_boxes
        ):
            continue
        found.append(VisibleSource(source, (left_px, t, r, b), captured_at, binding))
    if trace is not None and len(found) != 1:
        trace["matches"] = len(found)
        if len(found) > 1:
            trace["reason"] = "visible_source_ambiguous"
        else:
            trace.setdefault("reason", "visible_source_unverified")
    return found[0] if len(found) == 1 else None


STORE_PIXEL_TOLERANCE = 5


def near_pixels(first, last, *, tolerance=STORE_PIXEL_TOLERANCE):
    if first is None or last is None:
        return first is last
    return len(first) == len(last) and all(abs(a - b) <= tolerance for a, b in zip(first, last, strict=True))


def same_visible_source(first, last, *, tolerance=2):
    return (
        isinstance(first, VisibleSource)
        and isinstance(last, VisibleSource)
        and first.binding == last.binding
        and first.stack == last.stack
        and 0 < last.frame_stamp - first.frame_stamp <= 0.8
        and near_pixels(first.box, last.box, tolerance=tolerance)
    )


def same_popup_card(before, selected):
    """The gold outline can shift the detected card center by a pixel."""
    if (
        not isinstance(before, VisibleSource)
        or not isinstance(selected, VisibleSource)
        or before.stack != selected.stack
        or before.binding != selected.binding
        or selected.frame_stamp <= before.frame_stamp
    ):
        return False
    return near_pixels(before.box, selected.box)


def matching_rows(stock, cards):
    """Offsets consistent with every observed field. No unknown is a match
    for a target; callers still have to read every required stack positively.
    """

    def compatible(card, item):
        return (
            (card.icon is None or QUANTITY_LABELS.get(OFFICIAL_TO_PLANNER.get(card.icon)) == item.seed.name)
            and (card.tier is None or card.tier == item.seed.stars)
            and (card.quantity is None or card.quantity == item.count)
        )

    return [
        i for i in range(len(stock) - len(cards) + 1) if all(compatible(c, stock[i + j]) for j, c in enumerate(cards))
    ]


def _search_direction(stock, visible, source):
    """Coarse navigation only: no coordinates or target identity can come from the plan."""
    if (
        stock is None
        or not visible
        or len(visible) < 2
        or stock.count(source) != 1
        or not all(isinstance(item, Stack) for item in visible)
    ):
        return None
    width = len(visible)
    starts = [i for i in range(len(stock) - width + 1) if stock[i : i + width] == visible]
    if len(starts) != 1:
        return None
    j = stock.index(source)
    if j < starts[0]:
        return "right"
    if j >= starts[0] + width:
        return "left"
    return None


def _locally_observed_order(stock, row, eligible):
    """Re-align only changed cards previously cleared, never credit a guessed quantity.

    This is a navigation order, not new planning inventory. Require one
    unambiguous contiguous placement. A previously absent identity must
    be anchored by unchanged cards. Edge insertions need an extra anchor;
    this row never establishes a warehouse endpoint.
    """
    if not eligible or not row or not all(row) or not any(item.seed in eligible for item in row):
        return None
    by_seed = {item.seed for item in stock}
    added = {item.seed for item in row if item.seed not in by_seed}
    if not added <= eligible or any(sum(i.seed == s for i in row) != 1 for s in added):
        return None
    edge_insert = row[0].seed in added or row[-1].seed in added
    old = tuple(i for i in row if i.seed not in added)
    if len(old) < 2:
        return None
    placements = []
    for start in range(len(stock) - len(old) + 1):
        segment = stock[start : start + len(old)]
        changed = [(a, b) for a, b in zip(segment, old, strict=False) if a != b]
        if any(
            a.seed != b.seed
            or b.seed not in eligible
            or b.count <= a.count
            or sum(s.seed == a.seed for s in stock) != 1
            for a, b in changed
        ):
            continue
        if not changed and not added:
            return None
        if len(old) - len(changed) < (3 if edge_insert else 2) or (
            added and (old[0] != segment[0] or old[-1] != segment[-1])
        ):
            continue
        placements.append(stock[:start] + row + stock[start + len(old) :])
    return placements[0] if len(placements) == 1 else None


def seek_source(
    source,
    *,
    take,
    reader,
    scroll,
    binding,
    clock,
    ready,
    allow_incomplete_passage=False,
    ordered_stock=None,
    report=None,
    need_neighbors=False,
    vacancy_slots=(),
    observe_passage=None,
    refresh=None,
    claim_recenter=None,
    on_target_clearance=None,
):
    """Bounded seek using the same homing and overlap proof. Return no coordinates."""
    from .seed_coverage import IncompleteBackpack
    from .warehouse_modal_clearance import clearance_stroke, marker_clear_after_move
    from .warehouse_scan.seed_swipe_scan import scan_with_overlap_retry

    class Located(Exception):
        pass

    clearance_direction = None
    edge_shift = None
    moved_edge = moved_target = target_shift = None
    last_target = vacancy_slots[0] if len(vacancy_slots) == 1 and callable(on_target_clearance) else None
    current_page = None

    def inspect(f):
        def check_scope(frame):
            if not ready() or frame.scope.binding is not binding:
                raise IncompleteBackpack("来源定位时窗口或授权变化")

        check_scope(f)
        fresh = 0 <= clock() - f.stamp <= 0.8
        warehouse = fresh and reader.is_warehouse(f.snapshot)
        if not warehouse and allow_incomplete_passage:
            # Image alignment for a swipe can take longer than the input
            # freshness limit. Reacquire, but only under the same binding.
            old_stamp = f.stamp
            check_scope(f)
            if report is not None:
                report("warehouse_source_refresh reason=" + ("page" if fresh else "stale"))
            f = take()
            check_scope(f)
            fresh = f.stamp > old_stamp and 0 <= clock() - f.stamp <= 0.8
            warehouse = fresh and reader.is_warehouse(f.snapshot)
        if not warehouse:
            raise IncompleteBackpack("来源定位时仓库页未确认" if fresh else "来源定位画面已过期")
        return decide(f, reader.decode_confirmed(f.snapshot))

    def decide(f, cards):
        nonlocal clearance_direction, current_page, ordered_stock, source, need_neighbors, edge_shift, target_shift
        clearance_direction = None
        edge_shift = target_shift = None
        current_page = f
        if not cards:
            raise IncompleteBackpack("来源定位未确认卡行")
        hits = 0
        row = []
        incomplete = False
        for card in cards:
            key = OFFICIAL_TO_PLANNER.get(card.icon)
            if (
                key is None
                or not valid_seed_tier(key, card.tier)
                or type(card.quantity) is not int
                or card.quantity <= 0
            ):
                if not allow_incomplete_passage:
                    raise IncompleteBackpack("来源卡片读数不完整")
                incomplete = True
                row.append(None)
                continue
            stack = Stack(Seed(QUANTITY_LABELS[key], card.tier), card.quantity)
            row.append(stack)
            if source == stack:
                hits += 1
        if (
            moved_edge is None
            and moved_target is None
            and refresh is not None
            and ordered_stock
            and not incomplete
            and not matching_rows(ordered_stock, cards)
        ):
            # One more local source read only when an observed change can
            # actually be explained. Never initiate a sweep from this path.
            updated = refresh(ordered_stock, source, f, cards, tuple(row))
            if updated is None:
                return False
            need_neighbors = need_neighbors and updated[1] == source
            ordered_stock, source = updated
            hits = row.count(source)
        if hits > 1:
            raise IncompleteBackpack("来源卡片不唯一")
        if incomplete and ordered_stock and ordered_stock.count(source) == 1:
            matches = matching_rows(ordered_stock, cards)
            if len(matches) == 1:
                start = matches[0]
                j = ordered_stock.index(source) - start
                if hits == 1 and row[j] == source:
                    critical = [j]
                    if need_neighbors:
                        critical += [k for k in (j - 1, j + 1) if 0 <= k < len(row)]
                    if any(row[k] is None for k in critical):
                        return False
                    # Only a fresh, fully read contiguous segment participates
                    # in navigation. Missing edge badges are not source proof.
                    lo = hi = j
                    while lo and row[lo - 1] is not None:
                        lo -= 1
                    while hi + 1 < len(row) and row[hi + 1] is not None:
                        hi += 1
                    cards, row = cards[lo : hi + 1], row[lo : hi + 1]
                    incomplete = False
                elif not hits and not 0 <= j < len(row):
                    groups = []
                    for a in range(len(row) - 1):
                        if row[a] and row[a + 1]:
                            pair = tuple(row[a : a + 2])
                            if _search_direction(ordered_stock, pair, source):
                                groups.append(pair)
                    if groups:
                        return groups[0]
        if hits == 1:
            if incomplete:
                return False
            if claim_recenter is not None and ordered_stock is not None:
                index = row.index(source)
                x = cards[index].x
                if moved_target is not None:
                    original, dx, stamp = moved_target
                    j = ordered_stock.index(source)
                    if (
                        len(row) < 4 or not 324 <= x <= 1536 or f.stamp <= stamp
                        or abs((x - original) - dx) > STORE_PIXEL_TOLERANCE
                        or matching_rows(ordered_stock, cards) != [j - index]
                        or not marker_clear_after_move(last_target, x)
                        or not ready()
                    ):
                        if report is not None:
                            report(f"warehouse_target_make_room target={last_target} reason=postmove_unverified")
                        return False
                tight = "left" if x >= 1537 else "right" if x <= 323 else None
                if moved_edge is not None:
                    original, dx = moved_edge
                    if (
                        tight
                        or abs((x - original) - dx) > STORE_PIXEL_TOLERANCE
                        or matching_rows(ordered_stock, cards) != [ordered_stock.index(source) - index]
                    ):
                        return False
                elif tight:
                    j = ordered_stock.index(source)
                    candidate = j + (1 if tight == "left" else -1)
                    if (
                        not 0 <= candidate < len(ordered_stock)
                        or len(cards) < 4
                        or matching_rows(ordered_stock, cards) != [j - index]
                    ):
                        if report is not None:
                            report("warehouse_source_edge_skip reason=no_verified_room")
                        return False
                    edge_shift = tight, tuple(cards), x
                    return tuple(row)
            if need_neighbors and ordered_stock is not None:
                # A whole-stack debit needs both neighbours or a measured
                # warehouse endpoint. A viewport boundary isn't an endpoint.
                j = ordered_stock.index(source)
                if (row[0] == source and j > 0) or (row[-1] == source and j < len(ordered_stock) - 1):
                    return tuple(row)
            if last_target is not None and ordered_stock is not None:
                i = row.index(source)
                x = cards[i].x
                if not marker_clear_after_move(last_target, x):
                    start = ordered_stock.index(source) - i
                    if len(row) < 4 or matching_rows(ordered_stock, cards) != [start]:
                        # No movement occurred. The normal popup can still expose its real marker.
                        raise Located
                    plan = clearance_stroke(last_target, x, ordinal_start=start, page_size=len(row),
                                            stock_size=len(ordered_stock))
                    if plan is None:
                        if report is not None:
                            report(f"warehouse_target_make_room target={last_target} reason=no_ordered_room fallback=live_popup")
                        raise Located
                    direction, step, needed = plan
                    at_edge = abs(cards[-1].x - 1549) <= 4 if direction == "left" else abs(cards[0].x - 356) <= 4
                    unseen = len(ordered_stock) - start - len(row) if direction == "left" else start
                    if step == "guided" and (getattr(scroll, "wide", False) is not True or (at_edge and unseen < 3)):
                        if report is not None:
                            report(f"warehouse_target_make_room target={last_target} reason=guided_room_unavailable fallback=live_popup")
                        raise Located
                    target_shift = direction, step, needed, tuple(cards), x
                    return tuple(row)
                elif moved_target is not None:
                    on_target_clearance(last_target)
            elif vacancy_slots and ordered_stock is not None:
                # Avoid opening a modal over *every* remaining witness when
                # a short overlap swipe can first move the source clear.
                # This projection is only for navigation. Current modal bounds
                # and fresh positive empty markers remain mandatory afterwards.
                from .warehouse_pending import CENTERS, pending_hidden

                index = row.index(source)
                x = cards[index].x
                approx = ((x - 216, 350, x + 216, 920),)
                if all(pending_hidden(slot, approx) for slot in vacancy_slots):
                    start = ordered_stock.index(source) - index
                    if start >= 0 and ordered_stock[start : start + len(row)] == tuple(row):
                        left_free = start + len(row) < len(ordered_stock)
                        right_free = start > 0
                        # Shift away from the farthest available marker.
                        dx = max((round(CENTERS[s - 1][0] * 0.75) - x for s in vacancy_slots), key=abs)
                        if dx >= 0 and left_free and index >= 2:
                            clearance_direction = "left"
                        elif dx < 0 and right_free and len(row) - 1 - index >= 2:
                            clearance_direction = "right"
                        if clearance_direction:
                            return tuple(row)
            raise Located
        return False if incomplete else tuple(row)

    def reanchor(motion, last, prior, direction):
        # A guided search already has a complete stock order. If the motion
        # estimate aliases a real move to a return, certify the current page
        # independently. This is NOT a scan event or an endpoint proof.
        from .pending_replacement import stack_key
        from .warehouse_scan.reader_bridge import PageRead

        old = motion.before
        if (
            ordered_stock is None
            or last.scope.binding is not binding
            or not ready()
            or len(old) < 4
            or len(old) != len(prior)
            or not all(c.key == stack_key(s) for c, s in zip(old, prior, strict=False))
        ):
            return None
        origins = [k for k in range(len(ordered_stock) - len(prior) + 1) if ordered_stock[k : k + len(prior)] == prior]
        if len(origins) != 1:
            return None
        stamp = last.stamp
        centers = tuple(c.center_x for c in motion.after)
        start = None
        for _ in range(2):
            if clock() >= deadline or not ready():
                return None
            frame = take()
            if (
                frame.scope.binding is not binding
                or not stamp < frame.stamp
                or not ready()
                or not 0 <= clock() - frame.stamp <= 0.8
                or not reader.is_warehouse(frame.snapshot)
            ):
                return None
            cards = reader.decode_confirmed(frame.snapshot)
            xs = tuple(c.x for c in cards)
            if (
                not near_pixels(centers, xs)
                or any(type(x) is not int or not 311 <= x <= 1560 for x in xs)
                or any(not 145 <= y - x <= 168 for x, y in itertools.pairwise(xs))
                or any(
                    type(c.quantity) is not int
                    or c.quantity <= 0
                    or PageRead.key(c) == "?"
                    or previous.key not in ("?", PageRead.key(c))
                    for c, previous in zip(cards, motion.after, strict=False)
                )
            ):
                return None
            matches = matching_rows(ordered_stock, cards)
            if len(matches) != 1 or (start is not None and matches[0] != start):
                return None
            start, stamp, centers = matches[0], frame.stamp, xs
        a = origins[0]
        row = ordered_stock[start : start + len(cards)]
        if not ready() or clock() >= deadline or row in seen or not (start < a if direction == "right" else start > a):
            return None
        moves = [
            centers[k - start] - old[k - a].center_x
            for k in range(max(start, a), min(start + len(cards), a + len(old)))
        ]
        if (
            len(moves) < 4
            or max(moves) - min(moves) > 5
            or any(not 8 <= (dx if direction == "right" else -dx) <= 650 for dx in moves)
        ):
            return None
        return frame, cards

    def attempt(i, direction, wide):
        motion, last = scroll(i, direction, take)
        if motion.status == "verified" or (motion.status == "returned" and motion.edge in ("start", "end")):
            inspect(last)
        return motion

    try:
        visible = inspect(take())
        if visible is False and allow_incomplete_passage:
            visible = inspect(take())  # One passive reread; no clicks or relaxed target proof.
        deadline = clock() + 85
        if ordered_stock is not None:
            # Direct the next verified swipe from the current observed row.
            # At most one visit of each row per directed search.
            seen = set()
            relocated = False
            scroll.guided = True
            try:
                for i in range(1, 9):
                    direction = _search_direction(ordered_stock, visible, source)
                    recenter = edge_shift
                    target = target_shift
                    if target:
                        direction = target[0]
                    elif recenter:
                        direction, row, original_x = recenter
                    elif clearance_direction and visible and source in visible:
                        direction = clearance_direction
                        scroll.retry_short()
                        if report is not None:
                            report("warehouse_source_make_room direction=" + direction)
                    elif need_neighbors and visible and source in visible:
                        # Overlap stroke toward the missing neighbour. Require
                        # a fresh complete row before any store interaction.
                        direction = "right" if visible[0] == source else "left"
                        scroll.retry_short()
                    if not direction or visible in seen or clock() >= deadline:
                        break
                    seen.add(visible)
                    if i > 1 and observe_passage is not None:
                        # A fresh, scoped frame between two directed swipes.
                        # Reuse it only to check background planting, not input.
                        observe_passage(current_page)
                    if target:
                        if claim_recenter is None or not claim_recenter():
                            raise Located
                        _, step, needed, row, original_x = target
                        stamp = current_page.stamp
                        motion, last = scroll.recenter(i, direction, take, row, guided_stroke=(step == "guided"))
                        dx = motion.dx
                        moved = (
                            motion.status == "verified" and motion.edge is None and type(dx) is int
                            and 8 <= (dx if direction == "right" else -dx) <= (254 if step == "short" else 650)
                        )
                        if report is not None:
                            report(f"warehouse_target_make_room target={last_target} mode={step} "
                                   f"direction={direction} needed={needed} moved={moved} dx={dx}")
                        if moved:
                            moved_target = original_x, dx, stamp
                            inspect(last)
                        break  # One measured step only, no opposing or repeated drag.
                    if recenter:
                        if claim_recenter is None or not claim_recenter():
                            break
                        motion, last = scroll.recenter(i, direction, take, row)
                        dx = motion.dx
                        moved = (
                            motion.status == "verified"
                            and motion.edge is None
                            and type(dx) is int
                            and 8 <= (dx if direction == "right" else -dx) <= 254
                        )
                        if report is not None:
                            report(f"warehouse_source_edge_recenter direction={direction} moved={moved} dx={dx}")
                        if not moved:
                            break
                        moved_edge = original_x, dx
                        inspect(last)
                        break  # No retry, opposite swipe or later click on an old position.
                    motion, last = scroll(i, direction, take)
                    if report is not None:
                        report(f"warehouse_source_directed step={i} direction={direction} status={motion.status}")
                    if motion.status == "verified" or (motion.status == "returned" and motion.edge in ("start", "end")):
                        visible = inspect(last)
                        if visible is False:
                            visible = inspect(take())
                    elif (
                        allow_incomplete_passage
                        and not relocated
                        and motion.status == "returned"
                        and motion.edge is None
                        and motion.dx is None
                    ):
                        relocated = True
                        page = reanchor(motion, last, visible, direction)
                        if report is not None:
                            report(
                                f"warehouse_source_reanchor step={i} direction={direction} verified={page is not None}"
                            )
                        if page is None:
                            break
                        visible = decide(*page)
                    else:
                        break
            finally:
                scroll.guided = False
        if ordered_stock is not None and allow_incomplete_passage:
            # Do not launch another end-to-end sweep for a planned move.
            return False
        remaining = deadline - clock()
        if remaining <= 0:
            return False
        outcome = scan_with_overlap_retry(
            attempt, clock=clock, retry_short=scroll.retry_short, timeout_seconds=remaining
        )
        if report is not None:
            report(f"warehouse_source_search status={outcome.status}")
    except Located:
        return ready() is True
    return False
