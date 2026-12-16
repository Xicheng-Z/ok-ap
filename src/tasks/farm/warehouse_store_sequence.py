"""One-stack storage and checks against fresh observations."""

from collections import Counter
from dataclasses import dataclass
from typing import Protocol

from .seed_presets import Stack
from .warehouse_store_readback import WAREHOUSE_SLOTS, OneStackObservation, resolve_store_amount


@dataclass(frozen=True)
class StoreDialog:
    scope: tuple[int, int]
    frame_number: int
    source: Stack
    target_slot: int
    count: int


@dataclass(frozen=True)
class StorePrecommit:
    """Dialog and fully visible stock/grid independently read from one new frame."""

    dialog: StoreDialog
    warehouse: OneStackObservation


@dataclass(frozen=True)
class VisibleStorePrecommit:
    """Fresh modal proof, never a complete warehouse observation.

    Source, and each listed pending cell, must be independently confirmed
    by the adapter on this dialog frame. Absent cells are unknown; a None
    value requires positive empty-slot evidence. Do not copy observations
    from before opening the modal.
    """

    dialog: StoreDialog
    observed_source: Stack
    visible_pending: tuple[tuple[int, Stack | None], ...]


class StoreControls(Protocol):
    def open_source(self, before: OneStackObservation, source: Stack, slot: int) -> StoreDialog | None:
        """Recheck the source and positively empty slot, then open the dialog."""

    def choose_amount(
        self, previous: StoreDialog, requested: int | None, *, use_max: bool = False
    ) -> StoreDialog | None:
        """Set the exact amount, or read the measured MAX amount within the supplied cap."""

    def observe_precommit(self, selected: StoreDialog) -> StorePrecommit | VisibleStorePrecommit | None:
        """Read only. Return None unless the current source and target are independently verified.

        The live adapter must reject stale frames or changed foreground, capture,
        client dimensions, or session. Visibility is measured, not inferred.
        """

    def store_once(self, selected: StoreDialog) -> OneStackObservation | None:
        """Recheck modal and target; submit at most once; return a fresh readback."""


def _same_dialog(view, before, source, slot, newer_than):
    return (
        isinstance(view, StoreDialog)
        and view.scope == before.scope
        and type(view.frame_number) is int
        and view.frame_number > newer_than
        and view.source == source
        and type(view.target_slot) is int
        and view.target_slot == slot
        and type(view.count) is int
        and 1 <= view.count <= source.count
    )


def verify_precommit(before, selected, evidence, *, slot_is_witness=False):
    """Accept a fresh full view, or verify the source and positive empty target in the modal."""
    if (
        not isinstance(before, OneStackObservation)
        or not isinstance(selected, StoreDialog)
        or not isinstance(evidence, (StorePrecommit, VisibleStorePrecommit))
        or not _same_dialog(evidence.dialog, before, selected.source, selected.target_slot, selected.frame_number)
        or evidence.dialog.count != selected.count
    ):
        return False
    if isinstance(evidence, VisibleStorePrecommit):
        if evidence.observed_source != selected.source or not isinstance(evidence.visible_pending, tuple):
            return False
        seen = set()
        for item in evidence.visible_pending:
            if not isinstance(item, tuple) or len(item) != 2:
                return False
            slot, cell = item
            if (
                type(slot) is not int
                or not 1 <= slot <= WAREHOUSE_SLOTS
                or slot in seen
                or (cell is not None and not isinstance(cell, Stack))
                or cell != before.pending[slot - 1]
            ):
                return False
            seen.add(slot)
        # Only the automatic coordinator reconciles a game-assigned slot.
        # All ordinary or single-slot operations still require the exact target.
        if before.pending[selected.target_slot - 1] is not None:
            return False
        if slot_is_witness is True:
            return any(before.pending[i - 1] is None for i in seen)
        return selected.target_slot in seen
    live = evidence.warehouse
    if not isinstance(live, OneStackObservation):
        return False
    return (
        live.scope == before.scope
        and type(live.frame_number) is int
        and live.frame_number == evidence.dialog.frame_number
        and isinstance(live.stock, tuple)
        and all(isinstance(item, Stack) for item in live.stock)
        and Counter(live.stock) == Counter(before.stock)
        and isinstance(live.pending, tuple)
        and live.pending == before.pending
    )


def checked_store(
    controls, before, source, slot, *, requested, remaining_limit, commit, slot_is_witness=False, use_max=False
):
    """Common gates up to one submission. Each caller must reconcile its own readback."""
    if (
        not isinstance(before, OneStackObservation)
        or not isinstance(source, Stack)
        or type(slot) is not int
        or not 1 <= slot <= WAREHOUSE_SLOTS
        or not isinstance(before.scope, tuple)
        or len(before.scope) != 2
        or any(type(part) is not int or part <= 0 for part in before.scope)
        or type(before.frame_number) is not int
        or before.frame_number <= 0
        or not isinstance(before.stock, tuple)
        or not all(isinstance(item, Stack) for item in before.stock)
        or before.stock.count(source) != 1
        or not isinstance(before.pending, tuple)
        or len(before.pending) != WAREHOUSE_SLOTS
        or not all(item is None or isinstance(item, Stack) for item in before.pending)
        or before.pending[slot - 1] is not None
        or any(item is not None and item.seed == source.seed for item in before.pending)
        or type(use_max) is not bool
        or (
            use_max
            and (
                type(requested) is not int
                or requested != source.count
                or sum(item.seed == source.seed for item in before.stock) != 1
            )
        )
        or (remaining_limit is not None and (type(remaining_limit) is not int or remaining_limit < 1))
        or (
            requested is not None
            and (
                resolve_store_amount(source.count, source.count, requested) is None
                or (not use_max and remaining_limit is not None and requested > remaining_limit)
            )
        )
    ):
        return "preflight_blocked"
    opened = controls.open_source(before, source, slot)
    if not _same_dialog(opened, before, source, slot, before.frame_number):
        return "dialog_unverified"
    selected = (
        controls.choose_amount(opened, requested, use_max=True) if use_max
        else controls.choose_amount(opened, requested)
    )
    if not _same_dialog(selected, before, source, slot, opened.frame_number):
        return "amount_unverified"
    if use_max:
        if not (opened.count < selected.count <= requested or (requested == opened.count == selected.count == 1)):
            return "amount_unverified"
    elif requested is not None and selected.count != requested:
        return "amount_unverified"
    # A MAX click that left the initial number unchanged is not positive
    # evidence of success unless the entire source already fits that amount.
    if requested is None and selected.count == opened.count and selected.count != source.count:
        return "amount_unverified"
    if remaining_limit is not None and selected.count > remaining_limit:
        return "amount_exceeds_demand"
    try:
        evidence = controls.observe_precommit(selected)
        if not verify_precommit(before, selected, evidence, slot_is_witness=slot_is_witness):
            return "precommit_unverified"
    except Exception:
        return "precommit_unverified"
    try:
        return commit(evidence.dialog)
    except Exception:
        return "store_outcome_unknown"
