"""Retain the user's processor schedule. No sleep timers and no driver changes."""
from __future__ import annotations

import ctypes as c
import datetime as dt
import json
import os
import secrets
import subprocess
import time
from pathlib import Path

from .access import atom
from .endpoints import guid
from .windows import P,U,H,I,W,L,user,kernel,entry

power = c.WinDLL("powrprof")
group = guid("54533251-82be-4824-96c1-47b60b740d00")
maximum = guid("bc5038f7-23e0-4960-96da-33abaf5935ec")
active = entry(power,"PowerGetActiveScheme",U,H,P)
apply = entry(power,"PowerSetActiveScheme",U,H,P)
free = entry(kernel,"LocalFree",P,P)


def scheduled(at):
    day = at.weekday()
    # The working day on which that night started controls the following morning.
    overnight = (day<5 and (at.hour,at.minute)>=(22,30)) or (day in (1,2,3,4,5) and at.hour<8)
    return 5 if overnight else 25


def full_speed_until(state, now):
    """A one-off local deadline, bounded to today and tomorrow."""
    try:
        stamp = (state/"cpu-full-until.local").read_text(encoding="ascii").strip()
        until = dt.datetime.fromisoformat(stamp)
        if (until.tzinfo is None and until.time()==dt.time() and
                now<until<=now+dt.timedelta(days=2)):
            return until
    except (ValueError,OSError,OverflowError):
        pass
    return None


def processor(goal=None):
    slot = P()
    if active(None,c.byref(slot)):
        raise OSError()
    try:
        result = []
        changed = False
        for source in ("AC","DC"):
            query = entry(power,"PowerRead"+source+"ValueIndex",U,H,P,P,P,P)
            value = U()
            if query(None,slot,group,maximum,c.byref(value)):
                raise OSError()
            if goal is not None and value.value!=goal:
                write = entry(power,"PowerWrite"+source+"ValueIndex",U,H,P,P,P,U)
                if write(None,slot,group,maximum,goal):
                    raise OSError()
                changed = True
                value.value = goal
            result.append(value.value)
        if changed and apply(None,slot):
            raise OSError()
        return result
    finally:
        free(slot)


class Emergency:
    def __init__(self):
        self.pending = None

    def prepare(self):
        self.pending = (secrets.token_urlsafe(24),time.monotonic()+18)
        return dict(token=self.pending[0],expires=18)

    def confirm(self, token):
        choice,self.pending = self.pending,None
        if not choice or time.monotonic()>=choice[1] or not isinstance(token,str) or not secrets.compare_digest(choice[0],token):
            raise ValueError("关机确认已失效")
        return True


def shutdown():
    command = Path(os.environ["SystemRoot"])/"System32"/"shutdown.exe"
    subprocess.run([command,"/s","/t","0"],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW,timeout=6,check=True)


class Power:
    def __init__(self, state, router, *, speakers=None):
        self.state = state
        self.speakers = speakers
        self.router = router
        self.active = False
        self.parked = False
        self.limit = None
        self.cpu = (state/"cpu-hours.enabled").is_file()
        self.full_until = full_speed_until(state,dt.datetime.now()) if self.cpu else None
        self.file = state/"pro-quiet"
        self.error = None
        self.sleep_off = (state/"no-sleep.enabled").is_file()

    def info(self):
        return dict(cpuMaxPercent=self.limit,mode="deep" if self.parked else "quiet" if self.active else "normal",
                    sleepDisabled=self.sleep_off,scheduled=self.cpu,error=self.error,
                    fullUntil=self.full_until.isoformat() if self.full_until else None,
                    mutedSpeakers=self.speakers.count if self.speakers else 0,
                    audioWarning=self.speakers.warning if self.speakers else None)

    def restore_due(self):
        return self.full_until is not None and dt.datetime.now()>=self.full_until

    def cycle(self):
        try:
            now = dt.datetime.now()
            goal = scheduled(now) if self.cpu else None
            if self.full_until is not None:
                if now<self.full_until:
                    goal = 100
                else:
                    self.full_until = None
            a,b = processor(goal)
            self.limit = a if a==b else None
            self.error = None
        except OSError:
            self.error = "系统未应用处理器计划"

    def initialize(self):
        self.cycle()
        mode = "normal"
        if self.file.exists():
            mode = self.file.read_text(encoding="ascii").strip()
        elif (self.state/"status.json").is_file():
            try:
                old = json.loads((self.state/"status.json").read_text(encoding="utf-8-sig"))
                quiet = old.get("quietPower",{})
                mode = "deep" if quiet.get("standby") is True else quiet.get("mode","normal")
            except (OSError,ValueError,AttributeError):
                pass
        if mode in ("deep","quiet"):
            self.active,self.parked = True,mode=="deep"
            self.set(mode,screen=False)

    def set(self, mode, *, screen=True):
        if mode not in ("deep","quiet","normal"):
            raise ValueError("请选择有效的模式")
        before = self.active
        if mode!="normal":
            self.router.request(self,0)
        else:
            self.router.release(self,0)
        try:
            atom(self.file,mode.encode("ascii"))
        except OSError:
            if not before and mode!="normal":
                self.router.release(self,0)
            elif before and mode=="normal":
                self.router.request(self,0)
            raise
        self.active = mode!="normal"
        self.parked = mode=="deep"
        if self.speakers:
            self.speakers.apply(self.active)
        if screen and self.active and (not before or self.parked):
            notify = entry(user,"SendNotifyMessageW",I,H,U,W,L)
            notify(0xffff,0x112,0xf170,2)
        return self.info()
