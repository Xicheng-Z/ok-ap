"""Conservative boundary evidence: motion is not a visual end marker."""

import itertools
from dataclasses import dataclass


@dataclass(frozen=True)
class BoundarySample:
    dx: int | None  # Independent image alignment to resting viewport.
    marker: str | None  # Calibrated visual marker: "start" or "end".
    covered_edge: bool  # Last visible card is complete, not clipped.
    elapsed_ms: int


def boundary_proof(side, samples, *, tolerance=3, quiet_ms=250):
    """Confirm the requested edge only on three settled independent observations."""
    if side not in ("start", "end"):
        raise ValueError("invalid boundary side")
    tail = tuple(samples)[-3:]
    if len(tail) != 3:
        return False
    if (
        not tail[0].elapsed_ms < tail[1].elapsed_ms < tail[2].elapsed_ms
        or tail[-1].elapsed_ms - tail[0].elapsed_ms < quiet_ms
    ):
        return False
    if any(s.dx is None or not s.covered_edge or s.marker != side for s in tail):
        return False
    values = [s.dx for s in tail]
    return max(values) - min(values) <= tolerance


def viewport_decision(*, direction, step_status, boundary_confirmed):
    """Planning decision only. The actual scanner must supply boundary proof."""
    if direction not in ("home", "forward"):
        raise ValueError("invalid direction")
    if boundary_confirmed:
        return "begin_reading" if direction == "home" else "finalize_after_slot_checks"
    if step_status == "verified":
        return "continue"
    if step_status in ("no_motion", "returned"):
        return "boundary_unconfirmed"
    return "stop_unverified"


def right_edge_candidate(
    before_centers, after_centers, trace, *, edge_center=1549, max_overshoot=110, position_tolerance=3
):
    """Calibration evidence for 1920x1080, not by itself a complete inventory."""
    if not before_centers or len(before_centers) != len(after_centers):
        return False
    if (
        position_tolerance not in (3, 5)
        or abs(before_centers[-1] - edge_center) > position_tolerance
        or abs(after_centers[-1] - edge_center) > position_tolerance
    ):
        return False
    if any(abs(a - b) > 3 for a, b in zip(before_centers, after_centers, strict=False)):
        return False
    samples = tuple(trace)
    if len(samples) < 4 or any(a[0] >= b[0] for a, b in itertools.pairwise(samples)):
        return False
    if any(dx is None for _, dx in samples):
        return False
    tail = samples[-3:]
    if tail[-1][0] - tail[0][0] < 250 or any(abs(dx) > 3 for _, dx in tail):
        return False
    excursion = min(dx for _, dx in samples[:-3])
    return -max_overshoot <= excursion <= -12 and not any(dx > 3 for _, dx in samples)


def right_edge_exposure_shift(before, after, dx, reverse_dx, quiet, *, edge_center=1549):
    """A tiny genuine advance can expose the last full card.

    This only admits a new page to stitching; the next short outward drag
    must independently confirm the boundary.
    """
    if (
        not quiet
        or dx is None
        or reverse_dx is None
        or not -7 <= dx <= -1
        or abs(dx + reverse_dx) > 1
        or len(before) < 4
        or len(after) != len(before) + 1
    ):
        return None
    if (
        abs(after[-1] - edge_center) > 3
        or abs(before[-1] - edge_center) < 100
        or any(abs(x + dx - y) > 3 for x, y in zip(before, after[:-1], strict=False))
    ):
        return None
    return dx


def gutter_edge_candidate(before, after, samples, *, before_blank, after_blank):
    """Confirm a settled gutter from a continuous, bidirectional rebound suffix."""
    if before_blank is not True or after_blank is not True or len(before) < 4:
        return False
    return sparse_edge_rebound(before, after, samples, edge_center=before[-1], max_overshoot=130)


def sparse_edge_rebound(before, after, samples, *, edge_center, max_overshoot):
    """Match an edge after up to two missing leading samples, not an internal gap."""
    samples = tuple(samples)
    if len(samples) < 4 or any(a[0] >= b[0] for a, b in itertools.pairwise(samples)):
        return False

    def paired(dx, reverse):
        return type(dx) is int and type(reverse) is int and abs(dx + reverse) <= 1

    # Very early overshoot can remove the reverse match from the frame.
    # Drop at most two leading unpaired readings, never a hole in the evidence.
    first = next((i for i, (_, dx, r) in enumerate(samples) if paired(dx, r)), len(samples))
    if first > 2:
        return False
    for _, dx, reverse in samples[:first]:
        if (
            (dx is not None and (type(dx) is not int or not -max_overshoot <= dx <= 3))
            or (reverse is not None and (type(reverse) is not int or not -3 <= reverse <= max_overshoot))
            or (dx is not None and reverse is not None)
        ):
            return False
    suffix = samples[first:]
    if len(suffix) < 4 or any(not paired(d, r) for _, d, r in suffix):
        return False
    trace = tuple((t, d) for t, d, _ in suffix)
    if any(y < x - 2 for (_, x), (_, y) in itertools.pairwise(trace)):
        return False
    # Still need an early excursion plus a second independently matched
    # off-edge sample, and then three time-separated settled observations.
    if first and sum(d <= -4 for _, d in trace[:-3]) < 2:
        return False
    return right_edge_candidate(before, after, trace, edge_center=edge_center, max_overshoot=max_overshoot)


def held_rebound_proof(
    before, after, held_pair, release_trace, *, edge_center, max_overshoot=110, position_tolerance=3
):
    """Capture the excursion while held if it settles before the post-release frame.

    The two held samples must be independently timestamped and stable. The
    post-release tail still needs three quiet readings at the original, fully
    visible edge. No movement, or an unreadable tail, is never a boundary.
    """
    held, release = tuple(held_pair), tuple(release_trace)
    if len(held) != 2 or len(release) < 3:
        return False
    if (
        any(type(t) is not int or type(d) is not int for t, d in (*held, *release))
        or not held[0][0] < held[1][0] < release[0][0]
        or any(not -max_overshoot <= d <= -12 for _, d in held)
        or abs(held[0][1] - held[1][1]) > 3
    ):
        return False
    return right_edge_candidate(
        before,
        after,
        (*held, *release),
        edge_center=edge_center,
        max_overshoot=max_overshoot,
        position_tolerance=position_tolerance,
    )
