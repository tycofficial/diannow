"""Finite unattended *test* of an idle direct rendezvous client.

Uses its own short-lived registration. Screen, microphone, input, file transfer
and power controls are unavailable. Metrics are numerical and contain no tokens.
"""
from __future__ import annotations

import argparse
import asyncio
import ctypes as c
import secrets
import sys
import tempfile
import time
from pathlib import Path

from engine.access import Vault,atom,pack,raw,vault,wire
from engine.host import Host
from engine.windows import entry,H,U,P,kernel


class Memory(c.Structure):
    _fields_ = [("size",U),("pageFaults",U),("peak",c.c_size_t),("working",c.c_size_t),
                ("details",c.c_size_t*6),("private",c.c_size_t)]


def resources():
    me = entry(kernel,"GetCurrentProcess",H)()
    info = Memory()
    info.size = c.sizeof(info)
    stats = c.WinDLL("psapi")
    entry(stats,"GetProcessMemoryInfo",c.c_int,H,P,U)(me,c.byref(info),info.size)
    handles = U()
    entry(kernel,"GetProcessHandleCount",c.c_int,H,P)(me,c.byref(handles))
    return dict(workingMb=round(info.working/1048576,2),privateMb=round(info.private/1048576,2),
                handles=handles.value,tasks=len(asyncio.all_tasks()))


def temporary_identity(root):
    (root/"pair.dpapi").write_bytes(vault(secrets.token_bytes(32),True))
    account = dict(authEpoch=secrets.token_hex(16),captcha=dict(rounds=600000,salt=wire(secrets.token_bytes(24)),
                                                            stored=wire(secrets.token_bytes(32))))
    (root/"password-verifier.dpapi").write_bytes(vault(pack(account),True))
    store = Vault(root)
    name,key = store.remember()
    return name,raw(key,32)


class Idle(Host):
    def __init__(self,path):
        super().__init__(path)
        self.registrations = self.breaks = 0
        self.ticks = []

    async def open(self,*args):
        raise PermissionError()

    async def set_power(self,*args):
        raise PermissionError()

    def note(self,event,reason=None,**extra):
        super().note(event,reason,**extra)
        if event=="registered":
            self.registrations += 1
        if event=="unregistered":
            self.breaks += 1
        if event in ("registered","unregistered","signal-closed","signal-error","broker-refused"):
            self.ticks.append([int(time.time()),event,extra.get("code",reason)])
            self.ticks = self.ticks[-18:]


async def measure(root,duration,report):
    temporary_identity(root)
    idle = Idle(root)
    main = asyncio.create_task(idle.serve())
    started = time.monotonic()
    baseline = time.process_time()
    last = started
    warmup = started+10
    next_write = started+6
    forced = [started+delay for delay in (85,1802,9071,16981,26867) if delay<duration-80]
    trace = []
    online = offline = longest = gap = 0.
    max_private = 0
    try:
        while True:
            if main.done():
                raise RuntimeError("idle service ended")
            await asyncio.sleep(2)
            current = time.monotonic()
            if current>=warmup:
                if idle.broker.live:
                    online+=current-last
                    gap = 0
                else:
                    offline+=current-last
                    gap+=current-last
                    longest=max(gap,longest)
            last=current
            if forced and current>=forced[0] and idle.broker.live:
                forced.pop(0)
                idle.ticks.append([int(time.time()),"test-close",None])
                await idle.broker.pipe.close()
            if current>=next_write or current-started>=duration:
                elapsed = current-started
                usage = resources()
                max_private = max(max_private,usage["privateMb"])
                stages = [x for x in ('av','pyaudiowpatch','cv2','aiortc','numpy','windows_capture') if x in sys.modules]
                data = dict(startUtc=int(time.time()-elapsed),elapsed=round(elapsed,1),planned=duration,
                            state="done" if elapsed>=duration else "running",registered=idle.broker.live,
                            connects=idle.registrations,disconnects=idle.breaks,online=round(online,2),offline=round(offline,2),
                            longest=round(longest,2),history=idle.ticks,loadedMedia=stages,
                            mediaProcesses=len(idle.sessions),cpuSeconds=round(time.process_time()-baseline,3),
                            peakPrivateMb=max_private,**usage)
                trace.append([data["elapsed"],*usage.values(),data["cpuSeconds"]])
                data["trace"] = trace[-1000:]
                atom(report,pack(data))
                next_write=current+60
                if stages or idle.sessions:
                    raise AssertionError("Media loaded without a request")
            if current-started>=duration:
                break
    finally:
        idle.halt.set()
        await asyncio.wait_for(main,10)
    print("Idle",round(time.monotonic()-started),"seconds;",idle.registrations,"registrations; offline max",round(longest,2))
    if not idle.registrations or online<duration*.95-12 or longest>30:
        raise AssertionError("Idle registration health failed")


if __name__=="__main__":
    args = argparse.ArgumentParser()
    args.add_argument("--seconds",type=int,default=180)
    args.add_argument("--tag",default="idle")
    opts = args.parse_args()
    if not opts.tag.isalnum() or not 20<=opts.seconds<=86400:
        raise ValueError()
    path = Path("reports")/"soak"
    path.mkdir(parents=True,exist_ok=True)
    run = path/(opts.tag+".json")
    with tempfile.TemporaryDirectory(prefix="pro-idle-") as directory:
        asyncio.run(measure(Path(directory),opts.seconds,run))
