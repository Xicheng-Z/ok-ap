"""Offline exact-reference A/B. Only the native frame/grid source and logger are synthetic.

Use: python -B verify_preset_operation_receipts.py --app D_or_E_tree
         --reference /path/to/frozen/f673/preset_operation.py
This test has no store/click interface and writes no state.
"""
import argparse
import ast
import hashlib
import importlib
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace as N
from unittest.mock import patch

REFERENCE_HASH = "464cab3e39ee88da5e44b1430ad109f4ea3e99b8865795dcb8803fd2517355b5"
CANDIDATE_HASH = "058ed215592dfd2581f5847a3e9457c4940e3d597c9c11e28d4fb680c0fbaceb"
DIAGNOSTIC_HASH = "750ab69ca341fd9add3bad5b0e76d7afc05179ae5106e92487eb1d1e319dbc84"


def load(app, original):
    sys.path.insert(0, str(app.resolve()))
    mod = importlib.import_module("src.tasks.farm.preset_operation_receipts")
    file = Path(mod.__file__)
    assert hashlib.sha256(file.read_bytes()).hexdigest() == CANDIDATE_HASH
    assert hashlib.sha256(file.with_name("seed_store_receipt_diagnostics.py").read_bytes()).hexdigest() == DIAGNOSTIC_HASH
    text = original.read_bytes()
    assert hashlib.sha256(text).hexdigest() == REFERENCE_HASH
    lines = text.decode("utf-8").splitlines(keepends=True)
    original_body = "".join(lines[105:762])
    new_body = file.read_text("utf-8").partition("def _unique_slice")[2]
    assert ("def _unique_slice" + new_body).replace("_RECEIPT_LOGGER_NAME", "__name__") == original_body
    old_ns = mod.__dict__.copy()
    old_ns["__name__"] = "src.tasks.farm.preset_operation"
    exec(compile(original_body, str(original), "exec"), old_ns)
    return mod, old_ns["_reconcile_with_strip_retry"]


def run(mod, fn, case, fail_logger=False):
    from src.tasks.farm.warehouse_card import WarehouseCard
    from src.tasks.farm.warehouse_store_readback import OneStackObservation

    source = mod.Stack(mod.Seed(mod.QUANTITY_LABELS["wheat"], 1), 150)
    planned = mod.Stack(source.seed, 100)
    captured_source_amount = 51 if case == "bad_debit" else 50
    window = (10, 40)
    before = OneStackObservation(window, 19_000_000, (source,), (None,) * 12)
    trace = []
    log = []

    def log_fields(category):
        def record(message):
            if fail_logger:
                raise OSError("synthetic diagnostic logger unavailable")
            log.append((category, message))
        return N(info=record)

    class NativeSessionFixture:
        committed = True
        commit_tick = 20_000_000
        scope = N(binding=window)
        request = N(intent=N(refill_per_slot=True))
        reader = N(decode_confirmed=lambda frame: frame)
        task = N(sleep=lambda _: (_ for _ in ()).throw(AssertionError("unexpected task sleep")))
        latest = None
        now = 2.3
        attempts = 0

        def __init__(self):
            self.port = N(wait=self.wait)

        def wait(self, seconds):
            assert seconds == 0.28
            trace.append(("passive_wait", seconds))

        def grid(self, fence, *, frames_out, grids_out, allow_head, store_receipt_read):
            assert allow_head is True and store_receipt_read is True
            self.attempts += 1
            trace.append(("grid", fence))
            if case == "before_fence" and self.attempts == 1:
                raise mod.StoreBeforeFence("synthetic native pre-dispatch frame")
            stamps = (2.10, 2.20)
            if case == "last_frame_timeout" and self.attempts == 1:
                self.now = 9.21
            elif case == "last_frame_timeout":
                stamps = (9.61, 9.71)
                self.now = 9.8
            crop = (WarehouseCard(1000, "wheat", 1, captured_source_amount),)
            binding = tuple(list(window)) if case == "different_binding" else window
            frames_out.extend(N(stamp=t, scope=N(binding=binding), snapshot=crop) for t in stamps)
            self.latest = frames_out[-1]
            grid = (None,) * 12 if case == "no_target" else (planned,) + (None,) * 11
            grids_out.extend((grid, grid))
            return grid

        def ready(self):
            return True

        def clock(self):
            return self.now

        def verify_role(self, frame):
            return True

    mocked_ok = ModuleType("ok")
    mocked_ok.Logger = N(get_logger=log_fields)
    s = NativeSessionFixture()
    with patch.dict(sys.modules, {"ok": mocked_ok}):
        try:
            receipt, remaining, actual = fn(
                s, before, source, 100, (0, (source,), (1000,)), 20_000_000,
                allow_head=True, receipt_target=1,
            )
            result = ("receipt", receipt, remaining, actual)
        except mod.IncompleteBackpack as exc:
            result = ("unknown", type(exc).__name__, str(exc))
    return result, trace, log


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--app", type=Path, required=True)
    p.add_argument("--reference", type=Path, required=True)
    args = p.parse_args()
    new, old = load(args.app, args.reference)
    for case, expected, passes, reason in (
        ("first_pair_confirmed", "receipt", 1, None),
        ("no_target", "unknown", 1, "target_absent"),
        ("bad_debit", "unknown", 1, None),
        ("different_binding", "unknown", 1, "reason=binding"),
        ("before_fence", "receipt", 2, "reason=before_fence"),
        ("last_frame_timeout", "receipt", 2, "reason=last_frame_timeout"),
    ):
        a, b = (run(new, fn, case) for fn in (old, new._reconcile_with_strip_retry))
        assert a == b, (case, a, b)
        result, trace, log = b
        assert result[0] == expected, (case, b)
        assert len([x for x in trace if x[0] == "grid"]) == passes, (case, b)
        assert len([x for x in trace if x[0] == "passive_wait"]) == passes - 1
        if reason:
            assert any(reason in message for _, message in log), (case, b)
        if expected == "receipt":
            receipt = result[1]
            assert receipt.target_slot == 1 and receipt.item.count == 100
            assert result[2][0].count == 50
        print(case, expected, "pairs=", passes, "AB=identical")
    a = run(new, old, "no_target", fail_logger=True)
    b = run(new, new._reconcile_with_strip_retry, "no_target", fail_logger=True)
    assert a == b and b == run(new, new._reconcile_with_strip_retry, "no_target")[:2] + ([],)
    print("failure_diagnostic_sink_inert unknown pairs=1 AB=identical")
    print("7 receipt behavior/call-trace comparisons passed; no input calls exist in the fixture.")


if __name__ == "__main__":
    main()
