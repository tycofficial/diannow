"""Offline verification for single-window 2K/4K encode, backlog, resize and IDR flow."""
import asyncio
import fractions
import json
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import av
import numpy as np
from aiortc.codecs.h264 import h264_depayload

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'paired-wifi'))

from encoded_pipeline import install_encoded_pipeline
from media_encoder import install_media_encoder
from rtc_agent import FastH264Encoder
from shared_video import install_shared_catchup
import window_viewport as viewport


def _nal(kind, payload=b'\x00\x01\x02\x03'):
    return bytes([0x60 | kind if kind in (5, 7, 8) else 0x40 | kind]) + payload


def _annexb(*units):
    return b''.join(b'\x00\x00\x00\x01' + unit for unit in units)


class FakePacket:
    def __init__(self, data, pts, *, is_keyframe=False):
        self._data = data
        self.pts = pts
        self.time_base = fractions.Fraction(1, 90000)
        self.is_keyframe = is_keyframe

    def __bytes__(self):
        return self._data


class FakeCodec:
    def __init__(self, name, width, height, encode_fn):
        self.name = name
        self.width = width
        self.height = height
        self.pix_fmt = 'bgra'
        self.bit_rate = 0
        self.framerate = fractions.Fraction(120)
        self.time_base = fractions.Fraction(1, 90000)
        self.gop_size = 3600
        self.max_b_frames = 0
        self.options = {}
        self.thread_count = 4
        self.closed = False
        self.opened = False
        self._encode_fn = encode_fn

    def open(self):
        self.opened = True

    def close(self):
        self.closed = True

    def encode(self, frame):
        return self._encode_fn(self, frame)


def _bgra_frame(width, height, pts, *, window=True, fps=120, refresh=False, fresh=True, relayed=False, camera=False, fill=16):
    arr = np.full((height, width, 4), fill, dtype=np.uint8)
    frame = av.VideoFrame.from_ndarray(arr, format='bgra')
    frame.pts = pts
    frame.time_base = fractions.Fraction(1, 90000)
    frame.opaque = {
        'fps': fps,
        'capturedAt': pts / 90000,
        'preparedAt': pts / 90000,
        'wifiRelayVideo': relayed,
        'windowVideo': window,
        'cameraVideo': camera,
        'windowRefresh': refresh,
        'windowFresh': fresh,
    }
    return frame


async def verify_direct_window_zero_queue_and_latest_priority():
    clock = SimpleNamespace(now=0.0)
    source = SimpleNamespace(
        latest=np.zeros((1440, 2022, 4), np.uint8),
        serial=1,
        captured=0.0,
        lock=threading.Lock(),
        placement=SimpleNamespace(target_fps=120, source_fps=120, quality='2k'),
        closed=False,
    )
    wf = viewport.NativeWindowFrames(relayed=False, clock=lambda: clock.now)
    wf.attach(source)

    track = SimpleNamespace(
        width=1920,
        height=1080,
        fps=60,
        fixed_profile=True,
        readyState='live',
        streaming=asyncio.Event(),
        window_frames=wf,
        wifi_relay_video=False,
        stop=lambda: None,
    )
    track.streaming.set()
    encoder = SimpleNamespace(applied_profile=(2022, 1440, 120, True), last_keyframe_seconds=0.0)
    seen = []

    class SenderDouble:
        def __init__(self):
            self.track = track
            self._enabled = True
            self._RTCRtpSender__encoder = encoder
            self._RTCRtpSender__force_keyframe = False

        def _send_keyframe(self):
            self._RTCRtpSender__force_keyframe = True

        async def _next_encoded_frame(self, codec):
            frame = await wf.next_frame(source)
            seen.append((source.serial, frame.width, frame.height, frame.opaque['fps'], frame.opaque['windowFresh']))
            return SimpleNamespace(payloads=[b'pkt'], timestamp=len(seen))

        async def stop(self):
            pass

    sender = SenderDouble()
    pipeline = install_encoded_pipeline(sender, clock=lambda: clock.now)
    try:
        await sender._next_encoded_frame(None)
        assert pipeline.pending is None, 'Direct single-window must not pre-arm a stale frame'
        # While the first frame is transmitted, WGC advances through 5 scroll frames.
        for s in range(2, 7):
            clock.now += 1 / 120
            source.serial = s
            source.captured = clock.now
            wf.wake()
        await sender._next_encoded_frame(None)
        assert seen[-1] == (6, 2022, 1440, 120, True), f'Expected latest 2K/120 fresh frame, got {seen[-1]}'
        assert pipeline.pending is None
        # Relayed window keeps overlap pre-arming.
        track.wifi_relay_video = True
        wf.relayed = True
        encoder.applied_profile = (2022, 1440, 120, False)
        source.serial = 7
        source.captured = clock.now = clock.now + 1 / 120
        await sender._next_encoded_frame(None)
        assert pipeline.pending is not None, 'Relayed window should still overlap encode with relay send'
        source.serial = 8
        source.captured = clock.now = clock.now + 1 / 120
        wf.wake()
        await asyncio.shield(pipeline.pending)
        # Desktop mode (window_frames.source is None) keeps overlap pre-arming.
        track.wifi_relay_video = False
        wf.attach(None)
        assert pipeline._should_prearm(), 'Desktop path must preserve pre-arming'
    finally:
        await sender.stop()


async def verify_large_direct_window_frame_overlaps_one_prepare_without_idr_stack():
    source = SimpleNamespace(latest=np.zeros((1440, 2022, 4), np.uint8), serial=1, captured=0.0,
                             lock=threading.Lock(), closed=False,
                             placement=SimpleNamespace(target_fps=120, source_fps=120, quality='2k'))
    wf = viewport.NativeWindowFrames(relayed=False)
    wf.attach(source)
    track = SimpleNamespace(width=1920, height=1080, fps=60, fixed_profile=True, readyState='live',
                            streaming=asyncio.Event(), window_frames=wf, wifi_relay_video=False,
                            stop=lambda: None)
    track.streaming.set()
    encoder = SimpleNamespace(applied_profile=(2022, 1440, 120, True), last_keyframe_seconds=0.0)
    size = [400 * 1024]
    calls = [0]

    class SenderDouble:
        def __init__(self):
            self.track = track
            self._enabled = True
            self._RTCRtpSender__encoder = encoder
            self._RTCRtpSender__force_keyframe = False
            self.keyframes = 0

        def _send_keyframe(self):
            self.keyframes += 1
            self._RTCRtpSender__force_keyframe = True

        async def _next_encoded_frame(self, codec):
            calls[0] += 1
            await asyncio.sleep(0)
            return SimpleNamespace(payloads=[b'x' * size[0]], timestamp=calls[0])

        async def stop(self):
            pass

    sender = SenderDouble()
    pipeline = install_encoded_pipeline(sender)
    try:
        await sender._next_encoded_frame(None)
        assert pipeline.pending is not None, 'Large IDR/frame must overlap one next-frame prepare'
        await sender._next_encoded_frame(None)
        assert pipeline.stats['maximumPreparing'] == 1 and pipeline.pending is not None
        size[0] = 1000
        await sender._next_encoded_frame(None)  # consumes the armed large-era task
        await sender._next_encoded_frame(None)
        assert pipeline.pending is None, 'Small frames return to strictly serial latest-first sends'
        assert pipeline.large_frame_bytes == 8 * 1024, 'Medium scroll frames (>=8KiB) must be able to overlap'
        # A medium scroll frame (well under the old 48KiB gate) overlaps exactly one prepare.
        size[0] = 16 * 1024
        await sender._next_encoded_frame(None)
        assert pipeline.pending is not None, 'Medium 16KiB frame must overlap one next-frame prepare'
        size[0] = 1000
        await sender._next_encoded_frame(None)  # consumes the armed medium-era task
        assert pipeline.pending is None and pipeline.stats['maximumPreparing'] == 1
        # Just below the threshold and tiny frames stay serial with nothing queued.
        size[0] = 8 * 1024 - 1
        await sender._next_encoded_frame(None)
        assert pipeline.pending is None, 'Frames below 8KiB must stay strictly serial'
        size[0] = 100
        await sender._next_encoded_frame(None)
        assert pipeline.pending is None, 'Tiny frames must never queue'
        # Profile change with an IDR already pending must not request another IDR.
        encoder.applied_profile = (3032, 2160, 120, True)
        sender._RTCRtpSender__force_keyframe = True
        await sender._next_encoded_frame(None)
        assert sender.keyframes == 0, 'Pending IDR must not be stacked'
        assert pipeline.stats['maximumPreparing'] == 1
    finally:
        await sender.stop()


async def verify_slow_encode_prioritizes_fresh_and_keeps_final_flush():
    clock = SimpleNamespace(now=0.0)
    source = SimpleNamespace(
        latest=np.zeros((1440, 2022, 4), np.uint8),
        serial=1,
        captured=0.0,
        lock=threading.Lock(),
        placement=SimpleNamespace(target_fps=120, source_fps=120, quality='2k'),
        closed=False,
    )
    wf = viewport.NativeWindowFrames(relayed=False, clock=lambda: clock.now)
    wf.attach(source)

    first = await wf.next_frame(source)
    assert first.opaque['windowFresh']
    # Simulate a 108ms slow encode completing before mark_delivered().
    clock.now = 0.108
    wf.mark_delivered()
    assert wf.last_sent == 0.108

    # Next capture arrives 2ms later -> delivered immediately as fresh.
    source.serial = 2
    source.captured = clock.now = 0.110
    second = await wf.next_frame(source)
    assert second.opaque['windowFresh'] and wf.flush_remaining == 2

    # Another 108ms slow encode completes at t=0.218.
    clock.now = 0.218
    wf.mark_delivered()

    # Scrolling stops: no duplicate fires immediately at t=0.218; it waits flush_step,
    # then emits the post-motion flush frames (never marked windowFresh=True).
    waited = []

    async def fake_wait_for(coro, timeout):
        coro.close()
        waited.append(timeout)
        clock.now += timeout
        raise TimeoutError

    with patch.object(asyncio, 'wait_for', fake_wait_for):
        flush1 = await wf.next_frame(source)
        assert not flush1.opaque['windowFresh'] and wf.flush_remaining == 1
        assert waited and waited[0] > 0.02, 'Duplicate must wait flush_step after encode delivery'
        flush2 = await wf.next_frame(source)
        assert not flush2.opaque['windowFresh'] and wf.flush_remaining == 0


async def verify_ready_pictures_drain_off_main_loop_and_preserve_h264_chain():
    main_thread = threading.current_thread()
    worker_threads = []
    enc = FastH264Encoder()
    sps, pps, idr, p1, p2, idr2, p3 = (
        _nal(7), _nal(8), _nal(5, b'idr1'), _nal(1, b'p1'), _nal(1, b'p2'), _nal(5, b'idr2'), _nal(1, b'p3')
    )

    batches = [
        [FakePacket(_annexb(sps, pps, idr), 0, is_keyframe=True), FakePacket(_annexb(p1), 750)],
        [FakePacket(_annexb(p2), 1500), FakePacket(_annexb(sps, pps, idr2), 2250, is_keyframe=True), FakePacket(_annexb(p3), 3000)],
    ]

    def fake_encode(codec, frame):
        worker_threads.append(threading.current_thread())
        return batches.pop(0) if batches else [FakePacket(_annexb(p3), frame.pts)]

    created = []

    def create_codec(name, mode):
        c = FakeCodec(name, 2022, 1440, fake_encode)
        created.append(c)
        return c

    source = SimpleNamespace(
        latest=np.zeros((1440, 2022, 4), np.uint8),
        serial=1,
        captured=0.0,
        lock=threading.Lock(),
        placement=SimpleNamespace(target_fps=120, source_fps=120, quality='2k'),
        closed=False,
    )
    wf = viewport.NativeWindowFrames(relayed=False)
    wf.attach(source)

    track = SimpleNamespace(
        width=1920,
        height=1080,
        fps=60,
        fixed_profile=True,
        readyState='live',
        streaming=asyncio.Event(),
        window_frames=wf,
        wifi_relay_video=False,
        stop=lambda: None,
    )
    track.streaming.set()
    recv_calls = 0

    class SenderWithWorker:
        def __init__(self):
            self.kind = 'video'
            self.track = track
            self._enabled = True
            self._RTCRtpSender__loop = asyncio.get_running_loop()
            self._RTCRtpSender__encoder = enc
            self._RTCRtpSender__force_keyframe = False

        def _send_keyframe(self):
            self._RTCRtpSender__force_keyframe = True

        async def _next_encoded_frame(self, codec):
            nonlocal recv_calls
            recv_calls += 1
            frame = _bgra_frame(2022, 1440, (recv_calls - 1) * 750, window=True, fps=120)
            payloads, ts = await self._RTCRtpSender__loop.run_in_executor(None, enc.encode, frame, self._RTCRtpSender__force_keyframe)
            self._RTCRtpSender__force_keyframe = False
            return SimpleNamespace(payloads=payloads, timestamp=ts)

        async def stop(self):
            pass

    sender = SenderWithWorker()
    install_media_encoder(sender)
    install_shared_catchup(sender)
    pipeline = install_encoded_pipeline(sender)

    original_drain = enc.drain_ready_picture

    def traced_drain():
        worker_threads.append(threading.current_thread())
        return original_drain()

    enc.drain_ready_picture = traced_drain

    with patch.object(av.CodecContext, 'create', side_effect=create_codec):
        try:
            # First submit returns [IDR1, P1]: IDR1 returned immediately, P1 stays in ready_pictures.
            f1 = await sender._next_encoded_frame(None)
            assert f1.payloads and recv_calls == 1 and len(enc.ready_pictures) == 1
            # Second call drains P1 off the main loop WITHOUT calling track.recv() or submitting a raw frame!
            f2 = await sender._next_encoded_frame(None)
            assert f2.payloads and recv_calls == 1 and len(enc.ready_pictures) == 0
            assert pipeline.stats['drainedReady'] == 1
            # Third submit returns [P2, IDR2, P3]: prune_ready_pictures skips P2 straight to IDR2!
            f3 = await sender._next_encoded_frame(None)
            assert recv_calls == 2 and enc.pruned_pictures == 1 and enc.last_encoded_idr
            assert len(enc.ready_pictures) == 1
            # Fourth call drains P3 cleanly (IDR2 -> P3 chain intact).
            f4 = await sender._next_encoded_frame(None)
            assert f4.payloads and recv_calls == 2 and len(enc.ready_pictures) == 0
            assert all(t is not main_thread for t in worker_threads), 'Encode and drain must stay off main event loop'
        finally:
            await sender.stop()


async def verify_resize_2k_to_4k_and_idr_cooldown():
    # 1. NativeWindowFrames detects size change even when quality_changed was already consumed.
    clock = SimpleNamespace(now=0.0)
    source = SimpleNamespace(
        latest=np.zeros((1440, 2022, 4), np.uint8),
        serial=1,
        captured=0.0,
        lock=threading.Lock(),
        placement=SimpleNamespace(target_fps=120, source_fps=120, quality='2k'),
        closed=False,
    )
    wf = viewport.NativeWindowFrames(relayed=False, clock=lambda: clock.now)
    wf.attach(source)
    f_2k = await wf.next_frame(source)
    assert (f_2k.width, f_2k.height) == (2022, 1440) and wf.expected_profile() == (2022, 1440, 120, True)

    # Quality flips to 4k before window pixels resize; first frame consumes quality_changed.
    source.placement.quality = '4k'
    f_switch = await wf.next_frame(source)
    assert f_switch.opaque['windowRefresh']
    # Window finishes resizing to 3032x2160 -> size_changed still triggers windowRefresh!
    source.latest = np.zeros((2160, 3032, 4), np.uint8)
    source.serial = 2
    source.captured = clock.now = 0.05
    f_4k = await wf.next_frame(source)
    assert (f_4k.width, f_4k.height) == (3032, 2160)
    assert f_4k.opaque['windowRefresh'] and f_4k.opaque['windowFresh']
    assert wf.expected_profile() == (3032, 2160, 120, True)

    # 2. FastH264Encoder closes old codec on 2K->4K switch, recovers from missed IDR,
    #    and cools down repeated PLI storms while keeping deliberate refreshes immediate.
    enc = FastH264Encoder()
    sps, pps, idr, p = _nal(7), _nal(8), _nal(5, b'idr'), _nal(1, b'p')
    created = []
    miss_next_idr = [False]

    def fake_encode(codec, frame):
        want_i = frame.pict_type == av.video.frame.PictureType.I
        if want_i and miss_next_idr[0]:
            miss_next_idr[0] = False
            return [FakePacket(_annexb(p), frame.pts, is_keyframe=False)]
        if want_i:
            return [FakePacket(_annexb(sps, pps, idr), frame.pts, is_keyframe=True)]
        return [FakePacket(_annexb(p), frame.pts, is_keyframe=False)]

    def create_codec(name, mode):
        c = FakeCodec(name, 0, 0, fake_encode)
        created.append(c)
        return c

    with patch.object(av.CodecContext, 'create', side_effect=create_codec):
        payloads, _ = enc.encode(_bgra_frame(2022, 1440, 0, window=True, fps=120))
        assert payloads and enc.last_encoded_idr and len(created) == 1
        # Switch to 4K 3032x2160: old codec must be explicitly closed and new IDR emitted.
        payloads, _ = enc.encode(_bgra_frame(3032, 2160, 9000, window=True, fps=120, refresh=True))
        assert payloads and enc.last_encoded_idr and len(created) == 2 and created[0].closed
        # Simulate slow 108ms AMF encode + repeated RTCP PLI every 300ms: no IDR storm!
        enc.recent_encode_ms = 108.0
        idrs = 0
        for step in range(1, 5):
            # 0.3s, 0.6s, 0.9s, 1.2s after resize (all < 1.5s cooldown)
            payloads, _ = enc.encode(_bgra_frame(3032, 2160, 9000 + step * 27000, window=True, fps=120), force_keyframe=True)
            assert payloads
            idrs += int(enc.last_encoded_idr)
        assert idrs == 0, f'Repeated PLI during slow 4K encode caused IDR storm: {idrs}'
        # Deliberate windowRefresh still bypasses cooldown immediately.
        payloads, _ = enc.encode(_bgra_frame(3032, 2160, 9000 + 5 * 27000, window=True, fps=120, refresh=True))
        assert payloads and enc.last_encoded_idr
        # If hardware encoder misses one forced IDR, refresh gate retries immediately on next frame.
        miss_next_idr[0] = True
        empty, _ = enc.encode(_bgra_frame(3032, 2160, 9000 + 6 * 27000, window=True, fps=120, refresh=True))
        assert empty == [] and enc.single_refresh_from is not None
        recovered, _ = enc.encode(_bgra_frame(3032, 2160, 9000 + 6 * 27000 + 750, window=True, fps=120))
        assert recovered and enc.last_encoded_idr and enc.single_refresh_from is None
        # Desktop / camera keep original 0.25s minimum_idr_interval.
        enc.encode(_bgra_frame(640, 360, 9000 + 7 * 27000, window=False, camera=True, fps=30))
        assert enc.minimum_idr_interval == FastH264Encoder.minimum_idr_interval == 0.25


def verify_real_h264_decode_across_resize():
    # End-to-end libx264 encode + decode across resolution switch and rapid frames.
    enc = FastH264Encoder()
    enc.hardware_failed = True  # Deterministic offline CPU check without GPU dependency.
    dec = av.CodecContext.create('h264', 'r')
    dec.thread_count = 1
    decoded_sizes = []
    pts = 0
    for width, height, count in ((320, 224, 5), (480, 336, 5), (320, 224, 4)):
        for i in range(count):
            frame = _bgra_frame(width, height, pts, window=True, fps=120, refresh=(i == 0 and pts > 0), fill=(20 + i * 30) % 255)
            pts += 750
            payloads, _ = enc.encode(frame)
            assert payloads
            pkt = av.Packet(b''.join(h264_depayload(p) for p in payloads))
            out = dec.decode(pkt)
            assert len(out) == 1 and not out[0].is_corrupt
            decoded_sizes.append((out[0].width, out[0].height))
    assert decoded_sizes[:5] == [(320, 224)] * 5
    assert decoded_sizes[5:10] == [(480, 336)] * 5
    assert decoded_sizes[10:] == [(320, 224)] * 4


async def main():
    await verify_direct_window_zero_queue_and_latest_priority()
    await verify_large_direct_window_frame_overlaps_one_prepare_without_idr_stack()
    await verify_slow_encode_prioritizes_fresh_and_keeps_final_flush()
    await verify_ready_pictures_drain_off_main_loop_and_preserve_h264_chain()
    await verify_resize_2k_to_4k_and_idr_cooldown()
    verify_real_h264_decode_across_resize()
    print(json.dumps({
        'directWindowZeroQueue': True,
        'latestScrollPrioritized': True,
        'slowEncodeFlushPreserved': True,
        'readyPicturesDrainedOffMainLoop': True,
        'h264ReferenceChainIntact': True,
        'resize2k4kVerified': True,
        'pliIdrStormPrevented': True,
        'desktopAndCameraProtected': True,
        'offlineOnly': True,
    }))


if __name__ == '__main__':
    asyncio.run(main())
