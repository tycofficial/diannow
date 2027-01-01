"""Reproduce stuck media startup without ever touching the desktop or a camera."""
import asyncio
import json
import os
import sys
import time

from engine.link import payload


def delayed():
    phase = os.environ['PRO_FIRST_PHASE']
    if phase in ('progress','slow-progress'):
        # Combined import time exceeds the old spawn budget, but each library
        # makes progress. The extra milestones also cross the former 8.5 s cut.
        milestones = (b'bootstrap',b'codec',b'native',b'capture-api') if phase=='slow-progress' else (b'codec',b'native')
        for phase_name in milestones:
            sys.stdout.buffer.write(payload(b'S',0,phase_name))
            sys.stdout.buffer.flush()
            time.sleep(2.27 if phase=='slow-progress' else 2.55)
        sys.stdout.buffer.write(payload(b'S',0,b'ready'))
        sys.stdout.buffer.flush()
        job = json.loads(sys.stdin.buffer.readline())
        sys.stdout.buffer.write(payload(b'V',job['ticket'],b'\0\0\1\x65test',1,round(time.perf_counter()*90000)))
        sys.stdout.buffer.flush()
        for _ in sys.stdin.buffer:
            pass
        return
    if phase in ('empty','fault'):
        from engine import worker
        from engine.link import NoFirstFrame
        worker.unpack = lambda request: request
        async def empty(*args,**kwargs):
            if phase=='empty':
                raise NoFirstFrame('controlled empty source')
            await asyncio.sleep(20)
        worker.open_capture = empty
        async def drive():
            pump = worker.Pump()
            async def fault():
                while not pump.wanted:
                    await asyncio.sleep(.01)
                await asyncio.sleep(.12)
                raise RuntimeError('controlled pipeline fault')
            if phase=='fault':
                pump.images = fault
            try:
                await pump.main()
            except RuntimeError:
                if phase!='fault':
                    raise
        asyncio.run(drive())
        return
    if phase!='spawn':
        sys.stdout.buffer.write(payload(b'S',0,b'ready'))
        sys.stdout.buffer.flush()
        if phase!='ready':
            job = json.loads(sys.stdin.buffer.readline())
            for stage in (b'prepare',b'target',b'capture'):
                sys.stdout.buffer.write(payload(b'S',job['ticket'],stage))
                sys.stdout.buffer.flush()
                if phase==stage.decode():
                    break
    time.sleep(20)


async def check(phase, revoke=False):
    from engine.stream import Stream,Profile,is_idr
    from engine.layout import Target

    class Probe(Stream):
        calls = 0
        async def _spawn(self):
            self.calls += 1
            self.worker_module = 'tests.first_image' if self.calls==1 else 'tests.feed'
            await super()._spawn()
    os.environ['PRO_IN_DELAY'] = '1'
    os.environ['PRO_GENERATED_SIZE'] = '720x450'
    os.environ['PRO_FIRST_PHASE'] = phase
    faults = []
    active = True
    stream = Probe(lambda:active,faults.append)
    before = time.monotonic()
    try:
        job = asyncio.create_task(stream.select(Target('desktop'), Profile('576',60)))
        if revoke:
            for _ in range(100):
                if stream.phase==phase:
                    break
                await asyncio.sleep(.02)
            assert stream.phase==phase
            active = False
            stream.invalidate()
            try:
                await job
            except PermissionError:
                pass
            else:
                raise AssertionError('restarted after permission loss')
            assert not stream.accepted and stream.calls==1
        elif phase in ('progress','slow-progress'):
            await job
            picture = await asyncio.wait_for(stream.recv(),1)
            assert is_idr(bytes(picture)) and stream.generation==stream.accepted==stream.calls==1
            assert stream.timings['codec']<stream.timings['native']<stream.timings['ready']
            assert stream.timings['ready']>=(9000 if phase=='slow-progress' else 5000)
            assert not stream.restarts and not faults
        else:
            await job
            picture = await asyncio.wait_for(stream.recv(),1)
            assert is_idr(bytes(picture))
            assert stream.generation==stream.accepted==2 and stream.calls==2
            expected = 'target' if phase in ('fault','empty') else phase
            assert stream.restarts==1 and not faults and stream.last_stall==expected, (stream.last_stall,faults)
        print(phase, "revoked" if revoke else "retained" if phase.endswith("progress") else "recovered",stream.calls,
              round((time.monotonic()-before)*1000),"ms",flush=True)
    finally:
        stream.stop()
        await stream.shutdown
        assert not stream.active and not stream.pending


async def main():
    await check('capture',True)
    for phase in ('progress','slow-progress','capture','ready','spawn','empty','fault'):
        await asyncio.wait_for(check(phase),16)


if __name__=="__main__":
    if os.environ.get('PRO_IN_DELAY'):
        delayed()
    else:
        asyncio.run(main())
