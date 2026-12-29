"""Keep a single unused ICE transport ready during an authenticated desktop session."""
import asyncio
import contextlib
import time

from aioice import stun
from aioice.ice import StunProtocol, relayed_candidate, server_reflexive_candidate
from aiortc import RTCBundlePolicy, RTCConfiguration, RTCIceServer, RTCPeerConnection
from aiortc.rtcicetransport import connection_kwargs, parse_stun_turn_uri


DIRECT_STUN_BUDGET = 1.5
RELAY_BUDGET = 5.0


def relay_endpoints(servers):
    """Each configured URL keeps its credentials. No guessed TLS endpoints."""
    routes=[]
    for server in servers:
        for url in ([server.urls] if isinstance(server.urls,str) else server.urls):
            if not url.startswith(('turn:', 'turns:')):continue
            endpoint=connection_kwargs([RTCIceServer(urls=url,username=server.username,
                                        credential=server.credential,credentialType=server.credentialType)])
            if endpoint and endpoint not in routes:
                routes.append(endpoint)
    # Limit redundant allocations without excluding a TCP fallback when
    # multiple UDP endpoints have the same address family.
    return tuple([r for r in routes if r['turn_transport']=='udp'][:2] +
                 sorted([r for r in routes if r['turn_transport']=='tcp'],
                        key=lambda r:not r['turn_ssl'])[:2])


async def first_live_relay(connection, component, routes, *, stagger=.15, timeout=RELAY_BUDGET):
    """Race real allocations, keeping the winning socket for the WebRTC peer."""
    async def allocate(index, route):
        if index:await asyncio.sleep(index*stagger)
        candidate,protocol=await relayed_candidate(component=component,hide_related_address=False,
            protocol_factory=lambda:StunProtocol(connection),**route)
        return candidate,protocol,route

    attempts=[asyncio.create_task(allocate(i,r)) for i,r in enumerate(routes)]
    winner=None
    try:
        async with asyncio.timeout(timeout):
            for completed in asyncio.as_completed(attempts):
                try:
                    winner=await completed
                    break
                except (OSError,stun.TransactionError,RuntimeError,ValueError,KeyError):
                    continue
    except TimeoutError:
        pass
    finally:
        for task in attempts:task.cancel()
        try:
            await asyncio.gather(*attempts,return_exceptions=True)
        except asyncio.CancelledError:
            winner=None
            raise
        finally:
            # Simultaneous successes and cancellation both own real sockets.
            for task in attempts:
                if task.done() and not task.cancelled() and task.exception() is None:
                    item=task.result()
                    if item is not winner:item[1].transport.close()
    if winner is None:return None
    candidate,protocol,route=winner
    if connection._closed:
        protocol.transport.close()
        return None
    connection._protocols.append(protocol)
    connection.turn_transport=route['turn_transport']
    connection.turn_server=route['turn_server']
    connection.turn_ssl=route['turn_ssl']
    return candidate


def direct_stun_endpoints(servers):
    urls = [url for server in servers
            for url in ([server.urls] if isinstance(server.urls, str) else server.urls)]
    if not all(url.startswith('stun:') for url in urls):
        return ()
    parsed = (parse_stun_turn_uri(url) for url in urls)
    return tuple(dict.fromkeys((entry['host'], entry['port']) for entry in parsed))[:4]


async def reflexive_candidates(protocol, endpoints):
    """Keep distinct public mappings on this socket without waiting on dead servers."""
    probes = [asyncio.create_task(server_reflexive_candidate(protocol, endpoint))
              for endpoint in endpoints]
    found = {}
    loop = asyncio.get_running_loop()
    try:
        async with asyncio.timeout(DIRECT_STUN_BUDGET) as budget:
            for completed in asyncio.as_completed(probes):
                try:
                    candidate, _ = await completed
                except (OSError, stun.TransactionError, KeyError, ValueError):
                    continue
                if not found:
                    budget.reschedule(min(budget.when(), loop.time() + .12))
                found.setdefault((candidate.host, candidate.port), candidate)
    except TimeoutError:
        pass
    finally:
        for probe in probes:
            probe.cancel()
        await asyncio.gather(*probes, return_exceptions=True)
    return list(found.values())


def install_direct_stun(connection, endpoints, routes=()):
    if getattr(connection,'_diannow_gather',False):
        return
    if not routes and (connection.stun_server is None or connection.turn_server is not None):return
    connection._diannow_gather=True
    # aiortc 1.15 keeps only the first STUN URL. Retain aioice's candidate
    # sockets, probing the configured STUN endpoints on each existing socket.
    connection.stun_server = None
    if routes:connection.turn_server=None
    gather_host = connection.get_component_candidates

    async def gather_component(component, addresses):
        candidates = await gather_host(component, addresses)
        sockets = [protocol for protocol in connection._protocols
                   if protocol.local_candidate.component == component
                   and ':' not in protocol.local_candidate.host]
        lookups=[reflexive_candidates(protocol,endpoints) for protocol in sockets if endpoints]
        if routes:lookups.append(first_live_relay(connection,component,routes))
        mapped=await asyncio.gather(*lookups)
        if routes:
            relay=mapped.pop()
            if relay is not None:candidates.append(relay)
        return candidates + [candidate for group in mapped for candidate in group]

    connection.get_component_candidates = gather_component


class DirectPeer(RTCPeerConnection):
    def __init__(self, configuration, endpoints, routes=()):
        super().__init__(configuration)
        self.stun_endpoints = endpoints
        self.relay_routes = routes

    def prepare_direct_stun(self):
        transports = {media.receiver.transport for media in self.getTransceivers()}
        if self.sctp is not None:
            transports.add(self.sctp.transport)
        for dtls in transports:
            install_direct_stun(dtls.transport.iceGatherer._connection, self.stun_endpoints,self.relay_routes)

    async def setLocalDescription(self, sessionDescription=None):
        self.prepare_direct_stun()
        await super().setLocalDescription(sessionDescription)


def new_peer(servers, bundle_policy=RTCBundlePolicy.MAX_COMPAT):
    # Desktop and camera share a media kind. With BALANCED, aiortc 1.15
    # overwrites the first video's remote ICE candidates with the empty
    # camera section *before* it applies BUNDLE. Give each m-line a temporary
    # transport. setRemoteDescription merges them before gathering starts.
    # This still negotiates a single DTLS transport for max-bundle phones.
    configuration = RTCConfiguration(iceServers=servers, bundlePolicy=bundle_policy)
    routes=relay_endpoints(servers)
    if len(routes)>1:
        stun=[RTCIceServer(urls=url) for item in servers
              for url in ([item.urls] if isinstance(item.urls,str) else item.urls) if url.startswith('stun:')]
        return DirectPeer(configuration,direct_stun_endpoints(stun),routes)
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

    def expired(self):
        # A warm peer does not send keepalives until ICE starts. Don't hand a
        # browser an old public UDP mapping after an idle period.
        lifetime = 12 if direct_stun_endpoints(self.servers) else 100
        return time.monotonic()-self.created > lifetime

    async def take(self, servers, *, claim_gather=False):
        if self.peer is None or self.servers!=tuple(servers):
            return new_peer(servers)
        if self.expired():
            await self.close()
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
