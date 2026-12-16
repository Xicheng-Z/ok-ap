"""Registration is not an edge. Only a separate held/released probe may certify home."""
from dataclasses import dataclass
from math import isfinite

import numpy as np

from .right_tail_settle import _paired_shift, _visible_held_gutter
from .scroll_geometry import LEFT_REST
from .scroll_motion_proof import _oriented_centers
from .seed_swipe_bounds import held_rebound_proof


@dataclass(frozen=True)
class HomeView:
    stamp: float
    strip: np.ndarray
    cards: tuple


def _row(cards):
    return (
        4 <= len(cards) <= 8
        and -2 <= cards[0].center_x - LEFT_REST <= 6
        and all(c.key not in (None, "", "?") and 311 <= c.center_x <= 1560 for c in cards)
        and all(abs(b.center_x - a.center_x - 156.6) <= 5 for a, b in zip(cards, cards[1:]))
    )


def _matches(a, b, lo, hi):
    if not _row(a.cards) or not _row(b.cards) or len(a.cards) != len(b.cards):
        return False
    if any(type(t) not in (int, float) or not isfinite(t) for t in (a.stamp, b.stamp)) or b.stamp <= a.stamp:
        return False
    dx = _paired_shift(a.strip, b.strip, limit=8)
    return dx is not None and lo <= dx <= hi and all(
        x.key == y.key and abs(y.center_x - x.center_x - dx) <= 1
        for x, y in zip(a.cards, b.cards, strict=True)
    )


def can_recheck_home(original, rejected):
    """Only a near, unchanged, fully identified row, not a new page."""
    return _matches(original, rejected, -2, 6) and abs(original.cards[0].center_x - LEFT_REST) <= 5


def same_home(a, b):
    return _matches(a, b, -2, 2) and all(
        abs(x.center_x - y.center_x) <= 2 for x, y in zip(a.cards, b.cards, strict=True)
    )


def settle_home(original, rejected, samples):
    """Check independent passive observations before allowing the one replacement probe."""
    return (
        len(samples) == 3
        and can_recheck_home(original, rejected)
        and rejected.stamp < samples[0].stamp
        and samples[-1].stamp - samples[0].stamp >= .45
        and all(_matches(original, sample, -2, 6) and same_home(rejected, sample) for sample in samples)
        and all(_matches(a, b, -1, 1) for i, a in enumerate(samples) for b in samples[i+1:])
    )


def _exposed_empty(image, x):
    # Mirror the original full-width [259:1612] crop: the first card's
    # left neighbour becomes a would-be next face on the right. Probe
    # both its leading edge and the rest of its visible face.
    crop, last_x = image[:, ::-1], 1611 - x
    if not _visible_held_gutter(crop, last_x):
        return False
    for lo, hi in ((0, 9), (14, 64), (70, 74), (78, 82)):
        gap = crop[lo:hi, last_x + 64:last_x + 88].mean(axis=0)
        face = crop[lo:hi, last_x + 91:last_x + 215].mean(axis=0)
        if np.max(np.abs(face - np.median(gap))) > 5:
            return False
    return True


def prove_home(anchor, before, after, held_pair, released, images):
    if len(images) != 2 or not same_home(anchor, before) or not same_home(before, after):
        return False
    if not same_home(anchor, after):
        return False
    a, b = (_oriented_centers(v.cards, "right") for v in (before, after))
    if not held_rebound_proof(a, b, held_pair, released, edge_center=a[-1]):
        return False
    return all(_exposed_empty(image, -a[-1] - dx)
               for image, (_, dx) in zip(images, held_pair, strict=True))
