"""Host overload regressions. Synthetic camera and software H.264, no real desktop or network."""
import asyncio
from collections import deque
from fractions import Fraction
from threading import Event, get_ident
from types import SimpleNamespace
import time
from unittest.mock import patch

import av
import numpy as np
from aiortc.codecs.h264 import h264_depayload
from rtc_agent import DesktopAgent, DesktopSession, DesktopTrack, FastH264Encoder, SharedFrameSource
from shared_video import SharedVideoProfiles


async def capture_does_not_block_ice():
    """Both of the real camera properties can block behind a DXGI transition."""
    loop_thread=get_ident()
    release,entered=Event(),Event()

    class Camera:
        @property
        def is_capturing(self):
            assert get_ident()!=loop_thread, 'Camera lock was queried on the ICE loop'
            return True
        @property
        def diagnostics(self):
            assert get_ident()!=loop_thread, 'Diagnostic lock was queried on the ICE loop'
            return {'generation':1}
        def get_latest_frame(self):
            entered.set()
            assert release.wait(2)
            time.sleep(.003)
            return np.zeros((48,64,4),dtype=np.uint8)

    camera=Camera()
    source=SharedFrameSource(camera,hardware=True)
    track=DesktopTrack(camera,64,48,60,frame_source=source)
    session=DesktopSession.__new__(DesktopSession)
    session.owner=SimpleNamespace(camera=camera,frame_source=source)
    session.track=track
    pending=asyncio.create_task(track.recv())
    try:
        assert await asyncio.to_thread(entered.wait,1)
        for _ in range(10):
            await asyncio.sleep(.005)
            assert session.video_diagnostics()['capture']['generation']==1
        assert not pending.done() and track.sent==0
        release.set()
        assert (await asyncio.wait_for(pending,1)).width==64
        assert track.sent==1 and track.readyState=='live'
    finally:
        release.set()
        track.stop()
        source.close()
        await asyncio.gather(pending,return_exceptions=True)


async def retry_start():
    class Camera:
        is_capturing=False
        attempts=0
        def start(self,**_):
            self.attempts+=1
            self.is_capturing=True  # RecoveringCamera reflects request, not successful start
            if self.attempts==1:raise MemoryError('simulated desktop allocation failure')

    owner=DesktopAgent.__new__(DesktopAgent)
    owner.closed=False
    owner.camera=Camera()
    owner.capture_rate=owner.refresh=60  # previous successful desktop
    owner.capture_ready_rate=0
    owner.capture_job=owner.capture_idle_timer=None
    owner.frame_source=SimpleNamespace(refresh=60)
    active=DesktopSession.__new__(DesktopSession)
    active.closed=False
    active.owner=owner
    active.video_enabled=True
    peer=active.pc=SimpleNamespace(connectionState='connected')
    active.track=DesktopTrack(owner.camera,64,48,60,frame_source=owner.frame_source)
    owner.sessions=[active]
    try:
        try:await owner.update_capture_demand()
        except MemoryError:pass
        else:raise AssertionError('Expected initial failure')
        assert not active.track.streaming.is_set() and not owner.capture_ready_rate
        active.video_enabled=False
        active.retry_capture_start()
        assert owner.capture_job is None
        active.video_enabled=True
        active.retry_capture_start()
        job=owner.capture_job
        active.retry_capture_start()
        assert owner.capture_job is job
        await job
        assert owner.camera.attempts==2 and owner.capture_ready_rate==60
        assert active.track.streaming.is_set() and active.pc is peer
    finally:
        active.track.stop()


async def bounded_pause():
    active=DesktopSession.__new__(DesktopSession)
    active.closed=False
    active.loop_delays=deque(maxlen=60)
    active.pc=SimpleNamespace(connectionState='connected')
    active.track=DesktopTrack(None,64,48,60,frame_source=SimpleNamespace())
    sender=active.video_sender=SimpleNamespace(_RTCRtpSender__packet_count=321)
    try:
        t=time.perf_counter()
        assert active.media_failure(t-8.2) is None
        active.record_loop_delay(t,.51)
        assert active.loop_peak_ms()==510
        assert active.media_failure(t) is None
        assert active.media_progress==(321,t-8.2)
        active.record_loop_delay(t+1,.52)
        assert active.media_failure(t+1.26)=='video-sender-stalled', 'Repeated pauses must not keep a dead sender alive'
        sender._RTCRtpSender__packet_count+=1
        assert active.media_failure(t+1.27) is None
        pending=asyncio.get_running_loop().create_future()
        active.track.frame_timeout=.02
        asyncio.get_running_loop().call_later(.09,pending.set_result,'one-worker')
        assert await active.track._prepared_frame(pending)=='one-worker'
        assert active.track.sent==0
        active.record_loop_delay(t+1.28,.4)
        sender._RTCRtpSender__rtp_task=SimpleNamespace(done=lambda:True)
        assert active.media_failure(t+1.29)=='video-sender-ended'
    finally:active.track.stop()


def new_frame(index,pool):
    frame=av.VideoFrame(128,72,'yuv420p')
    for plane in frame.planes:plane.update(bytes([80+index])*plane.buffer_size)
    frame.pts=index*1500
    frame.time_base=Fraction(1,90000)
    frame.opaque={'fps':60,'fixedProfile':pool is not None,'capturedAt':500+index/60,'sharedVideo':pool}
    return frame


def memory_recovery(pool):
    encoder=FastH264Encoder()
    assert encoder.encode(new_frame(0,pool))[0]
    producer=encoder.shared_stream.encoder if pool else encoder
    with patch.object(producer,'_submit_picture',side_effect=MemoryError('synthetic ENOMEM')):
        assert not encoder.encode(new_frame(1,pool))[0]
        assert not encoder.encode(new_frame(2,pool))[0]
        assert producer.memory_retries==1 and not producer.ready_pictures
    producer.memory_retry_at=time.monotonic()-1
    payloads,_=encoder.encode(new_frame(3,pool))
    decoder=av.CodecContext.create('h264','r')
    decoder.thread_count=1
    pictures=decoder.decode(av.Packet(b''.join(h264_depayload(packet) for packet in payloads)))
    assert len(pictures)==1 and pictures[0].key_frame and not pictures[0].is_corrupt
    assert producer.memory_retry_at==0


def first_shared_frame():
    pool=SharedVideoProfiles()
    viewer=FastH264Encoder()
    with patch.object(FastH264Encoder,'_submit_picture',side_effect=MemoryError('synthetic startup failure')):
        assert not viewer.encode(new_frame(0,pool))[0]
    producer=viewer.shared_stream.encoder
    assert producer.memory_retries==1
    producer.memory_retry_at=time.monotonic()-1
    assert viewer.encode(new_frame(1,pool))[0] and producer.last_encoded_idr


async def main():
    await capture_does_not_block_ice()
    await retry_start()
    await bounded_pause()
    memory_recovery(None)
    memory_recovery(SharedVideoProfiles())
    first_shared_frame()
    print('Passed nonblocking ICE during stalled capture, same-peer retry, bounded scheduling grace, private and shared H.264 decoder restart.')


if __name__=='__main__':
    asyncio.run(main())
