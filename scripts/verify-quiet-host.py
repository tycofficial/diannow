"""Exercise the production host dispatch and teardown with synthetic devices only."""
import asyncio
from pathlib import Path
import runpy
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

scripts = Path(__file__).resolve().parent
sys.path.insert(0, str(scripts / 'paired-wifi'))
from host import Service
from quiet_power import QuietPowerManager
from rtc_agent import DesktopSession

fixtures = runpy.run_path(str(scripts / 'verify-quiet-power.py'))


async def check(folder):
    service = Service.__new__(Service)
    service.grants = SimpleNamespace(generation=lambda: 42)
    service.diag = Mock()
    service.status = Mock()
    service.stats = {'offers': 0, 'answers': 0}
    service.rolling = False
    service.gate = asyncio.Lock()
    service.media_tasks = set()
    service.clock = None
    service.warm, service.direct_warm = warm, direct = [SimpleNamespace(close=AsyncMock()) for _ in range(2)]
    service.agent = desk = SimpleNamespace(closed=False, close=AsyncMock(), enforce_quiet_guards=AsyncMock(),
                                          notify_power_state=Mock(return_value=True))
    service.pad = pad = SimpleNamespace(close_all=AsyncMock(), notify_power_state=Mock(return_value=True))
    service.answer_frame = lambda src, req, key, body, *args: body
    service.observe_handshake = Mock()
    service.create_answer = AsyncMock(return_value={'type': 'answer', 'sdp': 'v=0'})
    service.prime_direct_soon = Mock()
    service.quiet_power = power = QuietPowerManager(
        backend=fixtures['Backend'](reused=True), state_dir=folder,
        before_enter_quiet=service._before_enter_quiet,
        on_enter_standby=service._enter_standby, on_mode_change=service._on_power_change)
    await power.startup()
    assert not power.is_quiet
    socket = SimpleNamespace(closed=False, send_json=AsyncMock())

    async def send(item, device='d-test-a', epoch=42, enrollment=False):
        socket.send_json.reset_mock()
        await service.respond(socket, 'client', 'example', dict(item, _accessEpoch=epoch),
                              device, None, enrollment_only=enrollment)
        return socket.send_json.await_args.args[0] if socket.send_json.await_count else {}

    sleep = {'type': 'power-set', 'action': 'light_sleep'}
    assert not await send(sleep, epoch=41)
    assert not (await send(sleep, enrollment=True))['value']['ok']
    assert not power.is_quiet
    assert (await send(sleep))['value']['state']['mode'] == 'light_sleep'
    for job in (desk.close, desk.enforce_quiet_guards, pad.close_all, warm.close, direct.close):
        job.assert_awaited_once()
    assert service.agent is None
    assert (await send({'type': 'runtime-query'}))['value']['quietPower'] == 1
    assert (await send({'type': 'power-state'}))['value']['state']['standbyCheckSeconds'] == 60
    state = {'mode':'light_sleep', 'nightEnabled':True}
    with patch.object(power, 'snapshot', return_value=state), patch('wake_history.latest_s4') as history:
        history.return_value = {'resumed':'2026-01-02 07:00:00'}
        assert 'nightHistory' not in (await send({'type':'power-state'}, 'legacy'))['value']['state']
        assert 'nightHistory' not in power.compact_snapshot()
        assert not (await send({'type':'power-state'}, enrollment=True))['value']['ok']
        history.assert_not_called()
        assert (await send({'type':'power-state'}))['value']['state']['nightHistory'] == history.return_value
        history.side_effect = OSError('unavailable')
        assert (await send({'type':'power-state'}))['value']['state']['nightHistory'] is None
    service.prime_direct_soon.assert_not_called()
    offer = fixtures['OFFER']
    assert (await send(offer))['error'] == 'host-in-light-sleep'
    assert (await send(dict(offer, autoReconnect=True), 'd-test-b'))['error'] == 'host-in-light-sleep'
    service.create_answer.assert_not_awaited()
    assert (await send(offer, 'd-test-b'))['value']['type'] == 'answer'
    assert power.mode == 'fake_off' and power.blocks_speaker_playback()
    session = DesktopSession.__new__(DesktopSession)
    session.owner = service
    profile = session.paired_video_profile({'quality': '2160', 'fps': 60})
    assert profile['fps'] == 15 and profile['quality'] == '480'
    assert (await send(sleep))['value']['ok']
    reply = await send({'type': 'power-set', 'action': 'wake'})
    assert reply['value']['state']['mode'] == 'fake_off'
    assert power.blocks_fill_light()
    assert (await send({'type': 'power-set', 'action': 'normal'}))['value']['ok']
    assert not power.is_quiet
    restored = session.paired_video_profile(session.normal_video)
    assert restored['quality'] == '2160' and restored['fps'] == 60


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as root:
        asyncio.run(check(Path(root)))
    print('PASS: host dispatch, authorization, both media teardown paths, standby, cross-device and explicit wake')
