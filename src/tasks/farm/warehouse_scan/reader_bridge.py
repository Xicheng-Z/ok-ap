"""Bind decoded warehouse cards to the scanner’s exact observation."""

import itertools
from dataclasses import dataclass
from math import isfinite

from src.tasks.farm.category_plan import valid_seed_tier
from src.tasks.farm.seed_categories import OFFICIAL_TO_PLANNER
from src.tasks.farm.seed_coverage import IncompleteBackpack
from src.tasks.farm.warehouse_reader import WarehouseCard as Row

from .scanner_preview import FrameRead
from .seed_swipe_slots import Card as LegacyCard
from .window_preview import WindowScope

KNOWN = OFFICIAL_TO_PLANNER


@dataclass(frozen=True)
class PageRead:
    scope: WindowScope
    session: object
    native_stamp: float
    rows: tuple[Row, ...]

    def __post_init__(self):
        if (
            not isinstance(self.scope, WindowScope)
            or self.scope.binding is None
            or not isinstance(self.scope.hut, str)
            or not self.scope.hut.strip()
            or self.session is None
            or type(self.native_stamp) not in (int, float)
            or not isfinite(self.native_stamp)
            or self.native_stamp < 0
            or not isinstance(self.rows, tuple)
            or not self.rows
            or any(
                not isinstance(r, Row)
                or type(r.x) is not int
                or not 0 <= r.x < 1920
                or (r.icon is not None and not isinstance(r.icon, str))
                or (r.tier is not None and type(r.tier) is not int)
                or (r.quantity is not None and (type(r.quantity) is not int or not 1 <= r.quantity <= 999999))
                for r in self.rows
            )
            or any(a.x >= b.x for a, b in zip(self.rows, self.rows[1:], strict=False))
        ):
            raise IncompleteBackpack("读数凭据或卡位无效")

    @staticmethod
    def key(row):
        planner = KNOWN.get(row.icon)
        if planner is None or not valid_seed_tier(planner, row.tier):
            return "?"
        return f"{planner}:{row.tier}"

    def cards(self):
        return tuple(LegacyCard(r.x, self.key(r)) for r in self.rows)

    def bind(self, event, *, session, bridge_ticket):
        if session is not self.session or self.native_stamp != event.captured_at:
            raise IncompleteBackpack("读数不属于同一帧或扫描")
        if tuple(card for _, card in event.cards) != self.cards():
            raise IncompleteBackpack("读数的卡位或身份与扫描不符")
        slots = tuple(index for index, _ in event.cards)
        if any(type(i) is not int or i < 0 for i in slots) or any(b != a + 1 for a, b in itertools.pairwise(slots)):
            raise IncompleteBackpack("读数的全局卡位不连续")
        # The existing bridge refuses unknown quantities/identity and incomplete
        # scans; never fill unknown quantities or assert an edge here.
        return FrameRead(
            self.scope,
            bridge_ticket,
            self.native_stamp,
            tuple((index, row.quantity) for index, row in zip(slots, self.rows, strict=True)),
        )
