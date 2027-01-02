"""Tests for hot-window queued handoff acks and stalled recovery rechecks."""
import asyncio
import contextlib
import json
import time
from types import SimpleNamespace as State
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

import engine.session as session_mod
import engine.stream as stream_mod
import engine.worker as worker_mod
from engine.frames import Profile
from engine.layout import Target
from engine.link import payload
from engine.session import Session
from engine.stream import Stream


class FakeClock:
    """Deterministic virtual monotonic clock driving asyncio waits without real sleeps."""

    def __init__(self, start=1000.0):
        self.now = start
        self.scheduled = []
        self._seq = 0

    def at(self, delay, callback):
        self._seq += 1
        self.scheduled.append((self.now + delay, self._seq, callback))
        self.scheduled.sort(key=lambda item: (item[0], item[1]))

    async def flush(self):
        while self.scheduled and self.scheduled[0][0] <= self.now + 1e-9:
            _, _, cb = self.scheduled.pop(0)
            result = cb()
            if asyncio.iscoroutine(result):
                await result
            for _ in range(4):
                await asyncio.sleep(0)

    async def wait(self, fs, timeout=None, **kw):
        fut = next(iter(fs))
        await self.flush()
        if fut.done():
            return {fut}, set()
        if timeout is None:
            while not fut.done() and self.scheduled:
                self.now = max(self.now, self.scheduled[0][0])
                await self.flush()
            return ({fut}, set()) if fut.done() else (set(), {fut})
        target = self.now + max(0.0, timeout)
        while not fut.done():
            if self.scheduled and self.scheduled[0][0] <= target + 1e-9:
                self.now = max(self.now, self.scheduled[0][0])
                await self.flush()
            else:
                self.now = target
                await self.flush()
                break
        return ({fut}, set()) if fut.done() else (set(), {fut})

    async def wait_for(self, aw, timeout):
        task = asyncio.ensure_future(aw)
        for _ in range(3):
            await asyncio.sleep(0)
            if task.done():
                return task.result()
        done, _ = await self.wait((task,), timeout=timeout)
        if done:
            return task.result()
        task.cancel()
        with contextlib.suppress(BaseException):
            await task
        raise TimeoutError()


class TimeProxy:
    def __init__(self, clock):
        self._clock = clock

    def monotonic(self):
        return self._clock.now

    def perf_counter(self):
        return time.perf_counter()

    def __getattr__(self, name):
        return getattr(time, name)


class AsyncioProxy:
    def __init__(self, clock):
        self._clock = clock

    def wait(self, fs, timeout=None, **kw):
        return self._clock.wait(fs, timeout=timeout, **kw)

    def wait_for(self, aw, timeout):
        return self._clock.wait_for(aw, timeout)

    def __getattr__(self, name):
        return getattr(asyncio, name)


class FakeStdin:
    def __init__(self, on_write, on_close):
        self._on_write = on_write
        self._on_close = on_close
        self._closed = False

    def is_closing(self):
        return self._closed

    def write(self, data):
        if not self._closed:
            self._on_write(data)

    def close(self):
        if not self._closed:
            self._closed = True
            self._on_close()


class FakeProc:
    def __init__(self, on_command=None):
        self.stdout = asyncio.StreamReader()
        self.returncode = None
        self.commands = []
        self._done = asyncio.Event()
        self._on_command = on_command
        self.stdin = FakeStdin(self._recv_stdin, self._finish)

    def _recv_stdin(self, raw):
        for line in raw.splitlines():
            if line:
                cmd = json.loads(line.decode("utf-8"))
                self.commands.append(cmd)
                if self._on_command:
                    self._on_command(self, cmd)

    def emit(self, kind, ticket, body=b"", seq=0, tick=0):
        if self.returncode is None:
            self.stdout.feed_data(payload(kind, ticket, body, seq, tick))

    def emit_idr(self, ticket, tag=b"idr"):
        clock = round(time.perf_counter() * 90000)
        self.emit(b"V", ticket, b"\x00\x00\x01\x65" + tag, 1, clock)

    def _finish(self):
        if self.returncode is None:
            self.returncode = 0
        self.stdout.feed_eof()
        self._done.set()

    def kill(self):
        self._finish()

    async def wait(self):
        await self._done.wait()
        return self.returncode


def make_pump():
    pump = worker_mod.Pump.__new__(worker_mod.Pump)
    pump.active = True
    pump.current = 1
    pump.wanted = 1
    pump.input = None
    pump.target = None
    pump.jobs = set()
    pump.video = Mock()
    pump.next_job = None
    pump.changing = asyncio.Lock()
    pump.started = 0.0
    pump.broken = False
    pump.queue_ms = 0.0
    pump.size_seen = None
    pump.selection = None
    pump.renew_task = None
    pump.check_task = None
    pump.renewed = 0
    pump.last_layers = None
    pump.media_timer = Mock()
    return pump


class WorkerQueuedAckTests(IsolatedAsyncioTestCase):
    async def test_worker_emits_queued_immediately_before_waiting_for_prepare_lock(self):
        pump = make_pump()
        emitted = []
        inbox = asyncio.Queue()
        entered_prepare = asyncio.Event()

        async def fake_command_lines(_fd):
            while True:
                item = await inbox.get()
                if item is None:
                    return
                yield item

        def fake_emit(kind, ticket, body, *args):
            emitted.append((kind, ticket, body))
            if kind == b"S" and body == b"prepare":
                entered_prepare.set()

        renew_cancelled = asyncio.Event()

        async def fake_renew():
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                renew_cancelled.set()
                raise

        pump.renew_task = asyncio.create_task(fake_renew())
        await asyncio.sleep(0)

        fresh_box = State(closed=False, latest=object())
        fresh_capture = State(box=fresh_box, end=AsyncMock())

        with patch.object(worker_mod, "command_lines", fake_command_lines), \
                patch.object(worker_mod, "emit", fake_emit), \
                patch.object(worker_mod, "unpack", return_value=Target("window")), \
                patch.object(worker_mod, "open_capture", AsyncMock(return_value=fresh_capture)), \
                patch.object(worker_mod.sys, "stdin", State(fileno=lambda: 0)):
            cmd_task = asyncio.create_task(pump.commands())
            try:
                async with pump.changing:
                    select_cmd = dict(op="select", mode="window", tier="1080", hz=60, ticket=9,
                                      hwnd=101, pid=202, **{"class": "TestWindow"})
                    await inbox.put(json.dumps(select_cmd).encode("ascii"))
                    for _ in range(5):
                        await asyncio.sleep(0)
                    # While prepare is blocked on self.changing, queued ack is already emitted.
                    self.assertEqual(emitted, [(b"S", 9, b"queued")])
                    self.assertFalse(entered_prepare.is_set())
                    self.assertTrue(renew_cancelled.is_set())
                await asyncio.wait_for(entered_prepare.wait(), 1.0)
                if pump.next_job:
                    await asyncio.wait_for(pump.next_job, 1.0)
                self.assertEqual(emitted[:2], [(b"S", 9, b"queued"), (b"S", 9, b"prepare")])
                self.assertEqual(pump.current, 9)
            finally:
                await inbox.put(None)
                await asyncio.wait_for(cmd_task, 1.0)

    async def test_worker_skips_prepare_if_cancelled_after_queued_while_waiting_lock(self):
        pump = make_pump()
        emitted = []
        inbox = asyncio.Queue()
        opened = Mock()

        async def fake_command_lines(_fd):
            while True:
                item = await inbox.get()
                if item is None:
                    return
                yield item

        with patch.object(worker_mod, "command_lines", fake_command_lines), \
                patch.object(worker_mod, "emit", lambda k, t, b, *a: emitted.append((k, t, b))), \
                patch.object(worker_mod, "open_capture", opened), \
                patch.object(worker_mod.sys, "stdin", State(fileno=lambda: 0)):
            cmd_task = asyncio.create_task(pump.commands())
            try:
                async with pump.changing:
                    await inbox.put(json.dumps(dict(op="select", mode="window", tier="1080", hz=60,
                                                    ticket=9, hwnd=101, pid=202, **{"class": "W"})).encode("ascii"))
                    for _ in range(4):
                        await asyncio.sleep(0)
                    self.assertEqual(emitted, [(b"S", 9, b"queued")])
                    await inbox.put(json.dumps(dict(op="cancel", ticket=9)).encode("ascii"))
                    for _ in range(4):
                        await asyncio.sleep(0)
                if pump.next_job:
                    await asyncio.wait_for(pump.next_job, 1.0)
                self.assertEqual(emitted, [(b"S", 9, b"queued")])
                opened.assert_not_called()
            finally:
                await inbox.put(None)
                await asyncio.wait_for(cmd_task, 1.0)


class StreamHandoffAckTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.clock = FakeClock(1000.0)
        self.time_patch = patch.object(stream_mod, "time", TimeProxy(self.clock))
        self.asyncio_patch = patch.object(stream_mod, "asyncio", AsyncioProxy(self.clock))
        self.time_patch.start()
        self.asyncio_patch.start()
        self.granted = True
        self.faults = []
        self.procs = []
        self.stream = Stream(lambda: self.granted, self.faults.append)
        self.profile = Profile()

    async def asyncTearDown(self):
        await self.stream._terminate()
        self.asyncio_patch.stop()
        self.time_patch.stop()

    def attach_hot_worker(self, on_command=None, *, ticket=1):
        proc = FakeProc(on_command=on_command)
        self.procs.append(proc)
        self.stream.process = proc
        self.stream.pipe_closed = False
        self.stream.accepted = ticket
        self.stream.generation = ticket
        self.stream.phase = "capture"
        self.stream.phase_at = self.clock.now
        self.stream.phase_ticket = ticket
        self.stream.consumer = asyncio.create_task(self.stream._consume(proc))
        return proc

    def install_spawn(self, on_command=None):
        async def fake_spawn():
            self.stream.timings = {}
            self.stream.launched = time.perf_counter()
            self.stream.phase = "spawn"
            self.stream.phase_at = self.clock.now
            self.stream.phase_ticket = 0
            self.stream.handoff_ack = None
            proc = FakeProc(on_command=on_command)
            self.procs.append(proc)
            self.stream.pipe_closed = False
            self.stream.process = proc
            self.stream.consumer = asyncio.create_task(self.stream._consume(proc))
        self.stream._spawn = fake_spawn

    def window_target(self, hwnd=50, owner=37):
        return Target("window", app=State(hwnd=hwnd, owner=owner, kind="AppWin"))

    async def test_hot_window_queued_ack_survives_past_1_55s_and_completes_without_restart(self):
        def on_cmd(proc, cmd):
            if cmd["op"] == "select":
                t = cmd["ticket"]
                self.clock.at(0.05, lambda: proc.emit(b"S", t, b"queued"))
                self.clock.at(2.20, lambda: proc.emit(b"S", t, b"prepare"))
                self.clock.at(2.35, lambda: proc.emit(b"S", t, b"target"))
                self.clock.at(2.50, lambda: proc.emit(b"S", t, b"capture"))
                self.clock.at(2.60, lambda: proc.emit_idr(t, b"win2"))

        proc = self.attach_hot_worker(on_command=on_cmd)
        self.install_spawn()
        await self.stream.select(self.window_target(), self.profile)
        self.assertIs(self.stream.process, proc)
        self.assertEqual(self.stream.accepted, 2)
        self.assertEqual(self.stream.restarts, 0)
        self.assertEqual(self.stream.startup_stalls, 0)
        self.assertEqual(self.stream.select_times["queued"], 50)
        self.assertEqual(self.stream.select_times["prepare"], 2200)
        packet = await asyncio.wait_for(self.stream.recv(), 1.0)
        self.assertTrue(bytes(packet).endswith(b"win2"))

    async def test_hot_window_queued_grace_is_bounded_and_respects_original_deadline(self):
        attempt0 = []
        start = self.clock.now

        def on_cmd(proc, cmd):
            if cmd["op"] == "select":
                t = cmd["ticket"]
                # First worker acknowledges queued at +0.05s but never reaches prepare.
                if t == 2:
                    self.clock.at(0.05, lambda: proc.emit(b"S", t, b"queued"))
                # Cold retry worker also sends queued, which must NOT expand deadline.
                elif t == 3:
                    self.clock.at(0.05, lambda: proc.emit(b"S", t, b"queued"))

        orig_terminate = self.stream._terminate

        async def track_terminate(**kw):
            if not attempt0:
                attempt0.append((self.clock.now - start, self.stream.last_stall))
            return await orig_terminate(**kw)

        self.attach_hot_worker(on_command=on_cmd)
        self.install_spawn(on_command=on_cmd)
        self.stream._terminate = track_terminate

        with self.assertRaises(RuntimeError):
            await self.stream.select(self.window_target(hwnd=88, owner=99), self.profile)

        # Attempt 0 timed out at ~3.05s (0.05s + 3.0s queued grace), not 1.55s and not 6.5s.
        self.assertEqual(len(attempt0), 1)
        self.assertAlmostEqual(attempt0[0][0], 3.05, delta=0.05)
        self.assertEqual(attempt0[0][1], "switch/queued")
        self.assertEqual(self.stream.restarts, 1)
        # Original overall hot deadline (9.15s) was never expanded.
        self.assertAlmostEqual(self.clock.now - start, 9.15, delta=0.06)
        selects = [c for p in self.procs for c in p.commands if c["op"] == "select"]
        self.assertEqual([(c["mode"], c["hwnd"], c["pid"]) for c in selects],
                         [("window", 88, 99), ("window", 88, 99)])

    async def test_hot_window_queued_grace_cannot_expand_tighter_caller_last(self):
        proc = self.attach_hot_worker()
        self.stream.generation = 2
        wait = asyncio.get_running_loop().create_future()
        self.stream.pending[2] = wait
        start = self.clock.now
        self.stream.phase, self.stream.phase_at, self.stream.phase_ticket = "dispatch", start, 2
        self.stream.handoff_ack = (2, start)
        self.clock.at(0.05, lambda: proc.emit(b"S", 2, b"queued"))
        with self.assertRaises(TimeoutError):
            await self.stream._first(wait, start + 2.0, True, window=True)
        self.assertEqual(self.stream.phase, "queued")
        self.assertAlmostEqual(self.clock.now - start, 2.0, delta=0.02)
        self.stream.pending.pop(2, None)

    async def test_without_queued_ack_still_times_out_at_1_55s_despite_ordinary_status(self):
        start = self.clock.now
        attempt0 = []

        def on_cmd(proc, cmd):
            if cmd["op"] == "select" and cmd["ticket"] == 2:
                # Worker keeps streaming old ticket frames, metrics, dimensions, and startup status
                # but never emits S(2, b"queued").
                for offset in (0.2, 0.5, 0.8, 1.1, 1.4):
                    self.clock.at(offset, lambda p=proc: (
                        p.emit_idr(1, b"old"),
                        p.emit(b"M", 1, dict(sourceFps=30)),
                        p.emit(b"D", 1, dict(w=800, h=600, at=time.perf_counter())),
                        p.emit(b"S", 0, b"ready"),
                    ))

        orig_terminate = self.stream._terminate

        async def track_terminate(**kw):
            if not attempt0:
                attempt0.append((self.clock.now - start, self.stream.last_stall))
            return await orig_terminate(**kw)

        self.attach_hot_worker(on_command=on_cmd)
        self.install_spawn()
        self.stream._terminate = track_terminate

        with self.assertRaises(RuntimeError):
            await self.stream.select(self.window_target(), self.profile)

        self.assertAlmostEqual(attempt0[0][0], 1.55, delta=0.05)
        self.assertEqual(attempt0[0][1], "switch/dispatch")
        self.assertEqual(self.stream.restarts, 1)

    async def test_stale_duplicate_and_late_queued_never_extend(self):
        # 1) Stale ticket queued (ticket 0 and old ticket 1) during ticket 2 dispatch -> 1.55s timeout.
        proc = self.attach_hot_worker()
        self.stream.generation = 2
        wait = asyncio.get_running_loop().create_future()
        self.stream.pending[2] = wait
        start = self.clock.now
        self.stream.phase, self.stream.phase_at, self.stream.phase_ticket = "dispatch", start, 2
        self.stream.handoff_ack = (2, start)
        self.clock.at(0.10, lambda: proc.emit(b"S", 1, b"queued"))
        self.clock.at(0.20, lambda: proc.emit(b"S", 0, b"queued"))
        with self.assertRaises(TimeoutError):
            await self.stream._first(wait, start + 6.5, True, window=True)
        self.assertEqual(self.stream.phase, "dispatch")
        self.assertAlmostEqual(self.clock.now - start, 1.55, delta=0.02)
        self.stream.pending.pop(2, None)

        # 2) Duplicate queued for the same ticket cannot re-extend past the single 3.0s grace.
        self.stream.generation = 3
        wait = asyncio.get_running_loop().create_future()
        self.stream.pending[3] = wait
        start = self.clock.now
        self.stream.phase, self.stream.phase_at, self.stream.phase_ticket = "dispatch", start, 3
        self.stream.handoff_ack = (3, start)
        self.clock.at(0.10, lambda: proc.emit(b"S", 3, b"queued"))
        self.clock.at(2.50, lambda: proc.emit(b"S", 3, b"queued"))
        with self.assertRaises(TimeoutError):
            await self.stream._first(wait, start + 6.5, True, window=True)
        self.assertEqual(self.stream.phase, "queued")
        self.assertAlmostEqual(self.clock.now - start, 3.10, delta=0.02)
        self.stream.pending.pop(3, None)

        # 3) Out-of-order late queued arriving after prepare cannot reset phase or extend prepare.
        self.stream.generation = 4
        wait = asyncio.get_running_loop().create_future()
        self.stream.pending[4] = wait
        start = self.clock.now
        self.stream.phase, self.stream.phase_at, self.stream.phase_ticket = "dispatch", start, 4
        self.stream.handoff_ack = (4, start)
        self.clock.at(0.20, lambda: proc.emit(b"S", 4, b"prepare"))
        self.clock.at(1.20, lambda: proc.emit(b"S", 4, b"queued"))
        with self.assertRaises(TimeoutError):
            await self.stream._first(wait, start + 6.5, True, window=True)
        self.assertEqual(self.stream.phase, "prepare")
        self.assertAlmostEqual(self.clock.now - start, 2.00, delta=0.02)
        self.stream.pending.pop(4, None)

        # 4) Late queued arriving at/after the 1.55s dispatch cutoff is rejected.
        self.stream.generation = 5
        wait = asyncio.get_running_loop().create_future()
        self.stream.pending[5] = wait
        start = self.clock.now
        self.stream.phase, self.stream.phase_at, self.stream.phase_ticket = "dispatch", start, 5
        self.stream.handoff_ack = (5, start)
        self.clock.now = start + 1.56
        self.stream.advance(5, b"queued")
        self.assertEqual(self.stream.phase, "dispatch")
        self.assertEqual(self.stream.phase_at, start)
        self.stream.pending.pop(5).cancel()

    async def test_cold_start_desktop_and_camera_never_extend_with_queued(self):
        # 1) Cold start (preloaded ready worker) selecting a window: queued is ignored (1.65s ready budget).
        proc = FakeProc()
        self.procs.append(proc)
        self.stream.process = proc
        self.stream.accepted = 0
        self.stream.generation = 0
        self.stream.phase = "ready"
        self.stream.phase_at = self.clock.now
        self.stream.phase_ticket = 0
        self.stream.consumer = asyncio.create_task(self.stream._consume(proc))
        start = self.clock.now
        attempt0 = []

        def on_cold_cmd(p, cmd):
            if cmd["op"] == "select" and cmd["ticket"] == 1:
                self.clock.at(1.00, lambda: p.emit(b"S", 1, b"queued"))

        proc._on_command = on_cold_cmd
        self.install_spawn()
        orig_terminate = self.stream._terminate

        async def track_cold(**kw):
            if not attempt0:
                attempt0.append((self.clock.now - start, self.stream.last_stall))
            return await orig_terminate(**kw)

        self.stream._terminate = track_cold
        with self.assertRaises(RuntimeError):
            await self.stream.select(self.window_target(), self.profile)
        self.assertAlmostEqual(attempt0[0][0], 1.65, delta=0.05)
        self.assertEqual(attempt0[0][1], "ready")

        # 2) Hot desktop switch: queued is ignored (still 1.55s dispatch timeout).
        await self.stream._terminate()
        self.stream._terminate = orig_terminate
        self.procs.clear()
        self.stream.restarts = 0
        start = self.clock.now
        attempt0 = []

        def on_desk_cmd(p, cmd):
            if cmd["op"] == "select" and cmd["ticket"] == 2:
                self.clock.at(0.05, lambda: p.emit(b"S", 2, b"queued"))

        self.attach_hot_worker(on_command=on_desk_cmd, ticket=1)
        self.install_spawn()

        async def track_desk(**kw):
            if not attempt0:
                attempt0.append((self.clock.now - start, self.stream.last_stall))
            return await orig_terminate(**kw)

        self.stream._terminate = track_desk
        with self.assertRaises(RuntimeError):
            await self.stream.select(Target("desktop"), self.profile)
        self.assertAlmostEqual(attempt0[0][0], 1.55, delta=0.05)
        self.assertEqual(attempt0[0][1], "switch/dispatch")

        # 3) Hot camera switch: queued is ignored and camera never retries.
        await self.stream._terminate()
        self.stream._terminate = orig_terminate
        self.procs.clear()
        self.stream.restarts = 0

        def on_cam_cmd(p, cmd):
            if cmd["op"] == "select" and cmd["ticket"] == 2:
                self.clock.at(0.05, lambda: p.emit(b"S", 2, b"queued"))
                self.clock.at(0.50, lambda: p._finish())

        self.attach_hot_worker(on_command=on_cam_cmd, ticket=1)
        self.install_spawn()
        with self.assertRaises(RuntimeError):
            await self.stream.select(Target("camera"), self.profile)
        self.assertEqual(self.stream.phase, "dispatch")
        self.assertEqual(self.stream.restarts, 0)
        selects = [c for p in self.procs for c in p.commands if c["op"] == "select"]
        self.assertEqual(len(selects), 1)

    async def test_revocation_during_queued_handoff_aborts_and_leaks_no_frames(self):
        # 1) invalidate() during queued wait aborts immediately and rejects subsequent frames.
        def on_cmd(proc, cmd):
            if cmd["op"] == "select":
                t = cmd["ticket"]
                self.clock.at(0.05, lambda: proc.emit(b"S", t, b"queued"))
                self.clock.at(0.50, lambda: (self.stream.invalidate(), proc.emit_idr(t, b"unauth")))

        self.attach_hot_worker(on_command=on_cmd)
        self.install_spawn()
        with self.assertRaises(PermissionError):
            await self.stream.select(self.window_target(), self.profile)
        self.assertEqual(self.stream.restarts, 0)
        self.assertEqual(self.stream.accepted, 0)
        self.assertTrue(self.stream.events.empty())

        # 2) allowed() becoming False after queued aborts without retrying or queueing frames.
        await self.stream._terminate()
        self.granted = True

        def on_cmd2(proc, cmd):
            if cmd["op"] == "select":
                t = cmd["ticket"]
                self.clock.at(0.05, lambda: proc.emit(b"S", t, b"queued"))
                self.clock.at(0.40, lambda: setattr(self, "granted", False))
                self.clock.at(0.45, lambda: proc.emit_idr(t, b"unauth2"))

        self.attach_hot_worker(on_command=on_cmd2, ticket=1)
        self.install_spawn()
        with self.assertRaises(PermissionError):
            await self.stream.select(self.window_target(), self.profile)
        self.assertEqual(self.stream.restarts, 0)
        self.assertTrue(self.stream.events.empty())

        # 3) allowed() False before queued prevents queued from ever extending.
        await self.stream._terminate()
        self.granted = True
        proc = self.attach_hot_worker(ticket=1)
        self.stream.generation = 2
        wait = asyncio.get_running_loop().create_future()
        self.stream.pending[2] = wait
        self.stream.phase, self.stream.phase_at, self.stream.phase_ticket = "dispatch", self.clock.now, 2
        self.stream.handoff_ack = (2, self.clock.now)
        self.granted = False
        self.stream.advance(2, b"queued")
        self.assertEqual(self.stream.phase, "dispatch")
        self.stream.pending.pop(2).cancel()

    async def test_hot_window_delayed_first_idr_after_capture_succeeds_without_restart(self):
        def on_cmd(proc, cmd):
            if cmd["op"] == "select":
                t = cmd["ticket"]
                self.clock.at(0.025, lambda: proc.emit(b"S", t, b"queued"))
                self.clock.at(0.100, lambda: proc.emit(b"S", t, b"prepare"))
                self.clock.at(0.200, lambda: proc.emit(b"S", t, b"target"))
                self.clock.at(0.360, lambda: proc.emit(b"S", t, b"capture"))
                self.clock.at(2.950, lambda: proc.emit_idr(t, b"win-late-idr"))

        proc = self.attach_hot_worker(on_command=on_cmd)
        self.install_spawn()
        await self.stream.select(self.window_target(hwnd=55, owner=77), self.profile)

        self.assertIs(self.stream.process, proc)
        self.assertEqual(self.stream.accepted, 2)
        self.assertEqual(self.stream.restarts, 0)
        self.assertEqual(self.stream.startup_stalls, 0)
        self.assertEqual(self.stream.select_times["queued"], 25)
        self.assertEqual(self.stream.select_times["prepare"], 100)
        self.assertEqual(self.stream.select_times["target"], 200)
        self.assertEqual(self.stream.select_times["capture"], 360)
        self.assertEqual(self.stream.select_times["frame"], 2950)
        packet = await asyncio.wait_for(self.stream.recv(), 1.0)
        self.assertTrue(bytes(packet).endswith(b"win-late-idr"))
        selects = [c for p in self.procs for c in p.commands if c["op"] == "select"]
        self.assertEqual([(c["mode"], c["hwnd"], c["pid"]) for c in selects],
                         [("window", 55, 77)])

    async def test_hot_window_capture_without_first_idr_is_capped_at_3_1s_and_keeps_9_15s_deadline(self):
        attempt0 = []
        start = self.clock.now

        def on_cmd(proc, cmd):
            if cmd["op"] == "select":
                t = cmd["ticket"]
                if t == 2:
                    self.clock.at(0.025, lambda: proc.emit(b"S", t, b"queued"))
                    self.clock.at(0.100, lambda: proc.emit(b"S", t, b"prepare"))
                    self.clock.at(0.200, lambda: proc.emit(b"S", t, b"target"))
                    self.clock.at(0.360, lambda: proc.emit(b"S", t, b"capture"))
                    # Duplicate/out-of-order/stale statuses and non-IDR packets must never re-extend capture.
                    self.clock.at(1.800, lambda: (
                        proc.emit(b"S", t, b"capture"),
                        proc.emit(b"S", t, b"target"),
                        proc.emit(b"S", t, b"prepare"),
                        proc.emit(b"S", t, b"queued"),
                    ))
                    self.clock.at(2.400, lambda: (
                        proc.emit(b"S", 1, b"capture"),
                        proc.emit(b"S", 0, b"ready"),
                        proc.emit_idr(1, b"old"),
                        proc.emit(b"M", 1, dict(sourceFps=30)),
                    ))
                    self.clock.at(2.800, lambda: proc.emit(
                        b"V", t, b"\x00\x00\x01\x41delta", 1, round(time.perf_counter() * 90000)
                    ))
                elif t == 3:
                    self.clock.at(0.300, lambda: proc.emit(b"S", t, b"capture"))

        orig_terminate = self.stream._terminate

        async def track_terminate(**kw):
            if not attempt0:
                attempt0.append((self.clock.now - start, self.stream.last_stall))
            return await orig_terminate(**kw)

        self.attach_hot_worker(on_command=on_cmd)
        self.install_spawn(on_command=on_cmd)
        self.stream._terminate = track_terminate

        with self.assertRaises(RuntimeError):
            await self.stream.select(self.window_target(hwnd=89, owner=98), self.profile)

        # Attempt 0 timed out at 0.36s + 3.10s = 3.46s, never re-extended by noise.
        self.assertEqual(len(attempt0), 1)
        self.assertAlmostEqual(attempt0[0][0], 3.46, delta=0.05)
        self.assertEqual(attempt0[0][1], "switch/capture")
        self.assertEqual(self.stream.restarts, 1)
        self.assertGreaterEqual(self.stream.dropped, 1)
        # Overall hot deadline (9.15s) was never extended.
        self.assertAlmostEqual(self.clock.now - start, 9.15, delta=0.06)
        selects = [c for p in self.procs for c in p.commands if c["op"] == "select"]
        self.assertEqual([(c["mode"], c["hwnd"], c["pid"]) for c in selects],
                         [("window", 89, 98), ("window", 89, 98)])

    async def test_hot_window_capture_still_capped_by_6_5s_first_attempt_and_caller_last(self):
        # 1) Late capture at +5.0s cannot push attempt 0 past 6.5s or overall past 9.15s.
        attempt0 = []
        start = self.clock.now

        def on_cmd(proc, cmd):
            if cmd["op"] == "select" and cmd["ticket"] == 2:
                self.clock.at(0.05, lambda: proc.emit(b"S", 2, b"queued"))
                self.clock.at(2.00, lambda: proc.emit(b"S", 2, b"prepare"))
                self.clock.at(3.20, lambda: proc.emit(b"S", 2, b"target"))
                self.clock.at(5.00, lambda: proc.emit(b"S", 2, b"capture"))

        orig_terminate = self.stream._terminate

        async def track_terminate(**kw):
            if not attempt0:
                attempt0.append((self.clock.now - start, self.stream.last_stall))
            return await orig_terminate(**kw)

        self.attach_hot_worker(on_command=on_cmd)
        self.install_spawn()
        self.stream._terminate = track_terminate

        with self.assertRaises(RuntimeError):
            await self.stream.select(self.window_target(hwnd=91, owner=92), self.profile)

        self.assertEqual(len(attempt0), 1)
        self.assertAlmostEqual(attempt0[0][0], 6.50, delta=0.05)
        self.assertEqual(attempt0[0][1], "switch/capture")
        self.assertEqual(self.stream.restarts, 1)
        self.assertAlmostEqual(self.clock.now - start, 9.15, delta=0.06)

        # 2) Tighter caller `last` cap in _first still bounds capture wait.
        await self.stream._terminate()
        self.stream._terminate = orig_terminate
        self.procs.clear()
        proc = self.attach_hot_worker()
        self.stream.generation = 2
        wait = asyncio.get_running_loop().create_future()
        self.stream.pending[2] = wait
        start = self.clock.now
        self.stream.phase, self.stream.phase_at, self.stream.phase_ticket = "dispatch", start, 2
        self.stream.handoff_ack = (2, start)
        self.clock.at(0.36, lambda: proc.emit(b"S", 2, b"capture"))
        with self.assertRaises(TimeoutError):
            await self.stream._first(wait, start + 2.5, True, window=True)
        self.assertEqual(self.stream.phase, "capture")
        self.assertAlmostEqual(self.clock.now - start, 2.5, delta=0.02)
        self.stream.pending.pop(2, None)

    async def test_capture_budget_only_relaxes_for_current_hot_window_ticket_and_keeps_overload(self):
        orig_terminate = self.stream._terminate

        # 1) Stale capture phase from the previous accepted ticket never gets 3.1s.
        proc = self.attach_hot_worker(ticket=1)
        self.stream.generation = 2
        wait = asyncio.get_running_loop().create_future()
        self.stream.pending[2] = wait
        start = self.clock.now
        self.clock.at(0.50, lambda: proc.emit(b"S", 1, b"capture"))
        with self.assertRaises(TimeoutError):
            await self.stream._first(wait, start + 6.5, True, window=True)
        self.assertAlmostEqual(self.clock.now - start, 1.65, delta=0.02)
        self.stream.pending.pop(2, None)

        # 2) Cold start window (no accepted picture yet) keeps 1.65s capture budget.
        await self.stream._terminate()
        self.procs.clear()
        proc = FakeProc()
        self.procs.append(proc)
        self.stream.process = proc
        self.stream.pipe_closed = False
        self.stream.accepted = 0
        self.stream.generation = 0
        self.stream.phase = "ready"
        self.stream.phase_at = self.clock.now
        self.stream.phase_ticket = 0
        self.stream.consumer = asyncio.create_task(self.stream._consume(proc))
        start = self.clock.now
        attempt0 = []

        def on_cold_cmd(p, cmd):
            if cmd["op"] == "select" and cmd["ticket"] == 1:
                self.clock.at(0.10, lambda: p.emit(b"S", 1, b"prepare"))
                self.clock.at(0.20, lambda: p.emit(b"S", 1, b"target"))
                self.clock.at(0.36, lambda: p.emit(b"S", 1, b"capture"))

        proc._on_command = on_cold_cmd
        self.install_spawn()

        async def track_cold(**kw):
            if not attempt0:
                attempt0.append((self.clock.now - start, self.stream.last_stall))
            return await orig_terminate(**kw)

        self.stream._terminate = track_cold
        with self.assertRaises(RuntimeError):
            await self.stream.select(self.window_target(), self.profile)
        self.assertAlmostEqual(attempt0[0][0], 2.01, delta=0.05)
        self.assertEqual(attempt0[0][1], "capture")

        # 3) Hot desktop switch without overload keeps 1.65s capture budget.
        await self.stream._terminate()
        self.stream._terminate = orig_terminate
        self.procs.clear()
        self.stream.restarts = 0
        start = self.clock.now
        attempt0 = []

        def on_desk_cmd(p, cmd):
            if cmd["op"] == "select" and cmd["ticket"] == 2:
                self.clock.at(0.10, lambda: p.emit(b"S", 2, b"prepare"))
                self.clock.at(0.20, lambda: p.emit(b"S", 2, b"target"))
                self.clock.at(0.36, lambda: p.emit(b"S", 2, b"capture"))

        self.attach_hot_worker(on_command=on_desk_cmd, ticket=1)
        self.install_spawn()

        async def track_desk(**kw):
            if not attempt0:
                attempt0.append((self.clock.now - start, self.stream.last_stall))
            return await orig_terminate(**kw)

        self.stream._terminate = track_desk
        with self.assertRaises(RuntimeError):
            await self.stream.select(Target("desktop"), self.profile)
        self.assertAlmostEqual(attempt0[0][0], 2.01, delta=0.05)
        self.assertEqual(attempt0[0][1], "switch/capture")

        # 4) Other stages on hot window switch (prepare 1.8s, target 3.5s) are unchanged.
        await self.stream._terminate()
        self.stream._terminate = orig_terminate
        self.procs.clear()
        proc = self.attach_hot_worker(ticket=1)
        self.stream.generation = 2
        wait = asyncio.get_running_loop().create_future()
        self.stream.pending[2] = wait
        start = self.clock.now
        self.stream.phase, self.stream.phase_at, self.stream.phase_ticket = "dispatch", start, 2
        self.stream.handoff_ack = (2, start)
        self.clock.at(0.10, lambda: proc.emit(b"S", 2, b"prepare"))
        with self.assertRaises(TimeoutError):
            await self.stream._first(wait, start + 6.5, True, window=True)
        self.assertEqual(self.stream.phase, "prepare")
        self.assertAlmostEqual(self.clock.now - start, 1.90, delta=0.02)
        self.stream.pending.pop(2, None)

        self.stream.generation = 3
        wait = asyncio.get_running_loop().create_future()
        self.stream.pending[3] = wait
        start = self.clock.now
        self.stream.phase, self.stream.phase_at, self.stream.phase_ticket = "dispatch", start, 3
        self.stream.handoff_ack = (3, start)
        self.clock.at(0.20, lambda: proc.emit(b"S", 3, b"target"))
        with self.assertRaises(TimeoutError):
            await self.stream._first(wait, start + 6.5, True, window=True)
        self.assertEqual(self.stream.phase, "target")
        self.assertAlmostEqual(self.clock.now - start, 3.70, delta=0.02)
        self.stream.pending.pop(3, None)

        # 5) Existing overload capture=3.1s budget is preserved for desktop and not stacked for window.
        await self.stream._terminate()
        self.procs.clear()
        self.stream.restarts = 0

        def on_overload_desk(p, cmd):
            if cmd["op"] == "select" and cmd["ticket"] == 2:
                self.clock.at(0.10, lambda: p.emit(b"S", 2, b"prepare"))
                self.clock.at(0.20, lambda: p.emit(b"S", 2, b"target"))
                self.clock.at(0.36, lambda: p.emit(b"S", 2, b"capture"))
                self.clock.at(2.95, lambda: p.emit_idr(2, b"desk-overload"))

        proc = self.attach_hot_worker(on_command=on_overload_desk, ticket=1)
        self.install_spawn()
        self.stream.last_overload = self.clock.now - 1.0
        await self.stream.select(Target("desktop"), self.profile)
        self.assertIs(self.stream.process, proc)
        self.assertEqual(self.stream.accepted, 2)
        self.assertEqual(self.stream.restarts, 0)
        packet = await asyncio.wait_for(self.stream.recv(), 1.0)
        self.assertTrue(bytes(packet).endswith(b"desk-overload"))

        await self.stream._terminate()
        self.procs.clear()
        self.stream.restarts = 0
        start = self.clock.now
        attempt0 = []

        def on_overload_win(p, cmd):
            if cmd["op"] == "select" and cmd["ticket"] == 2:
                self.clock.at(0.36, lambda: p.emit(b"S", 2, b"capture"))

        self.attach_hot_worker(on_command=on_overload_win, ticket=1)
        self.install_spawn()
        self.stream.last_overload = self.clock.now - 1.0

        async def track_overload_win(**kw):
            if not attempt0:
                attempt0.append((self.clock.now - start, self.stream.last_stall))
            return await orig_terminate(**kw)

        self.stream._terminate = track_overload_win
        with self.assertRaises(RuntimeError):
            await self.stream.select(self.window_target(), self.profile)
        self.stream._terminate = orig_terminate
        self.assertAlmostEqual(attempt0[0][0], 3.46, delta=0.05)
        self.assertEqual(attempt0[0][1], "switch/capture")

    async def test_revocation_during_extended_hot_window_capture_aborts_without_restart_or_leak(self):
        # 1) invalidate() during the extended capture wait (past 2.01s) aborts and leaks nothing.
        def on_cmd(proc, cmd):
            if cmd["op"] == "select":
                t = cmd["ticket"]
                self.clock.at(0.025, lambda: proc.emit(b"S", t, b"queued"))
                self.clock.at(0.100, lambda: proc.emit(b"S", t, b"prepare"))
                self.clock.at(0.200, lambda: proc.emit(b"S", t, b"target"))
                self.clock.at(0.360, lambda: proc.emit(b"S", t, b"capture"))
                self.clock.at(2.300, lambda: (self.stream.invalidate(), proc.emit_idr(t, b"unauth-cap")))

        self.attach_hot_worker(on_command=on_cmd)
        self.install_spawn()
        with self.assertRaises(PermissionError):
            await self.stream.select(self.window_target(), self.profile)
        self.assertEqual(self.stream.restarts, 0)
        self.assertEqual(self.stream.accepted, 0)
        self.assertTrue(self.stream.events.empty())

        # 2) allowed() turning False during the extended capture wait aborts and leaks nothing.
        await self.stream._terminate()
        self.granted = True

        def on_cmd2(proc, cmd):
            if cmd["op"] == "select":
                t = cmd["ticket"]
                self.clock.at(0.025, lambda: proc.emit(b"S", t, b"queued"))
                self.clock.at(0.100, lambda: proc.emit(b"S", t, b"prepare"))
                self.clock.at(0.200, lambda: proc.emit(b"S", t, b"target"))
                self.clock.at(0.360, lambda: proc.emit(b"S", t, b"capture"))
                self.clock.at(2.300, lambda: setattr(self, "granted", False))
                self.clock.at(2.350, lambda: proc.emit_idr(t, b"unauth-cap2"))

        self.attach_hot_worker(on_command=on_cmd2, ticket=1)
        self.install_spawn()
        with self.assertRaises(PermissionError):
            await self.stream.select(self.window_target(), self.profile)
        self.assertEqual(self.stream.restarts, 0)
        self.assertTrue(self.stream.events.empty())


class StalledRecoveryRaceTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.clock = FakeClock(2000.0)
        self.time_patch = patch.object(stream_mod, "time", TimeProxy(self.clock))
        self.session_time_patch = patch.object(session_mod, "time", TimeProxy(self.clock))
        self.asyncio_patch = patch.object(stream_mod, "asyncio", AsyncioProxy(self.clock))
        self.time_patch.start()
        self.session_time_patch.start()
        self.asyncio_patch.start()
        self.granted = True
        self.peer = self._build_session()

    async def asyncTearDown(self):
        v = self.peer.video
        if v.consumer and not v.consumer.done():
            v.process = None
            v.consumer.cancel()
            await asyncio.gather(v.consumer, return_exceptions=True)
        self.asyncio_patch.stop()
        self.session_time_patch.stop()
        self.time_patch.stop()

    def _build_session(self, on_command=None):
        s = Session.__new__(Session)
        s.operation = asyncio.Lock()
        s.target = Target("window")
        s.changing = False
        s.queued_inputs = []
        s.input = State(release=Mock())
        s.pending_repair = True
        s.host = State(note=Mock(), guard=State(mode="control"))
        s.connection = None
        s.issues = 0
        s.retry_at = 0.0
        s.tier = Profile()
        s.can_send = lambda: self.granted
        s.send = Mock()
        s.status = Mock()
        s.video = v = Stream(s.can_send, Mock())
        v.select = AsyncMock()
        v.pause = AsyncMock()
        v.generation = v.accepted = 4
        proc = FakeProc(on_command=on_command)
        v.process = proc
        v.pipe_closed = False
        v.last_worker = self.clock.now - 0.2
        v.last_image = self.clock.now - 5.0
        v.delivered = self.clock.now - 5.0
        v.consumer = asyncio.create_task(v._consume(proc))
        s.last_progress = self.clock.now - 5.0
        s.last_seen_source = 0
        s.viewer_check = None
        s.recovery_number = 0
        s.recovery_receipt = None
        return s

    async def test_stalled_keeps_live_worker_when_receive_send_and_keyframe_recover_during_renew(self):
        s = self.peer
        proc = s.video.process
        delivered_packets = []

        async def consume_rtp():
            delivered_packets.append(await s.video.recv())

        rtp_task = asyncio.create_task(consume_rtp())

        def on_cmd(p, cmd):
            if cmd["op"] == "renew":
                req_id = cmd["id"]
                self.clock.at(0.30, lambda: p.emit_idr(4, b"recovered"))
                self.clock.at(0.60, lambda: p.emit(b"R", 4, dict(id=req_id, ok=False)))

        proc._on_command = on_cmd
        await s.repair("stalled", s.target, 4)
        await asyncio.wait_for(rtp_task, 1.0)

        self.assertEqual(len(delivered_packets), 1)
        self.assertTrue(bytes(delivered_packets[0]).endswith(b"recovered"))
        self.assertIs(s.video.process, proc)
        s.video.pause.assert_not_called()
        s.video.select.assert_not_called()
        self.assertEqual(s.video.restarts, 0)
        s.send.assert_any_call(dict(event="resumed", mode="window", frameTicket=4))
        self.assertFalse(s.pending_repair or s.changing)

    async def test_stalled_keeps_live_worker_when_renew_times_out_after_full_recovery(self):
        s = self.peer
        proc = s.video.process
        rtp_task = asyncio.create_task(s.video.recv())

        def on_cmd(p, cmd):
            if cmd["op"] == "renew":
                # Worker never answers renew (1.35s timeout), but existing stream resumes healthy IDR.
                self.clock.at(0.40, lambda: p.emit_idr(4, b"back"))

        proc._on_command = on_cmd
        await s.repair("stalled", s.target, 4)
        packet = await asyncio.wait_for(rtp_task, 1.0)

        self.assertTrue(bytes(packet).endswith(b"back"))
        self.assertIs(s.video.process, proc)
        s.video.pause.assert_not_called()
        s.video.select.assert_not_called()
        self.assertEqual(s.video.restarts, 0)

    async def test_stalled_does_not_suppress_true_stall_after_renew(self):
        s = self.peer
        proc = s.video.process

        def on_cmd(p, cmd):
            if cmd["op"] == "renew":
                self.clock.at(0.30, lambda: p.emit(b"R", 4, dict(id=cmd["id"], ok=False)))

        proc._on_command = on_cmd
        await s.repair("stalled", s.target, 4)

        s.video.pause.assert_awaited_once()
        s.video.select.assert_awaited_once()
        self.assertEqual(s.video.restarts, 1)

    async def test_stalled_does_not_keep_receive_only_recovery(self):
        s = self.peer
        proc = s.video.process

        def on_cmd(p, cmd):
            if cmd["op"] == "renew":
                # Worker delivers frame into Stream (last_image advances),
                # but RTP sender never calls recv() (delivered stays stale).
                self.clock.at(0.30, lambda: p.emit_idr(4, b"rx-only"))
                self.clock.at(0.60, lambda: p.emit(b"R", 4, dict(id=cmd["id"], ok=False)))

        proc._on_command = on_cmd
        await s.repair("stalled", s.target, 4)

        s.video.pause.assert_awaited_once()
        s.video.select.assert_awaited_once()
        self.assertEqual(s.video.restarts, 1)

    async def test_stalled_does_not_keep_send_only_recovery(self):
        s = self.peer
        proc = s.video.process
        # Receive was recent BEFORE started, then stopped; send was stalled.
        s.video.last_image = self.clock.now - 0.4
        s.video.delivered = self.clock.now - 5.0
        rtp_task = asyncio.create_task(s.video.recv())

        def flush_buffered():
            clock = round(time.perf_counter() * 90000)
            s.video.events.put_nowait((4, clock, b"\x00\x00\x01\x65buffered", None, 0))

        def on_cmd(p, cmd):
            if cmd["op"] == "renew":
                # Only send (delivered) advances during renew; last_image never moves.
                self.clock.at(0.20, flush_buffered)
                self.clock.at(0.50, lambda: p.emit(b"R", 4, dict(id=cmd["id"], ok=False)))

        proc._on_command = on_cmd
        await s.repair("stalled", s.target, 4)
        await asyncio.wait_for(rtp_task, 1.0)

        # Even though now - last_image <= 3.1, last_image never advanced during renew -> must restart.
        s.video.pause.assert_awaited_once()
        s.video.select.assert_awaited_once()
        self.assertEqual(s.video.restarts, 1)

    async def test_stalled_does_not_keep_unhealthy_keyframe_state(self):
        s = self.peer
        proc = s.video.process
        rtp_task = asyncio.create_task(s.video.recv())

        def on_cmd(p, cmd):
            if cmd["op"] == "renew":
                self.clock.at(0.25, lambda: p.emit_idr(4, b"ok-then-lost"))
                # Lose reference right before renew fails: waiting_key=True with recent waiting_since
                # makes stalled(now) False, yet keyframe health is broken -> must still restart.
                self.clock.at(0.50, lambda: s.video.lose_reference())
                self.clock.at(0.60, lambda: p.emit(b"R", 4, dict(id=cmd["id"], ok=False)))

        proc._on_command = on_cmd
        await s.repair("stalled", s.target, 4)
        await asyncio.wait_for(rtp_task, 1.0)

        self.assertTrue(s.video.waiting_key)
        s.video.pause.assert_awaited_once()
        s.video.select.assert_awaited_once()
        self.assertEqual(s.video.restarts, 1)

    async def test_stalled_recheck_rejects_mismatched_process_ticket_target_or_revocation(self):
        # 1) Different worker process swapped during renew -> must not keep.
        s = self.peer

        async def swap_proc(_timeout):
            self.clock.now += 0.4
            s.video.process = FakeProc()
            s.video.last_image = s.video.delivered = self.clock.now
            return False

        s.video.renew = AsyncMock(side_effect=swap_proc)
        await s.repair("stalled", s.target, 4)
        s.video.pause.assert_awaited_once()
        s.video.select.assert_awaited_once()

        # 2) Different ticket accepted during renew -> must not keep.
        s.video.pause.reset_mock()
        s.video.select.reset_mock()
        s.video.restarts = 0
        s.issues = 0
        s.retry_at = 0.0
        s.video.last_worker = self.clock.now - 0.1
        s.video.last_image = s.video.delivered = self.clock.now - 5.0
        s.video.accepted = s.video.generation = 4

        async def swap_ticket(_timeout):
            self.clock.now += 0.4
            s.video.accepted = 5
            s.video.last_image = s.video.delivered = self.clock.now
            return False

        s.video.renew = AsyncMock(side_effect=swap_ticket)
        await s.repair("stalled", s.target, 4)
        s.video.pause.assert_awaited_once()
        s.video.select.assert_awaited_once()

        # 3) Target changed during renew -> aborts without keeping or clobbering new target.
        s.video.pause.reset_mock()
        s.video.select.reset_mock()
        s.send.reset_mock()
        s.issues = 0
        s.retry_at = 0.0
        old_target = Target("window")
        new_target = Target("desktop")
        s.target = old_target
        s.video.last_worker = self.clock.now - 0.1
        s.video.last_image = s.video.delivered = self.clock.now - 5.0
        s.video.accepted = s.video.generation = 4

        async def swap_target(_timeout):
            self.clock.now += 0.4
            s.target = new_target
            s.video.last_image = s.video.delivered = self.clock.now
            return False

        s.video.renew = AsyncMock(side_effect=swap_target)
        await s.repair("stalled", old_target, 4)
        s.video.pause.assert_not_called()
        s.video.select.assert_not_called()
        self.assertNotIn("resumed", [call.args[0].get("event") for call in s.send.call_args_list])

        # 4) Permission revoked during renew -> aborts immediately and leaks no unauthorized frame.
        s.video.pause.reset_mock()
        s.video.select.reset_mock()
        s.send.reset_mock()
        s.issues = 0
        s.retry_at = 0.0
        s.target = old_target
        proc = FakeProc()
        if s.video.consumer and not s.video.consumer.done():
            s.video.consumer.cancel()
            await asyncio.gather(s.video.consumer, return_exceptions=True)
        s.video.process = proc
        s.video.pipe_closed = False
        s.video.consumer = asyncio.create_task(s.video._consume(proc))
        s.video.clear()
        s.video.last_worker = self.clock.now - 0.1
        s.video.last_image = s.video.delivered = self.clock.now - 5.0
        s.video.accepted = s.video.generation = 4

        async def revoke_during_renew(_timeout):
            self.clock.now += 0.4
            self.granted = False
            proc.emit_idr(4, b"unauth-stall")
            for _ in range(4):
                await asyncio.sleep(0)
            return False

        s.video.renew = AsyncMock(side_effect=revoke_during_renew)
        await s.repair("stalled", old_target, 4)
        s.video.pause.assert_not_called()
        s.video.select.assert_not_called()
        self.assertTrue(s.video.events.empty())
        self.assertNotIn("resumed", [call.args[0].get("event") for call in s.send.call_args_list])
