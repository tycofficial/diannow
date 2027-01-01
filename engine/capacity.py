"""Read a single, system-wide processor performance counter while streaming."""
from __future__ import annotations

import ctypes as c
import threading

from .windows import system_ticks


class Value(c.Structure):
    _fields_ = (("status",c.c_uint32),("value",c.c_double))


class Capacity:
    # Optional Windows telemetry only. A missing provider must never block
    # video, change a power setting, or force the viewer to reconnect.
    def __init__(self):
        self.lock = threading.Lock()
        self.handle = c.c_void_p()
        self.counter = c.c_void_p()
        self.api = self.previous = None
        self.disabled = False

    def _close(self):
        self.disabled = True
        if self.handle.value and self.api:
            self.api.PdhCloseQuery(self.handle)
        self.handle = c.c_void_p()

    def close(self):
        with self.lock:
            self._close()

    def sample(self):
        with self.lock:
            if self.disabled:
                return None
            try:
                if not self.api:
                    self.api = c.WinDLL("pdh")
                    path = r"\Processor Information(_Total)\% Processor Performance"
                    if (self.api.PdhOpenQueryW(None,0,c.byref(self.handle))
                            or self.api.PdhAddEnglishCounterW(self.handle,path,0,c.byref(self.counter))):
                        self._close()
                        return None
                before,self.previous = self.previous,system_ticks()
                if self.api.PdhCollectQueryData(self.handle):
                    self._close()
                    return None
                if not before or not self.previous:
                    return None
                idle,total = (a-b for a,b in zip(self.previous,before))
                value = Value()
                # PDH_FMT_DOUBLE | PDH_FMT_NOCAP100, including boost.
                if (total<=0 or self.api.PdhGetFormattedCounterValue(self.counter,0x8200,None,c.byref(value))
                        or value.status not in (0,1) or not 0<value.value<500):
                    return None
                return round(value.value,1),max(0,min(100,round(100-100*idle/total,1)))
            except (OSError,AttributeError,ValueError,TypeError):
                self._close()
                return None
