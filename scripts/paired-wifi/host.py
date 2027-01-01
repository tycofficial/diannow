"""Stable entry point for the existing Windows launcher."""
import sys

BELOW_NORMAL_PRIORITY_CLASS = 0x4000
NORMAL_PRIORITY_CLASS = 0x20


def _restore_normal_priority():
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        get_current_process = kernel32.GetCurrentProcess
        get_current_process.argtypes = ()
        get_current_process.restype = wintypes.HANDLE

        get_priority_class = kernel32.GetPriorityClass
        get_priority_class.argtypes = (wintypes.HANDLE,)
        get_priority_class.restype = wintypes.DWORD

        set_priority_class = kernel32.SetPriorityClass
        set_priority_class.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        set_priority_class.restype = wintypes.BOOL

        handle = get_current_process()
        if not handle:
            return False
        if get_priority_class(handle) != BELOW_NORMAL_PRIORITY_CLASS:
            return False
        return bool(set_priority_class(handle, NORMAL_PRIORITY_CLASS))
    except Exception:
        return False


def _main():
    _restore_normal_priority()
    import argparse
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from engine.host import launch

    parser = argparse.ArgumentParser(prog="Diannow Pro")
    parser.add_argument("--state", type=Path, required=True)
    return launch(parser.parse_args().state)


if __name__ == "__main__":
    raise SystemExit(_main())
