"""Local-only overnight power policy for the paired DIANNOW host.

The running primary host owns the single wake timer. There is no scheduled
task, extra service, new remote command or change to Windows' other plans.
"""
import json
import os
import time
from datetime import datetime, time as wall_time, timedelta
from pathlib import Path
from uuid import UUID


def night_window(timestamp):
    """Return the local evening date and next 08:00 as an absolute instant."""
    local = datetime.fromtimestamp(timestamp)
    if 8 <= local.hour < 23:
        return None
    evening = local.date() if local.hour >= 23 else local.date() - timedelta(days=1)
    wake = datetime.combine(evening + timedelta(days=1), wall_time(8)).timestamp()
    return evening.isoformat(), wake


def check_delay(timestamp, period):
    """Check at most once a minute, aligned to a pending 23:00 boundary."""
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
        self.plan = None
        self.error = None
        self.last = None
        self.alarm = None
        self.due = None
        self.in_progress = False
        self.path = self.root / 'night-power.json'
        self.record = self.root / 'night-power-last.json'
        try:
            self.plan = self._read_plan()
            if self.plan and self.record.exists():
                previous = json.loads(self.record.read_text(encoding='utf8'))
                self.last = datetime.strptime(previous['evening'], '%Y-%m-%d').date().isoformat()
                if previous.get('failed') and self.last == (night_window(self.clock()) or (None,))[0]:
                    self.error = 'night-unavailable'
        except (ValueError, OSError, TypeError, AttributeError, KeyError):
            self.plan = None
            self.error = 'invalid-night-config'

    def _read_plan(self):
        if not self.path.is_file():
            return None
        cfg = json.loads(self.path.read_text(encoding='utf8'))
        if cfg.get('enabled') is not True or cfg.get('version') != 1:
            return None
        return str(UUID(cfg['planGuid']))

    def info(self):
        return {'nightEnabled': bool(self.plan), 'nightError': self.error}

    def _remember(self, evening, failed=False):
        tmp = self.record.with_suffix('.%d.tmp' % os.getpid())
        try:
            tmp.write_text(json.dumps({'evening': evening, 'failed': failed}), encoding='utf8')
            os.replace(tmp, self.record)
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
        self.last = evening

    def _confirm(self, window, manager):
        if (not manager.is_quiet or self._read_plan() != self.plan
                or night_window(self.clock()) != window or window[1] - self.clock() < 60):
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
        window = night_window(now)
        if window is None or (busy is not None and busy()):
            return False
        evening, wake = window
        if evening == self.last or wake - now < 60:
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
                self._remember(evening)
                if self.backend.hibernate() is not True:
                    raise RuntimeError('suspend-declined')

            applied = await manager.enter_night(self.plan, enter, busy)
            if not applied or self.clock() >= wake:
                self.close()
            return applied
        except Exception:
            self.error = 'night-unavailable'
            self.last = evening
            try:
                self._remember(evening, failed=True)
            except OSError:
                pass
            self.close()
            return False
        finally:
            self.in_progress = False
