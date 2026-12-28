"""Local-only scheduled power policy for the paired DIANNOW host.

The running primary host owns the single wake timer. There is no scheduled
task, extra service, new remote command or change to Windows' other plans.
"""
import json
import os
import time
from datetime import datetime, time as wall_time, timedelta
from pathlib import Path
from uuid import UUID

from power_week import describe_week, parse_week, sleep_window


def night_window(timestamp):
    """Return the local evening date and next 08:00 as an absolute instant."""
    local = datetime.fromtimestamp(timestamp)
    if 8 <= local.hour < 23:
        return None
    evening = local.date() if local.hour >= 23 else local.date() - timedelta(days=1)
    wake = datetime.combine(evening + timedelta(days=1), wall_time(8)).timestamp()
    return evening.isoformat(), wake


def check_delay(timestamp, period, week=None):
    """Align weekly checks to the local minute, including midnight."""
    if week is not None:
        return min(period, 60 - timestamp % 60)
    local = datetime.fromtimestamp(timestamp)
    start = datetime.combine(local.date(), wall_time(23)).timestamp()
    if 0 < start - timestamp < period:
        return start - timestamp
    return period


class NightPower:
    def __init__(self, directory, *, backend=None, clock=time.time):
        self.root = Path(directory)
        self.clock = clock
        self.backend = backend
        self.plan = self.week = self.paused_until = None
        self.error = None
        self.last = None
        self.alarm = None
        self.due = None
        self.in_progress = False
        self.path = self.root / 'night-power.json'
        self.record = self.root / 'night-power-last.json'
        try:
            self.plan, self.week, self.paused_until = self._read_plan()
            if self.plan and self.record.exists():
                previous = json.loads(self.record.read_text(encoding='utf8'))
                day = datetime.strptime(previous['evening'], '%Y-%m-%d').date().isoformat()
                self.last = previous.get('period', day)
                if self.last != day:
                    start = datetime.strptime(self.last, '%Y-%m-%dT%H:%M')
                    if start.date().isoformat() != day or start.isoformat(timespec='minutes') != self.last:
                        raise ValueError('invalid sleep period')
                if previous.get('failed') and self.last == (self.window(self.clock()) or (None,))[0]:
                    self.error = 'night-unavailable'
        except (ValueError, OSError, TypeError, AttributeError, KeyError):
            self.plan = self.week = self.paused_until = None
            self.error = 'invalid-night-config'

    def _read_plan(self):
        if (self.root / 'no-sleep.enabled').is_file() or not self.path.is_file():
            return None, None, None
        cfg = json.loads(self.path.read_text(encoding='utf8'))
        if cfg.get('enabled') is not True:
            return None, None, None
        if cfg.get('version') == 2:
            week = parse_week(cfg['awakeWindows'])
        elif cfg.get('version') == 1 and 'awakeWindows' not in cfg:
            week = None
        else:
            raise ValueError('unknown sleep policy')
        # Local calendar boundary, independent of weekly time slots. An expired
        # pause has no effect, including after a restart or a missed midnight.
        pause = cfg.get('pauseUntil')
        if pause is not None:
            parsed = datetime.strptime(pause, '%Y-%m-%d')
            if parsed.date().isoformat() != pause:
                raise ValueError('invalid pause date')
            pause = parsed.timestamp()
        return str(UUID(cfg['planGuid'])), week, pause

    def window(self, timestamp):
        if self.paused_until is not None and timestamp < self.paused_until:
            return None
        if self.week is not None:
            return sleep_window(self.week, timestamp)
        return night_window(timestamp)

    def info(self, *, details=False):
        state = {'nightEnabled': bool(self.plan), 'nightError': self.error}
        if self.paused_until is not None and self.clock() < self.paused_until:
            state['nightPausedUntil'] = datetime.fromtimestamp(self.paused_until).strftime('%Y-%m-%d 00:00')
        if self.week is not None:
            state['nightWeekly'] = True
            if details:
                state['nightSchedule'] = describe_week(self.week)
        return state

    def _remember(self, period, failed=False):
        tmp = self.record.with_suffix('.%d.tmp' % os.getpid())
        try:
            record = {'evening': period[:10], 'failed': failed}
            if self.week is not None:
                record['period'] = period
            tmp.write_text(json.dumps(record), encoding='utf8')
            os.replace(tmp, self.record)
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
        self.last = period

    def _confirm(self, window, manager):
        if (not manager.is_quiet or self._read_plan() != (self.plan, self.week, self.paused_until)
                or self.window(self.clock()) != window or window[1] - self.clock() < 60):
            raise RuntimeError('night-conditions-changed')
        caps = self.backend.probe_capabilities()
        if not caps.get('supported') or caps.get('activePlanGuid') != self.plan:
            raise RuntimeError('wake-not-supported')

    def close(self):
        if self.alarm is not None:
            timer, self.alarm = self.alarm, None
            self.due = None
            timer.close()

    async def check(self, manager, *, busy=None):
        """Called by the primary host only. Keep the timer until resume.

        A local opt-in plus an active matching quiet plan are both necessary.
        Persist before S4 so early manual wake or a restart never loops.
        """
        now = self.clock()
        if self.alarm is not None and (now >= self.due or not manager.is_quiet):
            self.close()
        if not self.plan or not manager.is_quiet or self.in_progress:
            return False
        window = self.window(now)
        if window is None or (busy is not None and busy()):
            return False
        period, wake = window
        if period == self.last or wake - now < 60:
            return False
        self.in_progress = True
        self.error = None
        try:
            if self.backend is None:
                import night_windows
                self.backend = night_windows
            self._confirm(window, manager)
            self.close()
            self.alarm = self.backend.WindowsWakeTimer(wake)
            self.due = wake
            # Wait for the manager's lock, publish the standby screen, and close
            # all captures before S4. There is no await between final check and S4.
            def enter():
                self._confirm(window, manager)
                self._remember(period)
                if self.backend.hibernate() is not True:
                    raise RuntimeError('suspend-declined')

            applied = await manager.enter_night(self.plan, enter, busy)
            if not applied or self.clock() >= wake:
                self.close()
            return applied
        except Exception:
            self.error = 'night-unavailable'
            self.last = period
            try:
                self._remember(period, failed=True)
            except OSError:
                pass
            self.close()
            return False
        finally:
            self.in_progress = False
