"""Read-only full-replacement preview and a pure return-to-stock audit."""

from collections import Counter
from dataclasses import dataclass, field

from .pending_withdrawal_receipts import (
    BatchGrid as BatchGrid,
    RefreshedWithdrawal as RefreshedWithdrawal,
    BeforeBatchClick as BeforeBatchClick,
)
from .category_plan import QUANTITY_LABELS, preview_scanned_quantities, valid_seed_tier
from .seed_presets import Stack
from .warehouse_role import valid_role_tag
from .warehouse_store_readback import WAREHOUSE_SLOTS, OneStackObservation

LABEL_TO_KIND = {name: kind for kind, name in QUANTITY_LABELS.items()}


def stack_key(stack):
    if (
        not isinstance(stack, Stack)
        or type(stack.count) is not int
        or stack.count < 1
        or type(stack.seed.stars) is not int
    ):
        raise ValueError("Unconfirmed seed stack")
    kind = LABEL_TO_KIND.get(stack.seed.name)
    if kind is None or not valid_seed_tier(kind, stack.seed.stars):
        raise ValueError("Unconfirmed seed identity")
    return f"{kind}:{stack.seed.stars}"


def check_baseline(view):
    if (
        not isinstance(view, OneStackObservation)
        or not isinstance(view.pending, tuple)
        or not isinstance(view.stock, tuple)
        or len(view.pending) != WAREHOUSE_SLOTS
        or not isinstance(view.scope, tuple)
        or len(view.scope) != 2
        or any(type(x) is not int or x <= 0 for x in view.scope)
        or type(view.frame_number) is not int
        or view.frame_number <= 0
    ):
        raise ValueError("Incomplete stock or pending grid")
    for stack in (*view.stock, *(x for x in view.pending if x is not None)):
        stack_key(stack)


@dataclass(frozen=True)
class Replacement:
    return_to_stock: tuple
    install: tuple
    omitted: tuple
    deficit: int


def preview_replacement(before, preset, *, priority=()):
    # Build a hypothetical allocation only. Returning a stack can merge or
    # reorder stock; its subsequent preflight may only use a fresh scan.
    check_baseline(before)
    pool = (*before.stock, *(stack for stack in before.pending if stack is not None))
    rows = tuple((stack_key(stack), stack.count) for stack in pool)
    plan = preview_scanned_quantities(preset, preset.resolve_demand(), rows, priority, empty_verified=not rows)
    virtual_target = (*plan.selected, *plan.fallback)
    desired, omitted = virtual_target[:WAREHOUSE_SLOTS], virtual_target[WAREHOUSE_SLOTS:]
    if not desired:
        raise ValueError("No confirmed seed fits the new preset")
    remove = tuple(
        (i, before.pending[i - 1]) for i in range(WAREHOUSE_SLOTS, 0, -1) if before.pending[i - 1] is not None
    )
    return Replacement(remove, tuple(desired), tuple(omitted), plan.remaining_deficit)


def verify_return(before, after, slot, expected):
    """Check one expected slot emptied and precisely its seeds returned."""
    try:
        check_baseline(before)
        check_baseline(after)
        stack_key(expected)
    except (ValueError, TypeError, AttributeError):
        return False
    if (
        type(slot) is not int
        or not 1 <= slot <= WAREHOUSE_SLOTS
        or before.scope != after.scope
        or after.frame_number <= before.frame_number
        or before.pending[slot - 1] != expected
        or after.pending != (*before.pending[: slot - 1], None, *before.pending[slot:])
    ):
        return False

    stock = stock_totals(before.stock)
    stock[expected.seed] += expected.count
    return stock == stock_totals(after.stock)


def stock_totals(rows):
    result = Counter()
    for stack in rows:
        result[stack.seed] += stack.count
    return result


@dataclass(frozen=True)
class PlantingReread:
    """Evidence from an independent watcher, not inferred from a missing slot.

    A changed slot after a possibly dispatched input must never use this path.
    No live watcher is registered by the preview build.
    """

    view: OneStackObservation
    verified_planted_slots: tuple[int, ...]
    removal_sent: bool


def verify_planting_reread(before, event):
    if event.removal_sent is not False:
        return False
    new = event.view
    slots = event.verified_planted_slots
    if (
        not isinstance(slots, tuple)
        or not slots
        or any(type(i) is not int or not 1 <= i <= WAREHOUSE_SLOTS for i in slots)
        or len(set(slots)) != len(slots)
    ):
        return False
    try:
        check_baseline(new)
    except (ValueError, TypeError, AttributeError):
        return False
    return (
        before.scope == new.scope
        and new.frame_number > before.frame_number
        and all(before.pending[i - 1] is not None for i in slots)
        and new.pending == tuple(None if i in slots else row for i, row in enumerate(before.pending, 1))
        and stock_totals(new.stock) == stock_totals(before.stock)
    )


def plan_after_clear(initial, readbacks, fresh, preset, *, priority=()):
    """Future replan gate; evidence only, never dispatches any input."""
    check_baseline(initial)
    if not isinstance(readbacks, tuple) or len(readbacks) > WAREHOUSE_SLOTS:
        raise ValueError("Missing verified return")
    before, attempt = initial, 1
    for after in readbacks:
        if isinstance(after, PlantingReread):
            if attempt >= 3 or not verify_planting_reread(before, after):
                raise ValueError("Planting retry rejected or limit reached")
            before, attempt = after.view, attempt + 1
            continue
        slot = next((i for i in range(WAREHOUSE_SLOTS, 0, -1) if before.pending[i - 1] is not None), None)
        if slot is None or not verify_return(before, after, slot, before.pending[slot - 1]):
            raise ValueError("Return credit did not reconcile")
        before = after
    if any(cell is not None for cell in before.pending):
        raise ValueError("Pending cells were not fully reconciled")
    check_baseline(fresh)
    if (
        fresh.scope != before.scope
        or fresh.frame_number <= before.frame_number
        or any(cell is not None for cell in fresh.pending)
        or stock_totals(fresh.stock) != stock_totals(before.stock)
    ):
        raise ValueError("Post-clear full scan mismatch")
    rows = tuple((stack_key(item), item.count) for item in fresh.stock)
    return preview_scanned_quantities(preset, preset.resolve_demand(), rows, priority, empty_verified=not rows)




def _batch_grid_key(grid):
    if (
        not isinstance(grid, BatchGrid)
        or not valid_role_tag(grid.role)
        or not isinstance(grid.scope, tuple)
        or len(grid.scope) != 2
        or any(type(x) is not int or x <= 0 for x in grid.scope)
        or type(grid.frame_number) is not int
        or grid.frame_number <= 0
        or not isinstance(grid.pending, tuple)
        or len(grid.pending) != WAREHOUSE_SLOTS
    ):
        raise ValueError("Incomplete scoped pending grid")
    for item in grid.pending:
        if item is not None:
            stack_key(item)



def confirm_batch_reread(before, after):
    from .warehouse_pending import natural_pending_progress

    _batch_grid_key(before)
    _batch_grid_key(after)
    if (
        after.role != before.role
        or after.scope != before.scope
        or after.frame_number <= before.frame_number
        or not natural_pending_progress(before.pending, after.pending)
    ):
        raise ValueError("Unexpected pending change before batch input")


def _refresh_has_lineage(expected, seen):
    """Keep confirmed identities, natural head progress, or one real tail arrival."""
    from .warehouse_pending import natural_pending_progress, observed_tail_arrival, same_pending_cells

    if same_pending_cells(expected, seen) or natural_pending_progress(expected, seen):
        return True
    tail = next((i for i in range(WAREHOUSE_SLOTS - 1, -1, -1) if seen[i] is not None), None)
    if tail is None or tail == 0:
        return False
    without_arrival = (*seen[:tail], None, *seen[tail + 1 :])
    return observed_tail_arrival(without_arrival, seen, counts_may_change=True) == tail + 1 and (
        same_pending_cells(expected, without_arrival) or natural_pending_progress(expected, without_arrival)
    )


def confirm_batch_step(before, after):
    """Accept only the next tail slot, positively empty on a fresh grid."""
    _batch_grid_key(before)
    _batch_grid_key(after)
    if after.role != before.role or after.scope != before.scope or after.frame_number <= before.frame_number:
        raise ValueError("Stale or out-of-scope batch grid")
    slot = next((i for i in range(WAREHOUSE_SLOTS - 1, -1, -1) if before.pending[i] is not None), None)
    if slot is None:
        raise ValueError("No pending tail to remove")
    expected = (*before.pending[:slot], None, *before.pending[slot + 1 :])
    if isinstance(after, RefreshedWithdrawal):
        from .warehouse_pending import queue_progress

        first = after.withdrawal_first
        first_frame = after.first_frame_number
        _batch_grid_key(BatchGrid(after.scope, first_frame, first, after.role))
        target = before.pending[slot]
        if (
            not before.frame_number < first_frame < after.frame_number
            or any(row[slot] is not None for row in (first, after.pending))
            # Empty physical slot alone could mean that the old tail moved
            # forward when the head finished planting. Prove the former
            # identity is absent everywhere in BOTH complete observations.
            or any(s and s.seed == target.seed for row in (first, after.pending) for s in row)
            or not queue_progress(first, after.pending)
            or not all(_refresh_has_lineage(expected, row) for row in (first, after.pending))
        ):
            raise ValueError("Target or refreshed queue not confirmed")
    elif after.withdrawal_first is None:
        if after.pending != expected:
            raise ValueError("Unexpected pending change in batch")
    else:
        # Only paired automatic withdrawals can allow natural head loss.
        # The former tail must be positively empty on BOTH full reads.
        from .warehouse_pending import queue_progress

        first = after.withdrawal_first
        if not isinstance(first, tuple):
            raise ValueError("Invalid first withdrawal observation")
        for item in first:
            if item is not None:
                stack_key(item)
        if not (
            queue_progress(expected, first)
            and queue_progress(first, after.pending)
            and queue_progress(expected, after.pending)
        ):
            raise ValueError("Unexpected pending change during withdrawal")
    return slot + 1


def confirm_batch_clear(initial, grids):
    """Validate each positive grid transition without reading any stock."""
    _batch_grid_key(initial)
    if not isinstance(grids, tuple) or len(grids) > WAREHOUSE_SLOTS + 2:
        raise ValueError("Invalid withdrawal history")
    before, rereads = initial, 0
    for after in grids:
        if isinstance(after, BeforeBatchClick):
            rereads += 1
            if rereads > 2:
                raise ValueError("Pending reread limit reached")
            confirm_batch_reread(before, after.grid)
            before = after.grid
        else:
            confirm_batch_step(before, after)
            before = after
    if any(x is not None for x in before.pending):
        raise ValueError("Missing a withdrawal grid")
    return before


def verify_batch_final(initial, *, grids, final, final_role):
    """Validate one full scan after the positively cleared pending grid."""
    last = confirm_batch_clear(initial, grids)
    check_baseline(final)
    if (
        not valid_role_tag(final_role)
        or final_role != initial.role
        or final.scope != initial.scope
        or final.frame_number <= last.frame_number
        or any(x is not None for x in final.pending)
        or final.pending != last.pending
    ):
        raise ValueError("Post-clear scan incomplete or out of scope")
    return final


def plan_after_batch_returns(initial, *, grids, final, final_role, preset, priority=()):
    """Plan only from verified current inventory, never inferred return credit."""
    final = verify_batch_final(initial, grids=grids, final=final, final_role=final_role)
    rows = tuple((stack_key(item), item.count) for item in final.stock)
    return preview_scanned_quantities(preset, preset.resolve_demand(), rows, priority, empty_verified=not rows)
