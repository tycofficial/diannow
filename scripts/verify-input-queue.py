"""Bound the input backlog and prove reset cannot replay held contacts."""
import queue
import threading
import remote_input as module

pending=module.MotionInputQueue(maxsize=3)
def put(event):pending.put_latest((event,None))
for sequence in range(1,1001):put({'type':'move','seq':sequence,'x':sequence/1000,'_owner':'phone'})
assert pending.qsize()==1 and pending.queue[-1][0]['seq']==1000
put({'type':'move','seq':999,'x':.999,'_owner':'phone'})
assert pending.queue[-1][0]['seq']==1000,'Reordered motion cannot replace a newer unsent position'
put({'type':'button','down':True,'id':1,'_owner':'phone'})
put({'type':'move','seq':1001,'_owner':'phone'})
assert pending.qsize()==3,'A button boundary prevents motion from being merged across it'
put({'type':'move','seq':1002,'_owner':'phone'})
assert pending.qsize()==3 and pending.queue[-1][0]['seq']==1002
try:put({'type':'button','down':False,'id':2,'_owner':'phone'})
except queue.Full:pass
else:raise AssertionError('Reliable events must never be silently replaced')

pending=module.MotionInputQueue(maxsize=3)
for sequence in range(1,1001):
    for viewer in ('phone','ipad'):put({'type':'move','_owner':viewer,'seq':sequence})
put({'type':'move','_owner':'phone','seq':999})
assert [(e['_owner'],e['seq']) for e,_ in pending.queue]==[('phone',1000),('ipad',1000)]
put({'type':'move','_owner':'phone','seq':1001})
assert [(e['_owner'],e['seq']) for e,_ in pending.queue]==[('ipad',1000),('phone',1001)]
put({'type':'button','down':True,'id':2,'_owner':'ipad'})
try:put({'type':'move','_owner':'phone','seq':1002})
except queue.Full:pass
else:raise AssertionError('Cross-viewer motion cannot move across a click')

pending=module.MotionInputQueue(maxsize=3)
for sequence in range(1,1001):pending.put_latest(({'type':'relative','totalX':sequence/10,'totalY':sequence/20,'seq':sequence},None))
assert pending.qsize()==1 and pending.get_nowait()[0]['totalX']==100
for sequence in range(1,1001):pending.put_latest(({'type':'touch','phase':'move','gesture':1,'touchSeq':sequence},None))
assert pending.qsize()==1 and pending.get_nowait()[0]['touchSeq']==1000

# A blocked worker must retain at most one snapshot per viewer and notify each
# displaced measurement exactly once, without calling it a Windows operation.
from collections import Counter
for kind in ('move','relative','touch'):
    dispatched=[]
    result=[]
    enter=threading.Event()
    unblock=threading.Event()
    finished=threading.Event()
    stream=module.RemoteInput();stream.enabled=True
    def dispatch(event):
        if event['type']=='gate':
            enter.set();assert unblock.wait(3)
        else:dispatched.append(event)
    stream.apply=dispatch
    def receipt(identifier,reason):
        result.append((identifier,reason))
        if identifier=='end':finished.set()
    def motion(seq,owner):
        return {'type':kind,'_owner':owner,'seq':seq,'touchSeq':seq,'phase':'move','gesture':1,
                'motionSample':True,'id':f'{owner}-{seq}','totalX':seq,'totalY':seq}
    stream.submit({'type':'gate'})
    assert enter.wait(1)
    try:
        for seq in range(1,151):
            for sender in ('one','two'):
                stream.submit(motion(seq,sender),receipt)
        stream.submit({**motion(149,'one'),'id':'late'},receipt)
        assert stream.events.qsize()==2
        assert len(result)==299 and all(status is module.MOTION_SUPERSEDED for _,status in result)
        barriers=[{'type':'button','down':True},{'type':'button','down':False},
                  {'type':'keyState','code':'KeyA','down':True},{'type':'release'},
                  {'type':'relative','totalX':4,'totalY':2,'checkpoint':True},
                  {'type':'touch','phase':'up','gesture':1},{'type':'touch','phase':'down','gesture':2}]
        for i,boundary in enumerate(barriers):
            stream.submit({**boundary,'id':f'b-{i}','_owner':'one'},receipt)
            stream.submit(motion(151+i,'one'),receipt)
        # Pre-opt-in and reliable-channel IDs always remain individual events.
        stream.submit({**motion(158,'one'),'id':'must-apply','motionSample':False},receipt)
        stream.submit(motion(159,'one'),receipt)
        stream.submit({'type':'end','id':'end'},receipt)
        assert stream.events.qsize()==2+2*len(barriers)+3
    finally:unblock.set()
    assert finished.wait(1)
    assert len(set(i for i,_ in result))==len(result)
    assert [e['id'] for e in dispatched]==[i for i,r in result if r is None]
    assert [e['id'] for e in dispatched[:2]]==['one-150','two-150']
    assert [e['id'] for e in dispatched if e['id'].startswith('b-')]==[f'b-{i}' for i in range(len(barriers))]
    assert Counter(status is module.MOTION_SUPERSEDED for _,status in result)[True]==299

fenced=module.MotionInputQueue()
for gesture,epoch in [(1,0),(2,0),(1,1)]:
    for seq in (1,2):
        fenced.put_latest(({'type':'touch','phase':'move','gesture':gesture,'touchSeq':seq,
                            'motionSample':True,'id':seq,'_owner':'same','_ownerEpoch':epoch},None))
assert [(e['gesture'],e['_ownerEpoch']) for e,_ in fenced.queue]==[(1,0),(2,0),(1,1)]

module.emit=lambda events:len(events)
remote=module.RemoteInput();remote.enabled=True;remote.events.maxsize=2
released=threading.Event();replies=[]
remote._release_all=released.set
# Freeze worker dispatch while filling its bounded queue.
with remote.state_lock:
    for identifier in range(1,5):
        remote.submit({'type':'button','down':True,'id':identifier,'_owner':'phone'},lambda identifier,error:replies.append((identifier,error)))
    assert remote.input_epoch>0
    assert any(error and 'overflow' in error for _,error in replies)
    assert all(event.get('_inputEpoch')==remote.input_epoch for event,_ in remote.events.queue),'Overflow must remove every event from the old generation'
assert released.wait(1),'Reset runs on the worker before any newer generation input'

# An event already taken by the worker must also fail after owner disconnect.
complete=threading.Event();results=[]
def result(identifier,error):results.append((identifier,error));complete.set()
owner=module.RemoteInput();owner.enabled=True
with owner.state_lock:
    owner.submit({'type':'button','down':True,'id':99,'_owner':'departed'},result)
    owner.release_owner('departed')
assert complete.wait(1)
assert results[-1][0]==99 and 'released' in results[-1][1]
assert not owner.buttons

# Holding Windows input in one viewer must never block another viewer's WebRTC
# event loop. Acknowledgement still waits until the worker actually applies it.
entered=threading.Event();finish=threading.Event();submitted=threading.Event();applied=threading.Event()
def slow(event):
    if event['type']=='slow':
        entered.set()
        assert finish.wait(2)
owner.apply=slow
owner.submit({'type':'slow','_owner':'first'})
assert entered.wait(1)
def other_viewer():
    owner.submit({'type':'relative','dx':0,'dy':0,'_owner':'second','id':11},lambda _,error:applied.set() if error is None else None)
    submitted.set()
thread=threading.Thread(target=other_viewer);thread.start()
try:
    assert submitted.wait(.5),'Windows input held the submission lock'
    assert not applied.is_set()
finally:finish.set();thread.join()
assert applied.wait(1)
print('Input queue: two independent submitters, ordered acknowledgements, latest motion, overflow recovery and owner disconnect fences passed. No desktop input was injected.')
