"""Keep a single unused ICE transport ready during an authenticated desktop session."""
import asyncio
import contextlib
import time

from aiortc import RTCBundlePolicy, RTCConfiguration, RTCPeerConnection


def new_peer(servers):
    # Chrome/Safari can put candidates on the primary m-line alone. aiortc
    # 1.15 assigns candidates per transport while parsing each m-line; starting
    # BALANCED lets it keep the primary set when it subsequently applies BUNDLE.
    return RTCPeerConnection(RTCConfiguration(iceServers=servers,bundlePolicy=RTCBundlePolicy.BALANCED))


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
