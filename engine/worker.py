"""Disposable image process. It knows no pairing keys or remote addresses.

A driver stall, an unavailable HDMI screen, or a stuck codec must not take
input, audio, access checks or the rendezvous service down with it.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time

from . import windows as win
from .camera import Camera
from .capture import open_capture
from .frames import Profile
from .layout import Target
from .link import NoFirstFrame, command_lines, payload


def unpack(request):
    mode = request["mode"]
    if mode=="window":
        hwnd = request["hwnd"]
        app = win.App(hwnd,request["pid"],"","",request["class"])
        if not app.available():
            raise RuntimeError("该窗口已经关闭")
        return Target("window",app=app)
    if mode not in ("isolated","desktop"):
        raise RuntimeError("未选择画面")
    panels = win.screens()
    screen = next((p for p in panels if p.name==request["screen"]),None)
    if screen is None or (mode=="isolated" and not win.remote_only(screen,panels)):
        raise RuntimeError("该显示器不可用")
    return Target(mode,panel=screen)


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
                self.broken = False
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
        size_run = None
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
            if seen!=self.current:
                debug(('first',packet.size,packet.is_keyframe))
                if not packet.is_keyframe:
                    self.video.request_key()
                    continue
                seen = self.current
                self.describe()
            # stdout is an inherited private pipe. The parent consumes each packet
            # immediately and enforces its queue limit before forwarding to RTP.
            emit(b"V",self.current,self.video.codec.headers.normalize(bytes(packet)),idx,tick)
            # Tell the parent once per stable resize. A stalled renderer can
            # return one transitional frame. Duplicates do not advance series.
            if self.target and self.target.app and self.input:
                image = self.input.box.latest
                if image and image.series>=2:
                    signature = (self.current,image.number-image.series)
                    if size_run!=signature:
                        size_run = signature
                        h,w = image.pixels.shape[:2]
                        emit(b"D",self.current,dict(w=w,h=h,at=image.born))

    def describe(self):
        src = self.input
        if not src:
            return
        m = self.video.metrics()
        m.update(encoderLagMs=round(self.queue_ms,1),backend='WindowDC' if getattr(src,'direct',False) else src.backend,sourceClock=src.box.serial,
                 observations=src.box.observations,sourceState=src.box.state())
        pic = src.box.latest
        if pic:
            m.update(sourceHeight=int(pic.pixels.shape[0]),sourceWidth=int(pic.pixels.shape[1]))
        emit(b"M",self.current,m)

    async def counters(self):
        while self.active:
            await asyncio.sleep(1)
            if self.input and not self.broken:
                if self.input.box.closed:
                    self.broken = True
                    emit(b"X",self.current,dict(error="图像源已停止"))
                self.describe()

    async def commands(self):
        async for line in command_lines(sys.stdin.fileno()):
            if not self.active or not line:
                break
            cmd = json.loads(line)
            action = cmd["op"]
            if action=="end":
                break
            if action=="select":
                self.wanted = cmd["ticket"]
                self.next_job = self.background(self.prepare(cmd))
            elif action=="profile":
                self.video.profile(Profile(cmd["tier"],cmd["hz"]))
                if self.input and self.input.backend=="Camera":
                    self.input.box.fps = min(self.input.box.fps,30)
                    self.input.enhancement = bool(cmd.get("enhance"))
            elif action=="key":
                self.video.request_key()
            elif action=="burst":
                self.video.congestion()
            elif action=="backpressure":
                self.video.backpressure()
            elif action=="quality":
                self.video.feedback(cmd["report"],cmd["rtt"])
            elif action=="cancel" and cmd["ticket"]==self.wanted:
                self.wanted = self.current

    async def main(self):
        emit(b'S',0,b'ready')
        tasks = [asyncio.create_task(r()) for r in (self.images,self.counters,self.commands)]
        try:
            done,_ = await asyncio.wait(tasks,return_when=asyncio.FIRST_COMPLETED)
            for t in done:
                t.result()
        finally:
            debug('closing')
            self.active = False
            self.video.stop()
            if self.input:
                await self.input.end()
            for job in (*tuple(self.jobs),*tasks):
                job.cancel()


if __name__=="__main__":
    win.enable_dpi()
    # Report actual import boundaries before capture has been requested. A
    # slow machine can spend several seconds loading the codec and GPU DLLs.
    emit(b'S',0,b'codec')
    pump = Pump()
    emit(b'S',0,b'native')
    # Some Windows numeric DLLs consult CRT stream state on first load.
    # Initialize before the first blocking pipe read in the command thread.
    import numpy
    import windows_capture
    try:
        asyncio.run(pump.main())
    except Exception as exc:
        debug(type(exc).__name__)
        # Never print frame data onto the protocol pipe.
        os._exit(3)
