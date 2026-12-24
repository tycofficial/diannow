"""Event-driven Windows laptop lid and local-session policy for DIANNOW.

Importing this module does not open a window, read lid state or lock Windows.
Only the primary host should start a guard. No display topology, remote command
or input event is accepted as evidence that the physical lid moved.
"""
import asyncio
import ctypes as c
import os
import struct
import threading
from uuid import UUID


_LID = UUID('ba3e0f4d-b817-4094-a2d1-d56379e6a0f3').bytes_le
_WM_POWERBROADCAST, _PBT_POWERSETTINGCHANGE = 0x218, 0x8013
_WM_WTSSESSION_CHANGE, _WTS_LOCK, _WTS_UNLOCK = 0x2B1, 7, 8
_WM_TIMER, _WM_QUIT = 0x113, 0x12
_DESKTOP_SWITCH = 0x20


def _lid_value(payload):
    """Validate GUID, DWORD length and value. Invalid messages are not edges."""
    if len(payload) != 24 or payload[:16] != _LID:
        return None
    size, value = struct.unpack_from('<II', payload, 16)
    return bool(value) if size == 4 and value in (0, 1) else None


def _unlocked_info(data, session):
    # WTSINFOEXW has a DWORD level followed by an 8-byte-aligned union.
    # On Windows 10/11, WTSActive == 0 and WTS_SESSIONSTATE_UNLOCK == 1.
    return (len(data) >= 20 and struct.unpack_from('<I', data)[0] == 1
            and struct.unpack_from('<III', data, 8) == (session, 0, 1))


class LidGuard:
    """Publish state synchronously; run changed() only on the owning event loop."""

    def __init__(self, is_quiet, changed):
        self._quiet = is_quiet
        self._changed = changed
        self._loop = None
        self._thread = None
        self._stop = threading.Event()
        self._interrupt = None
        self._safe = False
        self._require_unlock = False
        self._lid = None
        self._state = ('blocked', 0, None)

    @property
    def mode(self):
        return self._state[0]

    @property
    def epoch(self):
        return self._state[1]

    @property
    def lid_open(self):
        return self._state[2]

    @property
    def locked(self):
        return self.mode == 'blocked'

    def start(self):
        if self._thread is not None:
            return
        self._loop = asyncio.get_running_loop()
        self._thread = threading.Thread(target=self._listen, name='DIANNOW-Lid', daemon=True)
        self._thread.start()

    def close(self):
        self._stop.set()
        interrupt = self._interrupt
        if interrupt is not None:
            interrupt()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2)
        self._safe = False
        self._publish()

    def _deliver(self):
        if not self._stop.is_set():
            self._changed()

    def _publish(self):
        previous, epoch, lid = self._state
        mode = 'blocked'
        if self._safe and not self._require_unlock and not self._stop.is_set():
            mode = 'full' if self._lid is False else 'view'
        if previous == mode and lid is self._lid:
            return
        # A single immutable tuple prevents a worker from seeing the new lid
        # together with stale full control while an asynchronous lock begins.
        self._state = (mode, epoch + int(mode != previous), self._lid)
        if self._loop is not None and not self._stop.is_set():
            try:
                self._loop.call_soon_threadsafe(self._deliver)
            except RuntimeError:  # The event loop is shutting down.
                self._stop.set()

    def _session(self, safe, event=None):
        if event == _WTS_LOCK:
            self._require_unlock = True
        elif event == _WTS_UNLOCK:
            # An unlock event can precede the default input desktop. Stay
            # blocked until both the session flags and desktop are confirmed.
            self._require_unlock = False
        self._safe = bool(safe)
        self._publish()

    def _lid_event(self, opened, lock):
        if self._stop.is_set() or type(opened) is not bool or self._lid is opened:
            return
        opening = self._lid is False and opened
        self._lid = opened
        request = opening and not self._require_unlock and self._quiet()
        if request:
            # LockWorkStation is asynchronous. Fence remote input before it
            # runs, even if Windows rejects the request or is still switching.
            self._require_unlock = True
            self._safe = False
        self._publish()
        if request and not self._stop.is_set():
            lock()

    def _listen(self):
        while not self._stop.is_set():
            try:
                _pump(self)
            except Exception:
                # A message window can fail while Terminal Services starts.
                # Never grant control based on the previous observer's data.
                pass
            finally:
                self._interrupt = None
                self._lid = None
                self._session(False)
            if os.name != 'nt' or self._stop.wait(10):
                return


def _pump(guard):
    """Run one native message loop on its own non-asyncio thread."""
    import display_target

    U, B, H = c.c_uint32, c.c_int32, c.c_void_p
    WP, LP, W = c.c_size_t, c.c_ssize_t, c.c_wchar_p
    Proc = c.WINFUNCTYPE(LP, H, U, WP, LP)
    Hook = c.WINFUNCTYPE(None, H, U, H, B, B, U, U)

    class WindowClass(c.Structure):
        _fields_ = [('style', U), ('proc', Proc), ('classExtra', B), ('windowExtra', B),
                    ('instance', H), ('icon', H), ('cursor', H), ('brush', H),
                    ('menu', W), ('name', W)]

    class Message(c.Structure):
        _fields_ = [('window', H), ('message', U), ('wParam', WP), ('lParam', LP),
                    ('time', U), ('x', B), ('y', B), ('private', U)]

    kernel, user, wts = (c.WinDLL(dll, use_last_error=True, winmode=0x800)
                         for dll in ('kernel32.dll', 'user32.dll', 'wtsapi32.dll'))

    def bind(lib, name, result, *args):
        method = getattr(lib, name)
        method.restype, method.argtypes = result, args
        return method

    module = bind(kernel, 'GetModuleHandleW', H, W)(None)
    thread_id = bind(kernel, 'GetCurrentThreadId', U)()
    console = bind(kernel, 'WTSGetActiveConsoleSessionId', U)
    session = U()
    if not bind(kernel, 'ProcessIdToSessionId', B, U, c.POINTER(U))(os.getpid(), c.byref(session)):
        raise c.WinError(c.get_last_error())
    query = bind(wts, 'WTSQuerySessionInformationW', B, H, U, B, c.POINTER(H), c.POINTER(U))
    free = bind(wts, 'WTSFreeMemory', None, H)
    register_session = bind(wts, 'WTSRegisterSessionNotification', B, H, U)
    unregister_session = bind(wts, 'WTSUnRegisterSessionNotification', B, H)
    watch_power = bind(user, 'RegisterPowerSettingNotification', H, H, H, U)
    stop_power = bind(user, 'UnregisterPowerSettingNotification', B, H)
    watch_desktop = bind(user, 'SetWinEventHook', H, U, U, H, Hook, U, U, U)
    stop_desktop = bind(user, 'UnhookWinEvent', B, H)
    lock_windows = bind(user, 'LockWorkStation', B)
    new_class = bind(user, 'RegisterClassW', c.c_uint16, c.POINTER(WindowClass))
    del_class = bind(user, 'UnregisterClassW', B, W, H)
    create = bind(user, 'CreateWindowExW', H, U, W, W, U, B, B, B, B, H, H, H, H)
    destroy = bind(user, 'DestroyWindow', B, H)
    default = bind(user, 'DefWindowProcW', LP, H, U, WP, LP)
    receive = bind(user, 'GetMessageW', B, c.POINTER(Message), H, U, U)
    dispatch = bind(user, 'DispatchMessageW', LP, c.POINTER(Message))
    post = bind(user, 'PostThreadMessageW', B, U, U, WP, LP)
    set_timer = bind(user, 'SetTimer', WP, H, WP, U, H)
    kill_timer = bind(user, 'KillTimer', B, H, WP)
    hwnd = alarm = hook = None
    subscribed = suspended = False
    retries = 0

    def safe_desktop():
        if suspended or console() != session.value:
            return False
        buffer, size = H(), U()
        if not query(None, session.value, 25, c.byref(buffer), c.byref(size)):
            return False
        try:
            return (bool(buffer) and size.value >= 20
                    and _unlocked_info(c.string_at(buffer, 20), session.value)
                    and display_target.interactive_desktop())
        finally:
            if buffer:
                free(buffer)

    def refresh(event=None, *, retry=True):
        nonlocal retries
        try:
            safe = safe_desktop()
        except Exception:
            safe = False
        guard._session(safe, event)
        if retry:
            retries = 6
        if safe or guard._require_unlock or suspended or retries <= 0:
            kill_timer(hwnd, 1)
        else:
            # Only settle asynchronous desktop switches, never poll the lid.
            retries -= 1
            set_timer(hwnd, 1, 350, None)

    @Hook
    def desktop_changed(*args):
        if hwnd and not guard._stop.is_set():
            refresh()

    @Proc
    def window_proc(window, msg, wp, lp):
        nonlocal suspended
        try:
            if msg == 2:  # WM_DESTROY: never leave a stale full-control observer.
                guard._session(False)
                post(thread_id, _WM_QUIT, 0, 0)
                return 0
            if msg == _WM_POWERBROADCAST:
                if wp == _PBT_POWERSETTINGCHANGE and lp:
                    head = c.string_at(lp, 20)
                    if head == _LID + struct.pack('<I', 4):
                        opened = _lid_value(c.string_at(lp, 24))
                        guard._lid_event(opened, lock_windows)
                elif wp == 4:  # PBT_APMSUSPEND
                    suspended = True
                    guard._session(False)
                elif wp in (6, 7, 18):  # PBT_APMRESUME*
                    suspended = False
                    refresh()
                return 1
            if msg == _WM_WTSSESSION_CHANGE and lp == session.value:
                if wp in (2, 3, 4, 6, _WTS_LOCK):
                    guard._session(False, wp)
                else:
                    refresh(wp)
                return 0
            if msg == _WM_TIMER and wp == 1:
                refresh(retry=False)
                return 0
        except Exception:
            guard._session(False)
            return 0
        return default(window, msg, wp, lp)

    name = f'DIANNOW.Lid.{os.getpid()}.{thread_id}'
    cls = WindowClass(proc=window_proc, instance=module, name=name)
    if not new_class(c.byref(cls)):
        raise c.WinError(c.get_last_error())
    try:
        # Hidden top-level window, never shown, activated or given keyboard focus.
        hwnd = create(0, name, name, 0x80000000, 0, 0, 0, 0, None, None, module, None)
        if not hwnd:
            raise c.WinError(c.get_last_error())
        guard._interrupt = lambda: post(thread_id, _WM_QUIT, 0, 0)
        subscribed = register_session(hwnd, 0)  # NOTIFY_FOR_THIS_SESSION
        hook = watch_desktop(_DESKTOP_SWITCH, _DESKTOP_SWITCH, None, desktop_changed, 0, 0, 0)
        if not subscribed or not hook:
            raise c.WinError(c.get_last_error())
        guid = (c.c_ubyte * 16).from_buffer_copy(_LID)
        alarm = watch_power(hwnd, c.byref(guid), 0)
        # Machines without a lid sensor remain view-only on a safe desktop.
        refresh()
        message = Message()
        while not guard._stop.is_set() and receive(c.byref(message), None, 0, 0) > 0:
            dispatch(c.byref(message))
    finally:
        guard._interrupt = None
        if hwnd:
            kill_timer(hwnd, 1)
        if alarm:
            stop_power(alarm)
        if hook:
            stop_desktop(hook)
        if subscribed:
            unregister_session(hwnd)
        if hwnd:
            destroy(hwnd)
        del_class(name, module)
