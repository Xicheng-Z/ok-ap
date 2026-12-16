"""Execute original warehouse controls with synthetic visual/input substitutes."""
import ast
import inspect
import json
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock
import sys

import numpy as np

from src.tasks.farm import quantity_input as qi, warehouse_pending as pg, warehouse_store_dialog as dialog
from src.tasks.farm.category_plan import QUANTITY_LABELS
from src.tasks.farm.seed_presets import Seed, Stack
from src.tasks.farm.warehouse_reader import WarehouseCard
from src.tasks.farm.warehouse_store_controls import WarehouseStoreControls
from src.tasks.farm.warehouse_store_readback import OneStackObservation, receipt_from_readback
from src.tasks.farm.warehouse_store_sequence import checked_store

ok=ModuleType("ok")
ok.Logger=SimpleNamespace(get_logger=lambda n:Mock())
sys.modules["ok"]=ok

store_text=next(n.value for n in ast.walk(ast.parse(inspect.getsource(dialog.read_control_dialog)))
                if isinstance(n,ast.Constant) and isinstance(n.value,str) and len(n.value)==2 and
                n.value in {k.value for k in ast.walk(ast.parse(inspect.getsource(dialog.locate_store_dialog)))
                            if isinstance(k,ast.Constant) and isinstance(k.value,str)})
grid_src=ast.parse(inspect.getsource(pg.read_visible_pending))
empty_text=next(n.comparators[0].value for n in ast.walk(grid_src) if isinstance(n,ast.Compare) and
                isinstance(n.left,ast.Name) and n.left.id=="empty")
sx,sy=900,850
catalogue="fixture"
source=Stack(Seed(QUANTITY_LABELS["wheat"],1),150)
title=dialog.warehouse_title(source.seed,lambda seed:catalogue)

class GameFixture:
    def __init__(self,condition,requested,use_max):
        self.condition,self.requested,self.use_max=condition,requested,use_max
        self.t=1.;self.phase="warehouse";self.number="1";self.events=[];self.captures=0
        self.foreground=True;self.role_ok=True
        self.window,self.capture_method=object(),object()
        self.binding=(62,id(self.capture_method))
        self.before=OneStackObservation(self.binding,9_000_000,(source,),(None,)*12)
        self.input_grid=SimpleNamespace(scope=self.binding,role=b"x"*32)
        self.interaction=SimpleNamespace(hwnd=self.binding[0],hwnd_window=self.window,
                             replace_numeric_field_text=self.digits)
        self.executor=SimpleNamespace(interaction=self.interaction,
             device_manager=SimpleNamespace(hwnd_window=self.window,capture_method=self.capture_method))
        self.probe=qi.default_input_binding(self.executor,self.input_grid)
        assert self.probe is not None and qi.verified_input(self.executor,self.input_grid) is None

    def image(self):
        pic=np.zeros((1080,1920,3),dtype=np.uint8)
        if self.phase=="modal":
            pic[455:892,710:1090]=255
            panel=dialog.measure_store_panel(pic,(sx,sy))
            assert panel is not None
            l,t,r,b=panel
            xyz=(round(l+(r-l)*.075),round(t+(b-t)*.083))
            pic[xyz[1],xyz[0],0]=251
            for mark, (x,y,_,_) in zip((250,249,248),dialog.control_boxes(sx,sy),strict=True):
                pic[y,x,0]=mark
        pic.flags.writeable=False
        return pic

    def take(self):
        self.captures+=1
        self.t+=.03
        stamp=self.t-.01
        bind=self.binding
        if self.phase=="modal":
            if self.condition=="wrong_capture_binding":
                bind=(self.binding[0],self.binding[1]+1)
            if self.condition=="expired_capture":
                stamp-=1
        return SimpleNamespace(snapshot=self.image(),stamp=stamp,scope=SimpleNamespace(binding=bind))

    def is_warehouse(self,frame):
        return self.phase=="warehouse"

    def decode_confirmed(self,frame):
        return (WarehouseCard(sx,"wheat",1,source.count),)

    def popup_cards(self,frame,panel):
        kind="corn" if self.condition=="wrong_source" else "wheat"
        return (WarehouseCard(sx,kind,1,source.count),)

    def recognize(self,picture):
        if self.condition=="lost_vacancy_after_digits" and self.number=="100":
            return ()
        return [(empty_text,1.)]

    def ocr_boxes(self,picture):
        x,y=285,sy-360
        return [(((x-8,y-5),(x+8,y-5),(x+8,y+5),(x-8,y+5)),(store_text,1.))]

    def ocr_line(self,crop):
        text={251:title,250:"MIN",249:"MAX",248:self.number}.get(int(crop[0,0,0]))
        return (text,1.) if text is not None else None

    def clock(self):
        return self.t

    def wait(self,seconds):
        self.t+=seconds

    def click(self,x,y,*,name,**kw):
        self.events.append((name,x,y))
        if name=="seed_open":
            assert (x,y)==(900,975)
            self.phase="modal"
        elif name=="seed_quantity":
            assert (x,y)==dialog.center(dialog.control_boxes(sx,sy)[2])
            if self.condition=="lost_role":
                self.role_ok=False
            if self.condition=="lost_focus":
                self.foreground=False
        elif name=="seed_store":
            assert (x,y)==(sx,sy)
        else:
            raise AssertionError(name)
        return True

    def press_button(self,p):
        assert p==dialog.center(dialog.control_boxes(sx,sy)[1])
        self.events.append(("MAX",*p))
        self.number="120"
        return True

    def digits(self,s):
        self.events.append(("digits",s))
        if self.condition=="noisy_digits":
            self.number="00"
        else:
            self.number=s
        return True

    def verified_type(self,layout,requested):
        if self.condition=="rebound_digit_target":
            self.executor.interaction=SimpleNamespace(hwnd=self.binding[0],hwnd_window=self.window,
                                                     replace_numeric_field_text=self.digits)
        if qi.default_input_binding(self.executor,self.input_grid,self.probe) is not self.probe:
            return False
        return qi.send_digits_once(self.probe.interaction,str(requested))

    def readback(self,fence):
        self.events.append(("readback",))
        if self.condition=="unknown_after_store":
            return None
        amt=int(self.number)
        next0=OneStackObservation(self.binding,fence+1,(Stack(source.seed,source.count-amt),),
                                  (Stack(source.seed,amt),)+(None,)*11)
        return receipt_from_readback(self.before,next0,source,amount=amt,expected_slot=1)

    def make_controls(self):
        return WarehouseStoreControls(binding=self.binding,reader=self,take=self.take,recognize=self.recognize,
                ocr_boxes=self.ocr_boxes,local_ready=lambda:self.foreground,click=self.click,
                select_exact=lambda *_:(_ for _ in ()).throw(AssertionError("unexpected fallback input")),
                rescan_after=self.readback,exact_title=lambda _:catalogue,wait=self.wait,clock=self.clock,
                locate=lambda *_:True,verify_role=lambda _:self.role_ok,ocr_line=self.ocr_line,
                press_button=self.press_button,verified_type=self.verified_type,verified_full_stack=True,
                wide_panel=True,dynamic_witness=True,refill_target_only=True)

SCENARIOS={
 "exact100":("verified",100,1,1,0), "max120":("verified",120,1,0,1),
 "precommit_missing":("precommit_unverified",None,0,1,0),
 "unknown_after_store":("store_outcome_unknown",None,1,1,0),
 "lost_role":("amount_unverified",None,0,0,0),
 "lost_focus":("amount_unverified",None,0,0,0),
 "wrong_capture_binding":("dialog_unverified",None,0,0,0),
 "expired_capture":("dialog_unverified",None,0,0,0),
 "wrong_source":("dialog_unverified",None,0,0,0),
 "rebound_digit_target":("amount_unverified",None,0,0,0),
 "noisy_digits":("amount_unverified",None,0,1,0),
}

results={}
for name,expected in SCENARIOS.items():
    tb=GameFixture(name,150 if name=="max120" else 100,name=="max120")
    controls=tb.make_controls()
    dispatched=[]
    if name=="precommit_missing":
        # Simulate missing fresh frame only at the precommit boundary, after valid amount readback.
        observed=controls.observe_precommit
        def precommit(selected):
            tb.foreground=False
            return observed(selected)
        controls.observe_precommit=precommit
    def commit(proof):
        dispatched.append(proof)
        rec=controls.store_once(proof)
        return rec if rec is not None else ("store_outcome_unknown" if controls.store_click_ack else "precommit_unverified")
    checked=checked_store(controls,tb.before,source,1,requested=tb.requested,remaining_limit=tb.requested,
                          commit=commit,slot_is_witness=True,use_max=tb.use_max)
    status=checked if isinstance(checked,str) else "verified"
    amount=None if isinstance(checked,str) else checked.item.count
    assert len(dispatched)<=1
    if name=="unknown_after_store":
        before=tuple(tb.events)
        assert controls.store_once(dispatched[0]) is None  # Same proof is already consumed.
        assert tuple(tb.events)==before
    actions=[e[0] for e in tb.events]
    actual=(status,amount,actions.count("seed_store"),actions.count("digits"),actions.count("MAX"))
    assert actual==expected,(name,actual,expected,tb.events,controls.last_check,controls.last_diagnostic)
    results[name]={"result":actual,"events":tb.events,"frames":tb.captures}
print(json.dumps(results,sort_keys=True))
