"""Real E session/provider/coverage pipeline with no Windows, app, or real IO."""
from contextlib import ExitStack
import importlib
from pathlib import Path
from sys import argv, path, modules
import types
import unittest
from unittest.mock import patch

import numpy as np

overlay = Path(argv.pop(1)).resolve(strict=True)
base = Path(argv.pop(1)).resolve(strict=True)
path.insert(0, str(base))
import src.tasks.farm
src.tasks.farm.__path__.insert(0, str(overlay / "src/tasks/farm"))
import src.tasks.farm.warehouse_scan
src.tasks.farm.warehouse_scan.__path__.insert(0, str(overlay / "src/tasks/farm/warehouse_scan"))

from src.tasks.farm import warehouse_native_apply as native
from src.tasks.farm import warehouse_pending as pending
from src.tasks.farm import warehouse_role as role
from src.tasks.farm.pending_withdrawal_receipts import BatchGrid
from src.tasks.farm.seed_coverage import IncompleteBackpack
from src.tasks.farm.seed_presets import Seed, Stack
from src.tasks.farm.warehouse_apply_scan import ApplyScanSession
from src.tasks.farm.warehouse_card import WarehouseCard
from src.tasks.farm.warehouse_scan import native_collect
from src.tasks.farm.warehouse_scan.apply_provider import _ApplyScanProvider
from src.tasks.farm.warehouse_scan.preview_provider import WarehousePreviewProvider
from src.tasks.farm.warehouse_scan.reader_bridge import PageRead
from src.tasks.farm.warehouse_scan.seed_swipe_scan import Observation
from src.tasks.farm.warehouse_store_readback import OneStackObservation
from src.tasks.farm.warehouse_withdraw_session import WithdrawalSession

N=types.SimpleNamespace
ROLE=b"A"*32
STALE_ROLE=b"B"*32
EMPTY=(None,)*12
ARRIVAL=Stack(Seed("狼椒种子",5),1)
DATA=np.ones((1080,1920,3),dtype=np.uint8)


def no_action(*a,**kw):
    raise AssertionError("No Store, mouse, activation or capture outside fixture")


def read_role(frame, recognize):
    return ROLE if frame[0,0,1]==1 else STALE_ROLE


class Clock:
    tick=100.0
    def now(self): return self.tick
    def wait(self, seconds): self.tick+=seconds


class Reader:
    resampled_badges=False
    recover_local_crops=False
    def __init__(self, temp, ocr, recog, *, confirm_role=None):
        self.confirm_role=confirm_role
    def is_warehouse(self, frame):
        return self.confirm_role is None or self.confirm_role(frame) is True
    def decode_confirmed(self, frame, **kwargs):
        return (WarehouseCard(356,"pepper",1,int(frame[0,0,0])),
                WarehouseCard(513,"corn",2,23))


class Movement:
    def __init__(self, **kwargs):
        self.reader=kwargs["reader"]
        self.claim_forward_probe=None
        self.left_home_measurement=None
    def __call__(self, index, direction, capture):
        frames_used.append((index,direction,bool(self.claim_forward_probe)))
        if index not in (1,2) or direction not in ("right","left"):
            raise AssertionError("Unexpected rescan")
        snap=capture()
        row=tuple(PageRead.key(c) for c in self.reader.decode_confirmed(snap.snapshot))
        assert row==("pepper:1","corn:2")
        return Observation("returned",None,(),(),"start" if index==1 else "end"),snap


def cells(frame, *args, **kwargs):
    mark=frame[0,0,2]
    if mark==2:
        return tuple(pending.PendingCell(i,None) for i in range(1,12))
    return tuple(pending.PendingCell(i,ARRIVAL if mark==3 and i==1 else None) for i in range(1,13))


frames_used=[]
CLEAN=(9,1,0)
R=(9,1,3)


class Case:
    def __init__(self, *, rest=(CLEAN,CLEAN), page_role=1, allow_arrival=False, cancel_at=None,
                 same_clock_at=None):
        self.finish=[]
        self.live=True
        self.read=0
        self.last_stamp=None
        self.clock=Clock()
        self.sequence=iter((CLEAN,CLEAN,(9,page_role,0),CLEAN,*rest))
        self.cancel_at=cancel_at
        self.same_clock_at=same_clock_at
        self.window=N(hwnd=45,top_hwnd=45,pos_valid=True)
        self.method=N(hwnd_window=self.window)
        self.binding=(45,id(self.method))
        self.client=N(is_window=lambda x:x==45,is_minimized=lambda x:False,
                      client_size=lambda x:(1920,1080),foreground_handle=lambda:45)
        self.device=N(hwnd_window=self.window,capture_method=self.method)
        self.task=N(ocr=no_action,move=no_action,sleep=self.clock.wait,click=no_action,
                    executor=N(device_manager=self.device))
        self.port=N(client=self.client,capture=self.capture,mouse=N(smooth_drag=no_action,
                    click_down=no_action,click_up=no_action),recognize=no_action,front=45,binding=self.binding,
                    current=lambda:self.live,wait=self.clock.wait)
        self.request=N(intent=N(scope=self.binding,operation_mode="default",allow_scan_end_extra=allow_arrival),role=ROLE)
        self.grant=BatchGrid(self.binding,990_000_000,EMPTY,ROLE)

    def capture(self, device):
        if device is not self.device: raise AssertionError("wrong device")
        n=next(self.sequence)
        self.read+=1
        image=DATA.copy()
        image[0,0]=n
        self.clock.wait(.12)
        if self.cancel_at==self.read: self.live=False
        if self.same_clock_at==self.read: return image,self.last_stamp
        self.last_stamp=self.clock.now()
        return image,self.last_stamp

    def run(self, *, on_arrivals=None, last=None):
        frames_used.clear()
        log=N(info=lambda *_:None)
        ok=types.ModuleType("ok")
        ok.Logger=N(get_logger=lambda _:log)
        with ExitStack() as s:
            for module,values in (
                (native, {"WarehouseReader":Reader,"read_role":read_role}),
                (native_collect, {"HorizontalScroll":Movement,"read_role":read_role,"perf_counter":self.clock.now}),
                (role, {"read_role":read_role}),
                (pending, {"read_visible_pending":cells}),
                (importlib.import_module("src.tasks.farm.warehouse_reader"),{"WarehouseReader":Reader}),
            ):
                s.enter_context(patch.multiple(module,**values))
            s.enter_context(patch.dict(modules,{"ok":ok}))
            q=ApplyScanSession(self.task,self.port,self.request,lambda:self.live,clock=self.clock.now)
            if on_arrivals is not None: q.on_scan_arrivals=on_arrivals
            self.session=q
            return q.scan_cleared_batch_stock(self.grant if last is None else last)


class SweepProofTests(unittest.TestCase):
    def test_verified_after_clear_full_scan_and_two_new_frames(self):
        c=Case()
        result,binding_role=c.run()
        self.assertEqual((result.scope,result.pending,binding_role),(c.binding,EMPTY,ROLE))
        self.assertEqual([(x.seed.name,x.count) for x in result.stock],[("狼椒种子",9),("玉米类",23)])
        self.assertGreater(result.frame_number,c.grant.frame_number)
        self.assertEqual(c.read,6)
        self.assertEqual(frames_used,[(1,"right",True),(2,"left",True)])
        self.assertIs(c.session.observe_batch_pending.__func__,WithdrawalSession.observe_batch_pending)

    def test_confirmed_single_unread_empty_marker_passively_reread(self):
        c=Case(rest=((9,1,2),CLEAN,CLEAN,CLEAN))
        result,_=c.run()
        self.assertEqual(result.pending,EMPTY)
        self.assertEqual((c.read,len(frames_used)),(8,2)) # never jumps or restarts scanner

    def test_cancel_mid_pair_never_seals(self):
        c=Case(cancel_at=6)
        with self.assertRaises(IncompleteBackpack): c.run()
        self.assertIsNone(c.session.last_readback)

    def test_incompatible_role_refuses_and_never_seals(self):
        for opts in ({"page_role":2},{"rest":(CLEAN,(9,2,0))}):
            c=Case(**opts)
            with self.assertRaises(IncompleteBackpack): c.run()
            self.assertIsNone(c.session.last_readback)

    def test_duplicate_native_stamp_refuses(self):
        c=Case(same_clock_at=6)
        with self.assertRaises(IncompleteBackpack): c.run()
        self.assertIsNone(c.session.last_readback)

    def test_never_scans_after_occupied_grid(self):
        c=Case()
        c.sequence=iter((R,R))
        with self.assertRaises(IncompleteBackpack): c.run()
        self.assertEqual(frames_used,[])
        self.assertIsNone(c.session.last_readback)

    def test_arrival_requires_explicit_grant_and_preserved_stock(self):
        called=[]
        def arrival(s, baseline):
            called.append((s,baseline))
            return OneStackObservation(baseline.scope,baseline.frame_number+1,baseline.stock,EMPTY)
        c=Case(rest=(R,R))
        with self.assertRaises(IncompleteBackpack): c.run(on_arrivals=arrival)
        self.assertEqual(called,[])
        drift=Case(rest=(R,(10,1,3)),allow_arrival=True)
        with self.assertRaises(IncompleteBackpack): drift.run(on_arrivals=arrival)
        self.assertEqual(called,[])
        allowed=Case(rest=(R,R),allow_arrival=True)
        clear,_=allowed.run(on_arrivals=arrival)
        self.assertEqual(clear.pending,EMPTY)
        self.assertIs(called[0][0],allowed.session)
        self.assertEqual(called[0][1].pending[0],ARRIVAL)
        self.assertEqual(len(frames_used),2)

    def test_arrival_callback_cannot_rewrite_inventory(self):
        c=Case(rest=(R,R),allow_arrival=True)
        def mutate(s, b):
            return OneStackObservation(b.scope,b.frame_number+1,b.stock[1:],EMPTY)
        with self.assertRaises(IncompleteBackpack): c.run(on_arrivals=mutate)
        self.assertIsNone(c.session.last_readback)

    def test_scoped_seal_expires_and_cannot_be_used_after_cancellation(self):
        import src.tasks.farm.warehouse_apply_scan as host
        for change in ("expire","cancel"):
            saved=[]
            def provider(*a,**kw):
                q=_ApplyScanProvider(*a,**kw)
                saved.append(q)
                return q
            c=Case()
            with patch.object(host,"_ApplyScanProvider",provider):
                baseline,r=c.run()
            self.assertEqual(saved[0].sealed_snapshot()[1:],(baseline,r))
            if change=="expire": c.clock.wait(30.1)
            else: saved[0].invalidate()
            with self.assertRaises(IncompleteBackpack): saved[0].sealed_snapshot()

    def test_public_display_uses_original_closed_readonly_path(self):
        c=Case()
        c.sequence=iter((CLEAN,CLEAN))
        view=WarehousePreviewProvider(clock=c.clock.now)
        with patch.multiple(native_collect,HorizontalScroll=Movement,WarehousePageReader=Reader,
                            perf_counter=c.clock.now,read_role=read_role), patch.object(role,"read_role",read_role):
            result=native_collect.collect_native(
                c.task,view,recognize_digits=no_action,client=c.client,capture_timed=c.capture,
                input_layer=c.port.mouse,binding_current=lambda:c.live,confirm_role=None,
                wait=c.clock.wait,scan_permitted=lambda:c.live,presentation_current=lambda:c.live,
                recover_edges=True,
            )
        self.assertEqual(result.confirmed_slots,2)
        self.assertEqual(view.display_rows(),(("pepper",1,9),("corn",2,23)))
        self.assertFalse(hasattr(view,"sealed_snapshot"))
        self.assertEqual(c.read,2)

    def test_display_provider_does_not_seal_and_apply_provider_does_not_display(self):
        view=WarehousePreviewProvider()
        self.assertFalse(hasattr(view,"sealed_snapshot"))
        options=dict(current_scope=no_action,capture_timed=no_action,reader=None,scroll_attempt=no_action)
        with self.assertRaises(IncompleteBackpack):
            view.collect(None,pending_pair=no_action,presentation_scope=no_action,**options)
        job=_ApplyScanProvider(ROLE,post_clear=True)
        self.assertFalse(hasattr(job,"display_rows"))
        with self.assertRaises(IncompleteBackpack):
            job.collect(None,pending_pair=no_action,presentation_scope=no_action,role_result=lambda:ROLE,**options)
        with self.assertRaises(IncompleteBackpack): job.sealed_snapshot()


if __name__=="__main__": unittest.main(verbosity=2)
