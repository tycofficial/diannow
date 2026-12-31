"""Local-only monitor timing. No WebRTC, screen recording, or frame storage.

The disposable chart must cover the primary monitor, be foreground and contain
all four markers. A live user or a change of lid/access cancels the probe.
The sink retains only timing statistics. Never run with a user at the console.
"""
from __future__ import annotations

import asyncio
import json
import os
import statistics
import threading
import time
import tkinter as tk
from pathlib import Path

from engine import windows as win
from engine.capture import Capture
from engine.guard import Guard
from engine.layout import Target

palette = ("#178bfd","#f45262","#20cfa7","#e7c155")


def vacant():
    try:
        status = json.loads(Path(os.environ["PRO_LIVE_STATUS"]).read_text(encoding="utf-8-sig"))
        return (status.get("desktopSessions")==0 and status.get("lidOpen") is False
                and abs(time.time()-status["updated"])<18)
    except (KeyError,OSError,TypeError,ValueError):
        return False


class Counter:
    latest = newest = None

    def cadence(self, now):
        return self.fps
    closed = False
    failure = None
    fps = 60

    def __init__(self,allowed,dimensions,points):
        self.allowed = allowed
        self.dimensions = dimensions
        self.expected = [(x,y,tuple(bytes.fromhex(code[1:]))[::-1])
                         for (x,y),code in zip(points,palette)]
        self.checked = self.rejected = 0
        self.times = []
        self.before = None

    def close(self,failure=None):
        self.closed = True
        self.failure = failure

    def publish(self,frame,*args,**kwargs):
        if self.closed or not self.allowed():
            return False
        self.checked += 1
        if frame.shape[:2]!=self.dimensions or not all(
                all(abs(int(frame[y,x,k])-v)<16 for k,v in enumerate(rgb))
                for x,y,rgb in self.expected):
            self.rejected += 1
            return False
        value = int(frame[143,180,2])
        if value==self.before:
            return False
        self.before = value
        self.times.append(time.perf_counter())
        return True


def run():
    if not vacant():
        raise RuntimeError("Test requires a closed lid and idle host")
    win.enable_dpi()
    cancel,done = threading.Event(),threading.Event()
    guard = Guard(lambda:False,lambda mode:cancel.set() if mode!="control" else None)
    guard.start()
    if not guard.ready.wait(4) or guard.mode!="control":
        guard.stop()
        raise RuntimeError("No interactive test session")
    panel = next(s for s in win.screens() if s.primary)
    b = panel.area
    assert b.width>=720 and b.height>=480
    pts = [(46,46),(b.width-46,46),(46,b.height-46),(b.width-46,b.height-46)]
    root = tk.Tk()
    root.overrideredirect(True)
    root.geometry(f"{b.width}x{b.height}+{b.x}+{b.y}")
    root.attributes('-topmost',True)
    scene = tk.Canvas(root,bg="#171a20",highlightthickness=0)
    scene.pack(expand=True,fill="both")
    for (x,y),code in zip(pts,palette):
        scene.create_rectangle(x-24,y-24,x+24,y+24,fill=code,outline="")
    scene.create_text(b.width//2,b.height//2,text="Diannow Pro   ·   本机显示测试",font=("Segoe UI",22),
                      fill="#e4e7ec")
    scene.create_text(b.width//2,b.height//2+58,text="按任意键退出",font=("Segoe UI",12),fill="#9aabbf")
    square = scene.create_rectangle(110,94,250,200,fill="#223844",outline="")
    root.bind("<KeyPress>",lambda _:cancel.set())
    root.bind("<ButtonPress>",lambda _:cancel.set())
    root.update()
    if not vacant() or cancel.is_set():
        root.destroy()
        guard.stop()
        raise RuntimeError("Test cannot begin")
    root.focus_force()
    root.update()
    hwnd = win.ancestor(root.winfo_id(),2)
    start = time.perf_counter()
    ticks = []
    results = []
    count = 0

    def allowed():
        return (not cancel.is_set() and guard.mode=="control"
                and win.foreground()==hwnd and win.pid(hwnd)==os.getpid())

    def animate():
        nonlocal count
        t = time.perf_counter()
        if t-start>30 or not allowed() or (count%16==0 and not vacant()):
            cancel.set()
        if cancel.is_set() or done.is_set():
            root.quit()
            return
        ticks.append(t)
        count += 1
        scene.itemconfigure(square,fill="#%02x3844"%(32+(count*17)%192))
        root.after(12,animate)

    async def measure():
        try:
            await asyncio.sleep(1)
            if not allowed() or win.window_box(hwnd,False)!=b:
                return
            if any(win.front_at(x+b.x,y+b.y)!=hwnd for x,y in pts):
                return
            for label in ("WGC","DXGI","GDI"):
                if not allowed():
                    break
                target = Target("desktop",panel=panel)
                src = Capture(target,60,allowed,label)
                meter = src.box = Counter(allowed,(b.height,b.width),pts)
                try:
                    await asyncio.wait_for(asyncio.to_thread(src.start),3)
                    begin = time.perf_counter()
                    while allowed() and not meter.closed and time.perf_counter()-begin<4.6:
                        await asyncio.sleep(.08)
                except Exception as e:
                    meter.close(type(e).__name__)
                finally:
                    await src.end()
                stamps = meter.times
                if len(stamps)>=2:
                    span = stamps[-1]-stamps[0]
                    rate = (len(stamps)-1)/span
                    fastest = sum(stamps[0]<=i<=stamps[-1] for i in ticks)/span
                    gaps = [1000*(b-a) for a,b in zip(stamps,stamps[1:])]
                    speed = dict(uniqueHz=round(rate,2),sourceHz=round(fastest,2),
                                 medianMs=round(statistics.median(gaps),2),worstMs=round(max(gaps),2))
                else:
                    speed = {}
                results.append(dict(name=label,seen=meter.checked,badMarkers=meter.rejected,
                                    changed=len(stamps),error=meter.failure,**speed))
                await asyncio.sleep(.18)
        finally:
            done.set()

    t = threading.Thread(target=lambda:asyncio.run(measure()),daemon=True)
    try:
        t.start()
        root.after(90,animate)
        root.mainloop()
    finally:
        cancel.set()
        t.join(2)
        root.destroy()
        guard.stop()
    if not results:
        raise RuntimeError("No test chart or interrupted")
    document = dict(size=[b.width,b.height],hz=panel.hz,methods=results)
    print(json.dumps(document))
    path = Path("reports/performance")
    path.mkdir(exist_ok=True,parents=True)
    (path/f"panel-{int(time.time())}.json").write_text(json.dumps(document),encoding="utf8")
    assert any(i["changed"]>8 for i in results)


if __name__=="__main__":
    run()
