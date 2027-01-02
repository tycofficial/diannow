"""Per-host single-device microphone block policy with irreversible lock digest."""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import re
import secrets
import threading
import unicodedata
from pathlib import Path

from .access import atom, pack
from .endpoints import Router
from .presence import label as presence_label

RULE_FILE = "mic-block-label.txt"
LOCK_FILE = "mic-block-lock.json"
MAX_RULE_CHARS = 24
MAX_RULE_BYTES = 512
BLOCKED_ERROR = "这台设备已被主机停用麦克风"

_HEX32 = re.compile(r"^[0-9a-f]{32}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")


def _digest(kind: str, salt: str, value: str) -> str:
    data = f"diannow-pro/mic-block/{kind}/v1|{salt}|{value}".encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def device_token(device: str) -> str:
    return hashlib.sha256(f"diannow-pro/mic-router/v1|{device}".encode("utf-8")).hexdigest()


def parse_rule(raw: bytes) -> str:
    if not raw or len(raw) > MAX_RULE_BYTES:
        return ""
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return ""
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) != 1:
        return ""
    cleaned = "".join(ch for ch in lines[0] if unicodedata.category(ch)[0] != "C")
    value = " ".join(cleaned.split()).strip()
    if not value or len(value) > MAX_RULE_CHARS:
        return ""
    return value


def read_rule(root: Path) -> str:
    path = Path(root) / RULE_FILE
    try:
        if path.is_symlink() or not path.is_file():
            return ""
        with path.open("rb") as handle:
            raw = handle.read(MAX_RULE_BYTES + 1)
    except OSError:
        return ""
    return parse_rule(raw)


def _paired_device(session) -> str:
    if not getattr(session, "authenticated", False) or getattr(session, "ended", False):
        return ""
    device = getattr(session, "device", "")
    if not isinstance(device, str) or not device.startswith("d-") or len(device) <= 2:
        return ""
    return device


def _candidate_label(session) -> str:
    name = presence_label(getattr(session, "display_name", ""))
    if name:
        return name
    form = getattr(session, "form", "")
    return form.strip() if isinstance(form, str) else ""


def _file_exists(path: Path) -> bool:
    try:
        return path.exists() or path.is_symlink()
    except OSError:
        return False


def _note(session, status: str) -> None:
    host = getattr(session, "host", None)
    note = getattr(host, "note", None)
    if callable(note):
        flow = getattr(getattr(session, "connection", None), "flow", 0)
        note("mic-policy", status, flow=flow)


def _bind_router(session) -> None:
    device = _paired_device(session)
    owner = getattr(session, "owner", None)
    router = getattr(getattr(session, "host", None), "router", None)
    bind = getattr(router, "bind", None)
    if device and owner and callable(bind):
        bind(owner, device_token(device))


class MicPolicy:
    """Binds at most one matched paired device digest per host and active rule."""

    def __init__(self, root: Path | str):
        self.root = Path(root)
        self.lock_file = self.root / LOCK_FILE
        self.lock = threading.RLock()
        self._rule_cf = ""
        self._lock_record = None
        self.sync()

    def _load_lock(self):
        try:
            if self.lock_file.is_symlink() or not self.lock_file.is_file():
                return None
            with self.lock_file.open("rb") as handle:
                raw = handle.read(MAX_RULE_BYTES + 1)
            if len(raw) > MAX_RULE_BYTES:
                return None
            data = json.loads(raw.decode("utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            return None
        if (not isinstance(data, dict)
                or set(data) != {"version", "salt", "rule", "device"}
                or type(data["version"]) is not int or data["version"] != 1
                or not isinstance(data["salt"], str) or not _HEX32.fullmatch(data["salt"])
                or not isinstance(data["rule"], str) or not _HEX64.fullmatch(data["rule"])
                or not isinstance(data["device"], str) or not _HEX64.fullmatch(data["device"])):
            return None
        return data

    def _clear_lock(self) -> None:
        self._lock_record = None
        with contextlib.suppress(OSError):
            self.lock_file.unlink(missing_ok=True)

    def sync(self):
        with self.lock:
            rule = read_rule(self.root)
            self._rule_cf = rule.casefold()
            if not self._rule_cf:
                if self._lock_record is not None or _file_exists(self.lock_file):
                    self._clear_lock()
                return "", None
            record = self._load_lock()
            if record is not None:
                expected = _digest("rule", record["salt"], self._rule_cf)
                if hmac.compare_digest(record["rule"], expected):
                    self._lock_record = record
                    return self._rule_cf, record
                self._clear_lock()
            elif _file_exists(self.lock_file):
                self._clear_lock()
            else:
                self._lock_record = None
            return self._rule_cf, None

    def check(self, session, *, lock_on_match: bool = False) -> bool:
        device = _paired_device(session)
        with self.lock:
            rule_cf, record = self.sync()
            if not rule_cf or not device:
                return False
            if record is not None:
                expected = _digest("device", record["salt"], device)
                return hmac.compare_digest(record["device"], expected)
            if not lock_on_match:
                return False
            current = getattr(session, "current", None)
            if callable(current) and not current():
                return False
            candidate = _candidate_label(session)
            if not candidate or rule_cf not in candidate.casefold():
                return False
            salt = secrets.token_hex(16)
            new_record = {
                "version": 1,
                "salt": salt,
                "rule": _digest("rule", salt, rule_cf),
                "device": _digest("device", salt, device),
            }
            atom(self.lock_file, pack(new_record))
            self._lock_record = new_record
            return True


def policy_for(host) -> MicPolicy | None:
    root = getattr(host, "path", None)
    if not root:
        return None
    target = Path(root)
    policy = getattr(host, "_mic_policy", None)
    if isinstance(policy, MicPolicy) and policy.root == target:
        return policy
    policy = MicPolicy(target)
    with contextlib.suppress(AttributeError):
        setattr(host, "_mic_policy", policy)
    return policy


def _reset_notified(session) -> None:
    if getattr(session, "_mic_blocked_sent", False):
        with contextlib.suppress(AttributeError):
            session._mic_blocked_sent = False


def is_blocked(session) -> bool:
    policy = policy_for(getattr(session, "host", None))
    if policy is None:
        return False
    blocked = policy.check(session, lock_on_match=False)
    if not blocked:
        _reset_notified(session)
    return blocked


async def _enforce_blocked(session, *, notify_always: bool) -> None:
    device = _paired_device(session)
    targets = [session]
    sessions = getattr(getattr(session, "host", None), "sessions", None)
    if device and isinstance(sessions, dict):
        for other in tuple(sessions.values()):
            if other is not session and _paired_device(other) == device:
                targets.append(other)
    for target in targets:
        had_mic = False
        audio = getattr(target, "audio", None)
        current_in = getattr(audio, "input", None)
        if audio is not None and current_in is not None and getattr(current_in, "role", None) == "mic":
            had_mic = True
            await audio.set("mic", False)
        if notify_always or had_mic or not getattr(target, "_mic_blocked_sent", False):
            send = getattr(target, "send", None)
            if callable(send):
                send(dict(event="micBlocked", blocked=True, text=BLOCKED_ERROR))
            with contextlib.suppress(AttributeError):
                target._mic_blocked_sent = True


async def on_identified(session) -> bool:
    _bind_router(session)
    policy = policy_for(getattr(session, "host", None))
    if policy is None:
        return False
    if not policy.check(session, lock_on_match=True):
        _reset_notified(session)
        return False
    await _enforce_blocked(session, notify_always=False)
    _note(session, "blocked")
    return True


async def handle_audio(session, enabled: bool):
    if not enabled:
        await session.audio.set("mic", False)
        return session.audio.report()
    _bind_router(session)
    policy = policy_for(getattr(session, "host", None))
    if policy is not None and policy.check(session, lock_on_match=True):
        await _enforce_blocked(session, notify_always=True)
        _note(session, "blocked")
        raise RuntimeError(BLOCKED_ERROR)
    _reset_notified(session)
    try:
        await session.audio.set("mic", True)
    except Router.BusyError:
        _note(session, "busy")
        raise
    _note(session, "allowed")
    return session.audio.report()
