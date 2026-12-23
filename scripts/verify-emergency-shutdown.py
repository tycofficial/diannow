"""Offline end-to-end host tests. Never invoke an actual power transition."""
import asyncio
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent / 'paired-wifi'))
from emergency_shutdown import EmergencyShutdown, _shutdown_windows
from host import Service

DEVICE = 'd-' + 'a' * 32
OTHER = 'd-' + 'b' * 32
PAGE = 'offline-page-1'
PREPARE = 'shutdown_prepare'
CONFIRM = 'shutdown_confirm'


async def check(folder):
    service = Service.__new__(Service)
    epoch = [41]
    service.grants = SimpleNamespace(generation=lambda: epoch[0])
    service.rolling = False
    service.diag = Mock()
    service.status = Mock()
    service.stats = {'offers': 0, 'answers': 0, 'nativeErrors': 0}
    service.answer_frame = lambda src, req, key, body, *args: body
    service.night_power = SimpleNamespace(in_progress=False)
    mode = ['normal']
    power = SimpleNamespace(snapshot=lambda: {'supported': True, 'mode': mode[0]},
                            apply_action=AsyncMock(return_value={'ok': False, 'supported': True}))
    service.quiet_power = power
    submit = Mock(return_value=True)
    now, wall = [500.0], [2000.0]
    def make_guard():
        return EmergencyShutdown(folder, submit=submit, clock=lambda: now[0], wall=lambda: wall[0])
    guard = service.emergency_shutdown = make_guard()
    socket = SimpleNamespace(send_json=AsyncMock(), closed=False)

    async def send(action=None, *, device=DEVICE, page=PAGE, token=None, enrollment=False, access=None):
        socket.send_json.reset_mock()
        frame = {'type': 'power-state' if action is None else 'power-set',
                 '_accessEpoch': epoch[0] if access is None else access, 'pageId': page}
        if action is not None:
            frame['action'] = action
        if token is not None:
            frame['confirmation'] = token
        await service.respond(socket, 'viewer', 'req', frame, device, None, enrollment_only=enrollment)
        return socket.send_json.await_args.args[0]['value'] if socket.send_json.await_count else {}

    async def prepare():
        reply = await send(PREPARE)
        assert reply['action'] == PREPARE and reply['ok'] and reply['supported']
        assert reply['state']['emergencyShutdown'] and reply['expiresIn'] == 60
        assert re.fullmatch(r'[A-Za-z0-9_-]{32}', reply['confirmation'])
        assert 'confirmation' not in reply['state']
        return reply['confirmation']

    for data in (None, '{', '[]', '{"version":1,"enabled":false}', '{"version":2,"enabled":true}'):
        if data is not None:
            guard.path.write_text(data, encoding='utf8')
        assert not (await send())['state']['emergencyShutdown']
        assert not (await send(PREPARE))['ok']
    settings = json.dumps({'version': 1, 'enabled': True})
    guard.path.write_text(settings, encoding='utf8')
    assert (await send())['state']['emergencyShutdown']
    for device in (None, 'd-', 'd-test', 'i-' + '1'*32, 'r-' + '1'*32):
        assert not (await send(device=device))['state']['emergencyShutdown']
        assert not (await send(PREPARE, device=device))['ok']
    assert not (await send(PREPARE, enrollment=True))['ok']
    assert not await send(PREPARE, access=40)
    for page in (None, [], 'bad page', 'a'*65, ''):
        assert not (await send(PREPARE, page=page))['ok']
    service.rolling = True
    assert not (await send())['state']['emergencyShutdown']
    assert not (await send(PREPARE))['ok']
    service.rolling = False
    assert not (await send(CONFIRM, token='z'*32))['ok']
    token = await prepare()
    assert not (await send(CONFIRM, device=OTHER, token=token))['ok']
    assert not (await send(CONFIRM, page='different-page', token=token))['ok']
    assert not (await send(CONFIRM, token=token, enrollment=True))['ok']
    for invalid in (None, False, {}, 'short', '#' * 32, 'z' * 32):
        assert not (await send(CONFIRM, token=invalid))['ok']
    epoch[0] += 1
    assert not (await send(CONFIRM, token=token))['ok']
    for dt, dw in ((60, 1), (1, 60), (1, -2)):
        token = await prepare()
        now[0] += dt
        wall[0] += dw
        assert not (await send(CONFIRM, token=token))['ok']
    token = await prepare()
    guard.path.unlink()
    assert not (await send(CONFIRM, token=token))['ok']
    guard.path.write_text(settings, encoding='utf8')
    assert not (await send(CONFIRM, token=token))['ok']
    token = await prepare()
    service.emergency_shutdown = make_guard()
    assert not (await send(CONFIRM, token=token))['ok']
    service.night_power.in_progress = True
    assert not (await send(PREPARE))['ok']
    service.night_power.in_progress = False
    submit.assert_not_called()

    for count, name in enumerate(('normal', 'fake_off', 'light_sleep'), 1):
        mode[0] = name
        previous, token = await prepare(), await prepare()
        assert not (await send(CONFIRM, token=previous))['ok']
        assert submit.call_count == count - 1
        reply = await send(CONFIRM, token=token)
        assert reply['ok'] and reply['action'] == CONFIRM and 'confirmation' not in reply
        assert reply['state']['mode'] == name and service._night_busy()
        assert not (await send(CONFIRM, token=token))['ok']
        assert not (await send(PREPARE))['ok']
        now[0] += 61
        wall[0] += 61
        assert not (await send(CONFIRM, token=token))['ok']
        assert submit.call_count == count and not service._night_busy()
        assert token not in str(service.diag.call_args_list) and token not in str(service.stats)
    for failure in (False, OSError('not available'), subprocess.TimeoutExpired('fake', 8)):
        submit.reset_mock()
        submit.side_effect = [failure]
        token = await prepare()
        result = await send(CONFIRM, token=token)
        assert not result['ok'] and result['error']
        assert bool(result.get('uncertain')) == isinstance(failure, subprocess.TimeoutExpired)
        assert not (await send(CONFIRM, token=token))['ok']
        submit.assert_called_once_with()
    power.apply_action.assert_not_awaited()
    assert not service.stats['nativeErrors']


if __name__ == '__main__':
    with patch('emergency_shutdown.subprocess.run') as run:
        with TemporaryDirectory() as name:
            asyncio.run(check(Path(name)))
        run.assert_not_called()
        if os.name == 'nt':
            run.return_value = SimpleNamespace(returncode=0)
            assert _shutdown_windows()
            run.assert_called_once()
            args, options = run.call_args
            assert args[0] == [str(Path(os.environ['SystemRoot']) / 'System32' / 'shutdown.exe'),
                               '/s', '/t', '0']
            assert options['shell'] is False and options['creationflags'] == subprocess.CREATE_NO_WINDOW
    print('PASS: paired-only two-step shutdown, role, epoch, expiry, replay, failures, no real invocation')
