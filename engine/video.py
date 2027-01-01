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
    def __init__(self, accelerated=True, *, preview=False):
        self.preview = preview
        self.open_ms = 0.
        self.empty_submits = 0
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
        self.empty_submits = 0
        self.cached = self.format = None
        if old is not None:
            try:
                old.close()
            except (AttributeError, av.FFmpegError):
                pass

    def _open(self, w, h, hz):
        opened = time.perf_counter()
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
                    ctx.thread_count = 1 if self.preview else 2
                    ctx.options = dict(tune="zerolatency", preset="ultrafast", profile="baseline",
                                       **{"x264-params":"scenecut=0:rc-lookahead=0:sync-lookahead=0:bframes=0"})
                ctx.open()
                self.codec, self.format = ctx, (w,h,hz)
                self.open_ms = (time.perf_counter()-opened)*1000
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
        if not self.preview and (w,h) != (iw&~1, ih&~1):
            if self.cached is None or self.cached[0] is not item:
                import cv2
                scaled = cv2.resize(image, (w,h), interpolation=cv2.INTER_LINEAR)
                scaled.setflags(write=False)
                self.cached = (item,scaled)
                self.scale_count += 1
            image = self.cached[1]
        else:
            self.cached = None
        if self.preview:
            picture = av.VideoFrame.from_numpy_buffer(image,format="bgra")
            picture = picture.reformat(w,h,"yuv420p",interpolation="FAST_BILINEAR",threads=1)
        else:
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
            if p.is_keyframe or not self.headers.pps or not self.headers.sps:
                self.headers.remember(bytes(p))
            stamp = int(p.pts * (p.time_base or BASE)/BASE) if p.pts is not None else pts
            self.out_time = max(self.out_time+1, stamp)
            p.time_base, p.pts, p.dts = BASE, self.out_time, self.out_time
            self.pending.append(p)
        self.empty_submits = 0 if packets else self.empty_submits+1
        if len(self.pending)>8 or (self.empty_submits>=8 and self.hw):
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
        self.rescue = H264(False,preview=True)
        self.encoding = self.rescue_pool = None
        self.handoff = None
        self.preview_job = None
        self.rescue_epoch = self.rescue_number = -1
        self.rescue_started = self.rescue_age = self.switched_at = 0.
        self.rescue_count = self.rescue_frames = self.rescue_errors = 0
        self.on_rescue = False
        self.codec_pool = ThreadPoolExecutor(1,thread_name_prefix="Diannow-AVC")
        self.source: Latest | None = None
        self.alive = asyncio.Event()
        self.reset = Event()
        self.refresh = Event()
        self.base = time.perf_counter()
        self.era = 0
        self.sent, self.changes = Rate(), Rate()
        self.last_source_age = 0.
        self.primary_born = self.rescue_born = None
        self.last_wait = 0.
        self.submitted = {}
        self.primary_mark = self.rescue_mark = 0
        self.last_sent = self.base
        self.mode = "off"
        self.region = None
        self._jobs = set()
        self._disposed = False
        self._last_request = 0.
        self._encoded_epoch = self._continue_epoch = -1
        self._resume_idr = False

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

    def _interrupt_wait(self):
        pending,self.handoff = self.handoff,None
        if pending is not None and not pending.done():
            pending.set_result(None)

    def switch(self, source, mode, region=None, *, same_source=False):
        self._interrupt_wait()
        previous = self.source
        self.era += 1
        # Only a validated refresh of the same worker ticket can retain the
        # codec and its references. Window/desktop switches always reset it.
        self._continue_epoch = self.era if same_source and previous and source and mode==self.mode else -1
        self.source, self.mode, self.region = source, mode, region
        self.switched_at = time.perf_counter()
        self.on_rescue = False
        self.rescue_born = None
        self.changes = Rate()
        self.reset.set()
        self.refresh.set()
        if previous is not None and previous is not source:
            previous.close()
        if source:
            source.limit_until = self.pressure.local_until
            source.drain_until = self.pressure.drain_until
            self.alive.set()
        else:
            self.alive.clear()
            if not self._disposed:
                jobs = [self.codec_pool.submit(self.codec.reset)]
                if self.rescue_pool:
                    jobs.append(self.rescue_pool.submit(self.rescue.reset))
                return jobs

    async def release_source(self):
        """Wait until neither codec thread owns an old reference frame."""
        jobs = self.switch(None,"off")
        if jobs:
            await asyncio.gather(*(asyncio.wrap_future(f) for f in jobs))
        self.submitted.clear()
        self.primary_born = self.rescue_born = None
        self.rescue_epoch = self.rescue_number = -1
        self.sent = Rate()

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
                # Logical switches can overtake an outstanding hardware
                # encode. Only reuse an encoder that really opened the
                # immediately preceding generation of this same selection.
                self._resume_idr = self._continue_epoch==era and self._encoded_epoch==era-1
                self._resume_skips = 0
                if self._resume_idr:
                    self.codec.pending.clear()
                    self.codec.key_at = -100.
                else:
                    self.codec.reset()
                self.clock = SampleClock()
                self._encoded_epoch = era
                self.submitted.clear()
            if self.codec.pending:
                packet = self.codec.pending.popleft()
                captured,self.primary_mark = self.submitted.pop(packet.pts,(None,0))
                if self._resume_idr:
                    # AMF may first return a queued picture from before the
                    # refresh. Start at an independent frame from this source.
                    if captured is None or not packet.is_keyframe:
                        self._resume_skips += 1
                        if self._resume_skips>=3:
                            # Bounded fallback for a driver without usable PTS.
                            self.codec.reset()
                            self._resume_idr = False
                            self.submitted.clear()
                        self.refresh.set()
                        continue
                    self._resume_idr = False
                self.primary_born = captured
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
            earliest, latest = self.clock.bounds(before,hz,key,busy=before<self.pressure.local_until,
                                                 draining=before<self.pressure.drain_until)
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
            layers = getattr(src,"layers",None)
            frame,mark = layers.mix(frame) if layers else (frame,0)
            self.submitted[stamp] = (frame.born,mark)
            previous_key = self.codec.key_at
            self.codec.encode(frame,size,hz,stamp,key)
            if self.codec.key_at!=previous_key or (not self.codec.pending and not self.sent.times):
                self.clock.flush = 2
        return None

    @property
    def sending_codec(self):
        return self.rescue if self.on_rescue else self.codec

    def _preview(self, item, config, era, force, stamp):
        # Only this thread ever touches the short-lived software encoder.
        # Do not share delayed pictures or reference frames across sources.
        if self.rescue_epoch!=era:
            self.rescue.reset()
            self.rescue_epoch = era
        # Do not switch decoder dimensions twice on a brief AMF stall.
        # Keep even the cropped sizes (e.g. 1230x898) bit-for-bit identical.
        w,h = item.pixels.shape[1],item.pixels.shape[0]
        size = config.fit(w,h,self.pressure.scale)
        if size[0]*size[1]>2560*1440:
            size = Profile("1080",15).fit(w,h)
        layers = getattr(self.source,"layers",None)
        if era!=self.era:
            return None
        item,self.rescue_mark = layers.mix(item) if layers else (item,0)
        self.rescue.encode(item,size,15,stamp,force)
        return self.rescue.pending.popleft() if self.rescue.pending else None

    def _valid(self, src, era):
        return (self.readyState=="live" and self.allowed() and src is self.source
                and era==self.era and not src.closed)

    def _preview_finished(self, job):
        # A previous source can finish after a switch. Consume its exception
        # without publishing anything and allow at most one outstanding job.
        if not job.cancelled():
            job.exception()
        if self.preview_job is job:
            self.preview_job = None

    def _can_resume(self, packet):
        # Once a preview was emitted the decoder has a different reference
        # chain. Do not switch on an older picture even when it is an IDR.
        return (packet is not None and packet.is_keyframe and packet.pts is not None
                and self.base+packet.pts/90000>=self.rescue_started
                and (self.rescue_born is None or (self.primary_born is not None
                                                 and self.primary_born>=self.rescue_born)))

    async def _cover_gap(self, loop, src, era):
        # A GPU open/encode can block its owner thread. While it is blocked,
        # deliver real pixels from the same live capture. Never replay an old
        # window or use the monitor to stand in for a selected window.
        item = src.newest
        if (item is None or self.mode=="camera" or not self._valid(src,era)
                or self.preview_job is not None):
            return None
        now = time.perf_counter()
        if not self.on_rescue:
            self.rescue_epoch = -1
            self.rescue_number = -1
        if self.rescue_pool is None:
            self.rescue_pool = ThreadPoolExecutor(1,thread_name_prefix="Diannow-Preview")
        force = self.rescue_number<0 or self._last_request>self.last_sent
        stamp = round((now-self.base)*90000)
        try:
            job = loop.run_in_executor(self.rescue_pool,self._preview,item,self.output,era,force,stamp)
            self.preview_job = job
            job.add_done_callback(self._preview_finished)
            if self.handoff is None:
                self.handoff = loop.create_future()
            primary = self.encoding[0] if self.encoding and self.encoding[1]==era else None
            pending = {job,self.handoff}
            if primary is not None:
                pending.add(primary)
            while True:
                finished,_ = await asyncio.wait(pending,timeout=.19,return_when=asyncio.FIRST_COMPLETED)
                if not self._valid(src,era):
                    return None
                if not finished and primary is None and self.encoding and self.encoding[0].done():
                    # Do not hold an obsolete hardware result behind a stalled
                    # software job. The caller can ask for a fresh IDR now.
                    self.rescue_epoch = self.rescue_number = -1
                    return None
                if primary is not None and primary.done():
                    # Starting a software job is not a decoder hand-off.
                    # Yield to a usable hardware picture even if both futures
                    # finished in this event loop turn. recv owns its result.
                    failed = primary.cancelled() or primary.exception() is not None
                    ready = None if failed else primary.result()
                    usable = ready is not None and (not self.on_rescue or self._can_resume(ready))
                    if usable or (failed and not job.done()):
                        self.rescue_epoch = self.rescue_number = -1
                        return None
                    pending.discard(primary)
                    primary = None
                if job.done():
                    break
            packet = job.result()
        except (av.FFmpegError, ValueError, RuntimeError):
            self.rescue_errors += 1
            return None
        if not self._valid(src,era) or packet is None:
            return None
        if not self.on_rescue:
            self.rescue_started = now
            self.on_rescue = True
            self.rescue_count += 1
        # Throttle only a preview which actually reached the sender.
        self.pressure.local_until = max(self.pressure.local_until,time.perf_counter()+.65)
        src.limit_until = self.pressure.local_until
        self.rescue_number = item.number
        self.rescue_frames += 1
        self.rescue_born = item.born
        self.rescue_age = (time.perf_counter()-item.born)*1000
        return packet

    async def recv(self):
        loop = asyncio.get_running_loop()
        while self.readyState=="live":
            await self.alive.wait()
            if self._disposed or not self.allowed():
                raise asyncio.CancelledError
            src, era = self.source, self.era
            if src is None:
                continue
            if src.closed:
                self.alive.clear()
                continue
            if self.encoding is None:
                self.encoding = (loop.run_in_executor(self.codec_pool,self._encode,src,era),era)
            work, active_era = self.encoding
            # A switch must not be queued behind the previous window's
            # encoder. A single wake-up future is shared by the whole source.
            if self.on_rescue:
                latest = src.newest
                idle = latest is not None and latest.number==self.rescue_number
                large = self.rescue.format and self.rescue.format[0]*self.rescue.format[1]>1600000
                delay = .32 if idle and self._last_request<=self.last_sent else (.16 if large else .105)
            else:
                delay = .24 if self.last_sent>self.switched_at else .48
                # Intentional pacing is not an encoder hang. Leave room
                # for a full sampling interval before starting CPU rescue.
                if time.perf_counter()<self.pressure.drain_until:
                    delay = max(delay,.46)
                if active_era!=era:
                    delay = .30
            if not work.done():
                if self.handoff is None:
                    self.handoff = loop.create_future()
                await asyncio.wait((work,self.handoff),timeout=delay,return_when=asyncio.FIRST_COMPLETED)
            if work.done():
                self.encoding = None
                try:
                    packet = work.result()
                except (RuntimeError,ValueError,av.FFmpegError):
                    if active_era==self.era:
                        raise
                    continue
                if active_era!=era or not self._valid(src,era):
                    continue
                if packet is None:
                    await asyncio.sleep(.015)
                    continue
                if self.on_rescue:
                    # The old codec may have completed a picture that was
                    # submitted before the fallback. Resume on a new IDR only.
                    if not self._can_resume(packet):
                        self.request_key()
                        continue
                    self.on_rescue = False
                    self.rescue_pool.submit(self.rescue.reset)
            else:
                if not self._valid(src,era):
                    continue
                if not self.on_rescue and self.last_sent>self.switched_at:
                    # A quiet desktop normally waits up to 450 ms. Only
                    # accelerate rescue for a newly captured picture that
                    # has not made it to the blocked sender yet.
                    latest = src.newest
                    if ((latest is None or latest.born<=self.last_sent)
                            and time.perf_counter()-self.last_sent<.62):
                        continue
                packet = await self._cover_gap(loop,src,era)
                if packet is None:
                    continue
            self.last_sent = time.perf_counter()
            self.sent.add(self.last_sent)
            return packet
        raise asyncio.CancelledError

    def capacity(self, performance, busy):
        src = self.source
        if src and self.pressure.capacity(time.perf_counter(),performance,busy):
            src.limit_until = self.pressure.local_until
            src.drain_until = self.pressure.drain_until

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
        src.drain_until = self.pressure.drain_until

    def metrics(self):
        src, enc = self.source, self.sending_codec
        fmt = enc.format or (0,0,0)
        age = self.rescue_age if self.on_rescue else self.last_source_age
        return dict(mode=self.mode, targetFps=self.output.hz, qualityTier=self.output.tier,
                    localLimit=time.perf_counter()<self.pressure.local_until,
                    draining=time.perf_counter()<self.pressure.drain_until,
                    frameWidth=fmt[0], frameHeight=fmt[1], sourceFps=src.rate.hz() if src else 0,
                    sendFps=self.sent.hz(), newFrameFps=self.changes.hz(),
                    encodeMs=round(enc.mean,2),captureWaitMs=round(self.last_wait,1),
                    sourceAgeMs=round(age,1) if age is not None else None,
                    openMs=round(enc.open_ms,1),previewActive=self.on_rescue,previewCount=self.rescue_count,
                    previewFrames=self.rescue_frames,previewErrors=self.rescue_errors,
                    encoder="idle" if not fmt[0] else ("AMF" if enc.hw else "CPU"),
                    repeatedHeaders=enc.headers.repeated, adaptive=self.pressure.reason, scale=self.pressure.scale, restarts=enc.failures)

    def stop(self):
        if self._disposed:
            return
        self._disposed = True
        self._interrupt_wait()
        self.era += 1
        if self.source:
            self.source.close()
        self.source = None
        self.alive.set()
        self.codec_pool.submit(self.codec.reset)
        self.codec_pool.shutdown(wait=False)
        if self.rescue_pool:
            self.rescue_pool.submit(self.rescue.reset)
            self.rescue_pool.shutdown(wait=False)
        self.readyState = 'ended'
