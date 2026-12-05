"""Keep a single unused ICE transport ready during an authenticated desktop session."""
import asyncio
import contextlib
import time

from aiortc import RTCBundlePolicy, RTCConfiguration, RTCPeerConnection


def new_peer(servers):
    return RTCPeerConnection(RTCConfiguration(iceServers=servers,bundlePolicy=RTCBundlePolicy.MAX_BUNDLE))


class WarmTransport:
    def __init__(self):
        self.peer=None
        self.gather=None
        self.created=0

    def start(self, servers):
        if self.peer is not None:
            return
        peer=new_peer(servers)
        video=peer.addTransceiver('video',direction='recvonly')
        self.peer=peer
        self.created=time.monotonic()
        self.gather=asyncio.create_task(video.receiver.transport.transport.iceGatherer.gather())

    async def take(self, servers):
        if self.peer is None:
            return new_peer(servers)
        try:
            await asyncio.wait_for(asyncio.shield(self.gather),1.2)
        except (asyncio.TimeoutError, OSError):
            return new_peer(servers)
        peer=self.peer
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
