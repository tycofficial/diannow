"""Check post-mode-change geometry and thread DPI restoration without switching monitors."""
from unittest.mock import patch

import ctypes as c
import dxcam
import dxcam.core.device as device
import dxcam.core.output as output
import display_target as target


api = c.windll.user32
api.GetThreadDpiAwarenessContext.restype = c.c_void_p
api.AreDpiAwarenessContextsEqual.argtypes = [c.c_void_p, c.c_void_p]
original = api.GetThreadDpiAwarenessContext()


class Surface:
    def __init__(self, dimensions):
        self.resolution = dimensions


sizes = iter(((2880,1620), (1920,1080)))


def locate(selected):
    assert api.AreDpiAwarenessContextsEqual(api.GetThreadDpiAwarenessContext(), c.c_void_p(-4))
    return 0, 0, None, next(sizes)


with patch.object(target, 'live_output', locate), patch.object(output, 'Output', Surface), \
        patch.object(device, 'Device', lambda d:d), patch.object(dxcam, 'DXCamera', lambda **kw:kw['output']), \
        patch('time.sleep'):
    assert target.open_capture({'bounds':[1920,0,1920,1080]}).resolution == (1920,1080)
assert api.AreDpiAwarenessContextsEqual(api.GetThreadDpiAwarenessContext(), original)
try:
    with target.physical_pixels():
        raise ValueError()
except ValueError:
    pass
assert api.AreDpiAwarenessContextsEqual(api.GetThreadDpiAwarenessContext(), original)
print('Verified one stale-size retry, per-monitor capture coordinates and restoration on success/error.')
