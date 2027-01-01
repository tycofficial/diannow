"""Win32 geometry and window operations in physical pixels.

Keep untrusted window IDs out of the Win32 API. Callers pass only windows from
their current catalogue and verify process ownership again before each change.
"""
from __future__ import annotations

import ctypes as c
import os
from ctypes import wintypes as w
from dataclasses import dataclass
from pathlib import Path

user = c.WinDLL("user32",use_last_error=True)
kernel = c.WinDLL("kernel32",use_last_error=True)
dwm = c.WinDLL("dwmapi")
shell = c.WinDLL("shell32")
shcore = c.WinDLL("shcore")
H, P, U, I, B, S = c.c_void_p,c.c_void_p,w.DWORD,c.c_int,w.BOOL,w.LPCWSTR
W,L = c.c_size_t,c.c_ssize_t


def entry(dll, name, result, *args):
    f = getattr(dll,name)
    f.argtypes = list(args)
    f.restype = result
    return f


class MediaTimer:
    """Balance every successful timing request, without changing the power plan."""
    def __init__(self):
        self.api = None
        self.interval = 0
        self.denied = False

    def update(self, active):
        if bool(self.interval)==bool(active):
            if not active:
                self.denied = False
            return
        try:
            if active and not self.denied:
                # 2 ms was as effective here as 1 ms. This is per-process on
                # supported Windows versions. Never hold it for idle pairing.
                if self.api is None:
                    self.api = c.WinDLL("winmm")
                if self.api.timeBeginPeriod(2)==0:
                    self.interval = 2
                else:
                    self.denied = True
            elif not active and self.api.timeEndPeriod(self.interval)==0:
                self.interval = 0
        except (AttributeError,OSError):
            self.denied = True


class _Memory(c.Structure):
    _fields_ = [("length",U),("load",U),("total",c.c_uint64),("free",c.c_uint64),
                ("remaining",c.c_uint64*5)]


class _ProcessMemory(c.Structure):
    _fields_ = [("length",U),("faults",U),("peak",W),("resident",W),("remaining",W*6)]


_MB = 1024*1024


def system_ticks():
    """Cumulative idle and total CPU time. No process enumeration."""
    idle,kernel_time,user_time = c.c_uint64(),c.c_uint64(),c.c_uint64()
    if entry(kernel,"GetSystemTimes",B,P,P,P)(c.byref(idle),c.byref(kernel_time),c.byref(user_time)):
        return idle.value,kernel_time.value+user_time.value
    return None


def memory_sample():
    """Only aggregate memory state and counters for this process."""
    result = {}
    try:
        m = _Memory()
        m.length = c.sizeof(m)
        if entry(kernel,"GlobalMemoryStatusEx",B,P)(c.byref(m)):
            result.update(freeMB=m.free//_MB,loadPercent=m.load)
        p = _ProcessMemory()
        p.length = c.sizeof(p)
        handle = entry(kernel,"GetCurrentProcess",H)()
        if entry(kernel,"K32GetProcessMemoryInfo",B,H,P,U)(handle,c.byref(p),p.length):
            result.update(residentMB=p.resident//_MB,pageFaults=p.faults)
    except (AttributeError,OSError):
        pass
    return result


class InteractivePriority:
    """Windows High during an authorized session. Restore the launcher's class."""
    HIGH = 0x80
    def __init__(self):
        self.handle = entry(kernel,"GetCurrentProcess",H)()
        self.read = entry(kernel,"GetPriorityClass",U,H)
        self.write = entry(kernel,"SetPriorityClass",B,H,U)
        self.saved = None
        self.live = False

    def prepare(self):
        """Protect the small rendezvous process, never the capture workers."""
        if self.read(self.handle)==0x4000:
            self.write(self.handle,0x20)
        try:
            get = entry(kernel,"GetProcessWorkingSetSizeEx",B,H,P,P,P)
            set_size = entry(kernel,"SetProcessWorkingSetSizeEx",B,H,W,W,U)
            low,high,flags = W(),W(),U()
            def query():
                return get(self.handle,c.byref(low),c.byref(high),c.byref(flags))
            if not query():
                return 0
            if flags.value & 1:
                return low.value//_MB
            if flags.value & 4 or low.value>32*_MB:
                return 0  # Respect explicit limits already set by the OS.
            if (set_size(self.handle,32*_MB,max(high.value,96*_MB),(flags.value & 12)|1)
                    and query() and flags.value & 1):
                return low.value//_MB
        except (AttributeError,OSError):
            pass
        return 0

    def update(self, live):
        if self.live==live:
            return
        self.live = live
        current = self.read(self.handle)
        if live:
            if current in (0x40,0x4000,0x20,0x8000) and self.write(self.handle,self.HIGH):
                self.saved = current
        elif self.saved is not None:
            if current==self.HIGH and not self.write(self.handle,self.saved):
                self.live = True  # Retry restoration on the next status tick.
                return
            self.saved = None


def enable_dpi():
    return bool(entry(user,"SetProcessDpiAwarenessContext",B,P)(-4))


def window_density(hwnd):
    """Physical pixels per Windows layout unit on this window's monitor."""
    dpi = entry(user,"GetDpiForWindow",U,H)(hwnd)
    if not dpi or dpi == 96:
        # System-scaled apps may report 96 even on a high-density monitor.
        monitor = entry(user,"MonitorFromWindow",H,H,U)(hwnd,2)
        dx,dy = U(),U()
        if monitor and entry(shcore,"GetDpiForMonitor",I,H,I,P,P)(monitor,0,c.byref(dx),c.byref(dy)) == 0:
            dpi = dx.value
    return min(3., max(1., dpi/96.))


def is_ok(success, text):
    if not success:
        raise RuntimeError(text)


class Mode(c.Structure):
    _fields_ = [("adapter",c.c_wchar*32),("version",w.WORD),("build",w.WORD),
                ("size",w.WORD),("extra",w.WORD),("valid",U),
                ("x",I),("y",I),("orientation",U),("fixed",U),
                ("printing",c.c_short*5),("form",c.c_wchar*32),("density",w.WORD),
                ("depth",U),("width",U),("height",U),("flags",U),("refresh",U),
                ("padding",U*8)]

    def __init__(self):
        super().__init__()
        self.size = c.sizeof(type(self))


class Adapter(c.Structure):
    _fields_ = [("size",U),("id",c.c_wchar*32),("description",c.c_wchar*128),
                ("flags",U),("device",c.c_wchar*128),("key",c.c_wchar*128)]

    def __init__(self):
        super().__init__()
        self.size = c.sizeof(type(self))


class MonitorInfo(c.Structure):
    _fields_ = [("size",U),("bounds",w.RECT),("work",w.RECT),("flags",U),("id",c.c_wchar*32)]


class Position(c.Structure):
    _fields_ = [("size",U),("flags",U),("show",U),("minimum",w.POINT),
                ("maximum",w.POINT),("normal",w.RECT)]

    def __init__(self):
        super().__init__()
        self.size = c.sizeof(type(self))


@dataclass(frozen=True)
class Box:
    x: int
    y: int
    width: int
    height: int

    @classmethod
    def rect(cls, r):
        return cls(r.left,r.top,r.right-r.left,r.bottom-r.top)

    def point(self, u, v):
        return (self.x+round(u*max(0,self.width-1)), self.y+round(v*max(0,self.height-1)))

    def overlaps(self, other):
        return (min(self.x+self.width,other.x+other.width)>max(self.x,other.x)
                and min(self.y+self.height,other.y+other.height)>max(self.y,other.y))


@dataclass(frozen=True)
class Screen:
    name: str
    primary: bool
    virtual: bool
    number: int
    area: Box
    work: Box
    hz: int

    def describe(self):
        return dict(primary=self.primary,virtual=self.virtual,number=self.number,
                    width=self.area.width,height=self.area.height,hz=self.hz)


monitors_cb = c.WINFUNCTYPE(B,H,H,c.POINTER(w.RECT),L)
monitor_info = entry(user,"GetMonitorInfoW",B,H,P)
enum_monitors = entry(user,"EnumDisplayMonitors",B,H,P,monitors_cb,L)
enum_adapters = entry(user,"EnumDisplayDevicesW",B,S,U,P,U)
settings = entry(user,"EnumDisplaySettingsW",B,S,U,P)
change = entry(user,"ChangeDisplaySettingsExW",I,S,P,H,U,P)
geometry = entry(user,"GetWindowRect",B,H,P)
client_rect = entry(user,"GetClientRect",B,H,P)
to_screen = entry(user,"ClientToScreen",B,H,P)
get_place = entry(user,"GetWindowPlacement",B,H,P)
set_place = entry(user,"SetWindowPlacement",B,H,P)
place = entry(user,"SetWindowPos",B,H,H,I,I,I,I,U)
activate = entry(user,"SetForegroundWindow",B,H)
foreground = entry(user,"GetForegroundWindow",H)
related = entry(user,"GetWindow",H,H,U)
enabled = entry(user,"IsWindowEnabled",B,H)
show_async = entry(user,"ShowWindowAsync",B,H,I)
minimized = entry(user,"IsIconic",B,H)
maximized = entry(user,"IsZoomed",B,H)
visible = entry(user,"IsWindowVisible",B,H)
is_window = entry(user,"IsWindow",B,H)
ancestor = entry(user,"GetAncestor",H,H,U)
attr = entry(dwm,"DwmGetWindowAttribute",I,H,U,P,U)
send = entry(user,"SendMessageTimeoutW",L,H,U,W,L,U,U,P)
post = entry(user,"PostMessageW",B,H,U,W,L)
thread_of = entry(user,"GetWindowThreadProcessId",U,H,P)
window_text = entry(user,"GetWindowTextW",I,H,w.LPWSTR,I)
get_class = entry(user,"GetClassNameW",I,H,w.LPWSTR,I)
style = entry(user,"GetWindowLongW",w.LONG,H,I)
win_cb = c.WINFUNCTYPE(B,H,L)
enum_windows = entry(user,"EnumWindows",B,win_cb,L)
open_process = entry(kernel,"OpenProcess",H,U,B,U)
image_path = entry(kernel,"QueryFullProcessImageNameW",B,H,U,w.LPWSTR,P)
close_handle = entry(kernel,"CloseHandle",B,H)
get_pointer = entry(user,"GetCursorPos",B,P)
cursor_window = entry(user,"WindowFromPoint",H,w.POINT)


def adapters():
    for i in range(64):
        dev = Adapter()
        if not enum_adapters(None,i,c.byref(dev),0):
            break
        if not dev.flags&8:
            yield dev


def virtual(dev):
    return any(x in dev.description.casefold() for x in ("virtual display","mttvdd","iddsampledriver"))


def read_mode(name, index=-1):
    mode = Mode()
    if settings(name,index,c.byref(mode)):
        return mode


def screens():
    info = {d.id:virtual(d) for d in adapters()}
    result = []

    @monitors_cb
    def see(handle,dc,rect,unused):
        data = MonitorInfo()
        data.size = c.sizeof(data)
        if monitor_info(handle,c.byref(data)):
            mode = read_mode(data.id)
            result.append(Screen(data.id, bool(data.flags&1), info.get(data.id,False),
                                 len(result)+1,Box.rect(data.bounds),Box.rect(data.work),
                                 int(mode.refresh) if mode else 60))
        return True

    enum_monitors(None,None,see,0)
    return result


def remote_only(panel, panels):
    return panel.virtual and not panel.primary and not any(
        panel.area.overlaps(p.area) for p in panels if p.name!=panel.name)


def active_mode(name, width, height, x=None, y=None, *, test_only=False):
    # No writes to the persistent display layout, with a driver check before applying.
    m = Mode()
    m.width,m.height,m.valid = width,height,0x00180000
    if x is not None and y is not None:
        m.x,m.y = x,y
        m.valid |= 0x20
    if change(name,c.byref(m),None,2,None)!=0:
        return False
    return test_only or change(name,c.byref(m),None,0,None)==0


def pid(hwnd):
    value = U()
    thread_of(hwnd,c.byref(value))
    return value.value


def class_name(hwnd):
    name = c.create_unicode_buffer(256)
    get_class(hwnd,name,len(name))
    return name.value


def process_path(pid_number):
    h = open_process(0x1000,0,pid_number)
    if not h:
        return ""
    try:
        buffer = c.create_unicode_buffer(1024)
        size = U(len(buffer))
        return buffer.value if image_path(h,0,buffer,c.byref(size)) else ""
    finally:
        close_handle(h)


def process(pid_number):
    return Path(process_path(pid_number)).stem


def cloaked(hwnd):
    value = U()
    return not attr(hwnd,14,c.byref(value),4) and bool(value.value)


def window_box(hwnd, inside=True):
    r = w.RECT()
    if not inside or attr(hwnd,9,c.byref(r),c.sizeof(r))!=0:
        is_ok(geometry(hwnd,c.byref(r)),"窗口已关闭")
    return Box.rect(r)


def client_area(hwnd, width, height):
    area,origin = w.RECT(),w.POINT()
    if not client_rect(hwnd,c.byref(area)) or not to_screen(hwnd,c.byref(origin)):
        return None
    try:
        frame = window_box(hwnd)
    except RuntimeError:
        return None
    if (width,height)!=(frame.width,frame.height):
        return None
    left,top = origin.x-frame.x,origin.y-frame.y
    return left,top,left+area.right,top+area.bottom


def window_position(hwnd):
    saved = Position()
    is_ok(get_place(hwnd,c.byref(saved)),"无法读取窗口位置")
    return saved


def mouse_position():
    p = w.POINT()
    return (p.x,p.y) if get_pointer(c.byref(p)) else (-100000,-100000)


def front_at(x,y):
    target = cursor_window(w.POINT(x,y))
    return ancestor(target,2) if target else None


@dataclass(frozen=True)
class App:
    hwnd: int
    owner: int
    name: str
    title: str
    kind: str

    def available(self):
        return bool(is_window(self.hwnd) and visible(self.hwnd)
                    and pid(self.hwnd)==self.owner and class_name(self.hwnd)==self.kind)


def windows():
    handles = []

    @win_cb
    def collect(hwnd,unused):
        if visible(hwnd) and not style(hwnd,-20)&0x80:
            handles.append(hwnd)
        return True

    enum_windows(collect,0)
    items = []
    for hwnd in handles:
        caption = c.create_unicode_buffer(256)
        if not window_text(hwnd,caption,len(caption)):
            continue
        kind = class_name(hwnd)
        if kind in ("Progman","WorkerW","Shell_TrayWnd","Shell_SecondaryTrayWnd","Windows.UI.Core.CoreWindow"):
            continue
        cloaked = U()
        if not attr(hwnd,14,c.byref(cloaked),4) and cloaked.value:
            continue
        who = pid(hwnd)
        if not who or who==os.getpid():
            continue
        name = process(who)
        if not name or name.casefold() in {"lockapp","logonui","consent","credentialuibroker"}:
            continue
        if not minimized(hwnd):
            try:
                box = window_box(hwnd)
                if min(box.width,box.height)<64:
                    continue
            except RuntimeError:
                continue
        items.append(App(hwnd,who,name,caption.value[:170],kind))
    return items[:90]


def reposition(hwnd, bounds, *, compact=False):
    # Only the narrow, user-selected browser layout may opt out of the
    # WM_WINDOWPOSCHANGING size negotiation. Keep z-order and focus unchanged.
    flags = 0x4014 | (0x0400 if compact else 0)
    return bool(place(hwnd,None,bounds.x,bounds.y,bounds.width,bounds.height,flags))


def request_normal(app):
    # SW_RESTORE alone can bring a minimized window back maximized. Use
    # the window's own workspace coordinates and leave the lease untouched.
    if not app.available():
        return False
    try:
        state = Position.from_buffer_copy(window_position(app.hwnd))
    except (OSError,RuntimeError):
        return False
    state.flags = 4  # WPF_ASYNCWINDOWPLACEMENT, without RESTORETOMAXIMIZED
    state.show = 1   # SW_SHOWNORMAL
    return app.available() and bool(set_place(app.hwnd,c.byref(state)))


def restore_window(app, saved, *, minimize=False):
    if not app.available():
        return False
    # Combine the return path and show state into a single ordered message.
    # Do not mutate the saved placement if a later attempt needs it again.
    restore = Position.from_buffer_copy(saved)
    restore.flags |= 4
    if minimize:
        if restore.show==3:
            restore.flags |= 2
        restore.show = 2
    return bool(set_place(app.hwnd,c.byref(restore)))


def known_folder(csidl):
    buf = c.create_unicode_buffer(1024)
    fn = entry(shell,"SHGetFolderPathW",I,H,I,H,U,w.LPWSTR)
    is_ok(fn(None,csidl,None,0,buf)==0,"无法读取系统目录")
    return Path(buf.value)


def start_items():
    found = {}
    for folder_id in (2,23):
        folder = known_folder(folder_id)
        for link in folder.rglob("*.lnk"):
            try:
                if link.resolve().is_relative_to(folder.resolve()) and link.is_file() and not link.is_symlink():
                    if not any(term in link.stem.casefold() for term in ("update","uninstall","卸载","移除")):
                        found.setdefault(link.stem[:88],link)
            except OSError:
                continue
    return sorted(found.items(),key=lambda item:item[0].casefold())[:480]
