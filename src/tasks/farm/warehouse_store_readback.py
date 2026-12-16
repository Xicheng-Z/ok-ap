"""Exact source debit and pending-slot credit checks; no live input."""

from collections import Counter
from dataclasses import dataclass

from .seed_presets import Stack

WAREHOUSE_SLOTS = 12


@dataclass(frozen=True)
class OneStackObservation:
    """Readback contract. A None cell requires positive empty-slot evidence."""

    scope: tuple[int, int]
    frame_number: int
    stock: tuple[Stack, ...]
    pending: tuple[Stack | None, ...]


def resolve_store_amount(source_count, dialog_maximum, requested=None):
    """Return the quantity to verify before pressing Store, or None to stop.

    With no explicit quantity use the game's actual MAX, not the source count.
    Never silently clamp a requested quantity or trust an inconsistent maximum.
    """
    if type(source_count) is not int or type(dialog_maximum) is not int or not 1 <= dialog_maximum <= source_count:
        return None
    if requested is None:
        return dialog_maximum
    return requested if type(requested) is int and 1 <= requested <= dialog_maximum else None


def verify_one_stack_readback(before, after, source, target_slot, *, amount=None):
    """Verify the exact quantity moved into a vacant cell. No input is sent.

    Callers must use complete, independently captured warehouse observations.
    An unknown or incomplete observation must not be converted to empty cells.
    """
    if (
        not isinstance(before, OneStackObservation)
        or not isinstance(after, OneStackObservation)
        or not isinstance(source, Stack)
        or type(target_slot) is not int
        or not 1 <= target_slot <= WAREHOUSE_SLOTS
    ):
        return False
    for view in (before, after):
        if (
            not isinstance(view.scope, tuple)
            or len(view.scope) != 2
            or any(type(v) is not int or v <= 0 for v in view.scope)
            or type(view.frame_number) is not int
            or view.frame_number <= 0
            or not isinstance(view.stock, tuple)
            or not all(isinstance(stack, Stack) for stack in view.stock)
            or not isinstance(view.pending, tuple)
            or len(view.pending) != WAREHOUSE_SLOTS
            or not all(cell is None or isinstance(cell, Stack) for cell in view.pending)
        ):
            return False
    moved = source.count if amount is None else amount
    if type(moved) is not int or not 1 <= moved <= source.count:
        return False
    i = target_slot - 1
    if (
        before.scope != after.scope
        or after.frame_number <= before.frame_number
        or before.pending[i] is not None
        or before.stock.count(source) != 1
    ):
        return False
    expected_stock = Counter(before.stock)
    del expected_stock[source]
    if moved < source.count:
        expected_stock[Stack(source.seed, source.count - moved)] += 1
    expected_pending = (*before.pending[:i], Stack(source.seed, moved), *before.pending[i + 1 :])
    return Counter(after.stock) == expected_stock and after.pending == expected_pending


@dataclass(frozen=True)
class StoreReceipt:
    target_slot: int
    item: Stack
    frame_number: int
    pending_count: int | None = None


def receipt_from_readback(before, after, source, *, amount, expected_slot=None):
    """Describe the observed credit, never the planned slot or click result."""
    if (
        not isinstance(before, OneStackObservation)
        or not isinstance(after, OneStackObservation)
        or not isinstance(before.pending, tuple)
        or not isinstance(after.pending, tuple)
        or len(before.pending) != WAREHOUSE_SLOTS
        or len(after.pending) != WAREHOUSE_SLOTS
        or type(amount) is not int
        or amount < 1
        or (expected_slot is not None and type(expected_slot) is not int)
    ):
        return None
    changed = [i for i, (old, new) in enumerate(zip(before.pending, after.pending, strict=False), 1) if old != new]
    if len(changed) != 1:
        return None
    slot = changed[0]
    if expected_slot is not None and slot != expected_slot:
        return None
    if not verify_one_stack_readback(before, after, source, slot, amount=amount):
        return None
    return StoreReceipt(slot, after.pending[slot - 1], after.frame_number)
