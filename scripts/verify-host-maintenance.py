"""Exercise broker heartbeats during slow media shutdown without a live host."""

import asyncio
from pathlib import Path
import sys
import time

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


async def verify():
    service = Service.__new__(Service)
    service.rolling = False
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
    print('Broker heartbeats and offer deadlines survived deferred media cleanup.')
