"""Test the temporary cap with a frozen local clock, never the real power plan."""
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from engine import power


class LocalClock(datetime):
    current = None

    @classmethod
    def now(cls):
        return cls.current


class Deadline(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name)
        self.marker = self.state/"cpu-full-until.local"
        self.marker.write_text("2027-01-03T00:00:00",encoding="ascii")
        self.enabled = self.state/"cpu-hours.enabled"
        self.enabled.touch()
        LocalClock.current = datetime(2027,1,1,17,17)

    @patch("engine.power.dt.datetime",LocalClock)
    def test_restart_and_midnight(self):
        targets = []
        def processor(goal):
            targets.append(goal)
            return goal,goal
        with patch.object(power,"processor",processor):
            plan = power.Power(self.state,None)
            plan.cycle()
            self.assertEqual(plan.info()["fullUntil"],"2027-01-03T00:00:00")
            LocalClock.current = datetime(2027,1,1,23)
            plan.cycle()
            LocalClock.current = datetime(2027,1,2,7,55)
            plan = power.Power(self.state,None)
            plan.cycle()
            LocalClock.current = datetime(2027,1,2,23,59,59)
            self.assertFalse(plan.restore_due())
            plan.cycle()
            LocalClock.current = datetime(2027,1,3)
            self.assertTrue(plan.restore_due())
            plan.cycle()
            self.assertFalse(plan.restore_due())
            self.assertIsNone(plan.info()["fullUntil"])
            LocalClock.current = datetime(2027,1,4,22,30)
            plan = power.Power(self.state,None)
            plan.cycle()
            LocalClock.current = datetime(2027,1,5,7,59)
            plan.cycle()
            LocalClock.current = datetime(2027,1,5,8)
            plan.cycle()
        self.assertEqual(targets,[100,100,100,100,25,5,5,25])

    def test_untrusted_or_older_marker(self):
        for raw in ("","bad","2027-01-01","2027-01-04","2027-01-02T00:00:00Z",
                    "2027-01-02T06:45","2032-01-01"):
            self.marker.write_text(raw,encoding="ascii")
            self.assertIsNone(power.full_speed_until(self.state,LocalClock.current))

    @patch("engine.power.dt.datetime",LocalClock)
    def test_no_schedule_no_override(self):
        self.enabled.unlink()
        with patch.object(power,"processor",return_value=(50,50)) as read:
            plan = power.Power(self.state,None)
            plan.cycle()
            read.assert_called_once_with(None)
            self.assertIsNone(plan.info()["fullUntil"])
