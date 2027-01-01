"""Per-attempt timing. No peer addresses, form fields, window names or screen data."""
from __future__ import annotations

from itertools import count
import time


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
        self.late = self.shown = self.poked = False
        self.ticket = 0
        self.expect = False
        self.step("request")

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
        self.record(stage,**extra)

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

    def preparing(self, expected):
        if self.shown:
            return
        self.expect = expected
        self.ticket = 0
        self.step("capture")

    def sent(self, session):
        if not self.shown:
            self.ticket = session.video.accepted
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
        else:
            ticket = report.get("ticket")
            if type(ticket) is not int or ticket!=self.ticket:
                return
            ms = report.get("browserMs")
            if type(ms) is not int or not 0<=ms<=3600000:
                return
            self.step("visible",browserMs=ms)
        self.shown = True

    def check(self, session, now):
        if self.shown or self.waiting is not None or self.stage=="closed":
            return
        age = now-self.since
        if self.stage=="await-screen" and age>2.1 and not self.poked and session.can_send():
            self.poked = True
            if self.ticket==session.video.accepted and not session.changing:
                session.video.request_key()
        limit = {"request":3., "answer":5., "channel":3., "authorized":4.,
                 "capture":4., "await-screen":3.}.get(self.stage,5.)
        if age>limit and not self.late:
            self.late = True
            self.record("slow",stageMs=round(age*1000))


def stage(session, name):
    link = getattr(session,"connection",None)
    if link:
        link.step(name)
