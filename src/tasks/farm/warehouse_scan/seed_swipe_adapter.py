"""Test-only adapter for navigating a verified horizontal seed strip."""

from dataclasses import dataclass
from time import monotonic, sleep


@dataclass(frozen=True)
class Strip:
    left: int
    top: int
    right: int
    bottom: int

    def contains(self, point):
        x, y = point
        return self.left < x < self.right and self.top < y < self.bottom


def drag_seed_strip(
    hwnd,
    strip,
    start,
    end,
    *,
    ready,
    move,
    mouse,
    duration=0.18,
    terminal_pause=0.0,
    can_hold=None,
    wait=sleep,
    clock=monotonic,
    direction="left",
    side_to_side=False,
    settle_before_release=None,
    brake=False,
):
    """Use ok-ap's input layer, not game internals; caller verifies the result.

    'move' is BaseGameTask.move; 'mouse' is src.interaction.mouse.
    'ready' must revalidate the same foreground window and correct strip before
    movement and before pressing. The strip bounds must exclude stock controls.
    """
    if direction not in ("left", "right"):
        return False
    travel = (start[0] - end[0]) * (1 if direction == "left" else -1)
    wide = strip.right - strip.left
    inside_edge = strip.left + wide * 0.25 if direction == "left" else strip.right - wide * 0.25
    outer_edge = strip.right - wide * 0.25 if direction == "left" else strip.left + wide * 0.25
    cross_strip = (
        start[0] >= outer_edge and end[0] <= inside_edge
        if direction == "left"
        else start[0] <= outer_edge and end[0] >= inside_edge
    )
    valid_travel = cross_strip if side_to_side else 20 <= travel <= wide * 0.55
    if (
        not 0.12 <= duration <= 0.8
        or not hwnd
        or not strip.contains(start)
        or not strip.contains(end)
        or start[1] != end[1]
        or not valid_travel
    ):
        return False
    if not ready():
        return False
    if not 0 <= terminal_pause <= (0.15 if side_to_side else 0.08) or (
        terminal_pause and (can_hold is None or duration > 0.48)
    ):
        return False
    move(*start)
    if not ready():
        return False
    started = clock()
    if mouse.click_down(hwnd, *start, key="left") is False:
        return False
    try:
        if side_to_side or brake:
            near_end = (round(start[0] + (end[0] - start[0]) * 0.88), start[1])
            mouse.smooth_drag(hwnd, start, near_end, duration=duration * 0.64)
            if can_hold is not None and not can_hold():
                return False
            mouse.smooth_drag(hwnd, near_end, end, duration=duration * 0.36)
        else:
            mouse.smooth_drag(hwnd, start, end, duration=duration)
        if settle_before_release is not None:
            if can_hold is None or not can_hold() or clock() >= started + 0.82:
                return False
            if not settle_before_release(started + 0.82):
                return False
        if terminal_pause:
            if can_hold is None or not can_hold() or clock() - started + terminal_pause > 0.65:
                return False
            wait(terminal_pause)
            if not can_hold():
                return False
    finally:
        mouse.click_up(hwnd, key="left")
    return True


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
