"""Resize the real selected window and stream only its latest captured frame."""
import asyncio
import ctypes as c
from ctypes import wintypes as w
from fractions import Fraction
import math
import threading
import time

from aiortc import VideoStreamTrack
from aiortc.mediastreams import MediaStreamError
from av import VideoFrame

from display_target import displays, physical_pixels
from window_controls import identity, user


class Placement(c.Structure):
    _fields_ = [('length', w.UINT), ('flags', w.UINT), ('show', w.UINT),
                ('minimum', w.POINT), ('maximum', w.POINT), ('normal', w.RECT)]


user.GetWindowPlacement.argtypes = [w.HWND, c.POINTER(Placement)]
user.SetWindowPlacement.argtypes = [w.HWND, c.POINTER(Placement)]
user.SetWindowPos.argtypes = [w.HWND, w.HWND, c.c_int, c.c_int, c.c_int, c.c_int, w.UINT]


def fitted_size(width, height):
    if any(type(n) is not int or not 1 <= n <= 16384 for n in (width, height)):
        raise ValueError('显示区尺寸无效')
    scale = min(1, 3840 / max(width, height), math.sqrt((3840 * 2160) / (width * height)))
    return max(320, int(width * scale) & ~1), max(240, int(height * scale) & ~1)


class WindowPlacement:
    claimed = set()
    lock = threading.Lock()

    def __init__(self, hwnd, ident):
        self.hwnd, self.ident = hwnd, ident
        self.saved = None
        self.output = None
        self.target_fps = 60
        with self.lock:
            if hwnd in self.claimed:
                return
            previous = Placement(length=c.sizeof(Placement))
            with physical_pixels():
                if not user.GetWindowPlacement(hwnd, c.byref(previous)):
                    raise ValueError('Windows 无法读取窗口位置')
            self.claimed.add(hwnd)
            self.saved = previous

    def resize(self, width, height):
        width, height = fitted_size(width, height)
        if not self.saved or identity(self.hwnd) != self.ident:
            return
        with physical_pixels():
            outputs = [display for display in displays() if display['attached']]
            virtual = next((display for display in outputs if display['virtual'] and
                            not display['primary'] and not display.get('mirrored')), None)
            screen = virtual or next((display for display in outputs if display['primary']), None)
            if not screen:
                raise ValueError('当前没有可用显示器')
            x, y, usable_width, usable_height = screen['bounds']
            self.target_fps = max(15, min(120, screen.get('sourceHz', screen['refresh']) or 60))
            self.output = 'virtual' if virtual else 'desktop'
            if virtual:
                scale = min(1, usable_width / width, usable_height / height)
                width, height = int(width * scale) & ~1, int(height * scale) & ~1
            x += max(0, (usable_width - width) // 2)
            y += max(0, (usable_height - height) // 2)
            if user.IsZoomed(self.hwnd):
                user.ShowWindowAsync(self.hwnd, 4)  # SW_SHOWNOACTIVATE
            flags = 0x0004 | 0x0010 | 0x4000  # no z-order, no focus, asynchronous
            if not user.SetWindowPos(self.hwnd, None, x, y, width, height, flags):
                raise ValueError('此应用不允许调整窗口大小')

    def close(self):
        saved, self.saved = self.saved, None
        if saved is None:
            return
        try:
            with physical_pixels():
                if identity(self.hwnd) == self.ident:
                    saved.flags |= 4  # WPF_ASYNCWINDOWPLACEMENT
                    user.SetWindowPlacement(self.hwnd, c.byref(saved))
        finally:
            with self.lock:
                self.claimed.discard(self.hwnd)


class NativeWindowVideo(VideoStreamTrack):
    def __init__(self, relayed=False):
        super().__init__()
        self.source = None
        self.previous = None
        self.serial = -1
        self.loop = asyncio.get_running_loop()
        self.changed = asyncio.Event()
        self.started = time.perf_counter()
        self.pts = -1
        self.relayed = relayed

    def wake(self):
        if not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self.changed.set)

    def attach(self, source):
        self.source = source
        self.changed.set()

    async def recv(self):
        while self.readyState == 'live':
            self.changed.clear()
            source = self.source
            if source is not None and not source.closed:
                with source.lock:
                    pixels, serial, captured = source.latest, source.serial, source.captured
                if pixels is not None and (source is not self.previous or serial != self.serial):
                    height, width = pixels.shape[:2]
                    if min(width, height) >= 2:
                        frame = await asyncio.to_thread(VideoFrame.from_ndarray,
                                                        pixels[:height & ~1, :width & ~1], 'bgra')
                        if source is not self.source:
                            continue
                        self.previous, self.serial = source, serial
                        self.pts = max(self.pts + 1, round((captured - self.started) * 90000))
                        frame.pts, frame.time_base = self.pts, Fraction(1, 90000)
                        frame.opaque = {'fps': source.placement.target_fps, 'capturedAt': captured,
                                        'wifiRelayVideo': self.relayed}
                        return frame
            await self.changed.wait()
        raise MediaStreamError

    def stop(self):
        super().stop()
        self.attach(None)
