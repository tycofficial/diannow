"""Compare Windows image APIs on a single owned window. Do not persist any pixel data."""
import argparse
import asyncio
import contextlib
import ctypes as c
import secrets
import subprocess
import sys
import time

import numpy as np
from engine import windows as win
from engine.capture import Capture
from engine.layout import Target


class DC:
    def __init__(self,app):
        self.app = app
        box = win.window_box(app.hwnd,False)
        self.w,self.h = box.width,box.height
        h,i,b = win.H,win.I,win.B
        api = win.entry
        gdi = c.WinDLL("gdi32")
        self.win_dc = api(win.user,"GetWindowDC",h,h)(app.hwnd)
        self.release = api(win.user,"ReleaseDC",i,h,h)
        self.draw = api(gdi,"CreateCompatibleDC",h,h)(self.win_dc)
        dib = api(gdi,"CreateDIBSection",h,h,h,win.U,h,h,win.U)
        info = (i*10)(40,self.w,-self.h,(32<<16)|1)
        addr = h()
        self.bitmap = dib(self.win_dc,c.byref(info),0,c.byref(addr),None,0)
        self.set = api(gdi,"SelectObject",h,h,h)
        self.old = self.set(self.draw,self.bitmap)
        self.copy = api(gdi,"BitBlt",b,h,i,i,i,i,h,i,i,win.U)
        self.print = api(win.user,"PrintWindow",b,h,h,win.U)
        self.delete = api(gdi,"DeleteObject",b,h)
        self.destroy = api(gdi,"DeleteDC",b,h)
        self.flush = api(gdi,"GdiFlush",b)
        buf = (c.c_ubyte*(self.w*self.h*4)).from_address(addr.value)
        self.image = np.ctypeslib.as_array(buf).reshape(self.h,self.w,4)

    def close(self):
        self.set(self.draw,self.old)
        self.delete(self.bitmap)
        self.destroy(self.draw)
        self.release(self.app.hwnd,self.win_dc)

    def get(self,method):
        if method=="dc":
            ok = self.copy(self.draw,0,0,self.w,self.h,self.win_dc,0,0,0x00cc0020)
        else:
            ok = self.print(self.app.hwnd,self.draw,2)
        self.flush()
        return self.image if ok else None


async def measure(app, method, seconds):
    capture,dc = None,None
    if method in ("WGC","DXGI"):
        target = Target("window",app=app) if method=="WGC" else Target("desktop",panel=next(p for p in win.screens() if p.primary))
        capture = Capture(target,120,lambda:True,method)
        await asyncio.to_thread(capture.start)
        await asyncio.sleep(.4)
        serial = capture.box.serial
    else:
        dc = DC(app)
    n = different = 0
    previous = None
    try:
        before = time.perf_counter()
        due = before
        cpu = time.process_time()
        area = win.window_box(app.hwnd)
        while time.perf_counter()-before<seconds and app.available():
            if capture:
                shot = capture.box.latest
                if not shot or shot.number==serial:
                    await asyncio.sleep(.005)
                    continue
                serial = shot.number
                data = shot.pixels
                if method=="DXGI":
                    data = data[max(0,area.y):area.y+area.height,max(0,area.x):area.x+area.width]
            else:
                if win.foreground()!=app.hwnd:
                    break
                data = dc.get(method)
            if data is None:
                await asyncio.sleep(.01)
                continue
            sig = data[100:-25:21,40:-40:17,1].tobytes()
            different += int(sig!=previous)
            previous = sig
            n += 1
            due += 1/65
            remaining = due-time.perf_counter()
            if remaining>0:
                await asyncio.sleep(remaining)
            elif remaining<-.05:
                due = time.perf_counter()
        elapsed = time.perf_counter()-before
        print(method, "reads",round(n/elapsed,2),"changes",round(different/elapsed,2),"core",round((time.process_time()-cpu)/elapsed,2),
              "nonuniform",bool(previous and len(set(previous))>3),flush=True)
    finally:
        if capture:
            await capture.end()
        if dc:
            dc.close()


def compare_windows(app):
    """Count changes *inside* an owned application's animation, before any encoding."""
    from windows_capture import WindowsCapture
    for cursor,secondary,interval in ((True,True,0),(True,False,0),(False,False,0),
                                       (True,True,None),(False,True,8),(True,True,0)):
        if win.foreground()!=app.hwnd or not app.available():
            raise RuntimeError("Test window no longer in front")
        tester = WindowsCapture(window_hwnd=app.hwnd, cursor_capture=cursor,
                                secondary_window=secondary,minimum_update_interval=interval)
        ticks = []
        changed = []
        sig = None
        pixels = None
        @tester.event
        def on_frame_arrived(frame,capture_control):
            nonlocal sig, pixels
            t = time.perf_counter()
            pixels = (frame.width,frame.height)
            stripe = frame.frame_buffer[frame.height//4:frame.height*3//4:16,42:-42:15,1].tobytes()
            if t<start+.55:
                return
            ticks.append(t)
            if stripe!=sig:
                changed.append(t)
            sig = stripe

        @tester.event
        def on_closed():
            pass
        start = time.perf_counter()
        proc = tester.start_free_threaded()
        try:
            time.sleep(4.0)
        finally:
            proc.stop()
        def rate(seq):
            return round((len(seq)-1)/(seq[-1]-seq[0]),1) if len(seq)>1 else 0
        gap = round(max(np.diff(changed),default=0)*1000)
        print("cursor",cursor,"popups",secondary,"interval",interval,
              "size",pixels,"callbacks",rate(ticks),"unique",rate(changed),"gapMs",gap,flush=True)
        time.sleep(.25)


async def main(width,height):
    win.enable_dpi()
    token = secrets.token_hex(3)
    own = await asyncio.create_subprocess_exec(sys.executable,"-m","tests.window","--width",str(width),"--height",str(height),
            "--seconds","24","--token",token,creationflags=subprocess.CREATE_NO_WINDOW,stdout=subprocess.PIPE)
    app = None
    try:
        for _ in range(80):
            await asyncio.sleep(.11)
            app = next((item for item in win.windows() if item.title.endswith(token)),None)
            if app:
                break
        assert app
        await asyncio.sleep(.55)
        for method in ("WGC","dc","print","DXGI"):
            if not app.available() or win.foreground()!=app.hwnd:
                print("stopped because test lost focus")
                break
            await measure(app,method,3.5)
    finally:
        if app and app.available():
            win.post(app.hwnd,0x10,0,0)
        result,_ = await asyncio.wait_for(own.communicate(),26)
        print(result.decode().strip())


if __name__=="__main__":
    args = argparse.ArgumentParser()
    args.add_argument("--width",type=int,default=926)
    args.add_argument("--height",type=int,default=500)
    asyncio.run(main(**vars(args.parse_args())))
