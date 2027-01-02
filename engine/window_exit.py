"""Safe, session-scoped single-window close (WM_CLOSE) and exact-process end.

Security invariants:
- Only authenticated sessions that currently hold control authority may operate.
- Clients pass only the latest unguessable window reference (and a short-lived
  one-time confirmation token for force termination). Client-supplied PIDs,
  handles, executable paths, or commands are strictly rejected.
- Every action re-verifies HWND validity, window PID/class, process creation
  time, executable path, same Windows user SID, same interactive session ID,
  integrity/elevation level, and protection denylists (critical OS processes,
  security/AV/PPL components, Windows shell, and the remote-control host).
- Never escalates privileges. Force termination opens and verifies the single
  exact target process handle right before calling TerminateProcess, never
  terminating by image name or across sibling processes.
"""
from __future__ import annotations

import asyncio
import ctypes as c
import os
import re
import secrets
import sys
import time
from ctypes import wintypes as w
from dataclasses import dataclass
from pathlib import PureWindowsPath

from . import windows as win

WM_CLOSE = 0x0010
GA_ROOT = 2

PROCESS_TERMINATE = 0x0001
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
SYNCHRONIZE = 0x00100000

TOKEN_QUERY = 0x0008
TOKEN_USER = 1
TOKEN_SESSION_ID = 12
TOKEN_ELEVATION = 20
TOKEN_INTEGRITY_LEVEL = 25

PROCESS_BASIC_INFORMATION_CLASS = 0
PROCESS_PROTECTION_INFORMATION_CLASS = 61
STATUS_SUCCESS = 0
STATUS_INVALID_INFO_CLASS = 0xC0000003

WAIT_OBJECT_0 = 0x00000000

SECURITY_MANDATORY_SYSTEM_RID = 0x4000

CONFIRM_TTL_SECONDS = 18.0
CLOSE_WAIT_SECONDS = 0.32
CLOSE_POLL_SECONDS = 0.04
TERMINATE_WAIT_MS = 1500
MAX_AFFECTED_TITLES = 6

REF_RE = re.compile(r"^[0-9a-f]{20,64}$")
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{24,128}$")

# Well-known Windows service SIDs: S-1-5-18 (SYSTEM), S-1-5-19 (LocalService), S-1-5-20 (NetworkService).
SYSTEM_SIDS = frozenset((
    b"\x01\x01\x00\x00\x00\x00\x00\x05\x12\x00\x00\x00",
    b"\x01\x01\x00\x00\x00\x00\x00\x05\x13\x00\x00\x00",
    b"\x01\x01\x00\x00\x00\x00\x00\x05\x14\x00\x00\x00",
))

CRITICAL_EXECUTABLES = frozenset((
    "idle",
    "system",
    "registry",
    "memory compression",
    "secure system",
    "smss.exe",
    "csrss.exe",
    "wininit.exe",
    "winlogon.exe",
    "services.exe",
    "lsass.exe",
    "lsaiso.exe",
    "svchost.exe",
    "dwm.exe",
    "fontdrvhost.exe",
    "sihost.exe",
    "ctfmon.exe",
    "conhost.exe",
    "spoolsv.exe",
    "dashost.exe",
    "dllhost.exe",
    "rundll32.exe",
    "taskhostw.exe",
    "taskhost.exe",
    "runtimebroker.exe",
    "wudfhost.exe",
    "wmiprvse.exe",
    "audiodg.exe",
    "logonui.exe",
    "lockapp.exe",
    "consent.exe",
    "credentialuibroker.exe",
    "userinit.exe",
    "werfault.exe",
    "trustedinstaller.exe",
    "tiworker.exe",
    "wuauclt.exe",
    "usocoreworker.exe",
    "mousocoreworker.exe",
    "systemsettings.exe",
    "systemsettingsbroker.exe",
    "taskmgr.exe",
    "mmc.exe",
    "regedit.exe",
    "control.exe",
    "vmmem",
    "vmmemwsl",
))

SECURITY_EXECUTABLES = frozenset((
    "msmpeng.exe",
    "mpdefendercoreservice.exe",
    "nissrv.exe",
    "mpcmdrun.exe",
    "msseces.exe",
    "securityhealthservice.exe",
    "securityhealthsystray.exe",
    "securityhealthhost.exe",
    "sechealthui.exe",
    "smartscreen.exe",
    "sgrmbroker.exe",
    "mdcoresvc.exe",
    "senseir.exe",
    "mssense.exe",
    "sensecncproxy.exe",
    "windowsdefender.exe",
    "avp.exe",
    "avpui.exe",
    "ksde.exe",
    "360tray.exe",
    "360safe.exe",
    "zhudongfangyu.exe",
    "360sd.exe",
    "360rp.exe",
    "hipsdaemon.exe",
    "hipstray.exe",
    "usysdiag.exe",
    "wsctrl.exe",
    "wsctrlsvc.exe",
    "qqpctray.exe",
    "qqpcrtp.exe",
    "qqpccore.exe",
    "avastui.exe",
    "avastsvc.exe",
    "avgui.exe",
    "avgsvc.exe",
    "bdagent.exe",
    "vsserv.exe",
    "bdservicehost.exe",
    "egui.exe",
    "ekrn.exe",
    "mcshield.exe",
    "mfevtps.exe",
    "mfemms.exe",
    "nortonsecurity.exe",
    "ns.exe",
    "ccsvchst.exe",
    "csfalconservice.exe",
    "csfalconcontainer.exe",
    "sentinelagent.exe",
    "sentinelone.exe",
    "mbamservice.exe",
    "mbamtray.exe",
    "sophosui.exe",
    "sophoshealth.exe",
    "sedservice.exe",
))

SECURITY_PATH_MARKERS = (
    "\\windows defender\\",
    "\\microsoft\\windows defender\\",
    "\\microsoft.sechealthui_",
    "\\microsoft.windows.sechealthui_",
    "\\system32\\securityhealth",
)

SHELL_EXECUTABLES = frozenset((
    "explorer.exe",
    "shellexperiencehost.exe",
    "startmenuexperiencehost.exe",
    "searchhost.exe",
    "searchapp.exe",
    "searchui.exe",
    "searchindexer.exe",
    "textinputhost.exe",
    "inputapp.exe",
    "tabtip.exe",
    "osk.exe",
    "widgets.exe",
    "widgetservice.exe",
    "crossdeviceresume.exe",
    "phoneexperiencehost.exe",
    "pickerhost.exe",
    "openwith.exe",
    "screenclippinghost.exe",
    "shellhost.exe",
    "applicationframehost.exe",
    "dwm.exe",
    "sihost.exe",
))

SHELL_CLASSES = frozenset((
    "progman",
    "workerw",
    "shell_traywnd",
    "shell_secondarytraywnd",
    "notifyiconoverflowwindow",
    "tasklistthumbnailwnd",
    "windows.ui.core.corewindow",
    "xamlexplorerhostislandwindow",
    "dv2controlhost",
    "multitaskingviewframe",
))

SELF_LAUNCHER_EXECUTABLES = frozenset((
    "python.exe",
    "pythonw.exe",
    "py.exe",
    "pyw.exe",
))

H, P, U, I, B = win.H, win.P, win.U, win.I, win.B
advapi32 = c.WinDLL("advapi32", use_last_error=True)
ntdll = c.WinDLL("ntdll", use_last_error=True)

_get_current_process = win.entry(win.kernel, "GetCurrentProcess", H)
_get_process_id = win.entry(win.kernel, "GetProcessId", U, H)
_get_process_times = win.entry(win.kernel, "GetProcessTimes", B, H, P, P, P, P)
_pid_to_session_id = win.entry(win.kernel, "ProcessIdToSessionId", B, U, P)
_terminate_process = win.entry(win.kernel, "TerminateProcess", B, H, U)
_wait_single = win.entry(win.kernel, "WaitForSingleObject", U, H, U)
_is_process_critical = (
    win.entry(win.kernel, "IsProcessCritical", B, H, P)
    if hasattr(win.kernel, "IsProcessCritical")
    else None
)

_open_process_token = win.entry(advapi32, "OpenProcessToken", B, H, U, P)
_get_token_info = win.entry(advapi32, "GetTokenInformation", B, H, U, P, U, P)
_is_valid_sid = win.entry(advapi32, "IsValidSid", B, P)
_get_length_sid = win.entry(advapi32, "GetLengthSid", U, P)
_get_sid_sub_auth_count = win.entry(advapi32, "GetSidSubAuthorityCount", c.POINTER(c.c_ubyte), P)
_get_sid_sub_auth = win.entry(advapi32, "GetSidSubAuthority", c.POINTER(U), P, U)
_nt_query_info = (
    win.entry(ntdll, "NtQueryInformationProcess", U, H, U, P, U, P)
    if hasattr(ntdll, "NtQueryInformationProcess")
    else None
)


class _FileTime(c.Structure):
    _fields_ = [("low", w.DWORD), ("high", w.DWORD)]


class _SidAndAttributes(c.Structure):
    _fields_ = [("sid", c.c_void_p), ("attributes", w.DWORD)]


class _TokenElevation(c.Structure):
    _fields_ = [("elevated", w.DWORD)]


class _ProcessBasicInfo(c.Structure):
    _fields_ = [
        ("exit_status", w.LONG),
        ("peb", c.c_void_p),
        ("affinity", c.c_size_t),
        ("base_priority", w.LONG),
        ("pid", c.c_size_t),
        ("parent_pid", c.c_size_t),
    ]


@dataclass(frozen=True)
class ProcessInfo:
    pid: int
    creation_time: int
    session_id: int | None
    token_session_id: int | None
    user_sid: bytes | None
    elevated: bool | None
    integrity: int | None
    is_critical: bool | None
    is_protected: bool | None
    image_path: str
    image_name: str
    parent_pid: int | None = None
    frozen: bool = False


@dataclass(frozen=True)
class WindowSnapshot:
    app: win.App
    info: ProcessInfo | None
    can_close: bool
    can_terminate: bool
    deny_reason: str = ""


@dataclass(frozen=True)
class CatalogueEntry:
    ref: str
    app: win.App
    info: ProcessInfo | None
    can_close: bool
    can_terminate: bool
    deny_reason: str = ""
    same_process_count: int = 1

    def describe(self) -> dict:
        data = dict(
            canClose=self.can_close,
            canTerminate=self.can_terminate,
            sameProcessCount=self.same_process_count,
        )
        if not self.can_close and self.deny_reason:
            data["exitReason"] = self.deny_reason
        return data


@dataclass(frozen=True)
class PendingEnd:
    token: str
    expires_at: float
    ref: str
    generation: int
    epoch: int | None
    hwnd: int
    pid: int
    creation_time: int
    user_sid: bytes
    session_id: int
    image_path: str
    window_kind: str
    app_name: str
    title: str
    affected_count: int


class _SessionState:
    def __init__(self):
        self.generation = 0
        self.choices_ref = None
        self.epoch = None
        self.records: dict[str, CatalogueEntry] = {}
        self.used_refs: set[str] = set()
        self.pending: PendingEnd | None = None


def _short(text: str, limit: int = 28) -> str:
    clean = " ".join((text or "").split())
    if len(clean) <= limit:
        return clean
    return clean[: max(1, limit - 1)] + "…"


def _filetime_int(ft: _FileTime) -> int:
    return (int(ft.high) << 32) | int(ft.low)


def _image_path_from_handle(handle) -> str:
    buf = c.create_unicode_buffer(1024)
    size = U(len(buf))
    if not win.image_path(handle, 0, buf, c.byref(size)):
        return ""
    return buf.value


def _creation_time_from_handle(handle) -> int:
    created, exited, kernel_t, user_t = _FileTime(), _FileTime(), _FileTime(), _FileTime()
    if not _get_process_times(handle, c.byref(created), c.byref(exited), c.byref(kernel_t), c.byref(user_t)):
        return 0
    return _filetime_int(created)


def _session_id_for_pid(pid: int) -> int | None:
    sid = U()
    if not _pid_to_session_id(pid, c.byref(sid)):
        return None
    return int(sid.value)


def _token_user_sid(token) -> bytes | None:
    needed = U()
    _get_token_info(token, TOKEN_USER, None, 0, c.byref(needed))
    if not needed.value or needed.value > 65536:
        return None
    buf = c.create_string_buffer(needed.value)
    if not _get_token_info(token, TOKEN_USER, buf, needed.value, c.byref(needed)):
        return None
    tu = _SidAndAttributes.from_buffer(buf)
    if not tu.sid or not _is_valid_sid(tu.sid):
        return None
    length = _get_length_sid(tu.sid)
    if not length or length > 256:
        return None
    return c.string_at(tu.sid, length)


def _token_session_id(token) -> int | None:
    sid = U()
    needed = U()
    if not _get_token_info(token, TOKEN_SESSION_ID, c.byref(sid), c.sizeof(sid), c.byref(needed)):
        return None
    return int(sid.value)


def _token_elevation(token) -> bool | None:
    elev = _TokenElevation()
    needed = U()
    if not _get_token_info(token, TOKEN_ELEVATION, c.byref(elev), c.sizeof(elev), c.byref(needed)):
        return None
    return bool(elev.elevated)


def _token_integrity(token) -> int | None:
    needed = U()
    _get_token_info(token, TOKEN_INTEGRITY_LEVEL, None, 0, c.byref(needed))
    if not needed.value or needed.value > 65536:
        return None
    buf = c.create_string_buffer(needed.value)
    if not _get_token_info(token, TOKEN_INTEGRITY_LEVEL, buf, needed.value, c.byref(needed)):
        return None
    label = _SidAndAttributes.from_buffer(buf)
    if not label.sid or not _is_valid_sid(label.sid):
        return None
    count_ptr = _get_sid_sub_auth_count(label.sid)
    if not count_ptr or count_ptr.contents.value == 0:
        return None
    rid_ptr = _get_sid_sub_auth(label.sid, count_ptr.contents.value - 1)
    if not rid_ptr:
        return None
    return int(rid_ptr.contents.value)


def _is_critical_handle(handle) -> bool | None:
    if _is_process_critical is None:
        return None
    flag = w.BOOL()
    if not _is_process_critical(handle, c.byref(flag)):
        return None
    return bool(flag.value)


def _is_protected_handle(handle) -> bool | None:
    if _nt_query_info is None:
        return None
    prot = c.c_ubyte(0)
    returned = U()
    status = _nt_query_info(handle, PROCESS_PROTECTION_INFORMATION_CLASS, c.byref(prot), 1, c.byref(returned))
    if status == STATUS_SUCCESS:
        return bool(prot.value & 0x07)
    if status == STATUS_INVALID_INFO_CLASS:
        return False
    return None


def _parent_pid_handle(handle) -> int | None:
    if _nt_query_info is None:
        return None
    info = _ProcessBasicInfo()
    returned = U()
    status = _nt_query_info(handle, PROCESS_BASIC_INFORMATION_CLASS, c.byref(info), c.sizeof(info), c.byref(returned))
    if status != STATUS_SUCCESS:
        return None
    return int(info.parent_pid)


class Win32Backend:
    """Isolated Win32 process/window inspection and action adapter."""

    def monotonic(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def list_windows(self) -> list[win.App]:
        return win.windows()

    def is_window(self, hwnd: int) -> bool:
        return bool(win.is_window(hwnd))

    def visible(self, hwnd: int) -> bool:
        return bool(win.visible(hwnd))

    def root_window(self, hwnd: int) -> int:
        root = win.ancestor(hwnd, GA_ROOT)
        return int(root) if root else 0

    def window_pid(self, hwnd: int) -> int:
        return int(win.pid(hwnd))

    def window_class(self, hwnd: int) -> str:
        return win.class_name(hwnd)

    def post_close(self, hwnd: int) -> bool:
        return bool(win.post(hwnd, WM_CLOSE, 0, 0))

    def _inspect_handle(self, handle, pid: int, *, is_self: bool = False) -> ProcessInfo | None:
        creation_time = _creation_time_from_handle(handle)
        if creation_time <= 0:
            return None
        path = _image_path_from_handle(handle)
        name = PureWindowsPath(path).name if path else ""
        session_id = _session_id_for_pid(pid)
        token = H()
        user_sid = None
        token_sid = None
        elevated = None
        integrity = None
        if _open_process_token(handle, TOKEN_QUERY, c.byref(token)) and token.value:
            try:
                user_sid = _token_user_sid(token)
                token_sid = _token_session_id(token)
                elevated = _token_elevation(token)
                integrity = _token_integrity(token)
            finally:
                win.close_handle(token)
        return ProcessInfo(
            pid=pid,
            creation_time=creation_time,
            session_id=session_id,
            token_session_id=token_sid,
            user_sid=user_sid,
            elevated=elevated,
            integrity=integrity,
            is_critical=False if is_self else _is_critical_handle(handle),
            is_protected=False if is_self else _is_protected_handle(handle),
            image_path=path,
            image_name=name,
            parent_pid=_parent_pid_handle(handle),
            frozen=bool(getattr(sys, "frozen", False)) if is_self else False,
        )

    def self_process(self) -> ProcessInfo | None:
        handle = _get_current_process()
        if not handle:
            return None
        return self._inspect_handle(handle, os.getpid(), is_self=True)

    def inspect_pid(self, pid: int) -> ProcessInfo | None:
        if type(pid) is not int or pid <= 4:
            return None
        handle = win.open_process(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return None
        try:
            if int(_get_process_id(handle)) != pid:
                return None
            return self._inspect_handle(handle, pid)
        finally:
            win.close_handle(handle)

    def can_open_terminate(self, pid: int, expected_creation_time: int) -> bool:
        if type(pid) is not int or pid <= 4 or expected_creation_time <= 0:
            return False
        access = PROCESS_TERMINATE | PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE
        handle = win.open_process(access, False, pid)
        if not handle:
            return False
        try:
            return (
                int(_get_process_id(handle)) == pid
                and _creation_time_from_handle(handle) == expected_creation_time
            )
        finally:
            win.close_handle(handle)

    def terminate_verified(self, pid: int, verify_handle) -> bool:
        if type(pid) is not int or pid <= 4:
            raise RuntimeError("目标进程无效")
        access = PROCESS_TERMINATE | PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE
        handle = win.open_process(access, False, pid)
        if not handle:
            raise RuntimeError("权限不足或目标进程已结束")
        try:
            if int(_get_process_id(handle)) != pid:
                raise RuntimeError("目标进程句柄已变化，已中止操作")
            live_info = self._inspect_handle(handle, pid)
            verify_handle(live_info)
            if not _terminate_process(handle, 1):
                if _wait_single(handle, 0) == WAIT_OBJECT_0:
                    return True
                raise RuntimeError("未能结束目标应用，可能权限不足或受系统保护")
            return _wait_single(handle, TERMINATE_WAIT_MS) == WAIT_OBJECT_0
        finally:
            win.close_handle(handle)


_BACKEND = Win32Backend()


def _state(session) -> _SessionState:
    st = getattr(session, "_window_exit", None)
    if st is None:
        st = _SessionState()
        setattr(session, "_window_exit", st)
    return st


def _session_epoch(session) -> int | None:
    if hasattr(session, "epoch"):
        return session.epoch
    guard = getattr(getattr(session, "host", None), "guard", None)
    if guard is not None and hasattr(guard, "epoch"):
        return guard.epoch
    return None


def has_control(session) -> bool:
    control_fn = getattr(session, "control", None)
    if not callable(control_fn) or not control_fn():
        return False
    if hasattr(session, "authenticated") and not session.authenticated:
        return False
    if getattr(session, "ended", False) or getattr(session, "transport_lost", False):
        return False
    if getattr(session, "pending_park", None) is not None:
        return False
    host = getattr(session, "host", None)
    if host is not None:
        guard = getattr(host, "guard", None)
        if guard is not None:
            if getattr(guard, "mode", None) != "control":
                return False
            if hasattr(session, "epoch") and session.epoch != getattr(guard, "epoch", None):
                return False
        power = getattr(host, "power", None)
        if power is not None and getattr(power, "parked", False):
            return False
    return True


def require_control(session) -> None:
    if not has_control(session):
        st = getattr(session, "_window_exit", None)
        if st is not None:
            st.pending = None
        raise PermissionError()


def related_self_pids(session) -> frozenset[int]:
    """Collect host/worker PIDs on the event loop before entering a worker thread."""
    pids = {os.getpid()}
    video = getattr(session, "video", None)
    proc = getattr(video, "process", None)
    if proc is not None and type(getattr(proc, "pid", None)) is int and proc.pid > 0:
        pids.add(proc.pid)
    host = getattr(session, "host", None)
    if host is not None:
        reserve = getattr(host, "reserve", None)
        entry = getattr(reserve, "entry", None)
        for obj in (reserve, entry):
            p = getattr(obj, "process", None)
            if p is not None and type(getattr(p, "pid", None)) is int and p.pid > 0:
                pids.add(p.pid)
        sessions = getattr(host, "sessions", None)
        if isinstance(sessions, dict):
            for other in tuple(sessions.values()):
                ov = getattr(other, "video", None)
                op = getattr(ov, "process", None)
                if op is not None and type(getattr(op, "pid", None)) is int and op.pid > 0:
                    pids.add(op.pid)
    return frozenset(pids)


def _is_self_launcher(self_info: ProcessInfo, target_info: ProcessInfo) -> bool:
    t_name = target_info.image_name.casefold()
    if "diannow" in t_name:
        return True
    s_name = self_info.image_name.casefold()
    if self_info.frozen and self_info.image_path and target_info.image_path.casefold() == self_info.image_path.casefold():
        return True
    if s_name in SELF_LAUNCHER_EXECUTABLES and t_name in SELF_LAUNCHER_EXECUTABLES:
        return True
    return False


def evaluate_policy(
    self_info: ProcessInfo | None,
    target_info: ProcessInfo | None,
    window_kind: str,
    related_pids: frozenset[int] = frozenset(),
) -> tuple[bool, str]:
    """Return (allowed, deny_reason) for a target window's process."""
    if self_info is None:
        return False, "无法验证当前会话权限"
    if target_info is None:
        return False, "无法验证目标进程或权限不足"
    if target_info.pid <= 4:
        return False, "受保护的系统进程，禁止操作"
    if target_info.creation_time <= 0:
        return False, "无法验证进程启动时间"

    t_name = target_info.image_name.casefold()
    t_path = target_info.image_path.casefold()
    kind_low = (window_kind or "").casefold()

    # Remote control host, workers, children, or launcher itself.
    if (
        target_info.pid == self_info.pid
        or target_info.pid in related_pids
        or (
            target_info.parent_pid == self_info.pid
            and self_info.creation_time > 0
            and target_info.creation_time >= self_info.creation_time
        )
        or (
            self_info.parent_pid
            and target_info.pid == self_info.parent_pid
            and self_info.creation_time > 0
            and target_info.creation_time <= self_info.creation_time
            and _is_self_launcher(self_info, target_info)
        )
        or "diannow" in t_name
        or (
            self_info.frozen
            and bool(self_info.image_path)
            and t_path == self_info.image_path.casefold()
        )
    ):
        return False, "不能关闭或结束远控程序自身"

    # Interactive Windows session match (reject Session 0 and foreign sessions).
    if (
        self_info.session_id is None
        or target_info.session_id is None
        or target_info.session_id == 0
        or target_info.session_id != self_info.session_id
        or (
            target_info.token_session_id is not None
            and target_info.token_session_id != self_info.session_id
        )
    ):
        return False, "目标进程不属于当前登录会话"

    # Same user SID and never Windows SYSTEM/service accounts.
    if (
        not self_info.user_sid
        or not target_info.user_sid
        or target_info.user_sid in SYSTEM_SIDS
        or target_info.user_sid != self_info.user_sid
    ):
        return False, "目标进程不属于当前用户"

    # Refuse privilege escalation or acting on higher-integrity / SYSTEM processes.
    if (
        self_info.elevated is None
        or target_info.elevated is None
        or (target_info.elevated and not self_info.elevated)
        or self_info.integrity is None
        or target_info.integrity is None
        or target_info.integrity >= SECURITY_MANDATORY_SYSTEM_RID
        or target_info.integrity > self_info.integrity
    ):
        return False, "目标进程权限高于当前会话，拒绝提权"

    # Kernel-authoritative critical and Protected Process (PPL) checks (fail closed).
    if target_info.is_critical is not False:
        return False, "受保护的 Windows 关键进程，禁止操作"
    if target_info.is_protected is not False:
        return False, "受保护的系统或安全组件，禁止操作"

    if not t_path or not t_name:
        return False, "无法验证目标程序路径"

    if t_name in CRITICAL_EXECUTABLES:
        return False, "受保护的 Windows 关键进程，禁止操作"
    if t_name in SECURITY_EXECUTABLES or any(marker in t_path for marker in SECURITY_PATH_MARKERS):
        return False, "安全防护组件受保护，禁止操作"
    if t_name in SHELL_EXECUTABLES or kind_low in SHELL_CLASSES:
        return False, "Windows 外壳窗口受保护，禁止操作"

    return True, ""


def snapshot_items(
    items: list[win.App],
    related_pids: frozenset[int] = frozenset(),
    *,
    backend: Win32Backend | None = None,
) -> list[WindowSnapshot]:
    """Inspect each catalogue window's live process without mutating session state."""
    api = backend or _BACKEND
    self_info = api.self_process()
    cache: dict[int, ProcessInfo | None] = {}
    snapshots: list[WindowSnapshot] = []
    for app in items:
        pid = int(app.owner) if type(app.owner) is int else 0
        if pid not in cache:
            cache[pid] = api.inspect_pid(pid) if pid > 4 else None
        info = cache[pid]
        if info is not None and (
            not api.is_window(app.hwnd)
            or api.root_window(app.hwnd) != app.hwnd
            or api.window_pid(app.hwnd) != pid
            or api.window_class(app.hwnd) != app.kind
        ):
            info = None
        allowed, reason = evaluate_policy(self_info, info, app.kind, related_pids)
        snapshots.append(WindowSnapshot(app=app, info=info, can_close=allowed, can_terminate=allowed, deny_reason=reason))
    return snapshots


def register_catalogue(
    session,
    items: list[win.App],
    snapshots: list[WindowSnapshot] | None = None,
    *,
    backend: Win32Backend | None = None,
) -> list[CatalogueEntry]:
    """Issue fresh unguessable window refs and invalidate all previous refs/confirmations."""
    if snapshots is None:
        snapshots = snapshot_items(items, related_self_pids(session), backend=backend)

    counts: dict[tuple[int, int], int] = {}
    for snap in snapshots:
        if snap.info is not None and snap.info.pid > 0 and snap.info.creation_time > 0:
            key = (snap.info.pid, snap.info.creation_time)
            counts[key] = counts.get(key, 0) + 1

    st = _state(session)
    st.generation += 1
    st.pending = None
    st.used_refs.clear()

    entries: list[CatalogueEntry] = []
    choices: dict[str, win.App] = {}
    records: dict[str, CatalogueEntry] = {}
    for snap in snapshots:
        ref = secrets.token_hex(16)
        while ref in choices:
            ref = secrets.token_hex(16)
        proc_count = 1
        if snap.info is not None and snap.info.pid > 0 and snap.info.creation_time > 0:
            proc_count = counts.get((snap.info.pid, snap.info.creation_time), 1)
        entry = CatalogueEntry(
            ref=ref,
            app=snap.app,
            info=snap.info,
            can_close=snap.can_close,
            can_terminate=snap.can_terminate,
            deny_reason=snap.deny_reason,
            same_process_count=proc_count,
        )
        entries.append(entry)
        choices[ref] = snap.app
        records[ref] = entry

    session.window_choices = choices
    st.choices_ref = choices
    st.epoch = _session_epoch(session)
    st.records = records
    return entries


def _validate_request(req, allowed_keys: frozenset[str], *, need_ref: bool = True, need_token: bool = False):
    if not isinstance(req, dict):
        raise ValueError("请求参数不正确")
    extra = set(req.keys()) - allowed_keys
    if extra:
        raise ValueError("仅允许使用窗口引用，禁止指定进程、命令或路径")
    ref = None
    if need_ref:
        ref = req.get("ref")
        if type(ref) is not str or not REF_RE.fullmatch(ref):
            raise ValueError("窗口引用无效，请刷新列表")
    token = None
    if need_token:
        token = req.get("token")
        if type(token) is not str or not TOKEN_RE.fullmatch(token):
            raise ValueError("确认口令无效，请重新操作")
    elif "token" in req and req["token"] is not None:
        token = req["token"]
        if type(token) is not str or not TOKEN_RE.fullmatch(token):
            raise ValueError("确认口令无效")
    return ref, token


def _lookup_entry(session, ref: str) -> tuple[_SessionState, CatalogueEntry]:
    st = _state(session)
    choices = getattr(session, "window_choices", None)
    if st.epoch != _session_epoch(session):
        st.pending = None
        raise PermissionError()
    if (
        st.choices_ref is None
        or choices is not st.choices_ref
        or ref not in choices
        or ref in st.used_refs
    ):
        raise ValueError("窗口列表已过期，请刷新后重试")
    entry = st.records.get(ref)
    if entry is None or choices[ref] is not entry.app:
        raise ValueError("窗口引用已失效，请刷新列表")
    if not entry.can_close or entry.info is None:
        raise ValueError(entry.deny_reason or "该窗口受保护，不支持此操作")
    return st, entry


def _verify_live_window(api: Win32Backend, entry: CatalogueEntry) -> None:
    hwnd = entry.app.hwnd
    if not api.is_window(hwnd) or not api.visible(hwnd):
        raise RuntimeError("目标窗口已关闭或不可见，请刷新列表")
    if api.root_window(hwnd) != hwnd:
        raise RuntimeError("窗口句柄已变化，请刷新列表")
    if api.window_pid(hwnd) != entry.app.owner:
        raise RuntimeError("窗口句柄已被复用，请刷新列表")
    if api.window_class(hwnd) != entry.app.kind:
        raise RuntimeError("窗口类型已变化，请刷新列表")


def _verify_live_process(
    self_info: ProcessInfo | None,
    live_info: ProcessInfo | None,
    expected_pid: int,
    expected_creation_time: int,
    expected_image_path: str,
    window_kind: str,
    related_pids: frozenset[int],
    *,
    expected_user_sid: bytes | None = None,
    expected_session_id: int | None = None,
) -> ProcessInfo:
    if live_info is None:
        raise RuntimeError("无法验证目标进程或权限不足")
    if live_info.pid != expected_pid or live_info.creation_time != expected_creation_time:
        raise RuntimeError("目标进程已变化或句柄被复用，请刷新列表")
    if expected_image_path and live_info.image_path.casefold() != expected_image_path.casefold():
        raise RuntimeError("目标程序路径已变化，请刷新列表")
    if expected_user_sid is not None and live_info.user_sid != expected_user_sid:
        raise RuntimeError("目标进程所属用户已变化")
    if expected_session_id is not None and live_info.session_id != expected_session_id:
        raise RuntimeError("目标进程所属会话已变化")
    allowed, reason = evaluate_policy(self_info, live_info, window_kind, related_pids)
    if not allowed:
        raise ValueError(reason or "目标进程受保护，禁止操作")
    return live_info


async def close_window(session, req, *, backend: Win32Backend | None = None) -> dict:
    """Send WM_CLOSE only to the single selected window, preserving any save prompt."""
    require_control(session)
    ref, _ = _validate_request(req, frozenset(("op", "id", "ref")), need_ref=True)
    st, entry = _lookup_entry(session, ref)
    api = backend or _BACKEND
    related = related_self_pids(session)
    expected = entry.info
    assert expected is not None

    def work() -> dict:
        if not has_control(session):
            raise PermissionError()
        _verify_live_window(api, entry)
        self_info = api.self_process()
        live_info = api.inspect_pid(expected.pid)
        _verify_live_process(
            self_info,
            live_info,
            expected.pid,
            expected.creation_time,
            expected.image_path,
            entry.app.kind,
            related,
            expected_user_sid=expected.user_sid,
            expected_session_id=expected.session_id,
        )
        if not has_control(session):
            raise PermissionError()
        if not api.post_close(entry.app.hwnd):
            if not api.is_window(entry.app.hwnd):
                return dict(closed=True, state="closed")
            raise RuntimeError("窗口未接受关闭请求")
        deadline = api.monotonic() + CLOSE_WAIT_SECONDS
        while api.monotonic() < deadline:
            if (
                not api.is_window(entry.app.hwnd)
                or not api.visible(entry.app.hwnd)
                or api.window_pid(entry.app.hwnd) != expected.pid
            ):
                return dict(closed=True, state="closed")
            if not has_control(session):
                break
            api.sleep(CLOSE_POLL_SECONDS)
        closed = (
            not api.is_window(entry.app.hwnd)
            or not api.visible(entry.app.hwnd)
            or api.window_pid(entry.app.hwnd) != expected.pid
        )
        return dict(closed=closed, state="closed" if closed else "requested")

    try:
        outcome = await asyncio.to_thread(work)
    except RuntimeError:
        st.used_refs.add(ref)
        if st.pending and st.pending.ref == ref:
            st.pending = None
        raise
    st.used_refs.add(ref)
    if st.pending and st.pending.ref == ref:
        st.pending = None
    label = _short(entry.app.title or entry.app.name)
    message = (
        f"已关闭窗口「{label}」"
        if outcome["closed"]
        else f"已向「{label}」发送关闭请求，如有保存提示请先确认"
    )
    return dict(
        closed=outcome["closed"],
        state=outcome["state"],
        title=entry.app.title,
        app=entry.app.name,
        message=message,
    )


async def prepare_end(session, req, *, backend: Win32Backend | None = None) -> dict:
    """Re-verify the exact target process, compute same-process impact, and issue a short one-time token."""
    require_control(session)
    ref, _ = _validate_request(req, frozenset(("op", "id", "ref")), need_ref=True)
    st, entry = _lookup_entry(session, ref)
    if not entry.can_terminate or entry.info is None:
        raise ValueError(entry.deny_reason or "该应用受保护，不允许强制结束")
    api = backend or _BACKEND
    related = related_self_pids(session)
    expected = entry.info
    generation = st.generation
    epoch = st.epoch

    def work() -> tuple[ProcessInfo, int, list[str]]:
        if not has_control(session):
            raise PermissionError()
        _verify_live_window(api, entry)
        self_info = api.self_process()
        live_info = api.inspect_pid(expected.pid)
        verified = _verify_live_process(
            self_info,
            live_info,
            expected.pid,
            expected.creation_time,
            expected.image_path,
            entry.app.kind,
            related,
            expected_user_sid=expected.user_sid,
            expected_session_id=expected.session_id,
        )
        if not api.can_open_terminate(verified.pid, verified.creation_time):
            raise RuntimeError("权限不足，无法结束该应用")
        # Gather impact strictly for the exact (pid, creation_time) process — never by name.
        seen_hwnds = {entry.app.hwnd}
        titles = [entry.app.title or entry.app.name]
        for other in api.list_windows():
            if other.hwnd in seen_hwnds or other.owner != verified.pid:
                continue
            if api.is_window(other.hwnd) and api.window_pid(other.hwnd) == verified.pid:
                check = api.inspect_pid(verified.pid)
                if check is None or check.creation_time != verified.creation_time:
                    raise RuntimeError("目标进程已变化，请刷新列表")
                seen_hwnds.add(other.hwnd)
                titles.append(other.title or other.name)
        return verified, len(titles), [t[:64] for t in titles[:MAX_AFFECTED_TITLES]]

    try:
        verified, affected_count, affected_titles = await asyncio.to_thread(work)
    except RuntimeError:
        st.used_refs.add(ref)
        if st.pending and st.pending.ref == ref:
            st.pending = None
        raise
    require_control(session)
    if st.generation != generation or st.epoch != _session_epoch(session) or ref in st.used_refs:
        raise ValueError("窗口列表已变化，请刷新后重试")

    token = secrets.token_urlsafe(24)
    expires = int(CONFIRM_TTL_SECONDS)
    assert verified.user_sid is not None and verified.session_id is not None
    st.pending = PendingEnd(
        token=token,
        expires_at=api.monotonic() + CONFIRM_TTL_SECONDS,
        ref=ref,
        generation=generation,
        epoch=epoch,
        hwnd=entry.app.hwnd,
        pid=verified.pid,
        creation_time=verified.creation_time,
        user_sid=verified.user_sid,
        session_id=verified.session_id,
        image_path=verified.image_path,
        window_kind=entry.app.kind,
        app_name=entry.app.name,
        title=entry.app.title or entry.app.name,
        affected_count=affected_count,
    )
    impact_text = (
        f"将同时关闭同进程的 {affected_count} 个窗口。"
        if affected_count > 1
        else "仅结束该应用的这 1 个精确进程。"
    )
    warning = f"强制结束会立即终止该进程，{impact_text}所有未保存内容都会丢失且无保存提示。请在 {expires} 秒内确认。"
    return dict(
        token=token,
        expires=expires,
        app=entry.app.name,
        title=entry.app.title or entry.app.name,
        affectedCount=affected_count,
        affectedTitles=affected_titles,
        warning=warning,
    )


def cancel_end(session, req, *, backend: Win32Backend | None = None) -> dict:
    """Explicitly discard a pending confirmation without touching any window or process."""
    require_control(session)
    _, token = _validate_request(req, frozenset(("op", "id", "token")), need_ref=False, need_token=False)
    st = _state(session)
    pending = st.pending
    if pending is None:
        return dict(cancelled=False)
    if token is None or secrets.compare_digest(pending.token, token):
        st.pending = None
        return dict(cancelled=True)
    return dict(cancelled=False)


async def confirm_end(session, req, *, backend: Win32Backend | None = None) -> dict:
    """Consume a one-time confirmation token and terminate only the exact verified process."""
    require_control(session)
    ref, token = _validate_request(req, frozenset(("op", "id", "ref", "token")), need_ref=True, need_token=True)
    st = _state(session)
    # Atomically consume pending confirmation so every token is strictly single-use.
    pending, st.pending = st.pending, None
    api = backend or _BACKEND
    if pending is None:
        raise ValueError("结束确认已失效，请重新操作")
    if api.monotonic() >= pending.expires_at:
        raise ValueError("结束确认已超时，请重新操作")
    if not secrets.compare_digest(pending.token, token) or not secrets.compare_digest(pending.ref, ref):
        raise ValueError("结束确认不匹配，请重新操作")
    if pending.epoch != _session_epoch(session):
        raise PermissionError()
    if pending.generation != st.generation:
        raise ValueError("窗口列表已更新，请刷新后重试")

    _, entry = _lookup_entry(session, ref)
    if (
        not entry.can_terminate
        or entry.info is None
        or entry.app.hwnd != pending.hwnd
        or entry.info.pid != pending.pid
        or entry.info.creation_time != pending.creation_time
    ):
        raise ValueError("窗口状态已变化，请刷新列表")

    related = related_self_pids(session)

    def work() -> bool:
        if not has_control(session):
            raise PermissionError()
        _verify_live_window(api, entry)
        self_info = api.self_process()

        def verify_handle(live_info: ProcessInfo | None) -> None:
            if not has_control(session):
                raise PermissionError()
            _verify_live_window(api, entry)
            _verify_live_process(
                self_info,
                live_info,
                pending.pid,
                pending.creation_time,
                pending.image_path,
                pending.window_kind,
                related,
                expected_user_sid=pending.user_sid,
                expected_session_id=pending.session_id,
            )

        return api.terminate_verified(pending.pid, verify_handle)

    try:
        terminated = await asyncio.to_thread(work)
    except RuntimeError:
        st.used_refs.add(ref)
        raise
    # Invalidate every ref pointing to the terminated (pid, creation_time) process.
    for other_ref, other_entry in st.records.items():
        if (
            other_ref == ref
            or (
                other_entry.info is not None
                and other_entry.info.pid == pending.pid
                and other_entry.info.creation_time == pending.creation_time
            )
        ):
            st.used_refs.add(other_ref)

    app_label = _short(pending.app_name or pending.title)
    if terminated:
        message = (
            f"已结束应用「{app_label}」（已关闭同进程 {pending.affected_count} 个窗口）"
            if pending.affected_count > 1
            else f"已结束应用「{app_label}」"
        )
    else:
        message = f"已请求强制结束「{app_label}」，系统正在清理进程"
    return dict(
        terminated=terminated,
        state="terminated" if terminated else "terminating",
        app=pending.app_name,
        title=pending.title,
        affectedCount=pending.affected_count,
        message=message,
    )
