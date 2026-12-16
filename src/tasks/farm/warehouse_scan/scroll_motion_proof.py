"""Classify captured warehouse motion without capturing frames or sending input."""
import itertools

import cv2
import numpy as np

from ..seed_swipe_card_geometry import has_trailing_gutter, verified_slot_pairs
from .scroll_geometry import LEFT_REST, STRIP
from .seed_swipe_bounds import gutter_edge_candidate, right_edge_candidate, right_edge_exposure_shift, sparse_edge_rebound
from .seed_swipe_motion import (
    SwipeFrame, chain_offsets, disambiguate_short_chain, gradient_card_shift, match_card_art,
    settle_from_sparse_reads, short_link, unanchored_home_motion, verify_late_anchor,
)
from .seed_swipe_sequence import Step, evaluate_step
from .seed_swipe_slots import shared_card_shift
from .seed_swipe_strategy import wide_home_has_progress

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
