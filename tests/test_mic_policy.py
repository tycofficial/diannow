"""Mocked tests for single-device mic blocking and dual-device mic routing.

All Windows audio routing and PortAudio streams are mocked in memory.
No real audio devices, COM calls, registry writes, or personal data are used.
"""
from __future__ import annotations

import json
import secrets
import tempfile
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

from engine import endpoints, mic_policy
from engine.channels import human
from engine.endpoints import Router
from engine.frames import Profile
from engine.session import Session
from engine.sound import Audio, Cushion


class FakeEndpointEnv:
    """In-memory stand-in for engine.endpoints route/defaults/select."""

    def __init__(self):
        self.cables = {0: "{0.0.0.00000000}.hifi-cable", 1: "{0.0.1.00000000}.vb-cable"}
        self.current = {
            0: ["spk-0", "spk-1", "spk-2"],
            1: ["mic-0", "mic-1", "mic-2"],
        }
        self.route_calls: list[int] = []
        self.defaults_calls: list[int] = []
        self.select_calls: list[tuple[str, int]] = []
        self.fail_select_at: tuple[str, int] | None = None

    def route(self, flow: int) -> str:
        self.route_calls.append(flow)
        return self.cables[flow]

    def defaults(self, flow: int) -> list[str]:
        self.defaults_calls.append(flow)
        return list(self.current[flow])

    def select(self, id_: str, role: int) -> None:
        self.select_calls.append((id_, role))
        if self.fail_select_at == (id_, role):
            raise RuntimeError("模拟切换设备失败")
        flow = 1 if id_.startswith("{0.0.1.") or id_.startswith("mic-") else 0
        self.current[flow][role] = id_


class FakePort:
    """In-memory Port stand-in; never touches pyaudiowpatch or real devices."""

    def __init__(self, role: str, allowed, *, open_error: Exception | None = None):
        self.role = role
        self.allowed = allowed
        self.open_error = open_error
        self.data = Cushion(1)
        self.underruns = 0
        self.running = False
        self.closed = False
        self.last_tick = time.monotonic()

    def open(self):
        if self.open_error is not None:
            raise self.open_error
        if not self.allowed():
            raise PermissionError()
        self.running = True

    def close(self):
        self.running = False
        self.closed = True
        self.data.clear()


class FakeHost:
    def __init__(self, path: Path, *, mode: str = "control", quiet: bool = False):
        self.path = Path(path)
        self.router = Router()
        self.sessions: dict[str, FakeSession] = {}
        self.guard = NS(mode=mode, epoch=1)
        self.power = NS(
            active=quiet,
            parked=False,
            info=lambda: dict(mode="quiet" if self.power.active else "normal"),
        )
        self.notes: list[dict] = []
        self._flow_seq = 0

    def next_flow(self) -> int:
        self._flow_seq += 1
        return self._flow_seq

    def high_priority(self) -> bool:
        return False

    def note(self, event: str, reason: str | None = None, **extra) -> None:
        self.notes.append(dict(ev=event, reason=reason, **extra))


class FakeSession:
    """Minimal Session harness exercising real Session.state and Session.command."""

    def __init__(
        self,
        host: FakeHost,
        device: str,
        *,
        authenticated: bool = True,
        port_factory=None,
    ):
        self.host = host
        self.device = device
        self.owner = secrets.token_hex(12)
        self.connection = NS(flow=host.next_flow(), classify=lambda _req: None)
        self.authenticated = authenticated
        self.ended = False
        self.transport_lost = False
        self.pending_park = None
        self.epoch = host.guard.epoch
        self.slot = 0
        self.form = ""
        self.display_name = ""
        self.joined = time.monotonic()
        self.activity = time.monotonic()
        self.hidden = False
        self.needs_selection = False
        self.changing = False
        self.want_video = True
        self.target = NS(mode="desktop", detached=False, app=None)
        self.selected = "desktop"
        self.tier = Profile()
        self.stats = {}
        self.rx = {}
        self.permissions: dict[str, float] = {}
        self.video = NS(accepted=1, local_cursor=False, metrics=lambda: dict(videoActive=True))
        self.sent: list[dict] = []
        factory = port_factory or (lambda role, allowed: FakePort(role, allowed))
        self.audio = Audio(
            host.router,
            self.owner,
            lambda: self.control() and not self.hidden and not self.needs_selection,
            factory,
            speaker_allowed=lambda: not self.host.power.active,
        )
        host.sessions[self.owner] = self

    def current(self) -> bool:
        return Session.current(self)

    def control(self) -> bool:
        return Session.control(self)

    def can_send(self) -> bool:
        return Session.can_send(self)

    def require(self, purpose: str) -> None:
        return Session.require(self, purpose)

    def state(self) -> dict:
        return Session.state(self)

    async def command(self, req: dict) -> dict:
        return await Session.command(self, req)

    def send(self, data: dict) -> bool:
        if self.authenticated and not self.ended and not self.transport_lost:
            self.sent.append(data)
            return True
        return False

    async def close(self) -> None:
        self.ended = True
        await self.audio.close()
        self.host.sessions.pop(self.owner, None)


class MicPolicyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.env = FakeEndpointEnv()
        self.host = FakeHost(self.root)
        self._sessions: list[FakeSession] = []
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(endpoints, "route", side_effect=self.env.route))
        stack.enter_context(patch.object(endpoints, "defaults", side_effect=self.env.defaults))
        stack.enter_context(patch.object(endpoints, "select", side_effect=self.env.select))

    async def asyncTearDown(self):
        for session in list(self._sessions):
            await session.close()
        self._sessions.clear()
        self._tmp.cleanup()

    def make_session(
        self,
        device: str,
        *,
        host: FakeHost | None = None,
        authenticated: bool = True,
        port_factory=None,
    ) -> FakeSession:
        session = FakeSession(
            host or self.host,
            device,
            authenticated=authenticated,
            port_factory=port_factory,
        )
        self._sessions.append(session)
        return session

    def write_rule(self, content: str | bytes) -> Path:
        path = self.root / mic_policy.RULE_FILE
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")
        return path

    async def test_single_mac_blocked_only_locks_first_and_keeps_other_media_alive(self):
        mac1_id = "d-" + "1" * 32
        phone_id = "d-" + "2" * 32
        mac2_id = "d-" + "3" * 32

        mac1 = self.make_session(mac1_id)
        phone = self.make_session(phone_id)

        # Before config exists: both devices can enable desktop audio and mic.
        s1 = await mac1.command(dict(op="state", form="mac", deviceLabel="Alice's MacBook"))
        s2 = await phone.command(dict(op="state", form="iphone", deviceLabel="Phone A"))
        self.assertFalse(s1["micBlocked"])
        self.assertFalse(s2["micBlocked"])

        await mac1.command(dict(op="audio", role="desktop", enabled=True))
        await mac1.command(dict(op="audio", role="mic", enabled=True))
        await phone.command(dict(op="audio", role="desktop", enabled=True))
        await phone.command(dict(op="audio", role="mic", enabled=True))
        self.assertIsNotNone(mac1.audio.output)
        self.assertIsNotNone(mac1.audio.input)
        self.assertIsNotNone(phone.audio.input)

        # Configure block rule for Mac, then trigger state identification on Mac 1.
        self.write_rule("Mac\n")
        state = await mac1.command(dict(op="state", form="mac", deviceLabel="Alice's MacBook"))
        self.assertTrue(state["micBlocked"])
        self.assertIsNone(state["microphone"])
        self.assertIsNone(mac1.audio.input)
        # Video, desktop sound, session state, and other device stay untouched.
        self.assertIsNotNone(mac1.audio.output)
        self.assertTrue(mac1.audio.output.running)
        self.assertTrue(mac1.want_video)
        self.assertFalse(mac1.ended)
        self.assertIsNotNone(phone.audio.input)
        self.assertTrue(phone.audio.input.running)
        self.assertFalse(phone.state()["micBlocked"])
        self.assertEqual(phone.sent, [])
        self.assertEqual(
            mac1.sent,
            [dict(event="micBlocked", blocked=True, text=mic_policy.BLOCKED_ERROR)],
        )

        # Enabling mic on Mac 1 must be rejected with the exact user-facing error.
        with self.assertRaises(RuntimeError) as ctx:
            await mac1.command(dict(op="audio", role="mic", enabled=True))
        self.assertEqual(str(ctx.exception), "这台设备已被主机停用麦克风")
        self.assertEqual(human(ctx.exception), "这台设备已被主机停用麦克风")
        self.assertIsNone(mac1.audio.input)
        self.assertIsNotNone(mac1.audio.output)

        # Lock file stores only irreversible digests, never plaintext device ID, name, or rule.
        lock_file = self.root / mic_policy.LOCK_FILE
        self.assertTrue(lock_file.is_file())
        raw_lock = lock_file.read_text(encoding="utf-8")
        lock_data = json.loads(raw_lock)
        self.assertEqual(set(lock_data), {"version", "salt", "rule", "device"})
        self.assertNotIn(mac1_id, raw_lock)
        self.assertNotIn("Alice", raw_lock)
        self.assertNotIn("Mac", raw_lock)

        # Second Mac on the same host must NOT be affected by the single-device lock.
        mac2 = self.make_session(mac2_id)
        s3 = await mac2.command(dict(op="state", form="mac", deviceLabel="Studio Mac"))
        self.assertFalse(s3["micBlocked"])
        self.assertEqual(mac2.sent, [])
        await mac2.command(dict(op="audio", role="mic", enabled=True))
        self.assertIsNotNone(mac2.audio.input)
        self.assertTrue(mac2.audio.input.running)
        self.assertTrue(phone.audio.input.running)

        # Audit notes must contain only non-identifying flow and allowed/blocked/busy status.
        policy_notes = [row for row in self.host.notes if row["ev"] == "mic-policy"]
        self.assertTrue(policy_notes)
        for row in policy_notes:
            self.assertEqual(set(row), {"ev", "reason", "flow"})
            self.assertIn(row["reason"], ("allowed", "blocked", "busy"))
            self.assertIs(type(row["flow"]), int)
        notes_text = json.dumps(policy_notes, ensure_ascii=False)
        for secret_val in (mac1_id, phone_id, mac2_id, "Alice", "Studio", "Mac", "Phone"):
            self.assertNotIn(secret_val, notes_text)

    async def test_empty_display_name_uses_form_fallback_only_when_empty(self):
        self.write_rule("Mac")
        named = self.make_session("d-" + "4" * 32)
        unnamed = self.make_session("d-" + "5" * 32)

        # Non-empty display_name does not fall back to form="mac".
        s_named = await named.command(dict(op="state", form="mac", deviceLabel="客厅工作台"))
        self.assertFalse(s_named["micBlocked"])
        await named.command(dict(op="audio", role="mic", enabled=True))
        self.assertIsNotNone(named.audio.input)

        # Empty/whitespace display_name falls back to form="mac" and locks this device.
        s_unnamed = await unnamed.command(dict(op="state", form="mac", deviceLabel="   "))
        self.assertTrue(s_unnamed["micBlocked"])
        with self.assertRaises(RuntimeError) as ctx:
            await unnamed.command(dict(op="audio", role="mic", enabled=True))
        self.assertEqual(str(ctx.exception), "这台设备已被主机停用麦克风")

    async def test_reconnect_rename_restart_rule_change_and_delete_recovery(self):
        mac_id = "d-" + "a" * 32
        ipad_id = "d-" + "b" * 32
        self.write_rule("Mac")

        first = self.make_session(mac_id)
        self.assertTrue((await first.command(dict(op="state", form="mac", deviceLabel="My Mac")))["micBlocked"])
        await first.close()

        # Simulate host restart: startup check loads persisted digest immediately.
        restarted = FakeHost(self.root)
        reconnected = self.make_session(mac_id, host=restarted)
        self.assertTrue(reconnected.state()["micBlocked"])

        # Renaming device and changing form on reconnect cannot bypass the lock.
        renamed_state = await reconnected.command(dict(op="state", form="win", deviceLabel="Office PC"))
        self.assertTrue(renamed_state["micBlocked"])
        self.assertEqual(
            reconnected.sent,
            [dict(event="micBlocked", blocked=True, text=mic_policy.BLOCKED_ERROR)],
        )
        with self.assertRaises(RuntimeError) as ctx:
            await reconnected.command(dict(op="audio", role="mic", enabled=True))
        self.assertEqual(str(ctx.exception), "这台设备已被主机停用麦克风")

        # Changing the rule text unbinds the old lock and binds the new rule's first match.
        self.write_rule("iPad")
        self.assertFalse(reconnected.state()["micBlocked"])
        ipad = self.make_session(ipad_id, host=restarted)
        self.assertTrue((await ipad.command(dict(op="state", form="ipad", deviceLabel="My iPad")))["micBlocked"])
        await reconnected.command(dict(op="audio", role="mic", enabled=True))
        self.assertIsNotNone(reconnected.audio.input)
        await reconnected.command(dict(op="audio", role="mic", enabled=False))

        # Deleting mic-block-label.txt clears the lock file and restores mic access.
        (self.root / mic_policy.RULE_FILE).unlink()
        self.assertFalse(ipad.state()["micBlocked"])
        self.assertFalse((self.root / mic_policy.LOCK_FILE).exists())
        await ipad.command(dict(op="audio", role="mic", enabled=True))
        self.assertIsNotNone(ipad.audio.input)

    async def test_rule_validation_and_unauthenticated_never_lock(self):
        # Unauthenticated or provisional r-... sessions must never lock.
        self.write_rule("Mac")
        unauth = self.make_session("d-" + "6" * 32, authenticated=False)
        unauth.form = "mac"
        unauth.display_name = "MacBook"
        self.assertFalse(await mic_policy.on_identified(unauth))
        provisional = self.make_session("r-" + "7" * 32, authenticated=True)
        provisional.form = "mac"
        provisional.display_name = "MacBook"
        self.assertFalse(await mic_policy.on_identified(provisional))
        self.assertFalse((self.root / mic_policy.LOCK_FILE).exists())

        # Invalid rule formats are treated as no rule.
        for bad in (b"", b"   \r\n", b"Mac\niPad\n", ("M" * 25).encode(), b"\xff\xfe"):
            self.write_rule(bad)
            self.assertEqual(mic_policy.read_rule(self.root), "")

        # UTF-8 BOM + single line up to 24 chars is accepted.
        self.write_rule(b"\xef\xbb\xbf  Mac  \r\n")
        self.assertEqual(mic_policy.read_rule(self.root), "Mac")
        self.write_rule("字" * 24)
        self.assertEqual(mic_policy.read_rule(self.root), "字" * 24)

    async def test_dual_mic_third_rejected_and_default_switch_only_at_edges(self):
        dev_a = self.make_session("d-" + "a" * 32)
        dev_b = self.make_session("d-" + "b" * 32)
        dev_c = self.make_session("d-" + "c" * 32)

        # First device in: switches default capture device once.
        await dev_a.command(dict(op="audio", role="mic", enabled=True))
        self.assertEqual(self.env.current[1], [self.env.cables[1]] * 3)
        self.assertEqual(len(self.env.select_calls), 3)

        # Second distinct device in: allowed without touching Windows defaults again.
        await dev_b.command(dict(op="audio", role="mic", enabled=True))
        self.assertEqual(len(self.env.select_calls), 3)
        self.assertTrue(dev_a.audio.input.running and dev_b.audio.input.running)

        # Third distinct device: explicitly rejected and logged as busy; active two unaffected.
        with self.assertRaises(Router.BusyError) as ctx:
            await dev_c.command(dict(op="audio", role="mic", enabled=True))
        self.assertIn("两台设备", human(ctx.exception))
        self.assertIsNone(dev_c.audio.input)
        self.assertTrue(dev_a.audio.input.running and dev_b.audio.input.running)
        self.assertEqual(self.env.current[1], [self.env.cables[1]] * 3)
        busy_notes = [n for n in self.host.notes if n["ev"] == "mic-policy" and n["reason"] == "busy"]
        self.assertEqual(len(busy_notes), 1)
        self.assertEqual(busy_notes[0]["flow"], dev_c.connection.flow)

        # First device exits: second still active -> default NOT restored yet.
        await dev_a.command(dict(op="audio", role="mic", enabled=False))
        self.assertEqual(self.env.current[1], [self.env.cables[1]] * 3)
        self.assertEqual(len(self.env.select_calls), 3)

        # Third device can now acquire the freed 2nd slot without re-switching defaults.
        await dev_c.command(dict(op="audio", role="mic", enabled=True))
        self.assertEqual(len(self.env.select_calls), 3)

        # Second device exits: third still active -> default still NOT restored.
        await dev_b.command(dict(op="audio", role="mic", enabled=False))
        self.assertEqual(self.env.current[1], [self.env.cables[1]] * 3)

        # Last device exits: default capture device is restored to original.
        await dev_c.command(dict(op="audio", role="mic", enabled=False))
        self.assertEqual(self.env.current[1], ["mic-0", "mic-1", "mic-2"])
        self.assertEqual(len(self.env.select_calls), 6)

    async def test_same_device_two_tabs_no_preemption_and_no_release_of_holder(self):
        dev_a = "d-" + "d" * 32
        dev_b = "d-" + "e" * 32
        tab1 = self.make_session(dev_a)
        tab2 = self.make_session(dev_a)
        other = self.make_session(dev_b)

        await tab1.command(dict(op="audio", role="mic", enabled=True))
        self.assertEqual(len(self.host.router.owners[1]), 1)

        # Second tab of the same device must be rejected and must NOT release tab1.
        with self.assertRaises(Router.BusyError) as ctx:
            await tab2.command(dict(op="audio", role="mic", enabled=True))
        self.assertIn("其他页面", human(ctx.exception))
        self.assertIsNone(tab2.audio.input)
        self.assertEqual(self.host.router.owners[1], {tab1.owner})
        self.assertTrue(tab1.audio.input.running)
        self.assertEqual(self.env.current[1], [self.env.cables[1]] * 3)

        # Closing failed tab2 must not affect tab1's lease.
        await tab2.close()
        self.assertEqual(self.host.router.owners[1], {tab1.owner})
        self.assertTrue(tab1.audio.input.running)

        # Another distinct device can still take the 2nd slot alongside tab1.
        await other.command(dict(op="audio", role="mic", enabled=True))
        self.assertEqual(self.host.router.owners[1], {tab1.owner, other.owner})

        # Blocking dev_a via another tab closes tab1's active mic without touching other device.
        tab3 = self.make_session(dev_a)
        self.write_rule("Mac")
        await tab3.command(dict(op="state", form="mac", deviceLabel="MacBook"))
        self.assertIsNone(tab1.audio.input)
        self.assertTrue(other.audio.input.running)
        self.assertEqual(self.host.router.owners[1], {other.owner})
        self.assertTrue(any(m.get("event") == "micBlocked" for m in tab1.sent))
        self.assertTrue(any(m.get("event") == "micBlocked" for m in tab3.sent))
        self.assertEqual(other.sent, [])

    async def test_failure_cleanup_for_port_open_and_partial_select(self):
        # 1. Partial select() failure on first device rolls back role 0 cleanly.
        self.env.fail_select_at = (self.env.cables[1], 1)
        dev1 = self.make_session("d-" + "8" * 32)
        with self.assertRaises(RuntimeError):
            await dev1.command(dict(op="audio", role="mic", enabled=True))
        self.assertEqual(self.env.current[1], ["mic-0", "mic-1", "mic-2"])
        self.assertFalse(self.host.router.owners[1])
        self.assertIsNone(self.host.router.previous[1])
        self.assertIsNone(self.host.router.selected[1])
        self.env.fail_select_at = None

        # 2. Port.open() failure on sole device restores default capture device.
        failing_single = self.make_session(
            "d-" + "9" * 32,
            port_factory=lambda role, allowed: FakePort(role, allowed, open_error=OSError("port boom")),
        )
        with self.assertRaises(OSError):
            await failing_single.command(dict(op="audio", role="mic", enabled=True))
        self.assertEqual(self.env.current[1], ["mic-0", "mic-1", "mic-2"])
        self.assertFalse(self.host.router.owners[1])

        # 3. Port.open() failure on 2nd device releases only itself, never 1st device.
        await dev1.command(dict(op="audio", role="mic", enabled=True))
        failing_second = self.make_session(
            "d-" + "f" * 32,
            port_factory=lambda role, allowed: FakePort(role, allowed, open_error=OSError("second boom")),
        )
        with self.assertRaises(OSError):
            await failing_second.command(dict(op="audio", role="mic", enabled=True))
        self.assertEqual(self.host.router.owners[1], {dev1.owner})
        self.assertTrue(dev1.audio.input.running)
        self.assertEqual(self.env.current[1], [self.env.cables[1]] * 3)

        # Freed slot 2 can immediately be taken by a healthy 2nd device.
        dev2 = self.make_session("d-" + "0" * 32)
        await dev2.command(dict(op="audio", role="mic", enabled=True))
        self.assertEqual(self.host.router.owners[1], {dev1.owner, dev2.owner})

    async def test_flow0_and_speaker_protections_preserved(self):
        # flow=0 still allows >2 devices simultaneously and restores only on last exit.
        sessions = [self.make_session("d-" + str(i) * 32) for i in range(1, 4)]
        for s in sessions:
            await s.command(dict(op="audio", role="desktop", enabled=True))
        self.assertEqual(len(self.host.router.owners[0]), 3)
        self.assertEqual(self.env.current[0], [self.env.cables[0]] * 3)
        for s in sessions[:-1]:
            await s.command(dict(op="audio", role="desktop", enabled=False))
        self.assertEqual(self.env.current[0], [self.env.cables[0]] * 3)
        await sessions[-1].command(dict(op="audio", role="desktop", enabled=False))
        self.assertEqual(self.env.current[0], ["spk-0", "spk-1", "spk-2"])

        # Physical speaker still requires accessory grant and stays blocked in quiet mode.
        s0 = sessions[0]
        with self.assertRaises(ValueError):
            await s0.command(dict(op="audio", role="speaker", enabled=True))
        s0.permissions["speaker"] = time.monotonic() + 300
        self.host.power.active = True
        with self.assertRaises(RuntimeError) as ctx:
            await s0.command(dict(op="audio", role="speaker", enabled=True))
        self.assertIn("静音模式", str(ctx.exception))
        self.assertIsNone(s0.audio.input)


if __name__ == "__main__":
    unittest.main()
