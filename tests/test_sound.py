"""No endpoints are enumerated. Exercise routing and callback gates in memory."""
import asyncio
import threading
import time
import unittest
from fractions import Fraction

import av
from aiortc.mediastreams import MediaStreamError

from engine.sound import Audio,Cushion,UNIT


class Route:
    def __init__(self):
        self.active=set()

    def request(self,owner,flow):
        self.active.add((owner,flow))

    def release(self,owner,flow):
        self.active.discard((owner,flow))


class Port:
    def __init__(self,role,allowed):
        self.role,self.allowed=role,allowed
        self.data=Cushion(1)
        self.underruns=0
        self.running=False
        self.last_tick=time.monotonic()

    def open(self):
        self.running=True

    def close(self):
        self.running=False
        self.data.clear()


class Formats:
    def __init__(self):
        self.formats=iter([(48000,"stereo"),(44100,"mono"),(48000,"stereo")])

    async def recv(self):
        rate,layout=next(self.formats,(0,None))
        if not rate:
            raise MediaStreamError()
        frame=av.AudioFrame(format="s16",layout=layout,samples=rate//50)
        frame.planes[0].update(bytes(frame.planes[0].buffer_size))
        frame.sample_rate,frame.time_base=rate,Fraction(1,rate)
        return frame


class Sound(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.permission=True
        self.normal=False
        self.route=Route()
        self.sound=Audio(self.route,'unit',lambda:self.permission,Port,speaker_allowed=lambda:self.normal)

    async def asyncTearDown(self):
        await self.sound.close()
        self.assertFalse(self.route.active)

    async def test_windows_devices_share_one_non_loop_thread(self):
        calls = []
        loop_thread = threading.get_ident()
        class Tracked(Port):
            def open(self):
                calls.append((self.role,"open",threading.get_ident()))
                super().open()
            def close(self):
                calls.append((self.role,"close",threading.get_ident()))
                super().close()
        second = Audio(self.route,"other",lambda:self.permission,Tracked)
        self.sound.factory = Tracked
        try:
            await asyncio.gather(self.sound.set("desktop",True),second.set("mic",True))
            await asyncio.gather(self.sound.set("desktop",False),second.set("mic",False))
            await self.sound.set("mic",True)
            await self.sound.set("mic",False)
        finally:
            await second.close()
        self.assertEqual(len(calls),6)
        self.assertEqual(len({worker for _,_,worker in calls}),1)
        self.assertNotEqual(calls[0][2],loop_thread)
        self.assertFalse(self.route.active)

    async def test_other_desktop_survives_device_busy(self):
        await self.sound.set("desktop",True)
        ports=[]
        def factory(role,allowed):
            device=Port(role,allowed)
            if not ports:
                def busy():
                    raise OSError("temporary")
                device.open=busy
            ports.append(device)
            return device
        second=Audio(self.route,"second",lambda:self.permission,factory)
        try:
            await second.set("desktop",True)
            self.assertEqual(len(ports),2)
            self.assertIs(second.output,ports[1])
            self.assertTrue(self.sound.output.running and second.output.running)
            self.assertEqual(self.route.active,{("unit",0),("second",0)})
        finally:
            await second.close()
        self.assertTrue(self.sound.output.running)
        self.assertEqual(self.route.active,{("unit",0)})

    async def test_retry_permission_and_failure_cleanup(self):
        for role,error,attempts in (("desktop",PermissionError,1),("mic",OSError,1),
                                    ("speaker",OSError,1),("desktop",OSError,2)):
            ports=[]
            def factory(role,allowed):
                device=Port(role,allowed)
                def fail():
                    raise error()
                device.open=fail
                ports.append(device)
                return device
            self.normal=True
            self.sound.factory=factory
            with self.assertRaises(error):
                await self.sound.set(role,True)
            self.assertFalse(self.route.active)
            self.assertEqual(len(ports),attempts)

    async def test_retry_stops_on_revocation(self):
        opened=asyncio.Event()
        loop=asyncio.get_running_loop()
        ports=[]
        def factory(role,allowed):
            device=Port(role,allowed)
            def fail():
                loop.call_soon_threadsafe(opened.set)
                raise OSError()
            device.open=fail
            ports.append(device)
            return device
        self.sound.factory=factory
        job=asyncio.create_task(self.sound.set("desktop",True))
        await asyncio.wait_for(opened.wait(),3)
        self.permission=False
        with self.assertRaises((OSError,PermissionError)):
            await job
        self.assertEqual(len(ports),1)
        self.assertFalse(self.route.active)

    async def test_physical_opt_in(self):
        with self.assertRaises(PermissionError):
            await self.sound.set("speaker",True)
        self.normal=True
        await self.sound.set("speaker",True)
        device=self.sound.input
        self.assertTrue(device.allowed())
        await self.sound.set("mic",False)
        self.assertIs(device,self.sound.input)
        self.normal=False
        self.assertFalse(device.allowed())
        await self.sound.pause()
        self.assertFalse(device.running)
        self.assertIsNone(self.sound.input)

    async def test_does_not_reopen(self):
        await self.sound.set("mic",True)
        old=self.sound.input
        await self.sound.set("mic",False)
        await self.sound.set("mic",True,restart=old)
        self.assertIsNone(self.sound.input)
        self.normal=True
        await self.sound.set("speaker",True)
        self.sound.input.last_tick-=7
        await self.sound.inspect()
        self.assertIsNone(self.sound.input)

    async def test_revocation_and_release(self):
        await self.sound.set("mic",True)
        await self.sound.set("desktop",True)
        self.assertEqual(len(self.route.active),2)
        m,d=self.sound.input,self.sound.output
        self.permission=False
        self.assertFalse(m.allowed() or d.allowed())
        await self.sound.pause()
        self.assertFalse(self.route.active)
        self.assertFalse(m.running or d.running)
        with self.assertRaises(PermissionError):
            await self.sound.set("desktop",True)

    async def test_slightly_late_audio_stays_contiguous(self):
        await self.sound.set("desktop",True)
        ring = self.sound.output.data
        block = bytes([12,0])*(UNIT//2)
        ring.put(block)
        ring.take()
        asyncio.get_running_loop().call_later(.003,ring.put,block)
        received = await asyncio.wait_for(self.sound.recv(),1)
        self.assertEqual(bytes(received.planes[0])[:UNIT],block)
        self.assertEqual(ring.starved,0)

    async def test_no_frame_after_mid_wait_revocation(self):
        await self.sound.set("desktop",True)
        ring = self.sound.output.data
        ring.put(bytes(UNIT))
        ring.take()
        def revoke():
            self.permission=False
            ring.put(bytes([1])*UNIT)
        pending = asyncio.create_task(self.sound.recv())
        asyncio.get_running_loop().call_soon(revoke)
        await asyncio.sleep(.04)
        self.assertFalse(pending.done())
        await self.sound.close()
        with self.assertRaises(MediaStreamError):
            await asyncio.wait_for(pending,1)

    async def test_format_change(self):
        await self.sound.set("mic",True)
        await self.sound.consume(Formats())
        self.assertGreater(len(self.sound.input.data.content),2.8*UNIT)

    async def test_concurrent_close(self):
        await self.sound.set("desktop",True)
        await self.sound.set("mic",True)
        await asyncio.gather(self.sound.pause(),self.sound.close())
        self.assertFalse(self.route.active)
        self.assertIsNone(self.sound.input or self.sound.output)

    def test_discontinuities(self):
        # Two opposite full-scale channels expose interleaving and sign errors.
        pcm=(b"\xff\x7f\x00\x80")*(UNIT//4)
        q=Cushion(1)
        q.put(pcm)
        self.assertEqual(q.take(),pcm)
        gap=memoryview(q.take()).cast("h")
        self.assertEqual(tuple(gap[:2]),(32767,-32768))
        self.assertFalse(any(gap[192:]))
        self.assertLess(max(abs(a-b) for a,b in zip(gap,gap[2:])),360)
        q.put(pcm)
        recovered=memoryview(q.take()).cast("h")
        self.assertFalse(any(recovered[:2]))
        self.assertEqual(tuple(recovered[-2:]),(32767,-32768))
        self.assertLess(max(abs(a-b) for a,b in zip(recovered,recovered[2:])),360)

    def test_lost_opus_block_does_not_deplete_fifo(self):
        chunk = b"\x00\x20\x00\xe0"*(UNIT//4)
        period = UNIT//4
        q = Cushion(2)
        q.put(chunk,0)
        q.put(chunk,period)
        self.assertEqual(q.take(),chunk)
        q.put(chunk,3*period)
        self.assertEqual(q.take(),chunk)
        filler = q.take()
        self.assertEqual(filler[:4],chunk[-4:])
        self.assertFalse(any(filler[4*96:]))
        ramp = q.take()
        self.assertFalse(any(ramp[:4]))
        self.assertEqual(ramp[4*96:],chunk[4*96:])
        self.assertEqual((q.gaps,q.missing,q.starved,q.skipped),(1,period,0,0))
        self.assertFalse(q.priming)
        q.clear()
        self.assertIsNone(q.expected)

    def test_large_discontinuity_never_fills_seconds_of_audio(self):
        q = Cushion(1)
        block = b"\1"*UNIT
        q.put(block,0)
        self.assertEqual(q.take(),block)
        q.put(block,48000*4000)
        self.assertEqual(q.take(),block)
        self.assertEqual(q.missing,0)
