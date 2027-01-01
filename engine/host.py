"""Small idle host: no capture, media codecs, display attachment or camera at boot."""
from __future__ import annotations

import asyncio
import contextlib
import importlib
import os
import time
from pathlib import Path

from . import NAME,RELEASE
from .access import Vault,atom,pack
from .endpoints import Router
from .output import Speakers
from .guard import Guard
from .layout import Layout
from .power import Power
from .reserve import Reserve
from .signal import Broker,Exchange
from .windows import InteractivePriority,MediaTimer,enable_dpi,memory_sample


class Host:
    def __init__(self, state):
        self.path = Path(state)
        self.store = Vault(state)
        self.layout = Layout()
        self.router = Router()
        self.sessions = {}
        self.power = Power(self.path,self.router,speakers=Speakers(self.path))
        self.loop = asyncio.get_running_loop()
        self.guard = Guard(lambda:self.power.active,self.changed)
        self.exchange = Exchange(self.store,self.open,self.note)
        self.broker = Broker(self.exchange)
        self.halt = asyncio.Event()
        self.reserve = Reserve(self)
        self.boot = time.monotonic()
        self.offers = self.answers = self.failures = 0
        self.last = {}
        self.samples = {}
        self.peak = 0.
        self.minimum_mb = 0
        self.last_power_change = None
        self.notes = []
        self.changed_at = 0.
        self.stopfile = self.path / "pro-stop.request"
        self.loaded = None
        self.launch = asyncio.Lock()
        self.energy = asyncio.Lock()
        self.power_generation = 0
        self.priority = InteractivePriority()
        self.media_timer = MediaTimer()

    def note(self, event, reason=None, **extra):
        self.last = dict(at=int(time.time()),event=event)
        if reason:
            self.last["reason"] = reason
        self.last.update(extra)
        if event=="offer":
            self.offers += 1
        if event=="answer":
            self.answers += 1
        if event.endswith("-error"):
            self.failures += 1
        self.notes.append(dict(t=self.last["at"],pid=os.getpid(),ev=event,reason=reason,**extra))
        self.notes = self.notes[-128:]
        self.changed_at = time.monotonic()

    def sample(self, session):
        stats = dict(t=int(time.time()),pid=os.getpid(),ev="performance",**session.video.metrics(),
                     client=session.rx,firstFrameMs=session.last_frame,link=session.stats,
                     loopPeakMs=round(self.peak,1),**session.audio.report())
        self.samples[session.owner] = stats
        self.notes.append(stats)
        self.peak = 0.

    def changed(self, mode):
        if not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self.access,mode)

    def access(self, mode):
        self.note("access",mode)
        if mode!='control':
            self.reserve.discard()
        for s in list(self.sessions.values()):
            if not s.ended and s.authenticated:
                s.access_changed()

    async def set_power(self, mode, origin):
        # Never wait on another session's operation lock while owning energy:
        # a second browser can ask to wake as the first is entering standby.
        async with self.energy:
            if not origin.current() or self.guard.mode!='control':
                raise PermissionError()
            # A burst of identical requests after a stall should not repeat
            # audio device changes or synchronous settings writes.
            if (mode=="normal" and self.last_power_change is not None
                    and time.monotonic()-self.last_power_change<3 and not self.power.active):
                return self.power.info()
            info = await asyncio.to_thread(self.power.set,mode)
            if mode!='normal' and getattr(self,'reserve',None):
                self.reserve.discard()
            self.last_power_change = time.monotonic()
            self.power_generation += 1
            generation = self.power_generation
            sessions = [s for s in self.sessions.values() if not s.ended and s.authenticated]
            # Invalidate every queue synchronously, before any cleanup can yield.
            if mode=="deep":
                for other in sessions:
                    other.begin_park(generation)
            for other in sessions:
                other.send(dict(event="power",power=info))
            for other in sessions:
                if mode=="deep":
                    if other is not origin:
                        other.run(other.park_generation(generation))
                elif self.power.active and other.audio.input and other.audio.input.role=="speaker":
                    await other.audio.set("speaker",False)
            if mode=="deep":
                await origin.finish_park()
            self.note("power",mode)
            return info

    async def open(self, device, key, page, sdp, client):
        async with self.launch:
            waiting = [s for s in self.sessions.values() if not s.authenticated and
                       not s.ended and s.device==device and s.page==page]
            for old in waiting:
                await old.close()
            live = [s for s in self.sessions.values() if not s.ended]
            matching = any(s.device==device and s.page==page for s in live)
            pending = sum(not s.authenticated and s.device.startswith("r-") for s in live)
            if len(live)>=(6 if matching else 5) or (device.startswith("r-") and pending>=2):
                raise RuntimeError("已达到当前主机连接上限")
            if self.loaded is None:
                self.loaded = await asyncio.to_thread(importlib.import_module,"engine.session")
            session = self.loaded.Session(self,device,key,page,client)
            self.sessions[session.owner] = session
        try:
            answer = await session.negotiate(sdp)
            if device.startswith("d-") and not await asyncio.to_thread(self.store.valid,device,key):
                raise PermissionError()
            return answer
        except BaseException:
            await session.close()
            raise

    def adopt(self, session):
        for old in tuple(self.sessions.values()):
            if (old is not session and old.page==session.page and old.device==session.device
                    and not old.ended and old.created<session.created):
                old.run(old.close())

    def high_priority(self):
        return self.priority.live and self.priority.read(self.priority.handle)==self.priority.HIGH

    def schedule_media(self):
        active = (s for s in self.sessions.values() if s.current() and not s.hidden and s.pending_park is None)
        available = not self.power.parked and self.guard.mode!="locked"
        visible = tuple(active) if available else ()
        self.priority.update(bool(visible))
        self.media_timer.update(any(s.want_video for s in visible))

    def depart(self, session):
        self.sessions.pop(session.owner,None)
        self.samples.pop(session.owner,None)
        self.schedule_media()
        self.note("departed")

    def snapshot(self):
        clients = [s for s in self.sessions.values() if s.joined and s.authenticated and not s.ended]
        return dict(name=NAME,build=RELEASE,mediaBuild=RELEASE,pid=os.getpid(),
                    highPriority=self.high_priority(),mediaTimerMs=self.media_timer.interval,
                    minimumMB=self.minimum_mb,registered=self.broker.live,updated=int(time.time()),offers=self.offers,answers=self.answers,
                    lastBrokerRoute="direct",lastSignal=self.last,desktopSessions=len(clients),
                    pendingRequests=len(self.exchange.requests),nativeErrors=self.failures,
                    pendingLogin=sum(not s.authenticated and not s.ended for s in self.sessions.values()),
                    unpackRejected=self.exchange.invalid,lidOpen=self.guard.opened,lidAccess=self.guard.mode,
                    quietPower=self.power.info(),accessoryProtection=self.store.secondary.exists(),
                    passwordLogin=True,videoWorkers=sum(s.video.active for s in clients),
                    streams=list(self.samples.values()),idle=not clients)

    def write(self, status, records):
        log = self.path/"pro-video.log"
        if records:
            if log.exists() and log.stat().st_size>3_500_000:
                log.replace(self.path/"pro-video.previous.log")
            with log.open("ab") as f:
                f.writelines(pack(row)+b"\n" for row in records)
        atom(self.path/"status.json",pack(status))

    async def statistics(self):
        status,records = self.snapshot(),self.notes
        self.notes = []
        with contextlib.suppress(OSError):
            await asyncio.to_thread(self.write,status,records)

    async def observe(self):
        # Independent of status writes. Record long scheduling gaps even if
        # there was no active video session to generate a performance sample.
        recorded = time.monotonic()
        while not self.halt.is_set():
            step = .5 if self.sessions else 2.
            expected = time.monotonic()+step
            await asyncio.sleep(step)
            now = time.monotonic()
            lag = max(0,round((now-expected)*1000,1))
            self.peak = max(self.peak,lag)
            if lag>=750 or now-recorded>=120:
                self.note("host-delay" if lag>=750 else "host-memory",
                          ms=lag,registered=self.broker.live,sessions=len(self.sessions),
                          **memory_sample())
                recorded = now

    def stop_requested(self):
        with contextlib.suppress(OSError):
            return self.stopfile.is_file() and self.stopfile.read_bytes().strip()==str(os.getpid()).encode()
        return False

    async def clocks(self):
        saved = checked = 0
        while not self.halt.is_set():
            active = bool(self.sessions)
            self.schedule_media()
            await asyncio.sleep(.5 if active else 2.)
            now = time.monotonic()
            if await asyncio.to_thread(self.stop_requested):
                self.halt.set()
                return
            if now-checked>=23 or self.power.restore_due():
                checked = now
                await asyncio.to_thread(self.power.cycle)
                if not await asyncio.to_thread(self.store.unchanged):
                    self.note("configuration-changed")
                    self.halt.set()
                    return
            if now-saved>(3 if active else 20) or self.changed_at>saved:
                self.reserve.recover(now)
                await self.statistics()
                saved = now

    async def maintain(self, role, work):
        """A failed local status write or signal loop must not evict an
        authenticated session. Retry only the failed background activity."""
        delay = .55
        while not self.halt.is_set():
            started = time.monotonic()
            try:
                await work()
                failure = "unexpected-return"
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise
                failure = "interrupted"
            except Exception as exc:
                failure = type(exc).__name__
            if self.halt.is_set():
                return
            self.note(role+"-error",failure)
            if time.monotonic()-started>25:
                delay = .55
            try:
                await asyncio.wait_for(self.halt.wait(),delay)
            except TimeoutError:
                delay = min(8.,delay*2)

    async def serve(self):
        self.minimum_mb = self.priority.prepare()
        self.guard.start()
        try:
            await asyncio.to_thread(self.power.initialize)
        except Exception as exc:
            self.note("power-error",type(exc).__name__)
        self.note("start",minimumMB=self.minimum_mb,**memory_sample())
        tasks = [asyncio.create_task(self.maintain(role,job))
                 for role,job in (("status",self.clocks),("broker",self.broker.run),("monitor",self.observe))]
        try:
            await self.halt.wait()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks,return_exceptions=True)
            await self.reserve.close()
            await self.exchange.close()
            await asyncio.gather(*(s.close() for s in list(self.sessions.values())),return_exceptions=True)
            self.media_timer.update(False)
            self.priority.update(False)
            self.guard.stop()
            self.note("exit")
            await self.statistics()


def launch(state):
    import msvcrt
    enable_dpi()
    root = Path(state).resolve(strict=True)
    with (root/"diannow-pro.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:
            return 2

        async def run():
            service = Host(root)
            await service.serve()

        try:
            asyncio.run(run())
        except KeyboardInterrupt:
            pass
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(),msvcrt.LK_UNLCK,1)
    return 0
