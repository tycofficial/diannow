"""Coordinate and handoff cases, without delivering input to Windows."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace as Record
from unittest import IsolatedAsyncioTestCase,TestCase
from unittest.mock import patch,Mock

from engine import windows as win
from engine.controls import InputDesk
from engine.layout import Target,Viewport
from engine.session import Session


def surface():
    app = Record(hwnd=333,available=lambda:True)
    return Target('window',app=app,panel=Record(work=win.Box(0,0,1920,1040)),view=Viewport(1280,720))


class RevealPlan(TestCase):
    def setUp(self):
        self.can = True
        self.input = InputDesk(lambda:self.can)
        self.target = surface()
        self.hit = self.enterContext(patch.object(win,"front_at",return_value=None))

    def plan(self,u,v,action="tap"):
        return self.input.reveal_plan(self.target,dict(op="pointer",do=action,u=u,v=v))

    def test_offset_restores_access_to_click_without_zooming(self):
        with patch.object(win,"window_box",return_value=win.Box(0,0,2560,1440)):
            self.assertIsNone(self.plan(.1,.1))
            self.assertEqual(self.plan(.95,.95),(-640,-400))
            self.assertEqual(self.plan(.95,.1,"press"),(-640,0))
        with patch.object(win,"window_box",return_value=win.Box(-640,-400,2560,1440)):
            self.assertEqual(self.plan(0,0),(0,0))
            self.assertIsNone(self.plan(1,1))

    def test_negative_monitor_origin_and_taskbar(self):
        self.target.panel.work = win.Box(-1920,-60,1920,1040)
        with patch.object(win,"window_box",return_value=win.Box(-1920,-60,2560,1440)):
            self.assertEqual(self.plan(.9,.9,"wheel"),(-2560,-460))
            self.assertEqual(self.plan(.1,.99,"double"),(-1920,-460))
        with patch.object(win,"window_box",return_value=win.Box(-1800,-130,640,400)):
            self.assertEqual(self.plan(.5,0),(-1800,-60))

    def test_portrait_window_middle_is_accessible_from_either_end(self):
        for start in (0,-1520):
            rect = win.Box(0,start,1440,2560)
            with patch.object(win,"window_box",return_value=rect):
                for i in range(101):
                    point = self.plan(.25,i/100)
                    dy = point[1] if point else start
                    self.assertTrue(0<=dy+round(2559*i/100)<1040,(start,i,dy))

    def test_visible_taskbar_can_overlap_the_reported_work_area(self):
        self.target.panel.work = win.Box(0,0,1920,1080)
        self.hit.return_value = 444
        boxes = {333:win.Box(0,0,2079,1440),444:win.Box(0,1008,1920,72)}
        with patch.object(win,"class_name",return_value="Shell_TrayWnd"), \
             patch.object(win,"window_box",side_effect=lambda h,*_:boxes[h]):
            self.assertEqual(self.plan(.86,.72,"wheel"),(0,-432))
            self.assertIsNone(self.plan(.86,.72,"move"))
        with patch.object(win,"class_name",return_value="OtherWindow"), \
             patch.object(win,"window_box",side_effect=lambda h,*_:boxes[h]):
            self.assertIsNone(self.plan(.86,.72))

    def test_shift_for_secondary_bar_does_not_resize_or_leave_the_screen(self):
        self.target.panel.work = win.Box(-1920,0,1920,1080)
        self.hit.return_value = 444
        boxes = {333:win.Box(-1920,0,2090,1440),444:win.Box(-1920,0,84,1080)}
        with patch.object(win,"class_name",return_value="Shell_SecondaryTrayWnd"), \
             patch.object(win,"window_box",side_effect=lambda h,*_:boxes[h]):
            self.assertEqual(self.plan(.01,.5,"press"),(-1836,0))
            boxes[444] = win.Box(-1920,0,1920,75)
            self.assertEqual(self.plan(.45,.02,"tap"),(-1920,75))
            boxes[444] = win.Box(-75,0,75,1080)
            self.assertEqual(self.plan(.9,.5,"double"),(-2165,0))

    def test_key_up_does_not_depend_on_foreground_window(self):
        self.input.held["ControlLeft"] = True
        self.input.external["ShiftLeft"] = True
        with patch.object(self.input,"_focus",side_effect=RuntimeError("busy")) as focus, \
             patch("engine.controls.dispatch") as send:
            self.input.keyboard(self.target,dict(do="up",code="ControlLeft"))
            self.input.keyboard(self.target,dict(do="up",code="ShiftLeft"))
            self.input.keyboard(self.target,dict(do="up",code="ControlLeft"))
            self.assertFalse(self.input.held or self.input.external)
            focus.assert_not_called()
            send.assert_called_once()

    def test_never_reposition_without_an_explicit_window_action(self):
        with patch.object(win,"window_box",return_value=win.Box(0,0,2560,1440)):
            for name in ("move","relative","release","clear"):
                self.assertIsNone(self.plan(1,1,name))
            self.input.buttons["left"] = (0,0)
            self.assertIsNone(self.plan(1,1))
            self.input.buttons.clear()
            self.can = False
            self.assertIsNone(self.plan(1,1))
            self.can = True
            self.target.view = None
            self.assertIsNone(self.plan(1,1))
            self.target.mode = "desktop"
            self.target.view = Viewport(1200,720)
            self.assertIsNone(self.plan(1,1))


class Handoff(IsolatedAsyncioTestCase):
    def setUp(self):
        s = self.peer = Session.__new__(Session)
        s.target = surface()
        s.control = lambda:True
        s.hidden = s.changing = False
        s.sizing = None
        s.want_video = True
        s.video = Record(accepted=1)
        s.input = InputDesk(s.can_input)
        s.input.handle = Mock()
        s.moving_window = False
        s.queued_inputs=[]
        s.notice = Mock()
        s.run = lambda fn:setattr(self,"task",asyncio.create_task(fn))
        s.input.reveal_plan = lambda _target,msg:(-640,-400) if msg["do"]=="press" else None
        self.press = dict(op='pointer',do='press',u=.9,v=.9)
        self.release = dict(op='pointer',do='release',u=.9,v=.9)
        self.key = dict(op='key',do='combo',codes=['F8'])

    async def test_up_waits_for_down_and_late_motion_coalesces(self):
        s = self.peer
        async def reveal(*_):
            await asyncio.sleep(0)
        s.input.reveal = reveal
        s.viewer_input(self.press)
        for i in range(100):
            s.viewer_input(dict(op='pointer',do='move',u=i/100,v=.99))
        s.viewer_input(self.release)
        s.input.handle.assert_not_called()
        await self.task
        self.assertEqual([c.args[1]['do'] for c in s.input.handle.call_args_list],['press','move','release'])
        self.assertEqual(s.input.handle.call_args_list[1].args[1]['u'],.99)
        self.assertFalse(s.moving_window)

    async def test_late_input_discarded_on_target_or_permission_change(self):
        s = self.peer
        async def reveal(*_):
            if reason=="replacement":
                s.target = surface()
            elif reason=="guard":
                s.control = lambda:False
            elif reason=="clear":
                s.viewer_input(dict(op="key",do="clear"))
            else:
                s.input.release()
        s.input.reveal = reveal
        for reason in ('replacement','release','clear','guard'):
            s.viewer_input(self.press)
            s.viewer_input(self.release)
            await self.task
            s.input.handle.assert_not_called()
            self.assertFalse(s.queued_inputs)
        s.notice.assert_not_called()

    async def test_typing_through_resize_requires_the_same_live_app(self):
        s = self.peer
        s.sizing = s.target
        s.changing = True
        s.viewer_input(self.key)
        s.viewer_input(self.press)
        self.assertFalse(s.queued_inputs)
        s.sizing = surface()
        s.viewer_input(self.key)
        s.sizing = s.target
        s.hidden = True
        s.viewer_input(self.key)
        s.hidden = False
        s.video.accepted = 0
        s.viewer_input(self.key)
        s.video.accepted = 5
        s.control = lambda:False
        s.viewer_input(self.key)
        s.input.handle.assert_called_once_with(s.target,self.key)

    async def test_keyboard_ingress_stays_ordered_during_window_move_and_fit(self):
        s = self.peer
        async def reveal(*_):
            await asyncio.sleep(.018)
        s.input.reveal = reveal
        s.viewer_input(self.press)
        s.viewer_input(self.release)
        s.viewer_input(self.key)
        s.sizing = s.target
        s.changing = True
        await s.finish_positions(s.target)
        await self.task
        self.assertEqual([c.args[1]['do'] for c in s.input.handle.call_args_list],['press','release','combo'])

    async def test_stuck_move_cancels_old_points_but_preserves_valid_input(self):
        s = self.peer
        gate = asyncio.Event()
        async def reveal(*_):
            await gate.wait()
        s.input.reveal = reveal
        s.input.held["ShiftLeft"] = True
        s.viewer_input(self.press)
        s.viewer_input(self.key)
        s.sizing = s.target
        s.changing = True
        with patch("engine.controls.dispatch") as dispatch:
            await s.finish_positions(s.target)
            self.assertIn("ShiftLeft",s.input.held)
            dispatch.assert_not_called()
            gate.set()
            await self.task
            s.input.handle.assert_called_once_with(s.target,self.key)

    async def test_failed_switch_only_restores_when_the_old_pipeline_is_lost(self):
        from unittest.mock import AsyncMock
        s = self.peer
        old = s.target
        s.host = Record(guard=Record(mode='control'),power=Record(parked=False),schedule_media=Mock())
        s.tier,s.owner = object(),object()
        s.layout = Record(desktop=Mock(return_value=Target("desktop")))
        s.selected,s.explicit_high = "window",False
        s.can_send = s.current = lambda:True
        s.send = s.status = Mock()
        s.video.select = AsyncMock(side_effect=RuntimeError("lost"))
        s.video.generation = 1
        s.retry_at = 0.
        s.pending_repair = False
        s.repair = AsyncMock()
        with self.assertRaisesRegex(RuntimeError,"lost"):
            await s.choose(dict(mode="desktop"))
        self.assertFalse(s.changing or s.pending_repair)
        s.repair.assert_not_called()
        s.video.accepted = 0
        with self.assertRaisesRegex(RuntimeError,"lost"):
            await s.choose(dict(mode="desktop"))
        self.assertFalse(s.changing)
        self.assertIs(s.target,old)
        self.assertEqual(s.selected,"window")
        await self.task
        s.repair.assert_awaited_once_with("select",old,1)

    async def test_silent_refresh_is_transparent_to_first_key(self):
        from unittest.mock import AsyncMock
        s = self.peer
        s.operation = asyncio.Lock()
        s.issues = 0
        s.can_send = lambda:True
        s.host = Record(note=Mock(),guard=Record(mode='control'))
        s.tier = object()
        s.status = s.send = Mock()
        s.video = Record(generation=3,data={},active=True,accepted=3,pause=AsyncMock())
        original = s.input.revision
        async def checking(target, *_args, **_kw):
            s.viewer_input(self.key)
            self.assertTrue(s.can_input())
        s.video.select = checking
        with patch.object(win,'minimized',return_value=False):
            await s.repair('silent',s.target,3)
        self.assertEqual(s.input.revision,original)
        s.input.handle.assert_called_once_with(s.target,self.key)
        s.video.pause.assert_not_called()
        self.assertEqual(s.issues,0)
        s.input.handle.reset_mock()
        async def recovering(target, *_args, **_kw):
            s.viewer_input(self.key)
            self.assertFalse(s.can_input())
        s.video.select = recovering
        with patch.object(win,'minimized',return_value=False):
            await s.repair('source',s.target,3)
        s.input.handle.assert_not_called()
        self.assertGreater(s.input.revision,original)
        self.assertEqual(s.issues,0)


class CaptureConfirmation(IsolatedAsyncioTestCase):
    def test_new_dimensions_restart_the_counter(self):
        import numpy as np
        from engine.frames import Latest
        tick = iter(range(100))
        box = Latest(60,lambda:next(tick))
        self.assertTrue(box.publish(np.zeros((320,640,4),np.uint8)))
        self.assertEqual(box.latest.series,1)
        box.unchanged()
        self.assertEqual(box.latest.series,1)
        self.assertTrue(box.publish(np.ones((320,640,4),np.uint8)))
        self.assertEqual(box.latest.series,2)
        self.assertTrue(box.publish(np.ones((640,320,4),np.uint8)))
        self.assertEqual(box.latest.series,1)

    async def test_stale_or_other_source_does_not_cancel_recovery(self):
        from engine.stream import Stream
        stream = Stream.__new__(Stream)
        stream.accepted = 9
        stream.allowed = lambda:True
        stream.bounds_changed = asyncio.Event()
        for check in ((8,670,400,8.),(9,670,400,6.),(9,670,480,8.)):
            stream.bounds = check
            self.assertFalse(await stream.settled((670,400),7.,timeout=0.))
        job = asyncio.create_task(stream.settled((670,400),7.))
        await asyncio.sleep(0)
        stream.bounds = (9,670,400,7.02)
        stream.bounds_changed.set()
        self.assertTrue(await job)
        stream.allowed = lambda:False
        self.assertFalse(await stream.settled((670,400),7.))
