"""Exercise delivery diagnostics using deterministic counters only."""
import contextlib
import io
import json
import time
from types import SimpleNamespace
from rtc_agent import DesktopTrack,DesktopSession

track=DesktopTrack(None,1280,720,60,'diagnostic-test')
try:
    track.delivery.fps=20;track.delivery.bandwidth=4000000;track.delivery.frame_bytes=20480
    track.frame_samples.extend([(0,0),(6,100),(7,120),(8,140),(9,160),(10,180)])
    values=track.delivery_diagnostics(now=10)
    assert values=={'deliveryFps':20,'estimatedMbps':4.0,'avgFrameKB':20.0,'actualFps':20.0,'deliveryTargetFps':60,'deliveryReason':'target-no-confirmed-congestion'}
    now=time.perf_counter();track.frame_samples.clear();track.frame_samples.extend([(now-2,10),(now,50)])
    session=DesktopSession.__new__(DesktopSession);session.session_id='diagnostic-test';session.last_report_log=0;session.track=track
    output=io.StringIO()
    with contextlib.redirect_stdout(output):session.report_receiver({'receiverReport':{'fps':19.8,'bufferMs':34}},now=10)
    report=json.loads(output.getvalue())
    assert report['deliveryFps']==60 and report['estimatedMbps']==4.0 and report['avgFrameKB']==20.0 and report['actualFps']==20.0
    assert report['receiverReport']=={'fps':19.8,'bufferMs':34}
    report_values={'fps':60,'receivedFps':60,'presentedFps':15,'videoReceivedDelta':60,'videoPresentedDelta':15,'videoPresentationSource':1,'videoPresentationAgeMs':120,'viewerVisible':1,'videoPaused':0}
    output=io.StringIO()
    with contextlib.redirect_stdout(output):session.report_receiver({'receiverReport':report_values},now=20)
    assert json.loads(output.getvalue())['receiverReport']==report_values,'Decoded, received and actually presented frames must remain distinguishable in logs'
    # A stalled decoder can refresh the active camera, never activate a new
    # one or refresh a session that no longer has accessory authorization.
    repairs=[]
    session.closed=session.input_retired=False
    session.camera_send=SimpleNamespace(enabled=False,request_keyframe=lambda:repairs.append(1))
    session.accessory_access=SimpleNamespace(allows=lambda scope:False)
    session.refresh_camera()
    session.camera_send.enabled=True
    session.refresh_camera()
    assert not repairs
    session.accessory_access=SimpleNamespace(allows=lambda scope:scope=='camera')
    session.camera_send.enabled=False
    session.refresh_camera()
    assert not repairs
    session.camera_send.enabled=True
    session.refresh_camera();session.refresh_camera()
    assert len(repairs)==1
    session.last_camera_repair-=4
    session.input_retired=True
    session.refresh_camera()
    assert len(repairs)==1
    session.input_retired=False
    session.refresh_camera()
    assert len(repairs)==2
    # 120 submissions include 60 real window updates and 60 idle refreshes.
    for i in range(121):
        track.record_present(SimpleNamespace(opaque={'windowVideo':True,'windowFresh':i%2==0}),i/120)
    assert track.fresh_fps(1)==60 and track.fresh_fps(2)==30
    track.invalidate_source()
    assert track.fresh_fps(2) is None
    # DXGI's video_mode publishes duplicate ticks, too.
    for i in range(121):
        track.frame_source.present_stamps[i]=(1,i//2)
        track.record_present(SimpleNamespace(opaque={'capturedAt':i}),i/120)
    assert track.fresh_fps(1)==60
    track.record_present(SimpleNamespace(opaque={}),3)
    assert track.fresh_fps(3) is None
    print('Delivery diagnostics verified: recent actual fps, REMB estimate, frame size and pacing cap. No desktop or network IO.')
finally:track.stop()
