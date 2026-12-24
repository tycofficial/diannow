"""Simulated lid changes only. No actual input, screen capture, or application launch."""
import asyncio
from contextlib import nullcontext
from pathlib import Path
import sys
from threading import Event
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent / 'paired-wifi'))
import desktop_apps as apps
import extended_pool as pool
from extended_session import ExtendedSession
import window_controls as controls
import window_scene as scene
import window_viewport as viewport


def denied(action):
    try:
        action()
    except (ValueError, RuntimeError):
        return
    raise AssertionError('Expected a revoked command to be rejected')


def desktop():
    gate = Event()
    gate.set()
    owner = NS(wifi_access_allowed=gate.is_set)
    return gate, NS(owner=owner, session_id='test', input=Mock(), track=None)


async def app_open():
    gate, desk = desktop()
    check = desk.owner.wifi_access_allowed
    client = apps.DesktopApps(access_allowed=check)
    client.refresh = lambda: {'app': ('app-id', 'Example')}
    fake = NS(IsFolder=False, Path='app-id', InvokeVerb=Mock())

    def lookup(key):
        gate.clear()  # permission changed during a blocking shell call
        return fake

    event = {'id': 'test', 'type': 'appOpen', 'key': 'app'}
    result = []
    with patch.object(apps, 'with_folder', lambda run: run(NS(ParseName=lookup))):
        denied(lambda: client.run(event))
        gate.set()
        assert client.dispatch(event, 'user', result.append)
        gate.clear()
        async with asyncio.timeout(5):
            while client.pending:
                await asyncio.sleep(.005)
    fake.InvokeVerb.assert_not_called()
    assert not result
    assert apps.desktop_control_allowed(NS())
    assert not apps.desktop_control_allowed(NS(owner=NS(wifi_readonly=True)))
    assert not apps.desktop_control_allowed(NS(owner=NS(wifi_access_allowed=lambda: 1/0)))


async def windows():
    gate, desk = desktop()
    session = scene.WindowSession.__new__(scene.WindowSession)
    channel = NS(label='input', readyState='open', send=Mock())
    source = NS(placement=Mock(), closed=False, act=Mock(), hwnd=1, ident=2)
    deferred = []
    session.__dict__.update(desktop=desk, source=source, token='w', channel=channel,
                            disposed=False, jobs=set(), keyboard_jobs=set(), epoch=4,
                            pool=NS(submit=deferred.append), stream=Mock(), busy=False)
    async def run_late(job, *args):
        gate.clear()
        return job(*args)
    session.run = run_late
    with patch.object(scene, 'reveal_window') as reveal:
        assert session.dispatch(dict(type='winRefresh', reveal=True, window='w', id='1'), channel)
        assert len(deferred) == 1
        gate.clear()
        deferred.pop()()
        reveal.assert_not_called()
    channel.send.reset_mock()
    gate.set()
    assert session.dispatch(dict(type='winFit', window='w', id='2'), channel)
    await asyncio.gather(*session.jobs)
    assert not gate.is_set()
    source.placement.resize.assert_not_called()
    channel.send.assert_not_called()
    denied(lambda: session.act_current(source, 4, {'kind': 'click'}))
    source.act.assert_not_called()

    # A text insertion must stop between code units, even after entering the worker.
    gate.set()
    src = scene.WindowSource.__new__(scene.WindowSource)
    src.__dict__.update(hwnd=1, ident=2, placement=None, closed=False, box=(0, 0, 10, 10))
    send = Mock(side_effect=lambda *a: gate.clear() or 1)
    with patch.object(scene, 'identity', return_value=2), patch.object(scene, 'bounds', return_value=src.box), \
         patch.object(controls, 'window_keyboard_target', return_value=1), patch.object(controls, 'user', NS(SendMessageTimeoutW=send)):
        denied(lambda: src.act({'kind': 'insert', 'text': 'two'}, gate.is_set))
    assert send.call_count == 1


async def extended():
    gate, desk = desktop()
    target = dict(name='V', bounds=(1000, 0, 800, 600), attached=True)
    fake = NS(claim=lambda *a: target, inventory=lambda *a: [{'mine': True}], release=Mock(), place_app=Mock())
    source = NS(snapshot=lambda: (NS(ndim=3, shape=(600, 800, 3)), 0, 0))
    session = ExtendedSession(desk, pool=fake, input_factory=Mock,
                              camera_factory=Mock(), frame_source_factory=lambda *a, **kw: source)
    try:
        _, _, session.camera, session.frame_source, session.input, _, _ = session._start_worker(
            fake, '', '2k', 15, False, Event(), {})
        session.active = True
        assert session.input.access_allowed()
        gate.clear()
        assert not session.input.access_allowed()
        assert session.check_input({'type': 'move'})
        await session.place_app('abc')
        fake.place_app.assert_not_called()
        denied(lambda: session._start_worker(fake, '', '2k', 15, False, Event(), {}))

        gate.set()
        key = 'b' * 20
        user = NS(IsZoomed=lambda _: False, SetWindowPos=Mock())
        wc = NS(user=user, windows=lambda: {key: (1, 2, 'app')}, identity=lambda _: 2, classname=lambda _: 'App')
        # Revoke during geometry calculation, after lookup but before moving the app.
        def work(*args):
            gate.clear()
            return target['bounds']
        with patch.multiple(pool, _OWNER_TO_NAME={'test': 'V'}, _scan_displays=lambda: (None, [target], None, set()),
                            _window_controls=lambda: wc, _configure_user32=lambda _: None,
                            _display_target=lambda: NS(physical_pixels=nullcontext),
                            _window_rect=lambda *a: (0, 0, 500, 300), _monitor_work_area=work):
            denied(lambda: pool.place_app('test', key, access_allowed=gate.is_set))
        user.SetWindowPos.assert_not_called()
    finally:
        await session.close()


def placement():
    gate, _ = desktop()
    user = NS(IsZoomed=lambda hwnd: gate.is_set(), ShowWindowAsync=Mock(side_effect=lambda *a: gate.clear()),
              SetWindowPos=Mock(), SetWindowPlacement=Mock())
    screen = dict(name='V', bounds=(1000, 0, 800, 600), independent=True, attached=True, primary=False)
    with patch.multiple(viewport, user=user, identity=lambda _: 2, _window_alive=lambda *a: True,
                        physical_pixels=nullcontext, displays=lambda: [screen], _reserved_extended_names=set,
                        monitor_work_area=lambda bounds: bounds, window_geometry=lambda _: (0, 0, 500, 300)), \
         patch.object(viewport.WindowPlacement, '_capture_restore_state', return_value={'placement': None}):
        win = viewport.WindowPlacement(1, 2, access_allowed=gate.is_set)
        try:
            denied(lambda: win.resize(600, 400))
        finally:
            win.close()
        assert (1, 2) not in viewport.WindowPlacement.claimed
    user.ShowWindowAsync.assert_called_once()
    user.SetWindowPos.assert_not_called()
    user.SetWindowPlacement.assert_not_called()


async def main():
    await app_open()
    await windows()
    await extended()
    placement()
    print('PASS app launch, queued window commands, text interruption, extended input and delayed placement')


if __name__ == '__main__':
    asyncio.run(main())
