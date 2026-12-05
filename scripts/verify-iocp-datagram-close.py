"""Check a Windows UDP deadline and actual aiortc shutdown during pending writes."""
import asyncio
import time
from unittest.mock import patch

from aioice import ice, stun
from aiortc import RTCConfiguration, RTCPeerConnection
from realtime_clock import run_realtime


class Observer(asyncio.DatagramProtocol):
    def __init__(self):
        self.finished = asyncio.Event()
        self.received = []
        self.closed = 0

    def connection_lost(self, exc):
        self.closed += 1
        self.finished.set()

    def datagram_received(self, data, addr):
        self.received.append(int.from_bytes(data, 'big'))


async def datagrams(stuck=False):
    loop = asyncio.get_running_loop()
    a, src = await loop.create_datagram_endpoint(Observer, local_addr=('127.0.0.1', 0))
    b, dst = await loop.create_datagram_endpoint(Observer, local_addr=('127.0.0.1', 0))
    addr = b.get_extra_info('sockname')
    sock = a.get_extra_info('socket')
    start = time.perf_counter()
    try:
        if stuck:
            # Simulate an overlapped write that never completes.
            with patch.object(loop._proactor, 'sendto', return_value=loop.create_future()):
                a.sendto(b'1', addr)
        else:
            for i in range(64):
                a.sendto(i.to_bytes(2, 'big'), addr)
        a.close()
        a.close()
        assert a.is_closing()
        a.sendto(b'late', addr)
        await asyncio.wait_for(src.finished.wait(), 1)
        assert src.closed == 1 and sock.fileno() == -1
        if not stuck:
            async with asyncio.timeout(1):
                while len(dst.received) < 64:
                    await asyncio.sleep(.001)
            assert dst.received == list(range(64))
        print('Stalled-write deadline' if stuck else '64 pending datagrams delivered in order',
              round((time.perf_counter() - start)*1000), 'ms')
    finally:
        b.close()
        await asyncio.wait_for(dst.finished.wait(), 1)


async def active_peer():
    a, b = [RTCPeerConnection(RTCConfiguration(iceServers=[])) for _ in range(2)]
    ready = asyncio.Event()
    echoed = asyncio.Event()
    local = a.createDataChannel('data')
    local.on('open', ready.set)
    local.on('message', lambda data: echoed.set() if data == 'ping' else None)
    b.on('datachannel', lambda ch: ch.on('message', ch.send))
    with patch.object(ice, 'get_host_addresses', return_value=['127.0.0.1']):
        await a.setLocalDescription(await a.createOffer())
        await b.setRemoteDescription(a.localDescription)
        await b.setLocalDescription(await b.createAnswer())
        await a.setRemoteDescription(b.localDescription)
    await asyncio.wait_for(ready.wait(), 3)
    local.send('ping')
    await asyncio.wait_for(echoed.wait(), 1)
    socks = []
    sent_at_close = []
    for pc in (a, b):
        pair = pc.sctp.transport.transport._connection._nominated[1]
        tr = pair.protocol.transport
        socks.append(tr.get_extra_info('socket'))
        close = tr.close
        # Issue a valid STUN indication just before CLOSE to deterministically
        # put WSASendTo in flight on the actual nominated ICE component.
        def finish(protocol=pair.protocol, addr=pair.remote_addr, tr=tr, close=close):
            protocol.send_stun(stun.Message(stun.Method.BINDING, stun.Class.INDICATION), addr)
            assert tr._write_fut is not None
            sent_at_close.append(True)
            close()
        tr.close = finish
    started = time.perf_counter()
    await asyncio.wait_for(asyncio.gather(a.close(), b.close()), 2)
    assert len(sent_at_close) == 2 and all(s.fileno() == -1 for s in socks)
    print('Two real peer closes with ICE writes in flight', round((time.perf_counter()-started)*1000), 'ms')


async def main():
    await datagrams()
    await datagrams(stuck=True)
    await active_peer()


if __name__ == '__main__':
    run_realtime(main())
