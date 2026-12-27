"""An old prepared frame is replaced without inflating delivered FPS."""
import asyncio,time
from types import SimpleNamespace
import av
from rtc_agent import DesktopTrack

async def check_slow_capture(mismatch=False):
    track=DesktopTrack(None,64,48,60,frame_source=SimpleNamespace())
    reads=[]
    def convert():
        # Model a slow conversion without blocking the real capture worker.
        frame=av.VideoFrame(32 if mismatch and not reads else 64,48,'yuv420p')
        now=time.perf_counter()
        frame.opaque={'capturedAt':now-.15,'preparedAt':now}
        reads.append(frame)
        return frame
    track.read_frame=convert
    track.control_priority_until=time.perf_counter()+30
    try:
        actual=await track.recv()
        assert actual.width==64 and actual.height==48
        assert len(reads)==(2 if mismatch else 1), 'Do not capture twice just because conversion was slow'
        assert actual is reads[-1] and track.sent==1
    finally:
        track.stop()

async def main():
    await check_slow_capture()
    await check_slow_capture(mismatch=True)
    track=DesktopTrack(None,64,48,60,frame_source=SimpleNamespace())
    old=av.VideoFrame(64,48,'yuv420p');old.opaque={'preparedAt':time.perf_counter()-1}
    pending=asyncio.get_running_loop().create_future();pending.set_result(old);track.prefetch=pending
    def fresh():
        frame=av.VideoFrame(64,48,'yuv420p');frame.opaque={'preparedAt':time.perf_counter()};return frame
    track.read_frame=fresh
    try:
        actual=await track.recv();assert actual is not old and track.sent==1
        assert time.perf_counter()-actual.opaque['preparedAt']<.05
    finally:track.stop()
    print('Verified stale prefetch replacement and actual delivery FPS accounting. No desktop capture or network.')
asyncio.run(main())
