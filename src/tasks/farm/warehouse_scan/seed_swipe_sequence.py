"""Bounded read-only drag diagnostic. It does not claim inventory completeness."""

from dataclasses import dataclass

from .seed_swipe_motion import classify_swipe


@dataclass(frozen=True)
class Step:
    status: str
    dx: int | None = None


def evaluate_step(frames, width):
    status = classify_swipe(frames)
    if status != "settled":
        return Step(status)
    dx = frames[-1].dx
    if dx is None or not 8 <= -dx <= width // 2:
        return Step("insufficient_overlap", dx)
    return Step("verified", dx)


def verify_sequence(attempt, limit=3):
    """Stop before further input whenever a movement cannot be verified."""
    if not 1 <= limit <= 3:
        raise ValueError("Diagnostic limit must be between one and three")
    result = []
    for index in range(1, limit + 1):
        step = attempt(index)
        result.append(step)
        if step.status != "verified":
            break
    return tuple(result)
