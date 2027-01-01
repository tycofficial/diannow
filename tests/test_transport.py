import asyncio
from unittest import IsolatedAsyncioTestCase, TestCase

from engine.avc import RandomAccess, kinds, configured_idr
from engine.stream import Stream, is_idr


def section(*items):
    return b"".join((b"\0\0\1" if i%2 else b"\0\0\0\1")+item for i,item in enumerate(items))


def units(data):
    return [data[pos:end].rstrip(b"\0") for _,pos,end in kinds(data)]


class VideoRecovery(TestCase):
    def setUp(self):
        self.v = RandomAccess()
        self.sps, self.pps = b"\x67fmt", b"\x68config"
        self.nal = b"\x65slice"
        self.aud = b"\x09aud"
        self.seed = section(self.sps,self.pps,self.nal)
        self.assertEqual(self.v.normalize(self.seed),self.seed)

    def test_first_amf_configuration_survives_discarded_first_packet(self):
        primary = RandomAccess()
        backup = RandomAccess()
        backup.remember(section(b"\x67preview",b"\x68backup",self.nal))
        later = section(self.aud,self.nal)
        self.assertFalse(configured_idr(primary.normalize(later)))
        primary.remember(self.seed)  # stale IDR never reached the sender
        outgoing = primary.normalize(later)
        self.assertTrue(configured_idr(outgoing))
        self.assertEqual(units(outgoing),[self.aud,self.sps,self.pps,self.nal])
        self.assertNotIn(b'preview',outgoing)
        self.assertFalse(configured_idr(section(self.pps,self.sps,self.nal)))
        self.assertFalse(configured_idr(section(self.sps,self.pps,b"\x41delta")))
        primary.remember(section(b"\x67new",self.nal))
        self.assertFalse(configured_idr(primary.normalize(later)))

    def test_empty_and_delta_never_rewritten(self):
        for small in (b"",b"\0\0",b"\0\0\0\1",section(b"\x41delta")):
            self.assertFalse(is_idr(small))
            self.assertEqual(self.v.normalize(small),small)

    def test_join_midstream(self):
        for s in ((),(self.sps,),(self.pps,)):
            packet = self.v.normalize(section(self.aud,*s,self.nal,self.nal))
            self.assertTrue(is_idr(packet))
            self.assertEqual(units(packet),[self.aud,self.sps,self.pps,self.nal,self.nal])
            self.assertEqual(self.v.normalize(packet),packet)
        self.assertEqual(self.v.repeated,3)

    def test_never_reuse_other_format(self):
        changed = section(b"\x67other",self.nal)
        self.assertEqual(self.v.normalize(changed),changed)
        self.assertNotIn(self.pps,self.v.normalize(section(self.nal)))
        self.assertEqual(self.v.repeated,0)


class Preload(IsolatedAsyncioTestCase):
    """Use a stub worker to prove that warming up cannot begin capture."""
    async def asyncSetUp(self):
        self.stream = Stream(lambda:True,lambda _:None)
        self.calls = []
        self.proc = type("Process",(),{"returncode":None})()
        async def spawn():
            self.calls.append("import")
            self.stream.process = self.proc
            await asyncio.sleep(0)
        async def stop():
            self.stream.invalidate()
            self.stream.process = None
        self.stream._spawn = spawn
        self.stream._terminate = stop
        self.stream.push = lambda data:self.calls.append(data.get("op"))

    async def test_requires_verified_connection(self):
        await self.stream.preload(lambda:False,lifetime=0)
        self.assertEqual(self.calls,[])

    async def test_unused_worker_released(self):
        await self.stream.preload(lambda:True,lifetime=.01)
        self.assertFalse(self.stream.active)
        self.assertEqual(self.calls,["import"])

    async def test_permission_loss(self):
        calls = iter([True,False])
        await self.stream.preload(lambda:next(calls),lifetime=1.)
        self.assertFalse(self.stream.active)
        self.assertEqual(self.stream.accepted,0)

    async def test_active_worker_retained(self):
        task = asyncio.create_task(self.stream.preload(lambda:True,lifetime=.05))
        await asyncio.sleep(.005)
        self.stream.accepted = 1
        await task
        self.assertTrue(self.stream.active)
        self.assertEqual(self.calls,["import"])
        await self.stream.pause()


class FirstImage(IsolatedAsyncioTestCase):
    async def test_first_frame_deadline_requires_real_progress(self):
        stream = Stream(lambda:True,lambda _:None)
        stream.advance(0,b'bootstrap')
        stream.advance(0,b'native')
        stream.phase_at = 113.
        for word in (b'native',b'codec',b'unknown',b'capture'):
            stream.advance(0,word)
        self.assertEqual((stream.phase,stream.phase_at),('native',113.))
        stream.advance(0,b'capture-api')
        self.assertEqual(stream.phase,'capture-api')
        stream.generation = 4
        stream.pending[4] = asyncio.get_running_loop().create_future()
        stream.advance(4,b'target')
        stream.phase_at = 114.
        for ticket,word in ((4,b'target'),(4,b'prepare'),(0,b'ready'),(3,b'capture'),(4,b'native')):
            stream.advance(ticket,word)
        self.assertEqual((stream.phase,stream.phase_at),('target',114.))
        stream.advance(4,b'capture')
        self.assertEqual(stream.phase,'capture')
        stream.pending.pop(4).cancel()

    async def test_delayed_preload_does_not_exhaust_selection_budget(self):
        stream = Stream(lambda:True,lambda _:None)
        stream.phase = 'ready'
        stream.phase_at = 0.
        loop = asyncio.get_running_loop()
        wait = loop.create_future()
        loop.call_later(.02,wait.set_result,32)
        value = await stream._first(wait,loop.time()+2,True)
        self.assertEqual(value,32)

    async def test_deadline_bounded(self):
        stream = Stream(lambda:True,lambda _:None)
        loop = asyncio.get_running_loop()
        wait = loop.create_future()
        with self.assertRaises(TimeoutError):
            await stream._first(wait,loop.time()+.015,True)
        wait.cancel()

    async def test_revoke_on_worker_exit_cannot_select_again(self):
        from engine.layout import Target
        from engine.frames import Profile
        stream = Stream(lambda:True,lambda _:None)
        async def stop(**opts):
            stream.invalidate()
        calls = []
        async def start():
            calls.append('unexpected')
        stream._terminate = stop
        stream._spawn = start
        with self.assertRaises(PermissionError):
            await stream.select(Target("desktop"),Profile())
        self.assertEqual(calls,[])
        self.assertFalse(stream.pending)


class WarmSelection(IsolatedAsyncioTestCase):
    def setUp(self):
        from types import SimpleNamespace as Item
        from engine.frames import Profile
        self.granted = True
        self.stream = v = Stream(lambda:self.granted,lambda _:None)
        self.profile = Profile()
        self.commands = []
        v.process = Item(returncode=None)
        v.accepted = v.generation = 1
        v.push = lambda packet:self.commands.append(packet)
        async def spawn():
            v.process = Item(returncode=None)
        async def terminate(**options):
            v._discard()
            v.process = None
        v._spawn,v._terminate = spawn,terminate

    async def test_stalled_app_retried_at_most_once_with_exact_identity(self):
        from engine.layout import Target
        from types import SimpleNamespace as Item
        v = self.stream
        app = Item(hwnd=50,owner=37,kind="measured")
        async def stuck(wait,*args,**kw):
            self.assertTrue(kw["window"])
            raise TimeoutError()
        v._first = stuck
        with self.assertRaises(RuntimeError):
            await v.select(Target("window",app=app),self.profile)
        selected = [cmd for cmd in self.commands if cmd["op"]=="select"]
        self.assertEqual([(s["mode"],s["hwnd"],s["pid"]) for s in selected],[("window",50,37)]*2)
        self.assertEqual(v.restarts,1)
        self.assertFalse(v.active or v.pending or v.accepted)

    async def test_stalled_camera_never_reopens(self):
        from engine.layout import Target
        from engine.stream import WorkerExited
        for reason in (TimeoutError,WorkerExited):
            self.setUp()
            async def unavailable(wait,*args,**kw):
                raise reason()
            self.stream._first = unavailable
            with self.assertRaises(RuntimeError):
                await self.stream.select(Target("camera"),self.profile)
            self.assertEqual([x["op"] for x in self.commands].count("select"),1)
            self.assertFalse(self.stream.active or self.stream.pending)

    async def test_permission_withdrawn_during_dead_worker_cleanup(self):
        from engine.layout import Target
        from engine.stream import WorkerExited
        v = self.stream
        async def lost(*args,**kw):
            raise WorkerExited()
        async def stop(**kw):
            v._discard()
            v.process = None
            self.granted = False
        v._first,v._terminate = lost,stop
        with self.assertRaises(PermissionError):
            await v.select(Target("window"),self.profile)
        self.assertFalse(v.pending or v.active)
        self.assertEqual([x["op"] for x in self.commands].count("select"),1)

    async def test_negative_response_keeps_good_source(self):
        from engine.layout import Target
        from engine.link import NoFirstFrame
        async def empty(*args,**kw):
            raise NoFirstFrame("test")
        self.stream._first = empty
        with self.assertRaisesRegex(RuntimeError,"test"):
            await self.stream.select(Target("window"),self.profile)
        self.assertTrue(self.stream.active)
        self.assertEqual(self.stream.accepted,1)
        self.assertFalse(self.stream.pending or self.stream.restarts)


class WindowHandoff(IsolatedAsyncioTestCase):
    async def simulate(self, sizes, allowed=lambda:True):
        from engine.capture import open_capture
        from types import SimpleNamespace as NS
        target = NS(mode="window",app=True,panel=None,rect=lambda:NS(width=640,height=800))
        self.opened,self.ended = [],[]
        async def end():
            self.ended.append(True)
        def factory(selected,rate,permitted,method):
            self.assertIs(selected,target)
            self.assertEqual(method,"WGC")
            self.opened.append(method)
            pixels = NS(shape=next(sizes))
            box = NS(closed=False,latest=NS(pixels=pixels),serial=1,failure="")
            return NS(box=box,start=lambda:None,end=end)
        return await open_capture(target,60,allowed,factory=factory)

    async def test_stale_swapchain_reopens_same_window(self):
        capture = await self.simulate(iter([(600,900),(800,640)]))
        self.assertEqual(capture.box.latest.pixels.shape,(800,640))
        self.assertEqual((len(self.opened),len(self.ended)),(2,1))

    async def test_nonstandard_borders_cannot_loop(self):
        capture = await self.simulate(iter([(810,650),(810,650)]))
        self.assertEqual(capture.box.latest.pixels.shape,(810,650))
        self.assertEqual((len(self.opened),len(self.ended)),(2,1))

    async def test_no_retry_after_access_revoked(self):
        with self.assertRaises(PermissionError):
            await self.simulate(iter([(600,900)]),lambda:not self.ended)
        self.assertEqual((len(self.opened),len(self.ended)),(1,1))


class CodecEdges(IsolatedAsyncioTestCase):
    async def test_one_early_refresh_is_not_lost_on_static_source(self):
        import time
        import numpy as np
        from engine.frames import Latest
        from engine.video import Video
        source = Latest(60)
        video = Video(lambda:True,accelerated=False)
        try:
            self.assertTrue(source.publish(np.zeros((300,500,4),np.uint8)))
            video.switch(source,"window")
            first = await asyncio.wait_for(video.recv(),2)
            self.assertTrue(is_idr(bytes(first)))
            await asyncio.sleep(.07)
            video.request_key()
            for n in range(9):
                another = await asyncio.wait_for(video.recv(),1)
                if is_idr(bytes(another)):
                    break
            else:
                self.fail("coalesced refresh was lost")
            report = video.metrics()
            self.assertGreaterEqual(report['sourceAgeMs'],185)
            self.assertLess(report['sourceAgeMs'],800)
            self.assertEqual(source.serial,1)
            self.assertAlmostEqual(report['sourceAgeMs'],(time.perf_counter()-source.latest.born)*1000,delta=100)
        finally:
            video.stop()

    async def test_fragmented_control_reads(self):
        import os
        from engine.link import command_lines
        reader,writer = os.pipe()
        try:
            os.write(writer,b'one\ntw')
            async def finish():
                nonlocal writer
                await asyncio.sleep(.04)
                os.write(writer,b'o\nthree\n')
                os.close(writer)
                writer = -1
            task = asyncio.create_task(finish())
            self.assertEqual([part async for part in command_lines(reader)],[b'one',b'two',b'three'])
            await task
        finally:
            if writer!=-1:
                os.close(writer)
            os.close(reader)
