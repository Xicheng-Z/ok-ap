
"""E: exact production coordinator; D4 withdrawal boundary plus D3 modal/typing fixture."""
from pathlib import Path
from types import ModuleType, SimpleNamespace as N
from unittest.mock import patch
from uuid import uuid4
from hashlib import sha256
import argparse
import json
import os
import sys
import tempfile

p=argparse.ArgumentParser()
p.add_argument("app",type=Path)
p.add_argument("d3",type=Path)
p.add_argument("--joined",action="store_true")
p.add_argument("--candidate",action="store_true")
p.add_argument("--case",action="append")
p.add_argument("--scratch",type=Path,default=None)
args=p.parse_args()
root=args.app.resolve(strict=True)
sys.path.insert(0,str(root))
assert sha256(args.d3.read_bytes()).hexdigest()=="2f1d734949468f5f76f391f8174e02bd83cd0e511d2f9ae167c501b1fe2d0687"
scope={"__name__":"D3_shared_fixture"}
exec(compile(args.d3.read_text(encoding="utf-8").split("SCENARIOS={",1)[0],str(args.d3),"exec"),scope)
np=scope["np"]
D3=scope["GameFixture"]
# As in D4: import the real profile/task modules without an app or Win32 calls.
sys.modules["ok"].__path__=[]
feature=ModuleType("ok.feature");feature.__path__=[]
box=ModuleType("ok.feature.Box");box.Box=lambda *a:a
data=ModuleType("src.data");data.__path__=[str(root/"src/data")]
sys.modules.update({"ok.feature":feature,"ok.feature.Box":box,"src.data":data})

from src.tasks.farm import pending_batch_native as native, preset_operation as op
from src.tasks.farm import warehouse_pending as pending, pending_replacement as withdraw
from src.tasks.farm.category_plan import CategoryPreset,QUANTITY_LABELS
from src.tasks.farm.seed_categories import DEFAULT_PRIORITY,OFFICIAL_TO_PLANNER
from src.tasks.farm.seed_presets import Seed,Stack
from src.tasks.farm.warehouse_reader import WarehouseCard
from src.tasks.farm.warehouse_store_readback import OneStackObservation
from src.tasks.farm.warehouse_store_dialog import warehouse_title
from src.tasks.farm.quantity_input import default_input_binding
from src.tasks.farm.seed_coverage import IncompleteBackpack
if args.joined:
    from src.tasks.farm.pending_grid_model import PendingCell
    from src.tasks.farm.pending_withdrawal_receipts import BatchGrid
    assert PendingCell is pending.PendingCell and BatchGrid is native.BatchGrid is withdraw.BatchGrid
else:
    BatchGrid=native.BatchGrid

if args.candidate:
    from src.tasks.farm import preset_operation_fill as fill, preset_operation_occupancy as occupancy
    from src.tasks.farm import preset_operation_grant as grants, warehouse_apply_scan as apply
    RealApply = apply.ApplyScanSession
else:
    RealApply = None

role=b"R"*32
preexisting=tuple(Stack(Seed(QUANTITY_LABELS["wheat"],((i%5)+1)),30+i) for i in range(12))
kinds=tuple(QUANTITY_LABELS[k] for k in DEFAULT_PRIORITY)
assert len(kinds)==len(set(kinds))==12
unstar=frozenset(("云棉","月麻"))
items=tuple(Stack(Seed(k,0 if k in unstar else 1),150) for k in kinds)
max_name=QUANTITY_LABELS["wheat"]
autoreturned=Stack(Seed(max_name,5),1)
tail_reserve=Stack(Seed(QUANTITY_LABELS["tomato"],2),120)
tomato_reserves=tuple(Stack(Seed(QUANTITY_LABELS["tomato"],star),151-star) for star in range(2,6))
pepper_reserve=Stack(Seed(QUANTITY_LABELS["pepper"],2),120)
three_star_disabled={QUANTITY_LABELS[k] for k in ("wheat","carrot","melon","pumpkin")}
preset=CategoryPreset("isolated-12",kinds,tuple((k,100) for k in kinds),max_crops=(max_name,))
empty=(None,)*12

def icon_of(stack):
    ident=withdraw.stack_key(stack).split(":")[0]
    return next(icon for icon,key in OFFICIAL_TO_PLANNER.items() if key==ident)

class World:
    def __init__(self,case):
        self.case=case
        self.t=10.
        self.pending=preexisting
        self.stock=(
            (*items,*tomato_reserves,pepper_reserve) if case=="three_star_tail" else
            (*items,tail_reserve) if case=="tail_reserve" else items
        )
        self.trace=[]; self.removes=0; self.stores=0; self.scans=0; self.frames=0
        self.capture=object(); self.hwnd=object(); self.binding=(62,id(self.capture))
        self.interaction=N(hwnd=62,hwnd_window=self.hwnd,replace_numeric_field_text=self.type)
        self.executor=N(interaction=self.interaction,device_manager=N(hwnd_window=self.hwnd,capture_method=self.capture))
        self.active_modal=None
        self.cancelled=False
    def clock(self):return self.t
    def wait(self,d):self.t+=d
    def type(self,value):
        assert self.active_modal is not None
        return self.active_modal.digits(value)
    def apply_credit(self,source,count):
        index=self.stock.index(source)
        assert 0<count<source.count  # Every chosen case keeps a visible remainder.
        new=Stack(source.seed,source.count-count)
        self.stock=(*self.stock[:index],new,*self.stock[index+1:])
        j=self.pending.index(None)
        self.pending=(*self.pending[:j],Stack(source.seed,count),*self.pending[j+1:])
        if self.case=="non_target_arrival" and self.stores==1:
            assert self.pending[1] is None
            self.pending=(self.pending[0],autoreturned,*self.pending[2:])
            self.trace.append(["world_only_unrelated_arrival",2])

class Session:
    def __init__(self,world,task,port,request,allowed,clock):
        self.world=world; self.task=task; self.port=port
        self.request=request; self.allowed=allowed; self.clock=clock
        self.scope=N(binding=world.binding)
        self.reader=N(is_warehouse=lambda _:True,decode_confirmed=self.decode_strip,recover_local_crops=False)
        self.latest=None; self.prepared_pending=None; self.confirmed_order=None
        self.committed=False; self.commit_tick=0; self.source=None
    def ready(self):return self.allowed()
    def authorized(self):return self.allowed()
    def restore_for_read(self):return self.ready()
    def fresh(self):return self.ready()
    def verify_role(self,picture):return getattr(picture,"role",None)==role
    def take(self):
        w=self.world
        w.wait(.03);w.frames+=1
        self.latest=N(scope=self.scope,stamp=w.t,snapshot=N(role=role,stock=w.stock,pending=w.pending))
        return self.latest
    def observe_batch_pending(self,fence,frames_out=None):
        f=self.take()
        if frames_out is not None:frames_out.append(f)
        assert round(f.stamp*10_000_000)>fence
        return BatchGrid(self.scope.binding,round(f.stamp*10_000_000),self.world.pending,role)
    def grid(self,fence,*,frames_out=None,grids_out=None,**kw):
        w=self.world
        w.trace.append(["read_pair","store" if self.committed else "withdrawal"])
        for _ in range(2):
            f=self.take()
            assert round(f.stamp*10_000_000)>fence and f.scope.binding is self.scope.binding
            if frames_out is not None:frames_out.append(f)
            if grids_out is not None:grids_out.append(w.pending)
        return w.pending
    def scan_cleared_batch_stock(self,last):
        w=self.world
        assert last.pending==w.pending==empty and last.role==role
        w.scans+=1; w.trace.append(["full_inventory_scan",len(w.stock)])
        f=self.take()
        self.last_readback=OneStackObservation(self.scope.binding,round(f.stamp*10_000_000),w.stock,empty)
        return self.last_readback,role
    def locate_vacant(self,before,source,slot,**kw):
        w=self.world
        assert before.scope is self.scope.binding and before.stock==w.stock and before.pending==w.pending
        assert slot==w.pending.index(None)+1 and w.stock.count(source)==1 and not self.committed
        self.source=source;self.prepared_pending=w.pending
        self.take()
        w.trace.append(["locate",slot,source.seed.name])
        return True
    def decode_strip(self,snapshot):
        stock=snapshot.stock
        i=next(i for i,s in enumerate(stock) if s.seed==self.source.seed)
        return tuple(WarehouseCard(900+(j-i)*152,icon_of(stock[j]),stock[j].seed.stars,stock[j].count)
                     for j in range(max(0,i-3),min(len(stock),i+4)))
    def controls(self,*,locate,readback):
        sess=self
        w=self.world; item=self.source
        scope["source"]=item
        scope["title"]=warehouse_title(item.seed,lambda _:scope["catalogue"])
        class Modal(D3):
            def decode_confirmed(self,frame):
                return (WarehouseCard(900,icon_of(item),item.seed.stars,item.count),)
            def popup_cards(self,frame,panel):
                return self.decode_confirmed(frame)
            def take(self):
                f=super().take()
                w.frames+=1
                return f
            def click(self,x,y,**kw):
                answer=super().click(x,y,**kw)
                w.trace.append([kw["name"],item.seed.name,int(self.number)])
                if kw["name"]=="seed_store":
                    assert not sess.committed and sess.ready()
                    w.t=max(w.t,self.t)
                    sess.committed=True; sess.commit_tick=round(w.t*10_000_000)
                    w.stores+=1
                    if not (w.case=="store_unknown" and w.stores==3):
                        w.apply_credit(item,int(self.number))
                return answer
            def digits(self,value):
                w.trace.append(["digits",value])
                return super().digits(value)
            def press_button(self,point):
                w.trace.append(["MAX",item.seed.name])
                return super().press_button(point)
            def readback(self,fence):
                w.t=max(w.t,self.t)
                answer=readback(fence)
                if answer and w.case=="cancel_after_receipt":
                    w.cancelled=True
                return answer
        modal=Modal("integrated",100,item.seed.name==max_name and w.case not in ("saved_numeric_zero","tail_reserve","three_star_tail"))
        modal.t=w.t;modal.binding=w.binding
        modal.interaction=w.interaction;modal.executor=w.executor;modal.input_grid=self.request.intent.initial
        modal.probe=self.request.quantity_input
        assert default_input_binding(w.executor,modal.input_grid,modal.probe) is modal.probe
        modal.confirmed_x=self.reader.confirmed_x
        w.active_modal=modal
        return modal.make_controls()

if RealApply:
    class TestApplySession(Session):
        sweep = RealApply.sweep
        _cleared_for_sweep = RealApply._cleared_for_sweep
        def scan_cleared_batch_stock(self,last):
            result=RealApply.scan_cleared_batch_stock(self,last)
            self.after_sweep=0
            return result
        def ready(self):
            if self.world.case=="restore_raises_after_sweep" and hasattr(self,"after_sweep"):
                self.after_sweep+=1
                if self.after_sweep>1:
                    return False
            return super().ready()
        def restore_for_read(self):
            if self.world.case=="restore_raises_after_sweep" and getattr(self,"after_sweep",0)>1:
                self.world.trace.append(["restore_before_refill","raised"])
                raise IncompleteBackpack("synthetic lost previously bound scope")
            return super().restore_for_read()

def run(case):
    w=World(case)
    class Task:
        executor=w.executor
        find_feature=None
        sleep=staticmethod(w.wait)
        @staticmethod
        def _bind(*,expected):
            assert expected is w.binding
            w.trace.append(["bind_synthetic"])
            return N(recognize=None,wait=w.wait,client=N(world=w),capture=None,mouse=None)
    chosen=preset
    if case in ("saved_numeric_zero","tail_reserve","three_star_tail"):
        disabled=three_star_disabled if case=="three_star_tail" else {max_name}
        enabled=tuple(k for k in kinds if k not in disabled)
        chosen=CategoryPreset("zero-wheat",enabled,tuple((k,100) for k in enabled),row_order=DEFAULT_PRIORITY)
    grant_type=grants.BatchWithdrawGrant if args.candidate else native.BatchWithdrawGrant
    grant=grant_type(uuid4(),BatchGrid(w.binding,1,w.pending,role),chosen,kinds if case in ("tail_reserve","three_star_tail") else (),300.,
        operation_mode="default",allow_refill_extra=True,fill_vacancies=True,extra_limit=5,
        allow_scan_end_extra=True,refill_per_slot=True,
        **({"selection_still_current":lambda: case!="stale_before"} if args.candidate else {}))
    def dispatch(session,hit,slot,claim,**kwargs):
        assert hit.binding is w.binding and hit.grid==w.pending
        assert hit.item==w.pending[slot-1] and claim() is True
        w.removes+=1
        w.trace.append(["withdraw",slot])
        w.wait(.01)
        if not (case=="withdraw_unknown" and w.removes==3):
            w.pending=(*w.pending[:slot-1],None,*w.pending[slot:])
        return round(w.t*10_000_000)
    def construct(task,port,request,allowed,*,clock):
        return Session(w,task,port,request,allowed,clock)
    def controller(*args,**kwargs):
        return native.execute_batch_withdrawal(*args,clock=w.clock,**kwargs)
    def construct_apply(task,port,request,allowed,*,clock):
        return TestApplySession(w,task,port,request,allowed,clock)
    def simulated_collect(task,provider,**kw):
        assert kw["binding_current"]() and kw["scan_permitted"]()
        assert provider.cleared_role==role and w.pending==empty
        w.scans+=1; w.trace.append(["full_inventory_scan",len(w.stock)])
        w.wait(.03)
        w.frames+=1
        provider.synthetic_inventory=(w.binding,w.t,tuple((s.seed.name,s.seed.stars,s.count) for s in w.stock))
        provider._sealed=OneStackObservation(w.binding,round(w.t*10_000_000),w.stock,w.pending),role
        provider._inventory=provider.synthetic_inventory
    fake_proc=ModuleType("win32process"); fake_proc.GetWindowThreadProcessId=lambda hwnd:(7,8)
    from contextlib import ExitStack
    with ExitStack() as ext, tempfile.TemporaryDirectory(prefix="farm-e-journal-",dir=args.scratch) as journal, \
         patch.dict(sys.modules,{"win32process":fake_proc}), \
         patch.multiple(native,**({} if args.candidate else {"NativeSession":construct}),same_integrity=lambda pid:pid==8,
                        bridge_pending_minus=lambda *a,**k:None,minus_point=lambda *a,**k:(4,4),
                        _same_target=lambda session,image,slot,item:session.verify_role(image) and image.pending[slot-1]==item,
                        dispatch_confirmed_minus=dispatch):
        if args.candidate:
            ext.enter_context(patch.multiple(op,ApplyScanSession=construct_apply,perf_counter=w.clock))
            ext.enter_context(patch.object(fill,"NativeSession",construct))
            ext.enter_context(patch.object(occupancy,"NativeSession",construct))
            ext.enter_context(patch.object(apply,"collect_native",simulated_collect))
            ext.enter_context(patch.object(apply._ApplyScanProvider,"_checked_inventory",lambda provider,**kw:provider.synthetic_inventory))
        else:
            ext.enter_context(patch.multiple(op,NativeSession=construct,execute_batch_withdrawal=controller))
        actual=op.run_approved(Task(),grant,active=lambda:not w.cancelled,journal_dir=Path(journal))
        first_ops=w.removes,w.scans,w.stores
        again=op.run_approved(Task(),grant,active=lambda:not w.cancelled,journal_dir=Path(journal))
        if case not in ("stale_before","cancel_after_receipt"):
            assert again.status=="already_attempted" and (w.removes,w.scans,w.stores)==first_ops,(again,actual,w.trace[:20])
        markers=len(tuple(Path(journal).glob("*.attempted")))
    receipts=[(r.target_slot,r.item.seed.name,r.item.count) for r in actual.receipts]
    removed=[r.slot for r in actual.clear.returned]
    if case=="success":
        assert actual.status=="verified" and first_ops==(12,1,12) and actual.occupied==12
        assert removed==list(range(12,0,-1))
        assert receipts==[(i,k,120 if k==max_name else 100) for i,k in enumerate(kinds,1)]
        assert [x.count for x in w.stock]==[30 if x.seed.name==max_name else 50 for x in w.stock]
    elif case=="store_unknown":
        assert actual.status=="store_outcome_unknown" and first_ops==(12,1,3)
        assert len(receipts)==2
    elif case=="withdraw_unknown":
        assert actual.status=="remove_outcome_unknown" and first_ops==(3,0,0)
        assert removed==[12,11]
    if case=="non_target_arrival":
        assert first_ops==(12,1,11) and actual.occupied==12 and w.pending[1]==autoreturned and actual.extra_cleared==0,(actual,first_ops,w.trace)
        assert [j for j,_,_ in receipts]==[1,*range(3,13)],receipts
        assert removed==list(range(12,0,-1))
        assert ["locate",3,kinds[1]] in w.trace
    if case=="tail_reserve":
        assert actual.status=="verified" and first_ops==(12,1,12) and actual.occupied==12,(actual,first_ops,w.trace)
        assert [(m.source,m.amount) for m in actual.draft.reserve]==[(tail_reserve,100)]
        assert [(r.target_slot,r.item.seed,r.item.count) for r in actual.receipts][-1]==(12,tail_reserve.seed,100)
        assert w.stock[-1]==Stack(tail_reserve.seed,20) and all(r.item.seed.name!=max_name for r in actual.receipts)
        assert [n for j,n,a in receipts[:-1]]==[k for k in kinds if k!=max_name]
    if case=="three_star_tail":
        assert actual.status=="verified" and first_ops==(12,1,11) and actual.occupied==11,(actual.status,first_ops,actual.occupied)
        actual_reserve=[(m.source,m.amount) for m in actual.draft.reserve]
        assert actual_reserve==[(t,100) for t in (*tomato_reserves[:2],pepper_reserve)],actual_reserve
        assert [r.item.seed.stars for r in actual.receipts if r.item.seed.name==QUANTITY_LABELS["tomato"]]==[1,2,3]
        assert all(s in w.stock for s in tomato_reserves[2:]) and w.pending[-1] is None
    if case=="restore_raises_after_sweep":
        assert actual.status=="scope_changed" and first_ops==(12,1,0) and not receipts,(actual,first_ops,w.trace)
        assert removed==list(range(12,0,-1)) and actual.clear.new_plan is not None
        assert w.trace.count(["restore_before_refill","raised"])==1
    if case=="saved_numeric_zero":
        assert first_ops==(12,1,11) and actual.occupied==11 and not actual.skipped,(actual,first_ops,w.trace)
        assert all(name!=max_name for _,name,amount in receipts)
        assert not any(x and x.seed.name==max_name for x in w.pending)
        assert w.stock[kinds.index(max_name)].count==150
    if case=="stale_before":
        assert first_ops==(0,0,0) and not receipts and not markers and again.status=="invalid_grant", (actual,again)
    elif case=="cancel_after_receipt":
        assert actual.status=="scope_changed" and first_ops==(12,1,1) and len(receipts)==1,(actual.status,first_ops,len(receipts),again.status)
        assert again.status in ("scope_changed","invalid_grant"),again
    else:
        assert markers==w.removes+1
    return dict(case=case,status=actual.status,ops=first_ops,removed=removed,stored=receipts,frames=w.frames,
                duplicate_grant=again.status,journal_markers=markers,trace=w.trace)

for case in (args.case or ("success","store_unknown","withdraw_unknown")):
    print(json.dumps(run(case),ensure_ascii=True,sort_keys=True))
