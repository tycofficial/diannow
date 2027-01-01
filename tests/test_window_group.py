"""Window membership, input routing, composition and media timing invariants."""
from __future__ import annotations

from contextlib import ExitStack
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase,TestCase
from unittest.mock import Mock,patch

import numpy as np

from engine import windows as win
from engine.controls import InputDesk
from engine.frames import Latest
from engine.layers import LayerStack,OverlayFrames
from engine.layout import Target
from engine.session import Session
from engine.stream import Stream
from engine.window_group import Layer,WindowGroup,discover,fit_layer,owner_reaches


class Linked(IsolatedAsyncioTestCase):
    def setUp(self):
        exit_stack = ExitStack()
        self.addCleanup(exit_stack.close)
        self.main = win.App(11,80,"Weixin","","QtQWindowIcon")
        self.owner = {12:11,13:12,17:11}
        self.proc = {11:80,12:80,13:80,14:81,15:85,16:80,17:92,18:82}
        self.kind = {11:"QtQWindowIcon",12:"#32770",13:"Preview",14:"WeType.NativeCandidate.Direct2D.v2",
                     15:"WeType.NativeCandidate.Decoration.v2",16:"Chat",17:"Unrelated",18:"WebContents"}
        self.fs = {80:r"C:\Program Files\Tencent\Weixin\Weixin.exe",
                   81:r"C:\Program Files\Tencent\WeType\3.0\wetype_renderer.exe",
                   82:r"D:\app\xplugin\plugins\RadiumWMPF\123\runtime\WeChatAppEx.exe",
                   92:r"C:\Other.exe"}
        self.z = [14,15,17,16,13,12]
        self.front = 13
        self.disabled = set()
        self.gone = set()
        self.area = win.Box(-160,30,500,420)
        self.boxes = {11:self.area,12:win.Box(-124,100,406,312),
                      13:win.Box(475,100,600,200),14:win.Box(-10,410,845,59)}
        for name,fn in {
            "related":lambda h,k:self.owner.get(h),"pid":self.proc.get,
            "is_window":lambda h:h in self.proc and h not in self.gone,
            "visible":lambda h:h not in self.gone,"minimized":lambda h:False,
            "cloaked":lambda h:False,"foreground":lambda:self.front,"style":lambda h,i:0,
            "enabled":lambda h:h not in self.disabled,"class_name":self.kind.get,
            "window_box":lambda h:self.boxes.get(h,win.Box(-80,60,300,180)),
            "process_path":lambda p:self.fs.get(p,""),"thread_of":lambda h,_:self.proc.get(h),
        }.items():
            exit_stack.enter_context(patch.object(win,name,fn))
        exit_stack.enter_context(patch("engine.window_group.above",lambda h:self.z))
        self.group = WindowGroup(self.main)

    def reveal(self):
        self.group.revise(self.group.inspect(),31,2)
        self.assertTrue(self.group.present(31,39))
        return self.group

    def test_owned_nested_file_picker_and_only_wechat_ime(self):
        g = self.reveal()
        self.assertEqual([r.app.hwnd for r in g.layers],[12,13,14])
        self.assertEqual(g.foremost_popup().app.hwnd,13)
        self.assertEqual(g.key_app().hwnd,13)
        self.front = 17
        self.assertEqual([r.app.hwnd for r in g.inspect()[1]],[12,13])
        self.front = 11
        self.fs[81] = r"C:\other\wetype_renderer.exe"
        self.assertFalse(any(x.ime for x in g.inspect()[1]))
        self.owner[12] = 13
        self.assertFalse(owner_reaches(12,{11}))

    def test_unowned_chat_only_after_app_activity_and_plugin_path(self):
        self.front = 16
        self.z = [16,17]
        self.assertFalse(self.group.inspect()[1])
        self.group.note({"do":"tap"})
        self.group.revise(self.group.inspect(),1,1)
        self.assertEqual([r.app.hwnd for r in self.group.layers],[16])
        self.front = 11
        self.assertEqual(len(discover(self.main,self.group.links,False)[1]),1)
        self.z = [18]
        self.front = 18
        self.assertEqual(len(discover(self.main,(),True)[1]),1)
        self.fs[82] = r"C:\Temp\WeChatAppEx.exe"
        self.assertFalse(discover(self.main,(),True)[1])
        self.fs[82] = self.fs[80]
        self.assertFalse(discover(self.main,(),True)[1])

    def test_standard_menu_and_ime_require_matching_focus(self):
        self.z = [16,14]
        self.kind[16] = "#32768"
        self.front = 11
        self.assertEqual(len(self.group.inspect()[1]),2)
        self.front = 17
        self.assertFalse(self.group.inspect()[1])

    def test_modal_ime_and_offscreen_click_mapping(self):
        g = self.reveal()
        self.disabled = {11,12}
        a = self.area
        with self.assertRaises(RuntimeError):
            g.route(a,a.x+1,a.y+1,39)
        item = g.foremost_popup()
        d = item.dest
        x,y = d.point(1,0)
        hit,m,n,ime = g.route(a,a.x+x,a.y+y,39)
        self.assertEqual((hit.hwnd,m,n,ime),(13,*item.source.point(1,0),False))
        with patch.object(win,"front_at",return_value=13):
            self.assertEqual(g.cursor(a,m,n),(a.x+x,a.y+y))
        x,y = g.layers[-1].dest.point(.3,.5)
        self.assertTrue(g.route(a,a.x+x,a.y+y,39)[3])
        self.front = 17
        with self.assertRaises(PermissionError):
            g.route(a,a.x+x,a.y+y,39)
        self.front = 13
        self.gone.add(14)
        with self.assertRaises(RuntimeError):
            g.route(a,a.x+x,a.y+y,39)

    def test_stale_or_invisible_layer_never_clicks_through(self):
        g = self.reveal()
        a = self.area
        r = g.foremost_popup()
        x,y = r.dest.point(.5,.5)
        self.assertFalse(g.present(31,17))
        self.assertFalse(g.present(32,39))
        self.assertTrue(g.present(31,33))
        with self.assertRaises(RuntimeError):
            g.route(a,a.x+x,a.y+y,33)
        self.z = []
        g.revise(g.inspect(),31,3)
        with self.assertRaises(RuntimeError):
            g.route(a,a.x+x,a.y+y,None)
        self.assertTrue(g.present(31,48))
        with self.assertRaises(RuntimeError):
            g.route(a,a.x+x,a.y+y,39)
        self.assertEqual(g.route(a,a.x+x,a.y+y,48)[0],self.main)

    async def test_scoped_close_and_keys_never_sent_to_parent(self):
        g = self.reveal()
        self.disabled = {11,12}
        target = Target("window",app=self.main,group=g)
        allowed = lambda:True
        session = NS(target=target,control=allowed,can_input=allowed,changing=False,video=NS(accepted=31))
        desk = InputDesk(allowed)
        with patch("engine.controls.dispatch") as send,patch.object(win,"post",return_value=1) as post:
            self.assertEqual(desk._focus(target),13)
            desk.handle(target,dict(op="key",do="combo",codes=["MetaLeft","Space"]))
            send.assert_called_once()
            self.assertEqual(len(send.call_args.args[0]),4)
            def close(mark):
                return Session.command(session,dict(op="windowAction",action="closePopup",mark=mark))
            with self.assertRaises(RuntimeError):
                await close(38)
            await close(39)
            post.assert_called_once_with(13,0x10,0,0)
            self.gone.add(13)
            with self.assertRaises(RuntimeError):
                await close(39)
            self.assertEqual(post.call_count,1)

    def test_drag_point_uses_the_actual_layer(self):
        g = self.reveal()
        t = Target("window",app=self.main,group=g)
        desk = InputDesk(lambda:True)
        r = g.foremost_popup()
        x,y = r.dest.point(.5,.5)
        msg = dict(op="pointer",do="tap",mark=39,u=x/499,v=y/419)
        with patch("engine.controls.coordinate",return_value=None),patch.object(desk,"_direct") as local:
            desk.handle(t,msg)
            self.assertEqual(local.call_args.args[:3],(r.app,*r.point(x,y)))
        with patch("engine.controls.coordinate",return_value=object()),patch.object(win,"front_at",return_value=17),patch("engine.controls.dispatch") as send:
            desk.handle(t,msg)
            send.assert_not_called()

    def test_panel_fit_including_signed_coordinates(self):
        for box in (win.Box(-600,-300,1250,670),win.Box(0,0,720,1280),win.Box(98,19,405,300)):
            for child in (win.Box(-1000,8,600,200),win.Box(0,1000,900,780),win.Box(77,-49,160,51)):
                for ime in (True,False):
                    r = Layer(self.main,child,fit_layer(box,child,ime),ime)
                    d = r.dest
                    self.assertTrue(0<=d.x<d.x+d.width<=box.width and 0<=d.y<d.y+d.height<=box.height)
                    for corner in [(0,0),(1,1),(1,0),(0,1)]:
                        self.assertEqual(r.point(*d.point(*corner)),child.point(*corner))


class Pixels(TestCase):
    def test_overlay_only_wakes_static_base_and_restores_without_mutation(self):
        base = Latest()
        base.publish(np.zeros((36,64,4),dtype=np.uint8))
        before = base.newest
        overlay = OverlayFrames(25,base)
        overlay.publish(np.full((8,16,4),175,dtype=np.uint8))
        self.assertGreater(base.newest.number,before.number)
        self.assertIs(base.newest.pixels,before.pixels)
        primary = NS(box=base,target=NS(app=NS(available=lambda:True)))
        stack = LayerStack(primary)
        layers = ((NS(frame=lambda:overlay.newest),(31,7,30,17)),)
        stack.snapshot = (8,(64,36),layers)
        image,mark = stack.mix(base.newest)
        self.assertEqual(mark,129)
        self.assertEqual(image.pixels[10,40,0],175)
        self.assertEqual(image.pixels[10,1,0],0)
        self.assertFalse(base.newest.pixels.any())
        self.assertFalse(image.pixels.flags.writeable)
        self.assertIs(stack.mix(base.newest)[0],image)
        stack.snapshot = (9,(64,36),())
        self.assertIs(stack.mix(base.newest)[0],base.newest)


class Timing(IsolatedAsyncioTestCase):
    async def test_marker_sent_after_actual_video_and_scoped_by_ticket(self):
        stream = Stream(lambda:True,lambda:None)
        stream.accepted = 51
        stream.decodable = lambda *_:True
        stream.on_layers = Mock()
        stream.marks.sender = NS(_RTCRtpSender__rtp_timestamp=32)
        stream.events.put_nowait((51,20,b"frame",None,17))
        await stream.recv()
        stream.on_layers.assert_not_called()
        stream.marks.sender._RTCRtpSender__rtp_timestamp = 8971
        stream.events.put_nowait((51,37,b"next",None,32))
        await stream.recv()
        stream.on_layers.assert_called_once_with(51,17,8971)
        stream.accepted = 52
        stream.events.put_nowait((52,50,b"third",None,0))
        await stream.recv()
        self.assertEqual(stream.on_layers.call_count,1)
        stream.stop()
