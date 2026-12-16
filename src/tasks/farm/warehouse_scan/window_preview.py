"""Read-only current-window preview using observations from a trusted collector.
No game APIs, file import, account binding, or input.
"""

from dataclasses import dataclass
from math import isfinite
from typing import Never

from src.tasks.farm.seed_categories import QUANTITY_LABELS, valid_seed_tier
from src.tasks.farm.seed_coverage import IncompleteBackpack, Page, inspect_coverage
from src.tasks.farm.seed_coverage_diagnostics import note

SCAN_LIMIT = 85
AFTER_CLEAR_SCAN_LIMIT = 165
PREVIEW_LIMIT = 30


@dataclass(frozen=True)
class WindowScope:
    binding: object  # Unique identity token for one live capture connection.
    hut: str  # Verified warehouse view, not the selected preset account.


@dataclass(frozen=True)
class Observation:
    scope: WindowScope
    ticket: object
    captured_at: float
    page: Page


def checked_time(value):
    if type(value) not in (int, float) or not isfinite(value) or value < 0:
        raise IncompleteBackpack("采集时刻无效")
    return value


class LocalWindowPreview:
    """Separate scan deadline and snapshot expiry, without verified account claims."""

    def __init__(self, current_scope, clock, *, scan_limit=SCAN_LIMIT, terminal_suffix=False, presentation_scope=None, coverage_trace=None):
        self._coverage_trace = coverage_trace
        self._current_scope = current_scope
        self._presentation_scope = presentation_scope or current_scope
        self._clock = clock
        self._scan_limit = scan_limit
        self._terminal_suffix = terminal_suffix
        # A separate display scope is used only by the existing presentation-only path.
        # Do not relax coverage for snapshots that can authorize later input.
        self._forward_suffix = terminal_suffix is True and presentation_scope is not None
        self.invalidate()

    def invalidate(self):
        self._scope = self._ticket = self._started = self._ready = None
        self._last_seen = None
        self._pages = []

    def _stop(self, reason) -> Never:
        self.invalidate()
        raise IncompleteBackpack(reason)

    def _same_scope(self, other):
        scope = self._scope
        return (
            isinstance(other, WindowScope)
            and scope is not None
            and other.binding is scope.binding
            and other.hut == scope.hut
        )

    def _now(self, *, presenting=False):
        try:
            now = checked_time(self._clock())
        except IncompleteBackpack:
            self.invalidate()
            raise
        read_scope = self._presentation_scope if presenting else self._current_scope
        if not self._same_scope(read_scope()):
            self._stop("采集窗口或仓库已改变")
        if self._last_seen is not None and now < self._last_seen:
            self._stop("采集时钟倒退")
        self._last_seen = now
        return now

    def start(self):
        self.invalidate()
        scope = self._current_scope()
        if (
            not isinstance(scope, WindowScope)
            or scope.binding is None
            or not isinstance(scope.hut, str)
            or not scope.hut.strip()
        ):
            self._stop("未确认窗口或仓库")
        self._scope = scope
        self._started = self._now()
        self._ticket = object()
        return self._ticket

    def _scan_now(self, ticket):
        if self._ticket is None or ticket is not self._ticket:
            raise IncompleteBackpack("不是当前扫描")
        now = self._now()
        if now - self._started >= self._scan_limit:
            self._stop("扫描超时")
        return now

    def append(self, item):
        # Ignore callbacks from a superseded run without cancelling the new run.
        if not isinstance(item, Observation):
            raise IncompleteBackpack("没有采集证据")
        now = self._scan_now(item.ticket)
        if self._scope is None or not self._same_scope(item.scope):
            self._stop("扫描页来自另一个窗口或仓库")
        try:
            stamp = checked_time(item.captured_at)
        except IncompleteBackpack:
            self.invalidate()
            raise
        if not self._started <= stamp <= now or (self._pages and stamp <= self._pages[-1].captured_at):
            self._stop("旧页、未来页或重复页不能加入当前扫描")
        if not isinstance(item.page, Page) or item.page.account != "window-local" or item.page.hut != self._scope.hut:
            self._stop("本地预览不能标注真实账号或其他仓库")
        self._pages.append(item)

    @property
    def strict_terminal_tail(self):
        return self._terminal_suffix is True and not self._forward_suffix

    def finish(self, ticket, *, terminal_tail=None):
        self._scan_now(ticket)
        def diagnostic(name, **fields):
            self._coverage_trace.coverage(name, observations=self._pages, **fields)
        try:
            report = inspect_coverage(
                tuple(item.page for item in self._pages),
                valid_tier=valid_seed_tier,
                terminal_suffix=self._terminal_suffix,
                forward_suffix=self._forward_suffix,
                diagnostic=diagnostic if self._coverage_trace is not None else None,
                terminal_tail=terminal_tail if self.strict_terminal_tail else None,
            )
            if report.missing_complete_view:
                if self._coverage_trace is not None:
                    note(diagnostic, "coverage_reject", reason="incomplete_card", indexes1=report.missing_complete_view)
                raise IncompleteBackpack("存在没有完整读数的卡位")
        except IncompleteBackpack:
            self.invalidate()
            raise
        self._scan_now(ticket)
        # The oldest possible completion time is the last accepted capture,
        # so delaying the finish callback cannot revive an expired result.
        note(self._coverage_trace, "coverage_ready", confirmed=len(report.verified_cards))
        self._ready = self._pages[-1].captured_at, report
        self._ticket = None
        self._pages = []

    def _report(self, *, presenting=False):
        if self._ready is None:
            raise IncompleteBackpack("没有完成的当前扫描")
        now = self._now(presenting=presenting)
        if not 0 <= now - self._ready[0] < PREVIEW_LIMIT:
            self._stop("预览已过期")
        return self._ready

    def current_inventory(self, *, presenting=False):
        """Return trusted seed card data, not a user-entered report."""
        stamp, report = self._report(presenting=presenting)
        if self._scope is None:
            self._stop("采集窗口或仓库已改变")
        return (
            self._scope.binding,
            stamp,
            tuple((card.seed, card.stars, card.quantity) for card in report.verified_cards),
        )

    def preview(self, preset, *, max_counts=None, priority=(), presenting=False):
        from src.tasks.farm.category_plan import CategoryPreset, preview_scanned_quantities

        snap = self._report(presenting=presenting)
        if not isinstance(preset, CategoryPreset):
            raise ValueError("请选择有效预设")
        report = snap[1]
        rows = tuple((f"{card.seed}:{card.stars}", card.quantity) for card in report.verified_cards)
        if max_counts is None:
            # A read-only estimate of the largest single source, never a dialog limit.
            max_counts = _stock_maxima(preset, report.verified_cards, rows, priority)
        plan = preview_scanned_quantities(
            preset, preset.resolve_demand(max_counts), rows, priority, empty_verified=not report.positions
        )
        if self._report(presenting=presenting) is not snap:
            raise IncompleteBackpack("当前预览已改变")
        return plan


def _stock_maxima(preset, cards, rows, priority):
    """Reserve all original choices and fixed shortfalls before estimating backup MAX."""
    from src.tasks.farm.category_plan import CategoryPreset, preview_scanned_quantities

    priority = preset.ordered_priority(priority)
    maxima = {}
    for card in cards:
        name = QUANTITY_LABELS[card.seed]
        maxima[name] = max(maxima.get(name, 0), card.quantity)
    fixed = dict(preset.amounts)
    missing = [
        name for name in preset.kinds if name not in preset.max_crops and name not in fixed and name not in maxima
    ]
    if not missing:
        return maxima
    remaining = {card.index: card.quantity for card in cards}
    known = tuple(name for name in preset.kinds if name not in missing)
    if known:
        reserved = CategoryPreset(preset.name, known, preset.amounts, max_crops=preset.max_crops)
        first = preview_scanned_quantities(
            reserved, reserved.resolve_demand(maxima), rows, priority, empty_verified=not cards
        )
        for row in first.source_cards:
            remaining[row.position] -= row.primary + row.fallback
    for name in missing:
        for substitute in priority:
            matching = [
                card for card in cards if QUANTITY_LABELS[card.seed] == substitute and remaining[card.index] > 0
            ]
            if matching:
                best = max(matching, key=lambda c: (remaining[c.index], c.stars, -c.index))
                maxima[name] = remaining[best.index]
                remaining[best.index] = 0
                break
        else:
            raise IncompleteBackpack("原选品类没有可用来源，也没有可确认的 MAX 补位数量")
    return maxima
