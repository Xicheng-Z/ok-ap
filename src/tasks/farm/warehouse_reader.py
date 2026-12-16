"""Original pending/popup/source controls on the shared read-only reader."""

import cv2
import numpy as np

from .seed_swipe_card_geometry import complete_card_centers
from .warehouse_card import WarehouseCard as WarehouseCard
from .warehouse_page_reader import _star_votes as _star_votes
from .warehouse_pending_reader import WarehousePendingReader


def _right_popup_center(gray, centers, panel_x):
    """Resolve a dim last rectangle, never synthesize one from its pitch.

    Only for an already open popup at the separately confirmed right edge.
    None denotes absence; () denotes incompatible or ambiguous geometry.
    """
    local = complete_card_centers(gray, popup_center=panel_x)
    if local == ():
        return ()
    contrast = gray.astype(np.float32) * 1.25
    enhanced = complete_card_centers(contrast)
    precise = complete_card_centers(contrast, popup_center=panel_x)
    if precise == ():
        return ()
    # An actual measured candidate outside this lattice is not a blank.
    if not enhanced or len(enhanced) != 8:
        return () if local or precise else None
    x = enhanced[-1]
    if (
        enhanced[:-1] != centers
        or abs(x - centers[-1] - 156.6) > 4
        or abs(x - panel_x) > 28
        or any(p and abs(p[0] - x) > 1 for p in (local, precise))
    ):
        return ()
    # Four-column convolution can expand one-column reflections into peaks.
    # Require real interior/exterior contrast in the original dual bands on
    # BOTH sides, even on the existing detector's weak trailing-edge path.
    bands = (gray[:9].mean(axis=0), gray[70:74].mean(axis=0) - gray[78:82].mean(axis=0))
    for direction in (-1, 1):
        edge = x + direction * 57
        inside = edge - direction * np.arange(2, 6)
        outside = edge + direction * np.arange(1, 5)
        if (
            min(inside.min(), outside.min()) < 0
            or max(inside.max(), outside.max()) >= gray.shape[1]
            or any(
                np.median(b[inside]) - np.median(b[outside]) < threshold
                for b, threshold in zip(bands, (14, 22), strict=True)
            )
        ):
            return None
    return (x,)



class WarehouseReader(WarehousePendingReader):
    confirmed_x: int | None = None

    def popup_cards(self, frame, panel, *, evidence=None):
        """Check all centers for ambiguity, decode only the card under this popup."""
        from .warehouse_store_dialog import panel_matches_source

        if (
            not isinstance(frame, np.ndarray)
            or frame.shape != (1080, 1920, 3)
            or frame.dtype != np.uint8
            or frame.flags.writeable
        ):
            return ()
        strip = frame[921:1029, 259:1612]
        gray = cv2.cvtColor(strip[9:95], cv2.COLOR_BGR2GRAY)
        centers = complete_card_centers(gray)
        if not centers and self.recover_local_crops and evidence is not None:
            center = (panel[0] + panel[2]) // 2 - 259
            centers = complete_card_centers(gray, popup_center=center)
            if not centers:
                evidence.missing = centers is None
                evidence.reason = "弹窗来源卡双边线未读全" if evidence.missing else "弹窗来源卡边线不唯一"
                return ()
            evidence.local = True
        aligned = [
            x
            for x in (c + 259 for c in centers or ())
            if 311 <= x <= 1560 and panel_matches_source(panel, (x - 52, 921, x + 52, 1029))
        ]
        if not aligned and centers and len(centers) == 7 and evidence is not None and self.recover_local_crops:
            original = evidence.original.box
            clicked = (original[0] + original[2]) // 2
            if (
                abs(clicked - 1549) <= 5
                and abs(centers[-1] + 259 + 156.6 - clicked) <= 4
                and panel_matches_source(panel, original)
            ):
                tail = _right_popup_center(gray, centers, (panel[0] + panel[2]) // 2 - 259)
                if not tail:
                    evidence.edge_gap = evidence.missing = tail is None
                    evidence.reason = "右端弹窗来源卡双边线未读全" if tail is None else "右端弹窗来源卡边线不唯一"
                    return ()
                x = tail[0] + 259
                if 311 <= x <= 1560 and panel_matches_source(panel, (x - 52, 921, x + 52, 1029)):
                    evidence.local = True
                    aligned = [x]
        if len(aligned) != 1:
            if evidence is not None:
                evidence.reason = "弹窗与来源卡未唯一对齐"
            return ()
        x = aligned[0]
        icon, tier = self._local_identity(frame, x, evidence=evidence)
        quantity = self._local_quantity(strip, x - 259, evidence=evidence)
        return (WarehouseCard(x, icon, tier, quantity),)

    def source_candidates(self, frame, count, *, trace=None):
        """Keep the same full-card and badge gates before expensive template matching."""
        if (
            not isinstance(frame, np.ndarray)
            or frame.shape != (1080, 1920, 3)
            or frame.dtype != np.uint8
            or frame.flags.writeable
        ):
            if trace is not None:
                trace["reason"] = "source_frame_shape_unverified"
            return ()
        strip = frame[921:1029, 259:1612]
        centers = complete_card_centers(cv2.cvtColor(strip[9:95], cv2.COLOR_BGR2GRAY))
        matches = []
        if trace is not None:
            trace.update(cards=len(centers or ()), expected_badge=count)
            if not centers:
                trace["reason"] = "complete_card_geometry_missing"
        for center in centers or ():
            quantity = self._local_quantity(strip, center)
            anchored = trace is not None and self.confirmed_x is not None and abs(center + 259 - self.confirmed_x) <= 5
            if anchored:
                trace["anchored_badge"] = quantity
                if quantity is not None and quantity != count:
                    trace["reason"] = "anchored_badge_mismatch"
            if quantity is None:
                if (
                    self.recover_local_crops
                    and self.confirmed_x is not None
                    and abs(center + 259 - self.confirmed_x) > 5
                ):
                    continue
                if trace is not None:
                    trace.update(reason="badge_unreadable", anchored=anchored)
                return ()
            if quantity == count:
                x = center + 259
                icon, tier = self._local_identity(frame, x)
                if icon is None or tier is None:
                    if self.recover_local_crops and self.confirmed_x is not None and abs(x - self.confirmed_x) > 5:
                        continue
                    if trace is not None:
                        trace.update(reason="icon_or_grade_unreadable", anchored=anchored,
                                     icon_known=icon is not None, grade_known=tier is not None)
                    return ()
                matches.append(WarehouseCard(x, icon, tier, quantity))
        return tuple(matches)
