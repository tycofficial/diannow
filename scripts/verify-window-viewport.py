"""Verify native viewport sizing without moving a real window."""
from contextlib import nullcontext
from pathlib import Path
import sys
from unittest.mock import patch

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


class Windows:
    def __init__(self):
        self.placed=[]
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

    def SetWindowPos(self,handle,after,x,y,width,height,flags):
        self.placed.append((x,y,width,height))
        return True


win=Windows()
window=viewport.WindowPlacement.__new__(viewport.WindowPlacement)
window.hwnd,window.ident,window.saved=12,'window',object()
with patch.object(viewport,'user',win),patch.object(viewport,'identity',return_value='window'), \
     patch.object(viewport,'physical_pixels',nullcontext), \
     patch.object(viewport,'displays',return_value=[{'primary':True,'virtual':False,'attached':True,
                                                    'bounds':(0,0,1920,1080),'refresh':60}]):
    window.resize(1800,2800)
assert win.monitor_center==(960,540)
assert win.placed==[(629,0,662,1032)]
assert window.output=='desktop' and window.target_fps==60
print('Portrait and landscape preserve aspect inside physical and virtual Windows work areas.')
