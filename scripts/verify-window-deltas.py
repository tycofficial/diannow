"""Check wire changes for a synthetic native Windows form, without capturing a screen."""
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parent/'paired-wifi'))
import window_scene as scene

src=scene.WindowSource.__new__(scene.WindowSource)
src.hwnd=1;src.ident=(10,20);src.closed=False;src.lock=threading.Lock()
src.serial=1;src.processed=-1;src.size=src.box=None;src.hashes={};src.nodes={}
src.model={};src.sent_nodes={};src.pending=[];src.scanned=0
src.latest=np.full((128,192,4),245,dtype='uint8')
controls={'current':{'name':'Count 0','role':'text','enabled':True,'paint':True,'r':[8,6,60,20]}}
src.tree=SimpleNamespace(scan=lambda *args:{k:dict(v) for k,v in controls.items()},entries={})
with patch.object(scene,'bounds',return_value=(60,80,192,128)),patch.object(scene,'identity',return_value=src.ident):
    first=src.changes()
    assert first['nodes']['current']['name']=='Count 0' and len(first['tiles'])==4
    assert all(tile[-1]=='#f5f5f5' for tile in first['tiles'])
    assert src.changes() is None
    controls['current']['name']='Count 1';src.scanned=0
    change=src.changes()
    assert list(change)==['nodes'] and change['nodes']['current']['name']=='Count 1'
    src.latest[100:110,150:160,:3]=20;src.serial+=1
    change=src.changes()
    assert list(change)==['tiles'] and len(change['tiles'])==1 and change['tiles'][0][:2]==[96,96]
    controls.clear();src.scanned=0
    assert src.changes()=={'remove':['current']}
print('Semantic changes, stable frames, isolated visual tiles and removed controls verified.')

# Window input can use the newer unordered lane for motion while the
# reliable release controls the final Windows pointer position.
src.placement=None;src.box=(50,60,192,128);src.drag=None
operations=[]
def pointer(hwnd,box,event,target=None):
    operations.append((event['kind'],event.get('x'),event.get('delta'),event.get('moveFinal'),target))
    return 81
with patch.object(scene,'bounds',return_value=src.box),patch.object(scene,'identity',return_value=src.ident),\
     patch.object(scene,'focus_window'),patch.object(scene,'pixel_action',side_effect=pointer):
    src.act(dict(kind='down',gesture=1,x=.1,y=.2))
    src.act(dict(kind='move',gesture=1,seq=3,x=.5,y=.2))
    src.act(dict(kind='move',gesture=1,seq=2,x=.4,y=.2))
    src.act(dict(kind='up',gesture=1,x=.8,y=.2))
    src.act(dict(kind='move',gesture=1,seq=4,x=.9,y=.2))
    assert [(kind,x) for kind,x,_,_,_ in operations]==[('down',.1),('move',.5),('up',.8)]
    assert operations[-1][-2:]==(True,81) and src.drag is None
    operations.clear()
    for seq,total in ((1,70),(4,270),(3,135),(5,270),(6,225)):
        src.act(dict(kind='scrollBy',seq=seq,total=total,x=.5,y=.5))
    assert [(kind,delta) for kind,_,delta,_,_ in operations]==[('scroll',70),('scroll',200),('scroll',-45)]
print('Window drag final position, discarded stale motion, and cumulative scroll checkpoints verified.')


def verify_foreground_click():
    import remote_input
    import window_controls

    class Windows:
        hit = 81
        def __init__(self):
            self.messages=[]

        def GetAsyncKeyState(self, _):
            return 0

        def WindowFromPoint(self, point):
            assert (point.x, point.y) in ((98, 155), (2200, 500), (146, 124))
            return self.hit

        def GetAncestor(self, target, relation):
            assert relation == 2
            return src.hwnd if target == 81 else target

        def GetSystemMetrics(self, metric):
            return {76:-500,77:-230,78:4000,79:2200}[metric]

        def ScreenToClient(self, target, point):
            assert target in (src.hwnd,81)

        def ChildWindowFromPointEx(self, target, point, flags):
            assert target in (src.hwnd,81)
            return 81 if target==src.hwnd else 0

        def SendMessageTimeoutW(self, target, message, *_):
            self.messages.append((target,message))
            return 1

    windows=Windows()
    router=remote_input.RemoteInput.__new__(remote_input.RemoteInput)
    router.state_lock=threading.RLock()
    router.enabled=True
    router.buttons=set()
    router.touch_owner=None
    proof=[]
    def pointer(x,y):
        return router.click_visible_window(src.hwnd,x,y,lambda:True)

    with patch.object(scene,'bounds',return_value=src.box),patch.object(scene,'identity',return_value=src.ident), \
         patch.object(scene,'focus_window',return_value=True),patch.object(window_controls,'user',windows), \
         patch.object(remote_input,'user32',windows),patch.object(remote_input,'elevated_window',return_value=False), \
         patch.object(remote_input,'emit',side_effect=proof.extend), \
         patch.object(remote_input.time,'sleep') as sleep:
        click={'kind':'click','x':.25,'y':.75}
        src.act(click,lambda:True,click_visible=pointer)
        assert [entry.mi.dwFlags for entry in proof]==[0xc001,2,4]
        sleep.assert_not_called()
        assert not windows.messages,'An already focused and visible app must receive the native click'
        proof.clear()
        windows.hit=105
        src.act(click,lambda:True,click_visible=pointer)
        assert not proof,'An unrelated window must never receive a native click'
        assert windows.messages==[(81,0x201),(81,0x202)]
        windows.messages.clear()
        try:
            src.act(click,lambda:False,click_visible=pointer)
        except ValueError:
            pass
        else:
            raise AssertionError('A stale click must be rejected')
        assert not proof and not windows.messages
        # Owned popup menus belonging to the selected window also receive native
        # clicks, and guarded native drags release cleanly even after stuck UP.
        windows.hit=200
        windows.GetWindow=lambda h,cmd:src.hwnd if (cmd==4 and h==200) else 0
        src.act(click,lambda:True,click_visible=pointer)
        assert [entry.mi.dwFlags for entry in proof]==[0xc001,2,4]
        proof.clear()
        router.stuck_buttons=set();router.window_drag=None;router.window_drag_restore=None
        restored_pos=[]
        windows.GetCursorPos=lambda pt:(setattr(pt._obj,'x',300),setattr(pt._obj,'y',400),1)[-1]
        windows.MonitorFromPoint=lambda pt,flags:1 if pt.x<1920 else 2
        windows.SetCursorPos=lambda x,y:(restored_pos.append((x,y)),1)[-1]
        # Clicking on a different monitor (virtual 4K screen) restores the user's
        # physical mouse cursor back to their primary monitor afterward.
        windows.hit=81
        router.click_visible_window(src.hwnd,2200,500,lambda:True)
        assert [call.args[0] for call in sleep.call_args_list]==[.01,.01,.006]
        assert restored_pos==[(300,400)]
        restored_pos.clear()
        assert router.start_visible_drag(src.hwnd,2200,500,lambda:True)
        assert router.move_visible_drag(src.hwnd,2250,500,lambda:True)
        assert router.end_visible_drag(src.hwnd,2250,500)
        assert not router.buttons and router.window_drag is None and restored_pos==[(300,400)]
        # Chromium child surfaces redirect scroll and click fallback to PostMessageW
        # on the top-level Chrome_WidgetWin_1 without moving the physical mouse.
        posted=[]
        windows.GetClassNameW=lambda h,buf,n:(setattr(buf,'value','Chrome_WidgetWin_1' if h==src.hwnd else 'Chrome_RenderWidgetHostHWND'),len(buf.value))[-1]
        windows.PostMessageW=lambda h,msg,wp,lp:(posted.append((h,msg)),1)[-1]
        window_controls.pixel_action(src.hwnd,src.box,{'kind':'scroll','x':.5,'y':.5,'delta':-120})
        window_controls.pixel_action(src.hwnd,src.box,{'kind':'click','x':.5,'y':.5})
        assert posted==[(src.hwnd,0x20a),(src.hwnd,0x201),(src.hwnd,0x202)]
    print('Foreground app click uses a guarded native pointer sequence. A covered window uses only its own message target.')


verify_foreground_click()


def verify_wheel_coordinates():
    import window_controls
    from unittest.mock import Mock

    # A covered or moved window still needs hit testing. A stationary gesture
    # posts wheel messages in screen space, including on a negative monitor.
    windows=SimpleNamespace(WindowFromPoint=Mock(return_value=81),GetAncestor=Mock(return_value=1),
                            PostMessageW=Mock(return_value=1))
    box=(-1000,-500,801,601)
    with patch.object(window_controls,'user',windows),patch.object(window_controls.time,'monotonic',return_value=100), \
         patch.object(window_controls,'_SCROLL_TARGET_CACHE',(0,0,0,0,False,0)):
        for delta in (1,-2,6,-7,120,-120):
            window_controls.pixel_action(1,box,dict(kind='scroll',x=.5,y=.5,delta=delta))
            assert windows.PostMessageW.call_args.args==(81,0x20a,(delta&65535)<<16,(-600&65535)|((-200&65535)<<16))
        assert windows.PostMessageW.call_count==6 and windows.WindowFromPoint.call_count==1
        window_controls.pixel_action(1,box,dict(kind='scroll',x=.8,y=.5,delta=8))
        assert windows.WindowFromPoint.call_count==2


verify_wheel_coordinates()


def verify_cumulative_scroll_delivery():
    import window_controls
    from unittest.mock import Mock

    def decode_wheel(wparam):
        assert (wparam&0xffff)==0
        raw=(wparam>>16)&0xffff
        return raw-0x10000 if raw>=0x8000 else raw

    def make_source():
        source=scene.WindowSource.__new__(scene.WindowSource)
        source.hwnd=1;source.ident=(10,20);source.closed=False;source.lock=threading.Lock()
        source.placement=None;source.box=(100,200,801,601);source.drag=None;source.scanned=1
        source.scroll_progress=(0,0);source._box_at=0.0
        return source

    expected_lp=(500&65535)|((500&65535)<<16)

    def make_windows(results=None):
        outcomes=iter(results) if results is not None else None
        posted=[]
        def post_message(target,msg,wp,lp):
            assert target==81 and msg==0x20a and lp==expected_lp
            ok=next(outcomes) if outcomes is not None else 1
            if ok:
                posted.append(decode_wheel(wp))
            return ok
        win=SimpleNamespace(WindowFromPoint=Mock(return_value=81),GetAncestor=Mock(return_value=1),
                            PostMessageW=Mock(side_effect=post_message))
        return win,posted

    # 1. Moderate coalesced bursts, negative deltas, reversals, duplicates and stale seqs.
    win,posted=make_windows()
    scroll_src=make_source()
    with patch.object(scene,'bounds',return_value=scroll_src.box),patch.object(scene,'identity',return_value=scroll_src.ident),\
         patch.object(window_controls,'user',win),patch.object(window_controls.time,'monotonic',return_value=100),\
         patch.object(window_controls,'_SCROLL_TARGET_CACHE',(0,0,0,0,False,0.0)):
        scroll_src.act(dict(kind='scrollBy',seq=1,total=1200,x=.5,y=.5))
        assert posted==[960,240] and win.WindowFromPoint.call_count==1
        posted.clear()
        scroll_src.act(dict(kind='scrollBy',seq=2,total=-1200,x=.5,y=.5))
        assert posted==[-960,-960,-480] and sum(posted)==-2400
        posted.clear()
        scroll_src.act(dict(kind='scrollBy',seq=3,total=-2700,x=.5,y=.5))
        assert posted==[-960,-540] and sum(posted)==-1500
        posted.clear()
        scroll_src.act(dict(kind='scrollBy',seq=4,total=-2700,x=.5,y=.5))
        scroll_src.act(dict(kind='scrollBy',seq=4,total=-1500,x=.5,y=.5))
        scroll_src.act(dict(kind='scrollBy',seq=2,total=0,x=.5,y=.5))
        scroll_src.act(dict(kind='scrollBy',seq=True,total=0,x=.5,y=.5))
        scroll_src.act(dict(kind='scrollBy',seq=5,total=float('nan'),x=.5,y=.5))
        scroll_src.act(dict(kind='scrollBy',seq=5,total=10**9,x=.5,y=.5))
        assert posted==[]
        scroll_src.act(dict(kind='scrollBy',seq=5,total=-2580,x=.5,y=.5))
        assert posted==[120]
        # Ordinary non-cumulative scroll remains clamped to a single 960 wheel step.
        posted.clear()
        scroll_src.act(dict(kind='scroll',x=.5,y=.5,delta=1200))
        scroll_src.act(dict(kind='scroll',x=.5,y=.5,delta=-1200))
        assert posted==[960,-960]

    # 2. Failed delivery (complete and partial, positive and negative) recovers on newer reliable checkpoint.
    win,posted=make_windows([0,1,1,1,0,1,1,0,1])
    fail_src=make_source()
    with patch.object(scene,'bounds',return_value=fail_src.box),patch.object(scene,'identity',return_value=fail_src.ident),\
         patch.object(window_controls,'user',win),patch.object(window_controls.time,'monotonic',return_value=100),\
         patch.object(window_controls,'_SCROLL_TARGET_CACHE',(0,0,0,0,False,0.0)):
        try:
            fail_src.act(dict(kind='scrollBy',seq=1,total=1200,x=.5,y=.5))
        except ValueError:
            pass
        else:
            raise AssertionError('Failed wheel delivery must raise ValueError')
        assert posted==[] and window_controls._SCROLL_TARGET_CACHE==(0,0,0,0,False,0.0)
        # Duplicate and stale sequences after failure must still be rejected.
        fail_src.act(dict(kind='scrollBy',seq=1,total=1200,x=.5,y=.5))
        fail_src.act(dict(kind='scrollBy',seq=0,total=600,x=.5,y=.5))
        assert win.PostMessageW.call_count==1
        # Newer reliable checkpoint recovers full 1200 and re-resolves cleared cache.
        fail_src.act(dict(kind='scrollBy',seq=2,total=1200,x=.5,y=.5))
        assert posted==[960,240] and win.WindowFromPoint.call_count==2
        posted.clear()
        # Partial positive burst failure (+960 delivered, +240 fails), then checkpoint delivers only +240.
        try:
            fail_src.act(dict(kind='scrollBy',seq=3,total=2400,x=.5,y=.5))
        except ValueError:
            pass
        else:
            raise AssertionError('Partial positive wheel failure must raise ValueError')
        assert posted==[960]
        fail_src.act(dict(kind='scrollBy',seq=3,total=2400,x=.5,y=.5))
        fail_src.act(dict(kind='scrollBy',seq=2,total=1200,x=.5,y=.5))
        assert posted==[960]
        fail_src.act(dict(kind='scrollBy',seq=4,total=2400,x=.5,y=.5))
        assert posted==[960,240]
        posted.clear()
        # Partial negative burst failure (-960 delivered, -240 fails), then checkpoint delivers only -240.
        try:
            fail_src.act(dict(kind='scrollBy',seq=5,total=1200,x=.5,y=.5))
        except ValueError:
            pass
        else:
            raise AssertionError('Partial negative wheel failure must raise ValueError')
        assert posted==[-960]
        fail_src.act(dict(kind='scrollBy',seq=6,total=1200,x=.5,y=.5))
        assert posted==[-960,-240]

    # 3. Extreme jumps stay bounded per event without creating a catch-up storm.
    win,posted=make_windows()
    bound_src=make_source()
    with patch.object(scene,'bounds',return_value=bound_src.box),patch.object(scene,'identity',return_value=bound_src.ident),\
         patch.object(window_controls,'user',win),patch.object(window_controls.time,'monotonic',return_value=100),\
         patch.object(window_controls,'_SCROLL_TARGET_CACHE',(0,0,0,0,False,0.0)):
        bound_src.act(dict(kind='scrollBy',seq=1,total=50000,x=.5,y=.5))
        assert posted==[960,960,960,960]
        posted.clear()
        bound_src.act(dict(kind='scrollBy',seq=2,total=50120,x=.5,y=.5))
        assert posted==[120]
        posted.clear()
        bound_src.act(dict(kind='scrollBy',seq=3,total=49880,x=.5,y=.5))
        assert posted==[-240]
        posted.clear()
        bound_src.act(dict(kind='scrollBy',seq=4,total=-50000,x=.5,y=.5))
        assert posted==[-960,-960,-960,-960]
        posted.clear()
        bound_src.act(dict(kind='scrollBy',seq=5,total=-50120,x=.5,y=.5))
        assert posted==[-120]
    print('Bounded cumulative wheel delivery, negative reversals, duplicate/stale rejection, and failed-post recovery verified.')


verify_cumulative_scroll_delivery()


class FirstFrame:
    def __init__(self, results, placement):
        self.closed=False
        self.placement=placement
        self.first=SimpleNamespace(wait=lambda _:next(self.results))
        self.results=iter(results)
        self.latest=np.zeros((2,2,4),dtype=np.uint8)

    def close(self):
        self.closed=True
        if self.placement:self.placement.close()


original=SimpleNamespace(closed=False)
original.close=lambda:setattr(original,'closed',True)
waiting, ready=FirstFrame([False,False],original),FirstFrame([True],original)
with patch.object(scene,'WindowSource',side_effect=[waiting,ready]) as create,patch.object(scene,'reveal_window') as reveal:
    assert scene.open_selected_window(1,(10,20),original,None,lambda:True) is ready
    reveal.assert_called_once_with(1,(10,20))
    assert waiting.closed and not original.closed and create.call_count==2
with patch.object(scene,'WindowSource',return_value=FirstFrame([True],None)),patch.object(scene,'reveal_window') as reveal:
    assert scene.open_selected_window(1,(10,20),None,None,lambda:True)
    reveal.assert_not_called()
with patch.object(scene,'WindowSource',return_value=FirstFrame([False],None)),patch.object(scene,'reveal_window') as reveal:
    try:
        scene.open_selected_window(1,(10,20),None,None,lambda:False)
    except ValueError:
        pass
    else:
        raise AssertionError('A cancelled selection must stop before raising the window')
    reveal.assert_not_called()
print('Covered-window retry raises only the selected current window, reopens capture once and preserves placement.')

async def verify_stale_terminal_scroll_and_ended_track():
    import asyncio
    import json

    session=scene.WindowSession.__new__(scene.WindowSession)
    replies=[]
    first=SimpleNamespace(act=lambda *_:operations.append('applied'),close=lambda:None)
    channel=SimpleNamespace(label='input',readyState='open',send=lambda message:replies.append(json.loads(message)))
    attach=[]
    session.__dict__.update(source=first,epoch=7,token='token',jobs=set(),
                            channel=channel,disposed=False,stream=SimpleNamespace(attach=attach.append),
                            desktop=SimpleNamespace(track=None,set_video_enabled=lambda on:replies.append(on),
                                                    input=SimpleNamespace(release_owner=lambda *args:None)),
                            keyboard_epoch=0,keyboard_owner='test/window',keyboard_reset=None,
                            task=None,motion_job=None,pool=SimpleNamespace(submit=lambda *args:None))
    async def queue(fun,*args):
        event=args[-1]
        assert isinstance(event['_arrived'],float) and event['_arrived']!=-500
        event['_arrived']-=.4
        fun(*args)
    session.run=queue
    operations.clear()
    packet=dict(type='winAct',kind='scrollBy',seq=1,total=270,x=.5,y=.5,id='t',window='token',_arrived=-500)
    assert session.dispatch(packet,channel)
    await asyncio.gather(*session.jobs)
    assert not operations and replies[0]['ok'] is True

    session.ended('模拟恢复')
    assert attach==[None] and session.source is None
    assert replies[1]=={'type':'windowDelta','window':'token','ended':True,'reason':'模拟恢复'}
    assert replies[2] is True


async def verify_transactional_app_switch():
    import asyncio
    import json
    import threading
    from desktop_apps import launched_window
    import desktop_apps
    import window_controls

    # A foreground window from another application must never be selected.
    candidates = {'unrelated': (10, (110, 1), 'Other'),
                  'selected': (20, (220, 2), 'Unknown title')}
    shell = SimpleNamespace(GetForegroundWindow=lambda: 10, GetAncestor=lambda hwnd, _: hwnd)
    with patch.object(window_controls, 'windows', return_value=candidates), \
         patch.object(window_controls, 'user', shell), patch.object(window_controls, 'classname', return_value='Plain'), \
         patch.object(desktop_apps, 'process_identity', side_effect=lambda pid: ('app.id', '') if pid==220 else ('other.id','')):
        assert launched_window(('app.id',''),{'unrelated'},10)=='selected'

    replies,closed=[],[]
    class Channel:
        label='input'
        readyState='open'
        def send(self,message):
            replies.append(json.loads(message))

    channel=Channel()
    desktop=SimpleNamespace(track=None,session_id='fixture',input=SimpleNamespace(release_owner=lambda *_:None),
                            set_video_enabled=lambda enabled:None)
    session=scene.WindowSession(desktop)
    previous=SimpleNamespace(close=lambda:closed.append('old'))
    candidate=SimpleNamespace(close=lambda:closed.append('new'),placement=None)
    capture_ready=threading.Event()
    session.source=previous;session.channel=channel;session.token='original';session.active=True
    epoch=session.epoch

    def select(request_id, key, replace='original'):
        event={'type':'winSelect','id':request_id,'key':key,'replaceWindow':replace,'renderProtocol':2}
        assert session.dispatch(event,channel)

    def open_candidate(*_):
        assert session.source is previous and session.token=='original'
        assert capture_ready.wait(1)
        return candidate

    try:
        with patch.object(scene,'windows',return_value={'target':(5,(6,7),'Next App')}), \
             patch.object(scene,'restore_if_minimized'),patch.object(scene,'open_selected_window',side_effect=open_candidate):
            select('stale','target',replace='wrong')
            await asyncio.gather(*session.jobs)
            assert replies[-1].get('error') and session.source is previous and session.epoch==epoch
            select('missing','does-not-exist')
            await asyncio.gather(*session.jobs)
            assert replies[-1].get('error') and session.source is previous and session.epoch==epoch
            select('good','target')
            await asyncio.sleep(.02)
            assert session.source is previous and session.epoch==epoch
            capture_ready.set()
            await asyncio.gather(*session.jobs)
            assert replies[-1]['name']=='Next App'
            assert session.source is candidate and session.epoch==epoch+1 and session.token!='original'
        await session.run(lambda:None)
        assert closed==['old']
    finally:
        capture_ready.set()
        session.close()

async def verify_coalesced_scroll_session():
    import asyncio
    import json
    import window_controls
    from unittest.mock import Mock

    def decode_wheel(wparam):
        assert (wparam&0xffff)==0
        raw=(wparam>>16)&0xffff
        return raw-0x10000 if raw>=0x8000 else raw

    scroll_src=scene.WindowSource.__new__(scene.WindowSource)
    scroll_src.hwnd=1;scroll_src.ident=(10,20);scroll_src.closed=False;scroll_src.lock=threading.Lock()
    scroll_src.placement=None;scroll_src.box=(100,200,801,601);scroll_src.drag=None;scroll_src.scanned=1
    scroll_src.scroll_progress=(0,0);scroll_src._box_at=0.0
    outcomes=iter([0,1,1])
    posted=[]
    def post_message(target,msg,wp,lp):
        assert target==81 and msg==0x20a
        ok=next(outcomes)
        if ok:posted.append(decode_wheel(wp))
        return ok
    win=SimpleNamespace(WindowFromPoint=Mock(return_value=81),GetAncestor=Mock(return_value=1),
                        PostMessageW=Mock(side_effect=post_message))
    replies=[]
    input_channel=SimpleNamespace(label='input',readyState='open',send=lambda message:replies.append(json.loads(message)))
    pointer_channel=SimpleNamespace(label='pointer',readyState='open',send=lambda message:None)
    session=scene.WindowSession.__new__(scene.WindowSession)
    session.__dict__.update(source=scroll_src,epoch=1,token='token',jobs=set(),keyboard_jobs=set(),
                            channel=input_channel,disposed=False,pending_motion=None,pending_scroll=None,
                            scroll_received=0,hover_received=0,motion_job=None,
                            desktop=SimpleNamespace(input_retired=False,closed=False,input=SimpleNamespace()))
    async def immediate(fun,*args):
        return fun(*args)
    session.run=immediate
    with patch.object(scene,'bounds',return_value=scroll_src.box),patch.object(scene,'identity',return_value=scroll_src.ident),\
         patch.object(window_controls,'user',win),\
         patch.object(window_controls,'_SCROLL_TARGET_CACHE',(0,0,0,0,False,0.0)):
        assert session.dispatch(dict(type='winMotion',kind='scrollBy',window='token',seq=1,total=600,x=.5,y=.5),pointer_channel)
        assert session.dispatch(dict(type='winMotion',kind='scrollBy',window='token',seq=2,total=1200,x=.5,y=.5),pointer_channel)
        assert session.dispatch(dict(type='winMotion',kind='scrollBy',window='token',seq=3,total=float('nan'),x=.5,y=.5),pointer_channel)
        assert session.scroll_received==2 and session.pending_scroll['seq']==2
        await session.motion_job
        assert posted==[] and scroll_src.scroll_progress==(2,0)
        assert session.dispatch(dict(type='winAct',kind='scrollBy',window='token',id='chk',seq=3,total=1200,x=.5,y=.5),input_channel)
        await asyncio.gather(*session.jobs)
        assert posted==[960,240] and scroll_src.scroll_progress==(3,1200)
        assert replies[-1]=={'type':'appsReply','id':'chk','ok':True}
        assert session.dispatch(dict(type='winAct',kind='scrollBy',window='token',id='stale',seq=2,total=600,x=.5,y=.5),input_channel)
        await asyncio.gather(*session.jobs)
        assert posted==[960,240] and replies[-1]=={'type':'appsReply','id':'stale','ok':True}


if __name__=='__main__':
    import asyncio
    asyncio.run(verify_stale_terminal_scroll_and_ended_track())
    asyncio.run(verify_coalesced_scroll_session())
    asyncio.run(verify_transactional_app_switch())
    print('Late reliable scroll tails are discarded and a stopped native track can safely return to desktop.')
