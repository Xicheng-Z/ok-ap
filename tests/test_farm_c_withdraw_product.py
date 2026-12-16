"""Actual Qt/withdrawal controller regression; OS, WGC, OCR and clicks are stubs.

Run directly to isolate these module doubles from other tests.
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
    import importlib.abc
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


    class Prohibit(importlib.abc.MetaPathFinder):
        def find_spec(self, fullname, *_):
            if fullname.rsplit(".", 1)[-1] in {
                "preset_operation", "warehouse_reader", "warehouse_native_apply", "warehouse_store_controls",
                "warehouse_store_dialog", "warehouse_store_sequence", "quantity_input", "warehouse_store_modal_recovery",
            }:
                raise AssertionError(f"unexpected dependency: {fullname}")


    sys.meta_path.insert(0, Prohibit())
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
    from src.tasks.farm import pending_batch_native as backend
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

        @property
        def target(self):
            return self.target_override or (*self.binding,999)

        def _bind(self, expected):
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
        def setup(self, world, *, after_read=None, repeat=False):
            tab=FarmSeedTab()
            tab.executor=world.executor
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
            self.assertIn("\u4e0d\u626b\u4ed3",action.notice.text())
            self.assertEqual(action.clear_button.text(),"\u5168\u90e8\u64a4\u56de")
            QTest.mouseClick(action.clear_button,Qt.MouseButton.LeftButton)
            if repeat:
                QTest.mouseClick(action.clear_button,Qt.MouseButton.LeftButton)
            self.assertEqual(world.trace,[])
            self.assertEqual(len(world.executor.jobs),1)
            world.executor.execute_next(action,after_release=after_read)
            return action

        def test_actual_widget_with_actual_clear_jobs(self):
            w=World()
            action=self.setup(w,repeat=True)
            self.assertEqual(w.focus_events,[])
            self.assertEqual(w.trace,["read-navigation"])
            grant=w.executor.jobs[0].owner
            self.assertEqual(grant.operation_mode,"clear")
            w.executor.execute_next(action)
            self.assertEqual(w.trace,["read-navigation","click2","click1"])
            self.assertEqual(w.captures_after_smallest,4)
            self.assertIn("12",action.status.text())
            self.assertIn("\u672c\u6b21\u786e\u8ba4\u6e05\u7a7a 2",action.status.text())
            self.assertTrue(action.clear_button.isEnabled())
            records=tuple((DATA/"farm_attempts").glob(f"seed-native-batch-{grant.operation.hex}*.attempted"))
            self.assertEqual(len(records),3)

        def test_all_twelve_clear_in_tail_order_without_any_scan(self):
            w=World(initial=(STOCK,)*12)
            action=self.setup(w)
            w.executor.execute_next(action)
            self.assertEqual(w.trace,["read-navigation",*(f"click{i}" for i in range(12,0,-1))])
            self.assertEqual(w.captures_after_smallest,4)
            self.assertIn("12",action.status.text())

        def test_stop_between_read_and_grant_never_queues_write(self):
            w=World()
            action=self.setup(w,after_read=lambda ac:QTest.mouseClick(ac.stop_button,Qt.MouseButton.LeftButton))
            self.assertEqual((w.trace,w.executor.jobs),(["read-navigation"],[]))
            self.assertIn("\u53d6\u6d88",action.status.text())

        def test_new_target_cannot_consume_read_result(self):
            w=World()
            action=self.setup(w,after_read=lambda _:setattr(w,"target_override",(*w.binding,1000)))
            self.assertEqual((w.trace,w.executor.jobs),(["read-navigation"],[]))
            self.assertIn("\u672a\u64a4\u56de",action.status.text())

        def test_expired_read_never_queues_writes(self):
            w=World()
            action=self.setup(w,after_read=lambda _:setattr(w,"ui_clock_shift",121))
            self.assertEqual((w.trace,w.executor.jobs),(["read-navigation"],[]))
            self.assertIn("\u8fc7\u671f",action.status.text())

        def test_role_can_change_while_grant_queued_but_never_click(self):
            w=World()
            action=self.setup(w,after_read=lambda _:setattr(w,"role_changed",True))
            self.assertEqual(len(w.executor.jobs),1)
            w.executor.execute_next(action)
            self.assertEqual(w.trace,["read-navigation"])
            self.assertNotIn("12 \u683c\u5df2\u6838\u5bf9",action.status.text())

        def test_empty_does_not_prompt(self):
            w=World(initial=EMPTY)
            action=self.setup(w)
            self.assertEqual(w.executor.jobs,[])
            self.assertIn("\u65e0\u9700\u64a4\u56de",action.status.text())

        def test_cancel_queued_grant_before_worker(self):
            w=World()
            action=self.setup(w)
            QTest.mouseClick(action.stop_button,Qt.MouseButton.LeftButton)
            w.executor.execute_next(action)
            self.assertEqual(w.trace,["read-navigation"])

        def test_uncertain_click_does_not_resend_or_sweep(self):
            w=World(mode="unconfirmed")
            action=self.setup(w)
            w.executor.execute_next(action)
            self.assertEqual(w.trace,["read-navigation","click2"])
            self.assertEqual(w.pair_attempt_count,3)
            self.assertIn("\u56de\u6267\u4e0d\u660e",action.status.text())

        def test_final_empty_requires_two_additional_frames(self):
            w=World(mode="final_occupied")
            action=self.setup(w)
            w.executor.execute_next(action)
            self.assertEqual(w.trace,["read-navigation","click2","click1"])
            self.assertIn("\u6700\u7ec8\u7a7a\u683c",action.status.text())
            self.assertEqual(w.captures_after_smallest,4)

        def test_role_lost_after_click_never_retry_click(self):
            w=World(mode="role_lost")
            action=self.setup(w)
            w.executor.execute_next(action)
            self.assertEqual(w.trace,["read-navigation","click2"])
            self.assertIn("\u56de\u6267\u4e0d\u660e",action.status.text())

        def test_mixed_completion_policy_refuses_before_any_callback(self):
            abort=lambda *_:self.fail("no read, scan or write callbacks before mixed-mode rejection")
            for scan, verify in ((abort,abort),(None,None),(None,True)):
                out=clear_grid_then_plan(BatchGrid((1,2),1,POPULATED,KEY),None,priority=(),
                        still_current=abort,confirm_before=abort,remove_once=abort,scan_final=scan,verify_clear=verify)
                self.assertEqual(out.status,"invalid_initial_plan")


    suite = unittest.defaultTestLoader.loadTestsFromTestCase(Product)
    run = unittest.TextTestRunner(verbosity=2).run(suite)
    temp.cleanup()
    return run.wasSuccessful()

if __name__ == "__main__":
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    raise SystemExit(not main())
