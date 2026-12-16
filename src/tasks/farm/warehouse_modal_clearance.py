"""Plan target-marker clearance; these projections never authorize a Store."""
from .warehouse_pending import empty_marker_box

# The existing warehouse navigation estimate (plus 5 px alignment slack).
_HALF_PANEL = 221


def marker_clear_after_move(slot, source_x):
    left, _, right, _ = empty_marker_box(slot)
    return source_x + _HALF_PANEL <= left or source_x - _HALF_PANEL >= right


def clearance_stroke(slot, source_x, *, ordinal_start, page_size, stock_size):
    """Choose one existing native mode only where ordered stock gives room."""
    left, _, right, _ = empty_marker_box(slot)
    choices = []
    for direction, needed, unseen, room in (
        ("left", source_x + _HALF_PANEL - left, stock_size - ordinal_start - page_size, source_x - 324),
        ("right", right + _HALF_PANEL - source_x, ordinal_start, 1536 - source_x),
    ):
        if not 8 <= needed <= min(500, 145 * unseen, room):
            continue
        choices.append((needed, direction))
    if not choices:
        return None
    needed, direction = min(choices)
    return direction, "short" if needed <= 170 else "guided", needed
