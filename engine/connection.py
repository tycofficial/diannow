"""Per-attempt timing. No peer addresses, form fields, window names or screen data."""
from __future__ import annotations

from itertools import count
import os
import time

from .advisor import ALLOWED_STAGES


class _RoundGuard:
    __slots__ = ("disqualified",)

    def __init__(self):
        self.disqualified = False


class Connection:
    serials = count(1)

    def __init__(self, host, paired):
        self.host = host
        self.flow = next(self.serials)
        self.started = self.since = time.monotonic()
        self.paired = paired
        self.origin = "unknown"
        self.cause = "unknown"
        self.waiting = None
        self.user_time = 0.
        self.stage = None
        self.late = self.shown = self.confirmed = self.poked = False
        self.ticket = 0
        self.expect = False
        self.stages = []
        self.admitted = False
        self.authorized = False
        self.disqualified = False
        self.superseded = False
        self.reported = False
        self.switched = False
        self.round_key = None
        self.verify_fn = None
        self.guard = _RoundGuard()
        self.target = None
        self.poked_at = None
        self.recoveries = 0
        self.max_recoveries = 2
        self.stage_recovered = False
        self.poke_after = 2.1
        self.recover_after = 1.5
        self.deadline = 12.0
        self.eligible_since = self.started
        self.eligible_wait = 0.
        self.first_frame_ms = None
        self.browser_ms = None
        self.step("request")

    def admit(self, round_key=None, verify_fn=None):
        self.admitted = True
        if round_key is not None:
            self.round_key = round_key
        if verify_fn is not None:
            self.verify_fn = verify_fn

    def authorize(self, round_key=None, verify_fn=None):
        if self.disqualified:
            return
        now = time.monotonic()
        self.admitted = True
        self.authorized = True
        if not self.paired:
            wait = self.user_time + (now-self.waiting if self.waiting is not None else 0.)
            self.eligible_since = now
            self.eligible_wait = wait
        if round_key is not None:
            self.round_key = round_key
        if verify_fn is not None:
            self.verify_fn = verify_fn

    def disqualify(self):
        self.disqualified = True
        self.guard.disqualified = True

    def supersede(self):
        self.superseded = True

    def eligible(self):
        if self.disqualified or self.superseded or self.reported:
            return False
        return self.authorized or (self.paired and self.admitted)

    def eligible_elapsed(self, now):
        wait = self.user_time + (now-self.waiting if self.waiting is not None else 0.)
        post_wait = max(0., wait-self.eligible_wait)
        return max(0, round((now-self.eligible_since-post_wait)*1000))

    def snapshot(self, trigger, now=None):
        if now is None:
            now = time.monotonic()
        return dict(
            local_time=time.strftime("%Y-%m-%d %H:%M:%S", time.localtime()),
            pid=os.getpid(),
            flow=self.flow,
            stage=self.stage,
            trigger=trigger,
            stages=tuple(self.stages),
            elapsed_ms=self.elapsed(now),
            wall_ms=max(0, round((now-self.started)*1000)),
            stage_ms=max(0, round((now-self.since)*1000)),
            first_frame_ms=self.first_frame_ms,
            browser_ms=self.browser_ms,
            shown=bool(self.confirmed and self.stage != "display-estimate" and trigger != "display-estimate"),
        )

    def emit(self, trigger, now=None):
        if not self.eligible():
            return False
        advisor = getattr(self.host, "advisor", None)
        if advisor is None:
            return False
        self.reported = True
        try:
            snap = self.snapshot(trigger, now=now)
            advisor.submit(snap, round_key=self.round_key, verify=self.verify_fn)
            return True
        except Exception:
            return False

    def elapsed(self, now):
        wait = self.user_time + (now-self.waiting if self.waiting is not None else 0.)
        return max(0,round((now-self.started-wait)*1000))

    def record(self, reason, **extra):
        now = time.monotonic()
        self.host.note("join",reason,flow=self.flow,stage=self.stage,paired=self.paired,
                       origin=self.origin,cause=self.cause,
                       ms=self.elapsed(now),wallMs=round((now-self.started)*1000),**extra)

    def step(self, stage, **extra):
        if self.stage==stage or self.stage=="closed" or (self.shown and stage!="closed"):
            return
        now = time.monotonic()
        if self.waiting is not None:
            self.user_time += now-self.waiting
            self.waiting = None
        if stage in ("pairing","paused"):
            self.waiting = now
        self.stage,self.since = stage,now
        self.late = self.poked = False
        self.poked_at = None
        self.stage_recovered = False
        if stage in ALLOWED_STAGES and (not self.stages or self.stages[-1]!=stage) and len(self.stages)<16:
            self.stages.append(stage)
        if stage=="closed":
            self.target = None
        self.record(stage,**extra)
        if stage=="closed" and not self.shown:
            self.emit("closed",now=now)

    def classify(self, request):
        if self.origin!="unknown":
            return
        value = request.get("connectionKind")
        if value in ("open","reload","manual","retry","automatic","resume","pair"):
            self.origin = value
            detail = request.get("connectionCause")
            if detail in ("channel","network","video","timeout","handshake","media"):
                self.cause = detail
            self.record("kind")

    def preparing(self, expected, *, switching=False):
        if self.shown:
            return
        if switching:
            self.switched = True
        self.expect = expected
        self.ticket = 0
        self.target = None
        self.poked = False
        self.poked_at = None
        self.stage_recovered = False
        self.step("capture")

    def sent(self, session):
        if self.shown or self.stage=="closed":
            return
        last_frame = getattr(session,"last_frame",0.)
        if isinstance(last_frame,(int,float)) and last_frame>0 and self.first_frame_ms is None:
            self.first_frame_ms = max(0,round(last_frame))
        self.target = getattr(session,"target",None)
        self.ticket = getattr(session.video,"accepted",0)
        self.poked = False
        self.poked_at = None
        self.stage_recovered = False
        if self.stage=="await-screen":
            self.since = time.monotonic()
            return
        self.step("await-screen")

    def valid(self, session):
        v = session.video
        return (self.stage=="await-screen" and not self.shown and self.ticket
                and not session.changing and session.can_send() and v.accepted==self.ticket
                and v.handed_ticket==self.ticket)

    def received(self, session, report, *, legacy=False):
        if not self.valid(session):
            return
        if legacy:
            # An older browser only reports an interval's displayed frame rate.
            # Distinguish that weaker evidence from the new visible-frame receipt.
            age = report.get("age")
            if (self.expect or age is None or report.get("fps",0)<=0
                    or age<0 or age>=min(950,(time.monotonic()-self.since)*1000)):
                return
            self.step("display-estimate")
            self.shown = True
            self.emit("display-estimate")
            return
        else:
            ticket = report.get("ticket")
            if type(ticket) is not int or ticket!=self.ticket:
                return
            ms = report.get("browserMs")
            if type(ms) is not int or not 0<=ms<=3600000:
                return
            self.browser_ms = ms
            self.step("visible",browserMs=ms)
            self.shown = True
            self.confirmed = True
            self.emit("visible")

    def healthy_presentation(self, session, now):
        if not self.ticket:
            return False
        video = getattr(session,"video",None)
        if video is None or getattr(video,"accepted",0)!=self.ticket:
            return False
        fb_ticket = getattr(session,"feedback_ticket",0)
        if type(fb_ticket) is not int or fb_ticket!=self.ticket:
            return False
        fb_at = getattr(session,"feedback_at",0.0)
        if type(fb_at) not in (int,float) or fb_at<self.since or now-fb_at>=4.5 or now-fb_at<-0.5:
            return False
        rx = getattr(session,"rx",None)
        if not isinstance(rx,dict):
            return False
        fps = rx.get("fps",0)
        if type(fps) not in (int,float) or fps<=0:
            return False
        age = rx.get("age")
        if type(age) not in (int,float) or age<0:
            return False
        window_ms = min(950.0,max(0.0,(fb_at-self.since)*1000.0))
        if age>=window_ms:
            return False
        if "presented" in rx:
            presented = rx["presented"]
            if type(presented) not in (int,float) or presented<=0:
                return False
        return True

    def check(self, session, now):
        paused = (
            self.waiting is not None
            or self.stage=="paused"
            or getattr(session,"hidden",False)
            or getattr(session,"pending_park",None) is not None
            or getattr(getattr(self.host,"power",None),"parked",False)
            or getattr(getattr(self.host,"guard",None),"mode",None)=="locked"
        )
        if self.shown or paused or self.stage=="closed":
            return
        age = now-self.since
        same_surface = (
            self.stage=="await-screen"
            and getattr(session,"authenticated",False)
            and session.current()
            and session.can_send()
            and not getattr(session,"changing",False)
            and getattr(session,"sizing",None) is None
            and not getattr(session,"hidden",False)
            and getattr(session,"pending_park",None) is None
            and not getattr(getattr(self.host,"power",None),"parked",False)
            and getattr(getattr(self.host,"guard",None),"mode",None)!="locked"
            and bool(self.ticket)
            and self.ticket==getattr(getattr(session,"video",None),"accepted",0)
            and getattr(session,"target",None) is not None
            and self.target is session.target
        )
        if same_surface and age>self.poke_after and not self.poked:
            self.poked = True
            self.poked_at = now
            session.video.request_key()
        elif (same_surface and self.poked and self.poked_at is not None
                and now-self.poked_at>=self.recover_after
                and not self.stage_recovered
                and self.recoveries<self.max_recoveries
                and not getattr(session,"pending_repair",False)
                and now>=getattr(session,"retry_at",0.)
                and self.expect
                and getattr(session.target,"mode",None)!="camera"
                and not self.healthy_presentation(session,now)):
            self.stage_recovered = True
            self.recoveries += 1
            self.record("first-frame-recover",attempt=self.recoveries,stageMs=round(age*1000))
            session.broken("first-frame")
        limit = {"request":3., "answer":5., "channel":3., "authorized":4.,
                 "capture":4., "await-screen":3.}.get(self.stage,5.)
        if age>limit and not self.late:
            self.late = True
            self.record("slow",stageMs=round(age*1000))
            self.emit("slow",now=now)
        if not self.reported and self.eligible_elapsed(now)>=round(self.deadline*1000):
            self.emit("deadline",now=now)


def stage(session, name):
    link = getattr(session,"connection",None)
    if link:
        link.step(name)
