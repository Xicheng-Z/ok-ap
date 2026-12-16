"""Fail-closed check of observed backpack pages; never opens or scrolls the game."""

from contextlib import suppress
from dataclasses import dataclass

from .seed_coverage_diagnostics import note, page_fields
from .seed_coverage_terminal_tail import certified_terminal_pages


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
    # Proven ordered forward movement, not inferred from visible ordinals.
    forward_verified: bool = False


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


def inspect_coverage(pages, *, require_end=True, valid_tier=None, terminal_suffix=False, forward_suffix=False, diagnostic=None, terminal_tail=None):
    """Confirm observed card positions without promising complete inventory reads."""

    def reject(code, message, *, page=None, **fields):
        note(diagnostic, "coverage_reject", page=page, reason=code, **fields)
        raise IncompleteBackpack(message)

    tail_pages = (
        certified_terminal_pages(pages, terminal_tail)
        if require_end is True and terminal_suffix is True and forward_suffix is False
        else range(0)
    )
    if diagnostic is not None:
        with suppress(Exception):
            note(diagnostic, "coverage_begin", pages=len(pages), require_end=require_end,
                 terminal_tail_pages1=tuple(i + 1 for i in tail_pages),
                 terminal_suffix=terminal_suffix, forward_suffix=forward_suffix,
                 first_start=bool(pages and pages[0].start_seen), last_end=bool(pages and pages[-1].end_seen))
    if not pages or pages[0].start_seen is not True or (require_end and pages[-1].end_seen is not True):
        reject("missing_start_or_end", "尚未确认背包的首尾")
    key = (pages[0].account, pages[0].hut)
    if not all(key):
        reject("missing_scope", "账号或小屋不明")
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
            note(diagnostic, "coverage_accepted", confirmed=0)
            return CoverageReport((), (), (), (), ())
        reject("empty_evidence_conflict", "空仓证据与首尾、卡片或布局冲突")
    cards = {}
    previous_ids = ()
    for i, page in enumerate(pages):
        if (page.account, page.hut) != key or page.positions_verified is not True:
            reject("scope_or_positions_unverified", "账号、小屋或卡片序号不明", page=i + 1)
        if (i != 0 and page.start_seen) or (i != len(pages) - 1 and page.end_seen):
            reject("edge_order_conflict", "首尾标记与页顺序冲突", page=i + 1, start=page.start_seen, end=page.end_seen)
        if (page.start_seen and page.clipped_left) or (page.end_seen and page.clipped_right):
            reject("edge_clipped", "边缘有截断卡片", page=i + 1)
        if not page.cards:
            reject("empty_unverified", "未确认空仓，不能按零库存处理", page=i + 1)
        if any(not isinstance(card, Card) or type(card.index) is not int or card.index < 1 for card in page.cards):
            reject("invalid_index", "卡片序号无效", page=i + 1)
        ids = tuple(card.index for card in page.cards)
        if ids != tuple(range(ids[0], ids[0] + len(ids))):
            reject("gap_inside_page", "页面跳过了卡片", page=i + 1, absolute_indexes1=ids)
        if i == 0 and ids[0] != 1:
            reject("first_index_not_one", "未扫到第一张卡片", page=i + 1, absolute_indexes1=ids)
        if diagnostic is not None:
            # Compute optional evidence separately from the unchanged decision.
            with suppress(Exception):
                note(diagnostic, "coverage_page", page=i + 1, certified_terminal_tail=i in tail_pages,
                     **page_fields(ids, previous_ids, cards, page))
        if (
            i
            and (not ids[0] <= max(cards) < ids[-1] or ids[0] < previous_ids[0])
            and not (
                ids[-1] == max(cards)
                and ids == previous_ids[-len(ids) :]
                and (
                    (terminal_suffix and page.end_seen is True and i == len(pages) - 1)
                    or i in tail_pages
                    or (
                        forward_suffix is True
                        and require_end
                        and i < len(pages) - 1
                        and page.forward_verified is True
                        and page.end_seen is False
                        and len(ids) < len(previous_ids)
                    )
                )
            )
        ):
            reason = "nonadvancing_or_missing_overlap"
            if diagnostic is not None:
                if ids[0] > max(cards):
                    reason = "no_overlap_to_old_max"
                elif ids[0] < previous_ids[0]:
                    reason = "backwards_first_index"
                elif ids[-1] < max(cards):
                    reason = "below_old_tail"
                elif ids[-1] == max(cards) and ids != previous_ids[-len(ids):]:
                    reason = "same_tail_not_previous_suffix"
                elif ids[-1] == max(cards):
                    reason = "same_tail_suffix_not_allowed"
            reject(reason, "一页没有向前扫描并保留已核对的重叠", page=i + 1)
        previous_ids = ids
        for card in page.cards:
            if card.full is not True:
                reject("card_not_fully_visible", "卡位未完整可见", page=i + 1, index1=card.index)
            if not valid_card_reading(card, valid_tier=valid_tier):
                reject("card_reading_invalid", "卡片读数无效", page=i + 1, index1=card.index)
            prior_views = cards.setdefault(card.index, [])
            for prior in prior_views:
                if any(
                    x is not None and y is not None and x != y
                    for x, y in zip(_fields(prior), _fields(card), strict=True)
                ):
                    reject("overlap_reading_conflict", "重叠库存读数变化或冲突", page=i + 1, index1=card.index)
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
    note(diagnostic, "coverage_evaluated", positions=len(cards), confirmed=len(verified),
         incomplete_indexes1=tuple(incomplete))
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
