"""Composite validated top-level surfaces before encoding one H.264 picture."""
from __future__ import annotations

import threading
import time

from . import windows as win
from .capture import Capture
from .frames import Latest,Picture
from .layout import Target


class OverlayFrames(Latest):
    def __init__(self, fps, primary):
        super().__init__(fps)
        self.primary = primary

    def publish(self, *args, **kwargs):
        if not super().publish(*args,**kwargs):
            return False
        self.primary.touch()
        return True

    def close(self, failure=None):
        super().close(failure)
        self.primary.touch()


class Floating:
    """A window handle is local to the host and never supplied by a browser."""
    def __init__(self, stack, app, ime):
        self.stack,self.app,self.ime = stack,app,ime
        self.finished = threading.Event()
        self.capture = None
        self.thread = threading.Thread(target=self.run,daemon=True,name="Diannow-Popup")

    def active(self):
        return (not self.finished.is_set() and not self.stack.closed and self.stack.primary.allowed()
                and not self.stack.primary.box.closed and self.app.available()
                and not win.minimized(self.app.hwnd) and not win.cloaked(self.app.hwnd)
                and (not self.ime or self.stack.focused()))

    def run(self):
        # An early menu animation may make the first WGC request fail. Never
        # substitute screen pixels, even when a dialog is partly transparent.
        attempt = 0
        while not self.finished.is_set() and not self.stack.closed and not self.stack.primary.box.closed:
            if not self.active():
                # The IME reuses its HWND when dismissed and re-opened between
                # two host polls. A transient loss of focus must drop its frame,
                # but must not leave a permanently dead slot.
                if self.finished.wait(.08):
                    break
                continue
            cap = Capture(Target("window",app=self.app),min(30,self.stack.primary.box.fps),
                          self.active,"WGC",floating=True)
            cap.box = OverlayFrames(min(30,self.stack.primary.box.fps),self.stack.primary.box)
            self.capture = cap
            try:
                cap.start()
                until = time.monotonic()+1.3
                while self.active() and not cap.box.closed and not self.finished.wait(.15):
                    if cap.box.newest is None and time.monotonic()>until:
                        break
            except Exception:
                pass
            finally:
                cap.stop()
            if cap.box.newest is not None:
                attempt = 0
            attempt += 1
            if self.finished.wait(.11*attempt if attempt<3 else 3.):
                break

    def close(self):
        self.finished.set()
        cap = self.capture
        if cap:
            cap.stopper.set()
            cap.box.close()

    def frame(self):
        cap = self.capture
        if cap and self.active() and not cap.box.closed:
            return cap.box.newest


class LayerStack:
    def __init__(self, primary):
        self.primary = primary
        self.closed = False
        self.snapshot = (0,(1,1),())
        self.cache = None
        self.plan = None
        self.lock = threading.Lock()

    def focused(self):
        h = win.foreground()
        if h==self.primary.target.app.hwnd:
            return True
        return any(not cap.ime and h==cap.app.hwnd and cap.app.available()
                   for cap,_ in self.snapshot[2])

    def update(self, plan):
        from .window_group import wetype
        with self.lock:
            if self.closed or self.primary.box.closed or not self.primary.target.app:
                return
            version,size = plan["version"],tuple(plan["size"])
            if not 0<version<1<<27 or min(size)<1 or len(plan["items"])>4:
                return
            if self.snapshot[0] and version<self.snapshot[0]:
                return
            prior = {slot.app:slot for slot,_ in self.snapshot[2]}
            created,items = [],[]
            for row in plan["items"]:
                a = win.App(row["hwnd"],row["pid"],"","",row["kind"])
                ime = row["ime"] is True
                x,y,w,h = row["dest"]
                if (min(x,y)<0 or min(w,h)<1 or x+w>size[0] or y+h>size[1]
                        or a.hwnd==self.primary.target.app.hwnd or (ime and not wetype(a))):
                    return
                cap = prior.pop(a,None)
                if cap is None:
                    cap = Floating(self,a,ime)
                    created.append(cap)
                items.append((cap,(x,y,w,h)))
            self.plan = plan
            self.snapshot = (version,size,tuple(items))
            self.cache = None
            for old in prior.values():
                old.close()
            for cap in created:
                cap.thread.start()
            self.primary.box.touch()

    def close(self):
        with self.lock:
            if self.closed:
                return
            self.closed = True
            prior = self.snapshot[2]
            self.snapshot = (0,(1,1),())
            self.cache = self.plan = None
            for cap,_ in prior:
                cap.close()

    def mix(self, picture):
        version,(width,height),items = self.snapshot
        mark = version<<4
        if not items or self.closed:
            return picture,mark
        base = picture.pixels
        h,w = base.shape[:2]
        if abs(width-w)>4 or abs(height-h)>4 or not self.primary.target.app.available():
            return picture,mark
        frames = tuple(cap.frame() for cap,_ in items)
        cached = self.cache
        if (cached and cached[0]==version and cached[1] is picture and len(cached[2])==len(frames)
                and all(a is b for a,b in zip(cached[2],frames))):
            return cached[3],cached[4]
        composed = None
        for i,(frame,(_,dest)) in enumerate(zip(frames,items)):
            if frame is None:
                continue
            x,y,dw,dh = dest
            dw,dh = min(w-x,dw),min(h-y,dh)
            if dw<1 or dh<1:
                continue
            plane = frame.pixels
            if plane.ndim!=3 or plane.shape[2]!=4:
                continue
            if (dw,dh)!=(plane.shape[1],plane.shape[0]):
                import cv2
                plane = cv2.resize(plane,(dw,dh),interpolation=cv2.INTER_LINEAR)
            if composed is None:
                composed = base.copy(order="C")
            composed[y:y+dh,x:x+dw] = plane
            mark |= 1<<i
        if composed is not None:
            composed.setflags(write=False)
            result = Picture(picture.number,picture.born,composed,picture.series)
        else:
            result = picture
        if not self.closed and self.snapshot[0]==version:
            self.cache = version,picture,frames,result,mark
        return result,mark
