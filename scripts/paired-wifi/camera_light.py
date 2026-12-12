"""An explicitly requested, time-limited fill light on the Windows laptop panel."""
import asyncio
from contextlib import ExitStack, suppress
import ctypes as c
from ctypes import wintypes as w
import json
from pathlib import Path
import subprocess
import sys
import threading
import time


LIMIT = 600
FADE = 1.6
HINT = '点击屏幕或按 Esc 关闭补光  ·  10 分钟后自动关闭'
SCRIPT = str(Path(__file__).resolve())
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


class CameraLight:
    """The authenticated camera owner controls this on its asyncio thread."""

    def __init__(self):
        self._worker = self._feedback = self._process = None

    @property
    def active(self):
        return self._feedback is not None

    def start(self, feedback):
        if self.active:
            return
        self._worker = asyncio.create_task(self._run(self._worker))
        self._feedback = feedback
        feedback('starting', None)

    def stop(self):
        if not self.active:
            return
        callback, self._feedback = self._feedback, None
        if self._process:
            self._process.stdin.close()  # EOF shuts down the window even if the host dies.
            asyncio.get_running_loop().call_later(4, self._stop_stalled, self._process)
        callback('off', None)

    @staticmethod
    def _stop_stalled(child):
        if child.returncode is None:
            with suppress(OSError):
                child.kill()  # A separate guard still restores the panel.

    async def _run(self, previous):
        task = asyncio.current_task()
        child = None
        result = ('error', '无法在电脑内置屏幕上开启补光。')
        try:
            if previous:
                await asyncio.shield(previous)
            if self._worker is not task or not self.active:
                return
            child = await asyncio.create_subprocess_exec(
                sys.executable, '-B', SCRIPT, '--window', stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
            if self._worker is not task or not self.active:
                return
            self._process = child
            child.stdin.write(b'light\n')
            state, detail = json.loads(await asyncio.wait_for(child.stdout.readline(), 9))
            if self._worker is not task or not self.active:
                return
            if state == 'on':
                self._feedback(state, detail)
                code = await asyncio.wait_for(child.wait(), LIMIT + 5)
                result = ('off', None) if code == 0 else ('error', '电脑补光已中断，请检查屏幕亮度。')
            elif state in ('error', 'off'):
                result = (state, detail)
        except (OSError, RuntimeError, ValueError, asyncio.TimeoutError):
            pass
        finally:
            if child:
                child.stdin.close()
                try:
                    await asyncio.wait_for(child.wait(), 4)
                except asyncio.TimeoutError:
                    with suppress(OSError):
                        child.kill()
                    await child.wait()
            if self._worker is task:
                self._worker = self._process = None
                callback, self._feedback = self._feedback, None
                if callback:
                    callback(*result)


def _panel(ccd, desktop, color_mode=None):
    """Use CCD source pixels, even when a virtual clone is marked primary."""
    if not desktop.interactive_desktop():
        raise RuntimeError('Desktop unavailable')
    snapshot = ccd.paths()
    active = list(ccd.active_paths(snapshot).values())
    # LVDS, embedded DisplayPort, embedded UDI, internal.
    panels = [path for path in active if path.target.technology in (6, 11, 13, 0x80000000)
              and not ccd.target_model(path.target)[0]]
    if len(panels) != 1:
        raise RuntimeError('No unique internal panel')
    panel = panels[0]
    bounds = ccd.source_bounds(snapshot, panel)
    if min(bounds[2:]) <= 0 or any(
            p is not panel and ccd.source_bounds(snapshot, p) == bounds
            and not ccd.target_model(p.target)[0] for p in active):
        raise RuntimeError('Panel mirrored to another physical display')
    mode = color_mode(panel.target) if color_mode else False
    return ccd.monitor_instance(panel), bounds, ccd.name(panel.source, False).name, mode


def _hdr_candidate(target):
    from display_clone import Header, api

    class ColorInfo(c.Structure):
        _fields_ = [('header', Header), ('flags', w.UINT), ('encoding', w.UINT),
                    ('bits', w.UINT), ('activeMode', w.UINT)]

    info = ColorInfo()
    info.header = Header(15, c.sizeof(info), target.adapter, target.id)
    # On older Windows builds without COLOR_INFO_2, let DXGI verify the output.
    if api.DisplayConfigGetDeviceInfo(c.byref(info)) != 0:
        return True
    return info.activeMode == 2 and bool(info.flags & 2)


def _current_panel():
    import display_target
    import display_workspace
    return _panel(display_workspace, display_target, _hdr_candidate)


class _Backlight:
    """Bind the active WMI controls to the exact CCD monitor instance."""

    def __init__(self, instance):
        from comtypes.client import CoGetObject
        self.wmi = CoGetObject(r'winmgmts:\\.\root\wmi', dynamic=True)
        self.instance = instance.casefold()
        self.methods = self._find('WmiMonitorBrightnessMethods')

    def _find(self, kind):
        records = self.wmi.ExecQuery(f'SELECT * FROM {kind} WHERE Active=TRUE')
        match, = (r for r in records if
                  r.Properties_.Item('InstanceName').Value.casefold().rpartition('_')[0] == self.instance)
        return match

    def read(self):
        return int(self._find('WmiMonitorBrightness').Properties_.Item('CurrentBrightness').Value)

    def set(self, value):
        method = 'WmiSetBrightness'
        args = self.methods.Methods_.Item(method).InParameters.SpawnInstance_()
        args.Properties_.Item('Timeout').Value = 0
        args.Properties_.Item('Brightness').Value = value
        result = self.methods.ExecMethod_(method, args)
        if result.Properties_.Item('ReturnValue').Value:
            raise OSError('Windows declined the temporary brightness change')


def _hold_brightness(control, end, report):
    old = control.read()
    if not 0 <= old <= 100 or end.is_set():
        return
    try:
        if old != 100:
            control.set(100)
            end.wait(.2)
        report(control.read() == 100)
        end.wait(LIMIT + 1)
    finally:
        if old != 100:
            # Respect a manual change made during the session. Retry on
            # transient WMI errors when the lid or display state changes.
            for attempt in range(3):
                try:
                    if control.read() != 100:
                        return
                except Exception:
                    pass
                try:
                    control.set(old)
                    return
                except Exception:
                    time.sleep(.2)
            raise OSError('Could not restore brightness')


def _read_byte(pipe):
    # A blocked CRT pipe read can prevent loading a new DLL on the UI thread.
    import msvcrt
    handle = w.HANDLE(msvcrt.get_osfhandle(pipe.fileno()))
    data, size = c.c_char(), w.DWORD()
    ok = c.windll.kernel32.ReadFile(handle, c.byref(data), 1, c.byref(size), None)
    return data.value if ok and size.value else b''


def _pipe_end():
    end = threading.Event()

    def watch():
        try:
            _read_byte(sys.stdin)
        finally:
            end.set()

    threading.Thread(target=watch, daemon=True).start()
    return end


def _guard(instance):
    # A separate process retains the original level even if rendering crashes.
    # It can never start from a stale or arbitrary display name.
    end = _pipe_end()
    if instance != _current_panel()[0]:
        return
    kernel = c.WinDLL('kernel32', use_last_error=True)
    kernel.CreateMutexW.restype = w.HANDLE
    mutex = kernel.CreateMutexW(None, True, r'Local\DIANNOW-CameraLight-Backlight')
    if not mutex or c.get_last_error() == 183:
        return
    _hold_brightness(_Backlight(instance), end, lambda ok: print(int(ok), flush=True))


def _start_guard(instance):
    helper = subprocess.Popen([sys.executable, '-B', SCRIPT, '--backlight'],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
    try:
        helper.stdin.write((instance + '\n').encode('ascii'))
        helper.stdin.flush()
    except (OSError, UnicodeError):
        with suppress(OSError):
            helper.stdin.close()
        helper.stdout.close()
        raise
    ready = threading.Event()
    maximum = threading.Event()

    def read():
        try:
            if _read_byte(helper.stdout) == b'1':
                maximum.set()
        finally:
            ready.set()

    threading.Thread(target=read, daemon=True).start()
    return helper, ready, maximum


def _fade(elapsed):
    x = min(1., max(0., elapsed / FADE))
    return x*x*(3 - 2*x)


def _hdr_white(color_space, nits):
    # DXGI_COLOR_SPACE_RGB_FULL_G2084_NONE_P2020 is the active wire format.
    # scRGB 1.0 = 80 cd/m². Use the sustained, full-frame limit, never peak.
    if color_space == 12 and 80 < nits <= 10000:
        return nits / 80
    return None


class _SwapDesc(c.Structure):
    _fields_ = [(name, w.UINT) for name in (
        'width', 'height', 'format', 'stereo', 'samples', 'quality', 'usage',
        'count', 'scaling', 'effect', 'alpha', 'flags')]


class _OutputDesc(c.Structure):
    _fields_ = [('name', w.WCHAR * 32), ('rect', w.RECT), ('attached', w.BOOL),
                ('rotation', w.UINT), ('monitor', w.HMONITOR), ('bits', w.UINT),
                ('space', w.UINT), ('primaries', c.c_float * 8), ('minimum', c.c_float),
                ('peak', c.c_float), ('full', c.c_float)]


def _hdr_renderer(hwnd, name, width, height, resources):
    """Only use scRGB on an output Windows is already driving in HDR mode."""
    from audio_routing import call, GUID, release
    ptr, uint = c.c_void_p, w.UINT
    with ExitStack() as cleanup:
        def owned():
            value = ptr()
            cleanup.callback(release, value)
            return value

        device, context, factory, swap = owned(), owned(), owned(), owned()
        d3d = c.OleDLL('d3d11')
        d3d.D3D11CreateDevice(None, 1, None, 0, None, 0, 7,
                             c.byref(device), None, c.byref(context))
        dxgi = c.OleDLL('dxgi')
        dxgi.CreateDXGIFactory1(c.byref(GUID('50c83a1c-e072-4c48-87b0-3630fa36a6d0')),
                               c.byref(factory))
        # FP16, one sample, render target, double-buffered flip discard.
        desc = _SwapDesc(width, height, 10, 0, 1, 0, 32, 2, 0, 4, 0, 0)
        call(factory, 15, ptr, w.HWND, ptr, ptr, ptr, ptr)(
            device, hwnd, c.byref(desc), None, None, c.byref(swap))
        output, extended, info = owned(), owned(), _OutputDesc()
        call(swap, 15, ptr)(c.byref(output))  # GetContainingOutput
        call(output, 0, ptr, ptr)(c.byref(GUID('068346e8-aaec-4b84-add7-137f513f77a1')),
                                  c.byref(extended))
        call(extended, 27, ptr)(c.byref(info))  # IDXGIOutput6::GetDesc1
        white = _hdr_white(info.space, info.full)
        if not white or not info.attached or info.name != name:
            return None
        buffer, target = owned(), owned()
        call(swap, 9, uint, ptr, ptr)(0, c.byref(GUID('6f15aaf2-d208-4e89-9ab4-489535d34f9c')),
                                     c.byref(buffer))
        call(device, 9, ptr, ptr, ptr)(buffer, None, c.byref(target))
        address = c.cast(context, c.POINTER(c.POINTER(ptr))).contents[50]
        clear = c.WINFUNCTYPE(None, ptr, ptr, ptr)(address)
        present = call(swap, 8, uint, uint)

        def draw(fraction):
            value = white * fraction
            clear(context, target, (c.c_float * 4)(value, value, value, 1.))
            present(1, 0)

        resources.enter_context(cleanup.pop_all())
        return draw


def _surface(user, stack, title, bounds, owner=None):
    # Topmost, tool window, no activation. Do not redirect keyboard focus.
    user.CreateWindowExW.restype = w.HWND
    user.CreateWindowExW.argtypes = (w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD,
                                    c.c_int, c.c_int, c.c_int, c.c_int,
                                    w.HWND, w.HMENU, w.HINSTANCE, c.c_void_p)
    style = 0x80000100 | (0x201 if owner else 4)  # Popup, static with mouse input
    hwnd = user.CreateWindowExW(0x08000088, 'STATIC', title, style, *bounds,
                                owner, None, None, None)
    if not hwnd:
        raise c.WinError()
    hwnd = w.HWND(hwnd)
    stack.callback(user.DestroyWindow, hwnd)
    return hwnd


def _gdi_fill(user, hwnd, width, height):
    gdi = c.WinDLL('gdi32')
    gdi.CreateSolidBrush.restype = w.HBRUSH
    user.GetDC.restype = w.HDC
    rect = w.RECT(0, 0, width, height)

    def paint(level):
        dc = user.GetDC(hwnd)
        brush = gdi.CreateSolidBrush(round(255 * level) * 0x010101)
        try:
            if not dc or not brush or not user.FillRect(w.HDC(dc), c.byref(rect), w.HBRUSH(brush)):
                raise OSError('Cannot paint screen')
        finally:
            gdi.DeleteObject(w.HBRUSH(brush))
            user.ReleaseDC(hwnd, w.HDC(dc))

    return paint


def _report(state, detail=None):
    print(json.dumps((state, detail), ensure_ascii=True), flush=True)


def _frame_loop(user, panel, end, stack):
    _, (x, y, width, height), name, hdr = panel
    hwnd = _surface(user, stack, '', panel[1])
    hint_width = min(width, 520)
    hint = _surface(user, stack, HINT, (x+(width-hint_width)//2, y+height-76, hint_width, 44), hwnd)
    draw = None
    if hdr:
        with suppress(OSError, AttributeError):
            draw = _hdr_renderer(hwnd, name, width, height, stack)
    mode = 'HDR' if draw else 'SDR'
    if not draw:
        draw = _gdi_fill(user, hwnd, width, height)
    if end.is_set() or panel != _current_panel():
        _report('off')
        return
    user.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE
    draw(0.)
    # A driver that cannot change the backlight can still show a white panel.
    try:
        helper, ready, maximum = _start_guard(panel[0])
    except (OSError, UnicodeError, RuntimeError):
        ready, maximum = threading.Event(), threading.Event()
        ready.set()
    else:
        stack.callback(_close_guard, helper)
    stack.callback(user.ShowWindow, hwnd, 0)
    stack.callback(user.ShowWindow, hint, 0)
    msg = w.MSG()
    start = check = time.monotonic()
    hint_until = start + 5
    visible = reported = False
    cursor = None
    last = -1
    reason = None
    while not end.is_set():
        now = time.monotonic()
        if now - start >= LIMIT or user.GetAsyncKeyState(27) & 0x8000:
            break
        dirty = False
        while user.PeekMessageW(c.byref(msg), None, 0, 0, 1):
            if msg.message in (0x10, 0x12, 0x201, 0x204, 0x207, 0x246):
                end.set()
                break
            if msg.message == 0x200 and cursor != (msg.pt.x, msg.pt.y):
                cursor = (msg.pt.x, msg.pt.y)
                hint_until = now + 3
            if msg.hWnd == hwnd.value and msg.message == 0xF:
                user.ValidateRect(hwnd, None)
                dirty = True
                continue
            user.TranslateMessage(c.byref(msg))
            user.DispatchMessageW(c.byref(msg))
        if end.is_set() or not user.IsWindowVisible(hwnd):
            break
        if now >= check:
            check = now + .5
            if panel != _current_panel():
                reason = '内置屏幕状态已改变，补光已关闭。'
                break
        fraction = _fade(now - start)
        if dirty or fraction != last:
            draw(fraction)
            last = fraction
        show = now < hint_until
        if visible != show:
            user.ShowWindow(hint, 4 if show else 0)
            visible = show
        if not reported and fraction == 1 and (ready.is_set() or now-start > 3):
            level = '亮度 100%' if maximum.is_set() else '未确认亮度可调至 100%'
            _report('on', f'内置屏幕纯白补光 · {mode} · {level}')
            reported = True
        end.wait(.016 if fraction < 1 else .035)
    if not reported:
        _report('error' if reason else 'off', reason)


def _close_guard(helper):
    helper.stdin.close()
    # The guard owns the original brightness, even on unexpected exit.
    helper.wait(timeout=3)
    helper.stdout.close()


def _physical_coordinates(user, stack):
    # pythonw can already be per-monitor aware. Resetting its process-wide
    # default fails with ERROR_ACCESS_DENIED even on an unlocked desktop.
    set_thread = user.SetThreadDpiAwarenessContext
    set_thread.argtypes = [c.c_void_p]
    set_thread.restype = c.c_void_p
    previous = set_thread(c.c_void_p(-4))  # PER_MONITOR_AWARE_V2
    if previous:
        stack.callback(set_thread, previous)
        return True
    user.GetThreadDpiAwarenessContext.restype = c.c_void_p
    user.GetAwarenessFromDpiAwarenessContext.argtypes = [c.c_void_p]
    return user.GetAwarenessFromDpiAwarenessContext(user.GetThreadDpiAwarenessContext()) == 2


def _window():
    user = c.WinDLL('user32')
    end = _pipe_end()
    with ExitStack() as stack:
        if not _physical_coordinates(user, stack):
            _report('error', '无法确定屏幕缩放比例，未开启补光。')
            return
        try:
            panel = _current_panel()
        except RuntimeError as error:
            message = ('Windows 交互桌面暂不可用。' if str(error) == 'Desktop unavailable'
                       else '无法单独定位笔记本内置屏，请检查显示器连接。')
            _report('error', message)
            return
        if end.is_set():
            _report('off')
            return
        _frame_loop(user, panel, end, stack)


if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    if len(sys.argv) == 2 and sys.stdin and not sys.stdin.isatty():
        command = sys.stdin.buffer.readline(512).strip()
        if sys.argv[1] == '--window' and command == b'light':
            try:
                _window()
            except Exception as error:
                with suppress(OSError):
                    code = getattr(error, 'winerror', None) or type(error).__name__
                    _report('error', f'电脑补光窗口启动失败（{code}），请关闭补光后重试。')
                sys.exit(1)
        elif sys.argv[1] == '--backlight' and command:
            _guard(command.decode('ascii'))
