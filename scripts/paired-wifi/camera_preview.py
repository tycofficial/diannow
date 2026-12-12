"""Display the latest viewer camera frame from a private Windows pipe."""
import ctypes as c
from ctypes import wintypes as w
import math
import struct
import sys
import threading

import numpy as np


# The WebRTC decoder normally produces I420. Preserve its native resolution
# and avoid sending a second, larger RGB copy through the local pipe.
HEADER = struct.Struct('<HHBB')
I420, BGRA = 0, 1
MAX_SIDE, MAX_PIXELS = 4096, 4096 * 2160


def write_frame(pipe, frame):
    width, height = frame.width, frame.height
    turns = round(getattr(frame, 'rotation', 0) / 90) % 4
    if width < 1 or height < 1:
        return
    scale = min(MAX_SIDE / max(width, height), math.sqrt(MAX_PIXELS / (width * height)))
    if scale < 1:
        width, height = (max(2, int(n * scale) & ~1) for n in (width, height))
        frame = frame.reformat(width=width, height=height)
    if frame.format.name == 'yuv420p' and not (width % 2 or height % 2):
        kind, pixels = I420, frame.to_ndarray()
    else:
        kind, pixels = BGRA, frame.to_ndarray(format='bgra')
    pipe.write(HEADER.pack(width, height, kind, turns))
    pipe.write(memoryview(np.ascontiguousarray(pixels)).cast('B'))
    pipe.flush()


def read_exact(pipe, length):
    data = bytearray(length)
    view = memoryview(data)
    while view:
        count = pipe.readinto(view)
        if not count:
            raise EOFError
        view = view[count:]
    return data


def read_frame(pipe):
    width, height, kind, turns = HEADER.unpack(read_exact(pipe, HEADER.size))
    if (not 0 < width <= MAX_SIDE or not 0 < height <= MAX_SIDE or width * height > MAX_PIXELS
            or turns > 3 or kind not in (I420, BGRA) or kind == I420 and (width % 2 or height % 2)):
        raise ValueError('无效的摄像头预览画面')
    if kind == I420:
        import cv2
        data = read_exact(pipe, width * height * 3 // 2)
        planes = np.frombuffer(data, np.uint8).reshape(height * 3 // 2, width)
        pixels = cv2.cvtColor(planes, cv2.COLOR_YUV2BGRA_I420)
    else:
        data = read_exact(pipe, width * height * 4)
        pixels = np.frombuffer(data, np.uint8).reshape(height, width, 4)
    # PyAV's display matrix is counterclockwise. Most streams instead change
    # dimensions on rotation and have no matrix, which needs no extra copy.
    return np.ascontiguousarray(np.rot90(pixels, turns)) if turns else pixels


def preview_rect(width, height, client_width, client_height):
    """Fit the complete image inside the current physical client rectangle."""
    scale = min(client_width / width, client_height / height)
    draw_width = max(1, round(width * scale))
    draw_height = max(1, round(height * scale))
    return ((client_width - draw_width) // 2, (client_height - draw_height) // 2,
            draw_width, draw_height)


class WindowRenderer:
    """Stretch a top-down BGRA bitmap directly into the preview's client DC."""
    def __init__(self):
        self.user = c.WinDLL('user32')
        self.gdi = c.WinDLL('gdi32')
        self.user.GetDC.argtypes = [w.HWND]
        self.user.GetDC.restype = w.HDC
        self.user.ReleaseDC.argtypes = [w.HWND, w.HDC]
        self.user.GetClientRect.argtypes = [w.HWND, c.POINTER(w.RECT)]
        self.gdi.SetStretchBltMode.argtypes = [w.HDC, c.c_int]
        self.gdi.SetBrushOrgEx.argtypes = [w.HDC, c.c_int, c.c_int, c.POINTER(w.POINT)]
        self.gdi.PatBlt.argtypes = [w.HDC, c.c_int, c.c_int, c.c_int, c.c_int, w.DWORD]
        self.gdi.StretchDIBits.argtypes = [w.HDC] + [c.c_int] * 8 + [c.c_void_p, c.c_void_p, w.UINT, w.DWORD]

    def draw(self, hwnd, pixels):
        client = w.RECT()
        if not self.user.GetClientRect(hwnd, c.byref(client)) or min(client.right, client.bottom) < 1:
            return False
        dc = self.user.GetDC(hwnd)
        if not dc:
            return False
        try:
            return self.paint(dc, pixels, client.right, client.bottom)
        finally:
            self.user.ReleaseDC(hwnd, dc)

    def paint(self, dc, pixels, client_width, client_height):
        height, width = pixels.shape[:2]
        x, y, dw, dh = preview_rect(width, height, client_width, client_height)
        # Erase only the letterbox, including asymmetric one-pixel margins.
        for left, top, bw, bh in ((0, 0, x, client_height), (x + dw, 0, client_width - x - dw, client_height),
                                  (0, 0, client_width, y), (0, y + dh, client_width, client_height - y - dh)):
            if bw > 0 and bh > 0:
                self.gdi.PatBlt(dc, left, top, bw, bh, 0x42)  # BLACKNESS
        self.gdi.SetStretchBltMode(dc, 4)  # HALFTONE
        self.gdi.SetBrushOrgEx(dc, 0, 0, None)
        bitmap = struct.pack('<IiiHHIIiiII', 40, width, -height, 1, 32, 0, pixels.nbytes, 0, 0, 0, 0)
        return self.gdi.StretchDIBits(dc, x, y, dw, dh, 0, 0, width, height,
                                      pixels.ctypes.data, bitmap, 0, 0xCC0020) > 0


def main():
    # This child owns its DPI context. Do not change the host's desktop DPI.
    renderer = WindowRenderer()
    set_dpi = getattr(renderer.user, 'SetProcessDpiAwarenessContext', None)
    if set_dpi:
        set_dpi(c.c_void_p(-4))  # PER_MONITOR_AWARE_V2
    else:
        renderer.user.SetProcessDPIAware()

    import tkinter as tk
    root = tk.Tk()
    root.title('DIANNOW · 远程设备摄像头')
    root.configure(bg='#151d27')
    scale = root.winfo_fpixels('1i') / 96
    width = min(round(960 * scale), root.winfo_screenwidth() * 3 // 4, root.winfo_screenheight())
    root.geometry(f'{width}x{width * 9 // 16 + round(48 * scale)}')
    root.attributes('-topmost', True)
    tools = tk.Frame(root, bg='#151d27')
    tools.pack(side='bottom', fill='x')
    surface = tk.Frame(root, bg='black', borderwidth=0, highlightthickness=0)
    surface.pack(expand=True, fill='both')
    waiting = tk.Label(surface, text='等待摄像头画面', bg='black', fg='#ebf0f7')
    waiting.place(relx=.5, rely=.5, anchor='center')

    def fullscreen(enabled):
        if enabled:
            tools.pack_forget()
        else:
            tools.pack(side='bottom', fill='x', before=surface)
        root.attributes('-fullscreen', enabled)

    def toggle(event=None):
        fullscreen(not root.tk.getboolean(root.attributes('-fullscreen')))

    tk.Button(tools, text='关闭预览', command=root.destroy).pack(side='right', padx=8, pady=6)
    tk.Button(tools, text='全屏 (F11)', command=toggle).pack(side='right', pady=6)
    root.bind('<F11>', toggle)
    root.bind('<Escape>', lambda event: fullscreen(False))
    surface.bind('<Double-Button-1>', toggle)

    latest = None
    current = None
    lock = threading.Lock()
    ended = threading.Event()
    first = True
    dirty = True

    def receive():
        nonlocal latest
        try:
            while True:
                pixels = read_frame(sys.stdin.buffer.raw)
                with lock:
                    latest = pixels
        except (OSError, EOFError, ValueError):
            pass
        finally:
            ended.set()

    def repaint(event):
        nonlocal dirty
        dirty = True

    def paint():
        nonlocal first, latest, current, dirty
        if ended.is_set():
            root.destroy()
            return
        with lock:
            if latest is not None:
                current, latest = latest, None
                dirty = True
        if current is not None and dirty and surface.winfo_ismapped():
            if first:
                waiting.place_forget()
            if renderer.draw(surface.winfo_id(), current):
                dirty = False
                if first:
                    sys.stdout.buffer.write(b'visible\n')
                    sys.stdout.buffer.flush()
                    first = False
        root.after(8, paint)

    for event in ('<Configure>', '<Expose>', '<Map>'):
        surface.bind(event, repaint)
    threading.Thread(target=receive, daemon=True).start()
    root.after(0, paint)
    root.mainloop()


if __name__ == '__main__':
    main()
