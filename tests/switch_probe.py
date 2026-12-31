"""Exercise warm hand-offs with a disposable process and generated video.
No monitors, cameras or user input. The replacement encodes a real video frame.
"""
import asyncio
import json
import os
import sys
import time

from engine.link import payload


def jam():
    """One established ticket, then only part of the next selection completes."""
    fault = os.environ["PRO_SWITCH_TEST_STAGE"]
    def write(kind,ticket,content):
        sys.stdout.buffer.write(payload(kind,ticket,content,1,round(time.perf_counter()*90000)))
        sys.stdout.buffer.flush()
    write(b'S',0,b'ready')
    for line in sys.stdin.buffer:
        msg = json.loads(line)
        if msg.get("op")!="select":
            continue
        ticket = msg["ticket"]
        if ticket == 1:
            # Only the control path inspects this marker. Never send it to a decoder.
            write(b'V',ticket,b'\0\0\0\1\x65start')
            continue
        for phase in ("dispatch","prepare","target","capture"):
            if phase!="dispatch":
                write(b'S',ticket,phase.encode())
            if phase==fault:
                time.sleep(16)
                return
        if fault=="exit":
            return
        if fault=="closed":
            write(b'X',ticket,dict(cause="OSError"))
            time.sleep(16)
            return
        if fault=="empty":
            write(b'E',ticket,dict(error="test source unavailable",retry=True))
            write(b'V',1,b'\0\0\0\1\x65still')
        elif fault=="invalid":
            write(b'E',ticket,dict(error="test source rejected",retry=False))


async def exercise(fault, revoke=False):
    from engine.frames import Profile
    from engine.layout import Target
    from engine.stream import Stream,is_idr

    class Probe(Stream):
        count = 0
        async def _spawn(self):
            self.count += 1
            self.worker_module = 'tests.switch_probe' if self.count==1 else 'tests.feed'
            await super()._spawn()

    os.environ['PRO_SWITCH_TEST_CHILD']='1'
    os.environ['PRO_SWITCH_TEST_STAGE']=fault
    os.environ['PRO_GENERATED_SIZE']='384x216'
    faults = []
    allowed = True
    stream = Probe(lambda:allowed,faults.append)
    settings = Profile('480',30)
    try:
        await stream.select(Target('desktop'),settings)
        await asyncio.wait_for(stream.recv(),1)
        start=time.monotonic()
        job = asyncio.create_task(stream.select(Target('window'),settings))
        if revoke:
            for _ in range(80):
                if stream.phase==fault:
                    break
                await asyncio.sleep(.01)
            assert stream.phase==fault
            allowed=False
            stream.invalidate()
        try:
            await job
        except PermissionError:
            assert revoke and stream.count==1 and not stream.accepted
            result='revoked'
        except RuntimeError:
            if fault not in ('invalid','empty'):
                print('failed',fault,round(1000*(time.monotonic()-start)),stream.last_stall,flush=True)
                raise
            assert stream.accepted==1 and stream.active and stream.count==1
            if fault=='empty':
                assert bytes(await asyncio.wait_for(stream.recv(),1)).endswith(b'still')
            result='kept previous'
        else:
            assert not revoke and fault not in ('invalid','empty')
            packet = await asyncio.wait_for(stream.recv(),1.5)
            assert is_idr(bytes(packet)) and stream.data.get('mode')=='window'
            assert stream.accepted==3 and stream.count==2 and stream.restarts==1
            result='recovered'
        assert not stream.pending
        elapsed=round(1000*(time.monotonic()-start))
        print(fault,result,elapsed,'ms',stream.last_stall,flush=True)
        assert elapsed<10000
    finally:
        stream.stop()
        await stream.shutdown
        assert not stream.active and not stream.pending


async def run():
    for kind in (sys.argv[1:] or ('capture','prepare','exit','closed','target','dispatch','empty','invalid','revoke')):
        await asyncio.wait_for(exercise('capture' if kind=='revoke' else kind,kind=='revoke'),17)


if __name__=='__main__':
    if os.environ.get('PRO_SWITCH_TEST_CHILD'):
        jam()
    else:
        asyncio.run(run())
