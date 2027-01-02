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
from .advisor import Advisor,make_pairing_verifier,round_token,verify_and_stamp_pairing
from .capacity import Capacity
from .connection import Connection
from .endpoints import Router
from .output import Speakers
from .guard import Guard
from .layout import Layout
from .power import Power
from .reserve import Reserve
from .signal import Broker,Exchange
from .windows import InteractivePriority,MediaTimer,enable_dpi,memory_sample,system_ticks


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
        self.cpu_sample = self.hot_since = None
        self.cpu_busy = None
        self.paced_at = -1e9
        self.capacity = Capacity()
        self.performance = None
        self.measurement_due = asyncio.Event()
        self.minimum_mb = 0
        self.last_power_change = None
        self.notes = []
        self.changed_at = 0.
        self.state_event = asyncio.Event()
        self.stopfile = self.path / "pro-stop.request"
        self.loaded = None
        self.launch = asyncio.Lock()
        self.energy = asyncio.Lock()
        self.power_generation = 0
        self.priority = InteractivePriority()
        self.media_timer = MediaTimer()
        self.advisor = Advisor(self)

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
        if event in ("offer","join","signal-closed","registered","recover","recover-shown","recover-error"):
            self.state_event.set()

    def sample(self, session):
        lag = time.monotonic()-getattr(session,"feedback_at",0)
        fresh = lag<4.5 and getattr(session,"feedback_ticket",0)==session.video.accepted
        stats = dict(t=int(time.time()),pid=os.getpid(),ev="performance",**session.video.metrics(),
                     client=session.rx if fresh else {},firstFrameMs=session.last_frame,link=session.stats,
                     loopPeakMs=round(self.peak,1),frameTicket=session.video.accepted,
                     cpuBusy=self.cpu_busy,cpuPerformance=getattr(self,"performance",None),**session.audio.report())
        if getattr(session,"connection",None):
            stats["flow"] = session.connection.flow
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
        # Exchange calls this only after authenticating an offer and applying
        # its per-device limit. Use a local serial, never a device or page ID.
        connection = Connection(self,device.startswith("d-"))
        try:
            return await self._accept(device,key,page,sdp,client,connection)
        except BaseException:
            connection.step("closed")
            raise

    async def _accept(self, device, key, page, sdp, client, connection):
        token = round_token(device,page)
        paired = isinstance(device,str) and device.startswith("d-")
        pair_stamp = None
        if paired:
            try:
                valid, pair_stamp = await asyncio.to_thread(verify_and_stamp_pairing,self.store,device,key)
            except BaseException:
                connection.disqualify()
                raise
            if not valid:
                connection.disqualify()
                raise PermissionError()
        already_reported = False
        advisor = getattr(self,"advisor",None)
        reserve = getattr(self,"reserve",None)
        verify_paired = None
        cold_owner = None
        prewarmed = False
        session = None
        try:
            async with self.launch:
                waiting = [s for s in self.sessions.values() if not s.authenticated and
                           not s.ended and s.device==device and s.page==page]
                for old in waiting:
                    # Retire only a superseded, unauthenticated attempt. Its
                    # audio/worker cleanup must not hold the global admission lock.
                    old_link = getattr(old,"connection",None)
                    if old_link:
                        reclaimed = False
                        if old_link.reported and advisor is not None and hasattr(advisor,"reclaim_queued"):
                            with contextlib.suppress(Exception):
                                reclaimed = bool(advisor.reclaim_queued(old_link.flow,round_key=token))
                        if old_link.reported and not reclaimed:
                            already_reported = True
                        old_link.supersede()
                    old_owner = getattr(old,"cold_owner",None)
                    if old_owner is not None and reserve is not None and hasattr(reserve,"cancel_cold"):
                        reserve.cancel_cold(old_owner)
                    old.run(old.close())
                if waiting:
                    await asyncio.sleep(0)
                if paired:
                    verify_paired = make_pairing_verifier(self.store,device,connection.guard,pair_stamp)
                    connection.admit(round_key=token,verify_fn=verify_paired)
                    if already_reported:
                        connection.reported = True
                live = [s for s in self.sessions.values() if not s.ended]
                matching = any(s.device==device and s.page==page for s in live)
                pending = sum(not s.authenticated and s.device.startswith("r-") for s in live)
                if len(live)>=(6 if matching else 5) or (device.startswith("r-") and pending>=2):
                    raise RuntimeError("已达到当前主机连接上限")
                need_cold = self.loaded is None
                if (need_cold and paired and reserve is not None and hasattr(reserve,"start_cold")
                        and not connection.disqualified and not connection.superseded):
                    candidate = (connection.flow,object())
                    def cold_verify():
                        if connection.disqualified or connection.superseded:
                            return False
                        return True if verify_paired is None else bool(verify_paired())
                    if reserve.start_cold("engine.worker",candidate,verify=cold_verify):
                        cold_owner = candidate
                        prewarmed = True
                elif not need_cold and reserve is not None and getattr(reserve,"entry",None) is not None:
                    prewarmed = True
                t_import = time.perf_counter()
                try:
                    if need_cold:
                        self.loaded = await asyncio.to_thread(importlib.import_module,"engine.session")
                finally:
                    import_ms = max(0,round((time.perf_counter()-t_import)*1000))
                    import_warm = bool(
                        prewarmed and (cold_owner is None
                                       or (reserve is not None and hasattr(reserve,"has_cold")
                                           and reserve.has_cold(cold_owner)))
                    )
                    self.note("join-timing","import",flow=connection.flow,ms=import_ms,prewarmed=import_warm)
                t_session = time.perf_counter()
                try:
                    session = self.loaded.Session(self,device,key,page,client)
                    session.connection = connection
                    if cold_owner is not None:
                        session.cold_owner = cold_owner
                        video = getattr(session,"video",None)
                        if video is not None:
                            video.cold_owner = cold_owner
                    if not paired:
                        if already_reported:
                            connection.reported = True
                        connection.admit(round_key=token)
                    self.sessions[session.owner] = session
                finally:
                    session_ms = max(0,round((time.perf_counter()-t_session)*1000))
                    session_warm = bool(
                        prewarmed and (cold_owner is None
                                       or (reserve is not None and hasattr(reserve,"has_cold")
                                           and reserve.has_cold(cold_owner)))
                    )
                    self.note("join-timing","session",flow=connection.flow,ms=session_ms,prewarmed=session_warm)
        except BaseException:
            cold_cleanup = (reserve.cancel_cold(cold_owner)
                            if cold_owner is not None and reserve is not None and hasattr(reserve,"cancel_cold")
                            else None)
            if cold_cleanup is not None:
                with contextlib.suppress(BaseException):
                    await asyncio.shield(cold_cleanup)
            raise
        t_negotiate = time.perf_counter()
        try:
            try:
                answer = await session.negotiate(sdp)
            finally:
                negotiate_ms = max(0,round((time.perf_counter()-t_negotiate)*1000))
                video = getattr(session,"video",None)
                neg_warm = bool(
                    getattr(video,"prepared",False)
                    or (cold_owner is not None and reserve is not None and hasattr(reserve,"has_cold")
                        and reserve.has_cold(cold_owner))
                    or (cold_owner is None and prewarmed)
                )
                self.note("join-timing","negotiate",flow=connection.flow,ms=negotiate_ms,prewarmed=neg_warm)
            if paired and not await asyncio.to_thread(self.store.valid,device,key):
                connection.disqualify()
                raise PermissionError()
            if session.ended or session.transport_lost:
                raise ConnectionError("本次连接已结束")
            if connection.stage=="request":
                connection.step("answer")
            return answer
        except PermissionError:
            connection.disqualify()
            cold_cleanup = (reserve.cancel_cold(cold_owner)
                            if cold_owner is not None and reserve is not None and hasattr(reserve,"cancel_cold")
                            else None)
            await session.close()
            if cold_cleanup is not None:
                with contextlib.suppress(BaseException):
                    await asyncio.shield(cold_cleanup)
            raise
        except BaseException:
            cold_cleanup = (reserve.cancel_cold(cold_owner)
                            if cold_owner is not None and reserve is not None and hasattr(reserve,"cancel_cold")
                            else None)
            await session.close()
            if cold_cleanup is not None:
                with contextlib.suppress(BaseException):
                    await asyncio.shield(cold_cleanup)
            raise

    def adopt(self, session):
        advisor = getattr(self,"advisor",None)
        reserve = getattr(self,"reserve",None)
        new_link = getattr(session,"connection",None)
        for old in tuple(self.sessions.values()):
            if (old is not session and old.page==session.page and old.device==session.device
                    and not old.ended and old.created<session.created):
                old_link = getattr(old,"connection",None)
                if old_link:
                    if (old_link.reported and new_link and not new_link.reported
                            and advisor is not None and hasattr(advisor,"reclaim_queued")):
                        with contextlib.suppress(Exception):
                            advisor.reclaim_queued(old_link.flow,round_key=old_link.round_key)
                    old_link.supersede()
                old_owner = getattr(old,"cold_owner",None)
                if old_owner is not None and reserve is not None and hasattr(reserve,"cancel_cold"):
                    reserve.cancel_cold(old_owner)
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
        self.note("departed",flow=getattr(getattr(session,"connection",None),"flow",0))

    def snapshot(self):
        clients = [s for s in self.sessions.values() if s.joined and s.authenticated and not s.ended]
        streams,connections = [],[]
        now = int(time.time())
        for s in tuple(self.sessions.values()):
            if s.ended:
                continue
            flow = getattr(s,"connection",None)
            running = s.can_send() and s.video.active and bool(s.video.accepted)
            sample = self.samples.get(s.owner)
            if (running and sample and 0<=now-sample["t"]<=10 and sample.get("videoActive")
                    and sample.get("frameTicket")==s.video.accepted):
                streams.append(sample)
            if flow:
                paused = s.hidden or self.power.parked or self.guard.mode=="locked"
                connections.append(dict(flow=flow.flow,stage="paused" if paused else flow.stage,origin=flow.origin,
                    authorized=s.current(),paused=paused,video=running,shown=bool(flow.shown and running)))
        return dict(name=NAME,build=RELEASE,mediaBuild=RELEASE,pid=os.getpid(),
                    highPriority=self.high_priority(),mediaTimerMs=self.media_timer.interval,
                    minimumMB=self.minimum_mb,registered=self.broker.live,updated=int(time.time()),offers=self.offers,answers=self.answers,
                    lastBrokerRoute="direct",lastSignal=self.last,desktopSessions=len(clients),
                    pendingRequests=len(self.exchange.requests),nativeErrors=self.failures,
                    pendingLogin=sum(not s.authenticated and not s.ended for s in self.sessions.values()),
                    unpackRejected=self.exchange.invalid,lidOpen=self.guard.opened,lidAccess=self.guard.mode,
                    quietPower=self.power.info(),accessoryProtection=self.store.secondary.exists(),
                    passwordLogin=True,videoWorkers=sum(s.video.active for s in clients),
                    streams=streams,connections=connections,spareReady=bool(self.reserve.entry),idle=not clients)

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

    def protect_control(self, now, lag):
        # Share the observer's existing tick. A short CPU spike, a hidden
        # viewer or a pending login alone is not a reason to slow playback.
        active = [s for s in self.sessions.values() if s.can_send() and not s.changing
                  and s.video.active and s.video.accepted]
        if not active:
            self.cpu_sample = self.cpu_busy = self.hot_since = None
            return
        before,self.cpu_sample = self.cpu_sample,system_ticks()
        if not before or not self.cpu_sample or self.cpu_sample[1]<=before[1]:
            return
        idle,total = (a-b for a,b in zip(self.cpu_sample,before))
        self.cpu_busy = max(0,min(100,round(100-100*idle/total,1)))
        if self.cpu_busy<94 or (self.cpu_busy<97 and lag<85):
            self.hot_since = None
            return
        if self.hot_since is None:
            self.hot_since = now
            return
        if now-self.hot_since<1.45 or now-self.paced_at<3.6:
            return
        # A different process can saturate the CPU while AMF, the control
        # loop and the sender all keep up. Do not turn that into a 15 Hz
        # video bottleneck, and never penalize an unaffected second viewer.
        if lag<85:
            active = [s for s in active if not (
                hasattr(s.video,"keeping_up") and s.video.keeping_up(now))]
            if not active:
                return
        # The first warning limits sampling temporarily. Only continued
        # pressure permits the worker to reduce encoded dimensions.
        if now-self.paced_at>8:
            self.note("cpu-pacing",busy=self.cpu_busy,workers=len(active),lagMs=lag)
        self.paced_at = now
        for s in active:
            s.video.ease()

    async def measure_capacity(self):
        # One provider for all viewers. The first query can take a second:
        # never load it on a negotiation, encoder or capture path.
        while not self.halt.is_set():
            await self.measurement_due.wait()
            self.measurement_due.clear()
            if self.cpu_busy is None:
                continue
            sample = await asyncio.to_thread(self.capacity.sample)
            if self.capacity.disabled or self.halt.is_set():
                return
            if self.cpu_busy is None or not sample:
                self.performance = None
                continue
            self.performance,busy = sample
            if self.performance<38 and busy>=89:
                for s in tuple(self.sessions.values()):
                    if (s.can_send() and not s.changing and s.video.active
                            and s.video.accepted and s.video.handed_ticket==s.video.accepted):
                        s.video.push(dict(op="capacity",ticket=s.video.accepted,
                                          performance=self.performance,busy=busy))

    async def observe(self):
        # Independent of status writes. Record long scheduling gaps even if
        # there was no active video session to generate a performance sample.
        recorded = measured = time.monotonic()
        while not self.halt.is_set():
            step = .5 if self.sessions else 2.
            expected = time.monotonic()+step
            await asyncio.sleep(step)
            now = time.monotonic()
            lag = max(0,round((now-expected)*1000,1))
            self.peak = max(self.peak,lag)
            self.protect_control(now,lag)
            if self.cpu_busy is None:
                self.performance = None
            elif (not self.capacity.disabled and now-measured>=.95 and
                  any(s.can_send() and s.video.handed_ticket for s in self.sessions.values())):
                measured = now
                self.measurement_due.set()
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
            # Wake the single status writer on a new attempt. There is no
            # extra polling while idle, and a burst shares the same write.
            try:
                await asyncio.wait_for(self.state_event.wait(),.5 if active else 2.)
                await asyncio.sleep(.045)
            except TimeoutError:
                pass
            self.state_event.clear()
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
        self.advisor.activate()
        self.guard.start()
        try:
            await asyncio.to_thread(self.power.initialize)
        except Exception as exc:
            self.note("power-error",type(exc).__name__)
        self.note("start",minimumMB=self.minimum_mb,**memory_sample())
        tasks = [asyncio.create_task(self.maintain(role,job))
                 for role,job in (("status",self.clocks),("broker",self.broker.run),("monitor",self.observe),
                                  ("capacity",self.measure_capacity))]
        try:
            await self.halt.wait()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks,return_exceptions=True)
            await self.reserve.close()
            await self.exchange.close()
            await asyncio.gather(*(s.close() for s in list(self.sessions.values())),return_exceptions=True)
            await self.advisor.close()
            self.media_timer.update(False)
            self.priority.update(False)
            self.guard.stop()
            if self.capacity.api:
                await asyncio.to_thread(self.capacity.close)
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
