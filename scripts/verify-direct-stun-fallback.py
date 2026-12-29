"""Exercise direct STUN fallback on the ICE socket, without Internet traffic."""
import asyncio
from pathlib import Path
import sys
import time
from unittest.mock import patch

from aioice import ice, stun
from aiortc import RTCBundlePolicy, RTCIceServer, RTCPeerConnection

sys.path.insert(0, str(Path(__file__).resolve().parent / 'paired-wifi'))

import warm_transport
from warm_transport import DirectPeer, WarmTransport, new_peer


class StunFixture(asyncio.DatagramProtocol):
    def __init__(self, respond):
        self.respond = respond
        self.sources = set()

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, source):
        message = stun.parse_message(data)
        assert message.message_method == stun.Method.BINDING
        assert message.message_class == stun.Class.REQUEST
        self.sources.add(source)
        if self.respond:
            response = stun.Message(
                stun.Method.BINDING, stun.Class.RESPONSE, message.transaction_id,
                {'XOR-MAPPED-ADDRESS': ('198.51.100.8', source[1] if self.respond is True else self.respond)})
            self.transport.sendto(bytes(response), source)


async def main():
    loop = asyncio.get_running_loop()
    local = ('127.0.0.1', 0)
    blocked, blocked_fixture = await loop.create_datagram_endpoint(
        lambda: StunFixture(False), local_addr=local)
    working, working_fixture = await loop.create_datagram_endpoint(
        lambda: StunFixture(True), local_addr=local)
    urls = [f'stun:127.0.0.1:{socket.get_extra_info("sockname")[1]}'
            for socket in (blocked, working)]
    servers = [RTCIceServer(urls=urls)]
    cold = new_peer(servers, RTCBundlePolicy.MAX_BUNDLE)
    warm = WarmTransport()
    with patch.object(ice, 'get_host_addresses', return_value=['127.0.0.1']):
        try:
            assert isinstance(cold, DirectPeer)
            cold.createDataChannel('pad')
            started = time.perf_counter()
            await cold.setLocalDescription(await cold.createOffer())
            elapsed = (time.perf_counter() - started) * 1000
            assert elapsed < 1000, elapsed
            conn = cold.sctp.transport.transport.iceGatherer._connection
            direct, mapped = conn.local_candidates
            assert direct.type == 'host' and mapped.type == 'srflx'
            assert direct.port == mapped.port == mapped.related_port
            assert direct.host == mapped.related_address == '127.0.0.1'
            assert mapped.host == '198.51.100.8'
            assert (direct.host, direct.port) in working_fixture.sources
            assert all(not protocol.transactions for protocol in conn._protocols)

            warm.start(servers)
            await warm.gather
            assert len(working_fixture.sources) == 3
            assert blocked_fixture.sources, 'The first STUN server was not exercised'

            warm.created -= 15
            assert warm.expired()
            old=warm.peer
            fresh=await warm.take(servers,claim_gather=True)
            assert fresh is not old and old.connectionState=='closed' and warm.peer is None
            await fresh.close()

            # Both STUN services see the original socket, with distinct ports.
            blocked_fixture.respond=12345
            multi=new_peer(servers,RTCBundlePolicy.MAX_BUNDLE)
            try:
                multi.createDataChannel('pad')
                await multi.setLocalDescription(await multi.createOffer())
                conn=multi.sctp.transport.transport.iceGatherer._connection
                direct=conn.local_candidates[0]
                mapped=[c for c in conn.local_candidates if c.type=='srflx']
                assert {c.port for c in mapped}=={12345,direct.port}
                assert all(c.related_port==direct.port for c in mapped)
            finally:
                await multi.close()
                blocked_fixture.respond=False

            working_fixture.respond = False
            no_stun = new_peer(servers)
            try:
                no_stun.createDataChannel('pad')
                with patch.object(warm_transport, 'DIRECT_STUN_BUDGET', .08):
                    await no_stun.setLocalDescription(await no_stun.createOffer())
                conn = no_stun.sctp.transport.transport.iceGatherer._connection
                assert {candidate.type for candidate in conn.local_candidates} == {'host'}
                assert all(not protocol.transactions for protocol in conn._protocols)
            finally:
                await no_stun.close()

            mixed = new_peer(servers + [RTCIceServer(urls='turn:localhost', username='fixture',
                                                     credential='fixture')])
            try:
                assert type(mixed) is RTCPeerConnection
            finally:
                await mixed.close()
        finally:
            await cold.close()
            await warm.close()
            blocked.close()
            working.close()
    print(f'Second STUN endpoint discovered a mapped address in {elapsed:.1f} ms '
          'on the original ICE socket. Warm, all-blocked and unchanged TURN policies verified.')


if __name__ == '__main__':
    asyncio.run(main())
