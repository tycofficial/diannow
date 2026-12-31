"""Memory-only 997 Hz test reference and sink. No system sound device."""
import array
import math
import os
import threading
import time

from engine.sound import Cushion,SAMPLES

# A low-level measurement tone, never connected to a hardware output.
reference = array.array("h")
for i in range(48000):
    value = round(2400*math.sin(2*math.pi*997*i/48000))
    reference.extend((value,value))
blocks = tuple(reference[k:k+2*SAMPLES].tobytes() for k in range(0,len(reference),2*SAMPLES))
steps = bool(os.environ.get("PRO_SYNC"))
low = array.array("h",(v//4 for v in reference))
low_blocks = tuple(low[k:k+2*SAMPLES].tobytes() for k in range(0,len(low),2*SAMPLES))
del low,reference


class Calibration:
    def __init__(self,role,allowed):
        if role not in ("desktop","mic"):
            raise PermissionError()
        self.role,self.allowed = role,allowed
        self.data = Cushion(4 if role=="desktop" else 10)
        self.underruns = 0
        self.last_tick = time.monotonic()
        self.exit = threading.Event()
        self.thread = threading.Thread(target=self.measure,daemon=True)

    def measure(self):
        start = time.perf_counter()
        n = 0
        while not self.exit.is_set():
            delay = start+n*.02-time.perf_counter()
            if delay>0:
                time.sleep(delay)
            if self.exit.is_set():
                return
            self.last_tick = time.monotonic()
            if self.allowed():
                if self.role=="desktop":
                    high = not steps or int(time.time()//2)%2
                    self.data.put((blocks if high else low_blocks)[n%50])
                else:
                    self.data.take()
            n+=1

    def open(self):
        self.thread.start()

    def close(self):
        self.exit.set()
        if self.thread.is_alive():
            self.thread.join(.5)
        self.data.clear()
