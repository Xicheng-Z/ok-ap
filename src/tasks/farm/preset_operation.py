"""Isolated one-click apply driver; the standard app does not enable it."""

from dataclasses import replace
from math import isfinite
from time import perf_counter
from uuid import UUID, uuid4

from .category_plan import CategoryPreset, preview_scanned_quantities
from .pending_batch_native import _run_bound_withdrawal
from .pending_replacement import _batch_grid_key
from .pending_replacement_flow import ClearResult
from .preset_operation_fill import fill_cleared
from .preset_operation_grant import (
    MAX_REFILL_EXTRAS, BatchWithdrawGrant, _NativeBinding, _claim, _valid_extra_limit,
)
from .preset_operation_occupancy import _clear_scan_arrivals
from .preset_operation_result import Result, describe_result
from .quantity_input import default_input_binding
from .warehouse_apply_scan import ApplyScanSession

_INITIAL_LIMIT_SECONDS = 120
_JOB_LIMIT_SECONDS = 12 * 60


class PresetApplyDriver:
    """Explicit injection for isolated hosts only, not an automatic task."""

    @staticmethod
    def prepare(task, initial, preset, priority, *, selection_still_current):
        now = perf_counter()
        _batch_grid_key(initial)
        if (
            not isinstance(preset, CategoryPreset)
            or not isinstance(priority, tuple)
            or not 0 <= now - initial.frame_number / 10_000_000 < _INITIAL_LIMIT_SECONDS
            or not callable(selection_still_current)
            or selection_still_current() is not True
            or default_input_binding(task.executor, initial) is None
        ):
            raise ValueError("预设、当前仓库或数字输入方式未确认，未撤回。")
        preview_scanned_quantities(preset, preset.resolve_demand(), (), priority, empty_verified=True)
        return BatchWithdrawGrant(
            uuid4(), initial, preset, priority, now + _JOB_LIMIT_SECONDS, "default",
            allow_refill_extra=True, fill_vacancies=True, extra_limit=MAX_REFILL_EXTRAS,
            allow_scan_end_extra=True, refill_per_slot=True, selection_still_current=selection_still_current,
        )

    @staticmethod
    def run(task, grant, *, active, journal_dir):
        return run_approved(task, grant, active=active, journal_dir=journal_dir)

    describe = staticmethod(describe_result)


def run_approved(task, grant, *, active, journal_dir):
    """Execute only the fixed, explicit, one-use preset grant on the current job."""

    def stop(status):
        return Result(ClearResult(status, attempts=0), status)

    if (
        not isinstance(grant, BatchWithdrawGrant)
        or grant.operation_mode != "default"
        or not isinstance(grant.operation, UUID)
        or grant.operation.version != 4
        or type(grant.deadline) not in (int, float)
        or not isfinite(grant.deadline)
        or not isinstance(grant.preset, CategoryPreset)
        or not isinstance(grant.priority, tuple)
        or grant.allow_refill_extra is not True
        or grant.allow_scan_end_extra is not True
        or grant.refill_per_slot is not True
        or grant.fill_vacancies is not True
        or not _valid_extra_limit(grant)
        or not callable(grant.selection_still_current)
        or not callable(active)
    ):
        return stop("invalid_grant")
    try:
        _batch_grid_key(grant.initial)
        now = perf_counter()
        if (
            not 0 <= now - grant.initial.frame_number / 10_000_000 < _INITIAL_LIMIT_SECONDS
            or not now < grant.deadline <= now + _JOB_LIMIT_SECONDS
            or active() is not True
            or grant.selection_still_current() is not True
        ):
            return stop("invalid_grant")
        capability = default_input_binding(task.executor, grant.initial)
        if capability is None:
            return stop("replacement_quantity_unverified")
        preview_scanned_quantities(
            grant.preset, grant.preset.resolve_demand(), (), grant.priority, empty_verified=True
        )
    except Exception:
        return stop("preflight_unverified")

    owner = None
    prefill = []
    per_slot_serial = {}

    def claim_new_occupant(slot):
        if type(slot) is not int or not 1 <= slot <= 12:
            return False
        ordinal = per_slot_serial.get(slot, 0) + 1
        if not _claim(journal_dir, grant, slot, refill=True, ordinal=ordinal):
            return False
        per_slot_serial[slot] = ordinal
        return True

    def on_arrivals(session, observed):
        return _clear_scan_arrivals(session, observed, claim=claim_new_occupant, record=prefill.append)

    def make_session(port, permitted):
        nonlocal owner
        owner = ApplyScanSession(task, port, _NativeBinding(grant, grant.role, capability), permitted, clock=perf_counter)
        owner.on_scan_arrivals = on_arrivals
        return owner

    def scan_after(session, observation):
        return session.scan_cleared_batch_stock(observation)

    def check_input():
        return default_input_binding(task.executor, grant.initial, capability) is capability

    outcome = _run_bound_withdrawal(
        task, grant, active=active, journal_dir=journal_dir, clock=perf_counter,
        make_session=make_session, check_input=check_input, scan_after=scan_after,
        preset=grant.preset, priority=grant.priority,
    )
    def ready_to_fill():
        if owner is None or outcome.status != "replacement_plan_verified" or not owner.authorized():
            return False
        try:
            return (owner.ready() or (owner.restore_for_read() and owner.ready())) and owner.authorized()
        except Exception:
            return False

    if ready_to_fill():
        result = fill_cleared(outcome, owner, owner.authorized, prior_extra=prefill, claim_extra=claim_new_occupant)
    else:
        if outcome.status == "replacement_plan_verified":
            outcome = replace(outcome, status="scope_changed")
        if prefill:
            outcome = replace(outcome, returned=outcome.returned + tuple(prefill))
        result = Result(outcome, outcome.status, inventory=outcome.inventory, extra_cleared=len(prefill))
    # Volatile display counts only; a summary is never a resume credential.
    try:
        from ok import Logger

        logger = Logger.get_logger(__name__)
        if result.status == "rescan_unverified":
            logger.info(f"warehouse_apply_scan_failed {result.clear.detail or 'unclassified'}")
        logger.info(
            f"warehouse_refill_result status={result.status} returned={len(result.clear.returned)} "
            f"stored={len(result.receipts)} kinds={len({r.item.seed.name for r in result.receipts})} "
            f"scanned={int(result.inventory is not None)} occupied={result.occupied} "
            f"extra_cleared={result.extra_cleared} skipped={len(result.skipped)}"
        )
    except Exception:
        pass
    return result
