"""No desktop, network, camera, or system input required."""
import sys
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

from engine.capture import Capture
from engine.frames import Pressure
from engine.host import Host
from engine.session import Session
from engine.stream import Stream
from engine.worker import unpack


class PointerDelivery(TestCase):
    def test_esc_and_new_source_reject_delayed_motion_without_losing_buttons(self):
        s = Session.__new__(Session)
        s.input = NS(release=Mock(), reveal_plan=lambda *_: None)
        s.target = object()
        s.video = NS(accepted=4)
        s.changing = s.moving_window = False
        s.queued_inputs = []
        s.can_input = lambda: True
        s.deliver_input = Mock()
        s.viewer_input(dict(op="key",do="clear",seq=12))
        s.viewer_input(dict(op="pointer",do="move",frameTicket=4,seq=11))
        s.viewer_input(dict(op="pointer",do="move",frameTicket=3,seq=13))
        s.deliver_input.assert_not_called()
        s.input.release.assert_called_once()
        for seq, action in ((14,"move"),(10,"release"),(15,"press")):
            s.viewer_input(dict(op="pointer",do=action,frameTicket=4,seq=seq))
        self.assertEqual([c.args[1]["do"] for c in s.deliver_input.call_args_list],
                         ["move","release","press"])
        s.viewer_input(dict(op="pointer",do="move",seq=16))
        self.assertEqual(s.deliver_input.call_count,4)

    def test_pointer_capture_is_local_to_the_negotiated_viewer_and_source(self):
        monitor = NS(name="test",number=1)
        screen = dict(screen="test",mode="desktop",localCursor=True)
        app = dict(mode="window",hwnd=991,pid=993,localCursor=True,**{"class":"test"})
        factory = Mock()
        with patch("engine.worker.win.screens",return_value=[monitor]), \
             patch("engine.worker.win.remote_only",return_value=True), \
             patch("engine.worker.win.App",return_value=NS(hwnd=991,available=lambda: True)), \
             patch.dict(sys.modules,{"windows_capture":NS(WindowsCapture=factory)}):
            for spec, floating, expected in (
                (screen,False,False), (app,False,False), (dict(screen,mode="isolated"),False,True),
                (dict(screen,localCursor=False),False,True), (dict(screen,localCursor=1),False,True),
                (dict(app,localCursor=False),True,False), (dict(mode="desktop",screen="test"),False,True)
            ):
                cap = Capture(unpack(spec),60,lambda:True,"WGC",floating=floating)
                cap.graphics()
                self.assertIs(factory.call_args.kwargs["cursor_capture"],expected)


def healthy():
    v = Stream(lambda:True,Mock())
    v.accepted = v.report_ticket = 5
    v.process = NS(returncode=None)
    v.last_image = v.delivered = v.report_at = 9.9
    v.data = dict(sourceState="motion",encodeMs=10.1,sourceFps=11.,newFrameFps=11.)
    v.ease = Mock()
    return v


class PressureEvidence(TestCase):
    def test_busy_cpu_only_paces_the_viewer_that_fell_behind(self):
        fast, lagging = healthy(),healthy()
        lagging.data.update(sourceFps=60,newFrameFps=18)
        sessions = {n:NS(video=v,can_send=lambda:True,changing=False)
                    for n,v in enumerate((fast,lagging))}
        host = NS(sessions=sessions,cpu_sample=(0,100),hot_since=6.,paced_at=-100,note=Mock())
        with patch("engine.host.system_ticks",side_effect=[(0,200),(0,300)]):
            Host.protect_control(host,10.,0.)
            fast.ease.assert_not_called()
            lagging.ease.assert_called_once()
            fast.last_image = fast.delivered = fast.report_at = 13.95
            Host.protect_control(host,14.,140.)
            fast.ease.assert_called_once()

    def test_motion_compared_to_real_source_and_recent_reports_only(self):
        v=healthy()
        self.assertTrue(v.keeping_up(10.))
        v.data.update(sourceFps=60,newFrameFps=59.8)
        self.assertTrue(v.keeping_up(10.))
        for changes in (dict(waiting_key=True),dict(pipe_ms=120),dict(report_ticket=6),
                        dict(report_at=7),dict(delivered=8),dict(last_image=8)):
            with patch.multiple(v,**changes):
                self.assertFalse(v.keeping_up(10.))
        v.data.update(encodeMs=87.)
        self.assertFalse(v.keeping_up(10.))
        v.data.update(sourceState="still",newFrameFps=0.)
        self.assertTrue(v.keeping_up(10.))

    def test_transient_pressure_expires_early_but_hard_limits_survive(self):
        p=Pressure()
        self.assertFalse(p.backpressure(1.))
        self.assertLess(p.local_until,3.)
        self.assertTrue(p.backpressure(2.))
        self.assertLess(p.local_until,7.)
        p.capacity(10,19.,100.)
        p.backpressure(10.05)
        self.assertGreaterEqual(p.local_until,14.)
        self.assertGreaterEqual(p.drain_until,12.6)
