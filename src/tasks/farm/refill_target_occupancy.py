"""Evidence confined to the pending slot selected for the next Store."""
from typing import NamedTuple

from .seed_presets import Stack

class RefillTargetArrival(NamedTuple):
    """Existing three-field join, but authorization never extends to later cells."""
    slot: int
    grid: tuple
    tick: int

def _known_grid(grid):
    return isinstance(grid, tuple) and len(grid) == 12 and all(s is None or isinstance(s, Stack) for s in grid)

def _same_identity(a, b):
    return (a is b is None) or (a is not None and b is not None and a.seed == b.seed)

def observed_refill_target(before, after, slot):
    if (
        not _known_grid(before) or not _known_grid(after)
        or type(slot) is not int or not 1 <= slot <= 12
        or None not in before or before.index(None) != slot - 1 or after[slot - 1] is None
    ):
        return False
    item = after[slot - 1]
    return (
        all(_same_identity(a,b) for a,b in zip(before,after,strict=True) if a is not None)
        and not any(s is not None and s.seed == item.seed for s in before)
        and sum(s is not None and s.seed == item.seed for s in after) == 1
    )

def refill_target_clear_mode(before, after, slot):
    """The old target is absent, with either a real hole or proven compaction."""
    if (
        not _known_grid(before) or not _known_grid(after)
        or type(slot) is not int or not 1 <= slot <= 12 or before[slot - 1] is None
    ):
        return None
    target = before[slot - 1]
    if any(s is not None and s.seed == target.seed for s in after):
        return None
    if after[slot - 1] is None and all(_same_identity(a,b) for a,b in zip(before[:slot - 1],after[:slot - 1],strict=True)):
        return "empty"
    without = (*before[:slot - 1], *before[slot:])
    known = tuple(s for s in without if s is not None)
    if (
        len(known) >= slot and any(before[slot:])
        and all(_same_identity(a,b) for a,b in zip(known,after[:len(known)],strict=True))
    ):
        return "compacted"
    return None
