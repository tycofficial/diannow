"""Measure the two virtual WASAPI callbacks with silence, never physical I/O.

Count callback sizes and substitute zeros immediately. No audio is stored,
sent over the network, monitored, or played on a physical endpoint.
"""
import asyncio
import json
import statistics
import time
from pathlib import Path
from engine.endpoints import defaults
from engine.sound import Audio,Cushion,Port,UNIT,STRIDE


class NoSwitch:
    def request(self,*_):
        return

    def release(self,*_):
        return


class CountOnly(Cushion):
    def __init__(self):
        super().__init__(3)
        self.intervals = []
        self.total = 0
        self.last = None

    def mark(self, n):
        now = time.perf_counter()
        if self.last is not None:
            self.intervals.append(round((now-self.last)*1000,2))
        self.last = now
        self.total += n//STRIDE

    def put(self, data):
        n = len(data)
        self.mark(n)
        super().put(bytes(n))


class QuietSink(CountOnly):
    def take(self,n=UNIT):
        self.mark(n)
        return bytes(n)


class NullPort(Port):
    def __init__(self,role,allowed):
        if role not in ("desktop","mic"):
            raise PermissionError()
        super().__init__(role,allowed)
        self.data = CountOnly() if role=="desktop" else QuietSink()


async def run(seconds):
    before = [defaults(0),defaults(1)]
    path = Audio(NoSwitch(),"lab",lambda:True,port=NullPort)
    try:
        await path.set("mic",True)
        await path.set("desktop",True)
        start = time.monotonic()
        count = 0
        while time.monotonic()-start<seconds:
            frame = await path.recv()
            assert frame.samples==960 and frame.sample_rate==48000
            assert not any(bytes(frame.planes[0]))
            count += 1
        interval = round(time.monotonic()-start,3)
        result = dict(elapsed=interval,packets=count,audio=path.report())
        for dev in (path.output,path.input):
            tick = dev.data.intervals
            assert tick
            result[dev.role+"Clock"] = dict(blocks=len(tick)+1, samples=dev.data.total,
                median=round(statistics.median(tick),2), max=max(tick), p99=sorted(tick)[int(len(tick)*.99)])
    finally:
        await path.close()
    assert before==[defaults(0),defaults(1)]
    result["routesUnchanged"]=True
    print(json.dumps(result))
    folder = Path("reports")/"sound"
    folder.mkdir(parents=True,exist_ok=True)
    (folder/("wasapi-"+str(int(time.time()))+".json")).write_text(json.dumps(result),encoding="utf8")
    assert .95<count/(50*interval)<1.05


if __name__=="__main__":
    asyncio.run(run(32))
