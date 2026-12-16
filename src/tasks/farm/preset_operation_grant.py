"""The isolated one-click grant. No runtime registration or input dispatch."""

from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID

from .category_plan import CategoryPreset
from .pending_batch_native import _claim_marker
from .pending_replacement import BatchGrid
from .warehouse_store_readback import WAREHOUSE_SLOTS

# Scan-end and refill share one permission. New grants count per physical slot.
MAX_REFILL_EXTRAS = 5
LEGACY_REFILL_EXTRAS = 3


@dataclass(frozen=True, repr=False)
class BatchWithdrawGrant:
    operation: UUID
    initial: BatchGrid
    preset: CategoryPreset | None
    priority: tuple
    deadline: float
    operation_mode: str = "default"
    allow_refill_extra: bool = False
    fill_vacancies: bool = False
    extra_limit: int = 1
    allow_scan_end_extra: bool = False
    refill_per_slot: bool = False
    selection_still_current: object = field(default=None, repr=False, compare=False)

    @property
    def role(self):
        return self.initial.role

    @property
    def scope(self):
        return self.initial.scope



@dataclass(frozen=True, repr=False)
class _NativeBinding:
    intent: BatchWithdrawGrant
    role: bytes = field(repr=False)
    quantity_input: object = field(default=None, repr=False)



def _valid_extra_limit(grant):
    limit = grant.extra_limit
    if type(limit) is not int or not 1 <= limit <= MAX_REFILL_EXTRAS or type(grant.allow_scan_end_extra) is not bool:
        return False
    if (limit > 1 or grant.allow_scan_end_extra) and (
        grant.operation_mode != "default" or grant.allow_refill_extra is not True
    ):
        return False
    per_slot = getattr(grant, "refill_per_slot", False)
    if type(per_slot) is not bool:
        return False
    if per_slot:
        return grant.allow_scan_end_extra and grant.preset is not None and limit == MAX_REFILL_EXTRAS
    if grant.allow_scan_end_extra:
        return grant.preset is not None and limit in (LEGACY_REFILL_EXTRAS, MAX_REFILL_EXTRAS)
    return limit <= LEGACY_REFILL_EXTRAS



def _claim(directory, grant, slot=None, *, refill=False, ordinal=1):
    # An exclusive marker is never overwritten or removed. One per operation,
    # and one per authorized slot before its input, separate from any receipt.
    prefix = Path(directory) / f"seed-native-batch-{grant.operation.hex}"
    if refill and getattr(grant, "refill_per_slot", False) is True:
        if (
            type(slot) is not int
            or not 1 <= slot <= WAREHOUSE_SLOTS
            or Path(f"{prefix}-refill-extra.attempted").exists()
        ):
            return False
        suffix = f"refill-extra-slot-{slot}"
    else:
        suffix = "refill-extra" if refill else ("batch" if slot is None else f"slot-{slot}")
    stem = f"{prefix}-{suffix}"
    if refill:
        if (
            grant.operation_mode != "default"
            or grant.allow_refill_extra is not True
            or not _valid_extra_limit(grant)
            or type(ordinal) is not int
            or not 1 <= ordinal <= grant.extra_limit
        ):
            return False
        # The first marker predates numbered claims. Never jump a gap.
        for n in range(1, ordinal):
            if not Path(f"{stem}{'' if n == 1 else f'-{n}'}.attempted").is_file():
                return False
        if ordinal > 1:
            stem = f"{stem}-{ordinal}"
    path = Path(f"{stem}.attempted")
    return _claim_marker(path, suffix)
