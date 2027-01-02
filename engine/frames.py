"""Time, ownership and pressure control for a latest-image video source."""
from __future__ import annotations

import math
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any

CAPS = {"480": (854, 480), "576": (1024, 576), "720": (1280, 720),
        "1080": (1920, 1080), "1440": (2560, 1440), "2160": (3840, 2160)}
RATES = (15, 30, 60, 120)


@dataclass(frozen=True, slots=True)
class Profile:
    tier: str = "1080"
    hz: int = 60

    def __post_init__(self):
        if self.tier not in CAPS or self.hz not in RATES:
            raise ValueError("不支持的画质或帧率")

    def fit(self, width, height, scale=1.):
        if min(width, height) < 2:
            raise ValueError("画面尺寸无效")
        w, h = CAPS[self.tier]
        if height > width:
            w, h = h, w
        ratio = min(1., w/width, h/height)
        if scale<1:
            # A fixed fraction of 4K can still overwhelm a weak link. Apply a
            # pixel budget, with a floor for already small text windows.
            pixels = width*height*ratio**2
            root = math.sqrt(pixels)
            baseline = min(root,math.sqrt(1920*1080))
            edge = max(.5,scale)*baseline
            if scale>.8:
                edge += (scale-.8)*5*(root-baseline)
            budget = max(854*480,edge**2)
            ratio *= min(1.,math.sqrt(budget/pixels))
        return tuple(max(2, int(n*ratio + 1e-7) // 2 * 2) for n in (width, height))


class Rate:
    """One writer. Never call native APIs from a stats reader."""
    def __init__(self):
        self.times = deque(maxlen=480)

    def add(self, at=None):
        self.times.append(time.perf_counter() if at is None else at)

    def hz(self, now=None, span=3.):
        now = time.perf_counter() if now is None else now
        ticks = tuple(self.times)
        if not ticks or now - ticks[-1] > 1:
            return 0.
        visible = [t for t in ticks if t >= now-span]
        if len(visible) < 2:
            return 0.
        return round((len(visible)-1)/max(.15, now-visible[0]), 1)


@dataclass(slots=True, frozen=True)
class Picture:
    number: int
    born: float
    pixels: Any
    series: int = 1


class Latest:
    """One published picture and at most one replacement from a push source."""
    def __init__(self, fps=60, clock=time.perf_counter):
        self.clock = clock
        self.fps = fps
        self.latest: Picture | None = None
        self.deferred: Picture | None = None
        self.same_size = 0
        self.serial = 0
        self.observations = 0
        self.last_check = None
        self.last_tick = None
        self.due = 0.
        self.closed = False
        self.failure = None
        self.ready = threading.Condition()
        self.rate = Rate()
        self.suppressed = 0
        self.limit_until = self.drain_until = -1e9

    def cadence(self, now):
        if now<self.drain_until:
            return min(self.fps,5)
        return min(self.fps,15) if now<self.limit_until else self.fps

    def touch(self):
        """An overlay changed. Reuse the immutable base without a screen read."""
        with self.ready:
            source = self.newest
            if self.closed or source is None:
                return
            now = self.clock()
            self._present(Picture(self.serial+1,now,source.pixels,source.series),now)
            self.ready.notify_all()

    def unchanged(self):
        """A real successful read without a pixel change is not a new image."""
        with self.ready:
            if not self.closed:
                self.observations += 1
                self.last_check = self.clock()
                if self.latest is not None:
                    self.same_size += 1

    def confirmation(self):
        # Count actual capture reads, including unchanged pixels. Encoding
        # another copy of a static image never constitutes a second read.
        with self.ready:
            if self.closed or self.latest is None or self.same_size < 2:
                return None
            h,w = self.latest.pixels.shape[:2]
            return w,h,self.last_check

    @property
    def newest(self):
        return self.deferred or self.latest

    def _present(self, picture, now):
        period = 1/self.cadence(now)
        slack = min(.0045,period*.29)
        self.serial = picture.number
        self.due = max(now - period*.45, min(now+slack, self.due)) + period
        self.latest = picture
        self.deferred = None
        self.rate.add(now)

    def state(self):
        recent = self.latest
        if self.closed or recent is None or self.last_check is None:
            return "waiting"
        now = self.clock()
        if now-self.last_check>1.5:
            return "waiting"
        return "still" if now-recent.born>1.5 else "motion"

    def publish(self, image, tick=None, *, owned=False, retain=False):
        if self.closed:
            return False
        now = self.clock()
        h, w = image.shape[:2]
        if min(h, w) < 2 or max(w, h)>8192 or w*h > 16_777_216:
            return False
        last = self.latest
        period = 1/self.cadence(now)
        slack = min(.0045,period*.29)
        key = (tick, w, h) if tick else None
        if last is not None and ((key is not None and key == self.last_tick)
                or (not retain and now+slack < self.due and last.pixels.shape == image.shape)):
            self.suppressed += 1
            return False
        # WGC's memory belongs to a callback. Only the accepted image is copied.
        frame = image if owned else image.copy(order="C")
        frame.setflags(write=False)
        with self.ready:
            if self.closed:
                return False
            last = self.latest
            same = last is not None and last.pixels.shape==frame.shape
            self.observations += 1
            self.last_check = now
            self.same_size = self.same_size+1 if same else 1
            self.last_tick = key
            picture = Picture(self.serial+1,now,frame,last.series+1 if same else 1)
            if retain and same and now+slack<self.due:
                # WGC may not call us again until the next input. Drop the
                # intermediate copy, never the final change before silence.
                if self.deferred is not None:
                    self.suppressed += 1
                self.deferred = picture
            else:
                self._present(picture,now)
            self.ready.notify_all()
        return True

    def pick(self, after, earliest, latest, interrupt=None):
        """Block on source motion until the next scheduled refresh, on the encoder thread."""
        with self.ready:
            while not self.closed:
                now = self.clock()
                urgent = interrupt is not None and interrupt.is_set()
                if self.deferred is not None and (urgent or now>=min(self.due,latest)):
                    self._present(self.deferred,now)
                item = self.latest
                if item and urgent:
                    return item
                if now >= earliest and item and (item.number > after or now >= latest):
                    return item
                if now >= latest and not item:
                    return None
                wake = earliest if earliest > now else latest
                if self.deferred is not None:
                    wake = min(wake,self.due)
                self.ready.wait(max(.0002, wake-now))
            return None

    def close(self, failure=None):
        with self.ready:
            self.closed = True
            self.failure = self.failure or failure
            self.latest = self.deferred = None
            self.same_size = 0
            self.ready.notify_all()


class Burst:
    """Count distinct video packet requests, not repeated NACKs for one gap."""
    def __init__(self):
        self.start = -1.
        self.last = -1e9
        self.ids = set()

    def record(self, sequence, now):
        if now-self.last<1.6:
            return False
        if now-self.start>.24:
            self.start = now
            self.ids.clear()
        self.ids.add(sequence)
        if len(self.ids)<22:
            return False
        self.ids.clear()
        self.last = now
        return True


class Pressure:
    """Adapt to verified congestion or sustained encoder pressure, never to idle bitrate."""
    def __init__(self):
        self.scale = 1.
        self.base_rtt = None
        self.route_floor = None
        self.queued_reports = 0
        self.route_clear = 0
        self.last_sample = -1
        self.last_update = -1e9
        self.last_change = -1e9
        self.bad = self.good = 0
        self.reason = "原始画质"
        self.assembly = deque(maxlen=4)
        self.assembly_at = -1e9
        self.last_probe = -1e9
        self.cooldown = -1e9
        self.host_local_until = self.host_drain_until = -1e9
        self.route_local_until = self.route_drain_until = -1e9
        self.last_warning = -1e9

    @property
    def local_until(self):
        return max(self.host_local_until, self.route_local_until)

    @local_until.setter
    def local_until(self, value):
        if value > self.local_until:
            self.host_local_until = value
        elif value < self.local_until:
            self.host_local_until = min(self.host_local_until, value)
            self.route_local_until = min(self.route_local_until, value)

    @property
    def drain_until(self):
        return max(self.host_drain_until, self.route_drain_until)

    @drain_until.setter
    def drain_until(self, value):
        if value > self.drain_until:
            self.host_drain_until = value
        elif value < self.drain_until:
            self.host_drain_until = min(self.host_drain_until, value)
            self.route_drain_until = min(self.route_drain_until, value)

    def capacity(self, now, performance, busy):
        # A ~400 MHz episode on a 2.1 GHz laptop can begin before any
        # receiver report. Low frequency by itself is normal when idle.
        if (not self.number(performance,500) or not self.number(busy,100)
                or performance<=0 or performance>=38 or busy<89):
            return False
        self.host_local_until = max(self.host_local_until,now+4.)
        self.host_drain_until = max(self.host_drain_until,now+2.6)
        self.good = 0
        return True

    def backpressure(self, now):
        # A single late scheduler tick limits redundant work only. Require
        # independent evidence on a later tick before reopening the codec.
        if now-self.last_warning<.8:
            return False
        sustained = now-self.last_warning<5
        self.last_warning = now
        # One late callback should not turn into eight seconds of slow
        # interaction. Never shorten a congestion or low-frequency guard.
        self.host_local_until = max(self.host_local_until,now+(4.5 if sustained else 1.8))
        if not sustained:
            return False
        self.cooldown = max(self.cooldown,now+10)
        if self.scale<=.65 or now-self.last_change<5:
            return False
        self.scale = .8 if self.scale>.8 else .65
        self.reason = "编码负载"
        self.bad = self.good = 0
        self.assembly.clear()
        self.last_change = now
        return True

    @staticmethod
    def number(value, maximum):
        return type(value) in (int, float) and math.isfinite(value) and 0 <= value <= maximum

    def congested(self, now):
        # Wait for neither the next receiver-report window nor a completed
        # decode. Severe loss can leave *zero* jitter-buffer samples.
        if self.scale>.5 and now-self.last_probe<4:
            self.cooldown = max(self.cooldown,now+17)
        self.assembly.clear()
        self.bad = self.good = self.route_clear = 0
        self.last_change = now
        self.reason = "网络拥塞"
        changed = self.scale > .5
        self.scale = .5
        return changed

    def _route_recovered(self, now, report, ice, control, baseline, received, age,
                         loss, freeze, quiet, sent, buffered, busy, decoding, slow_encode):
        if slow_encode or buffered or busy or decoding:
            return False
        if not (self.number(ice,60000) and ice>0 and self.number(control,60000) and control>0):
            return False
        ice_limit = min(200.,max(95.,baseline+45.,baseline*1.35))
        control_limit = min(240.,max(120.,baseline+65.,baseline*1.45))
        if ice>ice_limit or control>control_limit:
            return False
        if not (self.number(loss,1e6) and loss==0):
            return False
        if "freeze" in report and not (self.number(freeze,10000) and freeze==0):
            return False
        if "fps" in report and not (self.number(report["fps"],500) and report["fps"]>0):
            return False
        draining = now<max(self.drain_until,self.route_drain_until+1.5)
        age_limit = 650 if quiet or draining else 460
        if not (self.number(age,60000) and age<=age_limit):
            return False
        expected_sent = min(max(0.,sent),5. if draining else 15.)
        return self.number(received,500) and received>=max(.5,.32*expected_sent)

    def update(self, now, report, media_rtt, encode_ms, fps, fresh, sent, pixels=1920*1080):
        seq = report.get("seq")
        if type(seq) is not int or seq <= self.last_sample or now-self.last_update < .45:
            return False
        self.last_sample = seq
        if now-self.last_update > 8:
            self.assembly.clear()
            self.base_rtt = self.route_floor = None
            self.queued_reports = 0
            self.bad = self.good = self.route_clear = 0
        self.last_update = now
        rtt = media_rtt if self.number(media_rtt, 60000) and media_rtt else report.get("ice")
        delay = report.get("buffer")
        loss = report.get("loss")
        decoded = report.get("decode")
        if not self.number(rtt, 60000):
            rtt = 0
        if rtt:
            self.base_rtt = min(self.base_rtt or rtt, rtt)
        queued = rtt > (self.base_rtt or rtt) + max(25, .4*(self.base_rtt or 0))
        lossy = self.number(loss, 1e6) and loss >= 3
        age = report.get("age")
        received = report.get("received")
        quiet = fresh<6 and sent<9 and self.number(received,500) and received>=.5
        starving = (self.number(age,60000) and age>(1100 if quiet else 460)
                    or self.number(received,500) and received<.32*sent)
        if lossy and loss>=24 and starving:
            return self.congested(now)
        # A full send queue can add seconds without losing a single packet.
        # Do not let smoothed RTCP or intentional movie buffering mask a
        # simultaneous rise in the ICE and control round trips. A single
        # slow click, stale RTT or inherently long path is insufficient.
        ice,control = report.get("ice"),report.get("latency")
        if self.number(ice,60000) and ice>0:
            self.route_floor = min(self.route_floor or ice,ice)
        baseline = self.route_floor or 0.
        threshold = max(260,baseline+175,baseline*1.8)
        # The last pong can still show the old 10 ms value during a
        # several-second outage. A freeze plus a large jump over this
        # route's baseline is enough for temporary pacing, not a new
        # resolution, a keyframe burst or a capture restart.
        route_jump = self.number(ice,60000) and baseline>0 and ice>max(1200,baseline*4)
        freeze = report.get("freeze")
        stalled = (self.number(freeze,10000) and freeze>0 or
                   self.number(age,60000) and age>=1500)
        route_paced = False
        if route_jump and stalled:
            self.route_drain_until = max(self.route_drain_until,now+2.6)
            self.route_local_until = max(self.route_local_until,now+3.)
            self.good = self.route_clear = 0
            route_paced = True
        queue = (self.number(ice,60000) and self.number(control,60000)
                 and min(ice,control)>threshold and
                 (sent>=5 or now<self.drain_until or min(ice,control)>max(1000,baseline*3)))
        self.queued_reports = self.queued_reports+1 if queue else 0
        if queue and (self.queued_reports>=2 or min(ice,control)>max(750,baseline*3)):
            # Resolution alone did not unblock multi-second queues. Cut
            # production for that viewer before encoding, never discard
            # packets from an already-encoded reference chain.
            if min(ice,control)>max(700,baseline*2.5):
                self.route_drain_until = max(self.route_drain_until,now+3.5)
            self.route_local_until = max(self.route_local_until,now+4.)
            self.cooldown = max(self.cooldown,now+7.)
            return self.congested(now)
        paced_sent = min(max(0.,sent),5. if now<self.drain_until else 15. if now<self.local_until else max(0.,sent))
        stuck = (stalled
                 or (self.number(age,60000) and age>(1100 if quiet else 460))
                 or (self.number(received,500) and received<.32*paced_sent))
        if queue and stuck:
            # Moderate congestion with both channels elevated and stall
            # evidence trims cadence early without reopening the encoder.
            self.route_local_until = max(self.route_local_until,now+3.)
            self.good = self.route_clear = 0
            route_paced = True
        # A 10–12 Hz closed-lid compositor never reaches 60% of a 60 Hz
        # request. Slow encoding is still costly even at that source rate.
        slow_encode = encode_ms>=max(72.,1100/fps) and (fresh>=2 or sent>=5)
        if slow_encode:
            self.route_clear = 0
            if self.backpressure(now):
                return True
        buffered = self.number(delay, 60000) and delay > 125 and not report.get("movie")
        busy = fresh >= .6*fps and sent < .75*fresh and encode_ms > 950/fps
        decoding = self.number(decoded, 10000) and decoded > 1300/fps and sent > .7*fps
        route_active = now<max(self.route_local_until,self.route_drain_until)
        if route_active and not route_paced:
            if self._route_recovered(now,report,ice,control,baseline,received,age,
                                     loss,freeze,quiet,sent,buffered,busy,decoding,slow_encode):
                self.route_clear += 1
                if self.route_clear>=2:
                    self.route_drain_until = self.route_local_until = -1e9
                    self.route_clear = 0
            else:
                self.route_clear = 0
        else:
            self.route_clear = 0
        cost = report.get("assembly")
        rate = report.get("bitrate")
        # Smoothed media RTT and jitter buffers drain slowly. A series of
        # promptly assembled frames and responsive controls is newer evidence.
        responsive = (self.number(report.get("latency"),60000)
                      and report["latency"]<max(100,(self.base_rtt or 0)+40))
        if not lossy and not starving and responsive and self.number(cost,.24):
            queued = False
        link = (queued and (lossy or buffered)) or (lossy and buffered)
        hurt = link or busy or decoding
        self.bad = self.bad+1 if hurt else 0
        # Smoothed RTCP RTT can remain high after the control channel is
        # responsive again. Require real decoder progress before stepping up.
        clear = not queued or responsive
        self.good = self.good+1 if not hurt and clear and not lossy and not starving and not route_paced else 0
        if now-self.assembly_at>3.5:
            self.assembly.clear()
        if (not lossy and not starving and not route_paced and self.number(cost,4) and self.number(rate,1e5)
                and rate>.3 and now-self.last_change>1.3):
            self.assembly.append(min(cost,1.))
            self.assembly_at = now
        elif quiet:
            self.assembly.clear()
        if now-self.last_change < 5:
            return False
        if self.bad >= 3 and self.scale > .65:
            self.scale = .8 if self.scale == 1 else .65
            self.reason = "网络拥塞" if link else "解码负载" if decoding else "编码负载"
        elif self.good >= 5 and self.scale < 1:
            # Estimate headroom from real packet assembly, without sending
            # probe traffic. Filter a single delayed or compressed interval.
            load = sorted(self.assembly)[-2] if len(self.assembly)>=3 else None
            if load is not None and load>.30:
                return False
            if now<max(self.cooldown,self.local_until):
                return False
            # Larger-than-HD sources use a finer ramp beyond the HD budget.
            # One successful 540p interval cannot prove a 4K path.
            large = pixels>1920*1080*1.08
            roomy = not large and load is not None and load<.455*self.scale**2
            if roomy:
                self.scale = 1.
            elif self.scale < .65:
                self.scale = .65
            elif self.scale < .8:
                self.scale = .8
            elif large:
                step = .05 if pixels>2560*1440 else .10
                self.scale = min(1.,round(self.scale+step,2))
            else:
                self.scale = 1.
            self.last_probe = now
            self.reason = "恢复画质" if self.scale < 1 else "原始画质"
        else:
            return False
        self.assembly.clear()
        self.bad = self.good = 0
        self.last_change = now
        return True


class SampleClock:
    """One sampling deadline, independent of encode completion and RTP delivery."""
    def __init__(self):
        self.next = 0.
        self.last = 0.
        self.serial = 0
        self.flush = 0
        self.idle = 0
        self.changed_at = None
        self.sparse = False

    def bounds(self, now, hz, urgent=False, *, busy=False, draining=False):
        if not self.serial or urgent:
            return now, now+.4
        # Publication already owns the cadence. A second full-frame delay
        # here discards real frames when two independent clocks drift.
        start = self.last + .35/hz
        # Slow down gradually after motion. Abruptly changing from 60 Hz to
        # one sample per half-second builds decoder jitter on the return edge.
        if draining:
            start = self.last+1/min(5,hz)
            hold = max(.20,min(.45,.17+.05*self.idle))
        elif busy:
            start = self.last+1/min(15,hz)
            hold = .08 if self.flush else min(.45,.16+.045*self.idle)
        elif self.flush:
            # A slow compositor may take 80–100 ms to supply the next frame.
            # Submit one prompt follow-up so a delayed AMF picture is not
            # held until then. Do not force this on a steady high-rate source.
            hold = max(.012,.90/hz) if self.sparse else max(.033, 1.6/hz)
        else:
            floor = .115 if self.sparse else .060
            hold = min(.45, max(1/hz, floor + .018*max(0,self.idle-2)))
        return start, max(start, self.last+hold)

    def note(self, now, hz, number):
        period = 1/hz
        self.next = min(now+.001, self.next)+period if abs(self.next-now)<.45*period else now+period
        self.last = now
        changed = number != self.serial
        if changed:
            self.sparse = (self.changed_at is not None and hz>=30
                           and now-self.changed_at>max(.046,1.85*period))
            self.changed_at = now
        # AMF needs one subsequent submission to release a real picture.
        # Do not schedule a second duplicate at 66 ms for a 10–13 Hz source.
        # Random access points can still request two explicit flushes.
        self.flush = 1 if changed else max(0, self.flush-1)
        self.idle = 0 if changed else min(30, self.idle+1)
        self.serial = number
        return changed
