"""Decode two fixed-profile desktop streams, then stall one consumer."""
import fractions
import json
import time
import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier,Event
from collections import deque
from types import SimpleNamespace

import av
import numpy as np
from aiortc.codecs.h264 import h264_depayload
from rtc_agent import FastH264Encoder
from shared_video import SharedVideoProfiles,ProfileStream,install_shared_catchup


pool = SharedVideoProfiles()
clock = fractions.Fraction(1, 90000)


class Viewer:
    def __init__(self, offset=0):
        self.encoder = FastH264Encoder()
        self.decoder = av.CodecContext.create('h264', 'r')
        self.decoder.thread_count = 1
        self.offset = offset
        self.last_pts = -1
        self.decoded = 0
        self.idrs = 0
        self.background = None
        self.max_background_mean_delta = 0
        self.max_background_luma_delta = 0
        self.background_flashes = 0

    def receive(self, index, barrier=None, *, relay=False, recover=False):
        # Synthetic moving window over a patterned background.
        pixels = np.zeros((180,320,4), dtype=np.uint8)
        pixels[:,:,1] = np.arange(320,dtype=np.uint16) % 251
        x = index * 4 % 240
        pixels[55:125,x:x+80,:3] = 225
        frame = av.VideoFrame.from_ndarray(pixels, format='bgra')
        frame.time_base=clock
        frame.pts=(index-self.offset)*1500
        frame.opaque={'fps':60,'fixedProfile':True,'sharedVideo':pool,'capturedAt':1000+index/60,
                      'wifiRelayVideo':relay}
        if barrier:barrier.wait(8)
        payloads, pts = self.encoder.encode(frame,recover)
        if not payloads:return None
        assert pts>self.last_pts and pts<=(index-self.offset)*1500+1,(pts,self.last_pts,index)
        self.last_pts=pts
        packet=av.Packet(b''.join(h264_depayload(p) for p in payloads))
        frames=self.decoder.decode(packet)
        assert len(frames)==1 and not frames[0].is_corrupt
        decoded=frames[0]
        self.idrs+=int(decoded.key_frame)
        plane=decoded.planes[0]
        luma=np.frombuffer(plane,dtype=np.uint8).reshape(-1,plane.line_size)
        # This textured strip is outside the swept rectangle in every frame.
        background=luma[12:42,16:304].astype(np.int16)
        if self.background is not None:
            change=np.abs(background-self.background)
            self.max_background_mean_delta=max(self.max_background_mean_delta,float(change.mean()))
            self.max_background_luma_delta=max(self.max_background_luma_delta,int(change.max()))
            self.background_flashes+=int((change>=16).mean()>.1)
        self.background=background
        self.decoded+=1
        return payloads


async def verify_catchup_while_encoding():
    group=ProfileStream(60,SimpleNamespace(last_encoded_idr=False))
    group.serial=2
    group.frames.append((2,(b'previous',),False,2))
    group.start=1
    group.last_capture=2
    active=asyncio.Event();active.set()
    track=SimpleNamespace(fixed_profile=True,width=320,height=180,fps=60,streaming=active,
                          sent=0,frame_samples=deque(),frame_source=SimpleNamespace(clock=time.monotonic))
    enc=FastH264Encoder()
    enc.shared_stream=group;enc.shared_key=(320,180,60,False,'bgra')
    enc.shared_serial=1;enc.shared_pts=0;enc.shared_origin=1;enc.wait_shared_idr=False
    async def blocked_path(codec):
        raise AssertionError('A cached access unit must not wait for capture or the hardware codec')
    sender=SimpleNamespace(track=track,_enabled=True,_RTCRtpSender__encoder=enc,
                           _RTCRtpSender__force_keyframe=False,_next_encoded_frame=blocked_path)
    install_shared_catchup(sender)
    entered,release=Event(),Event()
    def encode(codec,frame,force):
        entered.set();assert release.wait(4)
        return (b'next',),0
    with ThreadPoolExecutor(1) as worker:
        future=worker.submit(group.read,2,SimpleNamespace(pts=100,time_base=clock),3,False,encode)
        try:
            assert entered.wait(4)
            frame=await sender._next_encoded_frame(None)
            assert frame.payloads==(b'previous',) and frame.timestamp==90000
            assert track.sent==1 and enc.shared_serial==2 and not future.done()
        finally:release.set()
        assert future.result()[1]==(b'next',)


def main():
    asyncio.run(verify_catchup_while_encoding())
    first, second = Viewer(), Viewer(18)
    for index in range(18):
        first.receive(index)
        time.sleep(1/60)
    assert first.decoded>=12,first.decoded
    with ThreadPoolExecutor(max_workers=2) as workers:
        for index in range(18,70):
            barrier=Barrier(2)
            a,b=[workers.submit(v.receive,index,barrier) for v in (first,second)]
            original,copy=a.result(),b.result()
            # Either peer can win the read for the joining frame; if the
            # first peer already encoded it, the new peer starts next tick.
            if copy:assert copy is original
            time.sleep(1/60)
    shared=first.encoder.shared_stream
    assert shared is second.encoder.shared_stream
    assert 34<=shared.reused<=52 and shared.requests==70 and shared.encoder.codec_generations==1
    assert second.decoded>=34
    before=shared.requests
    pre_stall=first.decoded
    idrs_before=first.idrs
    for index in range(70,110):
        first.receive(index)
        time.sleep(1/60)
    assert first.decoded>=pre_stall+35
    before_resume=second.decoded
    for index in range(110,125):
        first.receive(index)
        second.receive(index)
        time.sleep(1/60)
    assert second.encoder.shared_stream is shared and second.decoded>before_resume
    assert shared.requests==before+55
    assert first.idrs-idrs_before<=1 and shared.encoder.codec_generations==1
    assert not first.background_flashes and not second.background_flashes
    assert first.decoder.decode(None)==[]
    other=Viewer(84)
    for index in range(84,89):
        other.receive(index,relay=True)
        time.sleep(1/60)
    assert other.decoded
    assert other.encoder.shared_stream is not shared
    assert first.encoder.target_bitrate!=other.encoder.target_bitrate
    print(json.dumps({'sharedHardwareCodec':shared.encoder.codec.name,'encodedForFirst70Ticks':70,
                      'sharedPayloadDeliveries':shared.reused,'firstDecoded':first.decoded,
                      'secondDecoded':second.decoded,'slowPeerRejoinedSameEncoder':True,'relayIndependent':True,
                      'cacheReadWhileEncoderBusy':True,
                      'extraHealthyIDRsOnStall':first.idrs-idrs_before,
                      'backgroundFlashes':first.background_flashes+second.background_flashes,
                      'maxBackgroundMeanLumaChange':round(max(first.max_background_mean_delta,second.max_background_mean_delta),3),
                      'maxBackgroundPixelLumaChange':max(first.max_background_luma_delta,second.max_background_luma_delta)}))


if __name__=='__main__':main()
