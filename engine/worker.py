"""Disposable image process. It knows no pairing keys or remote addresses.

A driver stall, an unavailable HDMI screen, or a stuck codec must not take
input, audio, access checks or the rendezvous service down with it.
"""
from __future__ import annotations

import sys
from .link import NoFirstFrame, command_lines, payload

def loading(stage):
    if __name__=="__main__":
        sys.stdout.buffer.write(payload(b'S',0,stage))
        sys.stdout.buffer.flush()


# Give progress only for completed imports, never for elapsed time.
loading(b'bootstrap')

import asyncio
import json
import os
import time
loading(b'event-loop')

from . import windows as win
loading(b'win-api')
from .avc import configured_idr
from .camera import Camera
from .capture import open_capture
from .frames import Profile
from .layout import Target


def unpack(request):
    mode = request["mode"]
    local = request.get("localCursor") is True and mode in ("desktop","window")
    if mode=="window":
        hwnd = request["hwnd"]
        app = win.App(hwnd,request["pid"],"","",request["class"])
        if not app.available():
            raise RuntimeError("该窗口已经关闭")
        return Target("window",app=app,local_cursor=local)
    if mode not in ("isolated","desktop"):
        raise RuntimeError("未选择画面")
    panels = win.screens()
    screen = next((p for p in panels if p.name==request["screen"]),None)
    if screen is None or (mode=="isolated" and not win.remote_only(screen,panels)):
        raise RuntimeError("该显示器不可用")
    return Target(mode,panel=screen,local_cursor=local)


def uniform_green(pixels):
    # Test only the current authorized capture. No captured pixel or sample
    # is sent to the control channel, written to disk or retained here.
    if pixels.ndim!=3 or pixels.shape[2]<3 or min(pixels.shape[:2])<2:
        return None
    height,width = pixels.shape[:2]
    grid = pixels[::max(1,height//14),::max(1,width//20),:3]
    lo,hi = int(grid[:,:,1].min()),int(grid[:,:,1].max())
    return bool((95<=lo<=183 or lo>=230) and hi-lo<=14
                and grid[:,:,0].max()<=22 and grid[:,:,2].max()<=22)


def emit(kind, ticket, body, *args):
    stream = sys.stdout.buffer
    stream.write(payload(kind,ticket,body,*args))
    stream.flush()


def debug(event):
    if os.environ.get('DIANNOW_DIAG')=='1':
        print('media',round(time.perf_counter(),3),event,file=sys.stderr,flush=True)


class Pump:
    def __init__(self):
        from .video import Video
        self.active = True
        self.current = 0
        self.wanted = 0
        self.input = None
        self.target = None
        self.jobs = set()
        self.video = Video(lambda:self.active)
        self.next_job = None
        self.changing = asyncio.Lock()
        self.started = time.perf_counter()
        self.broken = False
        self.queue_ms = 0.
        self.size_seen = self.selection = None
        self.renew_task = self.check_task = None
        self.renewed = 0
        self.last_layers = None
        self.media_timer = win.MediaTimer()

    def background(self, fn):
        task = asyncio.create_task(fn)
        self.jobs.add(task)
        task.add_done_callback(self.jobs.discard)
        return task

    async def prepare(self, entry):
        async with self.changing:
            sid = entry["ticket"]
            wanted = lambda:self.active and sid in (self.wanted,self.current)
            if sid!=self.wanted:
                return
            fresh = None
            try:
                emit(b'S',sid,b'prepare')
                debug('prepare')
                config = Profile(entry["tier"],entry["hz"])
                target = None
                if entry["mode"]=="camera":
                    fresh = Camera(wanted,entry.get("enhance",False))
                    fresh.start()
                    deadline = time.monotonic()+4
                    while wanted() and not fresh.box.closed and not fresh.box.latest and time.monotonic()<deadline:
                        await asyncio.sleep(.04)
                    if not fresh.box.latest:
                        raise RuntimeError("摄像头正忙或本机未授权")
                else:
                    target = await asyncio.to_thread(unpack,entry)
                    emit(b'S',sid,b'target')
                    debug('target')
                    fresh = await open_capture(target,config.hz,wanted,avoid=entry.get("avoid",""))
                if not wanted():
                    return
                emit(b'S',sid,b'capture')
                debug('captured')
                previous,self.input = self.input,fresh
                self.target = target
                self.current = sid
                self.selection = entry
                self.size_seen = None
                self.broken = False
                self.media_timer.update(True)
                self.video.profile(config)
                self.video.switch(fresh.box,entry["mode"])
                fresh = None
                if previous:
                    self.background(previous.end())
            except Exception as exc:
                if sid==self.wanted:
                    message = str(exc) if isinstance(exc, RuntimeError) else "初始化画面失败"
                    emit(b"E",sid,dict(error=message[:84],retry=isinstance(exc,NoFirstFrame)))
            finally:
                if fresh:
                    await fresh.end()

    async def images(self):
        idx = 0
        seen = 0
        decoder = None
        while self.active:
            packet = await self.video.recv()
            # AMF releases picture N only on submission N+1. At idle this can
            # take hundreds of milliseconds. Transport packets are paced by
            # *availability*, not by a codec PTS that still describes N. Keep
            # the codec delay as a separate measurement, never as network jitter.
            now = time.perf_counter()
            tick = round(now*90000)
            self.queue_ms = max(0., (now-self.video.base-packet.pts/90000)*1000)
            idx += 1
            codec = self.video.sending_codec
            identity = (self.current,self.video.era,codec.headers)
            encoded = codec.headers.normalize(bytes(packet))
            # A source renewal, encoder reopen and preview hand-off may all
            # keep the same ticket. Never cross one on an unconfigured IDR.
            if identity!=decoder or packet.is_keyframe:
                if not configured_idr(encoded):
                    decoder = None
                    self.video.request_key()
                    if packet.is_keyframe:
                        if self.video.on_rescue:
                            self.video.rescue_epoch = self.video.rescue_number = -1
                        else:
                            self.video.reset.set()
                    continue
                if identity!=decoder:
                    decoder = identity
                    self.describe()
                    # Send another complete entry point after decoder setup.
                    if seen:
                        asyncio.get_running_loop().call_later(.40,self.confirm_decoder,identity)
                    seen = self.current
            # stdout is an inherited private pipe. The parent consumes each packet
            # immediately and enforces its queue limit before forwarding to RTP.
            born = self.video.rescue_born if self.video.on_rescue else self.video.primary_born
            # V records use the optional sequence field to carry the time
            # between capture and packet availability. No extra pipe writes.
            marker = idx if born is None else 0x80000000 | max(0,min(0x7fffffff,round((now-born)*1e6)))
            mark = self.video.rescue_mark if self.video.on_rescue else self.video.primary_mark
            if self.last_layers!=(self.current,mark):
                self.last_layers = self.current,mark
                emit(b"L",self.current,b"",mark)
            emit(b"V",self.current,encoded,marker,tick)
            self.size_report()

    def confirm_decoder(self, identity):
        if (self.active and self.input and not self.input.box.closed and
                identity==(self.current,self.video.era,self.video.sending_codec.headers)):
            self.video.request_key()

    def size_report(self, *, repeat=False):
        if not self.target or not self.target.app or not self.input:
            return False
        proof = self.input.box.confirmation()
        if not proof:
            return False
        w,h,at = proof
        signature = (self.current,w,h)
        if repeat or self.size_seen!=signature:
            self.size_seen = signature
            emit(b"D",self.current,dict(w=w,h=h,at=at))
        return True

    async def verify_size(self, sid, since, expected):
        # The dimensions are a property of capture, not of a slow encoder.
        limit = time.perf_counter()+1.25
        while self.active and sid==self.current and sid==self.wanted and time.perf_counter()<limit:
            proof = self.input.box.confirmation() if self.input else None
            if proof and proof[2]>=since and proof[:2]==expected:
                self.size_report(repeat=True)
                return
            await asyncio.sleep(.035)

    async def renew(self, sid, req):
        # Recheck exactly the selected target. Keep feeding the existing
        # encoder until the replacement supplies a verified picture.
        def current():
            return self.active and sid==self.current
        fresh = None
        ok = False
        try:
            if (not current() or sid!=self.wanted or not self.selection
                    or self.selection["mode"]=="camera" or self.changing.locked()):
                return
            async with self.changing:
                target = await asyncio.to_thread(unpack,self.selection)
                if not current() or sid!=self.wanted:
                    return
                fresh = await open_capture(target,self.video.output.hz,current)
                if not current() or sid!=self.wanted or fresh.box.closed or not fresh.box.latest:
                    return
                previous, self.input = self.input, fresh
                stack = getattr(previous.box,"layers",None) if previous else None
                if stack and stack.plan and target.app:
                    self.layers(stack.plan)
                self.target = target
                self.broken = False
                self.size_seen = None
                self.video.switch(fresh.box,target.mode,same_source=True)
                fresh = None
                self.renewed += 1
                ok = True
                if previous:
                    self.background(previous.end())
        except (PermissionError,ValueError,RuntimeError,OSError):
            pass
        finally:
            if current():
                emit(b'R',sid,dict(id=req,ok=ok))
            if fresh:
                await fresh.end()

    def check_closed(self):
        if self.input and self.input.box.closed and not self.broken:
            self.broken = True
            # No window titles, exception text or process identifiers on the wire.
            reason = self.input.box.failure
            code = reason if reason in ("OSError","ValueError","RuntimeError","MemoryError") else "closed"
            emit(b"X",self.current,dict(cause=code))

    def describe(self):
        src = self.input
        if not src:
            return
        m = self.video.metrics()
        m.update(sameSourceRefresh=self.renewed,workerTimerMs=self.media_timer.interval,encoderLagMs=round(self.queue_ms,1),backend='WindowDC' if getattr(src,'direct',False) else src.backend,sourceClock=src.box.serial,
                 observations=src.box.observations,sourceState=src.box.state())
        pic = src.box.latest
        if pic:
            m.update(sourceHeight=int(pic.pixels.shape[0]),sourceWidth=int(pic.pixels.shape[1]))
        emit(b"M",self.current,m)

    async def counters(self):
        last = time.perf_counter()
        while self.active:
            await asyncio.sleep(.20)
            if self.input and not self.broken:
                self.check_closed()
                now = time.perf_counter()
                if now-last>=.95:
                    self.describe()
                    last = now

    async def release_window(self, ticket, serial):
        # This is only for a lost window. A stale command must never release
        # a newer selection or turn a camera into an idle capture.
        if (not ticket or self.current!=ticket or self.wanted!=ticket or
                not self.selection or self.selection.get("mode")!="window"):
            return
        self.current = self.wanted = 0
        self.media_timer.update(False)
        for job in (self.renew_task,self.check_task):
            if job and not job.done():
                job.cancel()
        async with self.changing:
            source,self.input = self.input,None
            self.target = self.selection = self.size_seen = None
            self.queue_ms = self.renewed = 0
            self.broken = False
            if source is None:
                return
            await asyncio.gather(source.end(),self.video.release_source())
            # Wait for outstanding closes too. A stalled driver causes the
            # owner to retire this worker instead of accepting a partial stop.
            if self.jobs:
                await asyncio.gather(*tuple(self.jobs),return_exceptions=True)
            emit(b"I",ticket,b"",serial)

    def layers(self, cmd):
        if (self.input is None or self.current!=cmd.get("ticket") or self.current!=self.wanted
                or not self.selection or self.selection["mode"]!="window"):
            return
        from .layers import LayerStack
        box = self.input.box
        if not getattr(box,"layers",None):
            box.layers = LayerStack(self.input)
        box.layers.update(cmd)

    async def commands(self):
        async for line in command_lines(sys.stdin.fileno()):
            if not self.active or not line:
                break
            cmd = json.loads(line)
            action = cmd["op"]
            if action=="end":
                break
            if action=="select":
                ticket = cmd["ticket"]
                self.wanted = ticket
                for task in (self.renew_task,self.check_task):
                    if task:
                        task.cancel()
                emit(b'S',ticket,b'queued')
                self.next_job = self.background(self.prepare(cmd))
            elif action=="layers":
                self.layers(cmd)
            elif action=="releaseWindow":
                await self.release_window(cmd["ticket"],cmd["serial"])
            elif action=="confirm" and cmd["ticket"]==self.current:
                if self.check_task:
                    self.check_task.cancel()
                self.check_task = self.background(self.verify_size(self.current,cmd["since"],(cmd["w"],cmd["h"])))
            elif action=="renew" and cmd["ticket"]==self.current:
                if not self.renew_task or self.renew_task.done():
                    self.renew_task = self.background(self.renew(self.current,cmd["id"]))
            elif action=="stopRenew" and cmd["ticket"]==self.current and self.renew_task:
                self.renew_task.cancel()
            elif action=="profile":
                self.video.profile(Profile(cmd["tier"],cmd["hz"]))
                if self.input and self.input.backend=="Camera":
                    self.input.box.fps = min(self.input.box.fps,30)
                    self.input.enhancement = bool(cmd.get("enhance"))
            elif action=="decoder" and self.current==cmd.get("ticket") and self.input:
                probe = cmd.get("probe")
                item = self.input.box.newest
                if type(probe) is int and item is not None and not self.input.box.closed:
                    green = uniform_green(item.pixels)
                    if green is not None:
                        emit(b"G",self.current,dict(probe=probe,green=green))
                self.video.reset.set()
                self.video.request_key()
            elif action=="key":
                self.video.request_key()
            elif action=="burst":
                self.video.congestion()
            elif action=="capacity" and self.current==cmd.get("ticket"):
                self.video.capacity(cmd.get("performance"),cmd.get("busy"))
            elif action=="backpressure":
                self.video.backpressure()
            elif action=="quality":
                self.video.feedback(cmd["report"],cmd["rtt"])
            elif action=="cancel" and cmd["ticket"]==self.wanted:
                self.wanted = self.current

    async def main(self):
        # A never-used import reserve waits here in a blocking read. No clock,
        # capture, input device or command loop runs before the one-shot handoff.
        if os.environ.get("DIANNOW_WAIT_FOR_SESSION")=="1":
            if os.read(sys.stdin.fileno(),1)!=b"Y":
                return
            win.InteractivePriority().update(True)
        emit(b'S',0,b'ready')
        tasks = [asyncio.create_task(r()) for r in (self.images,self.counters,self.commands)]
        try:
            done,_ = await asyncio.wait(tasks,return_when=asyncio.FIRST_COMPLETED)
            for t in done:
                t.result()
        finally:
            debug('closing')
            self.active = False
            self.media_timer.update(False)
            self.video.stop()
            if self.input:
                await self.input.end()
            for job in (*tuple(self.jobs),*tasks):
                job.cancel()


if __name__=="__main__":
    if os.environ.get("DIANNOW_WAIT_FOR_SESSION")!="1":
        win.InteractivePriority().update(True)
    win.enable_dpi()
    # Report actual import boundaries before capture has been requested. A
    # slow machine can spend several seconds loading the codec and GPU DLLs.
    emit(b'S',0,b'codec')
    pump = Pump()
    emit(b'S',0,b'native')
    # Some Windows numeric DLLs consult CRT stream state on first load.
    # Initialize before the first blocking pipe read in the command thread.
    import numpy
    emit(b'S',0,b'capture-api')
    import windows_capture
    try:
        asyncio.run(pump.main())
    except Exception as exc:
        debug(type(exc).__name__)
        # Never print frame data onto the protocol pipe.
        os._exit(3)
