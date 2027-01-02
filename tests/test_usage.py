"""Offline mock tests for AI quota reading and ChatGPT / Codex workspace entry.

No live CLIs, no personal files, no real window launches, and no network I/O.
"""
from __future__ import annotations

import ast
import asyncio
import io
import json
from pathlib import Path
import queue
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace as NS
import unittest
from unittest import mock

from engine import usage

ROOT = Path(__file__).resolve().parents[1]


class _FakeCodexStdin:
    def __init__(self, on_message):
        self._buf = bytearray()
        self._on_message = on_message
        self.closed = False
        self.sent = []

    def write(self, data):
        if self.closed:
            raise BrokenPipeError()
        self._buf.extend(data)
        while b"\n" in self._buf:
            raw, _, rest = self._buf.partition(b"\n")
            self._buf = bytearray(rest)
            msg = json.loads(raw.decode("utf-8"))
            self.sent.append(msg)
            self._on_message(msg)
        return len(data)

    def flush(self):
        pass

    def close(self):
        self.closed = True


class _FakeCodexStdout:
    def __init__(self, replies, stop_event):
        self._replies = replies
        self._stop = stop_event
        self.closed = False

    def readline(self, limit=-1):
        while not self.closed:
            if self._stop.is_set() and self._replies.empty():
                return b""
            try:
                item = self._replies.get(timeout=0.01)
            except queue.Empty:
                continue
            if item is None:
                return b""
            return item[:limit] if limit and limit > 0 else item
        return b""

    def close(self):
        self.closed = True
        self._stop.set()


class _FakeCodexProcess:
    def __init__(self, handler, *, hang=False):
        self._replies = queue.Queue()
        self._stop = threading.Event()
        self._handler = handler
        self._hang = hang
        self.killed = False
        self.returncode = None
        self.stdin = _FakeCodexStdin(self._dispatch)
        self.stdout = _FakeCodexStdout(self._replies, self._stop)

    def _dispatch(self, msg):
        if self._hang:
            return
        for line in self._handler(msg):
            if isinstance(line, dict):
                self._replies.put((json.dumps(line) + "\n").encode("utf-8"))
            elif isinstance(line, str):
                self._replies.put(line.encode("utf-8"))
            else:
                self._replies.put(line)

    def poll(self):
        return self.returncode

    def kill(self):
        self.killed = True
        self.returncode = -9
        self._stop.set()
        self._replies.put(None)

    def wait(self, timeout=None):
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


class _FakeAgyStdout:
    def __init__(self, data, *, hang=False, stop_event=None):
        self._stream = io.BytesIO(data)
        self._hang = hang
        self._stop = stop_event or threading.Event()
        self.closed = False

    def read(self, size=-1):
        if self.closed:
            return b""
        if self._hang:
            self._stop.wait(timeout=5.0)
            return b""
        return self._stream.read(size)

    def close(self):
        self.closed = True
        self._stop.set()


class _FakeAgyProcess:
    def __init__(self, data=b"", *, returncode=0, hang=False):
        self._stop = threading.Event()
        self.killed = False
        self.returncode = None if hang else returncode
        self._final_rc = returncode
        self.stdout = _FakeAgyStdout(data, hang=hang, stop_event=self._stop)

    def poll(self):
        return self.returncode

    def kill(self):
        self.killed = True
        self.returncode = -9
        self._stop.set()

    def wait(self, timeout=None):
        if self.returncode is None:
            self.returncode = self._final_rc
        return self.returncode


class _FakeApp:
    def __init__(self, hwnd, owner, name, title, kind="Chrome_WidgetWin_1", *, alive=True):
        self.hwnd = hwnd
        self.owner = owner
        self.name = name
        self.title = title
        self.kind = kind
        self._alive = alive

    def available(self):
        return self._alive


def _make_fake_binaries(root_dir):
    codex_exe = Path(root_dir) / usage.CODEX_REL_PATH
    codex_exe.parent.mkdir(parents=True, exist_ok=True)
    codex_exe.write_bytes(b"")
    agy_exe = Path(root_dir) / usage.AGY_REL_PATH
    agy_exe.parent.mkdir(parents=True, exist_ok=True)
    agy_exe.write_bytes(b"")
    return codex_exe, agy_exe


class UsageParsersAndQueriesTest(unittest.TestCase):
    def test_codex_app_server_dual_windows_and_whitelist(self):
        with tempfile.TemporaryDirectory() as tmp:
            codex_exe, _ = _make_fake_binaries(tmp)
            captured = {}

            def handler(msg):
                method = msg.get("method")
                if method == "initialize":
                    return [
                        "startup log line to skip\n",
                        {"jsonrpc": "2.0", "method": "account/rateLimits/updated", "params": {}},
                        {"jsonrpc": "2.0", "id": 1, "result": {"userAgent": "codex-test"}},
                    ]
                if method == "account/rateLimits/read":
                    return [{
                        "jsonrpc": "2.0",
                        "id": 2,
                        "result": {
                            "rateLimits": {
                                "limitId": "codex",
                                "planType": "secret-plan",
                                "credits": {"balance": "999"},
                                "email": "private@example.invalid",
                                "primary": {
                                    "usedPercent": 24.5,
                                    "windowDurationMins": 300,
                                    "resetsAt": 1798905600,
                                    "accountId": "acct_secret",
                                },
                                "secondary": {
                                    "usedPercent": 12,
                                    "windowDurationMins": 10080,
                                    "resetsAt": 1799424000,
                                    "token": "sk-secret",
                                },
                            }
                        },
                    }]
                return []

            proc = _FakeCodexProcess(handler)

            def fake_popen(cmd, **kwargs):
                captured["cmd"] = cmd
                captured["kwargs"] = kwargs
                return proc

            result = usage.query_codex(
                env={"LOCALAPPDATA": tmp},
                popen=fake_popen,
                timeout=2.0,
                now_fn=lambda: 1798896000,
            )

        self.assertEqual(captured["cmd"], [str(codex_exe), "app-server"])
        self.assertIs(captured["kwargs"]["shell"], False)
        self.assertEqual(captured["kwargs"]["stderr"], subprocess.DEVNULL)
        if hasattr(subprocess, "CREATE_NO_WINDOW"):
            self.assertEqual(captured["kwargs"]["creationflags"], subprocess.CREATE_NO_WINDOW)
        self.assertEqual(
            [m.get("method") for m in proc.stdin.sent],
            ["initialize", "initialized", "account/rateLimits/read"],
        )
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["id"], "codex")
        windows = result["groups"][0]["windows"]
        self.assertEqual(len(windows), 2)
        self.assertEqual(windows[0]["label"], "5 小时")
        self.assertEqual(windows[0]["windowMins"], 300)
        self.assertEqual(windows[0]["remainingPercent"], 75.5)
        self.assertEqual(windows[1]["label"], "1 周")
        self.assertEqual(windows[1]["windowMins"], 10080)
        self.assertEqual(windows[1]["remainingPercent"], 88.0)
        serialized = json.dumps(result, ensure_ascii=False)
        for forbidden in ("secret-plan", "private@example.invalid", "acct_secret", "sk-secret", "credits"):
            self.assertNotIn(forbidden, serialized)

    def test_codex_weekly_only_window_named_from_duration(self):
        groups = usage.parse_codex_rate_limits({
            "rateLimits": {
                "primary": {
                    "usedPercent": 40,
                    "windowDurationMins": 10080,
                    "resetsAt": 1799424000,
                },
                "secondary": None,
            }
        })
        self.assertEqual(len(groups), 1)
        windows = groups[0]["windows"]
        self.assertEqual(len(windows), 1)
        self.assertEqual(windows[0]["label"], "1 周")
        self.assertEqual(windows[0]["windowMins"], 10080)
        self.assertEqual(windows[0]["remainingPercent"], 60.0)

    def test_antigravity_cli_json_and_whitelist(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, agy_exe = _make_fake_binaries(tmp)
            captured = {}
            payload = {
                "command": {
                    "ok": True,
                    "account": "secret@example.invalid",
                    "data": {
                        "email": "hidden@example.invalid",
                        "api_key": "ag-secret",
                        "groups": [
                            {
                                "name": "Gemini Pro",
                                "secret_field": "drop-me",
                                "buckets": [
                                    {
                                        "name": "5h Window",
                                        "remaining_fraction": 0.625,
                                        "reset_time": "2027-01-03T06:00:00Z",
                                        "token": "leak-me",
                                    },
                                    {
                                        "name": "Weekly",
                                        "remaining_fraction": 1.2,
                                        "reset_time": "2027-01-09T00:00:00+00:00",
                                    },
                                ],
                            },
                            {
                                "name": "Flash",
                                "buckets": [
                                    {
                                        "name": "Daily",
                                        "remaining_fraction": -0.2,
                                        "reset_time": None,
                                    }
                                ],
                            },
                        ],
                    },
                }
            }
            raw = json.dumps(payload).encode("utf-8")

            def fake_popen(cmd, **kwargs):
                captured["cmd"] = cmd
                captured["kwargs"] = kwargs
                return _FakeAgyProcess(raw, returncode=0)

            result = usage.query_antigravity(
                env={"LOCALAPPDATA": tmp},
                popen=fake_popen,
                timeout=2.0,
                now_fn=lambda: 1798896000,
            )

        self.assertEqual(captured["cmd"], [str(agy_exe), "usage", "--json"])
        self.assertIs(captured["kwargs"]["shell"], False)
        self.assertEqual(captured["kwargs"]["stdin"], subprocess.DEVNULL)
        self.assertEqual(captured["kwargs"]["stderr"], subprocess.DEVNULL)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(len(result["groups"]), 2)
        self.assertEqual(result["groups"][0]["name"], "Gemini Pro")
        self.assertEqual(result["groups"][0]["windows"][0]["label"], "5h Window")
        self.assertEqual(result["groups"][0]["windows"][0]["remainingPercent"], 62.5)
        self.assertEqual(result["groups"][0]["windows"][0]["resetAt"], "2027-01-03T06:00:00Z")
        self.assertEqual(result["groups"][0]["windows"][1]["remainingPercent"], 100.0)
        self.assertEqual(result["groups"][1]["windows"][0]["remainingPercent"], 0.0)
        serialized = json.dumps(result, ensure_ascii=False)
        for forbidden in ("secret@example.invalid", "hidden@example.invalid", "ag-secret", "drop-me", "leak-me"):
            self.assertNotIn(forbidden, serialized)

    def test_missing_binaries_return_unavailable_without_path_leak(self):
        with tempfile.TemporaryDirectory() as tmp:
            codex = usage.query_codex(env={"LOCALAPPDATA": tmp})
            agy = usage.query_antigravity(env={"LOCALAPPDATA": tmp})
        for item in (codex, agy):
            self.assertEqual(item["status"], "unavailable")
            self.assertEqual(item["message"], "暂不可用")
            self.assertEqual(item["groups"], [])
            self.assertNotIn(tmp, json.dumps(item, ensure_ascii=False))

    def test_timeout_kills_hanging_codex_and_isolates_antigravity(self):
        with tempfile.TemporaryDirectory() as tmp:
            _make_fake_binaries(tmp)
            hanging_codex = _FakeCodexProcess(lambda _msg: [], hang=True)
            agy_payload = json.dumps({
                "command": {
                    "data": {
                        "groups": [{
                            "name": "Gemini",
                            "buckets": [{"name": "5h", "remaining_fraction": 0.9, "reset_time": "2027-01-03T01:00:00Z"}],
                        }]
                    }
                }
            }).encode("utf-8")

            service = usage.UsageService(
                codex_fn=lambda timeout=0.1: usage.query_codex(
                    env={"LOCALAPPDATA": tmp},
                    popen=lambda *_a, **_kw: hanging_codex,
                    timeout=timeout,
                ),
                agy_fn=lambda timeout=0.1: usage.query_antigravity(
                    env={"LOCALAPPDATA": tmp},
                    popen=lambda *_a, **_kw: _FakeAgyProcess(agy_payload),
                    timeout=timeout,
                ),
                provider_timeout=0.06,
            )

            started = time.monotonic()
            snapshot = asyncio.run(service.read(refresh=True))
            elapsed = time.monotonic() - started

        self.assertLess(elapsed, 1.5)
        self.assertTrue(hanging_codex.killed)
        by_id = {p["id"]: p for p in snapshot["providers"]}
        self.assertEqual(by_id["codex"]["status"], "unavailable")
        self.assertEqual(by_id["codex"]["message"], "暂不可用")
        self.assertEqual(by_id["antigravity"]["status"], "ok")
        self.assertEqual(by_id["antigravity"]["groups"][0]["windows"][0]["remainingPercent"], 90.0)


class UsageCacheAndCoalescingTest(unittest.TestCase):
    def test_cache_coalescing_and_manual_refresh(self):
        clock = [100.0]
        calls = {"codex": 0, "agy": 0}
        gate = threading.Event()
        entered = threading.Event()

        def codex_fn(timeout=1.0):
            calls["codex"] += 1
            entered.set()
            gate.wait(timeout=1.0)
            return {
                "id": "codex",
                "name": "Codex",
                "status": "ok",
                "message": "",
                "sampledAt": "2027-01-02T13:00:00Z",
                "groups": [{"name": "", "windows": [{"label": "5 小时", "remainingPercent": 80.0, "resetAt": None}]}],
            }

        def agy_fn(timeout=1.0):
            calls["agy"] += 1
            return {
                "id": "antigravity",
                "name": "Antigravity",
                "status": "ok",
                "message": "",
                "sampledAt": "2027-01-02T13:00:00Z",
                "groups": [{"name": "Pro", "windows": [{"label": "5h", "remainingPercent": 70.0, "resetAt": None}]}],
            }

        service = usage.UsageService(
            codex_fn=codex_fn,
            agy_fn=agy_fn,
            cache_ttl=30.0,
            monotonic_fn=lambda: clock[0],
        )

        async def scenario():
            t1 = asyncio.create_task(service.read(refresh=False))
            await asyncio.to_thread(entered.wait, 1.0)
            t2 = asyncio.create_task(service.read(refresh=False))
            gate.set()
            first, second = await asyncio.gather(t1, t2)
            self.assertFalse(first["cached"])
            self.assertFalse(second["cached"])
            self.assertEqual(calls, {"codex": 1, "agy": 1})

            clock[0] += 10.0
            cached = await service.read(refresh=False)
            self.assertTrue(cached["cached"])
            self.assertEqual(calls, {"codex": 1, "agy": 1})

            refreshed = await service.read(refresh=True)
            self.assertFalse(refreshed["cached"])
            self.assertEqual(calls, {"codex": 2, "agy": 2})

        asyncio.run(scenario())


class WorkspaceSelectionAndAuthTest(unittest.TestCase):
    def _session(self, *, control=True):
        host = NS()
        return NS(
            host=host,
            window_choices={},
            control=lambda: control,
        )

    def test_selects_existing_chatgpt_or_codex_and_ignores_browsers(self):
        browser = _FakeApp(10, 100, "chrome", "ChatGPT - Google Chrome")
        terminal = _FakeApp(11, 101, "WindowsTerminal", "codex")
        min_codex = _FakeApp(12, 102, "Codex", "Codex")
        live_chatgpt = _FakeApp(13, 103, "ChatGPT", "ChatGPT")
        session = self._session(control=True)
        launched = []

        result = asyncio.run(usage.open_workspace(
            session,
            windows_fn=lambda: [browser, terminal, min_codex, live_chatgpt],
            process_path_fn=lambda pid: {
                100: r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                101: r"C:\Windows\System32\WindowsTerminal.exe",
                102: r"C:\Program Files\WindowsApps\OpenAI.Codex\Codex.exe",
                103: r"C:\Program Files\WindowsApps\OpenAI.ChatGPT\ChatGPT.exe",
            }[pid],
            minimized_fn=lambda hwnd: hwnd == 12,
            launch_fn=lambda uri: launched.append(uri),
        ))

        self.assertEqual(launched, [])
        self.assertEqual(result["status"], "found")
        self.assertFalse(result["launched"])
        self.assertIn(result["ref"], session.window_choices)
        self.assertIs(session.window_choices[result["ref"]], live_chatgpt)
        self.assertIn("原生账号菜单", result["hint"])
        self.assertNotIn("已切换", result["hint"])

    def test_launches_only_fixed_registered_uri_and_polls(self):
        session = self._session(control=True)
        launched = []
        scans = [0]
        new_codex = _FakeApp(21, 201, "Codex", "Codex")

        def windows_fn():
            scans[0] += 1
            return [] if scans[0] < 3 else [new_codex]

        async def fast_sleep(_delay):
            await asyncio.sleep(0)

        ticks = iter([0.0, 0.1, 0.2, 0.3, 10.0])
        result = asyncio.run(usage.open_workspace(
            session,
            windows_fn=windows_fn,
            process_path_fn=lambda _pid: r"C:\Program Files\WindowsApps\OpenAI.Codex\Codex.exe",
            minimized_fn=lambda _hwnd: False,
            launch_fn=lambda uri: launched.append(uri),
            poll_timeout=2.0,
            poll_interval=0.01,
            monotonic_fn=lambda: next(ticks, 10.0),
            sleep_fn=fast_sleep,
        ))

        self.assertEqual(launched, [r"shell:AppsFolder\OpenAI.Codex_2p2nqsd0c76g0!App"])
        self.assertEqual(result["status"], "found")
        self.assertTrue(result["launched"])
        self.assertIs(session.window_choices[result["ref"]], new_codex)

    def test_pending_when_window_not_detected_never_fakes_switch(self):
        session = self._session(control=True)
        launched = []
        ticks = iter([0.0, 0.5, 2.5])

        async def fast_sleep(_delay):
            await asyncio.sleep(0)

        result = asyncio.run(usage.open_workspace(
            session,
            windows_fn=lambda: [],
            process_path_fn=lambda _pid: "",
            minimized_fn=lambda _hwnd: False,
            launch_fn=lambda uri: launched.append(uri),
            poll_timeout=1.0,
            poll_interval=0.01,
            monotonic_fn=lambda: next(ticks, 2.5),
            sleep_fn=fast_sleep,
        ))

        self.assertEqual(launched, [usage.WORKSPACE_APP_URI])
        self.assertEqual(result["status"], "pending")
        self.assertTrue(result["launched"])
        self.assertNotIn("ref", result)
        self.assertEqual(session.window_choices, {})
        self.assertIn("原生账号菜单", result["message"])
        self.assertNotIn("已切换", result["message"])

    def test_unauthorized_session_is_rejected_before_running_anything(self):
        session = self._session(control=False)
        for op in ("aiUsage", "aiWorkspace"):
            with self.assertRaises(PermissionError):
                asyncio.run(usage.dispatch(session, {"op": op, "path": r"C:\Windows\System32\calc.exe"}))

    def test_session_command_placement_and_authorization(self):
        source = (ROOT / "engine" / "session.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        session_cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Session")
        cmd_fn = next(node for node in session_cls.body if isinstance(node, ast.AsyncFunctionDef) and node.name == "command")
        lines = source.splitlines()
        control_line = None
        usage_line = None
        monitors_line = None
        for stmt in cmd_fn.body:
            segment = "\n".join(lines[stmt.lineno - 1 : stmt.end_lineno])
            if "not self.control()" in segment and control_line is None:
                control_line = stmt.lineno
            if "aiUsage" in segment and "aiWorkspace" in segment:
                usage_line = stmt.lineno
            if 'op=="monitors"' in segment or "op == 'monitors'" in segment:
                monitors_line = stmt.lineno
        self.assertIsNotNone(control_line)
        self.assertIsNotNone(usage_line)
        self.assertIsNotNone(monitors_line)
        self.assertLess(control_line, usage_line)
        self.assertLess(usage_line, monitors_line)

        try:
            from engine.session import Session
        except Exception:
            return

        denied = self._session(control=False)
        with self.assertRaises(PermissionError):
            asyncio.run(Session.command(denied, {"op": "aiUsage"}))

        allowed = self._session(control=True)
        allowed.host.ai_usage = usage.UsageService(
            codex_fn=lambda timeout=1.0: {
                "id": "codex",
                "name": "Codex",
                "status": "ok",
                "message": "",
                "sampledAt": "2027-01-02T13:00:00Z",
                "groups": [{"name": "", "windows": [{"label": "1 周", "windowMins": 10080, "remainingPercent": 77.0, "resetAt": None}]}],
            },
            agy_fn=lambda timeout=1.0: {
                "id": "antigravity",
                "name": "Antigravity",
                "status": "unavailable",
                "message": "暂不可用",
                "sampledAt": "2027-01-02T13:00:00Z",
                "groups": [],
            },
        )
        reply = asyncio.run(Session.command(allowed, {"op": "aiUsage"}))
        self.assertEqual([p["id"] for p in reply["providers"]], ["codex", "antigravity"])
        self.assertEqual(reply["providers"][0]["groups"][0]["windows"][0]["label"], "1 周")


class StaticWebIntegrationTest(unittest.TestCase):
    def test_plan_and_balance_are_separate_from_limit(self):
        for plan in ("proLite", "pro_lite", "Pro"):
            data = {"rateLimits": {"planType": plan, "credits": {"balance": "0"}}}
            self.assertEqual(usage.codex_summary(data), {"planLabel": "Pro", "creditBalance": 0})
        for balance in (None, False, -1, " ", "secret", float("nan"), float("inf")):
            data = {"rateLimits": {"planType": "unknown", "credits": {"balance": balance}}}
            self.assertEqual(usage.codex_summary(data), {})
        self.assertEqual(usage.codex_summary({"rateLimits": {
            "credits": {"balance": "33", "unlimited": True}
        }}), {})

    def test_client_files_and_assemble_manifest(self):
        assemble_src = (ROOT / "scripts" / "assemble.py").read_text(encoding="utf-8")
        self.assertIn('"usage.js"', assemble_src)

        main_src = (ROOT / "client" / "main.js").read_text(encoding="utf-8")
        self.assertIn("from './usage.js'", main_src)
        self.assertIn("make(left,'usage','AI 额度'", main_src)
        self.assertIn("installUsage(this)", main_src)
        self.assertIn("case 'usage': return openUsage(this)", main_src)

        usage_js = (ROOT / "client" / "usage.js").read_text(encoding="utf-8")
        self.assertNotIn("</script", usage_js.lower())
        self.assertNotIn("<!--", usage_js)
        self.assertNotIn("innerHTML", usage_js)
        self.assertIn("ChatGPT / Codex", usage_js)
        self.assertIn("chatgpt", usage_js.lower())
        self.assertIn("codex", usage_js.lower())
        self.assertIn("原生账号菜单", usage_js)
        self.assertIn("手动刷新", usage_js)
        self.assertIn("pro.aiUsageTheme", usage_js)

        studio_css = (ROOT / "client" / "studio.css").read_text(encoding="utf-8")
        self.assertNotIn("</style", studio_css.lower())
        self.assertIn(".ai-usage", studio_css)
        self.assertIn(".ai-meter-fill", studio_css)
        self.assertIn(".ai-pinned", studio_css)


def _load_session_cls():
    try:
        from engine.session import Session
        return Session
    except (ImportError, OSError, AttributeError):
        pass
    session_path = ROOT / "engine" / "session.py"
    src = session_path.read_text(encoding="utf-8")
    tree = ast.parse(src, filename=str(session_path))
    session_node = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "Session"
    )
    mod = ast.Module(body=[session_node], type_ignores=[])
    ast.fix_missing_locations(mod)

    def _read(data):
        if not isinstance(data, str) or len(data) > 40000:
            raise ValueError()
        obj = json.loads(data, parse_constant=lambda _: None)
        if not isinstance(obj, dict) or not isinstance(obj.get("op"), str):
            raise ValueError()
        return obj

    def _human(exc):
        if isinstance(exc, PermissionError):
            return "当前仅能查看，无法执行此操作"
        if isinstance(exc, (KeyError, TypeError, OverflowError)):
            return "请求参数不正确，请刷新列表"
        if isinstance(exc, TimeoutError):
            return "等待超时，操作未完成"
        if isinstance(exc, (ValueError, RuntimeError)) and any("\u4e00" <= x <= "\u9fff" for x in str(exc)):
            return str(exc)[:105]
        return "操作没有完成，请重试"

    def _deliver(channel, obj):
        if not channel or channel.readyState != "open":
            return False
        try:
            channel.send(json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False))
            return True
        except Exception:
            return False

    ns = {
        "__name__": "engine.session",
        "__package__": "engine",
        "__builtins__": __builtins__,
        "asyncio": asyncio,
        "time": time,
        "human": _human,
        "deliver": _deliver,
        "read": _read,
        "stage": lambda *_a, **_kw: None,
    }
    exec(compile(mod, str(session_path), "exec"), ns)
    return ns["Session"]


class _FakeControlChannel:
    def __init__(self):
        self.readyState = "open"
        self.messages = []

    def send(self, raw):
        self.messages.append(json.loads(raw))


def _make_rpc_session(
    session_cls,
    *,
    service=None,
    epoch=1,
    mode="control",
    parked=False,
    authenticated=True,
    ended=False,
    transport_lost=False,
    pending_park=None,
):
    notes = []
    host = NS(
        guard=NS(epoch=epoch, mode=mode),
        power=NS(parked=parked),
        note=lambda *a, **kw: notes.append((a, kw)),
    )
    if service is not None:
        host.ai_usage = service
    channel = _FakeControlChannel()
    session = object.__new__(session_cls)
    session.host = host
    session.epoch = epoch
    session.authenticated = authenticated
    session.ended = ended
    session.transport_lost = transport_lost
    session.pending_park = pending_park
    session.adopted = True
    session.operation = asyncio.Lock()
    session.control_pending = 0
    session.tasks = set()
    session.channels = {"control": channel}
    session.window_choices = {}
    session.last_notice = 0.0
    session.activity = 0.0
    park_calls = []

    async def _finish_park():
        park_calls.append(session.pending_park)
        session.pending_park = None

    session.finish_park = _finish_park
    return session, channel.messages, notes, park_calls


def _make_slow_usage_service(*, clock=None):
    entered = threading.Event()
    gate = threading.Event()
    calls = {"codex": 0, "agy": 0}
    clock_ref = [100.0] if clock is None else clock

    def codex_fn(timeout=1.0):
        calls["codex"] += 1
        entered.set()
        gate.wait(timeout=2.5)
        return {
            "id": "codex",
            "name": "Codex",
            "status": "ok",
            "message": "",
            "sampledAt": "2027-01-02T13:00:00Z",
            "groups": [{"name": "", "windows": [{"label": "5 小时", "remainingPercent": 82.0, "resetAt": None}]}],
        }

    def agy_fn(timeout=1.0):
        calls["agy"] += 1
        return {
            "id": "antigravity",
            "name": "Antigravity",
            "status": "ok",
            "message": "",
            "sampledAt": "2027-01-02T13:00:00Z",
            "groups": [{"name": "Pro", "windows": [{"label": "5h", "remainingPercent": 64.0, "resetAt": None}]}],
        }

    service = usage.UsageService(
        codex_fn=codex_fn,
        agy_fn=agy_fn,
        cache_ttl=30.0,
        provider_timeout=3.0,
        monotonic_fn=lambda: clock_ref[0],
    )
    return service, entered, gate, calls


def _start_rpc(session, msg, epoch=None):
    session.control_pending += 1
    target_epoch = session.host.guard.epoch if epoch is None else epoch
    return asyncio.create_task(session.rpc(msg, target_epoch))


class SessionRpcUsageIsolationTest(unittest.TestCase):
    def test_timeout_constants_and_single_line_hint(self):
        self.assertEqual(usage.PROVIDER_TIMEOUT, 15.0)
        usage_js = (ROOT / "client" / "usage.js").read_text(encoding="utf-8")
        self.assertIn("owner.call('aiUsage', { refresh: Boolean(refresh) }, 20000)", usage_js)
        self.assertIn("owner.call('aiWorkspace', {}, 12500)", usage_js)
        expected_hint = "const MANUAL_SWITCH_HINT = '打开后请在原生账号菜单里选择已登录工作空间'"
        self.assertIn(expected_hint, usage_js)
        self.assertNotIn("不会自动点击菜单", usage_js)

    def test_slow_ai_usage_does_not_block_ordinary_commands(self):
        session_cls = _load_session_cls()
        service, entered, gate, calls = _make_slow_usage_service()
        session, sent, _notes, _parks = _make_rpc_session(session_cls, service=service)
        command_log = []

        async def fake_command(req):
            command_log.append((req["op"], session.operation.locked()))
            return {"okOp": req["op"]}

        session.command = fake_command

        async def scenario():
            t_usage = _start_rpc(session, {"id": 1, "op": "aiUsage", "refresh": True})
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 2.0))
                self.assertFalse(session.operation.locked())

                t_cmd = _start_rpc(session, {"id": 2, "op": "monitors"})
                await asyncio.wait_for(t_cmd, timeout=1.0)
                self.assertFalse(t_usage.done())
                self.assertEqual(command_log, [("monitors", True)])
                self.assertEqual(sent, [{"id": 2, "ok": True, "data": {"okOp": "monitors"}}])
            finally:
                gate.set()
            await asyncio.wait_for(t_usage, timeout=2.0)

        asyncio.run(scenario())
        self.assertEqual(session.control_pending, 0)
        self.assertEqual(calls, {"codex": 1, "agy": 1})
        by_id = {item["id"]: item for item in sent}
        self.assertTrue(by_id[1]["ok"])
        self.assertEqual([p["id"] for p in by_id[1]["data"]["providers"]], ["codex", "antigravity"])

    def test_ai_workspace_stays_serialized_under_operation_lock(self):
        session_cls = _load_session_cls()
        session, sent, _notes, _parks = _make_rpc_session(session_cls)
        events = []

        async def scenario():
            ws_entered = asyncio.Event()
            ws_gate = asyncio.Event()

            async def fake_open_workspace(sess):
                events.append(("aiWorkspace-start", sess.operation.locked()))
                ws_entered.set()
                await ws_gate.wait()
                events.append(("aiWorkspace-end", sess.operation.locked()))
                return {"status": "pending", "launched": False, "message": "pending", "hint": "hint"}

            orig_command = session_cls.command

            async def wrapped_command(req):
                if req.get("op") == "aiWorkspace":
                    return await orig_command(session, req)
                events.append((req["op"], session.operation.locked()))
                return {"okOp": req["op"]}

            session.command = wrapped_command

            with mock.patch.object(usage, "open_workspace", fake_open_workspace):
                t_ws = _start_rpc(session, {"id": 10, "op": "aiWorkspace"})
                try:
                    await asyncio.wait_for(ws_entered.wait(), timeout=1.0)
                    self.assertTrue(session.operation.locked())

                    t_cmd = _start_rpc(session, {"id": 11, "op": "monitors"})
                    await asyncio.sleep(0.03)
                    self.assertFalse(t_cmd.done())
                    self.assertEqual(events, [("aiWorkspace-start", True)])
                finally:
                    ws_gate.set()
                await asyncio.wait_for(asyncio.gather(t_ws, t_cmd), timeout=2.0)

        asyncio.run(scenario())
        self.assertEqual(session.control_pending, 0)
        self.assertEqual(
            events,
            [("aiWorkspace-start", True), ("aiWorkspace-end", True), ("monitors", True)],
        )
        by_id = {item["id"]: item for item in sent}
        self.assertTrue(by_id[10]["ok"])
        self.assertEqual(by_id[10]["data"]["status"], "pending")
        self.assertEqual(by_id[11], {"id": 11, "ok": True, "data": {"okOp": "monitors"}})

    def test_concurrent_ai_usage_outside_lock_still_coalesces_and_caches(self):
        session_cls = _load_session_cls()
        clock = [100.0]
        service, entered, gate, calls = _make_slow_usage_service(clock=clock)
        session, sent, _notes, _parks = _make_rpc_session(session_cls, service=service)

        async def scenario():
            t1 = _start_rpc(session, {"id": 1, "op": "aiUsage", "refresh": False})
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 2.0))
                t2 = _start_rpc(session, {"id": 2, "op": "aiUsage", "refresh": False})
                await asyncio.sleep(0)
            finally:
                gate.set()
            await asyncio.wait_for(asyncio.gather(t1, t2), timeout=2.0)

            clock[0] += 5.0
            t3 = _start_rpc(session, {"id": 3, "op": "aiUsage", "refresh": False})
            await asyncio.wait_for(t3, timeout=1.0)

        asyncio.run(scenario())
        self.assertEqual(session.control_pending, 0)
        self.assertEqual(calls, {"codex": 1, "agy": 1})
        by_id = {item["id"]: item for item in sent}
        self.assertTrue(by_id[1]["ok"])
        self.assertTrue(by_id[2]["ok"])
        self.assertTrue(by_id[3]["ok"])
        self.assertFalse(by_id[1]["data"]["cached"])
        self.assertFalse(by_id[2]["data"]["cached"])
        self.assertTrue(by_id[3]["data"]["cached"])

    def test_revocation_while_waiting_never_emits_quota_result(self):
        session_cls = _load_session_cls()

        def mutate_view(s):
            s.host.guard.mode = "view"

        def mutate_locked(s):
            s.host.guard.mode = "locked"

        def mutate_epoch_restored(s):
            s.host.guard.epoch = 2
            s.epoch = 2
            s.host.guard.mode = "control"

        def mutate_parked(s):
            s.host.power.parked = True

        def mutate_pending_park(s):
            s.pending_park = 7

        def mutate_ended(s):
            s.ended = True

        def mutate_transport_lost(s):
            s.transport_lost = True

        def mutate_deauth(s):
            s.authenticated = False

        cases = [
            ("view_mode", mutate_view, True),
            ("locked_mode", mutate_locked, True),
            ("epoch_changed_restored_control", mutate_epoch_restored, True),
            ("host_parked", mutate_parked, True),
            ("pending_park", mutate_pending_park, True),
            ("session_ended", mutate_ended, False),
            ("transport_lost", mutate_transport_lost, False),
            ("deauthenticated", mutate_deauth, False),
        ]

        for name, mutate, expect_error_reply in cases:
            with self.subTest(case=name):
                service, entered, gate, _calls = _make_slow_usage_service()
                session, sent, notes, park_calls = _make_rpc_session(session_cls, service=service)
                send_calls = []
                orig_send = session.send

                def tracked_send(payload, _orig=orig_send, _log=send_calls):
                    _log.append(payload)
                    return _orig(payload)

                session.send = tracked_send

                async def scenario():
                    t_usage = _start_rpc(session, {"id": 1, "op": "aiUsage", "refresh": True}, epoch=1)
                    try:
                        self.assertTrue(await asyncio.to_thread(entered.wait, 2.0))
                        mutate(session)
                        if name == "epoch_changed_restored_control":
                            self.assertTrue(session.control())
                    finally:
                        gate.set()
                    await asyncio.wait_for(t_usage, timeout=2.0)

                asyncio.run(scenario())
                self.assertEqual(session.control_pending, 0)
                self.assertEqual(park_calls, [])
                serialized = json.dumps(sent, ensure_ascii=False)
                self.assertNotIn("providers", serialized)
                self.assertNotIn("codex", serialized)
                self.assertNotIn("antigravity", serialized)
                for item in sent:
                    self.assertFalse(item.get("ok"))
                    self.assertNotIn("data", item)
                if expect_error_reply:
                    self.assertEqual(len(sent), 1)
                    self.assertEqual(sent[0]["id"], 1)
                else:
                    self.assertEqual(sent, [])
                    self.assertEqual(send_calls, [])
                    if name in ("session_ended", "transport_lost"):
                        self.assertEqual(notes, [])

    def test_start_guards_block_ai_usage_before_dispatch(self):
        session_cls = _load_session_cls()
        cases = [
            ("epoch_mismatch", {"epoch": 2}, 1, True),
            ("view_mode", {"mode": "view"}, 1, True),
            ("host_parked", {"parked": True}, 1, True),
            ("pending_park", {"pending_park": 3}, 1, True),
            ("session_ended", {"ended": True}, 1, False),
            ("transport_lost", {"transport_lost": True}, 1, False),
            ("unauthenticated", {"authenticated": False}, 1, False),
        ]

        for name, kwargs, rpc_epoch, expect_error_reply in cases:
            with self.subTest(case=name):
                service, _entered, gate, calls = _make_slow_usage_service()
                gate.set()
                session, sent, notes, park_calls = _make_rpc_session(session_cls, service=service, **kwargs)
                send_calls = []
                orig_send = session.send

                def tracked_send(payload, _orig=orig_send, _log=send_calls):
                    _log.append(payload)
                    return _orig(payload)

                session.send = tracked_send

                async def scenario():
                    t_usage = _start_rpc(session, {"id": 9, "op": "aiUsage", "refresh": True}, epoch=rpc_epoch)
                    await asyncio.wait_for(t_usage, timeout=1.0)

                asyncio.run(scenario())
                self.assertEqual(session.control_pending, 0)
                self.assertEqual(calls, {"codex": 0, "agy": 0})
                self.assertEqual(park_calls, [])
                if expect_error_reply:
                    self.assertEqual(len(sent), 1)
                    self.assertFalse(sent[0]["ok"])
                    self.assertNotIn("data", sent[0])
                else:
                    self.assertEqual(sent, [])
                    self.assertEqual(send_calls, [])
                    if name in ("session_ended", "transport_lost"):
                        self.assertEqual(notes, [])

    def test_ai_usage_respects_control_pending_concurrency_limit(self):
        session_cls = _load_session_cls()
        service, entered, gate, calls = _make_slow_usage_service()
        session, sent, _notes, _parks = _make_rpc_session(session_cls, service=service)

        async def scenario():
            try:
                for rid in range(1, 15):
                    session.message(json.dumps({"op": "aiUsage", "id": rid}), "control")
                self.assertEqual(session.control_pending, 14)
                session.message(json.dumps({"op": "aiUsage", "id": 15}), "control")
                self.assertEqual(session.control_pending, 14)
                self.assertEqual(sent, [{"id": 15, "ok": False, "error": "请求过多，请稍等"}])

                pending_tasks = list(session.tasks)
                self.assertEqual(len(pending_tasks), 14)
                self.assertTrue(await asyncio.to_thread(entered.wait, 2.0))
                await asyncio.sleep(0)
                self.assertFalse(session.operation.locked())
            finally:
                gate.set()
            await asyncio.wait_for(asyncio.gather(*pending_tasks), timeout=2.0)

        asyncio.run(scenario())
        self.assertEqual(session.control_pending, 0)
        self.assertEqual(calls, {"codex": 1, "agy": 1})
        self.assertEqual(len(sent), 15)
        by_id = {item["id"]: item for item in sent}
        self.assertFalse(by_id[15]["ok"])
        for rid in range(1, 15):
            self.assertTrue(by_id[rid]["ok"])
            self.assertEqual([p["id"] for p in by_id[rid]["data"]["providers"]], ["codex", "antigravity"])


if __name__ == "__main__":
    unittest.main()
