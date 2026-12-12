"""Capture the same desktop with Windows Graphics Capture when DXGI is full."""

import ctypes as c
from ctypes import wintypes as w
import threading
import time

import numpy as np

from display_target import physical_pixels


class MonitorInfo(c.Structure):
    _fields_ = [('size', w.DWORD), ('bounds', w.RECT), ('work', w.RECT),
                ('flags', w.DWORD), ('device', w.WCHAR * 32)]


MonitorCallback = c.WINFUNCTYPE(w.BOOL, w.HMONITOR, w.HDC, c.POINTER(w.RECT), w.LPARAM)
# Keep this signature independent of callers using the shorter MONITORINFO.
api = c.WinDLL('user32', use_last_error=True)
api.EnumDisplayMonitors.argtypes = (w.HDC, c.POINTER(w.RECT), MonitorCallback, w.LPARAM)
api.EnumDisplayMonitors.restype = w.BOOL
api.GetMonitorInfoW.argtypes = (w.HMONITOR, c.POINTER(MonitorInfo))
api.GetMonitorInfoW.restype = w.BOOL


def matching_monitor(name, bounds):
    """Match the one-based EnumDisplayMonitors order used by windows-capture."""
    index = 0
    match = None

    @MonitorCallback
    def visit(monitor, _dc, _bounds, _context):
        nonlocal index, match
        index += 1
        info = MonitorInfo(size=c.sizeof(MonitorInfo))
        if api.GetMonitorInfoW(monitor, c.byref(info)) and info.device.casefold() == name.casefold():
            rect = info.bounds
            if (rect.left, rect.top, rect.right-rect.left, rect.bottom-rect.top) == bounds:
                match = index, monitor
        return True

    if not api.EnumDisplayMonitors(None, None, visit, 0) or match is None:
        raise RuntimeError('The selected Windows capture monitor is missing or changed size.')
    return match


class GraphicsDesktopCapture:
    """Keep only an owned latest BGRA frame and a single native session."""

    backend = 'wgc'

    def __init__(self, target):
        self.name = target.get('captureName') or target['name']
        self.bounds = tuple(target['bounds'])
        self.resolution = self.bounds[2:]
        self.is_released = False
        self.condition = threading.Condition()
        self.control = None
        self.generation = None
        self.running = False
        self.frame = None
        self.error = None

    @property
    def is_capturing(self):
        with self.condition:
            return self.running and self.control is not None and not self.control.is_finished()

    def start(self, *, target_fps=60, video_mode=False):
        import windows_capture
        from windows_capture import WindowsCapture

        if self.is_released:
            raise RuntimeError('Desktop capture has been released.')
        if self.is_capturing:
            return
        self.stop()
        generation = object()
        width, height = self.resolution
        period = 1 / max(1, target_fps)

        with physical_pixels():
            binding = matching_monitor(self.name, self.bounds)
            options = {'monitor_index': binding[0], 'cursor_capture': False}
            owned = hasattr(windows_capture, 'NativeMappedFrame')
            if owned:
                options['minimum_update_interval'] = 0
            capture = WindowsCapture(**options)

            @capture.event
            def on_frame_arrived(frame, control):
                with self.condition:
                    if self.generation is not generation or not self.running:
                        return
                try:
                    pixels = frame.frame_buffer
                    if pixels.shape != (height, width, 4) or pixels.dtype != np.uint8:
                        raise RuntimeError('Windows capture frame does not match the selected monitor.')
                    # The pinned backend gives ndarray a NativeMappedFrame
                    # owner. Other callbacks only lend us their memory.
                    pixels = (pixels.view() if owned and isinstance(frame, windows_capture.Frame)
                              else pixels.copy(order='C'))
                    pixels.setflags(write=False)
                except (MemoryError, RuntimeError) as error:
                    with self.condition:
                        if self.generation is generation:
                            self.error = error
                            self.condition.notify_all()
                    control.stop()
                    return
                with self.condition:
                    if self.generation is generation and self.running:
                        self.frame = pixels
                        self.present = getattr(frame,'timespan',None) or time.perf_counter_ns()
                        self.condition.notify_all()

            @capture.event
            def on_closed():
                with self.condition:
                    if self.generation is generation:
                        self.running = False
                        self.condition.notify_all()

            with self.condition:
                self.generation = generation
                self.period = period
                self.video_mode = video_mode
                self.next_frame = 0
                self.previous = None
                self.running = True
            control = None
            try:
                control = capture.start_free_threaded()
                if matching_monitor(self.name, self.bounds) != binding:
                    raise RuntimeError('Windows display topology changed while starting capture.')
                with self.condition:
                    if self.error is not None:
                        raise self.error
                    if not self.running or control.is_finished():
                        raise RuntimeError('Windows capture stopped during startup.')
                    self.control = control
                    self.condition.notify_all()
            except BaseException:
                self.stop()
                if control is not None:
                    control.stop()
                raise

    def get_latest_frame(self, *, with_timestamp=False):
        with self.condition:
            deadline = time.perf_counter() + .12
            while True:
                if self.error is not None:
                    raise self.error
                if not self.running or self.control is None or self.control.is_finished():
                    return None
                now = time.perf_counter()
                if now >= deadline:
                    return None
                if self.frame is not None and (self.video_mode or self.frame is not self.previous):
                    if now >= self.next_frame:
                        self.previous = self.frame
                        # Follow the requested clock through small timer slips.
                        scheduled = self.next_frame + self.period
                        self.next_frame = scheduled if scheduled > now else now + self.period
                        return (self.frame,self.present) if with_timestamp else self.frame
                    self.condition.wait(min(deadline, self.next_frame) - now)
                else:
                    self.condition.wait(deadline - now)

    def stop(self):
        with self.condition:
            control, self.control = self.control, None
            self.generation = None
            self.running = False
            self.frame = self.previous = self.error = None
            self.condition.notify_all()
        if control is not None:
            control.stop()

    def release(self):
        self.is_released = True
        self.stop()
