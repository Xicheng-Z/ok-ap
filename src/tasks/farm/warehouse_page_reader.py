"""Decode one confirmed warehouse frame, not a full inventory.

Input is an immutable physical-pixel BGR client frame from the scanner boundary.
Reuse the upstream seed shop template assets without duplicating them.
The caller supplies native OCR and performs the scope/freshness checks.
"""

import itertools
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from .seed_categories import OFFICIAL_TO_PLANNER
from .seed_swipe_card_geometry import complete_card_centers
from .seed_swipe_quantity import read_badge
from .warehouse_art import corroborate
from .warehouse_card import WarehouseCard as WarehouseCard
from .warehouse_gate import is_warehouse


def _star_votes(frame, x, *, ref_y=1407, pending=False):
    # Port the verified three-cut connected-component check; all votes must agree.
    at = round(x / 0.75)
    left_px, r = (round((at + d) * 0.75) for d in (-48, 47))
    t, b = (round((ref_y + d) * 0.75 - 60) for d in ((-11, 12) if pending else (-10, 13)))
    band = np.asarray(
        Image.fromarray(frame[t:b, left_px:r]).resize((95, 23), Image.Resampling.BILINEAR), dtype=np.int16
    )
    blue, green, red = band.transpose(2, 0, 1)
    votes = []
    for cut in (160, 175, 190) if pending else (195, 205, 215):
        mask = ((blue - red > 24) & (green - red > 6) & (blue >= cut)).astype(np.uint8)
        _, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
        hits = sorted(
            (a + w / 2, y0)
            for a, y0, w, h, size in stats[1:]
            if 4 <= w <= 18 and 4 <= h <= 14 and 5 <= y0 <= 13 and size >= 12
        )
        if not 1 <= len(hits) <= 5 or abs((hits[0][0] + hits[-1][0]) / 2 - 47.5) > 7:
            return None
        if (
            any(not 10 <= v[0] - u[0] <= 19 for u, v in itertools.pairwise(hits))
            or max(y0 for _, y0 in hits) - min(y0 for _, y0 in hits) > 3
        ):
            return None
        votes.append(len(hits))
    return votes[0] if len(set(votes)) == 1 else None



class WarehousePageReader:
    recover_local_crops = False

    resampled_badges = False

    def __init__(self, template_dir, ocr, recognize_digits, *, confirm_role=None):
        self._confirm_role = confirm_role
        self._ocr, self._digits = ocr, recognize_digits
        self._templates = {}
        self._last_frame = None
        for icon in OFFICIAL_TO_PLANNER:
            files = list(Path(template_dir).glob(f"seed_shop_{icon}_1920x1080_*.png"))
            if len(files) != 1:
                raise ValueError(f"Missing or ambiguous seed shop template: {icon}")
            raw = cv2.imdecode(np.frombuffer(files[0].read_bytes(), dtype=np.uint8), cv2.IMREAD_COLOR)
            if raw is None or raw.std(axis=(0, 1)).max() < 1:
                raise ValueError(f"Unreadable seed shop template: {icon}")
            h, w = raw.shape[:2]
            self._templates[icon] = tuple(
                np.asarray(Image.fromarray(raw).resize((round(w * s), round(h * s)), Image.Resampling.BICUBIC))
                for s in (0.75 + i * 0.05 for i in range(13))
            )

    def is_warehouse(self, frame):
        return (
            isinstance(frame, np.ndarray)
            and frame.dtype == np.uint8
            and not frame.flags.writeable
            and is_warehouse(self._ocr, frame)
            and (self._confirm_role is None or self._confirm_role(frame) is True)
        )

    def _icon_scores(self, crop, trim):
        ranked = []
        h, w = crop.shape[:2]
        for icon, candidates in self._templates.items():
            if trim:
                candidates = (t[trim:-trim, trim:-trim] for t in candidates if min(t.shape[:2]) > 2 * trim)
            score = max(
                (
                    float(cv2.matchTemplate(crop, t, cv2.TM_CCOEFF_NORMED).max())
                    for t in candidates
                    if t.shape[0] <= h and t.shape[1] <= w
                ),
                default=-1.0,
            )
            ranked.append((score, icon))
        return sorted(ranked, reverse=True)

    def classify_icon(self, crop, *, interior=False):
        best, runner_up = self._icon_scores(crop, 3 if interior else 0)[:2]
        return best[1] if best[0] >= 0.85 and best[0] - runner_up[0] >= 0.08 else None

    def _identity(self, frame, x):
        crop = frame[908:989, x - 52 : x + 52]
        return corroborate(
            frame,
            x,
            _star_votes(frame, x),
            self.classify_icon(crop),
            lambda: self.classify_icon(crop, interior=True),
            self._icon_scores,
        )

    def _local_identity(self, frame, x, *, evidence=None):
        """Retry only a missing field, on this frame, without shifting any click."""

        def read(at):
            icon, tier = self._identity(frame, at)
            if evidence is not None:
                if icon is not None:
                    evidence.icons.add(icon)
                if tier is not None:
                    evidence.tiers.add(tier)
            return icon, tier

        icon, tier = read(x)
        if not self.recover_local_crops or (icon is not None and tier is not None):
            return icon, tier
        votes = []
        seen_icon, seen_tier = icon, tier
        for dx in (-2, 2, -4, 4):
            alt, stars = read(x + dx)
            if (seen_icon is not None and alt is not None and alt != seen_icon) or (
                seen_tier is not None and stars is not None and stars != seen_tier
            ):
                return icon, tier
            if alt is not None:
                seen_icon = alt
            if stars is not None:
                seen_tier = stars
            if alt is not None and stars is not None:
                votes.append((alt, stars))
        if len(votes) >= 2 and len(set(votes)) == 1:
            return votes[0]
        return icon, tier

    def _local_quantity(self, strip, x, *, evidence=None):
        def digits(image):
            rows = self._digits(image)
            # Do not lose a conflicting positive reading when the other
            # scale or digit footprint rejects the crop.
            if evidence is not None and len(rows) == 1:
                label, confidence = rows[0]
                if isinstance(label, str) and label.isdecimal() and confidence >= 0.97:
                    evidence.quantities.add(label)
            return rows

        recognize = self._digits if evidence is None else digits
        options = {"resampled": True} if self.resampled_badges else {}
        original = read_badge(strip, x, recognize, **options)
        if original is not None or not self.recover_local_crops:
            return original
        # Each reading still requires the normal footprint and both OCR scales.
        votes = [n for dx in (-2, 2, -4, 4) if (n := read_badge(strip, x + dx, recognize, **options)) is not None]
        return votes[0] if len(votes) >= 2 and len(set(votes)) == 1 else None

    def decode_confirmed(self, frame, *, with_quantity=True):
        """Called only after the boundary verifies this exact frame's page marker."""
        if (
            not isinstance(frame, np.ndarray)
            or frame.shape != (1080, 1920, 3)
            or frame.dtype != np.uint8
            or frame.flags.writeable
        ):
            return ()
        strip = frame[921:1029, 259:1612]
        # The motion and quantity readers see the very same frozen WGC buffer.
        if self._last_frame is not frame or (
            with_quantity
            and self.recover_local_crops
            and any(icon is None or tier is None for _, icon, tier in self._icons)
        ):
            centers = complete_card_centers(cv2.cvtColor(strip[9:95], cv2.COLOR_BGR2GRAY))
            if not centers:
                return ()
            icons = []
            for center in centers:
                x = center + 259
                icon, tier = (self._local_identity if with_quantity else self._identity)(frame, x)
                icons.append((x, icon, tier))
            self._icons = tuple(icons)
            self._last_frame = frame
        return tuple(
            WarehouseCard(x, icon, tier, self._local_quantity(strip, x - 259) if with_quantity else None)
            for x, icon, tier in self._icons
        )
