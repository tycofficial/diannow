"""Verify the WGC fallback without opening a Windows capture session."""

import ctypes as c
import time
from types import SimpleNamespace
from unittest.mock import patch

from comtypes import COMError
import numpy as np
import windows_capture

import display_target
import wgc_desktop


def rejects(error_type, operation):
    try:
        operation()
    except error_type:
        return
    raise AssertionError(f'Expected {error_type.__name__}')


class Capture:
    instances = []

    def __init__(self, monitor_index, cursor_capture, minimum_update_interval=0):
        assert minimum_update_interval==0
        assert monitor_index == 2 and cursor_capture is False
        self.handlers = {}
        self.stopped = False
        self.frames = np.zeros((6, 8, 4), dtype=np.uint8)
        self.instances.append(self)

    def event(self, handler):
        self.handlers[handler.__name__] = handler
        return handler

    def start_free_threaded(self):
        self.send(self.frames)
        return self

    def is_finished(self):
        return self.stopped

    def send(self, pixels):
        self.handlers['on_frame_arrived'](SimpleNamespace(frame_buffer=pixels), self)

    def stop(self):
        self.stopped = True
        self.handlers['on_closed']()


def enumerate_monitors(_dc, _area, callback, _context):
    for handle in (31, 17):
        callback(handle, None, None, 0)
    return True


def monitor_info(handle, pointer):
    info = pointer._obj
    info.device = r'\\.\DISPLAY7' if handle == 17 else r'\\.\DISPLAY3'
    info.bounds = wgc_desktop.w.RECT(-8, 0, 0, 6)
    return True


def dxgi_error(hresult):
    return COMError(c.c_long(hresult).value, 'Synthetic DXGI error', None)


def verify():
    bounds = (-8, 0, 8, 6)
    name = r'\\.\DISPLAY7'
    selected = {'name':r'\\.\DISPLAY5', 'captureName':name, 'bounds':bounds}
    api = SimpleNamespace(EnumDisplayMonitors=enumerate_monitors, GetMonitorInfoW=monitor_info)
    with patch.object(wgc_desktop, 'api', api), patch.object(windows_capture, 'WindowsCapture', Capture):
        assert wgc_desktop.matching_monitor(name, bounds) == (2, 17)
        rejects(RuntimeError, lambda: wgc_desktop.matching_monitor(name, (0, 0, 8, 6)))
        rejects(RuntimeError, lambda: wgc_desktop.matching_monitor(selected['name'], bounds))
        marker = object()
        with patch.object(display_target, '_open_capture', return_value=marker):
            assert display_target.open_capture(selected) is marker
        with patch.object(display_target, '_open_capture', side_effect=dxgi_error(0x80070005)):
            rejects(COMError, lambda: display_target.open_capture(selected))
        with patch.object(display_target, 'interactive_desktop', return_value=True):
            headless = dict(selected, headless=True)
            with patch.object(display_target, '_open_capture', side_effect=dxgi_error(0x887A0004)):
                rejects(COMError, lambda: display_target.open_capture(selected))
                assert display_target.open_capture(headless).backend == 'wgc'
            with patch.object(display_target, '_open_capture', side_effect=dxgi_error(0x80070005)):
                rejects(COMError, lambda: display_target.open_capture(headless))
        with patch.object(display_target, '_open_capture', side_effect=dxgi_error(0x887A0022)):
            capture = display_target.open_capture(selected)

        capture.start(target_fps=30, video_mode=True)
        first_run = Capture.instances[-1]
        first = capture.get_latest_frame()
        copy,stamp=capture.get_latest_frame(with_timestamp=True)
        assert copy is first and stamp>0
        assert capture.get_latest_frame(with_timestamp=True)[1]==stamp
        start = time.monotonic()
        first_run.frames.fill(9)
        assert capture.get_latest_frame() is first and time.monotonic()-start >= .02
        assert first.shape == (6, 8, 4) and not first.flags.writeable and not first.any()
        first_run.send(first_run.frames)
        fresh,stamp2=capture.get_latest_frame(with_timestamp=True)
        assert fresh[0, 0, 0]==9 and stamp2!=stamp
        capture.stop()
        assert first_run.stopped and capture.get_latest_frame() is None

        capture.start(target_fps=60, video_mode=False)
        second_run = Capture.instances[-1]
        assert capture.get_latest_frame() is not None
        first_run.send(np.zeros((4, 6, 4), dtype=np.uint8))  # Old callbacks are inert.
        assert capture.get_latest_frame() is None
        second_run.send(np.zeros((4, 6, 4), dtype=np.uint8))
        rejects(RuntimeError, capture.get_latest_frame)
        capture.release()
        assert second_run.stopped and not capture.is_capturing
        rejects(RuntimeError, capture.start)

        def bind_after_change(*_):
            return next(bindings)

        bindings = iter(((2, 17), (2, 99)))
        capture = wgc_desktop.GraphicsDesktopCapture(selected)
        with patch.object(wgc_desktop, 'matching_monitor', side_effect=bind_after_change):
            rejects(RuntimeError, capture.start)
        assert Capture.instances[-1].stopped and capture.get_latest_frame() is None


if __name__ == '__main__':
    verify()
    print('Exact display/geometry, eligible HRESULT, owned BGRA, video cadence and teardown verified.')
