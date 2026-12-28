"""Connected AC policy against fake power plans and peers. No Windows writes."""
import asyncio
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace as Obj
import time

sys.path.insert(0, str(Path(__file__).resolve().parent / 'paired-wifi'))
import host
import quiet_power as power


GUID = '00000000-0000-0000-0000-000000000101'


class Backend:
    def __init__(self):
        self.limits = [5, 5]
        self.online = True
        self.active = GUID
        self.writes = []
        self.reads = 0
        self.fail_activation = False

    def on_ac_power(self):
        return self.online

    def list_plans(self):
        return [(GUID, power.PLAN_NAME)]

    def get_active_plan(self):
        return self.active

    def set_active_plan(self, guid):
        assert self.active == guid == GUID
        if self.fail_activation:
            self.fail_activation = False
            raise power.QuietPowerError('test')

    def cpu_limits(self, guid):
        self.reads += 1
        assert guid == GUID
        return list(self.limits)

    def _powercfg(self, flag, guid, group, setting, value):
        assert flag == '/setacvalueindex' and guid == GUID
        assert (group, setting) == (power.SUB_PROCESSOR, power.PROCTHROTTLEMAX)
        assert int(value) in (5, 25)
        self.limits[0] = int(value)
        self.writes.append(int(value))


def peer(state='connected'):
    return Obj(pc=Obj(connectionState=state), primary_input=Obj(readyState='open'),
               visible_video_at=time.monotonic(), closed=False, readonly=False)


async def verify(folder):
    b = Backend()
    q = power.QuietPowerManager(backend=b, state_dir=folder)
    q._plan_active = True
    q._quiet_plan_guid = GUID
    q._mode = 'fake_off'
    s = host.Service.__new__(host.Service)
    s.rolling = False
    s.quiet_power = q
    s._lid_access = lambda: 'control'
    s.agent = Obj(sessions=[])
    s.pad = Obj(sessions={}, channels={})
    s.status = lambda **kw: None
    engaged = s._interactive_connection
    async def update():
        await q.sync_session_cpu(engaged)

    viewer = peer()
    s.agent.sessions.append(viewer)
    assert not q.enable_session_cpu()
    await update()
    assert b.writes == []
    marker = folder / 'connected-ac-restore.txt'
    (folder / 'connected-ac-25.enabled').touch()
    assert q.enable_session_cpu()
    for state in ['new', 'connecting', 'disconnected', 'failed', 'closed']:
        viewer.pc.connectionState = state
        await update()
    viewer.pc.connectionState = 'connected'
    viewer.primary_input.readyState = 'connecting'
    await update()
    viewer.primary_input.readyState = 'open'
    for name, bad in [('readonly', True), ('input_retired', True), ('_wifi_revoked', True),
                      ('closed', True), ('visible_video_at', None), ('visible_video_at', time.monotonic()-11)]:
        old = getattr(viewer, name, False)
        setattr(viewer, name, bad)
        await update()
        setattr(viewer, name, old)
    b.online = False
    await update()
    b.online = True
    s.rolling = True
    await update()
    s.rolling = False
    s._lid_access = lambda: 'locked'
    await update()
    s._lid_access = lambda: 'control'
    assert not b.writes
    await update()
    await update()
    assert b.limits == [25, 5] and b.writes == [25] and marker.is_file()
    s.agent.sessions.append(peer())
    viewer.closed = True
    await update()
    assert b.writes == [25], 'second viewer is still connected'
    s.agent.sessions.clear()
    await update()
    assert b.limits == [5, 5] and not marker.exists()
    s.pad.sessions['p'] = Obj(connectionState='connected')
    s.pad.channels['p'] = Obj(readyState='open')
    await update()
    assert b.limits == [25, 5]
    b.online = False
    await update()
    assert b.limits == [5, 5]
    b.online = True
    await update()
    await q._standby(None)
    assert b.limits == [5, 5] and q.is_light_sleep
    await update()
    assert b.limits == [5, 5]
    q._mode = 'fake_off'
    q._cpu_lease = {'until': time.time()+30}
    await update()
    assert b.limits == [5, 5]
    q._cpu_lease = None
    await update()
    assert b.limits == [25, 5]
    # Simulate abrupt termination and startup with an old ownership marker.
    new = power.QuietPowerManager(backend=b, state_dir=folder)
    assert new.enable_session_cpu()
    await new.sync_session_cpu(lambda: False)
    assert b.limits == [5, 5] and not marker.exists()
    q = s.quiet_power = new
    q._mode, q._plan_active, q._quiet_plan_guid = 'fake_off', True, GUID
    b.fail_activation = True
    await update()
    assert q.compact_snapshot()['connectedAcRetry'] and marker.is_file()
    await update()
    assert b.limits == [25, 5] and q.compact_snapshot()['connectedAcBoost']
    b.limits[0] = 17
    await q.restore_on_shutdown()
    assert b.limits == [17, 5] and not marker.exists(), 'manual edit wins'
    b.limits[0] = 5
    b.active = power.BALANCED_SCHEME
    await update()
    assert b.limits == [5, 5]
    checks = b.reads
    await update()
    assert b.reads == checks, 'avoid probing a manual plan at every heartbeat'
    b.active = GUID
    s.pad.sessions.clear()
    await update()
    signal = s._cpu_signal = asyncio.Event()
    task = asyncio.create_task(s._watch_session_cpu(signal))
    async def expect(ac):
        async with asyncio.timeout(4):
            while b.limits != [ac, 5] or q._lock.locked():
                await asyncio.sleep(.01)
    try:
        s.agent.sessions[:] = [peer()]
        s._cpu_changed()
        await expect(25)
        s.agent.sessions.clear()
        s._cpu_changed()
        await expect(5)
        s.agent.sessions[:] = [peer()]
        s._cpu_changed()
        await expect(25)
    finally:
        s._cpu_changed()
        s._cpu_signal = None
        await task
        await q.restore_on_shutdown()
    assert b.limits == [5, 5] and not marker.exists()
    print('PASS: desktop, pad, multiple peers, online, standby, restart recovery, failure retry and shutdown; AC writes only.')


async def verify_hours(folder):
    from datetime import datetime
    def at(value):
        return datetime.fromisoformat('2026-12-' + value).timestamp()

    class HoursBackend(Backend):
        def __init__(self):
            super().__init__()
            self.plans = {GUID: [5, 5], power.BALANCED_SCHEME: [100, 100]}

        def list_plans(self):
            return [(GUID, power.PLAN_NAME), (power.BALANCED_SCHEME, 'Balanced'),
                    ('00000000-0000-0000-0000-000000000102', 'Unrelated')]

        def cpu_limits(self, guid):
            self.reads += 1
            return self.plans[guid].copy()

        def set_plan_value(self, guid, group, setting, value):
            assert (group, setting) == (power.SUB_PROCESSOR, power.PROCTHROTTLEMAX)
            self.writes.append(value)
            self.plans[guid] = [value, value]

    b = HoursBackend()
    (folder / 'connected-ac-25.enabled').touch()
    (folder / 'cpu-hours.enabled').touch()
    q = power.QuietPowerManager(backend=b, state_dir=folder)
    assert not q.enable_session_cpu()
    for stamp, cap in [('21 06:59', 25), ('21 22:29:59', 25), ('21 22:30', 5),
                       ('22 00:00', 5), ('22 07:59:59', 5), ('22 08:00', 25),
                       ('25 22:30', 5), ('26 07:59', 5), ('26 08:00', 25),
                       ('26 23:00', 25), ('27 07:59', 25), ('27 23:00', 25)]:
        b.online = not b.online
        now = at(stamp)
        await q.check_cpu_limit(now)
        assert all(pair == [cap, cap] for pair in b.plans.values()), stamp
        assert q.compact_snapshot()['cpuMaxPercent'] == q.snapshot()['cpuMaxPercent'] == cap
        if stamp.endswith(':59:59') or stamp.endswith('29:59'):
            assert q.cpu_check_delay(now, 60) == 1
        reads = b.reads
        assert not await q.check_cpu_limit(now)
        assert b.reads == reads
    b.fail_activation = True
    await q.check_cpu_limit(at('28 22:30'))
    assert q.compact_snapshot()['cpuScheduleRetry']
    assert await q.check_cpu_limit(at('28 22:31'))
    assert q.snapshot()['cpuMaxPercent'] == 5 and not q.compact_snapshot()['cpuScheduleRetry']
    await q.restore_on_shutdown()
    assert all(pair == [5, 5] for pair in b.plans.values())
    fresh = power.QuietPowerManager(backend=b, state_dir=folder)
    assert not fresh.enable_session_cpu()
    await fresh.check_cpu_limit(at('29 08:00'))
    assert all(pair == [25, 25] for pair in b.plans.values())
    print('PASS: weekday AC/DC limits, overnight rollover, weekend, restart, retries, no per-tick commands.')


with TemporaryDirectory() as tmp:
    asyncio.run(verify(Path(tmp)))
with TemporaryDirectory() as tmp:
    asyncio.run(verify_hours(Path(tmp)))
