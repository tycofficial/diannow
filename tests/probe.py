"""Measure the actual Windows compositor → encoder path. Never save an image."""
from __future__ import annotations

import argparse
import asyncio
import secrets
import subprocess
import sys
import time

from engine.windows import enable_dpi,windows
from engine.layout import Target
from engine.capture import open_capture
from engine.video import Video
from engine.frames import Profile


async def test(seconds,tier,width,height,freeze):
    enable_dpi()
    unique = secrets.token_hex(6)
    child = subprocess.Popen([sys.executable,"-B","-m","tests.window","--token",unique,
                              "--seconds",str(seconds+4),"--width",str(width),"--height",str(height)]
                             +(["--freeze"] if freeze else []),creationflags=subprocess.CREATE_NO_WINDOW)
    vid = Video(lambda:True,Profile(tier,60))
    capture = None
    try:
        for _ in range(55):
            await asyncio.sleep(.1)
            app = next((a for a in windows() if a.title.endswith(unique)),None)
            if app:
                break
            if child.poll() is not None:
                raise RuntimeError("calibration process exited")
        if not app:
            raise RuntimeError("calibration surface not found")
        capture = await open_capture(Target("window",app=app),60,lambda:True)
        vid.switch(capture.box,"window")
        start = time.perf_counter()
        n = 0
        report = start+2
        previous = -1
        while time.perf_counter()-start < seconds:
            packet = await asyncio.wait_for(vid.recv(),3)
            if not packet.pts>previous:
                raise AssertionError("nonmonotone PTS")
            previous = packet.pts
            n += 1
            if time.perf_counter()>=report:
                report += 2
                m = vid.metrics()
                print('direct' if capture.direct else 'WGC',*(str(k)+"="+str(m[k]) for k in ("frameWidth","frameHeight","encoder","sourceFps",
                                                        "newFrameFps","sendFps","encodeMs","sourceAgeMs")),flush=True)
        print("packets",n,"rate",round(n/(time.perf_counter()-start),1),flush=True)
    finally:
        vid.stop()
        if capture:
            await capture.end()
        if child.poll() is None:
            await asyncio.to_thread(child.wait,seconds+6)


if __name__=="__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--seconds",type=int,default=12)
    p.add_argument("--tier",default="1080")
    p.add_argument("--width",type=int,default=930)
    p.add_argument("--height",type=int,default=530)
    p.add_argument("--freeze",action="store_true")
    asyncio.run(test(**vars(p.parse_args())))
