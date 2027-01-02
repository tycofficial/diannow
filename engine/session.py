"""One authorized page. The data connection survives capture and codec replacement."""
from __future__ import annotations

import asyncio
import contextlib
import hmac
import os
import secrets
import time

from . import RELEASE, mic_policy, window_exit, windows as win
from .access import TICKET,decrypt,encrypt,raw
from .advisor import make_pairing_verifier,round_token,verify_and_stamp_pairing
from .channels import Files,deliver,human,read
from .connection import stage
from .controls import InputDesk
from .frames import Profile,Pressure
from .ice import answer,observe_handshake,peer,record_negotiation,route_stats
from .layout import Target,Viewport
from .negotiation import digest
from .power import Emergency,shutdown
from .signal import DOMAINS
from .sound import Audio
from .stream import Stream
from .presence import devices, identify
from .window_group import WindowGroup


class Session:
    def __init__(self, host, device, key, page, client):
        self.peer_id = client
        self.connection = None
        self.cold_owner = None
        self._first_frame_timed = False
        self.answer_digest = None
        self.authenticated = False
        self.slot,self.form,self.display_name = 0,"",""
        self.signing_in = False
        self.adopted = False
        self.pending_park = None
        self.host,self.device,self.key,self.page = host,device,key,page
        self.owner = secrets.token_hex(12)
        self.channels = {}
        self.layout = host.layout
        self.epoch = host.guard.epoch
        self.created = self.activity = self.verified = time.monotonic()
        self.joined = None
        self.ended = False
        self.transport_lost = False
        self.closed = asyncio.Event()
        self.tasks = set()
        self.operation = asyncio.Lock()
        self.control_pending = 0
        self.want_video = False
        self.hidden = False
        self.needs_selection = False
        self.changing = False
        self.sizing = None
        self.video = Stream(self.can_send,self.broken)
        self.video.reserve = getattr(host,"reserve",None)
        self.video.confirm_surface = self.confirm_surface
        self.video.on_layers = self.present_layers
        self.layer_number = 0
        self.audio = Audio(host.router,self.owner,lambda: self.control() and not self.hidden and not self.needs_selection,
                           speaker_allowed=lambda: not self.host.power.active)
        self.pc = peer(self.video,self.audio)
        self.pc.on("connectionstatechange",self.ice_update)
        self.pc.on("iceconnectionstatechange",self.ice_update)
        self.video.on("ended",lambda:self.terminal("video"))
        self.audio.on("ended",self.audio_ended)
        self.pc.on("datachannel",self.attach)
        self.files = Files(self)
        self.emergency = Emergency()
        self.permissions = {}
        self.target = None
        self.selected = None
        self.tier = Profile()
        self.explicit_high = False
        self.window_choices,self.launchers = {},{}
        self.input = InputDesk(self.can_input)
        self.queued_inputs = []
        self.moving_window = False
        self.last_error = self.last_repair = self.last_notice = 0.
        self.stats = {}
        self.rx = {}
        self.feedback_at = self.feedback_ticket = 0
        self.return_late = False
        self.throttled_at = -1e9
        self.issues = 0
        self.retry_at = 0.
        self.pending_repair = False
        self.recovery_receipt = None
        self.recovery_number = 0
        self.silent_interval = 9.
        self.last_seen_source = 0
        self.last_watch = self.created
        self.late_watch = -1e9
        self.catch_up = 0.
        self.viewer_check = None
        self.last_progress = self.created
        self.last_cursor = None
        self.last_frame = 0.
        self.watch = self.run(self.monitor())
        self.watch.add_done_callback(self.monitor_ended)

    @property
    def flow(self):
        return getattr(getattr(self,"connection",None),"flow",0)

    def monitor_ended(self, job):
        if not self.ended:
            self.run(self.close())

    def run(self, future):
        task = asyncio.create_task(future)
        self.tasks.add(task)

        def completed(job):
            self.tasks.discard(job)
            if not job.cancelled() and job.exception():
                self.host.note("session-job",type(job.exception()).__name__)

        task.add_done_callback(completed)
        return task

    def preparing_login(self):
        # Only the signed offer from an existing pairing can enter this path.
        # It may import the codec, but cannot choose a source or send media.
        return (not self.ended and not self.transport_lost and not self.hidden
                and self.device.startswith("d-") and self.epoch==self.host.guard.epoch
                and self.host.guard.mode=="control" and not self.host.power.parked
                and self.pending_park is None and self.pc.connectionState not in ("failed","closed"))

    async def prime_login(self):
        def retire_cold():
            owner = getattr(self,"cold_owner",None)
            if owner is not None:
                self.cold_owner = None
                video = getattr(self,"video",None)
                if video is not None and getattr(video,"cold_owner",None)==owner:
                    video.cold_owner = None
                reserve = getattr(self.host,"reserve",None)
                if reserve is not None and hasattr(reserve,"cancel_cold"):
                    reserve.cancel_cold(owner)

        if not self.preparing_login() or not await asyncio.to_thread(self.host.store.valid,self.device,self.key):
            retire_cold()
            return
        if not self.preparing_login() or self.authenticated:
            if not self.authenticated:
                retire_cold()
            return
        previous = getattr(self.host,"preparing",None)
        if previous and previous is not self and not previous.ended and not previous.authenticated:
            return
        self.host.preparing = self
        try:
            await self.video.preload(self.preparing_login,lifetime=7.)
        finally:
            if getattr(self.host,"preparing",None) is self:
                self.host.preparing = None

    async def negotiate(self, sdp):
        paired = self.device.startswith("d-")
        warm = bool(getattr(getattr(self.host,"reserve",None),"entry",None))
        if paired and warm:
            self.run(self.prime_login())
        result = await answer(self.pc,sdp,getattr(self.host,"servers",DOMAINS),paired=paired)
        self.answer_digest = digest(result)
        record_negotiation(self,sdp,result,paired=paired)
        # Do not contend with ICE for a cold CreateProcess on a busy PC.
        # Still overlap codec import with the network round trip and login.
        if paired and not warm:
            self.run(self.prime_login())
        return result

    async def authenticate(self, msg):
        """Only this RPC may run before both pairing and channel validation."""
        try:
            rid, ticket = msg["id"],msg["ticket"]
            if type(rid) is not int or not isinstance(ticket,str) or not TICKET.fullmatch(ticket):
                raise ValueError()
            secret = self.key
            route = self.peer_id,self.host.store.host,self.device,ticket
            request = decrypt(secret,msg["box"],"ask",*route)
            if not self.answer_digest or request.get("answer")!=self.answer_digest:
                raise PermissionError()
            result = await self.host.exchange.dispatch(self.peer_id,self.device,secret,request)
            result["answer"] = self.answer_digest
            if self.ended:
                return
            new_verify = None
            link = getattr(self,"connection",None)
            if link is not None and (result.get("accepted") is True or ("secret" in result and "handle" in result)):
                auth_handle = result["handle"] if "secret" in result else self.device
                auth_key = raw(result["secret"],32) if "secret" in result else self.key
                if (("secret" in result or link.verify_fn is None)
                        and isinstance(auth_handle,str) and auth_handle.startswith("d-")):
                    store = getattr(self.host,"store",None)
                    if store is not None:
                        ok, stamp = await asyncio.to_thread(verify_and_stamp_pairing,store,auth_handle,auth_key)
                        if ok:
                            new_verify = make_pairing_verifier(store,auth_handle,link.guard,stamp)
                        else:
                            link.disqualify()
            if self.ended:
                return
            payload = encrypt(secret,result,"reply",*route)
            if not deliver(self.channels.get("control"),dict(id=rid,ok=True,data=dict(box=payload))):
                raise ConnectionError()
            if request.get("action")=="hello" and "image" in result:
                stage(self,"pairing")
            if "error" in result and self.device.startswith("d-") and getattr(self,"connection",None):
                self.connection.disqualify()
            if result.get("accepted") is True or ("secret" in result and "handle" in result):
                if "secret" in result:
                    self.device,self.key = result["handle"],raw(result["secret"],32)
                self.authenticated = True
                self.epoch = self.host.guard.epoch
                self.activity = self.verified = time.monotonic()
                identify(self,None)
                self.host.note("authorized",ms=round((self.activity-self.created)*1000))
                if getattr(self,"connection",None):
                    self.connection.authorize(round_key=round_token(self.device,self.page),verify_fn=new_verify)
                stage(self,"authorized")
                if self.host.guard.mode=="locked" or self.host.power.parked:
                    stage(self,"paused")
                self.host.schedule_media()
                if self.control():
                    self.run(self.video.preload(self.control))
        except Exception as exc:
            if getattr(self,"connection",None):
                self.connection.disqualify()
            self.host.note("login-error",type(exc).__name__)
            self.run(self.close())
        finally:
            self.signing_in = False

    def ice_update(self):
        observe_handshake(self)
        status = self.pc.connectionState
        if status=="connected" and self.joined is None:
            self.joined = self.activity = time.monotonic()
            self.host.note("connected",ms=round((self.joined-self.created)*1000))
            if not self.authenticated:
                stage(self,"channel")
        if status in ("closed","failed") or self.pc.iceConnectionState in ("closed","failed"):
            self.terminal("ice")

    def audio_ended(self):
        if self.ended or self.transport_lost:
            return
        ctl = self.channels.get("control")
        if (not self.authenticated or not ctl or ctl.readyState!="open" or
                self.video.readyState!="live" or self.pc.connectionState in ("closed","failed") or
                self.pc.iceConnectionState in ("closed","failed")):
            self.terminal("audio")
            return
        # An audio sender can stop before an ICE state event. An isolated
        # sound failure must never be allowed to tear down a working desktop.
        self.host.note("audio-ended","isolated",flow=getattr(getattr(self,"connection",None),"flow",0),
                       controlAgeMs=round((time.monotonic()-self.activity)*1000))
        self.send(dict(event="audioEnded"))
        self.run(self.audio.set("desktop",False))

    def terminal(self, reason):
        # A released video sender cannot be repaired by restarting capture.
        if self.ended or self.transport_lost:
            return
        self.transport_lost = True
        self.host.note("transport-ended",reason,flow=getattr(getattr(self,"connection",None),"flow",0),
                       controlAgeMs=round((time.monotonic()-getattr(self,"activity",time.monotonic()))*1000))
        self.run(self.close())

    def current(self):
        return (self.authenticated and not self.ended and not self.transport_lost
                and self.host.guard.epoch==self.epoch)

    def control(self):
        return self.current() and self.host.guard.mode=="control" and not self.host.power.parked and self.pending_park is None

    def can_input(self):
        # Resizing the very same authenticated app need not interrupt typing.
        # A real source switch, first image, lock or worker loss is different.
        stable = not self.changing or (self.sizing is not None and self.sizing is self.target)
        return stable and self.control() and not self.hidden and self.want_video and bool(self.video.accepted)

    def can_send(self):
        if not self.current() or self.pending_park is not None or self.hidden or self.host.power.parked or not self.want_video:
            return False
        return self.control() or (self.host.guard.mode=="view" and self.selected=="isolated")

    def state(self):
        target = self.target
        active = target.mode if target and self.want_video else "off"
        status = dict(build=RELEASE,access=self.host.guard.mode,power=self.host.power.info(),view=active,
                      frameTicket=getattr(self.video,"accepted",0),
                      localCursor=bool(getattr(self.video,"local_cursor",False)),
                      devices=devices(self),chooseSource=self.needs_selection,
                      highPriority=self.host.high_priority(),
                      revision=self.host.guard.epoch,pending=self.epoch!=self.host.guard.epoch,
                      switching=self.changing,hidden=self.hidden,tier=self.tier.tier,hz=self.tier.hz,
                      independent=bool(target and target.detached),video=self.video.metrics(),
                      link=self.stats,micBlocked=mic_policy.is_blocked(self),**self.audio.report())
        if self.control() and self.can_send() and self.audio.output and self.rx.get("movie"):
            status["timing"] = self.video.marks.relative_to(self.audio.marks)
        if self.control() and target and target.app:
            status["window"] = target.app.title
        return status

    def send(self, data):
        return (self.authenticated and not self.ended and not self.transport_lost
                and deliver(self.channels.get("control"),data))

    def confirm_surface(self,probe,green):
        if self.can_send() and not self.changing:
            self.send(dict(event="decoderCheck",probe=probe,green=green))

    def present_layers(self,ticket,mark,stamp=None):
        if not self.control() or not self.want_video or self.hidden or ticket!=self.video.accepted:
            return
        group = getattr(self.target,"group",None)
        if mark and (not group or not group.present(ticket,mark)):
            return
        popup = bool(mark and any(not r.ime and group.shown(i) for i,r in enumerate(group.layers)))
        self.send(dict(event="layers",mark=mark,popup=popup,rtp=stamp))

    async def follow_windows(self, now):
        target = self.target
        if not target or not target.app or self.changing or not self.can_input():
            return
        ticket = self.video.accepted
        group = getattr(target,"group",None)
        if group is None:
            group = target.group = WindowGroup(target.app)
        if now-group.checked<.055:
            return
        group.checked = now
        try:
            sample = await asyncio.to_thread(group.inspect)
        except (OSError,RuntimeError,ValueError):
            return
        if (self.target is not target or self.changing or not self.can_input()
                or ticket!=self.video.accepted or target.group is not group):
            return
        version = self.layer_number%(2**27-1)+1
        plan = group.revise(sample,ticket,version)
        if plan:
            self.layer_number = version
            self.last_cursor = None
            if self.input.buttons or self.queued_inputs:
                self.input.release(pointer_only=True)
                self.queued_inputs.clear()
            self.video.push(plan)

    def status(self):
        self.send(dict(event="state",data=self.state()))

    def notice(self, text):
        if time.monotonic()-self.last_notice>.7:
            self.last_notice = time.monotonic()
            self.send(dict(event="notice",text=text))

    def attach(self, channel):
        label = channel.label
        if label not in ("control","motion","files") or label in self.channels:
            channel.close()
            return
        self.channels[label] = channel
        if label=="files":
            self.files.attach(channel)
            return
        if label=="control":
            channel.on("close",lambda:self.terminal("control"))
        channel.on("message",lambda buf:self.message(buf,label))

    def message(self, data, label):
        if self.ended or self.transport_lost:
            return
        try:
            msg = read(data)
            op = msg["op"]
            if not self.authenticated:
                if label=="control" and op=="auth" and not self.signing_in:
                    self.signing_in = True
                    self.run(self.authenticate(msg))
                elif label=="control" and op=="bye":
                    self.run(self.close())
                return
            if label=="motion" and (op!="pointer" or msg.get("do")!="move"):
                return
            self.activity = time.monotonic()
            if label=="control" and not self.adopted and op!="bye":
                # A request after the authentication reply confirms handover.
                self.host.adopt(self)
                self.adopted = True
            if op=="ping":
                self.send(dict(event="pong",stamp=msg.get("stamp")))
            elif op=="visible":
                if self.connection:
                    self.connection.received(self,msg)
            elif op=="stats":
                clean = {k:v for k,v in msg.items() if k in ("seq","ice","decode","fps","buffer","age","loss",
                         "dropped","received","bitrate","freeze","width","height","latency","pli","fir","nack","keys",
                         "arrived","presented","assembly","freezeTotal","freezeMs")
                         and Pressure.number(v,1e9)}
                clean["movie"] = msg.get("movie") is True
                if clean["movie"]:
                    for key in ("syncLead","syncOffset"):
                        value = msg.get(key)
                        if type(value) is int and -900<=value<=900:
                            clean[key] = value
                seq = clean.get("seq")
                if type(seq) is not int or seq<=self.rx.get("seq",0):
                    return
                self.feedback_at = self.activity
                self.feedback_ticket = getattr(self.video,"accepted",0)
                if getattr(self,"connection",None):
                    self.connection.received(self,clean,legacy=True)
                self.rx = clean
                self.confirm_recovery(clean,self.activity)
                if self.viewer_check:
                    self.confirm_viewer(clean,self.activity)
                self.video.feedback(clean,self.stats.get("rtt",0.))
            elif op in ("key","pointer"):
                self.viewer_input(msg)
            elif op=="refresh":
                if self.can_send():
                    self.video.request_key()
                    if (msg.get("decoder") is True and self.video.accepted and not self.changing
                            and self.activity-getattr(self,"decoder_refresh",-10.)>
                            (4 if getattr(self,"decoder_ticket",0)==self.video.accepted else .6)):
                        self.decoder_refresh = self.activity
                        self.decoder_ticket = self.video.accepted
                        cmd = dict(op="decoder",ticket=self.video.accepted)
                        probe = msg.get("probe")
                        if type(probe) is int and 0<probe<=2147483647:
                            cmd["probe"] = probe
                        self.video.push(cmd)
                        self.host.note("decoder-refresh","surface")
                    elif msg.get("restart") is True:
                        self.viewer_stalled(self.activity)
            elif op=="bye":
                self.host.note("viewer-left",flow=getattr(getattr(self,"connection",None),"flow",0))
                stage(self,"leaving")
                self.run(self.close())
            else:
                rid = msg.get("id")
                if type(rid) is not int:
                    return
                if self.control_pending>=14:
                    self.send(dict(id=rid,ok=False,error="请求过多，请稍等"))
                else:
                    self.control_pending += 1
                    self.run(self.rpc(msg,self.host.guard.epoch))
        except Exception as exc:
            if label!="motion":
                self.notice(human(exc))

    def deliver_input(self,target,msg,start):
        group = getattr(target,"group",None)
        if group:
            group.note(msg)
        self.input.handle(target,msg)
        if msg.get("ack"):
            self.send(dict(event="input",seq=msg.get("seq"),cost=round((time.perf_counter()-start)*1000,2)))

    def viewer_input(self,msg):
        start = time.perf_counter()
        seq = msg.get("seq")
        if msg.get("do")=="clear":
            # A move on the unordered lane can trail a reliable Esc/blur.
            # Input.release resets the normal per-drag sequence counter.
            if type(seq) is int:
                self.motion_floor = max(seq,getattr(self,"motion_floor",-1))
            self.queued_inputs.clear()
            self.input.release()
            return
        if msg.get("do")=="move":
            if type(seq) is int and seq<=getattr(self,"motion_floor",-1):
                return
            if "frameTicket" in msg and msg["frameTicket"]!=self.video.accepted:
                return
        if not self.can_input() or (self.changing and msg["op"]!="key"):
            return
        if not self.moving_window and not self.input.reveal_plan(self.target,msg):
            self.deliver_input(self.target,msg,start)
            return
        if len(self.queued_inputs)>=56:
            self.queued_inputs.clear()
            self.input.release()
            self.notice("操作过快，请重试")
            return
        if (self.queued_inputs and msg.get("do")=="move"
                and self.queued_inputs[-1][1].get("do")=="move"):
            self.queued_inputs.pop()
        self.queued_inputs.append((self.target,msg,start,self.input.revision))
        if not self.moving_window:
            self.moving_window = True
            self.run(self.position_inputs())

    async def position_inputs(self):
        try:
            while self.queued_inputs:
                target,msg,start,revision = self.queued_inputs.pop(0)
                def current():
                    return self.target is target and self.input.revision==revision and self.can_input()
                if not current():
                    continue
                try:
                    plan = self.input.reveal_plan(target,msg)
                    if plan:
                        await self.input.reveal(target,plan,current)
                    if current():
                        self.deliver_input(target,msg,start)
                except Exception as exc:
                    self.input.release()
                    self.notice(human(exc))
        finally:
            self.moving_window = False

    async def rpc(self, msg, epoch):
        rid = msg["id"]
        try:
            if msg.get("op")=="aiUsage":
                def check_usage():
                    if self.ended or getattr(self,"transport_lost",False):
                        return False
                    if (epoch!=self.host.guard.epoch or self.pending_park is not None
                            or not getattr(self,"authenticated",True)
                            or getattr(getattr(self.host,"power",None),"parked",False)
                            or not self.control()):
                        raise PermissionError()
                    return True
                if not check_usage():
                    return
                from . import usage as ai_usage
                data = await ai_usage.dispatch(self,msg)
                if not check_usage():
                    return
            else:
                async with self.operation:
                    if self.ended:
                        return
                    if epoch!=self.host.guard.epoch:
                        raise PermissionError()
                    if self.pending_park is not None:
                        await self.finish_park()
                    data = await self.command(msg)
                    if epoch!=self.host.guard.epoch:
                        raise PermissionError()
            self.send(dict(id=rid,ok=True,data=data if data is not None else {}))
        except Exception as exc:
            if self.ended or getattr(self,"transport_lost",False):
                return
            if getattr(self,"authenticated",True):
                self.send(dict(id=rid,ok=False,error=human(exc)))
            # No titles, arguments, file names or keyboard data in diagnostics.
            kind = msg.get("op")
            scope = kind if kind in ("view","quality","fit","windowAction","windows","monitors","audio") else "other"
            detail = {}
            if scope=="audio" and msg.get("role") in ("mic","desktop","speaker"):
                detail = dict(role=msg["role"],enabled=msg.get("enabled") is True)
                if type(getattr(exc,"errno",None)) is int:
                    detail["code"] = exc.errno
            self.host.note("rpc-error",type(exc).__name__,operation=scope,**detail)
        finally:
            self.control_pending -= 1

    def catalogue(self, items, snapshots=None):
        entries = window_exit.register_catalogue(self,items,snapshots)
        return [dict(ref=entry.ref,title=entry.app.title,app=entry.app.name,
                     minimized=bool(win.minimized(entry.app.hwnd)),
                     selected=bool(self.target and self.target.app and self.target.app.hwnd==entry.app.hwnd),
                     **entry.describe())
                for entry in entries]

    async def rejoin(self, packet):
        """Accept one ordinary replacement offer from this paired tab only."""
        if (not self.can_input() or not self.device.startswith("d-") or not isinstance(packet,dict)
                or packet.get("type")!="OFFER" or packet.get("dst")!=self.host.store.host
                or "src" in packet):
            raise PermissionError()
        payload = packet["payload"]
        meta = payload["metadata"]
        cid = payload["connectionId"]
        if (meta.get("handle")!=self.device or not isinstance(cid,str)
                or not cid.startswith("mc_") or not TICKET.fullmatch(cid[3:])):
            raise PermissionError()
        msg = decrypt(self.key,meta["box"],"ask",self.peer_id,self.host.store.host,self.device,cid[3:])
        if msg.get("action")!="negotiate" or msg.get("page")!=self.page:
            raise PermissionError()
        # The regular exchange validates the device again, applies quotas and
        # coalesces a matching retry. It never forwards a page-supplied route.
        reply = await self.host.exchange.incoming(dict(type="OFFER",src=self.peer_id,payload=payload))
        if (not self.control() or self.hidden or not reply or reply.get("type")!="ANSWER"
                or reply.get("dst")!=self.peer_id or reply["payload"].get("connectionId")!=cid):
            return None
        self.host.note("direct-rejoin")
        return reply["payload"]

    async def command(self, req):
        op = req["op"]
        if op=="state":
            identify(self,req.get("form"),req.get("deviceLabel"))
            await mic_policy.on_identified(self)
            profile = req.get("initialProfile")
            if (isinstance(profile,dict) and self.current() and self.target is None
                    and not self.want_video and not self.changing):
                self.video.local_cursor = req.get("localCursor") is True
            if getattr(self,"connection",None):
                self.connection.classify(req)
            # No source exists on first contact, so applying the negotiated
            # limits here cannot resize a monitor or begin capture.
            if (isinstance(profile,dict) and self.current() and not self.hidden
                    and self.target is None and not self.want_video and not self.changing
                    and self.host.guard.mode in ("view","control") and not self.host.power.parked):
                await self.quality(profile)
                return dict(self.state(),profileAccepted=True)
            return self.state()
        if op=="hide":
            stage(self,"paused")
            if getattr(self,"connection",None):
                reason = req.get("reason")
                self.host.note("viewer-paused",reason if reason in ("background","stalled") else "unknown",
                               flow=self.connection.flow)
            self.hidden = True
            await self.suspend(restore=False)
            return self.state()
        if op=="power":
            if not self.current() or self.host.guard.mode!="control":
                raise PermissionError()
            return await self.host.set_power(req["mode"],self)
        if op=="view":
            return await self.choose(req)
        if op=="quality":
            if not self.current() or self.host.guard.mode=="locked":
                raise PermissionError()
            return await self.quality(req)
        if not self.control():
            raise PermissionError()
        if op=="rejoin":
            return await self.rejoin(req.get("offer"))
        if op=="windows":
            items = await asyncio.to_thread(win.windows)
            if not self.control():
                raise PermissionError()
            related = window_exit.related_self_pids(self)
            snapshots = await asyncio.to_thread(window_exit.snapshot_items,items,related)
            if not self.control():
                raise PermissionError()
            return self.catalogue(items,snapshots)
        if op=="windowClose":
            return await window_exit.close_window(self,req)
        if op=="windowEndPrepare":
            return await window_exit.prepare_end(self,req)
        if op=="windowEndConfirm":
            return await window_exit.confirm_end(self,req)
        if op=="windowEndCancel":
            return window_exit.cancel_end(self,req)
        if op=="apps":
            if not self.launchers or req.get("refresh"):
                items = await asyncio.to_thread(win.start_items)
                self.launchers = {secrets.token_hex(10):(name,path) for name,path in items}
            return [dict(ref=k,title=v[0]) for k,v in self.launchers.items()]
        if op=="open":
            item = self.launchers.get(req["ref"])
            if not item or not item[1].is_file() or not self.control():
                raise ValueError("应用列表已变化，请刷新")
            await asyncio.to_thread(os.startfile,str(item[1]))
            return dict(title=item[0])
        if op in ("aiUsage","aiWorkspace"):
            from . import usage as ai_usage
            return await ai_usage.dispatch(self,req)
        if op=="monitors":
            panels = await asyncio.to_thread(win.screens)
            return [p.describe() for p in panels if p.name!=self.layout.created]
        if op=="fit":
            return await self.resize(req)
        if op=="windowAction":
            target = self.target
            if not target or not target.app or not target.app.available():
                raise RuntimeError("请先选择应用窗口")
            hwnd = target.app.hwnd
            action = req.get("action")
            group = getattr(target,"group",None)
            if action=="closePopup":
                popup = group.foremost_popup() if group else None
                if (not popup or not self.can_input() or self.changing or group.ticket!=self.video.accepted
                        or type(req.get("mark")) is not int or req["mark"]!=group.painted
                        or not group.shown(group.layers.index(popup)) or not popup.live()
                        or popup.app.hwnd==hwnd or not win.enabled(popup.app.hwnd)):
                    raise RuntimeError("当前弹窗已发生变化，请重试")
                if not win.post(popup.app.hwnd,0x10,0,0):
                    raise RuntimeError("窗口没有接受关闭请求")
            elif action=="focus":
                win.activate(group.key_app().hwnd if group else hwnd)
            elif action in ("maximize","restore"):
                win.show_async(hwnd,3 if action=="maximize" else 9)
            elif action=="minimize":
                await self.choose(dict(mode="desktop"),minimize=target)
            else:
                raise ValueError()
            return {}
        if op=="grant":
            purpose = req["purpose"]
            if purpose not in ("camera","speaker") or not self.host.exchange.gate.accessories.take(self.device):
                raise ValueError("请稍后再试")
            authorized = await asyncio.to_thread(self.host.store.check_accessory,req.pop("password",None))
            if not authorized or not self.control():
                raise ValueError("附加功能密码不正确")
            self.permissions[purpose] = time.monotonic()+300
            return dict(validFor=300)
        if op=="audio":
            role = req["role"]
            enabled = req.get("enabled") is True
            if role=="desktop" and enabled and getattr(self.audio,"readyState","live")!="live":
                raise RuntimeError("声音通道已断开，画面仍可操作。重新连接可恢复声音。")
            if role=="speaker" and enabled:
                self.require("speaker")
                if self.host.power.active:
                    raise RuntimeError("静音模式下不能向电脑扬声器发送声音")
            if role=="mic":
                return await mic_policy.handle_audio(self,enabled)
            await self.audio.set(role,enabled)
            return self.audio.report()
        if op=="enhance" and self.target and self.target.mode=="camera":
            self.video.enhance = req.get("value") is True
            self.video.profile(self.tier)
            return dict(enhanced=self.video.enhance)
        if op=="powerOffPrepare":
            return self.emergency.prepare()
        if op=="powerOffConfirm":
            if self.emergency.confirm(req.get("token")) and self.control():
                await asyncio.to_thread(shutdown)
            return {}
        raise ValueError("不支持的操作")

    def require(self, purpose):
        if self.permissions.get(purpose,0)<=time.monotonic():
            raise ValueError("请先验证附加功能密码")

    async def quality(self, req):
        config = Profile(str(req["tier"]),req["hz"])
        before = self.explicit_high
        self.explicit_high = req.get("explicit") is True and config.tier in ("1440","2160")
        self.tier = config
        target = self.target
        if (target and target.mode=="desktop" and self.control() and self.want_video and
                before!=self.explicit_high and target.panel.primary):
            panel = await asyncio.to_thread(self.layout.desktop,self.owner,high=self.explicit_high)
            if panel.panel!=target.panel:
                return await self.choose(dict(mode="desktop"))
            target.help = panel.help
        self.video.profile(config)
        return dict(tier=config.tier,hz=config.hz,tip=target.help if target else "")

    async def choose(self, req, *, minimize=None):
        if self.host.power.parked or not self.current() or self.host.guard.mode=="locked":
            raise PermissionError()
        old = self.target
        mode = req["mode"]
        resume = mode=="resume"
        if resume:
            if self.needs_selection and self.host.guard.mode=="control":
                raise RuntimeError("原窗口不可用，请选择其他窗口或返回桌面。")
            mode = old.mode if old else "desktop"
        if self.host.guard.mode=="view":
            mode = "isolated"
        elif mode=="isolated":
            mode = "desktop"
        if mode not in ("desktop","window","camera","isolated"):
            raise ValueError("没有此模式")
        self.input.release()
        self.changing = True
        self.hidden = False
        prev_mode,self.selected = self.selected,mode
        prev_video,self.want_video = self.want_video,True
        self.host.schedule_media()
        chosen = None
        started = time.monotonic()
        if getattr(self,"connection",None):
            self.connection.preparing(req.get("confirmDisplay") is True,switching=bool(old is not None and not resume))
        self.send(dict(event="switch",step="source",mode=mode))
        try:
            if mode=="camera":
                self.require("camera")
                chosen = Target("camera")
            elif mode=="window":
                app = old.app if resume and old else self.window_choices.get(req.get("ref"))
                if not app or not app.available():
                    raise RuntimeError("窗口已关闭或列表已更新")
                layout = Viewport.parse(req["viewport"],self.tier.tier) if "viewport" in req else old.view if resume else None
                if not layout:
                    raise ValueError("请选择窗口大小")
                chosen = await asyncio.to_thread(self.layout.application,self.owner,app,layout,self.control)
            else:
                index = req.get("screen",0)
                if resume and old and old.panel and not old.panel.primary:
                    index = old.panel.number
                chosen = await asyncio.to_thread(self.layout.desktop,self.owner,
                            view_only=mode=="isolated",high=self.explicit_high and self.control(),index=index)
            if not self.can_send() or not chosen.permitted(self.host.guard.mode):
                raise PermissionError()
            self.send(dict(event="switch",step="frame",mode=mode))
            info = await self.video.select(chosen,self.tier)
            if not self.can_send():
                raise PermissionError()
            self.target = chosen
            if chosen.app:
                chosen.group = WindowGroup(chosen.app)
            if not resume:
                self.needs_selection = False
            self.pending_repair = False
            self.issues = 0
            self.last_progress = time.monotonic()
            self.last_seen_source = 0
            self.last_frame = round((self.last_progress-started)*1000,1)
            self.recovery_receipt = None
            self.silent_interval = 9.
            self.host.note("first-frame",ms=self.last_frame,mode=mode,request="resume" if resume else "view",
                           flow=getattr(getattr(self,"connection",None),"flow",0),
                           prepared=bool(getattr(self.video,"prepared",False)))
            if not getattr(self,"_first_frame_timed",False):
                self._first_frame_timed = True
                self.host.note("join-timing","first-frame",
                               flow=getattr(getattr(self,"connection",None),"flow",0),
                               ms=max(0,round(self.last_frame)),
                               prewarmed=bool(getattr(self.video,"prepared",False)))
            if getattr(self,"connection",None):
                self.connection.sent(self)
            if ((not old or resume) and self.control() and mode in ("desktop","window")
                    and getattr(self.video,"reserve",None)):
                self.video.reserve.start(self.video.worker_module)
            if old and old is not chosen and old.app:
                await asyncio.to_thread(self.layout.release,self.owner,old,
                                        minimize_if=self.control if old is minimize else None)
            if mode!="desktop" and self.explicit_high:
                await asyncio.to_thread(self.layout.release_resolution,self.owner)
            return dict(mode=mode,video=info,tip=chosen.help,independent=chosen.detached,elapsed=self.last_frame,
                        frameTicket=getattr(self.video,"accepted",0))
        except Exception:
            if chosen and chosen.app and chosen is not old:
                await asyncio.to_thread(self.layout.release,self.owner,chosen)
            self.selected = prev_mode
            self.want_video = prev_video
            if not self.video.accepted and not (self.want_video and old):
                await self.video.pause()
                await asyncio.to_thread(self.layout.release_resolution,self.owner)
            raise
        finally:
            self.changing = False
            # broken() ignores in-flight switches. Schedule restoration only
            # after we have put back the previous selection and cleared its flag.
            if self.want_video and old and self.target is old and not self.video.accepted:
                self.broken("select")
            self.status()

    async def finish_positions(self, target):
        # Stop admitting new pointer coordinates, but let a point followed
        # by typing reach the old geometry in order. A hung window gets one
        # short grace interval. Stale coordinates are never replayed.
        until = time.monotonic()+.25
        while self.moving_window and time.monotonic()<until and self.can_input():
            await asyncio.sleep(.009)
        if self.moving_window or self.input.buttons:
            revision = self.input.revision
            held,self.queued_inputs = self.queued_inputs,[]
            self.input.release(pointer_only=True)
            for original,msg,start,version in held:
                if (msg["op"]=="key" and original is target and self.target is target
                        and version==revision and self.can_input()):
                    self.deliver_input(target,msg,start)

    async def resize(self, req):
        target = self.target
        if not target or not target.app or not self.can_send():
            raise RuntimeError("请先打开应用窗口")
        viewport = Viewport.parse(req["viewport"],self.tier.tier)
        verify = req.get("verify") is True and viewport==target.view
        if verify:
            actual = target.rect()
            captured = self.video.data.get("sourceWidth"),self.video.data.get("sourceHeight")
            exact = viewport.matches(actual)
            bounds = self.video.bounds
            size = actual.width,actual.height
            confirmed = (bounds and bounds[0]==self.video.accepted and bounds[1:3]==size
                         and 0<=time.perf_counter()-bounds[3]<1.5)
            if exact and (confirmed or captured==size):
                if not viewport.pixels:
                    self.video.request_key()
                return dict(tip="",independent=target.detached)
        if viewport!=target.view or verify:
            self.sizing = target
            self.changing = True
            self.send(dict(event="fitting",active=True))
            try:
                await self.finish_positions(target)
                if not self.can_send() or self.target is not target:
                    raise PermissionError()
                before = target.rect()
                since = time.perf_counter()
                if not verify or not exact:
                    await asyncio.to_thread(self.layout.application,self.owner,target.app,viewport,self.control)
                if not self.can_send() or self.target is not target:
                    raise PermissionError()
                after = target.rect()
                size = after.width,after.height
                if verify:
                    self.host.note("window-fit","matched" if viewport.matches(after) else "limited",
                                   ms=round((time.perf_counter()-since)*1000))
                old = self.video.data
                captured = old.get("sourceWidth"),old.get("sourceHeight")
                if size!=(before.width,before.height) or captured!=size:
                    # Observe fresh capture reads, even when the pixels stop
                    # moving or the hardware encoder is still switching sizes.
                    followed = await self.video.settled(size,since)
                    if not followed and self.can_send() and self.target is target:
                        followed = await self.video.renew(2.25)
                        self.host.note("fit-renew","ready" if followed else "pending",
                                       ms=round((time.perf_counter()-since)*1000))
                    if not self.can_send() or self.target is not target:
                        raise PermissionError()
                    # Resolution changes already open the encoder with an
                    # independent frame. Avoid a second one on a healthy path.
                    if not followed:
                        await self.video.select(target,self.tier)
                    self.last_progress = time.monotonic()
                    self.last_seen_source = 0
                else:
                    self.video.request_key()
            finally:
                self.sizing = None
                self.changing = False
                self.send(dict(event="fitting",active=False,frameTicket=self.video.accepted))
                if self.target is target and not self.video.accepted:
                    self.broken("resize")
        return dict(tip="" if verify and viewport.matches(after) else target.help,independent=target.detached)

    def begin_park(self, generation):
        self.pending_park = generation
        if self.authenticated:
            stage(self,"paused")
        self.permissions.clear()
        self.want_video = False
        self.video.invalidate()
        self.files.abort()
        self.input.release()

    async def finish_park(self):
        generation = self.pending_park
        if generation is None:
            return
        await self.suspend()
        if self.pending_park==generation:
            self.pending_park = None

    async def park_generation(self, generation):
        async with self.operation:
            if self.pending_park==generation and not self.ended:
                await self.finish_park()

    async def suspend(self, restore=True, *, window_lost=False):
        ticket = self.video.accepted if window_lost else 0
        self.recovery_receipt = None
        self.want_video = False
        self.video.invalidate()
        self.input.release()
        self.files.abort()
        self.pending_repair = False
        release = (self.video.release_window(ticket,lambda:self.control() and not self.hidden)
                   if ticket else self.video.pause())
        await asyncio.gather(release,self.audio.pause(),return_exceptions=True)
        if restore:
            await asyncio.to_thread(self.layout.release,self.owner)
            self.target = self.selected = None
        self.status()

    def access_changed(self):
        if self.epoch==self.host.guard.epoch:
            return
        stage(self,"paused")
        self.want_video = False
        self.video.invalidate()
        self.input.release()
        self.permissions.clear()
        self.files.abort()
        self.send(dict(event="access",access=self.host.guard.mode,revision=self.host.guard.epoch,pending=True))
        self.run(self.reset_access())

    async def reset_access(self):
        async with self.operation:
            if self.ended or self.epoch==self.host.guard.epoch:
                return
            await self.suspend()
            self.epoch = self.host.guard.epoch
            self.window_choices.clear()
            self.launchers.clear()
            self.send(dict(event="access",access=self.host.guard.mode,revision=self.epoch,pending=False))

    def viewer_stalled(self, now):
        # A refresh sent during a blocked event loop may already be obsolete.
        # The keyframe has been requested. Give the next receiver report one
        # opportunity to confirm actual presentation, without blocking input.
        report = getattr(self,"rx",{})
        current = (getattr(self,"feedback_ticket",0)==self.video.accepted and
                   now-getattr(self,"feedback_at",0)<2.5)
        # A blocked route can release a burst of old "restart" commands
        # while capture and the RTP sender are still advancing. Allow one
        # report after the requested keyframe, never extend the deadline.
        route = (current and now-self.video.last_image<.95 and now-self.video.delivered<.95
                 and not self.video.waiting_key and
                 (report.get("ice",0)>=1000 or report.get("latency",0)>=1000 or
                  (report.get("age",0)>=1500 and report.get("received",1)==0)))
        if (self.video.active and self.video.accepted
                and (route or now-self.last_watch>1.1 or now-self.late_watch<1.5 or
                     now-self.video.last_overload<5)):
            if not self.viewer_check or self.viewer_check[0]!=self.video.generation:
                self.viewer_check = (self.video.generation,now)
                if route:
                    self.host.note("viewer-probe",flow=self.flow,ice=round(report.get("ice",0)),
                                   control=round(report.get("latency",0)))
            return
        self.broken("viewer")

    def confirm_viewer(self, report, now):
        generation,asked = self.viewer_check
        if generation!=self.video.generation:
            self.viewer_check = None
        elif (report.get("fps",0)>0 and report.get("age",1e9)<min(650,1000*(now-asked))
              and self.video.delivered>=asked and not self.video.stalled(now)):
            self.viewer_check = None

    def confirm_recovery(self, report, now):
        receipt = self.recovery_receipt
        if not receipt:
            return
        serial,why,started,finished,ticket = receipt
        if not self.can_send() or self.video.accepted!=ticket or now-finished>20:
            self.recovery_receipt = None
            return
        # Count a new presentation after our own frame handoff, never a later
        # 'view' RPC or the accumulated frame count of the old ticket.
        age = report.get("age")
        if (age is not None and report.get("fps",0)>0 and age<1000*(now-finished)
                and self.video.delivered>finished and not self.video.waiting_key):
            self.recovery_receipt = None
            self.host.note("recover-shown",why,flow=self.flow,serial=serial,ms=round((now-started)*1000),
                           displayedMs=round((now-started)*1000-age))

    def check_return_path(self, now):
        # Viewers send heartbeats even with a stationary mouse. If every
        # inbound message goes quiet, avoid piling more video on that route.
        # No input, authentication, display selection or other viewer changes.
        gap = now-self.activity
        if gap<2:
            self.return_late = False
            return
        if (gap<3.7 or self.return_late or now-self.throttled_at<10
                or not self.feedback_at or self.feedback_ticket!=self.video.accepted
                or not self.video.active or self.changing or not self.can_send()
                or self.selected not in ("window","desktop","isolated")):
            return
        self.return_late = True
        self.throttled_at = now
        self.video.push(dict(op="backpressure"))
        self.video.push(dict(op="burst"))
        self.host.note("feedback-gap",flow=getattr(self.connection,"flow",0),ms=round(gap*1000))

    def check_video(self, now):
        delayed = now-self.last_watch>1.1
        self.last_watch = now
        if delayed:
            self.late_watch = now
            self.video.ease()
        if self.video.stalled(now):
            # Both the pipe consumer and RTP sender share this loop. Give a
            # busy live worker one bounded chance to return a fresh IDR.
            if (delayed or now-self.video.last_overload<5) and self.video.active and self.video.accepted:
                if not self.catch_up:
                    self.catch_up = now+.85
                    self.video.request_key()
                if now<self.catch_up:
                    return
            self.broken("stalled")
            return
        self.catch_up = 0.
        if self.viewer_check:
            generation,asked = self.viewer_check
            if generation!=self.video.generation:
                self.viewer_check = None
            elif now-asked>=1.65:
                self.viewer_check = None
                self.broken("viewer")
                return
        seen = self.video.data.get("observations",0)
        if seen!=self.last_seen_source:
            self.last_progress = now
            self.last_seen_source = seen
        elif now-self.last_progress>getattr(self,"silent_interval",9.):
            self.last_progress = now
            self.broken("silent")
        if seen>3 and self.video.data.get("sourceState")=="motion":
            self.silent_interval = 9.

    def broken(self, why):
        if not self.can_send() or self.pending_repair or self.changing or not self.target:
            return
        if time.monotonic()<self.retry_at:
            return
        self.pending_repair = True
        self.run(self.repair(why,self.target,self.video.generation))

    async def lost_source(self, message):
        window_lost = bool(self.target and self.target.mode=="window" and self.want_video
                           and not self.hidden and self.control())
        if window_lost:
            self.needs_selection = True
        await self.suspend(window_lost=window_lost)
        if self.current() and not self.host.power.parked:
            self.send(dict(event="sourceLost",text=message,revision=self.epoch))

    async def repair(self, why, failed, generation):
        try:
            async with self.operation:
                if not self.can_send() or self.target is not failed or generation!=self.video.generation:
                    return
                if why=="stalled" and not self.video.stalled(time.monotonic()):
                    return
                if why=="first-frame":
                    link = getattr(self,"connection",None)
                    if (self.target.mode=="camera" or not link or link.shown
                            or not link.expect
                            or link.stage!="await-screen" or not link.ticket
                            or link.ticket!=self.video.accepted or link.target is not failed
                            or link.healthy_presentation(self,time.monotonic())):
                        return
                # Windows can stop callbacks on a *healthy* static app. A
                # same-source check leaves the old stream in place until an
                # IDR arrives, so it must never interrupt an active drag or
                # discard the first keystroke after a long pause.
                seamless = (why=="silent" and not self.issues and self.video.active
                            and self.video.accepted and self.target.mode!="camera")
                if not seamless:
                    self.changing = True
                    self.queued_inputs.clear()
                    self.input.release()
                if why!="silent":
                    self.send(dict(event="switch",mode=self.target.mode,step="repair"))
                started = time.monotonic()
                self.recovery_number = getattr(self,"recovery_number",0)+1
                self.recovery_receipt = None
                serial = self.recovery_number
                proof = self.video.evidence() if isinstance(self.video,Stream) else {}
                self.host.note("recover",why,flow=self.flow,serial=serial,mode=self.target.mode,**proof)
                previous = self.video.data.get("backend","")
                target = self.target
                if not target.permitted(self.host.guard.mode):
                    await self.lost_source("独立显示器已断开")
                    return
                if target.app:
                    available = target.app.available()
                    if not available or win.minimized(target.app.hwnd):
                        self.host.note("source-unavailable","minimized" if available else "closed",flow=self.flow,serial=serial)
                        await self.lost_source("应用窗口已关闭或最小化，可另选窗口或返回电脑桌面。")
                        return
                if target.mode=="camera":
                    await self.lost_source("摄像头连接已停止，请重新选择。")
                    return
                # A worker that is still answering can replace just the same
                # capture pool, retaining the sender, audio, and input channel.
                responsive = self.video.active and self.video.accepted and started-getattr(self.video,"last_worker",0)<1.65
                stalled_recovered = None
                if why=="stalled":
                    ticket = self.video.accepted
                    proc = self.video.process
                    before_image = self.video.last_image
                    before_delivered = self.video.delivered
                    def stalled_recovered(now):
                        return (self.can_send() and self.target is failed
                                and bool(ticket) and self.video.accepted==ticket
                                and self.video.generation==generation
                                and proc is not None and self.video.process is proc and self.video.active
                                and getattr(self.video,"closed_ticket",0)!=ticket
                                and (not target.app or (target.app.available() and not win.minimized(target.app.hwnd)))
                                and not self.video.waiting_key
                                and not self.video.stalled(now)
                                and self.video.last_image>before_image and self.video.last_image>=started
                                and self.video.delivered>before_delivered and self.video.delivered>=started)
                renewed = False
                recovered = False
                if responsive and not self.issues and why in ("source","silent","stalled","viewer","first-frame"):
                    if why=="stalled" and self.video.stalled(started):
                        self.video.ease()
                    renewed = await self.video.renew(1.35 if why=="stalled" else 2.1)
                    if renewed and not seamless:
                        end = time.monotonic()+1.25
                        while self.can_send() and time.monotonic()<end:
                            now = time.monotonic()
                            if why=="stalled":
                                if stalled_recovered(now):
                                    break
                            elif not self.video.stalled(now):
                                break
                            await asyncio.sleep(.05)
                        now = time.monotonic()
                        renewed = stalled_recovered(now) if why=="stalled" else not self.video.stalled(now)
                    if not self.can_send() or self.target is not failed:
                        return
                if not renewed and why=="stalled" and stalled_recovered(time.monotonic()):
                    recovered = True
                if not renewed and not recovered and (why in ("process","stalled") or self.issues):
                    self.video.restarts += 1
                    await self.video.pause()
                if not renewed and not recovered and target.mode in ("desktop","isolated") and not seamless:
                    target = await asyncio.to_thread(self.layout.desktop,self.owner,view_only=target.mode=="isolated",
                              high=self.explicit_high,index=0 if target.panel.primary else target.panel.number)
                if not renewed and not recovered:
                    await self.video.select(target,self.tier,avoid=previous if why in ("source","viewer","first-frame") else "")
                if not self.can_send():
                    await self.video.pause()
                    return
                self.target = target
                self.issues = 0
                self.last_progress = finish = time.monotonic()
                self.retry_at = finish+3
                self.viewer_check = None
                self.last_seen_source = self.video.data.get("observations",0)
                if why=="silent":
                    self.silent_interval = min(36.,getattr(self,"silent_interval",9.)*2)
                self.recovery_receipt = (serial,why,started,finish,self.video.accepted)
                self.host.note("recover-ready",why,flow=self.flow,serial=serial,ms=round((finish-started)*1000),
                               action="keep" if recovered else "refresh" if renewed else "select")
                link = getattr(self,"connection",None)
                if link and not link.shown:
                    link.sent(self)
                if why!="silent":
                    self.send(dict(event="resumed",mode=target.mode,frameTicket=self.video.accepted))
        except Exception as exc:
            self.host.note("recover-error",type(exc).__name__,flow=self.flow,operation=why,
                           serial=getattr(self,"recovery_number",0),
                           stage=getattr(self.video,"last_stall",""))
            if why!="silent" and self.can_send():
                self.send(dict(event="repairFailed"))
            self.issues += 1
            self.retry_at = time.monotonic()+min(9,1.7*self.issues)
            if self.issues>=3:
                self.notice("采集未恢复，可重新选择窗口或返回桌面")
        finally:
            self.pending_repair = self.changing = False
            self.status()

    def cursor(self):
        if not self.target or not self.can_input() or self.target.mode=="camera":
            return
        x,y = win.mouse_position()
        if (x,y)==self.last_cursor:
            return
        self.last_cursor = x,y
        try:
            b = self.target.rect()
            group = getattr(self.target,"group",None)
            if group:
                x,y = group.cursor(b,x,y)
            u,v = (x-b.x)/max(1,b.width-1),(y-b.y)/max(1,b.height-1)
            if 0<=u<=1 and 0<=v<=1:
                self.input.hover = (u,v)
                self.send(dict(event="cursor",u=round(u,5),v=round(v,5)))
        except Exception:
            return

    async def monitor(self):
        mark = stats = checked = time.monotonic()
        while not self.ended:
            group = getattr(self.target,"group",None)
            busy = group and (group.layers or time.monotonic()<group.recent)
            await asyncio.sleep((.075 if busy else .25) if self.can_send() else 1)
            now = time.monotonic()
            if self.connection:
                self.connection.check(self,now)
            if not self.authenticated:
                if now-self.created>(166 if self.joined and self.device.startswith('r-') else 26):
                    self.run(self.close())
                    return
                continue
            if now-self.activity>(85 if self.hidden else 28 if self.joined else 21):
                self.run(self.close())
                return
            if now-self.verified>12:
                valid = await asyncio.to_thread(self.host.store.valid,self.device,self.key)
                if not valid:
                    if getattr(self,"connection",None):
                        self.connection.disqualify()
                    self.run(self.close())
                    return
                self.verified = now
            self.input.expire()
            if not self.can_send() or self.changing:
                self.last_watch = now
                self.catch_up = 0.
                self.viewer_check = None
            else:
                if self.target and self.target.app:
                    await self.follow_windows(now)
                self.cursor()
                self.check_return_path(time.monotonic())
                self.check_video(time.monotonic())
                if self.target and now-checked>2.5:
                    checked = now
                    if self.target.panel and not self.target.app:
                        try:
                            panels = await asyncio.to_thread(win.screens)
                        except OSError:
                            self.broken('display')
                            continue
                        if self.target and self.target.panel not in panels:
                            self.video.invalidate()
                            self.broken("display")
                    if self.target and self.target.app:
                        app = self.target.app
                        if not app.available() or win.minimized(app.hwnd):
                            self.broken("source")
            if self.joined and now-mark>=1.25:
                mark = now
                with contextlib.suppress(Exception):
                    self.stats = await route_stats(self.pc)
                self.status()
            if now-stats>=6:
                stats = now
                if self.files.storage.temp and now-self.files.storage.changed>120:
                    self.files.abort()
                if self.want_video:
                    self.host.sample(self)
                if not self.operation.locked():
                    with contextlib.suppress(Exception):
                        await self.audio.inspect()

    async def close(self):
        if self.ended:
            await self.closed.wait()
            return
        self.ended = True
        stage(self,"closed")
        self.input.release()
        cold_cleanup = None
        cold_owner = getattr(self,"cold_owner",None)
        self.cold_owner = None
        reserve = getattr(self.host,"reserve",None)
        if cold_owner is not None and reserve is not None and hasattr(reserve,"cancel_cold"):
            cold_cleanup = reserve.cancel_cold(cold_owner)
        self.video.invalidate()
        self.key = b""
        self.permissions.clear()
        async def end_transport():
            # Send closure before slow Windows audio and encoder shutdown.
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.pc.close(),3)
        try:
            jobs = [end_transport(),self.files.close(),self.audio.close(),self.video.pause()]
            if cold_cleanup is not None:
                jobs.append(asyncio.shield(cold_cleanup))
            await asyncio.gather(*jobs,return_exceptions=True)
            self.video.stop()
            self.run_close_handlers()
            await asyncio.to_thread(self.layout.release,self.owner)
            if self.video.shutdown:
                await asyncio.gather(self.video.shutdown,return_exceptions=True)
        finally:
            self.host.depart(self)
            self.closed.set()

    def run_close_handlers(self):
        for job in tuple(self.tasks):
            if job is not asyncio.current_task():
                job.cancel()
