"""Run the original frozen refill plan through the D Store executor."""

from dataclasses import replace

from . import warehouse_pending
from .category_plan import QUANTITY_LABELS
from .pending_replacement_flow import RemovalNotSent
from .preset_fill import MAX_AUTO_STORES, draft_from_preview, vacancy_candidates
from .preset_operation_occupancy import _extra_block, _post_store_occupant, withdraw_refill_extra
from .preset_operation_receipts import (
    IncompleteReceiptStrip,
    _reconcile_with_strip_retry,
    _right_end_visible,
    _strip,
)
from .preset_operation_result import Result
from .refill_target_occupancy import RefillTargetArrival
from .seed_coverage import IncompleteBackpack
from .seed_presets import Stack
from .warehouse_native_apply import NativeSession, StoreBeforeFence, WithdrawalBeforeFence
from .warehouse_pending import (
    CENTERS, PendingCell, UnconfirmedGrid, confirm_pending_grid, head_count_only, queue_progress, same_pending_cells,
)
from .warehouse_store_modal_recovery import recover_modal_target
from .warehouse_store_readback import OneStackObservation, StoreReceipt
from .warehouse_store_sequence import checked_store
from .warehouse_visible_source import STORE_PIXEL_TOLERANCE, near_pixels

_LOG_NAME = __package__ + ".preset_operation"


def _source_after_return(source, stock, returns):
    """The original request never grows. Only a fresh, unique larger pile can replace its source."""
    if not returns or stock.count(source) == 1:
        return source
    matches = [s for s in stock if s.seed == source.seed]
    if any(r.item.seed == source.seed for r in returns) and len(matches) == 1 and matches[0].count > source.count:
        return matches[0]
    return None


def _skip_partial_limit(rows, pending, witness):
    """A constraint on the next complete read, never a replacement grid."""
    from .warehouse_pending import PendingCell

    if not isinstance(rows, tuple) or len(rows) != 2 or None not in pending:
        return None
    head = next((i for i, item in enumerate(pending, 1) if item is not None), None)
    protected = {head, pending.index(None) + 1, witness}
    slots = set(range(1, len(CENTERS) + 1))
    missing = set()
    limit = pending
    for row in rows:
        if not isinstance(row, tuple) or any(
            not isinstance(c, PendingCell)
            or type(c.slot) is not int
            or c.slot not in slots
            or (c.stack is not None and not isinstance(c.stack, Stack))
            for c in row
        ):
            return None
        seen = {c.slot: c.stack for c in row}
        missing.update(slots - seen.keys())
        if len(seen) != len(row) or len(missing) > 1 or missing & protected:
            return None
        # No inferred shift through an unread cell. Only the visible head may
        # decrease, and its previous low remains binding on both new frames.
        known = tuple(seen.get(i, item) for i, item in enumerate(limit, 1))
        if not head_count_only(limit, known) or not head_count_only(pending, known):
            return None
        limit = known
    return limit if len(missing) == 1 else None


def _fresh_after_unsubmitted(session, before, controls, *, opened, observation_log=None, after_tick=0):
    """Re-read actual pending; never turn the skipped plan into a receipt."""
    from ok import Logger

    report = Logger.get_logger(_LOG_NAME).info
    wait = getattr(session.port, "wait", session.task.sleep)
    fence = max(before.frame_number, after_tick, round(session.clock() * 10_000_000))
    if before.scope != session.scope.binding:
        return None
    popup_seen = False
    for _ in range(2):
        observed = []
        for _ in range(2):
            wait(0.08)
            if session.committed or not session.ready():
                return None
            f = session.take()
            tick = round(f.stamp * 10_000_000)
            if (
                f.scope.binding is not session.scope.binding
                or tick <= fence
                or not 0 <= session.clock() - f.stamp <= 0.8
                or not session.reader.is_warehouse(f.snapshot)
                or not session.verify_role(f.snapshot)
                or not session.ready()
            ):
                report("warehouse_skip_unverified reason=scope_or_frame")
                return None
            fence = tick
            if opened and not controls.dismissal_restored(f.snapshot):
                popup_seen = True
                break  # Animation or persistent popup: re-read, never click it again.
            rows = warehouse_pending.read_visible_pending(
                f.snapshot, session.reader, session.port.recognize, modal_boxes=()
            )
            try:
                grid = confirm_pending_grid(rows, rows)
            except UnconfirmedGrid:
                grid = None
            observed.append((f.stamp, grid))
        if len(observed) != 2:
            continue
        (first_stamp, first), (last_stamp, last) = observed
        if (
            session.ready()
            and not session.committed
            and 0 < last_stamp - first_stamp <= 4
            and 0 <= session.clock() - last_stamp <= 4
            and first is not None
            and last is not None
            and (same_pending_cells(first, last) or queue_progress(first, last))
        ):
            if observation_log is not None:
                observation_log.extend(((round(first_stamp * 10_000_000), first), (fence, last)))
            return last, fence
    reason = "popup_not_proven_closed" if popup_seen else "fresh_vacancy_grid_unreadable"
    report(f"warehouse_skip_unverified reason={reason}")
    return None


def _skip_evidence(session, before, source, controls, *, fresh_start=False):
    """An unsubmitted move may be skipped only on an independently clear page."""
    if session.committed or not session.ready():
        return None
    if fresh_start and controls is not None and controls.dismiss_attempted:
        return None
    opened = controls is not None and controls.open_attempted
    if opened and not controls.dismiss_unsubmitted(session, source):
        return None
    if fresh_start:
        return _fresh_after_unsubmitted(session, before, controls, opened=opened)

    def clear_frames(frames, rechecking):
        if not opened and not rechecking:
            return True
        for f in frames:
            if not session.reader.is_warehouse(f.snapshot):
                return False
            if not opened:
                # An unlocated source may be off-screen. Verify the visible
                # stock still matches the previous scan at a unique offset.
                from .warehouse_visible_source import matching_rows

                cards = session.reader.decode_confirmed(f.snapshot)
                if not cards or len(matching_rows(before.stock, cards)) != 1:
                    return False
                continue
            position = before.stock.index(source)
            current = _strip(session, before.stock, f, needed=(position,))
            if current[1] != (source,) or abs(current[2][0] - session.reader.confirmed_x) > STORE_PIXEL_TOLERANCE:
                return False
            # OCR can miss the button. Also reject the actual popup surface.
            from .warehouse_store_dialog import _store_surface

            x = current[2][0]
            if _store_surface(f.snapshot[700:835, x - 155 : x + 155]).mean() > 0.45:
                return False
            labels = controls.ocr_boxes(f.snapshot[360:900, max(0, x - 285) : x + 285])
            if any("存入" in label for _, (label, _) in labels):
                return False
        return True

    fence = max(before.frame_number, round(session.clock() * 10_000_000))
    limit = before.pending
    for attempt in range(2):
        if session.committed or not session.ready():
            return None
        getattr(session.port, "wait", session.task.sleep)(0.08)
        frames, grids = [], []
        try:
            pending = session.grid(fence, allow_head=True, frames_out=frames, grids_out=grids)
            if not isinstance(pending, tuple):
                return None
        except UnconfirmedGrid as exc:
            # The pending reader currently reports conflicting digit votes
            # only in its diagnostic, not as a field in partial_rows.
            reason = getattr(controls, "last_check", "") or ""
            if (
                attempt
                or grids
                or "数量冲突" in str(exc)
                or getattr(exc, "motion_rows", None) is not None
                or any(s in reason for s in ("冲突", "已被占用", "角色", "失焦", "窗口", "过期", "位置变化", "不唯一"))
            ):
                return None
            limit = _skip_partial_limit(
                getattr(exc, "partial_rows", None), before.pending, getattr(controls, "_witness", None)
            )
            if limit is None:
                return None
            pending = None
        if (
            session.committed
            or not session.ready()
            or len(frames) != 2
            or session.scope.binding != before.scope
            or any(f.scope.binding is not session.scope.binding for f in frames)
            or not fence < round(frames[0].stamp * 10_000_000) < round(frames[1].stamp * 10_000_000)
            or not 0 <= session.clock() - frames[0].stamp <= 4
        ):
            return None
        rechecking = pending is None or attempt == 1
        if (
            (rechecking and not all(session.verify_role(f.snapshot) for f in frames))
            or not clear_frames(frames, rechecking)
            or session.committed
            or not session.ready()
        ):
            return None
        tick = round(frames[-1].stamp * 10_000_000)
        if pending is None:
            fence = max(tick, round(session.clock() * 10_000_000))
            continue
        if (
            len(grids) != 2
            or pending != grids[-1]
            or not queue_progress(*grids)
            or not all(queue_progress(before.pending, g) and queue_progress(limit, g) for g in grids)
        ):
            return None
        return pending, tick


def _log_store_diagnostic(controls, session, *, ordinal, status, source=None, exception=None):
    """Emit only when this move fails, outside all freshness-critical reads."""
    try:
        from ok import Logger

        stage, code, facts = getattr(controls, "last_diagnostic", None) or ("store_sequence", status, {})
        logger = Logger.get_logger(_LOG_NAME)
        name = source.seed.name if source is not None else None
        crop = name if name in QUANTITY_LABELS.values() else None
        logger.info(
            f"warehouse_store_diagnostic move={ordinal + 1} status={status} stage={stage} reason={code} "
            f"target={getattr(controls, '_refill_target_slot', None)} "
            f"requested_witness={getattr(controls, 'requested_witness_slot', None)} "
            f"witness={getattr(controls, '_witness', None)} "
            f"opening_witness={getattr(controls, '_opened_vacancy', None)} "
            f"source_crop={crop} source_stars={source.seed.stars if source is not None else None} "
            f"source_count={source.count if source is not None else None} "
            f"open_attempted={bool(getattr(controls, 'open_attempted', False))} "
            f"open_ack={bool(getattr(controls, 'open_click_ack', False))} "
            f"store_commit_fence={bool(getattr(session, 'committed', False))} "
            f"store_ack={bool(getattr(controls, 'store_click_ack', False))} "
            + " ".join(f"{key}={value}" for key, value in facts.items())
            + (f" exception={exception}" if exception is not None else "")
        )
    except Exception:
        pass  # A diagnostic must never change the outcome or retry policy.


def fill_cleared(clear, owner, permitted, *, claim_extra=None, prior_extra=()):
    """One full planning scan, then scoped source and grid readbacks per debit."""
    initial = owner.last_readback
    from .seed_inventory_display import InventoryDisplay

    inventory = InventoryDisplay.from_stock(initial.stock)
    draft = draft_from_preview(initial, clear.new_plan)
    receipts, extra_returns, skipped = [], list(prior_extra), []
    intent = owner.request.intent
    allow_head = getattr(intent, "operation_mode", None) == "default"
    top_up = allow_head and getattr(intent, "fill_vacancies", False) is True
    fresh_refill = allow_head and getattr(intent, "refill_per_slot", False) is True
    detail = ""

    def result(status):
        logged_clear = replace(clear, returned=clear.returned + tuple(extra_returns)) if extra_returns else clear
        count = sum(s is not None for s in pending) if top_up and status in ("verified", "verified_partial") else None
        return Result(
            logged_clear, status, tuple(receipts), draft, inventory, detail, tuple(skipped), count, len(extra_returns)
        )

    def new_occupant(slot, item, event=None):
        nonlocal detail
        detail = _extra_block(intent, extra_returns, receipts, before, slot, item, event)
        if detail:
            from ok import Logger

            Logger.get_logger(_LOG_NAME).info(
                f"warehouse_extra_guard slot={slot} cleared={len(extra_returns)} sent=0 reason={detail}"
            )
        return not detail

    if draft.block or any(x is not None for x in initial.pending):
        return result("source_ambiguous")
    stock, pending, tick = initial.stock, initial.pending, initial.frame_number
    normal = draft.moves + draft.omitted if allow_head else draft.moves

    def ordered_moves():
        nonlocal draft
        yield from normal
        if top_up:
            for candidate in vacancy_candidates(
                initial.stock, draft, intent.preset, intent.priority, receipts=receipts
            ):
                draft = replace(draft, reserve=(*draft.reserve, candidate))
                yield candidate

    def record_skip(reason):
        nonlocal detail
        skipped.append((ordinal, reason))
        detail = ""
        from ok import Logger

        Logger.get_logger(_LOG_NAME).info(f"warehouse_refill_skipped planned={ordinal + 1} reason={reason}")

    def skip(reason, controls=None):
        nonlocal pending, tick
        if locked_target is not None or not allow_head or not permitted() or session is None or session.committed:
            return False
        try:
            if not session.ready() and not session.restore_for_read():
                return False
            observed = _skip_evidence(session, before, source, controls, fresh_start=fresh_refill)
        except Exception:
            return False
        if observed is None:
            return False
        pending, tick = observed
        record_skip(reason)
        return True

    retry_target = None

    def attempts():
        nonlocal retry_target
        for ordinal, move in enumerate(ordered_moves()):
            yield ordinal, move, None
            if retry_target is not None:
                locked, retry_target = retry_target, None
                yield ordinal, move, locked

    budget_ordinal = None
    for ordinal, move, locked_target in attempts():
        if ordinal != budget_ordinal:
            budget_ordinal, recenter_available = ordinal, True

        def claim_recenter():
            nonlocal recenter_available
            if not recenter_available or not permitted():
                return False
            recenter_available = False
            return True

        if not permitted():
            return result("scope_changed")
        if locked_target is not None and (None not in pending or pending.index(None) + 1 != locked_target):
            detail = "待播空位已移动，未改投其他格。"
            return result("dialog_unverified")
        if None not in pending or len(receipts) >= (MAX_AUTO_STORES if top_up else 12):
            return result("verified_partial")
        if not owner.ready():
            try:
                if locked_target is not None or not allow_head or not owner.restore_for_read():
                    return result("scope_changed")
            except Exception:
                return result("scope_changed")
        # Each move has a new one-use commit guard and fresh source association.
        source = _source_after_return(move.source, stock, extra_returns)
        if move.use_max and (
            source != move.source or sum(s.seed == move.source.seed for s in stock) != 1
        ):
            if locked_target is not None:
                detail = "同笔 MAX 来源变化，未再次开窗。"
                return result("dialog_unverified")
            record_skip("MAX 原定整叠的数量或唯一性已改变")
            continue
        duplicate = source is not None and any(s and s.seed == source.seed for s in pending)
        if duplicate and fresh_refill:
            if locked_target is not None:
                detail = "待播已有同品同星，未再次开窗。"
                return result("dialog_unverified")
            record_skip("待播已有同品同星，避免合并，未打开来源")
            continue
        if source is None or stock.count(source) != 1 or duplicate:
            if top_up and ordinal >= len(normal):
                skipped.append((ordinal, "补格来源不可唯一确认"))
                continue
            return result("source_unverified")
        session = controls = None
        try:
            skip_move = False
            while True:
                # A new confirmed occupant can arrive in the same cell after
                # the first one disappeared. Never reuse an old minus proof.
                session = NativeSession(owner.task, owner.port, owner.request, permitted, clock=owner.clock)
                session.allow_extra = allow_head and claim_extra is not None
                if allow_head and hasattr(session.reader, "recover_local_crops"):
                    session.reader.recover_local_crops = True
                before = OneStackObservation(initial.scope, tick, stock, pending)
                options = {"allow_head": True, "need_neighbors": move.amount == source.count} if allow_head else {}
                if fresh_refill:
                    options["claim_recenter"] = claim_recenter
                if extra_returns:
                    session.cleared_seeds = frozenset(r.item.seed for r in extra_returns)
                located = session.locate_vacant(before, source, pending.index(None) + 1, **options)
                if extra_returns and (confirmed_order := getattr(session, "confirmed_order", None)) is not None:
                    stock, source = confirmed_order
                    before = OneStackObservation(initial.scope, tick, stock, pending)
                if located:
                    break
                if locked_target is not None:
                    detail = "重新定位时原待播格或来源没有确认，未再次开窗。"
                    return result("dialog_unverified")
                if getattr(session, "pending_unverified", False) is not True:
                    if not skip("未定位来源，未打开弹窗"):
                        return result("source_unverified")
                    skip_move = True
                    break
                event = getattr(session, "confirmed_extra", None)
                if not session.allow_extra or not isinstance(event, tuple):
                    return result("pending_before_store_unverified")
                slot, observed, _ = event
                if not new_occupant(slot, observed[slot - 1], event):
                    return result("extra_not_attempted")
                try:
                    recovered = withdraw_refill_extra(session, before, claim=claim_extra, record=extra_returns.append)
                except RemovalNotSent:
                    return result("remove_not_dispatched")
                except Exception as exc:
                    if isinstance(event, RefillTargetArrival):
                        from ok import Logger

                        detail = str(exc) if isinstance(exc, IncompleteBackpack) and str(exc).startswith("待存格") else (
                            "待存格清理已派发，读回未确认，未补点。"
                        )
                        try:
                            Logger.get_logger(_LOG_NAME).info(
                                f"warehouse_refill_target_cleanup slot={slot} status=unconfirmed "
                                f"reason={type(exc).__name__} detail={detail}"
                            )
                        except Exception:
                            pass
                    return result("extra_withdraw_unverified")
                if recovered is None:
                    return result("pending_before_store_unverified")
                pending, tick = recovered.pending, recovered.frame_number
            if skip_move:
                continue

            source_clearance = getattr(session, "verified_clearance_target", None)
            require_target = locked_target if locked_target is not None else source_clearance
            if allow_head:
                assert session.prepared_pending is not None  # locate_vacant succeeded.
                pending = session.prepared_pending
                if require_target is not None and (None not in pending or pending.index(None) + 1 != require_target):
                    detail = "开窗前原待播格已变，未改投其他格。"
                    return result("dialog_unverified")
                before = OneStackObservation(initial.scope, tick, stock, pending)
                # A normal seed of this grade can merge with an unrelated
                # arrival. Keep that slot untouched; no popup has been sent.
                if fresh_refill and any(s and s.seed == source.seed for s in pending):
                    if skip("待播已有同品同星，避免合并，未打开来源"):
                        continue
                    return result("source_unverified")
            if move.use_max and (
                source != move.source or sum(s.seed == move.source.seed for s in stock) != 1
            ):
                # Re-localizing a source may refresh returned stock. Do not
                # reinterpret a frozen full-stack choice as a smaller quota.
                if locked_target is not None:
                    detail = "同笔 MAX 来源变化，未再次开窗。"
                    return result("dialog_unverified")
                record_skip("MAX 原定整叠的数量或唯一性已改变")
                continue
            needed = None
            if allow_head:
                i = stock.index(source)
                needed = (
                    (i,) if move.amount < source.count else tuple(k for k in (i - 1, i, i + 1) if 0 <= k < len(stock))
                )
            try:
                previous = _strip(session, stock, needed=needed)
            except IncompleteReceiptStrip:
                if not allow_head or not session.ready():
                    raise
                getattr(owner.port, "wait", owner.task.sleep)(0.12)
                try:
                    previous = _strip(session, stock, session.take(), needed=needed)
                except IncompleteReceiptStrip:
                    if skip("必要来源读数仍不全"):
                        continue
                    raise
            offset, rows, centers = previous
            if rows.count(source) != 1:
                return result("source_unverified")
            index = rows.index(source)
            if allow_head:
                session.reader.confirmed_x = centers[index]
            assert session.latest is not None  # _strip verified this frame.
            right_end = False
            if move.amount == source.count:
                if index == len(rows) - 1 and offset + len(rows) == len(stock):
                    right_end = _right_end_visible(session.latest.snapshot, centers[-1], allow_placeholder=allow_head)
                if (
                    (index == 0 and (offset or abs(centers[0] - 356) > STORE_PIXEL_TOLERANCE))
                    or (index == len(rows) - 1 and not right_end)
                    or len(rows) < 2
                ):
                    from ok import Logger

                    Logger.get_logger(_LOG_NAME).info(
                        "warehouse_apply_source_edge_unverified side=%s source_x=%s",
                        "left" if index == 0 else "right",
                        centers[index],
                    )
                    if skip("整叠相邻卡未完整显示"):
                        continue
                    return result("source_edge_unverified")
            # Store has no slot selector. Use the most distant verified empty
            # cell as a visible precommit witness, never as an asserted receipt.
            witness = max(
                (j for j, cell in enumerate(pending, 1) if cell is None),
                key=lambda j: abs(round(CENTERS[j - 1][0] * 0.75) - centers[index]),
            )

            if require_target is not None:
                witness = require_target
            debit = move.amount  # For MAX, replaced by the verified popup amount before Store.

            def readback(
                fence,
                *,
                session=session,
                before=before,
                source=source,
                previous=previous,
                right_end=right_end,
            ):
                # This callback runs only after store_once got a successful dispatch.
                try:
                    return _reconcile_with_strip_retry(
                        session,
                        before,
                        source,
                        debit,
                        previous,
                        fence,
                        allow_head=allow_head,
                        before_right_end=right_end,
                        receipt_target=getattr(controls, "_refill_target_slot", None),
                    )
                except UnconfirmedGrid as exc:
                    why = str(exc).removeprefix("未确认全部待播格，未撤回种子").lstrip("；")
                    raise IncompleteBackpack(
                        "存入指令已发送，结果未确认，未重发" + ("；" + why if why else "")
                    ) from exc

            controls = session.controls(locate=lambda *_, session=session: session.ready(), readback=readback)
            if require_target is not None and not controls.lock_recovery_target(
                require_target, initial_clearance_popup=locked_target is None,
            ):
                detail = "原待播格无法锁定，未再次开窗。"
                return result("dialog_unverified")

            def commit(dialog, *, controls=controls, session=session):
                nonlocal stock, pending, tick, detail, debit
                if move.use_max:
                    debit = dialog.count
                try:
                    proof = controls.store_once(dialog)
                except Exception as exc:
                    from ok import Logger

                    reason = str(exc) if isinstance(exc, IncompleteBackpack) else type(exc).__name__
                    Logger.get_logger(_LOG_NAME).info(f"warehouse_apply_receipt_failed {reason}")
                    if isinstance(exc, IncompleteBackpack):
                        detail = reason
                    return "store_outcome_unknown" if session.committed else "precommit_unverified"
                if not proof:
                    return "store_outcome_unknown" if session.committed else "precommit_unverified"
                receipt, stock, pending = proof
                tick = receipt.frame_number
                receipts.append(receipt)
                return "stored_verified"

            observed = OneStackObservation(initial.scope, round(session.latest.stamp * 10_000_000), rows, pending)
            status = checked_store(
                controls,
                observed,
                source,
                witness,
                requested=move.amount,
                remaining_limit=move.amount,
                commit=commit,
                slot_is_witness=allow_head,
                **({"use_max": True} if move.use_max else {}),
            )
            if status != "stored_verified":
                _log_store_diagnostic(controls, session, ordinal=ordinal, status=status, source=source)
            if locked_target is not None and status != "stored_verified":
                detail = controls.last_check or "同一待播格仅恢复一次，未继续。"
                return result(status)
            diagnostic = getattr(controls, "last_diagnostic", None)
            if (
                fresh_refill
                and status == "dialog_unverified"
                and diagnostic
                and diagnostic[:2] == ("modal_vacancy", "occupied")
            ):
                from ok import Logger

                log = Logger.get_logger(_LOG_NAME).info

                def read_closed(observations, after):
                    return _fresh_after_unsubmitted(
                        session, before, controls, opened=True,
                        observation_log=observations, after_tick=after,
                    )

                try:
                    recovery = recover_modal_target(
                        session, before, source, controls, permitted=permitted, read_closed=read_closed,
                        authorize=new_occupant, report=log,
                        withdraw=lambda: withdraw_refill_extra(
                            session, before, claim=claim_extra, record=extra_returns.append
                        ),
                    )
                except RemovalNotSent:
                    return result("remove_not_dispatched")
                except Exception:
                    log("warehouse_modal_occupancy_recovery reason=read_or_cleanup_unverified")
                    detail = "占位复核或清理未确认，未继续。"
                    return result("dialog_unverified")
                log(f"warehouse_modal_occupancy_recovery reason={recovery.reason} target={recovery.target}")
                if recovery.verified is None:
                    detail = detail or "原待播格未能安全恢复，未再次开窗。"
                    return result("dialog_unverified")
                pending, tick = recovery.verified.pending, recovery.verified.frame_number
                retry_target = recovery.target
                continue
            if status in ("amount_unverified", "dialog_unverified", "precommit_unverified"):
                from ok import Logger

                detail = controls.last_check or ""
                reason = controls.last_check or "no_matching_amount_proof"
                Logger.get_logger(_LOG_NAME).info(
                    f"warehouse_apply_store_check status={status} requested={move.amount} "
                    f"source_count={source.count} reason={reason}"
                )
                if skip(reason, controls):
                    continue
            if status == "amount_unverified" and controls.no_caret_limit:
                return result("quantity_control_limited")
            if status != "stored_verified":
                return result(status)
            extra = getattr(session, "post_store_extra", None)
            # Reconciliation carries the full observed pending grid,
            # including a verified auto-return. Current per-slot refill
            # cleans only a later selected target, never this unrelated cell.
            if extra is not None and not fresh_refill:
                if not session.allow_extra or not new_occupant(*extra):
                    return result("extra_not_attempted")
                try:
                    recovered = _post_store_occupant(
                        owner,
                        permitted,
                        receipt=receipts[-1],
                        stock=stock,
                        pending=pending,
                        extra=extra,
                        claim=claim_extra,
                        record=extra_returns.append,
                    )
                except RemovalNotSent:
                    return result("remove_not_dispatched")
                except Exception:
                    return result("extra_withdraw_unverified")
                if recovered is None:
                    return result("extra_withdraw_unverified")
                pending, tick = recovered.pending, recovered.frame_number
        except Exception as exc:
            from ok import Logger

            reason = str(exc) if isinstance(exc, IncompleteBackpack) else type(exc).__name__
            Logger.get_logger(_LOG_NAME).info(f"warehouse_apply_source_failed {reason}")
            status = "store_outcome_unknown" if session and session.committed else "source_unverified"
            _log_store_diagnostic(controls, session, ordinal=ordinal, status=status, source=source,
                                  exception=type(exc).__name__)
            return result(status)
    partial = (
        draft.ambiguous or skipped or draft.preview.remaining_deficit
        or getattr(draft.preview, "unavailable_max", ()) or len(receipts) < len(normal)
    )
    return result("verified_partial" if partial else "verified")
