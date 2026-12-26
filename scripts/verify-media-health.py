"""Dead video workers must not leave an apparently connected zombie session."""
import asyncio
import json
import time
from threading import Event
from types import SimpleNamespace
import av
import numpy as np
from rtc_agent import DesktopAgent,DesktopCaptureUnavailable,DesktopSession,DesktopTrack,SharedFrameSource

def session():
    value=DesktopSession.__new__(DesktopSession)
    value.closed=False;value.pc=SimpleNamespace(connectionState='connected')
    value.track=SimpleNamespace(readyState='live',sent=60)
    value.video_sender=SimpleNamespace(_RTCRtpSender__rtp_task=SimpleNamespace(done=lambda:False),_RTCRtpSender__packet_count=100)
    return value

active=session()
assert active.media_failure(now=0) is None
for now in range(1,20):
    active.track.sent+=60;active.video_sender._RTCRtpSender__packet_count+=120
    assert active.media_failure(now=now) is None
assert active.media_failure(now=26.9) is None
assert active.media_failure(now=27)=='video-sender-stalled','A hung capture/encoder must time out even while control remains connected'
active.video_sender._RTCRtpSender__packet_count+=1
assert active.media_failure(now=28) is None,'Packets still draining a large frame count as real progress'
active.pc.connectionState='disconnected'
assert active.media_failure(now=100) is None,'ICE recovery uses the separate disconnection grace period'
active.pc.connectionState='connected'
assert active.media_failure(now=101) is None,'A recovered transport receives a fresh progress window'
active.video_sender._RTCRtpSender__rtp_task=SimpleNamespace(done=lambda:True)
assert active.media_failure(now=101)=='video-sender-ended'
active.video_sender._RTCRtpSender__rtp_task=SimpleNamespace(done=lambda:False);active.track.readyState='ended'
assert active.media_failure(now=101)=='video-track-ended'

stalled=session()
assert stalled.media_failure(now=0) is None
stalled.track.sent+=60
assert stalled.media_failure(now=8)=='video-sender-stalled','Raw capture alone may not advance the RTP watchdog'
stalled.track.capture_recovery_started=6
stalled.track.capture_recovery_limit=12
assert stalled.media_failure(now=10) is None
assert stalled.media_failure(now=18)=='video-sender-stalled','A transient capture recovery gets bounded extra time'


def verify_native_window():
    active = session()
    active.session_id = 'synthetic-window'
    active.video_enabled = False
    requests = []
    endings = []
    source = SimpleNamespace(closed=False)
    stream = SimpleNamespace(source=source, relayed=False, refresh_interval=12,
                             request_refresh=lambda target: requests.append(target) is None)
    active.track.window_frames = stream
    active.window_scene = SimpleNamespace(active=True, source=source, ended=endings.append)
    assert active.media_failure(now=0) is None
    assert active.media_failure(now=2.9) is None
    assert active.media_failure(now=3)=='window-video-sender-stalled'
    assert not active.expired(), 'A stalled window must not close when another viewer connects'
    active.recover_stalled_window(now=3)
    active.recover_stalled_window(now=5.9)
    assert requests==[source] and not endings, 'Only one refresh on a stalled interval'
    active.video_sender._RTCRtpSender__packet_count+=1
    assert active.media_failure(now=6) is None, 'The existing stream recovered'
    assert active.media_failure(now=9)=='window-video-sender-stalled'
    active.recover_stalled_window(now=9)
    active.recover_stalled_window(now=12)
    assert requests==[source,source] and len(endings)==1
    assert not active.closed and active.pc.connectionState=='connected'

    stream.source=active.window_scene.source=SimpleNamespace(closed=False)
    stream.relayed=True
    assert active.media_failure(now=20) is None
    assert active.media_failure(now=33.9) is None, 'Static relayed source may send at its refresh interval'
    assert active.media_failure(now=34)=='window-video-sender-stalled'
    stream.source=None
    assert active.media_failure(now=38) is None and active.media_window_source is None


async def verify_capture_shutdown():
    agent = DesktopAgent.__new__(DesktopAgent)
    agent.sessions = []
    agent.capture_job = agent.capture_idle_timer = None
    agent.refresh = 60
    agent.capture_ready_rate = 0
    order = []
    entered, finish = Event(), Event()

    async def close_media_devices():
        pass

    def slow_stop():
        entered.set()
        assert finish.wait(2), 'DXcam stop blocked the event loop'
        order.append('camera stopped')

    agent.media_devices = SimpleNamespace(close=close_media_devices)
    agent.audio_router = SimpleNamespace(close=lambda: None)
    agent.input = SimpleNamespace(disable=lambda: None)
    agent.frame_source = SimpleNamespace(close=lambda: order.append('source closed'))
    agent.camera = SimpleNamespace(stop=slow_stop, release=lambda: order.append('camera released'))
    close = asyncio.create_task(agent.close())
    try:
        assert await asyncio.to_thread(entered.wait, 1) and not close.done()
        close.cancel()
        await asyncio.sleep(0)
        assert not close.done(), 'The device gate must wait for the native producer to stop'
    finally:
        finish.set()
        result = await asyncio.gather(close, return_exceptions=True)
    assert isinstance(result[0], asyncio.CancelledError)
    assert order == ['source closed', 'camera stopped', 'camera released']


async def verify_fast_source_handoff():
    # The old desktop worker stays blocked until AFTER a new window was sent.
    entered,release=Event(),Event()
    class StuckDesktop:
        def get_yuv(self,*_):
            entered.set()
            assert release.wait(3)
            raise DesktopCaptureUnavailable('old desktop stopped')
    class WindowFrames:
        source=None
        def attach(self,src):self.source=src
        async def next_frame(self,src):
            assert src is self.source
            return av.VideoFrame(36,60,'yuv420p')
    for hardware in (False,True):
        entered.clear();release.clear()
        track=DesktopTrack(object() if hardware else None,64,48,60,frame_source=StuckDesktop())
        track.window_frames=WindowFrames()
        pending=asyncio.create_task(track.recv())
        try:
            assert await asyncio.to_thread(entered.wait,1)
            track.set_streaming(False)
            track.set_window_source(object())
            frame=await asyncio.wait_for(pending,.75)
            assert (frame.width,frame.height)==(36,60) and track.sent==1
            assert not release.is_set() and track.capture_recovery_started is None
        finally:
            release.set()
            track.stop()
            await asyncio.gather(pending,return_exceptions=True)
            await asyncio.to_thread(track.capture_pool.shutdown)

    # Stopping the shared producer also releases its condition wait.
    source=SharedFrameSource(SimpleNamespace(stop=lambda:None))
    source.reader=object()
    waiting=Event()
    wait_for=source.condition.wait_for
    def wait(*args,**kwargs):
        waiting.set()
        return wait_for(*args,**kwargs)
    source.condition.wait_for=wait
    snapshot=asyncio.create_task(asyncio.to_thread(source.snapshot))
    try:
        assert await asyncio.to_thread(waiting.wait,1)
        source.stop_capture()
        try:await asyncio.wait_for(snapshot,.75)
        except DesktopCaptureUnavailable:pass
        else:raise AssertionError('stopped source served an old frame')
    finally:source.close()


async def verify_display_admission():
    agent=DesktopAgent.__new__(DesktopAgent)
    agent.closed=False
    agent.display_changing=True
    agent.wifi_access_allowed=lambda:True
    loop=asyncio.get_running_loop()
    pending=loop.create_future()
    agent.display_switch=SimpleNamespace(pending={'task':pending})
    waiter=asyncio.create_task(agent.wait_for_display(time.monotonic()+1))
    await asyncio.sleep(0)
    assert not waiter.done()
    agent.display_changing=False
    pending.set_result(None)
    await asyncio.wait_for(waiter,.75)
    agent.display_changing=True
    pending=agent.display_switch.pending['task']=loop.create_future()
    try:await agent.wait_for_display(time.monotonic()+.03)
    except RuntimeError as err:assert '显示器切换' in str(err)
    else:raise AssertionError('stuck driver admitted a new viewer')
    assert not pending.done(),'an offer timeout must never cancel display teardown'
    waiter=asyncio.create_task(agent.wait_for_display(time.monotonic()+1))
    await asyncio.sleep(0)
    agent.wifi_access_allowed=lambda:False
    agent.display_changing=False
    pending.set_result(None)
    try:await waiter
    except RuntimeError as err:assert '权限' in str(err)
    else:raise AssertionError('access changed while waiting')


async def main():
    await verify_display_admission()
    await verify_fast_source_handoff()
    verify_native_window()
    await verify_capture_shutdown()
    closed_agent = DesktopAgent.__new__(DesktopAgent)
    closed_agent.closed = True
    try:
        await closed_agent.answer({'viewerId': 'after-failed-idle-cleanup'})
    except RuntimeError as error:
        assert 'closing' in str(error)
    else:
        raise AssertionError('The stopped capture owner must reject new offers.')

    track=DesktopTrack(None,64,48,60,frame_source=SimpleNamespace())
    track.frame_timeout=.02
    track.prefetch=asyncio.get_running_loop().create_future()
    try:
        try:await asyncio.wait_for(track.recv(),.5)
        except RuntimeError as error:assert 'stalled' in str(error)
        else:raise AssertionError('A permanently pending dead-worker future must fail')
        assert track.sent==0,'Timed-out preparation must never be counted as delivered FPS'
    finally:track.stop()
    class RecoveringSource:
        def __init__(self):
            self.calls=0
            self.grabs=self.conversions=0
        def get_yuv(self,*_):
            self.calls+=1
            if self.calls==1:
                raise DesktopCaptureUnavailable('synthetic DXGI restart')
            return np.zeros((48,64,4),dtype=np.uint8),time.perf_counter(),0,0

    track=DesktopTrack(None,64,48,60,frame_source=RecoveringSource())
    try:
        frame=await asyncio.wait_for(track.recv(),1)
        assert isinstance(frame,av.VideoFrame) and frame.opaque['captureResumed'] is True
        assert track.capture_recovery_started is None and track.sent==1 and track.readyState=='live'
        next_frame=await asyncio.wait_for(track.recv(),1)
        assert 'captureResumed' not in next_frame.opaque and track.sent==2
    finally:
        track.stop()
    print(json.dumps({'terminalVideoSenderDetected':True,'hungVideoWorkerBoundSeconds':8,'connectedDataCannotMaskDeadVideo':True,'pendingPreparationTimedOut':True,'transientCaptureKeepsSameTrack':True,'desktopCaptured':False,'networkTraffic':False}))

asyncio.run(main())
