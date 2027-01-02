"""On-demand AI quota inspection and ChatGPT / Codex workspace window lookup.

All host queries run only on explicit requests from an authorized control
session, use fixed local binaries and arguments without shell invocation, emit
strictly whitelisted fields, and never inspect credentials, logs, or network
endpoints outside the official local CLIs.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import secrets
import subprocess
import threading
import time
import unicodedata

CODEX_REL_PATH = Path(
    "OpenClawPlanTool",
    "runtime",
    "npm",
    "global",
    "node_modules",
    "@openai",
    "codex",
    "node_modules",
    "@openai",
    "codex-win32-x64",
    "vendor",
    "x86_64-pc-windows-msvc",
    "bin",
    "codex.exe",
)
AGY_REL_PATH = Path("agy", "bin", "agy.exe")
WORKSPACE_APP_URI = r"shell:AppsFolder\OpenAI.Codex_2p2nqsd0c76g0!App"
WORKSPACE_MANUAL_HINT = "已进入 ChatGPT / Codex 窗口，请在原生账号菜单中选择已登录的工作空间"
WORKSPACE_PENDING_HINT = "已请求打开 ChatGPT / Codex，暂未检测到图形窗口，请稍后刷新窗口列表，再由本人在原生账号菜单选择已登录工作空间"
WORKSPACE_UNAVAILABLE_HINT = "暂无法打开 ChatGPT / Codex，请确认电脑已安装该应用"

WORKSPACE_EXECUTABLES = frozenset(("chatgpt.exe", "codex.exe"))
WORKSPACE_NAMES = frozenset(("chatgpt", "codex"))
WORKSPACE_TITLE_PREFIXES = ("chatgpt ", "chatgpt-", "chatgpt -", "codex ", "codex-", "codex -")

PROVIDER_TIMEOUT = 15.0
CACHE_TTL = 30.0
FAIL_CACHE_TTL = 5.0
MAX_STDOUT_BYTES = 262144
MAX_STDOUT_LINES = 256
WORKSPACE_POLL_TIMEOUT = 6.0
WORKSPACE_POLL_INTERVAL = 0.4


def _utc_iso(timestamp):
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean_text(value, limit=64):
    if type(value) is not str:
        return ""
    cleaned = "".join(ch for ch in value[: limit * 3] if unicodedata.category(ch)[0] != "C")
    return " ".join(cleaned.split())[:limit].strip()


def _finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _normalize_timestamp(value):
    number = _finite_number(value)
    if number is not None:
        if number <= 0:
            return None
        if number > 1e11:
            number /= 1000.0
        if number < 946684800 or number > 4102444800:
            return None
        try:
            return _utc_iso(number)
        except (OSError, OverflowError, ValueError):
            return None
    if type(value) is str:
        text = value.strip()
        if not text or len(text) > 64:
            return None
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        else:
            parsed = parsed.astimezone(timezone.utc)
        return parsed.strftime("%Y-%m-%dT%H:%M:%SZ")
    return None


def format_window_duration(mins):
    """Build a human-readable Chinese window name from actual windowDurationMins."""
    number = _finite_number(mins)
    if number is None or number <= 0 or number > 5256000:
        return "当前周期", None
    total = int(round(number))
    if total <= 0:
        return "当前周期", None
    if total % 10080 == 0:
        return f"{total // 10080} 周", total
    if total % 1440 == 0:
        return f"{total // 1440} 天", total
    if total % 60 == 0:
        hours = total // 60
        if hours > 24 and hours % 24 != 0:
            return f"{hours // 24} 天 {hours % 24} 小时", total
        return f"{hours} 小时", total
    if total < 60:
        return f"{total} 分钟", total
    hours, rem = divmod(total, 60)
    return f"{hours} 小时 {rem} 分钟", total


def _hidden_popen_kwargs():
    kwargs = {}
    create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if create_no_window:
        kwargs["creationflags"] = create_no_window
    startup_cls = getattr(subprocess, "STARTUPINFO", None)
    use_show = getattr(subprocess, "STARTF_USESHOWWINDOW", 0)
    if startup_cls is not None and use_show:
        info = startup_cls()
        info.dwFlags |= use_show
        info.wShowWindow = 0
        kwargs["startupinfo"] = info
    return kwargs


def _localappdata_binary(rel_path, env=None):
    source = os.environ if env is None else env
    base = source.get("LOCALAPPDATA")
    if not isinstance(base, str) or not base.strip():
        return None
    candidate = Path(base) / rel_path
    try:
        if not candidate.is_file():
            return None
    except OSError:
        return None
    return candidate


def _kill_process(proc):
    try:
        if proc.poll() is None:
            proc.kill()
    except OSError:
        pass


def _unavailable_provider(provider_id, name, sampled_at):
    return {
        "id": provider_id,
        "name": name,
        "status": "unavailable",
        "message": "暂不可用",
        "sampledAt": sampled_at,
        "groups": [],
    }


def _extract_codex_window(raw):
    if not isinstance(raw, dict):
        return None
    used = _finite_number(raw.get("usedPercent"))
    if used is None:
        used = _finite_number(raw.get("used_percent"))
    if used is None:
        return None
    remaining = round(max(0.0, min(100.0, 100.0 - used)), 1)
    duration = raw.get("windowDurationMins")
    if duration is None:
        duration = raw.get("window_duration_mins")
    label, window_mins = format_window_duration(duration)
    reset_raw = raw.get("resetsAt")
    if reset_raw is None:
        reset_raw = raw.get("resets_at")
    item = {
        "label": label,
        "remainingPercent": remaining,
        "resetAt": _normalize_timestamp(reset_raw),
    }
    if window_mins is not None:
        item["windowMins"] = window_mins
    return item


def parse_codex_rate_limits(result):
    """Extract strictly whitelisted Codex rate-limit windows."""
    if not isinstance(result, dict):
        return []
    snapshot = result.get("rateLimits")
    if not isinstance(snapshot, dict):
        snapshot = result.get("rate_limits")
    if not isinstance(snapshot, dict):
        by_id = result.get("rateLimitsByLimitId")
        if not isinstance(by_id, dict):
            by_id = result.get("rate_limits_by_limit_id")
        if isinstance(by_id, dict):
            candidate = by_id.get("codex")
            if isinstance(candidate, dict):
                snapshot = candidate
            else:
                snapshot = next((val for val in by_id.values() if isinstance(val, dict)), None)
    if not isinstance(snapshot, dict):
        return []
    windows = []
    for slot in ("primary", "secondary"):
        window = _extract_codex_window(snapshot.get(slot))
        if window is not None:
            windows.append(window)
    if not windows:
        return []
    return [{"name": "", "windows": windows}]


def codex_summary(result):
    """Only public plan labels and a finite balance, never the account record."""
    record = result.get("rateLimits") or result.get("rate_limits") or {}
    if not isinstance(record, dict):
        return {}
    fields = {}
    kind = record.get("planType", record.get("plan_type"))
    if isinstance(kind, str):
        plan = {"pro": "Pro", "prolite": "Pro", "plus": "Plus", "free": "Free",
                "team": "Team", "go": "Go", "business": "Business", "edu": "Edu",
                "enterprise": "Enterprise"}.get(kind.casefold().replace("_", ""))
        if plan:
            fields["planLabel"] = plan
    credits = record.get("credits")
    if isinstance(credits, dict) and not credits.get("unlimited"):
        raw = credits.get("balance")
        if isinstance(raw, str) and re.fullmatch(r"[0-9]{1,14}(?:\.[0-9]{1,9})?", raw):
            raw = float(raw)
        if type(raw) in (int, float) and 0 <= raw < 10**14:
            fields["creditBalance"] = raw
    return fields


def parse_antigravity_usage(payload):
    """Extract strictly whitelisted Antigravity groups and bucket windows."""
    if not isinstance(payload, dict):
        return []
    command = payload.get("command")
    if not isinstance(command, dict) or command.get("ok") is False:
        return []
    data = command.get("data")
    if not isinstance(data, dict):
        return []
    raw_groups = data.get("groups")
    if not isinstance(raw_groups, list):
        return []
    groups = []
    for raw_group in raw_groups[:32]:
        if not isinstance(raw_group, dict):
            continue
        group_name = _clean_text(raw_group.get("name"), 64)
        raw_buckets = raw_group.get("buckets")
        if not isinstance(raw_buckets, list):
            continue
        windows = []
        for raw_bucket in raw_buckets[:32]:
            if not isinstance(raw_bucket, dict):
                continue
            fraction = _finite_number(raw_bucket.get("remaining_fraction"))
            if fraction is None:
                continue
            remaining = round(max(0.0, min(1.0, fraction)) * 100.0, 1)
            bucket_name = _clean_text(raw_bucket.get("name"), 64) or "当前周期"
            windows.append({
                "label": bucket_name,
                "remainingPercent": remaining,
                "resetAt": _normalize_timestamp(raw_bucket.get("reset_time")),
            })
        if windows:
            groups.append({"name": group_name, "windows": windows})
    return groups


def _send_jsonrpc(stdin, message):
    encoded = (json.dumps(message, separators=(",", ":")) + "\n").encode("utf-8")
    stdin.write(encoded)
    stdin.flush()


def _read_jsonrpc_response(stdout, expected_id, timed_out):
    total_bytes = 0
    for _ in range(MAX_STDOUT_LINES):
        if timed_out.is_set():
            return None
        line = stdout.readline(MAX_STDOUT_BYTES)
        if not line:
            return None
        if isinstance(line, str):
            raw_len = len(line.encode("utf-8", errors="replace"))
            text = line.strip()
        else:
            raw_len = len(line)
            text = line.decode("utf-8", errors="replace").strip()
        total_bytes += raw_len
        if total_bytes > MAX_STDOUT_BYTES:
            return None
        if not text:
            continue
        try:
            obj = json.loads(text)
        except ValueError:
            continue
        if isinstance(obj, dict) and obj.get("id") == expected_id:
            return obj
    return None


def _read_bounded(stream, limit, timed_out):
    chunks = []
    total = 0
    while not timed_out.is_set():
        chunk = stream.read(min(16384, limit - total + 1))
        if not chunk:
            break
        if isinstance(chunk, str):
            chunk = chunk.encode("utf-8", errors="replace")
        total += len(chunk)
        if total > limit:
            return None
        chunks.append(chunk)
    if timed_out.is_set():
        return None
    return b"".join(chunks)


def query_codex(*, env=None, popen=subprocess.Popen, timeout=PROVIDER_TIMEOUT, now_fn=time.time):
    """Read Codex quota via official app-server stdio account/rateLimits/read."""
    sampled_at = _utc_iso(now_fn())
    exe = _localappdata_binary(CODEX_REL_PATH, env=env)
    if exe is None:
        return _unavailable_provider("codex", "Codex", sampled_at)
    proc = None
    timed_out = threading.Event()
    timer = None
    try:
        proc = popen(
            [str(exe), "app-server"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            shell=False,
            **_hidden_popen_kwargs(),
        )

        def on_timeout():
            timed_out.set()
            _kill_process(proc)

        timer = threading.Timer(timeout, on_timeout)
        timer.daemon = True
        timer.start()

        _send_jsonrpc(proc.stdin, {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"clientInfo": {"name": "diannow-pro", "title": "Diannow Pro", "version": "121"}},
        })
        init_reply = _read_jsonrpc_response(proc.stdout, 1, timed_out)
        if not init_reply or init_reply.get("error") is not None or timed_out.is_set():
            return _unavailable_provider("codex", "Codex", sampled_at)

        _send_jsonrpc(proc.stdin, {
            "jsonrpc": "2.0",
            "method": "initialized",
        })
        _send_jsonrpc(proc.stdin, {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "account/rateLimits/read",
        })
        rate_reply = _read_jsonrpc_response(proc.stdout, 2, timed_out)
        if not rate_reply or rate_reply.get("error") is not None or timed_out.is_set():
            return _unavailable_provider("codex", "Codex", sampled_at)

        groups = parse_codex_rate_limits(rate_reply.get("result"))
        if not groups:
            return _unavailable_provider("codex", "Codex", sampled_at)
        return {
            "id": "codex",
            "name": "Codex",
            **codex_summary(rate_reply["result"]),
            "status": "ok",
            "message": "",
            "sampledAt": _utc_iso(now_fn()),
            "groups": groups,
        }
    except Exception:
        return _unavailable_provider("codex", "Codex", sampled_at)
    finally:
        if timer is not None:
            timer.cancel()
        if proc is not None:
            for stream in (getattr(proc, "stdin", None), getattr(proc, "stdout", None)):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
            _kill_process(proc)
            try:
                proc.wait(timeout=1.0)
            except Exception:
                pass


def query_antigravity(*, env=None, popen=subprocess.Popen, timeout=PROVIDER_TIMEOUT, now_fn=time.time):
    """Read Antigravity quota via agy.exe usage --json."""
    sampled_at = _utc_iso(now_fn())
    exe = _localappdata_binary(AGY_REL_PATH, env=env)
    if exe is None:
        return _unavailable_provider("antigravity", "Antigravity", sampled_at)
    proc = None
    timed_out = threading.Event()
    timer = None
    try:
        proc = popen(
            [str(exe), "usage", "--json"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            shell=False,
            **_hidden_popen_kwargs(),
        )

        def on_timeout():
            timed_out.set()
            _kill_process(proc)

        timer = threading.Timer(timeout, on_timeout)
        timer.daemon = True
        timer.start()

        raw = _read_bounded(proc.stdout, MAX_STDOUT_BYTES, timed_out)
        if raw is None or timed_out.is_set():
            return _unavailable_provider("antigravity", "Antigravity", sampled_at)
        rc = proc.wait(timeout=1.0)
        if rc != 0 or timed_out.is_set():
            return _unavailable_provider("antigravity", "Antigravity", sampled_at)
        text = raw.decode("utf-8-sig", errors="strict").strip()
        if not text:
            return _unavailable_provider("antigravity", "Antigravity", sampled_at)
        groups = parse_antigravity_usage(json.loads(text))
        if not groups:
            return _unavailable_provider("antigravity", "Antigravity", sampled_at)
        return {
            "id": "antigravity",
            "name": "Antigravity",
            "status": "ok",
            "message": "",
            "sampledAt": _utc_iso(now_fn()),
            "groups": groups,
        }
    except Exception:
        return _unavailable_provider("antigravity", "Antigravity", sampled_at)
    finally:
        if timer is not None:
            timer.cancel()
        if proc is not None:
            stdout = getattr(proc, "stdout", None)
            if stdout is not None:
                try:
                    stdout.close()
                except OSError:
                    pass
            _kill_process(proc)
            try:
                proc.wait(timeout=1.0)
            except Exception:
                pass


class UsageService:
    """Timeout-isolated, cache-backed, singleflight-coalesced quota reader."""

    def __init__(
        self,
        *,
        codex_fn=query_codex,
        agy_fn=query_antigravity,
        cache_ttl=CACHE_TTL,
        fail_cache_ttl=FAIL_CACHE_TTL,
        provider_timeout=PROVIDER_TIMEOUT,
        monotonic_fn=time.monotonic,
        now_fn=time.time,
    ):
        self.codex_fn = codex_fn
        self.agy_fn = agy_fn
        self.cache_ttl = cache_ttl
        self.fail_cache_ttl = fail_cache_ttl
        self.provider_timeout = provider_timeout
        self.monotonic_fn = monotonic_fn
        self.now_fn = now_fn
        self._cached = None
        self._cached_at = -1e9
        self._cached_ttl = 0.0
        self._inflight = None
        self._inflight_loop = None

    async def _run_provider(self, provider_id, name, fn):
        try:
            result = await asyncio.wait_for(
                asyncio.to_thread(fn, timeout=self.provider_timeout),
                timeout=self.provider_timeout + 1.0,
            )
            if isinstance(result, dict) and result.get("id") == provider_id:
                return result
        except Exception:
            pass
        return _unavailable_provider(provider_id, name, _utc_iso(self.now_fn()))

    async def _fetch(self):
        codex, agy = await asyncio.gather(
            self._run_provider("codex", "Codex", self.codex_fn),
            self._run_provider("antigravity", "Antigravity", self.agy_fn),
        )
        snapshot = {
            "sampledAt": _utc_iso(self.now_fn()),
            "cached": False,
            "providers": [codex, agy],
        }
        any_ok = any(item.get("status") == "ok" for item in snapshot["providers"])
        self._cached = snapshot
        self._cached_at = self.monotonic_fn()
        self._cached_ttl = self.cache_ttl if any_ok else self.fail_cache_ttl
        return snapshot

    @staticmethod
    def _clone(snapshot, *, cached):
        return {
            "sampledAt": snapshot["sampledAt"],
            "cached": cached,
            "providers": [
                {
                    "id": provider["id"],
                    "name": provider["name"],
                    "status": provider["status"],
                    "message": provider["message"],
                    "sampledAt": provider["sampledAt"],
                    **{k: provider[k] for k in ("planLabel", "creditBalance")
                       if provider["id"] == "codex" and k in provider},
                    "groups": [
                        {
                            "name": group["name"],
                            "windows": [dict(window) for window in group["windows"]],
                        }
                        for group in provider["groups"]
                    ],
                }
                for provider in snapshot["providers"]
            ],
        }

    async def read(self, *, refresh=False):
        now = self.monotonic_fn()
        if not refresh and self._cached is not None and (now - self._cached_at) < self._cached_ttl:
            return self._clone(self._cached, cached=True)
        loop = asyncio.get_running_loop()
        task = self._inflight
        if task is None or task.done() or self._inflight_loop is not loop:
            task = asyncio.create_task(self._fetch())
            self._inflight = task
            self._inflight_loop = loop

            def _clear(done_task):
                if self._inflight is done_task:
                    self._inflight = None
                    self._inflight_loop = None

            task.add_done_callback(_clear)
        snapshot = await asyncio.shield(task)
        return self._clone(snapshot, cached=False)


def _load_windows_module():
    from . import windows as win
    return win


def _is_workspace_window(app, process_path_fn=None):
    try:
        if not app.available():
            return False
    except Exception:
        return False
    name = (getattr(app, "name", "") or "").strip().casefold()
    if name in WORKSPACE_NAMES:
        return True
    if process_path_fn is not None:
        try:
            exe = Path(process_path_fn(app.owner)).name.casefold()
        except Exception:
            exe = ""
        if exe in WORKSPACE_EXECUTABLES:
            return True
    if name == "applicationframehost":
        title = (getattr(app, "title", "") or "").strip().casefold()
        if title in WORKSPACE_NAMES or title.startswith(WORKSPACE_TITLE_PREFIXES):
            return True
    return False


def find_workspace_window(items, *, process_path_fn=None, minimized_fn=None):
    """Select an existing real ChatGPT.exe or Codex graphical window."""
    matches = [app for app in items if _is_workspace_window(app, process_path_fn=process_path_fn)]
    if not matches:
        return None

    def rank(app):
        if minimized_fn is None:
            return 0
        try:
            return 1 if minimized_fn(app.hwnd) else 0
        except Exception:
            return 0

    matches.sort(key=rank)
    return matches[0]


async def open_workspace(
    session,
    *,
    windows_fn=None,
    process_path_fn=None,
    minimized_fn=None,
    launch_fn=None,
    poll_timeout=WORKSPACE_POLL_TIMEOUT,
    poll_interval=WORKSPACE_POLL_INTERVAL,
    monotonic_fn=time.monotonic,
    sleep_fn=asyncio.sleep,
):
    """Find an existing ChatGPT/Codex window or launch via fixed registered ID."""
    if not session.control():
        raise PermissionError()

    if windows_fn is None or process_path_fn is None or minimized_fn is None:
        win = _load_windows_module()
        if windows_fn is None:
            windows_fn = win.windows
        if process_path_fn is None:
            process_path_fn = win.process_path
        if minimized_fn is None:
            minimized_fn = win.minimized

    def _scan():
        return find_workspace_window(
            windows_fn(),
            process_path_fn=process_path_fn,
            minimized_fn=minimized_fn,
        )

    found = await asyncio.to_thread(_scan)
    launched = False
    if found is None:
        if not session.control():
            raise PermissionError()
        launcher = (lambda uri: os.startfile(uri)) if launch_fn is None else launch_fn
        try:
            await asyncio.to_thread(launcher, WORKSPACE_APP_URI)
            launched = True
        except Exception:
            return {
                "status": "unavailable",
                "launched": False,
                "message": WORKSPACE_UNAVAILABLE_HINT,
                "hint": WORKSPACE_MANUAL_HINT,
            }
        deadline = monotonic_fn() + poll_timeout
        while monotonic_fn() < deadline:
            await sleep_fn(poll_interval)
            if not session.control():
                raise PermissionError()
            found = await asyncio.to_thread(_scan)
            if found is not None:
                break

    if not session.control():
        raise PermissionError()

    if found is None:
        return {
            "status": "pending",
            "launched": launched,
            "message": WORKSPACE_PENDING_HINT,
            "hint": WORKSPACE_MANUAL_HINT,
        }

    ref = secrets.token_hex(10)
    choices = getattr(session, "window_choices", None)
    if not isinstance(choices, dict):
        choices = session.window_choices = {}
    while len(choices) >= 120:
        choices.pop(next(iter(choices)))
    choices[ref] = found
    try:
        is_min = bool(minimized_fn(found.hwnd))
    except Exception:
        is_min = False
    title = _clean_text(getattr(found, "title", ""), 170) or _clean_text(getattr(found, "name", ""), 64) or "ChatGPT / Codex"
    return {
        "status": "found",
        "launched": launched,
        "ref": ref,
        "title": title,
        "app": _clean_text(getattr(found, "name", ""), 64),
        "minimized": is_min,
        "hint": WORKSPACE_MANUAL_HINT,
    }


_DEFAULT_SERVICE = UsageService()


def _service_for(session):
    host = getattr(session, "host", None)
    if host is not None:
        service = getattr(host, "ai_usage", None)
        if service is None:
            service = UsageService()
            try:
                host.ai_usage = service
            except Exception:
                return _DEFAULT_SERVICE
        return service
    return _DEFAULT_SERVICE


async def dispatch(session, req):
    """Handle authorized control-session AI quota and workspace RPCs."""
    if not session.control():
        raise PermissionError()
    if not isinstance(req, dict):
        raise ValueError("请求参数不正确")
    op = req.get("op")
    if op == "aiUsage":
        refresh = req.get("refresh") is True
        result = await _service_for(session).read(refresh=refresh)
        if not session.control():
            raise PermissionError()
        return result
    if op == "aiWorkspace":
        return await open_workspace(session)
    raise ValueError("不支持的操作")
