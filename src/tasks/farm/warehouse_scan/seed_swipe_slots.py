"""Stitch observed card slots using measured viewport positions, not identity alone."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Card:
    center_x: int
    key: str  # Item and star tier; duplicate keys may occupy different slots.


@dataclass(frozen=True)
class Page:
    origin: int
    cards: tuple[Card, ...]
    at_start: bool = False
    at_end: bool = False


@dataclass(frozen=True)
class Stitch:
    slots: tuple[str, ...]
    complete: bool
    reason: str


def stitch_positions(pages, *, pitch, tolerance=7):
    """Require continuous ordered slot coverage and independent edge evidence."""
    if pitch <= 0 or not 0 <= tolerance < pitch / 4:
        raise ValueError("invalid slot geometry")
    slots = []
    anchor = None
    previous_origin = None
    for page_index, page in enumerate(pages):
        if page_index == 0 and not page.at_start:
            return Stitch((), False, "start_unconfirmed")
        if not page.cards:
            if page_index == 0 and page.at_end:
                return Stitch((), True, "confirmed_empty")
            return Stitch(tuple(slots), False, "unreadable")
        if previous_origin is not None and (page.at_start or page.origin <= previous_origin):
            return Stitch(tuple(slots), False, "no_forward_motion")
        if anchor is None:
            anchor = page.origin + page.cards[0].center_x
        overlaps = 0
        additions = []
        last_slot = None
        expected_size = len(slots)
        for card in page.cards:
            relative_x = page.origin + card.center_x - anchor
            slot = round(relative_x / pitch)
            if (
                not card.key
                or slot < 0
                or abs(relative_x - slot * pitch) > tolerance
                or (last_slot is not None and slot != last_slot + 1)
            ):
                return Stitch(tuple(slots), False, "unreadable_or_missing_slot")
            if slot < len(slots):
                if slots[slot] != card.key:
                    return Stitch(tuple(slots), False, "overlap_conflict")
                overlaps += 1
            elif slot == expected_size:
                additions.append(card.key)
                expected_size += 1
            else:
                return Stitch(tuple(slots), False, "coverage_gap")
            last_slot = slot
        if page_index and not overlaps:
            return Stitch(tuple(slots), False, "no_shared_slot")
        slots.extend(additions)
        if page.at_end:
            # End evidence must correspond to the end of all observed slots.
            if last_slot != len(slots) - 1:
                return Stitch(tuple(slots), False, "inconsistent_end")
            return Stitch(tuple(slots), True, "confirmed")
        previous_origin = page.origin
    return Stitch(tuple(slots), False, "end_unconfirmed")


def shared_card_shift(before, after, direction, *, tolerance=5):
    """Confirm overlap using unique card identities, never repetitive card outlines.

    Fewer than two surviving anchors or a contradictory recognized card refuses
    the stitch. Anonymous cards can corroborate geometry, not identity.
    """
    if direction not in ("left", "right"):
        return None

    def unique(cards):
        points, repeated = {}, set()
        for c in cards:
            if not c.key or c.key == "?":
                continue
            if c.key in points:
                repeated.add(c.key)
            points[c.key] = c.center_x
        return {key: x for key, x in points.items() if key not in repeated}

    first, last = unique(before), unique(after)
    offsets = sorted(last[key] - first[key] for key in first.keys() & last.keys())
    if len(offsets) < 2 or offsets[-1] - offsets[0] > tolerance:
        return None
    dx = offsets[len(offsets) // 2]
    if (dx if direction == "right" else -dx) < 8:
        return None
    for a in before:
        for b in after:
            if (
                abs(a.center_x + dx - b.center_x) <= tolerance
                and a.key not in ("", "?")
                and b.key not in ("", "?")
                and a.key != b.key
            ):
                return None
    return dx


def known_order_warnings(identified):
    """Report contradictions in known labels; leave unknown slots untouched."""
    warnings = []
    ranks = {}
    ended = set()
    current = None
    for slot, key in sorted(identified.items()):
        if not key or ":" not in key:
            continue
        kind, star = key.rsplit(":", 1)
        if not kind or not star.isdecimal() or not 1 <= int(star) <= 5:
            continue
        rank = int(star)
        if current is not None and current != kind:
            ended.add(current)
            if kind in ended:
                warnings.append((slot, "split_kind"))
        if kind in ranks and rank < ranks[kind]:
            warnings.append((slot, "decreasing_stars"))
        ranks[kind] = rank
        current = kind
    return tuple(warnings)
