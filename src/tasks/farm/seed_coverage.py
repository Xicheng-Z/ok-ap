"""Fail-closed check of observed backpack pages; never opens or scrolls the game."""

from dataclasses import dataclass


class IncompleteBackpack(ValueError):
    pass


@dataclass(frozen=True)
class Card:
    index: int
    seed: str | None
    stars: int | None
    quantity: int | None
    full: bool = True


@dataclass(frozen=True)
class Page:
    account: str
    hut: str
    start_seen: bool
    end_seen: bool
    cards: tuple[Card, ...]
    # This must come from a separate ordinal/scroll-layout check, not enumeration of matches.
    positions_verified: bool
    # True when either viewport edge cuts a card, including cards the recognizer skipped.
    clipped_left: bool = False
    clipped_right: bool = False
    # Positive warehouse-empty UI state, not a recognizer returning no cards.
    empty_verified: bool = False


@dataclass(frozen=True)
class CoverageReport:
    positions: tuple[int, ...]
    verified_cards: tuple[Card, ...]
    missing_identity: tuple[int, ...]
    missing_quantity: tuple[int, ...]
    missing_complete_view: tuple[int, ...]


def certify(pages):
    report = inspect_coverage(pages)
    if report.missing_complete_view:
        raise IncompleteBackpack("卡片种类、星级或数量未确认")
    return report.verified_cards


def inspect_coverage(pages, *, require_end=True, valid_tier=None, terminal_suffix=False):
    """Confirm observed card positions without promising complete inventory reads."""

    if not pages or pages[0].start_seen is not True or (require_end and pages[-1].end_seen is not True):
        raise IncompleteBackpack("尚未确认背包的首尾")
    key = (pages[0].account, pages[0].hut)
    if not all(key):
        raise IncompleteBackpack("账号或小屋不明")
    if any(page.empty_verified is not False for page in pages):
        page = pages[0]
        if (
            len(pages) == 1
            and page.empty_verified is True
            and page.start_seen is True
            and page.end_seen is True
            and page.positions_verified is True
            and not page.cards
            and page.clipped_left is False
            and page.clipped_right is False
        ):
            return CoverageReport((), (), (), (), ())
        raise IncompleteBackpack("空仓证据与首尾、卡片或布局冲突")
    cards = {}
    previous_ids = ()
    for i, page in enumerate(pages):
        if (page.account, page.hut) != key or page.positions_verified is not True:
            raise IncompleteBackpack("账号、小屋或卡片序号不明")
        if (i != 0 and page.start_seen) or (i != len(pages) - 1 and page.end_seen):
            raise IncompleteBackpack("首尾标记与页顺序冲突")
        if (page.start_seen and page.clipped_left) or (page.end_seen and page.clipped_right):
            raise IncompleteBackpack("边缘有截断卡片")
        if not page.cards:
            raise IncompleteBackpack("未确认空仓，不能按零库存处理")
        if any(not isinstance(card, Card) or type(card.index) is not int or card.index < 1 for card in page.cards):
            raise IncompleteBackpack("卡片序号无效")
        ids = tuple(card.index for card in page.cards)
        if ids != tuple(range(ids[0], ids[0] + len(ids))):
            raise IncompleteBackpack("页面跳过了卡片")
        if i == 0 and ids[0] != 1:
            raise IncompleteBackpack("未扫到第一张卡片")
        if (
            i
            and (not ids[0] <= max(cards) < ids[-1] or ids[0] < previous_ids[0])
            and not (
                # Near the independently proved end, a short advance may only
                # clip a previously verified leading card. No new slot is added.
                terminal_suffix
                and page.end_seen is True
                and i == len(pages) - 1
                and ids[-1] == max(cards)
                and ids == previous_ids[-len(ids) :]
            )
        ):
            raise IncompleteBackpack("一页没有向前扫描并保留已核对的重叠")
        previous_ids = ids
        for card in page.cards:
            if card.full is not True:
                raise IncompleteBackpack("卡位未完整可见")
            if not valid_card_reading(card, valid_tier=valid_tier):
                raise IncompleteBackpack("卡片读数无效")
            prior_views = cards.setdefault(card.index, [])
            for prior in prior_views:
                if any(
                    x is not None and y is not None and x != y
                    for x, y in zip(_fields(prior), _fields(card), strict=True)
                ):
                    raise IncompleteBackpack("重叠库存读数变化或冲突")
            prior_views.append(card)
    verified, identity, quantity, incomplete = [], [], [], []
    for index, views in sorted(cards.items()):
        whole = next((view for view in views if None not in _fields(view)), None)
        if whole is not None:
            verified.append(whole)
            continue
        incomplete.append(index)
        if not any(view.seed is not None and view.stars is not None for view in views):
            identity.append(index)
        if not any(view.quantity is not None for view in views):
            quantity.append(index)
    return CoverageReport(tuple(sorted(cards)), tuple(verified), tuple(identity), tuple(quantity), tuple(incomplete))


def _fields(card):
    return card.seed, card.stars, card.quantity


def valid_card_reading(card, *, valid_tier=None):
    return (
        isinstance(card, Card)
        and (card.seed is None or (isinstance(card.seed, str) and bool(card.seed.strip())))
        and (card.quantity is None or (type(card.quantity) is int and card.quantity >= 1))
        and (
            card.stars is None
            or (
                type(card.stars) is int
                and (1 <= card.stars <= 5 if valid_tier is None else valid_tier(card.seed, card.stars))
            )
        )
    )
