"""Read the 12 pending cells, never the planted field; unknown is not vacant."""

import re

import cv2
import numpy as np

from .pending_grid_model import (
    CENTERS as CENTERS,
    MAX_PLANTING_DRIFT as MAX_PLANTING_DRIFT,
    PendingCell as PendingCell,
    UnconfirmedGrid as UnconfirmedGrid,
    confirm_pending_grid as confirm_pending_grid,
    head_count_only as head_count_only,
    same_pending_cells as same_pending_cells,
    observed_tail_arrival as observed_tail_arrival,
    unexpected_tail_slot as unexpected_tail_slot,
    queue_progress as queue_progress,
    natural_pending_progress as natural_pending_progress,
)
from .category_plan import QUANTITY_LABELS, valid_seed_tier
from .seed_categories import OFFICIAL_TO_PLANNER
from .seed_coverage import IncompleteBackpack
from .seed_presets import Seed, Stack
from .warehouse_art import icon_signature, identify
from .warehouse_page_reader import _star_votes



def _box(x1, y1, x2, y2):
    return round(x1 * 0.75), round(y1 * 0.75 - 60), round(x2 * 0.75), round(y2 * 0.75 - 60)


def _patch(frame, box):
    x1, y1, x2, y2 = box
    return frame[y1:y2, x1:x2]


def _two_reads(patch, recognize, *, minimum=0.97, seen=None):
    labels = []
    for factor in (2, 3):
        scaled = cv2.resize(patch, None, fx=factor, fy=factor, interpolation=cv2.INTER_CUBIC)
        out = recognize(scaled)
        if not isinstance(out, (tuple, list)) or len(out) != 1:
            return None
        stage = out[0]
        if not isinstance(stage, (tuple, list)) or len(stage) != 2:
            return None
        name, confidence = stage
        if (
            not isinstance(name, str)
            or not isinstance(confidence, (int, float, np.floating))
            or not minimum <= confidence <= 1
        ):
            return None
        labels.append(name.strip())
        if seen is not None:
            seen.add(labels[-1])
    return labels[0] if labels[0] == labels[1] else None


def _digits_clear(patch):
    gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
    margin = max(2, round(gray.shape[1] * 0.06))
    return not np.any(((gray[:, :margin] >= 205).sum(axis=0) >= 2) | ((gray[:, -margin:] >= 205).sum(axis=0) >= 2))



def pending_hidden(slot, modal_boxes):
    x, y = CENTERS[slot - 1]
    left_px, t, r, b = _box(x - 78, y - 160, x + 78, y + 37)
    return any(a < r and left_px < c and u < b and t < v for a, u, c, v in modal_boxes)


def empty_marker_box(slot):
    x, y = CENTERS[slot - 1]
    return _box(x - 46, y - 5, x + 46, y + 29)


def exposed_empty_marker(frame, slot, recognize, modal_boxes):
    """Read the full Add label, never infer a vacancy from a visible corner.

    The quantity dialog detector already pads the actual panel by 8px.
    Partial markers (even a one-pixel intersection) stay unusable.
    """
    if (
        type(slot) is not int
        or not 1 <= slot <= len(CENTERS)
        or not isinstance(frame, np.ndarray)
        or frame.shape != (1080, 1920, 3)
        or frame.dtype != np.uint8
        or frame.flags.writeable
        or not isinstance(modal_boxes, tuple)
        or len(modal_boxes) != 1
    ):
        return False
    panel = modal_boxes[0]
    if (
        not isinstance(panel, tuple)
        or len(panel) != 4
        or any(type(v) is not int for v in panel)
        or not 0 <= panel[0] < panel[2] <= 1920
        or not 0 <= panel[1] < panel[3] <= 1080
    ):
        return False
    label = empty_marker_box(slot)
    left_px, t, r, b = label
    a, u, c, v = panel
    return not (a < r and left_px < c and u < b and t < v) and _two_reads(_patch(frame, label), recognize) == "待添加"


def minus_center(x, y):
    return round((x - 65) * 0.75), round((y - 107) * 0.75 - 60)


def _pending_quantity(badge, recognize):
    """Keep the complete number; only change the outside padding on a miss."""
    if not _digits_clear(badge):
        return None, "数量边缘"
    seen = set()
    for padding in (0, 3):
        patch = badge if not padding else cv2.copyMakeBorder(badge, 0, 0, padding, padding, cv2.BORDER_REPLICATE)
        label = _two_reads(patch, recognize, seen=seen)
        if len(seen) > 1:
            return None, "数量冲突"
        if label is not None and re.fullmatch(r"[1-9][0-9]{0,5}", label):
            return int(label), None
    return None, "数量"


def read_visible_pending(frame, reader, recognize, *, modal_boxes, only_slot=None, issues=None):
    """Call after proving warehouse layout and, if present, the entire modal bounds."""
    if (
        not isinstance(frame, np.ndarray)
        or frame.shape != (1080, 1920, 3)
        or frame.dtype != np.uint8
        or frame.flags.writeable
        or not isinstance(modal_boxes, tuple)
    ):
        return ()
    for rect in modal_boxes:
        if (
            not isinstance(rect, tuple)
            or len(rect) != 4
            or any(type(v) is not int for v in rect)
            or not 0 <= rect[0] < rect[2] <= 1920
            or not 0 <= rect[1] < rect[3] <= 1080
        ):
            return ()
    result = []
    for slot, (x, y) in enumerate(CENTERS, 1):
        if only_slot is not None and only_slot != slot:
            continue
        if pending_hidden(slot, modal_boxes):
            continue
        empty = _two_reads(_patch(frame, empty_marker_box(slot)), recognize)
        if empty == "待添加":
            result.append(PendingCell(slot, None))
            continue
        # Only the unobstructed grid can use the current slot's own minus
        # as a local anchor. Never move clicks or use an adjacent slot.
        dx = dy = 0
        feature = getattr(reader, "pending_feature", None)
        if not modal_boxes and callable(feature):
            from .pending_minus_readonly import minus_point

            point = minus_point(feature, frame, slot)
            if point is not None:
                cx, cy = minus_center(x, y)
                dx, dy = point[0] - cx, point[1] - cy

        def aligned(x1, y1, x2, y2, *, dx=dx, dy=dy):
            left_px, t, r, b = _box(x1, y1, x2, y2)
            return frame[t + dy : b + dy, left_px + dx : r + dx]

        crop = aligned(x - 70, y - 115, x + 70, y - 12)
        pending_classifier = getattr(reader, "classify_pending_icon", None)
        if pending_classifier is None:
            icon = reader.classify_icon(crop)
        else:
            colour = identify(icon_signature(frame, x + dx / 0.75, y + dy / 0.75, backpack=False), False)
            icon = pending_classifier(crop, wheat_colour=colour == "wheat", pepper_colour=colour == "wolf_pepper")
        seed = OFFICIAL_TO_PLANNER.get(icon)
        grade = _star_votes(frame, round(x * 0.75) + dx, ref_y=y + dy / 0.75, pending=True)
        if grade is None and icon in ("flax", "cotton"):
            # Exact non-starred kinds only; a weak or ambiguous blue marking
            # must not be treated as a zero-tier stack.
            b, g, red = aligned(x - 48, y - 11, x + 47, y + 12).astype(np.int16).transpose(2, 0, 1)
            if not np.any((b - red > 24) & (g - red > 6) & (b >= 160)):
                grade = 0
        if seed is None or not valid_seed_tier(seed, grade):
            if issues is not None:
                issues.add((slot, "图标或空格字样" if seed is None else "星级"))
            continue
        qty, reason = _pending_quantity(aligned(x - 30, y + 13, x + 30, y + 38), recognize)
        if qty is not None:
            result.append(PendingCell(slot, Stack(Seed(QUANTITY_LABELS[seed], grade), qty)))
        elif issues is not None:
            issues.add((slot, reason))
    return tuple(result)











def read_pending_pair(take, *, reader, recognize, same_scope, clock, wait, observe_role=None, allow_head=False):
    """Read two distinct warehouse frames; no clicks and no scan-cache replay."""
    frames = []
    issues = set()
    binding = same_scope()
    if binding is None:
        raise IncompleteBackpack("未确认待播格所在窗口")
    for i in range(2):
        if i:
            wait(0.08)
        snap = take()
        stamp = snap.stamp
        now = clock()
        if (
            same_scope() is not binding
            or snap.scope.binding is not binding
            or type(stamp) not in (int, float)
            or not 0 <= now - stamp <= 0.8
            or (frames and stamp <= frames[-1][1])
            or not reader.is_warehouse(snap.snapshot)
        ):
            raise IncompleteBackpack("待播格画面或窗口已变化")
        if observe_role is not None:
            observe_role(snap)
        rows = read_visible_pending(snap.snapshot, reader, recognize, modal_boxes=(), issues=issues)
        if same_scope() is not binding:
            raise IncompleteBackpack("待播格画面或窗口已变化")
        frames.append((binding, stamp, rows))
    if allow_head:
        try:
            before = confirm_pending_grid(frames[0][2], frames[0][2], issues=issues)
            after = confirm_pending_grid(frames[1][2], frames[1][2], issues=issues)
        except UnconfirmedGrid as exc:
            if any(len(rows) < len(CENTERS) for _, _, rows in frames):
                # Keep BOTH partial reads for conflict checks, never as a
                # substitute for the next complete pair or a fresh receipt.
                exc.partial_rows = tuple(rows for _, _, rows in frames)
            raise
        if not queue_progress(before, after):
            try:
                confirm_pending_grid(frames[0][2], frames[1][2])
            except UnconfirmedGrid as exc:
                # For a withdrawal only, distinguish a delayed tail animation
                # from conflicting readings. Store receipts still reject both.
                exc.motion_rows = (frames[0][2], frames[1][2])
                raise
    else:
        confirm_pending_grid(frames[0][2], frames[1][2], issues=issues)
    return tuple(frames)


def read_stable_pending_pair(take, *, reader, recognize, same_scope, clock, wait, observe_role=None):
    """Read only: accept a new stable pair, never combine changing grid cells."""
    deadline = clock() + 12
    for attempt in range(3):
        try:
            return read_pending_pair(
                take,
                reader=reader,
                recognize=recognize,
                same_scope=same_scope,
                clock=clock,
                wait=wait,
                observe_role=observe_role,
            )
        except UnconfirmedGrid as exc:
            if attempt == 2 or clock() + 0.18 >= deadline:
                raise UnconfirmedGrid("待播仍在变化或未读全，未执行操作。" + str(exc)) from exc
            wait(0.18)
