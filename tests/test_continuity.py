"""Deterministic capture, slow codec and recovery checks. Only generated pixels."""
import asyncio
import threading
import time
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import Mock

import av
import numpy as np

from engine.frames import Latest, SampleClock
from engine.link import payload
from engine.session import Session
from engine.stream import Stream, WorkerExited, is_idr
from engine.video import Video
from engine.worker import Pump, uniform_green


def pixels(value=33, w=96, h=54):
    image = np.full((h,w,4),value,dtype=np.uint8)
    image[:,:,3] = 255
    return image


class CaptureProgress(TestCase):
    def test_green_proof_is_only_a_boolean_for_the_selected_pixels(self):
        p=pixels(0,w=96,h=54)
        p[:,:,1]=135
        self.assertIs(uniform_green(p),True)
        p[6:18,9:24,0]=93
        self.assertIs(uniform_green(p),False)
        self.assertIs(uniform_green(pixels(255)),False)
        self.assertIsNone(uniform_green(pixels(55,w=1,h=1)))

    def test_push_source_delivers_last_change_without_another_callback(self):
        now = [1.]
        box = Latest(60,lambda:now[0])
        box.limit_until = 9.
        for n in range(4):
            now[0] += 1/15
            self.assertTrue(box.publish(pixels(10+n),n+1,retain=True))
        before = box.serial
        for n in range(7):
            now[0] += .002
            img = pixels(100+n)
            self.assertTrue(box.publish(img,n+10,retain=True))
            self.assertFalse(box.publish(img,n+10,retain=True))
            img[:] = 0
        self.assertEqual(box.serial,before)
        self.assertEqual(box.suppressed,13)
        now[0] += 1
        last = box.pick(before,0.,now[0])
        self.assertEqual(last.number,before+1)
        self.assertEqual(last.pixels[2,3,0],106)
        self.assertIsNone(box.deferred)
        self.assertFalse(last.pixels.flags.writeable)

    def test_deferred_copy_never_crosses_size_change_or_revocation(self):
        now = [1.]
        b = Latest(15,lambda:now[0])
        for n in range(3):
            now[0] += 1/15
            b.publish(pixels(n),n+1,retain=True)
        b.publish(pixels(7),51,retain=True)
        self.assertIsNotNone(b.deferred)
        b.publish(pixels(75,84),52,retain=True)
        self.assertIsNone(b.deferred)
        self.assertEqual(b.latest.pixels.shape[1],84)
        b.publish(pixels(90,84),53,retain=True)
        b.close('RuntimeError')
        b.close()
        self.assertIsNone(b.newest)
        self.assertEqual(b.failure,'RuntimeError')

    def test_second_capture_read_can_confirm_a_static_resize(self):
        now = [2.]
        b = Latest(60,lambda:now[0])
        b.publish(pixels())
        b.pick(0,0,0)
        self.assertIsNone(b.confirmation())
        now[0] = 3.
        b.unchanged()
        self.assertEqual(b.confirmation(),(96,54,3.))
        self.assertEqual(b.latest.series,1)
        b.publish(pixels(72,82))
        self.assertIsNone(b.confirmation())
        b.close()
        self.assertIsNone(b.confirmation())

    def test_flush_releases_a_sparse_frame_promptly_then_waits_for_real_motion(self):
        clock = SampleClock()
        clock.note(1.,60,1)
        clock.note(1.090,60,2)
        earliest,release = clock.bounds(1.091,60)
        self.assertTrue(1.090 < earliest < release <= 1.107)
        self.assertFalse(clock.note(release,60,2))
        start,deadline = clock.bounds(release,60)
        self.assertLess(start,1.180)
        self.assertGreater(deadline,1.200)
        clock.note(1.180,60,3)
        clock.note(1.197,60,4)
        self.assertFalse(clock.sparse)
        self.assertGreater(clock.bounds(1.197,60)[1],1.225)
        self.assertGreater(clock.bounds(1.197,60,busy=True)[0],1.259)

    def test_slow_source_flushes_pending_hardware_picture_once(self):
        c = SampleClock()
        c.note(10.,60,1)
        hold = c.bounds(10.,60)[1]
        self.assertLess(hold,10.040)
        c.note(hold,60,1)
        self.assertGreater(c.bounds(hold,60)[1],10.08)


class EncodingContinuity(IsolatedAsyncioTestCase):
    async def early_primary(self, *, shown=False, fresh=True, key=True):
        video=Video(lambda:True,accelerated=False)
        loop=asyncio.get_running_loop()
        hold=threading.Event()
        busy=threading.Event()
        src=Latest()
        primary=loop.create_future()
        packet=SimpleNamespace(pts=90000,is_keyframe=key)
        fallback=object()
        def preview(*args):
            busy.set()
            hold.wait(2)
            return fallback
        try:
            src.publish(pixels(168))
            video.switch(src,'window')
            video._preview=preview
            video.encoding=(primary,video.era)
            if shown:
                video.on_rescue=True
                video.rescue_count=1
                video.rescue_number=2
                video.rescue_born=src.latest.born-.015
                video.rescue_started=video.base+.1
            task=asyncio.create_task(video._cover_gap(loop,src,video.era))
            self.assertTrue(await asyncio.to_thread(busy.wait,1))
            video.primary_born=src.latest.born-(0 if fresh else .1)
            primary.set_result(packet)
            if shown and (not fresh or not key):
                # A late reference frame must not displace the preview.
                await asyncio.sleep(.022)
                hold.set()
                self.assertIs(await asyncio.wait_for(task,.5),fallback)
                self.assertTrue(video.on_rescue)
            else:
                # The software job has not produced anything yet.
                self.assertIsNone(await asyncio.wait_for(task,.46))
                self.assertEqual(video.on_rescue,shown)
                self.assertEqual(video.rescue_count,int(shown))
                self.assertEqual(video.rescue_frames,0)
                self.assertIs(await asyncio.wait_for(video.recv(),.55),packet)
                self.assertFalse(video.on_rescue)
                self.assertFalse(hold.is_set())
        finally:
            hold.set()
            video.stop()

    async def test_primary_finishes_while_first_preview_is_in_flight(self):
        await self.early_primary(key=False)

    async def test_fresh_primary_key_does_not_wait_for_another_preview(self):
        await self.early_primary(shown=True)

    async def test_stale_or_dependent_primary_must_not_preempt_preview(self):
        await self.early_primary(shown=True,fresh=False)
        await self.early_primary(shown=True,key=False)

    async def test_delayed_preview_yields_to_new_source_without_queueing(self):
        video = Video(lambda:True,accelerated=False)
        loop = asyncio.get_running_loop()
        gate = threading.Event()
        busy = threading.Event()
        old,new = Latest(),Latest()
        original = video._preview
        def stuck(*args):
            busy.set()
            gate.wait(4.)
            return original(*args)
        try:
            old.publish(pixels(11))
            video.switch(old,'window')
            video._preview = stuck
            first = asyncio.create_task(video._cover_gap(loop,old,video.era))
            self.assertTrue(await asyncio.to_thread(busy.wait,1.))
            new.publish(pixels(215))
            video.switch(new,'window')
            self.assertIsNone(await asyncio.wait_for(first,.48))
            for _ in range(3):
                self.assertIsNone(await asyncio.wait_for(video._cover_gap(loop,new,video.era),.36))
            self.assertFalse(gate.is_set())
            self.assertIsNotNone(video.preview_job)
            self.assertTrue((await asyncio.wait_for(video.recv(),1.)).is_keyframe)
            self.assertFalse(video.on_rescue)
            self.assertEqual(video.primary_born,new.latest.born)
            self.assertEqual(video.rescue_frames,0)
        finally:
            gate.set()
            video.stop()

    async def test_switch_unblocks_sender_still_waiting_on_previous_window(self):
        video = Video(lambda:True,accelerated=False)
        gate = threading.Event()
        busy = threading.Event()
        old,new = Latest(),Latest()
        original = video.codec.encode
        def stuck(*args):
            busy.set()
            gate.wait(4)
            return original(*args)
        try:
            old.publish(pixels(18))
            video.switch(old,"window")
            video.codec.encode = stuck
            first = asyncio.create_task(video.recv())
            self.assertTrue(await asyncio.to_thread(busy.wait,1.))
            new.publish(pixels(234))
            video.switch(new,"window")
            packet = await asyncio.wait_for(first,.72)
            self.assertTrue(packet.is_keyframe and video.on_rescue)
            data = video.sending_codec.headers.normalize(bytes(packet))
            picture = av.CodecContext.create("h264","r").decode(av.Packet(data))[0]
            self.assertGreater(picture.to_ndarray(format="gray").mean(),200)
            self.assertEqual(video.rescue_born,new.latest.born)
            self.assertFalse(gate.is_set())
        finally:
            gate.set()
            video.stop()

    async def test_idle_heartbeat_does_not_pay_for_a_software_encoder(self):
        video = Video(lambda:True,accelerated=False)
        source = Latest()
        source.publish(pixels(90))
        video.switch(source,"window")
        try:
            await asyncio.wait_for(video.recv(),2)
            video.clock.flush = 0
            video.clock.idle = 30
            video.clock.last = time.perf_counter()
            await asyncio.wait_for(video.recv(),1.5)
            self.assertFalse(video.on_rescue)
            self.assertIsNone(video.rescue_pool)
        finally:
            video.stop()

    async def test_blocked_encoder_displays_new_pixels_then_returns_on_idr(self):
        video = Video(lambda:True,accelerated=False)
        gate = threading.Event()
        primed = threading.Event()
        source = Latest()
        original = video.codec.encode
        def slow(*args):
            primed.set()
            gate.wait(7)
            return original(*args)
        decoder = av.CodecContext.create('h264','r')
        async def colour():
            packet = await asyncio.wait_for(video.recv(),3.5)
            encoded = video.sending_codec.headers.normalize(bytes(packet))
            pictures = decoder.decode(av.Packet(encoded))
            self.assertEqual(len(pictures),1)
            return pictures[0].to_ndarray(format="gray").mean(),is_idr(encoded)
        try:
            source.publish(pixels(18,1280,720))
            video.switch(source,"window")
            self.assertLess((await colour())[0],45)
            video.codec.encode = slow
            await asyncio.sleep(.03)
            source.publish(pixels(32,1280,720))
            job = asyncio.create_task(colour())
            self.assertTrue(await asyncio.to_thread(primed.wait,1.))
            await asyncio.sleep(.05)
            source.publish(pixels(223,1280,720))
            value,key = await job
            self.assertTrue(key and video.on_rescue)
            self.assertGreater(value,200)
            self.assertEqual(video.metrics()["frameWidth"],1280)
            self.assertEqual(video.metrics()["frameHeight"],720)
            source.publish(pixels(80,1280,720))
            middle,_ = await colour()
            self.assertTrue(60<middle<100)
            gate.set()
            source.publish(pixels(162,1280,720))
            value,key = await colour()
            self.assertTrue(key)
            self.assertFalse(video.on_rescue)
            self.assertTrue(140<value<180)
            self.assertEqual(video.metrics()["frameWidth"],1280)
        finally:
            gate.set()
            video.stop()

    async def test_skipping_a_generation_cannot_reuse_a_different_windows_codec(self):
        video = Video(lambda:True,accelerated=False)
        def change(value, same=False):
            source = Latest()
            source.publish(pixels(value))
            video.switch(source,"window",same_source=same)
        try:
            change(18)
            await asyncio.wait_for(video.recv(),2.)
            prior = video.codec.codec
            # Window B is refreshed before the hardware thread can open B.
            change(68)
            change(170,True)
            first = await asyncio.wait_for(video.recv(),2.)
            self.assertIsNot(prior,video.codec.codec)
            self.assertTrue(first.is_keyframe)
            retained = video.codec.codec
            encode = video.codec.encode
            late = SimpleNamespace(pts=-1,is_keyframe=True)
            def delayed(*args):
                video.codec.encode = encode
                encode(*args)
                video.codec.pending.appendleft(late)
            video.codec.encode = delayed
            change(224,True)
            packet = await asyncio.wait_for(video.recv(),2.)
            self.assertIsNot(packet,late)
            self.assertIs(retained,video.codec.codec)
            self.assertTrue(packet.is_keyframe)
            self.assertEqual(video.primary_born,video.source.latest.born)
        finally:
            video.stop()

    async def test_revoked_or_replaced_capture_never_returns_preview(self):
        grant = [True]
        video = Video(lambda:grant[0],accelerated=False)
        source = Latest()
        source.publish(pixels())
        video.switch(source,'window')
        loop = asyncio.get_running_loop()
        try:
            epoch = video.era
            grant[0] = False
            self.assertIsNone(await video._cover_gap(loop,source,epoch))
            grant[0] = True
            other = Latest()
            other.publish(pixels(255))
            video.switch(other,'window')
            self.assertIsNone(await video._cover_gap(loop,source,epoch))
            self.assertIsNone(video.rescue_pool)
            video.switch(other,'camera')
            self.assertIsNone(await video._cover_gap(loop,other,video.era))
        finally:
            video.stop()


class RecoverySignals(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.granted = True
        self.reader = asyncio.StreamReader()
        self.stream = s = Stream(lambda:self.granted,Mock())
        s.generation = s.accepted = 7
        s.process = SimpleNamespace(returncode=None,stdout=self.reader)
        s.push = Mock()
        self.job = asyncio.create_task(s._consume(s.process))

    async def asyncTearDown(self):
        self.stream.process = None
        self.job.cancel()
        await asyncio.gather(self.job,return_exceptions=True)

    def test_confirmation_budget_tracks_healthy_motion_only(self):
        motion = dict(sourceFps=11,sourceState="motion")
        self.assertEqual(Stream.dimension_budget(motion,.85),.42)
        self.assertEqual(Stream.dimension_budget(motion,.12),.12)
        for changes in (dict(sourceFps=0),dict(sourceState="still"),dict(localLimit=True),dict(encoderLagMs=200)):
            self.assertEqual(Stream.dimension_budget(motion|changes,.85),.85)

    async def test_pipe_eof_interrupts_resize_even_before_process_status_updates(self):
        s = self.stream
        job = asyncio.create_task(s.settled((832,520),time.perf_counter(),2.5))
        await asyncio.sleep(0)
        self.reader.feed_eof()
        self.assertFalse(await asyncio.wait_for(job,.45))
        self.assertEqual(s.closed_ticket,7)
        self.assertFalse(s.active)
        self.assertFalse(await s.renew())
        self.assertEqual(s.closed_reason,'pipe-closed')
        s.fault.assert_called_once_with("process")

    async def test_closed_pool_releases_resize_without_waiting_for_impossible_size(self):
        s = self.stream
        job = asyncio.create_task(s.settled((800,500),time.perf_counter(),2.5))
        await asyncio.sleep(0)
        self.reader.feed_data(payload(b'X',7,dict(cause="RuntimeError")))
        self.assertFalse(await asyncio.wait_for(job,.45))
        self.assertEqual(s.closed_ticket,7)
        self.assertFalse(await s.settled((800,500),time.perf_counter(),0.))
        waiter = asyncio.create_task(s.renew())
        await asyncio.sleep(0)
        self.reader.feed_data(payload(b'R',7,dict(id=1,ok=True)))
        self.assertTrue(await asyncio.wait_for(waiter,.45))
        self.assertEqual(s.closed_ticket,0)
        s.bounds = (7,800,500,time.perf_counter())
        self.assertTrue(await s.settled((800,500),0.,0.))

    async def test_buffered_pipe_hands_a_short_burst_to_a_ready_sender(self):
        s = self.stream
        def frame(index):
            return payload(b'V',7,bytes([0,0,0,1,0x41,index]),index,round(time.perf_counter()*90000))
        async def send():
            return [bytes(await s.recv())[-1] for _ in range(7)]
        sender=asyncio.create_task(send())
        await asyncio.sleep(0)
        self.reader.feed_data(b"".join(frame(i) for i in range(7)))
        self.assertEqual(await asyncio.wait_for(sender,.6),list(range(7)))
        self.assertEqual(s.dropped,0)
        self.assertEqual(s.key_requests,0)

    async def test_blocked_sender_still_has_a_bounded_queue(self):
        s = self.stream
        data = bytes([0,0,0,1,0x41,11])
        now = round(time.perf_counter()*90000)
        self.reader.feed_data(b"".join(payload(b'V',7,data,i,now) for i in range(7)))
        for _ in range(12):
            await asyncio.sleep(0)
        self.assertTrue(s.waiting_key)
        self.assertTrue(s.events.empty())
        self.assertEqual(s.dropped,7)
        self.assertGreater(s.key_requests,0)

    async def test_first_frame_disappears_during_switch(self):
        s = self.stream
        s.generation = 8
        s.pending[8] = asyncio.get_running_loop().create_future()
        self.reader.feed_data(payload(b'X',8,dict(cause="OSError")))
        with self.assertRaises(WorkerExited):
            await asyncio.wait_for(s.pending[8],.5)
        self.assertEqual(s.closed_reason,"OSError")
        s.fault.assert_not_called()

    async def test_only_matching_ticket_and_operation_can_refresh(self):
        s = self.stream
        job = asyncio.create_task(s.renew())
        await asyncio.sleep(0)
        self.reader.feed_data(payload(b'R',5,dict(id=1,ok=True)))
        self.reader.feed_data(payload(b'R',7,dict(id=3,ok=True)))
        await asyncio.sleep(.02)
        self.assertFalse(job.done())
        self.reader.feed_data(payload(b'R',7,dict(id=1,ok=True)))
        self.assertTrue(await asyncio.wait_for(job,.4))
        self.assertEqual(s.accepted,7)
        self.assertEqual(s.restarts,0)
        self.assertIsNone(s.renewal)

    async def test_withdrawal_cancels_a_refresh(self):
        job = asyncio.create_task(self.stream.renew())
        await asyncio.sleep(0)
        self.granted = False
        self.stream.invalidate()
        self.reader.feed_data(payload(b'R',7,dict(id=1,ok=True)))
        self.assertFalse(await asyncio.wait_for(job,.4))

    async def test_no_sensitive_reason_fields_in_worker_report(self):
        s = self.stream
        self.reader.feed_data(payload(b'X',7,dict(cause="private details here")))
        await asyncio.sleep(.02)
        self.assertEqual(s.evidence()["cause"],"closed")
        s.fault.assert_called_once_with("source")

    async def test_host_ready_is_not_a_presentation(self):
        s = Session.__new__(Session)
        s.video = self.stream
        s.can_send = lambda:True
        s.host = SimpleNamespace(note=Mock())
        s.recovery_receipt = 4,"stalled",10.,13.,7
        s.video.delivered = 13.2
        s.confirm_recovery(dict(age=1500,fps=4),14.)
        s.confirm_recovery(dict(age=150,fps=0),14.)
        s.host.note.assert_not_called()
        s.confirm_recovery(dict(age=120,fps=5),14.)
        s.host.note.assert_called_once_with("recover-shown","stalled",flow=0,serial=4,ms=4000,displayedMs=3880)
        self.assertIsNone(s.recovery_receipt)


class SessionPriority(TestCase):
    def test_media_timer_balanced_and_retryable(self):
        from engine.windows import MediaTimer
        rate = MediaTimer()
        rate.api = Mock()
        rate.api.timeBeginPeriod.side_effect = [0,97,0]
        rate.api.timeEndPeriod.side_effect = [0,97,0]
        for active in (False,True,True,False,False):
            rate.update(active)
        rate.api.timeBeginPeriod.assert_called_once_with(2)
        rate.api.timeEndPeriod.assert_called_once_with(2)
        self.assertFalse(rate.interval)
        for active in (True,True,True,False):
            rate.update(active)
        self.assertEqual(rate.api.timeBeginPeriod.call_count,2)
        self.assertEqual(rate.api.timeEndPeriod.call_count,1)
        rate.update(True)
        self.assertEqual(rate.interval,2)
        rate.update(False)
        self.assertEqual(rate.interval,2)
        rate.update(False)
        self.assertFalse(rate.interval)

    def test_park_hide_lock_and_depart_release_the_timer(self):
        from engine.host import Host
        s = SimpleNamespace(current=lambda:True,hidden=False,want_video=False,pending_park=None)
        host = SimpleNamespace(power=SimpleNamespace(parked=False),guard=SimpleNamespace(mode="control"),
                               sessions={1:s},priority=Mock(),media_timer=Mock())
        def expect(timing):
            Host.schedule_media(host)
            host.media_timer.update.assert_called_with(timing)
        expect(False)
        s.want_video = True
        expect(True)
        s.hidden = True
        expect(False)
        s.hidden = False
        s.pending_park = 2
        expect(False)
        s.pending_park = None
        host.guard.mode = "locked"
        expect(False)
        host.guard.mode = "control"
        host.power.parked = True
        expect(False)
        host.power.parked = False
        expect(True)
        host.sessions.clear()
        expect(False)

    def test_high_is_scoped_to_a_live_request(self):
        from engine.windows import InteractivePriority
        p = InteractivePriority.__new__(InteractivePriority)
        p.handle = 5
        current = [0x4000]
        p.read = lambda _h:current[0]
        calls = []
        def write(_h,next_class):
            calls.append(next_class)
            current[0] = next_class
            return True
        p.write = write
        p.live = False
        p.saved = None
        for flag in (False,True,True,False,False):
            p.update(flag)
        self.assertEqual(calls,[0x80,0x4000])
        p.update(True)
        current[0] = 0x20  # A local user overrode priority while connected.
        p.update(False)
        self.assertEqual(calls,[0x80,0x4000,0x80])
        self.assertEqual(current[0],0x20)

    def test_pcm_timestamp_is_invalid_when_silent_or_repriming(self):
        from engine.playout import Marks
        from engine.sound import Cushion, UNIT
        queue = Cushion(2)
        marks = Marks()
        queue.put(bytes(UNIT*2))
        queue.take(marks=marks)
        self.assertIsNone(marks.next)
        now = time.perf_counter()
        queue.take(marks=marks)
        self.assertTrue(now-.0201<=marks.next<=time.perf_counter()-.0199)
        marks.sender = SimpleNamespace(_RTCRtpSender__rtp_timestamp=10)
        marks.sent()
        self.assertTrue(marks.samples)
        queue.take(marks=marks)
        self.assertFalse(marks.samples)
        self.assertIsNone(marks.next)

    def test_clock_marks_reset_and_age_out(self):
        from engine.playout import Marks
        audio = Marks()
        video = Marks(.055,64)
        sender = SimpleNamespace(_RTCRtpSender__rtp_timestamp=23)
        audio.sender = video.sender = sender
        audio.next = 32.4
        audio.sent()
        for i,at in enumerate((31.8,32.1,32.1,32.11,32.3)):
            sender._RTCRtpSender__rtp_timestamp = 40+i
            video.next = at
            video.sent()
        self.assertEqual(video.relative_to(audio,32.6),
                         dict(audio=23,video=[[40,-600.0],[41,-300.0],[44,-100.0]]))
        self.assertIsNone(video.relative_to(audio,34.))
        video.reset()
        self.assertIsNone(video.relative_to(audio,32.6))
