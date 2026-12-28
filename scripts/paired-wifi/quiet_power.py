"""Reversible Windows fake-off power plan, physical mute and light-sleep standby.

Creates or reuses an isolated 'DIANNOW 伪关机' Windows power plan without modifying
the user's original active plan. Preserves Windows low/critical battery protection,
mutes only physical render endpoints (never virtual capture cables), requests display
power-off, and never touches fan curves, device drivers or keyboard input devices.
"""
import asyncio
from contextlib import suppress
import ctypes as c
from datetime import datetime
from ctypes import wintypes as w
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time


def scheduled_cpu_limit(now):
    """Local weekday evenings, including the following Saturday morning."""
    local = datetime.fromtimestamp(now)
    minute = local.hour * 60 + local.minute
    weekday = local.weekday()
    return 5 if ((weekday < 5 and minute >= 22 * 60 + 30)
                 or (1 <= weekday <= 5 and minute < 8 * 60)) else 25


PLAN_NAME = 'DIANNOW 伪关机'
PLAN_DESCRIPTION = 'DIANNOW 远程伪关机低功耗独立电源计划'
BALANCED_SCHEME = '381b4222-f694-41f0-9685-ff5bb260df2e'

SUB_BUTTONS = '4f971e89-eebd-4455-a8de-9e59040e7347'
LIDACTION = '5ca83367-6e45-459f-a27b-476b1d01c936'

SUB_SLEEP = '238c9fa8-0aad-41ed-83f4-97be242c8f20'
STANDBYIDLE = '29f6c1db-86da-48c5-9fdb-f2b67b1f44da'
HIBERNATEIDLE = '9d7815a6-7ee4-497e-8888-515a05f02364'

SUB_PROCESSOR = '54533251-82be-4824-96c1-47b60b740d00'
SUB_VIDEO = '7516b95f-f776-4464-8c53-06167f40cc99'
VIDEOIDLE = '3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e'
PROCTHROTTLEMIN = '893dee8e-2bef-41e0-89c6-b55d0929964c'
PROCTHROTTLEMAX = 'bc5038f7-23e0-4960-96da-33abaf5935ec'
PERFBOOSTMODE = 'be337238-0d82-4146-a960-4f3749d470c7'
SYSCOOLPOL = '94d3a615-a899-4ac5-ae2b-e4d8f634367f'

# Battery subgroup is intentionally never modified so Windows low/critical
# battery thresholds and actions remain intact.
SUB_BATTERY = 'e73a048d-bf27-4f12-9731-8b2076e8891f'

QUIET_PLAN_SETTINGS = (
    (SUB_BUTTONS, LIDACTION, 0),       # 合盖不执行操作（保持在线）
    (SUB_SLEEP, STANDBYIDLE, 0),       # 禁用空闲睡眠
    (SUB_SLEEP, HIBERNATEIDLE, 0),     # 禁用空闲休眠
    (SUB_VIDEO, VIDEOIDLE, 15),       # 熄屏后被输入唤亮时重新关屏
    (SUB_PROCESSOR, PROCTHROTTLEMIN, 0),
    (SUB_PROCESSOR, PROCTHROTTLEMAX, 5),  # 处理器上限 5%
    (SUB_PROCESSOR, PERFBOOSTMODE, 0),    # 禁用处理器性能加速
    (SUB_PROCESSOR, SYSCOOLPOL, 0),       # 被动散热策略
)

VIRTUAL_OUTPUTS = (
    'virtual', 'cable input', 'vb-audio', 'voicemeeter', 'loopback',
    'remote audio', 'steam streaming', '虚拟', '远程音频',
)

ENDPOINT_VOLUME = '5cdf2c82-841e-4546-9722-0cf74078229a'
MMDEVICE_ENUMERATOR_CLSID = 'bcde0395-e52f-467c-8e3d-c4579291692e'
IMMDEVICE_ENUMERATOR = 'a95664d2-9614-4f35-a746-de8db63617e6'
MUTE_EVENT_GUID = '7d5471c8-7a22-4a2b-a8e3-9e4d23c1b894'

HWND_BROADCAST = 0xFFFF
WM_SYSCOMMAND = 0x0112
SC_MONITORPOWER = 0xF170
MONITOR_POWER_OFF = 2

MODES = ('normal', 'fake_off', 'light_sleep')
ACTIONS = ('normal', 'fake_off', 'light_sleep', 'wake')
STANDBY_CHECK_SECONDS = 60.0

_GUID_RE = re.compile(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}')
_PLAN_LINE_RE = re.compile(r'([0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})\s+\(([^)]+)\)')
_NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
_POWERCFG = str(Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32' / 'powercfg.exe')


class QuietPowerError(RuntimeError):
    """User-facing failure returned over the authenticated control channel."""


def _decode_output(raw):
    if isinstance(raw, str):
        return raw
    if not raw:
        return ''
    if raw.startswith((b'\xff\xfe', b'\xfe\xff')):
        return raw.decode('utf-16', errors='replace')
    if b'\x00' in raw:
        return raw.decode('utf-16-le', errors='replace')
    try:
        return raw.decode('utf-8')
    except UnicodeDecodeError:
        return raw.decode('oem' if os.name == 'nt' else 'latin-1', errors='replace')


def parse_powercfg_guid(text):
    match = _GUID_RE.search(text or '')
    return match.group(0).lower() if match else None


def parse_powercfg_list(text):
    plans = []
    for line in (text or '').splitlines():
        match = _PLAN_LINE_RE.search(line)
        if match:
            plans.append((match.group(1).lower(), match.group(2).strip()))
    return plans


def is_virtual_output(name):
    lowered = (name or '').lower()
    return any(term in lowered for term in VIRTUAL_OUTPUTS)


def _fingerprint(value):
    """Correlate local recovery records without storing endpoint or browser IDs."""
    if isinstance(value, str) and value:
        return hashlib.sha256(value.encode('utf8')).hexdigest()
    return None


def _recovery_path(state_dir):
    if not state_dir:
        return None
    return Path(state_dir) / 'quiet-power-recovery.json'


class WindowsPowerBackend:
    """Real Windows adapter using powercfg, Core Audio endpoint mute and PostMessageW."""

    def _powercfg(self, *args):
        try:
            proc = subprocess.run(
                [_POWERCFG, *args],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=10,
                creationflags=_NO_WINDOW,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise QuietPowerError('无法调用 Windows 电源配置工具（powercfg）。') from error
        out = _decode_output(proc.stdout)
        if proc.returncode != 0:
            raise QuietPowerError('Windows 电源计划操作失败，请检查系统权限。')
        return out

    def get_active_plan(self):
        guid = parse_powercfg_guid(self._powercfg('/getactivescheme'))
        if not guid:
            raise QuietPowerError('无法识别当前激活的 Windows 电源计划。')
        return guid

    def list_plans(self):
        return parse_powercfg_list(self._powercfg('/list'))

    def duplicate_plan(self, base_guid):
        guid = parse_powercfg_guid(self._powercfg('/duplicatescheme', base_guid))
        if not guid:
            raise QuietPowerError('无法创建独立的 DIANNOW 伪关机 电源计划。')
        return guid

    def rename_plan(self, guid, name, description):
        self._powercfg('/changename', guid, name, description)

    def set_plan_value(self, guid, subgroup, setting, value):
        text = str(int(value))
        self._powercfg('/setacvalueindex', guid, subgroup, setting, text)
        self._powercfg('/setdcvalueindex', guid, subgroup, setting, text)

    @staticmethod
    def on_ac_power():
        # SYSTEM_POWER_STATUS is four bytes followed by two DWORDs.
        status = (c.c_ubyte * 12)()
        return bool(c.windll.kernel32.GetSystemPowerStatus(c.byref(status)) and status[0] == 1)

    def cpu_limits(self, guid):
        result = self._powercfg('/query', guid, SUB_PROCESSOR, PROCTHROTTLEMAX)
        values = re.findall(r'0x[0-9a-fA-F]+', result)
        if len(values) < 5:
            raise QuietPowerError('无法读取处理器上限。')
        return [int(v, 16) for v in values[-2:]]

    def set_active_plan(self, guid):
        self._powercfg('/setactive', guid)
        if self.get_active_plan() != guid:
            raise QuietPowerError('Windows 未切换到所请求的电源计划。')

    def _physical_render_endpoints(self):
        from audio_routing import endpoints
        return [(name, key) for name, key in endpoints(0) if not is_virtual_output(name)]

    def _open_core_audio(self):
        from audio_routing import CoreAudio

        class _EndpointCore(CoreAudio):
            def _initialize(self):
                self.enumerator = self.create(MMDEVICE_ENUMERATOR_CLSID, IMMDEVICE_ENUMERATOR)

        return _EndpointCore()

    def mute_physical_outputs(self):
        from audio_routing import GUID, call, release
        targets = self._physical_render_endpoints()
        if not targets:
            return {}
        saved = {}
        changed = []
        event = GUID(MUTE_EVENT_GUID)
        core = self._open_core_audio()
        try:
            for _, endpoint_id in targets:
                device = volume = None
                try:
                    device = core.device(endpoint_id)
                    volume = core.activate(device, ENDPOINT_VOLUME)
                    current = w.BOOL()
                    call(volume, 15, c.POINTER(w.BOOL))(c.byref(current))
                    was_muted = bool(current.value)
                    saved[endpoint_id] = was_muted
                    if not was_muted:
                        call(volume, 14, w.BOOL, c.POINTER(GUID))(True, c.byref(event))
                        changed.append(endpoint_id)
                        call(volume, 15, c.POINTER(w.BOOL))(c.byref(current))
                        if not current.value:
                            raise QuietPowerError('Windows 未确认实体扬声器静音。')
                finally:
                    release(volume)
                    release(device)
            return saved
        except Exception as error:
            for endpoint_id in reversed(changed):
                device = volume = None
                try:
                    device = core.device(endpoint_id)
                    volume = core.activate(device, ENDPOINT_VOLUME)
                    call(volume, 14, w.BOOL, c.POINTER(GUID))(False, c.byref(event))
                except Exception:
                    pass
                finally:
                    release(volume)
                    release(device)
            raise QuietPowerError('无法静音 Windows 实体音频输出。') from error
        finally:
            core.close()

    def restore_physical_outputs(self, saved_mutes):
        if all(saved_mutes.values()):
            return {}
        from audio_routing import GUID, call, release
        event = GUID(MUTE_EVENT_GUID)
        physical = {key for _, key in self._physical_render_endpoints()}
        remaining = {}
        core = self._open_core_audio()
        try:
            for endpoint_id, was_muted in saved_mutes.items():
                if was_muted:
                    continue
                if endpoint_id not in physical:
                    remaining[endpoint_id] = was_muted
                    continue
                device = volume = None
                try:
                    device = core.device(endpoint_id)
                    volume = core.activate(device, ENDPOINT_VOLUME)
                    call(volume, 14, w.BOOL, c.POINTER(GUID))(False, c.byref(event))
                    current = w.BOOL()
                    call(volume, 15, c.POINTER(w.BOOL))(c.byref(current))
                    if current.value:
                        remaining[endpoint_id] = was_muted
                except Exception:
                    remaining[endpoint_id] = was_muted
                finally:
                    release(volume)
                    release(device)
            return remaining
        finally:
            core.close()

    def request_display_off(self):
        user = c.WinDLL('user32', use_last_error=True)
        user.PostMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
        user.PostMessageW.restype = w.BOOL
        if not user.PostMessageW(HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, MONITOR_POWER_OFF):
            raise QuietPowerError('无法向 Windows 发送关屏请求。')


class QuietPowerManager:
    """Serialized state machine for normal, fake-off and light-sleep modes."""

    def __init__(
        self,
        *,
        backend=None,
        state_dir=None,
        build=95,
        standby_check_seconds=STANDBY_CHECK_SECONDS,
        before_enter_quiet=None,
        on_enter_standby=None,
        on_mode_change=None,
    ):
        self.backend = backend or WindowsPowerBackend()
        self.state_dir = Path(state_dir) if state_dir is not None else None
        # Local opt-out takes precedence over stale recovery and paired clients.
        self.sleep_disabled = bool(self.state_dir and (self.state_dir / 'no-sleep.enabled').is_file())
        self.build = int(build)
        self.standby_check_seconds = float(standby_check_seconds)
        self._before_enter_quiet = before_enter_quiet
        self._on_enter_standby = on_enter_standby
        self._on_mode_change = on_mode_change

        self._lock = asyncio.Lock()
        self._wake_event = asyncio.Event()
        self._mode = 'normal'
        self._entering_quiet = False
        self._previous_plan_guid = None
        self._quiet_plan_guid = None
        self._plan_reused = False
        self._plan_active = False
        self._saved_mutes = {}
        self._muted = False
        self._display_off_requested = False
        self._sleep_initiator_handle = None
        self._last_wake_reason = None
        self._last_error = None
        self.night = None
        self._started = False
        self._configured_here = False
        self._cpu_hours = bool(self.state_dir and (self.state_dir / 'cpu-hours.enabled').is_file())
        self._scheduled_limit = None
        self._cpu_lease = None if self._cpu_hours else self._read_temporary_cpu()
        self._cpu_retry = False
        self._session_cpu_enabled = False
        self._session_cpu_blocked = False
        self._session_cpu_plan = None
        self._session_cpu_error = False
        self._updated_at = int(time.time())

    @property
    def mode(self):
        return self._mode

    @property
    def is_quiet(self):
        return self._mode in ('fake_off', 'light_sleep')

    @property
    def is_light_sleep(self):
        return self._mode == 'light_sleep'

    def blocks_fill_light(self):
        return self.is_quiet or self._entering_quiet

    def blocks_speaker_playback(self):
        return self.is_quiet or self._entering_quiet

    async def wait_standby(self, timeout=None):
        """Wait for an immediate wake event or the requested timeout."""
        limit = self.standby_check_seconds if timeout is None else timeout
        if self._wake_event.is_set() or not self.is_light_sleep:
            self._wake_event.clear()
            return True
        try:
            await asyncio.wait_for(self._wake_event.wait(), limit)
            self._wake_event.clear()
            return True
        except asyncio.TimeoutError:
            return False

    def snapshot(self):
        return {
            'type': 'powerState',
            'supported': True,
            'build': self.build,
            'mode': self._mode,
            'planName': PLAN_NAME,
            'planActive': self._plan_active,
            'planReused': self._plan_reused,
            'previousPlanSaved': bool(self._previous_plan_guid),
            'lowBatteryProtected': True,
            # A manually created plan may have different limits.
            'cpuMaxPercent': self._scheduled_limit if self._cpu_hours else (
                5 if self._configured_here and self._plan_active else None),
            'boostDisabled': True if self._configured_here and self._plan_active else None,
            'passiveCooling': True if self._configured_here and self._plan_active else None,
            'lidStayOnline': True if self._configured_here and self._plan_active else None,
            'idleSleepDisabled': True if self._configured_here and self._plan_active else None,
            'muted': self._muted,
            'mutedEndpoints': len(self._saved_mutes),
            'displayOffRequested': self._display_off_requested,
            'blocksFillLight': self.blocks_fill_light(),
            'blocksSpeakerPlayback': self.blocks_speaker_playback(),
            'standby': self.is_light_sleep,
            'standbyCheckSeconds': self.standby_check_seconds,
            **({'sleepDisabled': True} if self.sleep_disabled else {}),
            **(self.night.info(details=True) if self.night is not None else {}),
            'updatedAt': self._updated_at,
            'lastWakeReason': self._last_wake_reason,
            'error': self._last_error,
        }

    def compact_snapshot(self):
        return {
            **({'cpuMaxPercent': self._scheduled_limit, 'cpuScheduleRetry': self._cpu_retry}
               if self._cpu_hours else {}),
            **({'connectedAcBoost': bool(self._session_cpu_plan and not self._session_cpu_error),
                'connectedAcRetry': self._session_cpu_error} if self._session_cpu_enabled else {}),
            **({'cpuLimitUntil': self._cpu_lease['until'], 'cpuRestoreRetry': self._cpu_retry} if self._cpu_lease else {}),
            'supported': True,
            'build': self.build,
            'mode': self._mode,
            'planName': PLAN_NAME,
            'planActive': self._plan_active,
            'muted': self._muted,
            'mutedEndpoints': len(self._saved_mutes),
            'displayOffRequested': self._display_off_requested,
            'blocksFillLight': self.blocks_fill_light(),
            'blocksSpeakerPlayback': self.blocks_speaker_playback(),
            'standby': self.is_light_sleep,
            'standbyCheckSeconds': self.standby_check_seconds,
            **({'sleepDisabled': True} if self.sleep_disabled else {}),
            **(self.night.info() if self.night is not None else {}),
            'lastWakeReason': self._last_wake_reason,
            'error': self._last_error,
        }

    def enable_session_cpu(self):
        """Local opt-in only. Called by the primary host before startup."""
        if self._cpu_hours or not self.state_dir:
            return False
        self._session_cpu_enabled = (self.state_dir / 'connected-ac-25.enabled').is_file()
        marker = self.state_dir / 'connected-ac-restore.txt'
        try:
            guid = marker.read_text(encoding='ascii').strip()
            if _GUID_RE.fullmatch(guid) and guid != BALANCED_SCHEME:
                self._session_cpu_plan = guid
        except (OSError, ValueError):
            pass
        return self._session_cpu_enabled or self._session_cpu_plan is not None

    def _change_session_cpu(self, guid, boost):
        """Own only the AC index of this specific quiet plan, never its DC index."""
        if (not guid or guid == BALANCED_SCHEME or not _GUID_RE.fullmatch(guid)
                or dict(self.backend.list_plans()).get(guid) != PLAN_NAME):
            raise QuietPowerError('无法验证远控电源计划。')
        current = list(self.backend.cpu_limits(guid))
        marker = self.state_dir / 'connected-ac-restore.txt'
        if boost:
            if (current != [5, 5] or self.backend.get_active_plan() != guid
                    or not self.backend.on_ac_power()):
                return
            # Save ownership before the write. A killed process leaves enough
            # information for the next primary host to recover before registration.
            tmp = marker.with_suffix('.tmp')
            tmp.write_text(guid, encoding='ascii')
            os.replace(tmp, marker)
            self._session_cpu_plan = guid
        goal = 25 if boost else 5
        if boost or current[0] == 25:
            self.backend._powercfg('/setacvalueindex', guid, SUB_PROCESSOR, PROCTHROTTLEMAX, str(goal))
            if self.backend.cpu_limits(guid)[0] != goal:
                raise QuietPowerError('无法确认远控接电上限。')
        # A retry after a failed activation may already read back 5. Never
        # switch away from another plan or undo a later manual AC edit.
        if (boost or current[0] in (5, 25)) and self.backend.get_active_plan() == guid:
            self.backend.set_active_plan(guid)
        if not boost:
            marker.unlink(missing_ok=True)
            self._session_cpu_plan = None

    async def _release_session_cpu(self):
        if self._session_cpu_plan:
            await asyncio.to_thread(self._change_session_cpu, self._session_cpu_plan, False)
        self._session_cpu_error = False

    async def sync_session_cpu(self, connected):
        async with self._lock:
            before = (self._session_cpu_plan, self._session_cpu_error)
            try:
                desired = (self._session_cpu_enabled and self._mode == 'fake_off'
                           and self._plan_active and not self._cpu_lease and connected()
                           and self.backend.on_ac_power())
                if self._session_cpu_plan and (not desired or self._session_cpu_error
                                               or self._session_cpu_plan != self._quiet_plan_guid):
                    await self._release_session_cpu()
                if not desired:
                    self._session_cpu_blocked = False
                elif not self._session_cpu_plan and not self._session_cpu_blocked and connected():
                    await asyncio.to_thread(self._change_session_cpu, self._quiet_plan_guid, True)
                    # A different plan or manual limit must not cause a powercfg
                    # subprocess loop. Recheck on the next AC or session change.
                    self._session_cpu_blocked = self._session_cpu_plan is None
                self._session_cpu_error = False
            except (QuietPowerError, OSError):
                self._session_cpu_error = True
            return before != (self._session_cpu_plan, self._session_cpu_error)

    def _read_temporary_cpu(self):
        # Local-only lease. Never accept plan changes from a viewer.
        if not self.state_dir:
            return None
        try:
            value = json.loads((self.state_dir / 'temporary-cpu.json').read_text(encoding='utf-8'))
            if (isinstance(value, dict) and isinstance(value.get('plan'), str)
                    and _GUID_RE.fullmatch(value['plan']) and value['plan'] != BALANCED_SCHEME
                    and type(value.get('until')) is int and 0 < value['until'] < 2**34
                    and all(isinstance(value.get(k), list) and len(value[k]) == 2
                            and all(type(n) is int and 0 < n <= 100 for n in value[k])
                            for k in ('before', 'limit'))
                    and all(old <= new for old, new in zip(value['before'], value['limit']))):
                return value
        except (OSError, ValueError):
            pass
        return None

    def _restore_cpu(self, lease):
        guid = lease['plan']
        if dict(self.backend.list_plans()).get(guid) != PLAN_NAME:
            raise QuietPowerError('无法确认临时上限所在的电源计划。')
        current = self.backend.cpu_limits(guid)
        expected = list(current)
        for i, flag in enumerate(('/setacvalueindex', '/setdcvalueindex')):
            # Keep subsequent manual changes, including a change to just one supply.
            if current[i] == lease['limit'][i]:
                expected[i] = lease['before'][i]
                self.backend._powercfg(flag, guid, SUB_PROCESSOR, PROCTHROTTLEMAX, str(expected[i]))
        if list(self.backend.cpu_limits(guid)) != expected:
            raise QuietPowerError('未能确认处理器上限。')
        if self.backend.get_active_plan() == guid and any(
                expected[i] == lease['before'][i] for i in range(2)):
            self.backend.set_active_plan(guid)
        return True

    def _apply_scheduled_cpu(self, limit):
        # Only the local normal and quiet plans, never other custom plans.
        targets = [guid for guid, name in self.backend.list_plans()
                   if (guid == BALANCED_SCHEME or name == PLAN_NAME) and _GUID_RE.fullmatch(guid)]
        if not targets:
            raise QuietPowerError('找不到指定电源计划。')
        for guid in targets:
            expected = [limit, limit]
            if list(self.backend.cpu_limits(guid)) != expected:
                self.backend.set_plan_value(guid, SUB_PROCESSOR, PROCTHROTTLEMAX, limit)
                if list(self.backend.cpu_limits(guid)) != expected:
                    raise QuietPowerError('无法确认分时处理器上限。')
                if self.backend.get_active_plan() == guid:
                    self.backend.set_active_plan(guid)
            elif self._cpu_retry and self.backend.get_active_plan() == guid:
                self.backend.set_active_plan(guid)

    async def check_cpu_limit(self, now):
        if self._cpu_hours:
            limit = scheduled_cpu_limit(now)
            if self._scheduled_limit == limit and not self._cpu_retry:
                return False
            async with self._lock:
                try:
                    await asyncio.to_thread(self._apply_scheduled_cpu, limit)
                    self._scheduled_limit, self._cpu_retry = limit, False
                except (OSError, QuietPowerError):
                    self._scheduled_limit, self._cpu_retry = None, True
                return True
        lease = self._cpu_lease
        if not lease or now < lease['until']:
            return False
        async with self._lock:
            if self._cpu_lease is not lease:
                return False
            try:
                current = self._read_temporary_cpu()
                if current != lease:
                    self._cpu_lease = current
                    self._cpu_retry = False
                    return True
                await asyncio.to_thread(self._restore_cpu, lease)
                if self._read_temporary_cpu() == lease:
                    (self.state_dir / 'temporary-cpu.json').unlink()
                self._cpu_lease = self._read_temporary_cpu()
                self._cpu_retry = False
            except (OSError, QuietPowerError):
                self._cpu_retry = True
            return True

    def cpu_check_delay(self, now, delay):
        if self._cpu_hours:
            # Reuse the existing local power tick. A boundary never waits a full interval.
            if self._cpu_retry:
                return min(delay, 10)
            if scheduled_cpu_limit(now) != self._scheduled_limit:
                return .1
            return min(delay, max(.1, 60 - now % 60))
        if self._cpu_lease and not self._cpu_retry:
            return min(delay, max(.1, self._cpu_lease['until'] - now))
        return delay

    def _read_recovery(self):
        path = _recovery_path(self.state_dir)
        if not path or not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding='utf8'))
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            pass
        return None

    def _write_recovery(self):
        path = _recovery_path(self.state_dir)
        if not path or not self._quiet_plan_guid:
            return
        tmp = path.with_name(path.name + f'.{os.getpid()}.tmp')
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps({
                'previousPlanGuid': self._previous_plan_guid,
                'quietPlanGuid': self._quiet_plan_guid,
                'mode': self._mode,
                'sleepOwner': self._sleep_initiator_handle,
                'originalMutes': {_fingerprint(key): value for key, value in self._saved_mutes.items()},
                'updatedAt': int(time.time()),
            }), encoding='utf8')
            os.replace(tmp, path)
        except OSError as exc:
            with suppress(OSError):
                tmp.unlink()
            raise QuietPowerError('无法保存电源恢复信息，请检查本机状态目录。') from exc

    def _clear_recovery(self):
        path = _recovery_path(self.state_dir)
        if path:
            with suppress(OSError):
                path.unlink()

    def _inspect_plans(self):
        active = self.backend.get_active_plan().lower()
        plans = {guid.lower(): name for guid, name in self.backend.list_plans()}
        if active not in plans:
            raise QuietPowerError('无法确认当前电源计划，请重试。')
        if plans.get(BALANCED_SCHEME) == PLAN_NAME:
            raise QuietPowerError('平衡方案与伪关机同名，已保留系统设置。')
        return active, plans

    def _create_plan(self, base, plans):
        # Duplicate the actual current plan to preserve its battery safeguards.
        guid = self.backend.duplicate_plan(base).lower()
        if not _GUID_RE.fullmatch(guid) or guid in plans:
            raise QuietPowerError('未能创建独立电源计划，原设置未修改。')
        for subgroup, setting, value in QUIET_PLAN_SETTINGS:
            self.backend.set_plan_value(guid, subgroup, setting, value)
        # Name it last so a partially configured plan cannot be reused.
        self.backend.rename_plan(guid, PLAN_NAME, PLAN_DESCRIPTION)
        return guid

    async def _notify_change(self):
        self._updated_at = int(time.time())
        if self._on_mode_change is not None:
            result = self._on_mode_change(self.snapshot())
            if asyncio.iscoroutine(result):
                await result

    async def _standby(self, owner):
        await self._release_session_cpu()
        self._mode = 'light_sleep'
        self._sleep_initiator_handle = owner
        self._wake_event.clear()
        self._last_wake_reason = None
        try:
            self._write_recovery()
            if self._on_enter_standby is not None:
                result = self._on_enter_standby(self.snapshot())
                if asyncio.iscoroutine(result):
                    await result
        except Exception as exc:
            self._mode = 'fake_off'
            self._sleep_initiator_handle = None
            self._wake_event.set()
            self._write_recovery()
            raise QuietPowerError('暂停媒体失败，仍保留伪关机远控。') from exc

    async def _refresh_quiet_outputs(self):
        """Reassert silence and screen-off once after interactive remote input."""
        self._muted = False
        current = await asyncio.to_thread(self.backend.mute_physical_outputs)
        for key, was_muted in current.items():
            self._saved_mutes.setdefault(key, was_muted)
        self._muted = True
        self._display_off_requested = False
        await asyncio.to_thread(self.backend.request_display_off)
        self._display_off_requested = True

    async def _restore(self):
        await self._release_session_cpu()
        if self._plan_active:
            current, plans = await asyncio.to_thread(self._inspect_plans)
            if current == self._quiet_plan_guid:
                target = self._previous_plan_guid
                if not target or target not in plans or plans[target] == PLAN_NAME:
                    raise QuietPowerError('未找到原电源方案，保留伪关机，请在 Windows 中选择电源方案。')
                # Keep the speakers muted if restoring the original plan fails.
                await asyncio.to_thread(self.backend.set_active_plan, target)
            # A local plan change takes precedence over any saved recovery target.
            self._plan_active = False
        self._mode = 'normal'
        self._display_off_requested = False
        self._last_wake_reason = None
        self._sleep_initiator_handle = None
        self._wake_event.set()
        if any(value is False for value in self._saved_mutes.values()):
            remaining = await asyncio.to_thread(self.backend.restore_physical_outputs, self._saved_mutes)
            if remaining:
                self._saved_mutes = remaining
                self._write_recovery()
                raise QuietPowerError('已退出伪关机，部分音频设备未恢复，请稍后重试。')
        self._saved_mutes = {}
        self._muted = False
        self._previous_plan_guid = None
        self._quiet_plan_guid = None
        self._configured_here = False
        self._plan_reused = False
        self._clear_recovery()

    async def _enter(self, active, plans):
        adopting = plans[active] == PLAN_NAME
        saved = self._read_recovery() or {}
        if saved.get('quietPlanGuid') != active or not adopting:
            saved = {}
        if adopting:
            quiet = active
            previous = saved.get('previousPlanGuid')
            if not isinstance(previous, str) or previous not in plans or plans[previous] == PLAN_NAME:
                previous = BALANCED_SCHEME if BALANCED_SCHEME in plans else None
        else:
            previous = active
            quiet = next((key for key, name in plans.items() if name == PLAN_NAME), None)
        self._entering_quiet = True
        try:
            if adopting:
                # This is already true even if audio or screen control fails below.
                self._mode = 'fake_off'
                self._plan_active = True
                self._quiet_plan_guid = quiet
                self._previous_plan_guid = previous
                self._plan_reused = True
            if self._before_enter_quiet is not None:
                result = self._before_enter_quiet()
                if asyncio.iscoroutine(result):
                    await result
            if not adopting:
                self._plan_reused = quiet is not None
                if quiet is None:
                    quiet = await asyncio.to_thread(self._create_plan, active, plans)
                    self._configured_here = True
                    self._scheduled_limit = None
                self._previous_plan_guid = previous
                self._quiet_plan_guid = quiet
                self._write_recovery()
                # A successful set followed by a failed read-back also needs a
                # rollback. _restore checks which plan actually became active.
                self._plan_active = True
                self._mode = 'fake_off'
                await asyncio.to_thread(self.backend.set_active_plan, quiet)
            current = await asyncio.to_thread(self.backend.mute_physical_outputs)
            old = saved.get('originalMutes')
            if not isinstance(old, dict):
                old = {}
            # Only restore audio states explicitly recorded during this plan's
            # previous entry. A manually muted machine must never be unmuted.
            self._saved_mutes = {
                key: False if old.get(_fingerprint(key)) is False else value
                for key, value in current.items()
            }
            self._muted = True
            if adopting and not saved:
                # Save the initial endpoint states even if display-off fails.
                self._write_recovery()
            await asyncio.to_thread(self.backend.request_display_off)
            self._display_off_requested = True
            self._last_wake_reason = None
            if not self.sleep_disabled and saved.get('mode') == 'light_sleep':
                owner = saved.get('sleepOwner')
                await self._standby(owner if isinstance(owner, str) else None)
            else:
                self._write_recovery()
            self._started = True
        except Exception:
            if not adopting:
                await self._restore()
            raise
        finally:
            self._entering_quiet = False

    async def startup(self):
        """Adopt an active quiet plan without duplicating or rewriting it."""
        async with self._lock:
            if self._started:
                return self.snapshot()
            try:
                self._last_error = None
                active, plans = await asyncio.to_thread(self._inspect_plans)
                if plans[active] == PLAN_NAME:
                    await self._enter(active, plans)
                else:
                    # A plan explicitly changed in Windows supersedes stale state.
                    self._clear_recovery()
                self._started = True
            except Exception as exc:
                self._last_error = str(exc) if isinstance(exc, QuietPowerError) else '无法确认或恢复电脑的电源状态。'
            await self._notify_change()
            return self.snapshot()

    def can_wake_on_offer(self, handle, desc):
        if not self.is_light_sleep:
            return True, None
        denied = (False, 'host-in-light-sleep')
        # The host supplies an authenticated handle, never trust page IDs for identity.
        if (not isinstance(handle, str) or not handle.startswith('d-') or len(handle) <= 2
                or not self._sleep_initiator_handle or _fingerprint(handle) == self._sleep_initiator_handle
                or not isinstance(desc, dict) or desc.get('type') != 'offer'
                or desc.get('mode') not in (None, 'desktop')
                or desc.get('autoReconnect') is not False):
            return denied
        viewer, sdp = desc.get('viewerId'), desc.get('sdp')
        if (not isinstance(viewer, str) or not viewer or '-reserve-' in viewer
                or not isinstance(sdp, str) or not re.search(r'(?m)^m=video [1-9]\d* ', sdp)):
            return denied
        return True, 'remote-device-offer'

    async def _wake(self, reason):
        owner = self._sleep_initiator_handle
        self._mode = 'fake_off'
        self._sleep_initiator_handle = None
        try:
            self._write_recovery()
        except QuietPowerError:
            self._mode = 'light_sleep'
            self._sleep_initiator_handle = owner
            raise
        self._last_wake_reason = reason
        self._last_error = None
        self._wake_event.set()
        await self._notify_change()

    async def wake_for_offer(self, handle, desc):
        async with self._lock:
            if not self.is_light_sleep:
                return {'ok': True, 'woken': False, 'state': self.snapshot()}
            allowed, reason = self.can_wake_on_offer(handle, desc)
            if not allowed:
                return {'ok': False, 'woken': False, 'error': reason, 'state': self.snapshot()}
            try:
                await self._wake(reason)
            except QuietPowerError as exc:
                self._last_error = str(exc)
                return {'ok': False, 'woken': False, 'error': self._last_error, 'state': self.snapshot()}
            return {'ok': True, 'woken': True, 'state': self.snapshot()}

    async def apply_action(self, action, *, actor_handle=None, page_id=None):
        # Finish a serialized transaction even if its media connection closes
        # while entering standby or a Windows call is still in a worker thread.
        return await asyncio.shield(self._apply_action(action, actor_handle))

    async def _apply_action(self, action, actor_handle):
        reply = {'supported': True, 'action': action}
        if action == 'light_sleep' and self.sleep_disabled:
            return {**reply, 'ok': False, 'error': '这台电脑已停用休眠，远控保持在线。', 'state': self.snapshot()}
        if action not in ACTIONS:
            return {**reply, 'ok': False, 'error': '不支持的电源控制操作。', 'state': self.snapshot()}
        if action == 'normal' and not self._started and not self._plan_active:
            state = await self.startup()
            if state['error'] and not self._plan_active:
                return {**reply, 'ok': False, 'error': state['error'], 'state': state}
        async with self._lock:
            if self.is_light_sleep and action not in ('wake', 'light_sleep'):
                return {**reply, 'ok': False, 'error': '请先唤醒远控。', 'state': self.snapshot()}
            try:
                if action == 'wake':
                    if self.is_light_sleep:
                        await self._wake('explicit-wake')
                elif action == 'normal':
                    if self._plan_active or self._muted:
                        await self._restore()
                        self._last_error = None
                        await self._notify_change()
                elif not self.is_light_sleep:
                    if not self.is_quiet or not self._muted or not self._display_off_requested:
                        active, plans = await asyncio.to_thread(self._inspect_plans)
                        await self._enter(active, plans)
                    elif action == 'light_sleep':
                        await self._refresh_quiet_outputs()
                    if action == 'light_sleep' and not self.is_light_sleep:
                        await self._standby(_fingerprint(actor_handle))
                    self._last_error = None
                    await self._notify_change()
            except Exception as exc:
                self._last_error = str(exc) if isinstance(exc, QuietPowerError) else '切换电源模式失败，请检查电脑状态。'
                await self._notify_change()
                return {**reply, 'ok': False, 'error': self._last_error, 'state': self.snapshot()}
            return {**reply, 'ok': True, 'state': self.snapshot()}

    async def enter_night(self, plan_guid, commit, busy=None):
        """Local policy only. Hold the same lock as wake, normal and new offers."""
        async with self._lock:
            if self.sleep_disabled or not self.is_quiet or not self._plan_active or self._quiet_plan_guid != plan_guid:
                return False
            await self._refresh_quiet_outputs()
            if busy is not None and busy():
                return False
            if not self.is_light_sleep:
                await self._standby(_fingerprint('local-night'))
                await self._notify_change()
            commit()
            return True

    async def restore_on_shutdown(self):
        """State is persisted on each transition. A host restart must stay silent."""
        async with self._lock:
            await self._release_session_cpu()
            return self.snapshot()
