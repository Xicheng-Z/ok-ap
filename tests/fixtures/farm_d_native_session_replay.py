"""Actual native Store adapter tests with synthetic frames and window/input substitutes.

Use this checkout or --app. --c-git verifies the two reused C modules against
the recovered exact C Git predecessor. No real game, app launch or input.
"""

import argparse
import hashlib
from pathlib import Path
import subprocess
import sys
from types import ModuleType, SimpleNamespace as N
from unittest.mock import patch


C_REF = "0d254e428a6f8b0b14b999cf436296ba8d9b4f7e"
D3_SHA = "7e3e3dd800108265af4dfb1f2d22d2923fba8d7c42e17f57c1a1e633db8fcc84"


def stub(name, **kwargs):
    module = ModuleType(name)
    module.__dict__.update(kwargs)
    return module


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", type=Path)
    parser.add_argument("--c-git", type=Path)
    parser.add_argument("--expected-sha", default=D3_SHA)
    args = parser.parse_args()

    app = (args.app or Path(__file__).resolve().parents[2]).resolve()
    sys.path.insert(0, str(app))
    from src.tasks.farm import warehouse_process_integrity, warehouse_withdraw_session

    cgit = args.c_git
    if cgit is not None:
        for name, obj in (
            ("warehouse_process_integrity", warehouse_process_integrity),
            ("warehouse_withdraw_session", warehouse_withdraw_session),
        ):
            assert Path(obj.__file__).read_bytes() == subprocess.check_output(
                ["git", "--no-optional-locks", "-C", str(cgit), "show", C_REF + ":src/tasks/farm/" + name + ".py"]
            )

    from src.tasks.farm import warehouse_native_apply as d

    assert hashlib.sha256(Path(d.__file__).read_bytes()).hexdigest() == args.expected_sha
    assert d.same_integrity is warehouse_process_integrity.same_integrity
    assert d.WithdrawalBeforeFence is warehouse_withdraw_session.WithdrawalBeforeFence
    from src.tasks.farm import quantity_input

    class Harness:
        def __init__(self):
            self.capture = N(frame_timestamp=2.0, get_abs_cords=lambda x, y: (x + 10, y + 20))
            self.bound = (42, id(self.capture))
            self.window = object()
            self.events = []
            self.interaction = N(
                hwnd=42, hwnd_window=self.window,
                replace_numeric_field_text=lambda digits: self.events.append(("digits", digits)) or True,
            )
            self.session = s = d.NativeSession.__new__(d.NativeSession)
            s.scope = N(binding=self.bound)
            s.source = N(count=150)
            s.latest = N(stamp=2.0)
            s.clock = lambda: 2.10
            s.authorized = lambda: True
            s.committed = False
            s.reader = N()
            s.viewport = N(point=lambda x, y: (x, y), layout_for_focus=lambda layout: layout)
            s.port = N(
                binding=self.bound, current=lambda: True, client=N(foreground_handle=lambda: 42),
                front=42, recognize=lambda *args: None, wait=lambda _: None,
            )
            s.task = N(
                executor=N(
                    interaction=self.interaction,
                    device_manager=N(capture_method=self.capture, hwnd_window=self.window),
                ),
                sleep=lambda _: None, click=self.dispatch,
            )
            initial = N(scope=self.bound, role=b"R" * 32)
            s.request = N(
                role=initial.role, intent=N(initial=initial, operation_mode="default", refill_per_slot=True),
                quantity_input=quantity_input.default_input_binding(s.task.executor, initial),
            )

        def dispatch(self, *point, **kwargs):
            s = self.session
            self.events.append((kwargs["name"], s.committed, getattr(s, "commit_tick", None)))
            return False  # Backend simulated unknown; no acknowledgment.

    windows_substitutes = {
        "win32api": stub("win32api", GetAsyncKeyState=lambda _: 0),
        "win32gui": stub(
            "win32gui", ClientToScreen=lambda hwnd, p: (p[0] + 10, p[1] + 20), WindowFromPoint=lambda _: 42
        ),
        "win32process": stub("win32process", GetWindowThreadProcessId=lambda _: (1, 2)),
    }
    h = Harness()
    s = h.session
    with patch.dict(sys.modules, windows_substitutes):
        readback = lambda fence: ("synthetic readback", fence)
        assert s.controls(readback=readback).readback is readback
        try:
            s.controls()
        except TypeError:
            pass
        else:
            raise AssertionError("missing callback allowed")
        try:
            s.controls(readback=None)
        except ValueError:
            pass
        else:
            raise AssertionError("None callback allowed")
        assert not hasattr(s, "sweep") and not hasattr(s, "scan_cleared_batch_stock")
        h.capture.frame_timestamp = 1.90
        assert s.click(900, 850, name="seed_store") is False and h.events == [] and not s.committed
        h.capture.frame_timestamp = 2.00
        assert s.click(900, 850, name="seed_store") is False
        assert h.events == [("seed_store", True, 21_000_000)] and s.committed
        assert s.click(900, 850, name="seed_store") is False and len(h.events) == 1
        for caret in (None, False, True):
            h = Harness()
            with patch.object(d, "same_integrity", return_value=True), patch.object(d, "quantity_has_focus", return_value=caret):
                assert h.session._type_verified(N(quantity=1), 100) is (caret is not None)
                assert h.events == ([] if caret is None else [("digits", "100")])

    print(
        "D3 PASS: verified reused C collaborators; explicit readback/no full sweep; stale frame no dispatch; "
        "no-ack Store fenced before dispatch and cannot dispatch again; preserved None/False/True numeric behavior."
    )


if __name__ == "__main__":
    main()
