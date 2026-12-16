"""Actual Qt FarmSeedTab to actual E prepare/run_approved preflight only.

Run directly under the assembled A/B/C/D/E candidate. All hardware, base app,
executor lease, frames, role/platform and any game I/O are isolated substitutes.
No Store, sweep, mouse or keyboard is permitted in this test.
"""

def main():
    from contextlib import nullcontext
    from concurrent.futures import Future
    from functools import partial
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from threading import Event
    from time import perf_counter
    from types import ModuleType, SimpleNamespace as N
    from unittest.mock import patch
    import logging
    import os
    import sys
    import unittest

    import numpy as np
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QMessageBox, QVBoxLayout, QWidget

    tree = Path(__file__).resolve().parents[1]
    if tree.name == "overlay" and (tree.parent / "offline-boundary").is_dir():
        ROOT = tree.parent
        fixture = ROOT / "offline-boundary"
        P = tree
        B = ROOT.parent / "b-account-scope-exact-1216/overlay"
        A = ROOT.parent / "farm-a-ac1-exact-feature-files-1216"
    else:
        ROOT = tree
        fixture = tree
        P = B = A = tree
    os.chdir(fixture)
    sys.path[:0] = [str(q) for q in (P, B, A)]
    import src.tasks.farm
    src.tasks.farm.__path__[:] = list(dict.fromkeys(str(q / "src/tasks/farm") for q in (P, A, B)))
    import src.gui
    src.gui.__path__[:] = list(dict.fromkeys(str(q / "src/gui") for q in (P, B, A)))


    def module(name, **fields):
        obj = ModuleType(name)
        obj.__dict__.update(fields)
        sys.modules[name] = obj
        return obj


    class CustomTab(QWidget):
        def __init__(self):
            super().__init__()
            self.executor = None
            self.layout_ = QVBoxLayout(self)

        def add_widget(self, widget, stretch=0):
            self.layout_.addWidget(widget, stretch)


    for ns in ("ok.ui", "ok.ui.qt", "ok.ui.qt.widget", "ok.util", "ok.feature", "src.interaction"):
        module(ns, __path__=[])
    module("ok", __path__=[], Logger=N(get_logger=logging.getLogger))
    module("ok.ui.qt.widget.CustomTab", CustomTab=CustomTab)
    module("ok.util.file", ensure_dir_for_file=lambda p: Path(p).parent.mkdir(parents=True, exist_ok=True),
           get_relative_path=lambda *args: str(Path(*args)))
    module("ok.feature.Box", Box=lambda *a: a)
    module("src.data", __path__=[str(fixture/"src/data")])
    temp = TemporaryDirectory(prefix="offline-synthetic-c-", dir=ROOT)
    DATA = Path(temp.name)
    module("src.core.user_data", USER_DATA=DATA, ACCOUNT_OVERRIDES_FILE=DATA/"overrides.json")
    module("src.interaction.mouse", require_current_foreground=lambda: nullcontext())
    module("src.gui.farm_result_focus", return_to_farm_results=lambda *_, **__:None)
    module("src.tasks.farm.warehouse_process_integrity", same_integrity=lambda pid: pid==999)
    module("win32gui", ClientToScreen=lambda _,p:p, WindowFromPoint=lambda _: 222)
    module("win32api", GetAsyncKeyState=lambda _: 0)
    module("win32process", GetWindowThreadProcessId=lambda _: (1,999))
    class NavigationError(ValueError):
        pass
    def navigate(executor, token, target):
        assert executor.current_job.owner is token and target==executor.world.target
        executor.world.trace.append("read-navigation")
    module("src.tasks.farm.hut_navigation", NavigationError=NavigationError, navigate_to_warehouse=navigate)


    class Executor:
        def __init__(self, world, method):
            self.world, self.method = world, method
            self.device_manager = N(capture_method=method)
            self.exit_event = Event()
            self.current_task = self.current_job = self.exclusive_owner = None
            self.jobs = []

        def is_executor_thread(self):
            return self.current_job is not None

        def blocked_by_pause(self):
            return False

        def submit(self, fn, owner, name):
            assert self.current_job is None
            j = N(future=Future(), owner=owner, fn=fn, name=name, cancel_requested=False)
            self.jobs.append(j)
            return j

        def cancel_job(self, job):
            job.cancel_requested = True
            job.future.cancel()

        def execute_next(self, action, after_release=None):
            job = self.jobs.pop(0)
            self.current_job = job
            if not job.future.cancelled():
                try:
                    job.future.set_result(job.fn())
                except Exception as err:
                    job.future.set_exception(err)
            # A settled Future still cannot advance Qt before the worker releases its lease.
            assert action._job[1] is job
            action._settle()
            assert action._job[1] is job
            self.current_job = None
            if after_release is not None:
                after_release(action)
            action._settle()


    from src.gui.farm_seed_tab import FarmSeedTab
    from src.gui import farm_withdraw_action as action_module
    from src.gui.farm_withdraw_action import FarmWithdrawAction
    from src.tasks.farm import pending_batch_native as backend, preset_operation as operation
    from src.tasks.farm import pending_withdraw_approval as approval
    from src.tasks.farm import warehouse_pending as pending
    from src.tasks.farm import warehouse_withdraw_session as native
    from src.tasks.farm.pending_grid_model import PendingCell
    from src.tasks.farm.pending_replacement_flow import clear_grid_then_plan
    from src.tasks.farm.pending_withdrawal_receipts import BatchGrid
    from src.tasks.farm.seed_presets import Seed, Stack
    from src.tasks.farm.warehouse_pending_reader import WarehousePendingReader

    KEY=b'v'*32
    STOCK=Stack(Seed("\u5c0f\u9ea6\u7c7b",1),50)
    POPULATED=(STOCK,STOCK)+(None,)*10
    EMPTY=(None,)*12
    APP=QApplication.instance() or QApplication([])

    class World:
        def __init__(self, *, mode="ok", initial=POPULATED):
            self.mode=mode
            self.grid=list(initial)
            self.trace=[]
            self.captures_after_smallest=0
            self.pair_attempt_count=0
            self.target_override=None
            self.ui_clock_shift=0.
            self.role_changed=False
            self.focus_events=[]
            self.method=N(frame_timestamp=None,get_abs_cords=lambda x,y:(x,y))
            self.executor=Executor(self,self.method)
            self.binding=(222,id(self.method))
            self.bindings=[]
            self.hwnd_window=object()
            self.executor.device_manager.hwnd_window=self.hwnd_window
            self.executor.interaction=N(
                hwnd=self.binding[0], hwnd_window=self.hwnd_window, replace_numeric_field_text=self.forbid_digits
            )

        def forbid_digits(self, value):
            self.trace.append("unexpected-digits")
            raise AssertionError("preflight must not type")

        @property
        def target(self):
            return self.target_override or (*self.binding,999)

        def _bind(self, expected):
            self.bindings.append((self.executor.current_job.name,expected))
            if expected!=self.binding:
                raise ValueError("binding changed")
            return N(binding=self.binding,current=lambda:self.executor.is_executor_thread(),
                     client=N(foreground_handle=lambda:self.binding[0]),front=self.binding[0],
                     recognize=lambda _:(),capture=self.capture,wait=self.sleep,
                     mouse=N(require_pointer_target=lambda *_:None,run_at_window_pos=lambda hwnd,fn,*_a,**_kw:fn()))

        def capture(self,device):
            assert device is self.executor.device_manager
            pic=np.zeros((1080,1920,3),np.uint8)
            for i,row in enumerate(self.grid):
                pic[100,i,0]=int(row is not None)
            if "click1" in self.trace:
                self.captures_after_smallest+=1
                if self.captures_after_smallest>=3 and self.mode=="final_occupied":
                    pic[100,0,0]=1
            if self.role_changed or (any(x.startswith("click") for x in self.trace) and self.mode=="role_lost"):
                pic[0,0,0]=1
            self.method.frame_timestamp=perf_counter()
            return pic,self.method.frame_timestamp

        def sleep(self,_):
            pass

        def find_feature(self,_key,*,box,frame,threshold):
            a,b,w,h=box
            return [N(center=lambda:(a+w//2,b+h//2))]

        def click(self,x,y,**kwargs):
            assert kwargs["name"]=="seed_batch_unload_once"
            expected=[pending.minus_center(x0,y0) for x0,y0 in pending.CENTERS]
            slot=expected.index((x,y))+1
            assert self.grid[slot-1] is not None
            self.trace.append("click"+str(slot))
            if self.mode!="unconfirmed":
                self.grid[slot-1]=None
            return True

        def make_worker(self,executor):
            assert executor is self.executor
            return N(executor=executor,exit_after_task=False,config={},ocr=lambda *_a,**_kw:(),
                     find_feature=self.find_feature,click=self.click,sleep=self.sleep,_bind=self._bind)


    def parse_grid(image, *_, only_slot=None, **_kw):
        return tuple(PendingCell(i,STOCK if image[100,i-1,0] else None)
                     for i in ([only_slot] if only_slot else range(1,13)))


    class Product(unittest.TestCase):
        def setup(self, world, *, after_read=None, repeat=False, apply=False):
            driver = world.driver = operation.PresetApplyDriver()
            tab = world.tab = (
                FarmSeedTab(apply_driver=driver, apply_journal_dir=DATA/f"e-attempts-{id(world)}")
                if apply else FarmSeedTab()
            )
            tab.executor=world.executor
            if apply:
                from src.tasks.farm.category_plan import CategoryPreset, QUANTITY_LABELS
                from src.tasks.farm.seed_categories import DEFAULT_PRIORITY

                crop = QUANTITY_LABELS[DEFAULT_PRIORITY[0]]
                saved = CategoryPreset("固定预设", (crop,), ((crop, 100),))
                prior = tab._local.load("local-seed-presets").presets[0]
                tab._local.save_slot("local-seed-presets", 1, saved, expected=prior)
            tab.show()
            self.addCleanup(tab.close)
            action=tab.withdrawal
            def role(pic,_):
                return KEY if not pic[0,0,0] else b'z'*32
            def running_pairs(func, *a, **kw):
                world.pair_attempt_count+=1
                return func(*a,**kw)
            for patcher in (
                patch.object(FarmWithdrawAction,"_new_task",staticmethod(world.make_worker)),
                patch.object(FarmWithdrawAction,"_target",staticmethod(lambda ex: ex.world.target)),
                patch.object(action_module,"perf_counter",side_effect=lambda:perf_counter()+world.ui_clock_shift),
                patch.object(action_module,"_return_focus",side_effect=lambda *_:world.focus_events.append("return")),
                patch.object(backend,"same_integrity",return_value=False),
                patch.object(operation,"fill_cleared",side_effect=AssertionError("preflight must not fill")) ,
                *(patch.object(QMessageBox,name,side_effect=AssertionError("No modal in farm withdrawal"))
                  for name in ("question","information","warning","critical","exec","open")),
                patch.object(approval,"read_role",role),patch.object(native,"read_role",role),
                patch.object(pending,"read_visible_pending",parse_grid),
                patch.object(WarehousePendingReader,"is_warehouse",return_value=True),
                patch.object(WarehousePendingReader,"decode_confirmed",side_effect=AssertionError("no inventory scan")),
                patch.object(backend,"_read_removed_tail",wraps=backend._read_removed_tail),
                patch.object(native.WithdrawalSession,"grid",autospec=True,side_effect=partial(running_pairs,native.WithdrawalSession.grid)),
            ):
                patcher.start()
                self.addCleanup(patcher.stop)
            self.assertIn("不扫仓",action.notice.text())
            self.assertEqual(action.clear_button.text(),"全部撤回")
            if not apply:
                self.assertIsNone(action.apply_button)
                button = action.clear_button
            else:
                self.assertEqual(action.apply_button.text(), "按预设开始")
                return action
            QTest.mouseClick(button,Qt.MouseButton.LeftButton)
            if repeat:
                QTest.mouseClick(button,Qt.MouseButton.LeftButton)
            self.assertEqual(world.trace,[])
            self.assertEqual(len(world.executor.jobs),1)
            world.executor.execute_next(action,after_release=after_read)
            return action

        def start_apply(self, w, action, *, after_release=None):
            QTest.mouseClick(action.apply_button, Qt.MouseButton.LeftButton)
            QTest.mouseClick(action.apply_button, Qt.MouseButton.LeftButton)
            QTest.mouseClick(action.clear_button, Qt.MouseButton.LeftButton)
            self.assertEqual(len(w.executor.jobs), 1)
            self.assertFalse(w.tab.panel.isEnabled())
            w.executor.execute_next(action, after_release=after_release)

        def assert_no_changes(self,w,action,binds):
            self.assertEqual(w.trace,["read-navigation"])
            self.assertEqual(len(w.bindings),binds)
            self.assertEqual(tuple(w.grid),POPULATED)
            self.assertEqual(w.executor.jobs,[])
            self.assertEqual(list(action._apply.journal_dir.glob("*.attempted")),[])
            self.assertTrue(action.clear_button.isEnabled())
            self.assertEqual(w.focus_events,["return"])

        def test_actual_preset_click_passes_exact_offer_into_real_coordinator_and_second_c_lease(self):
            w=World()
            ac=self.setup(w,apply=True)
            with patch.object(operation,"run_approved",wraps=operation.run_approved) as real:
                self.start_apply(w,ac)
                self.assertEqual(len(w.bindings),1)
                self.assertEqual(len(w.executor.jobs),1)
                self.assertEqual(real.call_count,0)
                job=w.executor.jobs[0]
                captured=job.owner
                self.assertIsInstance(captured,operation.BatchWithdrawGrant)
                self.assertIs(captured.initial.scope,w.binding)
                self.assertEqual(captured.initial.pending,POPULATED)
                self.assertEqual(captured.initial.role,KEY)
                self.assertEqual(captured.preset.name,"固定预设")
                self.assertEqual(captured.preset.resolve_demand(),{captured.preset.kinds[0]:100})
                self.assertTrue(captured.selection_still_current())
                self.assertEqual(captured.priority,w.tab._local.load_for_preview("local-seed-presets")[1])
                self.assertEqual(captured.operation_mode,"default")
                w.executor.execute_next(ac)
            real.assert_called_once()
            self.assertIs(real.call_args.args[1],captured)
            self.assertEqual(job.future.result().status,"preflight_unverified")
            self.assertIs(w.bindings[1][1],captured.initial.scope)
            self.assert_no_changes(w,ac,binds=2)

        def test_missing_numeric_capability_in_real_prepare_never_queues_second_job(self):
            w=World()
            ac=self.setup(w,apply=True)
            del w.executor.interaction.replace_numeric_field_text
            with patch.object(operation,"default_input_binding",wraps=operation.default_input_binding) as real_input, \
                 patch.object(operation,"run_approved",wraps=operation.run_approved) as real:
                self.start_apply(w,ac)
            real_input.assert_called_once()
            real.assert_not_called()
            self.assertIn("未开始取放",ac.status.text())
            self.assert_no_changes(w,ac,binds=1)

        def test_numeric_capability_rechecked_in_run_before_withdraw(self):
            w=World()
            ac=self.setup(w,apply=True)
            with patch.object(operation,"run_approved",wraps=operation.run_approved) as real:
                self.start_apply(w,ac)
                job=w.executor.jobs[0]
                w.executor.interaction.hwnd_window=object()
                w.executor.execute_next(ac)
            real.assert_called_once()
            self.assertEqual(job.future.result().status,"replacement_quantity_unverified")
            self.assert_no_changes(w,ac,binds=1)

        def test_coordinator_checks_live_owner_callback_at_entry_after_ui_gate(self):
            w=World()
            ac=self.setup(w,apply=True)
            actual=operation.run_approved
            seen=[]
            def trace_live(task,grant,*,active,journal_dir):
                seen.extend((active(),task.executor.current_job.owner is grant))
                task.executor.current_job.cancel_requested=True
                seen.append(active())
                return actual(task,grant,active=active,journal_dir=journal_dir)
            with patch.object(operation,"run_approved",side_effect=trace_live) as instrument:
                self.start_apply(w,ac)
                job=w.executor.jobs[0]
                w.executor.execute_next(ac)
            instrument.assert_called_once()
            self.assertEqual(seen,[True,True,False])
            self.assertEqual(job.future.result().status,"invalid_grant")
            self.assert_no_changes(w,ac,binds=1)

        def test_journal_host_must_precreate_isolated_dir_then_exact_claim_is_one_use(self):
            w=World()
            ac=self.setup(w,apply=True)
            self.start_apply(w,ac)
            grant=w.executor.jobs[0].owner
            with patch.object(operation,"run_approved",wraps=operation.run_approved) as real:
                QTest.mouseClick(ac.stop_button,Qt.MouseButton.LeftButton)
                w.executor.execute_next(ac)
            real.assert_not_called()
            directory=ac._apply.journal_dir / "synthetic-one-use-check"
            with self.assertRaises(FileNotFoundError):
                operation._claim(directory,grant)
            directory.mkdir(parents=True)
            self.assertTrue(operation._claim(directory,grant))
            self.assertFalse(operation._claim(directory,grant))
            self.assertEqual(len(tuple(directory.glob("*.attempted"))),1)
            self.assert_no_changes(w,ac,binds=1)

        def test_persisted_priority_mutation_after_real_prepare_prevents_run(self):
            w=World()
            ac=self.setup(w,apply=True)
            with patch.object(operation,"run_approved",wraps=operation.run_approved) as real:
                self.start_apply(w,ac)
                old=w.tab._local.load_priority("local-seed-presets")
                w.tab._local.save_priority("local-seed-presets",tuple(reversed(old)),expected=old)
                self.assertFalse(w.executor.jobs[0].owner.selection_still_current())
                w.executor.execute_next(ac)
            real.assert_not_called()
            self.assertIn("优先级已变化",ac.status.text())
            self.assert_no_changes(w,ac,binds=1)


        def test_absent_isolated_journal_created_then_real_c_claim_succeeds_once(self):
            w=World()
            ac=self.setup(w,apply=True)
            from src.tasks.farm.seed_coverage import IncompleteBackpack

            class DenyGameAfterClaim:
                def __init__(self, task, port, request, permitted, *, clock):
                    assert task.executor is w.executor and request.intent is w.executor.current_job.owner
                    self.permitted=permitted
                    self.scope=N(binding=port.binding)

                def ready(self):
                    return self.permitted()

                def take(self):
                    raise IncompleteBackpack("synthetic unreadable frame")

                def observe_batch_pending(self,*_a,**_kw):
                    raise IncompleteBackpack("synthetic unreadable frame")

            with patch.object(backend,"same_integrity",return_value=True), \
                 patch.object(operation,"ApplyScanSession",new=DenyGameAfterClaim), \
                 patch.object(backend,"_claim",wraps=backend._claim) as claim, \
                 patch.object(backend,"dispatch_confirmed_minus",side_effect=AssertionError("no game input")) as native_click:
                self.start_apply(w,ac)
                self.assertFalse(ac._apply.journal_dir.exists())
                job=w.executor.jobs[0]
                w.executor.execute_next(ac)
            self.assertEqual(job.future.result().status,"preflight_unverified")
            self.assertEqual(job.future.result().clear.attempts,3)
            claim.assert_called_once_with(ac._apply.journal_dir,job.owner)
            native_click.assert_not_called()
            self.assertEqual([p.name for p in ac._apply.journal_dir.glob("*.attempted")],
                             [f"seed-native-batch-{job.owner.operation.hex}-batch.attempted"])
            self.assertEqual(w.trace,["read-navigation"])
            self.assertEqual(len(w.bindings),2)
            self.assertEqual(tuple(w.grid),POPULATED)
            self.assertEqual(w.executor.jobs,[])

    suite = unittest.defaultTestLoader.loadTestsFromTestCase(Product)
    run = unittest.TextTestRunner(verbosity=2).run(suite)
    temp.cleanup()
    return run.wasSuccessful()

if __name__ == "__main__":
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    raise SystemExit(not main())
