"""A hidden desktop frees DXGI independently of other viewers and media."""
import asyncio
from types import SimpleNamespace
from threading import Event
from rtc_agent import DesktopAgent, DesktopSession, DesktopTrack


class Camera:
    def __init__(self):
        self.is_capturing=False
        self.starts=[]
        self.stops=0
        self.stop_entered=Event()
        self.finish_stop=Event()
        self.finish_stop.set()

    def start(self, target_fps, video_mode):
        assert video_mode
        self.starts.append(target_fps)
        self.is_capturing=True

    def stop(self):
        self.stops+=1
        self.stop_entered.set()
        assert self.finish_stop.wait(3)
        self.is_capturing=False


class Track:
    def __init__(self,fps):
        self.fps=fps
        self.streaming=False
        self.sent=0
    def set_streaming(self,enabled):
        self.streaming=enabled


class Pipeline:
    def __init__(self):self.refreshes=0
    def invalidate(self):self.refreshes+=1


async def main():
    agent=DesktopAgent.__new__(DesktopAgent)
    camera=agent.camera=Camera()
    agent.refresh=120;agent.closed=False;agent.sessions=[]
    agent.capture_rate=agent.capture_ready_rate=0
    agent.capture_job=agent.capture_idle_timer=None
    agent.frame_source=SimpleNamespace(refresh=0,stop_capture=camera.stop)
    def session(fps,visible):
        s=DesktopSession.__new__(DesktopSession)
        s.track=Track(fps);s.owner=agent;s.video_enabled=visible;s.closed=False
        s.pc=SimpleNamespace(connectionState='connected')
        s.video_sender=SimpleNamespace(_encoded_pipeline=Pipeline())
        agent.sessions.append(s)
        return s
    async def settle():
        if agent.capture_job is not None:await agent.capture_job
    left,right=session(60,True),session(120,False)
    await agent.update_capture_demand()
    assert camera.starts==[60] and left.track.streaming and not right.track.streaming
    right.set_video_enabled(True);await settle()
    assert camera.starts==[60,120] and left.track.streaming and right.track.streaming
    assert right.video_sender._encoded_pipeline.refreshes==0, 'The first enabled IDR is already fresh.'
    left.track.sent=right.track.sent=1
    left.set_video_enabled(False)
    assert right.track.streaming and not left.track.streaming and camera.stops==0
    right.set_video_enabled(False)
    timer=agent.capture_idle_timer
    for _ in range(8):
        right.set_video_enabled(False)
        assert agent.capture_idle_timer is timer
    # A rapid tab switch must cancel the pending stop.
    left.set_video_enabled(True)
    await asyncio.sleep(.46)
    assert camera.stops==0 and left.track.streaming
    left.set_video_enabled(False)
    await asyncio.sleep(.46);await settle()
    assert camera.stops==1 and not camera.is_capturing
    # A window preview owns its own capture, independent of the desktop producer.
    left.window_scene=SimpleNamespace(active=True)
    left.set_video_enabled(True)
    assert not left.track.streaming and camera.starts==[60,120]
    left.window_scene.active=False
    left.set_video_enabled(True);await settle()
    assert camera.starts==[60,120,60] and left.track.streaming
    # A foreground request racing the hardware stop waits for the fresh start.
    camera.stop_entered.clear();camera.finish_stop.clear()
    left.set_video_enabled(False);agent.update_capture_demand(immediate=True)
    assert await asyncio.to_thread(camera.stop_entered.wait,1)
    right.set_video_enabled(True)
    assert not right.track.streaming
    camera.finish_stop.set();await settle()
    assert right.track.streaming and camera.starts[-1]==120 and camera.stops==2
    for _ in range(5):right.set_video_enabled(True)
    assert right.video_sender._encoded_pipeline.refreshes==1
    # Display switch owns stop/start while the topology is changing.
    agent.display_changing=True;agent.update_capture_demand()
    assert not right.track.streaming and agent.capture_job is None
    right.set_video_enabled(False);right.set_video_enabled(True)
    assert not right.track.streaming and len(camera.starts)==4
    agent.display_changing=False;agent.update_capture_demand()
    assert right.track.streaming
    # A newly authorized, visible offer can prewarm before its track exists.
    right.closed=True;starter=session(60,True);starter.track=None;starter.starting_capture_fps=60
    agent.update_capture_demand(immediate=True);await settle()
    assert camera.stops==2
    starter.closed=True;agent.update_capture_demand(immediate=True);await settle()
    assert camera.stops==3 and not camera.is_capturing
    agent.closed=True;agent.update_capture_demand()
    assert agent.capture_job is None and agent.capture_idle_timer is None
    # A pending start already admitted before the topology barrier must finish.
    # Drive a native start inside a gated worker, then fail the native topology
    # change and verify that the original output is restarted and ungated.
    agent.closed=False;right.closed=False
    entered,release=Event(),Event()
    native_start=agent.ensure_capture_rate
    def gated(rate):
        entered.set();assert release.wait(3);native_start(rate)
    agent.ensure_capture_rate=gated
    agent.update_capture_demand()
    assert await asyncio.to_thread(entered.wait,1)
    def failed_apply():
        assert not camera.is_capturing
        raise OSError('synthetic display failure')
    switching=asyncio.create_task(agent.reconfigure_display_capture(failed_apply))
    await asyncio.sleep(.01)
    assert agent.display_changing and not right.track.streaming
    release.set()
    try:await switching
    except OSError:pass
    else:raise AssertionError('Expected native display failure')
    await settle()
    assert not agent.display_changing and camera.is_capturing and right.track.streaming
    # A prior failed operation must also unfreeze the display without applying it.
    async def failed_worker():raise OSError('previous camera operation failed')
    agent.capture_job=asyncio.create_task(failed_worker())
    try:await agent.reconfigure_display_capture(lambda:1/0)
    except OSError:pass
    else:raise AssertionError('Expected pending worker failure')
    assert not agent.display_changing
    agent.capture_job=None
    # The producer should stop while audio/ICE cleanup is still outstanding.
    right.input=SimpleNamespace(release_owner=lambda sid:None)
    right.window_scene=None;right.session_id='last-visible';right.watchdog=None
    right.mic_task=right.mic_sink=right.audio_track=right.media_setup_task=None
    agent.audio_router=SimpleNamespace(set_microphone=lambda sid,on:None)
    last_audio=asyncio.Event()
    async def slow_close():await last_audio.wait()
    right.wifi_audio=SimpleNamespace(close=slow_close)
    cleanup=asyncio.create_task(right._close())
    await asyncio.sleep(.02);await settle()
    assert right.closed and not cleanup.done() and not camera.is_capturing
    cleanup.cancel();await asyncio.gather(cleanup,return_exceptions=True)
    # An old in-flight raw read can fail during suspension. The sender must
    # survive and return a new frame on resume, even with the old job still running.
    track=DesktopTrack.__new__(DesktopTrack)
    track.streaming=asyncio.Event();track.streaming.set()
    began=asyncio.Event();release=asyncio.Event()
    async def read(epoch):
        if epoch==0:
            began.set();await release.wait();raise RuntimeError('old capture stopped')
        return 'fresh'
    track._read_streaming=read
    pending=asyncio.create_task(track.recv());await began.wait()
    track.set_streaming(False);release.set()
    await asyncio.sleep(.01)
    assert not pending.done()
    track.set_streaming(True)
    assert await asyncio.wait_for(pending,1)=='fresh'
    print('Verified last-hidden DXGI stop, independent foreground capture, window mode, '
          'debounce, resume during stop, stale-prefetch recovery, display exclusion, prewarm and close.')


if __name__=='__main__':asyncio.run(main())
