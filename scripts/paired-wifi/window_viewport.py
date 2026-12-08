"""Resize the real selected window and stream only its latest captured frame."""
import asyncio
import ctypes as c
from ctypes import wintypes as w
import math
import os
import sys
import threading
import time

from av import VideoFrame
import numpy as np

from display_target import displays, physical_pixels
from window_controls import identity, user


PORTRAIT_LAYOUT_WIDTH = 960
WINDOW_RESIZE_TOLERANCE = 6
WINDOW_RESIZE_TIMEOUT = .18
MAX_CAPTURE_DIMENSION = 3840
MAX_CAPTURE_PIXELS = 3840 * 2160
WINDOW_QUALITY = {'hd': (1920, 1080), '2k': (2560, 1440), '4k': (3840, 2160)}
QUALITY_RANK = {'hd': 1, '2k': 2, '4k': 3}
_WORKSPACE_RESTORE_LOCK = threading.Lock()
_LAST_WORKSPACE_RESTORE = -math.inf


def _try_restore_workspace():
    global _LAST_WORKSPACE_RESTORE
    state_dir = os.environ.get('DIANNOW_STATE_DIR')
    if not state_dir:
        return False
    now = time.monotonic()
    with _WORKSPACE_RESTORE_LOCK:
        if now - _LAST_WORKSPACE_RESTORE < 5.0:
            return False
        _LAST_WORKSPACE_RESTORE = now
    try:
        from display_workspace import restore_configured_workspace
        result = restore_configured_workspace(state_dir)
    except (OSError, RuntimeError, ValueError):
        return False
    return isinstance(result, dict) and result.get('state') in ('restored', 'ready')


class Placement(c.Structure):
    _fields_ = [('length', w.UINT), ('flags', w.UINT), ('show', w.UINT),
                ('minimum', w.POINT), ('maximum', w.POINT), ('normal', w.RECT)]


class MonitorInfo(c.Structure):
    _fields_ = [('size', w.DWORD), ('monitor', w.RECT), ('work', w.RECT), ('flags', w.DWORD)]


user.GetWindowRect.argtypes = [w.HWND, c.POINTER(w.RECT)]
user.GetWindowPlacement.argtypes = [w.HWND, c.POINTER(Placement)]
user.SetWindowPlacement.argtypes = [w.HWND, c.POINTER(Placement)]
user.SetWindowPos.argtypes = [w.HWND, w.HWND, c.c_int, c.c_int, c.c_int, c.c_int, w.UINT]
user.MonitorFromPoint.argtypes = [w.POINT, w.DWORD]
user.MonitorFromPoint.restype = w.HMONITOR
user.GetMonitorInfoW.argtypes = [w.HMONITOR, c.POINTER(MonitorInfo)]
user.GetMonitorInfoW.restype = w.BOOL
get_window_dpi = getattr(user, 'GetDpiForWindow', None)
if get_window_dpi:
    get_window_dpi.argtypes = [w.HWND]
    get_window_dpi.restype = w.UINT


def fitted_size(width, height, usable_width=3840, usable_height=3840, *, minimum_width=320, maximize=False):
    if any(type(n) is not int or not 1 <= n <= 16384 for n in (width, height)):
        raise ValueError('显示区尺寸无效')
    limit = min(usable_width / width, usable_height / height, MAX_CAPTURE_DIMENSION / max(width, height),
                math.sqrt(MAX_CAPTURE_PIXELS / (width * height)))
    scale = limit if maximize else min(limit, max(1, minimum_width / width, 240 / height))
    fit_width = int(width * scale + 1e-6) & ~1
    fit_height = int(height * scale + 1e-6) & ~1
    if minimum_width > 320:
        fit_width = max(fit_width, min(usable_width, minimum_width, MAX_CAPTURE_DIMENSION) & ~1)
        if fit_width >= 2:
            fit_height = min(fit_height, MAX_CAPTURE_PIXELS // fit_width) & ~1
    if min(fit_width, fit_height) < 2:
        raise ValueError('显示区尺寸比例无效')
    return fit_width, fit_height


def monitor_work_area(bounds):
    x, y, width, height = bounds
    monitor = user.MonitorFromPoint(w.POINT(x+width//2,y+height//2),0)
    info = MonitorInfo(size=c.sizeof(MonitorInfo))
    if monitor and user.GetMonitorInfoW(monitor,c.byref(info)):
        work = info.work
        if work.right>work.left and work.bottom>work.top:
            return work.left,work.top,work.right-work.left,work.bottom-work.top
    return bounds


def rendition_size(width, height, quality):
    long_side, short_side = WINDOW_QUALITY[quality]
    scale = min(1, long_side / max(width, height), short_side / min(width, height))
    return max(2, int(width * scale) & ~1), max(2, int(height * scale) & ~1)


def window_geometry(hwnd):
    rect = w.RECT()
    if not user.GetWindowRect(hwnd, c.byref(rect)):
        return None
    return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top


def near_geometry(first, second):
    return first is not None and second is not None and all(
        abs(a - b) <= WINDOW_RESIZE_TOLERANCE for a, b in zip(first, second)
    )


def centered_on(geometry, display):
    if geometry is None:
        return False
    x, y, width, height = geometry
    left, top, screen_width, screen_height = display
    return (left <= x + width // 2 < left + screen_width and
            top <= y + height // 2 < top + screen_height)


def wait_for_geometry(hwnd, requested, settle=0):
    started = time.monotonic()
    actual = window_geometry(hwnd)
    while True:
        elapsed = time.monotonic() - started
        if actual is None or elapsed >= WINDOW_RESIZE_TIMEOUT:
            return actual
        if elapsed >= settle and near_geometry(actual, requested):
            return actual
        time.sleep(.012)
        actual = window_geometry(hwnd)


class WindowPlacement:
    claimed = {}
    lock = threading.Lock()

    def __init__(self, hwnd, ident):
        self.hwnd, self.ident = hwnd, ident
        self.lease = None
        self.output = None
        self.monitor_size = None
        self.quality = 'hd'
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

    def resize(self, width, height, quality='hd', *, match_aspect=False):
        if any(type(n) is not int or not 1 <= n <= 16384 for n in (width, height)):
            raise ValueError('显示区尺寸无效')
        if not isinstance(quality,str) or quality not in WINDOW_QUALITY:
            raise ValueError('窗口清晰度无效')
        with self.lock:
            if self.lease is None or identity(self.hwnd) != self.ident:
                return
            self.quality = quality
            if self.lease['viewers'] > 1:
                mode = self.lease['display']
                if mode:
                    self.output, self.target_fps, self.monitor_size = mode
                return
            self._resize(width, height, match_aspect=match_aspect)
            self.lease['display'] = self.output, self.target_fps, self.monitor_size


    @property
    def fitted_window_size(self):
        lease = self.lease
        actual = lease.get('actual') if lease is not None else None
        return actual[2:] if actual else None

    @property
    def fit_owner(self):
        lease = self.lease
        return lease is not None and lease['viewers'] == 1

    def _resize(self, width, height, *, match_aspect=False):
        with physical_pixels():
            outputs = [display for display in displays() if display['attached'] and min(display['bounds'][2:])>0]
            candidates = [display for display in outputs if display.get('independent') and not display['primary']]
            if not candidates and _try_restore_workspace():
                for attempt in range(4):
                    outputs = [display for display in displays() if display['attached'] and min(display['bounds'][2:])>0]
                    candidates = [display for display in outputs if display.get('independent') and not display['primary']]
                    if candidates or attempt == 3:
                        break
                    time.sleep(.1)
            def fit_rank(display):
                width_available, height_available = display['bounds'][2:]
                return min(width_available / max(1, width), height_available / max(1, height))
            virtual = max(candidates, key=fit_rank, default=None)
            screen = virtual or next((display for display in outputs if display['primary']), None)
            if not screen:
                raise ValueError('当前没有可用显示器')
            portrait = height > width
            x, y, usable_width, usable_height = monitor_work_area(screen['bounds'])
            preserve_portrait_layout = portrait and not match_aspect
            dpi = (get_window_dpi(self.hwnd) or 96) if preserve_portrait_layout and get_window_dpi else 96
            minimum = math.ceil(PORTRAIT_LAYOUT_WIDTH * dpi / 96) if preserve_portrait_layout else 320
            if virtual and preserve_portrait_layout:
                # If another app is using the same landscape workspace, a
                # portrait app can still fill its viewer at an exact ratio.
                # Preserve the full layout floor when there is enough height.
                ratio_width = usable_height * width // height
                if ratio_width >= PORTRAIT_LAYOUT_WIDTH:
                    minimum = min(minimum, ratio_width)
            # Size the window on the 4K workspace to match the highest requested
            # quality tier in this lease. Starting at 1080P/2K avoids capturing
            # and CPU-downscaling 4K frames, while keeping Windows layout fixed
            # whenever quality steps down mid-session (e.g. 4K/2K -> HD).
            prior_tier = self.lease.get('placed_tier')
            target_tier = self.quality
            if prior_tier and QUALITY_RANK.get(prior_tier, 0) > QUALITY_RANK.get(target_tier, 0):
                target_tier = prior_tier
            use_full_workspace = virtual is not None and sorted(screen['bounds'][2:]) == [2160, 3840] and target_tier == '4k'
            fit_usable_w, fit_usable_h = usable_width, usable_height
            if virtual is not None and not use_full_workspace:
                long_side, short_side = WINDOW_QUALITY[target_tier]
                cap_w, cap_h = (short_side, long_side) if portrait else (long_side, short_side)
                fit_usable_w = min(usable_width, max(cap_w, minimum))
                fit_usable_h = min(usable_height, cap_h)
            width, height = fitted_size(width, height, fit_usable_w, fit_usable_h,
                                        minimum_width=minimum, maximize=use_full_workspace)
            self.target_fps = max(15, min(120, screen.get('sourceHz', screen['refresh']) or 60))
            self.output = 'virtual' if virtual else 'desktop'
            self.monitor_size = tuple(screen['bounds'][2:])
            x += (usable_width - width) // 2
            y += (usable_height - height) // 2
            geometry = (x, y, width, height)
            layout = (screen.get('name'), tuple(screen['bounds']), portrait, target_tier)
            previous_layout, previous_geometry = self.lease.get('geometry', (None, None))
            before = window_geometry(self.hwnd)
            zoomed = user.IsZoomed(self.hwnd)
            if (layout == previous_layout and not zoomed and
                    near_geometry(previous_geometry, geometry) and
                    near_geometry(before, self.lease.get('actual'))):
                return
            if zoomed:
                user.ShowWindowAsync(self.hwnd, 4)  # SW_SHOWNOACTIVATE
                deadline = time.monotonic()+.3
                while user.IsZoomed(self.hwnd) and time.monotonic()<deadline:
                    time.sleep(.01)
            flags = 0x0004 | 0x0010 | 0x4000  # no z-order, no focus, asynchronous
            if not user.SetWindowPos(self.hwnd, None, *geometry, flags):
                raise ValueError('此应用不允许调整窗口大小')
            crossing_output = before is not None and not centered_on(before, screen['bounds'])
            actual = wait_for_geometry(self.hwnd, geometry, .06 if crossing_output else 0)
            if crossing_output and centered_on(actual, screen['bounds']) and not near_geometry(actual, geometry):
                # A per-monitor DPI change can replace the first asynchronous
                # resize. Reapply once after the window is on the chosen output.
                if user.SetWindowPos(self.hwnd, None, *geometry, flags):
                    actual = wait_for_geometry(self.hwnd, geometry)
            self.lease['placed_tier'] = target_tier
            self.lease['geometry'] = layout, geometry
            self.lease['actual'] = actual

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
    def __init__(self, relayed=False, session_id=None, *, settle_refresh=math.inf, refresh_interval=60,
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
        self.flush_remaining = 0
        self.fresh_frames = self.repeated_frames = 0
        self.scaled = None
        self.quality = None
        self._scale_pool = []
        self._scale_shape = None

    def wake(self):
        if not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self.changed.set)

    def attach(self, source):
        self.source = source
        self.previous, self.serial = None, -1
        self.scaled = self.quality = None
        self.refresh_requested = False
        self.last_refresh = self.last_sent = -math.inf
        self.flush_remaining = 0
        self.settle_at = math.inf
        self.next_refresh = self.loop.time() + (self.settle_refresh if math.isfinite(self.settle_refresh) else self.refresh_interval)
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
                quality = getattr(source.placement,'quality','hd')
                quality_changed = self.quality is not None and quality != self.quality
                manual_at = self.last_refresh+.75 if self.refresh_requested else math.inf
                refresh_at = min(self.next_refresh, self.settle_at, manual_at)
                # Window Capture may emit very few frames while an app is
                # idle. Keep the direct receiver clock fed with cheap P-frames
                # from the last buffer, and emit a brief post-motion tail to
                # flush AMF's 1-frame pipeline and sharpen text quickly.
                if self.flush_remaining > 0:
                    flush_step = .16 if self.relayed else min(.025, self.idle_interval)
                    idle_at = self.last_sent + flush_step
                else:
                    idle_at = math.inf if self.relayed else self.last_sent + self.idle_interval
                refresh = now >= refresh_at or quality_changed
                if pixels is not None and (changed or refresh or now >= idle_at):
                    height, width = pixels.shape[:2]
                    if min(width, height) >= 2:
                        encode_width, encode_height = rendition_size(width,height,quality)
                        if (encode_width,encode_height)!=(width & ~1,height & ~1):
                            if changed or self.scaled is None or quality_changed:
                                import cv2
                                target_shape = (encode_height, encode_width, pixels.shape[2])
                                if self._scale_shape != target_shape:
                                    self._scale_shape = target_shape
                                    self._scale_pool = []
                                dst = None
                                for candidate in self._scale_pool:
                                    if candidate is not self.scaled and sys.getrefcount(candidate) <= 3:
                                        dst = candidate
                                        break
                                if dst is None:
                                    dst = np.empty(target_shape, dtype=pixels.dtype)
                                    if len(self._scale_pool) < 3:
                                        self._scale_pool.append(dst)
                                else:
                                    dst.setflags(write=True)
                                scaled=await asyncio.to_thread(cv2.resize,pixels,(encode_width,encode_height),
                                                               dst=dst,interpolation=cv2.INTER_LINEAR)
                                if source is not self.source:
                                    return None
                                scaled.setflags(write=False)
                                self.scaled=scaled
                            pixels=self.scaled
                        else:
                            self.scaled=None
                        frame = VideoFrame.from_numpy_buffer(pixels[:encode_height], format='bgra', width=encode_width)
                        self.previous, self.serial = source, serial
                        self.quality = quality
                        self.last_sent = now
                        if changed:
                            self.fresh_frames += 1
                            # Flush AMF's 1-frame pipeline after real motion without
                            # flooding extra duplicate encodes behind active scrolls.
                            if not self.relayed:
                                self.flush_remaining = 2 if self.fresh_frames >= 2 else 0
                            elif self.fresh_frames >= 2:
                                self.flush_remaining = 1
                        else:
                            self.repeated_frames += 1
                            if self.flush_remaining > 0:
                                self.flush_remaining -= 1
                        if refresh:
                            self.refresh_requested = False
                            self.last_refresh = now
                            self.next_refresh = now + self.refresh_interval
                            self.settle_at = math.inf
                        elif changed:
                            self.settle_at = now + self.settle_refresh if math.isfinite(self.settle_refresh) else math.inf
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
