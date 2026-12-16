"""Pure evidence rules for the pending grid; no capture or game input."""

from dataclasses import dataclass

from .seed_coverage import IncompleteBackpack
from .seed_presets import Stack


CENTERS = tuple((x, y) for y in (738, 952) for x in (758, 966, 1174, 1382, 1590, 1798))

@dataclass(frozen=True)
class PendingCell:
    slot: int
    stack: Stack | None  # None is reserved for a positive empty marker.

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
