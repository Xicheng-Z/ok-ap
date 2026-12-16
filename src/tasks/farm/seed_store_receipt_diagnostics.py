"""Failure-only local receipt fields; never capture, authorize, or retry."""
import json
from math import isfinite


def _source_slots(row, planned):
    return tuple(
        (i, stack.count, stack.count - planned.count)
        for i, stack in enumerate(row, 1)
        if stack is not None and stack.seed == planned.seed
    )


def _head(row):
    return next(((i, stack) for i, stack in enumerate(row, 1) if stack is not None), (None, None))


def _head_change(before, after):
    a, old = _head(before)
    b, new = _head(after)
    if old is None or new is None:
        kind = "unchanged_empty" if old is new else "appeared" if old is None else "disappeared"
    elif old.seed == new.seed:
        kind = "same_identity"
    elif old.seed.name == new.seed.name:
        kind = "different_grade"
    else:
        kind = "different_crop"
    return (a, b, kind, new.count - old.count if kind == "same_identity" else None)


def _pair_changes(first, last):
    if len(first) != len(last):
        return None
    out = {"occupied1": [], "vacated1": [], "identity_changed1": [], "count_changed1": []}
    for i, (a, b) in enumerate(zip(first, last, strict=True), 1):
        if a == b:
            continue
        code = (
            "occupied1" if a is None
            else "vacated1" if b is None
            else "identity_changed1" if a.seed != b.seed
            else "count_changed1"
        )
        out[code].append(i)
    return out


def _frame_deltas(frames, fence):
    values = []
    for frame in frames[:2]:
        value = frame.stamp
        if type(value) not in (int, float) or not isfinite(value):
            values.append((None, None))
        else:
            tick = round(value * 10_000_000)
            values.append((tick > fence, round((tick - fence) / 10_000_000, 3)))
    return values


def emit_pending_failure(logger_name, *, reason, before, planned, frames, fence,
                         grids, actual, effective, projected, latest_tick, target=None, failed_pair=None):
    """Use only the values captured by the existing checks. Logging failure is inert."""
    try:
        from ok import Logger

        raw = tuple(grids)
        first, last = raw if len(raw) == 2 else ((), actual)
        present = before if not first else first
        payload = {
            "reason": reason,
            "expected_first_vacancy": next((i for i, stack in enumerate(before, 1) if stack is None), None),
            "precommit_target_witness": target if type(target) is int and 1 <= target <= len(before) else None,
            "expected_quantity": planned.count,
            "candidate_slot_quantity_delta": {
                "before": _source_slots(before, planned),
                "first": _source_slots(first, planned) if first else None,
                "last": _source_slots(last, planned),
                "effective": _source_slots(effective, planned),
            },
            "frames_after_fence_and_relative_seconds": _frame_deltas(frames, fence),
            "latest_after_fence_and_relative_seconds": (latest_tick > fence, round((latest_tick-fence)/10_000_000, 3)),
            "frame_gap_s": round(frames[1].stamp - frames[0].stamp, 3) if len(frames) == 2 else None,
            "raw_grid_count": len(raw),
            "quantity_projection": projected is True,
            "failed_pair": failed_pair,
            "head_before_to_first": _head_change(before, first) if first else None,
            "head_first_to_last": _head_change(first, last) if first else None,
            "head_before_to_last": _head_change(before, last),
            "grid_changes_relative_to": "first" if first else "before",
            "grid_changes1": _pair_changes(present, last),
            "grid_changes_before_to_first1": _pair_changes(before, first) if first else None,
            "grid_changes_before_to_last1": _pair_changes(before, last),
        }
        Logger.get_logger(logger_name).info(
            "warehouse_apply_receipt_pending_detail " + json.dumps(payload, separators=(",", ":"))
        )
    except Exception:
        pass
