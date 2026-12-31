"""Test session continuity at the host boundary with isolated services."""
import asyncio
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase

from engine.host import Host


class Maintenance(IsolatedAsyncioTestCase):
    async def test_disturbance_restarts_only_the_affected_loop(self):
        records = []
        stop = asyncio.Event()
        host = SimpleNamespace(halt=stop,note=lambda *a:records.append(a))
        trips = 0
        stable_started = 0
        stable_stopped = []
        regular = asyncio.Event()
        recovered = asyncio.Event()

        async def failing():
            nonlocal trips
            trips += 1
            if trips == 1:
                raise OSError()
            recovered.set()
            await stop.wait()

        async def established():
            nonlocal stable_started
            stable_started += 1
            regular.set()
            try:
                await stop.wait()
            finally:
                stable_stopped.append(stop.is_set())

        peer = asyncio.create_task(Host.maintain(host,"status",established))
        flaky = asyncio.create_task(Host.maintain(host,"broker",failing))
        try:
            await asyncio.wait_for(regular.wait(),1)
            await asyncio.wait_for(recovered.wait(),2)
            self.assertEqual((trips,stable_started,stable_stopped),(2,1,[]))
            self.assertEqual(records,[("broker-error","OSError")])
        finally:
            stop.set()
            await asyncio.gather(peer,flaky)
        self.assertEqual(stable_stopped,[True])

    async def test_deliberate_stop_cancels_backoff(self):
        stopped = asyncio.Event()
        entered = asyncio.Event()
        host = SimpleNamespace(halt=stopped,note=lambda *a:entered.set())
        calls = []
        async def abnormal_end():
            calls.append(True)
        task = asyncio.create_task(Host.maintain(host,"status",abnormal_end))
        await asyncio.wait_for(entered.wait(),1)
        stopped.set()
        await asyncio.wait_for(task,.3)
        self.assertEqual(calls,[True])
