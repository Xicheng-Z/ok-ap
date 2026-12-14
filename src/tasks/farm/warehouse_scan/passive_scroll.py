"""Observe human scrolls from WGC only. No mouse state or commanded distance."""

import itertools
from time import perf_counter

from ..seed_coverage import IncompleteBackpack
from .horizontal_scroll import LEFT_REST, RIGHT_REST, HorizontalScroll, _oriented_centers
from .reader_bridge import PageRead
from .seed_swipe_bounds import sparse_edge_rebound
from .seed_swipe_motion import SwipeFrame, short_link
from .seed_swipe_scan import Observation
from .seed_swipe_sequence import evaluate_step
from .seed_swipe_slots import Card, shared_card_shift


def _paired(a, b, limit):
    f = short_link(a, b, limit=limit)
    r = short_link(b, a, limit=limit)
    if f is None or r is None or abs(f + r) > 1:
        raise IncompleteBackpack("手动翻仓帧间位移不明确，请放慢拖动并保持画面无遮挡")
    return round((f - r) / 2)


def _rebound(direction, before, after, trace, samples, quiet_start):
    """Verify a single outward excursion and a measured return, not a zigzag."""
    if len(samples) != len(trace) or len(samples) < 5:
        return False
    peak = min(range(len(trace)), key=lambda i: trace[i].dx)
    if any(b.dx > a.dx + 2 for a, b in itertools.pairwise(trace)) or any(not -110 <= point.dx <= 3 for point in trace):
        return False
    # Cross-check the chain against the original image at every sample. A
    # single-frame jump straight back to rest is not evidence of elastic return.
    for point, (_, dx, reverse) in zip(trace, samples, strict=True):
        if dx is None or reverse is None or abs(dx + reverse) > 1 or abs(point.dx - dx) > 3:
            return False
    suffix = samples[peak:]
    tail = [item for item in suffix if item[0] >= quiet_start]
    returning = [item for item in suffix if item[0] < quiet_start]
    if (
        len(tail) < 3
        or any(abs(d) > 3 for _, d, _ in tail)
        or not any(suffix[0][1] + 3 < d <= -4 for _, d, _ in returning)
    ):
        return False
    # The existing edge proof expects three time-separated quiet frames.
    return sparse_edge_rebound(
        _oriented_centers(before, direction),
        _oriented_centers(after, direction),
        [*returning, tail[0], tail[len(tail) // 2], tail[-1]],
        edge_center=RIGHT_REST if direction == "left" else -LEFT_REST,
        max_overshoot=110,
    )


class PassiveScroll:
    """Same scanner contract as HorizontalScroll, without input or a retry path."""

    def __init__(self, *, focused, reader, wait, report, clock=perf_counter):
        self.focused, self.reader, self.wait = focused, reader, wait
        self.clock, self.report = clock, report
        self.deadline = self.previous = None

    def _take(self, take):
        if self.deadline is None or self.clock() >= self.deadline:
            raise IncompleteBackpack("手动翻仓超过 85 秒，未确认全仓")
        if not self.focused():
            raise IncompleteBackpack("手动翻仓失去游戏前台，已停止")
        frame = take()
        if not self.focused() or not 0 <= self.clock() - frame.stamp <= 0.25:
            raise IncompleteBackpack("手动翻仓窗口改变或画面过期")
        return frame, HorizontalScroll._crop(frame.snapshot)

    def _cards(self, frame):
        if not self.reader.is_warehouse(frame.snapshot):
            raise IncompleteBackpack("手动翻仓未确认种子仓库页面")
        cards = tuple(
            Card(row.x, PageRead.key(row)) for row in self.reader.decode_confirmed(frame.snapshot, with_quantity=False)
        )
        if len(cards) < 2:
            raise IncompleteBackpack("手动翻仓可辨认的完整卡位不足")
        return cards

    def __call__(self, index, direction, take):
        if self.deadline is None:
            self.deadline = self.clock() + 85
        if self.previous is None:
            first, anchor = self._take(take)
            before = self._cards(first)
        else:
            anchor, before = self.previous
        # Recognition may have taken time. Never bridge a gesture missed during OCR.
        initial, last = self._take(take)
        if abs(_paired(anchor, last, 70)) > 3:
            raise IncompleteBackpack("识别期间背包已移动，请在每次松开后停 3 秒")
        self.report(
            "向右轻拖后松开，确认最左端" if direction == "right" else f"第 {index} 次，向左慢拖，末端再轻拖一次后松开"
        )
        sign = 1 if direction == "left" else -1
        stamp = initial.stamp
        offset = 0
        trace = []
        samples = []
        quiet = None
        # Only consecutive, independently timestamped frames can connect pages.
        for _ in range(2200):
            self.wait(0.04)
            frame, crop = self._take(take)
            if not 0 < frame.stamp - stamp <= 0.25:
                raise IncompleteBackpack("手动翻仓连续帧中断，无法排除漏页")
            link = sign * _paired(last, crop, 70)
            stamp, last = frame.stamp, crop
            offset += link
            ms = round((stamp - initial.stamp) * 1000)
            if offset > 3:
                raise IncompleteBackpack("请先在最左端向右轻拖回弹，再逐次向左翻仓")
            if not trace and offset > -4:
                continue
            trace.append(SwipeFrame(ms, offset))
            if offset >= -110 and len(samples) == len(trace) - 1:
                forward = short_link(anchor, crop, limit=110)
                reverse = short_link(crop, anchor, limit=110)
                samples.append(
                    (ms, None if forward is None else sign * forward, None if reverse is None else sign * reverse)
                )
            if quiet is None or abs(offset - quiet[0]) > 2:
                quiet = offset, ms, crop
            if ms - quiet[1] < 360 or len(trace) < 4:
                continue
            if abs(_paired(quiet[2], crop, 8)) > 2:
                raise IncompleteBackpack("手动翻仓卡片尚未停稳")
            step = evaluate_step(trace, anchor.shape[1])
            after = self._cards(frame)
            self.previous = crop, after
            if step.status == "verified":
                shift = shared_card_shift(before, after, direction)
                offsets = [point.dx for point in trace if point.dx is not None]
                if (
                    shift is None
                    or abs(sign * shift - step.dx) > 5
                    or len(offsets) != len(trace)
                    or sum(b < a for a, b in itertools.pairwise(offsets)) < 2
                ):
                    raise IncompleteBackpack("手动翻仓重叠卡片与连续位移不符，请每次慢拖 2～3 张")
                return Observation("verified", shift, before, after), frame
            if step.status == "returned" and _rebound(direction, before, after, trace, samples, quiet[1]):
                edge = "end" if direction == "left" else "start"
                return Observation("returned", None, before, after, edge), frame
            raise IncompleteBackpack("未确认手动翻仓位移或端点回弹，未生成全仓预览")
        raise IncompleteBackpack("未取得连续的手动翻仓证据")
