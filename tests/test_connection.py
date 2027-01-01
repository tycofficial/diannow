"""A transport ACK, a busy device and a picture on screen are different events."""
import asyncio
import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from engine.connection import Connection
from engine.host import Host
from engine.session import Session
from engine.stream import Stream


class Progress(unittest.TestCase):
    def setUp(self):
        self.now = 3.
        self.enterContext(patch("engine.connection.time.monotonic",lambda:self.now))
        self.notes = []
        self.host = NS(note=lambda event,reason=None,**k:self.notes.append((event,reason,k)))
        self.flow = Connection(self.host,True)
        self.s = NS(video=NS(accepted=17,handed_ticket=0,request_key=Mock()),
                    changing=False,can_send=Mock(return_value=True),
                    authenticated=True,current=Mock(return_value=True),
                    target=NS(mode="desktop"),broken=Mock())
        self.receipt = dict(ticket=17,browserMs=1700)

    def test_fresh_ticket_given_to_sender_and_visible_after_permission(self):
        f,s = self.flow,self.s
        f.preparing(True)
        f.sent(s)
        f.received(s,self.receipt)
        self.assertFalse(f.shown)
        s.video.handed_ticket=17
        s.changing=True
        f.received(s,self.receipt)
        s.changing=False
        s.can_send.return_value=False
        f.received(s,self.receipt)
        s.can_send.return_value=True
        for r in (dict(ticket=11,browserMs=10),dict(ticket=17,browserMs=-4),
                  dict(ticket=17,browserMs=True),dict(ticket=17),{}):
            f.received(s,r)
        self.now+=.6
        f.received(s,dict(fps=50,age=10),legacy=True)
        self.assertFalse(f.shown)
        f.received(s,self.receipt)
        f.received(s,self.receipt)
        f.preparing(True)
        self.assertTrue(f.shown)
        self.assertEqual([x[1] for x in self.notes].count("visible"),1)
        self.assertEqual(self.notes[-1][2]["browserMs"],1700)
        f.step("closed")
        f.step("channel")
        self.assertEqual(f.stage,"closed")

    def test_wait_for_user_and_background_do_not_count_as_a_slow_join(self):
        f=self.flow
        self.now+=.25
        f.step("pairing")
        self.now+=118
        f.check(self.s,self.now)
        f.step("authorized")
        self.now+=.35
        f.step("paused")
        self.now+=32
        f.check(self.s,self.now)
        f.preparing(True)
        entry=self.notes[-1][2]
        self.assertEqual((entry["ms"],entry["wallMs"]),(600,150600))
        self.assertNotIn("slow",[x[1] for x in self.notes])

    def test_legacy_estimate_requires_a_fresh_stats_interval(self):
        f,s = self.flow,self.s
        f.preparing(False)
        f.sent(s)
        s.video.handed_ticket=17
        self.now+=.4
        for r in (dict(fps=0,age=100),dict(fps=5,age=500),dict(fps=33,age=-1),{}):
            f.received(s,r,legacy=True)
        self.assertFalse(f.shown)
        f.received(s,dict(fps=24,age=200),legacy=True)
        self.assertTrue(f.shown)
        self.assertEqual(f.stage,"display-estimate")

    def test_independent_receipts_and_one_probe_per_stage(self):
        f,s = self.flow,self.s
        other=Connection(self.host,False)
        other.classify(dict(connectionKind="private text"))
        self.assertNotEqual(f.flow,other.flow)
        f.classify(dict(connectionKind="automatic",connectionCause="network"))
        f.classify(dict(connectionKind="open"))
        self.assertEqual((f.origin,f.cause),("automatic","network"))
        self.assertNotIn("private text",str(self.notes))
        f.preparing(True)
        f.sent(s)
        for _ in range(4):
            self.now+=3.1
            f.check(s,self.now)
        s.video.request_key.assert_called_once()
        self.assertEqual([x[1] for x in self.notes].count("slow"),1)
        self.assertFalse(other.shown)
        s.video.accepted=s.video.handed_ticket=18
        f.received(s,self.receipt)
        self.assertFalse(f.shown)

    def test_missing_heartbeats_throttle_once_without_closing_or_changing_source(self):
        s=self.s
        s.host=self.host
        s.connection=self.flow
        s.activity=s.feedback_at=1
        s.video.active=True
        s.video.push=Mock()
        s.selected="window"
        s.return_late=False
        s.throttled_at=-10
        s.feedback_ticket=9
        Session.check_return_path(s,6)
        s.feedback_ticket=s.video.accepted
        s.can_send.return_value=False
        Session.check_return_path(s,6)
        s.can_send.return_value=True
        Session.check_return_path(s,4)
        s.video.push.assert_not_called()
        for n in (5,6,15,18):
            Session.check_return_path(s,n)
        self.assertEqual([a[0][0]["op"] for a in s.video.push.call_args_list],["backpressure","burst"])
        s.activity=19
        Session.check_return_path(s,20)
        self.assertFalse(s.return_late)
        self.assertEqual(s.selected,"window")

    def test_old_display_report_cannot_survive_in_fresh_host_samples(self):
        h=NS(notes=[],samples={},peak=0,cpu_busy=94.)
        s=NS(owner="test",video=NS(accepted=7,metrics=lambda:{}),
             rx={"fps":25},last_frame=0,stats={},audio=NS(report=lambda:{}),
             feedback_at=-8.,feedback_ticket=7)
        Host.sample(h,s)
        self.assertEqual(h.samples[s.owner]["client"],{})
        s.feedback_at=self.now
        Host.sample(h,s)
        self.assertEqual(h.samples[s.owner]["client"],s.rx)
        s.video.accepted=8
        Host.sample(h,s)
        self.assertFalse(h.samples[s.owner]["client"])

    def test_cpu_guard_only_paces_live_viewers_under_sustained_pressure(self):
        live,other = self.s,NS(can_send=lambda:False)
        live.video.active=True
        live.video.ease=Mock()
        h=NS(sessions={1:live,2:other},cpu_sample=None,hot_since=None,paced_at=-100,note=Mock())
        counter=Mock(side_effect=[(0,100),(1,200),(34,300),(34,400),(35,500),
                                  (36,600),(37,700),(38,800),(39,900),(74,1000)])
        with patch("engine.host.system_ticks",counter):
            for tick in range(6):
                Host.protect_control(h,tick*.5,0)
            live.video.ease.assert_not_called()
            Host.protect_control(h,3,0)
            live.video.ease.assert_called_once()
            Host.protect_control(h,3.5,0)
            self.assertEqual(live.video.ease.call_count,1)
            Host.protect_control(h,7,0)
            self.assertEqual(live.video.ease.call_count,2)
            Host.protect_control(h,8,0)
            self.assertIsNone(h.hot_since)
            live.changing=True
            Host.protect_control(h,9,0)
            self.assertIsNone(h.cpu_sample)
            self.assertEqual(counter.call_count,10)

    def test_snapshot_hides_stale_paused_and_previous_selection(self):
        flow=self.flow
        flow.shown=True
        s=NS(owner="one",joined=1,authenticated=True,ended=False,current=lambda:True,
             hidden=False,video=NS(active=True,accepted=17),connection=flow)
        s.can_send=lambda:not s.hidden
        t=int(time.time())
        stats=dict(t=t,videoActive=True,frameTicket=17)
        h=NS(sessions={1:s},samples={"one":stats},high_priority=lambda:False,
             media_timer=NS(interval=0),minimum_mb=0,broker=NS(live=True),
             offers=1,answers=1,last={},exchange=NS(requests=[],invalid=0),failures=0,
             guard=NS(opened=False,mode="control"),power=NS(parked=False,info=lambda:{}),
             store=NS(secondary=NS(exists=lambda:False)),reserve=NS(entry=None))
        self.assertEqual(Host.snapshot(h)["streams"],[stats])
        stats["t"]=t-11
        self.assertEqual(Host.snapshot(h)["streams"],[])
        stats["t"]=t
        s.video.accepted=42
        self.assertEqual(Host.snapshot(h)["streams"],[])
        s.video.accepted=17
        s.hidden=True
        snap=Host.snapshot(h)
        self.assertFalse(snap["streams"])
        self.assertFalse(snap["connections"][0]["shown"])
        self.assertEqual(snap["connections"][0]["stage"],"paused")

    def test_legacy_same_ticket_stats_and_camera_keep_keyframe_without_first_frame_drop(self):
        # 1. Legacy browser (confirmDisplay=False): keeps keyframe poke, never triggers broken("first-frame")
        legacy_s = NS(video=NS(accepted=17,handed_ticket=17,request_key=Mock()),
                      changing=False,can_send=Mock(return_value=True),
                      authenticated=True,current=Mock(return_value=True),
                      target=NS(mode="desktop"),broken=Mock())
        legacy_f = Connection(self.host,True)
        legacy_f.preparing(False)
        legacy_f.sent(legacy_s)
        self.now += 2.2
        legacy_f.check(legacy_s,self.now)
        self.now += 2.0
        legacy_f.check(legacy_s,self.now)
        legacy_s.video.request_key.assert_called_once()
        legacy_s.broken.assert_not_called()

        # 2. Modern browser with healthy same-ticket presentation stats: keeps keyframe, never drops stream
        stats_s = NS(video=NS(accepted=21,handed_ticket=21,request_key=Mock()),
                     changing=False,can_send=Mock(return_value=True),
                     authenticated=True,current=Mock(return_value=True),
                     target=NS(mode="desktop"),broken=Mock(),
                     feedback_ticket=21,feedback_at=self.now+1.0,
                     rx=dict(fps=30,age=120,presented=12))
        stats_f = Connection(self.host,True)
        stats_f.preparing(True)
        stats_f.sent(stats_s)
        self.now += 2.2
        stats_f.check(stats_s,self.now)
        self.now += 2.0
        stats_f.check(stats_s,self.now)
        stats_s.video.request_key.assert_called_once()
        stats_s.broken.assert_not_called()

        # Stale/wrong-ticket stats do NOT suppress first-frame recovery
        stale_s = NS(video=NS(accepted=22,handed_ticket=22,request_key=Mock()),
                     changing=False,can_send=Mock(return_value=True),
                     authenticated=True,current=Mock(return_value=True),
                     target=NS(mode="desktop"),broken=Mock(),
                     feedback_ticket=21,feedback_at=self.now+1.0,
                     rx=dict(fps=30,age=120,presented=12))
        stale_f = Connection(self.host,True)
        stale_f.preparing(True)
        stale_f.sent(stale_s)
        self.now += 2.2
        stale_f.check(stale_s,self.now)
        self.now += 2.0
        stale_f.check(stale_s,self.now)
        stale_s.video.request_key.assert_called_once()
        stale_s.broken.assert_called_once_with("first-frame")

        # 3. Camera capture: keeps keyframe poke, never triggers broken("first-frame")
        cam_s = NS(video=NS(accepted=25,handed_ticket=25,request_key=Mock()),
                   changing=False,can_send=Mock(return_value=True),
                   authenticated=True,current=Mock(return_value=True),
                   target=NS(mode="camera"),broken=Mock())
        cam_f = Connection(self.host,True)
        cam_f.preparing(True)
        cam_f.sent(cam_s)
        self.now += 2.2
        cam_f.check(cam_s,self.now)
        self.now += 2.0
        cam_f.check(cam_s,self.now)
        cam_s.video.request_key.assert_called_once()
        cam_s.broken.assert_not_called()

    def test_authorized_paused_or_hidden_and_advisor_submit_errors_are_isolated(self):
        submitted = []
        class ExplodingAdvisor:
            def submit(self, *a, **kw):
                submitted.append((a,kw))
                raise RuntimeError("advisor failure")

        host = NS(note=lambda event,reason=None,**k:self.notes.append((event,reason,k)),
                  advisor=ExplodingAdvisor(),
                  power=NS(parked=False),
                  guard=NS(mode="control"))
        conn = Connection(host,True)
        conn.admit()
        conn.authorize()
        conn.step("authorized")

        sess = NS(video=NS(accepted=31,handed_ticket=31,request_key=Mock()),
                  changing=False,can_send=Mock(return_value=True),
                  authenticated=True,current=Mock(return_value=True),
                  target=NS(mode="desktop"),broken=Mock(),
                  hidden=True,pending_park=None)
        # Hidden/parked/locked authorized session must not submit slow/deadline
        self.now += 20.0
        conn.check(sess,self.now)
        sess.hidden = False
        host.power.parked = True
        conn.check(sess,self.now+5.0)
        host.power.parked = False
        host.guard.mode = "locked"
        conn.check(sess,self.now+10.0)
        host.guard.mode = "control"
        self.assertEqual(len(submitted),0)

        # Even if advisor.submit raises, connection/host path must not crash and must not re-submit
        conn.preparing(True)
        conn.sent(sess)
        conn.received(sess,dict(ticket=31,browserMs=50))
        self.assertTrue(conn.shown)
        self.assertEqual(len(submitted),1)
        conn.step("paused")
        conn.step("closed")
        self.assertEqual(len(submitted),1)


class Retirement(unittest.IsolatedAsyncioTestCase):
    async def test_capacity_does_no_work_until_requested_and_skips_retired_tickets(self):
        wake=asyncio.Event()
        meter=NS(disabled=False,sample=Mock(return_value=(19.05,97)))
        def viewer(ticket):
            return NS(can_send=lambda:True,changing=False,
                      video=NS(active=True,accepted=ticket,handed_ticket=ticket,push=Mock()))
        live,other,retired,hidden=viewer(4),viewer(5),viewer(6),viewer(7)
        retired.video.handed_ticket=5
        hidden.can_send=lambda:False
        h=NS(halt=asyncio.Event(),capacity=meter,cpu_busy=None,measurement_due=wake,
             sessions=dict(a=live,b=other,c=retired,d=hidden))
        job=asyncio.create_task(Host.measure_capacity(h))
        try:
            wake.set()
            await asyncio.sleep(0)
            meter.sample.assert_not_called()
            h.cpu_busy=100
            wake.set()
            async with asyncio.timeout(2):
                while not live.video.push.called:
                    await asyncio.sleep(.01)
            meter.sample.assert_called_once()
            for s in (live,other):
                s.video.push.assert_called_once_with(dict(op="capacity",ticket=s.video.accepted,
                                                     performance=19.05,busy=97))
            retired.video.push.assert_not_called()
            hidden.video.push.assert_not_called()
        finally:
            job.cancel()
            await asyncio.gather(job,return_exceptions=True)

    async def test_missing_counter_does_not_force_slow_video(self):
        from engine.capacity import Capacity
        meter=Capacity()
        with patch("engine.capacity.c.WinDLL",side_effect=OSError("missing")) as dll:
            self.assertIsNone(meter.sample())
            self.assertIsNone(meter.sample())
            dll.assert_called_once()
        self.assertTrue(meter.disabled)
        meter.close()

    async def test_audio_only_failure_does_not_drop_video_or_control(self):
        jobs=[]
        s=NS(ended=False,transport_lost=False,authenticated=True,activity=time.monotonic(),
             pc=NS(connectionState="connected",iceConnectionState="connected"),
             channels={"control":NS(readyState="open")},video=NS(readyState="live"),
             host=NS(note=Mock()),terminal=Mock(),send=Mock(),audio=NS(set=AsyncMock()),
             run=lambda coro:jobs.append(asyncio.create_task(coro)))
        Session.audio_ended(s)
        await asyncio.gather(*jobs)
        s.terminal.assert_not_called()
        s.audio.set.assert_awaited_once_with("desktop",False)
        s.send.assert_called_once_with(dict(event="audioEnded"))
        s.channels["control"].readyState="closed"
        Session.audio_ended(s)
        s.terminal.assert_called_once_with("audio")

    async def test_stuck_old_cleanup_does_not_block_unrelated_admission(self):
        release=asyncio.Event()
        jobs=[]
        old=NS(device="r-a",page="x",ended=False,authenticated=False)
        async def close():
            old.ended=True
            await release.wait()
        old.close=close
        old.run=lambda coro:jobs.append(asyncio.create_task(coro))
        def session(host,device,key,page,client):
            return NS(device=device,page=page,owner=client,ended=False,authenticated=False,
                      transport_lost=False,negotiate=AsyncMock(return_value="ok"),close=AsyncMock())
        h=NS(launch=asyncio.Lock(),sessions={"old":old},loaded=NS(Session=session),note=Mock(),
             store=NS(valid=lambda *_:True))
        async def attempt(d,p,c):
            return await Host._accept(h,d,b"",p,"test",c,Connection(h,False))
        try:
            results=await asyncio.wait_for(asyncio.gather(attempt("r-a","x","a"),
                        attempt("d-independent","y","b")),.7)
            self.assertEqual(results,["ok","ok"])
            self.assertTrue(old.ended)
            self.assertFalse(jobs[0].done())
        finally:
            release.set()
            await asyncio.gather(*jobs)

    async def test_pending_large_frame_drained_when_owner_cancelled(self):
        v=Stream(lambda:True,Mock())
        entered=asyncio.Event()
        start=asyncio.Event()
        eof=asyncio.Event()
        remaining=2400000
        async def read(n):
            nonlocal remaining
            entered.set()
            await start.wait()
            if not remaining:
                eof.set()
                return b""
            size=min(n,remaining)
            remaining-=size
            return b"x"*size
        p=NS(stdout=NS(read=read),stdin=Mock(),returncode=None,wait=eof.wait,kill=Mock())
        v.consumer=asyncio.create_task(asyncio.sleep(30))
        consumer=v.consumer
        v.process=p
        v.handed_ticket=v.accepted=41
        close=asyncio.create_task(v.pause())
        await asyncio.wait_for(entered.wait(),.8)
        close.cancel()
        start.set()
        with self.assertRaises(asyncio.CancelledError):
            await close
        self.assertEqual(remaining,0)
        self.assertTrue(consumer.done() and eof.is_set() and v.events.empty())
        self.assertEqual(v.handed_ticket,0)
        p.kill.assert_not_called()
        p.stdin.close.assert_called_once()

    async def test_session_repair_rechecks_first_frame_shown_generation_stats_and_camera_after_lock(self):
        def make_session(mode="desktop", *, ticket=40, generation=1):
            host = NS(note=Mock(),guard=NS(mode="control",epoch=1),power=NS(parked=False))
            conn = Connection(host,True)
            target = NS(mode=mode,app=None,permitted=lambda _m:True,panel=NS(primary=True,number=0))
            video = NS(accepted=ticket,handed_ticket=ticket,generation=generation,active=True,
                       data={},last_worker=time.monotonic(),
                       renew=AsyncMock(return_value=True),select=AsyncMock(),pause=AsyncMock(),
                       stalled=Mock(return_value=False),ease=Mock(),request_key=Mock())
            s = NS(
                host=host,
                connection=conn,
                operation=asyncio.Lock(),
                target=target,
                video=video,
                changing=False,
                pending_repair=True,
                queued_inputs=[],
                input=NS(release=Mock()),
                issues=0,
                recovery_number=0,
                recovery_receipt=None,
                last_progress=0.,
                retry_at=0.,
                viewer_check=None,
                last_seen_source=0,
                silent_interval=9.,
                tier=None,
                layout=NS(desktop=Mock()),
                owner="o1",
                explicit_high=False,
                flow=conn.flow,
                can_send=Mock(return_value=True),
                send=Mock(),
                status=Mock(),
                notice=Mock(),
                lost_source=AsyncMock(),
                feedback_ticket=0,
                feedback_at=0.,
                rx={},
            )
            conn.preparing(True)
            conn.sent(s)
            return s, target, conn

        # 1. Late visible receipt arrives while repair waits for operation lock -> aborts without interrupting
        s1, t1, c1 = make_session("desktop", ticket=40, generation=1)
        async with s1.operation:
            task1 = asyncio.create_task(Session.repair(s1,"first-frame",t1,1))
            await asyncio.sleep(0)
            c1.received(s1,dict(ticket=40,browserMs=90))
            self.assertTrue(c1.shown)
        await task1
        s1.video.renew.assert_not_awaited()
        s1.video.select.assert_not_awaited()
        s1.lost_source.assert_not_awaited()
        s1.send.assert_not_called()
        self.assertIs(s1.target,t1)
        self.assertFalse(s1.pending_repair)

        # 2. Generation changes before lock acquired -> aborts cleanly
        s2, t2, _ = make_session("desktop", ticket=41, generation=2)
        async with s2.operation:
            task2 = asyncio.create_task(Session.repair(s2,"first-frame",t2,2))
            await asyncio.sleep(0)
            s2.video.generation = 3
        await task2
        s2.video.renew.assert_not_awaited()
        s2.video.select.assert_not_awaited()
        s2.send.assert_not_called()

        # 3. Healthy same-ticket stats arrive before lock acquired -> aborts cleanly
        s3, t3, c3 = make_session("desktop", ticket=42, generation=1)
        async with s3.operation:
            task3 = asyncio.create_task(Session.repair(s3,"first-frame",t3,1))
            await asyncio.sleep(0)
            c3.since -= 1.0
            s3.feedback_ticket = 42
            s3.feedback_at = time.monotonic()
            s3.rx = dict(fps=30,age=100,presented=5)
        await task3
        s3.video.renew.assert_not_awaited()
        s3.video.select.assert_not_awaited()
        s3.send.assert_not_called()

        # 4. Camera source must never be dropped or cleared by first-frame repair
        s4, t4, _ = make_session("camera", ticket=43, generation=1)
        await Session.repair(s4,"first-frame",t4,1)
        s4.lost_source.assert_not_awaited()
        s4.video.pause.assert_not_awaited()
        self.assertIs(s4.target,t4)
