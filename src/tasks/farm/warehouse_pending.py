"""Read the 12 pending cells, never the planted field; unknown is not vacant."""

import re
from dataclasses import dataclass

import cv2
import numpy as np

from .category_plan import QUANTITY_LABELS, valid_seed_tier
from .seed_categories import OFFICIAL_TO_PLANNER
from .seed_coverage import IncompleteBackpack
from .seed_presets import Seed, Stack
from .warehouse_art import icon_signature, identify
from .warehouse_reader import _star_votes

# Reuse the 2560x1600 calibration on the normalized 1920x1080 analysis frame.
CENTERS = tuple((x, y) for y in (738, 952) for x in (758, 966, 1174, 1382, 1590, 1798))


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


@dataclass(frozen=True)
class PendingCell:
    slot: int
    stack: Stack | None  # None is reserved for a positive empty marker.


def pending_hidden(slot, modal_boxes):
    x, y = CENTERS[slot - 1]
    left_px, t, r, b = _box(x - 78, y - 160, x + 78, y + 37)
    return any(a < r and left_px < c and u < b and t < v for a, u, c, v in modal_boxes)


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
    x, y = CENTERS[slot - 1]
    label = _box(x - 46, y - 5, x + 46, y + 29)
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
        empty = _two_reads(_patch(frame, _box(x - 46, y - 5, x + 46, y + 29)), recognize)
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


class UnconfirmedGrid(IncompleteBackpack):
    """Window evidence was valid but not all pending cells were confirmed."""

    partial_rows: tuple
    motion_rows: tuple


def confirm_pending_grid(first, second, *, issues=()):
    """Never fill gaps in the 12-cell readback, even when both frames lack them."""
    if (
        not isinstance(first, tuple)
        or not isinstance(second, tuple)
        or len(first) != len(CENTERS)
        or first != second
        or any(
            not isinstance(c, PendingCell) or c.slot != i or (c.stack is not None and not isinstance(c.stack, Stack))
            for i, c in enumerate(first, 1)
        )
    ):

        def known(rows):
            if not isinstance(rows, tuple):
                return {}
            return {
                cell.slot: cell.stack
                for cell in rows
                if isinstance(cell, PendingCell) and type(cell.slot) is int and 1 <= cell.slot <= len(CENTERS)
            }

        a, b = known(first), known(second)
        missing = [str(i) for i in range(1, len(CENTERS) + 1) if i not in a or i not in b]
        changed = [str(i) for i in sorted(a.keys() & b.keys()) if a[i] != b[i]]
        details = []
        if missing:
            details.append("未辨认格：" + "、".join(missing))
            reasons = [f"{slot}格{reason}" for slot, reason in sorted(issues) if str(slot) in missing]
            if reasons:
                details.append("缺读项：" + "、".join(reasons))
        if changed:
            details.append("两帧不一致格：" + "、".join(changed))
        raise UnconfirmedGrid("未确认全部待播格，未撤回种子" + ("；" + "；".join(details) if details else ""))
    return tuple(cell.stack for cell in first)


MAX_PLANTING_DRIFT = 30


def head_count_only(before, after):
    """No reorder or disappearance: only lower quantity in the first occupied cell."""
    if len(before) != len(CENTERS) or len(after) != len(CENTERS):
        return False
    if before == after:
        return True
    head = next((i for i, item in enumerate(before) if item is not None), None)
    if head is None:
        return False
    a, b = before[head], after[head]
    return (
        b is not None
        and a.seed == b.seed
        and b.count > 0
        and 1 <= a.count - b.count <= MAX_PLANTING_DRIFT
        and before[:head] == after[:head]
        and before[head + 1 :] == after[head + 1 :]
    )


def same_pending_cells(before, after):
    """The full views show the same occupied cells and seed identities. Counts may differ."""
    return len(before) == len(after) == len(CENTERS) and all(
        (a is b is None) or (isinstance(a, Stack) and isinstance(b, Stack) and a.seed == b.seed)
        for a, b in zip(before, after, strict=True)
    )


def observed_tail_arrival(before, after, *, counts_may_change=False):
    if not counts_may_change:
        return unexpected_tail_slot(before, after)
    if len(before) != len(after) or len(before) != len(CENTERS) or not before[0] or None not in before:
        return None
    index = before.index(None)
    if any(cell is not None for cell in before[index:]) or after[index] is None:
        return None
    without = (*after[:index], None, *after[index + 1 :])
    return index + 1 if same_pending_cells(before, without) else None


def unexpected_tail_slot(before, after):
    """Only the next empty slot, after all previously verified pending cells."""
    if len(before) != 12 or len(after) != 12 or before[0] is None or None not in before:
        return None
    i = before.index(None)
    if any(cell is not None for cell in before[i:]) or after[i] is None:
        return None
    without = (*after[:i], None, *after[i + 1 :])
    return i + 1 if head_count_only(before, without) else None


def queue_progress(before, after):
    """Bounded background planting: decrement the head, or finish a prefix.

    No gap closing from a middle slot, insertion, reordering or count gain.
    An exhausted head shifts every following stack as one contiguous suffix.
    """
    if head_count_only(before, after):
        return True
    if len(before) != 12 or len(after) != 12:
        return False
    occupied = sum(s is not None for s in before)
    drop = occupied - sum(s is not None for s in after)
    if (
        drop <= 0
        or any(s is None for s in before[:occupied])
        or sum(s.count for s in before if s) - sum(s.count for s in after if s) > MAX_PLANTING_DRIFT
    ):
        return False
    return head_count_only(before[drop:] + (None,) * drop, after)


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


def natural_pending_progress(before, after):
    """A queue can only lose a prefix and/or consume seeds from its new head."""
    if len(before) != 12 or len(after) != 12:
        return False
    if before == after:
        return True
    for drop in range(12):
        if any(s is None for s in before[:drop]):
            break
        suffix = before[drop:] + (None,) * drop
        if suffix == after:
            return True
        old, new = suffix[0], after[0]
        if (
            old is not None
            and new is not None
            and old.seed == new.seed
            and 0 < new.count < old.count
            and after[1:] == suffix[1:]
        ):
            return True
    return all(s is not None for s in before) and after == (None,) * 12
