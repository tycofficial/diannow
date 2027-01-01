"""Late scheduler callbacks must not be mistaken for a failed media worker."""
import asyncio
import time
from types import SimpleNamespace as State
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock

from engine.layout import Target
from engine.link import payload
from engine.session import Session
from engine.stream import Stream


class Playback(IsolatedAsyncioTestCase):
    async def test_independent_playout_in_one_peer(self):
        from engine.ice import peer
        from engine.sound import Audio
        video = Stream(lambda:False,Mock())
        audio = Audio(None,None,lambda:False)
        pc = peer(video,audio)
        try:
            offer = await pc.createOffer()
            media = [row[7:].split() for row in offer.sdp.splitlines() if row.startswith("a=msid:")]
            self.assertEqual(len(media),2)
            self.assertEqual({m[1] for m in media},{audio.id,video.id})
            self.assertNotEqual(media[0][0],media[1][0])
            self.assertIn("a=group:BUNDLE 0 1",offer.sdp)
            self.assertFalse(video.active or audio.output or audio.input)
        finally:
            await pc.close()
            await audio.close()
            video.stop()
            await video.shutdown


class QueueAge(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.v = Stream(lambda:True,Mock())
        self.v.accepted = self.v.generation = 7
        self.v.push = Mock()
        self.reader = asyncio.StreamReader()
        self.v.process = State(returncode=None,stdout=self.reader)
        self.task = asyncio.create_task(self.v._consume(self.v.process))

    async def asyncTearDown(self):
        self.v.process = None
        self.task.cancel()
        await asyncio.gather(self.task,return_exceptions=True)

    def frame(self, data, age=0):
        clock = round((time.perf_counter()-age)*90000)
        self.reader.feed_data(payload(b"V",7,b"\0\0\1"+data,1,clock))

    async def test_delayed_pipe_never_replays_stale_or_dependent_frames(self):
        self.frame(b"\x65before")
        first = await asyncio.wait_for(self.v.recv(),1)
        self.frame(b"\x65stale",5)
        self.frame(b"\x41needs-old-idr")
        self.frame(b"\x65current")
        second = await asyncio.wait_for(self.v.recv(),1)
        self.assertTrue(bytes(second).endswith(b"current"))
        self.assertGreater(second.pts,first.pts)
        self.assertGreaterEqual(self.v.dropped,2)
        self.assertFalse(self.v.waiting_key)

    async def test_age_checked_again_when_rtp_sender_resumes(self):
        tick = round((time.perf_counter()-1.2)*90000)
        self.v.events.put_nowait((7,tick,b"\0\0\1\x41expired"))
        result = asyncio.create_task(self.v.recv())
        try:
            await asyncio.sleep(.01)
            self.assertFalse(result.done())
            self.v.push.assert_any_call(dict(op="key"))
            self.frame(b"\x41dependent")
            self.frame(b"\x65fresh")
            self.assertTrue(bytes(await asyncio.wait_for(result,.8)).endswith(b"fresh"))
        finally:
            result.cancel()
            await asyncio.gather(result,return_exceptions=True)

    async def test_revoked_stale_handoff_never_requests_another_picture(self):
        self.v.accepted = 6
        self.v.pending[7] = ready = asyncio.get_running_loop().create_future()
        self.v.allowed = lambda:False
        self.frame(b"\x65old",.85)
        with self.assertRaises(PermissionError):
            await asyncio.wait_for(ready,.6)
        self.v.push.assert_not_called()
        self.assertTrue(self.v.events.empty())

    async def test_pending_handoff_waits_for_a_fresh_independent_frame(self):
        self.v.accepted = 6
        self.v.pending[7] = ready = asyncio.get_running_loop().create_future()
        self.frame(b"\x65old",.85)
        self.frame(b"\x41needs-old-idr")
        await asyncio.sleep(.01)
        self.assertEqual(self.v.accepted,6)
        self.assertFalse(ready.done())
        self.v.push.assert_any_call(dict(op="key"))
        self.frame(b"\x65now")
        await asyncio.wait_for(ready,.8)
        self.assertEqual(self.v.accepted,7)
        self.assertTrue(bytes(await asyncio.wait_for(self.v.recv(),.8)).endswith(b"now"))

    async def test_busy_pipe_requests_relief_only_once_per_burst(self):
        self.v.delivered = time.monotonic()
        for _ in range(3):
            self.frame(b"\x41old",.4)
        self.frame(b"\x65recovery",.45)
        self.assertTrue(bytes(await asyncio.wait_for(self.v.recv(),1)).endswith(b"recovery"))
        sent = [call.args[0]['op'] for call in self.v.push.call_args_list]
        self.assertEqual(sent.count("backpressure"),1)
        self.assertEqual(sent.count("key"),1)
        self.assertFalse(self.v.waiting_key)
        self.assertEqual(self.v.dropped,3)

    async def test_late_keyframe_does_not_replace_a_healthy_stream(self):
        self.v.delivered = time.monotonic()
        self.frame(b"\x65expired",.45)
        self.frame(b"\x65current")
        self.assertTrue(bytes(await asyncio.wait_for(self.v.recv(),1)).endswith(b"current"))
        self.assertEqual(self.v.dropped,1)

    async def test_fresh_dependent_frames_stay_in_order(self):
        self.frame(b"\x65one")
        self.frame(b"\x41two")
        a = await asyncio.wait_for(self.v.recv(),1)
        b = await asyncio.wait_for(self.v.recv(),1)
        self.assertTrue(bytes(a).endswith(b"one") and bytes(b).endswith(b"two"))
        self.assertGreater(b.pts,a.pts)
        self.assertEqual(self.v.dropped,0)
        self.v.push.assert_not_called()


class Recovery(IsolatedAsyncioTestCase):
    def setUp(self):
        s = self.peer = Session.__new__(Session)
        s.operation = asyncio.Lock()
        s.target = Target("window")
        s.changing = False
        s.queued_inputs = []
        s.input = State(release=Mock())
        s.pending_repair = True
        s.host = State(note=Mock(),guard=State(mode='control'))
        s.issues = 0
        s.retry_at = 0.
        s.tier = object()
        s.can_send = lambda:True
        s.send,s.status = Mock(),Mock()
        s.video = v = Stream(s.can_send,Mock())
        v.select,v.pause = AsyncMock(),AsyncMock()
        v.generation = v.accepted = 4
        v.process = State(returncode=None)
        v.request_key = Mock()
        v.push = Mock()
        v.last_image = v.delivered = time.monotonic()-5
        self.now = time.monotonic()
        s.last_progress = s.last_watch = self.now-5
        s.last_seen_source = 0
        s.late_watch = -1e9
        s.viewer_check = None
        s.catch_up = False

    def test_one_tick_for_catchup_even_if_loop_stays_late(self):
        s,now = self.peer,self.now
        s.broken = Mock()
        s.check_video(now)
        s.video.request_key.assert_called_once()
        s.broken.assert_not_called()
        s.check_video(now+1.3)
        s.broken.assert_called_once_with('stalled')

    def test_recent_backpressure_grace_does_not_repeat(self):
        s,now = self.peer,self.now
        s.broken = Mock()
        s.last_watch = now-.25
        s.video.last_overload = now-.6
        for offset in (0,.25,.5,.75):
            s.check_video(now+offset)
            s.broken.assert_not_called()
        s.video.request_key.assert_called_once()
        s.check_video(now+1)
        s.broken.assert_called_once_with('stalled')

    def test_normal_ticks_do_not_extend_a_true_timeout(self):
        s,now = self.peer,self.now
        s.broken = Mock()
        s.last_watch = now-.26
        s.check_video(now)
        s.broken.assert_called_once_with('stalled')
        s.video.request_key.assert_not_called()

    def test_unavailable_worker_never_gets_grace(self):
        s,now = self.peer,self.now
        s.broken = Mock()
        s.video.process.returncode = 1
        s.check_video(now)
        s.broken.assert_called_once_with('stalled')
        s.video.request_key.assert_not_called()

    def test_deferred_restart_does_not_affect_a_new_source(self):
        s,now = self.peer,self.now
        s.broken = Mock()
        s.viewer_stalled(now)
        s.video.generation += 1
        s.video.last_image = s.video.delivered = now+1
        s.check_video(now+2)
        self.assertIsNone(s.viewer_check)
        s.broken.assert_not_called()

    def test_old_report_does_not_acknowledge_a_new_picture(self):
        s,now = self.peer,self.now
        s.broken = Mock()
        s.viewer_stalled(now)
        s.check_video(now+.01)
        s.video.last_image = s.video.delivered = now+.10
        s.confirm_viewer(dict(age=530,fps=18),now+.30)
        s.confirm_viewer(dict(age=5,fps=0),now+.40)
        s.confirm_viewer(dict(age=8),now+.50)
        s.viewer_stalled(now+.6)
        self.assertEqual(s.viewer_check,(4,now))
        s.check_video(now+1.)
        s.broken.assert_not_called()
        s.check_video(now+1.8)
        s.broken.assert_called_once_with('viewer')

    def test_late_restart_coalesced_only_after_visible_progress(self):
        s,now = self.peer,self.now
        s.broken = Mock()
        s.check_video(now)
        s.viewer_stalled(now+.02)
        s.video.last_image = s.video.delivered = now+.1
        s.check_video(now+.28)
        s.confirm_viewer(dict(age=30,fps=25),now+.6)
        s.check_video(now+1.)
        s.check_video(now+1.8)
        self.assertIsNone(s.viewer_check)
        s.broken.assert_not_called()
        self.assertFalse(s.catch_up)

    def test_duplicate_stats_cannot_cancel_repair_or_replace_newer_feedback(self):
        s,now=self.peer,self.now
        s.ended=s.transport_lost=s.adopted=False
        s.authenticated=s.adopted=True
        s.connection=None
        s.video.feedback=Mock()
        s.stats={}
        s.rx=dict(seq=18,age=3300,received=0)
        s.confirm_recovery=Mock()
        s.viewer_check=(4,now)
        s.confirm_viewer=Mock()
        s.notice=Mock()
        s.feedback_at=now-4
        for seq in ("18","3","19.2","true","null"):
            s.message('{"op":"stats","seq":'+seq+',"fps":22,"age":1}',"control")
        self.assertEqual(s.rx["age"],3300)
        self.assertEqual(s.feedback_at,now-4)
        s.video.feedback.assert_not_called()
        s.confirm_recovery.assert_not_called()
        s.confirm_viewer.assert_not_called()
        s.message('{"op":"stats","seq":19,"fps":3,"age":42}',"control")
        s.notice.assert_not_called()
        self.assertEqual(s.rx["seq"],19)
        s.confirm_viewer.assert_called_once()
        s.video.feedback.assert_called_once()

    def test_slow_viewer_on_a_healthy_capture_gets_one_receipt_window(self):
        s,now=self.peer,self.now
        s.broken=Mock()
        s.connection=State(flow=3)
        s.last_watch=s.feedback_at=now-.1
        s.video.last_image=s.video.delivered=now-.08
        s.feedback_ticket=4
        s.rx=dict(seq=77,age=3300,received=0,ice=5054,latency=11)
        s.viewer_stalled(now)
        s.viewer_stalled(now+.25)
        s.broken.assert_not_called()
        self.assertEqual(s.viewer_check,(4,now))
        s.host.note.assert_called_once_with("viewer-probe",flow=3,ice=5054,control=11)
        s.video.last_image=s.video.delivered=now+.4
        s.confirm_viewer(dict(age=860,fps=3),now+.6)
        self.assertIsNotNone(s.viewer_check)
        s.confirm_viewer(dict(age=70,fps=2),now+1.3)
        s.check_video(now+1.8)
        s.broken.assert_not_called()
        self.assertIsNone(s.viewer_check)

    def test_slow_viewer_gets_repair_if_no_picture_returns(self):
        s,now=self.peer,self.now
        s.broken=Mock()
        s.last_watch=s.feedback_at=now-.1
        s.video.last_image=s.video.delivered=now-.2
        s.feedback_ticket=4
        s.rx=dict(seq=15,age=3350,received=0,ice=9,latency=11)
        s.viewer_stalled(now)
        for offset in (.3,.6,.9,1.2,1.5):
            s.video.last_image=s.video.delivered=now+offset
            s.check_video(now+offset)
        s.broken.assert_not_called()
        s.check_video(now+1.75)
        s.broken.assert_called_once_with("viewer")

    def test_old_slow_report_does_not_delay_a_new_selection(self):
        s,now=self.peer,self.now
        s.broken=Mock()
        s.last_watch=s.feedback_at=now-.1
        s.video.last_image=s.video.delivered=now-.08
        s.feedback_ticket=3
        s.rx=dict(seq=9,age=3400,received=0,ice=5000,latency=10)
        s.viewer_stalled(now)
        s.broken.assert_called_once_with("viewer")
        self.assertIsNone(s.viewer_check)

    def test_viewer_failure_with_a_healthy_host_is_not_delayed(self):
        s,now = self.peer,self.now
        s.broken = Mock()
        s.last_watch = now-.25
        s.viewer_stalled(now)
        self.assertIsNone(s.viewer_check)
        s.broken.assert_called_once_with('viewer')

    async def test_no_private_parameters_in_diagnostic(self):
        s = self.peer
        s.host.guard.epoch = 12
        s.ended = False
        s.pending_park = None
        s.control_pending = 2
        s.command = AsyncMock(side_effect=RuntimeError('private test detail'))
        for op,category in [('view','view'),('unknown-private-value','other')]:
            await s.rpc(dict(id=1,op=op,ref='private-test-ref'),12)
            s.host.note.assert_called_with('rpc-error','RuntimeError',operation=category)
        self.assertEqual(s.control_pending,0)

    async def test_both_lanes_advanced_while_recovery_waited(self):
        s = self.peer
        async with s.operation:
            job = asyncio.create_task(s.repair("stalled",s.target,4))
            await asyncio.sleep(0)
            s.video.last_image = s.video.delivered = time.monotonic()
        await job
        s.video.pause.assert_not_called()
        s.video.select.assert_not_called()
        s.input.release.assert_not_called()
        self.assertFalse(s.pending_repair or s.changing)

    async def test_healthy_capture_but_stuck_sender_still_restarts(self):
        s = self.peer
        s.video.last_image = time.monotonic()
        await s.repair("stalled",s.target,4)
        s.video.pause.assert_awaited_once()
        s.video.select.assert_awaited_once()

    async def test_lost_keyframe_is_not_healthy(self):
        s = self.peer
        s.video.last_image = s.video.delivered = time.monotonic()
        s.video.waiting_key = True
        s.video.waiting_since = time.monotonic()-3
        await s.repair("stalled",s.target,4)
        s.video.pause.assert_awaited_once()
        s.video.select.assert_awaited_once()

    async def test_dead_worker_restarts_regardless_of_recent_frames(self):
        s = self.peer
        s.video.last_image = s.video.delivered = time.monotonic()
        s.video.process.returncode = 1
        await s.repair("process",s.target,4)
        s.video.pause.assert_awaited_once()
        s.video.select.assert_awaited_once()

    async def test_permission_withdrawn_before_repair(self):
        s = self.peer
        s.can_send = lambda:False
        await s.repair("stalled",s.target,4)
        s.video.pause.assert_not_called()
        s.video.select.assert_not_called()
        s.input.release.assert_not_called()
