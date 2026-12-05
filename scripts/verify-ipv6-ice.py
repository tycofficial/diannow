"""Exercise the production event loop with two local ICE/DTLS/SCTP sessions."""
import asyncio
import ipaddress
import os
import sys
import time
from unittest.mock import patch

from aioice import ice
from aiortc import RTCConfiguration, RTCPeerConnection

from realtime_clock import run_realtime


class Session:
    def __init__(self):
        config = RTCConfiguration(iceServers=[])
        self.client = RTCPeerConnection(config)
        self.host = RTCPeerConnection(config)
        self.channel = self.client.createDataChannel('echo')
        self.opened = asyncio.Event()
        self.echoes = asyncio.Queue()
        self.channel.on('open', self.opened.set)
        self.channel.on('message', self.echoes.put_nowait)
        self.host.on('datachannel', self.echo_channel)

    @staticmethod
    def echo_channel(channel):
        channel.on('message', channel.send)

    async def connect(self, addresses):
        await self.client.setLocalDescription(await self.client.createOffer())
        await self.host.setRemoteDescription(self.client.localDescription)
        await self.host.setLocalDescription(await self.host.createAnswer())
        await self.client.setRemoteDescription(self.host.localDescription)
        await asyncio.wait_for(self.opened.wait(), 5)
        for peer in (self.host, self.client):
            nominated = peer.sctp.transport.transport._connection._nominated
            assert nominated
            for pair in nominated.values():
                for candidate in (pair.local_candidate, pair.remote_candidate):
                    assert candidate.type == 'host' and candidate.host in addresses

    async def echo(self, size):
        payload = os.urandom(size)
        started = time.perf_counter()
        self.channel.send(payload)
        assert await asyncio.wait_for(self.echoes.get(), 3) == payload
        return (time.perf_counter() - started) * 1000

    async def close(self):
        await asyncio.gather(self.host.close(), self.client.close())

    def ice_sockets(self):
        sockets = []
        for peer in (self.host, self.client):
            if peer.sctp is not None:
                protocols = peer.sctp.transport.transport._connection._protocols
                sockets.extend(p.transport.get_extra_info('socket') for p in protocols)
        return sockets


async def exercise(family, addresses):
    first, second = Session(), Session()
    try:
        started = time.perf_counter()
        # Limit gathering on both sides so no IPv4 or external ICE server can
        # mask failure of the family under test. Negotiation and UDP are real.
        with patch.object(ice, 'get_host_addresses', return_value=addresses):
            await asyncio.gather(first.connect(addresses), second.connect(addresses))
        connected_ms = (time.perf_counter() - started) * 1000
        first_sockets, second_sockets = first.ice_sockets(), second.ice_sockets()
        assert first_sockets and second_sockets
        for size in (16, 1200, 4096):
            await asyncio.gather(first.echo(size), second.echo(size))
        await first.close()
        rtt = await second.echo(512)
        assert all(s.fileno() == -1 for s in first_sockets)
        assert all(s.fileno() >= 0 for s in second_sockets)
    finally:
        await asyncio.gather(first.close(), second.close())
    assert all(s.fileno() == -1 for s in second_sockets), 'ICE socket still open after close'
    # Cancel a session while waiting for its peer to answer, as when the browser
    # navigates away during signaling. Its ICE sockets must also be released.
    cancelled = Session()
    gathered = asyncio.Event()
    pending_sockets = []

    async def wait_for_answer():
        try:
            await cancelled.client.setLocalDescription(await cancelled.client.createOffer())
            pending_sockets.extend(cancelled.ice_sockets())
            gathered.set()
            await cancelled.opened.wait()
        finally:
            await cancelled.close()

    with patch.object(ice, 'get_host_addresses', return_value=addresses):
        task = asyncio.create_task(wait_for_answer())
        try:
            await asyncio.wait_for(gathered.wait(), 5)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled() and pending_sockets and all(s.fileno() == -1 for s in pending_sockets)
    print(f'{family} two sessions opened in {connected_ms:.0f} ms, '
          f'{len(first_sockets)+len(second_sockets)} ICE sockets closed, '
          f'survivor echo {rtt:.2f} ms, cancelled offer cleaned up')


async def main():
    if sys.platform == 'win32':
        assert isinstance(asyncio.get_running_loop(), asyncio.ProactorEventLoop)
    v6 = [address for address in ice.get_host_addresses(False, True)
          if ipaddress.ip_address(address).is_global]
    await exercise('IPv6 global' if v6 else 'IPv6 loopback', v6 or ['::1'])
    v4 = ice.get_host_addresses(True, False)
    await exercise('IPv4', v4 or ['127.0.0.1'])


if __name__ == '__main__':
    run_realtime(main())
