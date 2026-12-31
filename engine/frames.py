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
    """Own exactly one immutable BGRA image per source. Producers never queue."""
    def __init__(self, fps=60, clock=time.perf_counter):
        self.clock = clock
        self.fps = fps
        self.latest: Picture | None = None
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
        self.limit_until = -1e9

    def cadence(self, now):
        return min(self.fps,15) if now<self.limit_until else self.fps

    def unchanged(self):
        """A real successful read without a pixel change is not a new image."""
        if not self.closed:
            self.observations += 1
            self.last_check = self.clock()

    def state(self):
        recent = self.latest
        if self.closed or recent is None or self.last_check is None:
            return "waiting"
        now = self.clock()
        if now-self.last_check>1.5:
            return "waiting"
        return "still" if now-recent.born>1.5 else "motion"

    def publish(self, image, tick=None, *, owned=False):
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
                or (now+slack < self.due and last.pixels.shape == image.shape)):
            self.suppressed += 1
            return False
        # WGC's memory belongs to a callback. Only the accepted image is copied.
        frame = image if owned else image.copy(order="C")
        frame.setflags(write=False)
        with self.ready:
            if self.closed:
                return False
            self.observations += 1
            self.last_check = now
            self.serial += 1
            self.due = max(now - period*.45, min(now+slack, self.due)) + period
            self.last_tick = key
            series = last.series+1 if last and last.pixels.shape==frame.shape else 1
            self.latest = Picture(self.serial, now, frame, series)
            self.rate.add(now)
            self.ready.notify_all()
        return True

    def pick(self, after, earliest, latest, interrupt=None):
        """Block on source motion until the next scheduled refresh, on the encoder thread."""
        with self.ready:
            while not self.closed:
                now = self.clock()
                item = self.latest
                if item and interrupt is not None and interrupt.is_set():
                    return item
                if now >= earliest and item and (item.number > after or now >= latest):
                    return item
                if now >= latest and not item:
                    return None
                wake = earliest if earliest > now else latest
                self.ready.wait(max(.0002, wake-now))
            return None

    def close(self, failure=None):
        with self.ready:
            self.closed = True
            self.failure = failure
            self.latest = None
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
        self.last_sample = -1
        self.last_update = -1e9
        self.last_change = -1e9
        self.bad = self.good = 0
        self.reason = "原始画质"
        self.assembly = deque(maxlen=4)
        self.assembly_at = -1e9
        self.last_probe = -1e9
        self.cooldown = -1e9
        self.local_until = -1e9
        self.last_warning = -1e9

    def backpressure(self, now):
        # A single late scheduler tick limits redundant work only. Require
        # independent evidence on a later tick before reopening the codec.
        self.local_until = now + 8
        if now-self.last_warning<.8:
            return False
        sustained = now-self.last_warning<5
        self.last_warning = now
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
            self.cooldown = now+17
        self.assembly.clear()
        self.bad = self.good = 0
        self.last_change = now
        self.reason = "网络拥塞"
        changed = self.scale > .5
        self.scale = .5
        return changed

    def update(self, now, report, media_rtt, encode_ms, fps, fresh, sent, pixels=1920*1080):
        seq = report.get("seq")
        if type(seq) is not int or seq <= self.last_sample or now-self.last_update < .45:
            return False
        self.last_sample = seq
        if now-self.last_update > 8:
            self.assembly.clear()
            self.base_rtt = None
            self.bad = self.good = 0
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
        # A 10–12 Hz closed-lid compositor never reaches 60% of a 60 Hz
        # request. Slow encoding is still costly even at that source rate.
        if encode_ms>=max(72.,1100/fps) and (fresh>=2 or sent>=5):
            if self.backpressure(now):
                return True
        buffered = self.number(delay, 60000) and delay > 125 and not report.get("movie")
        busy = fresh >= .6*fps and sent < .75*fresh and encode_ms > 950/fps
        decoding = self.number(decoded, 10000) and decoded > 1300/fps and sent > .7*fps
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
        self.good = self.good+1 if not hurt and clear and not lossy and not starving else 0
        if now-self.assembly_at>3.5:
            self.assembly.clear()
        if (not lossy and not starving and self.number(cost,4) and self.number(rate,1e5)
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

    def bounds(self, now, hz, urgent=False, *, busy=False):
        if not self.serial or urgent:
            return now, now+.4
        # Publication already owns the cadence. A second full-frame delay
        # here discards real frames when two independent clocks drift.
        start = self.last + .35/hz
        # Slow down gradually after motion. Abruptly changing from 60 Hz to
        # one sample per half-second builds decoder jitter on the return edge.
        if busy:
            start = self.last+1/min(15,hz)
            hold = .08 if self.flush else min(.45,.16+.045*self.idle)
        elif self.flush:
            hold = max(.033, 1.6/hz)
        else:
            hold = min(.45, max(1/hz, .060 + .018*max(0,self.idle-2)))
        return start, max(start, self.last+hold)

    def note(self, now, hz, number):
        period = 1/hz
        self.next = min(now+.001, self.next)+period if abs(self.next-now)<.45*period else now+period
        self.last = now
        changed = number != self.serial
        self.flush = 2 if changed else max(0, self.flush-1)
        self.idle = 0 if changed else min(30, self.idle+1)
        self.serial = number
        return changed
