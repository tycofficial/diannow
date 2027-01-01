"""Congestion responses on the media lane. No real host or network access."""
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase,TestCase
from unittest.mock import AsyncMock,Mock,patch
from engine.frames import Burst,Pressure,Profile
from engine.stream import Stream


class Feedback(TestCase):
    def test_unique_loss_only(self):
        window = Burst()
        for n in range(120):
            self.assertFalse(window.record(n%7,9.))
        for n in range(14):
            self.assertFalse(window.record(n+7,9.1))
        self.assertTrue(window.record(21,9.19))
        for n in range(80):
            self.assertFalse(window.record(n,9.4))
        for n in range(36):
            self.assertFalse(window.record(n,12+.04*n))

    def test_control_and_route_queue_even_if_no_packet_was_lost(self):
        p=Pressure()
        def sample(i,ice,control):
            return p.update(i,dict(seq=i,ice=ice,latency=control,loss=0,received=20,age=22,
                                   movie=True,buffer=85,assembly=.08,bitrate=1.7),
                            70,8,60,20,20)
        self.assertFalse(sample(1,12,19))
        self.assertFalse(sample(2,48,87))
        self.assertTrue(sample(3,1682,2291))
        self.assertEqual(p.scale,.5)
        self.assertGreater(p.local_until,5)
        self.assertFalse(sample(4,4414,5790))
        for n in range(5,11):
            self.assertFalse(sample(n,15,21))
        self.assertTrue(sample(11,15,21))
        self.assertEqual(p.scale,1.)

    def test_low_effective_performance_needs_saturation_and_is_temporary(self):
        p=Pressure()
        for speed,load in ((19,12),(120,100),(0,100),(None,90),(float("nan"),97)):
            self.assertFalse(p.capacity(1,speed,load))
        self.assertEqual(p.scale,1.)
        self.assertLess(p.drain_until,0)
        self.assertTrue(p.capacity(2,19.05,97.24))
        self.assertTrue(p.capacity(3,19.04,100))
        self.assertFalse(p.capacity(4,113,70))
        self.assertGreater(p.drain_until,4)
        self.assertLess(p.drain_until,6)
        self.assertLessEqual(p.local_until,7)
        self.assertEqual(p.scale,1.)

    def test_deep_queue_limits_capture_and_encoding_until_responsive(self):
        from engine.frames import Latest,SampleClock
        p=Pressure()
        p.update(1,dict(seq=1,ice=11,latency=10),11,8,60,24,24)
        p.update(2,dict(seq=2,ice=965,latency=972),16,8,60,24,24)
        p.update(4,dict(seq=3,ice=2823,latency=905),30,8,60,4,4)
        s=Latest(60)
        s.limit_until=p.local_until
        s.drain_until=p.drain_until
        self.assertEqual(s.cadence(6.1),5)
        self.assertEqual(s.cadence(7.6),15)
        self.assertEqual(s.cadence(8.),60)
        clock=SampleClock()
        clock.note(5.,60,1)
        start,end=clock.bounds(5.,60,busy=True,draining=True)
        self.assertAlmostEqual(start,5.2)
        self.assertGreaterEqual(end,start)
        self.assertEqual(clock.bounds(5.,60,True,busy=True,draining=True)[0],5.)
        self.assertLess(clock.bounds(5.,60)[0],5.02)
        # A healthy second viewer has no shared queue or rate cap.
        self.assertEqual(Latest(60).cadence(6.1),60)

    def test_queue_needs_two_signals_and_a_rise_over_route_baseline(self):
        p=Pressure()
        for n in range(1,12):
            p.update(n,dict(seq=n,ice=845,latency=1002,age=30,received=20),835,3,60,20,20)
        for n,ice,latency in ((12,21,1234),(13,3100,22),(14,441,390),(15,22,21),(16,354,342)):
            self.assertFalse(p.update(n,dict(seq=n,ice=ice,latency=latency,age=30,
                             received=20),29,3,60,20,20))
        self.assertEqual(p.scale,1.)
        self.assertTrue(p.update(17,dict(seq=17,ice=318,latency=355,age=40,received=20),
                                 37,3,60,20,20))
        self.assertEqual(p.scale,.5)

    def test_static_screen_queue_and_frozen_frame_with_an_old_pong(self):
        # One direct route saw ICE latency jump from 11 ms to 5 seconds
        # while the control report was still repeating its 11 ms pong.
        p=Pressure()
        def report(t,ice,control,freeze=0,age=80):
            return p.update(t,dict(seq=t,ice=ice,latency=control,freeze=freeze,loss=0,
                                   age=age,received=2),13,5,60,2,2)
        self.assertFalse(report(1,11,11))
        self.assertFalse(report(2,5054,11))
        self.assertLess(p.drain_until,2)
        self.assertFalse(report(3,5054,11,1))
        self.assertGreater(p.drain_until,5)
        self.assertEqual(p.scale,1.)
        self.assertTrue(report(4,6012,5168))
        self.assertFalse(report(5,5341,10042))
        self.assertEqual(p.scale,.5)
        for t in range(6,32):
            report(t,12,15)
        self.assertEqual(p.scale,1.)
        self.assertLess(p.drain_until,12)
        # Even a first confirmation on a still screen can be actionable.
        self.assertTrue(report(32,2100,1700))
        self.assertGreater(p.drain_until,34)

    def test_stable_high_route_or_freeze_alone_do_not_trigger_pacing(self):
        p=Pressure()
        for t in range(1,12):
            ice=1800 if t<=5 else 18
            p.update(t,dict(seq=t,ice=ice,latency=ice+4,age=1600,freeze=1,received=0),
                     ice,5,60,2,2)
        self.assertEqual(p.scale,1.)
        self.assertLess(p.drain_until,0)

    def test_no_jitter_samples_when_the_decoder_has_stopped(self):
        p = Pressure()
        stalled = dict(seq=11,age=1410,received=0.,ice=115,loss=142,buffer=0.,nack=68)
        self.assertTrue(p.update(10,stalled,None,5.,60,60,60))
        self.assertEqual(p.scale,.5)
        self.assertEqual(Profile().fit(1920,1080,p.scale),(960,540))
        self.assertFalse(p.update(20,stalled,None,5.,60,60,60))
        for s in range(21,34):
            p.update(s,dict(seq=s,age=3100,received=0,loss=0),None,4,60,60,60)
        self.assertEqual(p.scale,.5)
        history = []
        for s in range(34,60):
            if p.update(s,dict(seq=s,age=15,received=59,ice=24,loss=0),None,4,60,60,60):
                history.append(p.scale)
        self.assertEqual(history,[.65,.8,1.])

    def test_recover_after_capacity_returns_without_blind_probing(self):
        p = Pressure()
        self.assertTrue(p.congested(0.))
        for i in range(1,24):
            p.update(i,dict(seq=i,assembly=.53,bitrate=2.7,received=60,age=22,loss=0),40,3,60,60,60)
        self.assertEqual(p.scale,.5)
        for i in range(24,29):
            p.update(i,dict(seq=i,assembly=.055,bitrate=2.7,received=60,age=22,loss=0),40,3,60,60,60)
        self.assertEqual(p.scale,1.)

    def test_bounds_are_readable_for_small_views_and_capped_on_large_ones(self):
        self.assertEqual(Profile("1080").fit(800,400,.5),(800,400))
        self.assertEqual(Profile("2160").fit(3840,2160,.5),(960,540))
        self.assertEqual(Profile("1440").fit(1440,2560,.5),(540,960))
        self.assertEqual(Profile("1440").fit(1440,2560,1.),(1440,2560))

    def test_fallback_when_browser_does_not_measure_assembly(self):
        p = Pressure()
        p.congested(0.)
        for i in range(1,7):
            p.update(i,dict(seq=i,received=59,age=10,loss=0),20,3,60,60,60)
        self.assertEqual(p.scale,.65)
        p.congested(7.)
        for i in range(8,22):
            p.update(i,dict(seq=i,received=59,age=10,loss=0),20,3,60,60,60)
        self.assertEqual(p.scale,.5)
        for i in range(22,38):
            p.update(i,dict(seq=i,received=59,age=10,loss=0),20,3,60,60,60)
        self.assertEqual(p.scale,1.)

    def test_assembly_sample_not_available_after_page_stops_using_many_packets(self):
        p = Pressure()
        p.congested(0.)
        for i in range(1,7):
            p.update(i,dict(seq=i,received=30,assembly=.4,bitrate=2),20,5,60,30,30)
        self.assertEqual(p.scale,.5)
        for i in range(7,26):
            p.update(i,dict(seq=i,received=30,age=25),20,4,60,30,30)
        self.assertEqual(p.scale,1.)

    def test_uhd_does_not_jump_to_sixteen_times_the_pixel_count(self):
        p = Pressure()
        p.congested(0.)
        def smooth(n):
            return p.update(n,dict(seq=n,received=53,age=20,assembly=.08,bitrate=2.5),
                            20,5,60,60,60,3840*2160)
        for n in range(1,6):
            smooth(n)
        self.assertEqual(p.scale,.65)
        p.congested(6.)
        for n in range(7,23):
            smooth(n)
            self.assertEqual(p.scale,.5)
        last = 960*540
        for n in range(23,70):
            if smooth(n):
                w,h=Profile("2160").fit(3840,2160,p.scale)
                self.assertLess(w*h,last*2.05)
                last=w*h
        self.assertEqual(last,3840*2160)

    def test_closed_lid_slow_codec_recovers_without_confusing_it_with_loss(self):
        p = Pressure()
        for i in range(6):
            r = dict(seq=i,age=32,received=8,loss=0,ice=8,latency=18)
            p.update(i,r,8,124,60,11,8)
            self.assertEqual(p.scale,1. if i==0 else .8)
        self.assertEqual(p.reason,'编码负载')
        self.assertTrue(p.update(6,dict(seq=6,received=8),8,105,60,10,8))
        self.assertEqual(p.scale,.65)
        for i in range(7,16):
            p.update(i,dict(seq=i,age=22,received=12,loss=0),8,8,60,12,12)
        self.assertEqual(p.scale,.65)
        for i in range(16,35):
            p.update(i,dict(seq=i,age=22,received=24,loss=0),8,8,60,12,24)
        self.assertEqual(p.scale,1.)

    def test_delayed_single_packet_cannot_force_reconfiguration(self):
        p = Pressure()
        for i in range(40):
            self.assertFalse(p.backpressure(i*.01))
        self.assertEqual(p.scale,1.)
        self.assertLess(p.local_until,9)
        self.assertFalse(p.backpressure(12))
        self.assertTrue(p.backpressure(13))
        self.assertEqual(p.scale,.8)
        p.congested(14)
        self.assertFalse(p.backpressure(18))
        self.assertEqual(p.scale,.5)

    def test_quiet_page_with_stale_encoder_measurement_stays_at_full_resolution(self):
        p = Pressure()
        for i in range(12):
            r = dict(seq=i,age=120,received=2,loss=0,ice=12)
            self.assertFalse(p.update(i,r,12,182,60,0,2))
        self.assertEqual(p.scale,1.)
        self.assertLess(p.local_until,0)

    def test_pacing_returns_to_requested_rate_and_keys_are_immediate(self):
        from engine.frames import Latest,SampleClock
        source = Latest(60)
        source.limit_until = 8.
        self.assertEqual(source.cadence(7.5),15)
        self.assertEqual(source.cadence(8.),60)
        cadence = SampleClock()
        cadence.note(5.,60,1)
        a,b = cadence.bounds(5.,60,busy=True)
        self.assertGreaterEqual(a-5.,.066)
        self.assertGreaterEqual(b,a)
        self.assertEqual(cadence.bounds(5.,60,urgent=True,busy=True)[0],5.)
        self.assertLess(cadence.bounds(5.,60)[0]-5.,.0167)

    def test_a_quiet_page_is_not_congestion(self):
        p = Pressure()
        for i in range(40):
            r=dict(seq=i,age=620,received=2,loss=0,nack=0,buffer=460,movie=True)
            self.assertFalse(p.update(i,r,18,1,60,0,2))
        self.assertEqual(p.scale,1)


class Sender(IsolatedAsyncioTestCase):
    async def test_packets_still_have_normal_retransmission(self):
        stream = Stream(lambda:True,lambda _:None)
        stream.accepted = 7
        stream.process = SimpleNamespace(returncode=None)
        stream.push = Mock()
        resend = AsyncMock()
        sender = SimpleNamespace(_retransmit=resend)
        stream.bind(sender)
        with patch("engine.stream.time",SimpleNamespace(monotonic=lambda:5)):
            for seq in range(200):
                await sender._retransmit(seq)
        self.assertEqual(resend.await_count,200)
        stream.push.assert_called_once_with(dict(op="burst"))
        self.assertEqual(stream.bursts,1)
        stream.process = None
        stream.stop()
        await stream.shutdown
