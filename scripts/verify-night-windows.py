"""All night power tests run against fake Win32 entry points, including probes."""
import ctypes as c
from pathlib import Path
import sys
from unittest.mock import patch
from uuid import UUID


sys.path.insert(0, str(Path(__file__).resolve().parent / 'paired-wifi'))
with patch.object(c, 'WinDLL', create=True, side_effect=AssertionError('live DLL access forbidden')):
    import night_windows as night


PLAN = '37373bbb-2321-4444-8888-2887c57493ca'
NOW = 1_900_000_000
DUE = NOW + 3600.25


def raises(kind, fn, *args):
    try:
        fn(*args)
    except kind as exc:
        return exc
    raise AssertionError(f'Expected {kind.__name__}')


class FakeWindows:
    """Read and populate ctypes arguments using the native API's actual layout."""
    def __init__(self):
        self.calls = []
        self.fail = set()
        self.plan = night._GUID.from_buffer_copy(UUID(PLAN).bytes_le)
        self.error = 50  # Stale ERROR_NOT_SUPPORTED must be cleared before arming.
        self.s4 = self.file = self.allowed = 1
        self.rtc = 5
        self.ac = self.dc = 1
        self.acpi = 0
        self.token = 123
        self.timer = 321
        self.privileged = False
        self.queries = 0

    def set_error(self, code):
        self.error = code

    def get_error(self):
        return self.error

    def ok(self, name):
        self.calls.append(name)
        if name in self.fail:
            self.error = 5
            return 0
        return 1

    def GetPwrCapabilities(self, out):
        # Use SDK offsets independently of the named Python fields.
        raw = (c.c_ubyte * 76).from_address(c.addressof(out._obj))
        raw[6], raw[8], raw[19], raw[64] = self.s4, self.file, self.acpi, self.rtc
        return self.ok('capabilities')

    def IsPwrHibernateAllowed(self):
        return self.allowed

    def PowerGetActiveScheme(self, root, out):
        assert root is None
        self.queries += 1
        if 'plan-change' in self.fail and self.queries == 2:
            self.plan.Data1 += 1
        if not self.ok('scheme'):
            return 5
        c.cast(out, c.POINTER(c.POINTER(night._GUID)))[0] = c.pointer(self.plan)
        return 0

    def LocalFree(self, ptr):
        assert c.addressof(ptr.contents) == c.addressof(self.plan)
        return not self.ok('free')

    def read(self, source, index, root, plan, subgroup, setting, out):
        assert root is None and bytes(plan._obj) == bytes(self.plan)
        assert str(UUID(bytes_le=bytes(subgroup._obj))) == '238c9fa8-0aad-41ed-83f4-97be242c8f20'
        assert str(UUID(bytes_le=bytes(setting._obj))) == 'bd3b718a-0680-4d9d-8ab2-e1d2b4ac806d'
        out._obj.value = index
        return 0 if self.ok(source) else 5

    def PowerReadACValueIndex(self, *args):
        return self.read('ac', self.ac, *args)

    def PowerReadDCValueIndex(self, *args):
        return self.read('dc', self.dc, *args)

    def CreateWaitableTimerW(self, security, manual, name):
        assert security is None and manual is False and name is None
        return self.timer if self.ok('create') else None

    def SetWaitableTimer(self, handle, due, repeat, callback, argument, resume):
        assert handle == self.timer and repeat == 0 and callback is None and argument is None
        assert resume is True and self.error == 0
        assert due._obj.value == (11644473600 + NOW + 3600) * 10_000_000 + 2_500_000
        if 'unsupported' in self.fail:
            self.error = 50
        return self.ok('arm')

    def CancelWaitableTimer(self, handle):
        assert handle == self.timer
        return self.ok('cancel')

    def CloseHandle(self, handle):
        if handle == self.timer:
            return self.ok('timer-close')
        assert handle.value == self.token
        return self.ok('token-close')

    def GetCurrentProcess(self):
        return -1

    def OpenProcessToken(self, process, rights, token):
        assert process == -1 and rights == 0x28
        token._obj.value = self.token
        return self.ok('open-token')

    def LookupPrivilegeValueW(self, system, name, luid):
        assert system is None and name == 'SeShutdownPrivilege'
        luid._obj.LowPart = 19
        return self.ok('lookup')

    def AdjustTokenPrivileges(self, token, disable_all, new, length, previous, returned):
        assert token.value == self.token and disable_all is False and self.error == 0
        assert new._obj.PrivilegeCount == 1 and new._obj.Luid.LowPart == 19
        if previous is None:
            assert length == 0 and returned is None and new._obj.Attributes == 0
            self.privileged = False
            return self.ok('restore')
        assert length == 16 and new._obj.Attributes == 2
        if not self.ok('enable'):
            return 0
        if 'missing' in self.fail:
            self.error = 1300
            return 1
        if not self.privileged:
            previous._obj.PrivilegeCount = 1
            previous._obj.Luid.LowPart = 19
            previous._obj.Attributes = 0
            self.privileged = True
            returned._obj.value = 16
        return 1

    def SetSuspendState(self, hibernate, force, suppress_wake):
        assert self.privileged and (hibernate, force, suppress_wake) == (True, False, False)
        return self.ok('suspend')


def probes():
    assert c.sizeof(night._Capabilities) == 76 and c.sizeof(night._GUID) == 16
    assert c.sizeof(night._Privileges) == 16 and night._Capabilities.RtcWake.offset == 64
    fake = FakeWindows()
    with patch.object(night, '_api', return_value=fake):
        state = night.probe_capabilities()
    assert state['supported'] and state['activePlanGuid'] == PLAN and not state['wakeAlarmPresent']
    assert state['s4'] and state['rtcWake'] == 5 and state['hiberFilePresent'] and state['hibernateAllowed']
    assert state['rtcAc'] == state['rtcDc'] == 1 and fake.calls.count('free') == 2
    for field, value in (('s4', 0), ('file', 0), ('allowed', 0), ('rtc', 4),
                         ('ac', 0), ('dc', 0), ('ac', 2), ('dc', 2)):
        fake = FakeWindows()
        setattr(fake, field, value)
        with patch.object(night, '_api', return_value=fake):
            assert not night.probe_capabilities()['supported']
            raises(OSError, night.hibernate)
        assert 'open-token' not in fake.calls and 'suspend' not in fake.calls
    for failure in ('capabilities', 'scheme', 'free', 'ac', 'dc', 'plan-change'):
        fake = FakeWindows()
        fake.fail.add(failure)
        with patch.object(night, '_api', return_value=fake):
            state = night.probe_capabilities()
        assert not state['supported'] and state['error']
        if failure in ('ac', 'dc'):
            assert fake.calls.count('free') == 1


def timers():
    fake = FakeWindows()
    with patch.object(night, '_api', return_value=fake):
        for bad in (None, True, 0, NOW - 5, NOW, float('nan'), float('inf'), 2**50, 10**12):
            raises(ValueError, night.WindowsWakeTimer, bad)
        assert not fake.calls
        with night.WindowsWakeTimer(DUE) as timer:
            assert fake.calls == ['create', 'arm']
        timer.close()
        raises(RuntimeError, timer.__enter__)
        assert fake.calls == ['create', 'arm', 'cancel', 'timer-close']
    for failure, expected in (
            ('create', ['create']), ('arm', ['create', 'arm', 'timer-close']),
            ('unsupported', ['create', 'arm', 'cancel', 'timer-close']),
            ('cancel', ['create', 'arm', 'cancel', 'timer-close']),
            ('timer-close', ['create', 'arm', 'cancel', 'timer-close'])):
        fake = FakeWindows()
        fake.fail.add(failure)
        with patch.object(night, '_api', return_value=fake):
            if failure in ('cancel', 'timer-close'):
                timer = night.WindowsWakeTimer(DUE)
                raises(OSError, timer.close)
                timer.close()
            else:
                exc = raises(OSError, night.WindowsWakeTimer, DUE)
                if failure == 'unsupported':
                    assert exc.errno == 50
        assert fake.calls == expected
    fake = FakeWindows()
    with patch.object(night, '_api', return_value=fake), patch.object(night.time, 'time', side_effect=[NOW, DUE]):
        raises(ValueError, night.WindowsWakeTimer, DUE)
        assert fake.calls[-2:] == ['cancel', 'timer-close']


def privilege_and_hibernation():
    for initial in (False, True):
        fake = FakeWindows()
        fake.privileged = initial
        with patch.object(night, '_api', return_value=fake):
            with night.WindowsWakeTimer(DUE):
                assert night.hibernate() is True
                assert fake.calls[-1] == 'token-close' and 'cancel' not in fake.calls
        assert fake.privileged is initial and fake.calls.count('restore') == int(not initial)
        assert fake.calls[-2:] == ['cancel', 'timer-close']
    for failure in ('open-token', 'lookup', 'enable', 'missing', 'suspend', 'restore', 'token-close'):
        fake = FakeWindows()
        fake.fail.add(failure)
        with patch.object(night, '_api', return_value=fake):
            with night.WindowsWakeTimer(DUE):
                exc = raises(OSError, night.hibernate)
        if failure == 'missing':
            assert isinstance(exc, PermissionError) and exc.errno == 1300
        assert ('token-close' in fake.calls) == (failure != 'open-token')
        assert ('suspend' in fake.calls) == (failure in ('suspend', 'restore', 'token-close'))
        assert ('restore' in fake.calls) == ('suspend' in fake.calls)
        assert not fake.privileged and fake.calls[-2:] == ['cancel', 'timer-close']
    with night._suspend_lock:
        raises(OSError, night.hibernate)


if __name__ == '__main__':
    with patch.object(c, 'WinDLL', create=True, side_effect=AssertionError('live DLL access forbidden')), \
            patch.object(night.time, 'time', return_value=NOW), \
            patch.object(night, '_Windows', side_effect=AssertionError('live backend forbidden')):
        probes()
        timers()
        privilege_and_hibernation()
    print('PASS: mocked S4 capabilities, RTC policy, UTC one-shot wake, token restoration and failure paths.')
