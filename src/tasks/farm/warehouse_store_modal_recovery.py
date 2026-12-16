"""Recover one unsubmitted Store target after a proven popup close."""
from dataclasses import dataclass, replace

from .warehouse_pending import CENTERS, observed_tail_arrival


@dataclass(frozen=True)
class ModalRecovery:
    reason: str
    target: int | None = None
    verified: object = None


def _first_open(grid):
    return grid.index(None) + 1 if None in grid else None


def _classify(baseline, observations, slot):
    if len(observations) != 2 or any(len(g) != len(CENTERS) for _, g in observations):
        return "closed_grid_incomplete"
    (a, first), (b, last) = observations
    if not a < b:
        return "closed_frames_not_new"
    x, y = first[slot - 1], last[slot - 1]
    if x is None and y is None:
        return "clear" if _first_open(first) == _first_open(last) == slot else "earliest_vacancy_changed"
    if (
        x is not None and x == y
        and all(observed_tail_arrival(baseline, g, counts_may_change=True) == slot for _, g in observations)
    ):
        return "arrival"
    return "occupied_identity_or_queue_unverified"


def recover_modal_target(session, before, source, controls, *, permitted, read_closed, authorize, withdraw, report):
    """Use the native cancel and withdrawal proofs; no click coordinates or Store."""
    slot = controls.proven_occupied_dismiss_slot
    if (
        type(slot) is not int
        or not 1 <= slot <= len(CENTERS)
        or _first_open(before.pending) != slot
        or before.scope != session.scope.binding
        or before.stock.count(source) != 1
        or session.committed
        or controls.store_attempted
        or controls.store_click_ack
        or controls.dismiss_attempted
        or not controls.open_click_ack
        or not permitted()
        or not session.ready()
    ):
        return ModalRecovery("cancel_proof_or_scope_unverified", slot)
    if not controls.dismiss_unsubmitted(session, source):
        return ModalRecovery("cancel_not_verified", slot)
    if not permitted() or not session.ready() or session.committed:
        return ModalRecovery("cancelled_after_close", slot)

    observed = []
    closed = read_closed(observed, before.frame_number)
    if closed is None or not permitted() or not session.ready() or session.committed:
        return ModalRecovery("plain_warehouse_not_verified", slot)
    state = _classify(before.pending, observed, slot)
    if state == "clear":
        latest, tick = closed
        return ModalRecovery("closed_target_empty", slot, replace(before, pending=latest, frame_number=tick))
    if state != "arrival":
        return ModalRecovery(state, slot)
    if not getattr(session, "allow_extra", False):
        return ModalRecovery("arrival_removal_not_authorized", slot)

    # The original new-tail proof needs four ordered observations, not the
    # initial modal read, not a repeated pair and not a guessed occupant.
    second = []
    checked = read_closed(second, observed[-1][0])
    if (
        checked is None
        or not permitted()
        or not session.ready()
        or session.committed
        or _classify(before.pending, second, slot) != "arrival"
        or observed[-1][0] >= second[0][0]
        or observed[-1][1][slot - 1] != second[-1][1][slot - 1]
    ):
        return ModalRecovery("arrival_not_stable_in_four_frames", slot)
    session.confirmed_extra = None
    session._between_swipes(before, (), (*observed, *second), report, source=source, vacancy=slot)
    event = session.confirmed_extra
    if not event or event != (slot, checked[0], checked[1]):
        return ModalRecovery("native_arrival_proof_unverified", slot)
    item = event[1][slot - 1]
    if not authorize(slot, item, event):
        return ModalRecovery("old_stack_or_cleanup_limit_protected", slot)
    after = withdraw()
    if (
        after is None or not permitted() or not session.ready() or session.committed
        or after.scope != before.scope or after.frame_number <= checked[1]
        or _first_open(after.pending) != slot
    ):
        return ModalRecovery("arrival_empty_receipt_unverified", slot)
    return ModalRecovery("arrival_removed_same_target_empty", slot, after)
