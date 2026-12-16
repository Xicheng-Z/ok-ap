"""Adapter for the original ordered scan and scoped preview."""

from dataclasses import dataclass, replace

from src.tasks.farm.seed_categories import valid_seed_tier
from src.tasks.farm.seed_coverage import Card, IncompleteBackpack, Page, valid_card_reading
from src.tasks.farm.seed_coverage_diagnostics import note
from src.tasks.farm.seed_coverage_terminal_tail import prove_terminal_tail

from .seed_swipe_scan import run_scan, scan_with_overlap_retry
from .window_preview import Observation, WindowScope


@dataclass(frozen=True)
class FrameRead:
    scope: WindowScope
    ticket: object
    captured_at: float
    quantities: tuple[tuple[int, int | None], ...]  # Old zero-based scanner ordinals.


def collect_preview(
    lab,
    attempt,
    read_same_frame,
    *,
    clock,
    budget=22,
    retry_short=None,
    recover_edges=False,
    timeout_seconds=85,
    on_retry=None,
    coverage_trace=None,
):
    """Call the existing scan; no real capture source is installed in this lab.

    A caller must recover each reading from the same accepted frame as the
    scanner's card geometry. Terminal evidence must match the prior last page;
    retain both for comparison, never publish partial or previous runs.
    """
    ticket = lab.start()
    if coverage_trace is not None:
        note(coverage_trace.start_pass, recover_edges=recover_edges)
    pending = None
    terminal_seen = False
    raw_tail = [] if recover_edges is True and getattr(lab, "strict_terminal_tail", False) is True else None

    def same_slots(previous, current):
        return (
            previous.scope.binding is current.scope.binding
            and previous.scope.hut == current.scope.hut
            and previous.captured_at < current.captured_at
            and tuple(c.index for c in previous.page.cards) == tuple(c.index for c in current.page.cards)
        )

    def coalesce(previous, sample, *, terminal):
        rows = []
        for old, new in zip(previous.page.cards, sample.page.cards, strict=True):
            old_fields = (old.seed, old.stars, old.quantity)
            new_fields = (new.seed, new.stars, new.quantity)
            if any(a is not None and b is not None and a != b for a, b in zip(old_fields, new_fields, strict=True)):
                raise IncompleteBackpack("Repeated inventory views disagree")
            if None not in new_fields:
                rows.append(new)
            elif None not in old_fields:
                rows.append(old)
            elif not terminal and old_fields == new_fields:
                rows.append(new)
            else:
                # Do not construct a complete card from partial reads or
                # discard known but different partial fields.
                raise IncompleteBackpack("Repeated inventory views incomplete")
        return replace(
            sample,
            page=replace(
                sample.page,
                cards=tuple(rows),
                start_seen=previous.page.start_seen,
                end_seen=terminal,
                forward_verified=previous.page.forward_verified,
            ),
        )

    def take(event):
        nonlocal pending, terminal_seen
        if coverage_trace is not None:
            note(coverage_trace.bridge, event)
        frame = read_same_frame(event, ticket)
        if not isinstance(frame, FrameRead) or frame.ticket is not ticket or frame.captured_at != event.captured_at:
            raise IncompleteBackpack("数量读数不属于同一帧或会话")
        keys = tuple(index for index, _ in event.cards)
        if tuple(index for index, _ in frame.quantities) != keys:
            raise IncompleteBackpack("数量读数没有覆盖同一帧的所有卡位")
        if not isinstance(frame.scope, WindowScope):
            raise IncompleteBackpack("仓库窗口未确认")
        cards = []
        for (index, old_card), (_, quantity) in zip(event.cards, frame.quantities, strict=True):
            seed, sep, stars = old_card.key.rpartition(":")
            tier = int(stars) if sep and stars in {"0", "1", "2", "3", "4", "5"} else None
            if old_card.key == "?":
                seed = None
            elif tier is None:
                raise IncompleteBackpack("卡片身份格式无效")
            card = Card(index + 1, seed, tier, quantity)
            if not valid_card_reading(card, valid_tier=valid_seed_tier):
                raise IncompleteBackpack("卡片读数无效")
            cards.append(card)
        page = Page(
            "window-local",
            frame.scope.hut,
            event.kind == "first",
            False,
            tuple(cards),
            True,
            forward_verified=recover_edges is True and event.kind == "forward",
        )
        sample = Observation(frame.scope, frame.ticket, frame.captured_at, page)
        if raw_tail is not None:
            raw_tail.append((event.kind, sample))
        if event.kind == "terminal":
            if (
                pending is None
                or pending.scope.binding is not frame.scope.binding
                or pending.scope.hut != frame.scope.hut
                or tuple(c.index for c in pending.page.cards) != tuple(c.index for c in page.cards)
            ):
                raise IncompleteBackpack("末页复读与原卡位不一致")
            tail = []
            for previous, current in zip(pending.page.cards, page.cards, strict=True):
                fields = (previous.seed, previous.stars, previous.quantity)
                latest = (current.seed, current.stars, current.quantity)
                if any(a is not None and b is not None and a != b for a, b in zip(fields, latest, strict=True)):
                    raise IncompleteBackpack("末页复读与原库存不一致")
                # One actual frame must provide all fields. When both are
                # incomplete, refuse rather than discarding evidence or merging.
                if None not in latest:
                    tail.append(current)
                elif None not in fields:
                    tail.append(previous)
                else:
                    raise IncompleteBackpack("末页卡片仍有读数未确认")
            terminal_seen = True
            if coverage_trace is not None:
                note(coverage_trace.route, "terminal_replaces_pending", stamp=sample.captured_at)
            lab.append(
                replace(
                    sample, page=replace(page, cards=tuple(tail), start_seen=pending.page.start_seen, end_seen=True)
                )
            )
            pending = None
        else:
            if (event.kind == "first") != (pending is None) or terminal_seen:
                raise IncompleteBackpack("扫描页顺序异常")
            if pending is not None:
                if recover_edges and event.kind == "forward" and same_slots(pending, sample):
                    # Geometry moved but no new full slot entered the frame.
                    # This refreshes the same page; it does not prove either edge.
                    pending = coalesce(pending, sample, terminal=False)
                    if coverage_trace is not None:
                        note(coverage_trace.route, "same_ordinals_coalesced", stamp=sample.captured_at)
                    return
                if coverage_trace is not None:
                    note(coverage_trace.route, "previous_page_retained", stamp=pending.captured_at)
                lab.append(pending)
            pending = sample

    try:
        if retry_short is None:
            result = run_scan(attempt, clock=clock, budget=budget, on_observation=take, timeout_seconds=timeout_seconds)
        else:

            def restart():
                nonlocal ticket, pending, terminal_seen
                retry_short()
                ticket = lab.start()
                if coverage_trace is not None:
                    note(coverage_trace.start_pass, recover_edges=recover_edges)
                pending, terminal_seen = None, False
                if raw_tail is not None:
                    raw_tail.clear()

            result = scan_with_overlap_retry(
                lambda i, direction, wide: attempt(i, direction),
                clock=clock,
                budget=budget,
                on_observation=take,
                retry_short=restart,
                recover_edges=recover_edges,
                timeout_seconds=timeout_seconds,
                on_retry=on_retry,
            )
        note(coverage_trace, "motion_final", status=result.status, outer_end=terminal_seen,
             confirmed_ordinals=result.confirmed_slots, known_ordinals=result.known_slots)
        if result.status != "coverage_verified" or not terminal_seen:
            raise IncompleteBackpack(f"未完成整仓扫描：{result.status}")
        terminal_tail = prove_terminal_tail(raw_tail) if raw_tail is not None else None
        if terminal_tail is None:
            lab.finish(ticket)
        else:
            lab.finish(ticket, terminal_tail=terminal_tail)
        return result
    except Exception:
        note(coverage_trace, "scan_aborted", stage="after_terminal" if terminal_seen else "before_terminal")
        lab.invalidate()
        raise
