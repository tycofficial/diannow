"""Thread-safe extended virtual desktop leases and app-to-screen placement."""
import ctypes as c
from ctypes import wintypes as w
import hashlib
import re
import sys
import threading
import time


_POOL_LOCK = threading.Lock()
_OWNER_TO_NAME = {}
_NAME_TO_OWNER = {}
_LEASES = {}
_RESERVED_SNAPSHOT = frozenset()

_VALID_QUALITIES = ('2k', '4k')
_WINDOW_KEY_RE = re.compile(r'^[0-9a-f]{20}$')
_SHELL_CLASSES = frozenset({'Progman', 'WorkerW', 'Shell_TrayWnd', 'Shell_SecondaryTrayWnd'})
_MIN_WINDOW_WIDTH = 64
_MIN_WINDOW_HEIGHT = 64
_MOVE_TOLERANCE = 6
_MOVE_TIMEOUT = 0.18


class _Placement(c.Structure):
    _fields_ = [
        ('length', w.UINT),
        ('flags', w.UINT),
        ('show', w.UINT),
        ('minimum', w.POINT),
        ('maximum', w.POINT),
        ('normal', w.RECT),
    ]


class _MonitorInfo(c.Structure):
    _fields_ = [
        ('size', w.DWORD),
        ('monitor', w.RECT),
        ('work', w.RECT),
        ('flags', w.DWORD),
    ]


def _display_target():
    module = sys.modules.get('display_target')
    if module is not None:
        return module
    import display_target
    return display_target


def _window_controls():
    module = sys.modules.get('window_controls')
    if module is not None:
        return module
    import window_controls
    return window_controls


def _window_placement_cls():
    module = sys.modules.get('window_viewport')
    if module is None:
        import window_viewport
        module = window_viewport
    return getattr(module, 'WindowPlacement', None)


def _configure_user32(user):
    specs = (
        ('GetWindowRect', [w.HWND, c.POINTER(w.RECT)], w.BOOL),
        ('GetWindowPlacement', [w.HWND, c.POINTER(_Placement)], w.BOOL),
        ('SetWindowPlacement', [w.HWND, c.POINTER(_Placement)], w.BOOL),
        ('SetWindowPos', [w.HWND, w.HWND, c.c_int, c.c_int, c.c_int, c.c_int, w.UINT], w.BOOL),
        ('MonitorFromPoint', [w.POINT, w.DWORD], w.HMONITOR),
        ('GetMonitorInfoW', [w.HMONITOR, c.POINTER(_MonitorInfo)], w.BOOL),
        ('IsWindow', [w.HWND], w.BOOL),
        ('IsWindowVisible', [w.HWND], w.BOOL),
        ('IsZoomed', [w.HWND], w.BOOL),
        ('IsIconic', [w.HWND], w.BOOL),
        ('ShowWindowAsync', [w.HWND, c.c_int], w.BOOL),
    )
    for name, argtypes, restype in specs:
        fn = getattr(user, name, None)
        if isinstance(fn, c._CFuncPtr):
            fn.argtypes = argtypes
            fn.restype = restype


def _screen_id(name):
    if not isinstance(name, str) or not name:
        raise ValueError('显示器名称无效')
    return 'ext-' + hashlib.sha256(name.casefold().encode('utf-8')).hexdigest()[:8]


def _natural_key(text):
    return [int(part) if part.isdigit() else part.casefold() for part in re.split(r'(\d+)', text)]


def _validate_owner(owner):
    if not isinstance(owner, str) or not owner.strip():
        raise ValueError('设备标识无效')
    return owner.strip()


def _validate_quality(quality):
    if not isinstance(quality, str):
        raise ValueError('扩展屏清晰度仅支持 2k 或 4k')
    normalized = quality.strip().lower()
    if normalized not in _VALID_QUALITIES:
        raise ValueError('扩展屏清晰度仅支持 2k 或 4k')
    return normalized


def _valid_rect(rect):
    if not isinstance(rect, (tuple, list)) or len(rect) != 4:
        return False
    x, y, width, height = rect
    return (
        all(isinstance(v, int) and not isinstance(v, bool) for v in (x, y, width, height))
        and width >= _MIN_WINDOW_WIDTH
        and height >= _MIN_WINDOW_HEIGHT
    )


def _centered_on(rect, bounds):
    if rect is None or bounds is None or len(rect) != 4 or len(bounds) != 4:
        return False
    x, y, width, height = rect
    left, top, screen_width, screen_height = bounds
    return (
        left <= x + width // 2 < left + screen_width
        and top <= y + height // 2 < top + screen_height
    )


def _near_rect(first, second):
    return (
        first is not None
        and second is not None
        and len(first) == 4
        and len(second) == 4
        and all(abs(a - b) <= _MOVE_TOLERANCE for a, b in zip(first, second))
    )


def _sync_reserved_locked():
    global _RESERVED_SNAPSHOT
    _RESERVED_SNAPSHOT = frozenset(_NAME_TO_OWNER.keys())


def _prune_stale_locked(valid_names):
    stale_names = [name for name in _NAME_TO_OWNER if name not in valid_names]
    if not stale_names:
        return
    for name in stale_names:
        owner = _NAME_TO_OWNER.pop(name, None)
        if owner is not None and _OWNER_TO_NAME.get(owner) == name:
            _OWNER_TO_NAME.pop(owner, None)
            _LEASES.pop(owner, None)
    _sync_reserved_locked()


def _single_app_snapshot():
    """Read WindowPlacement.claimed without holding _POOL_LOCK (avoids lock inversion)."""
    cls = _window_placement_cls()
    if cls is None:
        return set(), set(), []
    claimed = getattr(cls, 'claimed', None)
    if not isinstance(claimed, dict):
        return set(), set(), []
    lock = getattr(cls, 'lock', None)
    if lock is not None:
        with lock:
            entries = list(claimed.items())
    else:
        entries = list(claimed.items())
    claimed_keys = set()
    occupied_names = set()
    fallback_rects = []
    for key, lease in entries:
        if not isinstance(lease, dict) or lease.get('viewers', 0) <= 0:
            continue
        claimed_keys.add(key)
        geom_entry = lease.get('geometry')
        matched_name = False
        if isinstance(geom_entry, (tuple, list)) and len(geom_entry) >= 1:
            layout = geom_entry[0]
            if isinstance(layout, (tuple, list)) and len(layout) >= 1:
                display_name = layout[0]
                if isinstance(display_name, str) and display_name:
                    occupied_names.add(display_name)
                    matched_name = True
        if not matched_name:
            actual = lease.get('actual')
            if _valid_rect(actual):
                fallback_rects.append(tuple(actual))
    return claimed_keys, occupied_names, fallback_rects


def _default_capture_names(items):
    dt = _display_target()
    names = set()
    try:
        pref = dt.get_preference()
        target = dt.select_capture_display(items, pref)
    except (OSError, RuntimeError, ValueError):
        return names
    if isinstance(target, dict):
        for field in ('name', 'captureName'):
            value = target.get(field)
            if isinstance(value, str) and value:
                names.add(value)
    return names


def _is_candidate_extended(display):
    if not isinstance(display, dict):
        return False
    name = display.get('name')
    bounds = display.get('bounds')
    if not isinstance(name, str) or not name:
        return False
    if not isinstance(bounds, (list, tuple)) or len(bounds) != 4:
        return False
    if bounds[2] <= 0 or bounds[3] <= 0:
        return False
    return (
        bool(display.get('attached'))
        and bool(display.get('independent'))
        and bool(display.get('virtual'))
        and not display.get('mirrored')
        and not display.get('primary')
    )


def _scan_displays():
    dt = _display_target()
    all_displays = list(dt.displays() or ())
    default_names = _default_capture_names(all_displays)
    claimed_keys, single_app_names, fallback_rects = _single_app_snapshot()

    for display in all_displays:
        bounds = display.get('bounds')
        name = display.get('name')
        if not isinstance(name, str) or not name or not isinstance(bounds, (list, tuple)) or len(bounds) != 4:
            continue
        if any(_centered_on(rect, bounds) for rect in fallback_rects):
            single_app_names.add(name)

    eligible = []
    ineligible_reasons = {}
    seen_eligible = set()
    for display in all_displays:
        name = display.get('name') if isinstance(display, dict) else None
        if not isinstance(name, str) or not name:
            continue
        sid = _screen_id(name)
        if not _is_candidate_extended(display):
            if sid not in ineligible_reasons:
                if not display.get('attached'):
                    ineligible_reasons[sid] = '指定的扩展屏已离线或未启用'
                else:
                    ineligible_reasons[sid] = '指定的屏幕不是独立的虚拟扩展屏'
            continue
        capture_name = display.get('captureName')
        if name in default_names or (isinstance(capture_name, str) and capture_name in default_names):
            ineligible_reasons[sid] = '指定的屏幕是主机默认采集屏，不能作为扩展屏租用'
            continue
        if name in single_app_names:
            ineligible_reasons[sid] = '指定的扩展屏正被单应用窗口占用'
            continue
        if name in seen_eligible:
            continue
        seen_eligible.add(name)
        eligible.append(display)

    eligible.sort(key=lambda item: _natural_key(item['name']))
    return all_displays, eligible, ineligible_reasons, claimed_keys


def _display_tier(display):
    width, height = display['bounds'][2], display['bounds'][3]
    long_side, short_side = max(width, height), min(width, height)
    if long_side >= 3840 and short_side >= 2160:
        return '4k'
    if long_side >= 2560 and short_side >= 1440:
        return '2k'
    return 'other'


def _quality_rank(display, quality):
    tier = _display_tier(display)
    width, height = display['bounds'][2], display['bounds'][3]
    refresh = display.get('sourceHz') or display.get('refresh') or 60
    pixels = width * height
    if quality == '4k':
        tier_priority = {'4k': 0, '2k': 1, 'other': 2}[tier]
        return (tier_priority, -pixels, -refresh, _natural_key(display['name']))
    tier_priority = {'2k': 0, '4k': 1, 'other': 2}[tier]
    return (tier_priority, abs(pixels - 2560 * 1440), -refresh, _natural_key(display['name']))


def reserved_names():
    """Return the set of currently leased Windows display names without locking."""
    return set(_RESERVED_SNAPSHOT)


def inventory(owner=None):
    """List eligible extended virtual displays with lease ownership flags."""
    if owner is not None:
        owner = _validate_owner(owner)
    _, eligible, _, _ = _scan_displays()
    valid_names = {display['name'] for display in eligible}

    with _POOL_LOCK:
        _prune_stale_locked(valid_names)
        name_to_owner = dict(_NAME_TO_OWNER)

    items = []
    for index, display in enumerate(eligible, start=1):
        name = display['name']
        holder = name_to_owner.get(name)
        width, height = int(display['bounds'][2]), int(display['bounds'][3])
        refresh = int(round(display.get('sourceHz') or display.get('refresh') or 60))
        items.append({
            'id': _screen_id(name),
            'name': name,
            'label': f'扩展屏 {index}',
            'width': width,
            'height': height,
            'refresh': refresh,
            'used': holder is not None,
            'mine': owner is not None and holder == owner,
        })
    return items


def claim(owner, screen_id='', quality='2k'):
    """Atomically claim an exclusive extended virtual display for owner."""
    owner = _validate_owner(owner)
    if screen_id is None:
        screen_id = ''
    if not isinstance(screen_id, str):
        raise ValueError('扩展屏标识无效')
    requested_id = screen_id.strip()
    quality = _validate_quality(quality)

    _, eligible, ineligible_reasons, _ = _scan_displays()
    eligible_by_name = {display['name']: display for display in eligible}
    eligible_by_id = {_screen_id(display['name']): display for display in eligible}

    with _POOL_LOCK:
        _prune_stale_locked(eligible_by_name.keys())
        current_name = _OWNER_TO_NAME.get(owner)

        if requested_id:
            target = eligible_by_id.get(requested_id)
            if target is None:
                reason = ineligible_reasons.get(requested_id)
                if reason:
                    raise RuntimeError(reason)
                raise RuntimeError('指定的扩展屏已离线或不可用')
            target_name = target['name']
            holder = _NAME_TO_OWNER.get(target_name)
            if holder is not None and holder != owner:
                raise RuntimeError('所选扩展屏正被其他设备占用')
            if holder == owner:
                _LEASES[owner]['quality'] = quality
                return target
            if current_name is not None and current_name != target_name:
                _NAME_TO_OWNER.pop(current_name, None)
            _OWNER_TO_NAME[owner] = target_name
            _NAME_TO_OWNER[target_name] = owner
            _LEASES[owner] = {'name': target_name, 'id': requested_id, 'quality': quality}
            _sync_reserved_locked()
            return target

        if current_name is not None and current_name in eligible_by_name:
            _LEASES[owner]['quality'] = quality
            return eligible_by_name[current_name]

        free = [display for display in eligible if display['name'] not in _NAME_TO_OWNER]
        if not free:
            if eligible:
                raise RuntimeError('所有扩展屏均已被其他设备占用')
            raise RuntimeError('当前没有可用的独立虚拟扩展屏')

        chosen = min(free, key=lambda display: _quality_rank(display, quality))
        chosen_name = chosen['name']
        _OWNER_TO_NAME[owner] = chosen_name
        _NAME_TO_OWNER[chosen_name] = owner
        _LEASES[owner] = {'name': chosen_name, 'id': _screen_id(chosen_name), 'quality': quality}
        _sync_reserved_locked()
        return chosen


def release(owner):
    """Release any extended display lease held by owner (idempotent)."""
    if owner is None or not isinstance(owner, str) or not owner.strip():
        return False
    owner = owner.strip()
    with _POOL_LOCK:
        name = _OWNER_TO_NAME.pop(owner, None)
        _LEASES.pop(owner, None)
        if name is None:
            return False
        if _NAME_TO_OWNER.get(name) == owner:
            _NAME_TO_OWNER.pop(name, None)
        _sync_reserved_locked()
        return True


def _monitor_work_area(user, bounds):
    x, y, width, height = bounds
    monitor_from_point = getattr(user, 'MonitorFromPoint', None)
    get_monitor_info = getattr(user, 'GetMonitorInfoW', None)
    if monitor_from_point is not None and get_monitor_info is not None:
        monitor = monitor_from_point(w.POINT(x + width // 2, y + height // 2), 0)
        info = _MonitorInfo(size=c.sizeof(_MonitorInfo))
        if monitor and get_monitor_info(monitor, c.byref(info)):
            work = info.work
            if work.right > work.left and work.bottom > work.top:
                return work.left, work.top, work.right - work.left, work.bottom - work.top
    return x, y, width, height


def _window_rect(user, hwnd):
    rect = w.RECT()
    get_rect = getattr(user, 'GetWindowRect', None)
    if get_rect is None or not get_rect(hwnd, c.byref(rect)):
        return None
    return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top


def _normal_rect(user, hwnd):
    get_placement = getattr(user, 'GetWindowPlacement', None)
    if get_placement is None:
        return None
    placement = _Placement(length=c.sizeof(_Placement))
    if not get_placement(hwnd, c.byref(placement)):
        return None
    r = placement.normal
    return r.left, r.top, r.right - r.left, r.bottom - r.top


def _wait_geometry(user, hwnd, requested, settle=0.0):
    started = time.monotonic()
    actual = _window_rect(user, hwnd)
    while True:
        elapsed = time.monotonic() - started
        if actual is None or elapsed >= _MOVE_TIMEOUT:
            return actual
        if elapsed >= settle and _near_rect(actual, requested):
            return actual
        time.sleep(0.012)
        actual = _window_rect(user, hwnd)


def _fit_in_work_area(rect, work):
    wx, wy, ww, wh = work
    if _valid_rect(rect):
        width = max(_MIN_WINDOW_WIDTH, min(rect[2], ww))
        height = max(_MIN_WINDOW_HEIGHT, min(rect[3], wh))
    else:
        width = max(_MIN_WINDOW_WIDTH, min(ww, max(320, ww * 3 // 4)))
        height = max(_MIN_WINDOW_HEIGHT, min(wh, max(240, wh * 3 // 4)))
    x = wx + max(0, (ww - width) // 2)
    y = wy + max(0, (wh - height) // 2)
    return x, y, width, height


def _inside_work_area(rect, work):
    if not _valid_rect(rect):
        return False
    x, y, width, height = rect
    wx, wy, ww, wh = work
    return (
        x >= wx
        and y >= wy
        and x + width <= wx + ww
        and y + height <= wy + wh
    )


def place_app(owner, window_key, *, access_allowed=None):
    """Move a newly opened normal app window into owner's leased extended screen."""
    def check_access():
        if access_allowed is not None and access_allowed() is not True:
            raise RuntimeError('远控权限已变化，取消归屏')

    check_access()
    owner = _validate_owner(owner)
    if not isinstance(window_key, str) or not _WINDOW_KEY_RE.fullmatch(window_key):
        raise ValueError('应用窗口标识无效')

    _, eligible, _, claimed_keys = _scan_displays()
    eligible_by_name = {display['name']: display for display in eligible}

    with _POOL_LOCK:
        leased_name = _OWNER_TO_NAME.get(owner)
        if leased_name is None:
            raise RuntimeError('当前设备没有有效的扩展屏租约')
        if leased_name not in eligible_by_name:
            _prune_stale_locked(eligible_by_name.keys())
            raise RuntimeError('扩展屏已离线或不可用，无法归屏')
        _prune_stale_locked(eligible_by_name.keys())
        other_bounds = [
            eligible_by_name[name]['bounds']
            for other, name in _OWNER_TO_NAME.items()
            if other != owner and name in eligible_by_name
        ]

    target_display = eligible_by_name[leased_name]
    wc = _window_controls()
    user = wc.user
    _configure_user32(user)

    visible_windows = wc.windows()
    entry = visible_windows.get(window_key)
    if entry is None:
        raise ValueError('目标应用窗口不存在或已关闭')
    hwnd, ident, _ = entry

    if wc.identity(hwnd) != ident:
        raise ValueError('目标应用窗口已关闭')
    cls_name = wc.classname(hwnd)
    if cls_name in _SHELL_CLASSES:
        raise ValueError('系统桌面窗口不能移入扩展屏')
    is_window = getattr(user, 'IsWindow', None)
    if is_window is not None and not is_window(hwnd):
        raise ValueError('目标应用窗口已关闭')
    is_visible = getattr(user, 'IsWindowVisible', None)
    if is_visible is not None and not is_visible(hwnd):
        raise ValueError('目标应用窗口不可见')

    if (hwnd, ident) in claimed_keys:
        raise RuntimeError('该应用窗口正被单应用投屏占用，不能移入扩展屏')

    dt = _display_target()
    with dt.physical_pixels():
        iconic = bool(getattr(user, 'IsIconic', lambda _: False)(hwnd))
        zoomed = bool(getattr(user, 'IsZoomed', lambda _: False)(hwnd))
        current = _normal_rect(user, hwnd) if iconic else _window_rect(user, hwnd)
        if current is None:
            current = _normal_rect(user, hwnd)

        if current is not None and any(_centered_on(current, bounds) for bounds in other_bounds):
            raise RuntimeError('该应用窗口位于其他设备的扩展屏上，不能抢占')

        work = _monitor_work_area(user, target_display['bounds'])
        if (
            not iconic
            and not zoomed
            and _centered_on(current, target_display['bounds'])
            and _inside_work_area(current, work)
        ):
            return {
                'placed': True,
                'screenId': _screen_id(leased_name),
                'screenName': leased_name,
                'windowKey': window_key,
                'bounds': list(current),
            }

        geometry = _fit_in_work_area(current, work)
        show_async = getattr(user, 'ShowWindowAsync', None)
        if (iconic or zoomed) and show_async is not None:
            check_access()
            show_async(hwnd, 9 if iconic else 4)
            deadline = time.monotonic() + 0.3
            while time.monotonic() < deadline:
                if wc.identity(hwnd) != ident:
                    raise ValueError('目标应用窗口已关闭')
                still_iconic = bool(getattr(user, 'IsIconic', lambda _: False)(hwnd))
                still_zoomed = bool(getattr(user, 'IsZoomed', lambda _: False)(hwnd))
                if not still_iconic and not still_zoomed:
                    break
                time.sleep(0.01)

        if wc.identity(hwnd) != ident:
            raise ValueError('目标应用窗口已关闭')

        with _POOL_LOCK:
            if _OWNER_TO_NAME.get(owner) != leased_name:
                raise RuntimeError('扩展屏租约已释放，取消归屏')

        crossing = current is not None and not _centered_on(current, target_display['bounds'])
        flags = 0x0004 | 0x0010 | 0x4000  # SWP_NOZORDER | SWP_NOACTIVATE | SWP_ASYNCWINDOWPOS
        check_access()
        moved = bool(user.SetWindowPos(hwnd, None, *geometry, flags))
        actual = None
        if moved:
            actual = _wait_geometry(user, hwnd, geometry, 0.06 if crossing else 0.0)
            if crossing and _centered_on(actual, target_display['bounds']) and not _near_rect(actual, geometry):
                check_access()
                if user.SetWindowPos(hwnd, None, *geometry, flags):
                    actual = _wait_geometry(user, hwnd, geometry)

        if not moved or not _centered_on(actual, target_display['bounds']):
            set_placement = getattr(user, 'SetWindowPlacement', None)
            if set_placement is not None and wc.identity(hwnd) == ident:
                fallback = _Placement(length=c.sizeof(_Placement))
                fallback.flags = 4  # WPF_ASYNCWINDOWPLACEMENT
                fallback.show = 4   # SW_SHOWNOACTIVATE
                fallback.normal = w.RECT(
                    geometry[0],
                    geometry[1],
                    geometry[0] + geometry[2],
                    geometry[1] + geometry[3],
                )
                check_access()
                if set_placement(hwnd, c.byref(fallback)):
                    actual = _wait_geometry(user, hwnd, geometry)

        if actual is None or not _centered_on(actual, target_display['bounds']):
            raise RuntimeError('无法将应用窗口移入扩展屏')

    return {
        'placed': True,
        'screenId': _screen_id(leased_name),
        'screenName': leased_name,
        'windowKey': window_key,
        'bounds': list(actual),
    }
