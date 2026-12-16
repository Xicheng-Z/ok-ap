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


    class Driver:
        def __init__(self, world):
            self.world = world
            self.trace = []
            self.accept = True
            self.swap_initial = False
            self.deny_role = False
            self.flaky = False

        def prepare(self, task, initial, preset, priority, *, selection_still_current):
            self.trace.append("prepare")
            assert task.executor is self.world.executor and initial.scope is self.world.binding
            assert initial.role == KEY and len(initial.pending) == 12
            assert selection_still_current()
            if self.accept:
                claim = BatchGrid(initial.scope, initial.frame_number, initial.pending, initial.role) if self.swap_initial else initial
                return N(initial=claim, preset=preset, priority=priority, current=selection_still_current)

        def run(self, task, grant, *, active, journal_dir):
            assert active() and grant.current() and journal_dir == DATA / "e-attempts"
            assert self.world.executor.current_job.owner is grant and task.executor is self.world.executor
            self.trace.append("run")
            if self.deny_role and self.world.role_changed:
                self.trace.append("denied-role")
                return "角色已变化，未开始取放。"
            self.trace.append("fake-commit")
            if self.flaky:
                raise RuntimeError("result not confirmed")
            return N(status="simulated")

        def describe(self, result):
            self.trace.append("describe")
            assert result.status == "simulated"
            return "模拟整轮结果，不涉及真实游戏。"

    class Product(unittest.TestCase):
        def setup(self, world, *, after_read=None, repeat=False, apply=False):
            driver = world.driver = Driver(world)
            tab = world.tab = (
                FarmSeedTab(apply_driver=driver, apply_journal_dir=DATA/"e-attempts") if apply else FarmSeedTab()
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

        def test_e_apply_disabled_in_normal_tab(self):
            tab=FarmSeedTab()
            self.addCleanup(tab.close)
            self.assertIsNone(tab.withdrawal.apply_button)
            tab.withdrawal._begin_apply()
            self.assertIsNone(tab.withdrawal._job)
            self.assertIsNone(tab.withdrawal._worker)

        def test_e_single_click_two_jobs_and_shared_lock(self):
            w=World()
            ac=self.setup(w,apply=True)
            self.start_apply(w,ac)
            self.assertEqual(w.driver.trace, ["prepare"])
            self.assertEqual(w.trace, ["read-navigation"])
            self.assertEqual(len(w.executor.jobs),1)
            grant=w.executor.jobs[0].owner
            self.assertEqual(grant.preset.name, "固定预设")
            self.assertTrue(grant.current())
            w.executor.execute_next(ac)
            self.assertEqual(w.driver.trace,["prepare","run","fake-commit","describe"])
            self.assertIn("模拟整轮结果",ac.status.text())
            self.assertEqual(w.focus_events,["return"])
            self.assertTrue(w.tab.panel.isEnabled())
            self.assertTrue(ac.clear_button.isEnabled())
            self.assertEqual(w.executor.jobs,[])

        def test_e_empty_grid_transfers_for_scan_and_fill_not_a_clear_no_op(self):
            w=World(initial=EMPTY)
            ac=self.setup(w,apply=True)
            self.start_apply(w,ac)
            self.assertEqual(w.executor.jobs[0].owner.initial.pending,EMPTY)
            w.executor.execute_next(ac)
            self.assertIn("fake-commit",w.driver.trace)

        def test_e_unsaved_number_never_enqueues(self):
            w=World()
            ac=self.setup(w,apply=True)
            panel=w.tab.panel
            field=next(field for field in panel.amount_fields.values() if field.value()==100)
            field.setValue(101)
            self.assertTrue(panel._has_unsaved_preset())
            QTest.mouseClick(ac.apply_button,Qt.MouseButton.LeftButton)
            self.assertEqual((w.trace,w.executor.jobs,w.driver.trace),([],[],[]))
            self.assertIn("先保存", ac.status.text())

        def test_e_raw_invalid_text_never_enqueues_old_quantity(self):
            w=World()
            ac=self.setup(w,apply=True)
            field=next(field for field in w.tab.panel.amount_fields.values() if field.value()==100)
            field.setFocus()
            field.lineEdit().selectAll()
            QTest.keyClick(field.lineEdit(),Qt.Key.Key_Backspace)
            self.assertTrue(w.tab.panel._has_uncommitted_quantity())
            QTest.mouseClick(ac.apply_button,Qt.MouseButton.LeftButton)
            self.assertEqual((w.trace,w.executor.jobs,w.driver.trace),([],[],[]))

        def test_e_selection_canceled_during_read(self):
            w=World()
            ac=self.setup(w,apply=True)
            def changed(_):
                w.tab.panel.slot.setCurrentIndex(1)
            self.start_apply(w,ac,after_release=changed)
            self.assertEqual((w.trace,w.executor.jobs,w.driver.trace),(["read-navigation"],[],[]))
            self.assertIn("取消",ac.status.text())

        def test_e_window_change_after_read_no_prepare(self):
            w=World()
            ac=self.setup(w,apply=True)
            self.start_apply(w,ac,after_release=lambda _:setattr(w,"target_override",(*w.binding,1000)))
            self.assertEqual((w.trace,w.executor.jobs,w.driver.trace),(["read-navigation"],[],[]))

        def test_e_role_change_inside_read_prevents_prepare(self):
            w=World()
            ac=self.setup(w,apply=True)
            # Capture #1 is valid; C's second-frame role must reject a different identity.
            original=w.capture
            count=0
            def switched(device):
                nonlocal count
                count+=1
                if count==2:
                    w.role_changed=True
                return original(device)
            w.capture=switched
            self.start_apply(w,ac)
            self.assertGreaterEqual(count,2)
            self.assertEqual((w.executor.jobs,w.driver.trace),([],[]))

        def test_e_expired_read_does_not_authorize(self):
            w=World()
            ac=self.setup(w,apply=True)
            self.start_apply(w,ac,after_release=lambda _:setattr(w,"ui_clock_shift",121))
            self.assertEqual((w.executor.jobs,w.driver.trace),([],[]))

        def test_e_prepared_driver_refusal_does_not_queue(self):
            w=World()
            ac=self.setup(w,apply=True)
            w.driver.accept=False
            self.start_apply(w,ac)
            self.assertEqual((w.executor.jobs,w.driver.trace),([],["prepare"]))

        def test_e_capability_cannot_replace_original_frame_offer(self):
            w=World()
            ac=self.setup(w,apply=True)
            w.driver.swap_initial=True
            self.start_apply(w,ac)
            self.assertEqual((w.executor.jobs,w.driver.trace),([],["prepare"]))

        def test_e_read_expires_while_queued(self):
            w=World()
            ac=self.setup(w,apply=True)
            self.start_apply(w,ac)
            w.ui_clock_shift=121
            w.executor.execute_next(ac)
            self.assertEqual(w.driver.trace,["prepare"])
            self.assertIn("授权已变化", ac.status.text())

        def test_e_preset_scope_reclassified_after_queue(self):
            w=World()
            ac=self.setup(w,apply=True)
            self.start_apply(w,ac)
            with patch.object(w.tab._registered,"accounts",return_value={"another":"different"}):
                self.assertFalse(w.executor.jobs[0].owner.current())
                w.executor.execute_next(ac)
            self.assertEqual(w.driver.trace,["prepare"])
            self.assertIn("未开始取放",ac.status.text())

        def test_e_persisted_priority_changes_before_execution(self):
            w=World()
            ac=self.setup(w,apply=True)
            self.start_apply(w,ac)
            old=w.tab._local.load_priority("local-seed-presets")
            w.tab._local.save_priority("local-seed-presets",tuple(reversed(old)),expected=old)
            self.assertFalse(w.executor.jobs[0].owner.current())
            w.executor.execute_next(ac)
            self.assertEqual(w.driver.trace,["prepare"])
            self.assertIn("优先级已变化",ac.status.text())

        def test_e_cancel_queued_worker_does_not_run(self):
            w=World()
            ac=self.setup(w,apply=True)
            self.start_apply(w,ac)
            QTest.mouseClick(ac.stop_button,Qt.MouseButton.LeftButton)
            w.executor.execute_next(ac)
            self.assertEqual(w.driver.trace,["prepare"])
            self.assertIn("取消",ac.status.text())

        def test_e_rebound_executor_never_starts_grant(self):
            w=World()
            ac=self.setup(w,apply=True)
            self.start_apply(w,ac)
            w.tab.executor=World().executor
            w.executor.execute_next(ac)
            self.assertEqual(w.driver.trace,["prepare"])
            self.assertIn("窗口或授权已变化",ac.status.text())

        def test_e_role_after_offer_is_still_coordinator_authority(self):
            w=World()
            ac=self.setup(w,apply=True)
            self.start_apply(w,ac)
            w.role_changed=w.driver.deny_role=True
            w.executor.execute_next(ac)
            self.assertEqual(w.driver.trace,["prepare","run","denied-role"])
            self.assertIn("角色已变化",ac.status.text())

        def test_e_unknown_store_never_requeues(self):
            w=World()
            ac=self.setup(w,apply=True)
            w.driver.flaky=True
            self.start_apply(w,ac)
            w.executor.execute_next(ac)
            ac._settle()
            self.assertEqual(w.driver.trace,["prepare","run","fake-commit"])
            self.assertEqual(w.executor.jobs,[])
            self.assertIn("不要重复提交",ac.status.text())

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
