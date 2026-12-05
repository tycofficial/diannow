"""Use the high-resolution process clock for this media event loop only."""
import asyncio
import socket
import sys
import time


if sys.platform == 'win32':
    from asyncio.windows_events import IocpProactor

    class IPv6DatagramProactor(IocpProactor):
        def sendto(self, conn, buf, flags=0, addr=None):
            # aioice passes (host, port). Windows overlapped WSASendTo needs
            # an IPv6 sockaddr with flowinfo and scope ID even when both are 0.
            if conn.family == socket.AF_INET6 and addr and len(addr) == 2:
                addr = (*addr, 0, 0)
            return super().sendto(conn, buf, flags, addr)


def realtime_loop_factory():
    if sys.platform == 'win32':
        loop = asyncio.ProactorEventLoop(IPv6DatagramProactor())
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
