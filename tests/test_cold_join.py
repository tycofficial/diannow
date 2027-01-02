"""Cold-join parallel media worker prewarm, isolation, cleanup, fallback, and timing tests."""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch

from engine.advisor import Advisor, RunResult
from engine.frames import Profile
from engine.host import Host
from engine.layout import Target
from engine.link import HEADER, payload
from engine.reserve import Reserve
from engine.session import Session
from engine.stream import Stream

PROJECT = Path(__file__).resolve().parents[1]


# Minimal simulated worker process implementing engine/worker.py's exact
# DIANNOW_WAIT_FOR_SESSION="1" waiting handoff and real engine.link.payload
# (!cIIIQ: kind, ticket, len(body), sequence, tick) binary pipe protocol,
# without touching real Windows capture, GPU codecs, or displays.
SIM_WORKER_CODE = r"""
import json, os, sys, time

root = os.environ.get("COLD_TEST_ROOT", "")
if root and root not in sys.path:
    sys.path.insert(0, root)
from engine.link import HEADER, payload

assert HEADER.format == "!cIIIQ", HEADER.format

def emit(kind, ticket, body=b"", seq=0, tick=0):
    sys.stdout.buffer.write(payload(kind, ticket, body, seq, tick))
    sys.stdout.buffer.flush()

def log_marker(marker, line):
    if marker:
        with open(marker, "a", encoding="utf-8") as f:
            f.write(line + "\n")

def touch_signal(path):
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(b"1")
    os.replace(tmp, path)

marker = os.environ.get("COLD_TEST_MARKER", "")
barrier_dir = os.environ.get("COLD_TEST_BARRIER_DIR", "")
delay = float(os.environ.get("COLD_TEST_IMPORT_DELAY", "0"))
idr = b"\x00\x00\x00\x01\x67fmt\x00\x00\x00\x01\x68cfg\x00\x00\x00\x01\x65idr"

try:
    t0 = time.perf_counter()
    log_marker(marker, f"start {t0:.6f} wait={os.environ.get('DIANNOW_WAIT_FOR_SESSION')}")
    emit(b"S", 0, b"bootstrap")

    if barrier_dir:
        touch_signal(os.path.join(barrier_dir, "worker_importing.sig"))
        import_started = os.path.join(barrier_dir, "import_started.sig")
        import_release = os.path.join(barrier_dir, "import_release.sig")
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if os.path.isfile(import_started) and os.path.isfile(import_release):
                log_marker(marker, "barrier_ok")
                break
            time.sleep(0.005)
        else:
            log_marker(marker, "barrier_timeout")
    elif delay > 0:
        time.sleep(delay)

    emit(b"S", 0, b"codec")
    emit(b"S", 0, b"capture-api")
    t1 = time.perf_counter()
    log_marker(marker, f"imported {t1:.6f}")

    if os.environ.get("DIANNOW_WAIT_FOR_SESSION") == "1":
        ch = os.read(0, 1)
        log_marker(marker, f"handoff {ch!r}")
        if ch != b"Y":
            sys.exit(0)

    emit(b"S", 0, b"ready")
    current_ticket = 0
    buf = b""
    while True:
        chunk = os.read(0, 4096)
        if not chunk:
            break
        buf += chunk
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            if not line:
                continue
            cmd = json.loads(line.decode("utf-8"))
            op = cmd.get("op")
            if op == "select":
                log_marker(marker, f"cmd select mode={cmd.get('mode')} screen={cmd.get('screen')}")
                current_ticket = int(cmd["ticket"])
                emit(b"S", current_ticket, b"prepare")
                emit(b"S", current_ticket, b"target")
                emit(b"S", current_ticket, b"capture")
                emit(b"M", current_ticket, {"backend": "Sim", "observations": 1, "sourceState": "motion"})
                emit(b"V", current_ticket, idr, 1, round(time.perf_counter() * 90000))
            elif op == "key" and current_ticket:
                log_marker(marker, "cmd key")
                emit(b"V", current_ticket, idr, 2, round(time.perf_counter() * 90000))
            elif op == "end":
                log_marker(marker, "cmd end")
                sys.exit(0)
            else:
                log_marker(marker, f"cmd {op}")
except (BrokenPipeError, OSError):
    sys.exit(0)
"""


def _touch_signal(path: Path) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(b"1")
    os.replace(tmp, path)


async def launch_sim_worker(module, waiting=False, *, delay=0.0, marker="", barrier_dir=""):
    base = getattr(sys, "_base_executable", "") if os.name == "nt" else ""
    binary = base if (base and os.path.isfile(base)) else sys.executable
    env = dict(
        os.environ,
        __PYVENV_LAUNCHER__=sys.executable,
        PYTHONUTF8="1",
        PYTHONNOUSERSITE="1",
        COLD_TEST_ROOT=str(PROJECT),
        DIANNOW_WAIT_FOR_SESSION="1" if waiting else "0",
        COLD_TEST_IMPORT_DELAY=str(delay),
        COLD_TEST_MARKER=str(marker),
        COLD_TEST_BARRIER_DIR=str(barrier_dir),
    )
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    return await asyncio.create_subprocess_exec(
        binary,
        "-B",
        "-u",
        "-c",
        SIM_WORKER_CODE,
        cwd=PROJECT,
        creationflags=flags,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env=env,
    )


def make_host(root: Path, store, *, mode="control", epoch=5, quiet=False, parked=False):
    host = Host.__new__(Host)
    host.path = root
    host.store = store
    host.layout = NS(
        desktop=Mock(return_value=Target("desktop", panel=NS(name="DISPLAY1", primary=True, number=0))),
        application=Mock(),
        release=Mock(),
        release_resolution=Mock(),
    )
    host.router = NS()
    host.sessions = {}
    host.samples = {}
    host.power = NS(active=quiet, parked=parked, info=lambda: dict(mode="deep" if parked else "quiet" if quiet else "normal"))
    host.guard = NS(mode=mode, epoch=epoch, opened=False)
    host.halt = asyncio.Event()
    host.reserve = Reserve(host)
    host.loaded = None
    host.launch = asyncio.Lock()
    host.energy = asyncio.Lock()
    host.notes = []
    host.last = {}
    host.offers = host.answers = host.failures = 0
    host.changed_at = 0.0
    host.state_event = asyncio.Event()
    host.priority = NS(live=False, HIGH=0x80, handle=1, read=Mock(return_value=0x20), update=Mock())
    host.media_timer = NS(interval=0, update=Mock())
    host.advisor = None
    return host


class SimSession:
    """Lightweight session using the real Stream and Session methods without real WebRTC/Win32 I/O."""

    def __init__(self, host, device, key, page, client):
        self.host = host
        self.device = device
        self.key = key
        self.page = page
        self.peer_id = client
        self.owner = secrets.token_hex(8)
        self.connection = None
        self.cold_owner = None
        self._first_frame_timed = False
        self.answer_digest = None
        self.authenticated = False
        self.slot, self.form, self.display_name = 0, "", ""
        self.signing_in = False
        self.adopted = False
        self.joined = None
        self.ended = False
        self.transport_lost = False
        self.hidden = False
        self.changing = False
        self.sizing = None
        self.want_video = False
        self.needs_selection = False
        self.pending_park = None
        self.channels = {}
        self.permissions = {}
        self.window_choices = {}
        self.launchers = {}
        self.selected = None
        self.target = None
        self.tier = Profile()
        self.explicit_high = False
        self.epoch = host.guard.epoch
        self.created = self.activity = self.verified = time.monotonic()
        self.closed = asyncio.Event()
        self.tasks = set()
        self.operation = asyncio.Lock()
        self.layout = host.layout
        self.input = NS(release=Mock(), buttons=0, revision=0, expire=Mock())
        self.queued_inputs = []
        self.moving_window = False
        self.files = NS(close=AsyncMock(), abort=Mock(), storage=NS(temp=None, changed=0.0))
        self.audio = NS(
            close=AsyncMock(),
            pause=AsyncMock(),
            report=Mock(return_value={}),
            input=None,
            output=None,
            set=AsyncMock(),
            inspect=AsyncMock(),
            readyState="live",
        )
        self.pc = NS(connectionState="new", iceConnectionState="new", close=AsyncMock())
        self.video = Stream(self.can_send, self.broken)
        self.video.reserve = getattr(host, "reserve", None)
        self.stats = {}
        self.rx = {}
        self.feedback_at = 0
        self.feedback_ticket = 0
        self.last_frame = 0.0
        self.last_progress = self.created
        self.last_seen_source = 0
        self.pending_repair = False
        self.issues = 0
        self.retry_at = 0.0
        self.recovery_receipt = None
        self.recovery_number = 0
        self.silent_interval = 9.0
        self.sent_events = []

    @property
    def flow(self):
        return getattr(getattr(self, "connection", None), "flow", 0)

    def run(self, coro):
        return Session.run(self, coro)

    def current(self):
        return Session.current(self)

    def control(self):
        return Session.control(self)

    def can_send(self):
        return Session.can_send(self)

    def preparing_login(self):
        return Session.preparing_login(self)

    async def prime_login(self):
        return await Session.prime_login(self)

    def require(self, purpose):
        return Session.require(self, purpose)

    async def negotiate(self, sdp):
        paired = self.device.startswith("d-")
        warm = bool(getattr(getattr(self.host, "reserve", None), "entry", None))
        if paired and warm:
            self.run(self.prime_login())
        await asyncio.sleep(0.01)
        result = "v=0\r\na=sim-answer\r\n"
        self.answer_digest = "digest"
        if paired and not warm:
            self.run(self.prime_login())
        return result

    def send(self, data):
        if not (self.authenticated and not self.ended and not self.transport_lost):
            return False
        self.sent_events.append(data)
        return True

    def status(self):
        pass

    def broken(self, why):
        pass

    def access_changed(self):
        pass

    async def choose(self, req, *, minimize=None):
        return await Session.choose(self, req, minimize=minimize)

    async def close(self):
        return await Session.close(self)

    def run_close_handlers(self):
        return Session.run_close_handlers(self)


class ColdJoinTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._tracked_procs = []
        self.root = Path(self._tmp.name)
        self.pairs = self.root / "pairs"
        self.pairs.mkdir()
        self.dev = "d-" + "a" * 32
        self.dev2 = "d-" + "b" * 32
        self.key = b"K" * 32
        self.key2 = b"M" * 32
        self.page = "1" * 32
        self.page2 = "2" * 32
        self.client = "pro-" + "c" * 32
        (self.pairs / self.dev).write_bytes(b"pair-blob-a")
        (self.pairs / self.dev2).write_bytes(b"pair-blob-b")
        self.valid_map = {self.dev: self.key, self.dev2: self.key2}
        self.unchanged_flag = True

        test_case = self

        class DiskStore:
            pairs = test_case.pairs

            def unchanged(self):
                return test_case.unchanged_flag

            def valid(self, handle, key):
                return test_case.unchanged_flag and (test_case.pairs / handle).is_file() and test_case.valid_map.get(handle) == key

        self.store = DiskStore()

    async def spawn_sim_worker(self, module, waiting=False, *, delay=0.0, marker="", barrier_dir=""):
        proc = await launch_sim_worker(
            module,
            waiting=waiting,
            delay=delay,
            marker=marker,
            barrier_dir=barrier_dir,
        )
        self._tracked_procs.append(proc)
        return proc

    async def asyncTearDown(self):
        for proc in self._tracked_procs:
            if proc.returncode is None:
                with contextlib.suppress(OSError, RuntimeError):
                    if proc.stdin:
                        proc.stdin.close()
                try:
                    await asyncio.wait_for(proc.wait(), 2.0)
                except TimeoutError:
                    with contextlib.suppress(OSError, ProcessLookupError):
                        proc.kill()
                    with contextlib.suppress(Exception):
                        await asyncio.wait_for(proc.wait(), 1.0)
        self._tracked_procs.clear()

    async def test_cold_paired_join_runs_worker_import_truly_parallel_with_session_import(self):
        self.assertEqual(HEADER.format, "!cIIIQ")
        self.assertEqual(HEADER.unpack_from(payload(b"V", 7, b"ab", 3, 99)), (b"V", 7, 2, 3, 99))
        host = make_host(self.root, self.store)
        marker = self.root / "worker.marker"
        barrier_dir = self.root / "barrier"
        barrier_dir.mkdir()
        import_started = barrier_dir / "import_started.sig"
        worker_importing = barrier_dir / "worker_importing.sig"
        import_release = barrier_dir / "import_release.sig"
        barrier_state = {"worker_seen_during_import": False}
        launched_procs = []

        async def fake_launch(module, waiting=False):
            first_launch = len(launched_procs) == 0
            proc = await self.spawn_sim_worker(
                module,
                waiting=waiting,
                marker=marker if first_launch else "",
                barrier_dir=barrier_dir if first_launch else "",
            )
            launched_procs.append((module, waiting, proc))
            return proc

        def barrier_import(name):
            self.assertEqual(name, "engine.session")
            _touch_signal(import_started)
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                if worker_importing.is_file():
                    barrier_state["worker_seen_during_import"] = True
                    break
                time.sleep(0.005)
            _touch_signal(import_release)
            return NS(Session=SimSession)

        sess = None
        with (
            patch("engine.reserve.launch", side_effect=fake_launch),
            patch("engine.stream.launch", side_effect=fake_launch),
            patch("engine.reserve.memory_sample", return_value={"freeMB": 2048}),
            patch("engine.host.importlib.import_module", side_effect=barrier_import),
        ):
            try:
                answer = await host.open(self.dev, self.key, self.page, "v=0\r\n", self.client)
                self.assertIn("a=sim-answer", answer)
                self.assertTrue(
                    barrier_state["worker_seen_during_import"],
                    "Cold worker subprocess must enter its import stage before engine.session import returns",
                )
                sess = next(iter(host.sessions.values()))

                # Wait deterministically for prime_login() to claim the waiting worker and reach ready
                deadline = time.monotonic() + 5.0
                while (not sess.video.active or sess.video.phase != "ready") and time.monotonic() < deadline:
                    await asyncio.sleep(0.01)

                # Pre-login & pre-selection invariants: no select, no frame, no display changes
                self.assertTrue(sess.video.active)
                self.assertTrue(sess.video.prepared)
                self.assertEqual(sess.video.phase, "ready")
                self.assertEqual(len(launched_procs), 1)
                self.assertIs(sess.video.process, launched_procs[0][2])
                self.assertFalse(sess.authenticated)
                self.assertEqual(sess.video.accepted, 0)
                self.assertTrue(sess.video.events.empty())
                self.assertEqual(sess.sent_events, [])
                host.layout.desktop.assert_not_called()
                host.layout.application.assert_not_called()

                # Authorize and select desktop -> delivers real first frame on the SAME prewarmed worker
                sess.authenticated = True
                res = await sess.choose({"mode": "desktop", "confirmDisplay": True})

                host.layout.desktop.assert_called_once()
                self.assertEqual(res["mode"], "desktop")
                self.assertEqual(res["frameTicket"], sess.video.accepted)
                self.assertGreater(sess.video.accepted, 0)
                self.assertEqual(res["video"]["backend"], "Sim")
                self.assertTrue(sess.video.prepared)
                self.assertIs(sess.video.process, launched_procs[0][2])
                self.assertEqual(sess.connection.stage, "await-screen")
                self.assertTrue(sess.connection.expect)
                self.assertEqual(sess.connection.ticket, sess.video.accepted)

                # Pull the real IDR packet through Stream.recv() to confirm wire decoding end-to-end
                packet = await asyncio.wait_for(sess.video.recv(), 2.0)
                self.assertGreater(len(bytes(packet)), 0)
                self.assertEqual(sess.video.handed_ticket, sess.video.accepted)

                # Only 1 waiting worker launched for cold join (plus at most 1 post-frame reserve spare after choose)
                self.assertGreaterEqual(len(launched_procs), 1)
                self.assertEqual(launched_procs[0][:2], ("engine.worker", True))
                cold_launches = [p for p in launched_procs if p[1] is False]
                self.assertEqual(cold_launches, [])

                # Deterministic synchronization handshake proves REAL two-way concurrency
                lines = marker.read_text(encoding="utf-8").splitlines()
                self.assertIn("barrier_ok", lines)
                self.assertNotIn("barrier_timeout", lines)
                self.assertIn("handoff b'Y'", lines)
                self.assertIn("cmd select mode=desktop screen=DISPLAY1", lines)

                # Verify all 4 segmented timing records are present, sanitized, and marked prewarmed=True
                timings = [n for n in host.notes if n["ev"] == "join-timing"]
                self.assertEqual([n["reason"] for n in timings], ["import", "session", "negotiate", "first-frame"])
                for entry in timings:
                    self.assertEqual(set(entry.keys()), {"t", "pid", "ev", "reason", "flow", "ms", "prewarmed"})
                    self.assertEqual(entry["flow"], sess.connection.flow)
                    self.assertIsInstance(entry["ms"], int)
                    self.assertGreaterEqual(entry["ms"], 0)
                    self.assertTrue(entry["prewarmed"])

                ff_notes = [n for n in host.notes if n["ev"] == "first-frame"]
                self.assertEqual(len(ff_notes), 1)
                self.assertEqual(ff_notes[0]["mode"], "desktop")
                self.assertTrue(ff_notes[0]["prepared"])
                self.assertEqual([n for n in host.notes if n["ev"] == "session-job"], [])
            finally:
                if sess is not None:
                    await sess.close()
                await host.reserve.close()
                for _, _, proc in launched_procs:
                    if proc.returncode is None:
                        await asyncio.wait_for(proc.wait(), 2.0)

        self.assertEqual(host.sessions, {})
        self.assertIsNone(host.reserve.cold)
        self.assertIsNone(host.reserve.entry)
        for _, _, proc in launched_procs:
            self.assertEqual(proc.returncode, 0)

    async def test_timing_notes_contain_only_round_ms_prewarm_and_no_identity_or_content(self):
        host = make_host(self.root, self.store)
        launched = []

        async def fake_launch(module, waiting=False):
            proc = await self.spawn_sim_worker(module, waiting=waiting)
            launched.append(proc)
            return proc

        sess = None
        # Low-memory cold join -> prewarmed=False across all 4 stages
        with (
            patch("engine.reserve.launch", side_effect=fake_launch),
            patch("engine.stream.launch", side_effect=fake_launch),
            patch("engine.reserve.memory_sample", return_value={"freeMB": 320}),
            patch("engine.host.importlib.import_module", return_value=NS(Session=SimSession)),
        ):
            try:
                secret_sdp = "v=0\r\na=PRIVATE_SDP_SECRET\r\n"
                await host.open(self.dev, self.key, self.page, secret_sdp, self.client)
                sess = next(iter(host.sessions.values()))
                sess.authenticated = True
                res = await sess.choose({"mode": "desktop", "confirmDisplay": True})
                self.assertEqual(res["mode"], "desktop")
                self.assertEqual(res["frameTicket"], sess.video.accepted)
                self.assertFalse(sess.video.prepared)
                host.layout.desktop.assert_called_once()
            finally:
                if sess is not None:
                    await sess.close()
                await host.reserve.close()
                for proc in launched:
                    if proc.returncode is None:
                        await asyncio.wait_for(proc.wait(), 2.0)

        self.assertEqual(host.sessions, {})
        for proc in launched:
            self.assertEqual(proc.returncode, 0)

        timings = [n for n in host.notes if n["ev"] == "join-timing"]
        self.assertEqual([n["reason"] for n in timings], ["import", "session", "negotiate", "first-frame"])
        for entry in timings:
            self.assertEqual(set(entry.keys()), {"t", "pid", "ev", "reason", "flow", "ms", "prewarmed"})
            self.assertEqual(entry["flow"], sess.connection.flow)
            self.assertIsInstance(entry["ms"], int)
            self.assertGreaterEqual(entry["ms"], 0)
            self.assertFalse(entry["prewarmed"])

        self.assertEqual([n for n in host.notes if n["ev"] == "session-job"], [])
        blob = json.dumps(host.notes, ensure_ascii=False)
        for sensitive in (self.dev, self.page, self.client, "PRIVATE_SDP_SECRET", "KKKK"):
            self.assertNotIn(sensitive, blob)

    async def test_gate_conditions_skip_cold_prewarm_and_preserve_low_memory_degradation(self):
        launch_mock = AsyncMock()
        cases = [
            ("unpaired", dict(device="r-" + "1" * 32, key=b"x" * 32, mode="control", quiet=False, parked=False, free_mb=2048, loaded=None, fill_cap=False)),
            ("locked", dict(device=self.dev, key=self.key, mode="locked", quiet=False, parked=False, free_mb=2048, loaded=None, fill_cap=False)),
            ("view_only", dict(device=self.dev, key=self.key, mode="view", quiet=False, parked=False, free_mb=2048, loaded=None, fill_cap=False)),
            ("quiet", dict(device=self.dev, key=self.key, mode="control", quiet=True, parked=False, free_mb=2048, loaded=None, fill_cap=False)),
            ("parked", dict(device=self.dev, key=self.key, mode="control", quiet=True, parked=True, free_mb=2048, loaded=None, fill_cap=False)),
            ("low_memory", dict(device=self.dev, key=self.key, mode="control", quiet=False, parked=False, free_mb=512, loaded=None, fill_cap=False)),
            ("already_loaded", dict(device=self.dev, key=self.key, mode="control", quiet=False, parked=False, free_mb=2048, loaded=NS(Session=SimSession), fill_cap=False)),
            ("capacity_full", dict(device=self.dev, key=self.key, mode="control", quiet=False, parked=False, free_mb=2048, loaded=None, fill_cap=True)),
        ]
        for label, cfg in cases:
            with self.subTest(case=label):
                launch_mock.reset_mock()
                host = make_host(self.root, self.store, mode=cfg["mode"], quiet=cfg["quiet"], parked=cfg["parked"])
                host.loaded = cfg["loaded"]
                if cfg["fill_cap"]:
                    for i in range(5):
                        host.sessions[f"s-{i}"] = NS(authenticated=True, ended=False, device=f"d-{i:032x}", page=f"p{i}")

                # Prevent SimSession.negotiate from scheduling prime_login so we isolate cold prewarm strictly
                class NoPrimeSession(SimSession):
                    async def negotiate(self, sdp):
                        return "v=0\r\na=ok\r\n"

                loaded_mod = NS(Session=NoPrimeSession)
                if cfg["loaded"] is not None:
                    host.loaded = loaded_mod
                with (
                    patch("engine.reserve.launch", launch_mock),
                    patch("engine.reserve.memory_sample", return_value={"freeMB": cfg["free_mb"]}),
                    patch("engine.host.importlib.import_module", return_value=loaded_mod),
                ):
                    try:
                        if cfg["fill_cap"]:
                            with self.assertRaises(RuntimeError):
                                await host.open(cfg["device"], cfg["key"], self.page, "v=0\r\n", self.client)
                        else:
                            await host.open(cfg["device"], cfg["key"], self.page, "v=0\r\n", self.client)
                        await asyncio.sleep(0.02)
                        launch_mock.assert_not_awaited()
                        self.assertIsNone(host.reserve.cold)
                        self.assertIsNone(host.reserve.deferred)
                    finally:
                        for s in list(host.sessions.values()):
                            if isinstance(s, SimSession):
                                await s.close()
                        await host.reserve.close()

        # Secondary pairing failure must also never launch a cold worker
        launch_mock.reset_mock()
        host = make_host(self.root, self.store)
        with (
            patch("engine.reserve.launch", launch_mock),
            patch("engine.reserve.memory_sample", return_value={"freeMB": 2048}),
        ):
            try:
                with self.assertRaises(PermissionError):
                    await host.open(self.dev, b"WRONG_KEY" * 4, self.page, "v=0\r\n", self.client)
                await asyncio.sleep(0.02)
                launch_mock.assert_not_awaited()
            finally:
                await host.reserve.close()

    async def test_round_isolation_prevents_other_requests_from_claiming_cold_worker(self):
        host = make_host(self.root, self.store)
        proc_a = NS(stdin=Mock(), returncode=None, wait=AsyncMock(return_value=0), kill=Mock())
        proc_b = NS(stdin=Mock(), returncode=None, wait=AsyncMock(return_value=0), kill=Mock())
        reserve_launch = AsyncMock(return_value=proc_a)
        stream_launch = AsyncMock(return_value=proc_b)

        with (
            patch("engine.reserve.launch", reserve_launch),
            patch("engine.stream.launch", stream_launch),
            patch("engine.reserve.memory_sample", return_value={"freeMB": 2048}),
        ):
            try:
                owner_a = (1, object())
                owner_b = (2, object())
                self.assertTrue(host.reserve.start_cold("engine.worker", owner_a, lifetime=5.0))
                await asyncio.wait_for(host.reserve.cold.ready.wait(), 2.0)

                # Another caller without owner or with a different owner CANNOT claim Round A's waiting worker
                self.assertIsNone(host.reserve.take("engine.worker"))
                self.assertIsNone(await host.reserve.claim("engine.worker", owner=None))
                self.assertIsNone(await host.reserve.claim("engine.worker", owner=owner_b))
                self.assertIsNone(await host.reserve.claim("tests.feed", owner=owner_a))
                proc_a.stdin.write.assert_not_called()

                # A second stream (different session) falls back to fresh spawn without stealing proc_a
                other_stream = Stream(lambda: True, Mock())
                other_stream.reserve = host.reserve
                other_stream.cold_owner = owner_b
                other_stream._consume = AsyncMock()
                await other_stream._spawn()
                self.assertIs(other_stream.process, proc_b)
                self.assertFalse(other_stream.prepared)
                proc_a.stdin.write.assert_not_called()

                # Round A's own stream claims proc_a cleanly
                own_stream = Stream(lambda: True, Mock())
                own_stream.reserve = host.reserve
                own_stream.cold_owner = owner_a
                own_stream._consume = AsyncMock()
                await own_stream._spawn()
                self.assertIs(own_stream.process, proc_a)
                self.assertTrue(own_stream.prepared)
                proc_a.stdin.write.assert_called_once_with(b"Y")
                reserve_launch.assert_awaited_once_with("engine.worker", True)

                await other_stream.pause()
                await own_stream.pause()
            finally:
                await host.reserve.close()
        self.assertIsNone(host.reserve.cold)

    async def test_single_claim_under_concurrent_claim_attempts(self):
        host = make_host(self.root, self.store)
        launch_entered = asyncio.Event()
        gate = asyncio.Event()
        proc = NS(stdin=Mock(), returncode=None, wait=AsyncMock(return_value=0), kill=Mock())

        async def delayed_launch(module, waiting=False):
            launch_entered.set()
            await gate.wait()
            return proc

        with (
            patch("engine.reserve.launch", side_effect=delayed_launch),
            patch("engine.reserve.memory_sample", return_value={"freeMB": 2048}),
        ):
            try:
                owner = (11, object())
                self.assertTrue(host.reserve.start_cold("engine.worker", owner, lifetime=5.0))
                # Duplicate start_cold while active is rejected
                self.assertFalse(host.reserve.start_cold("engine.worker", (12, object()), lifetime=5.0))
                await asyncio.wait_for(launch_entered.wait(), 2.0)
                t1 = asyncio.create_task(host.reserve.claim("engine.worker", owner=owner))
                t2 = asyncio.create_task(host.reserve.claim("engine.worker", owner=owner))
                await asyncio.sleep(0)
                await asyncio.sleep(0)
                gate.set()
                r1, r2 = await asyncio.gather(t1, t2)
                winners = [r for r in (r1, r2) if r is not None]
                self.assertEqual(winners, [proc])
                proc.stdin.write.assert_called_once_with(b"Y")
                # Third claim also yields None
                self.assertIsNone(await host.reserve.claim("engine.worker", owner=owner))
            finally:
                gate.set()
                await host.reserve.close()

    async def test_concurrent_cold_offers_launch_only_one_cold_worker_bound_to_first_round(self):
        host = make_host(self.root, self.store)
        import_started = threading.Event()
        import_release = threading.Event()
        launched = []

        async def fake_launch(module, waiting=False):
            proc = await self.spawn_sim_worker(module, waiting=waiting)
            launched.append(proc)
            return proc

        class QuietNegotiateSession(SimSession):
            async def negotiate(self, sdp):
                return "v=0\r\na=ok\r\n"

        def blocking_import(name):
            import_started.set()
            import_release.wait(5.0)
            return NS(Session=QuietNegotiateSession)

        claimed = None
        with (
            patch("engine.reserve.launch", side_effect=fake_launch),
            patch("engine.reserve.memory_sample", return_value={"freeMB": 2048}),
            patch("engine.host.importlib.import_module", side_effect=blocking_import),
        ):
            try:
                task1 = asyncio.create_task(host.open(self.dev, self.key, self.page, "v=0\r\n", self.client))
                self.assertTrue(await asyncio.to_thread(import_started.wait, 5.0))
                task2 = asyncio.create_task(host.open(self.dev2, self.key2, self.page2, "v=0\r\n", self.client))
                await asyncio.sleep(0.05)
                import_release.set()
                await asyncio.gather(task1, task2)

                self.assertIsNotNone(host.reserve.cold)
                await asyncio.wait_for(host.reserve.cold.ready.wait(), 5.0)
                self.assertEqual(len(launched), 1)

                s1 = next(s for s in host.sessions.values() if s.device == self.dev)
                s2 = next(s for s in host.sessions.values() if s.device == self.dev2)
                self.assertIsNotNone(s1.cold_owner)
                self.assertIsNone(s2.cold_owner)
                # Request 2 cannot claim Request 1's waiting process
                self.assertIsNone(await host.reserve.claim("engine.worker", owner=s2.cold_owner))
                # Request 1 claims it exactly once
                claimed = await host.reserve.claim("engine.worker", owner=s1.cold_owner)
                self.assertIs(claimed, launched[0])
                await s1.close()
                await s2.close()
            finally:
                import_release.set()
                for s in list(host.sessions.values()):
                    await s.close()
                if claimed is not None:
                    with contextlib.suppress(OSError, RuntimeError):
                        claimed.stdin.close()
                    await asyncio.wait_for(claimed.wait(), 2.0)
                await host.reserve.close()

        self.assertEqual(host.sessions, {})
        self.assertIsNone(host.reserve.cold)
        self.assertEqual(claimed.returncode, 0)

    async def test_exceptions_cancellation_revocation_and_superseded_cleanup_real_subprocess(self):
        # (a) import failure cleans up real simulated waiting subprocess
        host = make_host(self.root, self.store)
        procs = []
        spawned = threading.Event()

        async def track_launch(module, waiting=False):
            p = await self.spawn_sim_worker(module, waiting=waiting)
            procs.append(p)
            spawned.set()
            return p

        def failing_import(name):
            self.assertTrue(spawned.wait(5.0), "Cold worker did not launch before import failed")
            raise ImportError("simulated import failure")

        with (
            patch("engine.reserve.launch", side_effect=track_launch),
            patch("engine.reserve.memory_sample", return_value={"freeMB": 2048}),
            patch("engine.host.importlib.import_module", side_effect=failing_import),
        ):
            try:
                with self.assertRaises(ImportError):
                    await host.open(self.dev, self.key, self.page, "v=0\r\n", self.client)
                self.assertEqual(len(procs), 1)
                self.assertEqual(await asyncio.wait_for(procs[0].wait(), 2.0), 0)
                self.assertIsNone(host.reserve.cold)
            finally:
                await host.reserve.close()

        # (b) Session constructor failure cleans up real waiting subprocess
        host = make_host(self.root, self.store)
        procs.clear()
        spawned.clear()

        class BadSession:
            def __init__(self, *a, **kw):
                raise RuntimeError("session init boom")

        def slow_bad_import(name):
            self.assertTrue(spawned.wait(5.0), "Cold worker did not launch before Session init")
            return NS(Session=BadSession)

        with (
            patch("engine.reserve.launch", side_effect=track_launch),
            patch("engine.reserve.memory_sample", return_value={"freeMB": 2048}),
            patch("engine.host.importlib.import_module", side_effect=slow_bad_import),
        ):
            try:
                with self.assertRaises(RuntimeError):
                    await host.open(self.dev, self.key, self.page, "v=0\r\n", self.client)
                self.assertEqual(len(procs), 1)
                self.assertEqual(await asyncio.wait_for(procs[0].wait(), 2.0), 0)
                self.assertIsNone(host.reserve.cold)
            finally:
                await host.reserve.close()

        # (c) Negotiation failure cleans up real waiting subprocess
        host = make_host(self.root, self.store)
        procs.clear()
        spawned.clear()
        test_case = self

        class BadNegSession(SimSession):
            async def negotiate(self, sdp):
                test_case.assertTrue(
                    await asyncio.to_thread(spawned.wait, 5.0),
                    "Cold worker did not launch before negotiate",
                )
                raise RuntimeError("ice failed")

        with (
            patch("engine.reserve.launch", side_effect=track_launch),
            patch("engine.reserve.memory_sample", return_value={"freeMB": 2048}),
            patch("engine.host.importlib.import_module", return_value=NS(Session=BadNegSession)),
        ):
            try:
                with self.assertRaises(RuntimeError):
                    await host.open(self.dev, self.key, self.page, "v=0\r\n", self.client)
                self.assertEqual(len(procs), 1)
                self.assertEqual(await asyncio.wait_for(procs[0].wait(), 2.0), 0)
                self.assertIsNone(host.reserve.cold)
                self.assertEqual(host.sessions, {})
            finally:
                await host.reserve.close()

        # (d) Cancellation during cold import cleans up waiting subprocess and unlocks host.launch
        host = make_host(self.root, self.store)
        procs.clear()
        spawned.clear()
        started = threading.Event()
        release_imp = threading.Event()

        def cancellable_import(name):
            started.set()
            release_imp.wait(5.0)
            return NS(Session=SimSession)

        with (
            patch("engine.reserve.launch", side_effect=track_launch),
            patch("engine.reserve.memory_sample", return_value={"freeMB": 2048}),
            patch("engine.host.importlib.import_module", side_effect=cancellable_import),
        ):
            try:
                task = asyncio.create_task(host.open(self.dev, self.key, self.page, "v=0\r\n", self.client))
                self.assertTrue(await asyncio.to_thread(started.wait, 5.0))
                self.assertTrue(await asyncio.to_thread(spawned.wait, 5.0))
                task.cancel()
                release_imp.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assertFalse(host.launch.locked())
                self.assertEqual(len(procs), 1)
                self.assertEqual(await asyncio.wait_for(procs[0].wait(), 2.0), 0)
                self.assertIsNone(host.reserve.cold)
            finally:
                release_imp.set()
                await host.reserve.close()

        # (e) Pairing revocation during cold import releases waiting worker without ever sending b'Y'
        host = make_host(self.root, self.store)
        procs.clear()
        spawned.clear()
        marker = self.root / "revoked.marker"

        async def track_marked(module, waiting=False):
            p = await self.spawn_sim_worker(module, waiting=waiting, marker=marker)
            procs.append(p)
            spawned.set()
            return p

        def revoke_during_import(name):
            self.assertTrue(spawned.wait(5.0), "Cold worker did not launch before revocation")
            deadline = time.monotonic() + 5.0
            while not marker.is_file() and time.monotonic() < deadline:
                time.sleep(0.005)
            (self.pairs / self.dev).unlink()
            return NS(Session=SimSession)

        with (
            patch("engine.reserve.launch", side_effect=track_marked),
            patch("engine.reserve.memory_sample", return_value={"freeMB": 2048}),
            patch("engine.host.importlib.import_module", side_effect=revoke_during_import),
        ):
            try:
                with self.assertRaises(PermissionError):
                    await host.open(self.dev, self.key, self.page, "v=0\r\n", self.client)
                self.assertEqual(len(procs), 1)
                self.assertEqual(await asyncio.wait_for(procs[0].wait(), 2.0), 0)
                self.assertIsNone(host.reserve.cold)
                self.assertEqual(host.sessions, {})
                self.assertTrue(marker.is_file())
                self.assertNotIn("handoff b'Y'", marker.read_text(encoding="utf-8"))
            finally:
                # Restore pair file for subsequent sub-checks
                (self.pairs / self.dev).write_bytes(b"pair-blob-a")
                await host.reserve.close()

        # (f) Same-round superseding retry retires Attempt 1's unclaimed cold worker cleanly
        host = make_host(self.root, self.store)
        procs.clear()
        spawned.clear()

        class NoPrimeSession(SimSession):
            async def negotiate(self, sdp):
                await asyncio.sleep(0.01)
                return "v=0\r\na=ok\r\n"

        with (
            patch("engine.reserve.launch", side_effect=track_launch),
            patch("engine.reserve.memory_sample", return_value={"freeMB": 2048}),
            patch("engine.host.importlib.import_module", return_value=NS(Session=NoPrimeSession)),
        ):
            try:
                await host.open(self.dev, self.key, self.page, "v=0\r\n", self.client)
                first = next(iter(host.sessions.values()))
                self.assertIsNotNone(first.cold_owner)
                self.assertIsNotNone(host.reserve.cold)
                await asyncio.wait_for(host.reserve.cold.ready.wait(), 5.0)
                await host.open(self.dev, self.key, self.page, "v=0\r\n", self.client)
                await asyncio.wait_for(first.closed.wait(), 2.0)
                self.assertEqual(len(procs), 1)
                self.assertEqual(await asyncio.wait_for(procs[0].wait(), 2.0), 0)
                self.assertIsNone(host.reserve.cold)
                self.assertEqual([n for n in host.notes if n["ev"] == "session-job"], [])
            finally:
                for s in list(host.sessions.values()):
                    await s.close()
                await host.reserve.close()

        # (g) Mode change to locked during cold wait immediately discards & exits worker
        host = make_host(self.root, self.store)
        procs.clear()
        spawned.clear()
        with (
            patch("engine.reserve.launch", side_effect=track_launch),
            patch("engine.reserve.memory_sample", return_value={"freeMB": 2048}),
        ):
            try:
                owner = (99, object())
                self.assertTrue(host.reserve.start_cold("engine.worker", owner, lifetime=5.0))
                await asyncio.wait_for(host.reserve.cold.ready.wait(), 5.0)
                host.guard.mode = "locked"
                host.access("locked")
                self.assertEqual(await asyncio.wait_for(procs[0].wait(), 2.0), 0)
                self.assertIsNone(host.reserve.cold)
            finally:
                await host.reserve.close()

    async def test_timeout_and_low_memory_pressure_expire_unclaimed_cold_worker(self):
        # 1. Timeout releases unclaimed waiting worker cleanly (no long-term resident)
        host = make_host(self.root, self.store)
        procs = []

        async def track_launch(module, waiting=False):
            p = await self.spawn_sim_worker(module, waiting=waiting)
            procs.append(p)
            return p

        with (
            patch("engine.reserve.launch", side_effect=track_launch),
            patch("engine.reserve.memory_sample", return_value={"freeMB": 2048}),
        ):
            try:
                owner = (21, object())
                self.assertTrue(host.reserve.start_cold("engine.worker", owner, lifetime=0.45))
                slot = host.reserve.cold
                await asyncio.wait_for(slot.ready.wait(), 5.0)
                await asyncio.wait_for(slot.task, 3.0)
                self.assertIsNone(host.reserve.cold)
                self.assertEqual(len(procs), 1)
                self.assertEqual(await asyncio.wait_for(procs[0].wait(), 2.0), 0)
            finally:
                await host.reserve.close()

        # 2. Memory drop below 480 MB during wait releases waiting worker without setting deferred
        host = make_host(self.root, self.store)
        procs.clear()
        samples = iter([{"freeMB": 1024}, {"freeMB": 400}, {"freeMB": 400}])
        with (
            patch("engine.reserve.launch", side_effect=track_launch),
            patch("engine.reserve.memory_sample", side_effect=lambda: next(samples, {"freeMB": 400})),
        ):
            try:
                owner = (22, object())
                self.assertTrue(host.reserve.start_cold("engine.worker", owner, lifetime=5.0))
                slot_task = host.reserve.cold.task
                await asyncio.wait_for(slot_task, 5.0)
                self.assertIsNone(host.reserve.cold)
                self.assertIsNone(host.reserve.deferred)
                self.assertEqual(len(procs), 1)
                self.assertEqual(await asyncio.wait_for(procs[0].wait(), 2.0), 0)
            finally:
                await host.reserve.close()

    async def test_launch_failure_broken_pipe_and_hung_launch_fallback_without_blocking_answer(self):
        # (a) OSError in reserve.launch never blocks answer and falls back cleanly on stream._spawn
        host = make_host(self.root, self.store)
        fallback_proc = NS(stdin=Mock(), stdout=asyncio.StreamReader(), returncode=None, wait=AsyncMock(return_value=0), kill=Mock())

        class NoPrimeSession(SimSession):
            async def negotiate(self, sdp):
                return "v=0\r\na=fast-answer\r\n"

        with (
            patch("engine.reserve.launch", side_effect=OSError("spawn failed")),
            patch("engine.stream.launch", AsyncMock(return_value=fallback_proc)) as stream_launch,
            patch("engine.reserve.memory_sample", return_value={"freeMB": 2048}),
            patch("engine.host.importlib.import_module", return_value=NS(Session=NoPrimeSession)),
        ):
            try:
                ans = await host.open(self.dev, self.key, self.page, "v=0\r\n", self.client)
                self.assertIn("a=fast-answer", ans)
                sess = next(iter(host.sessions.values()))
                sess.video._consume = AsyncMock()
                await sess.video._spawn()
                self.assertIs(sess.video.process, fallback_proc)
                self.assertFalse(sess.video.prepared)
                stream_launch.assert_awaited_once_with("engine.worker")
            finally:
                for s in list(host.sessions.values()):
                    await s.close()
                await host.reserve.close()

        # (b) Hung reserve.launch NEVER blocks Host.open() SDP answer and closes cleanly
        host = make_host(self.root, self.store)
        never = asyncio.Event()

        async def hung_launch(module, waiting=False):
            await never.wait()

        with (
            patch("engine.reserve.launch", side_effect=hung_launch),
            patch("engine.reserve.memory_sample", return_value={"freeMB": 2048}),
            patch("engine.host.importlib.import_module", return_value=NS(Session=NoPrimeSession)),
        ):
            try:
                ans = await asyncio.wait_for(host.open(self.dev, self.key, self.page, "v=0\r\n", self.client), 2.0)
                self.assertIn("a=fast-answer", ans)
                self.assertFalse(never.is_set())
            finally:
                await asyncio.wait_for(host.reserve.close(), 2.0)
                for s in list(host.sessions.values()):
                    await s.close()
        self.assertIsNone(host.reserve.cold)
        self.assertEqual(host.sessions, {})

        # (c) BrokenPipeError on b'Y' write retires broken process and falls back to fresh launch
        host = make_host(self.root, self.store)
        broken_proc = NS(stdin=Mock(), returncode=None, wait=AsyncMock(return_value=0), kill=Mock())
        broken_proc.stdin.write.side_effect = BrokenPipeError("pipe gone")
        fresh_proc = NS(stdin=Mock(), stdout=asyncio.StreamReader(), returncode=None, wait=AsyncMock(return_value=0), kill=Mock())
        with (
            patch("engine.reserve.launch", AsyncMock(return_value=broken_proc)),
            patch("engine.stream.launch", AsyncMock(return_value=fresh_proc)) as stream_launch,
            patch("engine.reserve.memory_sample", return_value={"freeMB": 2048}),
        ):
            st = None
            try:
                owner = (33, object())
                self.assertTrue(host.reserve.start_cold("engine.worker", owner, lifetime=5.0))
                slot_task = host.reserve.cold.task
                await asyncio.wait_for(host.reserve.cold.ready.wait(), 2.0)
                st = Stream(lambda: True, Mock())
                st.reserve = host.reserve
                st.cold_owner = owner
                st._consume = AsyncMock()
                await st._spawn()
                await asyncio.wait_for(slot_task, 2.0)
                self.assertIs(st.process, fresh_proc)
                self.assertFalse(st.prepared)
                broken_proc.stdin.close.assert_called_once()
                stream_launch.assert_awaited_once_with("engine.worker")
            finally:
                if st is not None:
                    await st.pause()
                await host.reserve.close()

    async def test_pre_login_and_pre_selection_never_capture_emit_or_modify_display(self):
        host = make_host(self.root, self.store)
        marker = self.root / "prelogin.marker"
        procs = []

        async def track_launch(module, waiting=False):
            p = await self.spawn_sim_worker(module, waiting=waiting, marker=marker)
            procs.append(p)
            return p

        sess = None
        with (
            patch("engine.reserve.launch", side_effect=track_launch),
            patch("engine.stream.launch", side_effect=track_launch),
            patch("engine.reserve.memory_sample", return_value={"freeMB": 2048}),
            patch("engine.host.importlib.import_module", return_value=NS(Session=SimSession)),
        ):
            try:
                await host.open(self.dev, self.key, self.page, "v=0\r\n", self.client)
                sess = next(iter(host.sessions.values()))
                deadline = time.monotonic() + 5.0
                while (not sess.video.active or sess.video.phase != "ready") and time.monotonic() < deadline:
                    await asyncio.sleep(0.01)

                # Still unauthenticated and unselected
                self.assertTrue(sess.video.active)
                self.assertTrue(sess.video.prepared)
                self.assertEqual(sess.video.phase, "ready")
                self.assertFalse(sess.authenticated)
                self.assertFalse(sess.can_send())
                self.assertEqual(sess.video.accepted, 0)
                self.assertTrue(sess.video.events.empty())
                self.assertEqual(sess.sent_events, [])
                host.layout.desktop.assert_not_called()
                host.layout.application.assert_not_called()
                # Host priority must NOT elevate before authenticated visible session
                host.schedule_media()
                host.priority.update.assert_called_with(False)
                host.media_timer.update.assert_called_with(False)

                text = marker.read_text(encoding="utf-8")
                self.assertIn("handoff b'Y'", text)
                self.assertNotIn("cmd select", text)

                # Closing unauthenticated session cleanly exits the prewarmed worker
                await sess.close()
                self.assertEqual(len(procs), 1)
                self.assertEqual(await asyncio.wait_for(procs[0].wait(), 2.0), 0)
            finally:
                if sess is not None:
                    await sess.close()
                await host.reserve.close()
        self.assertEqual(host.sessions, {})
        self.assertIsNone(host.reserve.cold)

    async def test_advisor_and_connection_diagnostics_preserved_on_cold_join(self):
        host = make_host(self.root, self.store)
        (self.root / "advisor.enabled").write_text("1", encoding="utf-8")
        advisor_calls = []
        advisor_invoked = asyncio.Event()
        launched = []

        async def fake_runner(req):
            advisor_calls.append(req)
            advisor_invoked.set()
            return RunResult(code=0)

        host.advisor = Advisor(host, runner=fake_runner, round_window=30.0)
        host.advisor.activate(require_windows=False)

        async def fake_launch(module, waiting=False):
            proc = await self.spawn_sim_worker(module, waiting=waiting)
            launched.append(proc)
            return proc

        sess = None
        with (
            patch("engine.reserve.launch", side_effect=fake_launch),
            patch("engine.stream.launch", side_effect=fake_launch),
            patch("engine.reserve.memory_sample", return_value={"freeMB": 2048}),
            patch("engine.host.importlib.import_module", return_value=NS(Session=SimSession)),
        ):
            try:
                await host.open(self.dev, self.key, self.page, "v=0\r\n", self.client)
                sess = next(iter(host.sessions.values()))
                self.assertEqual(sess.connection.stage, "answer")
                self.assertTrue(sess.connection.admitted)
                sess.authenticated = True
                sess.connection.authorize()
                res = await sess.choose({"mode": "desktop", "confirmDisplay": True})
                self.assertEqual(res["mode"], "desktop")
                self.assertEqual(res["frameTicket"], sess.video.accepted)
                self.assertTrue(sess.video.prepared)
                self.assertEqual(sess.connection.stage, "await-screen")
                self.assertTrue(sess.connection.expect)
                self.assertEqual(sess.connection.ticket, sess.video.accepted)

                # Deliver the real IDR frame so handed_ticket advances naturally before visible receipt
                packet = await asyncio.wait_for(sess.video.recv(), 2.0)
                self.assertGreater(len(bytes(packet)), 0)
                self.assertEqual(sess.video.handed_ticket, sess.video.accepted)

                sess.connection.received(sess, {"ticket": sess.video.accepted, "browserMs": 88})
                self.assertTrue(sess.connection.shown)
                self.assertTrue(sess.connection.confirmed)
                self.assertEqual(sess.connection.stage, "visible")
                self.assertEqual(sess.connection.browser_ms, 88)
                if sess.last_frame > 0:
                    self.assertIsNotNone(sess.connection.first_frame_ms)

                await asyncio.wait_for(advisor_invoked.wait(), 2.0)
                if host.advisor._worker is not None:
                    await asyncio.wait_for(host.advisor._worker, 2.0)
            finally:
                if sess is not None:
                    await sess.close()
                await host.reserve.close()
                await host.advisor.close()
                for proc in launched:
                    if proc.returncode is None:
                        await asyncio.wait_for(proc.wait(), 2.0)

        self.assertEqual(host.sessions, {})
        self.assertIsNone(host.reserve.cold)
        self.assertIsNone(host.reserve.entry)
        for proc in launched:
            self.assertEqual(proc.returncode, 0)

        self.assertEqual(len(advisor_calls), 1)
        snap = advisor_calls[0].snapshot
        self.assertEqual(snap["stage"], "visible")
        self.assertEqual(snap["trigger"], "visible")
        self.assertTrue(snap["shown"])
        self.assertEqual(snap["browser_ms"], 88)
        self.assertEqual(snap["first_frame_ms"], sess.connection.first_frame_ms)
        self.assertFalse(advisor_calls[0].cwd.exists(), "Advisor temp directory must be cleaned up")

        advisor_notes = [n for n in host.notes if n["ev"] == "advisor"]
        self.assertEqual(len(advisor_notes), 1)
        self.assertEqual(advisor_notes[0]["reason"], "ok")
        visible_notes = [n for n in host.notes if n["ev"] == "join" and n["reason"] == "visible"]
        self.assertEqual(len(visible_notes), 1)
        self.assertEqual(visible_notes[0]["browserMs"], 88)
        self.assertEqual([n for n in host.notes if n["ev"] == "session-job"], [])

    async def test_claim_final_verify_timeout_retires_stale_worker_and_preserves_next_round(self):
        # (a) 3rd verify (final pre-claim verify) blocks past claim(wait=.11):
        #     claim must return None within the single claim deadline without writing b'Y',
        #     retire and release the stale process, and a late return must neither
        #     deliver the expired worker nor overwrite a newly started round.
        host = make_host(self.root, self.store)
        proc1 = NS(stdin=Mock(), returncode=None, wait=AsyncMock(return_value=0), kill=Mock())
        proc2 = NS(stdin=Mock(), returncode=None, wait=AsyncMock(return_value=0), kill=Mock())
        launched = iter([proc1, proc2])
        third_entered = threading.Event()
        third_release = threading.Event()
        verify1_calls = 0

        async def fake_launch(module, waiting=False):
            return next(launched)

        def blocking_third_verify():
            nonlocal verify1_calls
            verify1_calls += 1
            if verify1_calls == 3:
                third_entered.set()
                third_release.wait(5.0)
            return True

        with (
            patch("engine.reserve.launch", side_effect=fake_launch),
            patch("engine.reserve.memory_sample", return_value={"freeMB": 2048}),
        ):
            try:
                owner1 = (41, object())
                owner2 = (42, object())
                self.assertTrue(host.reserve.start_cold("engine.worker", owner1, verify=blocking_third_verify, lifetime=5.0))
                slot1 = host.reserve.cold
                await asyncio.wait_for(slot1.ready.wait(), 2.0)
                self.assertEqual(verify1_calls, 2)

                t0 = time.monotonic()
                claimed1 = await asyncio.wait_for(
                    host.reserve.claim("engine.worker", owner=owner1, wait=0.11),
                    1.0,
                )
                elapsed = time.monotonic() - t0
                self.assertIsNone(claimed1)
                self.assertTrue(third_entered.is_set())
                self.assertFalse(third_release.is_set())
                self.assertLess(elapsed, 0.9)
                proc1.stdin.write.assert_not_called()

                await asyncio.wait_for(slot1.task, 2.0)
                proc1.stdin.close.assert_called_once()
                self.assertIsNone(host.reserve.cold)
                self.assertEqual(host.reserve._retiring, set())

                # Start a fresh round before the blocked 3rd verify wakes up
                self.assertTrue(host.reserve.start_cold("engine.worker", owner2, verify=lambda: True, lifetime=5.0))
                slot2 = host.reserve.cold
                await asyncio.wait_for(slot2.ready.wait(), 2.0)

                # Unblock stale 3rd verify late -> must not deliver proc1 or affect round 2
                third_release.set()
                await asyncio.sleep(0.03)
                proc1.stdin.write.assert_not_called()
                self.assertIs(host.reserve.cold, slot2)
                self.assertTrue(host.reserve.has_cold(owner2))

                claimed2 = await asyncio.wait_for(
                    host.reserve.claim("engine.worker", owner=owner2, wait=1.0),
                    2.0,
                )
                self.assertIs(claimed2, proc2)
                proc2.stdin.write.assert_called_once_with(b"Y")
                proc1.stdin.write.assert_not_called()
                await asyncio.wait_for(slot2.task, 2.0)
            finally:
                third_release.set()
                await host.reserve.close()

        # (b) Explicit revocation during final verify still raises PermissionError without b'Y'
        host = make_host(self.root, self.store)
        revoked_proc = NS(stdin=Mock(), returncode=None, wait=AsyncMock(return_value=0), kill=Mock())
        revoke_calls = 0

        def revoke_on_third():
            nonlocal revoke_calls
            revoke_calls += 1
            return revoke_calls < 3

        with (
            patch("engine.reserve.launch", AsyncMock(return_value=revoked_proc)),
            patch("engine.reserve.memory_sample", return_value={"freeMB": 2048}),
        ):
            try:
                owner3 = (43, object())
                self.assertTrue(host.reserve.start_cold("engine.worker", owner3, verify=revoke_on_third, lifetime=5.0))
                slot3 = host.reserve.cold
                await asyncio.wait_for(slot3.ready.wait(), 2.0)
                with self.assertRaises(PermissionError):
                    await host.reserve.claim("engine.worker", owner=owner3, wait=1.0)
                await asyncio.wait_for(slot3.task, 2.0)
                revoked_proc.stdin.write.assert_not_called()
                revoked_proc.stdin.close.assert_called_once()
                self.assertIsNone(host.reserve.cold)
            finally:
                await host.reserve.close()

        # (c) Prewarm timeout in Stream._spawn still executes normal independent check and fallback
        host = make_host(self.root, self.store)
        stale_proc = NS(stdin=Mock(), returncode=None, wait=AsyncMock(return_value=0), kill=Mock())
        fresh_proc = NS(stdin=Mock(), stdout=asyncio.StreamReader(), returncode=None, wait=AsyncMock(return_value=0), kill=Mock())
        gate_entered = threading.Event()
        gate_release = threading.Event()
        fallback_calls = 0

        def slow_third_for_stream():
            nonlocal fallback_calls
            fallback_calls += 1
            if fallback_calls == 3:
                gate_entered.set()
                gate_release.wait(5.0)
            return True

        stream_launch = AsyncMock(return_value=fresh_proc)
        with (
            patch("engine.reserve.launch", AsyncMock(return_value=stale_proc)),
            patch("engine.stream.launch", stream_launch),
            patch("engine.reserve.memory_sample", return_value={"freeMB": 2048}),
        ):
            st = None
            try:
                owner4 = (44, object())
                self.assertTrue(host.reserve.start_cold("engine.worker", owner4, verify=slow_third_for_stream, lifetime=0.25))
                slot4 = host.reserve.cold
                await asyncio.wait_for(slot4.ready.wait(), 2.0)
                st = Stream(lambda: True, Mock())
                st.reserve = host.reserve
                st.cold_owner = owner4
                st._consume = AsyncMock()
                independent_check = Mock(return_value=True)
                st._spawn_permitted = independent_check
                await asyncio.wait_for(st._spawn(), 1.5)
                self.assertTrue(gate_entered.is_set())
                self.assertFalse(gate_release.is_set())
                independent_check.assert_called_once_with()
                self.assertIs(st.process, fresh_proc)
                self.assertFalse(st.prepared)
                stream_launch.assert_awaited_once_with("engine.worker")
                stale_proc.stdin.write.assert_not_called()
                await asyncio.wait_for(slot4.task, 2.0)
                stale_proc.stdin.close.assert_called_once()
            finally:
                gate_release.set()
                if st is not None:
                    await st.pause()
                await host.reserve.close()

    async def test_blocked_background_verify_respects_deadline_cancel_and_nonblocking_close(self):
        # (a) 1st background verify blocks: close() must not wait for the blocked thread,
        #     must clean up tasks, and a late return must never launch a worker.
        host = make_host(self.root, self.store)
        launch_mock = AsyncMock()
        first_entered = threading.Event()
        first_release = threading.Event()

        def blocked_first_verify():
            first_entered.set()
            first_release.wait(5.0)
            return True

        with (
            patch("engine.reserve.launch", launch_mock),
            patch("engine.reserve.memory_sample", return_value={"freeMB": 2048}),
        ):
            try:
                owner1 = (51, object())
                self.assertTrue(host.reserve.start_cold("engine.worker", owner1, verify=blocked_first_verify, lifetime=5.0))
                slot1 = host.reserve.cold
                self.assertTrue(await asyncio.to_thread(first_entered.wait, 2.0))

                await asyncio.wait_for(host.reserve.close(), 0.8)
                self.assertFalse(first_release.is_set())
                self.assertTrue(slot1.task.done())
                self.assertIsNone(host.reserve.cold)
                self.assertEqual(host.reserve._retiring, set())
                launch_mock.assert_not_awaited()

                # Late return after close must be a complete no-op
                first_release.set()
                await asyncio.sleep(0.03)
                launch_mock.assert_not_awaited()
                self.assertIsNone(host.reserve.cold)
            finally:
                first_release.set()
                await host.reserve.close()

        # (b) 2nd background verify (post-launch) blocks past round deadline:
        #     must abort at slot.deadline, release the spawned process without b'Y',
        #     and a late return must not disturb a subsequent round.
        host = make_host(self.root, self.store)
        proc1 = NS(stdin=Mock(), returncode=None, wait=AsyncMock(return_value=0), kill=Mock())
        proc2 = NS(stdin=Mock(), returncode=None, wait=AsyncMock(return_value=0), kill=Mock())
        procs = iter([proc1, proc2])

        async def seq_launch(module, waiting=False):
            return next(procs)

        second_entered = threading.Event()
        second_release = threading.Event()
        second_calls = 0

        def blocked_second_verify():
            nonlocal second_calls
            second_calls += 1
            if second_calls == 2:
                second_entered.set()
                second_release.wait(5.0)
            return True

        with (
            patch("engine.reserve.launch", side_effect=seq_launch),
            patch("engine.reserve.memory_sample", return_value={"freeMB": 2048}),
        ):
            try:
                owner2 = (52, object())
                owner3 = (53, object())
                self.assertTrue(host.reserve.start_cold("engine.worker", owner2, verify=blocked_second_verify, lifetime=0.25))
                slot2 = host.reserve.cold
                self.assertTrue(await asyncio.to_thread(second_entered.wait, 2.0))

                await asyncio.wait_for(slot2.task, 1.5)
                self.assertFalse(second_release.is_set())
                self.assertIsNone(host.reserve.cold)
                self.assertEqual(host.reserve._retiring, set())
                proc1.stdin.write.assert_not_called()
                proc1.stdin.close.assert_called_once()

                # Start a new round before the blocked 2nd verify wakes up
                self.assertTrue(host.reserve.start_cold("engine.worker", owner3, verify=lambda: True, lifetime=5.0))
                slot3 = host.reserve.cold
                await asyncio.wait_for(slot3.ready.wait(), 2.0)

                second_release.set()
                await asyncio.sleep(0.03)
                proc1.stdin.write.assert_not_called()
                self.assertIs(host.reserve.cold, slot3)
                claimed3 = await asyncio.wait_for(host.reserve.claim("engine.worker", owner=owner3, wait=1.0), 2.0)
                self.assertIs(claimed3, proc2)
                proc2.stdin.write.assert_called_once_with(b"Y")
                await asyncio.wait_for(slot3.task, 2.0)
            finally:
                second_release.set()
                await host.reserve.close()

        # (c) Cancelled 1st background verify aborts immediately; late False cannot revoke round 2
        host = make_host(self.root, self.store)
        proc_next = NS(stdin=Mock(), returncode=None, wait=AsyncMock(return_value=0), kill=Mock())
        cancel_entered = threading.Event()
        cancel_release = threading.Event()

        def late_false_verify():
            cancel_entered.set()
            cancel_release.wait(5.0)
            return False

        with (
            patch("engine.reserve.launch", AsyncMock(return_value=proc_next)) as next_launch,
            patch("engine.reserve.memory_sample", return_value={"freeMB": 2048}),
        ):
            try:
                owner_a = (54, object())
                owner_b = (55, object())
                self.assertTrue(host.reserve.start_cold("engine.worker", owner_a, verify=late_false_verify, lifetime=5.0))
                self.assertTrue(await asyncio.to_thread(cancel_entered.wait, 2.0))

                task_a = host.reserve.cancel_cold(owner_a)
                self.assertIsNotNone(task_a)
                await asyncio.wait_for(task_a, 0.8)
                self.assertFalse(cancel_release.is_set())
                self.assertIsNone(host.reserve.cold)
                self.assertEqual(host.reserve._retiring, set())
                next_launch.assert_not_awaited()

                self.assertTrue(host.reserve.start_cold("engine.worker", owner_b, verify=lambda: True, lifetime=5.0))
                slot_b = host.reserve.cold
                await asyncio.wait_for(slot_b.ready.wait(), 2.0)

                cancel_release.set()
                await asyncio.sleep(0.03)
                self.assertIs(host.reserve.cold, slot_b)
                claimed_b = await asyncio.wait_for(host.reserve.claim("engine.worker", owner=owner_b, wait=1.0), 2.0)
                self.assertIs(claimed_b, proc_next)
                proc_next.stdin.write.assert_called_once_with(b"Y")
                await asyncio.wait_for(slot_b.task, 2.0)
            finally:
                cancel_release.set()
                await host.reserve.close()


if __name__ == "__main__":
    unittest.main()
