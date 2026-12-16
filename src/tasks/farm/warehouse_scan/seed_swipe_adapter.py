"""Compute drag coordinates for a verified horizontal seed strip; never sends input."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Strip:
    left: int
    top: int
    right: int
    bottom: int

    def contains(self, point):
        x, y = point
        return self.left < x < self.right and self.top < y < self.bottom


def card_drag_points(strip, centers, y, direction, *, travel=129, preferred=1295, edge_margin=0):
    """Start on a detected full card, not a gap between moving cards."""
    if (
        not 0 <= edge_margin <= 90
        or direction not in ("left", "right")
        or not 20 <= travel <= (strip.right - strip.left) * 0.55
    ):
        return None
    sign = -1 if direction == "left" else 1
    for x in sorted(set(centers), key=lambda x: (abs(x - preferred), x)):
        if not strip.left + 55 < x < strip.right - 55:
            continue
        start, end = (x, y), (x + sign * travel, y)
        if (
            strip.contains(start)
            and strip.contains(end)
            and strip.left + edge_margin < end[0] < strip.right - edge_margin
        ):
            return start, end
    return None


def side_drag_points(strip, centers, y, direction, *, edge_margin=45):
    """Start on the farthest supported card on the opposite side; land inside the strip."""
    width = strip.right - strip.left
    if direction not in ("left", "right") or not 0 < edge_margin < width / 4:
        return None
    left = direction == "left"
    end = (strip.left + edge_margin if left else strip.right - edge_margin, y)
    for x in sorted(set(centers), reverse=left):
        start = (x, y)
        if not strip.contains(start) or not strip.contains(end):
            continue
        if not strip.left + 55 < x < strip.right - 55:
            continue
        if x >= strip.right - width / 4 if left else x <= strip.left + width / 4:
            return start, end
    return None


def overlap_drag_points(
    strip, centers, y, direction, travel, *, opposite_side=False, right_origin=False, left_origin=False
):
    left = direction == "left"
    boundary = strip.left if left else strip.right
    preferred = boundary + (travel + 56 if left else -travel - 56)
    if opposite_side:
        # Start on a full card near the far side, never outside the strip.
        preferred = strip.right - 56 if left else strip.left + 56
    if (right_origin and not left) or (left_origin and left):
        return None
    quarter = (strip.right - strip.left) / 4
    if right_origin:
        centers = tuple(x for x in centers if x >= strip.right - quarter)
        preferred = strip.right - 56
    elif left_origin:
        centers = tuple(x for x in centers if x <= strip.left + quarter)
        preferred = strip.left + 56
    return card_drag_points(strip, centers, y, direction, travel=travel, preferred=preferred, edge_margin=45)
