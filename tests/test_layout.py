"""Window handoff tests independent of the real desktop."""
from contextlib import ExitStack
import ctypes as c
from types import SimpleNamespace as Record
from unittest import TestCase
from unittest.mock import patch

import numpy as np

from engine import windows as win
from engine.capture import Capture
from engine.layout import Layout,Viewport
from engine.surface import cover_edges


class Leases(TestCase):
    def setUp(self):
        self.scope = ExitStack()
        self.addCleanup(self.scope.close)
        self.manager = Layout()
        self.manager.last_attempt = float("inf")
        self.app = Record(hwnd=512,owner=91,kind="Example",available=lambda:True)
        self.approved = True
        self.main = Record(primary=True,virtual=False,name="primary",work=win.Box(0,0,1480,800))
        self.view = Viewport(816,640)
        self.saved = win.Position()
        self.saved.show = 3
        self.scope.enter_context(patch.object(win,"screens",return_value=[self.main]))
        self.scope.enter_context(patch.object(win,"window_position",return_value=self.saved))
        self.scope.enter_context(patch.object(win,"remote_only",return_value=False))
        self.scope.enter_context(patch.object(win,"minimized",return_value=True))
        self.adjust = self.scope.enter_context(patch("engine.layout.adjust",return_value=""))
        self.place = self.scope.enter_context(patch.object(win,"set_place",return_value=True))

    def open(self,user="one"):
        return self.manager.application(user,self.app,self.view,lambda:self.approved)

    def test_resize_failure_does_not_drop_ownership(self):
        item = self.open()
        self.adjust.side_effect = RuntimeError("in transition")
        with self.assertRaisesRegex(RuntimeError,"transition"):
            self.manager.application("one",self.app,Viewport(390,750),lambda:True)
        self.adjust.side_effect = None
        self.assertEqual(item.view,self.view)
        self.assertIs(self.manager.reserved["one",self.app.hwnd],item)
        self.place.assert_not_called()
        with self.assertRaisesRegex(RuntimeError,"另一台设备"):
            self.open("two")
        self.manager.release("one")
        self.assertIs(self.open("two").app,self.app)

    def test_new_lease_failure_reverts(self):
        self.adjust.side_effect = RuntimeError("unavailable")
        with self.assertRaises(RuntimeError):
            self.open()
        self.place.assert_called_once()
        self.assertFalse(self.manager.windows or self.manager.reserved)

    def test_release_and_minimize_are_one_placement(self):
        original = self.open()
        def issued(hwnd,ptr):
            request = c.cast(ptr,c.POINTER(win.Position)).contents
            self.assertEqual(request.show,2)
            self.assertEqual(request.flags&6,6)
            with self.assertRaisesRegex(RuntimeError,"另一台设备"):
                self.open("two")
            return True
        self.place.side_effect = issued
        self.manager.release("one",original,minimize_if=lambda:True)
        self.place.assert_called_once()
        self.assertEqual((self.saved.show,self.saved.flags),(3,0))
        second = self.open("two")
        self.manager.release("one",original,minimize_if=lambda:True)
        self.assertIs(self.manager.reserved["two",self.app.hwnd],second)
        self.place.assert_called_once()

    def test_no_minimize_after_access_change(self):
        item = self.open()
        def issued(hwnd,ptr):
            request = c.cast(ptr,c.POINTER(win.Position)).contents
            self.assertEqual(request.show,3)
            return True
        self.place.side_effect = issued
        self.manager.release("one",item,minimize_if=lambda:False)
        self.place.assert_called_once()


class FastWindow(TestCase):
    def test_last_single_title_update_before_idle(self):
        events = {}
        class Source:
            def __init__(self,**_):
                pass

            def event(self,fn):
                events[fn.__name__] = fn

            def start_free_threaded(self):
                return Record(stop=lambda:None)

        src = Capture(Record(app=Record(hwnd=10)),60,lambda:True,"WGC")
        src.probe = Record(is_alive=lambda:True,join=lambda *_:None)
        frame = Record(width=440,height=275,timespan=1,frame_buffer=np.full((275,440,4),29,np.uint8))
        with patch.dict("sys.modules",windows_capture=Record(WindowsCapture=Source)), \
                patch.object(win,"client_area",return_value=(1,40,439,274)) as geometry:
            src.graphics()
            send = events["on_frame_arrived"]
            send(frame,src.controller)
            src.direct = True
            src.next_check = float("inf")
            frame.frame_buffer[:40]=153
            frame.timespan += 1
            send(frame,src.controller)
            # Emulate recycling the real callback buffer immediately.
            frame.frame_buffer[:] = 0
            fast = np.full_like(frame.frame_buffer,58)
            self.assertTrue(cover_edges(fast,src.edges))
            self.assertTrue((fast[:40]==153).all())
            self.assertTrue((fast[40:274,1:439]==58).all())
            self.assertFalse(src.box.closed)
            geometry.assert_called_once()
            src.stop()
