"""Exercise broker heartbeats during slow media shutdown without a live host."""

import asyncio
from pathlib import Path
import sys
import time
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent / 'paired-wifi'))
from host import Service


class Socket:
    closed = False

    def __init__(self):
        self.sent = asyncio.Queue()

    async def send_json(self, message):
        self.sent.put_nowait(message)

    async def next_heartbeat(self):
        assert await asyncio.wait_for(self.sent.get(), 1) == {'type': 'HEARTBEAT'}


class DeferredClose:
    peer = object()
    sessions = ()

    def __init__(self):
        self.entered = asyncio.Event()
        self.finish = asyncio.Event()
        self.calls = 0
        self.capture_job = None
        self.media_devices = SimpleNamespace(open_tasks=set(), cleanup_tasks=set())
        self.display_switch = SimpleNamespace(pending=None)

    async def close(self):
        self.calls += 1
        self.entered.set()
        await self.finish.wait()
        self.peer = None


class BrokenDesktop:
    closed = True

    async def close(self):
        raise OSError('synthetic device shutdown failure')


class Timer:
    released = False

    def __exit__(self, *_):
        self.released = True


async def verify_teardown_does_not_block_offer():
    class AnsweringDesktop(DeferredClose):
        closed = False

        async def answer(self, offer, session_id, accessory_device=None):
            assert session_id == 'new-viewer'
            assert offer['preferences'] == {'quality':'1440', 'fps':120, 'fixedProfile':True}
            return {'type':'answer', 'sdp':'v=0\r\n'}

    service = Service.__new__(Service)
    service.agent = desktop = AnsweringDesktop()
    service.clock = None
    service.gate = asyncio.Lock()
    service.direct_warm = service.warm = None
    service.relay_last_used = 0
    service.prime_direct_soon = lambda: None
    service.native = SimpleNamespace(desktop_ice_servers=lambda _: ())
    service.status = lambda **_: None
    desktop.finish.set()
    unfinished = asyncio.get_running_loop().create_future()
    operations = (
        (desktop, 'sessions', [SimpleNamespace(closed=True)]),
        (desktop, 'capture_job', unfinished),
        (desktop.display_switch, 'pending', {'task':unfinished}),
        (desktop.media_devices, 'open_tasks', {unfinished}),
        (desktop.media_devices, 'cleanup_tasks', {unfinished}),
    )
    for owner, name, work in operations:
        original = getattr(owner, name)
        setattr(owner, name, work)
        service.last_used = time.monotonic() - 100
        await service.clean_idle_media()
        assert desktop.calls == 0 and service.agent is desktop and not service.gate.locked(), name
        reply = await service.create_answer('new-viewer', {'sdp':'v=0\r\n'})
        assert reply['type'] == 'answer'
        setattr(owner, name, original)
    unfinished.cancel()
    service.last_used = time.monotonic() - 100
    await service.clean_idle_media()
    assert desktop.calls == 1 and service.agent is None and not service.gate.locked()


async def verify_workspace_startup():
    service = Service.__new__(Service)
    service.agent, service.gate, service.state = None, asyncio.Lock(), object()
    service.diag = lambda *args, **kwargs: None  # Keep the mock state out of filesystem diagnostics.
    reports = []
    service.status = lambda workspaceStartup: reports.append(workspaceStartup)
    with patch('display_workspace.restore_configured_workspace',return_value={'state':'ready','refresh':60}) as restore, \
         patch('display_workspace.ensure_workspace_refresh',return_value={'state':'upgraded','refresh':120}) as promote:
        await service.prepare_workspace()
        promote.assert_called_once_with(service.state,apply=True)
        assert reports[-1]['refresh']==120 and not service.gate.locked()
        promote.reset_mock()
        service.agent=object()
        await service.prepare_workspace()
        service.agent=None
        async with service.gate:
            await service.prepare_workspace()
        restore.return_value={'state':'ready','refresh':120}
        await service.prepare_workspace()
        promote.assert_not_called()
        restore.return_value={'state':'restored','refresh':60}
        promote.side_effect=RuntimeError('Driver rejected change')
        await service.prepare_workspace()
        assert reports[-1]=={'state':'restored','refresh':60,'refreshError':'RuntimeError'}
        service.quiet_power = SimpleNamespace(is_quiet=True)
        promote.reset_mock()
        restore.reset_mock()
        assert service.schedule_workspace_check() is None
        restore.assert_not_called()
        await service.prepare_workspace()
        promote.assert_not_called()
        assert not service.gate.locked()


async def verify_sleep_during_media_import():
    service = Service.__new__(Service)
    loop = asyncio.get_running_loop()
    shared = service.warming = loop.create_future()
    first = asyncio.create_task(service._media_module())
    service.media_tasks = {first}
    service.direct_job = asyncio.create_task(service._media_module())
    await asyncio.sleep(0)
    await service._enter_standby({'mode': 'light_sleep'})
    assert first.cancelled() and not shared.done()
    module = object()
    shared.set_result(module)
    assert await service._media_module() is module
    broken = service.warming = loop.create_future()
    broken.cancel()
    with patch('host.asyncio.to_thread', return_value=module) as load:
        a, b = await asyncio.gather(service._media_module(), service._media_module())
        assert a is b is module and load.call_count == 1


async def verify():
    await verify_sleep_during_media_import()
    await verify_workspace_startup()
    await verify_teardown_does_not_block_offer()
    service = Service.__new__(Service)
    service.rolling = False
    service.stats = {}
    service.heartbeat_interval = .01
    service.desktop_gate_timeout = .03
    service.media_cleanup_task = None
    service.gate = asyncio.Lock()
    service.direct_warm = warm = DeferredClose()
    service.warm = None
    service.agent = desktop = DeferredClose()
    service.clock = None
    service.direct_last_used = service.relay_last_used = service.last_used = time.monotonic() - 100
    service.prime_direct_soon = lambda: None
    announcements = []
    service.status = lambda: announcements.append(time.monotonic())
    socket = Socket()
    heartbeat = asyncio.create_task(service.maintain(socket))
    try:
        await asyncio.wait_for(warm.entered.wait(), 1)
        cleanup = service.media_cleanup_task
        await socket.next_heartbeat()
        await socket.next_heartbeat()
        assert cleanup is service.media_cleanup_task and warm.calls == 1

        # Replacing the broker socket must leave exactly one owned cleanup.
        heartbeat.cancel()
        await asyncio.gather(heartbeat, return_exceptions=True)
        socket = Socket()
        heartbeat = asyncio.create_task(service.maintain(socket))
        await socket.next_heartbeat()
        assert cleanup is service.media_cleanup_task and not cleanup.done()
        warm.finish.set()
        await asyncio.wait_for(desktop.entered.wait(), 1)
        assert service.gate.locked()

        # Even with the device gate locked, send heartbeats and bound offers.
        while not socket.sent.empty():
            socket.sent.get_nowait()
        prior_announcements = len(announcements)
        offer = asyncio.create_task(service.create_answer('synthetic', {}))
        done, _ = await asyncio.wait({offer}, timeout=.5)
        assert offer in done, 'An offer waited beyond the gate deadline'
        try:
            await offer
        except TimeoutError:
            pass
        else:
            raise AssertionError('A new offer entered the locked media gate')
        await socket.next_heartbeat()
        await socket.next_heartbeat()
        await socket.next_heartbeat()
        assert len(announcements) > prior_announcements
        assert desktop.calls == 1 and service.gate.locked()
        desktop.finish.set()
        await asyncio.wait_for(cleanup, 1)
        assert service.agent is None and not service.gate.locked()

        # An interrupted native teardown would otherwise let a later offer
        # negotiate against a DesktopAgent whose capture is already closed.
        service.native = object()
        service.agent = BrokenDesktop()
        service.clock = timer = Timer()
        try:
            await service.create_answer('synthetic', {})
        except OSError:
            pass
        else:
            raise AssertionError('A closed desktop was reused')
        assert service.agent is None and service.clock is None
        assert timer.released and not service.gate.locked()
    finally:
        heartbeat.cancel()
        await asyncio.gather(heartbeat, return_exceptions=True)
        if service.media_cleanup_task is not None:
            service.media_cleanup_task.cancel()
            await asyncio.gather(service.media_cleanup_task, return_exceptions=True)


if __name__ == '__main__':
    asyncio.run(verify())
    print('Broker heartbeats, offer deadlines and new negotiation survived deferred media cleanup.')
