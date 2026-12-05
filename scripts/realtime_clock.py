"""Use the high-resolution process clock for this media event loop only."""
import asyncio
import socket
import sys
import time


if sys.platform == 'win32':
    from asyncio.proactor_events import _ProactorDatagramTransport
    from asyncio.windows_events import IocpProactor

    class IPv6DatagramProactor(IocpProactor):
        def sendto(self, conn, buf, flags=0, addr=None):
            # aioice passes (host, port). Windows overlapped WSASendTo needs
            # an IPv6 sockaddr with flowinfo and scope ID even when both are 0.
            if conn.family == socket.AF_INET6 and addr and len(addr) == 2:
                addr = (*addr, 0, 0)
            return super().sendto(conn, buf, flags, addr)

    class DrainingDatagramTransport(_ProactorDatagramTransport):
        # The CPython 3.12 IOCP close marks the transport lost before its
        # pending WSASendTo callback can finish and notify connection_lost.
        _draining = False
        _drain_timeout = None

        def close(self):
            if self._closing or self._draining:
                return
            if self._write_fut is None and not self._buffer:
                return super().close()
            self._draining = True
            self._drain_timeout = self._loop.call_later(.25, self.abort)

        def is_closing(self):
            return self._draining or super().is_closing()

        def sendto(self, data, addr=None):
            if not self.is_closing():
                super().sendto(data, addr)

        def _loop_writing(self, fut=None):
            super()._loop_writing(fut)
            if self._draining and not self._closing and self._write_fut is None and not self._buffer:
                super().close()

        def _call_connection_lost(self, exc):
            if self._drain_timeout is not None:
                self._drain_timeout.cancel()
                self._drain_timeout = None
            super()._call_connection_lost(exc)

    class RealtimeProactorLoop(asyncio.ProactorEventLoop):
        def _make_datagram_transport(self, sock, protocol, address=None, waiter=None, extra=None):
            return DrainingDatagramTransport(self, sock, protocol, address, waiter, extra)


def realtime_loop_factory():
    if sys.platform == 'win32':
        loop = RealtimeProactorLoop(IPv6DatagramProactor())
    else:
        loop = asyncio.new_event_loop()
    # CPython 3.12 on this Windows host uses 15.625ms GetTickCount64 for
    # monotonic(), while perf_counter() is QueryPerformanceCounter. Keep
    # callback deadlines and the RTP/frame pacers in the same precise clock.
    loop.time=time.perf_counter
    loop._clock_resolution=time.get_clock_info('perf_counter').resolution
    asyncio.set_event_loop(loop)
    return loop


def run_realtime(coroutine):
    with asyncio.Runner(loop_factory=realtime_loop_factory) as runner:
        return runner.run(coroutine)
