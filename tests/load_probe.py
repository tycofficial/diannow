"""Back up a real encoded stream on purpose, without accessing a display."""
import asyncio
import os
import time

from engine.frames import Profile
from engine.layout import Target
from engine.stream import Stream, is_idr

async def main():
    os.environ["PRO_GENERATED_SIZE"] = "1060x600"
    errors = []
    flow = Stream(lambda:True,errors.append)
    flow.worker_module = "tests.feed"
    stamp = None
    async def packet():
        nonlocal stamp
        p = await asyncio.wait_for(flow.recv(),4)
        assert stamp is None or p.pts>stamp
        stamp = p.pts
        return p
    async def drain(seconds):
        end = time.monotonic()+seconds
        count = 0
        while time.monotonic()<end:
            await packet()
            count+=1
        return count
    try:
        await flow.select(Target("window"),Profile("1080",60))
        assert is_idr(bytes(await packet()))
        proc = flow.process
        await drain(1.5)
        initial = flow.metrics()
        print("start",initial.get("frameWidth"),initial.get("frameHeight"),initial.get('deliveryFps'),flush=True)
        for _ in range(3):
            # Once all four slots fill, the RTP sender must discard the
            # dependency chain and consume only a new independent picture.
            await asyncio.sleep(.56)
            await drain(1.05)
        await drain(1)
        busy = flow.metrics()
        print('pressure',busy.get('frameWidth'),busy.get('frameHeight'),busy.get('deliveryFps'),
              busy.get('localWarnings'),busy.get('queueDrops'),busy.get('adaptive'),flush=True)
        assert busy['localWarnings']>=2 and busy['queueDrops'] and busy['localLimit']
        assert busy['frameWidth']<initial['frameWidth'] and busy['deliveryFps']<20
        assert busy['adaptive']=='编码负载'
        for seq in range(1,21):
            delivered = await drain(1)
            flow.feedback(dict(seq=seq,age=20,received=delivered,latency=7,loss=0),9)
            s = flow.metrics()
            if (not s['localLimit'] and s['frameWidth']==initial['frameWidth']
                    and s['deliveryFps']>20):
                break
        print('restored',s['frameWidth'],s['frameHeight'],s['deliveryFps'],s['workerRestarts'],seq,flush=True)
        assert not errors and flow.process is proc and flow.generation==1 and flow.restarts==0
        assert s['frameWidth']==initial['frameWidth'] and not s['localLimit']
        assert s['deliveryFps']>20
    finally:
        flow.stop()
        await flow.shutdown
    assert not flow.active


if __name__=='__main__':
    asyncio.run(main())
