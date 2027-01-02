"""Mocked unit tests for single-window WM_CLOSE and exact-process termination.

All Win32 window and process calls are strictly mocked; no real window is ever
closed and no real process is ever terminated.
"""
from __future__ import annotations

from contextlib import ExitStack
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from engine import window_exit, windows as win
from engine.session import Session

USER_SID = b"\x01\x05\x00\x00\x00\x00\x00\x05\x15\x00\x00\x00\x01\x02\x03\x04\x05\x06\x07\x08\x09\x0a\x0b\x0c\xe8\x03\x00\x00"
OTHER_USER_SID = b"\x01\x05\x00\x00\x00\x00\x00\x05\x15\x00\x00\x00\x01\x02\x03\x04\x05\x06\x07\x08\x09\x0a\x0b\x0c\xe9\x03\x00\x00"
SYSTEM_SID = b"\x01\x01\x00\x00\x00\x00\x00\x05\x12\x00\x00\x00"

SELF_PID = 9000
SELF_CREATION = 500_000


def make_proc(
    pid: int,
    *,
    creation_time: int = 600_000,
    session_id: int | None = 1,
    token_session_id: int | None = 1,
    user_sid: bytes | None = USER_SID,
    elevated: bool | None = False,
    integrity: int | None = 0x2000,
    is_critical: bool | None = False,
    is_protected: bool | None = False,
    image_path: str = r"C:\Apps\Notepad\notepad.exe",
    image_name: str | None = None,
    parent_pid: int | None = 1000,
    frozen: bool = False,
) -> window_exit.ProcessInfo:
    if image_name is None:
        image_name = image_path.rsplit("\\", 1)[-1] if image_path else ""
    return window_exit.ProcessInfo(
        pid=pid,
        creation_time=creation_time,
        session_id=session_id,
        token_session_id=token_session_id,
        user_sid=user_sid,
        elevated=elevated,
        integrity=integrity,
        is_critical=is_critical,
        is_protected=is_protected,
        image_path=image_path,
        image_name=image_name,
        parent_pid=parent_pid,
        frozen=frozen,
    )


class FakeBackend:
    """In-memory mock of Win32Backend; guarantees zero real OS side effects."""

    def __init__(self):
        self.now = 1000.0
        self.self_info = make_proc(
            SELF_PID,
            creation_time=SELF_CREATION,
            image_path=r"C:\Program Files\Diannow\diannow-pro.exe",
            image_name="diannow-pro.exe",
            parent_pid=8999,
            frozen=True,
        )
        self.procs: dict[int, window_exit.ProcessInfo] = {}
        self.windows: dict[int, win.App] = {}
        self.visible_hwnds: set[int] = set()
        self.root_overrides: dict[int, int] = {}
        self.minimized_hwnds: set[int] = set()
        self.terminate_open_denied: set[int] = set()
        self.close_behavior: dict[int, str] = {}  # "close" | "prompt" | "fail"
        self.terminate_returns: dict[int, bool] = {}
        self.before_terminate_hook = None
        self.post_close_calls: list[int] = []
        self.terminate_calls: list[tuple[int, int]] = []  # (pid, creation_time)

    def add_window(
        self,
        hwnd: int,
        pid: int,
        name: str,
        title: str,
        kind: str = "Notepad",
        proc: window_exit.ProcessInfo | None = None,
    ) -> win.App:
        app = win.App(hwnd, pid, name, title, kind)
        self.windows[hwnd] = app
        self.visible_hwnds.add(hwnd)
        if proc is not None:
            self.procs[pid] = proc
        elif pid not in self.procs:
            self.procs[pid] = make_proc(pid, image_path=rf"C:\Apps\{name}\{name}.exe")
        return app

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def list_windows(self) -> list[win.App]:
        return [app for hwnd, app in self.windows.items() if hwnd in self.visible_hwnds]

    def is_window(self, hwnd: int) -> bool:
        return hwnd in self.windows

    def visible(self, hwnd: int) -> bool:
        return hwnd in self.visible_hwnds and hwnd in self.windows

    def root_window(self, hwnd: int) -> int:
        if hwnd not in self.windows:
            return 0
        return self.root_overrides.get(hwnd, hwnd)

    def window_pid(self, hwnd: int) -> int:
        app = self.windows.get(hwnd)
        return app.owner if app else 0

    def window_class(self, hwnd: int) -> str:
        app = self.windows.get(hwnd)
        return app.kind if app else ""

    def post_close(self, hwnd: int) -> bool:
        self.post_close_calls.append(hwnd)
        mode = self.close_behavior.get(hwnd, "close")
        if mode == "fail":
            return False
        if mode == "close":
            self.windows.pop(hwnd, None)
            self.visible_hwnds.discard(hwnd)
        return True

    def self_process(self) -> window_exit.ProcessInfo | None:
        return self.self_info

    def inspect_pid(self, pid: int) -> window_exit.ProcessInfo | None:
        return self.procs.get(pid)

    def can_open_terminate(self, pid: int, expected_creation_time: int) -> bool:
        if pid in self.terminate_open_denied:
            return False
        info = self.procs.get(pid)
        return info is not None and info.creation_time == expected_creation_time

    def terminate_verified(self, pid: int, verify_handle) -> bool:
        if self.before_terminate_hook is not None:
            self.before_terminate_hook(pid)
        if pid in self.terminate_open_denied:
            raise RuntimeError("权限不足或目标进程已结束")
        live_info = self.procs.get(pid)
        if live_info is None:
            raise RuntimeError("权限不足或目标进程已结束")
        verify_handle(live_info)
        self.terminate_calls.append((live_info.pid, live_info.creation_time))
        # Remove only windows belonging to this exact process.
        for hwnd in [h for h, a in self.windows.items() if a.owner == pid]:
            self.windows.pop(hwnd, None)
            self.visible_hwnds.discard(hwnd)
        self.procs.pop(pid, None)
        return self.terminate_returns.get(pid, True)


class FakeSession:
    """Minimal Session-compatible harness backed by real Session.catalogue / Session.command."""

    def __init__(self, *, authenticated: bool = True, mode: str = "control", epoch: int = 1, parked: bool = False):
        self.authenticated = authenticated
        self.ended = False
        self.transport_lost = False
        self.pending_park = None
        self.epoch = epoch
        self.target = None
        self.window_choices = {}
        self.launchers = {}
        self.video = NS(accepted=1, process=None)
        self.host = NS(
            guard=NS(mode=mode, epoch=epoch),
            power=NS(parked=parked, active=False),
            reserve=NS(entry=None),
            sessions={},
        )

    def current(self) -> bool:
        return (
            self.authenticated
            and not self.ended
            and not self.transport_lost
            and self.host.guard.epoch == self.epoch
        )

    def control(self) -> bool:
        return (
            self.current()
            and self.host.guard.mode == "control"
            and not self.host.power.parked
            and self.pending_park is None
        )

    def catalogue(self, items, snapshots=None):
        return Session.catalogue(self, items, snapshots)

    async def command(self, req):
        return await Session.command(self, req)


class WindowExitTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.backend = FakeBackend()
        self.session = FakeSession()
        stack = ExitStack()
        self.addCleanup(stack.close)
        # Hard guard: no test may ever reach real Win32 close or process APIs.
        def forbid(*args, **kwargs):
            raise AssertionError("Real Win32 API must never be called in mocked tests")

        stack.enter_context(patch.object(window_exit, "_BACKEND", self.backend))
        stack.enter_context(patch.object(window_exit, "_terminate_process", side_effect=forbid))
        stack.enter_context(patch.object(win, "post", side_effect=forbid))
        stack.enter_context(patch.object(win, "open_process", side_effect=forbid))
        stack.enter_context(patch.object(win, "windows", side_effect=self.backend.list_windows))
        stack.enter_context(patch.object(win, "minimized", side_effect=lambda h: h in self.backend.minimized_hwnds))
        stack.enter_context(patch.object(window_exit.os, "getpid", return_value=SELF_PID))

    async def _list_windows(self):
        return await self.session.command(dict(op="windows", id=1))

    async def test_close_window_success_sends_wm_close_only_and_prevents_replay(self):
        w1 = self.backend.add_window(101, 2001, "notepad", "notes.txt - Notepad", "Notepad")
        w2 = self.backend.add_window(102, 2001, "notepad", "draft.txt - Notepad", "Notepad")
        rows = await self._list_windows()
        self.assertEqual(len(rows), 2)
        row1 = next(r for r in rows if r["title"] == w1.title)
        # Verify unguessable ref & no PID/HWND/path leakage to client.
        self.assertGreaterEqual(len(row1["ref"]), 32)
        self.assertTrue(row1["canClose"])
        self.assertTrue(row1["canTerminate"])
        self.assertEqual(row1["sameProcessCount"], 2)
        for forbidden in ("pid", "hwnd", "path", "image_path", "creation_time", "user_sid"):
            self.assertNotIn(forbidden, row1)
        # Backward compatibility: window_choices still maps ref -> win.App.
        self.assertIs(self.session.window_choices[row1["ref"]], w1)

        res = await self.session.command(dict(op="windowClose", id=2, ref=row1["ref"]))
        self.assertTrue(res["closed"])
        self.assertEqual(res["state"], "closed")
        self.assertIn("已关闭窗口", res["message"])
        # Only WM_CLOSE posted to target HWND; sibling window untouched; no TerminateProcess.
        self.assertEqual(self.backend.post_close_calls, [101])
        self.assertEqual(self.backend.terminate_calls, [])
        self.assertTrue(self.backend.is_window(w2.hwnd))

        # Replaying the same ref after close must be rejected.
        with self.assertRaises(ValueError):
            await self.session.command(dict(op="windowClose", id=3, ref=row1["ref"]))
        self.assertEqual(self.backend.post_close_calls, [101])

    async def test_close_window_preserves_save_prompt_without_force_kill(self):
        self.backend.add_window(105, 2005, "notepad", "unsaved.txt - Notepad", "Notepad")
        self.backend.close_behavior[105] = "prompt"
        rows = await self._list_windows()
        ref = rows[0]["ref"]

        res = await self.session.command(dict(op="windowClose", id=2, ref=ref))
        self.assertFalse(res["closed"])
        self.assertEqual(res["state"], "requested")
        self.assertIn("保存提示", res["message"])
        self.assertEqual(self.backend.post_close_calls, [105])
        self.assertEqual(self.backend.terminate_calls, [])
        # Window remains alive so user can answer the save prompt.
        self.assertTrue(self.backend.is_window(105))

    async def test_end_app_two_step_exact_process_only_no_batch_kill_by_name(self):
        # Two windows in process 3001 and a separate process 3002 with the EXACT SAME exe name.
        p1 = make_proc(3001, creation_time=710_000, image_path=r"C:\Apps\Editor\editor.exe")
        p2 = make_proc(3002, creation_time=720_000, image_path=r"C:\Apps\Editor\editor.exe")
        self.backend.add_window(201, 3001, "editor", "Main.py - Editor", "EditorWnd", proc=p1)
        self.backend.add_window(202, 3001, "editor", "Helper.py - Editor", "EditorWnd", proc=p1)
        self.backend.add_window(203, 3002, "editor", "OtherInstance.py - Editor", "EditorWnd", proc=p2)

        rows = await self._list_windows()
        r1 = next(r for r in rows if r["title"] == "Main.py - Editor")
        r2 = next(r for r in rows if r["title"] == "Helper.py - Editor")
        r3 = next(r for r in rows if r["title"] == "OtherInstance.py - Editor")
        self.assertEqual(r1["sameProcessCount"], 2)
        self.assertEqual(r3["sameProcessCount"], 1)

        prep = await self.session.command(dict(op="windowEndPrepare", id=2, ref=r1["ref"]))
        self.assertEqual(prep["affectedCount"], 2)
        self.assertEqual(prep["affectedTitles"], ["Main.py - Editor", "Helper.py - Editor"])
        self.assertIn("未保存", prep["warning"])
        self.assertGreater(prep["expires"], 0)
        self.assertEqual(self.backend.terminate_calls, [])
        for forbidden in ("pid", "hwnd", "path"):
            self.assertNotIn(forbidden, prep)

        res = await self.session.command(dict(op="windowEndConfirm", id=3, ref=r1["ref"], token=prep["token"]))
        self.assertTrue(res["terminated"])
        self.assertEqual(res["state"], "terminated")
        self.assertEqual(res["affectedCount"], 2)
        self.assertIn("2 个窗口", res["message"])
        # Only exact process (3001, 710_000) was terminated; separate process 3002 survives untouched!
        self.assertEqual(self.backend.terminate_calls, [(3001, 710_000)])
        self.assertFalse(self.backend.is_window(201))
        self.assertFalse(self.backend.is_window(202))
        self.assertTrue(self.backend.is_window(203))
        self.assertIn(3002, self.backend.procs)

        # One-time confirmation token cannot be replayed, and sibling ref r2 is invalidated too.
        with self.assertRaises(ValueError):
            await self.session.command(dict(op="windowEndConfirm", id=4, ref=r1["ref"], token=prep["token"]))
        with self.assertRaises(ValueError):
            await self.session.command(dict(op="windowClose", id=5, ref=r2["ref"]))

    async def test_end_app_cancel_timeout_wrong_token_and_cross_ref(self):
        self.backend.add_window(301, 4001, "app", "Doc A", "AppWnd")
        self.backend.add_window(302, 4002, "app2", "Doc B", "AppWnd")
        rows = await self._list_windows()
        ref_a = next(r["ref"] for r in rows if r["title"] == "Doc A")
        ref_b = next(r["ref"] for r in rows if r["title"] == "Doc B")

        # 1. Explicit cancel performs no action and invalidates the token.
        prep = await self.session.command(dict(op="windowEndPrepare", id=2, ref=ref_a))
        cancel = await self.session.command(dict(op="windowEndCancel", id=3, token=prep["token"]))
        self.assertTrue(cancel["cancelled"])
        self.assertEqual(self.backend.post_close_calls, [])
        self.assertEqual(self.backend.terminate_calls, [])
        self.assertTrue(self.backend.is_window(301))
        with self.assertRaises(ValueError):
            await self.session.command(dict(op="windowEndConfirm", id=4, ref=ref_a, token=prep["token"]))

        # 2. Expired short-lived confirmation token is rejected.
        prep = await self.session.command(dict(op="windowEndPrepare", id=5, ref=ref_a))
        self.backend.now += window_exit.CONFIRM_TTL_SECONDS + 0.5
        with self.assertRaises(ValueError):
            await self.session.command(dict(op="windowEndConfirm", id=6, ref=ref_a, token=prep["token"]))
        self.assertEqual(self.backend.terminate_calls, [])

        # 3. Wrong token is rejected and consumes the pending confirmation (one-time).
        prep = await self.session.command(dict(op="windowEndPrepare", id=7, ref=ref_a))
        with self.assertRaises(ValueError):
            await self.session.command(dict(op="windowEndConfirm", id=8, ref=ref_a, token="wrong_" + "a" * 30))
        with self.assertRaises(ValueError):
            await self.session.command(dict(op="windowEndConfirm", id=9, ref=ref_a, token=prep["token"]))
        self.assertEqual(self.backend.terminate_calls, [])

        # 4. Token bound to ref_a cannot confirm ref_b.
        prep = await self.session.command(dict(op="windowEndPrepare", id=10, ref=ref_a))
        with self.assertRaises(ValueError):
            await self.session.command(dict(op="windowEndConfirm", id=11, ref=ref_b, token=prep["token"]))
        self.assertEqual(self.backend.terminate_calls, [])

    async def test_rejects_client_supplied_pid_path_or_command(self):
        self.backend.add_window(401, 5001, "notepad", "Readme", "Notepad")
        rows = await self._list_windows()
        ref = rows[0]["ref"]
        prep = await self.session.command(dict(op="windowEndPrepare", id=2, ref=ref))

        for bad_req in (
            dict(op="windowClose", id=3, ref=ref, pid=5001),
            dict(op="windowClose", id=4, ref=ref, path=r"C:\Apps\notepad.exe"),
            dict(op="windowClose", id=5, ref=ref, command="taskkill /F /IM notepad.exe"),
            dict(op="windowClose", id=6, ref="C:\\Windows\\notepad.exe"),
            dict(op="windowEndPrepare", id=7, ref=ref, pid=5001),
            dict(op="windowEndPrepare", id=8, ref=ref, cmd="kill"),
            dict(op="windowEndConfirm", id=9, ref=ref, token=prep["token"], pid=5001),
            dict(op="windowEndConfirm", id=10, ref=ref, token=prep["token"], exe="notepad.exe"),
            dict(op="windowEndCancel", id=11, token=prep["token"], pid=5001),
        ):
            with self.assertRaises(ValueError):
                await self.session.command(bad_req)
        self.assertEqual(self.backend.post_close_calls, [])
        self.assertEqual(self.backend.terminate_calls, [])

    async def test_session_auth_and_control_permissions_enforced(self):
        self.backend.add_window(501, 6001, "notepad", "Secret", "Notepad")
        rows = await self._list_windows()
        ref = rows[0]["ref"]
        prep = await self.session.command(dict(op="windowEndPrepare", id=2, ref=ref))

        # Unauthenticated, view-only, locked, parked, pending_park, ended, stale epoch all fail.
        mutations = [
            ("authenticated", False),
            ("ended", True),
            ("transport_lost", True),
            ("pending_park", 1),
        ]
        for attr, val in mutations:
            old = getattr(self.session, attr)
            setattr(self.session, attr, val)
            with self.assertRaises(PermissionError):
                await self.session.command(dict(op="windowClose", id=3, ref=ref))
            setattr(self.session, attr, old)

        for mode in ("view", "locked"):
            self.session.host.guard.mode = mode
            with self.assertRaises(PermissionError):
                await self.session.command(dict(op="windowEndConfirm", id=4, ref=ref, token=prep["token"]))
        self.session.host.guard.mode = "control"

        self.session.host.power.parked = True
        with self.assertRaises(PermissionError):
            await self.session.command(dict(op="windowClose", id=5, ref=ref))
        self.session.host.power.parked = False

        # Epoch change invalidates refs even if mode returned to control.
        self.session.host.guard.epoch = 2
        with self.assertRaises(PermissionError):
            await self.session.command(dict(op="windowClose", id=6, ref=ref))
        self.session.epoch = 2
        with self.assertRaises(PermissionError):
            await self.session.command(dict(op="windowClose", id=7, ref=ref))

        # Losing control right before TerminateProcess aborts inside the handle check!
        rows = await self._list_windows()
        fresh_ref = rows[0]["ref"]
        prep2 = await self.session.command(dict(op="windowEndPrepare", id=8, ref=fresh_ref))
        self.backend.before_terminate_hook = lambda _pid: setattr(self.session.host.guard, "mode", "view")
        with self.assertRaises(PermissionError):
            await self.session.command(dict(op="windowEndConfirm", id=9, ref=fresh_ref, token=prep2["token"]))
        self.assertEqual(self.backend.terminate_calls, [])

    async def test_rejects_critical_security_shell_self_foreign_and_elevated_processes(self):
        # Worker process belonging to this remote host.
        self.session.video.process = NS(pid=9100)

        cases = [
            ("critical_flag", 601, 7001, "crit", "CriticalWnd", make_proc(7001, is_critical=True, image_path=r"C:\Apps\a.exe")),
            ("critical_name", 602, 7002, "csrss", "Console", make_proc(7002, image_path=r"C:\Windows\System32\csrss.exe")),
            ("ppl_protected", 603, 7003, "edr", "EdrWnd", make_proc(7003, is_protected=True, image_path=r"C:\Apps\edr.exe")),
            ("defender_exe", 604, 7004, "MsMpEng", "Defender", make_proc(7004, image_path=r"C:\ProgramData\Microsoft\Windows Defender\Platform\MsMpEng.exe")),
            ("security_ui", 605, 7005, "SecHealthUI", "Windows Security", make_proc(7005, image_path=r"C:\Windows\SystemApps\Microsoft.Windows.SecHealthUI_cw5n\SecHealthUI.exe")),
            ("third_party_av", 606, 7006, "360tray", "360", make_proc(7006, image_path=r"C:\Program Files\360\360tray.exe")),
            ("shell_explorer", 607, 7007, "explorer", "CabinetWClass", make_proc(7007, image_path=r"C:\Windows\explorer.exe")),
            ("shell_class", 608, 7008, "custom", "Shell_TrayWnd", make_proc(7008, image_path=r"C:\Apps\bar.exe")),
            ("shell_uwp_host", 609, 7009, "ApplicationFrameHost", "ApplicationFrameWindow", make_proc(7009, image_path=r"C:\Windows\System32\ApplicationFrameHost.exe")),
            ("self_pid", 610, SELF_PID, "diannow", "HostWnd", self.backend.self_info),
            ("self_child_worker", 611, 7011, "python", "WorkerWnd", make_proc(7011, creation_time=SELF_CREATION + 10, parent_pid=SELF_PID, image_path=r"C:\Python\python.exe")),
            ("self_video_worker", 612, 9100, "worker", "WorkerWnd", make_proc(9100, image_path=r"C:\Python\python.exe")),
            ("self_named", 613, 7013, "diannow-tray", "TrayWnd", make_proc(7013, image_path=r"C:\Apps\diannow-tray.exe")),
            ("other_user", 614, 7014, "notepad", "Notepad", make_proc(7014, user_sid=OTHER_USER_SID)),
            ("system_sid", 615, 7015, "notepad", "Notepad", make_proc(7015, user_sid=SYSTEM_SID)),
            ("session_zero", 616, 7016, "notepad", "Notepad", make_proc(7016, session_id=0, token_session_id=0)),
            ("other_session", 617, 7017, "notepad", "Notepad", make_proc(7017, session_id=2, token_session_id=2)),
            ("elevated_target", 618, 7018, "adminapp", "AdminWnd", make_proc(7018, elevated=True, integrity=0x3000, image_path=r"C:\Apps\adminapp.exe")),
            ("system_integrity", 619, 7019, "sysapp", "SysWnd", make_proc(7019, integrity=0x4000, image_path=r"C:\Apps\sysapp.exe")),
        ]
        for label, hwnd, pid, name, kind, proc in cases:
            self.backend.add_window(hwnd, pid, name, label, kind, proc=proc)

        rows = await self._list_windows()
        by_title = {r["title"]: r for r in rows}
        for label, *_ in cases:
            row = by_title[label]
            self.assertFalse(row["canClose"], f"{label} must not allow close")
            self.assertFalse(row["canTerminate"], f"{label} must not allow terminate")
            self.assertTrue(row.get("exitReason"), f"{label} should report a deny reason")
            with self.assertRaises(ValueError, msg=f"{label} close must fail"):
                await self.session.command(dict(op="windowClose", id=20, ref=row["ref"]))
            with self.assertRaises(ValueError, msg=f"{label} end prepare must fail"):
                await self.session.command(dict(op="windowEndPrepare", id=21, ref=row["ref"]))

        # Also test refusing privilege escalation when OpenProcess(PROCESS_TERMINATE) is denied by OS ACL.
        self.backend.add_window(620, 7020, "protectedacl", "Restricted App", "AppWnd")
        self.backend.terminate_open_denied.add(7020)
        rows = await self._list_windows()
        restricted = next(r for r in rows if r["title"] == "Restricted App")
        with self.assertRaises(RuntimeError):
            await self.session.command(dict(op="windowEndPrepare", id=22, ref=restricted["ref"]))

        self.assertEqual(self.backend.post_close_calls, [])
        self.assertEqual(self.backend.terminate_calls, [])

    async def test_rejects_stale_refs_hwnd_reuse_and_pid_reuse_including_toctou(self):
        # 1. Stale ref after catalogue refresh or reset_access clear.
        self.backend.add_window(701, 8001, "notepad", "A.txt", "Notepad")
        first = await self._list_windows()
        old_ref = first[0]["ref"]
        prep_old = await self.session.command(dict(op="windowEndPrepare", id=2, ref=old_ref))
        second = await self._list_windows()
        new_ref = second[0]["ref"]
        self.assertNotEqual(old_ref, new_ref)
        with self.assertRaises(ValueError):
            await self.session.command(dict(op="windowClose", id=3, ref=old_ref))
        with self.assertRaises(ValueError):
            await self.session.command(dict(op="windowEndConfirm", id=4, ref=old_ref, token=prep_old["token"]))

        # Clearing window_choices (as Session.reset_access does) invalidates refs immediately.
        self.session.window_choices.clear()
        with self.assertRaises(ValueError):
            await self.session.command(dict(op="windowClose", id=5, ref=new_ref))

        # 2. HWND reused by a different PID before WM_CLOSE.
        rows = await self._list_windows()
        ref = rows[0]["ref"]
        self.backend.windows[701] = win.App(701, 8099, "other", "Other", "Notepad")
        self.backend.procs[8099] = make_proc(8099, image_path=r"C:\Apps\other.exe")
        with self.assertRaises(RuntimeError):
            await self.session.command(dict(op="windowClose", id=6, ref=ref))
        self.assertEqual(self.backend.post_close_calls, [])

        # 3. HWND reused in same PID with a different window class.
        self.backend.add_window(702, 8002, "notepad", "B.txt", "Notepad")
        rows = await self._list_windows()
        ref2 = next(r["ref"] for r in rows if r["title"] == "B.txt")
        self.backend.windows[702] = win.App(702, 8002, "notepad", "B.txt", "ChangedDialogClass")
        with self.assertRaises(RuntimeError):
            await self.session.command(dict(op="windowClose", id=7, ref=ref2))
        self.assertEqual(self.backend.post_close_calls, [])

        # 4. PID reused with new creation_time between catalogue and windowClose.
        self.backend.add_window(703, 8003, "notepad", "C.txt", "Notepad", proc=make_proc(8003, creation_time=610_000))
        rows = await self._list_windows()
        ref3 = next(r["ref"] for r in rows if r["title"] == "C.txt")
        self.backend.procs[8003] = make_proc(8003, creation_time=999_999)
        with self.assertRaises(RuntimeError):
            await self.session.command(dict(op="windowClose", id=8, ref=ref3))
        self.assertEqual(self.backend.post_close_calls, [])

        # 5. TOCTOU PID reuse between prepare and TerminateProcess (detected on the opened handle!).
        self.backend.add_window(704, 8004, "notepad", "D.txt", "Notepad", proc=make_proc(8004, creation_time=620_000))
        rows = await self._list_windows()
        ref4 = next(r["ref"] for r in rows if r["title"] == "D.txt")
        prep4 = await self.session.command(dict(op="windowEndPrepare", id=9, ref=ref4))
        # Simulate PID 8004 recycling right as TerminateProcess handle is opened.
        def recycle_pid(_pid):
            self.backend.procs[8004] = make_proc(8004, creation_time=999_888)

        self.backend.before_terminate_hook = recycle_pid
        with self.assertRaises(RuntimeError):
            await self.session.command(dict(op="windowEndConfirm", id=10, ref=ref4, token=prep4["token"]))
        self.assertEqual(self.backend.terminate_calls, [])

    async def test_catalogue_backward_compatibility_single_arg_call(self):
        app = self.backend.add_window(801, 8101, "notepad", "Compat.txt", "Notepad")
        rows = self.session.catalogue([app])
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["title"], "Compat.txt")
        self.assertEqual(row["app"], "notepad")
        self.assertFalse(row["minimized"])
        self.assertFalse(row["selected"])
        self.assertTrue(row["canClose"])
        self.assertTrue(row["canTerminate"])
        self.assertIs(self.session.window_choices[row["ref"]], app)
