"""Native template/geometry bridge; strictly read-only (no click callback)."""

from dataclasses import dataclass
from math import isfinite

import numpy as np
from ok.feature.Box import Box

from src.data.feature_list import FeatureList

from .seed_coverage import IncompleteBackpack
from .seed_presets import Stack
from .warehouse_pending import CENTERS, confirm_pending_grid, minus_center, read_pending_pair


@dataclass(frozen=True)
class PendingMinus:
    binding: tuple
    frame_stamp: float
    slot: int
    item: Stack
    point: tuple[int, int]
    grid: tuple[Stack | None, ...]


def minus_point(find_feature, frame, slot):
    # A 24 px template in the old 30 px crop allowed only 3 px of drift.
    # Fit the full template at +/-5, then enforce the measured centre.
    if type(slot) is not int or not 1 <= slot <= len(CENTERS) or frame.shape != (1080, 1920, 3):
        return None
    x, y = CENTERS[slot - 1]
    cx, cy = minus_center(x, y)
    # Include a guard ring, so an out-of-range peak cannot clip to the edge.
    hits = find_feature(FeatureList.seed_pending_minus, box=Box(cx - 19, cy - 19, 38, 38), frame=frame, threshold=0.90)
    if len(hits) != 1:
        return None
    a, bh = hits[0].center()
    if type(a) is not int or type(bh) is not int or abs(a - cx) > 5 or abs(bh - cy) > 5:
        return None
    return a, bh


def inspect_latest_minus(take, *, reader, recognize, find_feature, role_matches, same_scope, clock, wait):
    """Find the last occupied cell's minus in two distinct, scoped frames."""
    snapshots = []

    def capture():
        snap = take()
        snapshots.append(snap)
        return snap

    first, last = read_pending_pair(
        capture, reader=reader, recognize=recognize, same_scope=same_scope, clock=clock, wait=wait
    )
    grid = confirm_pending_grid(first[2], last[2])
    slot = next((i for i in range(len(grid), 0, -1) if grid[i - 1] is not None), None)
    if slot is None:
        return None
    if not all(role_matches(snap.snapshot) is True for snap in snapshots):
        raise IncompleteBackpack("未确认同一角色，未点击减号")
    return bridge_pending_minus(
        take, snapshots[-1], grid, slot, find_feature=find_feature, same_scope=same_scope, clock=clock, wait=wait
    )


def bridge_pending_minus(take, checkpoint, grid, slot, *, find_feature, same_scope, clock, wait, current_target=None):
    """Use already-audited OCR only while its exact regions remain unchanged."""
    binding = checkpoint.scope.binding
    audited = checkpoint.snapshot
    stamp, point = checkpoint.stamp, None
    # OCR for the full grid and role can exceed the click-frame deadline.
    # Bridge to two new native frames only by exact equality in every
    # audited title/hint, pending-grid and role strip (no tolerance).
    for i in range(2):
        if i:
            wait(0.08)
        snap = take()
        if (
            snap.scope.binding is not binding
            or same_scope() is not binding
            or type(snap.stamp) not in (int, float)
            or not isfinite(snap.stamp)
            or snap.stamp <= stamp
            or not (
                _same_audited_regions(audited, snap.snapshot)
                or (current_target is not None and current_target(snap.snapshot))
            )
        ):
            raise IncompleteBackpack("复核时待播格、角色区域或窗口变化，未点击减号")
        candidate = minus_point(find_feature, snap.snapshot, slot)
        if candidate is None or (
            point is not None
            and candidate != point
            and (current_target is None or max(abs(a - b) for a, b in zip(point, candidate, strict=False)) > 5)
        ):
            raise IncompleteBackpack(f"第 {slot} 格减号未稳定识别，未点击")
        point, stamp = candidate, snap.stamp
    age = clock() - stamp
    if same_scope() is not binding or not isfinite(age) or not 0 <= age <= 0.8:
        raise IncompleteBackpack("减号识别帧已过期，未点击")
    return PendingMinus(binding, stamp, slot, grid[slot - 1], point, grid)


def _same_audited_regions(old, new):
    if (
        not isinstance(old, np.ndarray)
        or not isinstance(new, np.ndarray)
        or old.shape != (1080, 1920, 3)
        or new.shape != old.shape
        or old.dtype != np.uint8
        or new.dtype != np.uint8
        or old.flags.writeable
        or new.flags.writeable
    ):
        return False
    regions = ((455, 265, 1420, 370), (470, 373, 1435, 690), (124, 1050, 293, 1080))
    return all(np.array_equal(old[t:b, left_px:r], new[t:b, left_px:r]) for left_px, t, r, b in regions)
