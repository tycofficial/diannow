"""Local smoke test with two non-activating native windows. Never read the desktop."""
from __future__ import annotations

import ctypes as c
import os
import time
from ctypes import wintypes as wt
from types import SimpleNamespace

from engine import windows as win
from engine.capture import Capture
from engine.layers import LayerStack
from engine.layout import Target
from engine.window_group import WindowGroup


async def pipeline(target,child,yield_ui):
    """Run the production media worker and decode actual H.264, without a network peer."""
    import asyncio
    import av
    from engine.frames import Profile
    from engine.session import Session
    from engine.stream import Stream

    stream = Stream(lambda:True,lambda *_:None)
    group = target.group
    delivered = []
    def present(ticket,mark,rtp):
        if group.present(ticket,mark):
            delivered.append(mark)
    stream.on_layers = present
    async def pump_ui():
        while True:
            yield_ui()
            await asyncio.sleep(.012)
    pump = asyncio.create_task(pump_ui())
    decoder = av.CodecContext.create("h264","r")
    decoder.thread_count = 1
    try:
        await stream.select(target,Profile("480",15))
        ticket = stream.accepted
        assert ticket and target.app.available()
        def refresh(version):
            plan = group.revise(group.inspect(),ticket,version)
            assert plan
            stream.push(plan)
        refresh(1)
        layer = group.foremost_popup()
        assert layer and layer.app.hwnd==child
        pos = layer.dest.point(.5,.5)
        async def receive(mark,overlay):
            end = time.monotonic()+6
            observed = []
            while time.monotonic()<end:
                packet = await asyncio.wait_for(stream.recv(),3.5)
                for f in decoder.decode(packet):
                    seen = stream.last_layers[1]
                    pixels = f.to_ndarray(format="bgr24")
                    rows,cols = pixels.shape[:2]
                    x,y = pos[0]*cols//group.area.width,pos[1]*rows//group.area.height
                    contrast = abs(int(pixels[y,x,0])-int(pixels[15,15,0]))
                    observed.append((seen,contrast))
                    if seen==mark and mark in delivered and (contrast>38)==overlay:
                        return
            raise AssertionError(("marker or composite mismatch",observed[-12:],delivered))
        await receive(17,True)
        session = SimpleNamespace(target=target,video=stream,changing=False,
                                  control=lambda:True,can_input=lambda:True)
        await Session.command(session,dict(op="windowAction",action="closePopup",mark=17))
        for _ in range(40):
            if not win.is_window(child):
                break
            await asyncio.sleep(.018)
        assert not win.is_window(child) and target.app.available()
        refresh(2)
        await receive(32,False)
        assert stream.accepted==ticket
        print("Worker H.264 decoded, popup hit map synchronized and cleared without reconnect",delivered,flush=True)
    finally:
        pump.cancel()
        await asyncio.gather(pump,return_exceptions=True)
        stream.stop()
        await stream.shutdown


def check(encoded=False):
    win.enable_dpi()
    make = win.entry(win.user,"CreateWindowExW",win.H,win.U,win.S,win.S,win.U,
                     win.I,win.I,win.I,win.I,win.H,win.H,win.H,win.P)
    destroy = win.entry(win.user,"DestroyWindow",win.B,win.H)
    peek = win.entry(win.user,"PeekMessageW",win.B,win.P,win.H,win.U,win.U,win.U)
    dispatch = win.entry(win.user,"DispatchMessageW",win.L,win.P)
    msg = wt.MSG()
    def yield_ui():
        while peek(c.byref(msg),0,0,0,1):
            dispatch(c.byref(msg))
        time.sleep(.01)
    def panel(x,y,width,height,shade,parent=None):
        # WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW, a simple black or white STATIC.
        h = make(0x08000080,"STATIC","",0x90000000|shade,x,y,width,height,parent,0,0,None)
        assert h and win.pid(h)==os.getpid()
        return h
    parent = panel(36,36,300,176,4)
    cap = None
    try:
        child = panel(232,110,176,124,6,parent)
        win.place(parent,1,0,0,0,0,0x13)  # HWND_BOTTOM, no activation
        for _ in range(7):
            yield_ui()
        app = win.App(parent,os.getpid(),"fixture","",win.class_name(parent))
        group = WindowGroup(app)
        target = Target("window",app=app,group=group)
        if encoded:
            import asyncio
            asyncio.run(pipeline(target,child,yield_ui))
            return
        plan = group.revise(group.inspect(),1,1)
        assert plan and len(group.layers)==1 and group.foremost_popup().app.hwnd==child
        cap = Capture(target,20,lambda: True,"WGC")
        cap.start()
        stack = cap.box.layers = LayerStack(cap)
        stack.update(plan)
        deadline = time.monotonic()+4
        while time.monotonic()<deadline:
            yield_ui()
            base = cap.box.newest
            if base is None:
                continue
            mixed,mark = stack.mix(base)
            if mark==17:
                break
        else:
            raise AssertionError(("no composite",cap.box.failure,
                                  base.pixels.shape if base else None,
                                  stack.snapshot[2][0][0].capture.box.failure if stack.snapshot[2][0][0].capture else None))
        assert group.present(1,mark)
        layer = group.foremost_popup()
        dest = layer.dest
        x,y = dest.point(.5,.5)
        src = group.area
        # SS_BLACKRECT maps to COLOR_WINDOWFRAME (often dark gray).
        bg = base.pixels[y,x,:3].tolist()
        assert bg==base.pixels[0,0,:3].tolist()==mixed.pixels[0,0,:3].tolist()
        assert max(abs(int(v)-b) for v,b in zip(mixed.pixels[y,x,:3],bg))>45
        hit,tx,ty,ime = group.route(src,x+src.x,y+src.y,mark)
        assert hit.hwnd==child and not ime
        assert abs(tx-layer.source.point(.5,.5)[0])<=1 and abs(ty-layer.source.point(.5,.5)[1])<=1
        import asyncio
        from engine.session import Session
        session = SimpleNamespace(target=target,video=SimpleNamespace(accepted=1),changing=False,
                                  control=lambda: True,can_input=lambda: True)
        asyncio.run(Session.command(session,dict(op="windowAction",action="closePopup",mark=mark)))
        for _ in range(15):
            yield_ui()
            if not win.is_window(child):
                break
        assert not win.is_window(child) and app.available()
        clear = group.revise(group.inspect(),1,2)
        assert clear and not clear["items"]
        stack.update(clear)
        final,mark = stack.mix(cap.box.newest)
        assert mark==32 and final.pixels[y,x,:3].tolist()==bg
        assert group.present(1,mark)
        print("Independent WGC popup, fit, mapped hit, WM_CLOSE and repaint passed",flush=True)
    finally:
        if cap:
            cap.stop()
        destroy(parent)


if __name__=="__main__":
    import sys
    check("--stream" in sys.argv)
