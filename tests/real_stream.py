"""Local smoke check. Discard packets, never store screen contents."""
import asyncio
import time

from engine.layout import Layout
from engine.stream import Stream,Profile
from engine.guard import Guard
from engine.windows import enable_dpi


async def test(guard):
    s = Stream(lambda:guard.mode=="control",lambda kind:print("fault",kind))
    try:
        assert not s.active
        t = time.monotonic()
        view = Layout().desktop("test")
        await s.select(view,Profile())
        print("first",time.monotonic()-t,flush=True)
        for j in range(3):
            t = time.monotonic()
            while time.monotonic()-t<1.2:
                await asyncio.wait_for(s.recv(),2)
            print(s.metrics(),flush=True)
        await s.pause()
        assert not s.active
    finally:
        s.stop()
        await s.shutdown


if __name__=="__main__":
    enable_dpi()
    g = Guard(lambda:False,lambda m:None)
    g.start()
    try:
        g.ready.wait(2)
        asyncio.run(test(g))
    finally:
        g.stop()
