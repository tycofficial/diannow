"""Windows S4 primitives for the DIANNOW host. Importing this module has no effects.

The host owns the opt-in, schedule, quiet plan identity and uninterrupted lifetime
of the wake timer. This module never writes power policy, starts a process, or
requests elevation. Only hibernate() can ask Windows to suspend the machine.
"""
from contextlib import contextmanager
import ctypes as c
from functools import lru_cache
import math
import os
import threading
import time
from uuid import UUID


# Fixed-width types match WinNT.h on both x86 and x64. BOOLEAN is one byte,
# unlike BOOL. The current SDK's SYSTEM_POWER_CAPABILITIES layout is 76 bytes.
_BYTE, _DWORD, _LONG = c.c_uint8, c.c_uint32, c.c_int32
_HANDLE, _BOOL = c.c_void_p, c.c_int32
_P = c.POINTER
_ERROR_NOT_SUPPORTED = 50
_ERROR_NOT_ALL_ASSIGNED = 1300
_TOKEN_QUERY = 0x0008
_TOKEN_ADJUST_PRIVILEGES = 0x0020
_SE_PRIVILEGE_ENABLED = 0x0002
_FILETIME_EPOCH = 116444736000000000
_S4 = 5
_suspend_lock = threading.Lock()


class _GUID(c.Structure):
    _fields_ = [('Data1', _DWORD), ('Data2', c.c_uint16), ('Data3', c.c_uint16),
                ('Data4', _BYTE * 8)]


_SLEEP = _GUID.from_buffer_copy(UUID('238c9fa8-0aad-41ed-83f4-97be242c8f20').bytes_le)
_RTCWAKE = _GUID.from_buffer_copy(UUID('bd3b718a-0680-4d9d-8ab2-e1d2b4ac806d').bytes_le)


class _BatteryScale(c.Structure):
    _fields_ = [('Granularity', _DWORD), ('Capacity', _DWORD)]


class _Capabilities(c.Structure):
    _fields_ = [(name, _BYTE) for name in (
        'PowerButtonPresent', 'SleepButtonPresent', 'LidPresent',
        'SystemS1', 'SystemS2', 'SystemS3', 'SystemS4', 'SystemS5',
        'HiberFilePresent', 'FullWake', 'VideoDimPresent', 'ApmPresent', 'UpsPresent',
        'ThermalControl', 'ProcessorThrottle', 'ProcessorMinThrottle', 'ProcessorMaxThrottle',
        'FastSystemS4', 'Hiberboot', 'WakeAlarmPresent', 'AoAc', 'DiskSpinDown',
        'HiberFileType', 'AoAcConnectivitySupported',
    )] + [
        ('spare3', _BYTE * 6), ('SystemBatteriesPresent', _BYTE), ('BatteriesAreShortTerm', _BYTE),
        ('BatteryScale', _BatteryScale * 3), ('AcOnLineWake', _DWORD), ('SoftLidWake', _DWORD),
        ('RtcWake', _DWORD), ('MinDeviceWakeState', _DWORD), ('DefaultLowLatencyWake', _DWORD),
    ]


class _Luid(c.Structure):
    _fields_ = [('LowPart', _DWORD), ('HighPart', _LONG)]


class _Privileges(c.Structure):
    # TOKEN_PRIVILEGES with room for exactly one LUID_AND_ATTRIBUTES.
    _fields_ = [('PrivilegeCount', _DWORD), ('Luid', _Luid), ('Attributes', _DWORD)]


class _Windows:
    """Load DLLs from System32 only. No DLLs are touched during mock tests."""

    def __init__(self):
        if os.name != 'nt':
            raise OSError('需要 Windows 电源管理接口。')
        self.get_error = c.get_last_error
        self.set_error = c.set_last_error
        kernel, power, security = (c.WinDLL(name, use_last_error=True, winmode=0x800)
                                   for name in ('kernel32.dll', 'powrprof.dll', 'advapi32.dll'))

        def bind(lib, name, result, *params):
            fn = getattr(lib, name)
            fn.argtypes, fn.restype = params, result
            setattr(self, name, fn)

        bind(power, 'GetPwrCapabilities', _BYTE, _P(_Capabilities))
        bind(power, 'IsPwrHibernateAllowed', _BYTE)
        bind(power, 'PowerGetActiveScheme', _DWORD, _HANDLE, _P(_P(_GUID)))
        for source in ('AC', 'DC'):
            bind(power, f'PowerRead{source}ValueIndex', _DWORD, _HANDLE,
                 _P(_GUID), _P(_GUID), _P(_GUID), _P(_DWORD))
        bind(kernel, 'LocalFree', _HANDLE, _HANDLE)
        bind(kernel, 'CreateWaitableTimerW', _HANDLE, _HANDLE, _BOOL, c.c_wchar_p)
        bind(kernel, 'SetWaitableTimer', _BOOL, _HANDLE, _P(c.c_int64), _LONG, _HANDLE, _HANDLE, _BOOL)
        bind(kernel, 'CancelWaitableTimer', _BOOL, _HANDLE)
        bind(kernel, 'CloseHandle', _BOOL, _HANDLE)
        bind(kernel, 'GetCurrentProcess', _HANDLE)
        bind(security, 'OpenProcessToken', _BOOL, _HANDLE, _DWORD, _P(_HANDLE))
        bind(security, 'LookupPrivilegeValueW', _BOOL, c.c_wchar_p, c.c_wchar_p, _P(_Luid))
        bind(security, 'AdjustTokenPrivileges', _BOOL, _HANDLE, _BOOL, _P(_Privileges),
             _DWORD, _P(_Privileges), _P(_DWORD))
        bind(power, 'SetSuspendState', _BYTE, _BYTE, _BYTE, _BYTE)


@lru_cache(maxsize=1)
def _api():
    return _Windows()


def _failure(operation, code):
    # Stable, non-sensitive diagnostics, including when Windows reports no code.
    return OSError(int(code), f'Windows {operation} 失败（{int(code)}）。')


def _scheme(api):
    pointer = _P(_GUID)()
    status = api.PowerGetActiveScheme(None, c.byref(pointer))
    if status or not pointer:
        raise _failure('PowerGetActiveScheme', status)
    try:
        return _GUID.from_buffer_copy(pointer.contents)
    finally:
        if api.LocalFree(pointer):
            raise _failure('LocalFree', api.get_error())


def _rtc_index(read, scheme, source):
    value = _DWORD()
    status = read(None, c.byref(scheme), c.byref(_SLEEP), c.byref(_RTCWAKE), c.byref(value))
    if status:
        raise _failure(f'PowerRead{source}ValueIndex', status)
    return value.value


def probe_capabilities():
    """Read hardware, Windows S4 eligibility and the active scheme's AC/DC policy.

    A positive result is a prerequisite, not proof of a firmware wake. The caller
    must also match activePlanGuid to the saved DIANNOW quiet scheme GUID.
    """
    result = dict(supported=False, s4=False, rtcWake=0, wakeAlarmPresent=False,
                  hiberFilePresent=False, hibernateAllowed=False, activePlanGuid=None,
                  rtcAc=None, rtcDc=None, error=None)
    try:
        api = _api()
        caps = _Capabilities()
        if not api.GetPwrCapabilities(c.byref(caps)):
            raise _failure('GetPwrCapabilities', api.get_error())
        result.update(s4=bool(caps.SystemS4), hiberFilePresent=bool(caps.HiberFilePresent),
                      hibernateAllowed=bool(api.IsPwrHibernateAllowed()), rtcWake=caps.RtcWake,
                      wakeAlarmPresent=bool(caps.WakeAlarmPresent))
        scheme = _scheme(api)
        result['activePlanGuid'] = str(UUID(bytes_le=bytes(scheme)))
        result['rtcAc'] = _rtc_index(api.PowerReadACValueIndex, scheme, 'AC')
        result['rtcDc'] = _rtc_index(api.PowerReadDCValueIndex, scheme, 'DC')
        if bytes(_scheme(api)) != bytes(scheme):
            result['error'] = '检查期间电源方案发生变化。'
        elif not (result['s4'] and result['hiberFilePresent'] and result['hibernateAllowed']):
            result['error'] = 'Windows 当前无法使用 S4 休眠。'
        elif result['rtcWake'] < _S4:
            result['error'] = '硬件未报告从 S4 定时唤醒的能力。'
        elif result['rtcAc'] != 1 or result['rtcDc'] != 1:
            result['error'] = '插电和电池两种状态都需要允许唤醒计时器。'
        else:
            # WakeAlarmPresent concerns ACPI alarm devices, separate from RtcWake.
            result['supported'] = True
    except (OSError, AttributeError, ValueError) as exc:
        result['error'] = f'无法完整读取 Windows 休眠能力（{getattr(exc, "errno", None) or 0}）。'
    return result


def _close(api, handle):
    if not api.CloseHandle(handle):
        raise _failure('CloseHandle', api.get_error())


class WindowsWakeTimer:
    """Own one unnamed, noninheritable, absolute UTC resume timer until closed."""

    def __init__(self, wake_unix: float):
        if (isinstance(wake_unix, bool) or not isinstance(wake_unix, (int, float))
                or not 0 < wake_unix < 2**40 or not math.isfinite(wake_unix)
                or wake_unix <= time.time()):
            raise ValueError('唤醒时间必须是将来的 Unix 时间戳。')
        ticks = _FILETIME_EPOCH + math.ceil(wake_unix * 10_000_000)
        if ticks >= 2**63:
            raise ValueError('唤醒时间超出 Windows 的范围。')
        self.wake_unix = wake_unix
        self._lock = threading.Lock()
        self._armed = False
        api = self._api = _api()
        self._handle = api.CreateWaitableTimerW(None, False, None)
        if not self._handle:
            raise _failure('CreateWaitableTimerW', api.get_error())
        try:
            due = c.c_int64(ticks)
            api.set_error(0)
            ok = api.SetWaitableTimer(self._handle, c.byref(due), 0, None, None, True)
            error = api.get_error()
            self._armed = bool(ok)
            # Windows may report success while explicitly refusing the wake request.
            if not ok or error == _ERROR_NOT_SUPPORTED:
                raise _failure('SetWaitableTimer', error)
            if wake_unix <= time.time():
                raise ValueError('设置过程中唤醒时间已过。')
        except BaseException:
            self.close()
            raise

    def close(self):
        with self._lock:
            if not self._handle:
                return
            handle, self._handle = self._handle, None
            try:
                if self._armed and not self._api.CancelWaitableTimer(handle):
                    raise _failure('CancelWaitableTimer', self._api.get_error())
            finally:
                self._armed = False
                _close(self._api, handle)

    def __enter__(self):
        if not self._handle:
            raise RuntimeError('唤醒计时器已经关闭。')
        return self

    def __exit__(self, *unused):
        self.close()


@contextmanager
def _shutdown_privilege(api):
    """Enable only a privilege already assigned to this process, then restore it."""
    token = _HANDLE()
    if not api.OpenProcessToken(api.GetCurrentProcess(), _TOKEN_QUERY | _TOKEN_ADJUST_PRIVILEGES,
                                c.byref(token)):
        raise _failure('OpenProcessToken', api.get_error())
    try:
        request, previous, length = _Privileges(), _Privileges(), _DWORD()
        request.PrivilegeCount = 1
        request.Attributes = _SE_PRIVILEGE_ENABLED
        if not api.LookupPrivilegeValueW(None, 'SeShutdownPrivilege', c.byref(request.Luid)):
            raise _failure('LookupPrivilegeValueW', api.get_error())
        try:
            api.set_error(0)
            ok = api.AdjustTokenPrivileges(token, False, c.byref(request), c.sizeof(previous),
                                           c.byref(previous), c.byref(length))
            error = api.get_error()
            if error == _ERROR_NOT_ALL_ASSIGNED:
                raise PermissionError(error, '当前主机进程没有现成的休眠权限。')
            if not ok or error:
                raise _failure('AdjustTokenPrivileges', error)
            yield
        finally:
            # Windows returns an empty previous state if this privilege was
            # already enabled. Never disable a pre-existing enabled privilege.
            if previous.PrivilegeCount:
                api.set_error(0)
                ok = api.AdjustTokenPrivileges(token, False, c.byref(previous), 0, None, None)
                error = api.get_error()
                if not ok or error:
                    raise _failure('AdjustTokenPrivileges restore', error)
    finally:
        _close(api, token)


def hibernate():
    """Synchronously request S4 without suppressing existing wake events.

    Call only after the host has armed and retained its wake timer. A successful
    return is not evidence that the machine woke at the scheduled time.
    """
    if not _suspend_lock.acquire(blocking=False):
        raise OSError('已有休眠请求正在执行。')
    try:
        state = probe_capabilities()
        if not state['supported']:
            raise OSError(state['error'])
        api = _api()
        with _shutdown_privilege(api):
            if not api.SetSuspendState(True, False, False):
                raise _failure('SetSuspendState', api.get_error())
        return True
    finally:
        _suspend_lock.release()
