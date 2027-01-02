"""One-shot, read-only local diagnostic advisor for verified Diannow Pro rounds.

Runs only as a non-blocking branch of an active formal Windows host `serve()`
when `<host.path>/advisor.enabled` contains `1`. Never creates timers, daemons,
or background loops; never forwards secrets, inputs, screens, window titles,
device IDs, IPs, paths, or raw logs; never executes model output.
"""
from __future__ import annotations

import asyncio
import contextlib
import ctypes
from collections import OrderedDict, deque
from dataclasses import dataclass
from datetime import datetime
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time

WINDOW_NAME = "Diannow Pro 连接诊断"
PROGRESS_WINDOW_TITLE = "反重力 · 任务进度"
MARKER_NAME = "advisor.enabled"
PWSH_CONFIG_NAME = "advisor.pwsh"
DEFAULT_PATHEXT = ".COM;.EXE;.BAT;.CMD;.VBS;.VBE;.JS;.JSE;.WSF;.WSH;.MSC"
DEFAULT_TIMEOUT = 90.0
DEFAULT_TOTAL_TIMEOUT = 180.0
DEFAULT_PROGRESS_WAIT_TIMEOUT = 5.0
DEFAULT_PROGRESS_POLL_INTERVAL = 0.1
MAX_OUTPUT_CAPTURE = 65536
MAX_PWSH_CONFIG_BYTES = 2048
MAX_RUN_META_BYTES = 65536
MAX_EXIT_BYTES = 64
MAX_STDERR_BYTES = 65536
MAX_EVENTS_TAIL_BYTES = 262144
MAX_STAGE_TRACE = 16
MAX_DURATION_MS = 86_400_000

ALLOWED_STAGES = frozenset({
    "request",
    "answer",
    "channel",
    "pairing",
    "authorized",
    "paused",
    "capture",
    "await-screen",
    "visible",
    "display-estimate",
    "leaving",
    "closed",
})

ALLOWED_TRIGGERS = frozenset({
    "visible",
    "display-estimate",
    "slow",
    "deadline",
    "closed",
})

ALLOWED_FIELDS = frozenset({
    "local_time",
    "pid",
    "flow",
    "stage",
    "trigger",
    "stages",
    "elapsed_ms",
    "wall_ms",
    "stage_ms",
    "first_frame_ms",
    "browser_ms",
    "shown",
})

ALLOWED_STATUSES = frozenset({
    "ok",
    "quota",
    "missing-pwsh",
    "missing-script",
    "missing-binary",
    "refused",
    "timeout",
    "failed",
    "cooldown",
    "queue-full",
    "revoked",
    "invalid",
})

_TIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
_DRIVE_ROOT_RE = re.compile(r"^[A-Za-z]:[\\/]")
_CODEX_RUNTIME_PKG_RE = re.compile(
    r"^OpenAI\.CodexPrimaryRuntime\.v[0-9]+(?:[._-][0-9]+)*_x64__3k8sg7r9htsxt$"
)
_SUCCESS_RESULT_STATUSES = frozenset({"ok", "success", "succeeded", "completed"})
_REFUSED_RESULT_STATUSES = frozenset({
    "refused",
    "denied",
    "blocked",
    "rejected",
    "unauthorized",
    "unauthenticated",
    "forbidden",
    "permission_denied",
    "access_denied",
    "policy_denied",
    "policy_violation",
})
_QUOTA_RESULT_STATUSES = frozenset({
    "quota",
    "quota_exceeded",
    "quota_exhausted",
    "rate_limited",
    "rate_limit",
    "rate_limit_exceeded",
    "resource_exhausted",
    "insufficient_quota",
    "model_capacity_exhausted",
})
_TIMEOUT_RESULT_STATUSES = frozenset({"timeout", "timed_out", "deadline_exceeded"})

_SAFE_ENV_KEYS = (
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "WINDIR",
    "COMSPEC",
    "USERPROFILE",
    "LOCALAPPDATA",
    "APPDATA",
    "PROGRAMDATA",
    "PROGRAMFILES",
    "PROGRAMFILES(X86)",
    "PROGRAMW6432",
    "PATHEXT",
    "TEMP",
    "TMP",
    "HOMEDRIVE",
    "HOMEPATH",
    "OS",
    "NUMBER_OF_PROCESSORS",
    "PROCESSOR_ARCHITECTURE",
)

_QUOTA_ERROR_RE = re.compile(
    r'(?:'
    r'\b(?:resource[ _-]?exhausted|insufficient[ _-]?quota|quota[ _-]?exceeded|quota[ _-]?exhausted'
    r'|quota[ _-]?full|model[ _-]?capacity[ _-]?exhausted|rate[ _-]?limited|ratelimited'
    r'|rate[ _-]?limit[ _-]?(?:exceeded|reached|error|exhausted|hit|throttled)'
    r'|too\s+many\s+requests'
    r'|(?:quota|rate|usage|request|token|credit|daily|monthly|api|billing)[ _-]?limit[ _-]?(?:exceeded|reached|exhausted))\b'
    r'|\b(?:quota|credits?|capacity|usage[ _-]?limit|rate[ _-]?limit)\b'
    r'(?:\s+(?:is|was|are|has\s+been|have\s+been))?'
    r'\s+(?:exceeded|exhausted|depleted|reached|used\s+up)\b'
    r'|(?<!not )\b(?:exceeded|exhausted|reached|hit|over)\s+'
    r'(?:your\s+|the\s+|current\s+|daily\s+|monthly\s+|api\s+|model\s+|ai\s+){0,3}'
    r'(?:quota|rate[ _-]?limit|usage[ _-]?limit|credits?|capacity)\b'
    r'|\b(?:out\s+of|ran\s+out\s+of|run\s+out\s+of|insufficient|no\s+remaining|no\s+available|zero\s+remaining)\s+'
    r'(?:your\s+|the\s+|api\s+|model\s+|ai\s+)?(?:quota|credits?|capacity)\b'
    r'|\b(?:http(?:/[0-9.]+)?|http_?status(?:_?code)?|status(?:[ _]?code)?|error|code|response|grpc)"?\s*[:=#(\[]?\s*"?\s*429\b'
    r'|\b429\s*[:\-]?\s*(?:too\s+many\s+requests|resource[ _-]?exhausted|rate[ _-]?limit|quota|error)\b'
    r'|(?<!未)(?<!无)(?<!不)(?<!没有)(?:额度|配额|调用次数|请求次数|用量|积分)'
    r'(?:不足|耗尽|已耗尽|用尽|已用尽|用完|已用完|超限|已超限|已满|已达上限)'
    r'|(?<!未)(?<!没有)(?:耗尽|用尽|用完)(?:了)?(?:当前|可用|模型)?(?:额度|配额|积分)'
    r'|(?<!未)(?<!不)(?<!没有)(?:超出|超过|达到|已达到|触发)(?:模型|调用|请求|api|每日|本月)?'
    r'(?:额度|配额|额度上限|配额上限|用量上限|频率限制|速率限制|限流)'
    r'|(?:无可用|没有可用|缺少)(?:额度|配额|积分)'
    r'|(?<!未)(?<!无)(?<!不)(?<!没有)(?<!未触发)(?<!不触发)(?<!没有触发)(?:频率限制|速率限制|请求过于频繁)'
    r')',
    re.IGNORECASE,
)

_REFUSED_ERROR_RE = re.compile(
    r'(?:'
    r'\baccess[ _-]?(?:is[ _-]?)?denied\b'
    r'|\bpermission[ _-]?denied\b'
    r'|\b(?:insufficient|missing|lack(?:s|ing)?)\s+permissions?\b'
    r'|\bno\s+permission\s+(?:to|for)\b'
    r'|(?<!not )\b(?:unauthorized|unauthenticated|forbidden)\b'
    r'|\b(?:unauthorizedaccessexception|pssecurityexception)\b'
    r'|\b(?:not\s+authorized|not\s+permitted|operation\s+not\s+permitted)\b'
    r'|\b(?:action|tool(?:\s+call)?|command|request|execution|operation|policy|approval|user|sandbox|permission)\s+'
    r'(?:was\s+|is\s+|has\s+been\s+)?(?:denied|refused|rejected|blocked)\b'
    r'|(?<!not )\b(?:denied|refused|rejected|blocked)\s+by\s+'
    r'(?:policy|user|system|safety|guard|sandbox|permission|admin|execution\s*policy)\b'
    r'|\b(?:approval|permission)\s+(?:required|denied|rejected|refused)\b'
    r'|\b(?:safety[ _-]?blocked|policy[ _-]?violation|policy[ _-]?denied|action[ _-]?denied|tool[ _-]?denied)\b'
    r'|\b(?:authentication|authorization|auth|login)\s+(?:failed|denied|rejected|refused|required|error)\b'
    r'|\b(?:invalid[ _-]?api[ _-]?key|api[ _-]?key[ _-]?(?:invalid|not\s+valid|expired|revoked)|not\s+logged\s+in|not\s+authenticated)\b'
    r'|\brunning\s+scripts\s+is\s+disabled\b'
    r'|\bexecution\s*policy\b[^\n]{0,60}\b(?:restricted|blocked|denied|prevent|disabled|cannot\s+be\s+loaded|error)\b'
    r'|\bcannot\s+be\s+loaded\s+because\b[^\n]{0,60}\bexecution\s*policy\b'
    r'|\b(?:http(?:/[0-9.]+)?|http_?status(?:_?code)?|status(?:[ _]?code)?|error|code|response|grpc)"?\s*[:=#(\[]?\s*"?\s*(?:401|403)\b'
    r'|\b(?:401|403)\s*[:\-]?\s*(?:unauthorized|unauthenticated|forbidden|permission[ _-]?denied|access[ _-]?denied|error)\b'
    r'|(?<!未)(?<!不)(?<!没有)(?:拒绝访问|(?:访问|操作|请求|命令|动作|工具|执行|权限|调用)(?:已)?(?:被)?拒绝|(?:策略|用户|安全策略|系统|模型)拒绝(?:执行|访问|操作|请求|调用)?)'
    r'|(?<!未)(?<!没有)(?:权限不足|没有权限|无权访问|无权执行|无权操作|鉴权失败|认证失败|执行策略阻止|需要登录|登录已过期)'
    r'|(?<!无)(?<!未)(?<!没有)无权限(?!问题|异常|报错|错误)'
    r'|(?<!未)未经授权|(?<!未)未授权(?!设备|提示)'
    r')',
    re.IGNORECASE,
)

_MISSING_BINARY_RE = re.compile(
    r'(?:'
    r'\bcommandnotfoundexception\b'
    r'|\bis\s+not\s+recognized\s+as\b'
    r'|\b(?:agy(?:\.exe)?|pwsh(?:\.exe)?)\b[^\n]{0,40}\b(?:not\s+found|does\s+not\s+exist|cannot\s+be\s+found|no\s+such\s+file)\b'
    r'|\b(?:not\s+found|cannot\s+find(?:\s+the)?\s+(?:path|file|command|executable)|the\s+term)\b[^\n]{0,60}\b(?:agy(?:\.exe)?|pwsh(?:\.exe)?)\b'
    r'|(?:找不到|未找到|不存在|无法找到)[^\n]{0,20}(?:agy(?:\.exe)?|pwsh(?:\.exe)?|可执行文件|命令)'
    r'|(?:agy(?:\.exe)?|pwsh(?:\.exe)?)[^\n]{0,20}(?:找不到|未找到|不存在)'
    r')',
    re.IGNORECASE,
)


@dataclass(frozen=True)
class RunRequest:
    prompt: str
    snapshot: dict
    window_name: str
    cwd: Path


@dataclass(frozen=True)
class RunResult:
    code: int | None
    status: str | None = None
    output: bytes = b""


def round_token(device: str, page: str) -> bytes:
    """Opaque in-memory deduplication token; never logged or sent to models."""
    raw = f"{device}\0{page}".encode("utf-8", "ignore")
    return hashlib.blake2b(raw, digest_size=16).digest()


def _strict_int(value, low: int, high: int) -> int | None:
    if type(value) is not int:
        return None
    if value < low:
        return low
    if value > high:
        return high
    return value


def sanitize_snapshot(raw: dict) -> dict:
    """Keep strictly whitelisted fields and validated primitive values only."""
    if not isinstance(raw, dict):
        raise ValueError("snapshot must be a dict")

    stage = raw.get("stage")
    if not isinstance(stage, str) or stage not in ALLOWED_STAGES:
        raise ValueError("invalid stage")

    trigger = raw.get("trigger")
    if not isinstance(trigger, str) or trigger not in ALLOWED_TRIGGERS:
        raise ValueError("invalid trigger")

    flow = _strict_int(raw.get("flow"), 1, 2_147_483_647)
    if flow is None:
        raise ValueError("invalid flow")

    shown = raw.get("shown")
    if type(shown) is not bool:
        raise ValueError("invalid shown flag")
    if stage == "display-estimate" or trigger == "display-estimate":
        shown = False

    pid = _strict_int(raw.get("pid"), 0, 2_147_483_647)
    if pid is None:
        pid = os.getpid()

    local_time = raw.get("local_time")
    if not isinstance(local_time, str) or not _TIME_RE.fullmatch(local_time):
        local_time = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())

    trace: list[str] = []
    raw_stages = raw.get("stages")
    if isinstance(raw_stages, (list, tuple)):
        for item in raw_stages:
            if isinstance(item, str) and item in ALLOWED_STAGES:
                if not trace or trace[-1] != item:
                    trace.append(item)
                if len(trace) >= MAX_STAGE_TRACE:
                    break
    if not trace or trace[-1] != stage:
        if len(trace) >= MAX_STAGE_TRACE:
            trace = trace[-(MAX_STAGE_TRACE - 1):]
        trace.append(stage)

    elapsed_ms = _strict_int(raw.get("elapsed_ms"), 0, MAX_DURATION_MS)
    wall_ms = _strict_int(raw.get("wall_ms"), 0, MAX_DURATION_MS)
    stage_ms = _strict_int(raw.get("stage_ms"), 0, MAX_DURATION_MS)
    first_frame_ms = _strict_int(raw.get("first_frame_ms"), 0, MAX_DURATION_MS)
    browser_ms = _strict_int(raw.get("browser_ms"), 0, MAX_DURATION_MS)

    return {
        "local_time": local_time,
        "pid": pid,
        "flow": flow,
        "stage": stage,
        "trigger": trigger,
        "stages": tuple(trace),
        "elapsed_ms": 0 if elapsed_ms is None else elapsed_ms,
        "wall_ms": 0 if wall_ms is None else wall_ms,
        "stage_ms": 0 if stage_ms is None else stage_ms,
        "first_frame_ms": first_frame_ms,
        "browser_ms": browser_ms,
        "shown": shown,
    }


def render_prompt(snapshot: dict) -> str:
    """Build the fixed read-only Chinese diagnostic prompt from whitelisted fields."""
    clean = sanitize_snapshot(snapshot)
    first_frame_text = "无" if clean["first_frame_ms"] is None else str(clean["first_frame_ms"])
    browser_text = "无" if clean["browser_ms"] is None else str(clean["browser_ms"])
    if clean["stage"] == "display-estimate" or clean["trigger"] == "display-estimate":
        shown_text = "仅旧版统计估计（未收到真实显示确认）"
    else:
        shown_text = "是" if clean["shown"] else "否"
    stages_text = "->".join(clean["stages"])

    return (
        "你是 Diannow Pro Windows 远控主机的只读连接诊断助手。\n"
        "【故障定位范围】仅针对本轮 Diannow Pro 主机连接阶段快照进行只读故障定位，不要臆测未提供的数据。\n"
        "【严格禁令】禁止使用任何工具、禁止读写任何文件、禁止执行命令、禁止操作电脑、禁止修改或发布代码、"
        "禁止访问其他会话或本机进程；只返回简短中文结论和针对性建议。\n"
        "【脱敏连接快照】\n"
        f"- 本机时间：{clean['local_time']}\n"
        f"- 主机PID：{clean['pid']}\n"
        f"- 连接流水号：{clean['flow']}\n"
        f"- 当前主机阶段：{clean['stage']}\n"
        f"- 触发阶段状态：{clean['trigger']}\n"
        f"- 已记录阶段序列：{stages_text}\n"
        f"- 有效耗时(ms)：{clean['elapsed_ms']}\n"
        f"- 总耗时(ms)：{clean['wall_ms']}\n"
        f"- 当前阶段耗时(ms)：{clean['stage_ms']}\n"
        f"- 主机首帧耗时(ms)：{first_frame_text}\n"
        f"- 浏览器显示耗时(ms)：{browser_text}\n"
        f"- 首帧是否真正显示：{shown_text}\n"
        "【判断要求】请按以下六项给出简短判断（正常/异常/未到达/待确认），六项合计尽量不超过160字；"
        "若快照中首帧未确认，可能仅因采样较早，不得虚报失败或成功；最后只给简短中文结论和针对性建议：\n"
        "1. 已接通\n"
        "2. 信令\n"
        "3. 验证\n"
        "4. 采集\n"
        "5. 发送\n"
        "6. 浏览器显示"
    )


def marker_enabled(state_dir: Path | str) -> bool:
    """Only enable external advisor when <host.path>/advisor.enabled contains '1'."""
    try:
        root = Path(state_dir)
        marker = root / MARKER_NAME
        if not marker.exists() or marker.is_symlink() or not marker.is_file():
            return False
        if marker.stat().st_size > 64:
            return False
        return marker.read_bytes().strip() == b"1"
    except OSError:
        return False


def _is_link_or_junction(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        isjunction = getattr(os.path, "isjunction", None)
        if isjunction is not None and isjunction(path):
            return True
        if os.name == "nt":
            st = os.lstat(path)
            tag = getattr(st, "st_reparse_tag", 0)
            if tag in (0xA000000C, 0xA0000003):
                return True
    except OSError:
        return True
    return False


def _is_relative_to(path: Path, parent: Path) -> bool:
    try:
        Path(os.path.normcase(str(path))).relative_to(Path(os.path.normcase(str(parent))))
        return True
    except ValueError:
        return False


def _relative_parts(path: Path, parent: Path) -> tuple[str, ...] | None:
    try:
        rel_norm = Path(os.path.normcase(str(path))).relative_to(Path(os.path.normcase(str(parent))))
    except ValueError:
        return None
    count = len(rel_norm.parts)
    if count == 0:
        return ()
    return path.parts[-count:]


def _resolve_dir_root(raw_root: Path | str) -> Path | None:
    try:
        path = Path(raw_root)
        if _is_link_or_junction(path):
            return None
        try:
            resolved = path.resolve(strict=True)
        except PermissionError:
            parent_resolved = path.parent.resolve(strict=True)
            resolved = parent_resolved / path.name
        if not resolved.is_dir():
            return None
        return resolved
    except OSError:
        return None


def _has_link_between(path: Path, root_resolved: Path) -> bool:
    root_norm = os.path.normcase(str(root_resolved))
    cur = path
    seen: set[str] = set()
    while True:
        key = os.path.normcase(str(cur))
        if key in seen:
            return True
        seen.add(key)
        if key == root_norm:
            return _is_link_or_junction(cur)
        try:
            cur_res = os.path.normcase(str(cur.resolve(strict=True)))
            if cur_res == root_norm:
                return _is_link_or_junction(cur)
        except PermissionError:
            try:
                parent_res = cur.parent.resolve(strict=True)
                if os.path.normcase(str(parent_res / cur.name)) == root_norm:
                    return _is_link_or_junction(cur)
            except OSError:
                return True
        except OSError:
            return True
        if _is_link_or_junction(cur):
            return True
        parent = cur.parent
        if parent == cur:
            return True
        cur = parent


def _trusted_pwsh_roots(env=None) -> list[Path]:
    mapping = os.environ if env is None else env
    raw_roots = []
    for key in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
        value = mapping.get(key)
        if isinstance(value, str) and _DRIVE_ROOT_RE.match(value):
            raw_roots.append(value)
    if not raw_roots and os.name == "nt":
        raw_roots.append(r"C:\Program Files")
    roots: list[Path] = []
    seen: set[str] = set()
    for base in raw_roots:
        try:
            base_resolved = Path(base).resolve(strict=True)
        except OSError:
            continue
        if not base_resolved.is_dir() or _is_link_or_junction(base_resolved):
            continue
        candidate = base_resolved / "PowerShell"
        resolved = _resolve_dir_root(candidate)
        if resolved is None:
            continue
        norm = os.path.normcase(str(resolved))
        if norm not in seen:
            seen.add(norm)
            roots.append(resolved)
    return roots


def _trusted_windowsapps_roots(env=None) -> list[Path]:
    mapping = os.environ if env is None else env
    raw_roots = []
    for key in ("ProgramW6432", "ProgramFiles"):
        value = mapping.get(key)
        if isinstance(value, str) and _DRIVE_ROOT_RE.match(value):
            raw_roots.append(value)
    if not raw_roots and os.name == "nt":
        raw_roots.append(r"C:\Program Files")
    roots: list[Path] = []
    seen: set[str] = set()
    for base in raw_roots:
        try:
            base_resolved = Path(base).resolve(strict=True)
        except OSError:
            continue
        if not base_resolved.is_dir() or _is_link_or_junction(base_resolved):
            continue
        candidate = base_resolved / "WindowsApps"
        resolved = _resolve_dir_root(candidate)
        if resolved is None:
            continue
        norm = os.path.normcase(str(resolved))
        if norm not in seen:
            seen.add(norm)
            roots.append(resolved)
    return roots


def _read_pwsh_config(state_dir: Path | str) -> str | None:
    try:
        root = Path(state_dir)
        root_resolved = root.resolve(strict=True)
        if not root_resolved.is_dir():
            return None
        cfg = root / PWSH_CONFIG_NAME
        if _is_link_or_junction(cfg) or not cfg.is_file():
            return None
        cfg_resolved = cfg.resolve(strict=True)
        if os.path.normcase(str(cfg_resolved.parent)) != os.path.normcase(str(root_resolved)):
            return None
        if cfg_resolved.stat().st_size > MAX_PWSH_CONFIG_BYTES:
            return None
        raw = cfg_resolved.read_bytes()
    except OSError:
        return None
    try:
        text = raw.decode("utf-8-sig").strip()
    except UnicodeDecodeError:
        return None
    if not text or "\r" in text or "\n" in text or "\x00" in text:
        return None
    return text


def validate_pwsh_path(
    candidate: Path | str,
    *,
    trusted_roots=None,
    windowsapps_roots=None,
    env=None,
    cwd: Path | str | None = None,
) -> Path | None:
    """Accept only a validated real absolute pwsh.exe inside a trusted root or strict Codex WindowsApps path."""
    if not candidate:
        return None
    text = str(candidate).strip()
    if not text or "\r" in text or "\n" in text or "\x00" in text or not _DRIVE_ROOT_RE.match(text):
        return None
    try:
        path = Path(text)
        if ".." in path.parts or not path.is_absolute() or _is_link_or_junction(path) or not path.is_file():
            return None
        resolved = path.resolve(strict=True)
        if _is_link_or_junction(resolved) or not resolved.is_file():
            return None
    except OSError:
        return None
    if resolved.name.lower() != "pwsh.exe":
        return None
    try:
        cwd_resolved = Path(os.getcwd() if cwd is None else cwd).resolve(strict=False)
    except OSError:
        cwd_resolved = None
    if cwd_resolved is not None and _is_relative_to(resolved, cwd_resolved):
        return None

    if trusted_roots is None:
        roots = _trusted_pwsh_roots(env=env)
    else:
        roots = [r for raw in trusted_roots if (r := _resolve_dir_root(raw)) is not None]

    for root in roots:
        if _is_relative_to(resolved, root) and not _has_link_between(path, root):
            return resolved

    if windowsapps_roots is None:
        apps_roots = _trusted_windowsapps_roots(env=env) if trusted_roots is None else []
    else:
        apps_roots = [r for raw in windowsapps_roots if (r := _resolve_dir_root(raw)) is not None]

    for apps_root in apps_roots:
        rel = _relative_parts(resolved, apps_root)
        if rel is None or len(rel) != 5:
            continue
        if not _CODEX_RUNTIME_PKG_RE.fullmatch(rel[0]):
            continue
        if tuple(part.lower() for part in rel[1:]) != ("dependencies", "native", "powershell", "pwsh.exe"):
            continue
        if not _has_link_between(path, apps_root):
            return resolved
    return None


def find_trusted_pwsh(
    state_dir: Path | str | None = None,
    *,
    env=None,
    cwd: Path | str | None = None,
) -> Path | None:
    """Locate PowerShell 7 from trusted install directories or validated <host.path>/advisor.pwsh."""
    roots = _trusted_pwsh_roots(env=env)
    apps_roots = _trusted_windowsapps_roots(env=env)
    for root in roots:
        candidate = root / "7" / "pwsh.exe"
        verified = validate_pwsh_path(
            candidate,
            trusted_roots=roots,
            windowsapps_roots=apps_roots,
            cwd=cwd,
        )
        if verified is not None:
            return verified
    if state_dir is not None:
        configured = _read_pwsh_config(state_dir)
        if configured:
            verified = validate_pwsh_path(
                configured,
                trusted_roots=roots,
                windowsapps_roots=apps_roots,
                cwd=cwd,
            )
            if verified is not None:
                return verified
    return None


def find_dispatch_script(*, env=None) -> Path | None:
    """Locate %USERPROFILE%/.codex/diannow-supervision/dispatch.ps1 without symlink escape."""
    mapping = os.environ if env is None else env
    profile = mapping.get("USERPROFILE")
    if not isinstance(profile, str) or not _DRIVE_ROOT_RE.match(profile):
        return None
    try:
        base = (Path(profile).resolve(strict=True) / ".codex" / "diannow-supervision").resolve(strict=True)
        script = base / "dispatch.ps1"
        if _is_link_or_junction(script) or not script.is_file():
            return None
        resolved = script.resolve(strict=True)
        if _is_link_or_junction(resolved) or not resolved.is_file():
            return None
    except OSError:
        return None
    if os.path.normcase(str(resolved.parent)) != os.path.normcase(str(base)) or resolved.name.lower() != "dispatch.ps1":
        return None
    return resolved


def find_progress_script(dispatch_path: Path) -> Path | None:
    """Locate real, non-link progress.ps1 in the same directory as validated dispatch.ps1."""
    if not isinstance(dispatch_path, Path) or not dispatch_path.is_absolute():
        return None
    try:
        if (
            not os.path.lexists(dispatch_path)
            or _is_link_or_junction(dispatch_path)
            or _is_link_or_junction(dispatch_path.parent)
            or not dispatch_path.is_file()
        ):
            return None
        dispatch_resolved = dispatch_path.resolve(strict=True)
        if _is_link_or_junction(dispatch_resolved) or dispatch_resolved.name.lower() != "dispatch.ps1":
            return None
        base = dispatch_resolved.parent
        if _is_link_or_junction(base) or not base.is_dir():
            return None
        script = base / "progress.ps1"
        if not os.path.lexists(script) or _is_link_or_junction(script) or not script.is_file():
            return None
        resolved = script.resolve(strict=True)
        if _is_link_or_junction(resolved) or not resolved.is_file():
            return None
    except OSError:
        return None
    if os.path.normcase(str(resolved.parent)) != os.path.normcase(str(base)) or resolved.name.lower() != "progress.ps1":
        return None
    return resolved


def build_command(pwsh_path: Path, dispatch_path: Path, task: str, name: str = WINDOW_NAME) -> list[str]:
    """Fixed PowerShell argument list; never builds or executes shell strings."""
    if not isinstance(pwsh_path, Path) or not pwsh_path.is_absolute():
        raise ValueError("pwsh_path must be absolute")
    if not isinstance(dispatch_path, Path) or not dispatch_path.is_absolute():
        raise ValueError("dispatch_path must be absolute")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("name must be non-empty")
    if not isinstance(task, str) or not task.strip():
        raise ValueError("task must be non-empty")
    return [
        str(pwsh_path),
        "-NoLogo",
        "-NoProfile",
        "-NonInteractive",
        "-File",
        str(dispatch_path),
        "-Name",
        name,
        "-Task",
        task,
    ]


def build_progress_command(pwsh_path: Path, progress_path: Path) -> list[str]:
    """Fixed PowerShell argument list for the single independent shared progress window."""
    if (
        not isinstance(pwsh_path, Path)
        or not pwsh_path.is_absolute()
        or pwsh_path.name.lower() != "pwsh.exe"
    ):
        raise ValueError("pwsh_path must be an absolute pwsh.exe path")
    if (
        not isinstance(progress_path, Path)
        or not progress_path.is_absolute()
        or progress_path.name.lower() != "progress.ps1"
    ):
        raise ValueError("progress_path must be an absolute progress.ps1 path")
    return [
        str(pwsh_path),
        "-NoProfile",
        "-STA",
        "-WindowStyle",
        "Hidden",
        "-File",
        str(progress_path),
    ]


def progress_window_exists(title: str = PROGRESS_WINDOW_TITLE) -> bool:
    """Return True if a visible top-level Windows window with the exact title exists."""
    if os.name != "nt" or not isinstance(title, str) or not title:
        return False
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        enum_proc_t = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_ssize_t)
        user32.EnumWindows.argtypes = [enum_proc_t, ctypes.c_ssize_t]
        user32.EnumWindows.restype = ctypes.c_int
        user32.IsWindowVisible.argtypes = [ctypes.c_void_p]
        user32.IsWindowVisible.restype = ctypes.c_int
        user32.GetWindowTextLengthW.argtypes = [ctypes.c_void_p]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int

        found = False
        target_len = len(title)

        def _callback(hwnd, _lparam):
            nonlocal found
            if not user32.IsWindowVisible(hwnd):
                return 1
            length = user32.GetWindowTextLengthW(hwnd)
            if length < target_len or length > target_len + 64:
                return 1
            buf = ctypes.create_unicode_buffer(length + 1)
            copied = user32.GetWindowTextW(hwnd, buf, length + 1)
            if copied > 0 and buf.value == title:
                found = True
                return 0
            return 1

        cb = enum_proc_t(_callback)
        user32.EnumWindows(cb, 0)
        return found
    except Exception:
        return False


def _launch_progress_process(
    cmd: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
):
    """Launch the single independent shared progress window outside any diagnostic Job Object."""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    return subprocess.Popen(
        cmd,
        cwd=str(cwd),
        env=dict(env),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
        close_fds=True,
    )


def safe_subprocess_env(env=None, cwd: Path | str | None = None) -> dict[str, str]:
    """Minimal sanitized Windows environment with relative and CWD PATH entries removed."""
    source = os.environ if env is None else env
    lookup: dict[str, str] = {}
    for raw_key, value in source.items():
        if isinstance(raw_key, str) and isinstance(value, str):
            upper_key = raw_key.upper()
            if upper_key not in lookup or raw_key == upper_key:
                lookup[upper_key] = value
    clean: dict[str, str] = {}
    for key in _SAFE_ENV_KEYS:
        value = lookup.get(key)
        if isinstance(value, str):
            clean[key] = value
    if not clean.get("PATHEXT", "").strip():
        clean["PATHEXT"] = DEFAULT_PATHEXT
    raw_path = lookup.get("PATH", "")
    if isinstance(raw_path, str):
        try:
            cwd_norm = os.path.normcase(str(Path(os.getcwd() if cwd is None else cwd).resolve(strict=False)))
        except OSError:
            cwd_norm = ""
        entries = []
        for item in raw_path.split(os.pathsep):
            entry = item.strip().strip('"')
            if not entry or entry == "." or not _DRIVE_ROOT_RE.match(entry):
                continue
            try:
                norm = os.path.normcase(str(Path(entry).resolve(strict=False)))
            except OSError:
                continue
            if cwd_norm and norm == cwd_norm:
                continue
            entries.append(entry)
        clean["PATH"] = os.pathsep.join(entries)
    return clean


class _WinJob:
    """Assigns a single advisor subprocess tree to a kill-on-close Windows Job Object."""

    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
    _PROCESS_SET_QUOTA = 0x0100
    _PROCESS_TERMINATE = 0x0001

    def __init__(self):
        self.handle = None
        if os.name != "nt":
            return
        try:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
            k32.CreateJobObjectW.restype = ctypes.c_void_p
            k32.SetInformationJobObject.argtypes = [
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.c_void_p,
                ctypes.c_uint32,
            ]
            k32.SetInformationJobObject.restype = ctypes.c_int
            k32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            k32.AssignProcessToJobObject.restype = ctypes.c_int
            k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
            k32.OpenProcess.restype = ctypes.c_void_p
            k32.TerminateJobObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
            k32.TerminateJobObject.restype = ctypes.c_int
            k32.CloseHandle.argtypes = [ctypes.c_void_p]
            k32.CloseHandle.restype = ctypes.c_int
            self._k32 = k32

            class Basic(ctypes.Structure):
                _fields_ = [
                    ("PerProcessUserTimeLimit", ctypes.c_int64),
                    ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", ctypes.c_uint32),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", ctypes.c_uint32),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", ctypes.c_uint32),
                    ("SchedulingClass", ctypes.c_uint32),
                ]

            class Io(ctypes.Structure):
                _fields_ = [
                    ("ReadOperationCount", ctypes.c_uint64),
                    ("WriteOperationCount", ctypes.c_uint64),
                    ("OtherOperationCount", ctypes.c_uint64),
                    ("ReadTransferCount", ctypes.c_uint64),
                    ("WriteTransferCount", ctypes.c_uint64),
                    ("OtherTransferCount", ctypes.c_uint64),
                ]

            class Extended(ctypes.Structure):
                _fields_ = [
                    ("BasicLimitInformation", Basic),
                    ("IoInfo", Io),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t),
                ]

            job = k32.CreateJobObjectW(None, None)
            if not job:
                return
            info = Extended()
            info.BasicLimitInformation.LimitFlags = self._JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            ok = k32.SetInformationJobObject(
                job,
                self._JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                ctypes.byref(info),
                ctypes.sizeof(info),
            )
            if not ok:
                k32.CloseHandle(job)
                return
            self.handle = job
        except Exception:
            self.handle = None

    def assign(self, pid: int) -> bool:
        if not self.handle or not pid:
            return False
        proc = self._k32.OpenProcess(self._PROCESS_SET_QUOTA | self._PROCESS_TERMINATE, 0, int(pid))
        if not proc:
            return False
        try:
            return bool(self._k32.AssignProcessToJobObject(self.handle, proc))
        finally:
            self._k32.CloseHandle(proc)

    def terminate(self):
        handle = self.handle
        if not handle:
            return
        self.handle = None
        with contextlib.suppress(Exception):
            self._k32.TerminateJobObject(handle, 1)
        with contextlib.suppress(Exception):
            self._k32.CloseHandle(handle)

    def close(self):
        handle = self.handle
        if not handle:
            return
        self.handle = None
        with contextlib.suppress(Exception):
            self._k32.CloseHandle(handle)


async def _drain_stream(stream: asyncio.StreamReader | None, limit: int = MAX_OUTPUT_CAPTURE) -> bytes:
    if stream is None:
        return b""
    kept = bytearray()
    while True:
        chunk = await stream.read(4096)
        if not chunk:
            break
        remaining = limit - len(kept)
        if remaining > 0:
            kept.extend(chunk[:remaining])
    return bytes(kept)


def classify_result(code: int | None, status: str | None, output: bytes) -> str:
    """Classify subprocess result strictly into a sanitized status enum."""
    if status in ALLOWED_STATUSES:
        return status
    if code == 0:
        return "ok"
    return _classify_failure_hints(output)


def _decode_hint_text(output: bytes | str) -> str:
    if isinstance(output, str):
        return output
    if isinstance(output, (bytes, bytearray)):
        raw = bytes(output)
        if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            return raw.decode("utf-16", "ignore")
        return raw.decode("utf-8-sig", "ignore")
    return ""


def _classify_explicit_issue(output: bytes | str) -> str | None:
    text = _decode_hint_text(output)
    if not text or not text.strip():
        return None
    if _QUOTA_ERROR_RE.search(text):
        return "quota"
    if _REFUSED_ERROR_RE.search(text):
        return "refused"
    return None


def _classify_failure_hints(output: bytes | str) -> str:
    text = _decode_hint_text(output)
    if not text or not text.strip():
        return "failed"
    issue = _classify_explicit_issue(text)
    if issue is not None:
        return issue
    if _MISSING_BINARY_RE.search(text):
        return "missing-binary"
    return "failed"


def _norm_prompt(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _parse_panel_timestamp(ts_digits: str) -> float | None:
    if len(ts_digits) != 17 or not ts_digits.isdigit():
        return None
    try:
        dt = datetime(
            int(ts_digits[0:4]),
            int(ts_digits[4:6]),
            int(ts_digits[6:8]),
            int(ts_digits[8:10]),
            int(ts_digits[10:12]),
            int(ts_digits[12:14]),
            int(ts_digits[14:17]) * 1000,
        )
        return dt.timestamp()
    except (ValueError, OSError, OverflowError):
        return None


def _read_child_bounded(
    run_dir: Path,
    run_dir_resolved: Path,
    filename: str,
    max_bytes: int,
    *,
    tail: bool = False,
) -> tuple[str, bytes, bool]:
    target = run_dir / filename
    try:
        if not os.path.lexists(target):
            return "missing", b"", False
        if _is_link_or_junction(target):
            return "link", b"", False
        if not target.is_file():
            return "error", b"", False
        resolved = target.resolve(strict=True)
        if os.path.normcase(str(resolved.parent)) != os.path.normcase(str(run_dir_resolved)):
            return "link", b"", False
        if _is_link_or_junction(resolved):
            return "link", b"", False
        size = resolved.stat().st_size
        if not tail and size > max_bytes:
            return "too_large", b"", True
        with resolved.open("rb") as fh:
            truncated = False
            if tail and size > max_bytes:
                fh.seek(size - max_bytes)
                truncated = True
            data = fh.read(max_bytes)
        return "ok", data, truncated
    except OSError:
        return "error", b"", False


def _task_meta_matches(task_meta: dict, expected_name: str, expected_prompt_norm: str) -> bool:
    """Strictly verify task.json name and prompt match expectations; never execute cmd."""
    task_name = task_meta.get("name")
    task_prompt = task_meta.get("prompt")
    if not isinstance(task_name, str) or task_name != expected_name:
        return False
    if not isinstance(task_prompt, str) or _norm_prompt(task_prompt) != expected_prompt_norm:
        return False
    return True


def _has_valid_worker(value) -> bool:
    return type(value) is int and value > 0


def _is_finished(value) -> bool:
    return value is True


def _has_denied_actions(value) -> bool:
    if value is None or value is False:
        return False
    if type(value) is int:
        return value > 0
    if isinstance(value, (list, tuple, set, dict)):
        return len(value) > 0
    if isinstance(value, str):
        return bool(value.strip())
    return True


def _has_error_value(value) -> bool:
    if value is None or value is False or value == 0:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, set, dict)):
        return len(value) > 0
    return True


def _collect_error_hints(obj: dict, keys: tuple[str, ...]) -> list[str]:
    parts: list[str] = []
    for key in keys:
        val = obj.get(key)
        if isinstance(val, str) and val.strip():
            parts.append(val[:512])
        elif key == "code" and type(val) is int and val != 0:
            parts.append(f"code {val}")
        elif isinstance(val, dict):
            for sub in ("status", "code", "reason", "message", "error"):
                sub_val = val.get(sub)
                if isinstance(sub_val, str) and sub_val.strip():
                    parts.append(sub_val[:512])
                elif sub == "code" and type(sub_val) is int and sub_val != 0:
                    parts.append(f"code {sub_val}")
    return parts


def _inspect_events_tail(data: bytes, truncated: bool) -> dict:
    raw = data
    if truncated:
        nl = raw.find(b"\n")
        raw = raw[nl + 1:] if nl >= 0 else b""
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    info = {
        "last_is_result": False,
        "found_result": False,
        "result_dict": False,
        "status": None,
        "denied": False,
        "result_error": False,
        "trailing_error": False,
        "tail_corrupt": False,
        "hints": b"",
    }
    if not lines:
        return info

    hint_parts: list[str] = []
    scanned_non_result = 0
    for idx, line in enumerate(reversed(lines)):
        try:
            obj = json.loads(line.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            info["tail_corrupt"] = True
            break
        if not isinstance(obj, dict):
            if idx == 0:
                info["tail_corrupt"] = True
            break
        ev = obj.get("event")
        if ev == "result":
            info["found_result"] = True
            if idx == 0:
                info["last_is_result"] = True
            res = obj.get("result")
            if isinstance(res, dict):
                info["result_dict"] = True
                res_status = res.get("status")
                info["status"] = res_status if isinstance(res_status, str) else None
                res_status_low = info["status"].strip().lower() if isinstance(info["status"], str) else ""
                info["denied"] = (
                    _has_denied_actions(res.get("denied_actions"))
                    or _has_denied_actions(obj.get("denied_actions"))
                )
                has_err = _has_error_value(res.get("error")) or _has_error_value(obj.get("error"))
                info["result_error"] = has_err
                if res_status_low not in _SUCCESS_RESULT_STATUSES or has_err:
                    hint_parts.extend(_collect_error_hints(res, ("status", "error", "reason", "message", "code")))
                    hint_parts.extend(_collect_error_hints(obj, ("error", "reason", "message", "code")))
            else:
                info["denied"] = _has_denied_actions(obj.get("denied_actions"))
                info["result_error"] = _has_error_value(obj.get("error"))
                hint_parts.extend(_collect_error_hints(obj, ("error", "reason", "message", "code")))
            break
        if ev in ("error", "failed", "refused", "timeout", "cancelled") or _has_error_value(obj.get("error")):
            info["trailing_error"] = True
            hint_parts.extend(_collect_error_hints(obj, ("event", "error", "reason", "message", "code")))
        scanned_non_result += 1
        if scanned_non_result >= 16:
            break

    info["hints"] = ("\n".join(hint_parts)).encode("utf-8", "ignore")[:4096]
    return info


def verify_panel_run(
    panel_root: Path | str,
    pwsh_pid: int,
    expected_name: str,
    expected_prompt: str,
    started_wall: float,
    finished_wall: float,
    outer_code: int | None,
    outer_output: bytes = b"",
) -> RunResult:
    """Verify real agy execution strictly inside this round's TEMP/DIANNOW-Panel/<17digits>-<pid> directory.

    Locates the session directory via task.json (exact name + prompt match, never executing cmd),
    separately inspects run.json (inner worker positive int + finished bool), exit.txt, stderr.txt,
    and events.jsonl, never follows symlinks/junctions, never parses outer formatted tables as
    success, and returns only sanitized enum status + numeric exit code.
    """
    if (
        type(pwsh_pid) is not int
        or pwsh_pid <= 0
        or not isinstance(expected_name, str)
        or not expected_name
        or not isinstance(expected_prompt, str)
        or not expected_prompt
    ):
        return RunResult(code=outer_code, status=_classify_failure_hints(outer_output), output=b"")

    root = Path(panel_root)
    try:
        if not os.path.lexists(root):
            return RunResult(code=outer_code, status=_classify_failure_hints(outer_output), output=b"")
        if _is_link_or_junction(root):
            return RunResult(code=outer_code, status="refused", output=b"")
        if not root.is_dir():
            return RunResult(code=outer_code, status=_classify_failure_hints(outer_output), output=b"")
        root_resolved = root.resolve(strict=True)
        if _is_link_or_junction(root_resolved):
            return RunResult(code=outer_code, status="refused", output=b"")
        if not root_resolved.is_dir():
            return RunResult(code=outer_code, status=_classify_failure_hints(outer_output), output=b"")
    except OSError:
        return RunResult(code=outer_code, status=_classify_failure_hints(outer_output), output=b"")

    name_re = re.compile(rf"^(?P<ts>\d{{17}})-{pwsh_pid}$")
    low_wall = float(started_wall) - 5.0
    high_wall = max(float(finished_wall), float(started_wall)) + 5.0
    expected_prompt_norm = _norm_prompt(expected_prompt)
    matches: list[tuple[float, float, Path, Path]] = []
    saw_link = False

    try:
        with os.scandir(root_resolved) as entries:
            for entry in entries:
                m = name_re.fullmatch(entry.name)
                if not m:
                    continue
                dir_ts = _parse_panel_timestamp(m.group("ts"))
                if dir_ts is None or not (low_wall <= dir_ts <= high_wall):
                    continue
                cand = root_resolved / entry.name
                try:
                    if _is_link_or_junction(cand):
                        saw_link = True
                        continue
                    if not cand.is_dir():
                        continue
                    cand_resolved = cand.resolve(strict=True)
                    if os.path.normcase(str(cand_resolved.parent)) != os.path.normcase(str(root_resolved)):
                        saw_link = True
                        continue
                    st = os.lstat(cand)
                    fs_created = getattr(st, "st_birthtime", st.st_ctime if os.name == "nt" else st.st_mtime)
                    if not (low_wall <= fs_created <= high_wall) or st.st_mtime < low_wall:
                        continue
                except OSError:
                    continue

                task_state, task_bytes, _ = _read_child_bounded(
                    cand, cand_resolved, "task.json", MAX_RUN_META_BYTES
                )
                if task_state == "link":
                    saw_link = True
                    continue
                if task_state != "ok":
                    continue
                try:
                    task_meta = json.loads(task_bytes.decode("utf-8-sig"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if not isinstance(task_meta, dict):
                    continue
                if not _task_meta_matches(task_meta, expected_name, expected_prompt_norm):
                    continue
                matches.append((dir_ts, fs_created, cand, cand_resolved))
    except OSError:
        return RunResult(code=outer_code, status=_classify_failure_hints(outer_output), output=b"")

    if not matches:
        if saw_link:
            return RunResult(code=outer_code, status="refused", output=b"")
        return RunResult(code=outer_code, status=_classify_failure_hints(outer_output), output=b"")

    matches.sort(key=lambda item: (item[0], item[1]))
    _, _, run_dir, run_dir_resolved = matches[-1]

    run_state, run_bytes, _ = _read_child_bounded(
        run_dir, run_dir_resolved, "run.json", MAX_RUN_META_BYTES
    )
    worker_ok = False
    finished_ok = False
    if run_state == "ok":
        try:
            run_meta = json.loads(run_bytes.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            run_meta = None
        if isinstance(run_meta, dict):
            worker_ok = _has_valid_worker(run_meta.get("worker"))
            finished_ok = _is_finished(run_meta.get("finished"))

    exit_state, exit_bytes, _ = _read_child_bounded(run_dir, run_dir_resolved, "exit.txt", MAX_EXIT_BYTES)
    worker_exit: int | None = None
    if exit_state == "ok":
        try:
            text_exit = exit_bytes.decode("utf-8-sig").strip()
            if text_exit and re.fullmatch(r"-?\d+", text_exit):
                worker_exit = int(text_exit)
        except (UnicodeDecodeError, ValueError):
            worker_exit = None

    stderr_state, stderr_bytes, _ = _read_child_bounded(
        run_dir, run_dir_resolved, "stderr.txt", MAX_STDERR_BYTES, tail=True
    )
    events_state, events_bytes, events_truncated = _read_child_bounded(
        run_dir, run_dir_resolved, "events.jsonl", MAX_EVENTS_TAIL_BYTES, tail=True
    )

    reported_code = worker_exit if worker_exit is not None else outer_code

    if "link" in (run_state, exit_state, stderr_state, events_state):
        return RunResult(code=reported_code, status="refused", output=b"")

    events_info = (
        _inspect_events_tail(events_bytes, events_truncated)
        if events_state == "ok"
        else {
            "last_is_result": False,
            "found_result": False,
            "result_dict": False,
            "status": None,
            "denied": False,
            "result_error": False,
            "trailing_error": False,
            "tail_corrupt": False,
            "hints": b"",
        }
    )

    if events_info["found_result"] and events_info["denied"]:
        return RunResult(code=reported_code, status="refused", output=b"")

    res_status = events_info["status"]
    res_status_low = res_status.strip().lower() if isinstance(res_status, str) else ""

    if res_status_low:
        if res_status_low in _QUOTA_RESULT_STATUSES:
            return RunResult(code=reported_code, status="quota", output=b"")
        if res_status_low in _REFUSED_RESULT_STATUSES:
            return RunResult(code=reported_code, status="refused", output=b"")
        if res_status_low in _TIMEOUT_RESULT_STATUSES:
            return RunResult(code=reported_code, status="timeout", output=b"")
        status_issue = _classify_explicit_issue(res_status_low)
        if status_issue is not None:
            return RunResult(code=reported_code, status=status_issue, output=b"")

    stderr_issue = _classify_explicit_issue(stderr_bytes) if stderr_state == "ok" else None
    if stderr_issue is not None:
        return RunResult(code=reported_code, status=stderr_issue, output=b"")

    succeeded = (
        outer_code == 0
        and worker_ok
        and finished_ok
        and worker_exit == 0
        and stderr_state in ("ok", "missing")
        and events_state == "ok"
        and events_info["last_is_result"]
        and events_info["found_result"]
        and events_info["result_dict"]
        and not events_info["denied"]
        and not events_info["result_error"]
        and not events_info["trailing_error"]
        and not events_info["tail_corrupt"]
        and res_status_low in _SUCCESS_RESULT_STATUSES
    )
    if succeeded:
        return RunResult(code=0, status="ok", output=b"")

    combined_hints = b"\n".join(
        chunk for chunk in (events_info["hints"], stderr_bytes, outer_output) if chunk
    )[:MAX_OUTPUT_CAPTURE]
    return RunResult(code=reported_code, status=_classify_failure_hints(combined_hints), output=b"")


def _safe_handle_name(handle: str) -> bool:
    return (
        isinstance(handle, str)
        and handle.startswith("d-")
        and len(handle) > 2
        and "/" not in handle
        and "\\" not in handle
        and ".." not in handle
        and "\x00" not in handle
        and Path(handle).name == handle
    )


def verify_and_stamp_pairing(store, handle: str, key: bytes) -> tuple[bool, tuple | None]:
    """Verify real pairing authorization and return a non-sensitive local re-check stamp (no raw key)."""
    if store is None or not _safe_handle_name(handle):
        return False, None
    valid_fn = getattr(store, "valid", None)
    if not callable(valid_fn):
        return False, None
    try:
        if not valid_fn(handle, key):
            return False, None
        unchanged_fn = getattr(store, "unchanged", None)
        if callable(unchanged_fn) and not unchanged_fn():
            return False, None
    except Exception:
        return False, None

    pairs_root = getattr(store, "pairs", None)
    if pairs_root is not None:
        try:
            root = Path(pairs_root).resolve(strict=True)
            pair_file = root / handle
            if _is_link_or_junction(pair_file) or not pair_file.is_file():
                return False, None
            resolved = pair_file.resolve(strict=True)
            if os.path.normcase(str(resolved.parent)) != os.path.normcase(str(root)):
                return False, None
            st = os.lstat(resolved)
            return True, ("file", st.st_size, st.st_mtime_ns)
        except OSError:
            return False, None

    for method_name in ("paired", "has_pair", "is_paired"):
        method = getattr(store, method_name, None)
        if callable(method):
            try:
                if bool(method(handle)):
                    return True, ("method", method_name)
                return False, None
            except Exception:
                return False, None

    try:
        if bool(valid_fn(handle, b"\x01")):
            return True, ("valid-sentinel",)
    except Exception:
        pass

    key_fn = getattr(store, "key", None)
    if callable(key_fn) and isinstance(key, (bytes, bytearray)) and key:
        salt = os.urandom(16)
        mac = hashlib.blake2b(bytes(key), key=salt, digest_size=32).digest()
        return True, ("key-mac", salt, mac)

    return True, ("store-only",)


def make_pairing_verifier(store, handle: str, guard, stamp: tuple | None):
    """Build a lightweight re-verification callback retaining NO raw key and NO Session object."""
    if store is None or not _safe_handle_name(handle) or stamp is None:
        return lambda: False

    mode = stamp[0]

    def _verify() -> bool:
        if guard is not None and getattr(guard, "disqualified", False):
            return False
        unchanged_fn = getattr(store, "unchanged", None)
        if callable(unchanged_fn):
            try:
                if not unchanged_fn():
                    return False
            except Exception:
                return False

        if mode == "file":
            _, expected_size, expected_mtime_ns = stamp
            pairs_root = getattr(store, "pairs", None)
            if pairs_root is None:
                return False
            try:
                root = Path(pairs_root).resolve(strict=True)
                pair_file = root / handle
                if _is_link_or_junction(pair_file) or not pair_file.is_file():
                    return False
                resolved = pair_file.resolve(strict=True)
                if os.path.normcase(str(resolved.parent)) != os.path.normcase(str(root)):
                    return False
                st = os.lstat(resolved)
                return st.st_size == expected_size and st.st_mtime_ns == expected_mtime_ns
            except OSError:
                return False

        if mode == "method":
            method = getattr(store, stamp[1], None)
            if not callable(method):
                return False
            try:
                return bool(method(handle))
            except Exception:
                return False

        if mode == "valid-sentinel":
            valid_fn = getattr(store, "valid", None)
            if not callable(valid_fn):
                return False
            try:
                return bool(valid_fn(handle, b"\x01"))
            except Exception:
                return False

        if mode == "key-mac":
            _, salt, expected_mac = stamp
            key_fn = getattr(store, "key", None)
            if not callable(key_fn):
                return False
            try:
                current = key_fn(handle)
                if not isinstance(current, (bytes, bytearray)) or not current:
                    return False
                digest = hashlib.blake2b(bytes(current), key=salt, digest_size=32).digest()
                return hmac.compare_digest(digest, expected_mac)
            except Exception:
                return False

        return False

    return _verify


def _bounded_timeout(value: float, fallback: float) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return fallback
    if not math.isfinite(parsed):
        return fallback
    return max(0.05, parsed)


class Advisor:
    """Single-concurrency, bounded-queue, zero-wait read-only diagnostic branch."""

    def __init__(
        self,
        host,
        *,
        runner=None,
        max_queue: int = 4,
        timeout: float | None = None,
        total_timeout: float | None = None,
        round_window: float = 25.0,
        cooldown_failed: float = 60.0,
        cooldown_timeout: float = 90.0,
        cooldown_refused: float = 180.0,
        cooldown_quota: float = 300.0,
        cooldown_missing: float = 300.0,
        clock=time.monotonic,
        job_factory=None,
        panel_root: Path | str | None = None,
        progress_window_check=None,
        progress_launcher=None,
        progress_wait_timeout: float = DEFAULT_PROGRESS_WAIT_TIMEOUT,
        progress_poll_interval: float = DEFAULT_PROGRESS_POLL_INTERVAL,
    ):
        self.host = host
        self._runner = runner
        self.max_queue = max(1, int(max_queue))
        if timeout is None and total_timeout is None:
            self.timeout = DEFAULT_TIMEOUT
            self.total_timeout = DEFAULT_TOTAL_TIMEOUT
        elif timeout is not None and total_timeout is None:
            self.timeout = _bounded_timeout(timeout, DEFAULT_TOTAL_TIMEOUT)
            self.total_timeout = self.timeout
        elif timeout is None and total_timeout is not None:
            self.total_timeout = _bounded_timeout(total_timeout, DEFAULT_TOTAL_TIMEOUT)
            self.timeout = min(DEFAULT_TIMEOUT, self.total_timeout)
        else:
            self.timeout = _bounded_timeout(timeout, DEFAULT_TIMEOUT)
            self.total_timeout = _bounded_timeout(total_timeout, DEFAULT_TOTAL_TIMEOUT)
        self._initial_timeout = self.timeout
        self.round_window = max(0.0, float(round_window))
        self._cooldowns = {
            "failed": max(0.0, float(cooldown_failed)),
            "timeout": max(0.0, float(cooldown_timeout)),
            "refused": max(0.0, float(cooldown_refused)),
            "quota": max(0.0, float(cooldown_quota)),
            "missing-pwsh": max(0.0, float(cooldown_missing)),
            "missing-script": max(0.0, float(cooldown_missing)),
            "missing-binary": max(0.0, float(cooldown_missing)),
        }
        self._clock = clock
        self._job_factory = _WinJob if job_factory is None else job_factory
        self._panel_root = None if panel_root is None else Path(panel_root)
        self._progress_window_check = (
            progress_window_exists if progress_window_check is None else progress_window_check
        )
        self._progress_launcher = (
            _launch_progress_process if progress_launcher is None else progress_launcher
        )
        self._progress_wait_timeout = max(0.0, float(progress_wait_timeout))
        self._progress_poll_interval = max(0.005, float(progress_poll_interval))
        self._progress_lock: asyncio.Lock | None = None
        self._progress_proc = None
        self._progress_waited = False
        self._serving = False
        self._closed = False
        self._queue: deque[tuple[dict, object, bytes | None]] = deque()
        self._worker: asyncio.Task | None = None
        self._seen_flows: OrderedDict[int, float] = OrderedDict()
        self._seen_rounds: OrderedDict[bytes, float] = OrderedDict()
        self._cooldown_until = 0.0
        self._active_proc: asyncio.subprocess.Process | None = None
        self._active_job: _WinJob | None = None
        self._active_dir: Path | None = None
        self._active_flow: int | None = None
        self._active_round: bytes | None = None

    @property
    def active(self) -> bool:
        return self._serving and not self._closed

    def activate(self, *, require_windows: bool = True) -> bool:
        """Enable only during formal Windows host serve() with advisor.enabled == '1'."""
        if self._closed:
            self._serving = False
            return False
        if require_windows and os.name != "nt":
            self._serving = False
            return False
        self._serving = marker_enabled(self.host.path)
        return self._serving

    def _record(self, status: str, *, flow: int = 0, stage: str | None = None,
                code: int | None = None, ms: int | None = None):
        clean_status = status if status in ALLOWED_STATUSES else "failed"
        extra: dict[str, object] = {}
        if type(flow) is int and flow > 0:
            extra["flow"] = flow
        if isinstance(stage, str) and stage in ALLOWED_STAGES:
            extra["stage"] = stage
        if type(code) is int:
            extra["code"] = code
        if type(ms) is int and ms >= 0:
            extra["ms"] = ms
        with contextlib.suppress(Exception):
            self.host.note("advisor", clean_status, **extra)

    def _effective_timeout(self) -> float:
        if self.timeout != self._initial_timeout:
            return _bounded_timeout(self.timeout, DEFAULT_TOTAL_TIMEOUT)
        return _bounded_timeout(self.total_timeout, DEFAULT_TOTAL_TIMEOUT)

    def _record_start(self, *, flow: int = 0, stage: str | None = None, trigger: str | None = None):
        extra: dict[str, object] = {}
        if type(flow) is int and flow > 0:
            extra["flow"] = flow
        if isinstance(stage, str) and stage in ALLOWED_STAGES:
            extra["stage"] = stage
        if isinstance(trigger, str) and trigger in ALLOWED_TRIGGERS:
            extra["trigger"] = trigger
        with contextlib.suppress(Exception):
            self.host.note("advisor-start", "started", **extra)

    def _is_flow_inflight(self, flow: int) -> bool:
        if self._active_flow == flow:
            return True
        return any(item[0].get("flow") == flow for item in self._queue)

    def _is_round_inflight(self, round_key: bytes | None) -> bool:
        if round_key is None:
            return False
        if self._active_round == round_key:
            return True
        return any(item[2] == round_key for item in self._queue)

    def _prune_seen(self, now: float):
        while self._seen_flows and len(self._seen_flows) > 256:
            self._seen_flows.popitem(last=False)
        while self._seen_rounds:
            _, stamp = next(iter(self._seen_rounds.items()))
            if len(self._seen_rounds) > 256 or now - stamp >= self.round_window:
                self._seen_rounds.popitem(last=False)
            else:
                break

    def reclaim_queued(self, flow: int, *, round_key: bytes | None = None) -> bool:
        """If flow's diagnostic is still queued (unexecuted), drop it and release round dedup for takeover."""
        if self._closed or type(flow) is not int or flow <= 0:
            return False
        kept: deque[tuple[dict, object, bytes | None]] = deque()
        reclaimed = False
        entry_round: bytes | None = None
        while self._queue:
            item = self._queue.popleft()
            if not reclaimed and item[0].get("flow") == flow:
                reclaimed = True
                entry_round = item[2]
                continue
            kept.append(item)
        self._queue = kept
        if reclaimed:
            self._seen_flows.pop(flow, None)
            if entry_round is not None:
                self._seen_rounds.pop(entry_round, None)
            if round_key is not None:
                self._seen_rounds.pop(round_key, None)
        return reclaimed

    def submit(self, snapshot: dict, *, round_key: bytes | None = None, verify=None) -> str:
        """Non-blocking, zero-wait entry point for one verified connection round."""
        try:
            if self._closed:
                return "closed"
            if not self._serving:
                return "disabled"
            now = self._clock()
            self._prune_seen(now)
            try:
                clean = sanitize_snapshot(snapshot)
            except Exception:
                self._record("invalid")
                return "invalid"

            flow = clean["flow"]
            if self._is_flow_inflight(flow) or flow in self._seen_flows:
                return "duplicate"
            if round_key is not None and (
                self._is_round_inflight(round_key) or round_key in self._seen_rounds
            ):
                self._seen_flows[flow] = now
                return "duplicate"

            if now < self._cooldown_until:
                self._seen_flows[flow] = now
                if round_key is not None:
                    self._seen_rounds[round_key] = now
                self._record("cooldown", flow=flow, stage=clean["stage"])
                return "cooldown"

            if len(self._queue) >= self.max_queue:
                self._seen_flows[flow] = now
                if round_key is not None:
                    self._seen_rounds[round_key] = now
                self._record("queue-full", flow=flow, stage=clean["stage"])
                return "queue-full"

            self._seen_flows[flow] = now
            if round_key is not None:
                self._seen_rounds[round_key] = now
            self._queue.append((clean, verify, round_key))

            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                self._queue.pop()
                self._seen_flows.pop(flow, None)
                if round_key is not None:
                    self._seen_rounds.pop(round_key, None)
                return "closed"
            if self._worker is None or self._worker.done():
                self._worker = loop.create_task(self._drain())
            return "queued"
        except Exception:
            self._record("failed")
            return "failed"

    async def _drain(self):
        try:
            while self._queue and not self._closed:
                snapshot, verify, round_key = self._queue.popleft()
                flow = snapshot["flow"]
                self._active_flow = flow
                self._active_round = round_key
                try:
                    await self._execute_one(snapshot, verify)
                finally:
                    if self._active_flow == flow:
                        self._active_flow = None
                    if self._active_round == round_key:
                        self._active_round = None
        except asyncio.CancelledError:
            raise
        except Exception:
            self._record("failed")
        finally:
            if self._worker is asyncio.current_task():
                self._worker = None
            if self._queue and not self._closed and self._worker is None:
                with contextlib.suppress(RuntimeError):
                    self._worker = asyncio.get_running_loop().create_task(self._drain())

    def _enter_cooldown(self, status: str):
        delay = self._cooldowns.get(status, 0.0)
        if delay > 0:
            self._cooldown_until = max(self._cooldown_until, self._clock() + delay)

    def _kill_active(self):
        job = self._active_job
        self._active_job = None
        if job is not None:
            job.terminate()
        proc = self._active_proc
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError, OSError):
                proc.kill()

    def _cleanup_dir(self, path: Path | None):
        if path is None:
            return
        with contextlib.suppress(OSError):
            shutil.rmtree(path, ignore_errors=True)
        if self._active_dir == path:
            self._active_dir = None

    async def _check_progress_window(self) -> bool:
        try:
            return bool(await asyncio.to_thread(self._progress_window_check, PROGRESS_WINDOW_TITLE))
        except Exception:
            return False

    async def _wait_progress_visible(self, proc) -> bool:
        """Bounded, non-blocking wait for the shared progress window to become visible."""
        deadline = time.monotonic() + self._progress_wait_timeout
        poll_fn = getattr(proc, "poll", None) if proc is not None else None
        while not self._closed and self._serving:
            if await self._check_progress_window():
                return True
            if callable(poll_fn) and poll_fn() is not None:
                if self._progress_proc is proc:
                    self._progress_proc = None
                    self._progress_waited = False
                return await self._check_progress_window()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            await asyncio.sleep(min(self._progress_poll_interval, remaining))
        return False

    async def _ensure_progress_window(
        self,
        pwsh: Path,
        progress_path: Path,
        env: dict[str, str],
    ) -> str:
        """Reuse existing shared progress window or launch progress.ps1 once outside the diagnostic job."""
        if os.name != "nt" or self._closed or not self._serving:
            return "skipped"
        if self._progress_lock is None:
            self._progress_lock = asyncio.Lock()

        async with self._progress_lock:
            if self._closed or not self._serving:
                return "skipped"
            if await self._check_progress_window():
                return "reused"

            existing = self._progress_proc
            if existing is not None:
                poll_fn = getattr(existing, "poll", None)
                alive = callable(poll_fn) and poll_fn() is None
                if alive:
                    if self._progress_waited:
                        return "pending"
                    waited_ok = await self._wait_progress_visible(existing)
                    if self._progress_proc is existing:
                        self._progress_waited = True
                    return "waited" if waited_ok else "pending"
                self._progress_proc = None
                self._progress_waited = False

            cmd = build_progress_command(pwsh, progress_path)
            try:
                proc = await asyncio.to_thread(
                    self._progress_launcher,
                    cmd,
                    cwd=progress_path.parent,
                    env=env,
                )
            except Exception:
                return "failed"

            self._progress_proc = proc
            self._progress_waited = False
            waited_ok = await self._wait_progress_visible(proc)
            if self._progress_proc is proc:
                self._progress_waited = True
            return "launched" if waited_ok else "launched-timeout"

    async def _run_external(self, request: RunRequest, *, verify=None, on_start=None) -> RunResult:
        if os.name != "nt" or not self._serving or self._closed:
            return RunResult(code=None, status="refused")

        def _preflight():
            if not marker_enabled(self.host.path):
                return "refused", None, None, None, None
            pwsh = find_trusted_pwsh(self.host.path)
            if pwsh is None:
                return "missing-pwsh", None, None, None, None
            dispatch = find_dispatch_script()
            if dispatch is None:
                return "missing-script", None, None, None, None
            progress = find_progress_script(dispatch)
            if progress is None:
                try:
                    progress_cand = dispatch.resolve(strict=True).parent / "progress.ps1"
                    if os.path.lexists(progress_cand):
                        return "refused", None, None, None, None
                except OSError:
                    return "refused", None, None, None, None
            env = safe_subprocess_env()
            return "ok", pwsh, dispatch, progress, env

        pre_status, pwsh, dispatch, progress, env = await asyncio.to_thread(_preflight)
        if pre_status != "ok" or pwsh is None or dispatch is None or env is None:
            return RunResult(code=None, status=pre_status)

        if self._closed or not self._serving:
            return RunResult(code=None, status="refused")

        if verify is not None:
            try:
                ok = await asyncio.to_thread(verify)
            except Exception:
                ok = False
            if not ok or self._closed:
                return RunResult(code=None, status="revoked")

        cmd = build_command(pwsh, dispatch, request.prompt, name=request.window_name)

        if progress is not None:
            ui_state = await self._ensure_progress_window(pwsh, progress, env)
            if self._closed or not self._serving:
                return RunResult(code=None, status="refused")
            if ui_state in ("launched", "launched-timeout", "waited"):
                if not await asyncio.to_thread(marker_enabled, self.host.path):
                    return RunResult(code=None, status="refused")
                if verify is not None:
                    try:
                        ok = await asyncio.to_thread(verify)
                    except Exception:
                        ok = False
                    if not ok or self._closed:
                        return RunResult(code=None, status="revoked")

        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

        job = self._job_factory()
        if not getattr(job, "handle", None):
            with contextlib.suppress(Exception):
                job.close()
            return RunResult(code=None, status="failed")

        proc = None
        started_wall = time.time()
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                cwd=str(request.cwd),
                env=env,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                creationflags=flags,
            )
            self._active_proc = proc
            assigned = False
            if proc.pid:
                with contextlib.suppress(Exception):
                    assigned = bool(job.assign(proc.pid))
            if not assigned:
                if proc.returncode is None:
                    with contextlib.suppress(ProcessLookupError, OSError):
                        proc.kill()
                    with contextlib.suppress(Exception):
                        await asyncio.wait_for(proc.wait(), timeout=2.0)
                return RunResult(code=None, status="failed")
            self._active_job = job
            if callable(on_start):
                on_start()

            async def collect():
                out, err = await asyncio.gather(
                    _drain_stream(proc.stdout),
                    _drain_stream(proc.stderr),
                )
                code = await proc.wait()
                return code, out + b"\n" + err

            code, sample = await asyncio.wait_for(collect(), timeout=self._effective_timeout())
            finished_wall = time.time()
            panel_root = self._panel_root
            if panel_root is None:
                temp_base = env.get("TEMP") or env.get("TMP") or tempfile.gettempdir()
                panel_root = Path(temp_base) / "DIANNOW-Panel"
            return await asyncio.to_thread(
                verify_panel_run,
                panel_root,
                int(proc.pid or 0),
                request.window_name,
                request.prompt,
                started_wall,
                finished_wall,
                int(code),
                sample[:MAX_OUTPUT_CAPTURE],
            )
        except (TimeoutError, asyncio.TimeoutError):
            self._kill_active()
            if proc is not None and proc.returncode is None:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
            raise
        except asyncio.CancelledError:
            self._kill_active()
            if proc is not None and proc.returncode is None:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
            raise
        finally:
            if proc is not None and proc.returncode is None:
                if self._active_job is job:
                    self._kill_active()
                else:
                    with contextlib.suppress(ProcessLookupError, OSError):
                        proc.kill()
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(proc.wait(), timeout=1.0)
            if self._active_proc is proc:
                self._active_proc = None
            if self._active_job is job:
                self._active_job = None
            with contextlib.suppress(Exception):
                job.close()

    async def _execute_one(self, snapshot: dict, verify):
        flow = snapshot["flow"]
        stage = snapshot["stage"]
        trigger = snapshot["trigger"]
        if self._closed or not self._serving:
            return
        if self._runner is None and not await asyncio.to_thread(marker_enabled, self.host.path):
            self._serving = False
            return
        if self._clock() < self._cooldown_until:
            self._record("cooldown", flow=flow, stage=stage)
            return
        if verify is not None:
            try:
                ok = await asyncio.to_thread(verify)
            except Exception:
                ok = False
            if not ok or self._closed:
                self._record("revoked", flow=flow, stage=stage)
                return

        prompt = render_prompt(snapshot)
        isolated = Path(await asyncio.to_thread(tempfile.mkdtemp, prefix="diannow-advisor-"))
        self._active_dir = isolated
        started = self._clock()
        try:
            request = RunRequest(
                prompt=prompt,
                snapshot=snapshot,
                window_name=WINDOW_NAME,
                cwd=isolated,
            )
            if self._runner is not None:
                self._record_start(flow=flow, stage=stage, trigger=trigger)
                result = await asyncio.wait_for(
                    self._runner(request),
                    timeout=self._effective_timeout(),
                )
                if not isinstance(result, RunResult):
                    result = RunResult(code=0 if result is None else int(result))
            else:
                result = await self._run_external(
                    request,
                    verify=verify,
                    on_start=lambda: self._record_start(flow=flow, stage=stage, trigger=trigger),
                )
            elapsed = max(0, round((self._clock() - started) * 1000))
            status = classify_result(result.code, result.status, result.output)
            if status not in ("ok", "revoked"):
                self._enter_cooldown(status)
            self._record(status, flow=flow, stage=stage, code=result.code, ms=elapsed)
        except (TimeoutError, asyncio.TimeoutError):
            elapsed = max(0, round((self._clock() - started) * 1000))
            self._enter_cooldown("timeout")
            self._record("timeout", flow=flow, stage=stage, ms=elapsed)
        except asyncio.CancelledError:
            raise
        except Exception:
            elapsed = max(0, round((self._clock() - started) * 1000))
            self._enter_cooldown("failed")
            self._record("failed", flow=flow, stage=stage, ms=elapsed)
        finally:
            try:
                await asyncio.to_thread(self._cleanup_dir, isolated)
            except BaseException:
                self._cleanup_dir(isolated)

    async def close(self):
        """Stop worker, drop queued work, terminate active subprocess tree, and clean temp dir."""
        self._closed = True
        self._serving = False
        self._queue.clear()
        self._kill_active()
        worker = self._worker
        if worker is not None and not worker.done():
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
        self._worker = None
        self._active_flow = None
        self._active_round = None
        self._cleanup_dir(self._active_dir)
