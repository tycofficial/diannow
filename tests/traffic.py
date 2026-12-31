"""A bounded queue for one local, synthetic viewer, never a system network rule."""
from __future__ import annotations

import asyncio
import time
from collections import deque


class Bottleneck:
    # Values in megabits per second. No external destination parameter.
    modes = {"normal":38., "narrow":6., "medium":9., "slow":3.5}

    def __init__(self,session):
        if not session.host.generated or session.host.reflect or not session.authenticated:
            raise ValueError("Local chart only")
        self.mode = "normal"
        self.pending = deque()
        self.session = session
        self.expire = 0.
        self.drops = self.sent = self.peak = 0
        self.wake = asyncio.Event()
        transport = session.pc.sctp.transport.transport
        self.direct = transport._send
        # Data is an opaque datagram. Do not inspect the payload or change
        # the peer, protocol or device configuration.
        transport._send = self.queue
        session.run(self.pump())

    async def queue(self,data):
        now = time.perf_counter()
        at = max(now,self.expire)+(len(data)+28)*8/(self.modes[self.mode]*1e6)
        if at-now>.155 or len(self.pending)>=2048:
            self.drops += 1
            return
        self.expire = at
        self.pending.append((at+.021,data))
        self.peak = max(self.peak,len(self.pending))
        self.wake.set()

    async def pump(self):
        while not self.session.ended:
            await self.wake.wait()
            while self.pending and not self.session.ended:
                due,packet = self.pending[0]
                remaining = due-time.perf_counter()
                if remaining>0:
                    await asyncio.sleep(remaining)
                self.pending.popleft()
                if self.session.ended:
                    return
                try:
                    await self.direct(packet)
                except ConnectionError:
                    if self.session.ended or self.session.pc.connectionState in ("closed","failed"):
                        return
                    raise
                self.sent += 1
            self.wake.clear()

    def describe(self):
        return dict(rate=self.modes[self.mode],held=len(self.pending),sent=self.sent,
                    lost=self.drops,peak=self.peak)
