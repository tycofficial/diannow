"""Offline host test. No physical lid, desktop, network, or Windows lock calls."""
import asyncio
from contextlib import nullcontext
from pathlib import Path
import sys
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent / 'paired-wifi'))
from host import Service
from lid_guard import LidGuard
import extended_pool
import lid_capture


async def main():
    service = Service.__new__(Service)
    service.agent = service.pad = service.clock = None
    service.status = service.diag = Mock()
    service.state = None
    service.rolling = False
    service.gate = asyncio.Lock()
    service.stats = dict(offers=0, answers=0, nativeErrors=0)
    service.media_tasks = set()
    service.grants = NS(generation=lambda: 42)
    service.quiet_power = NS(is_light_sleep=False, compact_snapshot=lambda: {},
                             snapshot=lambda: {}, apply_action=AsyncMock(),
                             wake_for_offer=AsyncMock())
    service.prime_direct_soon = Mock()
    service.observe_handshake = Mock()
    service.answer_frame = lambda src, req, key, body, *args: body
    service.lid_guard = guard = LidGuard(lambda: True, service._lid_changed)
    lock = Mock()
    socket = NS(closed=False, send_json=AsyncMock())
    async def send(kind='offer', *, device='d-test', **params):
        socket.send_json.reset_mock()
        desc = dict(type=kind, sdp='v=0', _accessEpoch=42, **params)
        await service.respond(socket, 'client', 'unique', desc, device, None)
        return socket.send_json.await_args.args[0]

    assert (await send())['error'] == 'host-session-locked'
    assert (await send('runtime-query'))['value']['lidAccess'] == 'locked'
    assert 'lidAccess' not in (await send('runtime-query',device='legacy'))['value']
    guard._session(True)
    assert service._lid_access() == 'readonly'
    guard._lid_event(False, lock)
    snapshot = service._require_lid({'mode':'pad'})
    assert service._lid_access() == 'control'
    service.pad = NS(close_all=AsyncMock())
    old_pad = service.pad
    service.agent = NS(close=AsyncMock())
    old_agent = service.agent
    guard._lid_event(True, lock)
    assert not service._lid_permits(snapshot)
    lock.assert_called_once_with()
    service._lid_changed()
    await service._lid_cleanup
    old_agent.close.assert_awaited_once()
    old_pad.close_all.assert_awaited_once()
    assert service.agent is service.pad is None
    service.quiet_power.is_light_sleep = True
    assert (await send())['error'] == 'host-session-locked'
    service.quiet_power.wake_for_offer.assert_not_awaited()
    assert not (await send('power-set',action='normal'))['value']['ok']
    guard._session(True)
    assert service._lid_access() == 'locked'
    guard._session(True, 8)
    service._lid_changed()
    service.quiet_power.is_light_sleep = False
    assert service._lid_access() == 'readonly'
    assert (await send(mode='pad'))['error'] == 'host-pad-readonly'
    assert (await send('power-state'))['value']['state']['lidAccess'] == 'readonly'
    assert not (await send('power-set', action='shutdown_confirm'))['value']['ok']
    service.quiet_power.apply_action.assert_not_awaited()
    assert service.schedule_workspace_check() is None
    service.native = NS(DesktopAgent=Mock(), desktop_ice_servers=lambda _: [],
                        WindowsTimerResolution=nullcontext)
    display = dict(virtual=True, independent=True, primary=False,
                   attached=True, mirrored=False, name='VDD')
    with (patch.object(extended_pool,'claim',return_value=dict(display,primary=True)) as claim,
          patch.object(extended_pool,'release') as release,
          patch.object(lid_capture,'graphics_target',side_effect=lambda d:(d,None,None)),
          patch.object(lid_capture,'topology',return_value=('active',)),
          patch.object(lid_capture,'create_desktop_agent',side_effect=AssertionError) as ordinary):
        assert (await send())['error'] == 'host-view-unavailable'
        assert service._lid_access() == 'waiting'
        service.native.DesktopAgent.assert_not_called()
        release.assert_called_once()
        claim.return_value = display
        agent = NS(closed=False, close=AsyncMock(), sessions=[],
                   answer=AsyncMock(return_value=dict(sdp='v=0',type='answer')))
        service.native.DesktopAgent.return_value = agent
        assert (await send())['value']['type'] == 'answer'
        service.native.DesktopAgent.assert_called_once_with(desktop_target=(display,None,None),wifi_readonly=True)
        assert agent.wifi_access_allowed() and service._lid_access() == 'readonly'
        for key in ('wifi_apps','wifi_audio_setup','wifi_camera','wifi_files','accessory_password'):
            assert not hasattr(agent,key)
        ordinary.assert_not_called()
        guard._lid_event(False,lock)
        assert not agent.wifi_access_allowed()
        service._lid_changed()
        await service._lid_cleanup
        assert release.call_count == 2 and service.agent is None
        assert service._lid_access() == 'control' and not service._lid_permits(snapshot)
    assert service.stats['nativeErrors'] == 0
    print('PASS lid: permission epochs, lock/unlock, pad and power denial, independent view only, loss and recovery')


if __name__ == '__main__':
    asyncio.run(main())
