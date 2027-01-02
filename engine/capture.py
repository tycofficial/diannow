"""Demand-only WGC with a bounded first-frame handoff and native recovery."""
from __future__ import annotations

import asyncio
import threading
import time

from . import windows as win
from .frames import Latest
from .link import NoFirstFrame


class Capture:
    def __init__(self, target, hz, permitted, backend, *, floating=False):
        self.target,self.allowed,self.backend = target,permitted,backend
        self.box = Latest(hz)
        self.stopper = threading.Event()
        self.engine = self.controller = self.worker = None
        self.started = time.monotonic()
        self.disposed = False
        self.lock = threading.Lock()
        self.floating = floating
        self.direct = False
        self.target_size = None
        self.reference = self.edges = self.client = None
        self.next_check = self.retry = 0.
        self.probe = None

    def start(self):
        if self.stopper.is_set() or not self.allowed():
            raise PermissionError()
        if self.backend=="WGC":
            self.graphics()
        else:
            self.worker = threading.Thread(target=self._driver,name="Diannow-"+self.backend,daemon=True)
            self.worker.start()

    def _driver(self):
        try:
            if self.backend=="DXGI":
                self.duplication()
            elif self.backend=="GDI":
                self.snapshot()
        except Exception as exc:
            self.box.close(type(exc).__name__)
        finally:
            self.box.close(self.box.failure)

    def graphics(self):
        from windows_capture import WindowsCapture
        from .surface import equal_pixels,run_window,sample,window_edges
        target = self.target
        selector = dict(window_hwnd=target.app.hwnd) if target.app else dict(monitor_index=target.panel.number)
        # Owned windows have their own verified source and hit map. Letting
        # Windows flatten secondary surfaces here leaves a duplicate ghost.
        # Desktop browsers already draw the pointer at hardware cursor speed.
        # Keep it in the stream for touch, read-only and legacy viewers.
        remote_pointer = not self.floating and not getattr(target,"local_cursor",False)
        stream = WindowsCapture(cursor_capture=remote_pointer,minimum_update_interval=0,
                                secondary_window=False,**selector)

        @stream.event
        def on_frame_arrived(frame, capture_control):
            if self.stopper.is_set() or not self.allowed():
                capture_control.stop()
                self.box.close()
                return
            try:
                if target.app and not self.floating:
                    size = (frame.width,frame.height)
                    t = time.monotonic()
                    if self.target_size!=size:
                        self.target_size = size
                        self.next_check = self.retry = 0.
                        self.direct = False
                    refresh = t>=self.next_check
                    if refresh:
                        self.client = win.client_area(target.app.hwnd,*size)
                    if refresh or self.direct:
                        # A title change can generate exactly one WGC callback.
                        # Keep every edge update but sample the body sparingly.
                        self.edges = window_edges(frame.frame_buffer,self.client)
                    if refresh:
                        self.reference = sample(frame.frame_buffer)
                        self.next_check = t+.42
                        if t>=self.retry and not (self.probe and self.probe.is_alive()):
                            self.retry = t+(1.3 if t-self.started < 3. else 15.)
                            self.probe = threading.Thread(target=run_window,args=(self,),daemon=True,name="Diannow-Window")
                            self.probe.start()
                    if self.direct:
                        # A blocked GetWindowDC/BitBlt must not prevent this
                        # same window's WGC callback from taking over.
                        last = self.box.last_check
                        if last is not None and time.perf_counter()-last<.42:
                            return
                        self.direct = False
                        self.retry = t+8.
                pixels = frame.frame_buffer
                if equal_pixels(pixels, self.box.newest):
                    self.box.unchanged()
                else:
                    self.box.publish(pixels,frame.timespan,retain=True)
            except Exception as exc:
                self.box.close(type(exc).__name__)
                capture_control.stop()

        @stream.event
        def on_closed():
            self.box.close()

        self.engine = stream
        controller = stream.start_free_threaded()
        with self.lock:
            if not self.disposed:
                self.controller = controller
                return
        controller.stop()

    def duplication(self):
        from windows_capture import DxgiDuplicationSession
        stream = DxgiDuplicationSession(monitor_index=self.target.panel.number)
        while not self.stopper.is_set() and self.allowed():
            sample = stream.acquire_frame(timeout_ms=8)
            if sample is None:
                # The native call holds Python's interpreter lock while waiting.
                time.sleep(.004)
                continue
            image = sample.to_numpy()
            if "RGBA" in sample.color_format.upper():
                import cv2
                image = cv2.cvtColor(image,cv2.COLOR_RGBA2BGRA)
            self.box.publish(image)
            del image,sample
            time.sleep(0)

    def snapshot(self):
        # Monitor fallback only. A window may never fall back to the whole screen.
        from .surface import Surface
        with Surface(self.target.panel.area) as grab:
            last_change = time.perf_counter()
            while not self.stopper.is_set() and self.allowed():
                when = time.perf_counter()
                pixels = grab.read()
                if grab.matches(self.box.latest):
                    self.box.unchanged()
                elif self.box.publish(pixels):
                    last_change = when
                hz = min(self.box.cadence(when), 12 if when-last_change > 2. else 30)
                time.sleep(max(.001, 1/hz-(time.perf_counter()-when)))

    def stop(self):
        layers = getattr(self.box,"layers",None)
        if layers:
            layers.close()
        self.stopper.set()
        self.box.close()
        with self.lock:
            if self.disposed:
                return
            self.disposed = True
            controller,self.controller = self.controller,None
        if controller:
            try:
                controller.stop()
            except Exception:
                pass
        if self.probe and self.probe.is_alive():
            self.probe.join(.25)
        if self.worker and self.worker.is_alive():
            self.worker.join(.45)
        self.engine = None

    async def end(self):
        self.stopper.set()
        self.box.close()
        await asyncio.to_thread(self.stop)


async def open_capture(target, hz, permitted, *, avoid="", factory=Capture):
    methods = ["WGC"] if target.app or target.mode=="isolated" else ["WGC","DXGI","GDI"]
    if avoid in methods:
        methods.append(methods.pop(methods.index(avoid)))
    import os,sys
    def diag(*args):
        if os.getenv('DIANNOW_DIAG')=='1':
            print(round(time.perf_counter(),3),*args,file=sys.stderr,flush=True)
    last_error = ""
    retried_size = False
    for backend in methods:
        if not permitted():
            raise PermissionError("访问权限已变化")
        cap = factory(target,hz,permitted,backend)
        keep = False
        try:
            diag(backend,'start')
            await asyncio.wait_for(asyncio.to_thread(cap.start),3.4)
            diag(backend,'started')
            started = time.perf_counter()
            limit = started + (.43 if backend=='DXGI' else 1.45)
            expected = target.rect() if target.app else None
            while time.perf_counter()<limit and not cap.box.closed:
                if not permitted():
                    raise PermissionError()
                image = cap.box.latest
                if image:
                    h,w = image.pixels.shape[:2]
                    if expected and (abs(w-expected.width)>4 or abs(h-expected.height)>4):
                        # A parked renderer can leave one late frame from the
                        # old swapchain in a newly-created frame pool. Reopen
                        # the same window once, never fall through to desktop.
                        if time.perf_counter()-started<.28:
                            await asyncio.sleep(.015)
                            expected = target.rect()
                            continue
                        if not retried_size:
                            retried_size = True
                            methods.append("WGC")
                            break
                    if target.panel and not target.app and (w,h)!=(target.panel.area.width,target.panel.area.height):
                        raise RuntimeError("显示区域已经改变")
                    keep = True
                    return cap
                await asyncio.sleep(.012)
            last_error = cap.box.failure or "首帧超时"
        except PermissionError:
            raise
        except Exception as exc:
            last_error = type(exc).__name__
        finally:
            if not keep:
                diag(backend,'failed',last_error,cap.box.closed,cap.box.serial)
                await cap.end()
    if target.app:
        raise NoFirstFrame("未收到所选应用画面，请恢复该窗口后重试")
    raise NoFirstFrame("显示器暂时没有画面，正在重试（"+last_error+"）")
