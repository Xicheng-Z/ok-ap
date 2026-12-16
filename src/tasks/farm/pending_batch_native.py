"""Native standalone withdrawal; no quantity input or store dispatch."""

import logging
import os
from contextlib import suppress
from dataclasses import dataclass, field
from math import isfinite
from pathlib import Path
from time import perf_counter
from uuid import UUID

from .pending_minus_readonly import _same_audited_regions, bridge_pending_minus, inspect_latest_minus, minus_point
from .pending_replacement import BatchGrid, RefreshedWithdrawal, _batch_grid_key, confirm_batch_step, stack_key
from .pending_replacement_flow import ClearResult, RemovalNotSent, RemovalStillOccupied, clear_grid_then_plan
from .seed_coverage import IncompleteBackpack
from .warehouse_pending import PendingCell, UnconfirmedGrid, confirm_pending_grid, queue_progress
from .warehouse_process_integrity import same_integrity
from .warehouse_store_readback import WAREHOUSE_SLOTS
from .warehouse_withdraw_session import WithdrawalBeforeFence, WithdrawalSession

log = logging.getLogger(__name__)


@dataclass(frozen=True, repr=False)
class BatchWithdrawGrant:
    operation: UUID
    initial: BatchGrid
    deadline: float
    operation_mode: str = "clear"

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


def _claim(directory, grant, slot=None):
    """Write a single exclusive marker before invoking the corresponding input."""
    prefix = Path(directory) / f"seed-native-batch-{grant.operation.hex}"
    suffix = "batch" if slot is None else f"slot-{slot}"
    return _claim_marker(Path(f"{prefix}-{suffix}.attempted"), suffix)


def _claim_marker(path, suffix):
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

        def mark_attempt():
            nonlocal attempted
            attempted = True

        # The native click still has its own final HWND and freshness checks.
        # Only entering the framework call makes the result uncertain.
        if (
            session.click(
                *hit.point,
                name="seed_batch_unload_once",
                before_dispatch=mark_attempt,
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
            if win32api.GetAsyncKeyState(1) & 0x8000 or not safe_now() or target != hwnd:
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


def _read_removed_tail(session, before, slot, fence, *, refresh_neighbors=False):
    """Read up to three passive pairs; prove the tail and any vacated slots."""
    from ok import Logger

    trace = Logger.get_logger(__name__)
    index = slot - 1
    expected = (*before.pending[:index], None, *before.pending[index + 1 :])
    # queue -> (first projection in this pair, new head actually seen).
    # Never publish a hypothetical shift or treat an unreadable cell as empty.
    paths = {expected: (expected, True)}
    vacated = set()
    seen_empty = refresh_required = False
    target_conflict_seen = old_seed_elsewhere = False
    last_tail = before.pending[index]
    deadline = session.clock() + 12

    def can_reread(attempt):
        return attempt < 2 and session.ready() and session.clock() + 0.12 < deadline

    def sole_tail_planting(item):
        return (
            not any(expected)
            and item.seed == last_tail.seed
            and item.count < last_tail.count
            and queue_progress(before.pending, (*expected[:index], item, *expected[index + 1 :]))
        )

    def report_target_conflict(item, frame_index, *, decision):
        original = before.pending[index]
        try:
            trace.info(
                f"warehouse_apply_remove_target_conflict slot={slot} pair={attempt + 1} frame={frame_index + 1} "
                f"crop_matches={item.seed.name == original.seed.name} "
                f"star_matches={item.seed.stars == original.seed.stars} "
                f"quantity_delta={item.count - original.count} sole_stack={not any(expected)} "
                f"decision={decision}"
            )
        except Exception:
            pass  # Additional diagnostics cannot change dispatch or receipt.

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
        known_rows = []
        for row in rows:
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
            known_rows.append(known)
        if refresh_neighbors:
            original = before.pending[index]
            old_seed_elsewhere |= any(
                i != slot and item is not None and item.seed == original.seed
                for known in known_rows for i, item in known.items()
            )
        empty_before_pair = seen_empty
        quarantining_conflict = False
        marks = []
        for row_index, known in enumerate(() if refresh_required else known_rows):
            known = known.copy()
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
                elif sole_tail_planting(tail):
                    marks.append("planting")
                    last_tail = tail
                else:
                    retry = (
                        refresh_neighbors and not target_conflict_seen and not old_seed_elsewhere
                        and not late and can_reread(attempt)
                    )
                    report_target_conflict(tail, row_index, decision="check_pair_for_reread" if retry else "stop")
                    if not retry:
                        raise IncompleteBackpack("撤回目标内容变化")
                    quarantining_conflict = refresh_required = True
                    break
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
                if not refresh_neighbors:
                    raise IncompleteBackpack("队首以外的待播格变化、移位或数量变化超限")
                refresh_required = True
                break
            paths = next_paths
            if not late:
                vacated.update(i for i, v in known.items() if v is None)
        fence = round(frames[-1].stamp * 10_000_000)
        if refresh_required:
            # Only the already-clicked target supplies the receipt. Other
            # cells may have naturally changed, but their next baseline must
            # come from two complete new observations, never carried values.
            seen_empty = empty_before_pair
            original = before.pending[index]
            if target_conflict_seen and old_seed_elsewhere:
                raise IncompleteBackpack("撤回种子仍可能在队列中，未补点")
            conflicts = 0
            for row_index, known in enumerate(known_rows):
                if any(i != slot and item and item.seed == original.seed for i, item in known.items()):
                    raise IncompleteBackpack("撤回种子仍可能在队列中，未补点")
                if slot in known:
                    target = known[slot]
                    if target is None:
                        seen_empty = True
                    elif seen_empty:
                        raise IncompleteBackpack("刷新队列时撤回目标发生变化，未补点")
                    elif quarantining_conflict or target_conflict_seen:
                        if target == last_tail:
                            continue
                        if sole_tail_planting(target):
                            last_tail = target
                            continue
                        conflicts += 1
                        if not quarantining_conflict or conflicts > 1:
                            report_target_conflict(target, row_index, decision="persistent_conflict")
                            raise IncompleteBackpack("撤回目标内容变化")
                    elif target.seed != original.seed:
                        raise IncompleteBackpack("刷新队列时撤回目标发生变化，未补点")
            if quarantining_conflict:
                # A disputed pair can only restrict subsequent observations.
                # It cannot contribute an empty receipt, even if its other frame is empty.
                if conflicts != 1 or not can_reread(attempt):
                    raise IncompleteBackpack("撤回目标内容变化")
                target_conflict_seen = True
                session.task.sleep(0.12)
                continue
            if not late and all(slot in row and row[slot] is None for row in known_rows):
                try:
                    first, last = (confirm_pending_grid(row, row) for row in rows)
                    after = RefreshedWithdrawal(
                        before.scope, fence, last, before.role, first, round(first_stamp * 10_000_000)
                    )
                    if confirm_batch_step(before, after) != slot:
                        raise ValueError("Wrong withdrawal slot")
                except (IncompleteBackpack, ValueError):
                    pass
                else:
                    trace.info(f"warehouse_apply_remove_read slot={slot} pair={attempt + 1} refreshed_neighbors=1")
                    return after, frames[-1]
            if can_reread(attempt):
                session.task.sleep(0.12)
                continue
            raise IncompleteBackpack("撤回目标或新待播队列未确认，未补点")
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
        # The opt-in path must not inherit a projected missing neighbour as
        # absence of the old tail; a shifted tail can hide in that unread slot.
        complete_or_legacy = current is not None or (not refresh_neighbors and (attempt or latest == expected))
        if not late and empty_pair and resolved and complete_or_legacy:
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


def execute_batch_withdrawal(task, grant, *, active, journal_dir, clock=perf_counter):
    """Accept an explicit, fresh clear-only grant; never accept preset or store actions."""
    if (
        not isinstance(grant, BatchWithdrawGrant)
        or grant.operation_mode != "clear"
        or not callable(active)
        or not isinstance(grant.operation, UUID)
        or grant.operation.version != 4
        or type(grant.deadline) not in (float, int)
        or not isfinite(grant.deadline)
    ):
        return ClearResult("invalid_grant")
    return _run_bound_withdrawal(task, grant, active=active, journal_dir=journal_dir, clock=clock)


def _run_bound_withdrawal(
    task, grant, *, active, journal_dir, clock, make_session=None, check_input=None,
    scan_after=None, preset=None, priority=(),
):
    """Private seam for the separately approved replacement; keep clear-only public."""
    replacement = scan_after is not None

    def permitted():
        now = clock()
        return (
            type(now) in (float, int) and isfinite(now) and now < grant.deadline and active() is True
            and (check_input is None or check_input() is True)
        )

    try:
        _batch_grid_key(grant.initial)
        if not permitted() or not 0 <= clock() - grant.initial.frame_number / 10_000_000 < 120:
            return ClearResult("invalid_grant")
        import win32process

        port = task._bind(expected=grant.scope)
        if not same_integrity(win32process.GetWindowThreadProcessId(grant.scope[0])[1]):
            return ClearResult("preflight_unverified", attempts=0)
        session = (
            make_session(port, permitted) if replacement
            else WithdrawalSession(task, port, _NativeBinding(grant, grant.role), permitted, clock=clock)
        )
        if not session.ready() or not permitted():
            return ClearResult("scope_changed")
        if not _claim(journal_dir, grant):
            return ClearResult("already_attempted")
    except Exception:
        return ClearResult("preflight_unverified")

    default = True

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
            cached_grid, cached_frame = _read_removed_tail(
                session, before, slot, fence, refresh_neighbors=replacement
            )
        except Exception as exc:
            from ok import Logger

            reason = str(exc) if isinstance(exc, IncompleteBackpack) else type(exc).__name__
            Logger.get_logger(__name__).info(f"warehouse_apply_remove_check slot={slot} reason={reason}")
            raise
        return cached_grid

    return clear_grid_then_plan(
        grant.initial,
        preset,
        priority=priority,
        still_current=safe_checkpoint,
        confirm_before=confirm_before,
        remove_once=remove_once,
        scan_final=(lambda grid: scan_after(session, grid)) if replacement else None,
        reread_before=lambda grid: observe(grid.frame_number),
        verify_clear=None if replacement else (lambda grid: observe(grid.frame_number)),
    )
