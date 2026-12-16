"""Read-only ordered scan. Actual mouse/capture operations are supplied by caller."""

from dataclasses import dataclass, replace
from math import isfinite
from statistics import median
from time import monotonic

from .seed_swipe_slots import Card, Page, known_order_warnings, stitch_positions


@dataclass(frozen=True)
class Observation:
    status: str
    dx: int | None
    before: tuple[Card, ...]
    after: tuple[Card, ...]
    edge: str | None = None
    after_captured_at: float | None = None  # Time of the actual after frame, not of the drag.
    after_ref: object | None = None
    terminal_shift: int | None = None  # independently measured, only on a right-edge probe


def rounded_rest(before, after, shift):
    """A five-pixel image translation can round one card centre to six.
    Require the signed median and every residual, not a wider page limit."""
    if type(shift) is not int or abs(shift) != 5 or len(before) < 4 or len(before) != len(after):
        return False
    offsets = [b - a for a, b in zip(before, after, strict=False)]
    return median(offsets) == shift and all(abs(dx - shift) <= 1 for dx in offsets)


@dataclass(frozen=True)
class PageObservation:
    kind: str  # first, forward, or terminal confirmation (not another page)
    cards: tuple[tuple[int, Card], ...]
    captured_at: float
    frame_ref: object | None = None


@dataclass(frozen=True)
class ScanResult:
    status: str
    confirmed_slots: int = 0
    known_slots: int = 0


def run_scan(
    attempt,
    *,
    budget=18,
    home_budget=None,
    pitch=156.6,
    timeout_seconds=85,
    clock=monotonic,
    order_report=None,
    on_page=None,
    on_observation=None,
):
    if type(budget) is not int or not 1 <= budget <= 24:
        raise ValueError("invalid scan budget")
    if not 0 < timeout_seconds <= 180:
        raise ValueError("invalid scan timeout")
    started = clock()
    deadline = started + timeout_seconds
    pages = []
    identity = {}
    origin = 0
    anchor = None
    last_observed = None

    def publish(kind, indexed, captured_at, frame_ref=None):
        nonlocal last_observed
        if on_observation is not None:
            now = clock()
            if (
                type(captured_at) not in (float, int)
                or not isfinite(captured_at)
                or not started <= captured_at <= now < deadline
                or (last_observed is not None and captured_at <= last_observed)
            ):
                return False
            last_observed = captured_at
            on_observation(PageObservation(kind, indexed, captured_at, frame_ref))
        if on_page is not None:
            on_page(indexed)
        return True

    def observe(cards, position, *, start=False, captured_at=None, frame_ref=None):
        nonlocal anchor
        if not cards:
            return False
        if anchor is None:
            anchor = position + cards[0].center_x
        seen = {}
        for card in cards:
            slot = round((position + card.center_x - anchor) / pitch)
            if card.key and card.key != "?":
                if slot in identity and identity[slot] != card.key:
                    return False
                seen[slot] = card.key
        proposed = Page(position, tuple(Card(c.center_x, "slot") for c in cards), at_start=start)
        check = stitch_positions([*pages, proposed], pitch=pitch)
        if check.reason != "end_unconfirmed":
            return False
        indexed = tuple((round((position + c.center_x - anchor) / pitch), c) for c in cards)
        if not publish("first" if start else "forward", indexed, captured_at, frame_ref):
            return "capture_time_unverified"
        pages.append(proposed)
        identity.update(seen)
        return True

    def result(status):
        covered = len(stitch_positions(pages, pitch=pitch).slots)
        if order_report is not None:
            warnings = known_order_warnings({i: key for i, key in identity.items() if 0 <= i < covered})
            order_report(warnings)
        return ScanResult(status, covered, sum(i in identity for i in range(covered)))

    if home_budget is not None and (type(home_budget) is not int or not 1 <= home_budget <= 24):
        raise ValueError("invalid home budget")
    total = budget if home_budget is None else budget + home_budget
    home_count = forward_count = 0
    for n in range(1, total + 1):
        if clock() >= deadline:
            return result("time_limit")
        if home_budget is not None:
            if not pages and home_count >= home_budget:
                return result("home_budget")
            if pages and forward_count >= budget:
                return result("scan_budget")
        if pages:
            forward_count += 1
        else:
            home_count += 1
        direction = "left" if pages else "right"  # physical mouse movement
        evidence = attempt(n, direction)
        if clock() >= deadline or evidence.status == "time_limit":
            return result("time_limit")
        if evidence.status == "wide_overlap_unconfirmed":
            return result("wide_overlap_unconfirmed")
        if not pages:
            if evidence.edge == "start" and evidence.status == "returned":
                observed = observe(
                    evidence.after, 0, start=True, captured_at=evidence.after_captured_at, frame_ref=evidence.after_ref
                )
                if observed is not True:
                    return result(observed or "start_geometry_unreadable")
            elif evidence.status in ("home_motion_only", "home_retry_short"):
                pass  # No card coverage or edge claim during homing.
            elif evidence.status != "verified" or evidence.dx is None or evidence.dx <= 0:
                return result("start_unconfirmed")
            continue
        if evidence.edge == "end" and evidence.status == "returned":
            tail = tuple(c.center_x for c in evidence.after)
            expected = tuple(c.center_x for c in pages[-1].cards)
            if (len(tail) != len(expected) or any(abs(a - b) > 5 for a, b in zip(tail, expected, strict=False))) and (
                tuple(c.center_x for c in evidence.before) != expected
                or not rounded_rest(expected, tail, evidence.terminal_shift)
            ):
                return result("terminal_geometry_conflict")
            check = stitch_positions([*pages[:-1], replace(pages[-1], at_end=True)], pitch=pitch)
            if not check.complete:
                return result("terminal_geometry_conflict")
            terminal = tuple(
                (round((origin + prior_x - anchor) / pitch), card)
                for prior_x, card in zip(expected, evidence.after, strict=True)
            )
            verified = {}
            for slot, card in terminal:
                if not card.key or card.key == "?":
                    continue
                if slot in identity and identity[slot] != card.key:
                    return result("terminal_identity_conflict")
                verified[slot] = card.key
            if not publish("terminal", terminal, evidence.after_captured_at, evidence.after_ref):
                return result("capture_time_unverified")
            identity.update(verified)
            partial = result("coverage_verified")
            if partial.known_slots < partial.confirmed_slots:
                return replace(partial, status="unknown_cards")
            return partial
        if evidence.status != "verified" or evidence.dx is None or evidence.dx >= 0:
            return result("end_unconfirmed")
        origin -= evidence.dx
        observed = observe(evidence.after, origin, captured_at=evidence.after_captured_at, frame_ref=evidence.after_ref)
        if observed is not True:
            return result(observed or "overlap_or_identity_conflict")
    return result("scan_budget")


def scan_with_overlap_retry(
    attempt,
    *,
    timeout_seconds=85,
    budget=22,
    home_budget=22,
    clock=monotonic,
    order_report=None,
    on_observation=None,
    retry_short=None,
    recover_edges=False,
    on_retry=None,
):
    """Try one conservative rescan with the remaining original time budget."""
    if not 0 < timeout_seconds <= 180:
        raise ValueError("invalid scan timeout")
    deadline = clock() + timeout_seconds

    def run(wide):
        remaining = deadline - clock()
        if remaining <= 0:
            return ScanResult("time_limit")
        return run_scan(
            lambda i, direction: attempt(i, direction, wide),
            timeout_seconds=remaining,
            budget=budget,
            home_budget=home_budget,
            clock=clock,
            order_report=order_report,
            on_observation=on_observation,
        )

    first = run(True)
    retryable = {"wide_overlap_unconfirmed"}
    if recover_edges:
        # An unconfirmed right end is handled by the native local probe.
        # Do not backtrack across an otherwise completed forward scan.
        retryable.update(("start_unconfirmed", "unknown_cards"))
    if first.status not in retryable or clock() >= deadline:
        return first
    if retry_short is not None:
        retry_short()
    if on_retry is not None:
        on_retry(first.status)
    second = run(False)
    if second.status in ("coverage_verified", "unknown_cards") or second.confirmed_slots >= first.confirmed_slots:
        return second
    return replace(first, status=second.status)


def verify_scan_batch(run, *, limit=3, report=None):
    """Compare independent passes; never replace a raw count with a reference."""
    if limit not in (1, 3):
        raise ValueError("invalid read-only batch limit")
    first_count = None
    records = []
    for n in range(1, limit + 1):
        observed = run(n)
        records.append(observed)
        complete = observed.status in ("coverage_verified", "unknown_cards")
        equal = first_count is None or first_count == observed.confirmed_slots
        if report is not None:
            report(n, observed, "not_complete" if not complete else "count_differs" if not equal else "coverage_only")
        if not complete or not equal:
            break
        first_count = observed.confirmed_slots
    return tuple(records)
