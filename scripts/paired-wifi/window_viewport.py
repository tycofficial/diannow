"""Resize the real selected window and stream only its latest captured frame."""
import asyncio
import ctypes as c
from ctypes import wintypes as w
import math
import threading
import time

from av import VideoFrame

from display_target import displays, physical_pixels
from window_controls import identity, user


class Placement(c.Structure):
    _fields_ = [('length', w.UINT), ('flags', w.UINT), ('show', w.UINT),
                ('minimum', w.POINT), ('maximum', w.POINT), ('normal', w.RECT)]


class MonitorInfo(c.Structure):
    _fields_ = [('size', w.DWORD), ('monitor', w.RECT), ('work', w.RECT), ('flags', w.DWORD)]


user.GetWindowPlacement.argtypes = [w.HWND, c.POINTER(Placement)]
user.SetWindowPlacement.argtypes = [w.HWND, c.POINTER(Placement)]
user.SetWindowPos.argtypes = [w.HWND, w.HWND, c.c_int, c.c_int, c.c_int, c.c_int, w.UINT]
user.MonitorFromPoint.argtypes = [w.POINT, w.DWORD]
user.MonitorFromPoint.restype = w.HMONITOR
user.GetMonitorInfoW.argtypes = [w.HMONITOR, c.POINTER(MonitorInfo)]
user.GetMonitorInfoW.restype = w.BOOL


def fitted_size(width, height, usable_width=3840, usable_height=3840, *, minimum_width=320):
    if any(type(n) is not int or not 1 <= n <= 16384 for n in (width, height)):
        raise ValueError('显示区尺寸无效')
    scale = min(max(1, minimum_width / width, 240 / height), usable_width / width, usable_height / height,
                3840 / max(width, height), math.sqrt((3840 * 2160) / (width * height)))
    fit = int(width * scale + 1e-6) & ~1, int(height * scale + 1e-6) & ~1
    if minimum_width > 320:
        fit = max(fit[0], min(usable_width, minimum_width) & ~1), fit[1]
    if min(fit) < 2:
        raise ValueError('显示区尺寸比例无效')
    return fit


def monitor_work_area(bounds):
    x, y, width, height = bounds
    monitor = user.MonitorFromPoint(w.POINT(x+width//2,y+height//2),0)
    info = MonitorInfo(size=c.sizeof(MonitorInfo))
    if monitor and user.GetMonitorInfoW(monitor,c.byref(info)):
        work = info.work
        if work.right>work.left and work.bottom>work.top:
            return work.left,work.top,work.right-work.left,work.bottom-work.top
    return bounds


class WindowPlacement:
    claimed = {}
    lock = threading.Lock()

    def __init__(self, hwnd, ident):
        self.hwnd, self.ident = hwnd, ident
        self.lease = None
        self.output = None
        self.target_fps = 60
        with self.lock:
            key = hwnd, ident
            existing = self.claimed.get(key)
            if existing is not None:
                existing['viewers'] += 1
                self.lease = existing
                return
            previous = Placement(length=c.sizeof(Placement))
            with physical_pixels():
                if not user.GetWindowPlacement(hwnd, c.byref(previous)):
                    raise ValueError('Windows 无法读取窗口位置')
            self.lease = self.claimed[key] = {'viewers': 1, 'saved': previous, 'display': None}

    def resize(self, width, height):
        with self.lock:
            if self.lease is None or identity(self.hwnd) != self.ident:
                return
            if self.lease['viewers'] > 1:
                mode = self.lease['display']
                if mode:
                    self.output, self.target_fps = mode
                return
            self._resize(width, height)
            self.lease['display'] = self.output, self.target_fps

    def _resize(self, width, height):
        with physical_pixels():
            outputs = [display for display in displays() if display['attached'] and min(display['bounds'][2:])>0]
            candidates = [display for display in outputs if display.get('independent') and not display['primary']]
            def fit_rank(display):
                width_available, height_available = display['bounds'][2:]
                return min(width_available / max(1, width), height_available / max(1, height))
            virtual = max(candidates, key=fit_rank, default=None)
            screen = virtual or next((display for display in outputs if display['primary']), None)
            if not screen:
                raise ValueError('当前没有可用显示器')
            x, y, usable_width, usable_height = monitor_work_area(screen['bounds'])
            # Keep the app in a desktop-width layout even on narrow phone
            # viewports. An independent tall workspace can retain the aspect.
            minimum = 960 if virtual and height > width else 720 if height > width else 320
            width, height = fitted_size(width, height, usable_width, usable_height, minimum_width=minimum)
            self.target_fps = max(15, min(120, screen.get('sourceHz', screen['refresh']) or 60))
            self.output = 'virtual' if virtual else 'desktop'
            x += (usable_width - width) // 2
            y += (usable_height - height) // 2
            if user.IsZoomed(self.hwnd):
                user.ShowWindowAsync(self.hwnd, 4)  # SW_SHOWNOACTIVATE
                deadline = time.monotonic()+.3
                while user.IsZoomed(self.hwnd) and time.monotonic()<deadline:
                    time.sleep(.01)
            flags = 0x0004 | 0x0010 | 0x4000  # no z-order, no focus, asynchronous
            if not user.SetWindowPos(self.hwnd, None, x, y, width, height, flags):
                raise ValueError('此应用不允许调整窗口大小')

    def close(self):
        with self.lock:
            lease, self.lease = self.lease, None
            if lease is None:
                return
            lease['viewers'] -= 1
            if lease['viewers']:
                return
            self.claimed.pop((self.hwnd, self.ident), None)
            with physical_pixels():
                if identity(self.hwnd) == self.ident:
                    saved = lease['saved']
                    saved.flags |= 4  # WPF_ASYNCWINDOWPLACEMENT
                    user.SetWindowPlacement(self.hwnd, c.byref(saved))


class NativeWindowFrames:
    def __init__(self, relayed=False, session_id=None, *, settle_refresh=1.2, refresh_interval=12,
                 idle_interval=1/12):
        self.source = None
        self.previous = None
        self.serial = -1
        self.loop = asyncio.get_running_loop()
        self.changed = asyncio.Event()
        self.relayed = relayed
        self.session_id = session_id
        self.settle_refresh, self.refresh_interval = settle_refresh, refresh_interval
        self.idle_interval = idle_interval
        self.refresh_requested = False
        self.next_refresh = self.settle_at = math.inf
        self.last_refresh = -math.inf
        self.last_sent = -math.inf
        self.fresh_frames = self.repeated_frames = 0

    def wake(self):
        if not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self.changed.set)

    def attach(self, source):
        self.source = source
        self.previous, self.serial = None, -1
        self.refresh_requested = False
        self.last_refresh = self.last_sent = -math.inf
        self.settle_at = math.inf
        self.next_refresh = self.loop.time() + self.settle_refresh
        self.changed.set()

    def request_refresh(self, source):
        if source is not self.source or source.closed:
            return False
        self.refresh_requested = True
        self.changed.set()
        return True

    async def next_frame(self, source):
        while source is self.source:
            self.changed.clear()
            if not source.closed:
                with source.lock:
                    pixels, serial, captured = source.latest, source.serial, source.captured
                now = self.loop.time()
                changed = source is not self.previous or serial != self.serial
                manual_at = self.last_refresh+.75 if self.refresh_requested else math.inf
                refresh_at = min(self.next_refresh, self.settle_at, manual_at)
                # Window Capture may emit very few frames while an app is
                # idle. Keep the direct receiver clock fed with cheap P-frames
                # from the last buffer. A fresh capture always wins.
                idle_at = math.inf if self.relayed else self.last_sent + self.idle_interval
                refresh = now >= refresh_at
                if pixels is not None and (changed or refresh or now >= idle_at):
                    height, width = pixels.shape[:2]
                    if min(width, height) >= 2:
                        frame = VideoFrame.from_numpy_buffer(pixels[:height & ~1], format='bgra', width=width & ~1)
                        self.previous, self.serial = source, serial
                        self.last_sent = now
                        if changed:
                            self.fresh_frames += 1
                        else:
                            self.repeated_frames += 1
                        if refresh:
                            self.refresh_requested = False
                            self.last_refresh = now
                            self.next_refresh = now + self.refresh_interval
                            self.settle_at = math.inf
                        elif changed:
                            self.settle_at = now + self.settle_refresh
                        frame.opaque = {'fps': source.placement.target_fps, 'capturedAt': captured,
                                        'preparedAt': time.perf_counter(), 'wifiRelayVideo': self.relayed,
                                        'windowVideo': True, 'sessionId': self.session_id,
                                        'windowRefresh': refresh}
                        return frame
                deadline = min(refresh_at, idle_at)
                if pixels is not None and deadline > now:
                    try:
                        await asyncio.wait_for(self.changed.wait(), deadline - now)
                    except TimeoutError:
                        pass
                    continue
            await self.changed.wait()
        return None
