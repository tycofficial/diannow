"""Expose DirectShow camera controls and set the widest native lens zoom."""
from contextlib import contextmanager, suppress
import ctypes as c

from audio_routing import GUID, call, release

SYSTEM_DEVICE_ENUM = '62BE5D10-60EB-11D0-BD3B-00A0C911CE86'
CREATE_DEVICE_ENUM = '29840822-5B84-11D0-BD3B-00A0C911CE86'
VIDEO_INPUT = '860BB310-5D01-11D0-BD3B-00A0C911CE86'
BASE_FILTER = '56A86895-0AD4-11CE-B03A-0020AF0BA770'
CAMERA_CONTROL = 'C6E13370-30AC-11D0-A18C-00A0C9118956'
VIDEO_PROC_AMP = 'C6E13360-30AC-11D0-A18C-00A0C9118956'
ZOOM = 3
MANUAL = 2


@contextmanager
def widest_lens(camera):
    backend = getattr(camera, 'getBackendName', None)
    if backend is None or backend() != 'DSHOW':
        yield None, None
        return

    ole = c.WinDLL('ole32')
    ole.CoInitializeEx.argtypes = (c.c_void_p, c.c_ulong)
    ole.CoInitializeEx.restype = c.c_long
    ole.CoCreateInstance.argtypes = (c.POINTER(GUID), c.c_void_p, c.c_ulong,
                                     c.POINTER(GUID), c.POINTER(c.c_void_p))
    ole.CoCreateInstance.restype = c.c_long
    device_enum, monikers, moniker, device, control, proc_amp = (c.c_void_p() for _ in range(6))
    pointer = c.POINTER(c.c_void_p)
    long_pointer = c.POINTER(c.c_long)
    initialized = ole.CoInitializeEx(None, 2)  # Same apartment as OpenCV DirectShow.
    get_value = set_value = restore = None
    try:
        try:
            code = ole.CoCreateInstance(c.byref(GUID(SYSTEM_DEVICE_ENUM)), None, 1,
                                        c.byref(GUID(CREATE_DEVICE_ENUM)), c.byref(device_enum))
            if code < 0 or not device_enum:
                raise OSError('No DirectShow device enumerator')
            call(device_enum, 3, c.POINTER(GUID), pointer, c.c_ulong)(
                c.byref(GUID(VIDEO_INPUT)), c.byref(monikers), 0)
            if not monikers:
                raise OSError('No DirectShow video input')
            # OpenCV opens device 0 using the same category and order.
            call(monikers, 3, c.c_ulong, pointer, c.c_void_p)(1, c.byref(moniker), None)
            if not moniker:
                raise OSError('No DirectShow camera')
            call(moniker, 8, c.c_void_p, c.c_void_p, c.POINTER(GUID), pointer)(
                None, None, c.byref(GUID(BASE_FILTER)), c.byref(device))
            if not device:
                raise OSError('No DirectShow camera filter')
            with suppress(OSError, ValueError):
                call(device, 0, c.POINTER(GUID), pointer)(
                    c.byref(GUID(VIDEO_PROC_AMP)), c.byref(proc_amp))
            with suppress(OSError, ValueError):
                call(device, 0, c.POINTER(GUID), pointer)(
                    c.byref(GUID(CAMERA_CONTROL)), c.byref(control))
            if control:
                minimum, maximum, step, default, capabilities = (c.c_long() for _ in range(5))
                call(control, 3, c.c_long, *([long_pointer] * 5))(
                    ZOOM, *(c.byref(value) for value in (minimum, maximum, step, default, capabilities)))
                current, flags = c.c_long(), c.c_long()
                get_value = call(control, 5, c.c_long, long_pointer, long_pointer)
                get_value(ZOOM, c.byref(current), c.byref(flags))
                if capabilities.value & MANUAL and current.value > minimum.value:
                    set_value = call(control, 4, c.c_long, c.c_long, c.c_long)
                    set_value(ZOOM, minimum.value, MANUAL)
                    restore = minimum.value, current.value, flags.value
        except (OSError, ValueError):
            # A fixed lens or backend without hardware zoom keeps its full
            # native frame. A missing control never blocks camera sharing.
            pass
        yield (control if control else None, proc_amp if proc_amp else None)
    finally:
        if restore:
            minimum, original, flags = restore
            with suppress(OSError):
                current, mode = c.c_long(), c.c_long()
                get_value(ZOOM, c.byref(current), c.byref(mode))
                if current.value == minimum and mode.value == MANUAL:
                    set_value(ZOOM, original, flags or MANUAL)
        for obj in (proc_amp, control, device, moniker, monikers, device_enum):
            if obj:
                release(obj)
        if initialized >= 0:
            ole.CoUninitialize()
