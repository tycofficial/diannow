"""Background video suspends only its own producer, never audio or input."""
import contextlib
import io
from types import SimpleNamespace
from rtc_agent import DesktopSession

states=[]
session=DesktopSession.__new__(DesktopSession)
session.pc=SimpleNamespace(connectionState='connected');session.closed=False
session.track=SimpleNamespace(set_streaming=states.append,sent=120,readyState='live',delivery=SimpleNamespace(receiver_feedback=lambda *args,**kwargs:None))
session.video_sender=SimpleNamespace(_RTCRtpSender__rtp_task=SimpleNamespace(done=lambda:False),_RTCRtpSender__packet_count=200)
session.video_enabled=True;session.media_progress=((120,200),0)
session.set_video_enabled(False)
assert states==[False] and session.media_progress is None
assert session.media_failure(now=1000) is None,'Intentional pause is not a dead media worker'
session.set_video_enabled(True)
assert states[-1] is True and session.media_failure(now=1001) is None
assert session.media_failure(now=1009)=='video-sender-stalled','Unchanged visible state must not reset its health deadline'
session.media_progress=((120,200),0);session.set_video_enabled(True)
assert session.media_progress==((120,200),0)
session.last_report_log=0;session.session_id='visibility-test'
session.track.delivery_diagnostics=lambda:{}
with contextlib.redirect_stdout(io.StringIO()):
    session.report_receiver({'receiverReport':{'viewerVisible':0,'videoPaused':1}},now=10)
assert not session.video_enabled and states[-1] is False,'Version16 hidden reports must also stop wasted video encoding'
with contextlib.redirect_stdout(io.StringIO()):
    session.report_receiver({'receiverReport':{'viewerVisible':0,'videoRequestedEnabled':1}},now=16)
assert session.video_enabled and states[-1] is True,'An explicit requested state takes precedence over visibility'
# A visible window uses the same video socket but does not request a desktop.
from rtc_agent import DesktopTrack
from unittest.mock import patch
seen=[]
session.turn_flow={'directFeedback':lambda *args,**kw:seen.append((args,kw))}
session.track.window_frames=SimpleNamespace(source=object())
session.owner=SimpleNamespace(quiet_power=SimpleNamespace(is_quiet=True))
session.state_gate=SimpleNamespace(allows_legacy=lambda _:False)
session.video_enabled=False
session.video_sender.transport=session.pc.sctp=SimpleNamespace()
session.pc.sctp.transport=session.video_sender.transport
sample={'viewerVisible':1,'videoRequestedEnabled':0,'heartbeatSample':101,
        'heartbeatMs':1020,'controlAckMs':2000,'mbps':.5,'videoIceRttMs':50,'videoIceResponses':4}
def report(**changes):
    session.report_receiver({'receiverReport':{**sample,**changes}},now=17)
with patch('rtc_agent.time.perf_counter',return_value=100):
    report(viewerVisible=0)
    assert not seen and not hasattr(session.track,'control_priority_until')
    session.track.window_frames.source=None
    report()
    assert not seen
    session.track.window_frames.source=object()
    report(heartbeatSample=100,controlAckMs=12,bufferMs=1020)
    assert not hasattr(session.track,'control_priority_until')
    report()
    assert not session.video_enabled and len(seen)==2
    assert seen[-1]==((1020,.5,None),{'sample':101})
    assert session.track.control_priority_until==102.5
    session.track.frame_samples=[(100,1)]
    assert .049<DesktopTrack.control_capture_delay(session.track,100.05)<.051
    assert DesktopTrack.control_capture_delay(session.track,100.15)==0
    session.track.frame_samples=[(102.49,2)]
    assert DesktopTrack.control_capture_delay(session.track,102.51)==0
    session.track.frame_samples.clear()
    assert DesktopTrack.control_capture_delay(session.track,100)==0
    session.track.control_priority_until=0
    report()
    assert session.track.control_priority_until==0,'Stale heartbeats must not prolong throttling'
    session.pc.sctp=None
    report(heartbeatSample=102,heartbeatMs=10)
    assert seen[-1]==((50,.5,None),{'sample':4})
    session.loop_delays=[]
    session.media_progress=None
    session.record_loop_delay(110,.32)
    assert session.track.control_priority_until==111.5
    session.owner.quiet_power.is_quiet=False
    session.record_loop_delay(120,.5)
    report(heartbeatSample=103)
    assert session.track.control_priority_until==111.5
print('Verified active-window pacing and bounded quiet-mode control priority.')
print('Verified per-session video suspension, hidden legacy compatibility, resume grace and persistent visible-stall detection. No desktop or network IO.')
