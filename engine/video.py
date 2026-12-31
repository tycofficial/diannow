"""One media worker per active viewer. Only raw frames can be superseded."""
from __future__ import annotations

import asyncio
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from threading import Event

import av

from .avc import RandomAccess
from .frames import Latest, Pressure, Profile, Rate, SampleClock

BASE = Fraction(1, 90000)


class H264:
    """Bounded, no-lookahead AVC encoder. It is only touched by its owner thread."""
    def __init__(self, accelerated=True):
        self.hw = accelerated
        self.codec = None
        self.format = None
        self.pending = deque()
        self.mean = 0.
        self.key_at = -100.
        self.key_due = False
        self.rate = 0
        self.out_time = -1
        self.failures = 0
        self.cached = None
        self.scale_count = 0
        self.headers = RandomAccess()

    def reset(self):
        old, self.codec = self.codec, None
        self.headers = RandomAccess()
        self.pending.clear()
        self.cached = self.format = None
        if old is not None:
            try:
                old.close()
            except (AttributeError, av.FFmpegError):
                pass

    def _open(self, w, h, hz):
        self.reset()
        for name in (["h264_amf", "libx264"] if self.hw else ["libx264"]):
            try:
                ctx = av.CodecContext.create(name, "w")
                ctx.width, ctx.height = w, h
                ctx.time_base, ctx.framerate = BASE, Fraction(hz)
                ctx.gop_size, ctx.max_b_frames = hz * 8, 0
                # Text stays sharp on a direct route. Avoid filler on static pages.
                self.rate = int(min(30_000_000, max(1_200_000, w*h*(2.4+hz*.043))))
                ctx.bit_rate = self.rate
                if name == "h264_amf":
                    ctx.pix_fmt = "bgra"
                    ctx.options = dict(quality="speed", usage="ultralowlatency", profile="constrained_baseline",
                                       rc="cbr", forced_idr="1", async_depth="1", preanalysis="0",
                                       preencode="0", enforce_hrd="0", filler_data="0", vbaq="0",
                                       high_motion_quality_boost_enable="0", latency="true")
                else:
                    ctx.pix_fmt = "yuv420p"
                    ctx.thread_count = 2
                    ctx.options = dict(tune="zerolatency", preset="ultrafast", profile="baseline",
                                       **{"x264-params":"scenecut=0:rc-lookahead=0:sync-lookahead=0:bframes=0"})
                ctx.open()
                self.codec, self.format = ctx, (w,h,hz)
                self.key_at = -100.
                return
            except (ValueError, RuntimeError, av.FFmpegError):
                if name != "h264_amf":
                    raise
                self.hw = False
                self.failures += 1

    def encode(self, item, size, hz, pts, force=False):
        if self.format != (*size, hz):
            self._open(*size, hz)
        start = time.perf_counter()
        image = item.pixels
        ih, iw = image.shape[:2]
        w, h = size
        if (w,h) != (iw&~1, ih&~1):
            if self.cached is None or self.cached[0] is not item:
                import cv2
                scaled = cv2.resize(image, (w,h), interpolation=cv2.INTER_LINEAR)
                scaled.setflags(write=False)
                self.cached = (item,scaled)
                self.scale_count += 1
            image = self.cached[1]
        else:
            self.cached = None
        picture = av.VideoFrame.from_numpy_buffer(image[:h], format="bgra", width=w)
        if self.codec.pix_fmt != "bgra":
            picture = picture.reformat(format=self.codec.pix_fmt, threads=2)
        picture.pts, picture.time_base = pts, BASE
        self.key_due = self.key_due or force
        if self.key_at < 0 or (self.key_due and start - self.key_at >= .2):
            self.key_due = False
            picture.pict_type = av.video.frame.PictureType.I
            self.key_at = start
        try:
            packets = self.codec.encode(picture)
        except (av.FFmpegError, ValueError, RuntimeError):
            if not self.hw:
                raise
            self.failures += 1
            self.hw = False
            self.reset()
            return self.encode(item, size, hz, pts, True)
        cost = (time.perf_counter()-start)*1000
        self.mean = cost if not self.mean else .84*self.mean + .16*cost
        for p in packets:
            stamp = int(p.pts * (p.time_base or BASE)/BASE) if p.pts is not None else pts
            self.out_time = max(self.out_time+1, stamp)
            p.time_base, p.pts, p.dts = BASE, self.out_time, self.out_time
            self.pending.append(p)
        if len(self.pending)>8:
            # A broken delayed encoder is replaced at an independent picture.
            self.reset()
            self.hw = False
            self.failures += 1


class Video:
    kind = "video"

    def __init__(self, allowed, profile=None, *, accelerated=True):
        self.readyState = 'live'
        self.allowed = allowed
        self.output = profile or Profile()
        self.pressure = Pressure()
        self.clock = SampleClock()
        self.codec = H264(accelerated)
        self.codec_pool = ThreadPoolExecutor(1,thread_name_prefix="Diannow-AVC")
        self.source: Latest | None = None
        self.alive = asyncio.Event()
        self.reset = Event()
        self.refresh = Event()
        self.base = time.perf_counter()
        self.era = 0
        self.sent, self.changes = Rate(), Rate()
        self.last_source_age = 0.
        self.last_wait = 0.
        self.submitted = {}
        self.last_sent = self.base
        self.mode = "off"
        self.region = None
        self._jobs = set()
        self._disposed = False
        self._last_request = 0.
        self._encoded_epoch = -1

    def bind(self, sender):
        # aiortc's built-in keyframe flag only covers raw Frame tracks.
        # Here the application produces encoded Packets.
        sender._send_keyframe = self.request_key

    def request_key(self):
        now = time.perf_counter()
        if now-self._last_request > .055:
            self._last_request = now
            self._wake()

    def _wake(self):
        self.refresh.set()
        source = self.source
        if source:
            with source.ready:
                source.ready.notify_all()

    def switch(self, source, mode, region=None):
        previous = self.source
        self.era += 1
        self.source, self.mode, self.region = source, mode, region
        self.changes = Rate()
        self.reset.set()
        self.refresh.set()
        if previous is not None and previous is not source:
            previous.close()
        if source:
            source.limit_until = self.pressure.local_until
            self.alive.set()
        else:
            self.alive.clear()
            if not self._disposed:
                self.codec_pool.submit(self.codec.reset)

    def profile(self, config):
        # The bottleneck belongs to the connection, even if the viewer
        # changes window or retries a paused source during congestion.
        self.output = config
        if self.source:
            self.source.fps = config.hz
        self._wake()

    def _encode(self, src, era):
        # No encoded queue between calls. Drain packets in reference order.
        while src is self.source and self.era == era and not src.closed:
            if self.reset.is_set() or era != self._encoded_epoch:
                self.reset.clear()
                self.codec.reset()
                self.clock = SampleClock()
                self._encoded_epoch = era
                self.submitted.clear()
            if self.codec.pending:
                packet = self.codec.pending.popleft()
                captured = self.submitted.pop(packet.pts,None)
                self.last_source_age = (time.perf_counter()-captured)*1000 if captured is not None else None
                return packet
            config = self.output
            hz = min(config.hz,src.fps)
            if not self.allowed():
                return None
            key = self.refresh.is_set()
            if key:
                self.refresh.clear()
            before = time.perf_counter()
            earliest, latest = self.clock.bounds(before,hz,key,busy=before<self.pressure.local_until)
            if self.codec.key_due:
                latest = min(latest,max(earliest,self.codec.key_at+.201))
            frame = src.pick(-1 if key else self.clock.serial,earliest,latest,self.refresh)
            if frame is None or era != self.era or self.source is not src or not self.allowed():
                return None
            if config != self.output:
                self.refresh.set()
                continue
            if self.refresh.is_set():
                key = True
                self.refresh.clear()
            now = time.perf_counter()
            if self.clock.note(now,hz,frame.number):
                self.changes.add(now)
                self.last_wait = (now-frame.born)*1000
            size = config.fit(frame.pixels.shape[1],frame.pixels.shape[0],self.pressure.scale)
            # Follow the exact source associated with this PTS. A delayed
            # hardware encoder may be returning the *previous* picture.
            stamp = round((now-self.base)*90000)
            if len(self.submitted)>=16:
                self.submitted.pop(next(iter(self.submitted)))
            self.submitted[stamp] = frame.born
            previous_key = self.codec.key_at
            self.codec.encode(frame,size,hz,stamp,key)
            if self.codec.key_at!=previous_key or (not self.codec.pending and not self.sent.times):
                self.clock.flush = 2
        return None

    async def recv(self):
        loop = asyncio.get_running_loop()
        while self.readyState=="live":
            await self.alive.wait()
            if self._disposed or not self.allowed():
                raise asyncio.CancelledError
            src, era = self.source, self.era
            if src is None:
                continue
            packet = await loop.run_in_executor(self.codec_pool,self._encode,src,era)
            if era != self.era or self.source is not src or not self.allowed():
                continue
            if packet is None:
                if src.closed:
                    self.alive.clear()
                await asyncio.sleep(.015)
                continue
            self.last_sent = time.perf_counter()
            self.sent.add(self.last_sent)
            return packet
        raise asyncio.CancelledError

    def congestion(self):
        if self.source and self.pressure.congested(time.perf_counter()):
            self.request_key()

    def backpressure(self):
        changed = self.pressure.backpressure(time.perf_counter())
        if self.source:
            self.source.limit_until = self.pressure.local_until
        if changed:
            self.request_key()

    def feedback(self, report, rtt):
        src = self.source
        picture = src.latest if src else None
        if not picture:
            return
        h,w = picture.pixels.shape[:2]
        width,height = self.output.fit(w,h)
        if self.pressure.update(time.perf_counter(),report,rtt,self.codec.mean,
                                self.output.hz,src.rate.hz(),self.sent.hz(),width*height):
            self.request_key()
        src.limit_until = self.pressure.local_until

    def metrics(self):
        src, enc = self.source, self.codec
        fmt = enc.format or (0,0,0)
        return dict(mode=self.mode, targetFps=self.output.hz, qualityTier=self.output.tier,
                    localLimit=time.perf_counter()<self.pressure.local_until,
                    frameWidth=fmt[0], frameHeight=fmt[1], sourceFps=src.rate.hz() if src else 0,
                    sendFps=self.sent.hz(), newFrameFps=self.changes.hz(),
                    encodeMs=round(enc.mean,2),captureWaitMs=round(self.last_wait,1),
                    sourceAgeMs=round(self.last_source_age,1) if self.last_source_age is not None else None,
                    encoder="idle" if not fmt[0] else ("AMF" if enc.hw else "CPU"),
                    repeatedHeaders=enc.headers.repeated, adaptive=self.pressure.reason, scale=self.pressure.scale, restarts=enc.failures)

    def stop(self):
        if self._disposed:
            return
        self._disposed = True
        self.era += 1
        if self.source:
            self.source.close()
        self.source = None
        self.alive.set()
        self.codec_pool.submit(self.codec.reset)
        self.codec_pool.shutdown(wait=False)
        self.readyState = 'ended'
