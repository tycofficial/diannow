import asyncio, json, sys, textwrap, time
from pathlib import Path
from types import SimpleNamespace
source=(Path(sys.argv[1]) if len(sys.argv)>1 else Path(__file__).with_name('rtc_agent.py')).read_text(encoding='utf-8')
start=source.index('        from weakref import WeakSet\n',source.index('def on_track(') if 'def on_track(' in source else 0)
end=source.index("        @pc.on('connectionstatechange')",start)
snippet=source[start:end]
active=source.index('    def active_input(')
active_method=textwrap.dedent(source[active:source.index('    def active_display(',active)])
submit=source.index('    def submit_input(')
method=textwrap.dedent(source[submit:source.index('    def recent_fps(',submit)])
class Emitter:
    def __init__(self):self.callbacks={}
    def on(self,name):
        def register(fn):self.callbacks[name]=fn;return fn
        return register
class Channel(Emitter):
    def __init__(self,owner,id,ordered=True,label='input'):
        super().__init__();self.id=id;self.ordered=ordered;self.label=label;self.readyState='open';self.sent=[]
        owner.callbacks['datachannel'](self)
    def close(self):self.readyState='closing'
    def closed(self):self.readyState='closed';self.callbacks['close']()
    def msg(self,kind,**args):self.callbacks['message'](json.dumps({'type':kind,**args}))
    def send(self,raw):self.sent.append(json.loads(raw))
class Input:
    def __init__(self):self.held={};self.calls=[];self.releases=[];self.discarded=[]
    def discard_owner_input(self,owner):self.discarded.append(owner)
    def submit(self,e,callback):
        owner=e['_owner'];self.calls.append((owner,e['type']))
        if e['type']=='button':self.held[owner]=e['down']
        if e['type']=='release':self.release_owner(owner)
    def release_owner(self,owner):self.held[owner]=False;self.releases.append(owner)
class Session:
    exec(active_method)
    exec(method)
    def __init__(self,owner,inp,extended_session=None):
        self.closed=self.input_retired=False
        self.session_id=owner;self.input=inp;self.extended_session=extended_session;self.owner=SimpleNamespace(audio_router=SimpleNamespace(set_microphone=lambda *args:None));self.state_gate=SimpleNamespace(allows_legacy=lambda _:True)
        self.pc=Emitter();self.last_activity=0;self.move_sequence=0
        env=dict(pc=self.pc,self=self,asyncio=asyncio,json=json,time=time,SessionStateGate=SimpleNamespace(TYPES=set()),MOTION_SUPERSEDED=object())
        exec(textwrap.dedent(snippet),env)
async def main():
    inp=Input();a=Session('one',inp);b=Session('two',inp)
    old,other,candidate,motion=Channel(a.pc,1),Channel(b.pc,1),Channel(a.pc,3),Channel(a.pc,5,False,'pointer')
    other.msg('button',down=True);old.msg('button',down=True)
    for supplied in [True,'1',-1,999,3,5]:
        candidate.msg('retireInputStream',previousId=supplied)
    motion.msg('retireInputStream',previousId=1)
    assert all(ch.readyState=='open' for ch in [old,other,candidate,motion])
    candidate.msg('retireInputStream',previousId=1)
    assert old.readyState=='closing' and other.readyState==candidate.readyState=='open'
    candidate.msg('release');candidate.msg('button',down=True)
    n=len(inp.calls);old.msg('button',down=False);old.msg('release');old.msg('retireInputStream',previousId=3)
    old.closed()
    assert len(inp.calls)==n and inp.held=={'one':True,'two':True} and candidate.readyState=='open'
    assert inp.discarded==[]
    candidate.msg('retireInputStream',previousId=1)
    candidate.closed()
    assert inp.held=={'one':False,'two':True}
    assert inp.discarded==['one'] and inp.calls[-1]==('one','release')
    print('PASS: covered held, fence, duplicate, late old messages and close, invalid/self/foreign id, non-ordered and two owners')
    old,candidate=Channel(a.pc,7),Channel(a.pc,9)
    old.msg('button',down=True);candidate.msg('relative',dx=0,dy=0,id='probe');candidate.closed()
    assert inp.held['one'], 'closing an unpromoted candidate released the still-active original channel'
    print('PASS: unused candidate closure preserved held primary and second-session buttons')
    host_inp,ext_inp=Input(),Input()
    ext_session=Session('ext',host_inp)
    ext_ch=Channel(ext_session.pc,11)
    assert ext_session.active_input() is host_inp
    ext_ch.msg('button',down=True)
    assert host_inp.calls==[('ext','button')] and host_inp.held=={'ext':True} and ext_inp.calls==[]
    ext_session.extended_session=SimpleNamespace(active=True,input=ext_inp,check_input=lambda event:None,release_held_input=lambda:ext_inp.release_owner('ext'))
    assert ext_session.active_input() is ext_inp
    ext_ch.msg('button',down=True)
    assert ext_inp.calls==[('ext','button')] and ext_inp.held=={'ext':True} and len(host_inp.calls)==1
    ext_session.extended_session.active=False
    assert ext_session.active_input() is host_inp
    ext_ch.msg('release')
    assert host_inp.calls[-1]==('ext','release') and host_inp.held=={'ext':False} and len(ext_inp.calls)==1
    ext_session.extended_session.active=True
    ext_ch.closed()
    assert host_inp.discarded==['ext'] and host_inp.calls[-1]==('ext','release') and ext_inp.held=={'ext':False} and ext_inp.releases==['ext']
    print('PASS: active_input routed between host and enabled extended display')
asyncio.run(main())
