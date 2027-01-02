"""Encoded video with bounded backpressure, hot source switching and restart."""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sys
import time
from fractions import Fraction

import av
from aiortc import MediaStreamTrack
from aiortc.mediastreams import MediaStreamError

from .access import compact
from .frames import Burst, Profile, Rate
from .playout import Marks
from .reserve import launch
from .link import NoFirstFrame, receive

BASE = Fraction(1,90000)


def is_idr(data):
    offset = 0
    while True:
        index = data.find(b"\x00\x00\x01",offset)
        if index<0 or index+3>=len(data):
            return False
        offset = index+3
        kind = data[offset]&31
        if kind==5:
            return True
        if kind==1:
            return False


def command(target, profile, ticket, enhance=False, avoid=""):
    obj = dict(op="select",mode=target.mode,tier=profile.tier,hz=profile.hz,ticket=ticket,enhance=enhance,avoid=avoid)
    if target.app:
        obj.update(hwnd=target.app.hwnd,pid=target.app.owner,**{"class":target.app.kind})
    elif target.panel:
        obj.update(screen=target.panel.name)
    return obj


class WorkerExited(NoFirstFrame):
    """The pipe closed before a replacement picture was delivered."""


STARTUP = (b'spawn',b'bootstrap',b'event-loop',b'win-api',b'codec',b'native',b'capture-api',b'ready')
SELECTION = (b'prepare',b'target',b'capture')
DISPATCH_BUDGET = 1.55
QUEUED_BUDGET = 3.0


class Stream(MediaStreamTrack):
    kind = "video"
    worker_module = 'engine.worker'

    def __init__(self, allowed, fault):
        super().__init__()
        self.allowed,self.fault = allowed,fault
        self.confirm_surface = None
        self.local_cursor = False
        self.on_layers = None
        self.last_layers = self.sending_layers = None
        self.reserve = None
        self.cold_owner = None
        self._spawn_permitted = None
        self.prepared = False
        self.output = Profile()
        self.marks = Marks(.055,64)
        self.process = self.consumer = None
        self.pipe_closed = False
        self.pending = {}
        self.events = asyncio.Queue(maxsize=4)
        self.bounds = None
        self.bounds_changed = asyncio.Event()
        self.renewal = None
        self.renew_id = 0
        self.release_wait = self.idle_job = None
        self.packet_ticket = 0
        self.closed_reason = ""
        self.closed_ticket = 0
        self.last_worker = 0.
        self.pipe_ms = 0.
        self.generation = self.accepted = self.handed_ticket = 0
        self.last_image = 0.
        self.requested = 0.
        self.stamp = -1
        self.base = None
        self.sent = Rate()
        self.data = {}
        self.report_ticket = 0
        self.report_at = 0.
        self.waiting_key = False
        self.dropped = 0
        self.idr = self.key_requests = 0
        self.keyframes = 0
        self.last_refresh = 0.
        self.permission_generation = 0
        self.delivered = 0.
        self.waiting_since = 0.
        self.current_key_gap = 0.
        self.restarts = 0
        self.roll = asyncio.Lock()
        self.shutdown = None
        self.enhance = False
        self.timings = {}
        self.launched = 0.
        self.phase = "spawn"
        self.phase_at = 0.
        self.phase_ticket = 0
        self.handoff_ack = None
        self.select_times = {}
        self.selection_started = 0.
        self.startup_stalls = 0
        self.last_stall = ""
        self.burst = Burst()
        self.bursts = 0
        self.last_overload = -1e9
        self.pressure_signals = 0
        self.recovery_clock = None

    def bind(self, sender):
        self.marks.sender = sender
        self.packet_ticket = self.accepted
        sender._send_keyframe = self.request_key
        resend = getattr(sender,"_retransmit",None)
        if not resend:
            return

        async def on_nack(seq):
            now = time.monotonic()
            if not self.accepted or self.accepted!=self.packet_ticket or not self.allowed():
                return
            if self.active and self.burst.record(seq,now):
                # Respond at the sender, before a periodic browser report.
                # Keep normal WebRTC retransmission for missing packet IDs.
                self.bursts += 1
                self.push(dict(op="burst"))
            await resend(seq)
        sender._retransmit = on_nack

    def clear_history(self):
        # Preserve normal loss recovery within a selection. No packet from a
        # previous window should answer a later viewer feedback request.
        history = getattr(self.marks.sender,"_RTCRtpSender__rtp_history",None)
        if isinstance(history,dict):
            history.clear()
        self.packet_ticket = 0

    @property
    def active(self):
        return self.process is not None and self.process.returncode is None and not getattr(self,'pipe_closed',False)

    def push(self, data):
        if not self.active:
            return
        sink = self.process.stdin
        if not sink.is_closing():
            with contextlib.suppress(OSError,RuntimeError):
                sink.write((compact(data)+"\n").encode())

    def request_key(self):
        t = time.monotonic()
        if t-self.requested>(.36 if self.waiting_key and t-self.last_overload<3 else .18):
            self.key_requests += 1
            self.requested = t
            self.push(dict(op="key"))

    def profile(self, profile):
        self.output = profile
        self.push(dict(op="profile",tier=profile.tier,hz=profile.hz,enhance=self.enhance))

    def feedback(self, report, rtt):
        self.push(dict(op="quality",report=report,rtt=rtt))

    def metrics(self):
        return dict(self.data,burstCuts=self.bursts,localWarnings=self.pressure_signals,
                    pipeMs=round(self.pipe_ms,1),captureFailure=self.closed_reason,
                    startupMs=dict(self.timings),preparedWorker=self.prepared,startupStalls=self.startup_stalls,
                    stalledStage=self.last_stall,selectMs=dict(self.select_times),
                    deliveryFps=self.sent.hz(),queueDrops=self.dropped,
                    workerRestarts=self.restarts,videoActive=self.active and bool(self.accepted) and self.idle_job is None,
                    workerIdle=self.active and self.idle_job is not None,idr=self.idr,keyRequests=self.key_requests,
                    keyframes=self.keyframes,keyGapMs=round(self.current_key_gap,1))

    def stalled(self, now):
        # Bytes read from the worker alone don't prove delivery to RTP.
        return (not self.active or not self.accepted or now-self.last_image>3.1
                or now-self.delivered>3.1
                or (self.waiting_key and now-self.waiting_since>1.7))

    def keeping_up(self, now):
        """A busy machine can still deliver every update from a slow source."""
        if (self.report_ticket != self.accepted or not self.accepted or now-self.report_at > 2.5
                or self.waiting_key or self.events.qsize() >= 2 or self.pipe_ms > 60
                or now-self.last_image > .85 or now-self.delivered > .85):
            return False
        data = self.data
        if data.get("previewActive") or data.get("sourceState") not in ("motion","still"):
            return False
        if data["sourceState"] == "still":
            return True
        source = data.get("sourceFps",0)
        fresh = data.get("newFrameFps",0)
        # Compare distinct frames to actual publication, not requested FPS
        # or repeat packets. A 10 Hz compositor with 10 fresh pictures is OK.
        return (source > 0 and fresh >= .75*source
                and data.get("encodeMs",1000) < max(30.,1200/max(1,source)))

    def ease(self):
        now = time.monotonic()
        if now-self.last_overload>=1 and self.active and self.allowed():
            self.last_overload = now
            self.pressure_signals += 1
            self.push(dict(op="backpressure"))

    def expired(self, clock, body):
        # The worker and sender share the performance counter. A late
        # independent frame can break a starvation cycle, never a delta.
        age = time.perf_counter()-clock/90000
        if age<=.25:
            return False
        # Admission at the pipe clears waiting_key. Preserve the same decision
        # for this one timestamp at dequeue, still subject to the hard deadline.
        starving = (self.waiting_key or not self.accepted or time.monotonic()-self.delivered>.65
                    or self.recovery_clock==clock)
        if starving and age<.72 and is_idr(body):
            self.recovery_clock = clock
            self.ease()
            return False
        return True

    def lose_reference(self):
        self.ease()
        if not self.waiting_key:
            self.waiting_since = time.monotonic()
            self.waiting_key = True

    def decodable(self, clock, body):
        if self.expired(clock,body):
            self.lose_reference()
        elif not self.waiting_key:
            return True
        elif is_idr(body):
            self.waiting_key = False
            return True
        self.dropped += 1
        self.request_key()
        return False

    def clear(self):
        while not self.events.empty():
            self.events.get_nowait()

    async def _spawn(self):
        self.timings = {}
        self.launched = time.perf_counter()
        self.phase,self.phase_at,self.phase_ticket = "spawn",time.monotonic(),0
        self.handoff_ack = None
        process = None
        if self.reserve is not None:
            owner = self.cold_owner
            self.cold_owner = None
            if owner is not None and hasattr(self.reserve,"claim"):
                process = await self.reserve.claim(self.worker_module,owner=owner)
            else:
                process = self.reserve.take(self.worker_module)
        self.prepared = process is not None
        if not process:
            check = self._spawn_permitted
            if check is not None and not check():
                return
            process = await launch(self.worker_module)
        self.timings["spawn"] = round((time.perf_counter()-self.launched)*1000)
        self.pipe_closed = False
        self.process = process
        self.consumer = asyncio.create_task(self._consume(process))
        if time.monotonic()-self.last_overload<7 and self.allowed():
            self.push(dict(op="backpressure"))

    def advance(self, ticket, body):
        # Only a new milestone for the current worker/selection buys time.
        if body==b'queued':
            ack = self.handoff_ack
            wait = self.pending.get(ticket) if ticket else None
            now = time.monotonic()
            if (not ack or ack[0]!=ticket or ticket!=self.generation or wait is None or wait.done()
                    or not self.active or not self.accepted or not self.allowed()
                    or self.phase!="dispatch" or self.phase_ticket!=ticket
                    or now-ack[1]>=DISPATCH_BUDGET):
                return
            self.handoff_ack = None
            self.phase,self.phase_at,self.phase_ticket = "queued",now,ticket
            if 'frame' not in self.timings:
                self.timings[self.phase] = round((time.perf_counter()-self.launched)*1000)
            self.select_times[self.phase] = round((self.phase_at-self.selection_started)*1000)
            return
        stages = SELECTION if ticket else STARTUP
        if body not in stages:
            return
        if ticket:
            wait = self.pending.get(ticket)
            if ticket!=self.generation or wait is None or wait.done():
                return
        elif self.phase_ticket or self.phase=="dispatch" or self.accepted:
            return
        previous = self.phase.encode("ascii")
        if self.phase_ticket==ticket and previous in stages and stages.index(body)<=stages.index(previous):
            return
        if ticket and self.handoff_ack and self.handoff_ack[0]==ticket:
            self.handoff_ack = None
        self.phase,self.phase_at,self.phase_ticket = body.decode('ascii'),time.monotonic(),ticket
        if 'frame' not in self.timings:
            self.timings[self.phase] = round((time.perf_counter()-self.launched)*1000)
        if ticket:
            self.select_times[self.phase] = round((self.phase_at-self.selection_started)*1000)

    async def _consume(self, proc):
        layer_ticket,layer_mark = 0,0
        try:
            while self.process is proc:
                kind,ticket,seq,clock,body = await receive(proc.stdout)
                if os.getenv('DIANNOW_DIAG') and seq<2:
                    print('received',kind,ticket,seq,len(body),file=sys.stderr,flush=True)
                if self.process is not proc:
                    break
                self.last_worker = time.monotonic()
                if kind==b'S':
                    self.advance(ticket,body)
                    continue
                if kind==b"I":
                    pending = self.release_wait
                    if pending and pending[:2]==(ticket,seq) and not pending[2].done():
                        pending[2].set_result(True)
                    continue
                opening = self.pending.get(ticket)
                if ticket!=self.accepted and not opening:
                    continue
                if kind==b"L":
                    layer_ticket,layer_mark = ticket,seq
                    continue
                if kind==b"E":
                    if opening and not opening.done():
                        failure = json.loads(body)
                        cls = NoFirstFrame if failure.get("retry") is True else RuntimeError
                        opening.set_exception(cls(failure["error"]))
                    continue
                if kind==b"R":
                    receipt = json.loads(body)
                    pending = self.renewal
                    if (pending and ticket==pending[0]==self.accepted and receipt.get('id')==pending[1]
                            and not pending[2].done()):
                        valid = receipt.get("ok") is True and self.allowed()
                        if valid:
                            self.closed_reason = ""
                            self.closed_ticket = 0
                            self.bounds = None
                            self.bounds_changed.set()
                        pending[2].set_result(valid)
                    continue
                if kind==b"G":
                    if ticket==self.accepted and self.allowed() and self.confirm_surface:
                        checked = json.loads(body)
                        probe,green = checked.get("probe"),checked.get("green")
                        if type(probe) is int and type(green) is bool:
                            self.confirm_surface(probe,green)
                    continue
                if kind==b"D":
                    size = json.loads(body)
                    self.bounds = (ticket,size["w"],size["h"],size["at"])
                    self.bounds_changed.set()
                    continue
                if kind==b"M":
                    self.data = json.loads(body)
                    self.report_ticket = ticket
                    self.report_at = self.last_worker
                    continue
                if kind==b"X":
                    self.closed_reason = "closed"
                    if ticket==self.accepted:
                        # A resize owns the operation lock, so its repair
                        # callback may be suppressed. Wake the dimension
                        # check directly instead of spending its full timeout.
                        self.closed_ticket = ticket
                        self.bounds = None
                        self.bounds_changed.set()
                    with contextlib.suppress(ValueError,TypeError,AttributeError):
                        cause = json.loads(body).get("cause")
                        if cause in ("OSError","ValueError","RuntimeError","MemoryError"):
                            self.closed_reason = cause
                    if opening and not opening.done():
                        # The worker has already released the old target. Do not
                        # leave the switch waiting for an impossible first IDR.
                        opening.set_exception(WorkerExited("采集源在首帧之前失效"))
                    elif ticket==self.accepted and self.allowed():
                        self.fault("source")
                    continue
                if kind!=b"V":
                    continue
                if not self.allowed():
                    if opening and not opening.done():
                        opening.set_exception(PermissionError())
                    continue
                if opening and not opening.done():
                    # Never acknowledge a handoff with a picture we will discard.
                    if self.expired(clock,body) or not is_idr(body):
                        self.ease()
                        self.dropped += 1
                        self.request_key()
                        continue
                    if 'frame' not in self.timings:
                        self.timings['frame'] = round((time.perf_counter()-self.launched)*1000)
                    self.select_times['frame'] = round((time.monotonic()-self.selection_started)*1000)
                    self.delivered = time.monotonic()
                    self.clear()
                    self.accepted = ticket
                    self.closed_ticket = 0
                    self.marks.reset()
                    self.closed_reason = ""
                    self.waiting_key = False
                    opening.set_result(self.data.copy())
                if ticket!=self.accepted or not self.allowed():
                    continue
                # Buffered readexactly() calls can all finish in one turn
                # after a short system stall. Give the waiting RTP consumer
                # a chance to run before breaking a healthy reference chain.
                if self.events.qsize()>=2 and not self.waiting_key:
                    await asyncio.sleep(0)
                    if self.process is not proc or ticket!=self.accepted or not self.allowed():
                        continue
                self.last_image = time.monotonic()
                if is_idr(body):
                    self.idr += 1
                    self.current_key_gap = 1000*(self.last_image - (self.last_refresh or self.last_image))
                    self.last_refresh = self.last_image
                if any(a in body for a in (b'\x00\x00\x01\x67',b'\x00\x00\x01\x27')):
                    self.keyframes += 1
                if self.events.full():
                    self.dropped += self.events.qsize()
                    self.clear()
                    self.lose_reference()
                if self.decodable(clock,body):
                    age = (seq & 0x7fffffff)/1e6 if seq & 0x80000000 else None
                    captured = clock/90000-age if age is not None else None
                    self.events.put_nowait((ticket,clock,body,captured,layer_mark if layer_ticket==ticket else 0))
        except (ValueError,OSError,asyncio.IncompleteReadError,RuntimeError):
            pass
        finally:
            if proc is self.process:
                # EOF may precede returncode by an entire event-loop turn.
                # Do not try a same-pipe repair or wait for another size.
                self.pipe_closed = True
                wait = self.release_wait
                if wait and not wait[2].done():
                    wait[2].set_result(False)
                self.closed_ticket = self.accepted
                self.closed_reason = "pipe-closed"
                self.bounds = None
                self.bounds_changed.set()
                self._cancel_renew()
                for p in tuple(self.pending.values()):
                    if not p.done():
                        p.set_exception(WorkerExited("视频子进程已退出"))
                # During a handoff, select owns this failure and any retry.
                if not self.pending:
                    self.fault("process")

    async def preload(self, permitted, *, lifetime=10.):
        """Overlap imports with ICE only for an authenticated remote request.
        No capture command, display selection or audio routing happens here.
        """
        async with self.roll:
            if self.active or self.readyState!="live" or not permitted():
                return
            await self._terminate()
            generation = self.permission_generation
            self._spawn_permitted = permitted
            try:
                await self._spawn()
            except PermissionError:
                await self._terminate()
                return
            finally:
                self._spawn_permitted = None
            if (not self.active or generation!=self.permission_generation
                    or not permitted() or self.readyState!="live"):
                await self._terminate()
                return
            proc = self.process
        await asyncio.sleep(lifetime)
        async with self.roll:
            if (self.process is proc and self.permission_generation==generation
                    and not self.accepted and not self.pending):
                await self._terminate()

    def end_idle(self):
        job,self.idle_job = self.idle_job,None
        if job and job is not asyncio.current_task():
            job.cancel()

    async def expire_idle(self, proc, serial, lifetime):
        await asyncio.sleep(lifetime)
        async with self.roll:
            if (self.idle_job is asyncio.current_task() and proc is self.process
                    and serial==self.permission_generation and not self.accepted and not self.pending):
                await self._terminate()

    async def release_window(self, ticket, permitted, *, lifetime=8., timeout=.56):
        """The caller invalidated the old ticket before releasing local input.
        Keep only an acknowledged, capture-free process, bounded by a deadline.
        """
        serial = self.permission_generation
        async with self.roll:
            proc = self.process
            keep = False
            try:
                if (not ticket or self.accepted or self.pending or not self.active
                        or self.readyState!="live" or not permitted()):
                    return
                ack = asyncio.get_running_loop().create_future()
                self.release_wait = (ticket,serial,ack)
                self.push(dict(op="releaseWindow",ticket=ticket,serial=serial))
                if not await asyncio.wait_for(ack,timeout):
                    return
                if (self.process is not proc or not self.active or self.readyState!="live"
                        or serial!=self.permission_generation or not permitted()):
                    return
                self.clear_history()
                self.data = {}
                self.phase,self.phase_at = "ready",time.monotonic()
                self.idle_job = asyncio.create_task(self.expire_idle(proc,serial,lifetime))
                keep = True
            except (TimeoutError,OSError,RuntimeError):
                pass
            finally:
                self.release_wait = None
                if not keep and self.process is proc:
                    await self._terminate(stuck=True)

    async def _first(self, wait, last, check_progress, *, window=False):
        if not self.allowed():
            raise PermissionError()
        if not check_progress:
            result = await asyncio.wait_for(wait,max(.01,last-time.monotonic()))
            if not self.allowed():
                raise PermissionError()
            return result
        # Both startup and handoff can stall. Give the desktop backends room
        # to fall back without giving the same long timeout to a blocked encoder.
        budget = {"spawn":4.8,"bootstrap":4.8,"event-loop":4.8,"win-api":4.8,
                  "codec":4.8,"native":4.8,"capture-api":4.8,
                  "ready":1.65,"dispatch":DISPATCH_BUDGET,
                  "queued":QUEUED_BUDGET if window and self.accepted else DISPATCH_BUDGET,
                  "prepare":1.8,
                  "target":3.5 if window and self.accepted else 5.9,"capture":1.65}
        sent = time.monotonic()
        if sent-self.last_overload<12:
            # Recent measured backpressure can delay the first hardware
            # encode. Preserve the overall deadline and the retry limit.
            budget.update(spawn=6.,codec=5.2,native=5.2,capture=3.1)
        while not wait.done():
            if not self.allowed():
                raise PermissionError()
            stage_budget = budget.get(self.phase,5.)
            if (self.phase=="capture" and window and self.accepted
                    and self.phase_ticket and self.phase_ticket==self.generation
                    and self.phase_ticket!=self.accepted
                    and self.pending.get(self.phase_ticket) is wait):
                stage_budget = max(stage_budget,3.1)
            phase_limit = max(sent,self.phase_at)+stage_budget
            left = min(last,phase_limit)-time.monotonic()
            if left <= 0:
                raise TimeoutError()
            await asyncio.wait((wait,),timeout=min(.30,left))
        result = wait.result()
        if not self.allowed():
            raise PermissionError()
        return result

    async def renew(self, timeout=2.1):
        """Refresh the same source without shutting down its encoder or sender."""
        if not self.accepted or not self.active or self.pending or self.renewal or not self.allowed():
            return False
        ticket = self.accepted
        self.renew_id += 1
        request = self.renew_id
        waiter = asyncio.get_running_loop().create_future()
        self.renewal = (ticket,request,waiter)
        try:
            self.push(dict(op="renew",ticket=ticket,id=request))
            restored = await asyncio.wait_for(waiter,timeout)
            return bool(restored and self.accepted==ticket and self.allowed() and self.active)
        except TimeoutError:
            if self.accepted==ticket:
                self.push(dict(op="stopRenew",ticket=ticket,id=request))
            return False
        finally:
            self.renewal = None

    def _cancel_renew(self):
        if self.renewal:
            future = self.renewal[2]
            if not future.done():
                future.set_result(False)

    def evidence(self):
        now = time.monotonic()
        def elapsed(at):
            return min(99999,round((now-at)*1000)) if at else None
        return dict(active=self.active,accepted=bool(self.accepted),phase=self.phase,
                    inboundMs=elapsed(self.last_image),outputMs=elapsed(self.delivered),
                    workerMs=elapsed(self.last_worker),awaitIdr=self.waiting_key,
                    buffered=self.events.qsize(),cause=self.closed_reason,
                    startupStalls=self.startup_stalls,workerRestarts=self.restarts,
                    pressure=self.pressure_signals,drops=self.dropped)

    @staticmethod
    def dimension_budget(state, timeout):
        # Four observed motion intervals are enough to see two new reads.
        # A still or already overloaded renderer keeps the longer budget.
        rate = state.get("sourceFps") or 0
        if (state.get("sourceState")=="motion" and rate>=7
                and not state.get("localLimit") and (state.get("encoderLagMs") or 0)<150):
            return min(timeout,max(.42,4/rate))
        return timeout

    async def settled(self, size, since, timeout=.85):
        """Reuse capture only on fresh proof from this exact selection."""
        ticket = self.accepted
        budget = self.dimension_budget(getattr(self,"data",{}),timeout)
        deadline = time.perf_counter()+budget
        if ticket and self.allowed() and getattr(self,"process",None) and self.active:
            self.push(dict(op="confirm",ticket=ticket,since=since,w=size[0],h=size[1]))
        while ticket and ticket==self.accepted and self.allowed():
            if getattr(self,"closed_ticket",0)==ticket:
                return False
            bounds = self.bounds
            if bounds and bounds[:3]==(ticket,*size) and bounds[3]>=since:
                return True
            self.bounds_changed.clear()
            remaining = deadline-time.perf_counter()
            if remaining<=0:
                break
            try:
                await asyncio.wait_for(self.bounds_changed.wait(),remaining)
            except TimeoutError:
                break
        return False

    async def select(self, target, config, avoid=""):
        async with self.roll:
            generation = self.permission_generation
            def permitted():
                return generation==self.permission_generation and self.readyState=="live" and self.allowed()

            self.end_idle()
            start = time.monotonic()
            cold = not self.accepted or not self.active
            # Fit RPCs have a shorter deadline than the initial connection.
            deadline = start + (12.7 if cold else 9.15)
            self.select_times = {}
            self.selection_started = start
            for attempt in range(2):
                if not permitted():
                    raise PermissionError("远控权限已变化")
                if not self.active:
                    await self._terminate()
                    if not permitted():
                        raise PermissionError()
                    await self._spawn()
                    if not permitted():
                        await self._terminate()
                        raise PermissionError()
                self.output = config
                self.generation += 1
                ticket = self.generation
                wait = asyncio.get_running_loop().create_future()
                self.pending[ticket] = wait
                # Retry the same target once on worker loss. Never re-open
                # a camera or silently substitute the desktop for an app.
                rescue = not attempt and target.mode!="camera"
                if self.accepted:
                    now = time.monotonic()
                    self.phase,self.phase_at,self.phase_ticket = "dispatch",now,ticket
                    self.handoff_ack = (ticket,now) if rescue and target.mode=="window" else None
                else:
                    self.handoff_ack = None
                selection = command(target,config,ticket,self.enhance,avoid)
                if self.local_cursor and target.mode in ("desktop","window"):
                    selection["localCursor"] = True
                self.push(selection)
                # Keep one progressing cold worker. Restarting it at 8.5 s
                # throws away all loaded DLLs and leaves only 4.2 s to repeat
                # that work. Phase deadlines still reject a stuck worker.
                limit = deadline if attempt or (cold and rescue) else start + (8.5 if cold else 6.5)
                try:
                    result = await self._first(wait,limit,rescue,window=target.mode=="window")
                    if not permitted():
                        raise PermissionError()
                    return result
                except (TimeoutError,NoFirstFrame) as exc:
                    if not permitted():
                        raise PermissionError() from exc
                    if isinstance(exc,NoFirstFrame) and not isinstance(exc,WorkerExited):
                        # A rejected new source can leave the previous stream
                        # completely healthy. Keep its ticket, worker and picture.
                        if self.accepted or not rescue:
                            raise RuntimeError(str(exc)) from exc
                    wait.cancel()
                    self.startup_stalls += 1
                    self.last_stall = self.phase if cold or attempt else "switch/"+self.phase
                    self.select_times["failure"] = round((time.monotonic()-start)*1000)
                    await self._terminate(stuck=True)
                    if not permitted():
                        raise PermissionError() from exc
                    if not rescue or deadline-time.monotonic()<1.35:
                        raise RuntimeError("采集超时，正在恢复") from exc
                    self.restarts += 1
                finally:
                    self.handoff_ack = None
                    self.pending.pop(ticket,None)
                    if not wait.done():
                        wait.cancel()
                    if self.accepted!=ticket:
                        self.push(dict(op="cancel",ticket=ticket))

    async def recv(self):
        self.marks.sent()
        # The previous packet has now been sent. Tag its hit map with the
        # sender's actual timestamp, including the random RTP clock origin.
        pending,self.sending_layers = self.sending_layers,None
        if pending and pending[0]==self.accepted and self.on_layers and self.allowed():
            stamp = getattr(self.marks.sender,"_RTCRtpSender__rtp_timestamp",None)
            if type(stamp) is not int or not 0<=stamp<=0xffffffff:
                stamp = None
            self.on_layers(*pending,stamp)
        while self.readyState=="live":
            item = await self.events.get()
            if item is None:
                break
            ticket,clock,body = item[:3]
            if ticket!=self.accepted or not self.allowed():
                continue
            # A blocked sender can also make a previously fresh packet stale.
            if not self.decodable(clock,body):
                continue
            self.recovery_clock = None
            if ticket!=self.packet_ticket:
                self.clear_history()
                self.packet_ticket = ticket
            sent_clock = round(time.perf_counter()*90000)
            self.pipe_ms = max(0,min(2000,(sent_clock-clock)/90))
            if self.base is None:
                self.base = sent_clock
            self.stamp = max(sent_clock-self.base,self.stamp+1)
            packet = av.Packet(body)
            packet.pts,packet.dts,packet.time_base = self.stamp,self.stamp,BASE
            self.delivered = time.monotonic()
            self.sent.add()
            self.handed_ticket = ticket
            self.marks.next = item[3] if len(item)>3 else None
            mark = item[4] if len(item)>4 else 0
            if self.last_layers!=(ticket,mark):
                self.last_layers = self.sending_layers = ticket,mark
            return packet
        raise MediaStreamError

    def invalidate(self):
        self.permission_generation += 1
        owner,self.cold_owner = self.cold_owner,None
        if owner is not None and self.reserve is not None and hasattr(self.reserve,"cancel_cold"):
            self.reserve.cancel_cold(owner)
        self._discard()

    def _discard(self):
        self.clear_history()
        self.marks.reset()
        self.last_layers = self.sending_layers = None
        self._cancel_renew()
        self.handoff_ack = None
        self.closed_ticket = 0
        self.bounds = None
        self.bounds_changed.set()
        self.recovery_clock = None
        self.accepted = self.handed_ticket = 0
        self.clear()
        for p in tuple(self.pending.values()):
            if not p.done():
                p.set_exception(PermissionError("画面已经停止"))

    async def _terminate(self, *, stuck=False):
        self.end_idle()
        self._discard()
        proc,task = self.process,self.consumer
        self.process = self.consumer = None
        self.data = {}
        if not proc and not task:
            return
        if proc and proc.returncode is None and proc.stdin:
            with contextlib.suppress(OSError,RuntimeError):
                proc.stdin.close()
        # The worker may be halfway through writing an IDR larger than the
        # pipe buffer. Leave exactly one reader until EOF. Never decode, queue
        # or forward any bytes from a retired process.
        async def drain():
            if task:
                task.cancel()
                await asyncio.gather(task,return_exceptions=True)
            if proc and getattr(proc,"stdout",None):
                with contextlib.suppress(OSError,RuntimeError,ValueError):
                    while await proc.stdout.read(65536):
                        pass

        async def reap():
            reader = asyncio.create_task(drain())
            try:
                if proc:
                    try:
                        await asyncio.wait_for(proc.wait(),.18 if stuck else 1.3)
                    except TimeoutError:
                        with contextlib.suppress(OSError,ProcessLookupError):
                            proc.kill()
                        with contextlib.suppress(Exception):
                            await asyncio.wait_for(proc.wait(),1)
            finally:
                if task and not task.done():
                    task.cancel()
                    await asyncio.gather(task,return_exceptions=True)
                reader.cancel()
                await asyncio.gather(reader,return_exceptions=True)

        cleanup = asyncio.create_task(reap())
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            # A cancelled view must not orphan a worker or unlock roll
            # while that worker is still writing its old selection.
            await cleanup
            raise

    async def pause(self):
        self.invalidate()
        async with self.roll:
            await self._terminate()
        if self.readyState!='live':
            self.events.put_nowait(None)

    def stop(self):
        if self.readyState!="live":
            return
        super().stop()
        self.invalidate()
        self.events.put_nowait(None)
        self.shutdown = asyncio.create_task(self.pause())
