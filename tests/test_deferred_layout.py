"""Simulate asynchronous native/DWM size reports without touching a real app."""
import contextlib
from types import SimpleNamespace as Item
from unittest import TestCase
from unittest.mock import patch

from engine import layout
from engine import windows as win


class DeferredWindow(TestCase):
    def setUp(self):
        self.elapsed = 0.
        self.sent = []
        self.frame = win.Box(32,32,840,880)
        self.work = win.Box(0,0,1600,1024)
        self.view = layout.Viewport(1200,720)
        self.app = Item(hwnd=1,kind="test",available=lambda:True)
        self.pixel = 1.
        self.fixed = False
        self.allowed = True
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        def wait(dt):
            self.elapsed += dt
        def post(_,box,**kw):
            self.sent.append(box)
            return True
        def bounds(*_):
            return self.box()
        stack.enter_context(patch.object(layout,"time",Item(monotonic=lambda:self.elapsed,sleep=wait)))
        for field,fn in dict(maximized=lambda _:False,minimized=lambda _:False,activate=lambda _:None,
                             style=lambda *_:0 if self.fixed else 0x40000,
                             window_density=lambda _:self.pixel,reposition=post,window_box=bounds).items():
            stack.enter_context(patch.object(win,field,fn))

    def box(self):
        return self.frame

    def run_fit(self):
        return layout.adjust(self.app,self.view,self.work,lambda:self.allowed)

    def test_delayed_size_and_immediate_move(self):
        def delayed():
            if not self.sent:
                return self.frame
            box=self.sent[-1]
            if self.elapsed<.310:
                return win.Box(box.x,box.y,self.frame.width,self.frame.height)
            return box
        self.box=delayed
        self.assertEqual(self.run_fit(),"")
        self.assertEqual(len(self.sent),2)
        self.assertEqual(self.sent[0],self.sent[1])
        self.assertLess(self.elapsed,.42)

    def test_fast_path_and_dpi_change(self):
        def moved():
            if not self.sent:
                return self.frame
            self.pixel=1.25
            return self.sent[-1]
        self.box=moved
        self.assertEqual(self.run_fit(),"")
        self.assertEqual(len(self.sent),2)
        self.assertEqual(self.sent[-1].width,1500)
        self.assertLess(self.elapsed,.1)

    def test_constraints_real_and_fake(self):
        self.fixed=True
        self.assertIn("应用限制",self.run_fit())
        self.assertFalse(self.sent)
        self.fixed=False
        self.assertIn("应用限制",self.run_fit())
        self.assertLessEqual(len(self.sent),3)
        self.assertLess(self.elapsed,1.13)

    def test_permission_lost_while_waiting(self):
        def gone():
            if self.sent:
                self.allowed=False
            return self.frame
        self.box=gone
        with self.assertRaises(RuntimeError):
            self.run_fit()
        self.assertEqual(len(self.sent),1)

    def test_minimized_restore_to_max_and_remax_after_activation(self):
        state = ['minimized']
        original = win.Position()
        original.flags = 2
        original.show = 2
        original.normal.right = 907
        seen=[]
        def posted(hwnd,ptr):
            placement=ptr._obj
            seen.append((placement.flags,placement.show,placement.normal.right))
            state[0]='normal'
            return True
        def activate(_):
            state[0]='maximized'
        self.box=lambda:self.sent[-1] if self.sent else self.frame
        with patch.object(win,"window_position",return_value=original), \
             patch.object(win,"set_place",side_effect=posted), \
             patch.object(win,"activate",side_effect=activate), \
             patch.object(win,"show_async") as show, \
             patch.object(win,"minimized",side_effect=lambda _:state[0]=='minimized'), \
             patch.object(win,"maximized",side_effect=lambda _:state[0]=='maximized'):
            self.assertEqual(self.run_fit(),"")
            self.assertEqual(state[0],'normal')
            self.assertTrue(self.view.matches(self.box()))
            self.assertEqual(seen,[(4,1,907),(4,1,907)])
            self.assertEqual((original.flags,original.show),(2,2))
            self.assertTrue(win.restore_window(self.app,original))
            self.assertEqual(seen[-1],(6,2,907))
            show.assert_not_called()

    def test_stuck_maximized_window_does_not_teach_wrong_dimensions(self):
        with patch.object(win,'maximized',return_value=True), \
             patch.object(win,'request_normal',return_value=True), \
             patch.object(win,'show_async') as show:
            self.assertIn('还原窗口',self.run_fit())
            self.assertFalse(self.sent)
            self.assertLess(self.elapsed,.6)
            show.assert_called_once_with(self.app.hwnd,9)

    def test_no_normal_placement_after_permission_loss(self):
        self.allowed=False
        with patch.object(win,'maximized',return_value=True), \
             patch.object(win,'request_normal') as normal:
            with self.assertRaises(RuntimeError):
                self.run_fit()
            normal.assert_not_called()

    def test_same_aspect_smaller_source_does_not_verify_pixel_mode(self):
        view = layout.Viewport(1112,834,pixels="1440")
        self.assertTrue(layout.Viewport(1112,834).matches(win.Box(0,0,800,600)))
        self.assertFalse(view.matches(win.Box(0,0,800,600)))
        self.assertTrue(view.matches(win.Box(0,0,1920,1440)))

    def test_actual_dimensions_instead_of_requested_viewport(self):
        self.assertFalse(self.view.matches(self.frame))
        self.assertTrue(self.view.matches(win.Box(10,10,1000,598)))
        self.assertFalse(self.view.matches(win.Box(0,0,0,0)))
