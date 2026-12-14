"""Estimate and classify horizontal motion from seed-strip crops."""

from dataclasses import dataclass
from statistics import median

import cv2
import numpy as np


@dataclass(frozen=True)
class SwipeFrame:
    elapsed_ms: int
    dx: int | None


def _one_way_offset(before, after):
    if before.ndim != 2 or before.shape != after.shape:
        return None
    h, w = before.shape
    if h < 24 or w < 240:
        return None
    y0, y1 = h // 8, 7 * h // 8
    reference = before[y0:y1]
    candidate = after[y0:y1]
    votes = []
    # Sample near both edges too: a fast swipe can leave only a narrow overlap.
    for center in (0.10, 0.21, 0.32, 0.43, 0.54, 0.65, 0.76, 0.87, 0.95):
        left, right = round((center - 0.032) * w), round((center + 0.032) * w)
        needle = reference[:, left:right]
        if needle.std() < 10:
            continue
        corr = cv2.matchTemplate(candidate, needle, cv2.TM_CCOEFF_NORMED)[0]
        match = int(corr.argmax())
        quality = float(corr[match])
        spread = max(5, w // 55)
        rivals = [part.max() for part in (corr[: max(0, match - spread)], corr[match + spread + 1 :]) if part.size]
        if quality >= 0.82 and (not rivals or quality - max(rivals) >= 0.035):
            votes.append(match - left)
    if len(votes) < 2:
        return None
    tolerance = max(4, w // 220)
    center = float(median(votes))
    consensus = [vote for vote in votes if abs(vote - center) <= tolerance]
    # Disallow two plausible alignments; a single outlier can be a clipped card.
    if len(consensus) < 2 or len(votes) - len(consensus) > 1:
        return None
    return round(median(consensus))


def horizontal_offset(before, after):
    """Check both image orders: each anchors patches on different cards."""
    forward = _one_way_offset(before, after)
    backward = _one_way_offset(after, before)
    if forward is None:
        return None if backward is None else -backward
    if backward is None:
        return forward
    if abs(forward + backward) > max(4, before.shape[1] // 220):
        return None
    return round((forward - backward) / 2)


def classify_swipe(samples, *, minimum=8, quiet_ms=260, tolerance=3):
    """Require evidence from the tail, not two repeated frames near startup."""
    valid = [f for f in samples if f.dx is not None]
    if not valid:
        return "unreadable"
    moved = any(f.dx <= -minimum for f in valid)
    if not moved:
        return "unexpected_direction" if any(f.dx >= minimum for f in valid) else "no_motion"
    tail = []
    for f in reversed(samples):
        if f.dx is None or abs(f.dx - valid[-1].dx) > tolerance:
            break
        tail.append(f)
    if len(tail) < 3 or tail[0].elapsed_ms - tail[-1].elapsed_ms < quiet_ms:
        return "moved_unsettled"
    return "settled" if tail[0].dx <= -minimum else "returned"


def short_link(before, after, limit=48):
    # Inertia between adjacent frames is short, unlike the total movement.
    if before.ndim != 2 or before.shape != after.shape or before.shape[0] < 24 or before.shape[1] < 240:
        return None
    h, w = before.shape
    a, b = before[h // 8 : 7 * h // 8], after[h // 8 : 7 * h // 8]
    votes = []
    for center in (0.12, 0.25, 0.38, 0.51, 0.64, 0.77, 0.9):
        left, right = round((center - 0.032) * w), round((center + 0.032) * w)
        x0, x1 = max(0, left - limit), min(w, right + limit)
        needle = a[:, left:right]
        if needle.std() < 10:
            continue
        scores = cv2.matchTemplate(b[:, x0:x1], needle, cv2.TM_CCOEFF_NORMED)[0]
        best = int(scores.argmax())
        rivals = [s.max() for s in (scores[: max(0, best - 4)], scores[best + 5 :]) if s.size]
        if scores[best] >= 0.86 and (not rivals or scores[best] - max(rivals) >= 0.025):
            votes.append((center, x0 + best - left))
    if len(votes) < 3:
        return None
    mid = median(v for _, v in votes)
    supported = [(c, v) for c, v in votes if abs(v - mid) <= 2]
    if len(supported) < 3 or len(supported) * 4 < len(votes) * 3 or supported[-1][0] - supported[0][0] < 0.25:
        return None
    return round(median(v for _, v in supported))


def chain_offsets(images, *, commanded=None, elapsed_ms=None):
    """Reconstruct movement from a strong anchor and cross-checked short links."""
    if len(images) < 5:
        return None
    anchor = _one_way_offset(images[0], images[1])
    reverse = _one_way_offset(images[1], images[0])
    deferred_anchor_check = False
    pending_pitch_check = False
    if anchor is None or reverse is None:
        # Known short mouse command plus two independent early alignments
        # can disambiguate a repeated-card pitch when the forward matcher fails.
        if commanded is None or commanded > 350:
            return None
        first = horizontal_offset(images[0], images[1])
        if first is None:
            return None
        pending_pitch_check = abs(first + commanded) > 18 and abs(first - round(156.6) + commanded) <= 18
        if not pending_pitch_check:
            if abs(first + commanded) > 18:
                return None
            for target, limit in ((2, 48), (3, 84)):
                second = horizontal_offset(images[0], images[target])
                if second is None:
                    continue
                link = short_link(images[1], images[target], limit=limit)
                back = short_link(images[target], images[1], limit=limit)
                if (
                    link is None
                    or back is None
                    or abs(first + link - second) > 2
                    or abs(link + back) > 2
                    or not -limit <= link <= 0
                ):
                    return None
                break
            else:
                deferred_anchor_check = True
        anchor, reverse = first, -first
    if anchor > -8 or abs(anchor + reverse) > 2:
        return None
    width = images[0].shape[1]
    offsets = [anchor]
    for i in range(2, len(images)):
        delta = short_link(images[i - 1], images[i])
        back = short_link(images[i], images[i - 1])
        if delta is None or back is None or abs(delta + back) > 2 or delta > 3:
            return None
        value = offsets[-1] + delta
        if not -width // 2 <= value <= -8:
            return None
        if i >= 3:
            alternate = short_link(images[i - 2], images[i], limit=84)
            if alternate is None or abs(offsets[-2] + alternate - value) > 3:
                return None
        offsets.append(value)
    if deferred_anchor_check:
        # Look beyond the initial frames, but never accept a periodic alias
        # in place of an independent absolute match.
        for i in range(4, len(images)):
            direct = horizontal_offset(images[0], images[i])
            if direct is not None and abs(direct - offsets[i - 1]) <= 2:
                break
        else:
            return None
    if pending_pitch_check:
        if elapsed_ms is None or len(elapsed_ms) != len(offsets):
            return None
        samples = [
            SwipeFrame(int(ms), horizontal_offset(images[0], im))
            for ms, im in zip(elapsed_ms, images[1:], strict=False)
        ]
        return disambiguate_short_chain(offsets, samples, commanded=commanded)
    return offsets


def verify_late_anchor(samples, images, *, max_shift, geometry_ok, pitch=None):
    """Recover a missing final direct match only with independent stable-tail evidence."""
    if len(images) != len(samples) + 1 or len(samples) < 5:
        return None
    tail = samples[-4:]
    if tail[-1].elapsed_ms - tail[0].elapsed_ms < 500:
        return None
    early = next((s.dx for s in samples[:2] if s.dx is not None and s.dx <= -60), None)
    readings = [s.dx for s in tail if s.dx is not None]
    plausible = [d for d in readings if 8 <= -d <= max_shift]
    if pitch is not None and early is not None:
        plausible = [d for d in plausible if early - 95 <= d <= early + 12]
    if len(plausible) < 2 or max(plausible) - min(plausible) > 3:
        return None
    extras = [d for d in readings if d not in plausible]
    if extras and (
        pitch is None
        or early is None
        or len(extras) >= len(plausible)
        or any(abs(abs(d - median(plausible)) - pitch) > 4 for d in extras)
    ):
        return None
    for old in images[-4:-1]:
        forward = short_link(old, images[-1], limit=8)
        backward = short_link(images[-1], old, limit=8)
        if forward is None or backward is None or abs(forward) > 3 or abs(backward) > 3:
            return None
    dx = round(median(plausible))
    if early is not None and dx - early > 35:
        return None  # Do not confuse repeated-card pitch with small progress.
    return dx if geometry_ok(dx) else None


def match_card_art(before, after, before_x, after_x, direction, *, max_shift=520):
    """Find one well-supported alignment using card art even when names are unknown."""
    if before.ndim != 2 or before.shape != after.shape or direction not in ("left", "right") or before.shape[0] < 60:
        return None
    height, width = before.shape
    top, bottom = round(height * 0.17), round(height * 0.78)
    support = []
    for candidate in sorted(
        {b - a for a in before_x for b in after_x if 8 <= (a - b if direction == "left" else b - a) <= max_shift}
    ):
        if support and any(abs(candidate - dx) <= 3 for dx, _, _ in support):
            continue
        pairs = [
            (a, b)
            for a in before_x
            for b in after_x
            if abs(b - a - candidate) <= 3 and 46 <= a < width - 46 and 46 <= b < width - 46
        ]
        if len(pairs) < 4:
            continue
        scores = []
        for a, b in pairs:
            aa = before[top:bottom, a - 45 : a + 45]
            bb = after[top:bottom, b - 45 : b + 45]
            if aa.std() < 12 or bb.std() < 12:
                break
            scores.append(float(cv2.matchTemplate(aa, bb, cv2.TM_CCOEFF_NORMED)[0, 0]))
        if len(scores) != len(pairs):
            continue
        dx = round(median(b - a for a, b in pairs))
        if not any(abs(dx - existing) <= 6 for existing, _, _ in support):
            support.append((dx, median(scores), sum(score >= 0.97 for score in scores)))
    ranked = sorted(support, key=lambda entry: entry[1], reverse=True)
    if not ranked:
        return None
    dx, quality, strong = ranked[0]
    if quality < 0.97 or strong < 3 or (len(ranked) > 1 and quality - ranked[1][1] < 0.055):
        return None
    return dx


def disambiguate_short_chain(offsets, samples, *, commanded, pitch=156.6):
    """Reject an early anchor one card short unless the real track is corroborated."""
    if len(offsets) != len(samples) or not offsets:
        return None
    if abs(offsets[0] + commanded) <= 18:
        return offsets
    correction = round(pitch)
    if abs(offsets[0] - correction + commanded) > 18:
        return None
    corrected = [dx - correction for dx in offsets]
    # Two independent direct matches over time, plus the already checked
    # adjacent-frame chain. A terminal reading on its own cannot select a pitch.
    support = [
        f.elapsed_ms for f, dx in zip(samples, corrected, strict=False) if f.dx is not None and abs(f.dx - dx) <= 4
    ]
    if len(support) < 2 or support[-1] - support[0] < 220:
        return None
    return corrected


def unanchored_home_motion(images):
    """Prove direction only, not distance or coverage, while seeking the left edge."""
    if len(images) < 8:
        return False
    links = []
    for i in range(1, len(images)):
        a, b = short_link(images[i - 1], images[i]), short_link(images[i], images[i - 1])
        if a is None or b is None or abs(a + b) > 2 or a < -2:
            return False
        links.append(a)
        if i >= 2:
            skip = short_link(images[i - 2], images[i], limit=84)
            if skip is None or abs(skip - sum(links[-2:])) > 3:
                return False
    return sum(links) >= 60 and sum(v >= 4 for v in links) >= 4 and all(abs(v) <= 2 for v in links[-3:])


def settle_from_sparse_reads(samples, images, *, commanded, geometry_ok):
    """Project two independent absolute readings through cross-checked short links."""
    if len(samples) != len(images) or len(samples) < 7:
        return None
    path = [0]
    for i in range(1, len(images)):
        dx = short_link(images[i - 1], images[i])
        back = short_link(images[i], images[i - 1])
        if dx is None or back is None or abs(dx + back) > 2 or dx > 2:
            return None
        path.append(path[-1] + dx)
        if i >= 2:
            skip = short_link(images[i - 2], images[i], limit=84)
            if skip is None or abs(path[i] - path[i - 2] - skip) > 3:
                return None
    if samples[-1].elapsed_ms - samples[-4].elapsed_ms < 450 or any(abs(path[-1] - x) > 3 for x in path[-4:]):
        return None
    votes = [
        (f.elapsed_ms, f.dx + path[-1] - p)
        for f, p in zip(samples, path, strict=False)
        if f.dx is not None and f.dx < 0 and abs(f.dx - p + commanded) <= 30
    ]
    if len(votes) < 2 or votes[-1][0] - votes[0][0] < 220:
        return None
    projections = [x for _, x in votes]
    if max(projections) - min(projections) > 4:
        return None
    dx = round(median(projections))
    return dx if geometry_ok(dx) else None


def gradient_card_shift(a, b, A, B, *, max_shift=400):
    """Propose a leftward shift only when card icon edges beat every rival."""
    limit = 650 if a.shape == (86, 1353) else 520
    if a.ndim != 2 or a.shape != b.shape or a.shape[0] != 86 or not 8 <= max_shift <= limit:
        return None

    def features(img):
        img = cv2.GaussianBlur(img, (3, 3), 0).astype(np.float32)
        return [cv2.Sobel(img, cv2.CV_32F, 1, 0, ksize=3), cv2.Sobel(img, cv2.CV_32F, 0, 1, ksize=3)]

    fa, fb = features(a), features(b)
    groups = {}
    for v in sorted({y - x for x in A for y in B if abs(y - x) <= max_shift}):
        if any(abs(v - p) <= 5 for p in groups):
            continue
        pairs = [
            (x, y)
            for x in A
            for y in B
            if abs(y - x - v) <= 3 and 50 <= x < a.shape[1] - 50 and 50 <= y < a.shape[1] - 50
        ]
        if len(pairs) < 4:
            continue
        d = round(median(y - x for x, y in pairs))
        scores = []
        for p, q in pairs:
            cs = []
            for u, w in zip(fa, fb, strict=False):
                left = u[24:65, p - 32 : p + 32]
                right = w[22:67, q - 34 : q + 34]
                if left.std() < 14:
                    break
                cs.append(cv2.matchTemplate(right, left, cv2.TM_CCOEFF_NORMED))
            if len(cs) == 2:
                scores.append(float(((cs[0] + cs[1]) * 0.5).max()))
        if len(scores) >= 4:
            groups[d] = (median(scores), sum(s >= 0.82 for s in scores))
    ranked = sorted(groups.items(), key=lambda kv: kv[1][0], reverse=True)
    if not ranked:
        return None
    d, (score, strong) = ranked[0]
    return (
        d
        if -max_shift <= d <= -8
        and score >= 0.83
        and strong >= 3
        and (len(ranked) == 1 or score - ranked[1][1][0] >= 0.075)
        else None
    )
