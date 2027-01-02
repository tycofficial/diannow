"""Offline stdlib-only unittest coverage for Advisor runtime timeout, in-flight
round deduplication, queued takeover/release, cancellation cleanup, re-initiation
after expiry, sanitized start/final host notes, prompt constraints, and refusal /
exit-code validation. Never launches real PowerShell, agy.exe, or services."""
from __future__ import annotations

import asyncio
from datetime import datetime
import json
from pathlib import Path
import tempfile
import time
import types
import unittest
from unittest.mock import patch

from engine.advisor import (
    DEFAULT_TIMEOUT,
    DEFAULT_TOTAL_TIMEOUT,
    WINDOW_NAME,
    Advisor,
    RunRequest,
    RunResult,
    render_prompt,
    round_token,
    verify_panel_run,
)


class FakeHost:
    def __init__(self, path: Path):
        self.path = path
        self.notes: list[dict] = []

    def note(self, event, reason=None, **extra):
        self.notes.append(dict(ev=event, reason=reason, **extra))


async def _wait_for_advisor(advisor: Advisor, timeout: float = 2.0):
    end = time.monotonic() + timeout
    while (advisor._worker is not None and not advisor._worker.done()) or advisor._queue:
        if time.monotonic() >= end:
            raise AssertionError("advisor worker did not drain in time")
        await asyncio.sleep(0.01)


def _write_panel_session(
    panel_root: Path,
    pid: int,
    *,
    name: str,
    prompt: str,
    worker: int = 9201,
    finished: bool = True,
    exit_text: str = "0\n",
    stderr_text: str = "",
    result_status: str = "SUCCESS",
    denied_actions: list | None = None,
) -> Path:
    now_dt = datetime.now()
    ts = now_dt.strftime("%Y%m%d%H%M%S") + f"{now_dt.microsecond // 1000:03d}"
    run_dir = panel_root / f"{ts}-{pid}"
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "task.json").write_text(
        json.dumps({"name": name, "prompt": prompt, "cmd": ["agy.exe", "NEVER_EXEC"]}, ensure_ascii=False),
        encoding="utf-8",
    )
    (run_dir / "run.json").write_text(
        json.dumps(
            {"worker": worker, "finished": finished, "step": "已完成", "result": "诊断完成"},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (run_dir / "exit.txt").write_text(exit_text, encoding="utf-8")
    (run_dir / "stderr.txt").write_text(stderr_text, encoding="utf-8")
    ev = {
        "event": "result",
        "result": {
            "status": result_status,
            "denied_actions": [] if denied_actions is None else list(denied_actions),
        },
    }
    (run_dir / "events.jsonl").write_text(
        json.dumps({"event": "message", "text": "PRIVATE_MODEL_OUTPUT"}) + "\n"
        + json.dumps(ev) + "\n",
        encoding="utf-8",
    )
    return run_dir


class AdvisorRuntimePromptAndConfigTests(unittest.TestCase):
    def test_prompt_enforces_160_char_six_item_budget_and_early_sampling_guidance(self):
        snap_unconfirmed = {
            "local_time": "2027-01-02 09:30:00",
            "pid": 24680,
            "flow": 11,
            "stage": "await-screen",
            "trigger": "slow",
            "stages": ["request", "answer", "channel", "authorized", "capture", "await-screen"],
            "elapsed_ms": 3200,
            "wall_ms": 3500,
            "stage_ms": 2800,
            "first_frame_ms": 95,
            "browser_ms": None,
            "shown": False,
            # Sensitive fields that must never enter prompt:
            "device": "d-secret-device-0001",
            "ip": "10.20.30.40",
            "password": "TopSecretPassword!",
            "log": "RAW_HOST_LOG_SHOULD_NOT_LEAK",
        }
        prompt = render_prompt(snap_unconfirmed)

        for required in (
            "六项合计尽量不超过160字",
            "首帧未确认",
            "采样较早",
            "不得虚报失败或成功",
            "首帧是否真正显示：否",
            "禁止使用任何工具",
            "禁止读写任何文件",
            "禁止执行命令",
            "禁止操作电脑",
            "禁止修改或发布代码",
            "禁止访问其他会话或本机进程",
            "1. 已接通",
            "2. 信令",
            "3. 验证",
            "4. 采集",
            "5. 发送",
            "6. 浏览器显示",
        ):
            self.assertIn(required, prompt)

        self.assertNotIn("首帧是否真正显示：是", prompt)
        for forbidden in (
            "d-secret-device-0001",
            "10.20.30.40",
            "TopSecretPassword!",
            "RAW_HOST_LOG_SHOULD_NOT_LEAK",
        ):
            self.assertNotIn(forbidden, prompt)

        est_prompt = render_prompt({
            "flow": 12,
            "stage": "display-estimate",
            "trigger": "display-estimate",
            "shown": True,
        })
        self.assertIn("仅旧版统计估计", est_prompt)
        self.assertNotIn("首帧是否真正显示：是", est_prompt)
        self.assertIn("六项合计尽量不超过160字", est_prompt)
        self.assertIn("不得虚报失败或成功", est_prompt)

    def test_default_total_timeout_180s_preserves_legacy_attr_and_explicit_custom_timeout(self):
        self.assertEqual(DEFAULT_TIMEOUT, 90.0)
        self.assertEqual(DEFAULT_TOTAL_TIMEOUT, 180.0)
        with tempfile.TemporaryDirectory() as tmp:
            host = FakeHost(Path(tmp))

            default_adv = Advisor(host)
            self.assertEqual(default_adv.timeout, 90.0)
            self.assertEqual(default_adv.total_timeout, 180.0)
            self.assertEqual(default_adv._effective_timeout(), 180.0)

            custom_short = Advisor(host, timeout=0.25)
            self.assertEqual(custom_short.timeout, 0.25)
            self.assertEqual(custom_short.total_timeout, 0.25)
            self.assertEqual(custom_short._effective_timeout(), 0.25)

            custom_90 = Advisor(host, timeout=90.0)
            self.assertEqual(custom_90.timeout, 90.0)
            self.assertEqual(custom_90.total_timeout, 90.0)
            self.assertEqual(custom_90._effective_timeout(), 90.0)

            custom_240 = Advisor(host, timeout=240.0)
            self.assertEqual(custom_240.timeout, 240.0)
            self.assertEqual(custom_240.total_timeout, 240.0)
            self.assertEqual(custom_240._effective_timeout(), 240.0)

            custom_total = Advisor(host, total_timeout=150.0)
            self.assertEqual(custom_total.timeout, 90.0)
            self.assertEqual(custom_total.total_timeout, 150.0)
            self.assertEqual(custom_total._effective_timeout(), 150.0)

            bounded_inf = Advisor(host, timeout=float("inf"))
            self.assertEqual(bounded_inf._effective_timeout(), 180.0)
            bounded_nan = Advisor(host, timeout=float("nan"))
            self.assertEqual(bounded_nan._effective_timeout(), 180.0)


class AdvisorRuntimeTests(unittest.IsolatedAsyncioTestCase):
    def _setup_external_workspace(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        host_dir = root / "host"
        host_dir.mkdir()
        (host_dir / "advisor.enabled").write_text("1", encoding="utf-8")
        sup_dir = root / "diannow-supervision"
        sup_dir.mkdir()
        pwsh = root / "Program Files" / "PowerShell" / "7" / "pwsh.exe"
        pwsh.parent.mkdir(parents=True)
        pwsh.write_bytes(b"")
        dispatch = sup_dir / "dispatch.ps1"
        dispatch.write_text("", encoding="utf-8")
        progress = sup_dir / "progress.ps1"
        progress.write_text("", encoding="utf-8")
        panel_root = root / "DIANNOW-Panel"
        panel_root.mkdir()
        return root, FakeHost(host_dir), pwsh.resolve(), dispatch.resolve(), progress.resolve(), panel_root

    def _make_runner_env(self, runner, **advisor_kwargs):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "advisor.enabled").write_text("1", encoding="utf-8")
        host = FakeHost(root)
        advisor = Advisor(host, runner=runner, **advisor_kwargs)
        advisor.activate(require_windows=False)
        return host, advisor

    async def test_external_finishes_normally_after_90s_within_180s_and_records_sanitized_start_and_final(self):
        _, host, pwsh, dispatch, _, panel_root = self._setup_external_workspace()
        now_box = [1000.0]
        captured_timeouts: list[float | None] = []
        dispatch_spawns: list[list[str]] = []
        dispatch_cwds: list[Path] = []
        assigned_pids: list[int] = []
        terminated_jobs: list[int] = []
        closed_jobs: list[int] = []

        class TrackedJob:
            def __init__(self):
                self.handle = 91001

            def assign(self, pid):
                assigned_pids.append(pid)
                return True

            def terminate(self):
                terminated_jobs.append(self.handle)

            def close(self):
                closed_jobs.append(self.handle)

        class FakeLongOkProc:
            def __init__(self, pid: int, prompt: str, name: str):
                self.pid = pid
                self.returncode = None
                self.stdout = None
                self.stderr = None
                self._prompt = prompt
                self._name = name

            def kill(self):
                self.returncode = -9

            async def wait(self):
                # Yield on event loop while advancing simulated diagnostic runtime past 90s (125s < 180s)
                for _ in range(5):
                    await asyncio.sleep(0.005)
                    now_box[0] += 25.0
                _write_panel_session(
                    panel_root,
                    self.pid,
                    name=self._name,
                    prompt=self._prompt,
                    exit_text="0\n",
                    stderr_text="",
                    result_status="SUCCESS",
                    denied_actions=[],
                )
                self.returncode = 0
                return 0

        async def fake_spawn(*cmd, **kwargs):
            dispatch_spawns.append(list(cmd))
            dispatch_cwds.append(Path(kwargs["cwd"]))
            name_idx = cmd.index("-Name") + 1
            task_idx = cmd.index("-Task") + 1
            return FakeLongOkProc(71001, cmd[task_idx], cmd[name_idx])

        real_wait_for = asyncio.wait_for

        async def spy_wait_for(aw, timeout=None):
            captured_timeouts.append(timeout)
            return await real_wait_for(aw, timeout)

        def forbid_progress_launch(*args, **kwargs):
            raise AssertionError("existing shared progress window must be reused without relaunch")

        adv = Advisor(
            host,
            job_factory=TrackedJob,
            panel_root=panel_root,
            progress_window_check=lambda title: True,
            progress_launcher=forbid_progress_launch,
            clock=lambda: now_box[0],
        )
        adv.activate(require_windows=False)

        ticks = 0
        stop_ticks = asyncio.Event()

        async def ticker():
            nonlocal ticks
            while not stop_ticks.is_set():
                ticks += 1
                await asyncio.sleep(0.005)

        tick_task = asyncio.create_task(ticker())
        try:
            with (
                patch("engine.advisor.os.name", "nt"),
                patch("engine.advisor.find_trusted_pwsh", return_value=pwsh),
                patch("engine.advisor.find_dispatch_script", return_value=dispatch),
                patch("engine.advisor.asyncio.create_subprocess_exec", side_effect=fake_spawn),
                patch("engine.advisor.asyncio.wait_for", side_effect=spy_wait_for),
            ):
                status = adv.submit(
                    {
                        "flow": 1001,
                        "stage": "await-screen",
                        "trigger": "slow",
                        "shown": False,
                        "device": "d-secret-never-log",
                    },
                    round_key=round_token("d-secret-never-log", "page-1"),
                    verify=lambda: True,
                )
                self.assertEqual(status, "queued")
                await _wait_for_advisor(adv)
        finally:
            stop_ticks.set()
            await tick_task

        # Non-blocking event loop remained responsive; single dispatch; 180s total timeout applied
        self.assertGreaterEqual(ticks, 2)
        self.assertEqual(len(dispatch_spawns), 1)
        self.assertIn(180.0, captured_timeouts)
        self.assertNotIn(90.0, captured_timeouts)
        self.assertEqual(assigned_pids, [71001])
        self.assertEqual(terminated_jobs, [])
        self.assertEqual(closed_jobs, [91001])
        self.assertFalse(dispatch_cwds[0].exists())

        # Host recorded sanitized start note BEFORE final status note; original ev=='advisor' filter intact
        start_indices = [i for i, n in enumerate(host.notes) if n["ev"] == "advisor-start"]
        final_indices = [i for i, n in enumerate(host.notes) if n["ev"] == "advisor"]
        self.assertEqual(len(start_indices), 1)
        self.assertEqual(len(final_indices), 1)
        self.assertLess(start_indices[0], final_indices[0])

        start_note = host.notes[start_indices[0]]
        final_note = host.notes[final_indices[0]]
        self.assertEqual(
            start_note,
            {"ev": "advisor-start", "reason": "started", "flow": 1001, "stage": "await-screen", "trigger": "slow"},
        )
        self.assertEqual(
            final_note,
            {"ev": "advisor", "reason": "ok", "flow": 1001, "stage": "await-screen", "code": 0, "ms": 125000},
        )
        notes_blob = str(host.notes)
        for forbidden in ("d-secret-never-log", "PRIVATE_MODEL_OUTPUT", "NEVER_EXEC", str(pwsh), str(dispatch)):
            self.assertNotIn(forbidden, notes_blob)
        await adv.close()

    async def test_hard_timeout_at_180s_and_explicit_custom_timeout_reclaim_process_group_and_enter_cooldown(self):
        _, host, pwsh, dispatch, _, panel_root = self._setup_external_workspace()

        class FakeProgressProc:
            def __init__(self, pid: int):
                self.pid = pid
                self.returncode = None
                self.killed = False

            def poll(self):
                return self.returncode

            def kill(self):
                self.killed = True
                self.returncode = -9

        class FakeHangingProc:
            def __init__(self, pid: int):
                self.pid = pid
                self.returncode = None
                self.stdout = None
                self.stderr = None
                self.killed = False
                self._done = asyncio.Event()

            def kill(self):
                self.killed = True
                self.returncode = -9
                self._done.set()

            async def wait(self):
                await self._done.wait()
                return self.returncode

        # Part A: Default bounded 180s hard timeout kills diagnostic Job Object + dispatch proc,
        # preserves independent shared progress window, cleans temp dir, records start+timeout, enters cooldown
        now_box = [2000.0]
        seen_timeouts: list[float | None] = []
        assigned_a: list[int] = []
        terminated_a: list[int] = []
        progress_a: list[FakeProgressProc] = []
        dispatch_a: list[FakeHangingProc] = []
        cwds_a: list[Path] = []

        class JobA:
            handle = 92001

            def assign(self, pid):
                assigned_a.append(pid)
                return True

            def terminate(self):
                terminated_a.append(self.handle)

            def close(self):
                pass

        def launch_progress_a(cmd, *, cwd, env):
            p = FakeProgressProc(35001)
            progress_a.append(p)
            return p

        async def spawn_a(*cmd, **kwargs):
            cwds_a.append(Path(kwargs["cwd"]))
            p = FakeHangingProc(72001)
            dispatch_a.append(p)
            return p

        real_wait_for = asyncio.wait_for

        async def trigger_180_timeout(aw, timeout=None):
            seen_timeouts.append(timeout)
            if timeout == 180.0:
                # Simulate reaching the bounded 180s hard deadline immediately
                now_box[0] += 180.0
                if hasattr(aw, "close"):
                    aw.close()
                raise TimeoutError()
            return await real_wait_for(aw, timeout)

        adv_default = Advisor(
            host,
            job_factory=JobA,
            panel_root=panel_root,
            progress_window_check=lambda title: bool(progress_a),
            progress_launcher=launch_progress_a,
            progress_wait_timeout=0.1,
            progress_poll_interval=0.01,
            clock=lambda: now_box[0],
        )
        adv_default.activate(require_windows=False)

        with (
            patch("engine.advisor.os.name", "nt"),
            patch("engine.advisor.find_trusted_pwsh", return_value=pwsh),
            patch("engine.advisor.find_dispatch_script", return_value=dispatch),
            patch("engine.advisor.asyncio.create_subprocess_exec", side_effect=spawn_a),
            patch("engine.advisor.asyncio.wait_for", side_effect=trigger_180_timeout),
        ):
            self.assertEqual(
                adv_default.submit({"flow": 2001, "stage": "answer", "trigger": "slow", "shown": False}),
                "queued",
            )
            await _wait_for_advisor(adv_default)
            # Timeout cooldown is active; next distinct flow is skipped without starting
            self.assertEqual(
                adv_default.submit({"flow": 2002, "stage": "answer", "trigger": "slow", "shown": False}),
                "cooldown",
            )

        self.assertIn(180.0, seen_timeouts)
        self.assertEqual(len(dispatch_a), 1)
        self.assertEqual(assigned_a, [72001])
        self.assertEqual(terminated_a, [92001])
        self.assertTrue(dispatch_a[0].killed)
        self.assertEqual(len(progress_a), 1)
        self.assertFalse(progress_a[0].killed)
        self.assertNotIn(progress_a[0].pid, assigned_a)
        self.assertFalse(cwds_a[0].exists())

        start_notes_a = [n for n in host.notes if n["ev"] == "advisor-start"]
        final_notes_a = [n for n in host.notes if n["ev"] == "advisor"]
        self.assertEqual(len(start_notes_a), 1)
        self.assertEqual(start_notes_a[0]["flow"], 2001)
        self.assertEqual([(n["flow"], n["reason"]) for n in final_notes_a], [(2001, "timeout"), (2002, "cooldown")])
        self.assertEqual(final_notes_a[0]["ms"], 180000)
        await adv_default.close()

        # Part B: Explicit custom short timeout (0.05s) still enforces hard timeout promptly
        host_b = FakeHost(host.path)
        terminated_b: list[int] = []
        dispatch_b: list[FakeHangingProc] = []
        cwds_b: list[Path] = []

        class JobB:
            handle = 92002

            def assign(self, pid):
                return True

            def terminate(self):
                terminated_b.append(self.handle)

            def close(self):
                pass

        async def spawn_b(*cmd, **kwargs):
            cwds_b.append(Path(kwargs["cwd"]))
            p = FakeHangingProc(72002)
            dispatch_b.append(p)
            return p

        adv_custom = Advisor(
            host_b,
            timeout=0.05,
            job_factory=JobB,
            panel_root=panel_root,
            progress_window_check=lambda title: True,
        )
        adv_custom.activate(require_windows=False)
        t0 = time.monotonic()
        with (
            patch("engine.advisor.os.name", "nt"),
            patch("engine.advisor.find_trusted_pwsh", return_value=pwsh),
            patch("engine.advisor.find_dispatch_script", return_value=dispatch),
            patch("engine.advisor.asyncio.create_subprocess_exec", side_effect=spawn_b),
        ):
            self.assertEqual(
                adv_custom.submit({"flow": 2010, "stage": "capture", "trigger": "slow", "shown": False}),
                "queued",
            )
            await _wait_for_advisor(adv_custom)
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertEqual(terminated_b, [92002])
        self.assertTrue(dispatch_b[0].killed)
        self.assertFalse(cwds_b[0].exists())
        self.assertTrue(any(n["ev"] == "advisor-start" and n["flow"] == 2010 for n in host_b.notes))
        self.assertTrue(any(n["ev"] == "advisor" and n["reason"] == "timeout" and n["flow"] == 2010 for n in host_b.notes))
        await adv_custom.close()

    async def test_same_round_dedup_across_25s_window_and_history_eviction_while_executing_or_queued(self):
        now_box = [100.0]
        exec_started = asyncio.Event()
        exec_release = asyncio.Event()
        blocker_started = asyncio.Event()
        blocker_release = asyncio.Event()
        calls: list[int] = []

        async def runner(req: RunRequest):
            flow = req.snapshot["flow"]
            calls.append(flow)
            if flow == 3001:
                exec_started.set()
                await exec_release.wait()
            elif flow == 9001:
                blocker_started.set()
                await blocker_release.wait()
            return RunResult(code=0)

        _, adv = self._make_runner_env(runner, max_queue=2, round_window=25.0, clock=lambda: now_box[0])

        # Part A: Same round executing past 25s AND after >256-entry history eviction must NEVER start again
        r_exec = round_token("d-exec", "page-exec")
        self.assertEqual(
            adv.submit({"flow": 3001, "stage": "await-screen", "trigger": "slow", "shown": False}, round_key=r_exec),
            "queued",
        )
        await asyncio.wait_for(exec_started.wait(), timeout=1.0)

        # Past 25s round_window while still executing
        now_box[0] += 40.0
        self.assertEqual(
            adv.submit({"flow": 3002, "stage": "visible", "trigger": "visible", "shown": True}, round_key=r_exec),
            "duplicate",
        )
        self.assertEqual(
            adv.submit({"flow": 3001, "stage": "closed", "trigger": "closed", "shown": False}, round_key=None),
            "duplicate",
        )

        # Fill queue + flood 270 distinct rounds so 3001 and r_exec are evicted from 256-cap history tables
        self.assertEqual(
            adv.submit({"flow": 3100, "stage": "visible", "trigger": "visible", "shown": True}, round_key=round_token("d-q1", "p")),
            "queued",
        )
        self.assertEqual(
            adv.submit({"flow": 3101, "stage": "visible", "trigger": "visible", "shown": True}, round_key=round_token("d-q2", "p")),
            "queued",
        )
        for i in range(270):
            res = adv.submit(
                {"flow": 3200 + i, "stage": "visible", "trigger": "visible", "shown": True},
                round_key=round_token(f"d-evict-{i}", "p"),
            )
            self.assertEqual(res, "queue-full")

        self.assertNotIn(3001, adv._seen_flows)
        self.assertNotIn(r_exec, adv._seen_rounds)

        # Advance past 90s (total 130s elapsed) -> still executing -> MUST still deduplicate!
        now_box[0] += 90.0
        self.assertEqual(
            adv.submit({"flow": 3003, "stage": "closed", "trigger": "closed", "shown": False}, round_key=r_exec),
            "duplicate",
        )
        self.assertEqual(
            adv.submit({"flow": 3001, "stage": "closed", "trigger": "closed", "shown": False}, round_key=None),
            "duplicate",
        )

        exec_release.set()
        await _wait_for_advisor(adv)
        self.assertEqual([f for f in calls if f in (3001, 3002, 3003)], [3001])

        # Part B: Same round QUEUED past 25s AND after >256-entry history eviction must NEVER duplicate
        self.assertEqual(
            adv.submit({"flow": 9001, "stage": "visible", "trigger": "visible", "shown": True}),
            "queued",
        )
        await asyncio.wait_for(blocker_started.wait(), timeout=1.0)

        r_queued = round_token("d-queued", "page-queued")
        self.assertEqual(
            adv.submit({"flow": 3501, "stage": "answer", "trigger": "slow", "shown": False}, round_key=r_queued),
            "queued",
        )
        self.assertEqual(
            adv.submit({"flow": 3599, "stage": "visible", "trigger": "visible", "shown": True}, round_key=round_token("d-pad", "p")),
            "queued",
        )

        # Exceed 25s round_window while 3501 is still queued
        now_box[0] += 40.0
        self.assertEqual(
            adv.submit({"flow": 3502, "stage": "visible", "trigger": "visible", "shown": True}, round_key=r_queued),
            "duplicate",
        )

        # Flood 270 distinct rounds to evict 3501 and r_queued from history tables
        for i in range(270):
            res = adv.submit(
                {"flow": 3600 + i, "stage": "visible", "trigger": "visible", "shown": True},
                round_key=round_token(f"d-qevict-{i}", "p"),
            )
            self.assertEqual(res, "queue-full")

        self.assertNotIn(3501, adv._seen_flows)
        self.assertNotIn(r_queued, adv._seen_rounds)

        # Still queued -> MUST deduplicate both by round_key and by flow!
        self.assertEqual(
            adv.submit({"flow": 3503, "stage": "closed", "trigger": "closed", "shown": False}, round_key=r_queued),
            "duplicate",
        )
        self.assertEqual(
            adv.submit({"flow": 3501, "stage": "closed", "trigger": "closed", "shown": False}, round_key=None),
            "duplicate",
        )

        blocker_release.set()
        await _wait_for_advisor(adv)
        self.assertEqual([f for f in calls if f in (3501, 3502, 3503)], [3501])
        await adv.close()

    async def test_queued_takeover_and_release_semantics_across_25s_and_eviction_vs_executing_block(self):
        now_box = [500.0]
        blocker_started = asyncio.Event()
        blocker_release = asyncio.Event()
        exec_started = asyncio.Event()
        exec_release = asyncio.Event()
        calls: list[dict] = []

        async def runner(req: RunRequest):
            calls.append(req.snapshot)
            flow = req.snapshot["flow"]
            if flow == 9101:
                blocker_started.set()
                await blocker_release.wait()
            elif flow == 4101:
                exec_started.set()
                await exec_release.wait()
            return RunResult(code=0)

        _, adv = self._make_runner_env(runner, max_queue=2, round_window=25.0, clock=lambda: now_box[0])

        # Part A: Queued item survives >25s + history eviction, then reclaim_queued releases it for takeover
        self.assertEqual(
            adv.submit({"flow": 9101, "stage": "visible", "trigger": "visible", "shown": True}),
            "queued",
        )
        await asyncio.wait_for(blocker_started.wait(), timeout=1.0)

        r_take = round_token("d-takeover", "page-takeover")
        self.assertEqual(
            adv.submit({"flow": 4001, "stage": "answer", "trigger": "slow", "shown": False}, round_key=r_take),
            "queued",
        )
        self.assertEqual(
            adv.submit({"flow": 4099, "stage": "visible", "trigger": "visible", "shown": True}, round_key=round_token("d-fill", "p")),
            "queued",
        )
        now_box[0] += 45.0
        for i in range(270):
            self.assertEqual(
                adv.submit(
                    {"flow": 4200 + i, "stage": "visible", "trigger": "visible", "shown": True},
                    round_key=round_token(f"d-tevict-{i}", "p"),
                ),
                "queue-full",
            )

        # Before reclaim: duplicate is blocked
        self.assertEqual(
            adv.submit({"flow": 4002, "stage": "visible", "trigger": "visible", "shown": True}, round_key=r_take),
            "duplicate",
        )
        # Reclaiming wrong flow does NOT release r_take
        self.assertFalse(adv.reclaim_queued(999999, round_key=r_take))
        self.assertEqual(
            adv.submit({"flow": 4004, "stage": "visible", "trigger": "visible", "shown": True}, round_key=r_take),
            "duplicate",
        )

        # Reclaim queued flow 4001 -> releases slot and round dedup so attempt 4003 takes over cleanly
        self.assertTrue(adv.reclaim_queued(4001, round_key=r_take))
        self.assertEqual(
            adv.submit({"flow": 4003, "stage": "visible", "trigger": "visible", "shown": True}, round_key=r_take),
            "queued",
        )

        blocker_release.set()
        await _wait_for_advisor(adv)
        take_calls = [s for s in calls if s["flow"] in (4001, 4002, 4003, 4004)]
        self.assertEqual(len(take_calls), 1)
        self.assertEqual(take_calls[0]["flow"], 4003)
        self.assertEqual(take_calls[0]["stage"], "visible")
        self.assertTrue(take_calls[0]["shown"])

        # Part B: Already-executing flow cannot be reclaimed and blocks takeover even past 25s
        r_run = round_token("d-running", "page-running")
        self.assertEqual(
            adv.submit({"flow": 4101, "stage": "answer", "trigger": "slow", "shown": False}, round_key=r_run),
            "queued",
        )
        await asyncio.wait_for(exec_started.wait(), timeout=1.0)
        now_box[0] += 45.0

        self.assertFalse(adv.reclaim_queued(4101, round_key=r_run))
        self.assertEqual(
            adv.submit({"flow": 4102, "stage": "visible", "trigger": "visible", "shown": True}, round_key=r_run),
            "duplicate",
        )
        exec_release.set()
        await _wait_for_advisor(adv)
        run_calls = [s for s in calls if s["flow"] in (4101, 4102)]
        self.assertEqual([s["flow"] for s in run_calls], [4101])
        await adv.close()

    async def test_cancellation_cleanup_releases_active_state_kills_job_and_cleans_temp_dir(self):
        _, host, pwsh, dispatch, _, panel_root = self._setup_external_workspace()
        dispatch_running = asyncio.Event()
        assigned: list[int] = []
        terminated: list[int] = []
        progress_procs: list[object] = []
        dispatch_procs: list[object] = []
        dispatch_cwds: list[Path] = []

        class FakeProgressProc:
            def __init__(self, pid: int):
                self.pid = pid
                self.returncode = None
                self.killed = False

            def poll(self):
                return self.returncode

            def kill(self):
                self.killed = True
                self.returncode = -9

        class FakeHangingProc:
            def __init__(self, pid: int):
                self.pid = pid
                self.returncode = None
                self.stdout = None
                self.stderr = None
                self.killed = False
                self._done = asyncio.Event()

            def kill(self):
                self.killed = True
                self.returncode = -9
                self._done.set()

            async def wait(self):
                dispatch_running.set()
                await self._done.wait()
                return self.returncode

        class TrackedJob:
            handle = 93001

            def assign(self, pid):
                assigned.append(pid)
                return True

            def terminate(self):
                terminated.append(self.handle)

            def close(self):
                pass

        def launch_progress(cmd, *, cwd, env):
            p = FakeProgressProc(36001)
            progress_procs.append(p)
            return p

        async def spawn_dispatch(*cmd, **kwargs):
            dispatch_cwds.append(Path(kwargs["cwd"]))
            p = FakeHangingProc(73001)
            dispatch_procs.append(p)
            return p

        adv = Advisor(
            host,
            job_factory=TrackedJob,
            panel_root=panel_root,
            progress_window_check=lambda title: bool(progress_procs),
            progress_launcher=launch_progress,
            progress_wait_timeout=0.1,
            progress_poll_interval=0.01,
        )
        adv.activate(require_windows=False)

        r1 = round_token("d-cancel-1", "p1")
        r2 = round_token("d-cancel-2", "p2")
        with (
            patch("engine.advisor.os.name", "nt"),
            patch("engine.advisor.find_trusted_pwsh", return_value=pwsh),
            patch("engine.advisor.find_dispatch_script", return_value=dispatch),
            patch("engine.advisor.asyncio.create_subprocess_exec", side_effect=spawn_dispatch),
        ):
            self.assertEqual(
                adv.submit({"flow": 5001, "stage": "capture", "trigger": "slow", "shown": False}, round_key=r1),
                "queued",
            )
            self.assertEqual(
                adv.submit({"flow": 5002, "stage": "visible", "trigger": "visible", "shown": True}, round_key=r2),
                "queued",
            )
            await asyncio.wait_for(dispatch_running.wait(), timeout=2.0)
            self.assertEqual(adv._active_flow, 5001)
            self.assertEqual(adv._active_round, r1)
            self.assertTrue(dispatch_cwds[0].exists())
            self.assertTrue(any(n["ev"] == "advisor-start" and n["flow"] == 5001 for n in host.notes))

            await adv.close()

        self.assertFalse(adv.active)
        self.assertIsNone(adv._worker)
        self.assertIsNone(adv._active_flow)
        self.assertIsNone(adv._active_round)
        self.assertEqual(len(adv._queue), 0)
        self.assertEqual(assigned, [73001])
        self.assertGreaterEqual(len(terminated), 1)
        self.assertTrue(dispatch_procs[0].killed)
        self.assertEqual(len(progress_procs), 1)
        self.assertFalse(progress_procs[0].killed)
        self.assertFalse(dispatch_cwds[0].exists())
        self.assertEqual(
            adv.submit({"flow": 5003, "stage": "visible", "trigger": "visible", "shown": True}, round_key=r1),
            "closed",
        )
        self.assertFalse(adv.reclaim_queued(5002, round_key=r2))

    async def test_reinitiation_allowed_after_round_window_expiry_for_both_short_and_long_runs(self):
        now_box = [100.0]
        long_started = asyncio.Event()
        long_release = asyncio.Event()
        calls: list[int] = []

        async def runner(req: RunRequest):
            flow = req.snapshot["flow"]
            calls.append(flow)
            if flow == 6010:
                long_started.set()
                await long_release.wait()
            return RunResult(code=0)

        _, adv = self._make_runner_env(runner, round_window=25.0, clock=lambda: now_box[0])

        # Part A: Short run blocks within 25s window, allows re-initiation once window expires
        r_short = round_token("d-short", "page-short")
        self.assertEqual(
            adv.submit({"flow": 6001, "stage": "visible", "trigger": "visible", "shown": True}, round_key=r_short),
            "queued",
        )
        await _wait_for_advisor(adv)

        now_box[0] += 10.0
        self.assertEqual(
            adv.submit({"flow": 6002, "stage": "visible", "trigger": "visible", "shown": True}, round_key=r_short),
            "duplicate",
        )

        now_box[0] += 15.0  # total +25.0s -> expired
        self.assertEqual(
            adv.submit({"flow": 6003, "stage": "visible", "trigger": "visible", "shown": True}, round_key=r_short),
            "queued",
        )
        await _wait_for_advisor(adv)
        self.assertEqual([f for f in calls if f in (6001, 6002, 6003)], [6001, 6003])

        # Part B: Long run (> 90s) blocks during execution, releases on finish so expired round can re-initiate
        r_long = round_token("d-long", "page-long")
        self.assertEqual(
            adv.submit({"flow": 6010, "stage": "await-screen", "trigger": "slow", "shown": False}, round_key=r_long),
            "queued",
        )
        await asyncio.wait_for(long_started.wait(), timeout=1.0)

        now_box[0] += 60.0  # > 25s, still running
        self.assertEqual(
            adv.submit({"flow": 6011, "stage": "visible", "trigger": "visible", "shown": True}, round_key=r_long),
            "duplicate",
        )

        now_box[0] += 60.0  # total 120s runtime
        long_release.set()
        await _wait_for_advisor(adv)
        self.assertIsNone(adv._active_round)

        # Round finished and > 25s have elapsed since initiation -> new attempt can re-initiate cleanly
        now_box[0] += 1.0
        self.assertEqual(
            adv.submit({"flow": 6012, "stage": "visible", "trigger": "visible", "shown": True}, round_key=r_long),
            "queued",
        )
        await _wait_for_advisor(adv)
        self.assertEqual([f for f in calls if f in (6010, 6011, 6012)], [6010, 6012])
        await adv.close()

    async def test_revocation_refusal_and_exit_code_validation_preserved(self):
        _, host, pwsh, dispatch, _, panel_root = self._setup_external_workspace()
        now_box = [5000.0]
        mode = {"kind": "denied"}
        spawn_count = {"n": 0}

        class GoodJob:
            handle = 94001

            def assign(self, pid):
                return True

            def terminate(self):
                pass

            def close(self):
                pass

        class FakeProc:
            def __init__(self, pid: int, prompt: str, name: str):
                self.pid = pid
                kind = mode["kind"]
                self.returncode = 2 if kind == "outer_nonzero" else 0
                self.stdout = None
                self.stderr = None
                if kind == "denied":
                    _write_panel_session(
                        panel_root,
                        pid,
                        name=name,
                        prompt=prompt,
                        exit_text="0\n",
                        stderr_text="",
                        result_status="SUCCESS",
                        denied_actions=["run_command"],
                    )
                elif kind == "worker_nonzero":
                    _write_panel_session(
                        panel_root,
                        pid,
                        name=name,
                        prompt=prompt,
                        exit_text="1\n",
                        stderr_text="SECRET_STDERR_LINE",
                        result_status="SUCCESS",
                        denied_actions=[],
                    )
                elif kind == "outer_nonzero":
                    _write_panel_session(
                        panel_root,
                        pid,
                        name=name,
                        prompt=prompt,
                        exit_text="0\n",
                        stderr_text="",
                        result_status="SUCCESS",
                        denied_actions=[],
                    )
                else:
                    _write_panel_session(
                        panel_root,
                        pid,
                        name=name,
                        prompt=prompt,
                        exit_text="0\n",
                        stderr_text="",
                        result_status="SUCCESS",
                        denied_actions=[],
                    )

            def kill(self):
                self.returncode = -9

            async def wait(self):
                return self.returncode

        pid_seq = [74001, 74002, 74003, 74004]

        async def fake_spawn(*cmd, **kwargs):
            spawn_count["n"] += 1
            name_idx = cmd.index("-Name") + 1
            task_idx = cmd.index("-Task") + 1
            return FakeProc(pid_seq.pop(0), cmd[task_idx], cmd[name_idx])

        adv = Advisor(
            host,
            job_factory=GoodJob,
            panel_root=panel_root,
            progress_window_check=lambda title: True,
            cooldown_failed=60.0,
            cooldown_refused=180.0,
            clock=lambda: now_box[0],
        )
        adv.activate(require_windows=False)

        with (
            patch("engine.advisor.os.name", "nt"),
            patch("engine.advisor.find_trusted_pwsh", return_value=pwsh),
            patch("engine.advisor.find_dispatch_script", return_value=dispatch),
            patch("engine.advisor.asyncio.create_subprocess_exec", side_effect=fake_spawn),
        ):
            # 1. Revoked before launch -> 'revoked', zero dispatch spawns, zero advisor-start notes
            self.assertEqual(
                adv.submit(
                    {"flow": 7001, "stage": "answer", "trigger": "slow", "shown": False},
                    verify=lambda: False,
                ),
                "queued",
            )
            await _wait_for_advisor(adv)
            self.assertEqual(spawn_count["n"], 0)
            self.assertFalse(any(n["ev"] == "advisor-start" and n["flow"] == 7001 for n in host.notes))

            # 2. Denied action in events.jsonl with exit 0 -> 'refused' (code=0) + enters refused cooldown
            mode["kind"] = "denied"
            self.assertEqual(
                adv.submit(
                    {"flow": 7002, "stage": "visible", "trigger": "visible", "shown": True},
                    verify=lambda: True,
                ),
                "queued",
            )
            await _wait_for_advisor(adv)
            self.assertEqual(
                adv.submit({"flow": 7003, "stage": "visible", "trigger": "visible", "shown": True}),
                "cooldown",
            )

            # 3. Non-zero worker exit.txt=1 even with outer=0 and events=SUCCESS -> 'failed' (code=1) + cooldown
            now_box[0] += 181.0
            mode["kind"] = "worker_nonzero"
            self.assertEqual(
                adv.submit(
                    {"flow": 7004, "stage": "visible", "trigger": "visible", "shown": True},
                    verify=lambda: True,
                ),
                "queued",
            )
            await _wait_for_advisor(adv)
            self.assertEqual(
                adv.submit({"flow": 7005, "stage": "visible", "trigger": "visible", "shown": True}),
                "cooldown",
            )

            # 4. Non-zero outer exit code even with exit.txt=0 and events=SUCCESS -> 'failed' (never 'ok')
            now_box[0] += 61.0
            mode["kind"] = "outer_nonzero"
            self.assertEqual(
                adv.submit(
                    {"flow": 7006, "stage": "visible", "trigger": "visible", "shown": True},
                    verify=lambda: True,
                ),
                "queued",
            )
            await _wait_for_advisor(adv)

            # 5. Revoked mid-startup after progress launch wait -> 'revoked', zero dispatch spawns, zero start note
            now_box[0] += 61.0
            allow = [True]
            reverify_launches = []

            def launch_and_revoke(cmd, *, cwd, env):
                reverify_launches.append(list(cmd))
                allow[0] = False
                return types.SimpleNamespace(pid=37001, poll=lambda: None)

            adv_rev = Advisor(
                host,
                job_factory=GoodJob,
                panel_root=panel_root,
                progress_window_check=lambda title: bool(reverify_launches),
                progress_launcher=launch_and_revoke,
                progress_wait_timeout=0.1,
                progress_poll_interval=0.01,
                clock=lambda: now_box[0],
            )
            adv_rev.activate(require_windows=False)
            spawns_before = spawn_count["n"]
            self.assertEqual(
                adv_rev.submit(
                    {"flow": 7007, "stage": "answer", "trigger": "slow", "shown": False},
                    verify=lambda: allow[0],
                ),
                "queued",
            )
            await _wait_for_advisor(adv_rev)
            self.assertEqual(spawn_count["n"], spawns_before)
            self.assertFalse(any(n["ev"] == "advisor-start" and n["flow"] == 7007 for n in host.notes))
            await adv_rev.close()

        # 6. Symlink/junction panel artifact remains strictly refused
        prompt = render_prompt({"flow": 7008, "stage": "visible", "trigger": "visible", "shown": True})
        now_wall = time.time()
        _write_panel_session(panel_root, 74999, name=WINDOW_NAME, prompt=prompt)
        with patch("engine.advisor._is_link_or_junction", side_effect=lambda p: p.name == "events.jsonl"):
            link_res = verify_panel_run(
                panel_root, 74999, WINDOW_NAME, prompt, now_wall - 1.0, now_wall + 1.0, 0, b""
            )
        self.assertEqual(link_res.status, "refused")

        adv_notes = [(n["flow"], n["reason"], n.get("code")) for n in host.notes if n["ev"] == "advisor"]
        self.assertEqual(
            adv_notes,
            [
                (7001, "revoked", None),
                (7002, "refused", 0),
                (7003, "cooldown", None),
                (7004, "failed", 1),
                (7005, "cooldown", None),
                (7006, "failed", 0),
                (7007, "revoked", None),
            ],
        )
        start_flows = [n["flow"] for n in host.notes if n["ev"] == "advisor-start"]
        self.assertEqual(start_flows, [7002, 7004, 7006])
        notes_blob = str(host.notes)
        for forbidden in ("SECRET_STDERR_LINE", "PRIVATE_MODEL_OUTPUT", "NEVER_EXEC"):
            self.assertNotIn(forbidden, notes_blob)
        await adv.close()


if __name__ == "__main__":
    unittest.main()
