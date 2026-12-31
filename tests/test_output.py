"""All writes use isolated switches. No audio service or power APIs invoked."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from engine.output import Speakers,built_in
from engine.power import Power


class Routes:
    def __init__(self):
        self.active = set()

    def request(self,owner,flow):
        self.active.add(owner)

    def release(self,owner,flow):
        self.active.discard(owner)


class Quiet(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name)
        self.flags = {"muted":True,"active":False}
        self.calls = []
        self.routes = Routes()

    def toggle(self,key,value=None):
        if value is not None:
            self.calls.append((key,value))
            self.flags[key] = value
        return self.flags[key]

    def power(self):
        fake = Speakers(self.path,lambda:list(self.flags),self.toggle)
        return Power(self.path,self.routes,speakers=fake)

    def test_exact_selection(self):
        self.assertTrue(built_in("扬声器","Realtek(R) Audio"))
        self.assertTrue(built_in("Speakers","Realtek HD"))
        self.assertFalse(built_in("Headphones","Realtek HD"))
        self.assertFalse(built_in("Speakers","VB-Audio Virtual Cable"))

    def test_restore_only_changed(self):
        p = self.power()
        info=p.set("quiet",screen=False)
        self.assertEqual(info["mutedSpeakers"],2)
        self.assertTrue(all(self.flags.values()))
        p.set("deep",screen=False)
        p.set("quiet",screen=False)
        self.assertEqual(self.calls,[("active",True)])
        self.assertNotIn("active",(self.path/"pro-speaker-restore.json").read_text())
        # A new process still knows precisely which device it had muted.
        p=self.power()
        with patch("engine.power.processor",return_value=[5,5]):
            p.initialize()
        self.assertEqual(p.info()["mode"],"quiet")
        p.set("normal",screen=False)
        p.set("normal",screen=False)
        self.assertEqual(self.calls,[("active",True),("active",False)])
        self.assertEqual(self.flags,{"muted":True,"active":False})

    def test_missing_output(self):
        p = self.power()
        p.set("deep",screen=False)
        self.flags.pop("active")
        self.assertTrue(p.set("normal",screen=False)["audioWarning"])
        self.flags["active"]=True
        self.assertIsNone(p.set("normal",screen=False)["audioWarning"])
        self.assertFalse(self.flags["active"])
        self.assertTrue(self.flags["muted"])

    def test_upgrade_stays_parked(self):
        (self.path/"status.json").write_text(json.dumps(dict(quietPower=dict(standby=True))))
        p = self.power()
        with patch("engine.power.processor",return_value=[25,25]):
            p.initialize()
        self.assertTrue(p.active and p.parked)
        self.assertTrue(all(self.flags.values()))
        self.assertEqual(p.limit,25)

    def test_unsaved_mode(self):
        p = self.power()
        with patch("engine.power.atom",side_effect=OSError()),self.assertRaises(OSError):
            p.set("quiet",screen=False)
        self.assertFalse(p.active or self.routes.active or self.calls)
