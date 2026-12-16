"""Deferred, bounded, identity-free diagnostics for the native warehouse scan."""
from collections import deque
from contextlib import suppress
import json


def note(trace, *args, **fields):
    if trace is not None:
        # Diagnostics must not influence recognition, coverage, or control flow.
        with suppress(Exception):
            trace(*args, **fields)


class CoverageTrace:
    def __init__(self, sink):
        self.sink = sink
        self.items = deque(maxlen=512)
        self.steps = {}
        self.pass_number = self.step = self.dropped = 0

    def __call__(self, name, **fields):
        if len(self.items) == self.items.maxlen:
            self.dropped += 1
        self.items.append({"pass": self.pass_number, "event": name, **fields})

    def start_pass(self, *, recover_edges):
        self.pass_number += 1
        self.step = 0
        self.steps.clear()
        self("pass_start", recover_edges=bool(recover_edges))

    def motion(self, step, direction, observation):
        self.step = step
        stamp = observation.after_captured_at
        if type(stamp) in (int, float):
            self.steps[stamp] = step
        self("motion_link", step=step, direction=direction, status=observation.status,
             dx=observation.dx, edge=observation.edge, before=len(observation.before),
             after=len(observation.after), terminal_shift=observation.terminal_shift)

    def bridge(self, event):
        slots = tuple(i for i, _ in event.cards)
        self("native_page", step=self.steps.get(event.captured_at), kind=event.kind,
             native_ordinals0=slots, absolute_indexes1=tuple(i + 1 for i in slots))

    def route(self, name, *, stamp):
        self("page_route", step=self.steps.get(stamp), decision=name)

    def coverage(self, name, *, observations, page=None, **fields):
        step = self.steps.get(observations[page - 1].captured_at) if page and page <= len(observations) else None
        self(name, page=page, step=step, **fields)

    def flush(self):
        if self.dropped:
            with suppress(Exception):
                self.sink(f"warehouse_coverage_detail {{\"event\":\"diagnostic_overflow\",\"dropped\":{self.dropped}}}")
        for fields in self.items:
            with suppress(Exception):
                self.sink("warehouse_coverage_detail " + json.dumps(fields, separators=(",", ":")))


def page_fields(ids, previous, seen, page):
    """Describe measured ordinal evidence only; never report identity or quantities."""
    overlap = tuple(i for i in ids if i in seen)
    adjacent = tuple(i for i in ids if i in previous)
    oldmax = max(seen, default=None)
    added = tuple(i for i in ids if i not in seen)
    return dict(
        absolute_indexes1=ids, previous_indexes1=previous, old_max=oldmax,
        adjacent_overlap1=adjacent, adjacent_overlap_contiguous=bool(adjacent) and
        all(b == a + 1 for a, b in zip(adjacent, adjacent[1:])),
        global_overlap1=overlap, new_indexes1=added, new_count=len(added),
        width_delta=len(ids)-len(previous), strict_suffix=0 < len(ids) < len(previous) and ids == previous[-len(ids):],
        same_tail=oldmax is not None and ids[-1] == oldmax,
        start=page.start_seen, end=page.end_seen, forward=page.forward_verified,
    )
