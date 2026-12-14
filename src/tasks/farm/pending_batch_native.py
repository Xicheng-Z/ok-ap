"""One approved withdrawal operation, optionally followed by an approved fill."""

import logging
import os
from contextlib import suppress
from dataclasses import dataclass, field
from math import isfinite
from pathlib import Path
from time import perf_counter
from uuid import UUID

from .category_plan import CategoryPreset, preview_scanned_quantities
from .pending_minus_readonly import _same_audited_regions, bridge_pending_minus, inspect_latest_minus, minus_point
from .pending_replacement import BatchGrid, _batch_grid_key, confirm_batch_step, stack_key
from .pending_replacement_flow import ClearResult, RemovalNotSent, RemovalStillOccupied, clear_grid_then_plan
from .quantity_input import default_input_binding, verified_input
from .seed_coverage import IncompleteBackpack
from .warehouse_native_apply import NativeSession, WithdrawalBeforeFence, same_integrity
from .warehouse_pending import PendingCell, UnconfirmedGrid, queue_progress
from .warehouse_store_readback import WAREHOUSE_SLOTS

log = logging.getLogger(__name__)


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
    operation_mode: str = "regular"
    allow_refill_extra: bool = False
    fill_vacancies: bool = False
    extra_limit: int = 1
    allow_scan_end_extra: bool = False
    refill_per_slot: bool = False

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
    try:
        with path.open("x", encoding="ascii") as marker:
            marker.write(f"{suffix}\n")
            marker.flush()
            os.fsync(marker.fileno())
    except FileExistsError:
        return False
    return True


def _same_target(session, image, slot, item):
    # A new, positive role / page / item check can replace full-frame pixel
    # equality. Never reuse somebody else's empty cell or an uncertain target.
    from .warehouse_pending import read_visible_pending

    if not session.ready() or not session.reader.is_warehouse(image) or not session.verify_role(image):
        return False
    return read_visible_pending(image, session.reader, session.port.recognize, modal_boxes=(), only_slot=slot) == (
        PendingCell(slot, item),
    )


def dispatch_confirmed_minus(
    session, hit, slot, claim, *, after_sleep, clock, task=None, permitted=None, check_current=None
):
    """Shared one-click path for an already verified pending-minus proof."""
    import win32gui
    import win32process

    task = task if task is not None else session.task
    permitted = permitted if permitted is not None else session.authorized
    binding = session.scope.binding
    hwnd = binding[0]
    executor = task.executor
    method = executor.device_manager.capture_method

    from .warehouse_scan.bound_capture import WarehouseViewport

    viewport = getattr(session, "viewport", None)
    if not isinstance(viewport, WarehouseViewport):
        viewport = WarehouseViewport()
    physical = viewport.point(*hit.point)

    def safe_now():
        return (
            permitted()
            and session.fresh()
            and id(method) == binding[1]
            and executor.method is method
            and same_integrity(win32process.GetWindowThreadProcessId(hwnd)[1])
            and method.get_abs_cords(*physical) == win32gui.ClientToScreen(hwnd, physical)
            and session.fresh()
            and permitted()
        )

    automatic = getattr(getattr(getattr(session, "request", None), "intent", None), "operation_mode", None) in (
        "default",
        "clear",
    )
    audited = session.latest
    try:
        if audited is None or audited.stamp != hit.frame_stamp or not safe_now() or not claim():
            raise IncompleteBackpack("Batch slot approval no longer valid")
    except Exception as exc:
        if automatic:
            raise RemovalNotSent("本格未点击") from exc
        raise
    # A durable filesystem flush can take long enough for auto-planting or
    # a panel change. Require a new frame after the flush, not only the
    # previous capture's timestamp. No retry if the scene has changed.
    claim_finished = clock()
    attempted = False
    phase = "position"

    def dispatch():
        nonlocal attempted, phase
        if attempted:
            raise IncompleteBackpack("减号已调用")
        phase = "target"
        latest = session.take()
        point = minus_point(task.find_feature, latest.snapshot, slot)
        if (
            latest.scope.binding is not session.scope.binding
            or latest.stamp <= claim_finished
            or not (
                _same_audited_regions(audited.snapshot, latest.snapshot)
                or (
                    automatic
                    and (
                        check_current(latest.snapshot)
                        if check_current is not None
                        else _same_target(session, latest.snapshot, slot, hit.item)
                    )
                )
            )
            or point is None
            or max(abs(a - b) for a, b in zip(point, hit.point, strict=False)) > (5 if automatic else 0)
            or not safe_now()
        ):
            raise IncompleteBackpack("Batch target changed after durable claim")
        if automatic:
            # Remain on the verified 24 px minus, even if its centre moved a
            # few pixels. Recheck the actual cursor after the frame/OCR wait.
            phase = "pointer"
            session.port.mouse.require_pointer_target(hwnd, screen)
            if (
                screen != win32gui.ClientToScreen(hwnd, physical)
                or win32api.GetAsyncKeyState(1) & 0x8000
                or not safe_now()
            ):
                raise IncompleteBackpack("撤回目标位置已变化")
        attempted = True
        if (
            session.click(
                *hit.point,
                name="seed_batch_unload_once",
                interval=0,
                down_time=0.055,
                after_sleep=max(0.0, after_sleep - (0.08 if automatic else 0.0)),
            )
            is not True
        ):
            raise IncompleteBackpack("Batch click result unknown")

    if automatic:
        import win32api
        from ok import Logger

        # Reuse the existing 80 ms pre-frame wait for pointer settling. The
        # same 80 ms after the callback comes out of the post-click budget.
        try:
            screen = win32gui.ClientToScreen(hwnd, physical)
            target = win32gui.WindowFromPoint(screen)
            if (
                win32api.GetAsyncKeyState(1) & 0x8000
                or not safe_now()
                or not (target == hwnd or (target and win32gui.IsChild(hwnd, target)))
            ):
                raise IncompleteBackpack("撤回前目标被遮挡")
            session.port.mouse.run_at_window_pos(hwnd, dispatch, *physical, sleep_time=0.08)
            if not attempted:
                raise IncompleteBackpack("未执行减号回调")
        except Exception as exc:
            if attempted:
                # A callback can succeed and then fail while restoring the
                # cursor. Never misreport that as a pre-click cancellation.
                raise IncompleteBackpack("减号调用后结果未确认") from exc
            Logger.get_logger(__name__).info(f"warehouse_apply_remove_preflight slot={slot} sent=0 reason={phase}")
            raise RemovalNotSent("本格未点击") from exc
    else:
        task.sleep(0.08)
        dispatch()
    return round(clock() * 10_000_000)


def _read_removed_tail(session, before, slot, fence):
    """Read up to three passive pairs; prove the tail and any vacated slots."""
    from ok import Logger

    trace = Logger.get_logger(__name__)
    index = slot - 1
    expected = (*before.pending[:index], None, *before.pending[index + 1 :])
    # queue -> (first projection in this pair, new head actually seen).
    # Never publish a hypothetical shift or treat an unreadable cell as empty.
    paths = {expected: (expected, True)}
    vacated = set()
    seen_empty = False
    last_tail = before.pending[index]
    deadline = session.clock() + 12

    def can_reread(attempt):
        return attempt < 2 and session.ready() and session.clock() + 0.12 < deadline

    for attempt in range(3):
        frames, grids = [], []
        try:
            current = session.grid(fence, allow_head=True, frames_out=frames, grids_out=grids, withdrawal_read=True)
        except WithdrawalBeforeFence:
            trace.info(f"warehouse_apply_remove_read slot={slot} pair={attempt + 1} ignored=before_fence")
            if not can_reread(attempt):
                raise
            session.task.sleep(0.12)
            continue
        except UnconfirmedGrid as exc:
            rows = getattr(exc, "partial_rows", None) or getattr(exc, "motion_rows", None)
            if not rows or len(rows) != 2:
                raise
            current = None
        else:
            if len(grids) != 2 or current != grids[-1]:
                raise IncompleteBackpack("未取得两帧完整待播格")
            rows = tuple(tuple(PendingCell(i, v) for i, v in enumerate(grid, 1)) for grid in grids)
        if not session.ready() or any(frame.scope.binding is not before.scope for frame in frames):
            raise IncompleteBackpack(f"撤回后第 {attempt + 1} 组读取窗口或授权已变化")
        if len(frames) != 2 or not fence < round(frames[0].stamp * 10_000_000) < round(frames[1].stamp * 10_000_000):
            raise IncompleteBackpack(f"撤回后第 {attempt + 1} 组画面未在派发后递增")
        # Both frames were checked at capture time before OCR. The first frame
        # must not spend the second frame's OCR budget. A late pair constrains
        # later reads but never supplies an empty-slot receipt by itself.
        now = session.clock()
        first_stamp, last_stamp = (frame.stamp for frame in frames)
        if now < last_stamp:
            raise IncompleteBackpack(f"撤回后第 {attempt + 1} 组读回时钟异常")
        overdue = (
            "deadline"
            if now > deadline
            else "frame_gap"
            if last_stamp - first_stamp > 4
            else "last_frame"
            if now - last_stamp > 4
            else "-"
        )
        late = overdue != "-"
        # This constraint is not a receipt. Preserve even partial observations
        # across the reread so an unrelated change can never be hidden.
        marks = []
        for row_index, row in enumerate(rows):
            if (
                not isinstance(row, tuple)
                or any(
                    not isinstance(c, PendingCell) or type(c.slot) is not int or not 1 <= c.slot <= WAREHOUSE_SLOTS
                    for c in row
                )
                or len({c.slot for c in row}) != len(row)
            ):
                raise IncompleteBackpack("撤回后待播格读数无效")
            known = {c.slot: c.stack for c in row}
            for item in known.values():
                if item is not None:
                    stack_key(item)
            if slot not in known:
                marks.append("missing")
            else:
                tail = known.pop(slot)
                if tail is None:
                    marks.append("empty")
                    seen_empty = True
                elif seen_empty:
                    raise IncompleteBackpack("撤回目标已空后重新出现")
                elif tail == last_tail:
                    marks.append("original")
                elif (
                    not any(expected)
                    and tail.seed == last_tail.seed
                    and tail.count < last_tail.count
                    and queue_progress(before.pending, (*expected[:index], tail, *expected[index + 1 :]))
                ):
                    marks.append("planting")
                    last_tail = tail
                else:
                    raise IncompleteBackpack("撤回目标内容变化")
            next_paths = {}
            occupied_tail = marks[-1] in ("original", "planting")
            for prior, (first, head_seen) in paths.items():
                size = sum(item is not None for item in prior)
                can_shift = not occupied_tail and all(prior[:size])
                for drop in range(size + 1 if can_shift else 1):
                    shifted = prior[drop:] + (None,) * drop
                    if any((v is None) != (shifted[i - 1] is None) for i, v in known.items()):
                        continue
                    candidate = tuple(known.get(i, v) for i, v in enumerate(shifted, 1))
                    if not (queue_progress(prior, candidate) and queue_progress(expected, candidate)):
                        continue
                    if occupied_tail:
                        with_tail = (*candidate[:index], last_tail, *candidate[index + 1 :])
                        if not queue_progress(before.pending, with_tail):
                            continue
                    witnessed = (not late and (not any(candidate) or known.get(1) is not None)) or (
                        not drop and head_seen
                    )
                    if candidate not in next_paths or witnessed:
                        next_paths[candidate] = (candidate if row_index == 0 else first, witnessed)
                    if not drop:
                        # Missing neighbours alone cannot force a shift. Defer
                        # optional movement until a visible cell requires it.
                        break
            if not next_paths:
                raise IncompleteBackpack("队首以外的待播格变化、移位或数量变化超限")
            paths = next_paths
            if not late:
                vacated.update(i for i, v in known.items() if v is None)
        fence = round(frames[-1].stamp * 10_000_000)
        empty_pair = marks == ["empty", "empty"]
        if attempt or not empty_pair or current is None or late:
            trace.info(
                f"warehouse_apply_remove_read slot={slot} pair={attempt + 1} "
                f"target={'/'.join(marks)} complete={current is not None} overdue={overdue} "
                f"first_age_ms={round((now - first_stamp) * 1000)} last_age_ms={round((now - last_stamp) * 1000)}"
            )
        resolved = False
        if len(paths) == 1:
            latest, (first, head_seen) = next(iter(paths.items()))
            resolved = head_seen and all(
                i in vacated
                for i, (old, new) in enumerate(zip(expected, latest, strict=False), 1)
                if old is not None and new is None
            )
        if not late and empty_pair and resolved and (current is not None or attempt or latest == expected):
            # When a partial pair also shows head motion, take one extra
            # observation for contradictory movement. Never demand a full
            # neighbour row here, even for the last slot. Before the sweep
            # a separate full pair is mandatory, not these carried values.
            after = BatchGrid(before.scope, fence, latest, before.role, first)
            confirm_batch_step(before, after)
            return after, frames[-1] if current is not None else None
        if can_reread(attempt):
            session.task.sleep(0.12)
            continue
        if late:
            raise IncompleteBackpack("撤回后两帧读取超时，未补点")
        if not resolved:
            raise IncompleteBackpack("前移后原位置未确认，未补点")
        if "missing" in marks:
            raise IncompleteBackpack("撤回目标仍有缺读，未补点")
        if "empty" in marks:
            raise IncompleteBackpack("撤回目标未稳定读空，未补点")
        raise RemovalStillOccupied(f"第 {slot} 格三轮读回仍有种子")


def execute_batch_withdrawal(
    task, grant, *, active, journal_dir, clock=perf_counter, after_clear=None, on_scan_arrivals=None
):
    """A withdrawal alone never authorizes a deposit."""
    if (
        not isinstance(grant, BatchWithdrawGrant)
        or grant.operation_mode not in ("regular", "default", "clear")
        or not callable(active)
        or not isinstance(grant.operation, UUID)
        or grant.operation.version != 4
        or type(grant.deadline) not in (float, int)
        or not isfinite(grant.deadline)
        or (grant.preset is not None and not isinstance(grant.preset, CategoryPreset))
    ):
        return ClearResult("invalid_grant")

    capability = None
    # Standalone clear uses the same queue-aware readbacks and swipe path,
    # but may never authorize re-filling or an additional mid-fill withdrawal.
    clear_only = grant.operation_mode == "clear"
    if (
        not _valid_extra_limit(grant)
        or type(grant.fill_vacancies) is not bool
        or (grant.fill_vacancies and grant.operation_mode != "default")
    ):
        return ClearResult("invalid_grant")
    if clear_only and (grant.preset is not None or grant.priority or grant.allow_refill_extra):
        return ClearResult("invalid_grant")
    default = grant.operation_mode in ("default", "clear")

    def bound_input(proof=None):
        return (
            default_input_binding(task.executor, grant.initial, proof)
            if default
            else verified_input(task.executor, grant.initial)
        )

    def permitted():
        now = clock()
        return (
            type(now) in (float, int)
            and isfinite(now)
            and now < grant.deadline
            and active() is True
            and (capability is None or bound_input(capability) is capability)
        )

    try:
        _batch_grid_key(grant.initial)
        if not clear_only and default and grant.preset is None:
            return ClearResult("invalid_grant", attempts=0)
        if grant.preset is not None:
            capability = bound_input()
            if capability is None and (default or any(item is not None for item in grant.initial.pending)):
                return ClearResult("replacement_quantity_unverified", attempts=0)
            preview_scanned_quantities(
                grant.preset, grant.preset.resolve_demand(), (), grant.priority, empty_verified=True
            )
        elif grant.priority != ():
            return ClearResult("invalid_grant")
        if not permitted():
            return ClearResult("invalid_grant")
        import win32process

        port = task._bind(expected=grant.scope)
        if default and not same_integrity(win32process.GetWindowThreadProcessId(grant.scope[0])[1]):
            return ClearResult("preflight_unverified", attempts=0)
        session = NativeSession(task, port, _NativeBinding(grant, grant.role, capability), permitted, clock=clock)
        if grant.allow_scan_end_extra and callable(after_clear) and callable(on_scan_arrivals):
            session.on_scan_arrivals = on_scan_arrivals
        if not session.ready() or not permitted():
            return ClearResult("scope_changed")
        if not _claim(journal_dir, grant):
            return ClearResult("already_attempted")
    except Exception:
        return ClearResult("preflight_unverified")

    hit_proof = None
    cached_grid = cached_frame = None

    def safe_checkpoint():
        # Called by the controller between operations, never inside an input.
        nonlocal cached_grid, cached_frame, hit_proof
        if not permitted():
            return False
        if session.ready():
            return True
        if not default:
            return False
        cached_grid = cached_frame = hit_proof = None
        try:
            return session.restore_for_read() and session.ready()
        except Exception:
            return False

    def observe(fence):
        nonlocal cached_grid, cached_frame
        if not default:
            return session.observe_batch_pending(fence)
        frames = []
        grid = session.observe_batch_pending(fence, frames_out=frames)
        cached_grid, cached_frame = grid, frames[-1] if frames else None
        return grid

    def confirm_before(before, slot):
        nonlocal hit_proof
        hit_proof = None
        if (
            type(slot) is not int
            or not 1 <= slot <= WAREHOUSE_SLOTS
            or len(before.pending) != WAREHOUSE_SLOTS
            or not permitted()
            or not session.ready()
        ):
            raise IncompleteBackpack("Batch approval or window changed")

        def same_scope():
            return session.scope.binding if session.ready() else None

        hit = None
        if default and before is cached_grid and cached_frame is not None:
            # Visual change: fall through to the full recognizer below.
            with suppress(IncompleteBackpack):
                hit = bridge_pending_minus(
                    session.take,
                    cached_frame,
                    before.pending,
                    slot,
                    find_feature=task.find_feature,
                    same_scope=same_scope,
                    clock=clock,
                    wait=task.sleep,
                    current_target=lambda frame: _same_target(session, frame, slot, before.pending[slot - 1]),
                )
        if default and hit is None:
            # Verify only the actual target twice. A change in the head or an
            # unrelated missing neighbour cannot invalidate a still-visible tail.
            from .pending_minus_readonly import PendingMinus

            stamp, point = before.frame_number / 10_000_000, None
            for attempt in range(2):
                if attempt:
                    task.sleep(0.08)
                f = session.take()
                if (
                    f.scope.binding is not before.scope
                    or f.stamp <= stamp
                    or not _same_target(session, f.snapshot, slot, before.pending[slot - 1])
                ):
                    break
                seen = minus_point(task.find_feature, f.snapshot, slot)
                if (
                    not seen
                    or (point and max(abs(a - b) for a, b in zip(point, seen, strict=False)) > 5)
                    or not session.fresh()
                ):
                    break
                point, stamp = seen, f.stamp
            else:
                hit = PendingMinus(before.scope, stamp, slot, before.pending[slot - 1], point, before.pending)
        if hit is None:
            try:
                hit = inspect_latest_minus(
                    session.take,
                    reader=session.reader,
                    recognize=port.recognize,
                    find_feature=task.find_feature,
                    role_matches=session.verify_role,
                    same_scope=same_scope,
                    clock=clock,
                    wait=task.sleep,
                )
            except IncompleteBackpack as exc:
                log.info("seed_batch_preflight slot=%d reason=%s", slot, type(exc).__name__)
                raise
        if (
            hit is None
            or hit.binding is not session.scope.binding
            or hit.slot != slot
            or hit.grid != before.pending
            or hit.item != before.pending[slot - 1]
        ):
            log.info("seed_batch_preflight slot=%d reason=target_mismatch", slot)
            raise IncompleteBackpack("Batch target no longer matches")
        ticks = round(hit.frame_stamp * 10_000_000)
        proof = BatchGrid(grant.scope, ticks, hit.grid, grant.role)
        hit_proof = proof, hit
        return proof

    def remove_once(before, slot, item):
        nonlocal hit_proof, cached_grid, cached_frame
        pair, hit_proof = hit_proof, None
        if pair is None and default:
            # A foreground recovery after confirm_before invalidates the
            # cached proof. No dispatch has occurred; re-prove this target.
            before = confirm_before(before, slot)
            pair, hit_proof = hit_proof, None
        if pair is None or before is not pair[0] or slot != pair[1].slot or item != pair[1].item:
            raise IncompleteBackpack("No current batch-minus proof")
        hit = pair[1]
        fence = dispatch_confirmed_minus(
            session,
            hit,
            slot,
            lambda: _claim(journal_dir, grant, slot),
            after_sleep=0.35 if default else 1.0,
            clock=clock,
            task=task,
            permitted=permitted,
        )
        if fence <= before.frame_number:
            raise IncompleteBackpack("Batch dispatch clock moved backwards")
        if not default:
            return observe(fence)
        try:
            cached_grid, cached_frame = _read_removed_tail(session, before, slot, fence)
        except Exception as exc:
            from ok import Logger

            reason = str(exc) if isinstance(exc, IncompleteBackpack) else type(exc).__name__
            Logger.get_logger(__name__).info(f"warehouse_apply_remove_check slot={slot} reason={reason}")
            raise
        return cached_grid

    result = clear_grid_then_plan(
        grant.initial,
        grant.preset,
        priority=grant.priority,
        still_current=safe_checkpoint,
        confirm_before=confirm_before,
        remove_once=remove_once,
        scan_final=session.scan_cleared_batch_stock,
        reread_before=(lambda grid: observe(grid.frame_number)) if default else None,
    )
    if result.status == "rescan_unverified":
        from ok import Logger

        reason = result.detail or "unclassified"
        Logger.get_logger(__name__).info(f"warehouse_apply_scan_failed {reason}")
    if (
        after_clear is not None
        and grant.preset is not None
        and result.status == "replacement_plan_verified"
        and safe_checkpoint()
    ):
        return after_clear(result, session, permitted)
    return result
