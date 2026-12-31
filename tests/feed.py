"""Controlled scrolling workload for the real codec, transport and decoder.
No desktop access. The published count is separate from display capture rates.
"""
import asyncio
import os
import threading
import time

import cv2
import numpy as np
from engine import worker
from engine.frames import Latest


def chart(width, height):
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
    chart.setflags(write=False)
    return chart


class Scroll:
    backend = "Generated"

    def __init__(self, fps, wanted):
        width, self.height = map(int, os.environ['PRO_GENERATED_SIZE'].split('x'))
        pixels = chart(width, self.height)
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
            t0 = time.perf_counter()
            last = -1
            while not self.exit.is_set() and wanted():
                now = time.perf_counter()
                sample = max(last+1, int((now-t0)*60))
                deadline = t0 + sample/60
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
                self.box.publish(item[start:start+self.height], sample+1, owned=True)

        self.runner = threading.Thread(target=feed, daemon=True)
        self.runner.start()

    async def end(self):
        self.exit.set()
        self.box.close()
        await asyncio.to_thread(self.runner.join, .3)


async def open_chart(_, fps, wanted, **kwargs):
    return Scroll(fps, wanted)


if __name__ == "__main__":
    # Use the same Target contract as a real worker, with no Windows handle.
    worker.unpack = lambda request: worker.Target(request['mode'])
    worker.open_capture = open_chart
    asyncio.run(worker.Pump().main())
