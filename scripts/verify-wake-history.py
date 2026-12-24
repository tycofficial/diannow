"""Offline wake report tests. The reader never opens Windows logs in this script."""
from datetime import datetime
from pathlib import Path
import sys
from xml.etree.ElementTree import fromstring

sys.path.insert(0, str(Path(__file__).with_name('paired-wifi')))
from wake_history import _summary


def event(stamp='2026-05-01T11:00:01Z', **fields):
    fields = {'EffectiveState':'5', 'TargetState':'5', **fields}
    data = ''.join(f'<Data Name="{k}">{v}</Data>' for k, v in fields.items())
    return fromstring(f'<Event xmlns="urn:evt"><System><TimeCreated SystemTime="{stamp}"/></System>'
                      f'<EventData>{data}</EventData></Event>')


def local(iso):
    return datetime.fromisoformat(iso).astimezone().strftime('%Y-%m-%d %H:%M:%S')


start, end = '2026-05-01T11:00:00Z', '2026-05-02T10:42:14Z'
alarm = '2026-05-02T08:59:59.9999995Z'
resume = dict(SleepTime=start, WakeTime=end, WakeSourceText='private', WakeTimerOwner='private')
timer = dict(ProgrammedWakeTimeAc=alarm, ProgrammedWakeTimeDc=alarm)
actual = {'slept':local(start), 'resumed':local(end)}
assert _summary(event(**resume), event(**timer)) == {**actual, 'planned':local('2026-05-02T09:00:00Z')}
for stale in (None, event(), event('2026-04-01T11:00:01Z', **timer), event(**timer, EffectiveState='4'),
              event(ProgrammedWakeTimeAc=alarm, ProgrammedWakeTimeDc=end),
              event(ProgrammedWakeTimeAc=start, ProgrammedWakeTimeDc=start)):
    assert _summary(event(**resume), stale) == actual
for missing in (None, event(), event(**resume, TargetState='4'), event(SleepTime=end, WakeTime=start),
                event(SleepTime='bad time', WakeTime=end), event(SleepTime=start, WakeTime='2026-05-02')):
    assert _summary(missing, event(**timer)) is None
print('PASS: S4 timestamp rounding, true resume, mismatched alarms, no inference and no log fields.')
