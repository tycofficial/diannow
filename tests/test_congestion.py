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
