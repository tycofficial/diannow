"""Send delayed, batched H264 pictures through the normal packetizer and two decoders."""
import asyncio
from collections import deque
from fractions import Fraction
from types import SimpleNamespace

import av
from aiortc.codecs.h264 import h264_depayload
from rtc_agent import FastH264Encoder
from shared_video import SharedVideoProfiles, install_shared_catchup


clock = Fraction(1, 90000)
width, height = 320, 180


class Replay:
    name = 'h264_amf'
    pix_fmt = 'bgra'
    bit_rate = 8000000
    time_base = clock

    def __init__(self, batches):
        self.batches = iter(batches)

    def encode(self, frame):
        return next(self.batches)


def raw(index):
    frame = av.VideoFrame(width, height, 'bgra')
    for plane in frame.planes:
        plane.update(bytes([index * 9 % 256]) * plane.buffer_size)
    frame.time_base, frame.pts = clock, index * 1500
    frame.opaque = {'fps':60, 'fixedProfile':True, 'capturedAt':20 + index / 60}
    return frame


def packets(keyframes=()):
    encoder = av.CodecContext.create('libx264', 'w')
    encoder.width, encoder.height = width, height
    encoder.pix_fmt, encoder.time_base = 'yuv420p', clock
    encoder.options = {'preset':'ultrafast', 'tune':'zerolatency', 'x264-params':'bframes=0:scenecut=0'}
    encoder.open()
    result = []
    for i in range(8):
        frame = raw(i).reformat(format='yuv420p')
        if i in keyframes:
            frame.pict_type = av.video.frame.PictureType.I
        result.extend(encoder.encode(frame))
    return result


def inject(encoder, batches):
    encoder.codec = Replay(batches)
    encoder.applied_profile = (width, height, 60, True)
    encoder.codec_generations = 1


class Receiver:
    def __init__(self, fallback=None):
        self.encoder = FastH264Encoder()
        self.decoder = av.CodecContext.create('h264', 'r')
        self.decoder.thread_count = 1
        self.stamps = []
        streaming = asyncio.Event()
        streaming.set()
        track = SimpleNamespace(width=width, height=height, fps=60, fixed_profile=True, streaming=streaming,
                                sent=0, frame_samples=deque(), frame_source=SimpleNamespace(clock=lambda:0))
        async def no_raw_capture(codec):
            raise AssertionError('Queued pictures must send without another raw capture.')
        self.sender = SimpleNamespace(track=track, _enabled=True, _RTCRtpSender__force_keyframe=False,
                                      _RTCRtpSender__encoder=self.encoder, _next_encoded_frame=fallback or no_raw_capture)
        install_shared_catchup(self.sender)

    def receive(self, payloads, stamp):
        if not payloads:
            return
        pkt = av.Packet(b''.join(h264_depayload(payload) for payload in payloads))
        pkt.pts, pkt.time_base = stamp, clock
        images = self.decoder.decode(pkt)
        assert len(images) == 1 and not images[0].is_corrupt
        self.stamps.append(images[0].pts)

    async def drain(self):
        group = getattr(self.encoder, 'shared_stream', None)
        while self.encoder.ready_pictures or (group and self.encoder.shared_serial < group.serial):
            picture = await self.sender._next_encoded_frame(None)
            self.receive(picture.payloads, picture.timestamp)


async def check(batches, expected=None):
    if expected is None:
        expected = [round(p.pts * p.time_base * 90000) for batch in batches for p in batch]
    assert len(expected) > sum(bool(batch) for batch in batches)
    pool = SharedVideoProfiles()
    group = pool.join((width,height,60,False,'bgra'), FastH264Encoder)
    inject(group.encoder, batches)
    single, lead, follower = [Receiver() for _ in range(3)]
    inject(single.encoder, batches)
    for i in range(len(batches)):
        frame = raw(i)
        single.receive(*single.encoder.encode(frame))
        await single.drain()
        frame.opaque = dict(frame.opaque, sharedVideo=pool)
        for peer in (lead, follower):
            peer.receive(*peer.encoder.encode(frame))
            await peer.drain()
    assert single.stamps == lead.stamps == follower.stamps == expected, (single.stamps, lead.stamps, follower.stamps, expected)
    assert group.requests == len(batches)
    print(dict(submissions=len(batches), oldMarkerCount=sum(bool(x) for x in batches),
               repairedDecodedPerPeer=len(expected), uniqueTimestamps=len(set(expected)), sharedEncoders=1))


async def check_recovery():
    p = packets(keyframes=(2, 4))
    assert p[2].is_keyframe and p[4].is_keyframe and not p[1].is_keyframe
    batches = [[], [], p[:2], p[2:3], p[3:4], p[4:6]]
    async def fresh_capture(codec):
        return 'needs-raw-input'
    peer = Receiver(fresh_capture)
    inject(peer.encoder, batches)
    for i in range(3):
        peer.receive(*peer.encoder.encode(raw(i)))
    assert peer.stamps == [0] and peer.encoder.ready_pictures
    peer.sender._RTCRtpSender__force_keyframe = True
    assert await peer.sender._next_encoded_frame(None) == 'needs-raw-input'
    peer.sender._RTCRtpSender__force_keyframe = False
    peer.receive(*peer.encoder.encode(raw(3), True))
    peer.receive(*peer.encoder.encode(raw(4)))
    assert peer.stamps == [0], 'Older delayed IDR and following dependent P must be suppressed.'
    peer.receive(*peer.encoder.encode(raw(5)))
    await peer.drain()
    assert peer.stamps == [0, 6000, 7500]
    print(dict(recoveryIgnoredQueuedP=True, recoveryIgnoredOlderIDR=True, resumedAtNewIDR=True))


if __name__ == '__main__':
    p = packets()
    batches = [[],p[0:1],p[1:3],[],p[3:5],p[5:6],[],p[6:8]]
    asyncio.run(check(batches))
    for i in (0, 1, 3, 5, 7):
        p[i].pts = None
    asyncio.run(check(batches, list(range(0, 8 * 1500, 1500))))
    asyncio.run(check_recovery())
