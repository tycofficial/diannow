"""One bundled, authenticated DTLS transport. Peers exchange candidates, never a TURN URL."""
from __future__ import annotations

import asyncio
import ipaddress
import time

from aioice.ice import server_reflexive_candidate
from aiortc import (RTCPeerConnection,RTCConfiguration,RTCBundlePolicy,RTCRtpSender,RTCSessionDescription)

from .signal import DOMAINS


def direct_offer(sdp, *, paired=True):
    """Allow regular ICE checks and keep passive discovery available.

    An unpaired offer may only nominate one public UDP mapping. In particular
    it cannot direct the host at any LAN, DNS, service or relay endpoint.
    Browser-initiated local checks still work in the absence of a public route.
    """
    kept = []
    groups = []
    seen = set()
    for line in sdp.splitlines():
        if line.startswith("m="):
            groups.append(line[2:].split()[0])
        if line.startswith("a=end-of-candidates"):
            continue
        if line.startswith("a=candidate:"):
            fields = line.split()
            if (len(fields)<8 or fields[2].lower()!="udp" or fields[7] not in ("host","srflx","prflx")
                    or fields[1]!="1" or fields[6]!="typ" or len(seen)>=(20 if paired else 1)):
                continue
            try:
                endpoint = ipaddress.ip_address(fields[4])
                port = int(fields[5])
                if endpoint.is_unspecified or endpoint.is_multicast or not 1<=port<=65535:
                    continue
                if not paired and (fields[7]!="srflx" or port<1024 or endpoint.version!=4
                                   or not endpoint.is_global or endpoint.is_reserved):
                    continue
            except ValueError:
                # A browser advertising only mDNS still checks our numeric candidates.
                continue
            key = fields[4],fields[5]
            if key in seen:
                continue
            seen.add(key)
        kept.append(line)
    if groups!=["video","audio","application"] or not any(x.startswith("a=group:BUNDLE ") for x in kept):
        raise ValueError("需要带音视频和控制通道的浏览器")
    return "\r\n".join(kept)+"\r\n"


async def addresses(gatherer, servers, budget=.96):
    """Gather host candidates once, probe the same sockets for public endpoints concurrently."""
    await gatherer.gather()
    conn = gatherer._connection
    tasks = set()
    interfaces = set()
    endpoints = {(c.host,c.port) for c in conn.local_candidates}
    for proto in tuple(conn._protocols):
        host = proto.local_candidate.host
        if ipaddress.ip_address(host).version==4:
            interfaces.add(host)
            for name in servers:
                tasks.add(asyncio.create_task(server_reflexive_candidate(proto,(name,3478))))
    if not tasks:
        return
    deadline = time.monotonic()+budget
    first_result = False
    try:
        while tasks and time.monotonic()<deadline:
            complete,tasks = await asyncio.wait(tasks,timeout=max(.01,deadline-time.monotonic()),
                                                return_when=asyncio.FIRST_COMPLETED)
            for task in complete:
                try:
                    public,_ = task.result()
                except Exception:
                    continue
                address = (public.host,public.port)
                if address not in endpoints and public.type=="srflx":
                    endpoints.add(address)
                    conn._local_candidates.append(public)
                    if not first_result:
                        # Keep the full discovery budget without a response.
                        # A single adapter needs only a short tail for another mapping.
                        deadline = min(deadline,time.monotonic()+(.045 if len(interfaces)==1 else .14))
                        first_result = True
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks,return_exceptions=True)


def codec(sender, mime):
    options = RTCRtpSender.getCapabilities(sender.kind).codecs
    selected = [v for v in options if v.mimeType.lower() in (mime,sender.kind+"/rtx")]
    if not selected:
        raise RuntimeError("设备不支持所需编码")
    sender.setCodecPreferences(selected)


def peer(video, audio):
    cfg = RTCConfiguration(iceServers=[],bundlePolicy=RTCBundlePolicy.MAX_COMPAT)
    pc = RTCPeerConnection(cfg)
    screen = pc.addTransceiver(video,direction="sendonly")
    voice = pc.addTransceiver(audio,direction="sendrecv")
    # The client renders the two tracks separately and sets an explicit
    # playout offset in movie mode. A shared MSID can also apply native lip
    # sync and delay interactive video behind the audio jitter buffer.
    voice.sender._stream_id = "audio-"+audio.id
    codec(screen,"video/h264")
    codec(voice,"audio/opus")
    video.bind(screen.sender)
    if hasattr(audio,"marks"):
        audio.marks.sender = voice.sender
    pc.on("track",lambda track:audio.listen(track) if track.kind=="audio" else None)
    return pc


async def answer(pc, sdp, servers=DOMAINS, *, paired=True):
    await pc.setRemoteDescription(RTCSessionDescription(type="offer",sdp=direct_offer(sdp,paired=paired)))
    if pc.sctp is None:
        raise ValueError("缺少控制通道")
    transport = pc.sctp.transport.transport
    if not all(t.sender.transport.transport is transport for t in pc.getTransceivers()):
        raise ValueError("未协商统一传输")
    await addresses(transport.iceGatherer,servers)
    response = await pc.createAnswer()
    await pc.setLocalDescription(response)
    return pc.localDescription.sdp


async def route_stats(pc):
    metrics = {}
    if not pc.sctp:
        return metrics
    ice = pc.sctp.transport.transport._connection
    pair = next(iter(ice._nominated.values()),None)
    if pair:
        metrics["route"] = f"{pair.local_candidate.type}/{pair.remote_candidate.type}"
    reports = await pc.getStats()
    for record in reports.values():
        if record.type=="remote-inbound-rtp" and record.kind=="video":
            value = getattr(record,"roundTripTime",None)
            if value and value>0:
                metrics["rtt"] = round(1000*value,1)
    return metrics
