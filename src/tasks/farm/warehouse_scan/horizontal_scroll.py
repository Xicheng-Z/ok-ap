"""Use the established ok-ap viewport motion proof; no navigation or inventory actions."""

import itertools
import logging
from time import perf_counter, sleep

import cv2
import numpy as np

from ..seed_coverage import IncompleteBackpack
from ..seed_swipe_card_geometry import has_placeholder_gutter, has_trailing_gutter, verified_slot_pairs
from .reader_bridge import PageRead
from .seed_swipe_adapter import Strip, drag_seed_strip, overlap_drag_points, side_drag_points
from .seed_swipe_bounds import (
    gutter_edge_candidate,
    held_rebound_proof,
    right_edge_candidate,
    right_edge_exposure_shift,
    sparse_edge_rebound,
)
from .seed_swipe_motion import (
    SwipeFrame,
    chain_offsets,
    disambiguate_short_chain,
    gradient_card_shift,
    horizontal_offset,
    match_card_art,
    settle_from_sparse_reads,
    short_link,
    unanchored_home_motion,
    verify_late_anchor,
)
from .seed_swipe_scan import Observation, rounded_rest
from .seed_swipe_sequence import Step, evaluate_step
from .seed_swipe_slots import Card, shared_card_shift
from .seed_swipe_strategy import (
    FastHome,
    OverlapController,
    bounded_settle,
    can_finish_forward_sampling,
    wide_home_has_progress,
)

STRIP = Strip(304, 930, 1582, 1016)
DRAG_Y = 960
LEFT_REST = 356
RIGHT_REST = 1549
logger = logging.getLogger(__name__)


def wide_interior_shift(direction, before, after, a, b, frames, trace):
    """End a long drag's settling wait only on a proven, moved interior page.

    a and b include both margins. Reverse searches swap the images so the
    existing leftward slot-pair proof also checks the backward journey.
    The return value is in interpret_motion's oriented coordinates.
    """
    if (
        len(before) < 4
        or len(after) < 4
        or len(trace) < 4
        or len(frames) < 4
        or direction not in ("left", "right")
        or frames[-1].elapsed_ms < 1550
        or after[-1].center_x >= RIGHT_REST - 5
        or abs(after[0].center_x - LEFT_REST) <= 5
        or has_placeholder_gutter(b, after[-1].center_x - 259)
    ):
        return None
    dx = shared_card_shift(before, after, direction)
    if dx is None or not 100 <= abs(dx) <= 620:
        return None
    if any(d is not None and abs(d - dx) > 5 for _, _, d in trace[-4:]):
        return None
    distance = abs(dx)
    start, finish = (a, b) if dx < 0 else (b, a)
    pairs = verified_slot_pairs(start, finish, -distance, max_shift=620)
    if len(pairs) < 4:
        return None
    # Match the actual overlap, not just periodic card edges. The original
    # whole-row offset can be absent on long moves with narrow shared areas.
    drift = horizontal_offset(start[:, distance:], finish[:, :-distance])
    if drift is None or abs(drift) > 5:
        return None
    last = trace[-1][1]
    links = [(short_link(f, last, limit=8), short_link(last, f, limit=8)) for _, f, _ in trace[-4:-1]]
    stamps = [stamp for stamp, _, _ in trace[-4:]]
    if (
        all(s is not None for s in stamps)
        and stamps[-1] - stamps[0] >= 0.45
        and can_finish_forward_sampling(
            [f.elapsed_ms for f in frames[-4:]], stamps, -distance, links, len(pairs), max_shift=620
        )
    ):
        return -distance
    return None


def same_visible_cards(before, after):
    return (
        len(before) >= 2
        and len(before) == len(after)
        and all(
            a.key and a.key != "?" and a.key == b.key and abs(a.center_x - b.center_x) <= 2
            for a, b in zip(before, after, strict=False)
        )
    )


def stationary_edge_retry(before, after, trace, original):
    """A second swipe can seek proof; unchanged frames never are proof."""
    if len(trace) < 3 or not same_visible_cards(before, after):
        return False
    tail = trace[-3:]
    stamps = tuple(stamp for stamp, _, _ in tail)
    if any(stamp is None for stamp in stamps) or not stamps[0] < stamps[1] < stamps[2]:
        return False
    return all(
        short_link(original, frame, limit=8) == 0 and short_link(frame, original, limit=8) == 0 for _, frame, _ in tail
    )


def _same_probe_row(before, after, *, tolerance=4, minimum=2):
    # Only permits seeking a fresh edge measurement. A missing label is
    # never counted or copied; known conflicts and different rows still stop.
    if len(before) < 4 or len(before) != len(after):
        return False
    if any(abs(a.center_x - b.center_x) > tolerance for a, b in zip(before, after, strict=False)):
        return False
    known = [
        (a.key, b.key)
        for a, b in zip(before, after, strict=False)
        if a.key not in (None, "", "?") and b.key not in (None, "", "?")
    ]
    return len(known) >= minimum and all(a == b for a, b in known)


def settled_forward_probe(before, after, trace, *, tolerance=4, minimum=2):
    """Allow one read-only outward probe after a small, settled return."""
    if len(trace) < 3 or not _same_probe_row(before, after, tolerance=tolerance, minimum=minimum):
        return False
    tail = trace[-3:]
    stamps = [stamp for stamp, _, _ in tail]
    if any(stamp is None for stamp in stamps) or not stamps[0] < stamps[1] < stamps[2]:
        return False
    if stamps[-1] - stamps[0] < 0.25:
        return False
    rest = tail[-1][1]
    links = [(short_link(frame, rest, limit=8), short_link(rest, frame, limit=8)) for _, frame, _ in tail[:-1]]
    return all(f is not None and r is not None and max(abs(f), abs(r)) <= 2 and abs(f + r) <= 1 for f, r in links)


def _right_probe_matches(a, b):
    return _same_probe_row(a, b, tolerance=5, minimum=4)


def _right_rest_shift(before, after, origin, current):
    if _right_probe_matches(before, after):
        return 0  # ordinary per-card tolerance; no rounding exception needed
    if not _same_probe_row(before, after, tolerance=6, minimum=4):
        return None
    dx = short_link(origin, current, limit=8)
    if (
        rounded_rest(tuple(c.center_x for c in before), tuple(c.center_x for c in after), dx)
        and short_link(current, origin, limit=8) == -dx
    ):
        return dx
    return None


def _probe_advance(anchor, interim, start, end, local_dx):
    """A moving short probe must stitch back to the original page, not to
    its slightly displaced resting frame. Keep all known labels in scope."""
    offsets = [shared_card_shift(cards, end, "left") for cards in (anchor, interim, start)]
    if local_dx is None or any(dx is None for dx in offsets):
        return None
    if max(offsets) - min(offsets) > 5 or abs(offsets[-1] - local_dx) > 5:
        return None
    return offsets[0]


def _full_cards(rows):
    return tuple(Card(r.x, PageRead.key(r)) for r in rows)


def _same_full_row(old, fresh):
    return len(old) == len(fresh) and all(
        abs(a.x - b.x) <= 5 and (a.icon, a.tier, a.quantity) == (b.icon, b.tier, b.quantity)
        for a, b in zip(old, fresh, strict=False)
    )


def _forward_join(before, after, start, finish, travel):
    """Require a unique same-direction suffix/prefix, not the command or outer x's.

    Returns (dx, overlap, proof). Only 'verified' can enter run_scan. A
    bounded probe may resolve weak art; never probe against a conflict.
    """
    old, new = _full_cards(before), _full_cards(after)
    dx = shared_card_shift(old, new, "left")
    bound = min(650, travel + 125)
    if dx is None or not -bound <= dx <= -8:
        return None, 0, "identity"
    pairs = [(a, b) for a in before for b in after if abs(a.x + dx - b.x) <= 5]
    n = len(pairs)
    if (
        n < 4
        or pairs != list(zip(before[-n:], after[:n], strict=False))
        or any((a.icon, a.tier, a.quantity) != (b.icon, b.tier, b.quantity) for a, b in pairs)
    ):
        return None, n, "overlap"
    a, b = (cv2.cvtColor(img[930:1016, 259:1612], cv2.COLOR_BGR2GRAY) for img in (start, finish))
    geometry = verified_slot_pairs(a, b, dx, max_shift=bound)
    if sum(any(abs(a0.x - 259 - x) <= 5 and abs(b0.x - 259 - y) <= 5 for x, y in geometry) for a0, b0 in pairs) < 4:
        return None, n, "geometry"
    # Preserve independent art proof. A known different matching direction
    # is a conflict, not permission to select a more convenient estimate.
    xs, ys = (tuple(r.x - 259 for r in row) for row in (before, after))
    art = gradient_card_shift(a, b, xs, ys, max_shift=bound)
    if art is None:
        art = match_card_art(a, b, xs, ys, "left", max_shift=bound)
    if art is not None:
        return (dx, n, "verified") if abs(art - dx) <= 2 else (None, n, "art_conflict")
    # Reuse wide_interior_shift's overlap-only image check when two
    # similar icons make an all-pairs art vote inconclusive.
    residual = horizontal_offset(a[:, -dx:], b[:, :dx])
    if residual is None:
        return dx, n, "weak_art"
    return (dx, n, "verified") if abs(residual) <= 5 else (None, n, "art_conflict")


class HorizontalScroll:
    """One scan; it never runs without an independently checked foreground binding."""

    def __init__(
        self,
        *,
        hwnd,
        focused,
        reader,
        move,
        mouse,
        clock=perf_counter,
        wait=sleep,
        report_motion=None,
        timeout_seconds=85,
        wider_forward=False,
    ):
        self.hwnd, self.focused, self.reader, self.move, self.mouse = hwnd, focused, reader, move, mouse
        self.clock, self.wait = clock, wait
        self.deadline = None
        self.previous = None
        self.stride = {direction: OverlapController(STRIP.right - STRIP.left) for direction in ("left", "right")}
        self.homing = FastHome()
        self.wide = True
        self.edge_reprobed = set()
        self.report_motion = report_motion
        self.timeout_seconds = timeout_seconds
        self.wider_forward = wider_forward
        self.guided = False
        self.claim_forward_probe = None

    def retry_short(self):
        self.wide = False
        self.homing.fallback()

    def on_retry(self, reason):
        # Keep short home gestures after a false edge stop, but restore larger
        # forward strokes only if not a forward overlap/readability failure.
        if self.wider_forward and reason == "start_unconfirmed":
            self.wide = True

    def _active(self):
        return self.deadline is not None and self.clock() < self.deadline and self.focused() is True

    @staticmethod
    def _crop(frame):
        return cv2.cvtColor(frame[STRIP.top : STRIP.bottom, STRIP.left : STRIP.right], cv2.COLOR_BGR2GRAY)

    def _cards(self, frame):
        return tuple(Card(row.x, PageRead.key(row)) for row in self.reader.decode_confirmed(frame, with_quantity=False))

    def _capture(self, take):
        def check():
            if self.focused() is not True:
                raise IncompleteBackpack("\u626b\u63cf\u65f6\u79cd\u5b50\u4ed3\u5e93\u4e0d\u5728\u524d\u53f0")
            if self.deadline is None or self.clock() >= self.deadline:
                raise IncompleteBackpack(f"\u626b\u4ed3\u8d85\u65f6\uff08{self.timeout_seconds} \u79d2\uff09")

        check()
        item = take()
        check()
        return item

    def __call__(self, index, direction, take):
        self._right_retry = None
        self._gap_origin = None
        observation, frame, retry = self._swipe(index, direction, take)
        if not retry and self._gap_origin is not None:
            return self._recover_gap(index, take, observation, frame, self._gap_origin)
        if retry and direction not in self.edge_reprobed and self._active():
            self.edge_reprobed.add(direction)
            context = {"probe_from": observation.after}
            if self._right_retry is not None:
                context["probe_anchor"], context["probe_image"] = self._right_retry
                self._right_retry = None
            observation, frame, _ = self._swipe(index, direction, take, **context)
        return observation, frame

    def recenter(self, index, direction, take, row):
        """One local, pre-popup overlap stroke, no endpoint probe or retry."""
        observation, frame, _ = self._swipe(index, direction, take, bridge_row=row, center_source=True)
        return observation, frame

    def _gap_rows(self, frame, quick):
        if not self.reader.is_warehouse(frame.snapshot):
            raise IncompleteBackpack("正向补读时仓库或角色发生变化")
        rows = tuple(self.reader.decode_confirmed(frame.snapshot))
        if (
            len(rows) != len(quick)
            or len(rows) < 4
            or any(
                abs(r.x - c.center_x) > 5
                or PageRead.key(r) == "?"
                or c.key not in ("?", PageRead.key(r))
                or type(r.quantity) is not int
                or not 1 <= r.quantity <= 999999
                for r, c in zip(rows, quick, strict=False)
            )
        ):
            return ()
        return rows

    def _recover_gap(self, index, take, observation, last, origin):
        """Only a failed wide outbound scan. Never infer an edge or publish the interim page."""
        before, travel = origin
        probed = False

        def finish(reason, dx=None):
            message = f"warehouse_forward_recheck step={index} reason={reason} short={probed} shift={dx} edge=None"
            logger.info("%s", message)
            if self.report_motion is not None:
                try:
                    self.report_motion(message)
                except Exception:
                    logger.debug("Motion reporting failed", exc_info=True)
            self.previous = self._crop(last.snapshot)
            return Observation(
                "verified" if dx is not None else "returned", dx, observation.before, self._cards(last.snapshot), None
            ), last

        def settled(trace):
            if len(trace) != 4 or any(t is None for t, _, _ in trace):
                return False
            if trace[-1][0] - trace[0][0] < 0.45 or any(a[0] >= b[0] for a, b in itertools.pairwise(trace)):
                return False
            dest = trace[-1][1]
            for _, frame, _ in trace[:-1]:
                f, r = short_link(frame, dest, limit=8), short_link(dest, frame, limit=8)
                if f is None or r is None or max(abs(f), abs(r)) > 2 or abs(f + r) > 1:
                    return False
            return True

        old = self._gap_rows(before, observation.before)
        interim = self._gap_rows(last, observation.after)
        if not old or not interim:
            return finish("missing_cards")
        trace = self._gap_trace
        if (
            len(trace) != 4
            or any(t is None for t, _, _ in trace)
            or any(a[0] >= b[0] for a, b in itertools.pairwise(trace))
        ):
            return finish("stale_frames")
        # If the original tail was still settling, permit one new passive
        # measurement over >=450 ms. Never retry a changed row or a stale frame.
        waits = (0.08,) if settled(trace) else (0.16, 0.16, 0.16)
        for delay in waits:
            self.wait(delay)
            last = self._capture(take)
            if last.stamp <= trace[-1][0] or not self.reader.is_warehouse(last.snapshot):
                return finish("stale_frames")
            trace = [*trace[-3:], (last.stamp, self._crop(last.snapshot), None)]
        fresh = self._gap_rows(last, observation.after)
        if not _same_full_row(interim, fresh) or not settled(trace):
            return finish("row_changed")
        dx, n, reason = _forward_join(old, fresh, before.snapshot, last.snapshot, travel)
        if reason == "verified":
            return finish("reread", dx)
        # Do not lose the old anchor by probing from an unjoined page. Keep
        # four witnesses and headroom under the original 650px motion cap.
        if (
            reason != "weak_art"
            or n < 5
            or -dx + 96 + 125 > 650
            or not same_visible_cards(observation.after, _full_cards(fresh))
            or not self._active()
            or self.claim_forward_probe is None
            or self.claim_forward_probe() is not True
        ):
            return finish(reason)
        self.previous = self._crop(last.snapshot)
        probed = True
        short, last, _ = self._swipe(index, "left", take, probe_from=observation.after, bridge_row=fresh)
        # The local step alone never counts. The original A must directly
        # stitch through to final C; B neither contributes cards nor an edge.
        if (
            short.status != "verified"
            or short.dx is None
            or not -221 <= short.dx <= -8
            or short.edge is not None
            or not settled(self._gap_trace)
        ):
            return finish("short_unproven")
        final = self._gap_rows(last, short.after)
        if not final:
            return finish("short_missing")
        net, _, reason = _forward_join(old, final, before.snapshot, last.snapshot, travel + 96)
        local = shared_card_shift(_full_cards(fresh), _full_cards(final), "left")
        if (
            reason != "verified"
            or abs(net - dx - short.dx) > 5
            or local is None
            or abs(local - short.dx) > 5
            or any(a.quantity != b.quantity for a in fresh for b in final if abs(a.x + local - b.x) <= 5)
        ):
            return finish("anchor_unverified")
        return finish("short_join", net)

    def _swipe(
        self,
        index,
        direction,
        take,
        *,
        probe_from=None,
        probe_anchor=None,
        probe_image=None,
        bridge_row=None,
        center_source=False,
    ):
        short_probe = probe_from is not None
        if direction not in ("left", "right"):
            raise IncompleteBackpack("无效的横向扫描方向")
        if self.deadline is None:
            self.deadline = self.clock() + self.timeout_seconds
        before = self._capture(take)
        if not self.reader.is_warehouse(before.snapshot):
            raise IncompleteBackpack("未确认种子仓库，未执行拖动")
        raw_cards = self._cards(before.snapshot)
        before_cards = tuple(c for c in raw_cards if STRIP.left + 53 < c.center_x < STRIP.right - 53)
        if len(before_cards) < 2:
            raise IncompleteBackpack("背包拖动区域卡位未确认")
        a = self._crop(before.snapshot)
        if self.previous is not None:
            drift = horizontal_offset(self.previous, a)
            if drift is None or abs(drift) > (5 if self.wider_forward else 3):
                raise IncompleteBackpack("背包位置已变化，停止扫描")

        local_card = None

        def ready():
            check = self._capture(take)
            drift = horizontal_offset(a, self._crop(check.snapshot))
            if local_card is not None:
                # A fallback grip is a full identified card on two different
                # frames, never a guessed x position in the empty gutter.
                hits = [
                    c
                    for c in self._cards(check.snapshot)
                    if abs(c.center_x - local_card.center_x) <= 5 and c.key == local_card.key
                ]
                if check.stamp <= before.stamp or len(hits) != 1:
                    return False
            return (
                drift is not None
                and abs(drift) <= (5 if self.wider_forward else 3)
                and self.reader.is_warehouse(check.snapshot)
                and self._active()
            )

        # Direction means mouse travel: right is homing to the left edge.
        home = self.wider_forward and not self.guided and direction == "right"
        edge_near = (
            abs(raw_cards[0].center_x - LEFT_REST) <= (5 if home else 4)
            if direction == "right"
            else (abs(raw_cards[-1].center_x - RIGHT_REST) <= 4)
        )
        local_right_probe = self.wider_forward and direction == "left" and short_probe
        if probe_anchor is not None and not (
            local_right_probe
            and not self.guided
            and _right_rest_shift(probe_anchor, raw_cards, probe_image, a) is not None
            and _right_probe_matches(probe_from, raw_cards)
        ):
            raise IncompleteBackpack("右端复核前卡位发生变化，已停止")
        # A return that settled a few pixels away may justify one fresh
        # measurement, never a wider jump or an edge claim from stillness.
        if short_probe and (
            not (edge_near or local_right_probe or home)
            or not (
                probe_anchor is not None
                or same_visible_cards(probe_from, raw_cards)
                or (home and _same_probe_row(probe_from, raw_cards, tolerance=5, minimum=4))
            )
        ):
            raise IncompleteBackpack(
                "\u7aef\u70b9\u590d\u6838\u524d\u4ed3\u5e93\u5361\u4f4d\u5df2\u53d8\u5316\uff0c\u5df2\u505c\u6b62"
            )
        if bridge_row is not None and not _same_full_row(bridge_row, self._gap_rows(before, raw_cards)):
            raise IncompleteBackpack("短拖前正向卡位已变化，未执行补探")
        centers = tuple(c.center_x for c in before_cards)
        wide_home = not short_probe and not self.guided and self.homing.take_wide(direction, edge_near)
        grip = side_drag_points(STRIP, centers, DRAG_Y, direction) if wide_home else None
        if wide_home and grip is None:
            self.homing.fallback()
            wide_home = False
        long_stride = not center_source and (
            wide_home or (self.wide and (direction == "left" or self.guided) and not edge_near and not short_probe)
        )
        controller = self.stride[direction]
        travel = (
            abs(grip[1][0] - grip[0][0])
            if grip is not None
            else 96
            if short_probe
            else 190
            if center_source
            else 129
            if edge_near
            else controller.scanning_command(wider=self.wider_forward)
            if long_stride
            else controller.baseline
        )
        # Default scans grip on the opposite side of travel, including the
        # short-stride fallback. Keep endpoint probes unchanged.
        right_origin = self.wider_forward and direction == "left" and not edge_near
        left_origin = self.wider_forward and direction == "right" and not edge_near
        if not wide_home:
            grip = overlap_drag_points(
                STRIP,
                centers,
                DRAG_Y,
                direction,
                travel,
                opposite_side=long_stride,
                right_origin=right_origin,
                left_origin=left_origin,
            )
            if grip is None and long_stride:
                long_stride = False
                travel = controller.baseline
                grip = overlap_drag_points(
                    STRIP, centers, DRAG_Y, direction, travel, right_origin=right_origin, left_origin=left_origin
                )
        if grip is None and right_origin:
            # Prefer the far right as usual, but short final rows may end at
            # e.g. x=1079, well before the old x>=1262.5 starting window.
            # A blank margin is neither required to drag nor proof of an end.
            travel, long_stride = (96 if short_probe else 129), False
            known = tuple(c.center_x for c in before_cards if c.key not in (None, "", "?"))
            grip = overlap_drag_points(STRIP, known, DRAG_Y, direction, travel, opposite_side=True)
            if grip is not None:
                local_card = next(c for c in before_cards if c.center_x == grip[0][0])
        if grip is None:
            raise IncompleteBackpack("未找到安全的背包横向起点")

        held = []

        def confirm_landing(until):
            def sample():
                item = self._capture(take)
                crop = self._crop(item.snapshot)
                held.append((item.stamp, crop))
                return item.stamp, crop

            if self.deadline is None:
                return False
            return bounded_settle(
                sample,
                until=min(until, self.deadline),
                ready=self._active,
                close=lambda a, b: short_link(a, b, limit=8) == 0,
                wait=self.wait,
                clock=self.clock,
            )

        def move_to_start(x, y):
            try:
                return self.move(x, y)
            except Exception as exc:
                # This happens before drag_seed_strip can press the mouse button.
                if isinstance(exc, PermissionError) or getattr(exc, "funcname", None) == "SetCursorPos":
                    raise IncompleteBackpack("Windows 未允许此进程移动鼠标。本次未按下，请改选手动翻仓。") from exc
                raise

        if not drag_seed_strip(
            self.hwnd,
            STRIP,
            *grip,
            ready=ready,
            move=move_to_start,
            mouse=self.mouse,
            clock=self.clock,
            wait=self.wait,
            duration=0.42 if long_stride else 0.48,
            can_hold=self._active,
            direction=direction,
            brake=long_stride,
            side_to_side=wide_home,
            settle_before_release=confirm_landing,
        ):
            raise IncompleteBackpack("拖动未通过原生窗口或落点检查")
        released = self.clock()
        frames, replay, native_trace = [], [a], []
        early_shift = None
        samples = (0, 100, 220, 380, 580, 800, 1040, 1300, 1550, 1800, 2060, 2320, 2580)
        for ms in samples + ((2870, 3180, 3490) if long_stride else ()):
            delay = released + ms / 1000 - self.clock()
            if delay > 0:
                self.wait(delay)
            last = self._capture(take)
            current = self._crop(last.snapshot)
            replay.append(current)
            delta = horizontal_offset(a, current)
            frames.append(SwipeFrame(round((self.clock() - released) * 1000), delta))
            native_trace.append((last.stamp, current, delta))
            if (
                self.wider_forward
                and long_stride
                and not wide_home
                and not short_probe
                and not edge_near
                and ms == 1550
                and (direction == "left" or self.guided)
            ):
                early_shift = wide_interior_shift(
                    direction,
                    raw_cards,
                    self._cards(last.snapshot),
                    cv2.cvtColor(before.snapshot[930:1016, 259:1612], cv2.COLOR_BGR2GRAY),
                    cv2.cvtColor(last.snapshot[930:1016, 259:1612], cv2.COLOR_BGR2GRAY),
                    frames,
                    native_trace,
                )
                if early_shift is not None:
                    break
            if direction == "left" and not short_probe and not edge_near and not long_stride and ms >= 1300:
                candidate_cards = self._cards(last.snapshot)
                # Keep full sampling if a cardinal edge, unknown movement,
                # or any stale/repeated capture makes this branch uncertain.
                if not candidate_cards or candidate_cards[-1].center_x >= 1545:
                    continue
                shift = shared_card_shift(raw_cards, candidate_cards, direction)
                if shift is None or not -400 <= shift <= -100:
                    continue
                pairs = verified_slot_pairs(a, current, shift)
                links = [(short_link(f, current, limit=8), short_link(current, f, limit=8)) for f in replay[-4:-1]]
                if can_finish_forward_sampling(
                    [f.elapsed_ms for f in frames[-4:]],
                    [stamp for stamp, _, _ in native_trace[-4:]],
                    shift,
                    links,
                    len(pairs),
                ):
                    early_shift = shift
                    break
        if not self.reader.is_warehouse(last.snapshot):
            raise IncompleteBackpack("滚动后未确认种子仓库")
        after_cards = self._cards(last.snapshot)
        if not after_cards:
            raise IncompleteBackpack("滚动后卡位未确认")
        stamps = [s for s, _, _ in native_trace[-4:]]
        fresh_home = (
            home
            and not long_stride
            and len(stamps) == 4
            and all(s is not None for s in stamps)
            and before.stamp < stamps[0]
            and all(x < y for x, y in itertools.pairwise(stamps))
        )
        step, edge = interpret_motion(
            direction,
            replay,
            frames,
            raw_cards,
            after_cards,
            travel,
            wide_home,
            long_stride,
            edge_near,
            early_shift=early_shift,
            gutters=(before.snapshot, last.snapshot),
            recover_forward_rebound=self.wider_forward and long_stride and not self.guided,
            guided_rebound=self.wider_forward and self.guided and not short_probe,
            home_rebound=fresh_home,
        )
        if edge is None and edge_near and not wide_home and step.status in ("returned", "no_motion"):
            held_pair, release_trace = _rebound_trace(direction, a, held, native_trace)
            if held_rebound_proof(
                _oriented_centers(raw_cards, direction),
                _oriented_centers(after_cards, direction),
                held_pair,
                release_trace,
                edge_center=RIGHT_REST if direction == "left" else -LEFT_REST,
                position_tolerance=5 if home and same_visible_cards(raw_cards, after_cards) else 3,
            ):
                step = Step("returned")
                edge = "end" if direction == "left" else "start"

        def blank_margin(snap, cards):
            strip = cv2.cvtColor(snap[930:1016, 259:1612], cv2.COLOR_BGR2GRAY)
            return has_placeholder_gutter(strip, cards[-1].center_x - 259) or has_trailing_gutter(strip)

        local_end = (
            local_card is not None
            and not self.guided
            and len(raw_cards) >= 4
            and step.status in ("returned", "no_motion")
            and blank_margin(before.snapshot, raw_cards)
            and blank_margin(last.snapshot, after_cards)
        )
        if (
            edge is None
            and (local_right_probe or local_end)
            and step.status in ("returned", "no_motion")
            and same_visible_cards(raw_cards, after_cards)
            and (local_end or (blank_margin(before.snapshot, raw_cards) and blank_margin(last.snapshot, after_cards)))
        ):
            held_pair, trace = _rebound_trace(direction, a, held, native_trace)
            old, new = _oriented_centers(raw_cards, direction), _oriented_centers(after_cards, direction)
            if held_rebound_proof(old, new, held_pair, trace, edge_center=old[-1]) or (
                local_end and right_edge_candidate(old, new, trace, edge_center=old[-1])
            ):
                step, edge = Step("returned"), "end"
        # The first right-edge attempt may settle 5px off its measured
        # anchor (e.g. 1548 -> 1543). This does NOT prove the end. Only the
        # fresh short probe can confirm a rebound at that local rest point.
        registration = None
        if probe_anchor is not None:
            if step.status == "verified":
                total = _probe_advance(probe_anchor, probe_from, raw_cards, after_cards, step.dx)
                step = Step("verified", total) if total is not None else Step("unreadable")
                edge = None
            elif step.status in ("returned", "no_motion"):
                registration = _right_rest_shift(probe_anchor, after_cards, probe_image, current)
                if registration is None or not all(
                    _right_probe_matches(row, after_cards) for row in (probe_from, raw_cards)
                ):
                    edge = None
                elif edge is None and (abs(probe_anchor[-1].center_x - RIGHT_REST) <= 4 or local_end):
                    held_pair, released_trace = _rebound_trace(direction, a, held, native_trace)
                    old = _oriented_centers(raw_cards, direction)
                    new = _oriented_centers(after_cards, direction)
                    center = probe_anchor[-1].center_x
                    if held_rebound_proof(
                        old, new, held_pair, released_trace, edge_center=center, position_tolerance=5
                    ) or right_edge_candidate(
                        old, new, [(f.elapsed_ms, f.dx) for f in frames], edge_center=center, position_tolerance=5
                    ):
                        step, edge = Step("returned"), "end"
        locally_recheck = self.wider_forward and direction == "left"
        right_rest = None
        if (
            locally_recheck
            and not short_probe
            and not self.guided
            and (edge_near or local_end)
            and edge is None
            and step.status in ("returned", "no_motion")
        ):
            right_rest = _right_rest_shift(raw_cards, after_cards, a, current)
        retry = (
            not short_probe
            and (edge_near or locally_recheck)
            and edge is None
            and step.status in ("returned", "no_motion")
            and (
                stationary_edge_retry(raw_cards, after_cards, native_trace, a)
                or (locally_recheck and settled_forward_probe(raw_cards, after_cards, native_trace))
                or (
                    ((home and edge_near) or right_rest is not None)
                    and settled_forward_probe(
                        raw_cards, after_cards, native_trace, tolerance=6 if right_rest else 5, minimum=4
                    )
                )
            )
        )
        if fresh_home and not short_probe and not edge_near and edge is None and step.status == "returned":
            # A new page can look like the old one when card spacing aliases
            # the drag. No joins or credits are made during homing. Start at
            # the settled current row, check it again in _swipe and allow at
            # most one short measurement; that measurement needs its own proof.
            retry = settled_forward_probe(after_cards, after_cards, native_trace, minimum=4)
        if retry and right_rest is not None and direction not in self.edge_reprobed:
            self._right_retry = raw_cards, a
        if bridge_row is not None:
            self._gap_trace = native_trace[-4:]
        elif (
            callable(self.claim_forward_probe)
            and locally_recheck
            and long_stride
            and not self.guided
            and not edge_near
            and edge is None
            and step.status == "returned"
            and not retry
            and (
                len(raw_cards) != len(after_cards)
                or any(abs(a.center_x - b.center_x) > 5 for a, b in zip(raw_cards, after_cards, strict=False))
            )
        ):
            self._gap_origin = before, travel
            self._gap_trace = native_trace[-4:]
        if center_source:
            retry = False
        report = (
            f"warehouse_scroll step={index} direction={direction} status={step.status} "
            f"from_x={grip[0][0]} to_x={grip[1][0]} travel={travel} shift={step.dx} "
            f"edge={edge} near={edge_near} short_probe={short_probe} "
            f"settled_ms={frames[-1].elapsed_ms} early={early_shift is not None} "
            f"will_probe={retry and direction not in self.edge_reprobed} "
            f"cards={len(raw_cards)}/{len(after_cards)} right_x={raw_cards[-1].center_x}/{after_cards[-1].center_x} "
            f"left_x={raw_cards[0].center_x}/{after_cards[0].center_x}"
        )
        logger.info("%s", report)
        if self.report_motion is not None:
            try:
                self.report_motion(report)
            except Exception:
                logger.debug("Motion reporting failed", exc_info=True)
        if step.status == "home_retry_short":
            self.homing.fallback()
        if step.status == "verified" and step.dx is not None and not wide_home and abs(step.dx) >= 8:
            controller.observe(travel, step.dx)
        self.previous = current
        sign = 1 if direction == "left" else -1
        baseline = probe_anchor if probe_anchor is not None else raw_cards
        return (
            Observation(
                step.status,
                None if step.dx is None else sign * step.dx,
                baseline,
                after_cards,
                edge,
                terminal_shift=(registration or None) if edge == "end" else None,
            ),
            last,
            retry,
        )


def _oriented_centers(cards, direction):
    return tuple(c.center_x for c in cards) if direction == "left" else tuple(-c.center_x for c in reversed(cards))


def _rebound_trace(direction, before, held, post):
    """Require bidirectional image agreement for the held movement."""
    if len(held) < 2 or not post:
        return (), ()
    sign = 1 if direction == "left" else -1
    origin = held[-2][0]

    def offset(image, limit):
        f, r = short_link(before, image, limit=limit), short_link(image, before, limit=limit)
        return round((f - r) / 2) if f is not None and r is not None and abs(f + r) <= 1 else None

    def signed(t, d):
        return round((t - origin) * 1000), None if d is None else sign * d

    a = tuple(signed(t, offset(im, limit=115)) for t, im in held[-2:])
    b = tuple(signed(t, d if d is not None else offset(im, limit=8)) for t, im, d in post)
    return a, b


def forward_rebound_shift(replay, frames, before, after, card_dx, travel, *, direction="left", gutters=None):
    """Return an oriented negative displacement only for independent art and slot proof."""
    if card_dx is None or direction not in ("left", "right"):
        return None
    if direction == "right":
        card_dx = -card_dx
    if not -min(650, travel + 125) <= card_dx <= -8:
        return None
    if len(before) < 4 or len(after) < 4 or len(frames) < 4 or len(replay) < 4:
        return None
    if frames[-1].elapsed_ms - frames[-4].elapsed_ms < 450:
        return None
    if all(abs(a.center_x - b.center_x) <= 5 for a, b in zip(before, after, strict=False)):
        return None
    original, current = replay[0], replay[-1]
    for frame in replay[-4:-1]:
        f, r = short_link(frame, current, limit=8), short_link(current, frame, limit=8)
        if f is None or r is None or max(abs(f), abs(r)) > 2 or abs(f + r) > 1:
            return None
    left = STRIP.left
    if gutters is not None:
        # Full margins preserve an additional complete neighbour on long moves.
        left = 259
        original, current = (cv2.cvtColor(im[930:1016, left:1612], cv2.COLOR_BGR2GRAY) for im in gutters)
    if direction == "right":
        # Only swap the art comparison. The stable tail must stay in time order.
        original, current, before, after = current, original, after, before
    if len(verified_slot_pairs(original, current, card_dx, max_shift=min(650, travel + 125))) < 4:
        return None
    a = tuple(c.center_x - left for c in before)
    b = tuple(c.center_x - left for c in after)
    art_limit = min(650 if gutters is not None else 520, travel + 125)
    art = gradient_card_shift(original, current, a, b, max_shift=art_limit) if abs(card_dx) <= art_limit else None
    if art is None:
        art = match_card_art(original, current, a, b, "left", max_shift=min(650, travel + 125))
    return card_dx if art is not None and abs(art - card_dx) <= 2 else None


def interpret_motion(
    direction,
    replay,
    frames,
    before_cards,
    after_cards,
    travel,
    wide_home,
    long_stride,
    edge_near,
    *,
    early_shift=None,
    gutters=None,
    recover_forward_rebound=False,
    guided_rebound=False,
    home_rebound=False,
):
    a = replay[0]
    x0, x1 = STRIP.left, STRIP.right
    sign = 1 if direction == "left" else -1
    oriented = [SwipeFrame(f.elapsed_ms, None if f.dx is None else sign * f.dx) for f in frames]
    step = Step("verified", early_shift) if early_shift is not None else evaluate_step(oriented, x1 - x0)
    if step.status == "moved_unsettled" or (step.status == "returned" and not edge_near):
        chain_images = replay if sign == 1 else [m[:, ::-1].copy() for m in replay]
        chain = chain_offsets(
            chain_images,
            commanded=travel if not edge_near and not long_stride else None,
            elapsed_ms=[f.elapsed_ms for f in frames],
        )
        if chain is not None and not edge_near and not long_stride:
            checked = disambiguate_short_chain(chain, oriented, commanded=travel)
            chain = checked
        if chain is not None:
            linked = [SwipeFrame(f.elapsed_ms, dx) for f, dx in zip(frames, chain, strict=False)]
            candidate = evaluate_step(linked, x1 - x0)
            if (
                candidate.status == "verified"
                and candidate.dx is not None
                and verified_slot_pairs(chain_images[0], chain_images[-1], candidate.dx)
            ):
                step = candidate
    if step.status == "moved_unsettled":
        normalized = replay if sign == 1 else [m[:, ::-1].copy() for m in replay]
        late = verify_late_anchor(
            oriented,
            normalized,
            max_shift=400,
            pitch=156.6,
            geometry_ok=lambda dx: bool(verified_slot_pairs(normalized[0], normalized[-1], dx)),
        )
        if late is not None:
            step = Step("verified", late)
    if not edge_near and not long_stride and step.status in ("moved_unsettled", "unreadable"):
        chain_images = replay if sign == 1 else [m[:, ::-1].copy() for m in replay]
        sparse = settle_from_sparse_reads(
            oriented,
            chain_images[1:],
            commanded=travel,
            geometry_ok=lambda dx: bool(verified_slot_pairs(chain_images[0], chain_images[-1], dx)),
        )
        if sparse is not None:
            step = Step("verified", sparse)
    card_dx = shared_card_shift(before_cards, after_cards, direction)
    if not wide_home and not edge_near and step.status != "returned":
        # A far swipe can leave very little image overlap. A stable
        # tail plus shared card identities can verify the final offset.
        tail_links = [
            (short_link(frame, replay[-1], limit=8), short_link(replay[-1], frame, limit=8)) for frame in replay[-4:-1]
        ]
        still = all(
            a is not None and b is not None and max(abs(a), abs(b)) <= 2 and abs(a + b) <= 1 for a, b in tail_links
        )
        if still and card_dx is None and step.status in ("moved_unsettled", "unreadable"):
            card_dx = match_card_art(
                a,
                replay[-1],
                tuple(c.center_x - x0 for c in before_cards),
                tuple(c.center_x - x0 for c in after_cards),
                direction,
                max_shift=round((x1 - x0) * 0.78) if long_stride else 520,
            )
        if still and not long_stride and card_dx is None and step.status in ("moved_unsettled", "unreadable"):
            # Independent short frame-to-frame movement plus a unique
            # final alignment; don't use stationary, ambiguous or long jumps.
            strip_frames = replay if sign == 1 else [m[:, ::-1].copy() for m in replay]
            links = [(short_link(a0, b0), short_link(b0, a0)) for a0, b0 in itertools.pairwise(strip_frames)]
            if sum(f is not None and r is not None and f <= -4 and abs(f + r) <= 2 for f, r in links) >= 2 and not any(
                f is not None and r is not None and f >= 4 and abs(f + r) <= 2 for f, r in links
            ):

                def normalized_centers(cards):
                    xs = [c.center_x - x0 for c in cards]
                    return xs if sign == 1 else [a.shape[1] - 1 - x for x in reversed(xs)]

                guess = gradient_card_shift(
                    strip_frames[0], strip_frames[-1], normalized_centers(before_cards), normalized_centers(after_cards)
                )
                if guess is not None and verified_slot_pairs(strip_frames[0], strip_frames[-1], guess):
                    card_dx = sign * guess
        if still and card_dx is not None:
            step = Step("verified", sign * card_dx)
        elif (
            long_stride
            and still
            and len(before_cards) >= 2
            and len(after_cards) >= 2
            and step.status in ("unreadable", "moved_unsettled")
            and any(abs(a.center_x - b.center_x) > 5 for a, b in zip(before_cards, after_cards, strict=False))
        ):
            # The view changed and settled, but we cannot stitch it.
            # Restart with safe overlapping gestures rather than guessing.
            step = Step("wide_overlap_unconfirmed", None)
    if (
        direction == "right"
        and step.status in ("unreadable", "moved_unsettled")
        and len(before_cards) >= 4
        and len(after_cards) >= 4
        and unanchored_home_motion(replay[1:])
    ):
        step = Step("home_motion_only", None)
    if (
        step.status == "returned"
        and not edge_near
        and not wide_home
        and (
            guided_rebound
            or (home_rebound and direction == "right" and not long_stride)
            or (recover_forward_rebound and direction == "left")
        )
    ):
        # A wide scan and a guided seek use the same 1353px card strip.
        # The 1278px motion crop can clip the fourth overlapping card and
        # cannot establish large gradient shifts above its shorter limit.
        recovered = forward_rebound_shift(
            replay, frames, before_cards, after_cards, card_dx, travel, direction=direction, gutters=gutters
        )
        if recovered is not None:
            # A real rightward shift during homing is neither coverage nor
            # the left edge. Keep searching; normal edge proof is mandatory.
            step = (
                Step("home_motion_only", None) if home_rebound and direction == "right" else Step("verified", recovered)
            )
    if (
        direction == "left"
        and step.status == "returned"
        and not edge_near
        and (
            # At a newly exposed terminal, repetitive card spacing can
            # alias true movement to a rebound. Require independent card
            # art plus a consistent overlap of known identities.
            before_cards
            and after_cards
            and card_dx is not None
            and -400 <= card_dx <= -8
            and abs(before_cards[-1].center_x - 1549) > 4
            and abs(after_cards[-1].center_x - 1549) <= 4
            and len(verified_slot_pairs(a, replay[-1], card_dx)) >= 4
        )
    ):
        art_dx = gradient_card_shift(
            a, replay[-1], tuple(c.center_x - x0 for c in before_cards), tuple(c.center_x - x0 for c in after_cards)
        )
        tail = replay[-4:-1]
        if (
            art_dx is not None
            and abs(art_dx - card_dx) <= 2
            and len(tail) == 3
            and all(short_link(f, replay[-1], limit=8) == 0 and short_link(replay[-1], f, limit=8) == 0 for f in tail)
        ):
            step = Step("verified", card_dx)
    if direction == "left" and step.status == "returned" and not edge_near:
        tiny = right_edge_exposure_shift(
            tuple(c.center_x for c in before_cards),
            tuple(c.center_x for c in after_cards),
            short_link(a, replay[-1], limit=8),
            short_link(replay[-1], a, limit=8),
            all(
                short_link(frame, replay[-1], limit=8) == 0 and short_link(replay[-1], frame, limit=8) == 0
                for frame in replay[-4:-1]
            ),
        )
        if tiny is not None:
            step = Step("verified", tiny)
    if wide_home and step.status not in ("verified", "home_motion_only"):
        # Home-only evidence never counts slots or declares an edge.
        tail = replay[-4:-1]
        offsets = (-2, -1, 0, 1, 2)
        if (
            len(tail) == 3
            and len(after_cards) >= 4
            and all(short_link(frame, replay[-1], limit=8) in offsets for frame in tail)
        ):
            stable = all(short_link(replay[-1], frame, limit=8) in offsets for frame in tail)
            changed = float(np.abs(a.astype(np.int16) - replay[-1]).mean()) >= 8.0
            if wide_home_has_progress(
                ((f.elapsed_ms, f.dx) for f in frames),
                travel=travel,
                settled=stable,
                changed_view=changed,
            ):
                step = Step("home_motion_only", None)
            else:
                step = Step("home_retry_short", None)
    trace = [(f.elapsed_ms, f.dx) for f in oriented]
    before_x = tuple(c.center_x for c in before_cards)
    after_x = tuple(c.center_x for c in after_cards)
    edge = None
    if step.status == "returned" and not wide_home:
        if direction == "left" and right_edge_candidate(
            before_x, after_x, trace, max_overshoot=110 if edge_near else 170
        ):
            edge = "end"
        # Provisional left-side coordinate; first live result remains calibration-only.
        if direction == "right" and right_edge_candidate(
            tuple(-x for x in reversed(before_x)),
            tuple(-x for x in reversed(after_x)),
            trace,
            edge_center=-LEFT_REST,
            max_overshoot=110 if edge_near else 170,
        ):
            edge = "start"
    if edge is None and direction == "right" and edge_near and not wide_home and step.status == "returned":

        def mirrored(dx):
            return None if dx is None else -dx

        rebound = tuple(
            (sample.elapsed_ms, mirrored(short_link(a, snap, limit=110)), mirrored(short_link(snap, a, limit=110)))
            for sample, snap in zip(frames, replay[1:], strict=True)
        )
        if sparse_edge_rebound(
            tuple(-x for x in reversed(before_x)),
            tuple(-x for x in reversed(after_x)),
            rebound,
            edge_center=-356,
            max_overshoot=110,
        ):
            edge = "start"

    def gutter(index):
        if gutters is None:
            return replay[index]
        return cv2.cvtColor(gutters[index][930:1016, 259:1612], cv2.COLOR_BGR2GRAY)

    if (
        edge is None
        and direction == "left"
        and not wide_home
        and step.status in ("returned", "no_motion")
        and has_trailing_gutter(gutter(0))
        and has_trailing_gutter(gutter(-1))
    ):
        rebound = tuple(
            (sample.elapsed_ms, short_link(a, snap, limit=130), short_link(snap, a, limit=130))
            for sample, snap in zip(frames, replay[1:], strict=True)
        )
        if gutter_edge_candidate(before_x, after_x, rebound, before_blank=True, after_blank=True):
            edge = "end"
            step = Step("returned", None)
    return step, edge
