"""Unregistered coordinator for one full replacement. No native input imports."""

from dataclasses import dataclass

from .pending_replacement import (
    BeforeBatchClick,
    PlantingReread,
    _batch_grid_key,
    check_baseline,
    confirm_batch_reread,
    confirm_batch_step,
    plan_after_batch_returns,
    plan_after_clear,
    preview_replacement,
    stock_totals,
    verify_batch_final,
    verify_planting_reread,
    verify_return,
)
from .seed_coverage import IncompleteBackpack
from .seed_presets import Stack
from .warehouse_store_readback import WAREHOUSE_SLOTS


class RemovalStillOccupied(IncompleteBackpack):
    """Last passive pair still saw the pending stack, not a retry permit."""


class RemovalNotSent(IncompleteBackpack):
    """Positive local evidence that the minus dispatch never began."""


@dataclass(frozen=True)
class Returned:
    slot: int
    item: Stack
    frame: int


@dataclass(frozen=True)
class ClearResult:
    status: str
    attempts: int = 1
    returned: tuple[Returned, ...] = ()
    new_plan: object = None
    detail: str = ""
    inventory: object = None


def clear_then_replan(initial, preset, *, priority, still_current, refresh, remove_once, rescan_all):
    """Exercise the workflow with an explicitly injected adapter.

    refresh must confirm a fresh observation under the same scope or
    supply independent pre-dispatch planting evidence. remove_once may
    emit one command and returns fresh, complete backread, never a click ack.
    rescan_all must produce a newly completed whole-inventory observation.
    The application does not register any live adapter for this function.
    """
    try:
        preview_replacement(initial, preset, priority=priority)
    except (ValueError, TypeError, AttributeError):
        return ClearResult("invalid_initial_plan")

    current, attempts, events, receipts = initial, 1, [], []

    def result(status, plan=None):
        return ClearResult(status, attempts, tuple(receipts), plan)

    for _ in range(WAREHOUSE_SLOTS + 1):
        if still_current() is not True:
            return result("scope_changed")
        slot = next((i for i in range(WAREHOUSE_SLOTS, 0, -1) if current.pending[i - 1] is not None), None)
        if slot is None:
            break
        try:
            ready = refresh(current)
            if isinstance(ready, PlantingReread):
                if attempts >= 3:
                    return result("attempt_limit")
                if still_current() is not True or not verify_planting_reread(current, ready):
                    return result("planting_unverified")
                events.append(ready)
                current, attempts = ready.view, attempts + 1
                continue
            check_baseline(ready)
            if (
                current.scope != ready.scope
                or ready.frame_number <= current.frame_number
                or current.pending != ready.pending
                or stock_totals(current.stock) != stock_totals(ready.stock)
            ):
                return result("preflight_changed")
        except Exception:
            return result("preflight_unverified")
        if still_current() is not True:
            return result("scope_changed")
        item = ready.pending[slot - 1]
        try:
            # Once this adapter is invoked, an exception or unexpected result
            # is ambiguous; do not replan from it or issue another removal.
            after = remove_once(ready, slot, item)
            if not verify_return(ready, after, slot, item):
                return result("remove_outcome_unknown")
        except Exception:
            return result("remove_outcome_unknown")
        events.append(after)
        receipts.append(Returned(slot, item, after.frame_number))
        current = after
    if any(cell is not None for cell in current.pending):
        return result("pending_not_empty")
    if still_current() is not True:
        return result("scope_changed")
    try:
        fresh = rescan_all(current)
        if still_current() is not True:
            return result("scope_changed")
        target = plan_after_clear(initial, tuple(events), fresh, preset, priority=priority)
    except Exception:
        return result("rescan_unverified")
    return result("replacement_plan_verified", target)


def clear_grid_then_plan(
    initial, preset, *, priority, still_current, confirm_before, remove_once, scan_final, reread_before=None, verify_clear=None
):
    """Withdraw sequentially, with at most two optional read-only recoveries."""
    current, grids, receipts, attempts = initial, [], [], 1

    def result(status, plan=None, detail=""):
        return ClearResult(status, attempts, tuple(receipts), plan, detail)

    # Mixed terminal contracts must be rejected before any callback or write.
    if verify_clear is not None:
        if preset is not None or scan_final is not None or not callable(verify_clear):
            return result("invalid_initial_plan")
    elif not callable(scan_final):
        return result("invalid_initial_plan")

    try:
        _batch_grid_key(initial)
        if preset is not None:
            preset.resolve_demand()
    except Exception:
        return result("invalid_initial_plan")

    for _ in range(WAREHOUSE_SLOTS + (2 if reread_before else 0)):
        if still_current() is not True:
            return result("scope_changed")
        slot = next((i for i in range(WAREHOUSE_SLOTS, 0, -1) if current.pending[i - 1] is not None), None)
        if slot is None:
            break
        status = None
        try:
            ready = confirm_before(current, slot)
            _batch_grid_key(ready)
            if (
                ready.scope != current.scope
                or ready.role != current.role
                or ready.frame_number <= current.frame_number
                or ready.pending != current.pending
            ):
                status = "preflight_changed"
        except Exception:
            status = "preflight_unverified"
        if status is not None:
            if reread_before is None or attempts >= 3 or still_current() is not True:
                return result(status)
            # No command went out for this slot. Recover only from a fresh
            # unchanged queue or the exact natural front-consumption pattern.
            while attempts < 3:
                attempts += 1
                try:
                    checkpoint = reread_before(current)
                    confirm_batch_reread(current, checkpoint)
                except Exception:
                    if still_current() is not True:
                        return result("scope_changed")
                    continue
                grids.append(BeforeBatchClick(checkpoint))
                current = checkpoint
                break
            else:
                return result(status)
            continue
        if still_current() is not True:
            return result("scope_changed")
        item = ready.pending[slot - 1]
        try:
            after = remove_once(ready, slot, item)
            confirm_batch_step(ready, after)
        except RemovalNotSent:
            return result("remove_not_dispatched")
        except RemovalStillOccupied as exc:
            return result("remove_outcome_unknown", detail=str(exc))
        except Exception:
            return result("remove_outcome_unknown")
        grids.append(after)
        receipts.append(Returned(slot, item, after.frame_number))
        current = after

    if any(cell is not None for cell in current.pending):
        return result("pending_not_empty")
    if still_current() is not True:
        return result("scope_changed")
    if verify_clear is not None:
        # Do not synthesize the final empty observation from the last click.
        try:
            final = verify_clear(current)
            _batch_grid_key(final)
            if (
                final.scope != current.scope
                or final.role != current.role
                or final.frame_number <= current.frame_number
                or any(cell is not None for cell in final.pending)
                or still_current() is not True
            ):
                return result("clear_unverified")
        except Exception:
            return result("clear_unverified")
        return result("clear_verified")
    try:
        final, role = scan_final(current)
        if still_current() is not True:
            return result("scope_changed")
        if preset is None:
            verify_batch_final(initial, grids=tuple(grids), final=final, final_role=role)
            # Display-only cache: publish the observed totals, never predicted
            # credits or a raw observation that could authorize another action.
            from .seed_inventory_display import InventoryDisplay

            try:
                display = InventoryDisplay.from_stock(final.stock)
            except ValueError:
                display = None
            return ClearResult("clear_and_stock_verified", attempts, tuple(receipts), inventory=display)
        plan = plan_after_batch_returns(
            initial, grids=tuple(grids), final=final, final_role=role, preset=preset, priority=priority
        )
    except IncompleteBackpack as exc:
        return result("rescan_unverified", detail=str(exc))
    except Exception:
        return result("rescan_unverified")
    return result("replacement_plan_verified", plan)
