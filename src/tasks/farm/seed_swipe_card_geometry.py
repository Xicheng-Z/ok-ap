import itertools

import numpy as np


def _drop_edge_reflections(candidates):
    """Discard a weak duplicate only if it shares an edge with a strong pair."""
    return [
        (x, y)
        for x, y, lw, rw in candidates
        if not any(
            (lw == 1 and other_lw >= 3 and y == other_y and abs(x - other_x) <= 6)
            or (rw == 1 and other_rw >= 3 and x == other_x and abs(y - other_y) <= 6)
            for other_x, other_y, other_lw, other_rw in candidates
        )
    ]


def complete_card_centers(crop, *, pitch=156.6, popup_center=None):
    """Detect only complete card rectangles. Input is 1920x1080 QA strip crop."""
    if crop.ndim != 2 or crop.shape not in ((86, 1278), (86, 1353)):
        return None
    # Find the paired bright-card edges using the thin horizontal bands
    # above the icon and just above the count badge; avoid icon content.
    top = crop[:9].mean(axis=0)
    bottom = crop[70:74].mean(axis=0) - crop[78:82].mean(axis=0)

    def edge_scores(v):
        means = np.convolve(v, np.ones(4) / 4, mode="valid")
        return means[5:] - means[:-5]

    te, be = edge_scores(top), edge_scores(bottom)
    lead = np.minimum(te, be)
    trail = np.minimum(-te, -be)

    def peaks(scores):
        mask = np.pad(scores >= 28, (1, 1))
        spans = np.flatnonzero(mask[1:] != mask[:-1]).reshape(-1, 2)
        candidates = []
        for start, end in spans:
            band = scores[start:end]
            if end - start > 13:
                continue
            maxima = np.flatnonzero(band >= band.max() - 0.5)
            candidates.append((round(start + float(maxima.mean())) + 4, end - start))
        return candidates

    left, right = peaks(lead), peaks(trail)
    # Two one-column glints are not enough to establish a rectangle.
    # A genuine near-edge card may still have one narrow edge.
    candidates = [(x, y, lw, rw) for x, lw in left for y, rw in right if 107 <= y - x <= 120 and max(lw, rw) >= 2]
    pairs = _drop_edge_reflections(candidates)
    if popup_center is not None:
        # For one already open popup only. Use the original full-width
        # edge peaks, not a crop with artificial edges or an old coordinate.
        # 28 is the panel_matches_source bound. A second plausible pair is
        # ambiguous, not a missing observation that another frame can erase.
        if type(popup_center) is not int or crop.shape[1] != 1353:
            return None
        local = [(a, b) for a, b in pairs if abs((a + b) / 2 - popup_center) <= 28]
        if len(local) > 1:
            return ()
        if not local or not any((a, b) == local[0] and min(lw, rw) >= 2 for a, b, lw, rw in candidates):
            return None
        a, b = local[0]
        return (round((a + b) / 2),)
    # The wide capture includes the UI mask at its left edge. A card
    # cut by that mask can fake a leading edge: only discard it when a
    # narrower rectangle disagrees with a strong, contiguous card lattice.
    if crop.shape[1] == 1353 and len(pairs) >= 5:
        (first_x, first_y), *rest = pairs
        chain_ok = all(abs(x2 - x1 - pitch) <= 4 for (x1, _), (x2, _) in itertools.pairwise(rest))
        inner_width = np.median([y - x for x, y in rest])
        if (
            chain_ok
            and first_x <= 26
            and first_y - first_x <= inner_width - 5
            and abs(rest[0][0] - first_x - pitch) > 4
        ):
            pairs = rest
    # The viewport fades the trailing line of the last card at the far right.
    # Accept weaker contrast only when both bands agree, seven established
    # rectangles predict its pitch, and a strong leading edge sets its width.
    if crop.shape[1] == 1353 and len(pairs) == 7:
        left_x, right_x = pairs[-1]
        predicted_left = left_x + pitch
        predicted_right = right_x + pitch
        tail = [
            (abs(x - predicted_left) + abs(y - predicted_right), x, y)
            for x, width in left
            if width >= 3 and abs(x - predicted_left) <= 4
            for y in range(min(len(te) + 3, 1349), 1342, -1)
            if abs(y - predicted_right) <= 4 and 107 <= y - x <= 120 and te[y - 4] <= -24 and be[y - 4] <= -36
        ]
        if tail:
            _, x, y = min(tail, key=lambda match: (match[0], te[match[2] - 4]))
            pairs.append((x, y))
    if len(pairs) < 2 or any(a2 <= a1 or abs(a2 - a1 - pitch) > 4 for (a1, _), (a2, _) in itertools.pairwise(pairs)):
        return None
    return tuple(round((a + b) / 2) for a, b in pairs)


def verified_slot_pairs(before, after, dx, *, tolerance=4, max_shift=400):
    """Relate only fully visible slots; never interpret a clipped edge as terminal."""
    if type(dx) is not int or not 8 <= -dx <= max_shift <= 650:
        return ()
    left, right = complete_card_centers(before), complete_card_centers(after)
    if left is None or right is None:
        return ()
    result = []
    for x in left:
        target = x + dx
        if right[0] - tolerance <= target <= right[-1] + tolerance:
            hits = [y for y in right if abs(y - target) <= tolerance]
            if len(hits) != 1:
                return ()
            result.append((x, hits[0]))
    return tuple(result) if len(result) >= 2 else ()


def has_trailing_gutter(crop, *, pitch=156.6):
    """A settled right gutter must fit another card and show no card edges."""
    centers = complete_card_centers(crop, pitch=pitch)
    if centers is None or len(centers) < 4:
        return False
    # Offset safely past the last full card's right border and away from the UI rim.
    start, end = centers[-1] + 71, crop.shape[1] - 12
    # The expanded view can detect the next card by its leading border
    # without fitting an entire additional slot. Keep the narrow strip strict.
    minimum = 0.85 * pitch if crop.shape[1] == 1353 else 1.5 * pitch
    if end - start < minimum:
        return False
    gutter = crop[:, start:end]
    for lo, hi in ((0, 9), (12, 70), (70, 74), (78, 82)):
        band = gutter[lo:hi].mean(axis=0)
        if np.max(np.abs(band[5:] - band[:-5])) > 16:
            return False
    return True


def has_placeholder_gutter(crop, last_x):
    """At the measured next card's leading edge, reject a full card's face.

    Allow a translucent slot outline. A real card has a sharp leading edge
    in both its top band and the bright-face/dark-badge contrast band.
    This is corroboration for a fresh observed rebound, never an endpoint alone.
    """
    if crop.shape != (86, 1353) or type(last_x) is not int:
        return False
    start, end = last_x + 72, crop.shape[1] - 12
    if end - start < 105 or not 0 <= start < end:
        return False
    gap = crop[:, start:end]
    top = gap[:9].mean(axis=0)
    badge = gap[70:74].mean(axis=0) - gap[78:82].mean(axis=0)
    top_jump = top[5:] - top[:-5]
    badge_jump = badge[5:] - badge[:-5]
    if np.any((top_jump >= 24) & (badge_jump >= 24)):
        return False
    # Reject a bright opaque next face even when a smooth lighting filter
    # softens one of its edges.
    return float(np.percentile(top, 90)) < float(crop[:9, last_x - 16 : last_x + 17].mean()) - 12
