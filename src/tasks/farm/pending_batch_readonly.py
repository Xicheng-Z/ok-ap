"""Read-only, unregistered bridge for a batch pending-grid checkpoint."""

from .pending_withdrawal_receipts import BatchGrid
from .seed_coverage import IncompleteBackpack
from .warehouse_pending import confirm_pending_grid, read_pending_pair
from .warehouse_role import valid_role_tag


def observe_batch_grid(
    boundary, *, reader, recognize, read_role, expected_role, same_scope, after_tick, clock, wait, frames_out=None
):
    """Use a scoped native capture boundary, with no stock decoder or input.

    after_tick is the monotonic fence for the last checkpoint or caller's
    completed input. Both frames must be newer; the last alone is insufficient.
    """
    binding = same_scope()
    if (
        not isinstance(binding, tuple)
        or len(binding) != 2
        or any(type(x) is not int or x <= 0 for x in binding)
        or not valid_role_tag(expected_role)
        or type(after_tick) is not int
        or after_tick < 0
    ):
        raise IncompleteBackpack("Batch pending-grid context not confirmed")
    roles, frames = [], []

    def capture():
        snap = boundary.capture()
        frames.append(snap)
        return snap

    def observe(snap):
        roles.append(read_role(snap.snapshot))

    first, last = read_pending_pair(
        capture, reader=reader, recognize=recognize, same_scope=same_scope, clock=clock, wait=wait, observe_role=observe
    )
    t1, t2 = (round(row[1] * 10_000_000) for row in (first, last))
    if (
        first[0] is not binding
        or last[0] is not binding
        or same_scope() is not binding
        or not after_tick < t1 < t2
        or roles != [expected_role, expected_role]
    ):
        raise IncompleteBackpack("Batch pending-grid scope, role or frame order changed")
    pending = confirm_pending_grid(first[2], last[2])
    if frames_out is not None:
        frames_out.extend(frames)
    return BatchGrid(binding, t2, pending, expected_role)
