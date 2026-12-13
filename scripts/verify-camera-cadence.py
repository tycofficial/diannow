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
dev.open_windows_camera=lambda _: (Synthetic(),30)
raise SystemExit(dev.run_device())
"""
    async def fake(exe,flag,u,script,backend,**options):
        pythonw=Path(exe).with_name('pythonw.exe')
        return await spawn(str(pythonw) if pythonw.exists() else exe,flag,u,'-c',stub,str(Path(script).parent),backend,**options)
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


verify_low_light()
asyncio.run(verify_driver())
asyncio.run(verify_reopen())
asyncio.run(verify_fanout())
print('Delayed first frame, worker timeout, reopens, light ownership, uncropped BGRA, two-viewer capture and release verified.')
