"""An authenticated viewer may pick a replacement app after a source disappears."""
import asyncio
import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from engine.link import payload
from engine.stream import Stream
from engine.worker import Pump
from engine.session import Session


class IdleWorker(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.permitted=True
        self.pipe=asyncio.StreamReader()
        self.proc=NS(returncode=None,stdin=None,stdout=self.pipe,wait=AsyncMock(return_value=0))
        self.s=s=Stream(lambda:self.permitted,Mock())
        s.process=self.proc
        s.generation=s.accepted=13
        s.push=Mock()
        s.consumer=asyncio.create_task(s._consume(s.process))
        self.task=s.consumer
        self.resend=AsyncMock()
        self.sender=NS(_retransmit=self.resend,_RTCRtpSender__rtp_history={4:"test"})
        s.bind(self.sender)

    async def asyncTearDown(self):
        self.s.stop()
        if self.s.shutdown:
            await self.s.shutdown
        self.task.cancel()
        await asyncio.gather(self.task,return_exceptions=True)

    async def begin(self, **kwargs):
        s=self.s
        s.invalidate()
        kwargs.setdefault("timeout",4.)
        job=asyncio.create_task(s.release_window(13,lambda:self.permitted,**kwargs))
        await asyncio.sleep(0)
        sequence=s.permission_generation
        s.push.assert_called_with(dict(op="releaseWindow",ticket=13,serial=sequence))
        return job,sequence

    def frame(self,ticket,value,kind=0x65):
        return payload(b"V",ticket,bytes([0,0,1,kind,value]),1,round(time.perf_counter()*90000))

    async def test_wait_for_matching_ack_drop_old_messages_and_reject_old_resend(self):
        s=self.s
        job,serial=await self.begin()
        self.pipe.feed_data(payload(b"I",12,b"",serial)+payload(b"I",13,b"",serial+1))
        await asyncio.sleep(.015)
        self.assertFalse(job.done())
        self.pipe.feed_data(payload(b"I",13,b"",serial))
        await job
        self.assertTrue(s.active and s.metrics()["workerIdle"])
        self.assertFalse(s.metrics()["videoActive"])
        self.assertFalse(self.sender._RTCRtpSender__rtp_history)
        await self.sender._retransmit(4)
        self.resend.assert_not_awaited()
        s.end_idle()
        s.generation=14
        current=s.pending[14]=asyncio.get_running_loop().create_future()
        self.pipe.feed_data(self.frame(13,1)+payload(b"X",13,dict(cause="closed"))+
                            payload(b"D",13,dict(w=8,h=9,at=0.))+payload(b"M",13,dict(stale=True))+
                            payload(b"R",13,dict(id=9,ok=True))+self.frame(14,2,0x41))
        await asyncio.sleep(.015)
        self.assertFalse(current.done())
        self.assertTrue(s.events.empty())
        self.assertFalse(s.data or s.bounds or s.accepted)
        s.fault.assert_not_called()
        self.pipe.feed_data(self.frame(14,3))
        await asyncio.wait_for(current,3.)
        self.assertEqual(s.accepted,14)
        self.pipe.feed_data(self.frame(13,4))
        self.assertEqual(bytes(await asyncio.wait_for(s.recv(),3))[-1],3)
        await asyncio.sleep(.01)
        self.assertTrue(s.events.empty())
        await self.sender._retransmit(5)
        self.resend.assert_awaited_once_with(5)
        self.permitted=False
        await self.sender._retransmit(6)
        self.resend.assert_awaited_once()

    async def test_unconfirmed_close_terminates(self):
        job,_=await self.begin(timeout=.035)
        await job
        self.assertFalse(self.s.active)
        self.proc.wait.assert_awaited()

    async def test_worker_exit_during_stop_does_not_wait_for_timeout(self):
        job,_=await self.begin(timeout=6.)
        self.pipe.feed_eof()
        await asyncio.wait_for(job,.8)
        self.assertFalse(self.s.active)

    async def test_revocation_before_ack_retires_process(self):
        job,serial=await self.begin()
        self.permitted=False
        self.s.invalidate()
        self.pipe.feed_data(payload(b"I",13,b"",serial))
        await job
        self.assertFalse(self.s.active)

    async def test_short_lifetime_does_not_leave_a_background_process(self):
        job,serial=await self.begin(lifetime=.08)
        self.pipe.feed_data(payload(b"I",13,b"",serial))
        await job
        self.assertTrue(self.s.active)
        await asyncio.wait_for(self.s.idle_job,.9)
        self.assertFalse(self.s.active)
        self.assertIsNone(self.s.idle_job)

    async def test_preload_deadline_cannot_terminate_a_new_lease(self):
        s=self.s
        s.process=None
        s.accepted=0
        begun=asyncio.Event()
        advance=asyncio.Event()
        async def spawn():
            s.process=self.proc
        async def previous_deadline(_):
            begun.set()
            await advance.wait()
        s._spawn=spawn
        with patch("engine.stream.asyncio.sleep",previous_deadline):
            old=asyncio.create_task(s.preload(lambda:True))
            await asyncio.wait_for(begun.wait(),3)
            s.permission_generation+=1
            advance.set()
            await old
        self.assertIs(s.process,self.proc)

    async def test_explicit_choice_required_after_window_invalidated(self):
        s=Session.__new__(Session)
        s.current=lambda:True
        s.host=NS(guard=NS(mode="control"),power=NS(parked=False))
        s.needs_selection=True
        s.target=None
        with self.assertRaisesRegex(RuntimeError,"原窗口"):
            await s.choose(dict(mode="resume"))

    async def test_actual_worker_release_waits_for_device_and_both_encoders(self):
        pump=Pump()
        pump.current=pump.wanted=13
        pump.selection=dict(mode="window")
        pump.media_timer=Mock()
        pump.target=object()
        gate=asyncio.Event()
        old=pump.input=NS(end=AsyncMock(side_effect=gate.wait))
        pump.video.codec.cached=object()
        from concurrent.futures import ThreadPoolExecutor
        pump.video.rescue_pool=ThreadPoolExecutor(1)
        pump.video.rescue.cached=object()
        try:
            with patch("engine.worker.emit") as emit:
                await pump.release_window(12,1)
                self.assertIs(pump.input,old)
                emit.assert_not_called()
                run=asyncio.create_task(pump.release_window(13,2))
                await asyncio.sleep(.03)
                self.assertFalse(run.done())
                emit.assert_not_called()
                gate.set()
                await run
                self.assertIsNone(pump.input)
                self.assertIsNone(pump.video.source)
                self.assertIsNone(pump.target)
                self.assertFalse(pump.current or pump.wanted)
                pump.media_timer.update.assert_called_once_with(False)
                self.assertIsNone(pump.video.codec.cached)
                self.assertIsNone(pump.video.rescue.cached)
                emit.assert_called_once_with(b"I",13,b"",2)
        finally:
            gate.set()
            pump.video.stop()
