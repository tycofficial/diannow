"""Exercise quiet power solely against synthetic plans, audio and offer data."""
import asyncio
import ctypes
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent / 'paired-wifi'))
import quiet_power as power


BASE = '00000000-0000-0000-0000-000000000001'
QUIET = '00000000-0000-0000-0000-000000000002'
BALANCED = power.BALANCED_SCHEME
OWNER = 'd-synthetic-owner'
OTHER = 'd-synthetic-other'
OFFER = {'type': 'offer', 'viewerId': 'browser', 'autoReconnect': False,
         'sdp': 'v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=recvonly\r\n'}


class Backend:
    """Record effects; never call Windows, real audio endpoints or real screens."""
    def __init__(self, active=BASE, reused=False):
        self.active = active
        self.plans = {BASE: 'Custom', BALANCED: '平衡'}
        if reused or active == QUIET:
            self.plans[QUIET] = power.PLAN_NAME
        self.outputs = {'local-speaker': False, 'already-muted': True}
        self.calls = []
        self.fail = set()

    def record(self, name, *args):
        self.calls.append((name, *args))
        if name in self.fail:
            raise OSError('Private implementation error must never reach the client')

    def get_active_plan(self):
        self.record('active')
        return self.active

    def list_plans(self):
        self.record('list')
        return self.plans.items()

    def duplicate_plan(self, original):
        self.record('duplicate', original)
        assert original == self.active and QUIET not in self.plans
        self.plans[QUIET] = self.plans[original]
        return QUIET

    def rename_plan(self, guid, name, description):
        self.record('rename', guid)
        assert guid == QUIET
        self.plans[guid] = name

    def set_plan_value(self, guid, subgroup, setting, value):
        self.record('configure', guid, subgroup, setting, value)
        assert guid == QUIET and subgroup != power.SUB_BATTERY

    def set_active_plan(self, guid):
        self.record('switch', guid)
        assert guid in self.plans
        self.active = guid
        if guid == QUIET and 'readback' in self.fail:
            raise OSError('Synthetic read-back failure')

    def mute_physical_outputs(self):
        self.record('mute')
        before = self.outputs.copy()
        self.outputs = dict.fromkeys(before, True)
        return before

    def restore_physical_outputs(self, saved):
        self.record('restore-audio')
        if 'partial' in self.fail:
            return {'local-speaker': False}
        self.outputs.update(saved)
        return {}

    def request_display_off(self):
        self.record('off')


def check_windows_adapter():
    text = f'电源方案 GUID: {QUIET.upper()}  ({power.PLAN_NAME}) *\r\n'
    for encoded in (text.encode('utf-8'), text.encode('utf-16-le'), text.encode('utf-16')):
        assert power.parse_powercfg_list(power._decode_output(encoded)) == [(QUIET, power.PLAN_NAME)]
    assert power.parse_powercfg_guid('invalid') is None
    assert power.is_virtual_output('Hi-Fi Cable Input') and power.is_virtual_output('VB-Audio')
    assert power.is_virtual_output('虚拟扬声器') and not power.is_virtual_output('扬声器 (Laptop)')
    # Record the AC/DC arguments without ever launching powercfg.
    adapter = power.WindowsPowerBackend()
    calls = []
    adapter._powercfg = lambda *args: calls.append(args)
    for subgroup, setting, value in power.QUIET_PLAN_SETTINGS:
        adapter.set_plan_value(QUIET, subgroup, setting, value)
        assert calls[-2:] == [(cmd, QUIET, subgroup, setting, str(value))
                              for cmd in ('/setacvalueindex', '/setdcvalueindex')]
    assert all(power.SUB_BATTERY not in args for args in calls)
    assert all(setting not in (power.STANDBYIDLE, power.HIBERNATEIDLE, power.LIDACTION) or value == 0
               for _, setting, value in power.QUIET_PLAN_SETTINGS)

    # Exercise the actual endpoint selection, COM call order and restoration
    # entirely in memory. No real audio_routing import or device enumeration.
    outputs = {'speaker': False, 'headset': True, 'cable': False}
    def call(key, slot, *args):
        assert key != 'cable'
        if slot == 15:
            return lambda target: setattr(target._obj, 'value', int(outputs[key]))
        assert slot == 14
        return lambda value, event: outputs.update({key: value})

    class Guid(ctypes.Structure):
        _fields_ = [('value', ctypes.c_uint)]

        def __init__(self, value):
            super().__init__()

    def endpoints(flow):
        assert flow == 0
        return [('Speakers', 'speaker'), ('Headset', 'headset'), ('Hi-Fi Cable Input', 'cable')]

    module = SimpleNamespace(GUID=Guid, call=call, release=lambda _: None, endpoints=endpoints)
    adapter._open_core_audio = lambda: SimpleNamespace(
        device=lambda key: key, activate=lambda key, iid: key, close=lambda: None)
    with patch.dict(sys.modules, {'audio_routing': module}):
        saved = adapter.mute_physical_outputs()
        assert saved == {'speaker': False, 'headset': True}
        assert outputs == {'speaker': True, 'headset': True, 'cable': False}
        assert adapter.restore_physical_outputs(saved) == {}
        assert outputs == {'speaker': False, 'headset': True, 'cable': False}


async def transitions(state):
    backend = Backend()
    events = []

    async def guard():
        assert manager.blocks_fill_light() and manager.blocks_speaker_playback()
        events.append('guard')

    async def standby(snapshot):
        assert snapshot['mode'] == 'light_sleep' and snapshot['muted']
        events.append('standby')

    def create():
        return power.QuietPowerManager(backend=backend, state_dir=state,
                                       before_enter_quiet=guard, on_enter_standby=standby)

    manager = create()
    assert (await manager.startup())['mode'] == 'normal'
    assert backend.calls == [('active',), ('list',)]
    assert not (await manager.apply_action('shutdown'))['ok']
    results = await asyncio.gather(manager.apply_action('fake_off'), manager.apply_action('fake_off'))
    assert all(result['ok'] for result in results)
    assert backend.active == QUIET and all(backend.outputs.values())
    assert backend.calls.count(('off',)) == 1 and events == ['guard']
    assert ('duplicate', BASE) in backend.calls
    assert len([call for call in backend.calls if call[0] == 'configure']) == len(power.QUIET_PLAN_SETTINGS)
    assert manager.snapshot()['standbyCheckSeconds'] == 60
    backend.outputs['local-speaker'] = False  # Remote input changed volume.
    assert (await manager.apply_action('light_sleep', actor_handle=OWNER))['ok']
    assert backend.calls[-2:] == [('mute',), ('off',)] and all(backend.outputs.values())
    call_count = len(backend.calls)
    assert not await manager.wait_standby(.001)
    assert (await manager.apply_action('light_sleep', actor_handle=OWNER))['ok']
    assert len(backend.calls) == call_count  # No repeated hardware polling.
    assert events == ['guard', 'standby']
    recovery = state / 'quiet-power-recovery.json'
    payload = recovery.read_text(encoding='utf8')
    assert OWNER not in payload and 'local-speaker' not in payload
    assert 'local-speaker' not in json.dumps(manager.snapshot())
    await manager.restore_on_shutdown()
    assert backend.active == QUIET and all(backend.outputs.values())
    backend.calls.clear()
    manager = create()
    assert (await manager.startup())['mode'] == 'light_sleep'
    assert (await manager.startup())['mode'] == 'light_sleep'
    assert backend.calls == [('active',), ('list',), ('mute',), ('off',)]
    assert not (await manager.apply_action('normal'))['ok']
    assert not (await manager.apply_action('fake_off'))['ok']
    for handle in (None, '', OWNER, 'i-invite', 'r-not-a-device'):
        assert not (await manager.wake_for_offer(handle, OFFER))['ok']
    for bad in (None, {}, {'mode': 'pad'}, {'viewerId': 'id-reserve-1'},
                {'autoReconnect': True}, {'autoReconnect': None}, {'autoReconnect': 0},
                {'type': 'runtime-query'}, {'sdp': 'm=audio 9 test'}, {'sdp': 'm=video 0 test'}):
        offer = dict(OFFER, **bad) if bad else bad
        assert not (await manager.wake_for_offer(OTHER, offer))['ok']
    legacy = OFFER.copy()
    legacy.pop('autoReconnect')
    assert not (await manager.wake_for_offer(OTHER, legacy))['ok']
    assert manager.is_light_sleep
    wait = asyncio.create_task(manager.wait_standby(.3))
    assert (await manager.wake_for_offer(OTHER, OFFER))['woken']
    assert await wait and manager.mode == 'fake_off'
    assert (await manager.apply_action('light_sleep', actor_handle=OWNER))['ok']
    assert (await manager.apply_action('wake'))['state']['mode'] == 'fake_off'
    assert backend.calls == [('active',), ('list',), ('mute',), ('off',), ('mute',), ('off',)]
    assert all(backend.outputs.values())
    assert (await manager.apply_action('normal'))['ok']
    assert backend.active == BASE and backend.outputs == {'local-speaker': False, 'already-muted': True}
    assert not recovery.exists()
    assert not manager.blocks_fill_light() and not manager.blocks_speaker_playback()


async def manual_plan(state):
    backend = Backend(QUIET)
    backend.outputs['local-speaker'] = True
    manager = power.QuietPowerManager(backend=backend, state_dir=state)
    (state / 'quiet-power-recovery.json').write_text('invalid', encoding='utf8')
    snapshot = await manager.startup()
    assert snapshot['mode'] == 'fake_off' and snapshot['planReused'] and snapshot['previousPlanSaved']
    assert snapshot['cpuMaxPercent'] is None and snapshot['displayOffRequested']
    assert backend.calls == [('active',), ('list',), ('mute',), ('off',)]
    assert (await manager.apply_action('normal'))['ok']
    assert backend.active == BALANCED and all(backend.outputs.values())
    assert ('restore-audio',) not in backend.calls
    await manager.apply_action('fake_off')
    assert not any(call[0] in ('configure', 'duplicate', 'rename') for call in backend.calls)
    backend.active = BASE  # A local explicit plan change wins.
    await manager.apply_action('normal')
    assert backend.active == BASE


async def errors(state):
    for failure in ('configure', 'switch', 'readback', 'mute', 'off'):
        backend = Backend()
        backend.fail.add(failure)
        manager = power.QuietPowerManager(backend=backend, state_dir=state)
        result = await manager.apply_action('fake_off')
        assert not result['ok'] and 'Private' not in result['error']
        assert backend.active == BASE and not backend.outputs['local-speaker']
        assert manager.mode == 'normal' and not manager.blocks_fill_light()
    backend = Backend(reused=True)

    async def fail_standby(_):
        raise RuntimeError('Private')

    manager = power.QuietPowerManager(backend=backend, state_dir=state, on_enter_standby=fail_standby)
    assert not (await manager.apply_action('light_sleep', actor_handle=OWNER))['ok']
    assert manager.mode == 'fake_off' and all(backend.outputs.values())
    backend.fail.add('switch')
    assert not (await manager.apply_action('normal'))['ok']
    assert manager.is_quiet and backend.active == QUIET and all(backend.outputs.values())
    backend.fail = {'partial'}
    assert not (await manager.apply_action('normal'))['ok']
    assert manager.mode == 'normal' and backend.active == BASE
    backend.fail.clear()
    assert (await manager.apply_action('normal'))['ok'] and not backend.outputs['local-speaker']
    backend.active = QUIET
    backend.fail.add('off')
    manager = power.QuietPowerManager(backend=backend, state_dir=state)
    assert (await manager.startup())['error'] and manager.mode == 'fake_off'
    assert backend.active == QUIET and all(backend.outputs.values())
    backend.fail.clear()
    assert (await manager.startup())['error'] is None
    assert (await manager.apply_action('normal'))['ok']
    assert not backend.outputs['local-speaker'] and backend.outputs['already-muted']


async def interrupted(state):
    backend = Backend(reused=True)
    entered, resume = asyncio.Event(), asyncio.Event()

    async def pause():
        entered.set()
        await resume.wait()

    manager = power.QuietPowerManager(backend=backend, state_dir=state, before_enter_quiet=pause)
    request = asyncio.create_task(manager.apply_action('light_sleep', actor_handle=OWNER))
    await asyncio.wait_for(entered.wait(), 2)
    request.cancel()
    resume.set()
    assert isinstance((await asyncio.gather(request, return_exceptions=True))[0], asyncio.CancelledError)
    # Waiting on the lock should observe a completed transaction.
    assert (await manager.restore_on_shutdown())['mode'] == 'light_sleep'
    assert backend.active == QUIET and all(backend.outputs.values())


async def temporary_cpu(state):
    for active in (QUIET, BASE):
        backend = Backend(active=active, reused=True)
        path = state / 'temporary-cpu.json'
        path.write_text(json.dumps(dict(plan=QUIET, before=[5, 5], limit=[40, 30], until=100)))
        limits = [40, 30 if active == QUIET else 18]
        backend.cpu_limits = lambda guid: list(limits)
        def apply(flag, guid, group, key, value):
            assert (guid, group, key) == (QUIET, power.SUB_PROCESSOR, power.PROCTHROTTLEMAX)
            limits[('/setacvalueindex', '/setdcvalueindex').index(flag)] = int(value)
        backend._powercfg = apply
        manager = power.QuietPowerManager(backend=backend, state_dir=state)
        assert manager.cpu_check_delay(98, 60) == 2
        await manager.check_cpu_limit(99)
        assert limits[0] == 40 and not backend.calls
        backend.fail.add('list')
        await manager.check_cpu_limit(100)
        assert path.exists() and manager.cpu_check_delay(101, 60) == 60
        backend.fail.clear()
        manager = power.QuietPowerManager(backend=backend, state_dir=state)
        await manager.check_cpu_limit(101)
        assert limits == [5, 5 if active == QUIET else 18]
        assert not path.exists() and backend.active == active
        assert (('switch', QUIET) in backend.calls) == (active == QUIET)
        assert manager.cpu_check_delay(102, 60) == 60


async def main():
    with patch.object(power.subprocess, 'run', side_effect=AssertionError('real command forbidden')):
        check_windows_adapter()
        for test in (transitions, manual_plan, errors, interrupted, temporary_cpu):
            with TemporaryDirectory() as folder:
                await test(Path(folder))
    print('PASS: simulated normal / fake-off / standby / authenticated wake / restart / restore / failures.')


if __name__ == '__main__':
    asyncio.run(main())
