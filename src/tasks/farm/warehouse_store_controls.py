"""Bound source, modal, and final click for the opt-in preset-apply task."""

from dataclasses import dataclass
from math import isfinite
from time import perf_counter

from .warehouse_pending import CENTERS, PendingCell, pending_hidden, read_visible_pending
from .warehouse_store_dialog import (
    ControlEvidence,
    enabled_step,
    locate_store_dialog_in_frame,
    read_control_dialog,
    read_verified_dialog,
    warehouse_title,
)
from .warehouse_store_sequence import StoreDialog, VisibleStorePrecommit
from .warehouse_visible_source import (
    STORE_PIXEL_TOLERANCE,
    PopupEvidence,
    find_visible_source,
    near_pixels,
    same_popup_card,
    same_visible_source,
)

MAX_STEPS = 3
OPENING_READS = 3
PANEL_BOUNDARY_READS = 5
PANEL_BOUNDARY_MISSING = "已定位存入标签，弹窗边界未确认"
# Largest measured surface (460) minus smallest Store-to-bottom gap (25),
# plus expanded region (8) and spare allowance. Used only for neutral Cancel.
_CANCEL_PANEL_REACH = 450
_HEADER = (884, 270, 1042, 312)

NO_CARET = object()


@dataclass(frozen=True)
class _Proof:
    dialog: StoreDialog
    point: tuple[int, int]
    panel: tuple[int, int, int, int]
    source_frame_stamp: float
    anchors: tuple = ()
    steps: tuple = (None, None)
    witness: int | None = None
    buttons: tuple = (False, False)


def _confirmed_step(first, second, direction):
    i = int(direction > 0)
    point = second.steps[i]
    return point if near_pixels(point, first.steps[i]) else None


class WarehouseStoreControls:
    """Reuses a task's foreground WGC and existing mouse / amount controls.

    It never searches by old ordinals, merges, or automatically retries a write.
    A discarded source proof cannot be used by another attempt.
    """

    def __init__(
        self,
        *,
        binding,
        reader,
        take,
        recognize,
        ocr_boxes,
        local_ready,
        click,
        select_exact,
        rescan_after,
        exact_title,
        wait,
        clock=perf_counter,
        locate=None,
        verify_role=None,
        ocr_line=None,
        press_button=None,
        verified_type=None,
        verified_full_stack=False,
        wide_panel=False,
        dynamic_witness=False,
        refill_target_only=False,
    ):
        self.dynamic_witness = dynamic_witness
        self._refill_target_only = dynamic_witness and refill_target_only
        self._refill_target_slot = None
        self._vacancies = ()
        self._witness = self._opened_vacancy = None
        self.verified_type = verified_type
        self.verified_full_stack = verified_full_stack
        self.wide_panel = wide_panel
        self.ocr_line, self.press_button = ocr_line, press_button
        self.no_caret_limit = False
        self.locate, self.verify_role = locate, verify_role
        self.binding, self.reader, self.take = binding, reader, take
        self.recognize, self.ocr_boxes = recognize, ocr_boxes
        self.ready, self.click, self.select_exact = local_ready, click, select_exact
        self.readback, self.exact_title = rescan_after, exact_title
        self.wait, self.clock = wait, clock
        self._source = None
        self._probe = None
        self._precommit = None
        self._last_stamp = None
        self._popup_refreshes = 0
        self._opening_reads = 0
        self._unresolved_card = False
        self._edge_gap = False
        self._dismiss_only = None
        self._occupied_dismiss_slot = None
        self._recovery_target = None
        self._initial_clearance_popup = False
        self.store_attempted = False
        self._local_logged = False
        self._adjusted = False
        self._neutral_header = None
        self._dismiss_background = None
        self._dismiss_regions = ()
        self.open_attempted = False
        self.dismiss_attempted = False
        self.last_check = ""
        self.last_diagnostic = None
        self.open_click_ack = False
        self.requested_witness_slot = None
        self.store_click_ack = False
        self._fresh_failure = ("freshness_unverified", {})
        self._capture_failure = ("capture_unverified", {})

    def _note(self, stage, reason, **facts):
        # Diagnostic state is separate from last_check, which controls retries
        # and the safe cancellation path. Never log inline before a click.
        self.last_diagnostic = (stage, reason, facts)

    def _fresh_note(self, stage, **facts):
        reason, timing = self._fresh_failure
        self._note(stage, reason, **timing, **facts)

    def _capture_note(self, stage):
        reason, facts = self._capture_failure
        self._note(stage, reason, **facts)

    def _capture(self):
        self._capture_failure = ("capture_unverified", {})
        if self.ready() is not True:
            self._capture_failure = ("scope_unverified_before_capture", {"scope": "unverified"})
            return None
        try:
            f = self.take()
        except Exception as exc:
            code = {
                "不是新的原生帧": "native_frame_not_newer",
                "采集窗口或仓库已改变": "native_scope_or_page_changed",
                "原生画面与游戏客户区大小不一致": "capture_viewport_changed",
                "画面存在黑边或未显示游戏，未执行操作": "capture_viewport_unverified",
            }.get(exc.args[0] if len(exc.args) == 1 and type(exc.args[0]) is str else None, "capture_exception")
            self._capture_failure = (code, {"exception": type(exc).__name__})
            raise
        stamp = getattr(f, "stamp", None)
        if self.ready() is not True:
            self._capture_failure = ("scope_unverified_after_capture", {"scope": "unverified"})
            return None
        if f.scope.binding != self.binding:
            self._capture_failure = ("capture_binding_changed", {"scope": "unverified"})
            return None
        if stamp is None or type(stamp) not in (float, int) or not isfinite(stamp):
            self._capture_failure = ("capture_stamp_invalid", {"scope": "ready"})
            return None
        age = self.clock() - stamp
        if not 0 <= age <= 0.8:
            self._capture_failure = ("capture_frame_age", {"scope": "ready", "age_s": round(age, 3), "limit_s": 0.8})
            return None
        if self._last_stamp is not None and stamp <= self._last_stamp:
            self._capture_failure = ("capture_not_newer", {
                "scope": "ready", "age_s": round(age, 3), "since_prior_s": round(stamp - self._last_stamp, 6),
            })
            return None
        self._last_stamp = stamp
        return f

    def _capture_at(self, stage):
        try:
            frame = self._capture()
        except Exception as exc:
            self._capture_note(stage)
            if "exception" not in self._capture_failure[1]:
                self._note(stage, "capture_exception", exception=type(exc).__name__)
            raise
        if frame is None:
            self._capture_note(stage)
        return frame

    @property
    def proven_occupied_dismiss_slot(self):
        return self._occupied_dismiss_slot

    def lock_recovery_target(self, slot, *, initial_clearance_popup=False):
        if not self._refill_target_only or type(slot) is not int or not 1 <= slot <= len(CENTERS):
            return False
        self._recovery_target = slot
        self._initial_clearance_popup = initial_clearance_popup is True
        return True

    def _vacant(self, f, slot, *, modal=()):
        # Automatic fill has no destination selector. An OCR miss is neither
        # an empty cell nor proof that all other verified vacancies vanished.
        choices = (slot,)
        if modal and self.dynamic_witness and self._recovery_target is None and slot in self._vacancies:
            center = (modal[0][0] + modal[0][2]) / 2
            ordered = sorted(self._vacancies, key=lambda i: -abs(round(CENTERS[i - 1][0] * 0.75) - center))
            preferred = (self._refill_target_slot,) if self._refill_target_slot is not None else ()
            choices = tuple(dict.fromkeys((*preferred, self._witness or slot, slot, *ordered)))
        visible = 0
        other_occupied = []
        for candidate in choices:
            if pending_hidden(candidate, modal):
                # Only the opening pair's exact vacancy may use its complete
                # exposed label when the panel overlaps its otherwise empty art.
                if self.dynamic_witness and candidate == self._opened_vacancy and self._fresh(f.stamp):
                    from .warehouse_pending import exposed_empty_marker

                    if exposed_empty_marker(f.snapshot, candidate, self.recognize, modal):
                        self._witness = candidate
                        return True
                continue
            if not self._fresh(f.stamp):
                self.last_check = "空格核对时画面已过期或窗口已变化"
                self._fresh_note("modal_vacancy" if modal else "opening_vacancy", slot=candidate)
                return False
            visible += 1
            cells = read_visible_pending(
                f.snapshot, self.reader, self.recognize, modal_boxes=modal, only_slot=candidate
            )
            if any(c.slot == candidate and c.stack is not None for c in cells):
                if self._refill_target_slot is not None and candidate != self._refill_target_slot:
                    if self._source is not None and any(c.stack and c.stack.seed == self._source.stack.seed for c in cells):
                        self.last_check = f"第 {candidate} 格已看到同品同星，可能合并，未提交"
                        self._note("modal_vacancy", "same_grade_already_pending", slot=candidate)
                        return False
                    other_occupied.append(candidate)  # Not the next target; never clear it here.
                    continue
                self.last_check = f"原空格第 {candidate} 格已被占用"
                self._note("modal_vacancy" if modal else "opening_vacancy", "occupied", slot=candidate)
                return False
            if PendingCell(candidate, None) in cells:
                self._witness = candidate
                return True
        self.last_check = f"弹窗外 {visible} 个候选空格未读到待添加" if visible else "弹窗遮挡全部候选空格"
        if other_occupied:
            self.last_check += "；非目标格已占用：" + "、".join(map(str, other_occupied))
        self._note(
            "modal_vacancy" if modal else "opening_vacancy",
            "no_positive_empty_marker" if visible else "all_witnesses_occluded",
            visible=visible, other_occupied=tuple(other_occupied),
        )
        return False

    def _visible(self, f, source, *, modal=(), evidence=None, trace=None):
        return find_visible_source(
            f.snapshot,
            self.reader,
            source=source,
            binding=self.binding,
            captured_at=f.stamp,
            now=self.clock(),
            modal_boxes=modal,
            evidence=evidence,
            **({"trace": trace} if trace is not None else {}),
        )

    def _opening_card(self, f, source, stage):
        trace = {}
        try:
            card = self._visible(f, source, trace=trace)
        except Exception as exc:
            self._note(stage, "source_matcher_exception", exception=type(exc).__name__)
            raise
        if card is None:
            self._note(stage, trace.pop("reason", "visible_source_unverified"), **trace)
        return card

    def _popup_card(self, f, source, panel):
        if self._source is None:
            return False, False
        evidence = PopupEvidence(self._source) if self.dynamic_witness else None
        visible = self._visible(f, source, modal=(panel,), evidence=evidence)
        self._unresolved_card = not same_popup_card(self._source, visible)
        self._edge_gap = bool(evidence and evidence.edge_gap)
        if self._unresolved_card:
            self.last_check = (evidence.reason if evidence is not None else "") or "弹窗已识别，来源卡未再次确认"
            return False, bool(evidence and evidence.missing)
        if evidence is not None and evidence.local and not self._local_logged:
            from ok import Logger

            Logger.get_logger(__name__).info("warehouse_popup_source_local_geometry paired_edges=1")
            self._local_logged = True
        return True, False

    def _retry_card_read(self, stamp):
        if self._popup_refreshes >= 2 or not self._fresh(stamp):
            return False
        self._popup_refreshes += 1
        from ok import Logger

        Logger.get_logger(__name__).info(
            f"warehouse_popup_source_reread retry={self._popup_refreshes} reason={self.last_check}"
        )
        self.wait(0.12)
        return True

    def _retain_occupied_cancel(self, frame, source, layout, panel, stamp):
        """No dialog or vacancy proof is returned to the Store sequence."""
        target = self._refill_target_slot
        diagnostic = self.last_diagnostic
        if (
            target is None
            or (self._recovery_target is not None and not self._initial_clearance_popup)
            or target != self._opened_vacancy
            or not diagnostic
            or diagnostic[:2] != ("modal_vacancy", "occupied")
            or diagnostic[2].get("slot") != target
            or self._probe is not None
            or self._adjusted
            or self.dismiss_attempted
            or not self.open_attempted
            or not self.open_click_ack
            or self.store_attempted
            or self.store_click_ack
        ):
            return
        reason = self.last_check
        matched, _ = self._popup_card(frame, source, panel)
        self.last_check = reason
        if matched and self._fresh(frame.stamp):
            dialog = StoreDialog(self.binding, stamp, source, target, layout.quantity)
            points = (layout.min_point, layout.max_point, layout.quantity_point)
            self._dismiss_only = _Proof(dialog, layout.store_point, panel, frame.stamp, points)
            self._occupied_dismiss_slot = target
        self._note("modal_vacancy", "occupied", slot=target,
                   cancel_only_proof=self._occupied_dismiss_slot == target)

    def _peek(self, source, slot, *, after=0, expect=None, prior=None, boundary_only=False):
        if self.dynamic_witness and self._probe is None:
            # Only repeated absent geometry can request extra opening frames.
            if self._opening_reads >= (PANEL_BOUNDARY_READS if boundary_only else OPENING_READS):
                self._note("modal_capture", "opening_read_budget", reads=self._opening_reads)
                return None
            self._opening_reads += 1
        self.last_diagnostic = None
        f = self._capture_at("modal_capture")
        self.last_check = "没有取得同窗口的新画面"
        if f is None:
            return None
        if self._source is None:
            self._note("modal_capture", "source_proof_absent")
            return None
        stamp = round(f.stamp * 10_000_000)
        if stamp <= after:
            self._note("modal_capture", "frame_fence", after_fence_s=(stamp - after) / 10_000_000)
            return None
        if self.ocr_line is None or self.verify_role is None:
            self._note("modal_parse", "reader_unavailable")
            return None
        title = warehouse_title(source.seed, self.exact_title)
        read = ControlEvidence()
        if self.dynamic_witness:
            read.button_mode = "readback" if self._adjusted else "measure"
        try:
            found = read_verified_dialog(
                f.snapshot,
                source_box=self._source.box,
                expected_title=title,
                source_count=source.count,
                ocr_boxes=self.ocr_boxes,
                ocr_line=self.ocr_line,
                evidence=read,
                wide_panel=self.wide_panel,
            )
        except Exception as exc:
            self._note("modal_parse", "reader_exception", exception=type(exc).__name__)
            raise
        if not found:
            self.last_check = read.reason
            self._note("modal_parse", "layout_unverified", missing=read.missing, ambiguous=read.ambiguous)
            if (
                self.dynamic_witness
                and self._probe is None
                and read.reason == PANEL_BOUNDARY_MISSING
                and not read.ambiguous
                and OPENING_READS <= self._opening_reads < PANEL_BOUNDARY_READS
                and self._fresh(f.stamp)
            ):
                from ok import Logger

                Logger.get_logger(__name__).info(
                    f"warehouse_popup_panel_reread opening={self._opening_reads + 1}/{PANEL_BOUNDARY_READS}"
                )
                self.wait(0.12)
                return self._peek(source, slot, after=stamp, expect=expect, prior=prior, boundary_only=True)
            if (
                self.dynamic_witness
                and not read.ambiguous
                and (read.missing or read.reason in ("未定位存入标签", "已定位存入标签，弹窗边界未确认"))
                and self._retry_card_read(f.stamp)
            ):
                return self._peek(source, slot, after=stamp, expect=expect, prior=prior)
            return None
        if self.verify_role(f.snapshot) is not True:
            self.last_check = "弹窗已识别，角色没有通过核对"
            self._note("modal_scope", "role_unverified")
            return None
        layout, panel = found
        if expect is not None and layout.quantity != expect:
            self.last_check = "弹窗读到的数量与请求不符"
            self._note("modal_quantity", "amount_mismatch", expected=expect, observed=layout.quantity)
            return None
        vacant = self._vacant(f, slot, modal=(panel,))
        covered_only = (
            not vacant
            and self.dynamic_witness
            and self._probe is None
            and self._opened_vacancy in self._vacancies
            and not self._adjusted
            and self.last_check == "弹窗遮挡全部候选空格"
        )
        if not vacant and not covered_only:
            self._retain_occupied_cancel(f, source, layout, panel, stamp)
            if self.dynamic_witness and self.last_check.startswith("弹窗外") and self._retry_card_read(f.stamp):
                return self._peek(source, slot, after=stamp, expect=layout.quantity, prior=prior)
            return None
        steps = tuple(enabled_step(f.snapshot, layout, d) for d in (-1, 1))
        if not self._fresh(f.stamp):
            self.last_check = "识别完成时画面过期或游戏失焦"
            self._fresh_note("modal_after_controls", observed=layout.quantity)
            return None
        dialog = StoreDialog(self.binding, stamp, source, slot, layout.quantity)
        anchors = (layout.min_point, layout.max_point, layout.quantity_point)
        proof = _Proof(dialog, layout.store_point, panel, f.stamp, anchors, steps, self._witness, read.buttons)
        if self._probe is not None and not _same_panel(self._probe, proof):
            self.last_check = "两次读到的弹窗位置不一致"
            self._note("modal_geometry", "panel_moved", tolerance_px=STORE_PIXEL_TOLERANCE)
            return None
        if prior is not None and (
            not _same_panel(prior, proof) or (not self.dynamic_witness and not _same_steps(prior, proof))
        ):
            self.last_check = "来源补读时弹窗或控件发生变化"
            self._note("modal_geometry", "panel_or_controls_changed")
            return None
        try:
            matches, missing = self._popup_card(f, source, panel)
        except Exception as exc:
            self._note("modal_source_match", "matcher_exception", exception=type(exc).__name__)
            raise
        if not self._fresh(f.stamp):
            self.last_check = "来源核对时画面过期或失焦"
            self._fresh_note("modal_after_source_match", matched=matches, missing=missing, edge_gap=self._edge_gap)
            return None
        if covered_only:
            # A fully covered vacancy is not proof for a Store. If the popup
            # and source are both exact, retain only the non-action exit.
            if matches:
                self._dismiss_only = proof
            return None
        if not matches:
            self._note("modal_source_match", "source_not_reconfirmed", missing=missing, edge_gap=self._edge_gap)
            if not missing or not self._retry_card_read(f.stamp):
                if (
                    missing
                    and self._edge_gap
                    and self._opening_reads == OPENING_READS
                    and self._probe is None
                    and not self._adjusted
                ):
                    # Not a source proof. Safe exit only, with a fresh title,
                    # same dialog controls, and post-close plain stock checks.
                    self._dismiss_only = proof
                return None
            # Two extra reads at most per popup, never a second source
            # click. Retain the original controls and measured amount.
            return self._peek(source, slot, after=stamp, expect=layout.quantity, prior=prior or proof)
        self.last_check = ""
        self.last_diagnostic = None
        return proof, layout

    def _fresh(self, stamp):
        if self.ready() is not True:
            self._fresh_failure = ("scope_unverified", {"scope": "unverified", "age_s": None})
            return False
        age = self.clock() - stamp
        if not 0 <= age <= 0.8:
            self._fresh_failure = ("frame_age", {"scope": "ready", "age_s": round(age, 3), "limit_s": 0.8})
            return False
        return True

    def _opening_marker(self, frame, slot):
        """True = empty, None = missing only, False = stop. No popup evidence."""
        if not self.dynamic_witness:
            return self._vacant(frame, slot)
        if slot not in self._vacancies:
            self._note("opening_vacancy", "slot_not_in_verified_vacancies", slot=slot)
            return False
        if not self._fresh(frame.stamp):
            self._fresh_note("opening_vacancy", slot=slot)
            return False
        issues = set()
        cells = read_visible_pending(
            frame.snapshot, self.reader, self.recognize, modal_boxes=(), only_slot=slot, issues=issues
        )
        if cells == (PendingCell(slot, None),):
            return True
        # A recognized stack, or a recognized icon with uncertain tier/count,
        # is not a missing "Add" label. Neither is a visible removal button.
        if cells or any(reason != "图标或空格字样" for _, reason in issues):
            self.last_check = f"原空格第 {slot} 格疑似已被占用"
            self._note("opening_vacancy", "occupied" if cells else "occupation_unconfirmed", slot=slot)
            return False
        feature = getattr(self.reader, "pending_feature", None)
        if callable(feature):
            from .pending_minus_readonly import minus_point

            if minus_point(feature, frame.snapshot, slot) is not None:
                self.last_check = f"原空格第 {slot} 格出现减号"
                self._note("opening_vacancy", "minus_visible", slot=slot)
                return False
        return None

    def _opening_pair(self, first, second, slot, initial, *, exact_slot=False):
        current = self._opening_marker(second, slot)
        if current is False or initial is False:
            return False
        if initial is True and current is True:
            self._opened_vacancy = slot
            return True
        if not exact_slot and self.dynamic_witness and self._recovery_target is None:
            # Both original reads were checked for occupation. Reuse exactly
            # these two fresh frames; never carry an alternate into the popup.
            for candidate in self._vacancies:
                if candidate == slot:
                    continue
                a = self._opening_marker(first, candidate)
                if a is False:
                    if self._refill_target_slot is not None and candidate != self._refill_target_slot:
                        continue
                    return False
                b = self._opening_marker(second, candidate)
                if b is False:
                    if self._refill_target_slot is not None and candidate != self._refill_target_slot:
                        continue
                    return False
                if a is True and b is True:
                    self._opened_vacancy = candidate
                    if self._fresh(first.stamp):
                        return True
                    self._fresh_note("opening_frame1_after_witness_pair", slot=candidate)
                    return False
        self.last_check = "打开前未在两帧中确认同一空格"
        self._note("opening_vacancy_pair", "same_empty_slot_unverified", slot=slot, first=initial, second=current)
        return False

    def open_source(self, before, source, slot):
        self.no_caret_limit = False
        self._dismiss_background = None
        self._dismiss_regions = ()
        self.last_check = "点开前未复核来源卡与空格"
        self.last_diagnostic = None
        self.requested_witness_slot = slot
        self._source = self._probe = self._precommit = None
        self._vacancies = tuple(i for i, item in enumerate(before.pending, 1) if item is None)
        self._refill_target_slot = self._vacancies[0] if self._refill_target_only and self._vacancies else None
        opening_slot = self._refill_target_slot or slot
        if self._recovery_target is not None and (slot != opening_slot or opening_slot != self._recovery_target):
            self._note("opening_preflight", "locked_recovery_target_changed")
            return None
        self._witness = None
        self._opened_vacancy = None
        if self.ocr_line is None or self.verify_role is None or self.press_button is None:
            self._note("opening_preflight", "adapter_unavailable")
            return None
        if before.scope != self.binding:
            self._note("opening_preflight", "binding_changed")
            return None
        if before.pending[slot - 1] is not None:
            self._note("opening_preflight", "planned_witness_occupied", slot=slot)
            return None
        if self.locate is not None and self.locate(before, source, slot) is not True:
            self._note("opening_preflight", "source_locator_unverified")
            return None
        for attempt in (1, 2):
            first = self._capture_at("opening_frame1")
            if first is None:
                return None
            delta = round(first.stamp * 10_000_000) - before.frame_number
            if delta <= 0:
                self._note("opening_frame1", "frame_fence", after_fence_s=delta / 10_000_000)
                return None
            if attempt > 1 and self.verify_role(first.snapshot) is not True:
                self._note("opening_frame1", "role_unverified", attempt=attempt)
                return None
            a = self._opening_card(first, source, "opening_source1")
            if a is None:
                return None
            initial = self._opening_marker(first, opening_slot)
            if initial is False:
                return None
            if not self._fresh(first.stamp):
                self._fresh_note("opening_frame1_after_vacancy", slot=opening_slot)
                return None
            self.wait(0.08)
            second = self._capture_at("opening_frame2")
            if second is None:
                return None
            if attempt > 1 and self.verify_role(second.snapshot) is not True:
                self._note("opening_frame2", "role_unverified", attempt=attempt)
                return None
            b = self._opening_card(second, source, "opening_source2")
            if b is None:
                return None
            expected_x = getattr(self.reader, "confirmed_x", None)
            offsets = tuple(v.box[0] + 52 - expected_x for v in (a, b)) if type(expected_x) is int else ()
            within_anchor = bool(offsets) and all(abs(off) <= STORE_PIXEL_TOLERANCE for off in offsets)
            if not same_visible_source(a, b, tolerance=STORE_PIXEL_TOLERANCE):
                dt = b.frame_stamp - a.frame_stamp
                box_delta = tuple(y - x for x, y in zip(a.box, b.box, strict=True))
                same_item = a.binding == b.binding and a.stack == b.stack
                geometry = near_pixels(a.box, b.box, tolerance=STORE_PIXEL_TOLERANCE)
                retryable = (
                    attempt == 1 and self._refill_target_only and within_anchor and same_item
                    and initial is True and not self.open_attempted and not self.store_attempted
                    and not self.store_click_ack and opening_slot == self._refill_target_slot
                    and dt > 0 and (dt > 0.8 or not geometry)
                )
                # A new pair, never an old frame plus a new frame. A real/unknown occupied
                # slot is not a source mismatch and cannot authorize this reread.
                if retryable:
                    marker = self._opening_marker(second, opening_slot)
                    if marker is False:
                        return None
                    if marker is True:
                        if self.verify_role(second.snapshot) is not True:
                            self._note("opening_source_retry", "role_unverified", attempt=attempt)
                            return None
                        self.wait(0.12)
                        continue
                self._note(
                    "opening_source_pair", "cards_disagree", attempt=attempt, frame_gap_s=round(dt, 6),
                    timing_ok=0 < dt <= 0.8, geometry_ok=geometry, same_item=same_item,
                    box_deltas_px=box_delta, anchor_offsets_px=offsets, tolerance_px=STORE_PIXEL_TOLERANCE,
                )
                return None
            if self.dynamic_witness and offsets and not within_anchor:
                self._note("opening_source_pair", "source_anchor_moved", offsets_px=offsets,
                           tolerance_px=STORE_PIXEL_TOLERANCE)
                return None
            if not self._opening_pair(first, second, opening_slot, initial, exact_slot=attempt > 1):
                return None
            if not self._fresh(second.stamp):
                self._fresh_note("opening_frame2_after_witness_pair", slot=opening_slot)
                return None
            break
        self._source = b
        if self.dynamic_witness:
            x0, y0, x1, y1 = _HEADER
            self._neutral_header = second.snapshot[y0:y1, x0:x1].copy()
            # Capture only the strip containing Store/quantity, outside the pending grid.
            self._dismiss_background = second.snapshot[675:900, :].copy()
        x, y = (b.box[0] + b.box[2]) // 2, (b.box[1] + b.box[3]) // 2
        self.last_check = "打开来源卡的点击未完成"
        self.open_attempted = True
        self.open_click_ack = False
        self._note("opening_click", "dispatch_not_confirmed")
        if self.click(x, y, name="seed_open", interval=0, down_time=0.055, after_sleep=0.45) is not True:
            return None
        self.open_click_ack = True
        fence = round(second.stamp * 10_000_000)
        result = self._peek(source, slot, after=fence)
        retryable = {"未定位存入标签"}
        if self.wide_panel:
            retryable.add(PANEL_BOUNDARY_MISSING)
        if result is None and self._popup_refreshes == 0 and self.last_check in retryable and self.ready() is True:
            self._popup_refreshes += 1
            # Give the popup one extra passive read; never click the card twice.
            retry_fence = max(fence, round(self._last_stamp * 10_000_000)) if self._last_stamp else fence
            self.wait(0.22 if self.wide_panel else 0.18)
            result = self._peek(source, slot, after=retry_fence)
        if result is None:
            return None
        self._probe, _layout = result
        return self._probe.dialog

    def _read_change(self, proof, expected, *, maximum=None):
        self._adjusted = True
        previous = proof.dialog
        # Only a lingering *old* value after one button press is a possible
        # animation frame. Recheck passively in the shared two-read budget.
        # Never replay input, ignore a third value, or credit an old amount.
        fence = previous.frame_number
        wait_for_change = maximum is not None or (
            self.dynamic_witness and expected is not None and expected != previous.count
        )
        while True:
            first = self._peek(
                previous.source, previous.target_slot, after=fence, expect=None if wait_for_change else expected
            )
            if first is None or not _same_panel(proof, first[0]):
                return None
            amount = first[0].dialog.count
            if maximum is not None:
                if previous.count < amount <= maximum:
                    break
            elif not wait_for_change or amount == expected:
                break
            if amount != previous.count:
                self.last_check = "弹窗读到的数量与请求不符"
                self._note("amount_readback", "amount_outside_request", observed=amount, previous=previous.count,
                           expected=expected, maximum=maximum)
                return None
            self.last_check = "调量后仍为原数值，未再次点击"
            self._note("amount_readback", "still_initial_amount", observed=amount, expected=expected, maximum=maximum)
            if not self._retry_card_read(first[0].source_frame_stamp):
                return None
            fence = first[0].dialog.frame_number
        if expected is None and amount <= previous.count:
            return None
        self.wait(0.08)
        second = self._peek(previous.source, previous.target_slot, after=first[0].dialog.frame_number, expect=amount)
        if (
            second is None
            or not _same_panel(first[0], second[0])
            or (not self.dynamic_witness and not _same_steps(first[0], second[0]))
        ):
            return None
        return first[0], *second

    def _focused_one(self, previous, expected_layout):
        """Reuse the diagnostic's post-field-click read; never supplies a Store point.

        The caller has just clicked the measured field after exact amount 1
        was independently confirmed. An unreadable selected glyph is not a
        fresh reading; a conflicting decimal is still rejected below.
        """
        if self._source is None or self.verify_role is None:
            return False
        x = (self._source.box[0] + self._source.box[2]) // 2
        verified = 0
        for _ in range(4):  # two required observations plus the shared gap budget
            if verified:
                self.wait(0.08)
            f = self._capture()
            if f is None or round(f.stamp * 10_000_000) <= previous.dialog.frame_number:
                self.last_check = "点数字栏后未取得同窗口的新画面"
                return False
            evidence = ControlEvidence(button_mode="readback" if self.dynamic_witness else None)
            found = read_control_dialog(
                f.snapshot,
                left=max(0, x - 285),
                right=min(1920, x + 285),
                titles={expected_layout.title},
                ocr_boxes=self.ocr_boxes,
                ocr_line=self.ocr_line,
                read_only=True,
                pre_type_one=True,
                confirmed_click=True,
                wide_panel=self.wide_panel,
                evidence=evidence,
            )
            if not found:
                self.last_check = "点数字栏后：" + evidence.reason
                if (
                    self.dynamic_witness
                    and not evidence.ambiguous
                    and evidence.missing
                    and self._retry_card_read(f.stamp)
                ):
                    continue
                return False
            if not near_pixels(found[1], previous.panel) or not _same_amount_layout(found[0], expected_layout):
                self.last_check = "点数字栏后弹窗位置、控件或原值变化"
                return False
            if self.verify_role(f.snapshot) is not True:
                self.last_check = "点数字栏后角色未确认"
                return False
            if not self._vacant(f, previous.dialog.target_slot, modal=(found[1],)):
                return False
            matches, missing = self._popup_card(f, previous.dialog.source, found[1])
            if not matches:
                if missing and self._retry_card_read(f.stamp):
                    continue
                return False
            if not self._fresh(f.stamp):
                self.last_check = "点数字栏后画面时效未确认"
                return False
            verified += 1
            if verified == 2:
                self.last_check = ""
                return True
        return False

    def _read_cancel_anchor(self, session, source, frame):
        """Never a Store proof: verify a neutral title above a bound control group."""
        import numpy as np

        from .warehouse_gate import TITLE, normalized

        opened_source = self._source
        if opened_source is None:
            return None
        picture = frame.snapshot
        x0, y0, x1, y1 = _HEADER
        neutral = picture[y0:y1, x0:x1]
        if self._neutral_header is None or not np.array_equal(neutral, self._neutral_header):
            return None
        labels = session.task.ocr(*TITLE, frame=picture)
        if len(labels) != 1 or normalized(labels[0].name) != "种子仓库":
            return None
        point = tuple(labels[0].center())
        if len(point) != 2 or not (907 <= point[0] <= 1017 and 277 <= point[1] <= 305):
            return None
        source_proof = self._visible(frame, source)
        if source_proof is None or not near_pixels(source_proof.box, opened_source.box):
            return None

        def unique_store_boxes(area):
            rows = tuple(self.ocr_boxes(area))
            return rows if sum(normalized(label) == "存入" for _, (label, _) in rows) == 1 else ()

        layout = locate_store_dialog_in_frame(
            picture,
            source_box=opened_source.box,
            expected_title=warehouse_title(source.seed, self.exact_title),
            source_count=source.count,
            ocr_boxes=unique_store_boxes,
        )
        if layout is None:
            return None
        x, y = layout.store_point
        highest_normal = y - _CANCEL_PANEL_REACH
        if abs(x - (opened_source.box[0] + opened_source.box[2]) / 2) > 28 or y1 + 20 > highest_normal:
            return None
        return point, layout, highest_normal

    def _dismiss_without_panel(self, session, source):
        """A one-shot, cancel-only evidence path; require ordinary stock evidence after it."""
        verify_role = self.verify_role
        if (
            verify_role is None
            or self._probe is not None
            or self._dismiss_only is not None
            or self._adjusted
            or self._unresolved_card
            or self.last_check != PANEL_BOUNDARY_MISSING
            or self._opening_reads != PANEL_BOUNDARY_READS
            or self._neutral_header is None
        ):
            return False
        previous = None
        for _ in range(2):
            frame = self._capture()
            if frame is None or verify_role(frame.snapshot) is not True:
                return False
            seen = self._read_cancel_anchor(session, source, frame)
            if seen is None or not self.ready() or session.committed:
                return False
            point, layout, top_fence = seen
            if previous is not None:
                old_point, old_layout, _ = previous
                if (
                    not near_pixels(point, old_point)
                    or not near_pixels(layout.store_point, old_layout.store_point)
                    or not near_pixels(layout.quantity_point, old_layout.quantity_point)
                    or not near_pixels(layout.min_point, old_layout.min_point)
                    or not near_pixels(layout.max_point, old_layout.max_point)
                    or layout.quantity != old_layout.quantity
                    or layout.title != old_layout.title
                ):
                    return False
            previous = seen
        return self._click_dismiss_header(session, point, top_fence, frame.snapshot, layout)

    def dismiss_unsubmitted(self, session, source):
        """Only a still-bound popup may receive one non-action header click."""

        from .warehouse_gate import TITLE, normalized

        if (
            not self.dynamic_witness
            or self._source is None
            or self.verify_role is None
            or session.committed
            or not self.open_attempted
            or not self.ready()
            or (self._occupied_dismiss_slot is not None and (
                self.store_attempted or self.store_click_ack or self.dismiss_attempted or not self.open_click_ack
            ))
        ):
            return False
        exit_proof = self._dismiss_only
        if source != self._source.stack:
            return False
        if exit_proof is None and (self._unresolved_card or self._probe is None):
            return self._dismiss_without_panel(session, source)
        previous = None
        for _ in range(2):
            frame = self._capture()
            if frame is None or self.verify_role(frame.snapshot) is not True:
                return False
            labels = session.task.ocr(*TITLE, frame=frame.snapshot)
            if len(labels) != 1 or normalized(labels[0].name) != "种子仓库":
                return False
            point = tuple(labels[0].center())
            if len(point) != 2 or not (907 <= point[0] <= 1017 and 277 <= point[1] <= 305):
                return False
            found = read_verified_dialog(
                frame.snapshot,
                source_box=self._source.box,
                expected_title=warehouse_title(source.seed, self.exact_title),
                source_count=source.count,
                ocr_boxes=self.ocr_boxes,
                ocr_line=self.ocr_line,
                wide_panel=True,
                evidence=ControlEvidence(button_mode="readback"),
            )
            if not found or found[1][1] <= point[1] + 20:
                return False
            if exit_proof is not None:
                layout, panel = found
                anchors = (layout.min_point, layout.max_point, layout.quantity_point)
                if (
                    self._probe is not None
                    or self._adjusted
                    or (self._unresolved_card and not self._edge_gap)
                    or source != exit_proof.dialog.source
                    or layout.quantity != exit_proof.dialog.count
                    or frame.stamp <= exit_proof.source_frame_stamp
                    or not _same_panel(
                        exit_proof, _Proof(exit_proof.dialog, layout.store_point, panel, frame.stamp, anchors)
                    )
                ):
                    return False
                if self._occupied_dismiss_slot is not None and (
                    not self._popup_card(frame, source, panel)[0] or not self._fresh(frame.stamp)
                ):
                    return False
            elif not self._popup_card(frame, source, found[1])[0]:
                return False
            if previous and not (
                near_pixels(point, previous[0])
                and near_pixels(found[1], previous[1])
                and found[0].quantity == previous[2]
            ):
                return False
            previous = point, found[1], found[0].quantity
        return self._click_dismiss_header(session, point, found[1][1], frame.snapshot, found[0])

    @staticmethod
    def _patch_agreement(first, second):
        import numpy as np

        return np.all(np.abs(first.astype(np.int16) - second.astype(np.int16)) <= 8, axis=2).mean()

    def _observe_dismiss_regions(self, picture, layout):
        if self._dismiss_background is None:
            return ()
        points = layout.store_point, layout.quantity_point
        if any(point is None for point in points) or points[0][1] - points[1][1] < 28:
            return ()
        reports = []
        for x, y in points:
            if not (72 <= x < 1848 and 698 <= y < 878):
                return ()
            rectangular = (x - 34, y - 10, x + 34, y + 10)
            a, b, c, d = rectangular
            plain = self._dismiss_background[b - 675 : d - 675, a:c]
            if self._patch_agreement(picture[b:d, a:c], plain) > 0.60:
                # This patch did not visibly change when the popup appeared.
                return ()
            reports.append((rectangular, plain))
        return tuple(reports)

    def dismissal_restored(self, picture):
        """Cancel-only: two real controls must have returned to the plain warehouse art."""
        if len(self._dismiss_regions) != 2:
            return False
        for (a, b, c, d), plain in self._dismiss_regions:
            if self._patch_agreement(picture[b:d, a:c], plain) < 0.90:
                return False
        # Reusing the measured button, not an inferred source-centered crop.
        # OCR absence alone never constitutes a closure witness.
        (a, b, c, d), _ = self._dismiss_regions[0]
        return not any("存入" in label for _, (label, _) in self.ocr_boxes(picture[b - 10 : d + 10, a - 28 : c + 28]))

    def _click_dismiss_header(self, session, point, popup_top, picture, layout):
        import win32gui

        viewport = session.viewport
        x, y = viewport.point(*point)
        left_px, t = viewport.point(890, 273)
        r, b = viewport.point(1036, 308)
        hwnd = self.binding[0]
        screen = win32gui.ClientToScreen(hwnd, (x, y))
        method = session.task.executor.device_manager.capture_method
        if (
            not left_px < x < r
            or not t < y < b
            or y >= viewport.point(960, popup_top)[1]
            or win32gui.WindowFromPoint(screen) != hwnd
            or method.get_abs_cords(x, y) != screen
            or session.committed
            or not self.ready()
            or not self.open_attempted
            or not session.fresh()
        ):
            return False
        self._dismiss_regions = self._observe_dismiss_regions(picture, layout)
        if self._occupied_dismiss_slot is not None and len(self._dismiss_regions) != 2:
            return False
        self.dismiss_attempted = True
        self.open_attempted = False
        return self.click(*point, name="seed_dismiss_unsubmitted", interval=0, after_sleep=0.30) is True

    def _press_measured_max(self, proof, layout, requested, *, use_max=False):
        # One measured MAX press and two equal reads, never a second input.
        if (
            not self._fresh(proof.source_frame_stamp)
            or self.press_button is None
            or self.press_button(layout.max_point) is not True
        ):
            self.last_check = "整叠 MAX 操作未确认"
            return None
        # The first animation frame can hide the MAX label.
        self.wait(0.26)
        changed = (
            self._read_change(proof, None, maximum=requested) if use_max else self._read_change(proof, requested)
        )
        if changed is None:
            self.last_check = ("MAX 后：" if use_max else "整叠 MAX 后：") + (self.last_check or "两帧数量或控件不一致")
            return None
        from ok import Logger

        if use_max:
            Logger.get_logger(__name__).info(
                f"warehouse_max_quantity_verified source_count={requested} selected={changed[1].dialog.count}"
            )
        else:
            Logger.get_logger(__name__).info(f"warehouse_exact_stack_max_verified requested={requested}")
        self._probe = changed[1]
        return self._probe.dialog

    def choose_amount(self, previous, requested, *, use_max=False):
        if (
            self._probe is None
            or self._probe.dialog != previous
            or (requested is not None and (type(requested) is not int or not 1 <= requested <= previous.source.count))
            or (use_max and (type(requested) is not int or requested != previous.source.count))
        ):
            return None
        result = self._peek(previous.source, previous.target_slot, after=previous.frame_number, expect=previous.count)
        if result is None:
            return None
        first = self._probe
        proof, layout = result
        if not self.dynamic_witness and not _same_steps(first, proof):
            return None
        if requested == layout.quantity:
            if use_max and requested != 1:
                self.last_check = "MAX 前数量已等于库存上限，无法确认此次增量"
                return None
            self._adjusted = True
            self._probe = proof
            return proof.dialog

        delta = requested - previous.count if requested is not None else None
        direction = -1 if delta is not None and delta < 0 else 1
        if use_max:
            # MAX has its own two measured anchors. Plus recognition is not
            # needed for an explicit MAX, and numeric fallback is not allowed.
            if (
                direction != 1
                or not (first.buttons[1] and proof.buttons[1])
                or not near_pixels(first.anchors[1], layout.max_point)
            ):
                self.last_check = "未能确认 MAX 按钮"
                return None
            return self._press_measured_max(proof, layout, requested, use_max=True)
        button = _confirmed_step(first, proof, direction)
        if (
            button
            and (requested != 1 or not self.dynamic_witness or (first.buttons[0] and proof.buttons[0]))
            and delta is not None
            and requested not in (None, previous.source.count)
            and (requested == 1 or abs(delta) <= MAX_STEPS)
        ):
            # Each action needs a new pair of independent source/role/slot
            # observations. A disabled or displaced symbol stops the sequence.
            for _ in range(1 if requested == 1 else abs(delta)):
                point = layout.min_point if requested == 1 else button
                expected = 1 if requested == 1 else proof.dialog.count + direction
                if (
                    not button
                    or not self._fresh(proof.source_frame_stamp)
                    or self.press_button is None
                    or self.press_button(point) is not True
                ):
                    return None
                changed = self._read_change(proof, expected)
                if changed is None:
                    return None
                first, proof, layout = changed
                button = _confirmed_step(first, proof, direction)
            self._probe = proof
            return proof.dialog

        type_full = (
            self.verified_full_stack
            and self.verified_type is not None
            and previous.count == 1
            and requested == previous.source.count
        )
        max_seen = not self.dynamic_witness or (first.buttons[1] and proof.buttons[1])
        if type_full and button is not None and direction == 1 and max_seen:
            return self._press_measured_max(proof, layout, requested)
        if requested is not None and (requested != previous.source.count or type_full):
            if (
                not self._fresh(proof.source_frame_stamp)
                or layout.quantity_box is None
                or self.click(
                    *layout.quantity_point, name="seed_quantity", interval=0, down_time=0.055, after_sleep=0.15
                )
                is not True
            ):
                self.last_check = "quantity_field_unavailable"
                return None
            if self.verified_type is not None and previous.count == 1:
                if not self._focused_one(proof, layout):
                    return None
                if self.verified_type(layout, requested) is not True:
                    self.last_check = "verified_quantity_input_not_sent"
                    return None
                changed = self._read_change(proof, requested)
                if changed is None:
                    return None
                self._probe = changed[1]
                return self._probe.dialog
            focused = self._peek(
                previous.source, previous.target_slot, after=proof.dialog.frame_number, expect=previous.count
            )
            if focused is None or not _same_panel(proof, focused[0]):
                return None
            first = proof
            proof, layout = focused
        if not self._fresh(proof.source_frame_stamp):
            return None
        if (requested is None or requested == previous.source.count) and not max_seen:
            return None
        selected = self.select_exact(layout, requested)
        if selected is NO_CARET:
            # No text was sent. Only a single measured MAX can bridge a large
            # increase. Its result must equal the exact quota, never clamp it.
            self.no_caret_limit = True
            if (
                not max_seen
                or delta is None
                or delta <= MAX_STEPS
                or not _confirmed_step(first, proof, 1)
                or not self._fresh(proof.source_frame_stamp)
                or self.press_button is None
                or self.press_button(layout.max_point) is not True
            ):
                return None
        elif selected is not True:
            return None
        changed = self._read_change(proof, requested)
        if changed is None:
            return None
        self._probe = changed[1]
        return self._probe.dialog

    def observe_precommit(self, selected):
        if self._probe is None or self._probe.dialog != selected:
            self._note("store_precommit", "selected_proof_changed")
            return None
        result = self._peek(selected.source, selected.target_slot, after=selected.frame_number, expect=selected.count)
        if result is None:
            return None
        self._precommit, _ = result
        # Report the actual observed vacancy, never fabricate a fresh read of
        # the original proposed slot when a different witness was used.
        return VisibleStorePrecommit(self._precommit.dialog, selected.source, ((self._precommit.witness, None),))

    def store_once(self, selected):
        proof, self._precommit = self._precommit, None
        if proof is None or proof.dialog != selected:
            self._note("store_precommit", "commit_proof_changed")
            return None
        current = self._peek(selected.source, selected.target_slot, after=selected.frame_number, expect=selected.count)
        if current is None:
            return None
        last, _ = current
        if self.dynamic_witness and proof.witness != last.witness:
            # A late switch still needs two consecutive positive reads of
            # that same vacancy before the only Store click.
            if not _same_panel(proof, last) or last.witness not in self._vacancies:
                return None
            proof = last
            current = self._peek(
                selected.source, selected.target_slot, after=last.dialog.frame_number, expect=selected.count
            )
            if current is None or current[0].witness != proof.witness:
                self.last_check = self.last_check or "提交前可见空格再次变化"
                return None
            last, _ = current
        if not _same_panel(proof, last):
            self._note("store_precommit", "panel_moved", tolerance_px=STORE_PIXEL_TOLERANCE)
            return None
        if not self._fresh(last.source_frame_stamp):
            self._fresh_note("store_precommit")
            return None
        self._note("store_click", "dispatch_not_confirmed")
        self.store_attempted = True
        if self.click(*last.point, name="seed_store", interval=0, after_sleep=0.5) is not True:
            return None
        self.store_click_ack = True
        self._probe = self._source = None
        self._note("store_receipt", "readback_unconfirmed")
        return self.readback(last.dialog.frame_number)


def _same_steps(a, b):
    return all(near_pixels(p, q) for p, q in zip(a.steps, b.steps, strict=True))


def _same_amount_layout(a, b):
    return (
        a.title == b.title
        and a.quantity == b.quantity
        and all(
            near_pixels(getattr(a, k), getattr(b, k))
            for k in ("min_point", "max_point", "quantity_point", "quantity_box")
        )
    )


def _same_panel(a, b):
    return len(a.anchors) == len(b.anchors) and all(
        near_pixels(p, q) for p, q in zip((a.point, a.panel, *a.anchors), (b.point, b.panel, *b.anchors), strict=True)
    )
