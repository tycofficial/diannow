"""Observe lid transitions and the active session without polling the desktop."""
from __future__ import annotations

import ctypes as c
import threading
import uuid
from ctypes import wintypes as w

from .windows import B,H,I,P,U,W,L,entry,user,kernel

LID = uuid.UUID("ba3e0f4d-b817-4094-a2d1-d56379e6a0f3").bytes_le
terminal = c.WinDLL("Wtsapi32")
query = entry(terminal,"WTSQuerySessionInformationW",B,H,U,U,P,P)
release = entry(terminal,"WTSFreeMemory",None,P)
open_input = entry(user,"OpenInputDesktop",H,U,B,U)
get_object = entry(user,"GetUserObjectInformationW",B,H,I,P,U,P)
close_input = entry(user,"CloseDesktop",B,H)
lock = entry(user,"LockWorkStation",B)
post = entry(user,"PostThreadMessageW",B,U,U,W,L)
current = entry(kernel,"GetCurrentThreadId",U)


def desktop_unlocked():
    p, length = P(), U()
    if not query(None,0xffffffff,25,c.byref(p),c.byref(length)):
        return False
    try:
        offset = 8 if c.sizeof(P)==8 else 4
        if length.value < offset+12 or U.from_address(p.value).value != 1:
            return False
        if U.from_address(p.value+offset+4).value!=0 or U.from_address(p.value+offset+8).value!=1:
            return False
    finally:
        release(p)
    desktop = open_input(0,False,1)
    if not desktop:
        return False
    name = c.create_unicode_buffer(192)
    try:
        return bool(get_object(desktop,2,name,c.sizeof(name),c.byref(length))
                    and name.value.casefold()=="default")
    finally:
        close_input(desktop)


class Guard:
    def __init__(self, quiet, changed):
        self.is_quiet,self.changed = quiet,changed
        self.mode,self.opened,self.unlocked = "locked",None,False
        self.epoch = 0
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self._listen,daemon=True,name="Diannow-Access")
        self.tid = None
        self.closed = False
        self.locking = False
        self.lock_seen = False

    def start(self):
        self.thread.start()

    def stop(self):
        self.closed = True
        if self.tid:
            post(self.tid,0x12,0,0)
        if self.thread.is_alive():
            self.thread.join(1.2)

    def _apply(self, unlocked):
        self.unlocked = unlocked and not self.locking
        value = "locked"
        if self.unlocked and self.opened is not None and not self.closed:
            value = "view" if self.opened else "control"
        if value != self.mode:
            self.mode = value
            self.epoch += 1
            self.changed(value)
        if self.opened is not None:
            self.ready.set()

    def _lid(self, opened):
        if self.opened==opened:
            return
        previous,self.opened = self.opened,opened
        if previous is False and opened and self.is_quiet():
            self.locking = True
            self.lock_seen = False
            self._apply(False)
            if not lock():
                self.locking = False
        self._apply(desktop_unlocked())

    def _listen(self):
        proc = c.WINFUNCTYPE(L,H,U,W,L)
        dispatch = entry(user,"DefWindowProcW",L,H,U,W,L)
        register = entry(user,"RegisterPowerSettingNotification",H,H,P,U)
        sessions = entry(terminal,"WTSRegisterSessionNotification",B,H,U)
        create = entry(user,"CreateWindowExW",H,U,w.LPCWSTR,w.LPCWSTR,U,I,I,I,I,H,H,H,P)
        replace = entry(user,"SetWindowLongPtrW",L,H,I,P)
        get = entry(user,"GetMessageW",I,P,H,U,U)
        run = entry(user,"DispatchMessageW",L,P)
        self.tid = current()
        hwnd = create(0,"STATIC","Diannow Pro Session",0,0,0,0,0,None,None,None,None)
        if not hwnd:
            self.ready.set()
            return

        @proc
        def event(window, msg, arg, value):
            try:
                if msg==0x218 and arg==0x8013 and value:
                    if c.string_at(value,16)==LID and U.from_address(value+16).value==4:
                        self._lid(bool(U.from_address(value+20).value))
                    return 1
                if msg==0x2b1:
                    if arg in (2,4,6,7):
                        self.lock_seen = True
                        self._apply(False)
                    else:
                        if arg==8:
                            self.locking = False
                        self._apply(desktop_unlocked())
                    return 0
                if msg==0x113:
                    safe = desktop_unlocked()
                    if self.locking and not safe:
                        self.lock_seen = True
                    if self.lock_seen and safe:
                        self.locking = False
                    self._apply(safe)
                    return 0
            except Exception:
                self._apply(False)
            return dispatch(window,msg,arg,value)

        original = replace(hwnd,-4,c.cast(event,P))
        watcher = None
        try:
            if not original:
                return
            sessions(hwnd,0)
            control = c.create_string_buffer(LID)
            watcher = register(hwnd,c.byref(control),0)
            entry(user,"SetTimer",W,H,W,U,P)(hwnd,1,2200,None)
            message = w.MSG()
            while not self.closed and get(c.byref(message),None,0,0)>0:
                run(c.byref(message))
        finally:
            self.ready.set()
            self._apply(False)
            if watcher:
                entry(user,"UnregisterPowerSettingNotification",B,H)(watcher)
            entry(terminal,"WTSUnRegisterSessionNotification",B,H)(hwnd)
            if original:
                replace(hwnd,-4,original)
            entry(user,"DestroyWindow",B,H)(hwnd)
