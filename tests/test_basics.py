import asyncio
import datetime as dt
import json
import secrets
import sys
import tempfile
import time
import unittest
from pathlib import Path

import numpy as np

from engine import access, windows
from engine.frames import Profile,Latest,Pressure,SampleClock
from engine.layout import Viewport,Bounds,narrow_browser
from engine.power import scheduled,Emergency
from engine.storage import Transfers,safe_name
from engine.guard import Guard
from engine.sound import Cushion,UNIT
from engine.channels import human
from engine.ice import direct_offer


class Scheduling(unittest.TestCase):
    def test_clock_overnight(self):
        monday = dt.datetime(2026,12,28)
        for day in range(7):
            for hour,minute in ((7,59),(8,0),(11,20),(22,29),(22,30),(23,59)):
                value = scheduled(monday+dt.timedelta(days=day,hours=hour,minutes=minute))
                if hour==7:
                    self.assertEqual(value,[25,5,5,5,5,5,25][day])
                elif (hour,minute)>=(22,30):
                    self.assertEqual(value,([5]*5+[25,25])[day])
                else:
                    self.assertEqual(value,25)

    def test_confirmation(self):
        ctrl = Emergency()
        token = ctrl.prepare()["token"]
        self.assertTrue(ctrl.confirm(token))
        with self.assertRaises(ValueError):
            ctrl.confirm(token)

    def test_privacy_transition(self):
        changes = []
        g = Guard(lambda:False,changes.append)
        g._apply(True)
        self.assertEqual(g.mode,"locked")
        g.opened = False
        g._apply(True)
        g.opened = True
        g._apply(True)
        g._apply(False)
        self.assertEqual(changes,["control","view","locked"])
        self.assertEqual(g.epoch,3)


class Pictures(unittest.TestCase):
    def test_tiers(self):
        self.assertEqual(Profile("576").fit(2560,1440),(1024,576))
        self.assertEqual(Profile("576").fit(1440,2560),(576,1024))
        self.assertEqual(Profile("1440").fit(1920,1080),(1920,1080))
        self.assertEqual(Profile("1080").fit(999,651),(998,650))
        self.assertEqual(Profile("480").fit(800,600),(640,480))
        with self.assertRaises(ValueError):
            Profile("1080",10000)

    def test_viewports(self):
        for a,b in [(285,534),(1004,620),(1140,379),(704,978),(1240,810),(2100,720),(328,657)]:
            for zoom in (.75,1,1.6):
                x,y = Viewport(a,b,zoom).fit()
                self.assertLess(abs(x/y/(a/b)-1),.012)
        self.assertLess(Viewport(1340,810,1.2).fit()[0],Viewport(1340,810,1).fit()[0])

    def test_dpi_and_explicit_pixels(self):
        view = Viewport(1004,620,1.2)
        self.assertEqual(view.fit(density=1.5),(1255,775))
        for w,h in ((1280,720),(720,1280)):
            for tier,edge in (("576",1024),("1080",1920),("1440",2560),("2160",2560)):
                request = dict(width=w,height=h,zoom=1.25,pixels=tier)
                v = Viewport.parse(request,tier)
                self.assertEqual(max(v.fit(density=1.5)),edge)
                self.assertEqual(v.fit(density=1.5),v.fit(density=1.))
                self.assertAlmostEqual(v.fit()[0]/v.fit()[1],w/h,places=2)
                with self.assertRaises(ValueError):
                    Viewport.parse(request,"480")
        for invalid in (None,True,[],"9000"):
            with self.assertRaises(ValueError):
                Viewport.parse(dict(width=320,height=540,pixels=invalid),"1080")

    def test_limits_redistribute_height_and_width(self):
        view=Viewport(704,978,1.2)
        proposed=view.fit(density=1.5)
        limited=Bounds(view,proposed).refine(proposed,(880,1097))
        self.assertEqual(limited,(790,1097))
        self.assertLess(abs(limited[0]/limited[1]-704/978),.001)
        view=Viewport(1004,620,pixels="1440")
        proposed=view.fit()
        limit=Bounds(view,proposed)
        w,h=limit.refine(proposed,(1936,1097))
        self.assertEqual(h,1097)
        self.assertLess(abs(w/h-1004/620),.001)
        self.assertIsNone(limit.refine((w,h),(1920,1097)))
        view=Viewport(285,534)
        result=Bounds(view,(360,675)).refine((360,675),(464,675))
        self.assertEqual(result,(464,869))

    def test_phone_layout_bounded_and_optional(self):
        work = windows.Box(0,0,1920,1010)
        app = windows.App(1,1,"chrome","Page","Chrome_WidgetWin_1")
        for param in (None,[],1,"yes"):
            with self.assertRaises(ValueError):
                Viewport.parse(dict(width=285,height=534,compact=param))
        for view in (Viewport(285,534),Viewport(720,534,compact=True),
                     Viewport(285,534,pixels="1080",compact=True),Viewport(160,800,compact=True)):
            self.assertIsNone(narrow_browser(app,view,work,1.5))
        view = Viewport.parse(dict(width=285,height=534,compact=True))
        w,h = narrow_browser(app,view,work,1.5)
        self.assertLess(h,work.height)
        self.assertGreaterEqual(w/1.5,326)
        self.assertLess(abs(w/h-285/534),.001)
        for name,kind in (("chrome","other"),("other","Chrome_WidgetWin_1")):
            other = windows.App(1,1,name,"Page",kind)
            self.assertIsNone(narrow_browser(other,view,work,1.5))

    def test_titlebar_comes_from_same_window(self):
        from engine.surface import window_edges,cover_edges
        original = np.full((290,590,4),183,np.uint8)
        edges = window_edges(original,(3,41,581,288))
        original[:] = 0
        direct = np.full_like(original,37)
        self.assertTrue(cover_edges(direct,edges))
        self.assertTrue((direct[41:288,3:581] == 37).all())
        direct[41:288,3:581] = 183
        self.assertTrue((direct == 183).all())
        self.assertFalse(cover_edges(direct[8:],edges))
        self.assertIsNone(window_edges(original,(0,0,4,4)))
        self.assertIsNone(window_edges(original,None))
        self.assertEqual(window_edges(original,(-1,-1,600,300))[1],[])

    def test_latest_only(self):
        value = [3.]
        pix = np.zeros((24,28,4),np.uint8)
        box = Latest(60,lambda:value[0])
        for i in range(17):
            value[0] += 1/60
            pix[:]=i
            self.assertTrue(box.publish(pix,i+1))
            self.assertFalse(box.publish(pix,i+1))
        pix[:]=125
        item = box.pick(0,0,value[0]+1)
        self.assertEqual((item.pixels[0,0,0],item.number),(16,17))
        self.assertFalse(item.pixels.flags.writeable)
        box.close()
        self.assertIsNone(box.pick(0,0,0))

    def test_static_progress_is_not_motion(self):
        from engine.surface import equal_pixels
        pix = np.zeros((17,31,4), np.uint8)
        box = Latest(60)
        self.assertTrue(box.publish(pix))
        self.assertTrue(equal_pixels(pix, box.latest))
        for _ in range(800):
            box.unchanged()
        self.assertEqual((box.serial, box.observations), (1,801))
        pix[16,30,2] = 1
        self.assertFalse(equal_pixels(pix, box.latest))
        self.assertFalse(equal_pixels(pix[:,::-1,:], box.latest))
        box.close()
        box.unchanged()
        self.assertEqual(box.observations, 801)

    def test_static_is_not_lost(self):
        at=[0.]
        box=Latest(60,lambda:at[0])
        self.assertEqual(box.state(),"waiting")
        box.publish(np.zeros((24,28,4),np.uint8))
        self.assertEqual(box.state(),"motion")
        at[0]=2.
        self.assertEqual(box.state(),"waiting")
        box.unchanged()
        self.assertEqual(box.state(),"still")
        at[0]=2.1
        box.publish(np.ones((24,28,4),np.uint8))
        self.assertEqual(box.state(),"motion")
        box.close()
        self.assertEqual(box.state(),"waiting")

    def test_genuine_pressure_only(self):
        p = Pressure()
        for s in range(10):
            p.update(s,dict(seq=s,ice=5,latency=5100),None,6,60,2,2)
        self.assertEqual(p.scale,1)
        for s in range(10,14):
            p.update(s,dict(seq=s,loss=9),90,5,60,60,56)
        self.assertLess(p.scale,1)
        for s in range(14,22):
            p.update(s,dict(seq=s,loss=0),5,7,60,60,60)
        self.assertEqual(p.scale,1)

    def test_no_sleep_debt(self):
        clock = SampleClock()
        for i in range(1,181):
            clock.note(i/60,60,i)
            earliest,last = clock.bounds(i/60+.008,60)
            self.assertLessEqual(earliest,(i+1)/60)
            self.assertGreater(last,earliest)
        clock.note(8.,60,182)
        self.assertLess(clock.next,8.019)

    def test_request_interrupts_a_parked_encoder(self):
        import threading
        from engine.video import Video
        v = Video(lambda:True)
        try:
            src=Latest(60)
            src.publish(np.zeros((24,28,4),np.uint8))
            v.switch(src,"window")
            for trigger in (v.request_key,lambda:v.profile(Profile("576",30))):
                v.refresh.clear()
                early=time.perf_counter()
                t=threading.Timer(.02,trigger)
                t.start()
                try:
                    pic=src.pick(1,early,early+1.,v.refresh)
                    self.assertTrue(v.refresh.is_set())
                    self.assertIs(pic,src.latest)
                    self.assertLess(time.perf_counter()-early,.6)
                finally:
                    t.join()
        finally:
            v.stop()

    def test_static_ramp_is_interruptible(self):
        clock = SampleClock()
        clock.note(1.,60,2)
        holds = []
        for idx in range(1,60):
            start, end = clock.bounds(clock.last,60)
            holds.append(end-clock.last)
            self.assertLess(start-clock.last, 1/60)
            self.assertFalse(clock.note(end,60,2))
        self.assertLess(holds[2],.1)
        self.assertAlmostEqual(holds[-1],.45)
        self.assertTrue(clock.note(clock.last+.017,60,3))
        self.assertLess(clock.bounds(clock.last,60)[1]-clock.last,.05)

    def test_underrun(self):
        buf = Cushion(2)
        buf.put(b'\x07'*UNIT)
        self.assertEqual(buf.take(),bytes(UNIT))
        buf.put(b'\x0b'*UNIT)
        self.assertEqual(buf.take(),b'\x07'*UNIT)
        self.assertEqual(buf.take(),b'\x0b'*UNIT)
        gap = buf.take()
        self.assertEqual(gap[:4],b'\x0b'*4)
        self.assertEqual(gap[96*4:],bytes(UNIT-96*4))
        self.assertEqual(buf.take(),bytes(UNIT))
        self.assertTrue(buf.priming)
        self.assertEqual(buf.starved,1)
        buf.put(b'\x06'*(60*UNIT))
        self.assertLessEqual(len(buf.content),buf.ceiling)
        restarted = buf.take()
        self.assertEqual(restarted[:4],bytes(4))
        self.assertEqual(restarted[96*4:],b'\x06'*(UNIT-96*4))
        self.assertEqual(buf.take(),b'\x06'*UNIT)
        buf.clear()
        self.assertEqual(buf.take(),bytes(UNIT))

    def test_dedicated_virtual_only(self):
        a = windows.Box(0,0,1366,768)
        b = windows.Box(1366,0,1366,768)
        main = windows.Screen("main",True,False,1,a,a,60)
        clone = windows.Screen("mirror",False,True,2,a,a,60)
        own = windows.Screen("own",False,True,3,b,b,60)
        self.assertFalse(windows.remote_only(clone,[main,clone]))
        self.assertTrue(windows.remote_only(own,[main,clone,own]))

    def test_direct(self):
        sdp = "\r\n".join(("v=0","a=group:BUNDLE 0 1 2","m=video","a=candidate:1 1 udp 3 192.168.4.2 5012 typ host",
                          "a=candidate:2 1 udp 4 test.local 12000 typ host","a=candidate:3 1 udp 4 127.0.0.1 40000 typ relay",
                          "a=end-of-candidates","m=audio","m=application",""))
        result = direct_offer(sdp)
        self.assertIn("192.168.4.2",result)
        self.assertNotIn("relay",result)
        self.assertNotIn("test.local",result)
        self.assertNotIn("end-of-candidates",result)
        self.assertNotIn("candidate:",direct_offer(sdp,paired=False))

    def test_first_connection_mapping(self):
        # Pure text parsing. No sockets or DNS.
        stanza=["v=0","a=group:BUNDLE 0 1 2","m=video"]
        for i,(host,port,kind) in enumerate([("192.168.7.2",4242,"srflx"),("127.0.0.1",55000,"srflx"),
                ("169.254.3.4",53000,"srflx"),("100.64.1.2",32238,"srflx"),("example.test",54400,"srflx"),
                ("224.0.0.1",34100,"srflx"),("1.1.1.1",53,"srflx"),("1.1.1.1",45321,"relay"),
                ("1.1.1.1",42222,"host"),("1.1.1.1",52555,"srflx"),("1.1.1.1",52556,"srflx")]):
            stanza.append(f"a=candidate:{i} 1 udp 3 {host} {port} typ {kind}")
        text=direct_offer("\r\n".join(stanza+["m=audio","m=application",""]),paired=False)
        self.assertEqual(text.count("a=candidate:"),1)
        self.assertIn("52555 typ srflx",text)


class Storage(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.fs = Transfers(self.folder)

    def test_batch(self):
        f = self.fs
        for _ in range(2):
            f.start([dict(name="文档.doc",size=3),dict(name="空.txt",size=0),dict(name="文档.doc",size=2)])
            self.assertEqual(len(f.catalogue()),_*3)
            f.chunk(b"ABC")
            f.chunk(b"12")
            name = f.commit()["name"]
            self.assertIn("3 项文件",name)
            self.assertEqual((self.folder/name/"文档 (1).doc").read_bytes(),b"12")
        self.assertEqual(len(f.catalogue()),6)

    def test_names(self):
        for candidate in ("aux.txt","../text","a:b","c:/test",r"..\test","abc","NUL"," a.",""):
            if candidate=="abc":
                self.assertEqual(safe_name(candidate),"abc")
            else:
                with self.assertRaises(ValueError):
                    safe_name(candidate)

    def test_partial(self):
        f = self.fs
        f.start([dict(name="a.txt",size=15)])
        f.chunk(b"hi")
        with self.assertRaises(ValueError):
            f.commit()
        f.cancel()
        self.assertEqual(list(self.folder.iterdir()),[])

    def test_single(self):
        f = self.fs
        (self.folder/"doc").write_text("keep")
        f.start([dict(name="doc",size=3)])
        f.chunk(b"abc")
        self.assertEqual(f.commit()["name"],"doc (1)")
        self.assertEqual((self.folder/"doc").read_text(),"keep")
        received = f.catalogue()
        token = next(item["id"] for item in received if item["name"]=="doc (1)")
        reader,n,name = f.download(token)
        with reader:
            self.assertEqual(reader.read(),b"abc")
            self.assertEqual(n,3)


if __name__=="__main__":
    unittest.main()
