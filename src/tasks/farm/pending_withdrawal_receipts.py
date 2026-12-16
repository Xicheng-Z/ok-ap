"""Validate previously observed pending-tail withdrawal transitions."""

from dataclasses import dataclass, field

from .seed_stack_identity import stack_key


WAREHOUSE_SLOTS = 12

def valid_role_tag(value):
    # role_tag() is an opaque 32-byte, process-local digest, not a UID string.
    return type(value) is bytes and len(value) == 32


@dataclass(frozen=True)
class BatchGrid:
    """Scoped double-frame grid from the future native adapter; not a receipt."""

    scope: tuple
    frame_number: int
    pending: tuple
    role: bytes = field(repr=False)
    withdrawal_first: tuple | None = field(default=None, repr=False)

@dataclass(frozen=True)
class RefreshedWithdrawal(BatchGrid):
    """Two complete live observations, not a projection of the old queue."""

    first_frame_number: int = 0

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

@dataclass(frozen=True)
class BeforeBatchClick:
    """A fresh read only, never a withdrawal receipt."""

    grid: BatchGrid

def confirm_batch_reread(before, after):
    from .pending_grid_model import natural_pending_progress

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
    from .pending_grid_model import natural_pending_progress, observed_tail_arrival, same_pending_cells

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
        from .pending_grid_model import queue_progress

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
        from .pending_grid_model import queue_progress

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
