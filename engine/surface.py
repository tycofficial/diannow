"""Measured fast path for software-rendered foreground windows.

A DC can be black, incomplete, or unavailable on a GPU-composited application.
Verify the content against Windows Graphics Capture before selecting it.
"""
from __future__ import annotations

import ctypes as c
import threading
import time

import numpy as np

from . import windows as win

gdi = c.WinDLL("gdi32")
acquire_window = win.entry(win.user,"GetWindowDC",win.H,win.H)
acquire_screen = win.entry(win.user,"GetDC",win.H,win.H)
release_dc = win.entry(win.user,"ReleaseDC",win.I,win.H,win.H)
memory_dc = win.entry(gdi,"CreateCompatibleDC",win.H,win.H)
drop_dc = win.entry(gdi,"DeleteDC",win.B,win.H)
drop_bitmap = win.entry(gdi,"DeleteObject",win.B,win.H)
select_bitmap = win.entry(gdi,"SelectObject",win.H,win.H,win.H)
make_dib = win.entry(gdi,"CreateDIBSection",win.H,win.H,win.P,win.U,win.P,win.H,win.U)
paint = win.entry(gdi,"BitBlt",win.B,win.H,win.I,win.I,win.I,win.I,win.H,win.I,win.I,win.U)
flush = win.entry(gdi,"GdiFlush",win.B)
affinity = win.entry(win.user,"GetWindowDisplayAffinity",win.B,win.H,win.P)
memcmp = win.entry(c.CDLL("msvcrt"),"memcmp",win.I,win.P,win.P,c.c_size_t)


def eligible(app):
    value = win.U()
    return (app and win.foreground()==app.hwnd and app.available()
            and not win.minimized(app.hwnd)
            and affinity(app.hwnd,c.byref(value)) and value.value==0)


def equal_pixels(pixels, picture):
    if picture is None or pixels.shape != picture.pixels.shape or pixels.dtype != picture.pixels.dtype:
        return False
    previous = picture.pixels
    return (pixels.flags.c_contiguous and previous.flags.c_contiguous
            and not memcmp(pixels.ctypes.data, previous.ctypes.data, pixels.nbytes))


def window_edges(image, client):
    # A redirected window DC can return undefined pixels in the DWM title
    # bar. Copy just the non-client bands from this window's own WGC frame.
    if client is None or image.ndim!=3 or image.shape[2]!=4:
        return None
    h,w = image.shape[:2]
    x,y,r,b = client
    x,y,r,b = max(0,x),max(0,y),min(r,w),min(b,h)
    if r-x<max(48,w*.72) or b-y<max(36,h*.55):
        return None
    bands = []
    for rows,cols in ((slice(0,y),slice(None)),(slice(b,h),slice(None)),
                      (slice(y,b),slice(0,x)),(slice(y,b),slice(r,w))):
        part = image[rows,cols]
        if part.size:
            bands.append((rows,cols,part.copy()))
    return image.shape,bands


def cover_edges(image, edges):
    if edges is None or image.shape!=edges[0]:
        return False
    for rows,cols,part in edges[1]:
        image[rows,cols] = part
    return True


def sample(image):
    h,w = image.shape[:2]
    # Include text and body; discard borders, titles and the top chrome.
    return image[min(92,h//4):h-10:max(1,h//37),12:w-12:max(1,w//43),:3].copy()


def resembles(candidate, reference):
    if candidate.shape!=reference.shape or candidate.size<48:
        return False
    # A blank or transparent DC is common on DirectComposition. It must never
    # replace a good WGC frame, even when the background happens to match.
    if candidate.max()-int(candidate.min())<14:
        return False
    delta = np.abs(candidate.astype(np.int16)-reference)
    if np.count_nonzero(delta>32)<delta.size*.21 and delta.mean()<27:
        return True
    # Scrolling text can move a line between the two asynchronous snapshots.
    # Compare spatially local color averages as a second independent check.
    h,w = candidate.shape[:2]
    if min(h,w)<12 or delta.mean()>53:
        return False
    def coarse(img):
        return img[:h//4*4,:w//4*4].reshape(4,h//4,4,w//4,3).mean(axis=(1,3))
    local = np.abs(coarse(candidate)-coarse(reference))
    return local.mean()<10.5 and local.max()<53 and abs(float(candidate.std())-float(reference.std()))<15


class Surface:
    def __init__(self, box, hwnd=None):
        self.box,self.hwnd = box,hwnd
        self.source = self.surface = self.old = self.bitmap = None
        self.address = win.P()
        self.image = None
        self.generation = 0

    def __enter__(self):
        b = self.box
        if b.width*b.height>16600000 or min(b.width,b.height)<16:
            raise ValueError()
        self.source = acquire_window(self.hwnd) if self.hwnd else acquire_screen(None)
        self.surface = memory_dc(self.source)
        header = (win.I*10)(40,b.width,-b.height,0x200001)
        self.bitmap = make_dib(self.source,c.byref(header),0,c.byref(self.address),None,0)
        self.old = select_bitmap(self.surface,self.bitmap)
        if not all((self.source,self.surface,self.address.value,self.bitmap,self.old)):
            self.__exit__()
            raise RuntimeError("无法分配图像缓冲区")
        self.size = b.width*b.height*4
        buffer = (c.c_ubyte*self.size).from_address(self.address.value)
        self.image = np.ctypeslib.as_array(buffer).reshape(b.height,b.width,4)
        return self

    def read(self):
        b = self.box
        if not paint(self.surface,0,0,b.width,b.height,self.source,b.x,b.y,0xcc0020 if self.hwnd else 0x40cc0020):
            raise OSError("图像源不可用")
        flush()
        return self.image

    def matches(self, picture):
        return equal_pixels(self.image, picture)

    def __exit__(self,*args):
        if self.old:
            select_bitmap(self.surface,self.old)
        if self.bitmap:
            drop_bitmap(self.bitmap)
        if self.surface:
            drop_dc(self.surface)
        if self.source:
            release_dc(self.hwnd,self.source)
        self.image = None


def relative(app):
    full = win.window_box(app.hwnd,False)
    inner = win.window_box(app.hwnd)
    return win.Box(inner.x-full.x,inner.y-full.y,inner.width,inner.height)


def run_window(cap):
    app = cap.target.app
    if not eligible(app):
        return
    rect = relative(app)
    if (rect.width,rect.height)!=cap.target_size:
        return
    reference = cap.reference
    if reference is None:
        return
    try:
        with Surface(rect,app.hwnd) as grab:
            first = grab.read()
            if not cover_edges(first,cap.edges) or not resembles(sample(first),reference):
                return
            if cap.stopper.is_set() or not cap.allowed() or cap.target_size!=(rect.width,rect.height):
                return
            due = last_change = checked = time.perf_counter()
            cap.direct = True
            mismatch = 0
            while cap.direct and not cap.stopper.is_set() and not cap.box.closed and cap.allowed():
                if not eligible(app):
                    return
                now = time.perf_counter()
                if now-checked>.45:
                    if relative(app)!=rect:
                        return
                    # Windows may stop callbacks when a window goes static.
                    # Comparing the same old reference twice would mark a live
                    # DC as broken precisely when the user stopped scrolling.
                    current = cap.reference
                    if current is not None and current is not reference:
                        reference = current
                        mismatch = 0 if resembles(sample(grab.image),reference) else mismatch+1
                        if mismatch>=2:
                            return
                    checked = now
                pixels = grab.read()
                if not cap.direct or cap.stopper.is_set() or not cap.allowed() or not eligible(app):
                    return
                if not cover_edges(pixels,cap.edges):
                    return
                if grab.matches(cap.box.newest):
                    cap.box.unchanged()
                elif cap.box.publish(pixels):
                    last_change = now
                idle = now-last_change
                hz = min(cap.box.cadence(now),15 if idle>2 else 30 if idle>.4 else 120)
                due = max(due+1/hz,time.perf_counter()+.0003)
                # CPython on Windows implements sleep with a high precision timer.
                # Event.wait(8 ms) on this machine actually waited 15–16 ms.
                time.sleep(max(.0001,due-time.perf_counter()))
    except (OSError,ValueError,RuntimeError):
        pass
    finally:
        cap.direct = False
