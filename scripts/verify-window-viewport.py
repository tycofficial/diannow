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


class Windows:
    def __init__(self):
        self.placed=[]
        self.restored=[]
        self.monitor_center=None

    def MonitorFromPoint(self,center,mode):
        self.monitor_center=(center.x,center.y)
        assert mode==0
        return 7

    def GetMonitorInfoW(self,monitor,info):
        assert monitor==7
        work=info._obj.work
        work.left,work.top,work.right,work.bottom=0,0,1920,1032
        return True

    def IsZoomed(self,handle):
        return False

    def GetWindowPlacement(self,handle,placement):
        return True

    def SetWindowPlacement(self,handle,placement):
        self.restored.append(handle)
        return True

    def SetWindowPos(self,handle,after,x,y,width,height,flags):
        self.placed.append((x,y,width,height))
        return True


win=Windows()
with patch.object(viewport,'user',win),patch.object(viewport,'identity',return_value='window'), \
     patch.object(viewport,'physical_pixels',nullcontext), \
     patch.object(viewport,'displays',return_value=[{'primary':True,'virtual':False,'attached':True,
                                                    'bounds':(0,0,1920,1080),'refresh':60}]):
    window=viewport.WindowPlacement(12,'window')
    window.resize(1800,2800)
    second=viewport.WindowPlacement(12,'window')
    second.resize(2800,1800)
    window.resize(1200,600)
    assert len(win.placed)==1
    assert second.output==window.output=='desktop'
    window.close()
    assert win.restored==[]
    second.close()
    assert win.restored==[12]
assert win.monitor_center==(960,540)
assert win.placed==[(600,0,720,1032)]
assert window.output=='desktop' and window.target_fps==60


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


asyncio.run(verify_still())
print('Verified phone workspace sizing, shared window placement ownership, and static frame refresh without new source pixels.')
