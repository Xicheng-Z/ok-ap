"""Proof for a contiguous, shrinking suffix ending at the scanner's verified right edge."""
from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True)
class TerminalTail:
    anchor: tuple[int, ...]
    forward: tuple[tuple[int, ...], ...]
    terminal: tuple[int, ...]


def _indexes(page):
    return tuple(card.index for card in page.cards)


def _contiguous(ids):
    return (
        bool(ids)
        and all(type(i) is int and i > 0 for i in ids)
        and all(b == a + 1 for a, b in zip(ids, ids[1:]))
    )


def _complete(page):
    return all(card.full is True and None not in (card.seed, card.stars, card.quantity) for card in page.cards)


def _proper_suffix(before, after):
    return 0 < len(after) < len(before) and after == before[-len(after):]


def prove_terminal_tail(observations):
    """Use raw accepted-frame observations, before same-slot coalescing.

    The caller only requests proof after run_scan has returned coverage_verified
    and independently verified the terminal frame. Never infer an end here.
    """
    if len(observations) < 3:
        return None
    first = observations[0][1]
    previous, old_max, old_time, previous_complete = (), 0, -1, False
    anchor, narrowing = (), []
    for i, (kind, sample) in enumerate(observations):
        page, stamp = sample.page, sample.captured_at
        ids = _indexes(page)
        if (
            sample.ticket is not first.ticket
            or sample.scope.binding is not first.scope.binding
            or sample.scope.hut != first.scope.hut
            or type(stamp) not in (int, float)
            or not isfinite(stamp)
            or not old_time < stamp
            or stamp < 0
            or page.positions_verified is not True
            or page.clipped_right is not False
            or not _contiguous(ids)
        ):
            return None
        old_time = stamp
        complete = _complete(page)
        if i == 0:
            if kind != "first" or page.start_seen is not True or ids[0] != 1:
                return None
            old_max = ids[-1]
        elif kind == "terminal":
            if not (i == len(observations) - 1 and len(narrowing) >= 2 and complete and ids == previous):
                return None
            return TerminalTail(anchor, tuple(narrowing[:-1]), ids)
        elif kind != "forward" or page.forward_verified is not True or page.start_seen is not False:
            return None
        elif ids[-1] == old_max and _proper_suffix(previous, ids):
            if not (previous_complete and complete):
                return None
            if not narrowing:
                anchor = previous
            narrowing.append(ids)
        elif narrowing:
            # No second attempt or reset: same width, expansion, added slot,
            # return, or a different tail disqualifies the original whole chain.
            return None
        elif ids == previous:
            # Preserve the old same-ordinals refresh before narrowing starts.
            pass
        elif not ids[0] <= old_max < ids[-1] or ids[0] < previous[0]:
            return None
        else:
            old_max = ids[-1]
        previous, previous_complete = ids, complete
    return None


def certified_terminal_pages(pages, proof):
    """Match the raw witness to the *actual* retained strict coverage sequence."""
    if not isinstance(proof, TerminalTail) or not proof.forward:
        return range(0)
    index = len(pages) - len(proof.forward) - 1
    if index < 1 or pages[-1].end_seen is not True:
        return range(0)
    if _indexes(pages[index - 1]) != proof.anchor or _indexes(pages[-1]) != proof.terminal:
        return range(0)
    if tuple(_indexes(p) for p in pages[index:-1]) != proof.forward:
        return range(0)
    # Recheck shape independently of the raw witness at the pure coverage boundary.
    previous = proof.anchor
    for page, ids in zip(pages[index:-1], proof.forward, strict=True):
        if (
            not _contiguous(ids)
            or not _proper_suffix(previous, ids)
            or page.forward_verified is not True
            or page.start_seen is not False
            or page.end_seen is not False
            or not _complete(page)
        ):
            return range(0)
        previous = ids
    if not _proper_suffix(previous, proof.terminal) or not _complete(pages[-1]):
        return range(0)
    return range(index, len(pages) - 1)
