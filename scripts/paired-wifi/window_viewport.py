"""Resize the real selected window and stream only its latest captured frame."""
import asyncio
import contextlib
import ctypes as c
from ctypes import wintypes as w
import math
import os
import sys
import threading
import time

from av import VideoFrame
import numpy as np

from desktop_apps import access_permitted
from display_target import displays, physical_pixels
from window_controls import identity, user


PORTRAIT_LAYOUT_WIDTH = 960
WINDOW_RESIZE_TOLERANCE = 6
WINDOW_RESIZE_TIMEOUT = .18
MIN_RESTORE_WIDTH = 64
MIN_RESTORE_HEIGHT = 64
MAX_CAPTURE_DIMENSION = 3840
MAX_CAPTURE_PIXELS = 3840 * 2160
WINDOW_QUALITY = {'2k': (2560, 1440), '4k': (3840, 2160)}
DEFAULT_WINDOW_QUALITY = '2k'
DEFAULT_WINDOW_FPS = 120
QUIET_WINDOW_FPS = 15
QUIET_WINDOW_SIZE = {'1440': (2560, 1440), '1080': (1920, 1080), '576': (1024, 576)}
SAMPLE_TOLERANCE = .0015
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
for _name, _args, _res in (
    ('IsWindow', [w.HWND], w.BOOL),
    ('IsWindowVisible', [w.HWND], w.BOOL),
    ('IsZoomed', [w.HWND], w.BOOL),
    ('IsIconic', [w.HWND], w.BOOL),
    ('ShowWindowAsync', [w.HWND, c.c_int], w.BOOL),
):
    _fn = getattr(user, _name, None)
    if _fn is not None:
        _fn.argtypes = _args
        _fn.restype = _res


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


def aspect_correction(request, actual, limits, padding=(0, 0)):
    """Try one achievable app rectangle, accounting for a native size clamp."""
    if not actual:
        return None
    dx, dy = padding
    width, height = request[0]-dx, request[1]-dy
    aw, ah = actual[2]-dx, actual[3]-dy
    mw, mh = limits[0]-dx, limits[1]-dy
    if min(width, height, aw, ah, mw, mh) <= 0:
        return None
    error = abs(aw*height/(ah*width)-1)
    if error <= .025:
        return None
    # An app can impose a minimum height on a landscape layout or a
    # minimum width in portrait. A single capped axis instead fixes the
    # maximum scale. If both were replaced, keep the larger usable axis.
    sx, sy = aw/width, ah/height
    tol = WINDOW_RESIZE_TOLERANCE
    if max(aw-width, ah-height)>tol or (aw<width-tol and ah<height-tol):
        scale = max(sx, sy)
    else:
        scale = min(sx, sy)
    scale = min(scale, mw/width, mh/height)
    w2 = min(mw, math.ceil(width*scale/2)*2)
    h2 = min(mh, math.ceil(height*scale/2)*2)
    if (min(w2,h2)<2 or max(w2+dx,h2+dy)>MAX_CAPTURE_DIMENSION
            or (w2+dx)*(h2+dy)>MAX_CAPTURE_PIXELS
            or abs(w2*height/(h2*width)-1)+.01>=error):
        return None
    return w2+dx,h2+dy


def monitor_work_area(bounds):
    x, y, width, height = bounds
    monitor = user.MonitorFromPoint(w.POINT(x+width//2,y+height//2),0)
    info = MonitorInfo(size=c.sizeof(MonitorInfo))
    if monitor and user.GetMonitorInfoW(monitor,c.byref(info)):
        work = info.work
        if work.right>work.left and work.bottom>work.top:
            return work.left,work.top,work.right-work.left,work.bottom-work.top
    return bounds


def window_quality(quality):
    # Old viewers still send hd on congestion. Keep their connections working
    # without letting an old auto-quality loop take the window below 2K.
    if quality in ('hd', 'auto'):
        return DEFAULT_WINDOW_QUALITY
    if not isinstance(quality, str) or quality not in WINDOW_QUALITY:
        raise ValueError('窗口清晰度无效')
    return quality


def rendition_size(width, height, quality=DEFAULT_WINDOW_QUALITY, *, quiet_quality=None):
    # The power limit belongs to the connection, never to a shared window
    # placement or a viewer-supplied winSelect/winFit preference.
    if quiet_quality is not None:
        long_side, short_side = QUIET_WINDOW_SIZE.get(quiet_quality, (854,480))
    else:
        long_side, short_side = WINDOW_QUALITY[window_quality(quality)]
    scale = min(1, long_side / max(width, height), short_side / min(width, height))
    if quiet_quality is not None:
        # Nearest even dimensions preserve 16:9 at 854 x 480. Never round a
        # native odd dimension above the original buffer.
        return tuple(max(2, min(side & ~1, int(side * scale + 1) & ~1)) for side in (width, height))
    return max(2, int(width * scale) & ~1), max(2, int(height * scale) & ~1)


def window_geometry(hwnd):
    rect = w.RECT()
    if not user.GetWindowRect(hwnd, c.byref(rect)):
        return None
    return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top


def capture_padding(hwnd, rect):
    # WGC omits the invisible resize border from GetWindowRect. Measure
    # it in physical pixels rather than assuming a fixed DPI or frame style.
    if not rect or not getattr(user, 'GetWindowLongW', None):
        return 0, 0
    visible = w.RECT()
    if c.windll.dwmapi.DwmGetWindowAttribute(w.HWND(hwnd), 9, c.byref(visible), c.sizeof(visible)) != 0:
        return 0, 0
    dx = rect[2] - (visible.right - visible.left)
    dy = rect[3] - (visible.bottom - visible.top)
    return (dx, dy) if 0 <= dx <= 64 and 0 <= dy <= 64 else (0, 0)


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


def _is_virtual_output(display):
    return bool(display.get('independent') or (display.get('virtual') and not display.get('primary')))


def _reserved_extended_names():
    module = sys.modules.get('extended_pool')
    if module is None:
        try:
            import extended_pool as module
        except ImportError:
            return set()
    fn = getattr(module, 'reserved_names', None)
    if fn is None:
        return set()
    try:
        return set(fn() or ())
    except Exception:
        return set()


def _on_reserved_extended(geometry, outputs, reserved):
    if not reserved or geometry is None:
        return False
    return any(
        display.get('name') in reserved and centered_on(geometry, display['bounds'])
        for display in outputs
    )


def _valid_geometry(geometry):
    if geometry is None or len(geometry) != 4:
        return False
    x, y, width, height = geometry
    return (all(isinstance(v, int) and not isinstance(v, bool) for v in (x, y, width, height))
            and width >= MIN_RESTORE_WIDTH and height >= MIN_RESTORE_HEIGHT)


def _usable_on_display(geometry, display_bounds, work):
    if not _valid_geometry(geometry) or not centered_on(geometry, display_bounds):
        return False
    x, y, width, height = geometry
    wx, wy, ww, wh = work
    return (width <= ww + 32 and height <= wh + 32
            and x + width > wx + 40 and x < wx + ww - 40
            and y >= wy - 16 and y < wy + wh - 40)


def _fit_in_work_area(geometry, work):
    wx, wy, ww, wh = work
    if _valid_geometry(geometry):
        width = max(MIN_RESTORE_WIDTH, min(geometry[2], ww))
        height = max(MIN_RESTORE_HEIGHT, min(geometry[3], wh))
    else:
        width = max(MIN_RESTORE_WIDTH, min(ww, max(320, ww * 3 // 4)))
        height = max(MIN_RESTORE_HEIGHT, min(wh, max(240, wh * 3 // 4)))
    x = wx + max(0, (ww - width) // 2)
    y = wy + max(0, (wh - height) // 2)
    return x, y, width, height


def _window_alive(hwnd, ident):
    if identity(hwnd) != ident:
        return False
    is_window = getattr(user, 'IsWindow', None)
    if is_window and not is_window(hwnd):
        return False
    is_visible = getattr(user, 'IsWindowVisible', None)
    if is_visible and not is_visible(hwnd):
        return False
    return True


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
    _window_locks = {}

    @classmethod
    @contextlib.contextmanager
    def _lock_window(cls, key):
        with cls.lock:
            entry = cls._window_locks.get(key)
            if entry is None:
                entry = [threading.Lock(), 0]
                cls._window_locks[key] = entry
            entry[1] += 1
        try:
            with entry[0]:
                yield
        finally:
            with cls.lock:
                entry[1] -= 1
                if entry[1] <= 0 and cls._window_locks.get(key) is entry:
                    cls._window_locks.pop(key, None)

    @staticmethod
    def _capture_restore_state(hwnd):
        previous = Placement(length=c.sizeof(Placement))
        with physical_pixels():
            if not user.GetWindowPlacement(hwnd, c.byref(previous)):
                raise ValueError('Windows 无法读取窗口位置')
            rect = window_geometry(hwnd)
            zoomed = bool(getattr(user, 'IsZoomed', lambda _: False)(hwnd))
            iconic = bool(getattr(user, 'IsIconic', lambda _: False)(hwnd))
            try:
                outputs = [d for d in displays() if d.get('attached') and min(d['bounds'][2:]) > 0]
            except Exception:
                outputs = []
        normal_rect = (
            previous.normal.left,
            previous.normal.top,
            previous.normal.right - previous.normal.left,
            previous.normal.bottom - previous.normal.top,
        )
        maximized = zoomed or previous.show == 3 or (previous.show in (2, 6, 7) and bool(previous.flags & 2))
        live_rect = None if iconic or not _valid_geometry(rect) else rect
        normal = live_rect if (not maximized and live_rect is not None) else (
            normal_rect if _valid_geometry(normal_rect) else None
        )
        anchor = live_rect or normal
        reserved = _reserved_extended_names()
        if _on_reserved_extended(anchor, outputs, reserved):
            raise ValueError('该窗口位于扩展屏上，不能抢占')
        origin = next((d for d in outputs if centered_on(anchor, d['bounds'])), None) if anchor is not None else None
        origin_virtual = bool(origin is not None and _is_virtual_output(origin))
        display_name = None if (origin is None or origin_virtual) else origin.get('name')
        return {
            'placement': previous,
            'rect': live_rect,
            'normal': normal,
            'maximized': maximized,
            'display_name': display_name,
            'origin_virtual': origin_virtual,
        }

    @staticmethod
    def _restore_target(lease):
        restore = lease.get('restore')
        if restore is None:
            return None, None, False
        try:
            outputs = [d for d in displays() if d.get('attached') and min(d['bounds'][2:]) > 0]
        except Exception:
            outputs = []
        if not outputs:
            return None, None, bool(restore.get('maximized'))
        physical = [d for d in outputs if not _is_virtual_output(d)]
        primary = next((d for d in physical if d.get('primary')), None) or (physical[0] if physical else None)
        if primary is None:
            reserved = _reserved_extended_names()
            unreserved = [d for d in outputs if d.get('name') not in reserved]
            pool = unreserved or outputs
            primary = next((d for d in pool if d.get('primary')), pool[0])
        target = None
        if not restore.get('origin_virtual'):
            display_name = restore.get('display_name')
            if display_name:
                target = next((d for d in physical if d.get('name') == display_name), None)
            if target is None:
                anchor = restore.get('rect') or restore.get('normal')
                if anchor is not None:
                    target = next((d for d in physical if centered_on(anchor, d['bounds'])), None)
        fallback = target is None
        if fallback:
            target = primary
        work = monitor_work_area(target['bounds'])
        normal = restore.get('normal')
        if not fallback and _usable_on_display(normal, target['bounds'], work):
            geometry = normal
        else:
            geometry = _fit_in_work_area(normal, work)
        return target, geometry, bool(restore.get('maximized'))

    def __init__(self, hwnd, ident, *, access_allowed=None):
        self.access_allowed = access_allowed
        self.allow_2k = self.allow_1080 = self.allow_1k = None
        self.allow_reading = self.allow_layout = None
        self.browser_fit = False
        self.window_pixels = False
        self.pixel_zoom = 100
        self.quiet_fit = False
        self.quiet_fps = None
        self.mode_note = ''
        self.hwnd, self.ident = hwnd, ident
        self.lease = None
        self.output = None
        self.monitor_size = None
        self.quality = DEFAULT_WINDOW_QUALITY
        self.source_fps = self.target_fps = DEFAULT_WINDOW_FPS
        key = hwnd, ident
        with self._lock_window(key):
            with self.lock:
                existing = self.claimed.get(key)
                if existing is not None:
                    existing['viewers'] += 1
                    self.lease = existing
                    return
            restore = self._capture_restore_state(hwnd)
            with self.lock:
                self.lease = self.claimed[key] = {
                    'viewers': 1,
                    'saved': restore['placement'],
                    'restore': restore,
                    'display': None,
                }

    def resize(self, width, height, quality=DEFAULT_WINDOW_QUALITY, *, fps=DEFAULT_WINDOW_FPS, match_aspect=False):
        if any(type(n) is not int or not 1 <= n <= 16384 for n in (width, height)):
            raise ValueError('显示区尺寸无效')
        quality = window_quality(quality)
        if type(fps) is not int or fps not in (60, 120):
            raise ValueError('窗口帧率无效')
        with self._lock_window((self.hwnd, self.ident)):
            with self.lock:
                if self.lease is None or identity(self.hwnd) != self.ident:
                    return
                self.quality = quality
                if self.lease['viewers'] > 1:
                    mode = self.lease['display']
                    if mode:
                        self.output, self.source_fps, self.monitor_size = mode
                    self.target_fps = min(fps, self.source_fps)
                    return
            self._resize(width, height, fps=fps, match_aspect=match_aspect)
            with self.lock:
                if self.lease is not None:
                    self.lease['display'] = self.output, self.source_fps, self.monitor_size


    @property
    def fitted_window_size(self):
        lease = self.lease
        actual = lease.get('actual') if lease is not None else None
        if not actual:
            return None
        dx, dy = lease.get('capture_padding', (0, 0))
        return actual[2] - dx, actual[3] - dy

    @property
    def fit_owner(self):
        lease = self.lease
        return lease is not None and lease['viewers'] == 1

    def _check_access(self):
        if not access_permitted(self.access_allowed):
            raise ValueError('远控权限已变化，取消调整窗口')

    def _exclusive_source(self, mobile=False, quality='1440'):
        # Do not resize another window's work area, even if the two clients
        # share an authenticated connection. Recheck just before CDS apply.
        with self.lock:
            exclusive=(self.lease is not None and self.lease['viewers']==1
                       and len(self.claimed)==1 and self.claimed.get((self.hwnd,self.ident)) is self.lease)
        grant=self.allow_reading if mobile else {
            '480':self.allow_layout,'576':self.allow_1k,'1080':self.allow_1080,'1440':self.allow_2k
        }.get(quality)
        return (exclusive and grant is not None and access_permitted(grant)
                and access_permitted(self.access_allowed) and identity(self.hwnd)==self.ident)

    def _restore_mode(self, lease):
        mode=lease.get('temporary_mode')
        if not mode:return True
        if not mode.restore():
            self.mode_note='独立屏已变更，未覆盖当前设置'
            return False
        lease.pop('temporary_mode',None)
        return True

    def _resize(self, width, height, *, fps, match_aspect=False):
        with physical_pixels():
            self.mode_note=''
            tier=('1440' if self.allow_2k is not None and access_permitted(self.allow_2k)
                  else '1080' if self.allow_1080 is not None and access_permitted(self.allow_1080)
                  else '576' if self.allow_1k is not None and access_permitted(self.allow_1k)
                  else '480' if self.browser_fit and self.allow_layout is not None and access_permitted(self.allow_layout)
                  else None)
            high=tier is not None
            if self.window_pixels and not high:
                self.mode_note='需要合盖、已解锁且仅一个远控会话才能放大窗口'
            reading=(not high and height>width and self.allow_reading is not None
                     and access_permitted(self.allow_reading))
            if not (high or reading):self._restore_mode(self.lease)
            reserved = _reserved_extended_names()
            outputs = [display for display in displays() if display['attached'] and min(display['bounds'][2:])>0]
            before = window_geometry(self.hwnd)
            if _on_reserved_extended(before, outputs, reserved):
                raise ValueError('该窗口位于扩展屏上，不能抢占')
            independent = [display for display in outputs if display.get('independent') and not display['primary']]
            candidates = [display for display in independent if display.get('name') not in reserved]
            self._check_access()
            if not independent and not self.quiet_fit and _try_restore_workspace():
                for attempt in range(4):
                    reserved = _reserved_extended_names()
                    outputs = [display for display in displays() if display['attached'] and min(display['bounds'][2:])>0]
                    independent = [display for display in outputs if display.get('independent') and not display['primary']]
                    candidates = [display for display in independent if display.get('name') not in reserved]
                    if candidates or independent or attempt == 3:
                        break
                    time.sleep(.1)
            def fit_rank(display):
                width_available, height_available = display['bounds'][2:]
                return min(width_available / max(1, width), height_available / max(1, height))
            virtual = max(candidates, key=fit_rank, default=None)
            portrait_mode=False
            if high or reading:
                from quiet_workspace import TemporaryMode, eligible
                dedicated = [d for d in candidates if eligible(d)]
                valid=lambda:self._exclusive_source(mobile=reading,quality=tier)
                if len(dedicated)==1 and valid():
                    lease_mode=self.lease.setdefault('temporary_mode',TemporaryMode())
                    try:
                        virtual=lease_mode.apply(dedicated[0],height>width,valid,mobile=reading,quality=tier,
                                                 fps=self.quiet_fps or QUIET_WINDOW_FPS)
                        portrait_mode=reading
                        if reading:self.mode_note='手机适配 · 退出后恢复'
                    except (OSError,RuntimeError,ValueError):
                        # A rejected downshift must not leave a higher temporary mode running.
                        self._restore_mode(self.lease)
                        label={'480':'浏览器适配','576':'1K','1080':'1080p'}.get(tier,'2K')
                        self.mode_note=('暂时无法启用手机竖屏' if reading else '独立屏暂不能切换到 '+label)+'，已保留可用画面'
                        self._check_access()
                        # Never reuse stale coordinates after a rejected transition.
                        virtual=next((d for d in displays() if d.get('name')==dedicated[0]['name']
                                      and eligible(d) and d['name'] not in _reserved_extended_names()),None)
                        if not virtual:raise ValueError('独立屏已不可用，请重新选择窗口')
                else:
                    if independent:
                        self.mode_note='独立屏正忙，已保留可用画面'
                    elif tier in QUIET_WINDOW_SIZE and not self.window_pixels:
                        self.mode_note='当前使用浏览器布局，手动选档可放大窗口'
                    elif tier in QUIET_WINDOW_SIZE:
                        self.mode_note='需要合盖、已解锁且仅一个远控会话才能放大窗口'
            screen = virtual or next((display for display in outputs if display['primary']), None)
            if not screen:
                raise ValueError('当前没有可用显示器')
            portrait = height > width
            x, y, usable_width, usable_height = monitor_work_area(screen['bounds'])
            origin_x,origin_y=x,y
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
            # Capture at the selected resolution on the independent display.
            # A 4K -> 2K switch should stop paying for 4K capture and resizing.
            # Keep the user's primary desktop at its existing fit policy.
            fit_usable_w, fit_usable_h = usable_width, usable_height
            # Window capture reads the HWND, not a crop of the primary screen.
            # With no secondary output, allow only the selected private app to
            # render a larger surface. Never request a primary display change.
            pixel_fit = (self.window_pixels and self.quiet_fit and self.browser_fit and match_aspect
                         and tier in QUIET_WINDOW_SIZE and not independent and len(outputs)==1
                         and screen['primary'] and screen.get('name') not in reserved
                         and self._exclusive_source(quality=tier))
            if (pixel_fit and getattr(user, 'GetWindowLongW', None)
                    and not (user.GetWindowLongW(self.hwnd, -16) & 0x00040000)):
                pixel_fit = False
                self.mode_note = '此应用不支持自由调整窗口大小'
            if pixel_fit:
                long_side, short_side = QUIET_WINDOW_SIZE[tier]
                cap_w, cap_h = (short_side, long_side) if portrait else (long_side, short_side)
                fit_usable_w = cap_w * 100 // self.pixel_zoom
                fit_usable_h = cap_h * 100 // self.pixel_zoom
                self.mode_note = '仅放大所选窗口，退出后还原'
            elif virtual is not None:
                long_side, short_side = WINDOW_QUALITY[self.quality]
                cap_w, cap_h = (short_side, long_side) if portrait else (long_side, short_side)
                fit_usable_w = min(usable_width, max(cap_w, minimum))
                fit_usable_h = min(usable_height, cap_h)
                if portrait_mode:
                    # Let desktop apps reflow near phone width. Leave enough
                    # canvas height for browser bars or a long portrait view.
                    fit_usable_w = min(fit_usable_w,520)
            width, height = fitted_size(width, height, fit_usable_w, fit_usable_h,
                                        minimum_width=minimum, maximize=pixel_fit or (virtual is not None and not self.browser_fit))
            if pixel_fit:
                dx, dy = capture_padding(self.hwnd, before)
                width += dx
                height += dy
            self.source_fps = max(1, screen.get('sourceHz') or screen.get('refresh') or 60)
            self.target_fps = min(self.quiet_fps or fps, self.source_fps)
            self.output = 'virtual' if virtual else 'desktop'
            self.monitor_size = tuple(screen['bounds'][2:])
            # Keep the title bar reachable while the capture extends to the
            # right or below the desktop. Other windows retain their geometry.
            x += max(0, (usable_width - width) // 2)
            y += max(0, (usable_height - height) // 2)
            geometry = (x, y, width, height)
            layout = (screen.get('name'), tuple(screen['bounds']), portrait, self.quality, pixel_fit)
            previous_layout, previous_geometry = self.lease.get('geometry', (None, None))
            before = window_geometry(self.hwnd)
            zoomed = user.IsZoomed(self.hwnd)
            if (layout == previous_layout and not zoomed and
                    near_geometry(previous_geometry, geometry) and
                    near_geometry(before, self.lease.get('actual'))):
                if pixel_fit and not near_geometry(before, geometry):
                    self.mode_note = '应用限制了窗口尺寸，已保留可用画面'
                return
            if zoomed:
                self._check_access()
                user.ShowWindowAsync(self.hwnd, 4)  # SW_SHOWNOACTIVATE
                deadline = time.monotonic()+.3
                while user.IsZoomed(self.hwnd) and time.monotonic()<deadline:
                    time.sleep(.01)
            flags = 0x0004 | 0x0010 | 0x4000  # no z-order, no focus, asynchronous
            self._check_access()
            if pixel_fit:
                if not self._exclusive_source(quality=tier):
                    raise ValueError('窗口权限已变化，取消放大')
                if width > usable_width or height > usable_height:
                    # SWP_NOSENDCHANGING keeps the default window procedure
                    # from clipping the capture to the desktop tracking size.
                    flags |= 0x0400
            if not user.SetWindowPos(self.hwnd, None, *geometry, flags):
                raise ValueError('此应用不允许调整窗口大小')
            crossing_output = before is not None and not centered_on(before, screen['bounds'])
            actual = wait_for_geometry(self.hwnd, geometry, .06 if crossing_output else 0)
            if not pixel_fit and crossing_output and centered_on(actual, screen['bounds']) and not near_geometry(actual, geometry):
                # A per-monitor DPI change can replace the first asynchronous
                # resize. Reapply once after the window is on the chosen output.
                self._check_access()
                if user.SetWindowPos(self.hwnd, None, *geometry, flags):
                    actual = wait_for_geometry(self.hwnd, geometry)
            # Correct the selected app on either an independent display or
            # the original desktop. Never change a monitor mode to fix bars.
            if (self.browser_fit and match_aspect and actual
                    and (pixel_fit or centered_on(actual,screen['bounds']))
                    and not near_geometry(actual,geometry)):
                padding=capture_padding(self.hwnd,actual)
                limits=(fit_usable_w+padding[0],fit_usable_h+padding[1]) if pixel_fit else (usable_width,usable_height)
                corrected=aspect_correction((width,height),actual,limits,padding)
                if corrected:
                    w2,h2=corrected
                    adjusted=(origin_x+max(0,(usable_width-w2)//2),
                              origin_y+max(0,(usable_height-h2)//2),w2,h2)
                    self._check_access()
                    if pixel_fit and not self._exclusive_source(quality=tier):
                        raise ValueError('窗口权限已变化，取消放大')
                    if (self.fit_owner and identity(self.hwnd)==self.ident and
                            user.SetWindowPos(self.hwnd,None,*adjusted,flags)):
                        actual=wait_for_geometry(self.hwnd,adjusted)
            if pixel_fit and not near_geometry(actual, geometry):
                self.mode_note = '应用限制了窗口尺寸，已保留可用画面'
            self.lease['oversized'] = bool(pixel_fit and actual and
                                           (actual[2] > usable_width or actual[3] > usable_height))
            self.lease['capture_padding'] = capture_padding(self.hwnd, actual) if pixel_fit else (0, 0)
            self.lease['geometry'] = layout, geometry
            self.lease['actual'] = actual

    def _can_restore(self):
        return _window_alive(self.hwnd, self.ident) and access_permitted(self.access_allowed)

    def _restore(self, lease):
        with physical_pixels():
            if not self._can_restore():
                return
            target, geometry, maximized = self._restore_target(lease)
            if target is None or geometry is None:
                saved = lease['saved']
                saved.flags |= 4  # WPF_ASYNCWINDOWPLACEMENT
                if not self._can_restore():
                    return
                user.SetWindowPlacement(self.hwnd, c.byref(saved))
                return
            current = window_geometry(self.hwnd)
            reserved = _reserved_extended_names()
            if reserved:
                try:
                    outputs = [d for d in displays() if d.get('attached') and min(d['bounds'][2:]) > 0]
                except Exception:
                    outputs = []
                if _on_reserved_extended(current, outputs, reserved):
                    return
            zoomed = bool(getattr(user, 'IsZoomed', lambda _: False)(self.hwnd))
            on_target = centered_on(current, target['bounds'])
            if maximized and zoomed and on_target:
                return
            if not maximized and not zoomed and on_target and near_geometry(current, geometry):
                return
            if zoomed:
                if not self._can_restore():
                    return
                user.ShowWindowAsync(self.hwnd, 4)  # SW_SHOWNOACTIVATE
                deadline = time.monotonic() + .3
                while user.IsZoomed(self.hwnd) and time.monotonic() < deadline:
                    if not self._can_restore():
                        return
                    time.sleep(.01)
                current = window_geometry(self.hwnd)
            if not self._can_restore():
                return
            crossing_output = current is not None and not centered_on(current, target['bounds'])
            flags = 0x0004 | 0x0010 | 0x4000  # no z-order, no focus, asynchronous
            moved = bool(user.SetWindowPos(self.hwnd, None, *geometry, flags))
            actual = None
            if moved:
                actual = wait_for_geometry(self.hwnd, geometry, .06 if crossing_output else 0)
                if not self._can_restore():
                    return
                if crossing_output and (not centered_on(actual, target['bounds']) or not near_geometry(actual, geometry)):
                    if user.SetWindowPos(self.hwnd, None, *geometry, flags):
                        actual = wait_for_geometry(self.hwnd, geometry)
                        if not self._can_restore():
                            return
            if not moved or not centered_on(actual, target['bounds']):
                if not self._can_restore():
                    return
                fallback = Placement(length=c.sizeof(Placement))
                fallback.flags = 4  # WPF_ASYNCWINDOWPLACEMENT
                fallback.show = 3 if maximized else 4
                fallback.normal = w.RECT(
                    geometry[0], geometry[1], geometry[0] + geometry[2], geometry[1] + geometry[3]
                )
                user.SetWindowPlacement(self.hwnd, c.byref(fallback))
                return
            if maximized and not getattr(user, 'IsZoomed', lambda _: False)(self.hwnd):
                if not self._can_restore():
                    return
                user.ShowWindowAsync(self.hwnd, 3)  # SW_SHOWMAXIMIZED

    def close(self):
        with self._lock_window((self.hwnd, self.ident)):
            with self.lock:
                lease, self.lease = self.lease, None
                if lease is None:
                    return
                lease['viewers'] -= 1
                if lease['viewers'] > 0:
                    return
                self.claimed.pop((self.hwnd, self.ident), None)
            try:
                self._restore(lease)
            finally:
                self._restore_mode(lease)


class NativeWindowFrames:
    # A static image still has to drain delayed codecs and keep mobile
    # decoders alive. Ordinary repeats are not keyframes or fresh captures.
    heartbeat_interval = 1.0

    def __init__(self, relayed=False, session_id=None, *, settle_refresh=math.inf, refresh_interval=60,
                 idle_interval=1/12, clock=time.perf_counter):
        self.source = None
        self.previous = None
        self.serial = -1
        self.loop = asyncio.get_running_loop()
        # On Windows Python 3.12 the loop clock advances in 15.625 ms ticks.
        # Use the same high-resolution counter as the capture callback.
        self.clock = clock
        self.changed = asyncio.Event()
        self.relayed = relayed
        self.session_id = session_id
        self.settle_refresh, self.refresh_interval = settle_refresh, refresh_interval
        self.idle_interval = idle_interval
        self.refresh_requested = False
        self.next_refresh = self.settle_at = math.inf
        self.last_refresh = -math.inf
        self.last_sent = -math.inf
        self.last_capture = None
        self.capture_interval = 0
        self.flush_remaining = 0
        self.fresh_frames = self.repeated_frames = 0
        # Keep both values across attach() so replacing the selected window
        # cannot reset the per-connection quality or bypass its cadence.
        self.quiet_quality = None
        self.quiet_fps = QUIET_WINDOW_FPS
        self.last_output_at = -math.inf
        self._quiet_waiting = False
        self.scaled = None
        self.quality = None
        self.fps = None
        self.encode_size = None
        self.next_sample = -math.inf
        self._scale_pool = []
        self._scale_shape = None
        self._resize_job = None

    def wake(self):
        if self._quiet_waiting and self.quiet_quality is not None:
            # The next sample reads the newest capture at the deadline. Avoid
            # posting 120 callbacks/s to the main loop between two samples.
            return
        if not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self.changed.set)

    def attach(self, source):
        if source is not self.source and self._resize_job is not None:
            # cv2 may keep writing after its asyncio wrapper was cancelled.
            # Drop this pool rather than share that destination with a new view.
            self._scale_pool = []
            self._resize_job.cancel()
        self.source = source
        self.previous, self.serial = None, -1
        self.scaled = self.quality = self.fps = self.encode_size = None
        self.next_sample = -math.inf
        self.refresh_requested = False
        self.last_refresh = self.last_sent = -math.inf
        self.last_capture = None
        self.capture_interval = 0
        self.flush_remaining = 0
        self.settle_at = math.inf
        self.next_refresh = self.clock() + (self.settle_refresh if math.isfinite(self.settle_refresh) else self.refresh_interval)
        self.changed.set()

    def mark_delivered(self, now=None):
        if self.source is None or self.previous is not self.source:
            return
        current = self.clock() if now is None else now
        if current > self.last_sent:
            self.last_sent = current
        self.last_output_at = max(self.last_output_at, current)

    def _output_profile(self, source, pixels):
        height, width = pixels.shape[:2]
        quiet = self.quiet_quality
        quality = window_quality(getattr(source.placement, 'quality', DEFAULT_WINDOW_QUALITY)) if quiet is None else quiet
        size = rendition_size(width, height, quality, quiet_quality=quiet)
        fps = int(source.placement.target_fps)
        return quality, size, fps if quiet is None else min(fps, self.quiet_fps)

    def expected_profile(self):
        source = self.source
        if source is None or source.closed:
            return None
        with source.lock:
            pixels = source.latest
        if pixels is None:
            return None
        height, width = pixels.shape[:2]
        if min(width, height) < 2:
            return None
        _, (encode_width, encode_height), fps = self._output_profile(source, pixels)
        return (encode_width, encode_height, fps, not self.relayed)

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
                if pixels is None or min(pixels.shape[:2]) < 2:
                    await self.changed.wait()
                    continue
                now = self.clock()
                changed = source is not self.previous or serial != self.serial
                quiet = self.quiet_quality
                quality, (encode_width, encode_height), fps = self._output_profile(source, pixels)
                if quiet is not None and now < self.last_output_at + 1 / fps:
                    # Apply the hard ceiling to refreshes, resizes, duplicates
                    # and rapid window changes as well as ordinary motion.
                    self._quiet_waiting = True
                    try:
                        await asyncio.wait_for(self.changed.wait(), self.last_output_at + 1 / fps - now)
                    except TimeoutError:
                        pass
                    finally:
                        self._quiet_waiting = False
                    continue
                quality_changed = self.quality is not None and quality != self.quality
                fps_changed = self.fps is not None and fps != self.fps
                height, width = pixels.shape[:2]
                size_changed = self.encode_size is not None and (encode_width, encode_height) != self.encode_size
                # Only pace when a higher-refresh source feeds a lower target.
                # Keep reading the newest WGC slot while waiting, including
                # the final update if scrolling stops between two samples.
                paced = quiet is None and getattr(source.placement, 'source_fps', fps) > fps
                fresh_at = self.next_sample if paced else now
                manual_at = self.last_refresh+.75 if self.refresh_requested else math.inf
                refresh_at = min(self.next_refresh, self.settle_at, manual_at)
                # WGC can run slower than the display (e.g. 30 Hz on 120 Hz).
                # Give the next capture priority over AMF's post-motion flush.
                # A fixed 10 ms timeout inserted a duplicate between every
                # pair of 60 Hz updates. Fresh frames never wait on this timer.
                if self.flush_remaining > 0:
                    period = max(1 / 60, 1 / fps, self.capture_interval)
                    flush_step = .16 if self.relayed else min(1.5 * period, self.idle_interval)
                    if self.capture_interval == 0 and not self.relayed:
                        # Allow the second real capture to establish cadence.
                        flush_step = min(.075, self.idle_interval)
                    idle_at = self.last_sent + flush_step
                else:
                    sparse = self.relayed or quiet is not None
                    idle_at = self.last_sent + (self.heartbeat_interval if sparse else self.idle_interval)
                refresh = now >= refresh_at or quality_changed or fps_changed or size_changed
                ready = now + SAMPLE_TOLERANCE >= fresh_at if changed else now >= idle_at
                if ready or refresh:
                    if (encode_width,encode_height)!=(width & ~1,height & ~1):
                        if changed or self.scaled is None or quality_changed or size_changed:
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
                            job = self._resize_job = asyncio.create_task(asyncio.to_thread(
                                cv2.resize, pixels, (encode_width, encode_height),
                                dst=dst, interpolation=cv2.INTER_LINEAR))
                            try:
                                scaled = await job
                            except asyncio.CancelledError:
                                if source is self.source or asyncio.current_task().cancelling():
                                    raise
                                return None
                            finally:
                                if self._resize_job is job:
                                    self._resize_job = None
                            if source is not self.source or source.closed:
                                return None
                            if (quiet != self.quiet_quality or
                                    (quality, (encode_width, encode_height), fps) != self._output_profile(source, pixels)):
                                # Never return a completed resize from the old
                                # power mode after a concurrent downgrade.
                                continue
                            scaled.setflags(write=False)
                            self.scaled=scaled
                        pixels=self.scaled
                    else:
                        self.scaled=None
                    frame = VideoFrame.from_numpy_buffer(pixels[:encode_height], format='bgra', width=encode_width)
                    self.previous, self.serial = source, serial
                    self.quality, self.fps = quality, fps
                    self.encode_size = (encode_width, encode_height)
                    self.last_output_at = self.last_sent = self.clock()
                    if changed and paced:
                        # Anchor to sample starts. A late encode does not
                        # incur another full frame delay or a catch-up burst.
                        period = 1 / fps
                        slot = self.next_sample
                        if fps_changed or refresh or now - slot >= period:
                            slot = now
                        self.next_sample = slot + period
                    if changed:
                        self.fresh_frames += 1
                        if self.last_capture is not None:
                            self.capture_interval = captured - self.last_capture
                        self.flush_remaining = 2 if self.last_capture is None or not self.relayed else 1
                        self.last_capture = captured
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
                    frame.opaque = {'fps': fps, 'capturedAt': captured,
                                    'preparedAt': time.perf_counter(), 'wifiRelayVideo': self.relayed,
                                    'windowVideo': True, 'sessionId': self.session_id,
                                    'windowRefresh': refresh, 'windowFresh': changed}
                    return frame
                deadline = min(refresh_at, fresh_at + SAMPLE_TOLERANCE if changed else idle_at)
                if deadline > now:
                    try:
                        await asyncio.wait_for(self.changed.wait(), deadline - now)
                    except TimeoutError:
                        pass
                    continue
            await self.changed.wait()
        return None
