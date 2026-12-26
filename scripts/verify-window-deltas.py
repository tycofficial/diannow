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


def verify_window_startup():
    import windows_capture
    now=[0.]
    opened=[]
    paints=[]
    raises=[]
    restored=[]
    frame_at=[5.8]
    interrupt=[False]
    ident=(10,20)
    placement=SimpleNamespace(close=lambda:restored.append(True))
    raw_source=scene.WindowSource
    class Capture:
        def __init__(self,**options):
            self.options=options
            self.stopped=False
            opened.append(self)
        def event(self,fn):
            setattr(self,fn.__name__,fn)
            return fn
        def start_free_threaded(self):
            if interrupt[0]:self.on_closed()
            return self
        def stop(self):
            self.stopped=True
            self.on_closed()
        def emit(self):
            self.on_frame_arrived(SimpleNamespace(frame_buffer=np.full((64,80,4),80,np.uint8),timespan=1),self)
    def source(*args,**kwargs):
        result=raw_source(*args,**kwargs)
        def wait(delay):
            assert 0<=delay<=.12
            now[0]+=delay
            if now[0]>=frame_at[0]:result.capture.emit()
            return result.first.is_set()
        result.first.wait=wait
        return result
    def select(current=lambda:True):
        return scene.open_selected_window(1,ident,placement,None,current)
    def reset():
        opened.clear();paints.clear();raises.clear();restored.clear()
        now[0]=0.
    with patch.object(windows_capture,'WindowsCapture',Capture),patch.object(scene,'WindowSource',side_effect=source), \
         patch.object(scene,'time',SimpleNamespace(monotonic=lambda:now[0],perf_counter=lambda:now[0])), \
         patch.object(scene,'identity',return_value=ident), \
         patch.object(scene,'reveal_window',side_effect=lambda *args:raises.append(args)), \
         patch.object(scene,'request_paint',side_effect=lambda *args:paints.append(args)):
        result=select()
        assert 5.8<=now[0]<6.5 and len(opened)==2 and opened[0].stopped and not restored
        assert opened[0].options['secondary_window'] is True
        assert opened[1].options==dict(window_hwnd=1,cursor_capture=False)
        assert raises==[(1,ident)] and paints==[(1,ident)]*2
        # A replacement may close during initialization. Its delayed callbacks
        # must not terminate the restored source or the subsequent generation.
        interrupt[0]=True
        assert not result.renew_capture() and not result.closed and opened[2].stopped
        interrupt[0]=False
        assert result.renew_capture() and result.capture is opened[3]
        opened[2].emit();opened[2].on_closed()
        assert result.serial==1 and not result.closed
        opened[3].emit()
        assert result.serial==2
        result.close()
        assert restored==[True] and all(x.stopped for x in opened)
        reset()
        frame_at[0]=0.
        result=select()
        assert len(opened)==1 and not raises and not paints and now[0]<=.12
        result.close()
        # Cancellation and HWND reuse must both prevent reveal or replacement.
        frame_at[0]=100.
        for stale in ('cancel','identity','timeout'):
            reset()
            with patch.object(scene,'identity',side_effect=lambda hwnd:(3,4) if stale=='identity' and now[0]>.45 else ident):
                try:select(lambda:stale!='cancel' or now[0]<.45)
                except ValueError as exc:
                    assert str(exc)=={'cancel':'已取消切换窗口','identity':'应用窗口已经关闭',
                                      'timeout':'Windows 未提供此窗口的画面'}[stale]
                else:raise AssertionError(stale)
            if stale=='timeout':assert len(opened)==2 and now[0]==6.5
            else:assert len(opened)==1 and not raises and now[0]<.6
            assert all(x.stopped for x in opened) and restored==[True]
    print('Same-HWND compatibility retry, delayed first frame, cancellation, stale callbacks and timeout verified.')

verify_window_startup()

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


def verify_window_placement_restore():
    import contextlib
    import window_viewport as vp

    primary = {'name': 'PHYS1', 'attached': True, 'primary': True, 'virtual': False, 'independent': False,
               'bounds': (0, 0, 1920, 1080), 'work': (0, 0, 1920, 1040)}
    secondary = {'name': 'PHYS2', 'attached': True, 'primary': False, 'virtual': False, 'independent': False,
                 'bounds': (1920, 0, 2560, 1440), 'work': (1920, 0, 2560, 1400)}
    virtual = {'name': 'VIRT1', 'attached': True, 'primary': False, 'virtual': True, 'independent': True,
               'bounds': (4480, 0, 3840, 2160), 'work': (4480, 0, 3840, 2160)}
    active_displays = [primary, secondary, virtual]

    state = {}
    calls = []
    now = [100.0]

    def fake_monotonic():
        return now[0]

    def fake_sleep(dt):
        now[0] += max(dt, .01)

    def fake_work_area(bounds):
        for d in active_displays:
            if tuple(d['bounds']) == tuple(bounds):
                return d['work']
        return bounds

    class FakeUser:
        def GetWindowPlacement(self, hwnd, ptr):
            st = state[hwnd]
            p = ptr._obj
            p.show = st['show']
            p.flags = st.get('flags', 0)
            nx, ny, nw, nh = st['normal']
            p.normal.left, p.normal.top, p.normal.right, p.normal.bottom = nx, ny, nx + nw, ny + nh
            return 1

        def SetWindowPlacement(self, hwnd, ptr):
            p = ptr._obj
            rect = (p.normal.left, p.normal.top, p.normal.right - p.normal.left, p.normal.bottom - p.normal.top)
            calls.append(('SetWindowPlacement', hwnd, p.show, rect))
            state[hwnd]['rect'] = rect
            state[hwnd]['zoomed'] = (p.show == 3)
            return 1

        def GetWindowRect(self, hwnd, ptr):
            st = state[hwnd]
            if st['rect'] is None:
                return 0
            x, y, width, height = st['rect']
            r = ptr._obj
            r.left, r.top, r.right, r.bottom = x, y, x + width, y + height
            return 1

        def SetWindowPos(self, hwnd, _after, x, y, width, height, flags):
            st = state[hwnd]
            calls.append(('SetWindowPos', hwnd, (x, y, width, height), flags))
            hook = st.get('on_move')
            if hook:
                hook(hwnd, (x, y, width, height))
            if st.get('dpi_mismatch_once'):
                st['dpi_mismatch_once'] = False
                st['rect'] = (x, y, width + 80, height + 40)
            else:
                st['rect'] = (x, y, width, height)
            return 1

        def IsZoomed(self, hwnd):
            return 1 if state[hwnd]['zoomed'] else 0

        def IsIconic(self, hwnd):
            return 1 if state[hwnd].get('iconic') else 0

        def IsWindow(self, hwnd):
            return 1 if state[hwnd].get('alive', True) else 0

        def IsWindowVisible(self, hwnd):
            return 1 if state[hwnd].get('visible', True) else 0

        def ShowWindowAsync(self, hwnd, cmd):
            calls.append(('ShowWindowAsync', hwnd, cmd))
            if cmd == 4:
                state[hwnd]['zoomed'] = False
            elif cmd == 3:
                state[hwnd]['zoomed'] = True
            return 1

    fake_user = FakeUser()
    ident_map = {}

    def fake_identity(hwnd):
        return ident_map.get(hwnd, (0, 0))

    vp.WindowPlacement.claimed.clear()
    vp.WindowPlacement._window_locks.clear()
    try:
        with patch.object(vp, 'user', fake_user), \
             patch.object(vp, 'identity', side_effect=fake_identity), \
             patch.object(vp, 'displays', side_effect=lambda: list(active_displays)), \
             patch.object(vp, 'monitor_work_area', side_effect=fake_work_area), \
             patch.object(vp, 'physical_pixels', contextlib.nullcontext), \
             patch.object(vp.time, 'monotonic', side_effect=fake_monotonic), \
             patch.object(vp.time, 'sleep', side_effect=fake_sleep):
            # 1. Normal window on secondary physical desktop + DPI reapply on return.
            ident_map[1] = (10, 1)
            state[1] = {'rect': (2100, 120, 1200, 800), 'normal': (2100, 120, 1200, 800),
                        'show': 1, 'zoomed': False, 'dpi_mismatch_once': True}
            p1 = vp.WindowPlacement(1, (10, 1))
            state[1]['rect'] = (4600, 100, 2560, 1440)  # moved to virtual screen
            calls.clear()
            p1.close()
            assert state[1]['rect'] == (2100, 120, 1200, 800) and not state[1]['zoomed']
            assert [c[0] for c in calls] == ['SetWindowPos', 'SetWindowPos']

            # 2. Maximized window on secondary physical desktop restores normal size then maximizes.
            ident_map[2] = (20, 2)
            state[2] = {'rect': (1912, -8, 2576, 1416), 'normal': (2050, 100, 1100, 750),
                        'show': 3, 'zoomed': True}
            p2 = vp.WindowPlacement(2, (20, 2))
            state[2]['rect'] = (4600, 100, 2560, 1440)
            state[2]['zoomed'] = False
            calls.clear()
            p2.close()
            assert state[2]['rect'] == (2050, 100, 1100, 750) and state[2]['zoomed'] is True
            assert [c[:2] for c in calls] == [('SetWindowPos', 2), ('ShowWindowAsync', 2)]
            assert calls[-1][2] == 3

            # 3. Window originally on virtual display falls back to primary work area.
            ident_map[3] = (30, 3)
            state[3] = {'rect': (4700, 200, 1400, 900), 'normal': (4700, 200, 1400, 900),
                        'show': 1, 'zoomed': False}
            p3 = vp.WindowPlacement(3, (30, 3))
            calls.clear()
            p3.close()
            assert vp.centered_on(state[3]['rect'], primary['bounds'])
            assert state[3]['rect'] == (260, 70, 1400, 900)

            # 4. Disconnected original physical display falls back to primary work area.
            ident_map[4] = (40, 4)
            state[4] = {'rect': (2200, 150, 1000, 700), 'normal': (2200, 150, 1000, 700),
                        'show': 1, 'zoomed': False}
            p4 = vp.WindowPlacement(4, (40, 4))
            state[4]['rect'] = (4600, 100, 2560, 1440)
            active_displays[:] = [primary, virtual]
            calls.clear()
            p4.close()
            assert state[4]['rect'] == (460, 170, 1000, 700)
            active_displays[:] = [primary, secondary, virtual]

            # 5. Multi-viewer lease keeps window on virtual screen until the last viewer exits.
            ident_map[5] = (50, 5)
            state[5] = {'rect': (100, 80, 1000, 700), 'normal': (100, 80, 1000, 700),
                        'show': 1, 'zoomed': False}
            v1 = vp.WindowPlacement(5, (50, 5))
            v2 = vp.WindowPlacement(5, (50, 5))
            state[5]['rect'] = (4600, 100, 2560, 1440)
            calls.clear()
            v1.close()
            assert not calls and state[5]['rect'] == (4600, 100, 2560, 1440)
            v2.close()
            assert state[5]['rect'] == (100, 80, 1000, 700) and (5, (50, 5)) not in vp.WindowPlacement.claimed

            # 6. Closed/hidden-to-tray or recycled HWND is never resurrected or moved.
            ident_map[6] = (60, 6)
            state[6] = {'rect': (120, 90, 900, 600), 'normal': (120, 90, 900, 600),
                        'show': 1, 'zoomed': False, 'visible': True}
            p6 = vp.WindowPlacement(6, (60, 6))
            state[6]['rect'] = (4600, 100, 2560, 1440)
            state[6]['visible'] = False
            calls.clear()
            p6.close()
            assert not calls

            ident_map[7] = (70, 7)
            state[7] = {'rect': (120, 90, 900, 600), 'normal': (120, 90, 900, 600),
                        'show': 1, 'zoomed': False}
            p7 = vp.WindowPlacement(7, (70, 7))
            ident_map[7] = (999, 9)  # recycled HWND
            calls.clear()
            p7.close()
            assert not calls

            # 7. Restoring one window does not block another session's window.
            entered, release = threading.Event(), threading.Event()
            ident_map[8] = (80, 8)
            ident_map[9] = (90, 9)
            state[8] = {'rect': (100, 100, 800, 600), 'normal': (100, 100, 800, 600),
                        'show': 1, 'zoomed': False,
                        'on_move': lambda *_: (entered.set(), release.wait(2))}
            state[9] = {'rect': (150, 120, 800, 600), 'normal': (150, 120, 800, 600),
                        'show': 1, 'zoomed': False}
            p8 = vp.WindowPlacement(8, (80, 8))
            state[8]['rect'] = (4600, 100, 2560, 1440)
            worker = threading.Thread(target=p8.close)
            worker.start()
            assert entered.wait(1)
            p9 = vp.WindowPlacement(9, (90, 9))
            p9.close()
            release.set()
            worker.join(2)
            assert not worker.is_alive() and state[8]['rect'] == (100, 100, 800, 600)
    finally:
        vp.WindowPlacement.claimed.clear()
        vp.WindowPlacement._window_locks.clear()
    print('WindowPlacement restore (normal, maximized, virtual/invalid fallback, leases, identity/visibility, non-blocking) verified.')


async def verify_priority_desktop_return():
    import asyncio
    import json
    replies,states=[],[]
    channel=SimpleNamespace(label='input',readyState='open',send=lambda m:replies.append(json.loads(m)))
    desktop=SimpleNamespace(track=None,session_id='return',set_video_enabled=states.append,
                            input=SimpleNamespace(release_owner=lambda *_:None))
    session=scene.WindowSession(desktop)
    pending=[asyncio.get_running_loop().create_future() for _ in range(8)]
    session.jobs.update(pending)
    try:
        session.active=True
        desktop.track=SimpleNamespace(width=640,height=480)
        assert session.dispatch({'type':'winEnd','id':'e','resume':True},channel)
        await asyncio.gather(*(session.jobs-set(pending)))
        assert states==[True] and not session.active
        assert replies==[{'type':'appsReply','id':'e','ok':True,'desktopSize':[640,480]}]
        assert all(not f.done() for f in pending)
    finally:
        for f in pending:f.cancel()
        session.close()


async def verify_disconnect_cleanup_closes_placement():
    import asyncio
    import json

    # 1. WindowSource.close() still closes placement even if control.stop() raises, and is idempotent.
    closed_placements = []
    fake_placement = SimpleNamespace(close=lambda: closed_placements.append(1))
    broken_source = scene.WindowSource.__new__(scene.WindowSource)
    broken_source.hwnd = 1; broken_source.ident = (1, 1); broken_source.closed = False
    broken_source.lock = threading.Lock(); broken_source.latest = None; broken_source._frame_pool = []
    broken_source.tree = None; broken_source.drag = None; broken_source.box = None
    broken_source.placement = fake_placement
    broken_source.control = SimpleNamespace(stop=lambda: (_ for _ in ()).throw(RuntimeError('stop failed')))
    broken_source.close()
    broken_source.close()
    assert closed_placements == [1]

    # 2. Closing a session while winSelect is in-flight still closes the late WindowSource.
    late_closed = threading.Event()
    started = threading.Event()
    proceed = threading.Event()
    late_source = SimpleNamespace(close=late_closed.set, placement=None)
    channel = SimpleNamespace(label='input', readyState='open', send=lambda _: None)
    desktop = SimpleNamespace(track=None, session_id='disc', input=SimpleNamespace(release_owner=lambda *_: None),
                              set_video_enabled=lambda *_: None)
    session = scene.WindowSession(desktop)

    def slow_open(*_):
        started.set()
        assert proceed.wait(2)
        return late_source

    try:
        with patch.object(scene, 'windows', return_value={'k': (10, (10, 1), 'App')}), \
             patch.object(scene, 'restore_if_minimized'), \
             patch.object(scene, 'open_selected_window', side_effect=slow_open):
            assert session.dispatch({'type': 'winSelect', 'id': 's1', 'key': 'k', 'renderProtocol': 2}, channel)
            assert await asyncio.to_thread(started.wait, 1)
            session.close()
            proceed.set()
            assert await asyncio.to_thread(late_closed.wait, 2)
    finally:
        proceed.set()
        session.close()

    # 3. watch_native detaches when channel closes without explicit winEnd.
    detached = []
    watch_session = scene.WindowSession.__new__(scene.WindowSession)
    watch_session.epoch = 3
    watch_session.source = SimpleNamespace(closed=False)
    watch_session.channel = SimpleNamespace(readyState='closed')
    watch_session.detach = lambda: detached.append(True)
    await watch_session.watch_native(3)
    assert detached == [True]
    print('Disconnect, in-flight winSelect cancellation, and capture cleanup placement release verified.')


if __name__=='__main__':
    import asyncio
    verify_window_placement_restore()
    asyncio.run(verify_stale_terminal_scroll_and_ended_track())
    asyncio.run(verify_coalesced_scroll_session())
    asyncio.run(verify_transactional_app_switch())
    asyncio.run(verify_priority_desktop_return())
    asyncio.run(verify_disconnect_cleanup_closes_placement())
    print('Late reliable scroll tails are discarded and a stopped native track can safely return to desktop.')
