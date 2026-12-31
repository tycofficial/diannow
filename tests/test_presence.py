"""Pairing-local ephemeral presence. No live devices or public endpoints."""
from types import SimpleNamespace as NS
import time
import unittest

from engine.presence import devices, identify, label


class Presence(unittest.TestCase):
    def setUp(self):
        self.host = NS(sessions={},guard=NS(mode="control"),power=NS(parked=False))

    def enter(self, token, name=None, verified=True):
        s = NS(host=self.host,device=token,authenticated=verified,ended=False,
               joined=time.monotonic()-30,activity=time.monotonic(),
               hidden=False,pending_park=None,want_video=True,slot=0,
               target=NS(mode="window",title="private title"),form="",display_name="")
        s.current = lambda: s.authenticated and not s.ended
        self.host.sessions[len(self.host.sessions)] = s
        identify(s,"iphone",name)
        return s

    def test_only_verified(self):
        a,b,c = self.enter("pair-a","手机甲"),self.enter("pair-b","手机乙"),self.enter("pair-c","未配对",False)
        self.assertEqual(devices(c),[])
        self.assertFalse(c.slot)
        for first,second in ((a,b),(b,a)):
            rows = devices(first)
            self.assertEqual([r["name"] for r in rows],[first.display_name,second.display_name])
            self.assertEqual([r["mine"] for r in rows],[True,False])
            self.assertEqual([r["mode"] for r in rows],["window","window"])
            self.assertTrue(all(set(r)=={"number","kind","name","mine","mode","seconds","visit"} for r in rows))
            self.assertNotIn("pair-",str(rows))
            self.assertNotIn("private title",str(rows))
        self.host.guard.mode="locked"
        self.assertEqual(devices(a)[1]["mode"],"ready")

    def test_multiple_tabs_replacement_and_time(self):
        a,b=self.enter("A","设备甲"),self.enter("B","我的设备")
        b.since-=120
        b.hidden=True
        second=self.enter("B")
        self.assertEqual(b.visit,second.visit)
        self.assertEqual(second.display_name,"我的设备")
        self.assertEqual(devices(a)[1]["mode"],"window")
        identify(second,"ipad","改名")
        self.assertEqual(b.display_name,"改名")
        b.ended=True
        self.assertGreaterEqual(devices(a)[1]["seconds"],120)
        self.assertEqual(len(devices(a)),2)
        second.activity-=14
        self.assertEqual(devices(a)[1]["mode"],"waiting")
        second.ended=True
        self.assertEqual(len(devices(a)),1)
        c=self.enter("C")
        self.assertEqual(c.slot,b.slot)
        self.assertNotEqual(c.visit,b.visit)
        self.assertFalse(c.display_name)

    def test_names(self):
        self.assertEqual(label("   手机\u202e乙\x00  2    "),"手机乙 2")
        self.assertEqual(label("字"*100),"字"*24)
        self.assertEqual(label(12),"")
        s=self.enter("A")
        identify(s,{"bogus":1},"   ")
        self.assertEqual((s.form,s.display_name),("iphone",""))
