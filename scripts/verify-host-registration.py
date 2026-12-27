"""Exercise the host registration deadline with a local WebSocket broker."""
import asyncio
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import aiohttp
from aiohttp import web

sys.path.insert(0, str(Path(__file__).resolve().parent / 'paired-wifi'))
import host
from host import registered_socket


async def verify():
    closed=asyncio.Event()
    async def register(request):
        socket=web.WebSocketResponse()
        await socket.prepare(request)
        mode=request.query.get('mode')
        if mode=='stall':
            await socket.receive()
            closed.set()
        else:
            await socket.send_json({'type':'ID-TAKEN' if mode=='taken' else 'OPEN'})
            async for _ in socket:
                pass
        return socket

    app=web.Application()
    app.router.add_get('/peer', register)
    runner=web.AppRunner(app)
    await runner.setup()
    try:
        site=web.TCPSite(runner,'127.0.0.1',0)
        await site.start()
        endpoint='http://127.0.0.1:'+str(runner.addresses[0][1])+'/peer'
        async with aiohttp.ClientSession(trust_env=False) as client:
            began=time.monotonic()
            try:
                async with registered_socket(client,endpoint,{'mode':'stall'},registration_seconds=.2):
                    raise AssertionError('Missing registration was accepted')
            except asyncio.TimeoutError:
                pass
            await asyncio.wait_for(closed.wait(),1)
            assert time.monotonic()-began<1.5
            try:
                async with registered_socket(client,endpoint,{'mode':'taken'}):
                    raise AssertionError('Rejected name was accepted')
            except ValueError:
                pass
            async with registered_socket(client,endpoint,{'mode':'ok'}) as socket:
                assert not socket.closed
            assert socket.closed
        print('Stalled and rejected registrations closed cleanly; next broker connection registered.')
    finally:
        await runner.cleanup()


async def verify_startup_primes_once(rolling):
    # Pending native import, slow display check, and ICE gathering must not delay registration.
    # Reconnecting to the broker must not duplicate an in-flight display check or startup warm peer.
    native_ready = asyncio.Event()
    workspace_started = asyncio.Event()
    workspace_ready = asyncio.Event()
    imports = []
    registrations = []
    startup_primes = []
    restored = []
    second_registration = asyncio.Event()
    service = host.Service.__new__(host.Service)
    service.host = 'test-host'
    service.token = 'test-token'
    service.state = Path('state')
    service.rolling = rolling
    service.rolling_slot = 70
    service.drained = False
    service.workspace_task = None
    service.stats = {}
    service.status = lambda **kw: None

    async def fake_native_load(fn, module):
        assert fn is host.importlib.import_module and module == 'rtc_agent'
        imports.append(module)
        await native_ready.wait()

    async def fake_workspace():
        restored.append(len(registrations))
        workspace_started.set()
        await workspace_ready.wait()

    def prime_direct():
        assert service.warming is not None
        assert not service.warming.done(), 'Startup must schedule warming rather than wait for native work'
        startup_primes.append(len(registrations))

    class Socket:
        closed = False
        close_code = None

        def exception(self):
            return None

        def __aiter__(self):
            return self

        async def __anext__(self):
            if len(registrations) == 1:
                raise StopAsyncIteration
            await asyncio.Future()

    @asynccontextmanager
    async def fake_registered_socket(_http, _endpoint, params, _timeout):
        registrations.append(params['id'])
        if len(registrations) == 2:
            second_registration.set()
        yield Socket()

    async def fake_maintain(_socket):
        await asyncio.Future()

    service.prepare_workspace = fake_workspace
    service.prime_direct_soon = prime_direct
    service.maintain = fake_maintain
    with patch.object(host, 'registered_socket', fake_registered_socket), \
         patch.object(host.asyncio, 'to_thread', fake_native_load):
        running = asyncio.create_task(service.run())
        try:
            await asyncio.wait_for(second_registration.wait(), 2)
            address = 'test-host-media70' if rolling else 'test-host'
            assert registrations == [address, address]
            assert imports == ['rtc_agent']
            if rolling:
                assert restored == []
                assert service.workspace_task is None
                assert startup_primes == []
            else:
                await asyncio.wait_for(workspace_started.wait(), 2)
                assert not workspace_ready.is_set(), 'Slow display check must not block broker registration'
                assert service.workspace_task is not None and not service.workspace_task.done()
                assert len(restored) == 1, 'Reconnect must not duplicate an in-flight workspace check'
                assert startup_primes == [1]
        finally:
            workspace_ready.set()
            native_ready.set()
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)
            if service.workspace_task:
                await asyncio.gather(service.workspace_task, return_exceptions=True)
            if service.warming:
                await service.warming


async def verify_reconnect_rechecks_workspace():
    # After a sleep/wake broker drop, the primary host rechecks its configured
    # independent 4K workspace automatically so windows do not fall back to primary.
    native_ready = asyncio.Event()
    registrations = []
    workspace_checks = []
    rechecked = asyncio.Event()
    service = host.Service.__new__(host.Service)
    service.host = 'test-host'
    service.token = 'test-token'
    service.state = Path('state')
    service.rolling = False
    service.rolling_slot = 70
    service.drained = False
    service.workspace_task = None
    service.stats = {}
    service.status = lambda **kw: None

    async def fake_native_load(fn, module):
        await native_ready.wait()

    async def fake_workspace():
        workspace_checks.append(len(registrations))
        if len(workspace_checks) >= 2:
            rechecked.set()

    class Socket:
        closed = False
        close_code = None

        def exception(self):
            return None

        def __aiter__(self):
            return self

        async def __anext__(self):
            if len(registrations) == 1:
                raise StopAsyncIteration
            await asyncio.Future()

    @asynccontextmanager
    async def fake_registered_socket(_http, _endpoint, params, _timeout):
        registrations.append(params['id'])
        yield Socket()

    async def fake_maintain(_socket):
        await asyncio.Future()

    service.prepare_workspace = fake_workspace
    service.prime_direct_soon = lambda: None
    service.maintain = fake_maintain
    with patch.object(host, 'registered_socket', fake_registered_socket), \
         patch.object(host.asyncio, 'to_thread', fake_native_load):
        running = asyncio.create_task(service.run())
        try:
            await asyncio.wait_for(rechecked.wait(), 2)
            assert len(workspace_checks) == 2 and workspace_checks[0] in (0, 1) and workspace_checks[1] == 2
        finally:
            native_ready.set()
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)
            if service.workspace_task:
                await asyncio.gather(service.workspace_task, return_exceptions=True)
            if service.warming:
                await service.warming


async def verify_late_heartbeat():
    # Reproduce a 35 s scheduling stall on a 5 s keepalive. Only a real
    # suspend or a dead transport should cost the client its registration.
    async def run(clocks, write_error=False):
        service = host.Service.__new__(host.Service)
        service.rolling = False
        service.stats = {}
        service.heartbeat_interval = 5
        service.rolling_can_retire = lambda: False
        service.status = lambda **kw: None
        service.media_cleanup_task = asyncio.get_running_loop().create_future()
        events = []
        service.schedule_workspace_check = lambda: events.append('workspace')

        class Broker:
            closed = False
            async def send_json(self, value):
                events.append(value['type'])
                if write_error:
                    raise OSError('lost socket')
                self.closed = True  # end the test after one successful heartbeat
            async def close(self):
                events.append('close')
                self.closed = True

        now = [100.0]
        async def delayed(_seconds):
            now[0] += 35
        clock = SimpleNamespace(monotonic=lambda: now[0])
        with patch.object(host, 'time', clock), patch.object(host.asyncio, 'sleep', delayed), \
                patch.object(host, 'awake_seconds', side_effect=clocks):
            await service.maintain(Broker())
        return events

    assert await run([10, 45]) == ['HEARTBEAT']
    assert await run([10, 45], write_error=True) == ['HEARTBEAT', 'close']
    assert await run([10, 15]) == ['workspace', 'close']
    assert await run([None, None]) == ['workspace', 'close']
    assert await run([10, 9]) == ['workspace', 'close']


async def verify_wake_and_proxy_recovery():
    # Sleep/wake must close a stale pre-sleep socket immediately and recheck workspace,
    # and a direct broker timeout must alternate to the local proxy fallback.
    service = host.Service.__new__(host.Service)
    service.rolling = False
    service.drained = False
    service.heartbeat_interval = .01
    service.stats = {'workspaceStartup': {'state': 'unavailable', 'error': 'WorkspaceModeUnsupported'}}
    checks = []
    service.schedule_workspace_check = lambda: checks.append('workspace')
    service.rolling_can_retire = lambda: False

    class WakeSocket:
        def __init__(self):
            self.closed = False
            self.sent = []
        async def send_json(self, value):
            self.sent.append(value)
        async def close(self):
            self.closed = True

    ws = WakeSocket()
    now = [100.0]
    async def jump_sleep(_seconds):
        now[0] = 125.0
    fake_time = SimpleNamespace(monotonic=lambda: now[0], time=time.time)
    with patch.object(host, 'time', fake_time), patch.object(host.asyncio, 'sleep', jump_sleep):
        await service.maintain(ws)
    assert ws.closed and checks == ['workspace'] and ws.sent == [], 'Wake jump must close stale socket without waiting for heartbeat timeout'

    # Test proxy fallback alternation on direct TimeoutError.
    service2 = host.Service.__new__(host.Service)
    service2.host = 'test-host'
    service2.token = 'test-token'
    service2.rolling = True
    service2.rolling_slot = 70
    service2.drained = False
    service2.stats = {}
    service2.status = lambda **kw: service2.stats.update(kw)
    native_ready = asyncio.Event()
    proxies_seen = []
    connected = asyncio.Event()

    async def fake_native_load(fn, module):
        await native_ready.wait()

    @asynccontextmanager
    async def fake_socket(client, _endpoint, _params, _timeout):
        proxy = getattr(client, '_diannow_broker_proxy', None)
        proxies_seen.append(proxy)
        if len(proxies_seen) == 1:
            raise asyncio.TimeoutError()
        connected.set()
        class Live:
            closed = False
            close_code = None
            def exception(self): return None
            def __aiter__(self): return self
            async def __anext__(self): await asyncio.Future()
        yield Live()

    async def fake_maintain(_ws):
        await asyncio.Future()

    service2.maintain = fake_maintain
    with patch.object(host, 'registered_socket', fake_socket), \
         patch.object(host, '_local_broker_proxy', new=AsyncMock(return_value='http://127.0.0.1:7890')), \
         patch.object(host.asyncio, 'to_thread', fake_native_load):
        task = asyncio.create_task(service2.run())
        try:
            await asyncio.wait_for(connected.wait(), 3)
            assert proxies_seen == [None, 'http://127.0.0.1:7890']
            assert service2.stats.get('lastBrokerRoute') == 'desktop-proxy'
            assert service2.stats.get('lastTransportError') is None
        finally:
            native_ready.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if service2.warming:
                await service2.warming


async def main():
    await verify()
    await verify_startup_primes_once(rolling=False)
    await verify_startup_primes_once(rolling=True)
    await verify_reconnect_rechecks_workspace()
    await verify_late_heartbeat()
    await verify_wake_and_proxy_recovery()
    print('Primary starts one direct warm peer after registration without waiting for native import. Rolling host and reconnect skip startup warming. Wake reset and proxy fallback verified.')


if __name__=='__main__':
    asyncio.run(main())
