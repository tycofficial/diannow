"""Real loopback connections. No operating-system networking changes."""
import asyncio
import contextlib
import time
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase, mock

from aiohttp import web
from aiohttp.test_utils import TestServer

from engine.host import Host
from engine.signal import Broker
from engine.windows import InteractivePriority, memory_sample


class Registration(IsolatedAsyncioTestCase):
    async def test_dead_upgrade_idle_registration_then_healthy(self):
        observed, events, delivered = [], [], []
        done, ready = asyncio.Event(),asyncio.Event()
        async def serve(request):
            observed.append(time.monotonic())
            if len(observed)==1:
                await done.wait()  # TCP accepted, never upgraded.
                return web.Response(status=503)
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            if len(observed)==2:
                # Small, unrelated packets cannot extend the deadline.
                with contextlib.suppress(ConnectionError):
                    while not done.is_set() and not ws.closed:
                        await ws.send_json({"type":"NOTICE"})
                        await asyncio.sleep(.04)
            else:
                await ws.send_json({"type":"OPEN"})
                await ws.send_json({"type":"OFFER"})
                async for _ in ws:
                    pass
            return ws

        def receive(packet,write):
            delivered.append(packet["type"])
            ready.set()

        exchange = SimpleNamespace(vault=SimpleNamespace(host="local",registration="fixture"),
            receive=receive,note=lambda ev,*why,**kw:events.append((ev,why,kw)))
        app = web.Application()
        app.router.add_get("/",serve)
        async with TestServer(app,host="127.0.0.1") as server:
            broker = Broker(exchange,str(server.make_url("/")).replace("http:","ws:"))
            broker.handshake_limit = .45
            broker.open_limit = .24
            broker.close_limit = .12
            task = asyncio.create_task(broker.run())
            try:
                await asyncio.wait_for(ready.wait(),8)
                await asyncio.sleep(.66)
                self.assertTrue(broker.live)
                self.assertEqual(len(observed),3)
                self.assertEqual(delivered,["OFFER"])
                self.assertEqual([d["phase"] for event,why,d in events if event=="signal-error"],
                                 ["handshake","registration"])
                self.assertEqual(sum(event=="registered" for event,_,_ in events),1)
            finally:
                done.set()
                task.cancel()
                await asyncio.gather(task,return_exceptions=True)
            self.assertFalse(broker.live)
            self.assertIsNone(broker.pipe)

    async def test_repeat_wake_is_coalesced_only_after_authorization(self):
        events = []
        power = SimpleNamespace(active=False,set=mock.Mock(return_value={"mode":"normal"}),
                                info=lambda:{"mode":"normal"})
        host = SimpleNamespace(power=power,energy=asyncio.Lock(),guard=SimpleNamespace(mode="control"),
                               last_power_change=None,sessions={},power_generation=0,
                               note=lambda *a:events.append(a))
        origin = SimpleNamespace(current=lambda:True)
        results = await asyncio.gather(*(Host.set_power(host,"normal",origin) for _ in range(12)))
        self.assertTrue(all(r=={"mode":"normal"} for r in results))
        self.assertEqual(power.set.call_count,1)
        host.guard.mode = "locked"
        with self.assertRaises(PermissionError):
            await Host.set_power(host,"normal",origin)
        host.guard.mode = "control"
        host.last_power_change -= 3
        await Host.set_power(host,"normal",origin)
        self.assertEqual(power.set.call_count,2)


class Resources(TestCase):
    def test_memory_sample_contains_counters_only(self):
        data = memory_sample()
        self.assertGreater(data["residentMB"],0)
        self.assertGreaterEqual(data["freeMB"],0)
        self.assertEqual(set(data),{"freeMB","loadPercent","pageFaults","residentMB"})
        self.assertTrue(all(isinstance(v,int) for v in data.values()))

    def test_failed_memory_preparation_is_nonfatal(self):
        priority = InteractivePriority.__new__(InteractivePriority)
        priority.handle,priority.read,priority.write = 1,lambda _:0x20,mock.Mock()
        with mock.patch("engine.windows.entry",side_effect=OSError):
            self.assertEqual(priority.prepare(),0)
        priority.write.assert_not_called()
