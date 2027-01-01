"""Offline unit tests for the read-only Diannow Pro advisor, first-frame self-healing,
and pre-validation unpaired rate limiting. Never launches real PowerShell or agy.exe."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import gc
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch
import weakref

from engine.access import encrypt, wire
from engine.advisor import (
    ALLOWED_FIELDS,
    ALLOWED_STAGES,
    ALLOWED_TRIGGERS,
    DEFAULT_PATHEXT,
    PROGRESS_WINDOW_TITLE,
    PWSH_CONFIG_NAME,
    WINDOW_NAME,
    Advisor,
    RunRequest,
    RunResult,
    _launch_progress_process,
    build_command,
    build_progress_command,
    find_progress_script,
    find_trusted_pwsh,
    make_pairing_verifier,
    marker_enabled,
    progress_window_exists,
    render_prompt,
    round_token,
    safe_subprocess_env,
    sanitize_snapshot,
    validate_pwsh_path,
    verify_and_stamp_pairing,
    verify_panel_run,
)
from engine.connection import Connection
from engine.host import Host
from engine.negotiation import digest
import engine.session as session_module
from engine.signal import Exchange


def _sample_offer_sdp() -> str:
    return (
        "v=0\r\n"
        "o=- 1 1 IN IP4 0.0.0.0\r\n"
        "s=-\r\n"
        "t=0 0\r\n"
        "a=ice-ufrag:u1234\r\n"
        "a=ice-pwd:p123456789012345678901234\r\n"
        "a=fingerprint:sha-256 " + ":".join(["AA"] * 32) + "\r\n"
        "m=video 9 UDP/TLS/RTP/SAVPF 96\r\n"
        "c=IN IP4 0.0.0.0\r\n"
        "m=audio 9 UDP/TLS/RTP/SAVPF 111\r\n"
        "c=IN IP4 0.0.0.0\r\n"
        "m=application 9 UDP/DTLS/SCTP webrtc-datachannel\r\n"
        "c=IN IP4 0.0.0.0\r\n"
    )


class FakeVideo:
    def __init__(self, accepted=1):
        self.accepted = accepted
        self.handed_ticket = accepted
        self.active = True
        self.generation = 1
        self.keys_requested = 0

    def request_key(self):
        self.keys_requested += 1


class FakeTarget:
    def __init__(self, mode="desktop"):
        self.mode = mode


class FakeHost:
    def __init__(self, path: Path, *, advisor=None, parked=False, mode="control"):
        self.path = path
        self.notes = []
        self.power = types.SimpleNamespace(parked=parked)
        self.guard = types.SimpleNamespace(mode=mode, epoch=1)
        self.advisor = advisor

    def note(self, event, reason=None, **extra):
        self.notes.append(dict(ev=event, reason=reason, **extra))


class FakeSession:
    def __init__(self, host: FakeHost, *, authenticated=True, target=None, accepted=1):
        self.host = host
        self.authenticated = authenticated
        self.ended = False
        self.transport_lost = False
        self.hidden = False
        self.changing = False
        self.sizing = None
        self.pending_park = None
        self.pending_repair = False
        self.retry_at = 0.0
        self.want_video = True
        self.last_frame = 42.0
        self.target = target if target is not None else FakeTarget()
        self.video = FakeVideo(accepted=accepted)
        self.broken_reasons = []

    def current(self):
        return self.authenticated and not self.ended and not self.transport_lost

    def can_send(self):
        return (
            self.current()
            and self.pending_park is None
            and not self.hidden
            and not self.host.power.parked
            and self.want_video
            and self.host.guard.mode != "locked"
        )

    def broken(self, why):
        self.broken_reasons.append(why)


async def _wait_for_advisor(advisor: Advisor, timeout: float = 2.0):
    end = time.monotonic() + timeout
    while (advisor._worker is not None and not advisor._worker.done()) or advisor._queue:
        if time.monotonic() >= end:
            raise AssertionError("advisor worker did not drain in time")
        await asyncio.sleep(0.01)


class FieldWhitelistAndPathTests(unittest.TestCase):
    def test_whitelist_strips_sensitive_fields_and_renders_required_prompt(self):
        dirty = {
            "local_time": "2027-01-01 21:45:00",
            "pid": 12345,
            "flow": 7,
            "stage": "await-screen",
            "trigger": "slow",
            "stages": ["request", "answer", "EVIL_STAGE", "channel", "authorized", "capture", "await-screen"],
            "elapsed_ms": 3456,
            "wall_ms": 4000,
            "stage_ms": 3100,
            "first_frame_ms": 88,
            "browser_ms": None,
            "shown": False,
            # Forbidden fields that must never survive sanitization or enter the prompt:
            "input_text": "SECRET_TYPED_PASSWORD_123",
            "frame": "RAW_SCREEN_BASE64_DATA",
            "window": "Private Banking Chrome Window",
            "device": "d-0123456789abcdef0123456789abcdef",
            "ip": "192.168.100.55",
            "password": "SuperSecretPassword!",
            "key": "DEAD_BEEF_SECRET_KEY",
            "path": r"C:\Users\secret\AppData\Local\Diannow\pair.dpapi",
            "log": "RAW_LOG_LINE_WITH_SENSITIVE_DETAIL",
            "peer_id": "peer-secret-12345",
            "sdp": "v=0 o=- 999999 IN IP4 10.0.0.1",
        }

        clean = sanitize_snapshot(dirty)
        self.assertEqual(set(clean.keys()), ALLOWED_FIELDS)
        self.assertNotIn("EVIL_STAGE", clean["stages"])
        self.assertTrue(all(stage in ALLOWED_STAGES for stage in clean["stages"]))
        self.assertIn(clean["stage"], ALLOWED_STAGES)
        self.assertIn(clean["trigger"], ALLOWED_TRIGGERS)
        self.assertIs(clean["shown"], False)

        prompt = render_prompt(dirty)
        # Required scope, 6 checks, read-only prohibitions, and whitelisted values
        for expected in (
            "Diannow Pro",
            "2027-01-01 21:45:00",
            "12345",
            "7",
            "await-screen",
            "3456",
            "首帧是否真正显示：否",
            "已接通",
            "信令",
            "验证",
            "采集",
            "发送",
            "浏览器显示",
            "禁止使用任何工具",
            "禁止读写任何文件",
            "禁止执行命令",
            "禁止操作电脑",
            "禁止修改或发布代码",
        ):
            self.assertIn(expected, prompt)

        # Zero leakage of any forbidden field or out-of-whitelist stage
        for forbidden in (
            "EVIL_STAGE",
            "SECRET_TYPED_PASSWORD_123",
            "RAW_SCREEN_BASE64_DATA",
            "Private Banking Chrome Window",
            "d-0123456789abcdef0123456789abcdef",
            "192.168.100.55",
            "SuperSecretPassword!",
            "DEAD_BEEF_SECRET_KEY",
            "pair.dpapi",
            "RAW_LOG_LINE_WITH_SENSITIVE_DETAIL",
            "peer-secret-12345",
            "10.0.0.1",
        ):
            self.assertNotIn(forbidden, prompt)

    def test_sanitize_rejects_invalid_stage_trigger_or_bool_for_int(self):
        with self.assertRaises(ValueError):
            sanitize_snapshot({"flow": 1, "stage": "bogus", "trigger": "slow", "shown": False})
        with self.assertRaises(ValueError):
            sanitize_snapshot({"flow": 1, "stage": "visible", "trigger": "bogus", "shown": True})
        with self.assertRaises(ValueError):
            sanitize_snapshot({"flow": True, "stage": "visible", "trigger": "visible", "shown": True})
        with self.assertRaises(ValueError):
            sanitize_snapshot({"flow": 1, "stage": "visible", "trigger": "visible", "shown": 1})

    def test_marker_enabled_strict_value_and_default_disabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertFalse(marker_enabled(root))
            (root / "advisor.enabled").write_text("", encoding="utf-8")
            self.assertFalse(marker_enabled(root))
            (root / "advisor.enabled").write_text("0\n", encoding="utf-8")
            self.assertFalse(marker_enabled(root))
            (root / "advisor.enabled").write_text("true", encoding="utf-8")
            self.assertFalse(marker_enabled(root))
            (root / "advisor.enabled").write_text("1\r\n", encoding="utf-8")
            self.assertTrue(marker_enabled(root))

    def test_trusted_pwsh_validation_rejects_cwd_and_untrusted_and_builds_arg_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            trusted_root = base / "ProgramFiles" / "PowerShell"
            pwsh_good = trusted_root / "7" / "pwsh.exe"
            pwsh_good.parent.mkdir(parents=True)
            pwsh_good.write_bytes(b"")

            untrusted_cwd = base / "workspace"
            pwsh_cwd = untrusted_cwd / "pwsh.exe"
            pwsh_cwd.parent.mkdir(parents=True)
            pwsh_cwd.write_bytes(b"")

            fake_name = trusted_root / "7" / "cmd.exe"
            fake_name.write_bytes(b"")

            # Reject relative, CWD, untrusted directory, and non-pwsh binary
            self.assertIsNone(validate_pwsh_path("pwsh.exe", trusted_roots=[trusted_root], cwd=untrusted_cwd))
            self.assertIsNone(validate_pwsh_path(r".\pwsh.exe", trusted_roots=[trusted_root], cwd=untrusted_cwd))
            self.assertIsNone(validate_pwsh_path(pwsh_cwd, trusted_roots=[trusted_root], cwd=untrusted_cwd))
            self.assertIsNone(validate_pwsh_path(fake_name, trusted_roots=[trusted_root], cwd=untrusted_cwd))
            # Reject even if trusted root were inside CWD
            self.assertIsNone(validate_pwsh_path(pwsh_good, trusted_roots=[trusted_root], cwd=base))

            # Accept validated absolute path in trusted install directory outside CWD
            resolved = validate_pwsh_path(pwsh_good, trusted_roots=[trusted_root], cwd=untrusted_cwd)
            self.assertEqual(resolved, pwsh_good.resolve())

            dispatch = base / "dispatch.ps1"
            dispatch.write_text("", encoding="utf-8")
            cmd = build_command(resolved, dispatch.resolve(), "TASK_BODY")
            self.assertEqual(
                cmd,
                [
                    str(resolved),
                    "-NoLogo",
                    "-NoProfile",
                    "-NonInteractive",
                    "-File",
                    str(dispatch.resolve()),
                    "-Name",
                    WINDOW_NAME,
                    "-Task",
                    "TASK_BODY",
                ],
            )

            env = safe_subprocess_env(
                {"PATH": f".;{untrusted_cwd};C:\\Windows\\System32", "SECRET_TOKEN": "nope"},
                cwd=untrusted_cwd,
            )
            self.assertNotIn("SECRET_TOKEN", env)
            self.assertNotIn(str(untrusted_cwd), env["PATH"])
            self.assertIn("C:\\Windows\\System32", env["PATH"])
            self.assertEqual(WINDOW_NAME, "Diannow Pro 连接诊断")

    def test_find_trusted_pwsh_reads_advisor_pwsh_and_validates_strict_codex_windowsapps(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            state_dir = base / "state"
            state_dir.mkdir()
            pf = base / "Program Files"
            apps = pf / "WindowsApps"
            untrusted_cwd = base / "workspace"
            untrusted_cwd.mkdir()

            pkg_good = "OpenAI.CodexPrimaryRuntime.v26-1221-1159-0_26.1221.1159.0_x64__3k8sg7r9htsxt"
            pwsh_apps = apps / pkg_good / "dependencies" / "native" / "powershell" / "pwsh.exe"
            pwsh_apps.parent.mkdir(parents=True)
            pwsh_apps.write_bytes(b"")

            env = {"ProgramFiles": str(pf)}

            # Without advisor.pwsh and without standard PowerShell\7\pwsh.exe, returns None (never scans WindowsApps!)
            self.assertIsNone(find_trusted_pwsh(state_dir, env=env, cwd=untrusted_cwd))

            # With advisor.pwsh pointing to strict Codex WindowsApps pwsh.exe (even with UTF-8 BOM & CRLF), succeeds
            (state_dir / PWSH_CONFIG_NAME).write_bytes(("\ufeff" + str(pwsh_apps) + "\r\n").encode("utf-8"))
            found = find_trusted_pwsh(state_dir, env=env, cwd=untrusted_cwd)
            self.assertEqual(found, pwsh_apps.resolve())

            # Standard trusted PowerShell root custom subpath via advisor.pwsh also works
            pwsh_std_alt = pf / "PowerShell" / "7-preview" / "pwsh.exe"
            pwsh_std_alt.parent.mkdir(parents=True)
            pwsh_std_alt.write_bytes(b"")
            (state_dir / PWSH_CONFIG_NAME).write_text(str(pwsh_std_alt), encoding="utf-8")
            self.assertEqual(find_trusted_pwsh(state_dir, env=env, cwd=untrusted_cwd), pwsh_std_alt.resolve())

            # Reject bad package names, bad publisher IDs, wrong arch, wrong subpaths, CWD, arbitrary paths, missing files
            bad_cases = [
                apps / "OpenAI.OtherRuntime.v26-1221-1159-0_26.1221.1159.0_x64__3k8sg7r9htsxt" / "dependencies" / "native" / "powershell" / "pwsh.exe",
                apps / "OpenAI.CodexPrimaryRuntime.v26-1221-1159-0_26.1221.1159.0_x64__evilpublisher" / "dependencies" / "native" / "powershell" / "pwsh.exe",
                apps / "OpenAI.CodexPrimaryRuntime.v26-1221-1159-0_26.1221.1159.0_arm64__3k8sg7r9htsxt" / "dependencies" / "native" / "powershell" / "pwsh.exe",
                apps / "OpenAI.CodexPrimaryRuntime.vbad_26.0_x64__3k8sg7r9htsxt" / "dependencies" / "native" / "powershell" / "pwsh.exe",
                apps / pkg_good / "dependencies" / "other" / "powershell" / "pwsh.exe",
                apps / pkg_good / "dependencies" / "native" / "powershell" / "sub" / "pwsh.exe",
                apps / pkg_good / "pwsh.exe",
                untrusted_cwd / "pwsh.exe",
                base / "arbitrary" / "pwsh.exe",
            ]
            for bad in bad_cases:
                bad.parent.mkdir(parents=True, exist_ok=True)
                bad.write_bytes(b"")
                (state_dir / PWSH_CONFIG_NAME).write_text(str(bad), encoding="utf-8")
                self.assertIsNone(find_trusted_pwsh(state_dir, env=env, cwd=untrusted_cwd), msg=f"should reject {bad}")

            # Reject non-existent file even with valid path shape
            missing = apps / "OpenAI.CodexPrimaryRuntime.v99-0-0-0_99.0.0.0_x64__3k8sg7r9htsxt" / "dependencies" / "native" / "powershell" / "pwsh.exe"
            (state_dir / PWSH_CONFIG_NAME).write_text(str(missing), encoding="utf-8")
            self.assertIsNone(find_trusted_pwsh(state_dir, env=env, cwd=untrusted_cwd))

            # Reject link/junction escape on file, intermediate directory, or advisor.pwsh
            (state_dir / PWSH_CONFIG_NAME).write_text(str(pwsh_apps), encoding="utf-8")
            with patch("engine.advisor._is_link_or_junction", side_effect=lambda p: p.name == "dependencies"):
                self.assertIsNone(find_trusted_pwsh(state_dir, env=env, cwd=untrusted_cwd))
            with patch("engine.advisor._is_link_or_junction", side_effect=lambda p: p.name == PWSH_CONFIG_NAME):
                self.assertIsNone(find_trusted_pwsh(state_dir, env=env, cwd=untrusted_cwd))
            # Reject when WindowsApps falls inside CWD
            self.assertIsNone(find_trusted_pwsh(state_dir, env=env, cwd=base))

    def test_display_estimate_is_never_claimed_as_confirmed_display(self):
        snap = sanitize_snapshot({
            "flow": 9,
            "stage": "display-estimate",
            "trigger": "display-estimate",
            "shown": True,
        })
        self.assertFalse(snap["shown"])
        prompt = render_prompt(snap)
        self.assertIn("仅旧版统计估计", prompt)
        self.assertNotIn("首帧是否真正显示：是", prompt)

        with tempfile.TemporaryDirectory() as tmp:
            host = FakeHost(Path(tmp))
            conn = Connection(host, paired=True)
            sess = FakeSession(host, authenticated=True, accepted=55)
            conn.preparing(False)
            conn.sent(sess)
            conn.since -= 0.5
            conn.received(sess, {"fps": 30, "age": 120}, legacy=True)
            self.assertTrue(conn.shown)
            self.assertFalse(conn.confirmed)
            out_snap = conn.snapshot("display-estimate")
            self.assertFalse(out_snap["shown"])
            self.assertNotIn("首帧是否真正显示：是", render_prompt(out_snap))

    def test_verify_panel_run_strict_matching_and_result_classification(self):
        def ts_str(dt: datetime) -> str:
            return dt.strftime("%Y%m%d%H%M%S") + f"{dt.microsecond // 1000:03d}"

        def write_panel_session(
            session_dir: Path,
            *,
            task_meta=None,
            run_meta=None,
            exit_text: str | None = "0\n",
            stderr_text: str | None = "",
            events_text: str | None = None,
        ):
            session_dir.mkdir(parents=True, exist_ok=True)
            for fname in ("task.json", "run.json", "exit.txt", "stderr.txt", "events.jsonl", "prompt.txt"):
                p = session_dir / fname
                if p.exists():
                    p.unlink()
            if task_meta is not None:
                (session_dir / "task.json").write_text(json.dumps(task_meta, ensure_ascii=False), encoding="utf-8")
            if run_meta is not None:
                (session_dir / "run.json").write_text(json.dumps(run_meta, ensure_ascii=False), encoding="utf-8")
            if exit_text is not None:
                (session_dir / "exit.txt").write_text(exit_text, encoding="utf-8")
            if stderr_text is not None:
                (session_dir / "stderr.txt").write_text(stderr_text, encoding="utf-8")
            if events_text is not None:
                (session_dir / "events.jsonl").write_text(events_text, encoding="utf-8")

        prompt = render_prompt({"flow": 3, "stage": "visible", "trigger": "visible", "shown": True})
        pid = 42424
        ok_event = json.dumps({"event": "result", "result": {"status": "SUCCESS", "denied_actions": []}}) + "\n"
        real_run_meta = {"worker": 5555, "finished": True, "step": "已完成", "result": "诊断已完成"}
        real_task_meta = {
            "name": WINDOW_NAME,
            "prompt": prompt,
            "cmd": ["cmd.exe", "/c", "echo NEVER_EXECUTE_CMD"],
        }

        with tempfile.TemporaryDirectory() as tmp:
            panel_root = Path(tmp) / "DIANNOW-Panel"
            panel_root.mkdir()
            now_dt = datetime.now()
            started = now_dt.timestamp() - 1.0
            finished = now_dt.timestamp() + 1.0

            # 1. Outer exit 0 + formatted table stdout WITHOUT matching panel dir must NOT succeed
            res_missing = verify_panel_run(
                panel_root, pid, WINDOW_NAME, prompt, started, finished, 0,
                b"Name                 Status\n----                 ------\nDiannow Pro          OK\n",
            )
            self.assertEqual(res_missing.status, "failed")
            self.assertEqual(res_missing.output, b"")

            # 2. Other task (different PID, stale timestamp, missing task.json, wrong name, wrong prompt) must fail
            write_panel_session(
                panel_root / f"{ts_str(now_dt)}-99999",
                task_meta=real_task_meta,
                run_meta=real_run_meta,
                events_text=ok_event,
            )
            write_panel_session(
                panel_root / f"{ts_str(now_dt - timedelta(minutes=5))}-{pid}",
                task_meta=real_task_meta,
                run_meta=real_run_meta,
                events_text=ok_event,
            )

            run_dir = panel_root / f"{ts_str(now_dt)}-{pid}"
            # 2a. Missing task.json (even if run.json contains legacy name/prompt and prompt.txt exists) -> failed
            write_panel_session(
                run_dir,
                task_meta=None,
                run_meta={"name": WINDOW_NAME, "prompt": prompt, "worker": 5555, "finished": True},
                events_text=ok_event,
            )
            (run_dir / "prompt.txt").write_text(prompt, encoding="utf-8")
            self.assertEqual(
                verify_panel_run(panel_root, pid, WINDOW_NAME, prompt, started, finished, 0, b"OK table").status,
                "failed",
            )

            # 2b. task.json name mismatch -> failed
            write_panel_session(
                run_dir,
                task_meta={"name": WINDOW_NAME + " (other)", "prompt": prompt, "cmd": ["agy.exe"]},
                run_meta=real_run_meta,
                events_text=ok_event,
            )
            self.assertEqual(
                verify_panel_run(panel_root, pid, WINDOW_NAME, prompt, started, finished, 0, b"OK table").status,
                "failed",
            )

            # 2c. task.json prompt mismatch -> failed
            write_panel_session(
                run_dir,
                task_meta={"name": WINDOW_NAME, "prompt": prompt + " TAMPERED", "cmd": ["agy.exe"]},
                run_meta=real_run_meta,
                events_text=ok_event,
            )
            self.assertEqual(
                verify_panel_run(panel_root, pid, WINDOW_NAME, prompt, started, finished, 0, b"OK table").status,
                "failed",
            )

            # 2d. task.json missing 'prompt' field (only 'task') -> failed
            write_panel_session(
                run_dir,
                task_meta={"name": WINDOW_NAME, "task": prompt, "cmd": ["agy.exe"]},
                run_meta=real_run_meta,
                events_text=ok_event,
            )
            self.assertEqual(
                verify_panel_run(panel_root, pid, WINDOW_NAME, prompt, started, finished, 0, b"").status,
                "failed",
            )

            # 3. Real split-file layout: task.json (name, prompt, cmd not executed) + run.json (worker pos int,
            # finished bool, Chinese step/result, NO name/prompt) + exit=0 + empty stderr + events tail SUCCESS -> ok
            big_prefix = (json.dumps({"event": "log", "msg": "x" * 1000}) + "\n") * 320
            write_panel_session(
                run_dir,
                task_meta=real_task_meta,
                run_meta=real_run_meta,
                exit_text="0\n",
                stderr_text="",
                events_text=big_prefix + ok_event,
            )
            with patch("subprocess.run", side_effect=AssertionError("cmd must never execute")), \
                 patch("subprocess.Popen", side_effect=AssertionError("cmd must never execute")), \
                 patch("os.system", side_effect=AssertionError("cmd must never execute")):
                res_ok = verify_panel_run(panel_root, pid, WINDOW_NAME, prompt, started, finished, 0, b"")
            self.assertEqual(res_ok.status, "ok")
            self.assertEqual(res_ok.code, 0)
            self.assertEqual(res_ok.output, b"")

            # 4. Denied actions inside result even with outer=0, exit=0, status=SUCCESS -> refused
            write_panel_session(
                run_dir,
                task_meta=real_task_meta,
                run_meta=real_run_meta,
                exit_text="0",
                stderr_text="",
                events_text=json.dumps({
                    "event": "result",
                    "result": {"status": "SUCCESS", "denied_actions": ["run_command"]},
                }) + "\n",
            )
            res_denied = verify_panel_run(panel_root, pid, WINDOW_NAME, prompt, started, finished, 0, b"")
            self.assertEqual(res_denied.status, "refused")

            # 5. Real quota exhaustion in stderr.txt with outer=0 and exit=1 -> quota
            write_panel_session(
                run_dir,
                task_meta=real_task_meta,
                run_meta={"worker": 5556, "finished": True, "step": "已结束", "result": "执行失败"},
                exit_text="1",
                stderr_text="HTTP 429 RESOURCE_EXHAUSTED: insufficient_quota 额度不足",
                events_text=json.dumps({
                    "event": "result",
                    "result": {"status": "FAILED", "denied_actions": []},
                }) + "\n",
            )
            res_quota = verify_panel_run(panel_root, pid, WINDOW_NAME, prompt, started, finished, 0, b"")
            self.assertEqual(res_quota.status, "quota")
            self.assertEqual(res_quota.code, 1)

            # 5b. Explicit quota or permission error in stderr.txt MUST fail & classify even when outer=0, exit=0, events=SUCCESS
            write_panel_session(
                run_dir,
                task_meta=real_task_meta,
                run_meta=real_run_meta,
                exit_text="0",
                stderr_text="Error: HTTP 429 RESOURCE_EXHAUSTED You have exhausted your capacity on this model",
                events_text=ok_event,
            )
            res_stderr_quota = verify_panel_run(panel_root, pid, WINDOW_NAME, prompt, started, finished, 0, b"")
            self.assertEqual(res_stderr_quota.status, "quota")
            self.assertEqual(res_stderr_quota.code, 0)

            write_panel_session(
                run_dir,
                task_meta=real_task_meta,
                run_meta=real_run_meta,
                exit_text="0",
                stderr_text="Error: 403 Forbidden (PERMISSION_DENIED): 权限不足，操作被拒绝",
                events_text=ok_event,
            )
            res_stderr_refused = verify_panel_run(panel_root, pid, WINDOW_NAME, prompt, started, finished, 0, b"")
            self.assertEqual(res_stderr_refused.status, "refused")
            self.assertEqual(res_stderr_refused.code, 0)

            # 5c. Unrelated hint text in stderr.txt MUST NOT misjudge as quota, refused, or missing-binary
            benign_stderr = (
                "INFO: agy.exe finished in 429ms (pid 4031, port 4010)\n"
                "提示：只读模式，禁止访问其他会话，配额正常，额度充足，未触发频率限制，未被拒绝，denied_actions=[]\n"
            )
            write_panel_session(
                run_dir,
                task_meta=real_task_meta,
                run_meta=real_run_meta,
                exit_text="0",
                stderr_text=benign_stderr,
                events_text=ok_event,
            )
            self.assertEqual(
                verify_panel_run(panel_root, pid, WINDOW_NAME, prompt, started, finished, 0, b"").status,
                "ok",
            )
            # Same unrelated stderr on an actual non-zero failure must classify as 'failed', not quota/refused/missing
            write_panel_session(
                run_dir,
                task_meta=real_task_meta,
                run_meta=real_run_meta,
                exit_text="1",
                stderr_text=benign_stderr,
                events_text=json.dumps({"event": "start"}) + "\n",
            )
            self.assertEqual(
                verify_panel_run(panel_root, pid, WINDOW_NAME, prompt, started, finished, 0, b"").status,
                "failed",
            )

            # 6. Missing event=result, trailing non-result event, non-zero exit, or invalid run.json must NOT report ok
            write_panel_session(
                run_dir,
                task_meta=real_task_meta,
                run_meta=real_run_meta,
                exit_text="0",
                stderr_text="",
                events_text=json.dumps({"event": "start"}) + "\n",
            )
            self.assertEqual(
                verify_panel_run(panel_root, pid, WINDOW_NAME, prompt, started, finished, 0, b"").status,
                "failed",
            )
            write_panel_session(
                run_dir,
                task_meta=real_task_meta,
                run_meta=real_run_meta,
                exit_text="0",
                stderr_text="",
                events_text=ok_event + json.dumps({"event": "message", "text": "trailing"}) + "\n",
            )
            self.assertEqual(
                verify_panel_run(panel_root, pid, WINDOW_NAME, prompt, started, finished, 0, b"").status,
                "failed",
            )
            write_panel_session(
                run_dir,
                task_meta=real_task_meta,
                run_meta=real_run_meta,
                exit_text="1",
                stderr_text="",
                events_text=ok_event,
            )
            self.assertEqual(
                verify_panel_run(panel_root, pid, WINDOW_NAME, prompt, started, finished, 0, b"").status,
                "failed",
            )
            write_panel_session(
                run_dir,
                task_meta=real_task_meta,
                run_meta=real_run_meta,
                exit_text="0",
                stderr_text="",
                events_text=ok_event,
            )
            self.assertEqual(
                verify_panel_run(panel_root, pid, WINDOW_NAME, prompt, started, finished, 1, b"").status,
                "failed",
            )
            for bad_run_meta in (
                None,
                {"worker": 0, "finished": True, "step": "已完成", "result": "成功"},
                {"worker": -5, "finished": True, "step": "已完成", "result": "成功"},
                {"worker": True, "finished": True, "step": "已完成", "result": "成功"},
                {"worker": "5555", "finished": True, "step": "已完成", "result": "成功"},
                {"worker": {"pid": 5555}, "finished": True, "step": "已完成", "result": "成功"},
                {"worker": 5555, "finished": False, "step": "运行中", "result": "成功"},
                {"worker": 5555, "finished": 1, "step": "已完成", "result": "成功"},
                {"worker": 5555, "finished": "2027-01-01T21:56:55", "step": "已完成", "result": "成功"},
            ):
                write_panel_session(
                    run_dir,
                    task_meta=real_task_meta,
                    run_meta=bad_run_meta,
                    exit_text="0",
                    stderr_text="",
                    events_text=ok_event,
                )
                self.assertEqual(
                    verify_panel_run(panel_root, pid, WINDOW_NAME, prompt, started, finished, 0, b"").status,
                    "failed",
                    msg=f"should reject invalid run.json: {bad_run_meta!r}",
                )

            # 6b. Size limit exceeded on task.json or run.json must fail
            write_panel_session(
                run_dir,
                task_meta=real_task_meta,
                run_meta={"worker": 5555, "finished": True, "step": "x" * 70000, "result": "成功"},
                exit_text="0",
                stderr_text="",
                events_text=ok_event,
            )
            self.assertEqual(
                verify_panel_run(panel_root, pid, WINDOW_NAME, prompt, started, finished, 0, b"").status,
                "failed",
            )
            write_panel_session(
                run_dir,
                task_meta={"name": WINDOW_NAME, "prompt": prompt, "cmd": "x" * 70000},
                run_meta=real_run_meta,
                exit_text="0",
                stderr_text="",
                events_text=ok_event,
            )
            self.assertEqual(
                verify_panel_run(panel_root, pid, WINDOW_NAME, prompt, started, finished, 0, b"").status,
                "failed",
            )

            # 7. Link on task.json, run.json, exit.txt, stderr.txt, or events.jsonl must be rejected, never followed
            write_panel_session(
                run_dir,
                task_meta=real_task_meta,
                run_meta=real_run_meta,
                exit_text="0",
                stderr_text="",
                events_text=ok_event,
            )
            for linked_name in ("task.json", "run.json", "exit.txt", "stderr.txt", "events.jsonl"):
                with patch("engine.advisor._is_link_or_junction", side_effect=lambda p, target=linked_name: p.name == target):
                    res_link = verify_panel_run(panel_root, pid, WINDOW_NAME, prompt, started, finished, 0, b"")
                    self.assertEqual(res_link.status, "refused", msg=f"link on {linked_name} must be refused")


class AdvisorAndConnectionTests(unittest.IsolatedAsyncioTestCase):
    def _make_env(self, runner, *, enabled=True, activate=True, **advisor_kwargs):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        if enabled:
            (root / "advisor.enabled").write_text("1", encoding="utf-8")
        host = FakeHost(root)
        advisor = Advisor(host, runner=runner, **advisor_kwargs)
        host.advisor = advisor
        if activate:
            advisor.activate(require_windows=False)
        return host, advisor

    async def test_default_disabled_without_serve_or_marker_makes_zero_calls(self):
        calls = []

        async def runner(req: RunRequest):
            calls.append(req)
            return RunResult(code=0)

        # Case 1: marker present, but serve()/activate() never called
        host1, advisor1 = self._make_env(runner, enabled=True, activate=False)
        self.assertFalse(advisor1.active)
        conn1 = Connection(host1, paired=True)
        conn1.admit(round_key=round_token("d-aaa", "page1"))
        conn1.authorize()
        conn1.step("closed")
        await _wait_for_advisor(advisor1)
        self.assertEqual(len(calls), 0)

        # Case 2: activate() called, but advisor.enabled missing
        host2, advisor2 = self._make_env(runner, enabled=False, activate=True)
        self.assertFalse(advisor2.active)
        conn2 = Connection(host2, paired=True)
        conn2.admit(round_key=round_token("d-bbb", "page2"))
        conn2.authorize()
        conn2.step("closed")
        await _wait_for_advisor(advisor2)
        self.assertEqual(len(calls), 0)

        await advisor1.close()
        await advisor2.close()

    async def test_unauthorized_wrong_login_revoked_and_unadmitted_zero_calls(self):
        calls = []

        async def runner(req: RunRequest):
            calls.append(req)
            return RunResult(code=0)

        host, advisor = self._make_env(runner)

        # 1. Unpaired r- slow in answer/channel/pairing and closed without completing auth -> 0 calls
        r_conn = Connection(host, paired=False)
        r_conn.admit(round_key=round_token("r-111", "p1"))
        r_conn.step("answer")
        sess_r = FakeSession(host, authenticated=False)
        r_conn.check(sess_r, r_conn.since + 6.0)
        r_conn.step("channel")
        r_conn.check(sess_r, r_conn.since + 4.0)
        r_conn.step("pairing")
        r_conn.step("closed")

        # 2. Paired d- not admitted (e.g. rejected by connection limit) -> 0 calls
        unadmitted = Connection(host, paired=True)
        unadmitted.step("closed")

        # 3. Paired d- wrong login / disqualified -> 0 calls
        bad_login = Connection(host, paired=True)
        bad_login.admit(round_key=round_token("d-bad", "p2"))
        bad_login.step("answer")
        bad_login.step("channel")
        bad_login.disqualify()
        bad_login.step("closed")

        # 4. Paired d- revoked before verify runs in worker -> 0 calls, sanitized 'revoked' note
        revoked = Connection(host, paired=True)
        revoked.admit(round_key=round_token("d-rev", "p3"), verify_fn=lambda: False)
        revoked.step("answer")
        revoked.check(FakeSession(host, authenticated=False), revoked.since + 6.0)

        await _wait_for_advisor(advisor)
        self.assertEqual(len(calls), 0)
        self.assertTrue(any(n["ev"] == "advisor" and n["reason"] == "revoked" for n in host.notes))

        # 5. Unpaired r- AFTER completing password + captcha authorization -> 1 call
        r_ok = Connection(host, paired=False)
        r_ok.admit(round_key=round_token("r-222", "p4"))
        r_ok.step("answer")
        r_ok.step("channel")
        r_ok.step("pairing")
        r_ok.authorize(round_key=round_token("d-newpaired", "p4"))
        r_ok.step("authorized")
        sess_ok = FakeSession(host, authenticated=True, accepted=5)
        r_ok.preparing(True)
        r_ok.sent(sess_ok)
        r_ok.received(sess_ok, {"ticket": 5, "browserMs": 120})

        await _wait_for_advisor(advisor)
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0].snapshot["shown"])
        self.assertEqual(calls[0].snapshot["stage"], "visible")
        await advisor.close()

    async def test_deduplication_retry_coalescing_and_same_round_window_switch(self):
        calls = []

        async def runner(req: RunRequest):
            calls.append(req)
            return RunResult(code=0)

        host, advisor = self._make_env(runner, round_window=30.0)
        token = round_token("d-same", "page-same")

        # Attempt 1 is superseded by same-round retry -> must not fire on close
        attempt1 = Connection(host, paired=True)
        attempt1.admit(round_key=token, verify_fn=lambda: True)
        attempt1.step("answer")
        attempt1.supersede()
        attempt1.step("closed")

        # Attempt 2 succeeds with first frame -> exactly 1 call
        attempt2 = Connection(host, paired=True)
        attempt2.admit(round_key=token, verify_fn=lambda: True)
        attempt2.authorize(round_key=token)
        attempt2.step("authorized")
        sess = FakeSession(host, authenticated=True, accepted=10)
        attempt2.preparing(True)
        attempt2.sent(sess)
        attempt2.received(sess, {"ticket": 10, "browserMs": 95})

        # Same-round window switch after visible (new target & ticket & visible receipt) -> 0 extra calls
        sess.target = FakeTarget(mode="window")
        sess.video.accepted = 11
        sess.video.handed_ticket = 11
        attempt2.preparing(True, switching=True)
        attempt2.sent(sess)
        attempt2.received(sess, {"ticket": 11, "browserMs": 60})
        attempt2.step("closed")

        # Duplicate retry within round_window for the same (device, page) -> merged, 0 extra calls
        attempt3 = Connection(host, paired=True)
        attempt3.admit(round_key=token, verify_fn=lambda: True)
        attempt3.step("answer")
        attempt3.check(FakeSession(host, authenticated=False), attempt3.since + 6.0)

        await _wait_for_advisor(advisor)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].snapshot["flow"], attempt2.flow)
        await advisor.close()

    async def test_slow_paired_direct_connect_and_short_deadline_zero_wait(self):
        started = asyncio.Event()
        release = asyncio.Event()
        calls = []

        async def slow_runner(req: RunRequest):
            calls.append(req)
            started.set()
            await release.wait()
            return RunResult(code=0)

        host, advisor = self._make_env(slow_runner)

        # Paired d- stuck in direct-connect 'answer' stage triggers immediately with zero wait
        conn = Connection(host, paired=True)
        conn.admit(round_key=round_token("d-direct", "p-direct"), verify_fn=lambda: True)
        conn.step("answer")
        t0 = time.monotonic()
        conn.check(FakeSession(host, authenticated=False), conn.since + 5.5)
        # Host check returned immediately without waiting for slow_runner
        self.assertLess(time.monotonic() - t0, 0.2)
        await asyncio.wait_for(started.wait(), timeout=1.0)
        # Later close must not trigger a second call
        conn.step("closed")

        # Second distinct round hits short overall deadline without single-stage slow
        conn2 = Connection(host, paired=True)
        conn2.deadline = 4.0
        conn2.admit(round_key=round_token("d-deadline", "p-deadline"), verify_fn=lambda: True)
        conn2.authorize()
        conn2.step("authorized")
        # Force elapsed >= 4.0s while current stage age is only 1.0s (< 4.0s stage limit)
        conn2.started -= 5.0
        conn2.eligible_since -= 5.0
        conn2.check(FakeSession(host, authenticated=True), conn2.since + 1.0)

        release.set()
        await _wait_for_advisor(advisor)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0].snapshot["stage"], "answer")
        self.assertEqual(calls[0].snapshot["trigger"], "slow")
        self.assertFalse(calls[0].snapshot["shown"])
        self.assertEqual(calls[1].snapshot["trigger"], "deadline")
        await advisor.close()

    async def test_first_frame_success_vs_failure_and_bounded_local_self_healing(self):
        calls = []

        async def runner(req: RunRequest):
            calls.append(req)
            return RunResult(code=0)

        host, advisor = self._make_env(runner)

        # Case A: First frame succeeds -> shown=True, zero broken() recovery calls
        sess_ok = FakeSession(host, authenticated=True, accepted=21)
        c_ok = Connection(host, paired=True)
        c_ok.admit(round_key=round_token("d-ok", "p-ok"))
        c_ok.authorize()
        c_ok.step("authorized")
        c_ok.preparing(True)
        c_ok.sent(sess_ok)
        c_ok.received(sess_ok, {"ticket": 21, "browserMs": 140})
        c_ok.check(sess_ok, c_ok.since + 10.0)
        self.assertTrue(c_ok.shown)
        self.assertEqual(sess_ok.broken_reasons, [])
        self.assertEqual(sess_ok.video.keys_requested, 0)

        # Case B: First frame missing -> keyframe first, then bounded recovery (max 2), never disconnects
        sess_heal = FakeSession(host, authenticated=True, accepted=31)
        c_heal = Connection(host, paired=True)
        c_heal.admit(round_key=round_token("d-heal", "p-heal"))
        c_heal.authorize()
        c_heal.step("authorized")
        c_heal.preparing(True)
        c_heal.sent(sess_heal)
        base = c_heal.since

        # Before poke threshold: no keyframe, no recovery
        c_heal.check(sess_heal, base + 1.5)
        self.assertEqual(sess_heal.video.keys_requested, 0)
        self.assertEqual(sess_heal.broken_reasons, [])

        # Guards: switching or paused must prevent poke and recovery
        sess_heal.changing = True
        c_heal.check(sess_heal, base + 2.5)
        self.assertEqual(sess_heal.video.keys_requested, 0)
        sess_heal.changing = False

        sess_heal.hidden = True
        c_heal.check(sess_heal, base + 2.5)
        self.assertEqual(sess_heal.video.keys_requested, 0)
        sess_heal.hidden = False

        host.power.parked = True
        c_heal.check(sess_heal, base + 2.5)
        self.assertEqual(sess_heal.video.keys_requested, 0)
        host.power.parked = False

        # Wrong target (switched surface) must prevent poke and recovery
        original_target = sess_heal.target
        sess_heal.target = FakeTarget(mode="window")
        c_heal.check(sess_heal, base + 2.5)
        self.assertEqual(sess_heal.video.keys_requested, 0)
        sess_heal.target = original_target

        # Healthy eligible state at +2.2s -> requests keyframe only, no recovery yet
        c_heal.check(sess_heal, base + 2.2)
        self.assertEqual(sess_heal.video.keys_requested, 1)
        self.assertEqual(sess_heal.broken_reasons, [])

        # Still not shown at +3.1s (only 0.9s after keyframe) -> slow recorded, still no recovery
        c_heal.check(sess_heal, base + 3.1)
        self.assertEqual(sess_heal.broken_reasons, [])

        # Still not shown at +3.8s (>= 1.5s after keyframe) -> recovery attempt #1
        c_heal.check(sess_heal, base + 3.8)
        self.assertEqual(sess_heal.broken_reasons, ["first-frame"])
        self.assertEqual(c_heal.recoveries, 1)
        # Same ticket must not re-trigger recovery again
        c_heal.check(sess_heal, base + 6.0)
        self.assertEqual(len(sess_heal.broken_reasons), 1)

        # Simulate repair delivering new ticket #32 -> sent() resets poke window, keeps recoveries=1
        sess_heal.video.accepted = 32
        sess_heal.video.handed_ticket = 32
        c_heal.sent(sess_heal)
        base2 = c_heal.since
        c_heal.check(sess_heal, base2 + 2.2)
        self.assertEqual(sess_heal.video.keys_requested, 2)
        c_heal.check(sess_heal, base2 + 3.8)
        self.assertEqual(sess_heal.broken_reasons, ["first-frame", "first-frame"])
        self.assertEqual(c_heal.recoveries, 2)

        # Simulate repair delivering ticket #33 -> exceeds max_recoveries (2), must NOT trigger 3rd recovery
        sess_heal.video.accepted = 33
        sess_heal.video.handed_ticket = 33
        c_heal.sent(sess_heal)
        base3 = c_heal.since
        c_heal.check(sess_heal, base3 + 2.2)
        c_heal.check(sess_heal, base3 + 5.0)
        self.assertEqual(len(sess_heal.broken_reasons), 2)
        self.assertFalse(sess_heal.ended)  # Never disconnects the connection!

        await _wait_for_advisor(advisor)
        # 1 call for c_ok (shown=True), 1 call for c_heal (shown=False at slow)
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[0].snapshot["shown"])
        self.assertFalse(calls[1].snapshot["shown"])
        self.assertIn("首帧是否真正显示：是", calls[0].prompt)
        self.assertIn("首帧是否真正显示：否", calls[1].prompt)
        await advisor.close()

    async def test_model_exceptions_timeout_quota_cooldown_concurrency_and_no_output_exec(self):
        in_flight = 0
        max_in_flight = 0
        seen_cwds = []
        mode = {"kind": "ok"}

        async def flaky_runner(req: RunRequest):
            nonlocal in_flight, max_in_flight
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
            try:
                # Isolated working directory must exist and be strictly empty
                self.assertTrue(req.cwd.is_dir())
                self.assertEqual(list(req.cwd.iterdir()), [])
                seen_cwds.append(req.cwd)
                kind = mode["kind"]
                if kind == "sleep_ok":
                    await asyncio.sleep(0.03)
                    # Hostile model output must NEVER be executed or logged
                    return RunResult(code=0, output=b"__import__('os').system('echo PWNED'); SECRET_RAW_OUT")
                if kind == "raise":
                    raise RuntimeError("boom with C:\\secret\\path")
                if kind == "timeout":
                    await asyncio.sleep(5.0)
                    return RunResult(code=0)
                if kind == "quota":
                    return RunResult(code=1, output=b"HTTP 429 Resource_Exhausted quota exceeded")
                return RunResult(code=0)
            finally:
                in_flight -= 1

        now_box = [100.0]
        host, advisor = self._make_env(
            flaky_runner,
            max_queue=2,
            timeout=0.08,
            cooldown_failed=10.0,
            cooldown_timeout=15.0,
            cooldown_quota=30.0,
            clock=lambda: now_box[0],
        )

        # Single concurrency + bounded queue (max_queue=2)
        mode["kind"] = "sleep_ok"
        r1 = advisor.submit({"flow": 101, "stage": "visible", "trigger": "visible", "shown": True})
        r2 = advisor.submit({"flow": 102, "stage": "visible", "trigger": "visible", "shown": True})
        r3 = advisor.submit({"flow": 103, "stage": "visible", "trigger": "visible", "shown": True})
        self.assertEqual((r1, r2, r3), ("queued", "queued", "queue-full"))
        await _wait_for_advisor(advisor)
        self.assertEqual(max_in_flight, 1)
        # Every isolated temp dir cleaned up after run
        for path in seen_cwds:
            self.assertFalse(path.exists())
        # Raw output never logged
        self.assertFalse(any("SECRET_RAW_OUT" in str(n) or "PWNED" in str(n) for n in host.notes))

        # Provider raises exception -> safely caught, cooldown entered, connection unaffected
        mode["kind"] = "raise"
        self.assertEqual(
            advisor.submit({"flow": 104, "stage": "visible", "trigger": "visible", "shown": True}),
            "queued",
        )
        await _wait_for_advisor(advisor)
        self.assertTrue(any(n["ev"] == "advisor" and n["reason"] == "failed" and n.get("flow") == 104 for n in host.notes))
        self.assertFalse(any("secret" in str(n).lower() for n in host.notes))
        # During cooldown -> skipped safely
        self.assertEqual(
            advisor.submit({"flow": 105, "stage": "visible", "trigger": "visible", "shown": True}),
            "cooldown",
        )

        # Advance clock past failed cooldown -> timeout enters timeout cooldown
        now_box[0] += 11.0
        mode["kind"] = "timeout"
        self.assertEqual(
            advisor.submit({"flow": 106, "stage": "answer", "trigger": "slow", "shown": False}),
            "queued",
        )
        await _wait_for_advisor(advisor)
        self.assertTrue(any(n["ev"] == "advisor" and n["reason"] == "timeout" and n.get("flow") == 106 for n in host.notes))
        self.assertEqual(
            advisor.submit({"flow": 107, "stage": "answer", "trigger": "slow", "shown": False}),
            "cooldown",
        )

        # Advance clock past timeout cooldown -> quota error records sanitized 'quota' + code=1 + cooldown
        now_box[0] += 16.0
        mode["kind"] = "quota"
        self.assertEqual(
            advisor.submit({"flow": 108, "stage": "capture", "trigger": "slow", "shown": False}),
            "queued",
        )
        await _wait_for_advisor(advisor)
        quota_notes = [n for n in host.notes if n["ev"] == "advisor" and n.get("flow") == 108]
        self.assertEqual(len(quota_notes), 1)
        self.assertEqual(quota_notes[0]["reason"], "quota")
        self.assertEqual(quota_notes[0]["code"], 1)
        self.assertEqual(
            advisor.submit({"flow": 109, "stage": "capture", "trigger": "slow", "shown": False}),
            "cooldown",
        )
        await advisor.close()

    async def test_exit_cleanup_cancels_running_task_clears_queue_and_removes_temp_dir(self):
        started = asyncio.Event()
        captured_dir = []

        async def hanging_runner(req: RunRequest):
            captured_dir.append(req.cwd)
            started.set()
            await asyncio.sleep(30.0)
            return RunResult(code=0)

        host, advisor = self._make_env(hanging_runner, max_queue=4, timeout=30.0)
        self.assertEqual(
            advisor.submit({"flow": 201, "stage": "answer", "trigger": "slow", "shown": False}),
            "queued",
        )
        self.assertEqual(
            advisor.submit({"flow": 202, "stage": "capture", "trigger": "slow", "shown": False}),
            "queued",
        )
        await asyncio.wait_for(started.wait(), timeout=1.0)
        self.assertEqual(len(captured_dir), 1)
        self.assertTrue(captured_dir[0].exists())

        await advisor.close()
        self.assertFalse(advisor.active)
        self.assertIsNone(advisor._worker)
        self.assertEqual(len(advisor._queue), 0)
        self.assertFalse(captured_dir[0].exists())
        # Submissions after close are rejected
        self.assertEqual(
            advisor.submit({"flow": 203, "stage": "visible", "trigger": "visible", "shown": True}),
            "closed",
        )

    async def test_default_timeout_90s_and_windows_job_allocation_or_assign_failure_skips_safely(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "advisor.enabled").write_text("1", encoding="utf-8")
            pf = root / "Program Files"
            pwsh = pf / "PowerShell" / "7" / "pwsh.exe"
            pwsh.parent.mkdir(parents=True)
            pwsh.write_bytes(b"")
            dispatch = root / "dispatch.ps1"
            dispatch.write_text("", encoding="utf-8")
            cwd = root / "empty"
            cwd.mkdir()

            host = FakeHost(root)
            default_adv = Advisor(host)
            self.assertEqual(default_adv.timeout, 90.0)

            spawned = []
            terminated_jobs = []

            class FakeProc:
                def __init__(self, pid=7777):
                    self.pid = pid
                    self.returncode = None
                    self.stdout = None
                    self.stderr = None
                    self.killed = False

                def kill(self):
                    self.killed = True
                    self.returncode = -9

                async def wait(self):
                    if self.returncode is None:
                        self.returncode = 0
                    return self.returncode

            async def fake_spawn(*args, **kwargs):
                p = FakeProc()
                spawned.append(p)
                return p

            req = RunRequest(prompt="test prompt", snapshot={"flow": 1}, window_name=WINDOW_NAME, cwd=cwd)

            # Case 1: Job creation fails (handle=None) -> never spawns subprocess, skips safely
            class FailedCreateJob:
                handle = None
                def assign(self, pid): return False
                def terminate(self): terminated_jobs.append("create")
                def close(self): pass

            adv1 = Advisor(host, job_factory=FailedCreateJob)
            adv1.activate(require_windows=False)
            with (
                patch("engine.advisor.os.name", "nt"),
                patch("engine.advisor.find_trusted_pwsh", return_value=pwsh),
                patch("engine.advisor.find_dispatch_script", return_value=dispatch),
                patch("engine.advisor.asyncio.create_subprocess_exec", side_effect=fake_spawn),
            ):
                res1 = await adv1._run_external(req)
            self.assertEqual(res1.status, "failed")
            self.assertEqual(len(spawned), 0)
            self.assertEqual(terminated_jobs, [])

            # Case 2: Job assign fails -> immediately kills ONLY spawned proc, does NOT terminate job, skips safely
            class FailedAssignJob:
                handle = 1234
                def assign(self, pid): return False
                def terminate(self): terminated_jobs.append("assign")
                def close(self): pass

            adv2 = Advisor(host, job_factory=FailedAssignJob)
            adv2.activate(require_windows=False)
            with (
                patch("engine.advisor.os.name", "nt"),
                patch("engine.advisor.find_trusted_pwsh", return_value=pwsh),
                patch("engine.advisor.find_dispatch_script", return_value=dispatch),
                patch("engine.advisor.asyncio.create_subprocess_exec", side_effect=fake_spawn),
            ):
                res2 = await adv2._run_external(req)
            self.assertEqual(res2.status, "failed")
            self.assertEqual(len(spawned), 1)
            self.assertTrue(spawned[0].killed)
            self.assertEqual(terminated_jobs, [])
            await adv1.close()
            await adv2.close()

    async def test_run_external_end_to_end_panel_verification_and_no_raw_output_logged(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "advisor.enabled").write_text("1", encoding="utf-8")
            pf = root / "Program Files"
            pwsh = pf / "PowerShell" / "7" / "pwsh.exe"
            pwsh.parent.mkdir(parents=True)
            pwsh.write_bytes(b"")
            dispatch = root / "dispatch.ps1"
            dispatch.write_text("", encoding="utf-8")
            panel_root = root / "DIANNOW-Panel"
            panel_root.mkdir()

            seen_cmds = []
            mode = {"kind": "denied"}

            class FakeStream:
                def __init__(self, data: bytes):
                    self._data = data

                async def read(self, n: int):
                    if not self._data:
                        return b""
                    chunk, self._data = self._data[:n], self._data[n:]
                    return chunk

            class FakeProc:
                def __init__(self, pid: int, task_prompt: str, name: str):
                    self.pid = pid
                    self.returncode = 0
                    self.stdout = FakeStream(b"Name | Status\nOK | SECRET_RAW_TABLE_OUTPUT\n")
                    self.stderr = FakeStream(b"")
                    now_dt = datetime.now()
                    ts = now_dt.strftime("%Y%m%d%H%M%S") + f"{now_dt.microsecond // 1000:03d}"
                    run_dir = panel_root / f"{ts}-{pid}"
                    run_dir.mkdir()
                    (run_dir / "task.json").write_text(json.dumps({
                        "name": name,
                        "prompt": task_prompt,
                        "cmd": ["agy.exe", "CMD_SECRET_MARKER"],
                    }, ensure_ascii=False), encoding="utf-8")
                    (run_dir / "run.json").write_text(json.dumps({
                        "worker": 9001,
                        "finished": True,
                        "step": "已完成",
                        "result": "诊断完成",
                    }, ensure_ascii=False), encoding="utf-8")
                    (run_dir / "exit.txt").write_text("0\n", encoding="utf-8")
                    kind = mode["kind"]
                    if kind == "denied":
                        stderr_body = ""
                        ev = {"event": "result", "result": {"status": "SUCCESS", "denied_actions": ["write_file"]}}
                    elif kind == "stderr_quota":
                        stderr_body = "Error: HTTP 429 RESOURCE_EXHAUSTED 额度已耗尽"
                        ev = {"event": "result", "result": {"status": "SUCCESS", "denied_actions": []}}
                    elif kind == "stderr_refused":
                        stderr_body = "Error: 403 Forbidden PERMISSION_DENIED 权限不足"
                        ev = {"event": "result", "result": {"status": "SUCCESS", "denied_actions": []}}
                    elif kind == "benign_stderr":
                        stderr_body = "PRIVATE_STDERR_BODY elapsed=429ms pid=4031 禁止访问其他会话 配额正常 未被拒绝"
                        ev = {"event": "result", "result": {"status": "SUCCESS", "denied_actions": []}}
                    else:
                        stderr_body = ""
                        ev = {"event": "result", "result": {"status": "SUCCESS", "denied_actions": []}}
                    (run_dir / "stderr.txt").write_text(stderr_body, encoding="utf-8")
                    (run_dir / "events.jsonl").write_text(
                        json.dumps({"event": "message", "text": "MODEL_PRIVATE_BODY"}) + "\n"
                        + json.dumps(ev) + "\n",
                        encoding="utf-8",
                    )

                def kill(self):
                    self.returncode = -9

                async def wait(self):
                    return 0

            class GoodJob:
                handle = 42
                def assign(self, pid): return True
                def terminate(self): pass
                def close(self): pass

            pid_seq = [51515, 51516, 51517, 51518, 51519]

            async def fake_spawn(*cmd, **kwargs):
                seen_cmds.append(list(cmd))
                name_idx = cmd.index("-Name") + 1
                task_idx = cmd.index("-Task") + 1
                return FakeProc(pid_seq.pop(0), cmd[task_idx], cmd[name_idx])

            now_box = [1000.0]
            host = FakeHost(root)
            adv = Advisor(
                host,
                job_factory=GoodJob,
                panel_root=panel_root,
                cooldown_refused=180.0,
                cooldown_quota=300.0,
                clock=lambda: now_box[0],
            )
            adv.activate(require_windows=False)

            with (
                patch("engine.advisor.os.name", "nt"),
                patch("engine.advisor.find_trusted_pwsh", return_value=pwsh),
                patch("engine.advisor.find_dispatch_script", return_value=dispatch),
                patch("engine.advisor.asyncio.create_subprocess_exec", side_effect=fake_spawn),
            ):
                # 1. Outer exit 0 with denied_actions -> classified 'refused' and enters cooldown
                mode["kind"] = "denied"
                self.assertEqual(
                    adv.submit({"flow": 301, "stage": "visible", "trigger": "visible", "shown": True}),
                    "queued",
                )
                await _wait_for_advisor(adv)
                self.assertEqual(
                    adv.submit({"flow": 311, "stage": "visible", "trigger": "visible", "shown": True}),
                    "cooldown",
                )

                # 2. Outer exit 0 + stderr explicit quota error -> 'quota' and enters cooldown
                now_box[0] += 181.0
                mode["kind"] = "stderr_quota"
                self.assertEqual(
                    adv.submit({"flow": 302, "stage": "visible", "trigger": "visible", "shown": True}),
                    "queued",
                )
                await _wait_for_advisor(adv)
                self.assertEqual(
                    adv.submit({"flow": 312, "stage": "visible", "trigger": "visible", "shown": True}),
                    "cooldown",
                )

                # 3. Outer exit 0 + stderr explicit permission error -> 'refused' and enters cooldown
                now_box[0] += 301.0
                mode["kind"] = "stderr_refused"
                self.assertEqual(
                    adv.submit({"flow": 303, "stage": "visible", "trigger": "visible", "shown": True}),
                    "queued",
                )
                await _wait_for_advisor(adv)
                self.assertEqual(
                    adv.submit({"flow": 313, "stage": "visible", "trigger": "visible", "shown": True}),
                    "cooldown",
                )

                # 4. Real clean layout (task.json + run.json without name/prompt + empty stderr + SUCCESS) -> 'ok'
                now_box[0] += 181.0
                mode["kind"] = "ok"
                self.assertEqual(
                    adv.submit({"flow": 304, "stage": "visible", "trigger": "visible", "shown": True}),
                    "queued",
                )
                await _wait_for_advisor(adv)

                # 5. Unrelated hint text in stderr.txt does NOT enter cooldown or leak into notes -> 'ok'
                mode["kind"] = "benign_stderr"
                self.assertEqual(
                    adv.submit({"flow": 305, "stage": "visible", "trigger": "visible", "shown": True}),
                    "queued",
                )
                await _wait_for_advisor(adv)

            adv_notes = [n for n in host.notes if n["ev"] == "advisor"]
            self.assertEqual([(n["flow"], n["reason"], n.get("code")) for n in adv_notes], [
                (301, "refused", 0),
                (311, "cooldown", None),
                (302, "quota", 0),
                (312, "cooldown", None),
                (303, "refused", 0),
                (313, "cooldown", None),
                (304, "ok", 0),
                (305, "ok", 0),
            ])
            self.assertEqual(seen_cmds[0][:8], [
                str(pwsh), "-NoLogo", "-NoProfile", "-NonInteractive",
                "-File", str(dispatch), "-Name", "Diannow Pro 连接诊断",
            ])
            notes_blob = str(host.notes)
            for forbidden in ("SECRET_RAW_TABLE_OUTPUT", "PRIVATE_STDERR_BODY", "MODEL_PRIVATE_BODY", "CMD_SECRET_MARKER"):
                self.assertNotIn(forbidden, notes_blob)
            await adv.close()

    async def test_newly_paired_session_authenticate_verifies_revocation_without_raw_key(self):
        blocker_started = asyncio.Event()
        blocker_release = asyncio.Event()
        calls = []

        async def runner(req: RunRequest):
            calls.append(req)
            if req.snapshot["flow"] == 777777:
                blocker_started.set()
                await blocker_release.wait()
            return RunResult(code=0)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "advisor.enabled").write_text("1", encoding="utf-8")
            pairs_dir = root / "pairs"
            pairs_dir.mkdir()

            host_id = "dn24-" + "a" * 32
            r_handle = "r-" + "1" * 32
            r_secret = secrets.token_bytes(32)
            new_handle = "d-" + "5" * 32
            new_secret = secrets.token_bytes(32)
            ticket = "0" * 32
            answer_digest = "ans-digest-1"

            class PairDiskStore:
                host = host_id
                pairs = pairs_dir

                def unchanged(self):
                    return True

                def valid(self, handle, key):
                    return (pairs_dir / handle).is_file() and handle == new_handle and key == new_secret

            class StubExchange:
                async def dispatch(self, peer_id, dev, sec, req):
                    (pairs_dir / new_handle).write_bytes(b"encrypted-new-pair")
                    return {"handle": new_handle, "secret": wire(new_secret)}

            host = FakeHost(root)
            host.sessions = {}
            host.store = PairDiskStore()
            host.exchange = StubExchange()
            host.schedule_media = lambda: None
            advisor = Advisor(host, runner=runner, round_window=30.0)
            advisor.activate(require_windows=False)
            host.advisor = advisor

            advisor.submit({"flow": 777777, "stage": "visible", "trigger": "visible", "shown": True})
            await asyncio.wait_for(blocker_started.wait(), timeout=1.0)

            conn = Connection(host, paired=False)
            conn.admit(round_key=round_token(r_handle, "page-new"))

            delivered = []
            sess = session_module.Session.__new__(session_module.Session)
            sess.host = host
            sess.peer_id = "peerNew01"
            sess.device = r_handle
            sess.key = r_secret
            sess.page = "page-new"
            sess.answer_digest = answer_digest
            sess.connection = conn
            sess.authenticated = False
            sess.ended = False
            sess.transport_lost = False
            sess.signing_in = True
            sess.created = time.monotonic()
            sess.activity = sess.verified = sess.created
            sess.epoch = 1
            sess.slot, sess.form, sess.display_name = 0, "", ""
            sess.hidden = False
            sess.pending_park = None
            sess.channels = {"control": types.SimpleNamespace(readyState="open", send=lambda m: delivered.append(m))}
            sess.video = types.SimpleNamespace(preload=lambda fn: asyncio.sleep(0), accepted=1, handed_ticket=1)
            sess.run = lambda coro: asyncio.create_task(coro)
            sess.control = lambda: False
            sess.close = lambda: asyncio.sleep(0)

            box = encrypt(r_secret, {"action": "pair", "answer": answer_digest}, "ask",
                          sess.peer_id, host_id, r_handle, ticket)
            await session_module.Session.authenticate(sess, {"id": 1, "ticket": ticket, "box": box})
            self.assertTrue(sess.authenticated)
            self.assertTrue(conn.authorized)
            self.assertFalse(conn.disqualified)
            self.assertIsNotNone(conn.verify_fn)

            # Verify new raw secret key is NOT retained in verify_fn closure
            closure_vals = [c.cell_contents for c in (conn.verify_fn.__closure__ or ())]
            self.assertNotIn(new_secret, closure_vals)

            # Queue diagnostic via close, then revoke pair on disk before worker runs it
            conn.step("closed")
            self.assertEqual(len(advisor._queue), 1)
            (pairs_dir / new_handle).unlink()

            blocker_release.set()
            await _wait_for_advisor(advisor)
            self.assertEqual([c.snapshot["flow"] for c in calls], [777777])
            self.assertTrue(any(n["ev"] == "advisor" and n["reason"] == "revoked" for n in host.notes))
            await advisor.close()


class SignalRateLimitTests(unittest.IsolatedAsyncioTestCase):
    async def test_unpaired_prevalidation_rate_limit_preserves_trusted_paired_channel(self):
        host_id = "dn24-" + "a" * 32
        paired_handle = "d-" + "1" * 32
        paired_secret = secrets.token_bytes(32)
        unpaired_point = wire(b"\x04" + b"\x22" * 64)
        unpaired_handle = "r-" + hashlib.sha256(b"\x04" + b"\x22" * 64).hexdigest()[:32]

        key_calls = {"r": 0, "d": 0}
        notes = []

        class MockVault:
            host = host_id

            def key(self, name, point=None):
                if name.startswith("r-"):
                    key_calls["r"] += 1
                    raise PermissionError("expensive ecdh path")
                if name == paired_handle:
                    key_calls["d"] += 1
                    return paired_secret
                raise PermissionError()

        async def fake_connect(handle, key, page, sdp, src):
            return "v=0\r\na=answer\r\n"

        exchange = Exchange(MockVault(), fake_connect, lambda ev, reason=None, **kw: notes.append((ev, reason)))

        # Flood 12 unpaired offers from the same src: unpaired_pre allows only 6 per src
        # before blocking WITHOUT calling Vault.key (ECDH)!
        public_sdp = "v=0\r\n" + ("a=line\r\n" * 25)
        for i in range(12):
            rid = f"{i:032x}"
            pkt = {
                "type": "OFFER",
                "src": "attackerPeer01",
                "payload": {
                    "type": "media",
                    "connectionId": "mc_" + rid,
                    "sdp": {"type": "offer", "sdp": public_sdp},
                    "metadata": {
                        "v": 121,
                        "handle": unpaired_handle,
                        "point": unpaired_point,
                        "box": wire(b"x" * 40),
                    },
                },
            }
            res = await exchange.incoming(pkt)
            self.assertIsNone(res)

        self.assertEqual(key_calls["r"], 6)
        self.assertGreaterEqual(sum(1 for ev, _ in notes if ev == "unpaired-limited"), 6)

        # Now saturate global unpaired_pre across multiple peers (total=24)
        for i in range(30):
            rid = f"{100 + i:032x}"
            pkt = {
                "type": "OFFER",
                "src": f"botPeer{i:04d}",
                "payload": {
                    "type": "media",
                    "connectionId": "mc_" + rid,
                    "sdp": {"type": "offer", "sdp": public_sdp},
                    "metadata": {
                        "v": 121,
                        "handle": unpaired_handle,
                        "point": unpaired_point,
                        "box": wire(b"y" * 40),
                    },
                },
            }
            await exchange.incoming(pkt)

        # Total Vault.key calls for r- strictly capped at 24 despite 42 flood offers!
        self.assertEqual(key_calls["r"], 24)

        # Meanwhile, a legitimate paired d- offer MUST STILL SUCCEED immediately!
        rid_ok = "f" * 32
        page_ok = "b" * 32
        paired_sdp = _sample_offer_sdp()
        box_ok = encrypt(
            paired_secret,
            {"action": "negotiate", "page": page_ok, "digest": digest(paired_sdp), "candidates": []},
            "ask",
            "trustedPeer01",
            host_id,
            paired_handle,
            rid_ok,
        )
        paired_pkt = {
            "type": "OFFER",
            "src": "trustedPeer01",
            "payload": {
                "type": "media",
                "connectionId": "mc_" + rid_ok,
                "sdp": {"type": "offer", "sdp": paired_sdp},
                "metadata": {"v": 121, "handle": paired_handle, "box": box_ok},
            },
        }
        answer = await exchange.incoming(paired_pkt)
        self.assertIsNotNone(answer)
        self.assertEqual(answer["type"], "ANSWER")
        self.assertEqual(key_calls["d"], 1)
        await exchange.close()

    async def test_unpaired_job_cap_keeps_paired_channel_responsive(self):
        host_id = "dn24-" + "c" * 32
        paired_handle = "d-" + "2" * 32
        paired_secret = secrets.token_bytes(32)
        unpaired_point = wire(b"\x04" + b"\x33" * 64)
        unpaired_handle = "r-" + hashlib.sha256(b"\x04" + b"\x33" * 64).hexdigest()[:32]
        release_unpaired = asyncio.Event()
        paired_delivered = asyncio.Event()
        notes = []

        class SlowUnpairedVault:
            host = host_id

            def key(self, name, point=None):
                if name.startswith("r-"):
                    # Simulate slow thread validation for unpaired
                    time.sleep(0.15)
                    raise PermissionError()
                if name == paired_handle:
                    return paired_secret
                raise PermissionError()

        async def fake_connect(handle, key, page, sdp, src):
            return "v=0\r\na=answer\r\n"

        exchange = Exchange(SlowUnpairedVault(), fake_connect, lambda ev, reason=None, **kw: notes.append((ev, reason)))
        exchange.max_unpaired_jobs = 2

        public_sdp = "v=0\r\n" + ("a=line\r\n" * 25)
        async def noop_write(_):
            return None

        # Enqueue 6 unpaired offers -> only 2 enter unpaired_jobs, rest dropped immediately
        for i in range(6):
            rid = f"{200 + i:032x}"
            pkt = {
                "type": "OFFER",
                "src": f"floodPeer{i:02d}",
                "payload": {
                    "type": "media",
                    "connectionId": "mc_" + rid,
                    "sdp": {"type": "offer", "sdp": public_sdp},
                    "metadata": {
                        "v": 121,
                        "handle": unpaired_handle,
                        "point": unpaired_point,
                        "box": wire(b"z" * 40),
                    },
                },
            }
            exchange.receive(pkt, noop_write)

        self.assertLessEqual(len(exchange.unpaired_jobs), 2)
        self.assertGreaterEqual(sum(1 for ev, _ in notes if ev == "unpaired-limited"), 4)

        # While unpaired slots are saturated, a paired d- offer completes right away
        rid_ok = "e" * 32
        page_ok = "d" * 32
        paired_sdp = _sample_offer_sdp()
        box_ok = encrypt(
            paired_secret,
            {"action": "negotiate", "page": page_ok, "digest": digest(paired_sdp), "candidates": []},
            "ask",
            "trustedPeer02",
            host_id,
            paired_handle,
            rid_ok,
        )
        paired_pkt = {
            "type": "OFFER",
            "src": "trustedPeer02",
            "payload": {
                "type": "media",
                "connectionId": "mc_" + rid_ok,
                "sdp": {"type": "offer", "sdp": paired_sdp},
                "metadata": {"v": 121, "handle": paired_handle, "box": box_ok},
            },
        }
        written = []
        async def capture_write(data):
            written.append(data)
            paired_delivered.set()

        exchange.receive(paired_pkt, capture_write)
        await asyncio.wait_for(paired_delivered.wait(), timeout=1.0)
        self.assertEqual(len(written), 1)
        self.assertIn('"ANSWER"', written[0])
        release_unpaired.set()
        await exchange.close()


class HostIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_host_accept_supersedes_retry_and_disqualifies_revoked_paired(self):
        self.assertTrue(hasattr(session_module, "Session"))
        calls = []

        async def runner(req: RunRequest):
            calls.append(req)
            return RunResult(code=0)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "advisor.enabled").write_text("1", encoding="utf-8")
            valid_devices = {"d-" + "9" * 32}

            class StubStore:
                def valid(self, handle, key):
                    return handle in valid_devices and bool(key)

            class StubSession:
                def __init__(self, host, device, key, page, client):
                    self.host, self.device, self.key, self.page, self.peer_id = host, device, key, page, client
                    self.owner = secrets.token_hex(8)
                    self.authenticated = False
                    self.ended = False
                    self.transport_lost = False
                    self.created = time.monotonic()
                    self.connection = None
                    self._tasks = []

                def run(self, coro):
                    task = asyncio.create_task(coro)
                    self._tasks.append(task)
                    return task

                async def negotiate(self, sdp):
                    return "v=0\r\na=answer\r\n"

                async def close(self):
                    if self.ended:
                        return
                    self.ended = True
                    if self.connection:
                        self.connection.step("closed")
                    self.key = b""
                    self.host.sessions.pop(self.owner, None)

            host = Host.__new__(Host)
            host.path = root
            host.store = StubStore()
            host.sessions = {}
            host.launch = asyncio.Lock()
            host.notes = []
            host.last = {}
            host.offers = host.answers = host.failures = 0
            host.changed_at = 0.0
            host.state_event = asyncio.Event()
            host.loaded = types.SimpleNamespace(Session=StubSession)
            host.advisor = Advisor(host, runner=runner, round_window=30.0)
            host.advisor.activate(require_windows=False)

            dev = "d-" + "9" * 32
            key = b"k" * 32
            page = "1" * 32

            # First attempt admitted, then superseded by same-round retry -> first close produces 0 calls
            await host.open(dev, key, page, "sdp", "peerA1234")
            self.assertEqual(len(host.sessions), 1)
            first_sess = next(iter(host.sessions.values()))
            await host.open(dev, key, page, "sdp", "peerA1234")
            await asyncio.sleep(0.02)
            self.assertTrue(first_sess.connection.superseded)
            self.assertEqual(len(calls), 0)

            # Second attempt fails in direct-connect and closes -> triggers exactly 1 call
            second_sess = next(iter(host.sessions.values()))
            await second_sess.close()
            await _wait_for_advisor(host.advisor)
            self.assertEqual(len(calls), 1)

            # Revoked paired device fails store.valid in _accept -> disqualified, 0 extra calls
            valid_devices.clear()
            with self.assertRaises(PermissionError):
                await host.open(dev, key, "2" * 32, "sdp", "peerA1234")
            await _wait_for_advisor(host.advisor)
            self.assertEqual(len(calls), 1)
            await host.advisor.close()

    async def test_revocation_after_authorization_and_session_close_without_key_or_session_retention(self):
        blocker_started = asyncio.Event()
        blocker_release = asyncio.Event()
        calls = []

        async def runner(req: RunRequest):
            calls.append(req)
            if req.snapshot["flow"] == 999999:
                blocker_started.set()
                await blocker_release.wait()
            return RunResult(code=0)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "advisor.enabled").write_text("1", encoding="utf-8")
            pairs_dir = root / "pairs"
            pairs_dir.mkdir()
            dev = "d-" + "8" * 32
            raw_key = b"SUPER_SECRET_32BYTE_KEY_MATERIAL"
            (pairs_dir / dev).write_bytes(b"encrypted-dpapi-blob")
            unchanged_flag = [True]

            class DiskVaultStub:
                pairs = pairs_dir

                def unchanged(self):
                    return unchanged_flag[0]

                def valid(self, handle, key):
                    return unchanged_flag[0] and (pairs_dir / handle).is_file() and key == raw_key

            class StubSession:
                def __init__(self, host, device, key, page, client):
                    self.host, self.device, self.key, self.page, self.peer_id = host, device, key, page, client
                    self.owner = secrets.token_hex(8)
                    self.authenticated = False
                    self.ended = False
                    self.transport_lost = False
                    self.created = time.monotonic()
                    self.connection = None
                    self.target = FakeTarget()
                    self.video = FakeVideo(accepted=12)
                    self.changing = False
                    self.hidden = False
                    self.pending_park = None
                    self.want_video = True
                    self.last_frame = 20.0

                def current(self):
                    return self.authenticated and not self.ended and not self.transport_lost

                def can_send(self):
                    return self.current()

                def run(self, coro):
                    return asyncio.create_task(coro)

                async def negotiate(self, sdp):
                    return "v=0\r\na=answer\r\n"

                async def close(self):
                    if self.ended:
                        return
                    self.ended = True
                    if self.connection:
                        self.connection.step("closed")
                    self.key = b""
                    self.host.sessions.pop(self.owner, None)

            host = Host.__new__(Host)
            host.path = root
            host.store = DiskVaultStub()
            host.sessions = {}
            host.launch = asyncio.Lock()
            host.notes = []
            host.last = {}
            host.offers = host.answers = host.failures = 0
            host.changed_at = 0.0
            host.state_event = asyncio.Event()
            host.loaded = types.SimpleNamespace(Session=StubSession)
            host.advisor = Advisor(host, runner=runner, round_window=30.0)
            host.advisor.activate(require_windows=False)

            # Occupy single concurrency slot so next submission stays queued
            host.advisor.submit({"flow": 999999, "stage": "visible", "trigger": "visible", "shown": True})
            await asyncio.wait_for(blocker_started.wait(), timeout=1.0)

            await host.open(dev, raw_key, "a" * 32, "sdp", "peerX1234")
            sess = next(iter(host.sessions.values()))
            sess_ref = weakref.ref(sess)
            sess.authenticated = True
            sess.connection.authorize(round_key=round_token(dev, "a" * 32))
            sess.connection.preparing(True)
            sess.connection.sent(sess)
            sess.connection.received(sess, {"ticket": 12, "browserMs": 75})

            # Close and drop session reference while diagnostic is still queued!
            await sess.close()
            verify_fn = host.advisor._queue[-1][1]
            # Verify raw secret key is NOT stored in closure cells
            closure_vals = [c.cell_contents for c in (verify_fn.__closure__ or ())]
            self.assertNotIn(raw_key, closure_vals)
            self.assertFalse(any(raw_key in repr(v).encode("utf-8", "ignore") for v in closure_vals))
            del sess
            gc.collect()
            self.assertIsNone(sess_ref())

            # Revoke pairing on disk BEFORE worker executes the queued authorized diagnostic
            (pairs_dir / dev).unlink()
            blocker_release.set()
            await _wait_for_advisor(host.advisor)

            # Only the blocker ran; the revoked authorized diagnostic did NOT run and logged 'revoked'
            self.assertEqual([c.snapshot["flow"] for c in calls], [999999])
            self.assertTrue(any(n["ev"] == "advisor" and n["reason"] == "revoked" for n in host.notes))
            await host.advisor.close()

    async def test_verified_paired_pre_session_failures_and_unverified_prefix_rejection(self):
        calls = []

        async def runner(req: RunRequest):
            calls.append(req)
            return RunResult(code=0)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "advisor.enabled").write_text("1", encoding="utf-8")
            good_dev = "d-" + "7" * 32
            good_key = b"k" * 32

            class StrictStore:
                def valid(self, handle, key):
                    return handle == good_dev and key == good_key

                def paired(self, handle):
                    return handle == good_dev

            host = Host.__new__(Host)
            host.path = root
            host.store = StrictStore()
            host.sessions = {}
            host.launch = asyncio.Lock()
            host.notes = []
            host.last = {}
            host.offers = host.answers = host.failures = 0
            host.changed_at = 0.0
            host.state_event = asyncio.Event()
            host.loaded = None
            host.advisor = Advisor(host, runner=runner, round_window=30.0)
            host.advisor.activate(require_windows=False)

            # 1. Forged/unverified "d-" prefix hitting capacity limit -> PermissionError, 0 advisor calls
            for i in range(5):
                host.sessions[f"live-{i}"] = types.SimpleNamespace(
                    authenticated=True, ended=False, device=f"d-{i:032x}", page=f"p{i}",
                )
            with self.assertRaises(PermissionError):
                await host.open("d-" + "f" * 32, b"wrong", "p-forged", "sdp", "peer1")
            await _wait_for_advisor(host.advisor)
            self.assertEqual(len(calls), 0)

            # 2. Verified paired device hitting capacity limit -> RuntimeError + 1 sanitized diagnostic
            with self.assertRaises(RuntimeError):
                await host.open(good_dev, good_key, "p-cap", "sdp", "peer1")
            await _wait_for_advisor(host.advisor)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[-1].snapshot["stage"], "closed")
            self.assertFalse(calls[-1].snapshot["shown"])

            # 3. Verified paired device hitting import failure before Session build -> 1 sanitized diagnostic
            host.sessions.clear()
            with patch("engine.host.importlib.import_module", side_effect=ImportError("broken module")):
                with self.assertRaises(ImportError):
                    await host.open(good_dev, good_key, "p-imp", "sdp", "peer1")
            await _wait_for_advisor(host.advisor)
            self.assertEqual(len(calls), 2)
            self.assertNotIn("broken module", calls[-1].prompt)

            # 4. Verified paired device hitting Session constructor failure -> 1 sanitized diagnostic
            class FailingSession:
                def __init__(self, *a, **kw):
                    raise RuntimeError("session init boom")

            host.loaded = types.SimpleNamespace(Session=FailingSession)
            with self.assertRaises(RuntimeError):
                await host.open(good_dev, good_key, "p-build", "sdp", "peer1")
            await _wait_for_advisor(host.advisor)
            self.assertEqual(len(calls), 3)
            self.assertNotIn("session init boom", calls[-1].prompt)
            await host.advisor.close()

    async def test_superseded_queued_allows_takeover_while_already_executing_deduplicates(self):
        blocker_started = asyncio.Event()
        blocker_release = asyncio.Event()
        exec_started = asyncio.Event()
        exec_release = asyncio.Event()
        calls = []

        async def runner(req: RunRequest):
            calls.append(req)
            flow = req.snapshot["flow"]
            if flow == 888888:
                blocker_started.set()
                await blocker_release.wait()
            elif req.snapshot["trigger"] == "slow" and flow != 888888:
                exec_started.set()
                await exec_release.wait()
            return RunResult(code=0)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "advisor.enabled").write_text("1", encoding="utf-8")
            dev = "d-" + "6" * 32
            key = b"m" * 32

            class SimpleStore:
                def valid(self, handle, k):
                    return handle == dev and bool(k)

            class StubSession:
                def __init__(self, host, device, k, page, client):
                    self.host, self.device, self.key, self.page, self.peer_id = host, device, k, page, client
                    self.owner = secrets.token_hex(8)
                    self.authenticated = False
                    self.ended = False
                    self.transport_lost = False
                    self.created = time.monotonic()
                    self.connection = None
                    self.target = FakeTarget()
                    self.video = FakeVideo(accepted=88)
                    self.changing = False
                    self.hidden = False
                    self.pending_park = None
                    self.want_video = True
                    self.last_frame = 15.0

                def current(self):
                    return self.authenticated and not self.ended and not self.transport_lost

                def can_send(self):
                    return self.current()

                def run(self, coro):
                    return asyncio.create_task(coro)

                async def negotiate(self, sdp):
                    return "v=0\r\na=answer\r\n"

                async def close(self):
                    if self.ended:
                        return
                    self.ended = True
                    if self.connection:
                        self.connection.step("closed")
                    self.key = b""
                    self.host.sessions.pop(self.owner, None)

            host = Host.__new__(Host)
            host.path = root
            host.store = SimpleStore()
            host.sessions = {}
            host.launch = asyncio.Lock()
            host.notes = []
            host.last = {}
            host.offers = host.answers = host.failures = 0
            host.changed_at = 0.0
            host.state_event = asyncio.Event()
            host.loaded = types.SimpleNamespace(Session=StubSession)
            host.advisor = Advisor(host, runner=runner, round_window=30.0)
            host.advisor.activate(require_windows=False)

            # Part A: Attempt 1 submits 'slow' while queued behind blocker -> Attempt 2 supersedes & takes over!
            host.advisor.submit({"flow": 888888, "stage": "visible", "trigger": "visible", "shown": True})
            await asyncio.wait_for(blocker_started.wait(), timeout=1.0)

            page_a = "a1" * 16
            await host.open(dev, key, page_a, "sdp", "peer1")
            s1 = next(iter(host.sessions.values()))
            s1.connection.check(s1, s1.connection.since + 6.0)
            self.assertTrue(s1.connection.reported)
            self.assertEqual(len(host.advisor._queue), 1)

            # Attempt 2 arrives before Attempt 1's queued diagnostic runs -> reclaims queue, takes over round
            await host.open(dev, key, page_a, "sdp", "peer1")
            s2 = next(s for s in host.sessions.values() if s is not s1)
            self.assertTrue(s1.connection.superseded)
            self.assertFalse(s2.connection.reported)
            self.assertEqual(len(host.advisor._queue), 0)

            # Attempt 2 completes with visible frame -> executes the single round diagnostic!
            s2.authenticated = True
            s2.connection.authorize(round_key=round_token(dev, page_a))
            s2.connection.preparing(True)
            s2.connection.sent(s2)
            s2.connection.received(s2, {"ticket": 88, "browserMs": 60})
            blocker_release.set()
            await _wait_for_advisor(host.advisor)

            round_a_calls = [c for c in calls if c.snapshot["flow"] in (s1.connection.flow, s2.connection.flow)]
            self.assertEqual(len(round_a_calls), 1)
            self.assertEqual(round_a_calls[0].snapshot["flow"], s2.connection.flow)
            self.assertEqual(round_a_calls[0].snapshot["stage"], "visible")
            self.assertFalse(any(n["ev"] == "advisor" and n["reason"] == "revoked" for n in host.notes))

            # Part B: Attempt 1 already started executing -> Attempt 2 supersedes -> Attempt 1 finishes, Attempt 2 deduped!
            host.sessions.clear()
            page_b = "b2" * 16
            await host.open(dev, key, page_b, "sdp", "peer1")
            b1 = next(iter(host.sessions.values()))
            b1.connection.check(b1, b1.connection.since + 6.0)
            await asyncio.wait_for(exec_started.wait(), timeout=1.0)

            await host.open(dev, key, page_b, "sdp", "peer1")
            b2 = next(s for s in host.sessions.values() if s is not b1)
            self.assertTrue(b1.connection.superseded)
            self.assertTrue(b2.connection.reported)
            b2.authenticated = True
            b2.connection.authorize(round_key=round_token(dev, page_b))
            b2.connection.preparing(True)
            b2.connection.sent(b2)
            b2.connection.received(b2, {"ticket": 88, "browserMs": 50})
            exec_release.set()
            await _wait_for_advisor(host.advisor)

            round_b_calls = [c for c in calls if c.snapshot["flow"] in (b1.connection.flow, b2.connection.flow)]
            self.assertEqual(len(round_b_calls), 1)
            self.assertEqual(round_b_calls[0].snapshot["flow"], b1.connection.flow)
            self.assertFalse(any(n["ev"] == "advisor" and n["reason"] == "revoked" for n in host.notes))
            await host.advisor.close()


class ProgressWindowStaticTests(unittest.TestCase):
    def test_safe_subprocess_env_whitelist_systemdrive_programdata_and_default_pathext(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            env_missing_pathext = safe_subprocess_env(
                {
                    "SystemDrive": "C:",
                    "ProgramData": r"C:\ProgramData",
                    "Path": f".;{cwd};C:\\Windows\\System32",
                    "SECRET_TOKEN": "nope",
                },
                cwd=cwd,
            )
            self.assertEqual(env_missing_pathext["SYSTEMDRIVE"], "C:")
            self.assertEqual(env_missing_pathext["PROGRAMDATA"], r"C:\ProgramData")
            self.assertEqual(env_missing_pathext["PATHEXT"], DEFAULT_PATHEXT)
            self.assertNotIn("SECRET_TOKEN", env_missing_pathext)
            self.assertNotIn(str(cwd), env_missing_pathext["PATH"])
            self.assertIn(r"C:\Windows\System32", env_missing_pathext["PATH"])

            env_blank_pathext = safe_subprocess_env(
                {"SYSTEMDRIVE": "D:", "PROGRAMDATA": r"D:\ProgramData", "PATHEXT": "   "},
                cwd=cwd,
            )
            self.assertEqual(env_blank_pathext["SYSTEMDRIVE"], "D:")
            self.assertEqual(env_blank_pathext["PROGRAMDATA"], r"D:\ProgramData")
            self.assertEqual(env_blank_pathext["PATHEXT"], DEFAULT_PATHEXT)

            env_custom_pathext = safe_subprocess_env(
                {"PATHEXT": ".EXE;.CMD", "PATH": r"C:\Windows\System32"},
                cwd=cwd,
            )
            self.assertEqual(env_custom_pathext["PATHEXT"], ".EXE;.CMD")

            with patch.dict(
                os.environ,
                {"SystemDrive": "C:", "ProgramData": r"C:\ProgramData", "PATH": r"C:\Windows\System32"},
                clear=True,
            ):
                self.assertNotIn("PATHEXT", os.environ)
                child_env = safe_subprocess_env(cwd=cwd)
                self.assertEqual(child_env["SYSTEMDRIVE"], "C:")
                self.assertEqual(child_env["PROGRAMDATA"], r"C:\ProgramData")
                self.assertEqual(child_env["PATHEXT"], DEFAULT_PATHEXT)
                self.assertNotIn("PATHEXT", os.environ)

    def test_find_progress_script_build_command_and_mocked_window_detection(self):
        self.assertEqual(PROGRESS_WINDOW_TITLE, "反重力 · 任务进度")
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            sup_dir = base / "diannow-supervision"
            sup_dir.mkdir()
            pwsh = base / "Program Files" / "PowerShell" / "7" / "pwsh.exe"
            pwsh.parent.mkdir(parents=True)
            pwsh.write_bytes(b"")
            dispatch = sup_dir / "dispatch.ps1"
            dispatch.write_text("", encoding="utf-8")

            # Missing progress.ps1 -> None
            self.assertIsNone(find_progress_script(dispatch))

            # Directory named progress.ps1 -> None
            progress_dir = sup_dir / "progress.ps1"
            progress_dir.mkdir()
            self.assertIsNone(find_progress_script(dispatch))
            progress_dir.rmdir()

            # Real non-link progress.ps1 in same directory -> accepted
            progress = sup_dir / "progress.ps1"
            progress.write_text("", encoding="utf-8")
            resolved_progress = find_progress_script(dispatch)
            self.assertEqual(resolved_progress, progress.resolve())

            # Link/junction on progress.ps1, dispatch.ps1, or script dir -> rejected
            with patch("engine.advisor._is_link_or_junction", side_effect=lambda p: p.name == "progress.ps1"):
                self.assertIsNone(find_progress_script(dispatch))
            with patch("engine.advisor._is_link_or_junction", side_effect=lambda p: p.name == "dispatch.ps1"):
                self.assertIsNone(find_progress_script(dispatch))
            with patch("engine.advisor._is_link_or_junction", side_effect=lambda p: p.name == "diannow-supervision"):
                self.assertIsNone(find_progress_script(dispatch))

            # Non-dispatch filename or relative path -> rejected
            other_ps1 = sup_dir / "other.ps1"
            other_ps1.write_text("", encoding="utf-8")
            self.assertIsNone(find_progress_script(other_ps1))
            self.assertIsNone(find_progress_script(Path("dispatch.ps1")))

            # Fixed progress command args and validation
            cmd = build_progress_command(pwsh.resolve(), resolved_progress)
            self.assertEqual(
                cmd,
                [
                    str(pwsh.resolve()),
                    "-NoProfile",
                    "-STA",
                    "-WindowStyle",
                    "Hidden",
                    "-File",
                    str(resolved_progress),
                ],
            )
            with self.assertRaises(ValueError):
                build_progress_command(Path("pwsh.exe"), resolved_progress)
            with self.assertRaises(ValueError):
                build_progress_command(pwsh.parent / "cmd.exe", resolved_progress)
            with self.assertRaises(ValueError):
                build_progress_command(pwsh.resolve(), Path("progress.ps1"))
            with self.assertRaises(ValueError):
                build_progress_command(pwsh.resolve(), dispatch.resolve())

            # Mocked _launch_progress_process passes exact cwd, DEVNULL, and creation flags without shell
            popen_calls = []

            def fake_popen(args, **kwargs):
                popen_calls.append((list(args), kwargs))
                return types.SimpleNamespace(pid=12345, poll=lambda: None)

            with patch("engine.advisor.subprocess.Popen", side_effect=fake_popen):
                proc = _launch_progress_process(
                    cmd,
                    cwd=resolved_progress.parent,
                    env={"SYSTEMDRIVE": "C:", "PATHEXT": DEFAULT_PATHEXT},
                )
            self.assertEqual(proc.pid, 12345)
            self.assertEqual(len(popen_calls), 1)
            launched_cmd, launched_kw = popen_calls[0]
            self.assertEqual(launched_cmd, cmd)
            self.assertEqual(launched_kw["cwd"], str(resolved_progress.parent))
            self.assertEqual(launched_kw["stdin"], subprocess.DEVNULL)
            self.assertEqual(launched_kw["stdout"], subprocess.DEVNULL)
            self.assertEqual(launched_kw["stderr"], subprocess.DEVNULL)
            self.assertTrue(launched_kw["close_fds"])
            self.assertNotIn("shell", launched_kw)
            expected_flags = (
                getattr(subprocess, "CREATE_NO_WINDOW", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            )
            self.assertEqual(launched_kw["creationflags"], expected_flags)

        # Mocked progress_window_exists (never invokes real Win32 user32)
        with patch("engine.advisor.os.name", "posix"):
            self.assertFalse(progress_window_exists(PROGRESS_WINDOW_TITLE))

        windows_box = {"items": []}

        def enum_windows(cb, _lparam):
            for hwnd, _, _ in windows_box["items"]:
                if cb(hwnd, 0) == 0:
                    break
            return 1

        def is_visible(hwnd):
            for item_hwnd, vis, _ in windows_box["items"]:
                if item_hwnd == hwnd:
                    return 1 if vis else 0
            return 0

        def get_len(hwnd):
            for item_hwnd, _, title in windows_box["items"]:
                if item_hwnd == hwnd:
                    return len(title)
            return 0

        def get_text(hwnd, buf, max_len):
            for item_hwnd, _, title in windows_box["items"]:
                if item_hwnd == hwnd:
                    text = title[: max(0, max_len - 1)]
                    buf.value = text
                    return len(text)
            return 0

        fake_user32 = types.SimpleNamespace(
            EnumWindows=enum_windows,
            IsWindowVisible=is_visible,
            GetWindowTextLengthW=get_len,
            GetWindowTextW=get_text,
        )
        with (
            patch("engine.advisor.os.name", "nt"),
            patch("engine.advisor.ctypes.WinDLL", return_value=fake_user32),
            patch("engine.advisor.ctypes.WINFUNCTYPE", side_effect=lambda *a: (lambda fn: fn), create=True),
        ):
            windows_box["items"] = [
                (101, False, PROGRESS_WINDOW_TITLE),
                (102, True, "其他窗口"),
            ]
            self.assertFalse(progress_window_exists(PROGRESS_WINDOW_TITLE))

            windows_box["items"].append((103, True, PROGRESS_WINDOW_TITLE))
            self.assertTrue(progress_window_exists(PROGRESS_WINDOW_TITLE))


class ProgressWindowOrchestrationTests(unittest.IsolatedAsyncioTestCase):
    def _setup_workspace(self):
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
        isolated_cwd = root / "isolated"
        isolated_cwd.mkdir()
        return root, FakeHost(host_dir), pwsh.resolve(), dispatch.resolve(), progress.resolve(), panel_root, isolated_cwd

    @staticmethod
    def _write_ok_panel_session(panel_root: Path, pid: int, prompt: str, name: str):
        now_dt = datetime.now()
        ts = now_dt.strftime("%Y%m%d%H%M%S") + f"{now_dt.microsecond // 1000:03d}"
        run_dir = panel_root / f"{ts}-{pid}"
        run_dir.mkdir(exist_ok=True)
        (run_dir / "task.json").write_text(
            json.dumps({"name": name, "prompt": prompt, "cmd": ["agy.exe"]}, ensure_ascii=False),
            encoding="utf-8",
        )
        (run_dir / "run.json").write_text(
            json.dumps({"worker": 9101, "finished": True, "step": "已完成", "result": "诊断完成"}, ensure_ascii=False),
            encoding="utf-8",
        )
        (run_dir / "exit.txt").write_text("0\n", encoding="utf-8")
        (run_dir / "stderr.txt").write_text("", encoding="utf-8")
        (run_dir / "events.jsonl").write_text(
            json.dumps({"event": "result", "result": {"status": "SUCCESS", "denied_actions": []}}) + "\n",
            encoding="utf-8",
        )

    async def test_no_window_launches_independent_progress_before_job_nonblocking_and_preflight_env_in_thread(self):
        root, host, pwsh, dispatch, progress, panel_root, isolated_cwd = self._setup_workspace()
        main_tid = threading.get_ident()
        env_threads = []
        timeline = []
        checked_titles = []
        progress_launches = []
        dispatch_calls = []
        assigned_pids = []
        closed_jobs = []
        terminated_jobs = []

        class FakeProgressProc:
            def __init__(self, pid=30001):
                self.pid = pid
                self.returncode = None
                self.killed = False

            def poll(self):
                return self.returncode

            def kill(self):
                self.killed = True
                self.returncode = -9

            def terminate(self):
                self.killed = True
                self.returncode = -15

        progress_procs = []
        poll_state = {"checks_after_launch": 0, "launched": False}

        def window_check(title):
            checked_titles.append(title)
            if not poll_state["launched"]:
                return False
            poll_state["checks_after_launch"] += 1
            return poll_state["checks_after_launch"] >= 3

        def launch_progress(cmd, *, cwd, env):
            timeline.append("progress-launch")
            progress_launches.append((list(cmd), cwd, dict(env)))
            poll_state["launched"] = True
            p = FakeProgressProc()
            progress_procs.append(p)
            return p

        class TrackedJob:
            def __init__(self):
                timeline.append("job-create")
                self.handle = 7001

            def assign(self, pid):
                timeline.append("job-assign")
                assigned_pids.append(pid)
                return True

            def terminate(self):
                timeline.append("job-terminate")
                terminated_jobs.append(self.handle)

            def close(self):
                timeline.append("job-close")
                closed_jobs.append(self.handle)

        class FakeDispatchProc:
            def __init__(self, pid, prompt, name):
                self.pid = pid
                self.returncode = 0
                self.stdout = None
                self.stderr = None
                ProgressWindowOrchestrationTests._write_ok_panel_session(panel_root, pid, prompt, name)

            def kill(self):
                self.returncode = -9

            async def wait(self):
                return 0

        dispatch_pid_seq = [61001, 61002]

        async def fake_spawn(*cmd, **kwargs):
            timeline.append("dispatch-spawn")
            dispatch_calls.append((list(cmd), kwargs))
            name_idx = cmd.index("-Name") + 1
            task_idx = cmd.index("-Task") + 1
            return FakeDispatchProc(dispatch_pid_seq.pop(0), cmd[task_idx], cmd[name_idx])

        orig_safe_env = safe_subprocess_env

        def wrapped_safe_env(*args, **kwargs):
            env_threads.append(threading.get_ident())
            return orig_safe_env(
                {
                    "SystemDrive": "C:",
                    "ProgramData": r"C:\ProgramData",
                    "PATH": r"C:\Windows\System32",
                    "TEMP": str(root),
                    "SECRET_TOKEN": "hidden",
                },
                cwd=isolated_cwd,
            )

        sup_before = sorted(p.name for p in dispatch.parent.iterdir())
        host_before = sorted(p.name for p in host.path.iterdir())

        adv = Advisor(
            host,
            job_factory=TrackedJob,
            panel_root=panel_root,
            progress_window_check=window_check,
            progress_launcher=launch_progress,
            progress_wait_timeout=1.0,
            progress_poll_interval=0.015,
        )
        adv.activate(require_windows=False)

        req = RunRequest(
            prompt=render_prompt({"flow": 401, "stage": "visible", "trigger": "visible", "shown": True}),
            snapshot={"flow": 401, "stage": "visible", "trigger": "visible", "shown": True},
            window_name=WINDOW_NAME,
            cwd=isolated_cwd,
        )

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
                patch("engine.advisor.safe_subprocess_env", side_effect=wrapped_safe_env),
                patch("engine.advisor.asyncio.create_subprocess_exec", side_effect=fake_spawn),
            ):
                res = await adv._run_external(req, verify=lambda: True)
        finally:
            stop_ticks.set()
            await tick_task

        self.assertEqual(res.status, "ok")
        self.assertEqual(res.code, 0)
        # Main event loop stayed responsive during bounded visibility wait
        self.assertGreaterEqual(ticks, 2)
        # safe_subprocess_env ran in worker thread inside _preflight, not main event loop thread
        self.assertEqual(len(env_threads), 1)
        self.assertNotEqual(env_threads[0], main_tid)
        # Exact window title queried
        self.assertTrue(checked_titles)
        self.assertTrue(all(t == PROGRESS_WINDOW_TITLE for t in checked_titles))
        # Progress UI launched once BEFORE creating diagnostic job and spawning dispatch
        self.assertEqual(len(progress_launches), 1)
        self.assertLess(timeline.index("progress-launch"), timeline.index("job-create"))
        self.assertLess(timeline.index("job-create"), timeline.index("dispatch-spawn"))
        self.assertLess(timeline.index("dispatch-spawn"), timeline.index("job-assign"))
        self.assertLess(timeline.index("job-assign"), timeline.index("job-close"))
        p_cmd, p_cwd, p_env = progress_launches[0]
        self.assertEqual(
            p_cmd,
            [str(pwsh), "-NoProfile", "-STA", "-WindowStyle", "Hidden", "-File", str(progress)],
        )
        self.assertEqual(p_cwd, progress.parent)
        self.assertEqual(p_env["SYSTEMDRIVE"], "C:")
        self.assertEqual(p_env["PROGRAMDATA"], r"C:\ProgramData")
        self.assertEqual(p_env["PATHEXT"], DEFAULT_PATHEXT)
        self.assertNotIn("SECRET_TOKEN", p_env)

        # Dispatch stayed in isolated empty cwd with unchanged command & sanitized env
        self.assertEqual(len(dispatch_calls), 1)
        d_cmd, d_kw = dispatch_calls[0]
        self.assertEqual(d_cmd, build_command(pwsh, dispatch, req.prompt, name=WINDOW_NAME))
        self.assertEqual(d_kw["cwd"], str(isolated_cwd))
        self.assertEqual(d_kw["env"]["SYSTEMDRIVE"], "C:")
        self.assertEqual(d_kw["env"]["PROGRAMDATA"], r"C:\ProgramData")
        self.assertEqual(d_kw["env"]["PATHEXT"], DEFAULT_PATHEXT)

        # Diagnostic job only owned dispatch PID, never progress PID; progress proc survived job close
        self.assertEqual(assigned_pids, [61001])
        self.assertNotIn(progress_procs[0].pid, assigned_pids)
        self.assertEqual(closed_jobs, [7001])
        self.assertEqual(terminated_jobs, [])
        self.assertFalse(progress_procs[0].killed)

        # Advisor never wrote any display marker files into script dir, host dir, or isolated cwd
        self.assertEqual(sorted(p.name for p in dispatch.parent.iterdir()), sup_before)
        self.assertEqual(sorted(p.name for p in host.path.iterdir()), host_before)
        self.assertEqual(list(isolated_cwd.iterdir()), [])
        await adv.close()

        # Bounded timeout case: window never appears -> finishes promptly, launches once, still runs dispatch
        never_launches = []

        def launch_never(cmd, *, cwd, env):
            never_launches.append(list(cmd))
            return FakeProgressProc(pid=30002)

        adv_bound = Advisor(
            host,
            job_factory=TrackedJob,
            panel_root=panel_root,
            progress_window_check=lambda title: False,
            progress_launcher=launch_never,
            progress_wait_timeout=0.04,
            progress_poll_interval=0.01,
        )
        adv_bound.activate(require_windows=False)
        t0 = time.monotonic()
        with (
            patch("engine.advisor.os.name", "nt"),
            patch("engine.advisor.find_trusted_pwsh", return_value=pwsh),
            patch("engine.advisor.find_dispatch_script", return_value=dispatch),
            patch("engine.advisor.asyncio.create_subprocess_exec", side_effect=fake_spawn),
        ):
            res_bound = await adv_bound._run_external(req, verify=lambda: True)
        elapsed = time.monotonic() - t0
        self.assertEqual(res_bound.status, "ok")
        self.assertEqual(len(never_launches), 1)
        self.assertLess(elapsed, 1.0)
        await adv_bound.close()

    async def test_existing_progress_window_is_reused_without_launching(self):
        _, host, pwsh, dispatch, _, panel_root, isolated_cwd = self._setup_workspace()
        checked = []
        dispatch_pids = []

        class GoodJob:
            handle = 7002

            def assign(self, pid):
                dispatch_pids.append(pid)
                return True

            def terminate(self):
                pass

            def close(self):
                pass

        class FakeDispatchProc:
            def __init__(self, pid, prompt, name):
                self.pid = pid
                self.returncode = 0
                self.stdout = None
                self.stderr = None
                ProgressWindowOrchestrationTests._write_ok_panel_session(panel_root, pid, prompt, name)

            def kill(self):
                self.returncode = -9

            async def wait(self):
                return 0

        async def fake_spawn(*cmd, **kwargs):
            name_idx = cmd.index("-Name") + 1
            task_idx = cmd.index("-Task") + 1
            return FakeDispatchProc(62001, cmd[task_idx], cmd[name_idx])

        def forbid_launch(*args, **kwargs):
            raise AssertionError("existing progress window must be reused without launching")

        adv = Advisor(
            host,
            job_factory=GoodJob,
            panel_root=panel_root,
            progress_window_check=lambda title: (checked.append(title), True)[1],
            progress_launcher=forbid_launch,
        )
        adv.activate(require_windows=False)
        req = RunRequest(
            prompt=render_prompt({"flow": 402, "stage": "visible", "trigger": "visible", "shown": True}),
            snapshot={"flow": 402, "stage": "visible", "trigger": "visible", "shown": True},
            window_name=WINDOW_NAME,
            cwd=isolated_cwd,
        )
        with (
            patch("engine.advisor.os.name", "nt"),
            patch("engine.advisor.find_trusted_pwsh", return_value=pwsh),
            patch("engine.advisor.find_dispatch_script", return_value=dispatch),
            patch("engine.advisor.asyncio.create_subprocess_exec", side_effect=fake_spawn),
        ):
            res = await adv._run_external(req, verify=lambda: True)

        self.assertEqual(res.status, "ok")
        self.assertEqual(checked, [PROGRESS_WINDOW_TITLE])
        self.assertEqual(dispatch_pids, [62001])
        await adv.close()

    async def test_refused_disabled_non_windows_revoked_and_link_progress_never_launch_ui(self):
        _, host, pwsh, dispatch, _, panel_root, isolated_cwd = self._setup_workspace()
        window_checks = []
        progress_launches = []
        dispatch_spawns = []

        class GoodJob:
            handle = 7003
            def assign(self, pid): return True
            def terminate(self): pass
            def close(self): pass

        async def spy_dispatch(*cmd, **kwargs):
            dispatch_spawns.append(list(cmd))
            raise AssertionError("refused request must never spawn dispatch")

        def spy_window_check(title):
            window_checks.append(title)
            return False

        def spy_progress_launch(cmd, *, cwd, env):
            progress_launches.append((list(cmd), cwd))
            return types.SimpleNamespace(pid=31001, poll=lambda: None)

        req = RunRequest(
            prompt=render_prompt({"flow": 403, "stage": "answer", "trigger": "slow", "shown": False}),
            snapshot={"flow": 403, "stage": "answer", "trigger": "slow", "shown": False},
            window_name=WINDOW_NAME,
            cwd=isolated_cwd,
        )

        adv = Advisor(
            host,
            job_factory=GoodJob,
            panel_root=panel_root,
            progress_window_check=spy_window_check,
            progress_launcher=spy_progress_launch,
            progress_wait_timeout=0.04,
            progress_poll_interval=0.01,
        )

        # 1. Not activated / not serving
        with (
            patch("engine.advisor.os.name", "nt"),
            patch("engine.advisor.find_trusted_pwsh", return_value=pwsh),
            patch("engine.advisor.find_dispatch_script", return_value=dispatch),
            patch("engine.advisor.asyncio.create_subprocess_exec", side_effect=spy_dispatch),
        ):
            self.assertEqual((await adv._run_external(req, verify=lambda: True)).status, "refused")

        adv.activate(require_windows=False)

        # 2. Non-Windows
        with (
            patch("engine.advisor.os.name", "posix"),
            patch("engine.advisor.find_trusted_pwsh", return_value=pwsh),
            patch("engine.advisor.find_dispatch_script", return_value=dispatch),
            patch("engine.advisor.asyncio.create_subprocess_exec", side_effect=spy_dispatch),
        ):
            self.assertEqual((await adv._run_external(req, verify=lambda: True)).status, "refused")

        # 3. advisor.enabled disabled at preflight
        (host.path / "advisor.enabled").write_text("0", encoding="utf-8")
        with (
            patch("engine.advisor.os.name", "nt"),
            patch("engine.advisor.find_trusted_pwsh", return_value=pwsh),
            patch("engine.advisor.find_dispatch_script", return_value=dispatch),
            patch("engine.advisor.asyncio.create_subprocess_exec", side_effect=spy_dispatch),
        ):
            self.assertEqual((await adv._run_external(req, verify=lambda: True)).status, "refused")
        (host.path / "advisor.enabled").write_text("1", encoding="utf-8")

        # 4. Missing/untrusted pwsh
        with (
            patch("engine.advisor.os.name", "nt"),
            patch("engine.advisor.find_trusted_pwsh", return_value=None),
            patch("engine.advisor.find_dispatch_script", return_value=dispatch),
            patch("engine.advisor.asyncio.create_subprocess_exec", side_effect=spy_dispatch),
        ):
            self.assertEqual((await adv._run_external(req, verify=lambda: True)).status, "missing-pwsh")

        # 5. Missing dispatch.ps1
        with (
            patch("engine.advisor.os.name", "nt"),
            patch("engine.advisor.find_trusted_pwsh", return_value=pwsh),
            patch("engine.advisor.find_dispatch_script", return_value=None),
            patch("engine.advisor.asyncio.create_subprocess_exec", side_effect=spy_dispatch),
        ):
            self.assertEqual((await adv._run_external(req, verify=lambda: True)).status, "missing-script")

        # 6. Symlink/junction progress.ps1 -> refused before checking window or spawning anything
        with (
            patch("engine.advisor.os.name", "nt"),
            patch("engine.advisor.find_trusted_pwsh", return_value=pwsh),
            patch("engine.advisor.find_dispatch_script", return_value=dispatch),
            patch("engine.advisor._is_link_or_junction", side_effect=lambda p: p.name == "progress.ps1"),
            patch("engine.advisor.asyncio.create_subprocess_exec", side_effect=spy_dispatch),
        ):
            self.assertEqual((await adv._run_external(req, verify=lambda: True)).status, "refused")

        # 7. Revoked before launch -> refused before checking window or launching progress UI
        with (
            patch("engine.advisor.os.name", "nt"),
            patch("engine.advisor.find_trusted_pwsh", return_value=pwsh),
            patch("engine.advisor.find_dispatch_script", return_value=dispatch),
            patch("engine.advisor.asyncio.create_subprocess_exec", side_effect=spy_dispatch),
        ):
            self.assertEqual((await adv._run_external(req, verify=lambda: False)).status, "revoked")

        self.assertEqual(window_checks, [])
        self.assertEqual(progress_launches, [])
        self.assertEqual(dispatch_spawns, [])

        # 8. Revoked mid-startup during first-launch wait -> re-verification blocks dispatch launch
        allow_verify = [True]

        def launch_and_revoke(cmd, *, cwd, env):
            progress_launches.append((list(cmd), cwd))
            allow_verify[0] = False
            return types.SimpleNamespace(pid=31002, poll=lambda: None)

        adv_reverify = Advisor(
            host,
            job_factory=GoodJob,
            panel_root=panel_root,
            progress_window_check=lambda title: bool(progress_launches),
            progress_launcher=launch_and_revoke,
            progress_wait_timeout=0.1,
            progress_poll_interval=0.01,
        )
        adv_reverify.activate(require_windows=False)
        with (
            patch("engine.advisor.os.name", "nt"),
            patch("engine.advisor.find_trusted_pwsh", return_value=pwsh),
            patch("engine.advisor.find_dispatch_script", return_value=dispatch),
            patch("engine.advisor.asyncio.create_subprocess_exec", side_effect=spy_dispatch),
        ):
            self.assertEqual((await adv_reverify._run_external(req, verify=lambda: allow_verify[0])).status, "revoked")
        self.assertEqual(dispatch_spawns, [])
        await adv.close()
        await adv_reverify.close()

    async def test_single_launch_across_sequential_concurrent_pending_and_reopen_after_close(self):
        _, host, pwsh, dispatch, progress, panel_root, isolated_cwd = self._setup_workspace()

        class FakeProgressProc:
            def __init__(self, pid):
                self.pid = pid
                self.returncode = None

            def poll(self):
                return self.returncode

        class GoodJob:
            handle = 7004
            def assign(self, pid): return True
            def terminate(self): pass
            def close(self): pass

        class FakeDispatchProc:
            def __init__(self, pid, prompt, name):
                self.pid = pid
                self.returncode = 0
                self.stdout = None
                self.stderr = None
                ProgressWindowOrchestrationTests._write_ok_panel_session(panel_root, pid, prompt, name)

            def kill(self):
                self.returncode = -9

            async def wait(self):
                return 0

        pid_seq = [63001, 63002, 63003, 63004]

        async def fake_spawn(*cmd, **kwargs):
            name_idx = cmd.index("-Name") + 1
            task_idx = cmd.index("-Task") + 1
            return FakeDispatchProc(pid_seq.pop(0), cmd[task_idx], cmd[name_idx])

        # Part A & D: Sequential rounds reuse once visible; closing window + process exit allows clean relaunch
        state = {"visible": False, "procs": []}

        def launch_a(cmd, *, cwd, env):
            proc = FakeProgressProc(32000 + len(state["procs"]))
            state["procs"].append(proc)
            state["visible"] = True
            return proc

        adv = Advisor(
            host,
            job_factory=GoodJob,
            panel_root=panel_root,
            progress_window_check=lambda title: state["visible"],
            progress_launcher=launch_a,
            progress_wait_timeout=0.2,
            progress_poll_interval=0.01,
        )
        adv.activate(require_windows=False)
        req1 = RunRequest(
            prompt=render_prompt({"flow": 501, "stage": "visible", "trigger": "visible", "shown": True}),
            snapshot={"flow": 501, "stage": "visible", "trigger": "visible", "shown": True},
            window_name=WINDOW_NAME,
            cwd=isolated_cwd,
        )
        req2 = RunRequest(
            prompt=render_prompt({"flow": 502, "stage": "visible", "trigger": "visible", "shown": True}),
            snapshot={"flow": 502, "stage": "visible", "trigger": "visible", "shown": True},
            window_name=WINDOW_NAME,
            cwd=isolated_cwd,
        )
        with (
            patch("engine.advisor.os.name", "nt"),
            patch("engine.advisor.find_trusted_pwsh", return_value=pwsh),
            patch("engine.advisor.find_dispatch_script", return_value=dispatch),
            patch("engine.advisor.asyncio.create_subprocess_exec", side_effect=fake_spawn),
        ):
            self.assertEqual((await adv._run_external(req1)).status, "ok")
            self.assertEqual((await adv._run_external(req2)).status, "ok")
            self.assertEqual(len(state["procs"]), 1)

            # User closes progress window -> window hidden and process exits -> next round relaunches once
            state["visible"] = False
            state["procs"][0].returncode = 0
            self.assertEqual((await adv._run_external(req1)).status, "ok")
            self.assertEqual(len(state["procs"]), 2)
        await adv.close()

        # Part B: Concurrent callers serialized by _progress_lock -> single launch only
        conc = {"launched": False, "checks": 0, "count": 0}

        def conc_check(title):
            if not conc["launched"]:
                return False
            conc["checks"] += 1
            return conc["checks"] >= 2

        def conc_launch(cmd, *, cwd, env):
            conc["count"] += 1
            conc["launched"] = True
            return FakeProgressProc(32100 + conc["count"])

        adv_conc = Advisor(
            host,
            progress_window_check=conc_check,
            progress_launcher=conc_launch,
            progress_wait_timeout=0.5,
            progress_poll_interval=0.01,
        )
        adv_conc.activate(require_windows=False)
        with patch("engine.advisor.os.name", "nt"):
            r_a, r_b = await asyncio.gather(
                adv_conc._ensure_progress_window(pwsh, progress, {"PATHEXT": DEFAULT_PATHEXT}),
                adv_conc._ensure_progress_window(pwsh, progress, {"PATHEXT": DEFAULT_PATHEXT}),
            )
        self.assertEqual(conc["count"], 1)
        self.assertEqual(sorted([r_a, r_b]), ["launched", "reused"])
        await adv_conc.close()

        # Part C: Slow first launch times out while still running -> subsequent request avoids duplicate spawn
        slow_launches = []

        def slow_launch(cmd, *, cwd, env):
            proc = FakeProgressProc(32200 + len(slow_launches))
            slow_launches.append(proc)
            return proc

        adv_slow = Advisor(
            host,
            progress_window_check=lambda title: False,
            progress_launcher=slow_launch,
            progress_wait_timeout=0.03,
            progress_poll_interval=0.01,
        )
        adv_slow.activate(require_windows=False)
        with patch("engine.advisor.os.name", "nt"):
            s1 = await adv_slow._ensure_progress_window(pwsh, progress, {"PATHEXT": DEFAULT_PATHEXT})
            s2 = await adv_slow._ensure_progress_window(pwsh, progress, {"PATHEXT": DEFAULT_PATHEXT})
        self.assertEqual(s1, "launched-timeout")
        self.assertEqual(s2, "pending")
        self.assertEqual(len(slow_launches), 1)
        await adv_slow.close()

    async def test_existing_diagnostic_job_timeout_and_host_exit_cleanup_preserve_independent_progress_ui(self):
        _, host, pwsh, dispatch, _, panel_root, _ = self._setup_workspace()

        class FakeProgressProc:
            def __init__(self, pid):
                self.pid = pid
                self.returncode = None
                self.killed = False

            def poll(self):
                return self.returncode

            def kill(self):
                self.killed = True
                self.returncode = -9

            def terminate(self):
                self.killed = True
                self.returncode = -15

        class FakeHangingDispatchProc:
            def __init__(self, pid, started_ev: asyncio.Event | None = None):
                self.pid = pid
                self.returncode = None
                self.stdout = None
                self.stderr = None
                self.killed = False
                self._started_ev = started_ev
                self._done = asyncio.Event()

            def kill(self):
                self.killed = True
                self.returncode = -9
                self._done.set()

            async def wait(self):
                if self._started_ev is not None:
                    self._started_ev.set()
                await self._done.wait()
                return self.returncode

        # Case 1: Diagnostic timeout kills diagnostic Job Object + dispatch proc, leaves progress UI untouched
        assigned_1 = []
        terminated_1 = []
        progress_1 = []
        dispatch_1 = []
        dispatch_cwds_1 = []

        class Job1:
            handle = 8001

            def assign(self, pid):
                assigned_1.append(pid)
                return True

            def terminate(self):
                terminated_1.append(self.handle)

            def close(self):
                pass

        def launch_p1(cmd, *, cwd, env):
            p = FakeProgressProc(33001)
            progress_1.append(p)
            return p

        async def spawn_d1(*cmd, **kwargs):
            dispatch_cwds_1.append(Path(kwargs["cwd"]))
            p = FakeHangingDispatchProc(64001)
            dispatch_1.append(p)
            return p

        adv1 = Advisor(
            host,
            timeout=0.06,
            job_factory=Job1,
            panel_root=panel_root,
            progress_window_check=lambda title: bool(progress_1),
            progress_launcher=launch_p1,
            progress_wait_timeout=0.2,
            progress_poll_interval=0.01,
        )
        adv1.activate(require_windows=False)
        with (
            patch("engine.advisor.os.name", "nt"),
            patch("engine.advisor.find_trusted_pwsh", return_value=pwsh),
            patch("engine.advisor.find_dispatch_script", return_value=dispatch),
            patch("engine.advisor.asyncio.create_subprocess_exec", side_effect=spawn_d1),
        ):
            self.assertEqual(
                adv1.submit({"flow": 901, "stage": "answer", "trigger": "slow", "shown": False}),
                "queued",
            )
            await _wait_for_advisor(adv1)

        self.assertEqual(len(progress_1), 1)
        self.assertFalse(progress_1[0].killed)
        self.assertEqual(assigned_1, [64001])
        self.assertNotIn(progress_1[0].pid, assigned_1)
        self.assertEqual(terminated_1, [8001])
        self.assertTrue(dispatch_1[0].killed)
        self.assertFalse(dispatch_cwds_1[0].exists())
        self.assertTrue(any(n["ev"] == "advisor" and n["reason"] == "timeout" and n.get("flow") == 901 for n in host.notes))
        await adv1.close()

        # Case 2: Host exit (advisor.close) terminates diagnostic Job Object + cleans temp dir, leaves progress UI untouched
        assigned_2 = []
        terminated_2 = []
        progress_2 = []
        dispatch_2 = []
        dispatch_cwds_2 = []
        dispatch_running = asyncio.Event()

        class Job2:
            handle = 8002

            def assign(self, pid):
                assigned_2.append(pid)
                return True

            def terminate(self):
                terminated_2.append(self.handle)

            def close(self):
                pass

        def launch_p2(cmd, *, cwd, env):
            p = FakeProgressProc(33002)
            progress_2.append(p)
            return p

        async def spawn_d2(*cmd, **kwargs):
            dispatch_cwds_2.append(Path(kwargs["cwd"]))
            p = FakeHangingDispatchProc(64002, started_ev=dispatch_running)
            dispatch_2.append(p)
            return p

        adv2 = Advisor(
            host,
            timeout=30.0,
            job_factory=Job2,
            panel_root=panel_root,
            progress_window_check=lambda title: bool(progress_2),
            progress_launcher=launch_p2,
            progress_wait_timeout=0.2,
            progress_poll_interval=0.01,
        )
        adv2.activate(require_windows=False)
        with (
            patch("engine.advisor.os.name", "nt"),
            patch("engine.advisor.find_trusted_pwsh", return_value=pwsh),
            patch("engine.advisor.find_dispatch_script", return_value=dispatch),
            patch("engine.advisor.asyncio.create_subprocess_exec", side_effect=spawn_d2),
        ):
            self.assertEqual(
                adv2.submit({"flow": 902, "stage": "capture", "trigger": "slow", "shown": False}),
                "queued",
            )
            await asyncio.wait_for(dispatch_running.wait(), timeout=2.0)
            self.assertTrue(dispatch_cwds_2[0].exists())
            await adv2.close()

        self.assertEqual(len(progress_2), 1)
        self.assertFalse(progress_2[0].killed)
        self.assertEqual(assigned_2, [64002])
        self.assertNotIn(progress_2[0].pid, assigned_2)
        self.assertGreaterEqual(len(terminated_2), 1)
        self.assertTrue(dispatch_2[0].killed)
        self.assertFalse(dispatch_cwds_2[0].exists())


if __name__ == "__main__":
    unittest.main()
