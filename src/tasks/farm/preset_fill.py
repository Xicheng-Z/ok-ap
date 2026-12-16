"""Compile the fill order from post-clear evidence, independent of input."""

from collections import Counter
from dataclasses import dataclass, replace

from .category_plan import CategoryPreset, preview_scanned_quantities
from .pending_replacement import check_baseline, stack_key


@dataclass(frozen=True)
class FillMove:
    source: object
    slot: int
    amount: int
    use_max: bool = False


@dataclass(frozen=True)
class FillDraft:
    preview: object
    moves: tuple[FillMove, ...]
    omitted: tuple[FillMove, ...]
    block: str | None
    reserve: tuple[FillMove, ...] = ()
    ambiguous: tuple[FillMove, ...] = ()


MAX_AUTO_STORES = 18


def vacancy_candidates(stock, draft, preset, priority, *, receipts=None):
    """Finite last resort only after original quotas and their fallback.
    Each eligible, unused grade has at most one source; no merge or refill
    of a grade already attempted during this run, even if since consumed.
    """
    from .category_plan import MAX_TIERS_PER_KIND

    if any(not m.use_max for m in draft.ambiguous):
        # Do not backfill a quota whose source could not be isolated.
        return
    used = {m.source.seed for m in (*draft.moves, *draft.omitted)}
    counts = Counter(item.seed for item in stock)
    demand = dict(preset.amounts)
    # The executing iterator consults settled credits after each yield.
    # A skipped grade remains ineligible but does not spend a tier.
    for name in preset.ordered_priority(priority):
        # Old sparse presets used nonnumeric "补位" rows. Only these rows
        # get the default reserve limit; numeric zero was filtered above.
        limit = demand.get(name) if name in preset.kinds else 100
        if not limit:
            continue
        items = sorted(
            (s for s in stock if s.seed.name == name and s.seed not in used and counts[s.seed] == 1),
            key=lambda s: (-s.count, -s.seed.stars),
        )
        for item in items:
            settled = used if receipts is None else {r.item.seed for r in receipts}
            if sum(s.name == name for s in settled) >= MAX_TIERS_PER_KIND:
                break
            used.add(item.seed)
            yield FillMove(item, 0, min(item.count, limit))


def compile_fill(before, preset, priority):
    """Build one immutable plan from newly observed stock; no predicted credits."""
    check_baseline(before)
    if not isinstance(preset, CategoryPreset):
        raise ValueError("No saved preset")
    rows = tuple((stack_key(item), item.count) for item in before.stock)
    preview = preview_scanned_quantities(preset, preset.resolve_demand(), rows, priority, empty_verified=not rows)
    return draft_from_preview(before, preview)


def draft_from_preview(before, preview):
    # A card shared by a primary quota and residual fallback is debited once.
    cards = (
        *[r for r in preview.source_cards if r.primary],
        *[r for r in preview.source_cards if r.fallback and not r.primary],
    )
    vacant = [i for i, item in enumerate(before.pending, 1) if item is None]
    moves, omitted, ambiguous = [], [], []
    piles = Counter(item.seed for item in before.stock)
    used_seeds = {item.seed for item in before.pending if item is not None}
    for card in cards:
        source = before.stock[card.position - 1]
        qty = card.primary + card.fallback
        # Quarantine the entire grade before assigning any slot. Even a
        # different-sized second pile could merge into the same pending cell.
        if piles[source.seed] > 1:
            ambiguous.append(FillMove(source, 0, qty, card.use_max))
            continue
        if len(moves) >= len(vacant):
            omitted.append(FillMove(source, 0, qty, card.use_max))
            continue
        # Exact source identity and a unique kind+star are prerequisites for
        # this adapter. A merge is not a positively observed empty-slot credit.
        if source.seed in used_seeds:
            return FillDraft(preview, (), (), "stack_identity_or_merge_unverified")
        used_seeds.add(source.seed)
        moves.append(FillMove(source, vacant[len(moves)], qty, card.use_max))
    # Admit original choices/fallback in the old order before grouping.
    # Omitted and dynamic reserve entries never take seats in this grouping.
    order = dict.fromkeys(m.source.seed.name for m in moves)
    grouped = [m for name in order for m in moves if m.source.seed.name == name]
    moves = [replace(m, slot=vacant[i]) for i, m in enumerate(grouped)]
    block = (
        "stack_identity_or_merge_unverified"
        if any(not m.use_max for m in ambiguous) and not (moves or omitted) else None
    )
    return FillDraft(preview, tuple(moves), tuple(omitted), block, ambiguous=tuple(ambiguous))
