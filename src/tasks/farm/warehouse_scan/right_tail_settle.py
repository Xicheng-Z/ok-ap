"""Right-tail evidence. No input, focus, permission, or inventory state."""
from dataclasses import dataclass
from math import isfinite

import numpy as np

from .reader_bridge import PageRead
from .seed_swipe_bounds import held_rebound_proof
from .seed_swipe_motion import short_link


@dataclass(frozen=True)
class TailFrame:
    stamp: float
    strip: np.ndarray
    rows: tuple


@dataclass(frozen=True)
class TailRecovery:
    dx: int
    rows: tuple


def _fields(rows):
    return tuple((r.icon, r.tier, r.quantity) for r in rows)


def same_complete_tail(expected, actual, shift=0, *, tolerance=2):
    return (
        len(expected) == len(actual) >= 4
        and all(PageRead.key(r) != "?" and type(r.quantity) is int and 1 <= r.quantity <= 999999
                for r in (*expected, *actual))
        and _fields(expected) == _fields(actual)
        and all(abs(b.x - a.x - shift) <= tolerance for a, b in zip(expected, actual, strict=True))
    )


def _paired_shift(a, b, *, limit):
    f, r = short_link(a, b, limit=limit), short_link(b, a, limit=limit)
    return f if type(f) is int and type(r) is int and f == -r else None


def recover_near_right(anchor, rejected_stamp, tail, *, right_rest):
    """Classify a newly stable complete row, not an endpoint.

    The anchor is the prior accepted page, not the frame from a failed drag.
    A nonzero result only means same-slot forward progress. A zero result
    means restored registration. Both still need a separate outward probe.
    """
    if len(anchor.rows) < 4 or abs(anchor.rows[-1].x - right_rest) > 4 or len(tail) != 3:
        return None
    stamps = (anchor.stamp, rejected_stamp, *(f.stamp for f in tail))
    if (any(type(t) not in (int, float) or not isfinite(t) for t in stamps)
            or any(a >= b for a, b in zip(stamps, stamps[1:]))
            or tail[-1].stamp - tail[0].stamp < .45):
        return None
    final = tail[-1]
    dx = _paired_shift(anchor.strip, final.strip, limit=20)
    if dx is None or not (dx == 0 or -18 <= dx <= -8):
        return None
    for sample in tail:
        local = _paired_shift(sample.strip, final.strip, limit=5)
        measured = _paired_shift(anchor.strip, sample.strip, limit=20)
        if (local is None or abs(local) > 1 or measured is None or abs(measured - dx) > 1
                or not same_complete_tail(anchor.rows, sample.rows, measured)):
            return None
    return TailRecovery(dx, final.rows)


def _visible_held_gutter(crop, last_x):
    """Only inspect a strip that would contain an actual next card's leading face.

    At the outward held position a new card must already show its left
    boundary and a visible part of its face. A white face or split edge is
    not empty; a clipped test region is unknown. This is additional to the
    existing held/release proof, not an endpoint based on a static crop.
    """
    if crop.shape != (86, 1353) or type(last_x) is not int:
        return False
    edge = last_x + round(156.6) - 57
    start, end = edge - 9, edge + 34
    if not 20 <= last_x < start < end <= crop.shape[1] - 12:
        return False
    gap = crop[:, start:end]
    # Positive corroboration: use the actual inter-card space following the
    # still-visible last card as the same-frame reference. A weak or blurred
    # next face can lack two crisp borders; refuse any distinguishable
    # different background in its projected leading strip in any band.
    ref_begin, ref_end = last_x + 64, edge - 12
    if ref_end - ref_begin < 18 or not 0 <= ref_begin < ref_end < start:
        return False
    reference_gap = crop[:, ref_begin:ref_end]
    for lo, hi in ((0, 9), (14, 64), (70, 74), (78, 82)):
        expected = reference_gap[lo:hi].mean(axis=0)
        level = float(np.median(expected))
        observed = gap[lo:hi].mean(axis=0)
        if (np.max(np.abs(expected - level)) > 5
                or np.max(np.abs(observed - level)) > 5
                or np.max(np.abs(observed[5:] - observed[:-5])) > 6):
            return False
    top = gap[:9].mean(axis=0)
    badge = gap[70:74].mean(axis=0) - gap[78:82].mean(axis=0)
    # Stricter than the native placeholder rule: do not accept a weak joint
    # top/badge boundary or a broad bright face where the next card should be.
    if np.any((top[5:] - top[:-5] >= 16) & (badge[5:] - badge[:-5] >= 16)):
        return False
    reference = crop[:9, last_x - 15:last_x + 16].mean()
    return float(np.percentile(top[9:], 90)) < float(reference) - 14


def prove_reanchored_right_end(recovery, before, after, held_pair, released, held_images):
    """Require the old independent rebound proof at a narrowly re-anchored row."""
    if not -18 <= recovery.dx <= -8 or len(held_images) != 2:
        return False
    if not same_complete_tail(recovery.rows, before) or not same_complete_tail(before, after):
        return False
    a = tuple(row.x for row in before)
    b = tuple(row.x for row in after)
    if not held_rebound_proof(a, b, held_pair, released, edge_center=recovery.rows[-1].x):
        return False
    return all(_visible_held_gutter(image, a[-1] + dx - 259)
               for image, (_, dx) in zip(held_images, held_pair, strict=True))
