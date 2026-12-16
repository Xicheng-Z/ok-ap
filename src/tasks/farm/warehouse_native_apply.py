"""Native adapter for one externally approved Store attempt; no full sweep or task entry."""

import itertools
from pathlib import Path
from time import perf_counter
from typing import TYPE_CHECKING, cast

from .category_plan import QUANTITY_LABELS
from .quantity_input import default_input_binding, send_digits_once, verified_input
from .refill_target_occupancy import RefillTargetArrival, observed_refill_target
from .seed_categories import OFFICIAL_TO_PLANNER
from .seed_coverage import IncompleteBackpack
from .warehouse_pending import (
    UnconfirmedGrid,
    confirm_pending_grid,
    queue_progress,
    read_pending_pair,
    read_stable_pending_pair,
    same_pending_cells,
)
from .warehouse_process_integrity import same_integrity
from .warehouse_reader import WarehouseReader
from .warehouse_role import read_role
from .warehouse_scan.bound_capture import FrameBoundary, WarehouseViewport
from .warehouse_scan.horizontal_scroll import HorizontalScroll
from .warehouse_scan.window_preview import WindowScope
from .warehouse_store_controls import NO_CARET, WarehouseStoreControls
from .warehouse_store_dialog import single_line
from .warehouse_visible_source import seek_source
from .warehouse_withdraw_session import WithdrawalBeforeFence

if TYPE_CHECKING:
    from .seed_presets import Seed, Stack
    from .warehouse_scan.bound_capture import _Capture


def _native_hwnd(scope: WindowScope) -> int:
    # Native sessions bind (window handle, capture ID); generic scans use an opaque token.
    return cast(tuple[int, int], scope.binding)[0]


def quantity_has_focus(hwnd, layout):
    """True for the digit caret, False for a focused client without a caret, None if unsafe."""
    import ctypes
    from ctypes import wintypes as w

    class GuiThreadInfo(ctypes.Structure):
        _fields_ = [
            ("cbSize", w.DWORD),
            ("flags", w.DWORD),
            ("active", w.HWND),
            ("focus", w.HWND),
            ("capture", w.HWND),
            ("menu", w.HWND),
            ("moving", w.HWND),
            ("caret", w.HWND),
            ("rect", w.RECT),
        ]

    if layout.quantity_box is None:
        return None
    info = GuiThreadInfo()
    info.cbSize = ctypes.sizeof(info)
    # Zero selects the current foreground thread, without attaching to it.
    if not ctypes.windll.user32.GetGUIThreadInfo(0, ctypes.byref(info)):
        return None
    if info.active != hwnd or info.focus != hwnd or info.menu or info.moving or info.capture:
        return None
    if not info.caret:
        return False  # Confirmed foreground client, no OS caret. No typing.
    left, top, right, bottom = layout.quantity_box
    caret = info.rect
    if (
        info.caret == hwnd
        and left <= caret.left <= right
        and caret.bottom > caret.top
        and top <= (caret.top + caret.bottom) / 2 <= bottom
    ):
        return True
    return None


def exact_title(seed):
    from src.tasks.onetime.seed_shop_task import SEEDS, F

    names = [
        title
        for icon, kind in OFFICIAL_TO_PLANNER.items()
        if QUANTITY_LABELS[kind] == seed.name
        for title, feature in SEEDS.items()
        if feature == getattr(F, "seed_shop_" + icon)
    ]
    return names[0] if len(names) == 1 else None


def _pending_debug(baseline, grids, *, target, reason, attempt, detail="", phase="located"):
    """Describe observations, never infer an empty slot or use raw frame data."""
    from .warehouse_pending import CENTERS, PendingCell

    def observed(grid):
        if all(isinstance(c, PendingCell) for c in grid):
            return {c.slot: c.stack for c in grid}
        return dict(enumerate(grid, 1))

    wanted = observed(baseline)
    first, last = (observed(g) for g in grids) if len(grids) == 2 else ({}, {})

    def show(row, n):
        if n not in row:
            return "?"
        cell = row[n]
        if cell is None:
            return "empty"
        name = cell.seed.name if cell.seed.name in QUANTITY_LABELS.values() else "unknown_kind"
        return f"{name}/{cell.seed.stars}*{cell.count}"

    def diff(a, b):
        return ",".join(
            f"{n}:{show(a, n)}>{show(b, n)}"
            for n in range(1, len(CENTERS) + 1)
            if (n in a) != (n in b) or a.get(n) != b.get(n)
        ) or "-"

    return (
        f"warehouse_pending_detail phase={phase} attempt={attempt} reason={reason} target={target} "
        f"target_baseline/first/last={show(wanted, target)}/{show(first, target)}/{show(last, target)} "
        f"base_to_first={diff(wanted, first)} base_to_last={diff(wanted, last)} pair_diff={diff(first, last)} "
        f"observed={len(first)}/{len(last)} popup=0 store=0"
        + (f" {detail}" if detail else "")
    )


def verify_located_pending(baseline, *, read, ready, wait, report, target=None, source=None):
    """Retry a pending-only read, never the source search or game action."""
    for attempt in range(1, 3):
        if not ready():
            if target is not None:
                report(f"warehouse_pending_detail phase=located attempt={attempt} target={target} reason=scope_changed popup=0 store=0")
            raise IncompleteBackpack("Pending grid scope changed")
        grids = []
        try:
            current = read(grids)
        except SourcePendingReread as exc:
            report(f"warehouse_source_pending_retry phase=located attempt={attempt} reason={exc.reason}")
            if target is not None:
                report(_pending_debug(baseline, (), target=target, reason=exc.reason, attempt=attempt, detail=exc.detail))
        except UnconfirmedGrid as exc:
            report(f"warehouse_source_pending_retry attempt={attempt} reason=unreadable_pair")
            if target is not None:
                rows = getattr(exc, "partial_rows", ()) or getattr(exc, "motion_rows", ())
                report(_pending_debug(baseline, rows, target=target, reason="unreadable_pair", attempt=attempt))
        else:
            if (
                len(grids) == 2
                and grids[-1] == current
                and all(queue_progress(baseline, g) for g in grids)
                and queue_progress(*grids)
            ):
                return current
            if (
                target is not None and source is not None and len(grids) == 2 and grids[-1] == current
                and all(len(g) == len(baseline) == 12 for g in grids)
            ):
                first, last = grids
                vacancies = tuple(g.index(None) + 1 if None in g else None for g in grids)
                merge = tuple(any(x is not None and x.seed == source.seed for x in g) for g in grids)
                if vacancies[0] == vacancies[1] and vacancies[0] is not None and vacancies[0] <= target and not any(merge):
                    # Do not advance to a later vacancy across an occupied
                    # target; let the original per-slot cleanup prove it.
                    # The game has no selector; still reconcile actual credit.
                    detail = f"first_vacancies={vacancies} history_ignored=1"
                    report(_pending_debug(
                        baseline, grids, target=target, reason="target_pair_verified", attempt=attempt, detail=detail
                    ))
                    return last
            head = next((i for i, item in enumerate(baseline) if item is not None), None)
            reason = "grid_changed"
            if head is not None and len(current) == len(baseline):
                item = current[head]
                if (
                    item is not None
                    and item.seed == baseline[head].seed
                    and current[:head] == baseline[:head]
                    and current[head + 1 :] == baseline[head + 1 :]
                ):
                    reason = f"head_count baseline={baseline[head].count} current={item.count}"
            report(f"warehouse_source_pending_retry attempt={attempt} reason={reason}")
            if target is not None:
                vacancies = tuple(g.index(None) + 1 if None in g else None for g in grids)
                merge = tuple(any(source is not None and x is not None and x.seed == source.seed for x in g) for g in grids)
                predicates = tuple(queue_progress(baseline, g) for g in grids)
                ordered = queue_progress(*grids) if len(grids) == 2 else None
                detail = (
                    f"first_vacancies={vacancies} merge_source_grade={merge} "
                    f"history_queue={predicates} pair_queue={ordered} returned_last={bool(grids and current == grids[-1])}"
                )
                report(_pending_debug(baseline, grids, target=target, reason=reason, attempt=attempt, detail=detail))
        if attempt == 1:
            wait(0.18)
    return None


class SourcePendingReread(UnconfirmedGrid):
    """Discarded source-locate pair; only a new passive observation may retry."""

    def __init__(self, reason, detail=""):
        super().__init__("待播格没有更新")
        self.reason = reason
        self.detail = detail


class StoreBeforeFence(IncompleteBackpack):
    """Discard a pre-dispatch cached frame before interpreting its image."""


class NativeSession:
    if TYPE_CHECKING:
        allow_extra: bool
        cleared_seeds: frozenset[Seed]
        confirmed_order: tuple[tuple[Stack, ...], Stack] | None
        prepared_pending: tuple[Stack | None, ...] | None
        latest: _Capture | None

    def __init__(self, task, port, request, authorized, *, clock=perf_counter):
        self.task, self.port, self.request = task, port, request
        self.viewport = getattr(port.client, "viewport", WarehouseViewport())
        self.clock, self.authorized = clock, authorized
        self.scope = WindowScope(request.intent.scope, "种子仓库")
        self.reader = WarehouseReader(Path("assets/templates"), task.ocr, port.recognize, confirm_role=self.verify_role)
        self.reader.pending_feature = getattr(task, "find_feature", None)
        self.reader.resampled_badges = self.viewport.size != (1920, 1080)
        self.boundary = FrameBoundary.for_warehouse(
            task.executor.device_manager, lambda: self.scope if self.ready() else None, port.capture, self.reader
        )
        self.committed = False
        self.latest = None
        self.source = None
        self.last_readback = None

    def ready(self):
        return (
            self.port.binding == self.scope.binding
            and self.port.current()
            and self.port.client.foreground_handle() == self.port.front
            and self.authorized() is True
        )

    def restore_for_read(self):
        """Explicit boundary only. Never used inside a click, drag or focus predicate."""
        if self.ready():
            return False
        recover = getattr(self.port, "recover_focus", None)
        if (
            getattr(self.request.intent, "operation_mode", None) not in ("default", "clear")
            or not callable(recover)
            or self.port.binding != self.scope.binding
            or not self.authorized()
            or not self.port.current()
            or self.port.client.foreground_handle() == self.port.front
        ):
            raise IncompleteBackpack("原窗口或授权变化，不能恢复前台")
        start = self.clock()
        fence = recover(self.authorized)
        if type(fence) not in (int, float) or not start <= fence <= self.clock() or not self.ready():
            raise IncompleteBackpack("未恢复原游戏窗口")
        # Do not reuse a source point, cached frame, dialog or target. The
        # committed flag/tick are intentionally never reset by this branch.
        self.latest = self.source = self.prepared_pending = self.confirmed_extra = None
        wait = getattr(self.port, "wait", self.task.sleep)
        for _ in range(2):
            wait(0.08)
            frame = self.take()
            if (
                frame.scope.binding is not self.scope.binding
                or frame.stamp <= fence
                or not 0 <= self.clock() - frame.stamp <= 0.8
                or not self.reader.is_warehouse(frame.snapshot)
                or not self.verify_role(frame.snapshot)
                or not self.ready()
            ):
                raise IncompleteBackpack("切回后未确认原仓库及角色")
            fence = frame.stamp
        from ok import Logger

        Logger.get_logger(__name__).info("warehouse_focus_restored role=verified fresh_pair=True")
        return True

    def verify_role(self, frame):
        return read_role(frame, self.port.recognize) == self.request.role

    def take(self):
        self.latest = self.boundary.capture()
        return self.latest

    def grid(
        self,
        newer_than,
        *,
        on_confirmed_grid=None,
        frames_out=None,
        settle=False,
        allow_head=False,
        grids_out=None,
        withdrawal_read=False,
        store_receipt_read=False,
        source_pending_read=False,
    ):
        if source_pending_read and (
            self.committed
            or withdrawal_read
            or store_receipt_read
            or not allow_head
            or frames_out is None
            or grids_out is None
        ):
            raise IncompleteBackpack("待播补读仅限尚未提交的来源核对")
        if store_receipt_read and (
            withdrawal_read or not allow_head or frames_out is None or grids_out is None or self.committed is not True
        ):
            raise IncompleteBackpack("没有已派发存入的双帧读回授权")
        # Post-dispatch readers own their independent pair timing.
        if withdrawal_read and (not allow_head or frames_out is None or grids_out is None):
            raise IncompleteBackpack("撤回读回缺少双帧记录")
        # A post-dispatch recovery may only re-read, never resend.
        if allow_head and not self.ready():
            self.restore_for_read()
            if self.latest is None:
                raise IncompleteBackpack("恢复后未取得新画面")
            newer_than = max(newer_than, round(self.latest.stamp * 10_000_000))
        # Let receipt reconciliation inspect known stock fields in both
        # approved frames if the pending reader reports only missing cells.
        frames = frames_out if allow_head and frames_out is not None and grids_out is not None else []

        def capture():
            snap = self.take()
            frames.append(snap)
            if (
                (withdrawal_read or store_receipt_read or source_pending_read)
                and len(frames) == 1
                and self.ready()
                and snap.scope.binding is self.scope.binding
                and type(snap.stamp) in (int, float)
                and 0 <= self.clock() - snap.stamp <= 0.8
                and round(snap.stamp * 10_000_000) <= newer_than
            ):
                if source_pending_read:
                    gap = (round(snap.stamp * 10_000_000) - newer_than) / 10_000_000
                    raise SourcePendingReread("frame_fence", f"first_after_fence_s={gap:.3f} stage=capture")
                if store_receipt_read:
                    raise StoreBeforeFence("存入后取到派发前旧帧")
                raise WithdrawalBeforeFence("撤回后取到派发前旧帧")
            return snap

        def observe_role(snap):
            if not self.verify_role(snap.snapshot):
                raise IncompleteBackpack("等待期间角色发生变化")

        read_pair = read_stable_pending_pair if settle and not allow_head else read_pending_pair
        extra = {"allow_head": True} if allow_head else {}
        first, last = read_pair(
            capture if on_confirmed_grid is not None or frames_out is not None else self.take,
            reader=self.reader,
            recognize=self.port.recognize,
            same_scope=lambda: self.scope.binding if self.ready() else None,
            clock=self.clock,
            wait=getattr(self.port, "wait", self.task.sleep),
            observe_role=observe_role if settle or allow_head else None,
            **extra,
        )
        if settle and not allow_head:
            frames = frames[-2:]
        if source_pending_read:
            if not self.ready() or self.committed:
                from ok import Logger

                Logger.get_logger(__name__).info("warehouse_source_pending_check reason=scope_changed")
                raise IncompleteBackpack("待播格没有更新")
            if round(first[1] * 10_000_000) <= newer_than:
                gap = (round(first[1] * 10_000_000) - newer_than) / 10_000_000
                raise SourcePendingReread("frame_fence", f"first_after_fence_s={gap:.3f} stage=processed")
        elif round(first[1] * 10_000_000) <= newer_than or not self.ready():
            raise IncompleteBackpack("待播格没有更新")
        if not (withdrawal_read or store_receipt_read) and (age := self.clock() - first[1]) > (7 if source_pending_read else 4):
            if source_pending_read:
                raise SourcePendingReread("processed_age", f"first_processed_age_s={age:.3f} limit_s=7")
            raise IncompleteBackpack("待播格没有更新")
        pending = confirm_pending_grid(last[2] if allow_head else first[2], last[2])
        if (
            on_confirmed_grid is not None
            and len(frames) == 2
            and all(self.verify_role(frame.snapshot) is True for frame in frames)
            and self.ready()
        ):
            on_confirmed_grid(pending)
        if grids_out is not None:
            grids_out.extend((confirm_pending_grid(first[2], first[2]), pending))
        if frames_out is not None and frames_out is not frames:
            frames_out.extend(frames)
        return pending

    def locate(self, before, source, slot):
        return before.pending.count(None) == 1 and self.locate_vacant(before, source, slot)

    def _between_swipes(self, before, passages, observations, report, *, source=None, vacancy=None):
        """Classify a failed locate; historical frames never select a click."""
        from .warehouse_pending import natural_pending_progress, observed_tail_arrival, read_visible_pending

        if len(observations) != 4 or not self.ready() or self.committed:
            report(
                f"warehouse_pending_detail phase=between_swipes target={vacancy} "
                f"reason=observation_count_or_scope observations={len(observations)} passages={len(passages)} popup=0 store=0"
            )
            return None
        ticks = [t for t, _ in observations]
        grids = [g for _, g in observations]
        if before.frame_number >= ticks[0] or any(a >= b for a, b in itertools.pairwise(ticks)):
            report("warehouse_queue_change type=unstable")
            return None
        baseline = before.pending
        last = grids[-1]
        changed = ",".join(str(i) for i, (a, b) in enumerate(zip(baseline, last, strict=False), 1) if a != b)
        delta = sum(s.count for s in baseline if s) - sum(s.count for s in last if s)
        elapsed = (ticks[-1] - before.frame_number) / 10_000_000
        report(f"warehouse_queue_change slots={changed} delta={delta} seconds={elapsed:.2f} passages={len(passages)}")

        count_rebase = (
            source is not None and type(vacancy) is int and 1 <= vacancy <= 12 and baseline[vacancy - 1] is None
        )
        stable = all(queue_progress(grids[0], g) for g in grids) and all(
            queue_progress(a, b) for a, b in itertools.pairwise(grids)
        )
        counts_only = count_rebase and all(same_pending_cells(baseline, g) for g in grids)
        target_still_empty = count_rebase and all(g[vacancy - 1] is None for g in grids)
        current_layout = target_still_empty and same_pending_cells(grids[-2], last)
        if counts_only or current_layout:
            latest = self.latest
            if (
                latest is not None
                and latest.scope.binding is self.scope.binding
                and before.scope == self.scope.binding
                and round(latest.stamp * 10_000_000) == ticks[-1]
                and self.confirmed_order is None
                and before.stock.count(source) == 1
                and self.ready()
                and not self.committed
            ):
                # Refresh only the current pending baseline, not old receipts
                # or inventory. confirmed_x is set after locate_vacant. The
                # caller still checks source and fresh vacancy before input.
                rebase = "occupied_counts_rechecked" if counts_only else "non_target_layout_rechecked"
                report(f"warehouse_queue_change type={rebase}")
                return last
            report("warehouse_queue_change type=counts_frame_unverified")
            return None

        # A positively new seed in the NEXT empty slot may be cleaned,
        # never an old occupied slot, unseen slot, or a guessed move.
        slot = observed_tail_arrival(baseline, last, counts_may_change=count_rebase)
        if (
            slot
            and all(
                observed_tail_arrival(baseline, g, counts_may_change=count_rebase) == slot
                and g[slot - 1] == last[slot - 1]
                for g in grids
            )
            and (slot == vacancy if count_rebase else stable)
        ):
            self.confirmed_extra = (slot, last, ticks[-1])
            report(f"warehouse_queue_change type=new_tail slot={slot}")
            return None

        if (
            count_rebase and self.allow_extra is True
            and any(s is not None for s in last[vacancy:])
            and all(
                observed_refill_target(baseline, g, vacancy) and g[vacancy - 1] == last[vacancy - 1]
                for g in grids
            )
            and self.latest is not None
            and self.latest.scope.binding is self.scope.binding
            and before.scope == self.scope.binding
            and round(self.latest.stamp * 10_000_000) == ticks[-1]
            and self.confirmed_order is None
            and before.stock.count(source) == 1
            and self.ready()
            and not self.committed
        ):
            self.confirmed_extra = RefillTargetArrival(vacancy, last, ticks[-1])
            report(f"warehouse_queue_change type=new_refill_target slot={vacancy}")
            return None

        if not stable:
            report("warehouse_queue_change type=unstable")
            report(_pending_debug(
                baseline, grids[-2:], target=vacancy, reason="unstable", attempt="recovery", phase="between_swipes",
                detail=f"observations={len(grids)} passages={len(passages)}",
            ))
            return None
        if not passages or not all(natural_pending_progress(baseline, g) for g in grids):
            report("warehouse_queue_change type=unproven")
            report(f"warehouse_pending_detail phase=between_swipes target={vacancy} reason=unproven passages={len(passages)} popup=0 store=0")
            return None

        # Use only an actual intervening warehouse page, never time alone
        # or an interpolated count. Check the full queue between every pair
        # of observations; this cannot increase the per-interval limit.
        prior, tick = baseline, before.frame_number
        for page in passages:
            point = round(page.stamp * 10_000_000)
            if (
                not tick < point < ticks[0]
                or page.scope.binding is not self.scope.binding
                or not self.ready()
                or not self.reader.is_warehouse(page.snapshot)
                or not self.verify_role(page.snapshot)
            ):
                return None
            rows = read_visible_pending(page.snapshot, self.reader, self.port.recognize, modal_boxes=())
            try:
                step = confirm_pending_grid(rows, rows)
            except UnconfirmedGrid:
                report("warehouse_queue_change type=passage_unreadable")
                return None
            if not queue_progress(prior, step):
                report("warehouse_queue_change type=passage_conflict")
                return None
            prior, tick = step, point
        if not all(queue_progress(prior, g) for g in grids) or not self.ready():
            report("warehouse_queue_change type=arrival_conflict")
            return None
        # Re-anchor to fresh frames after interpreting the saved pages. Do
        # not use old pixels, source coordinates or pending indices as input.
        for attempt in range(1, 3):
            check = []
            try:
                current = self.grid(
                    ticks[-1], allow_head=True, frames_out=[], grids_out=check, source_pending_read=True
                )
            except SourcePendingReread as exc:
                report(f"warehouse_source_pending_retry phase=reanchor attempt={attempt} reason={exc.reason}")
                report(_pending_debug(
                    last, (), target=vacancy, reason=exc.reason, attempt=attempt, detail=exc.detail, phase="reanchor"
                ))
                if attempt == 2 or not self.ready() or self.committed:
                    raise
                getattr(self.port, "wait", self.task.sleep)(0.18)
            else:
                break
        if (
            len(check) != 2
            or check[-1] != current
            or not all(queue_progress(last, g) for g in check)
            or not self.ready()
            or self.committed
        ):
            return None
        report("warehouse_queue_change type=progress_relocated")
        return current

    def locate_vacant(self, before, source, slot, *, allow_head=False, need_neighbors=False, claim_recenter=None):
        self.confirmed_extra = None
        self.pending_unverified = False
        self.verified_clearance_target = None
        passages = []
        if before.pending[slot - 1] is not None or before.stock.count(source) != 1 or not exact_title(source.seed):
            return False
        from ok import Logger

        log = Logger.get_logger(__name__)
        from .warehouse_scan.native_collect import _ReleaseGuard, _ScanFocusLost

        guarded = allow_head and callable(getattr(self.port, "recover_focus", None))
        guard = _ReleaseGuard(self.port.mouse) if guarded else None
        errors = (_ScanFocusLost,)
        focus_error = getattr(self.port.mouse, "InputFocusError", None)
        if isinstance(focus_error, type) and issubclass(focus_error, Exception):
            errors += (focus_error,)
        wait = getattr(self.port, "wait", self.task.sleep)

        def current():
            if guarded and self.port.client.foreground_handle() != self.port.front:
                raise _ScanFocusLost("找卡时失焦")
            return self.ready()

        def take():
            current()
            snap = self.take()
            current()
            return snap

        self.confirmed_order = None
        eligible = getattr(self, "cleared_seeds", None) if allow_head else None
        count_rebase = allow_head and getattr(self.request.intent, "refill_per_slot", False) is True

        def refresh(stock, original, frame, cards, row):
            from .warehouse_visible_source import _locally_observed_order, near_pixels

            updated = _locally_observed_order(stock, row, eligible)
            if updated is None or eligible is None or not self.verify_role(frame.snapshot):
                return None
            # No extra read on unchanged pages. This second frame is part
            # of source location, not a withdrawal condition.
            second = take()
            if (
                second.scope.binding is not self.scope.binding
                or second.stamp <= frame.stamp
                or not 0 <= self.clock() - second.stamp <= 0.8
                or not self.reader.is_warehouse(second.snapshot)
                or not self.verify_role(second.snapshot)
            ):
                return None
            observed = self.reader.decode_confirmed(second.snapshot)

            def complete(seq):
                return all(type(c.x) is int and 311 <= c.x <= 1560 for c in seq) and all(
                    145 <= b.x - a.x <= 168 for a, b in itertools.pairwise(seq)
                )

            if (
                not complete(cards)
                or not complete(observed)
                or not near_pixels(tuple(c.x for c in cards), tuple(c.x for c in observed))
                or tuple((c.icon, c.tier, c.quantity) for c in cards)
                != tuple((c.icon, c.tier, c.quantity) for c in observed)
                or not self.ready()
            ):
                return None
            if updated.count(original) == 1:
                active = original
            else:
                match = [s for s in updated if s.seed == original.seed]
                if len(match) != 1 or original.seed not in eligible or match[0].count <= original.count:
                    return None
                active = match[0]
            self.confirmed_order = (updated, active)
            return self.confirmed_order

        deadline = self.clock() + 85
        move, mouse = self.viewport.swipe(self.task.move, guard or self.port.mouse)
        for attempt in range(3):
            scroll = HorizontalScroll(
                hwnd=_native_hwnd(self.scope),
                focused=current,
                reader=self.reader,
                move=move,
                mouse=mouse,
                clock=self.clock,
                wait=wait,
                report_motion=log.info if allow_head else None,
                wider_forward=allow_head,
            )
            if guarded:
                scroll.deadline = deadline
            try:
                if not seek_source(
                    source,
                    take=take,
                    reader=self.reader,
                    scroll=scroll,
                    binding=self.scope.binding,
                    clock=self.clock,
                    ready=current,
                    allow_incomplete_passage=allow_head,
                    need_neighbors=need_neighbors,
                    claim_recenter=claim_recenter,
                    ordered_stock=before.stock if allow_head else None,
                    vacancy_slots=tuple(i for i, c in enumerate(before.pending, 1) if c is None) if allow_head else (),
                    on_target_clearance=(lambda target: setattr(self, "verified_clearance_target", target)) if count_rebase else None,
                    observe_passage=passages.append if allow_head and any(before.pending) else None,
                    **({"refresh": refresh} if eligible else {}),
                    report=log.info if allow_head else None,
                ):
                    return False
                break
            except errors:
                # The drag handler has already left its mouse-up finally.
                # No dialog has been opened and no stock action is in flight.
                if (
                    guard is None
                    or not guard.released
                    or attempt == 2
                    or self.committed
                    or self.clock() >= deadline
                    or not self.restore_for_read()
                ):
                    raise
                passages.clear()
                self.confirmed_order = None
        if guarded and self.clock() >= deadline:
            return False
        if allow_head:
            observations = []

            def read_here(grids):
                frames = []
                try:
                    current = self.grid(
                        before.frame_number,
                        allow_head=True,
                        frames_out=frames,
                        grids_out=grids,
                        source_pending_read=True,
                    )
                except UnconfirmedGrid as exc:
                    motion = getattr(exc, "motion_rows", None)
                    if (
                        not count_rebase
                        or not motion
                        or len(motion) != 2
                        or len(frames) != 2
                        or grids
                        or not self.ready()
                        or not 0 <= self.clock() - frames[0].stamp <= 4
                        or not before.frame_number < round(frames[0].stamp * 10_000_000)
                        or frames[0].stamp >= frames[1].stamp
                        or any(f.scope.binding is not self.scope.binding for f in frames)
                    ):
                        raise
                    # The standard pair already checked both roles at capture.
                    # Only full known grids are eligible here; no unknown slot
                    # can be promoted to an empty one or carry an old count.
                    grids.extend(confirm_pending_grid(row, row) for row in motion)
                    current = grids[-1]
                    if not all(same_pending_cells(grids[0], g) for g in grids) and not all(
                        g[slot - 1] is None for g in grids
                    ):
                        grids.clear()
                        raise
                if len(frames) == len(grids) == 2 and current == grids[-1]:
                    observations.extend((round(f.stamp * 10_000_000), g) for f, g in zip(frames, grids, strict=False))
                return current

            current_grid = verify_located_pending(
                before.pending, read=read_here, ready=self.ready, wait=wait, report=log.info,
                **({"target": slot, "source": source} if count_rebase else {}),
            )
            if current_grid is None:
                current_grid = self._between_swipes(
                    before, passages, observations, log.info, source=source if count_rebase else None, vacancy=slot
                )
        else:
            current_grid = self.grid(before.frame_number)
        if (allow_head and current_grid is None) or (not allow_head and current_grid != before.pending):
            self.pending_unverified = allow_head
            log.info("warehouse_source_pending_changed")
            return False
        self.prepared_pending = current_grid
        self.source = source if self.confirmed_order is None else self.confirmed_order[1]
        return True

    def fresh(self):
        return (
            self.latest is not None
            and self.ready()
            and self.task.executor.device_manager.capture_method.frame_timestamp == self.latest.stamp
            and 0 <= self.clock() - self.latest.stamp <= 0.8
        )

    def click(self, x, y, *, before_dispatch=None, **kwargs):
        import win32api
        import win32gui

        if not self.fresh() or self.committed:
            return False
        hwnd = _native_hwnd(self.scope)
        point = self.viewport.point(x, y)
        method = self.task.executor.device_manager.capture_method
        screen = win32gui.ClientToScreen(hwnd, point)
        if (
            method.get_abs_cords(*point) != screen
            or win32gui.WindowFromPoint(screen) != hwnd
            or win32api.GetAsyncKeyState(1) & 0x8000
            or not self.fresh()
        ):
            return False
        if kwargs["name"] == "seed_store":
            self.committed = True
            self.commit_tick = round(self.clock() * 10_000_000)
        # Executor.sleep can wait indefinitely for the foreground. Keep
        # the original delay after mouse-up, but let the next read recover.
        wait = getattr(self.port, "wait", None)
        delay = kwargs.get("after_sleep", 0)
        if before_dispatch is not None:
            before_dispatch()
        if (
            not callable(wait)
            or delay <= 0
            or getattr(self.request.intent, "operation_mode", None) not in ("default", "clear")
        ):
            return self.task.click(*self.viewport.point(x, y), **kwargs)
        kwargs["after_sleep"] = 0
        sent = self.task.click(*self.viewport.point(x, y), **kwargs)
        if sent is True:
            wait(delay)
        return sent

    def select_exact(self, layout, requested):
        if self.source is None or not self.fresh() or self.committed:
            return False
        if requested is not None and requested != self.source.count:
            hwnd = _native_hwnd(self.scope)
            executor = self.task.executor
            if (
                type(requested) is not int
                or not 1 <= requested <= min(999999, self.source.count)
                or getattr(executor.interaction, "hwnd_window", None) is not executor.device_manager.hwnd_window
                or not self.fresh()
            ):
                return False
            focused = quantity_has_focus(hwnd, self.viewport.layout_for_focus(layout))
            if focused is False and self.fresh():
                return NO_CARET
            if focused is not True or not self.fresh():
                return False
            # No Ctrl+A, deletion, Enter, clipboard or fallback. If the control
            # appends or clamps digits, the exact readbacks fail closed.
            if self.task.input_text(str(requested)) is False:
                return False
            self.task.sleep(0.20)
            return self.ready()
        return self.press_button(layout.max_point)

    def _type_verified(self, layout, requested):
        """Only the already approved preset job can reuse the tested input method."""
        import win32api
        import win32process

        grant = self.request.intent
        hwnd = _native_hwnd(self.scope)
        proof = self.request.quantity_input
        default = getattr(grant, "operation_mode", None) == "default"
        current = (
            default_input_binding(self.task.executor, grant.initial, proof)
            if default and proof is not None
            else verified_input(self.task.executor, grant.initial)
        )
        if (
            self.committed
            or not self.fresh()
            or self.source is None
            or layout.quantity != 1
            or type(requested) is not int
            or not 1 < requested <= self.source.count
            or (requested == self.source.count and not default)
            or proof is None
            or current is not proof
            or not same_integrity(win32process.GetWindowThreadProcessId(hwnd)[1])
            or win32api.GetAsyncKeyState(1) & 0x8000
            or quantity_has_focus(hwnd, self.viewport.layout_for_focus(layout)) is None
            or not self.fresh()
        ):
            return False
        if not send_digits_once(proof.interaction, str(requested)):
            return False
        getattr(self.port, "wait", self.task.sleep)(0.20)
        return self.ready()

    def press_button(self, point):
        import win32api
        import win32gui

        if self.source is None or self.committed or not point or not self.fresh():
            return False
        hwnd = _native_hwnd(self.scope)
        point = self.viewport.point(*point)
        if (
            win32gui.WindowFromPoint(win32gui.ClientToScreen(hwnd, point)) != hwnd
            or win32api.GetAsyncKeyState(1) & 0x8000
            or not self.fresh()
        ):
            return False
        if self.port.mouse.click_down(hwnd, *point, key="left") is False:
            return False
        try:
            getattr(self.port, "wait", self.task.sleep)(0.055)
        finally:
            self.port.mouse.click_up(hwnd, key="left")
        getattr(self.port, "wait", self.task.sleep)(0.20)
        return self.ready()

    def controls(self, *, readback, locate=None, verified_type=None):
        if not callable(readback):
            raise ValueError("存入需要独立的已绑定回执读取器")

        def boxes(image):
            out = self.port.engine.ocr(image, det=True, cls=False)
            return (out[0] or ()) if out else ()

        return WarehouseStoreControls(
            binding=self.scope.binding,
            reader=self.reader,
            take=self.take,
            recognize=self.port.recognize,
            ocr_boxes=boxes,
            local_ready=self.ready,
            ocr_line=lambda image: single_line(self.port.engine, image),
            press_button=self.press_button,
            verified_type=verified_type
            or (self._type_verified if getattr(self.request, "quantity_input", None) else None),
            verified_full_stack=(getattr(self.request.intent, "operation_mode", None) == "default"),
            wide_panel=(getattr(self.request.intent, "operation_mode", None) == "default"),
            dynamic_witness=(getattr(self.request.intent, "operation_mode", None) == "default"),
            refill_target_only=(
                getattr(self.request.intent, "operation_mode", None) == "default"
                and getattr(self.request.intent, "refill_per_slot", False) is True
            ),
            click=self.click,
            select_exact=self.select_exact,
            rescan_after=readback,
            exact_title=exact_title,
            wait=getattr(self.port, "wait", self.task.sleep),
            clock=self.clock,
            locate=locate or self.locate,
            verify_role=self.verify_role,
        )
