"""Verify the shared camera sender against synthetic frames without opening devices."""
import asyncio
from pathlib import Path
import sys
import time
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent / 'paired-wifi'))
import camera_share
from stream_profile import camera_bitrate

assert camera_bitrate(1920,1080,30)==6_220_800
assert camera_bitrate(1920,1080,60)>camera_bitrate(1920,1080,30)
assert camera_bitrate(1920,1080,60,True)==3_200_000
assert camera_bitrate(1280,720,30)>2_000_000


from types import SimpleNamespace
import json
import camera_device
from camera_low_light import LowLight
from rtc_agent import DesktopSession


def verify_low_light():
    enhance=LowLight()
    frame=np.full((48,64,3),18,dtype=np.uint8)
    frame[:2,:2]=0
    frame[-2:,-2:]=255
    adjusted=enhance.enhance(frame,1.)
    assert int(adjusted[10,10,0])>=55
    assert (adjusted[0,0]==0).all() and (adjusted[-1,-1]==255).all()
    bright=np.full_like(frame,145)
    assert LowLight().enhance(bright,1.) is bright
    for i in range(1,20):
        adjusted=enhance.enhance(bright,1.+i*.25)
    assert adjusted is bright

    # Verify multi-frame temporal denoising reduces dark sensor shot noise without ghosting motion.
    rng=np.random.default_rng(7)
    base=np.full((128,160,3),24,dtype=np.float32)
    base[20:108,30:80]=58
    night_eng=LowLight(mode='night')
    single=night_eng.enhance(np.clip(base+rng.normal(0,3.5,base.shape),0,255).astype(np.uint8),1.0).copy()
    for i in range(1,16):
        noisy=np.clip(base+rng.normal(0,3.5,base.shape),0,255).astype(np.uint8)
        settled=night_eng.enhance(noisy,1.0+i*.033).copy()
    assert (settled[:,:,0]==settled[:,:,1]).all() and (settled[:,:,1]==settled[:,:,2]).all()
    assert float(np.std(settled[20:100,100:150,0])) < float(np.std(single[20:100,100:150,0]))*.68
    moved=base.copy()
    moved[30:90,100:140]=120
    after_move=night_eng.enhance(moved.astype(np.uint8),2.0).copy()
    assert float(np.mean(after_move[40:80,110:130,0])) > float(np.mean(settled[40:80,110:130,0]))+40

    # Off mode passes raw frames straight through untouched.
    night_eng.set_mode('off')
    raw=base.astype(np.uint8)
    assert night_eng.enhance(raw,2.2) is raw

    # Daytime clarity reduces lens glare black floor on real high-contrast bright scenes.
    day_scene=np.full((128,160,3),180,dtype=np.uint8)
    day_scene[:,:40]=32
    day_scene[:16,60:100]=255
    day_eng=LowLight(mode='auto')
    clear=day_eng.enhance(day_scene,1.0)
    assert int(np.mean(clear[:,10:30,0])) < 30 and int(clear[4,80,0]) >= 250

    # Hardware ISP safety: keep AUTO exposure (never force MANUAL), boost ISP gamma/BLC in dark, restore on exit.
    import camera_low_light as cll
    cam_state={cll.EXPOSURE:(-6,cll.MANUAL)}
    amp_state={cll.SHARPNESS:(2,cll.MANUAL),cll.GAMMA:(120,cll.MANUAL),cll.BACKLIGHT:(1,cll.MANUAL)}
    amp_ranges={cll.SHARPNESS:(0,7,1,2,cll.MANUAL),cll.GAMMA:(90,150,1,120,cll.MANUAL),cll.BACKLIGHT:(0,2,1,1,cll.MANUAL)}
    exp_writes=[]
    def fake_range(iface,prop):
        return (-11,-3,1,-6,cll.AUTO|cll.MANUAL) if iface=='cam' else amp_ranges[prop]
    def fake_read(iface,prop):
        return cam_state[prop] if iface=='cam' else amp_state[prop]
    def fake_write(iface,prop,val,flags):
        if iface=='cam':
            exp_writes.append((val,flags))
            cam_state[prop]=(val,flags)
        else:
            amp_state[prop]=(val,flags)
    with patch.object(cll,'_read_range',fake_range),patch.object(cll,'_read_prop',fake_read),patch.object(cll,'_write_prop',fake_write):
        hw=LowLight(('cam','amp'))
        assert cam_state[cll.EXPOSURE][1]==cll.AUTO
        assert all(flg==cll.AUTO for _,flg in exp_writes)
        hw.enhance(np.full((128,160,3),18,dtype=np.uint8),1.0)
        assert amp_state[cll.GAMMA][0]==150 and amp_state[cll.BACKLIGHT][0]==2 and amp_state[cll.SHARPNESS][0]==1
        assert cam_state[cll.EXPOSURE][1]==cll.AUTO
        hw.enhance(day_scene,2.0)
        hw.enhance(day_scene,2.7)
        assert amp_state[cll.GAMMA][0]==120 and amp_state[cll.BACKLIGHT][0]==1 and amp_state[cll.SHARPNESS][0]==4
        hw.restore()
        assert amp_state[cll.GAMMA]==(120,cll.MANUAL) and amp_state[cll.SHARPNESS]==(2,cll.MANUAL)
        assert cam_state[cll.EXPOSURE]==(-6,cll.MANUAL)


async def verify_driver():
    # Use the actual Python worker, shared frame, stop pipe and startup timer,
    # replacing only the native device. The first valid frame takes > 550 ms.
    spawn=asyncio.create_subprocess_exec
    stub="""
import sys,time
sys.path.insert(0,sys.argv[1])
sys.argv=sys.argv[1:]
import camera_device as dev
class Synthetic:
    def read(self):
        import numpy as np
        time.sleep(.70)
        return True,np.full((49,65,3),251,dtype=np.uint8)
    def release(self):pass
dev.open_windows_camera=lambda _,stopped=None: (Synthetic(),30)
raise SystemExit(dev.run_device())
"""
    async def fake(exe,flag,u,script,backend,*extra,**options):
        pythonw=Path(exe).with_name('pythonw.exe')
        return await spawn(str(pythonw) if pythonw.exists() else exe,flag,u,'-c',stub,str(Path(script).parent),backend,*extra,**options)
    with patch.object(asyncio,'create_subprocess_exec',fake):
        stopped=asyncio.get_running_loop().create_future()
        frames=[]
        def accept(pixels,*args):
            frames.append(pixels)
            stopped.set_result(None)
        assert await camera_device.read_stream('dshow',5.9,stopped,accept,lambda *_a,**_k:None)=='closed'
        assert len(frames)==1 and frames[0].shape==(50,66,4) and frames[0][48,64,0]==251
        assert await camera_device.read_stream('dshow',.1,asyncio.get_running_loop().create_future(),accept,lambda *_a,**_k:None)=='first_timeout'


async def verify_reopen():
    calls=[]
    class Light:
        active=False
        def start(self,notify):
            self.notify=notify;self.active=True;notify('on')
        def stop(self):
            self.active=False;self.notify('off')
    async def read(backend,limit,stopped,publish,event):
        calls.append(backend)
        if len(calls)==1:return 'first_timeout'
        publish(np.zeros((48,64,4),dtype=np.uint8),30,time.perf_counter())
        await stopped
        await asyncio.sleep(.01)
        return 'closed'
    source=camera_share.CameraSource(read,light=Light())
    track=camera_share.WindowsCameraTrack(source)
    peer=DesktopSession.__new__(DesktopSession)
    peer.closed=peer.input_retired=False
    peer.accessory_access=SimpleNamespace(allows=lambda _:False)
    peer.camera_send=track
    replies=[]
    channel=SimpleNamespace(label='input',ordered=True,readyState='open',send=lambda msg:replies.append(json.loads(msg)))
    def command(number,enabled,light=False):
        peer.camera_control(dict(type='cameraLight' if light else 'cameraState',direction='host',
                                enabled=enabled,cameraRequestId=number),channel)
    command(1,True)
    assert not track.enabled and replies[-1]['state']=='error'
    peer.accessory_access=SimpleNamespace(allows=lambda _:True)
    for n in range(2,6):
        command(n,True)
        command(n,True,True)
        assert not source.light.active
        await asyncio.wait_for(track.recv(),1)
        command(n-1,False)
        command(n-1,True,True)
        assert track.enabled and not source.light.active
        command(n,True,True)
        assert source.light.active and replies[-1]['cameraRequestId']==n and replies[-1]['direction']=='light'
        peer.camera_control(dict(type='cameraNight',mode='night',cameraRequestId=n),channel)
        assert source.night_mode=='night' and replies[-1]['direction']=='night' and replies[-1]['state']=='night'
        peer.camera_control(dict(type='cameraNight',mode='off',cameraRequestId=n-1),channel)
        assert source.night_mode=='night','Stale cameraRequestId must not alter night mode'
        command(n,False)
        assert not source.light.active
    await asyncio.wait_for(source.worker,1)
    track.stop()
    assert calls==['dshow','msmf','msmf','msmf','msmf']


class SimulatedCamera:
    def __init__(self,fps):
        self.released=False
        self.fps=fps
    async def stream(self,backend,limit,stopped,publish,event):
        start=time.perf_counter()
        sequence=0
        while not stopped.done():
            sequence+=1
            await asyncio.sleep(max(0,start+sequence/self.fps-time.perf_counter()))
            pixels=np.full((50,66,4),sequence%255,dtype=np.uint8)
            pixels[:,-2:,:]=251  # Original edge (64) and the replicated column (65).
            publish(pixels,self.fps,time.perf_counter())
        self.released=True
        return 'closed'


async def verify_fanout():
    device = SimulatedCamera(60)
    source = camera_share.CameraSource(device.stream)
    first = camera_share.WindowsCameraTrack(source,session_id='fast-viewer')
    second = camera_share.WindowsCameraTrack(source,session_id='slow-viewer')
    acknowledgements = []
    first.configure(True,lambda state,*_:acknowledgements.append(state))
    second.configure(True,lambda *_:None)

    async def get_frames(track, count, delay):
        frames = []
        for _ in range(count):
            frames.append(await asyncio.wait_for(track.recv(),1))
            if delay:
                await asyncio.sleep(delay)
        return frames

    try:
        fast, slow = await asyncio.gather(get_frames(first,22,0),get_frames(second,8,.065))
        assert acknowledgements == ['starting','on']
        for frames in (fast,slow):
            assert all(frame.format.name=='bgra' and (frame.width,frame.height)==(66,50) for frame in frames)
            assert all(frame.opaque['fps']==60 for frame in frames)
            assert all(a.pts<b.pts for a,b in zip(frames,frames[1:]))
            assert frames[-1].to_ndarray()[15,64,0] == 251
        assert (fast[-1].pts-fast[0].pts)/90000 < .57, 'A slow subscriber must not slow fast capture'
        assert slow[-1].opaque['capturedAt'] >= time.monotonic()-.18, 'A slow subscriber should receive only recent frames'
        first.stop()
        assert not device.released
    finally:
        first.stop()
        second.stop()
        if source.worker:
            await asyncio.wait_for(asyncio.shield(source.worker),2)
    assert device.released


def verify_open_reconfig():
    def make_cv2(props, warmup_frame=None):
        sets = []
        class FakeCapture:
            def __init__(self, index, api):
                self.index, self.api = index, api
                self.released = False
                self.reads = 0
            def isOpened(self):
                return True
            def get(self, prop):
                return props.get(prop, 0.0)
            def set(self, prop, value):
                sets.append((prop, value))
                props[prop] = value
                return True
            def read(self):
                self.reads += 1
                if warmup_frame is not None:
                    return True, warmup_frame
                return False, None
            def release(self):
                self.released = True
        cv2 = SimpleNamespace(
            CAP_DSHOW=700,
            CAP_MSMF=1400,
            CAP_PROP_FRAME_WIDTH=3,
            CAP_PROP_FRAME_HEIGHT=4,
            CAP_PROP_FPS=5,
            CAP_PROP_FOURCC=6,
            VideoWriter_fourcc=lambda *chars: 0x47504A4D,
            VideoCapture=FakeCapture,
        )
        return cv2, sets

    for reported_fps, expected_fps in ((0.0, 30), (29.97, 30), (59.94, 60)):
        cv2, sets = make_cv2({3: 1280, 4: 720, 5: reported_fps, 6: 0x47504A4D})
        with patch.dict(sys.modules, {'cv2': cv2}):
            cam, fps = camera_device.open_windows_camera('dshow')
            assert sets == [], f'Unexpected DirectShow reconfiguration: {sets}'
            assert fps == expected_fps
            cam.release()

    cv2, sets = make_cv2({3: 640, 4: 480, 5: 30.0, 6: 0x47504A4D})
    with patch.dict(sys.modules, {'cv2': cv2}):
        cam, fps = camera_device.open_windows_camera('dshow')
        assert sets == [(3, 1280), (4, 720)] and fps == 30
        cam.release()

    cv2, sets = make_cv2({3: 640, 4: 480, 5: 15.0, 6: 0})
    with patch.dict(sys.modules, {'cv2': cv2}):
        cam, fps = camera_device.open_windows_camera('dshow')
        assert sets == [(6, 0x47504A4D), (3, 1280), (4, 720), (5, 30)] and fps == 30
        cam.release()

    cv2, sets = make_cv2({3: 640, 4: 480, 5: 15.0, 6: 0}, warmup_frame=np.zeros((480, 640, 3), dtype=np.uint8))
    with patch.dict(sys.modules, {'cv2': cv2}):
        cam, fps = camera_device.open_windows_camera('dshow')
        assert cam.reads == 1 and sets == [(3, 1280), (4, 720)] and fps == 30
        cam.release()


async def verify_driver_phases_and_teardown():
    spawn = asyncio.create_subprocess_exec
    slow_stub = """
from pathlib import Path
import sys,time
sys.path.insert(0,str(Path(sys.argv[1]).parent))
sys.path.insert(0,sys.argv[1])
sys.argv=sys.argv[1:]
import camera_device as dev
import camera_low_light as cll
orig_enhance=cll.LowLight.enhance
def slow_enhance(self,pixels,now):
    time.sleep(.10)
    return orig_enhance(self,pixels,now)
cll.LowLight.enhance=slow_enhance
class Synthetic:
    def read(self):
        import numpy as np
        time.sleep(.20)
        return True,np.full((48,64,3),120,dtype=np.uint8)
    def release(self):
        time.sleep(.90)
def fake_open(_,stopped=None):
    time.sleep(.15)
    return Synthetic(),30
dev.open_windows_camera=fake_open
raise SystemExit(dev.run_device())
"""
    async def fake_slow(exe, flag, u, script, backend, *extra, **options):
        pythonw = Path(exe).with_name('pythonw.exe')
        return await spawn(str(pythonw) if pythonw.exists() else exe, flag, u, '-c', slow_stub, str(Path(script).parent), backend, *extra, **options)

    events = []
    with patch.object(asyncio, 'create_subprocess_exec', fake_slow):
        stopped = asyncio.get_running_loop().create_future()
        frames = []
        def accept(pixels, *args):
            frames.append(pixels)
            stopped.set_result(None)
        reason = await camera_device.read_stream('dshow', 5.0, stopped, accept, lambda phase, **kw: events.append((phase, kw)))
        assert reason == 'closed' and len(frames) == 1

    phases = [p for p, _ in events]
    assert 'driver_phase' in phases and 'first' in phases and 'teardown' in phases
    for _, fields in events:
        assert all(isinstance(v, (int, float, str, bool)) for v in fields.values()), f'Non-scalar timing field: {fields}'
    first_info = dict(events)['first']
    assert first_info['openMs'] >= 100 and first_info['readMs'] >= 150 and first_info['enhanceMs'] >= 70
    assert 'importMs' in first_info and 'setupMs' in first_info
    teardown_info = dict(events)['teardown']
    assert teardown_info['killed'] is False and teardown_info['cleanupMs'] >= 750
    assert teardown_info['abnormal'] is False and teardown_info['exitCode'] == 0

    exit3_stub = """
import os,sys
sys.path.insert(0,sys.argv[1])
sys.argv=sys.argv[1:]
import camera_device as dev
class Exit3Cam:
    def read(self):
        import numpy as np
        return True,np.full((48,64,3),120,dtype=np.uint8)
    def release(self):
        os._exit(3)
dev.open_windows_camera=lambda _,stopped=None: (Exit3Cam(),30)
raise SystemExit(dev.run_device())
"""
    async def fake_exit3(exe, flag, u, script, backend, *extra, **options):
        pythonw = Path(exe).with_name('pythonw.exe')
        return await spawn(str(pythonw) if pythonw.exists() else exe, flag, u, '-c', exit3_stub, str(Path(script).parent), backend, *extra, **options)

    exit3_events = []
    with patch.object(asyncio, 'create_subprocess_exec', fake_exit3):
        stopped = asyncio.get_running_loop().create_future()
        reason = await camera_device.read_stream('dshow', 5.0, stopped,
                                                 lambda *_: stopped.set_result(None),
                                                 lambda phase, **kw: exit3_events.append((phase, kw)))
        assert reason == 'closed'
    exit3_teardown = dict(exit3_events)['teardown']
    assert exit3_teardown['abnormal'] is True and exit3_teardown['exitCode'] == 3 and exit3_teardown['killed'] is False

    hang_release_stub = """
import sys,time
sys.path.insert(0,sys.argv[1])
sys.argv=sys.argv[1:]
import camera_device as dev
class HangReleaseCam:
    def read(self):
        import numpy as np
        return True,np.full((48,64,3),120,dtype=np.uint8)
    def release(self):
        time.sleep(2.0)
dev.open_windows_camera=lambda _,stopped=None: (HangReleaseCam(),30)
raise SystemExit(dev.run_device())
"""
    async def fake_hang_release(exe, flag, u, script, backend, *extra, **options):
        pythonw = Path(exe).with_name('pythonw.exe')
        return await spawn(str(pythonw) if pythonw.exists() else exe, flag, u, '-c', hang_release_stub, str(Path(script).parent), backend, *extra, **options)

    hang_events = []
    with patch.object(asyncio, 'create_subprocess_exec', fake_hang_release), \
         patch.object(camera_device, 'CLEANUP_TIMEOUT', 0.15):
        stopped = asyncio.get_running_loop().create_future()
        reason = await camera_device.read_stream('dshow', 5.0, stopped,
                                                 lambda *_: stopped.set_result(None),
                                                 lambda phase, **kw: hang_events.append((phase, kw)))
        assert reason == 'closed'
    hang_teardown = dict(hang_events)['teardown']
    assert hang_teardown['abnormal'] is True and hang_teardown['killed'] is True

    timeout_stub = """
import sys,time
sys.path.insert(0,sys.argv[1])
sys.argv=sys.argv[1:]
import camera_device as dev
class StuckRead:
    def read(self):
        time.sleep(3.5)
        return False,None
    def release(self):pass
def fast_open(_,stopped=None):
    time.sleep(.05)
    return StuckRead(),30
dev.open_windows_camera=fast_open
raise SystemExit(dev.run_device())
"""
    async def fake_timeout(exe, flag, u, script, backend, *extra, **options):
        pythonw = Path(exe).with_name('pythonw.exe')
        return await spawn(str(pythonw) if pythonw.exists() else exe, flag, u, '-c', timeout_stub, str(Path(script).parent), backend, *extra, **options)

    timeout_events = []
    with patch.object(asyncio, 'create_subprocess_exec', fake_timeout):
        reason = await camera_device.read_stream('dshow', 2.2, asyncio.get_running_loop().create_future(),
                                                 lambda *_: None, lambda phase, **kw: timeout_events.append((phase, kw)))
        assert reason == 'first_timeout'
    timeout_info = dict(timeout_events)['driver_timeout']
    assert timeout_info['stage'] == 'read' and 'openMs' in timeout_info
    assert dict(timeout_events)['teardown']['abnormal'] is False


async def verify_recovery_budget_and_stale():
    assert camera_device.PREFERRED_LIMIT >= 6.5
    assert camera_device.STARTUP_LIMIT < 19.0
    worst_before_retry = (
        camera_device.REOPEN_COOLDOWN
        + camera_device.PREFERRED_LIMIT + camera_device.TIMEOUT_CLEANUP + camera_device.RETRY_PAUSE
        + camera_device.FALLBACK_LIMIT + camera_device.TIMEOUT_CLEANUP + camera_device.RETRY_PAUSE
    )
    retry_budget = camera_device.STARTUP_LIMIT - worst_before_retry - camera_device.TIMEOUT_CLEANUP
    assert retry_budget >= 5.5
    assert worst_before_retry + retry_budget + camera_device.TIMEOUT_CLEANUP < 19.0

    # Simulate measured failure: dshow timeout -> msmf open failure -> dshow retry succeeds with ample budget.
    clock = [100.0]
    attempts = []
    async def measured_reader(backend, limit, stopped, publish, event):
        attempts.append((backend, limit))
        if len(attempts) == 1:
            clock[0] += limit + camera_device.TIMEOUT_CLEANUP
            return 'first_timeout'
        if len(attempts) == 2:
            clock[0] += 0.9
            return 'open'
        clock[0] += 5.25
        publish(np.full((48, 64, 4), 77, dtype=np.uint8), 30, clock[0])
        await stopped
        return 'closed'

    with patch.object(camera_share.time, 'perf_counter', lambda: clock[0]):
        source = camera_share.CameraSource(measured_reader)
        source.set_night_mode('night')
        track = camera_share.WindowsCameraTrack(source)
        track.configure(True, lambda *_: None)
        frame = await asyncio.wait_for(track.recv(), 2.0)
        assert frame.to_ndarray()[0, 0, 0] == 77
        assert [b for b, _ in attempts] == ['dshow', 'msmf', 'dshow']
        assert attempts[0][1] >= 6.5 and attempts[1][1] <= 3.0 and attempts[2][1] >= 6.5
        assert clock[0] - 100.0 < 19.0
        assert source.preferred == 'dshow' and source.night_mode == 'night'
        track.stop()
        if source.worker:
            await asyncio.wait_for(source.worker, 1.0)
        assert source.worker is None

    # Rapid close + reopen: never overlap drivers, never publish stale frames, never hold camera after last close.
    active = 0
    max_active = 0
    generation = 0
    async def rapid_reader(backend, limit, stopped, publish, event):
        nonlocal active, max_active, generation
        generation += 1
        gen = generation
        active += 1
        max_active = max(max_active, active)
        try:
            publish(np.full((48, 64, 4), 10 if gen == 1 else 99, dtype=np.uint8), 30, time.perf_counter())
            await stopped
            if gen == 1:
                await asyncio.sleep(0.05)
                # Attempt a stale publish during teardown after track already reopened.
                publish(np.full((48, 64, 4), 11, dtype=np.uint8), 30, time.perf_counter())
            return 'closed'
        finally:
            active -= 1

    source = camera_share.CameraSource(rapid_reader)
    track = camera_share.WindowsCameraTrack(source)
    track.configure(True, lambda *_: None)
    first_frame = await asyncio.wait_for(track.recv(), 1.0)
    assert first_frame.to_ndarray()[0, 0, 0] == 10
    track.configure(False, lambda *_: None)
    track.configure(True, lambda *_: None)
    reopened_frame = await asyncio.wait_for(track.recv(), 1.5)
    assert reopened_frame.to_ndarray()[0, 0, 0] == 99
    track.stop()
    if source.worker:
        await asyncio.wait_for(source.worker, 1.0)
    assert max_active == 1 and active == 0 and source.worker is None


async def verify_exceptional_recovery():
    # 1. Abnormal teardown (exitCode=3) after actual stream -> reopen shortly after ->
    #    initial bounded attempts fail -> early 'Windows 正在恢复摄像头服务…' feedback ->
    #    single cancellable wait to +36s -> one preferred DShow attempt up to 8s succeeds.
    clock = [100.0]
    waits = []
    attempts = []
    phase = ['stream']

    async def recovery_reader(backend, limit, stopped, publish, event):
        if phase[0] == 'stream':
            publish(np.full((48, 64, 4), 21, dtype=np.uint8), 30, clock[0])
            await stopped
            clock[0] += 1.8
            event('teardown', backend=backend, cleanupMs=1800, killed=False, exitCode=3, abnormal=True)
            return 'closed'
        attempts.append((backend, limit, clock[0]))
        if len(attempts) <= 3:
            clock[0] += limit + camera_device.TIMEOUT_CLEANUP
            event('teardown', backend=backend, cleanupMs=800, killed=True, abnormal=False)
            return 'first_timeout'
        clock[0] += 2.0
        publish(np.full((48, 64, 4), 88, dtype=np.uint8), 30, clock[0])
        await stopped
        event('teardown', backend=backend, cleanupMs=100, killed=False, exitCode=0, abnormal=False)
        return 'closed'

    async def fake_wait(self, finished, timeout):
        if timeout > 0 and not finished.done():
            waits.append((timeout, clock[0], list(feedbacks)))
            clock[0] += timeout

    feedbacks = []
    def record_feedback(state, detail=None):
        feedbacks.append((state, detail, clock[0]))

    with patch.object(camera_share.time, 'perf_counter', lambda: clock[0]), \
         patch.object(camera_share.CameraSource, '_wait', fake_wait):
        source = camera_share.CameraSource(recovery_reader)
        track = camera_share.WindowsCameraTrack(source)
        track.configure(True, record_feedback)
        frame = await asyncio.wait_for(track.recv(), 1.0)
        assert frame.to_ndarray()[0, 0, 0] == 21
        track.configure(False, record_feedback)
        if source.worker:
            await asyncio.wait_for(source.worker, 1.0)
        assert source._bad_teardown_at == 101.8

        phase[0] = 'reopen'
        feedbacks.clear()
        waits.clear()
        clock[0] = 102.3
        track.configure(True, record_feedback)
        recovered = await asyncio.wait_for(track.recv(), 1.0)
        assert recovered.to_ndarray()[0, 0, 0] == 88
        assert [b for b, _, _ in attempts] == ['dshow', 'msmf', 'dshow', 'dshow']
        assert attempts[3][1] == camera_device.RECOVERY_LIMIT == 8.0
        assert attempts[3][2] >= 101.8 + camera_device.RECOVERY_WAIT_FROM_TEARDOWN - 0.01
        recovery_waits = [w for w in waits if w[0] > 1.0]
        assert len(recovery_waits) == 1
        assert ('starting', 'Windows 正在恢复摄像头服务…') in [(s, d) for s, d, _ in recovery_waits[0][2]]
        assert clock[0] - 102.3 < 54.0
        assert feedbacks[-1][:2] == ('on', None)
        assert source._bad_teardown_at is None and source.starting_detail is None
        track.stop()
        if source.worker:
            await asyncio.wait_for(source.worker, 1.0)
        assert source.worker is None

    # 2. Cancellation during exceptional recovery wait exits immediately with no recovery capture.
    clock[0] = 200.0
    attempts.clear()
    feedbacks.clear()
    in_recovery_wait = asyncio.Event()

    async def cancel_reader(backend, limit, stopped, publish, event):
        attempts.append(backend)
        if len(attempts) == 1:
            publish(np.full((48, 64, 4), 33, dtype=np.uint8), 30, clock[0])
            await stopped
            clock[0] += 2.0
            event('teardown', backend=backend, cleanupMs=2000, killed=True, abnormal=True)
            return 'closed'
        clock[0] += limit + camera_device.TIMEOUT_CLEANUP
        return 'first_timeout'

    async def cancellable_wait(self, finished, timeout):
        if timeout > 1.0:
            in_recovery_wait.set()
            await finished
        elif timeout > 0 and not finished.done():
            clock[0] += timeout

    with patch.object(camera_share.time, 'perf_counter', lambda: clock[0]), \
         patch.object(camera_share.CameraSource, '_wait', cancellable_wait):
        source = camera_share.CameraSource(cancel_reader)
        track = camera_share.WindowsCameraTrack(source)
        track.configure(True, record_feedback)
        await asyncio.wait_for(track.recv(), 1.0)
        track.configure(False, record_feedback)
        if source.worker:
            await asyncio.wait_for(source.worker, 1.0)
        assert source._bad_teardown_at == 202.0

        feedbacks.clear()
        clock[0] = 202.5
        track.configure(True, record_feedback)
        await asyncio.wait_for(in_recovery_wait.wait(), 1.0)
        assert ('starting', 'Windows 正在恢复摄像头服务…') in [(s, d) for s, d, _ in feedbacks]
        assert len(attempts) == 4
        track.configure(False, record_feedback)
        if source.worker:
            await asyncio.wait_for(source.worker, 1.0)
        assert len(attempts) == 4
        assert source.worker is None and source.starting_detail is None
        track.stop()

    # 3. Single recovery failure does not loop; normal teardown and expired hint stay on ordinary policy.
    for case, teardown_fields, reopen_delay, expected_attempts, expect_recovery_msg in (
        ('recovery_fail', dict(killed=False, exitCode=3, abnormal=True), 0.5, ['dshow', 'msmf', 'dshow', 'dshow'], True),
        ('normal_teardown', dict(killed=False, exitCode=0, abnormal=False), 0.5, ['dshow', 'msmf', 'dshow'], False),
        ('expired_hint', dict(killed=False, exitCode=3, abnormal=True), camera_device.RECOVERY_HINT_TTL + 1.0, ['dshow', 'msmf', 'dshow'], False),
    ):
        clock[0] = 300.0
        attempts.clear()
        feedbacks.clear()
        phase[0] = 'stream'

        async def policy_reader(backend, limit, stopped, publish, event):
            if phase[0] == 'stream':
                publish(np.full((48, 64, 4), 44, dtype=np.uint8), 30, clock[0])
                await stopped
                clock[0] += 1.0
                event('teardown', backend=backend, cleanupMs=1000, **teardown_fields)
                return 'closed'
            attempts.append(backend)
            clock[0] += limit + camera_device.TIMEOUT_CLEANUP
            return 'first_timeout'

        with patch.object(camera_share.time, 'perf_counter', lambda: clock[0]), \
             patch.object(camera_share.CameraSource, '_wait', fake_wait):
            source = camera_share.CameraSource(policy_reader)
            track = camera_share.WindowsCameraTrack(source)
            track.configure(True, record_feedback)
            await asyncio.wait_for(track.recv(), 1.0)
            track.configure(False, record_feedback)
            if source.worker:
                await asyncio.wait_for(source.worker, 1.0)

            phase[0] = 'reopen'
            feedbacks.clear()
            reopen_at = clock[0] + reopen_delay
            clock[0] = reopen_at
            track.configure(True, record_feedback)
            if source.worker:
                await asyncio.wait_for(source.worker, 1.0)
            assert attempts == expected_attempts, f'{case}: {attempts}'
            has_recovery_msg = ('starting', 'Windows 正在恢复摄像头服务…') in [(s, d) for s, d, _ in feedbacks]
            assert has_recovery_msg is expect_recovery_msg, f'{case}: {feedbacks}'
            assert feedbacks[-1][0] == 'error'
            assert (clock[0] - reopen_at) < (54.0 if expect_recovery_msg else 19.0)
            assert source._bad_teardown_at is None and source.worker is None
            track.stop()


verify_low_light()
verify_open_reconfig()
asyncio.run(verify_driver())
asyncio.run(verify_driver_phases_and_teardown())
asyncio.run(verify_reopen())
asyncio.run(verify_recovery_budget_and_stale())
asyncio.run(verify_exceptional_recovery())
asyncio.run(verify_fanout())
print('Delayed first frame, phase timing, clean teardown, recovery budget, exceptional recovery, reopens, light ownership, uncropped BGRA, two-viewer capture and release verified.')
