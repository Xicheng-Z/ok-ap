from pathlib import Path
from types import SimpleNamespace as N, ModuleType
from unittest.mock import patch
from hashlib import sha256
import sys, json, ast
root=Path(sys.argv[1]).resolve(strict=True);sys.path.insert(0,str(root))
ok=ModuleType('ok');ok.__path__=[];ok.Logger=N(get_logger=lambda _:N(info=lambda *a:None))
feature=ModuleType('ok.feature');feature.__path__=[]
box=ModuleType('ok.feature.Box');box.Box=lambda *a:a
data=ModuleType('src.data');data.__path__=[str(root/'src/data')]
sys.modules.update({'ok':ok,'ok.feature':feature,'ok.feature.Box':box,'src.data':data})
from src.tasks.farm import warehouse_pending as p, warehouse_native_apply as w, preset_operation as op
from src.tasks.farm.seed_presets import Seed,Stack
from src.tasks.farm.seed_coverage import IncompleteBackpack
from src.tasks.farm.pending_grid_model import PendingCell
pins=(sha256(Path(op.__file__).read_bytes()).hexdigest(),sha256(Path(p.__file__).read_bytes()).hexdigest())
if "--candidate" not in sys.argv:
    assert pins==("464cab3e39ee88da5e44b1430ad109f4ea3e99b8865795dcb8803fd2517355b5","b33bc6e7cc57c352acdc3a90121b0c911dd3bc96c168b99296efae7e9ef80b08"),pins
print("exact input hashes",*pins)
if "--candidate" in sys.argv:
    from src.tasks.farm.preset_operation_occupancy import _read_refill_target_clear
else:
    _read_refill_target_clear=op._read_refill_target_clear
tomato=Stack(Seed('tomato',3),12); target=Stack(Seed('pepper',5),1); pepper=Stack(Seed('pepper',4),1)
old=(tomato,target,pepper)+(None,)*9
hole=(tomato,None,pepper)+(None,)*9
packed=(tomato,pepper)+(None,)*10
moved=(tomato,pepper,target)+(None,)*9
afterdrop=packed[1:]+(None,)
other=(tomato,pepper,Stack(Seed('new',2),1))+(None,)*9
count=(tomato,Stack(pepper.seed,8))+(None,)*10
def scenario(name,frames_,result, *, fresh=True, role=True, stamp_bad=False):
    expected=[20.05,20.15,20.35,20.45]
    if stamp_bad:expected[2]=20.14
    b=object();other_b=object();sc=N(binding=b);t=[20.01];calls=[]; waits=[]
    s=N(ready=lambda:True,clock=lambda:t[0],scope=sc,committed=False,task=N(sleep=lambda a:waits.append(a)),port=N(recognize=None),reader=N(is_warehouse=lambda x:True),verify_role=lambda f:f[1])
    def take():
        n=len(calls);calls.append(n+1)
        if n>=len(frames_):raise AssertionError('too many frames')
        actual=expected[n];t[0]=max(actual,t[0])
        s.latest=N(scope=N(binding=other_b) if not fresh and n>=2 else sc,stamp=actual,snapshot=(frames_[n],role or n<2))
        return s.latest
    def read(f,*a,**k):return tuple(PendingCell(i,x) for i,x in enumerate(f[0],1))
    s.take=take;s.grid=lambda *a,**k:w.NativeSession.grid(s,*a,**k)
    with patch.object(p,'read_visible_pending',read):
        try:
            row,tick,empty=_read_refill_target_clear(s,old,2,200000000)
            got=(row.index(None)+1,empty)
        except IncompleteBackpack as exc:
            got=None
            print(name,'stopped',len(calls),len(waits),type(exc).__name__,str(exc))
        else:print(name,'accepted',len(calls),len(waits),tick,got)
    assert got==result,(name,got,result)
    return len(calls)
assert scenario('hole/packed/packed/packed',(hole,packed,packed,packed),(3,False))==4
assert scenario('reverse starts packed',(packed,hole,packed,packed),None)==2
assert scenario('old target in first animation frame',(old,packed,packed,packed),None)==2
assert scenario('same target reappears',(hole,packed,moved,moved),None)==4
assert scenario('do not rewind to old hole',(hole,packed,hole,hole),None)==4
assert scenario('next pair crosses scope',(hole,packed,packed,packed),None,fresh=False)<=4
assert scenario('next pair fails role',(hole,packed,packed,packed),None,role=False)<=4
assert scenario('next pair older than first motion frame fence',(hole,packed,packed,packed),None,stamp_bad=True)<=4
assert scenario('unchanged two stable hole readbacks',(hole,hole),(2,True))==2
assert scenario('unchanged two stable packed readbacks',(packed,packed),(3,False))==2
assert scenario('later new unrelated seed not touched',(hole,other,other,other),(4,False))==4
assert scenario('readback drops earlier distinct retained head',(hole,packed,afterdrop,afterdrop),None)==4
print('E_BRIDGE_QA_OK: 12 synthetic cases, true NativeSession.grid and true read_pending_pair')
