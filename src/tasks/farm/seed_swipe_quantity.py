"""Strict quantity badge reading; also used to replay historical samples."""

import itertools
import re

import cv2


def _badge_digit_count(gray):
    """Independent check of the digit footprint on the wider native crop."""
    guesses = []
    for cutoff in (165, 175):
        cols = (gray >= cutoff).sum(axis=0)
        indices = (cols >= 3).nonzero()[0].tolist()
        if not indices or indices[0] < 9 or indices[-1] >= gray.shape[1] - 9:
            return None
        widths = [1]
        start = indices[0]
        for a, b in itertools.pairwise(indices):
            if b - a > 2:
                start = b
                widths.append(1)
            else:
                widths[-1] = b - start + 1
        if not 1 <= len(widths) <= 6 or any(w > 10 for w in widths):
            return None
        guesses.append(len(widths))
    return guesses[0] if guesses[0] == guesses[1] else None


def read_badge(crop, center, recognize, *, resampled=False):
    """Require two scalings to agree. This does not establish snapshot freshness."""
    if crop.shape != (108, 1353, 3) or type(center) is not int or not 57 <= center <= 1296:
        return None
    badge = crop[85:106, center - 38 : center + 38]
    digit_count = _badge_digit_count(badge.max(axis=2))
    if digit_count is None and resampled:
        # Fractional reductions can split a rounded zero. Only recover the
        # independent width estimate; both OCR reads below retain the original
        # (not sharpened) pixels, threshold, exact length and equality checks.
        low = cv2.GaussianBlur(badge, (3, 3), 0.8)
        restored = cv2.addWeighted(badge, 1.25, low, -0.25, 0)
        digit_count = _badge_digit_count(restored.max(axis=2))
    if digit_count is None:
        return None
    region = crop[85:106, center - 32 : center + 32]
    counts = []
    for factor in (2, 3):
        image = cv2.resize(region, None, fx=factor, fy=factor, interpolation=cv2.INTER_CUBIC)
        rows = recognize(image)
        if len(rows) != 1:
            return None
        label, confidence = rows[0]
        if not isinstance(label, str) or len(label) != digit_count or re.fullmatch(r"[1-9][0-9]{0,5}", label) is None:
            return None
        if not 0.97 <= confidence <= 1:
            return None
        counts.append(int(label))
    return counts[0] if counts[0] == counts[1] else None
