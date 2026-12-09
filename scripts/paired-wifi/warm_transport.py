"""Keep a single unused ICE transport ready during an authenticated desktop session."""
import asyncio
import contextlib
import time

from aioice import stun
from aioice.ice import server_reflexive_candidate
from aiortc import RTCBundlePolicy, RTCConfiguration, RTCPeerConnection
from aiortc.rtcicetransport import parse_stun_turn_uri


DIRECT_STUN_BUDGET = 1.5


def direct_stun_endpoints(servers):
    urls = [url for server in servers
            for url in ([server.urls] if isinstance(server.urls, str) else server.urls)]
    if not all(url.startswith('stun:') for url in urls):
        return ()
    parsed = (parse_stun_turn_uri(url) for url in urls)
    return tuple(dict.fromkeys((entry['host'], entry['port']) for entry in parsed))[:4]


async def first_reflexive_candidate(protocol, endpoints):
    probes = [asyncio.create_task(server_reflexive_candidate(protocol, endpoint))
              for endpoint in endpoints]
    try:
        async with asyncio.timeout(DIRECT_STUN_BUDGET):
            for completed in asyncio.as_completed(probes):
                try:
                    candidate, _ = await completed
                    return candidate
                except (OSError, stun.TransactionError, KeyError, ValueError):
                    continue
    except TimeoutError:
        pass
    finally:
        for probe in probes:
            probe.cancel()
        await asyncio.gather(*probes, return_exceptions=True)
    return None


def install_direct_stun(connection, endpoints):
    if connection.stun_server is None or connection.turn_server is not None:
        return
    # aiortc 1.15 keeps only the first STUN URL. Retain aioice's candidate
    # sockets, probing the configured STUN endpoints on each existing socket.
    connection.stun_server = None
    gather_host = connection.get_component_candidates

    async def gather_component(component, addresses):
        candidates = await gather_host(component, addresses)
        sockets = [protocol for protocol in connection._protocols
                   if protocol.local_candidate.component == component
                   and ':' not in protocol.local_candidate.host]
        mapped = await asyncio.gather(
            *(first_reflexive_candidate(protocol, endpoints) for protocol in sockets))
        return candidates + [candidate for candidate in mapped if candidate is not None]

    connection.get_component_candidates = gather_component


class DirectPeer(RTCPeerConnection):
    def __init__(self, configuration, endpoints):
        super().__init__(configuration)
        self.stun_endpoints = endpoints

    def prepare_direct_stun(self):
        transports = {media.receiver.transport for media in self.getTransceivers()}
        if self.sctp is not None:
            transports.add(self.sctp.transport)
        for dtls in transports:
            install_direct_stun(dtls.transport.iceGatherer._connection, self.stun_endpoints)

    async def setLocalDescription(self, sessionDescription=None):
        self.prepare_direct_stun()
        await super().setLocalDescription(sessionDescription)


def new_peer(servers, bundle_policy=RTCBundlePolicy.BALANCED):
    # Chrome/Safari can put candidates on the primary m-line alone. aiortc
    # 1.15 assigns candidates per transport while parsing each m-line; starting
    # BALANCED lets it keep the primary set when it subsequently applies BUNDLE.
    configuration = RTCConfiguration(iceServers=servers, bundlePolicy=bundle_policy)
    endpoints = direct_stun_endpoints(servers)
    if len(endpoints) > 1:
        return DirectPeer(configuration, endpoints)
    return RTCPeerConnection(configuration)


class WarmTransport:
    def __init__(self):
        self.peer=None
        self.gather=None
        self.created=0
        self.servers=()

    def start(self, servers):
        if self.peer is not None:
            return
        peer=new_peer(servers)
        video=peer.addTransceiver('video',direction='recvonly')
        peer.createDataChannel('gather-only',negotiated=True,id=65534)
        if isinstance(peer, DirectPeer):
            peer.prepare_direct_stun()
        self.peer=peer
        self.servers=tuple(servers)
        self.created=time.monotonic()
        self.gather=asyncio.gather(video.receiver.transport.transport.iceGatherer.gather(),
                                   peer.sctp.transport.transport.iceGatherer.gather())
        self.gather.add_done_callback(lambda task: None if task.cancelled() else task.exception())

    async def take(self, servers, *, claim_gather=False):
        if self.peer is None or self.servers!=tuple(servers) or time.monotonic()-self.created>100:
            return new_peer(servers)
        peer,task=self.peer,self.gather
        if claim_gather:
            # Use the STUN discovery already in flight. Starting a second
            # cold peer after a short timeout can incur the same 5s again.
            self.peer=self.gather=None
            try:
                await task
            except asyncio.CancelledError:
                await peer.close()
                raise
            except Exception:
                await peer.close()
                return new_peer(servers)
            return peer
        try:
            await asyncio.wait_for(asyncio.shield(task),1.2)
        except (asyncio.TimeoutError, OSError):
            return new_peer(servers)
        if self.peer is not peer:return new_peer(servers)
        self.peer=self.gather=None
        return peer

    async def close(self):
        peer,task=self.peer,self.gather
        self.peer=self.gather=None
        if peer is not None:
            if task is not None:
                with contextlib.suppress(Exception):
                    await task
            await peer.close()
