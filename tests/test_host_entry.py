"""Unit tests for the Windows host entry point priority restoration."""
import builtins
from contextlib import ExitStack
import ctypes
import importlib.util
from pathlib import Path
import runpy
import sys
import types
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
HOST_SCRIPT = REPO_ROOT / "scripts" / "paired-wifi" / "host.py"
FAKE_HANDLE = 0xFFFFFFFFFFFFFFFF

try:
    from ctypes import wintypes as _WINTYPES
    _HAS_REAL_WINTYPES = True
except (ImportError, ValueError):
    _WINTYPES = types.SimpleNamespace(
        HANDLE=ctypes.c_void_p,
        DWORD=ctypes.c_uint32,
        BOOL=ctypes.c_int,
    )
    _HAS_REAL_WINTYPES = False


class _FakeFunc:
    def __init__(self, impl):
        self._impl = impl
        self.argtypes = None
        self.restype = None
        self.calls = []
        self.signatures_at_call = []

    def __call__(self, *args):
        self.calls.append(args)
        self.signatures_at_call.append((self.argtypes, self.restype))
        return self._impl(*args)


def _fake_engine_modules(launch_fn):
    engine_pkg = types.ModuleType("engine")
    engine_pkg.__path__ = []
    engine_host = types.ModuleType("engine.host")
    engine_host.launch = launch_fn
    engine_pkg.host = engine_host
    return {"engine": engine_pkg, "engine.host": engine_host}


def _make_kernel32(
    *,
    events,
    handle=FAKE_HANDLE,
    priority=0x4000,
    set_result=1,
    get_error=None,
    set_error=None,
):
    def get_current_process():
        events.append("GetCurrentProcess")
        return handle

    def get_priority_class(proc_handle):
        events.append(("GetPriorityClass", proc_handle))
        if get_error is not None:
            raise get_error
        return priority

    def set_priority_class(proc_handle, new_priority):
        events.append(("SetPriorityClass", proc_handle, new_priority))
        if set_error is not None:
            raise set_error
        return set_result

    return types.SimpleNamespace(
        GetCurrentProcess=_FakeFunc(get_current_process),
        GetPriorityClass=_FakeFunc(get_priority_class),
        SetPriorityClass=_FakeFunc(set_priority_class),
    )


class HostEntryTests(unittest.TestCase):
    def _run_host_main(
        self,
        *,
        platform="win32",
        state_arg="state/host.json",
        windll_factory=None,
        launch_return=0,
        events=None,
    ):
        events = [] if events is None else events
        launched = []
        sys_path0 = []

        def fake_launch(state):
            launched.append(state)
            sys_path0.append(sys.path[0])
            events.append(("launch", state))
            return launch_return

        real_import = builtins.__import__
        tracked = {"argparse", "pathlib", "engine.host"}

        def tracking_import(name, globals=None, locals=None, fromlist=(), level=0):
            if name in tracked:
                events.append(f"import:{name}")
            return real_import(name, globals, locals, fromlist, level)

        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(sys, "platform", platform))
            stack.enter_context(
                mock.patch.object(sys, "argv", [str(HOST_SCRIPT), "--state", state_arg])
            )
            stack.enter_context(mock.patch.object(sys, "path", list(sys.path)))
            stack.enter_context(
                mock.patch.dict(sys.modules, _fake_engine_modules(fake_launch))
            )
            if not _HAS_REAL_WINTYPES:
                stack.enter_context(
                    mock.patch.object(ctypes, "wintypes", _WINTYPES, create=True)
                )
                stack.enter_context(
                    mock.patch.dict(sys.modules, {"ctypes.wintypes": _WINTYPES})
                )
            if windll_factory is not None:
                stack.enter_context(
                    mock.patch.object(ctypes, "WinDLL", windll_factory, create=True)
                )
            stack.enter_context(
                mock.patch.object(builtins, "__import__", new=tracking_import)
            )
            with self.assertRaises(SystemExit) as ctx:
                runpy.run_path(str(HOST_SCRIPT), run_name="__main__")

        return ctx.exception.code, launched, sys_path0, events

    def test_import_has_no_side_effects(self):
        windll_mock = mock.Mock()
        launched = []
        imported = []
        real_import = builtins.__import__
        blocked = {"ctypes", "argparse", "pathlib", "engine.host"}

        def tracking_import(name, globals=None, locals=None, fromlist=(), level=0):
            if name in blocked:
                imported.append(name)
            return real_import(name, globals, locals, fromlist, level)

        spec = importlib.util.spec_from_file_location("host_entry_check", str(HOST_SCRIPT))
        self.assertIsNotNone(spec)
        self.assertIsNotNone(spec.loader)
        module = importlib.util.module_from_spec(spec)
        original_path = list(sys.path)

        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(sys, "platform", "win32"))
            stack.enter_context(mock.patch.object(sys, "path", list(sys.path)))
            stack.enter_context(
                mock.patch.dict(
                    sys.modules,
                    _fake_engine_modules(lambda state: launched.append(state) or 0),
                )
            )
            stack.enter_context(
                mock.patch.object(ctypes, "WinDLL", windll_mock, create=True)
            )
            stack.enter_context(
                mock.patch.object(builtins, "__import__", new=tracking_import)
            )
            spec.loader.exec_module(module)
            self.assertEqual(sys.path, original_path)

        windll_mock.assert_not_called()
        self.assertEqual(launched, [])
        self.assertEqual(imported, [])

    def test_below_normal_restored_before_imports_and_forwards_exit_code(self):
        events = []
        kernel32 = _make_kernel32(events=events, priority=0x4000, set_result=1)
        windll_mock = mock.Mock(return_value=kernel32)

        exit_code, launched, sys_path0, events = self._run_host_main(
            state_arg="state/host.json",
            windll_factory=windll_mock,
            launch_return=7,
            events=events,
        )

        self.assertEqual(exit_code, 7)
        self.assertEqual(launched, [Path("state/host.json")])
        self.assertEqual(sys_path0, [str(REPO_ROOT)])
        windll_mock.assert_called_once_with("kernel32", use_last_error=True)
        self.assertEqual(
            kernel32.GetCurrentProcess.signatures_at_call,
            [((), _WINTYPES.HANDLE)],
        )
        self.assertEqual(
            kernel32.GetPriorityClass.signatures_at_call,
            [((_WINTYPES.HANDLE,), _WINTYPES.DWORD)],
        )
        self.assertEqual(
            kernel32.SetPriorityClass.signatures_at_call,
            [((_WINTYPES.HANDLE, _WINTYPES.DWORD), _WINTYPES.BOOL)],
        )
        self.assertEqual(
            events,
            [
                "GetCurrentProcess",
                ("GetPriorityClass", FAKE_HANDLE),
                ("SetPriorityClass", FAKE_HANDLE, 0x20),
                "import:argparse",
                "import:pathlib",
                "import:engine.host",
                ("launch", Path("state/host.json")),
            ],
        )

    def test_only_below_normal_priority_is_modified(self):
        for priority in (0x20, 0x40, 0x8000, 0x80, 0x100, 0):
            with self.subTest(priority=hex(priority)):
                events = []
                kernel32 = _make_kernel32(events=events, priority=priority)
                exit_code, launched, _, _ = self._run_host_main(
                    state_arg="state/other.json",
                    windll_factory=mock.Mock(return_value=kernel32),
                    launch_return=0,
                    events=events,
                )
                self.assertEqual(exit_code, 0)
                self.assertEqual(launched, [Path("state/other.json")])
                self.assertEqual(kernel32.GetCurrentProcess.calls, [()])
                self.assertEqual(kernel32.GetPriorityClass.calls, [(FAKE_HANDLE,)])
                self.assertEqual(kernel32.SetPriorityClass.calls, [])

    def test_non_windows_skips_win32_and_launches(self):
        windll_mock = mock.Mock()
        exit_code, launched, _, _ = self._run_host_main(
            platform="linux",
            state_arg="state/linux.json",
            windll_factory=windll_mock,
            launch_return=3,
        )
        self.assertEqual(exit_code, 3)
        self.assertEqual(launched, [Path("state/linux.json")])
        windll_mock.assert_not_called()

    def test_api_failures_continue_launch_with_args_and_exit_code(self):
        cases = (
            ("set_returns_zero", {"priority": 0x4000, "set_result": 0}, None),
            ("set_denied", {"priority": 0x4000, "set_error": PermissionError("denied")}, None),
            ("get_error", {"get_error": OSError("query failed")}, None),
            ("null_handle", {"handle": 0}, None),
            ("windll_error", None, OSError("kernel32 failed")),
        )
        for label, kernel_kwargs, windll_error in cases:
            with self.subTest(case=label):
                events = []
                if windll_error is not None:
                    kernel32 = None
                    windll_mock = mock.Mock(side_effect=windll_error)
                else:
                    kernel32 = _make_kernel32(events=events, **kernel_kwargs)
                    windll_mock = mock.Mock(return_value=kernel32)

                exit_code, launched, _, _ = self._run_host_main(
                    state_arg="state/fail.json",
                    windll_factory=windll_mock,
                    launch_return=5,
                    events=events,
                )
                self.assertEqual(exit_code, 5)
                self.assertEqual(launched, [Path("state/fail.json")])
                if label in ("set_returns_zero", "set_denied"):
                    self.assertEqual(kernel32.SetPriorityClass.calls, [(FAKE_HANDLE, 0x20)])
                elif label in ("get_error", "null_handle"):
                    self.assertEqual(kernel32.SetPriorityClass.calls, [])


if __name__ == "__main__":
    unittest.main()
