"""Measured viewport overlap controls stride, independently in each direction."""

import itertools
from dataclasses import dataclass


@dataclass
class OverlapController:
    width: int
    gain: float = 1.4

    def __post_init__(self):
        if self.width < 320:
            raise ValueError("seed viewport too narrow")

    def command(self):
        # Desired overlap band 25%-40%; target 1/3. Limit the first stride
        # conservatively until a measured displacement is available.
        return min(round(self.width * 0.53), max(self.baseline, round(self.width * (2 / 3) / self.gain)))

    def scanning_command(self, *, wider=False):
        # Cover more of the row while retaining about half the old page.
        # Keep the first and later strokes within a conservative safety cap.
        cap, target = (0.40, 0.50) if wider else (0.34, 0.47)
        return min(round(self.width * cap), max(self.baseline, round(self.width * target / self.gain)))

    @property
    def baseline(self):
        return round(self.width * 0.168)

    def observe(self, commanded, dx):
        if commanded > 0 and abs(dx) >= 8:
            measured = max(0.8, min(2.8, abs(dx) / commanded))
            self.gain = self.gain * 0.3 + measured * 0.7
        return max(0.0, 1 - abs(dx) / self.width)


def bounded_settle(sample, *, until, ready, close, wait, clock):
    """Two distinct consecutive readings near the landing point; never wait indefinitely."""
    last = None
    while clock() < until and ready():
        current = sample()
        if current is not None and (last is None or current[0] != last[0]):
            if last is not None and close(last[1], current[1]):
                return clock() < until and ready()
            last = current
        remaining = until - clock()
        if remaining > 0:
            wait(min(0.035, remaining))
    return False


@dataclass
class FastHome:
    remaining: int = 4

    def take_wide(self, direction, near_edge):
        if direction != "right" or near_edge or self.remaining <= 0:
            return False
        self.remaining -= 1
        return True

    def fallback(self):
        self.remaining = 0


def wide_home_has_progress(samples, *, travel, settled, changed_view):
    """Allow another bounded home sweep, never certify a slot or endpoint."""
    if settled is not True or changed_view is not True or travel < 500:
        return False
    return any(
        0 <= elapsed <= 160 and type(dx) is int and travel * 0.55 <= dx <= travel * 1.15 for elapsed, dx in samples
    )


def can_finish_forward_sampling(elapsed_ms, stamps, shift, links, shared_pairs, *, max_shift=400):
    """Fast path for a moved, stable interior page; never proves an endpoint."""
    return (
        len(elapsed_ms) == len(stamps) == 4
        and elapsed_ms[-1] >= 1300
        and elapsed_ms[-1] - elapsed_ms[0] >= 450
        and all(a < b for a, b in itertools.pairwise(elapsed_ms))
        and all(stamp is not None for stamp in stamps)
        and all(a < b for a, b in itertools.pairwise(stamps))
        and type(shift) is int
        and 100 <= max_shift <= 620
        and -max_shift <= shift <= -100
        and shared_pairs >= 4
        and tuple(links) == ((0, 0), (0, 0), (0, 0))
    )
