"""End-to-end clock and host power checks. No physical timers or suspension."""
import asyncio
from datetime import datetime
import json
from pathlib import Path
import runpy
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

scripts = Path(__file__).resolve().parent
sys.path.insert(0, str(scripts / 'paired-wifi'))
from host import Service
from power_week import parse_week, sleep_window
from night_power import NightPower, check_delay, night_window
from quiet_power import QuietPowerManager, STANDBY_CHECK_SECONDS

fixtures = runpy.run_path(str(scripts / 'verify-quiet-power.py'))
PLAN = fixtures['QUIET']
BASE = fixtures['BASE']
Backend = fixtures['Backend']


def stamp(text):
    return datetime.fromisoformat('2026-12-' + text).timestamp()


class FakeWindows:
    def __init__(self, clock, fail=None):
        self.clock = clock
        self.calls = []
        self.fail = fail
        self.held = False
        self.checks = 0

    def probe_capabilities(self):
        self.checks += 1
        allowed = not (self.fail == 'unsupported' or self.fail == 'second' and self.checks == 2)
        return dict(activePlanGuid=BASE if self.fail == 'wrong-plan' else PLAN, supported=allowed)

    def WindowsWakeTimer(self, due):
        self.calls.append(('arm', due))
        if self.fail == 'timer':
            raise OSError('synthetic alarm failure')
        assert not self.held
        self.held = True
        self.due = due
        return self

    def close(self):
        self.calls.append(('closed',))
        self.held = False

    def hibernate(self):
        assert self.held
        self.calls.append(('S4',))
        if self.fail == 'S4':
            raise OSError('synthetic suspension failure')
        if self.fail != 'early':
            self.clock[0] = self.due
        return True


async def with_host(root, fail=None, *, enabled=True, normal=False, hour='22 23:00:00'):
    now = [stamp(hour)]
    fake = FakeWindows(now, fail)
    if enabled:
        (root / 'night-power.json').write_text(json.dumps(dict(
            enabled=True, version=1, planGuid=PLAN)), encoding='utf8')
    night = NightPower(root, backend=fake, clock=lambda: now[0])
    mgr = QuietPowerManager(state_dir=root, backend=Backend(active=BASE if normal else PLAN))
    mgr.night = night
    await mgr.startup()
    service = Service.__new__(Service)
    service.quiet_power = mgr
    service.night_power = night
    service.status = Mock()
    service.rolling = False
    service._broker_socket = SimpleNamespace(closed=False, close=AsyncMock())
    return service, mgr, night, fake, now


async def check_week():
    # Deliberately synthetic hours. Monday and Tuesday have two awake ranges.
    days = {str(i): [['18:15', '22:30']] for i in range(1, 6)}
    days['1'].insert(0, ['12:10', '12:40'])
    days['2'].insert(0, ['09:15', '09:45'])
    for i in ('6', '7'):
        days[i] = [['00:00', '24:00']]
    week = parse_week(days)
    assert check_delay(stamp('21 12:39:57'), 60, week) == 3
    assert check_delay(stamp('20 23:59:59'), 60, week) == 1
    assert check_delay(stamp('21 12:39:00'), 60, week) == 60
    for instant in ('19 00:00', '20 23:59:59', '21 12:10', '21 12:39:59',
                    '21 18:15', '22 09:15', '22 09:44:59', '22 18:15'):
        assert sleep_window(week, stamp(instant)) is None
    periods = [('18 22:30', '19 00:00'), ('21 00:00', '21 12:10'),
               ('21 12:40', '21 18:15'), ('21 22:30', '22 09:15'),
               ('22 09:45', '22 18:15'), ('22 22:30', '23 18:15')]
    for start, end in periods:
        expected = '2026-12-' + start.replace(' ', 'T'), stamp(end)
        assert sleep_window(week, stamp(start)) == expected
        assert sleep_window(week, stamp(end) - 1) == expected
        assert sleep_window(week, stamp(end)) is None
    empty = {k: [] for k in days}
    sparse = parse_week({**empty, '1': [['08:00', '08:30'], ['08:30', '13:00']]})
    assert sleep_window(sparse, stamp('21 13:00')) == ('2026-12-21T13:00', stamp('28 08:00'))
    assert sleep_window(sparse, stamp('27 23:59')) == ('2026-12-21T13:00', stamp('28 08:00'))
    assert sleep_window(sparse, stamp('21 08:30')) is None
    config = dict(enabled=True, version=2, planGuid=PLAN, awakeWindows=days)
    with TemporaryDirectory() as folder:
        root = Path(folder)
        path = root / 'night-power.json'
        for raw in (empty, {}, None, {**days, '1': [['24:00','24:00']]},
                    {**days, '2': [['00:00','24:01']]}, {**days, '3': [['5:00','08:30']]},
                    {**days, '4': [['14:30','13:00']]}, {**days, '6': [['05:30', '05:30']]},
                    {**days, '7': [['08:00','09:00'], ['08:30','09:45']]}):
            path.write_text(json.dumps({**config, 'awakeWindows': raw}), encoding='utf8')
            bad = NightPower(root)
            assert bad.plan is None and bad.error == 'invalid-night-config'
        path.write_text(json.dumps({**config,'pauseUntil':'2026-12-28'}), encoding='utf8')
        paused, p_mgr, p_night, p_fake, p_now = await with_host(root, enabled=False, hour='25 16:15')
        for when in ('25 16:15','25 23:00','26 00:00','27 23:59:59'):
            p_now[0] = stamp(when)
            assert p_night.info()['nightPausedUntil'] == '2026-12-28 00:00'
            assert NightPower(root).window(p_now[0]) is None
            await paused._power_tick()
            assert not p_fake.calls
        p_now[0] = stamp('28 00:00')
        assert 'nightPausedUntil' not in p_night.info()
        await paused._power_tick()
        assert p_fake.calls == [('arm',stamp('28 12:10')), ('S4',), ('closed',)]
        assert p_night.window(stamp('29 08:00')) == ('2026-12-28T22:30',stamp('29 09:15'))
        path.write_text(json.dumps(config), encoding='utf8')
        (root / 'night-power-last.json').write_text('{"evening":"2026-12-18","failed":false}')
        service, mgr, night, fake, now = await with_host(root, enabled=False, hour='18 22:30')
        assert night.last == '2026-12-18' and night.week == week
        assert mgr.compact_snapshot()['nightWeekly']
        assert 'nightSchedule' not in mgr.compact_snapshot()
        assert '12:10' in mgr.snapshot()['nightSchedule'] and '09:15' in mgr.snapshot()['nightSchedule']
        for start, end in periods:
            now[0] = stamp(start)
            await service._power_tick()
            assert fake.calls[-3:] == [('arm',stamp(end)), ('S4',), ('closed',)]
            assert now[0] == stamp(end)
            await service._power_tick()
        assert len(fake.calls) == len(periods) * 3
        # An early manual resume followed by a host restart must not loop.
        now[0] = stamp('23 07:00')
        reloaded = NightPower(root, backend=fake, clock=lambda: now[0])
        assert not reloaded.error and reloaded.last == '2026-12-22T22:30'
        assert not await reloaded.check(mgr)
        now[0] = stamp('23 22:30')
        assert await reloaded.check(mgr) and now[0] == stamp('24 18:15')
        now[0] = stamp('24 22:30')
        path.write_text(json.dumps({**config, 'awakeWindows': {**days, '2': []}}), encoding='utf8')
        count = len(fake.calls)
        assert not await reloaded.check(mgr) and len(fake.calls) == count
        assert reloaded.error and not fake.held


async def check_no_sleep():
    with TemporaryDirectory() as folder:
        root = Path(folder)
        _, old, *_ = await with_host(root)
        assert (await old.apply_action('light_sleep', actor_handle='d-old'))['ok']
        (root / 'no-sleep.enabled').touch()
        # Simulate restarting with a saved standby session AND an enabled plan.
        service, mgr, night, fake, now = await with_host(root)
        assert mgr.snapshot()['sleepDisabled'] and mgr.compact_snapshot()['sleepDisabled']
        assert mgr.compact_snapshot()['mode'] == 'fake_off' and mgr.snapshot()['muted']
        assert not mgr.snapshot()['nightEnabled'] and not mgr.is_light_sleep
        saved = json.loads((root / 'quiet-power-recovery.json').read_text(encoding='utf8'))
        assert saved['mode'] == 'fake_off' and saved['sleepOwner'] is None
        denied = await mgr.apply_action('light_sleep', actor_handle='d-old')
        assert not denied['ok'] and denied['state']['sleepDisabled']
        commit = Mock()
        assert not await mgr.enter_night(PLAN, commit)
        commit.assert_not_called()
        await service._power_tick()
        assert not fake.calls and not fake.checks and not mgr.is_light_sleep
        assert (await mgr.apply_action('normal'))['ok']
        assert not (await mgr.apply_action('light_sleep'))['ok'] and not mgr.is_quiet
        assert (await mgr.apply_action('fake_off'))['ok'] and not mgr.is_light_sleep


async def check():
    await check_no_sleep()
    await check_week()
    assert STANDBY_CHECK_SECONDS == 60
    assert night_window(stamp('22 22:59:59')) is None
    assert check_delay(stamp('22 22:59:56'), 60) == 4
    assert check_delay(stamp('22 21:15:00'), 60) == 60
    for t in ('22 23:00:00', '23 00:00:00', '23 07:59:59'):
        assert night_window(stamp(t)) == ('2026-12-22', stamp('23 08:00:00'))
    assert night_window(stamp('23 08:00:00')) is None

    for opts in ({'enabled':False}, {'normal':True}, {'hour':'22 22:59:58'}, {'hour':'23 07:59:55'}):
        with TemporaryDirectory() as folder:
            service, mgr, night, fake, now = await with_host(Path(folder), **opts)
            await service._power_tick()
            assert not fake.calls and not fake.checks

    with TemporaryDirectory() as folder:
        root = Path(folder)
        service, mgr, night, fake, now = await with_host(root)
        assert mgr.compact_snapshot()['nightEnabled'] and mgr.snapshot()['standbyCheckSeconds'] == 60
        service.rolling = True
        await service._power_tick()
        service.rolling = False
        service.media_tasks = {object()}
        await service._power_tick()
        service.media_tasks.clear()
        channel = SimpleNamespace(transfer_active=True)
        service.agent = SimpleNamespace(sessions=[SimpleNamespace(file_channel=channel)])
        await service._power_tick()
        assert not fake.calls and not fake.checks
        channel.transfer_active = False
        await service._power_tick()
        assert fake.calls == [('arm',stamp('23 08:00:00')), ('S4',), ('closed',)]
        assert mgr.is_light_sleep and mgr.snapshot()['muted'] and not fake.held
        service._broker_socket.close.assert_awaited_once()
        await service._power_tick()
        assert len(fake.calls) == 3
        assert (await mgr.wake_for_offer('d-another', fixtures['OFFER']))['woken']
        assert mgr.mode == 'fake_off' and mgr.snapshot()['muted']
        now[0] = stamp('23 23:00:00')
        await service._power_tick()
        assert fake.calls[3:] == [('arm',stamp('24 08:00:00')), ('S4',), ('closed',)]

    for failure in ('unsupported','second','wrong-plan','timer','S4'):
        with TemporaryDirectory() as folder:
            service, mgr, night, fake, now = await with_host(Path(folder),failure)
            await service._power_tick()
            assert not fake.held and night.error and mgr.is_quiet
            assert (('S4',) in fake.calls) == (failure == 'S4')
            assert (await mgr.apply_action('wake'))['ok']
            count = len(fake.calls)
            await service._power_tick()
            assert count == len(fake.calls)
            assert 'synthetic' not in str(mgr.snapshot())

    with TemporaryDirectory() as folder:
        root = Path(folder)
        service, mgr, night, fake, now = await with_host(root, 'early')
        await mgr.apply_action('light_sleep', actor_handle='d-first')
        await service._power_tick()
        assert fake.held and ('S4',) in fake.calls
        now[0] = stamp('23 02:00:00')
        await service._power_tick()
        assert len(fake.calls) == 2
        recovered = NightPower(root, backend=fake, clock=lambda: now[0])
        assert not await recovered.check(mgr)
        assert len(fake.calls) == 2
        now[0] = stamp('23 08:00:00')
        await service._power_tick()
        assert not fake.held
        assert (await mgr.apply_action('wake'))['ok']
        assert (await mgr.apply_action('normal'))['ok']
        assert mgr.mode == 'normal'

    with TemporaryDirectory() as folder:
        service, mgr, night, fake, now = await with_host(Path(folder))
        # The active transfer started while the audio/display guards were running.
        busy = Mock(side_effect=[False,True])
        assert not await night.check(mgr,busy=busy)
        assert mgr.mode == 'fake_off' and not fake.held and not night.last
        night.path.write_text('{"enabled":false}',encoding='utf8')
        await service._power_tick()
        assert ('S4',) not in fake.calls

    with TemporaryDirectory() as folder:
        service, mgr, night, fake, now = await with_host(Path(folder),hour='22 14:00:00')
        await mgr.apply_action('light_sleep',actor_handle='d-owner')
        assert service.standby_heartbeat_interval < service.standby_check_interval == 60
        service.stats = {}
        service.rolling_can_retire = lambda:False
        socket = SimpleNamespace(closed=False, close=AsyncMock())
        async def sent(frame):
            assert frame == {'type':'HEARTBEAT'}
            socket.closed = True
        socket.send_json = AsyncMock(side_effect=sent)
        with patch.object(mgr,'wait_standby',new_callable=AsyncMock) as wait:
            await service.maintain(socket)
            wait.assert_awaited_once_with(10.0)
            service.status.assert_not_called()
            socket.closed = False
            socket.send_json = AsyncMock(side_effect=OSError('offline'))
            await service.maintain(socket)
            socket.close.assert_awaited_once()
        await service._power_tick()
        assert service.status.call_args.kwargs['quietPower']['standbyCheckSeconds'] == 60
        assert not fake.calls


if __name__ == '__main__':
    with patch('night_windows.hibernate',side_effect=AssertionError('real sleep forbidden')) as forbidden, \
         patch('night_windows.WindowsWakeTimer',side_effect=AssertionError('real alarm forbidden')) as no_timer:
        asyncio.run(check())
        forbidden.assert_not_called()
        no_timer.assert_not_called()
    print('PASS: 60s checks, transport heartbeat, daily and weekly S4 boundaries, busy work, failures, restart, resume and opt-out')
