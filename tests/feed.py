"""Controlled scrolling workload for the real codec, transport and decoder.
No desktop access. The published count is separate from display capture rates.
"""
import asyncio
import json
import os
import threading
import time

import cv2
import numpy as np
from engine import worker
from engine.frames import Latest


def chart(width, height, marker=None):
    chart = np.empty((height + 512, width, 4), dtype=np.uint8)
    chart[:] = (238, 241, 243, 255)
    rng = np.random.default_rng(63)
    for line, y in enumerate(range(0, chart.shape[0], 32)):
        if line % 2:
            chart[y:y+32, :] = (249, 250, 251, 255)
        offset = int(rng.integers(2, 12))
        for x in range(10, width-45, 256):
            cv2.putText(chart, f"Row {line:03} / {x:04}", (x+offset, y+20),
                        cv2.FONT_HERSHEY_DUPLEX, .56, (67, 55, 37, 255), 1, cv2.LINE_AA)
            dx = int(rng.integers(20, 79))
            chart[y+8:y+22, x+163:x+163+dx] = (120, 85+(line*5)%126, 26, 255)
    if marker is not None:
        colors = [(224,25,10,255),(10,25,224,255),(10,211,224,255)]
        chart[:,width//2-20:width//2+20] = colors[marker]
    chart.setflags(write=False)
    return chart


class Scroll:
    backend = "Generated"

    def __init__(self, fps, wanted, size=None, marker=None):
        self.pending = None
        width, self.height = size or map(int, os.environ['PRO_GENERATED_SIZE'].split('x'))
        pixels = chart(width, self.height,marker)
        alternating = os.environ.get("PRO_ALTERNATING")=="1"
        markers = alternating or bool(os.environ.get("PRO_SYNC"))
        if markers:
            bright = pixels.copy()
            pixels.setflags(write=True)
            pixels[:,0:48] = (11,15,22,255)
            bright[:,0:48] = (248,255,245,255)
            pixels.setflags(write=False)
            bright.setflags(write=False)
        self.box = Latest(fps)
        self.exit = threading.Event()

        def feed():
            nonlocal pixels
            rate = max(1,min(60,int(os.environ.get('PRO_SOURCE_HZ','60'))))
            t0 = time.perf_counter()
            last = -1
            while not self.exit.is_set() and wanted():
                now = time.perf_counter()
                sample = max(last+1, int((now-t0)*rate))
                deadline = t0 + sample/rate
                if now < deadline:
                    time.sleep(deadline-now)
                last = sample
                start = sample*3 % 512
                if alternating:
                    # Wall-clock minute marks make a stopped decoder visible
                    # at the opposite end without sending mouse events.
                    moving = time.time()%60 < 8
                    if not moving and getattr(self,"still",False):
                        self.box.unchanged()
                        self.exit.wait(.22)
                        continue
                    self.still = not moving
                    item = bright if moving else pixels
                    if not moving:
                        start = 0
                else:
                    item = bright if markers and int(time.time()//2)%2 else pixels
                if self.pending:
                    (w,h), self.pending = self.pending, None
                    self.height = h
                    item = pixels = chart(w,h,marker)
                if green.is_set():
                    item = np.full_like(item,(0,135,0,255))
                self.box.publish(item[start:start+self.height], sample+1, owned=True)

        self.runner = threading.Thread(target=feed, daemon=True)
        self.runner.start()

    async def end(self):
        self.exit.set()
        self.box.close()
        await asyncio.to_thread(self.runner.join, .3)


green = threading.Event()


async def open_chart(target, fps, wanted, **kwargs):
    return Scroll(fps,wanted,getattr(target,'size',None),getattr(target,'chart_marker',None))


if __name__ == "__main__":
    # Use the same Target contract as a real worker, with no Windows handle.
    worker.unpack = lambda request: worker.Target(request['mode'])
    worker.open_capture = open_chart
    pump = worker.Pump()
    if os.environ.get("PRO_SWITCH_CHART")=="1":
        def unpack_chart(request):
            item = worker.Target(request['mode'])
            index = request.get('hwnd')
            if os.environ.get('PRO_RELEASE_CHART')=='1':
                item.chart_marker = 1 if index==1 else 2 if index else 0
            if index:
                item.app = True
                item.size = {1:(800,600),2:(1280,720),3:(900,900)}[index]
            if index and os.environ.get('PRO_RELEASE_CHART')=='1':
                item.size = (800,600)
            if index==3 and not os.environ.get('PRO_STUCK_BROWSER'):
                green.set()
            else:
                green.clear()
            return item
        worker.unpack = unpack_chart
        commands=worker.command_lines
        async def shapes(fd):
            async for line in commands(fd):
                if line:
                    cmd=json.loads(line)
                    if cmd.get('op')=='shape':
                        pump.input.pending = cmd['size']
                        continue
                    if cmd.get('op')=='decoder':
                        green.clear()
                yield line
        worker.command_lines=shapes
    elif os.environ.get("PRO_VIDEO_FAULTS")=="1":
        # Only the disposable chart worker understands these messages.
        pause = threading.Event()
        commands,encode = worker.command_lines,pump.video.codec.encode

        async def fixtures(fd):
            async for line in commands(fd):
                if line:
                    cmd = json.loads(line)
                    if cmd.get("op")=="fixture":
                        if cmd["fault"]=="codec":
                            pause.set()
                        elif cmd["fault"]=="capture" and pump.input:
                            pump.input.box.close('OSError')
                        continue
                yield line

        def controlled_encode(*args):
            if pause.is_set():
                pause.clear()
                time.sleep(4.6)
            return encode(*args)
        worker.command_lines = fixtures
        pump.video.codec.encode = controlled_encode
        # Identify backup frames by a test-only red tile. Both encoders now
        # have identical dimensions, so size alone is never the evidence.
        from dataclasses import replace
        preview = pump.video.rescue.encode
        def marked(item,*args):
            pixels = item.pixels.copy()
            pixels[100:152,80:132] = (15,14,242,255)
            return preview(replace(item,pixels=pixels),*args)
        pump.video.rescue.encode = marked
    asyncio.run(pump.main())
