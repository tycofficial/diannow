"""Verify native viewport sizing without moving a real window."""
from contextlib import nullcontext
import asyncio
from pathlib import Path
import sys
from threading import Lock
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parent/'paired-wifi'))
import window_viewport as viewport


def verify_fit(requested,available,expected):
    width,height=viewport.fitted_size(*requested,*available)
    assert (width,height)==expected
    assert width<=available[0] and height<=available[1]
    assert abs(width-height*requested[0]/requested[1])<=2


verify_fit((1800,2800),(1920,1032),(662,1032))
verify_fit((2800,1800),(1920,1032),(1604,1032))
verify_fit((2800,1800),(1280,1024),(1280,822))
verify_fit((1800,2800),(1080,1920),(1080,1680))
verify_fit((120,240),(1920,1032),(320,640))
assert viewport.fitted_size(390, 810, 1080, 2160, minimum_width=960) == (960, 1992)
assert viewport.fitted_size(420, 850, 800, 1080, minimum_width=1200) == (800, 1080)
wide, tall = viewport.fitted_size(960, 2800, 5000, 5000, minimum_width=3900)
assert wide == 3840 and tall % 2 == 0 and wide * tall <= 3840 * 2160


def verify_phone_aspect():
    win = Windows(work_area=(0, 0, 3840, 2160))
    attached = [{'primary': True, 'attached': True, 'bounds': (0, 0, 3840, 2160), 'refresh': 60}]
    with patch.object(viewport, 'user', win), patch.object(viewport, 'identity', return_value='phone'), \
         patch.object(viewport, 'physical_pixels', nullcontext), patch.object(viewport, 'displays', return_value=attached):
        window = viewport.WindowPlacement(21, 'phone')
        try:
            for width, height in [(820, 2160), (2200, 840)]:
                window.resize(width, height, match_aspect=True)
                actual_width, actual_height = window.fitted_window_size
                assert abs(actual_width - actual_height * width / height) <= 2
        finally:
            window.close()


class Windows:
    def __init__(self, work_area=(0, 0, 1920, 1032), actual=(100, 100, 620, 780)):
        self.placed=[]
        self.restored=[]
        self.monitor_center=None
        self.work_area=work_area
        self.actual=actual
        self.resize_override=None

    def MonitorFromPoint(self,center,mode):
        self.monitor_center=(center.x,center.y)
        assert mode==0
        return 7

    def GetMonitorInfoW(self,monitor,info):
        assert monitor==7
        work=info._obj.work
        work.left,work.top,work.right,work.bottom=self.work_area
        return True

    def IsZoomed(self,handle):
        return False

    def GetWindowPlacement(self,handle,placement):
        return True

    def GetWindowRect(self,handle,pointer):
        x,y,width,height=self.actual
        rect=pointer._obj
        rect.left,rect.top,rect.right,rect.bottom=x,y,x+width,y+height
        return True

    def SetWindowPlacement(self,handle,placement):
        self.restored.append(handle)
        return True

    def SetWindowPos(self,handle,after,x,y,width,height,flags):
        self.placed.append((x,y,width,height))
        self.actual=self.resize_override or self.placed[-1]
        self.resize_override=None
        return True


verify_phone_aspect()


def verify_tablet_uses_real_4k_workspace():
    attached = [
        {'primary': True, 'attached': True, 'bounds': (0, 0, 1920, 1080), 'refresh': 60},
        {'primary': False, 'attached': True, 'independent': True, 'name': 'workspace',
         'bounds': (1920, 0, 3840, 2160), 'refresh': 60},
    ]
    win = Windows(work_area=(1920, 0, 5760, 2160))
    with patch.object(viewport, 'user', win), patch.object(viewport, 'identity', return_value='tablet'), \
         patch.object(viewport, 'physical_pixels', nullcontext), patch.object(viewport, 'displays', return_value=attached):
        # Smooth default 2k/hd avoids unnecessary 4K capture/downscale overhead.
        smooth = viewport.WindowPlacement(25, 'tablet')
        try:
            smooth.resize(1980, 1520, '2k', match_aspect=True)
            assert smooth.output == 'virtual' and smooth.fitted_window_size == (1874, 1440)
            placed_2k = len(win.placed)
            smooth.resize(1980, 1520, 'hd', match_aspect=True)
            assert smooth.fitted_window_size == (1874, 1440) and len(win.placed) == placed_2k
        finally:
            smooth.close()
        hd_only = viewport.WindowPlacement(27, 'tablet')
        try:
            hd_only.resize(1980, 1520, 'hd', match_aspect=True)
            assert hd_only.output == 'virtual' and hd_only.fitted_window_size == (1406, 1080)
        finally:
            hd_only.close()
        window = viewport.WindowPlacement(26, 'tablet')
        try:
            for width, height in [(1080, 768), (817, 836)]:
                window.resize(width, height, '4k', match_aspect=True)
                actual = window.fitted_window_size
                assert window.output == 'virtual' and window.monitor_size == (3840, 2160)
                assert actual[1] == 2160 and abs(actual[0] - actual[1] * width / height) <= 2
                assert viewport.rendition_size(*actual, '4k') == actual
                placed = len(win.placed)
                window.resize(width, height, 'hd', match_aspect=True)
                assert window.fitted_window_size == actual and len(win.placed) == placed
                assert min(viewport.rendition_size(*actual, 'hd')) <= 1080
        finally:
            window.close()


def verify_workspace_restore_on_missing_independent():
    primary_only = [{'primary': True, 'attached': True, 'bounds': (0, 0, 1920, 1080), 'refresh': 60}]
    with_workspace = primary_only + [
        {'primary': False, 'attached': True, 'independent': True, 'name': 'workspace',
         'bounds': (1920, 0, 3840, 2160), 'refresh': 60},
    ]
    calls = {'displays': 0, 'restored': 0}

    def dynamic_displays():
        calls['displays'] += 1
        return primary_only if calls['restored'] == 0 else with_workspace

    def fake_restore():
        calls['restored'] += 1
        return True

    win = Windows(work_area=(1920, 0, 5760, 2160))
    with patch.object(viewport, 'user', win), patch.object(viewport, 'identity', return_value='resume'), \
         patch.object(viewport, 'physical_pixels', nullcontext), \
         patch.object(viewport, 'displays', side_effect=dynamic_displays), \
         patch.object(viewport, '_try_restore_workspace', side_effect=fake_restore):
        window = viewport.WindowPlacement(29, 'resume')
        try:
            window.resize(1080, 768, '4k', match_aspect=True)
            assert calls['restored'] == 1
            assert window.output == 'virtual' and window.monitor_size == (3840, 2160)
        finally:
            window.close()


verify_tablet_uses_real_4k_workspace()
verify_workspace_restore_on_missing_independent()

win=Windows()
with patch.object(viewport,'user',win),patch.object(viewport,'identity',return_value='window'), \
     patch.object(viewport,'physical_pixels',nullcontext), \
     patch.object(viewport,'get_window_dpi',return_value=0), \
     patch.object(viewport,'displays',return_value=[{'primary':True,'virtual':False,'attached':True,
                                                    'bounds':(0,0,1920,1080),'refresh':60}]):
    window=viewport.WindowPlacement(12,'window')
    window.resize(1800,2800)
    window.resize(962,1028)
    assert len(win.placed)==1, 'Small viewport jitter must not resize the native window'
    assert window.fit_owner and window.fitted_window_size==(960,1032)
    win.actual=(480,0,1240,1032)
    window.resize(1800,2800)
    assert len(win.placed)==2 and window.fitted_window_size==(960,1032)
    second=viewport.WindowPlacement(12,'window')
    second.resize(2800,1800)
    window.resize(1200,600)
    assert len(win.placed)==2
    assert second.output==window.output=='desktop'
    assert second.fitted_window_size==(960,1032) and not second.fit_owner and not window.fit_owner
    window.close()
    assert win.restored==[]
    second.close()
    assert win.restored==[12]
assert win.monitor_center==(960,540)
assert win.placed==[(480,0,960,1032)]*2
assert window.output=='desktop' and window.target_fps==60


win = Windows((-1920, 16, 0, 1048), (-1820, 100, 620, 780))
with patch.object(viewport,'user',win), patch.object(viewport,'identity',return_value='window'), \
     patch.object(viewport,'physical_pixels',nullcontext), \
     patch.object(viewport,'get_window_dpi',return_value=120) as dpi, \
     patch.object(viewport,'displays',return_value=[{'primary':True,'virtual':False,'attached':True,
                                                    'bounds':(-1920,0,1920,1080),'refresh':60}]):
    window = viewport.WindowPlacement(17,'window')
    window.resize(1800,2800)
    dpi.assert_called_once_with(17)
    window.resize(1400,760)
    dpi.assert_called_once_with(17)
    window.close()
assert win.monitor_center == (-960,540)
assert win.placed == [(-1560,16,1200,1032), (-1660,152,1400,760)]
assert win.restored == [17]


win = Windows((1920,0,5760,2160))
win.resize_override=(3032,0,2156,2186)
with patch.object(viewport,'user',win), patch.object(viewport,'identity',return_value='window'), \
     patch.object(viewport,'physical_pixels',nullcontext), \
     patch.object(viewport,'get_window_dpi',return_value=144), \
     patch.object(viewport,'displays',return_value=[{'primary':False,'virtual':True,'independent':True,
                                                    'attached':True,'bounds':(1920,0,3840,2160),'refresh':60}]):
    window=viewport.WindowPlacement(18,'window')
    window.resize(1636,2186,'4k')
    assert len(win.placed)==2 and win.placed[0]==win.placed[1]
    placed_width,placed_height=window.fitted_window_size
    assert (placed_width,placed_height)==(1616,2160)
    assert abs(placed_width/placed_height - 1636/2186)<.001
    window.close()
assert win.restored==[18]


async def verify_still():
    def synthetic():
        return SimpleNamespace(latest=np.zeros((8, 12, 4), np.uint8), serial=0, captured=0.1,
                               lock=Lock(), placement=SimpleNamespace(target_fps=60), closed=False)
    first, second = synthetic(), synthetic()
    frames=viewport.NativeWindowFrames(session_id='test', settle_refresh=.04, refresh_interval=.08)
    frames.attach(first)
    delivered=await asyncio.wait_for(frames.next_frame(first), 1)
    assert delivered.opaque['windowVideo'] and delivered.opaque['sessionId']=='test'
    assert not delivered.opaque['windowRefresh']
    # The source never publishes again, but the same pixels are transmitted
    # as a fresh IDR even when neither the mouse nor the window moves.
    refreshed=await asyncio.wait_for(frames.next_frame(first), 1)
    assert refreshed.opaque['windowRefresh'] and refreshed.width==12
    assert (refreshed.to_ndarray() == delivered.to_ndarray()).all()
    frames.attach(second)
    assert not frames.request_refresh(first) and frames.request_refresh(second)
    assert (await asyncio.wait_for(frames.next_frame(second), 1)).opaque['windowRefresh']

async def verify_idle_cadence():
    pixels=np.arange(7*13*4,dtype=np.uint8).reshape(7,13,4)
    pixels.setflags(write=False)
    source=SimpleNamespace(latest=pixels,serial=0,captured=0.1,lock=Lock(),
                           placement=SimpleNamespace(target_fps=60),closed=False)
    frames=viewport.NativeWindowFrames(settle_refresh=5, idle_interval=.03)
    frames.attach(source)
    first=await asyncio.wait_for(frames.next_frame(source),1)
    assert (first.height,first.width)==(6,12)
    assert first.planes[0].buffer_ptr==pixels.ctypes.data
    assert np.array_equal(first.to_ndarray(),pixels[:6,:12])
    for _ in range(3):
        repeat=await asyncio.wait_for(frames.next_frame(source),.3)
        assert not repeat.opaque['windowRefresh'] and repeat.planes[0].buffer_ptr==pixels.ctypes.data
    assert (frames.fresh_frames,frames.repeated_frames)==(1,3)
    source.latest=np.zeros_like(pixels)
    source.serial+=1
    frames.wake()
    resumed=await asyncio.wait_for(frames.next_frame(source),.3)
    assert not resumed.opaque['windowRefresh'] and not resumed.to_ndarray().any()
    assert frames.fresh_frames==2
    source.serial+=1
    assert not (await frames.next_frame(source)).opaque['windowRefresh']

    relay=viewport.NativeWindowFrames(relayed=True,settle_refresh=5,idle_interval=.03)
    relay.attach(source)
    await relay.next_frame(source)
    try:
        await asyncio.wait_for(relay.next_frame(source),.12)
    except TimeoutError:
        pass
    else:
        raise AssertionError('A relayed window emitted extra idle traffic')
    source.serial+=1
    assert not (await relay.next_frame(source)).opaque['windowRefresh']

async def verify_window_quality():
    source=SimpleNamespace(latest=np.zeros((2400,1200,4),np.uint8),serial=1,captured=.1,lock=Lock(),
                           placement=SimpleNamespace(target_fps=60,quality='4k'),closed=False)
    frames=viewport.NativeWindowFrames(settle_refresh=5)
    frames.attach(source)
    high=await frames.next_frame(source)
    assert (high.width,high.height)==(1200,2400)
    source.placement.quality='hd'
    frames.wake()
    standard=await asyncio.wait_for(frames.next_frame(source),1)
    assert (standard.width,standard.height)==(960,1920) and standard.opaque['windowRefresh']
    repeated=await asyncio.wait_for(frames.next_frame(source),1)
    assert repeated.planes[0].buffer_ptr==standard.planes[0].buffer_ptr
    source.placement.quality='4k'
    restored=await asyncio.wait_for(frames.next_frame(source),1)
    assert (restored.width,restored.height)==(1200,2400) and restored.opaque['windowRefresh']
    assert source.latest.shape==(2400,1200,4)


asyncio.run(verify_still())
asyncio.run(verify_idle_cadence())
asyncio.run(verify_window_quality())
print('Verified shared window placement, zero-copy BGRA, steady direct idle cadence, immediate fresh-frame priority and relay isolation.')
