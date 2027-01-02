"""One bundled, authenticated DTLS transport. Peers exchange candidates, never a TURN URL."""
from __future__ import annotations

import asyncio
from enum import Enum
import ipaddress
import time

from aioice.ice import server_reflexive_candidate
from aiortc import (RTCPeerConnection,RTCConfiguration,RTCBundlePolicy,RTCRtpSender,RTCSessionDescription)

from .signal import DOMAINS

PAIRED_CANDIDATE_LIMIT = 20
UNPAIRED_CANDIDATE_LIMIT = 1
PAIRED_PUBLIC_V4_RESERVE = 6
PAIRED_PUBLIC_V6_RESERVE = 6
PAIRED_LOCAL_RESERVE = 4
STUN_SINGLE_TAIL = .045
STUN_MULTI_TAIL = .35
ICE_STATES = frozenset({"new","checking","connected","completed","disconnected","failed","closed"})
DTLS_STATES = frozenset({"new","connecting","connected","closed","failed"})
MAX_STATE_EVENTS = 8
_NON_GLOBAL_V4 = (
    ipaddress.IPv4Network("100.64.0.0/10"),
    ipaddress.IPv4Network("198.18.0.0/15"),
)


def is_public_ip(endpoint):
    if isinstance(endpoint,str):
        if "%" in endpoint:
            return False
        try:
            endpoint = ipaddress.ip_address(endpoint)
        except ValueError:
            return False
    elif not isinstance(endpoint,(ipaddress.IPv4Address,ipaddress.IPv6Address)):
        return False
    if endpoint.version==4:
        if any(endpoint in net for net in _NON_GLOBAL_V4):
            return False
    elif endpoint.ipv4_mapped is not None or endpoint.scope_id is not None:
        return False
    return (endpoint.is_global and not endpoint.is_private and not endpoint.is_loopback
            and not endpoint.is_link_local and not endpoint.is_multicast
            and not endpoint.is_reserved and not endpoint.is_unspecified)


def _endpoint_key(host, port):
    try:
        return ipaddress.ip_address(host).compressed,int(port)
    except (ValueError,TypeError):
        return host,port


def _parse_candidate(line):
    if not line.startswith("a=candidate:"):
        return None
    fields = line.split()
    if (len(fields)<8 or fields[1]!="1" or fields[2].lower()!="udp"
            or fields[6]!="typ" or fields[7] not in ("host","srflx","prflx")):
        return None
    if "%" in fields[4] or not (fields[5].isascii() and fields[5].isdigit()):
        return None
    try:
        endpoint = ipaddress.ip_address(fields[4])
        port = int(fields[5])
    except ValueError:
        # A browser advertising only mDNS still checks our numeric candidates.
        return None
    if endpoint.is_unspecified or endpoint.is_multicast or not 1<=port<=65535:
        return None
    return endpoint,port,fields[7]


def _select_paired_candidates(entries, limit=PAIRED_CANDIDATE_LIMIT):
    if len(entries)<=limit:
        return {index for index,_,_ in entries}
    pub_v4 = []
    pub_v6 = []
    local_routable = []
    local_other = []
    for index,endpoint,ctype in entries:
        if is_public_ip(endpoint):
            if endpoint.version==4:
                pub_v4.append((index,ctype))
            else:
                pub_v6.append((index,ctype))
        elif not endpoint.is_link_local and not endpoint.is_loopback:
            local_routable.append(index)
        else:
            local_other.append(index)
    pub_v4_ordered = [i for i,t in pub_v4 if t in ("srflx","host")]+[i for i,t in pub_v4 if t=="prflx"]
    pub_v6_ordered = [i for i,t in pub_v6 if t in ("srflx","host")]+[i for i,t in pub_v6 if t=="prflx"]
    local_ordered = local_routable+local_other
    selected = []

    def take(bucket, count):
        if count<=0 or not bucket:
            return
        n = min(count,len(bucket),limit-len(selected))
        if n>0:
            selected.extend(bucket[:n])
            del bucket[:n]

    take(pub_v4_ordered,PAIRED_PUBLIC_V4_RESERVE)
    take(pub_v6_ordered,PAIRED_PUBLIC_V6_RESERVE)
    take(local_ordered,PAIRED_LOCAL_RESERVE)
    while len(selected)<limit and (pub_v4_ordered or pub_v6_ordered):
        if pub_v4_ordered:
            take(pub_v4_ordered,1)
        if pub_v6_ordered:
            take(pub_v6_ordered,1)
    take(local_ordered,limit-len(selected))
    return set(selected)


def direct_offer(sdp, *, paired=True):
    """Allow regular ICE checks and keep passive discovery available.

    An unpaired offer may only nominate one public UDP mapping. In particular
    it cannot direct the host at any LAN, DNS, service or relay endpoint.
    Browser-initiated local checks still work in the absence of a public route.
    """
    kept = []
    groups = []
    seen = set()
    candidates = []
    for line in sdp.splitlines():
        if line.startswith("m="):
            groups.append(line[2:].split()[0])
        if line.startswith("a=end-of-candidates"):
            continue
        if line.startswith("a=candidate:"):
            parsed = _parse_candidate(line)
            if parsed is None:
                continue
            endpoint,port,ctype = parsed
            if not paired and (ctype!="srflx" or port<1024 or endpoint.version!=4
                               or not is_public_ip(endpoint)):
                continue
            key = endpoint.compressed,port
            if key in seen:
                continue
            if not paired and len(seen)>=UNPAIRED_CANDIDATE_LIMIT:
                continue
            seen.add(key)
            if paired:
                candidates.append((len(kept),endpoint,ctype))
                kept.append(line)
                continue
        kept.append(line)
    if paired and len(candidates)>PAIRED_CANDIDATE_LIMIT:
        keep = _select_paired_candidates(candidates,PAIRED_CANDIDATE_LIMIT)
        drop = {idx for idx,_,_ in candidates if idx not in keep}
        kept = [line for idx,line in enumerate(kept) if idx not in drop]
    if groups!=["video","audio","application"] or not any(x.startswith("a=group:BUNDLE ") for x in kept):
        raise ValueError("需要带音视频和控制通道的浏览器")
    return "\r\n".join(kept)+"\r\n"


def summarize_candidates(sdp):
    """Count unique valid direct candidates by type and address class only."""
    counts = dict(total=0,host=0,srflx=0,prflx=0,publicV4=0,publicV6=0,localV4=0,localV6=0)
    if not isinstance(sdp,str) or not sdp:
        return counts
    seen = set()
    for line in sdp.splitlines():
        parsed = _parse_candidate(line)
        if parsed is None:
            continue
        endpoint,port,ctype = parsed
        key = endpoint.compressed,port
        if key in seen:
            continue
        seen.add(key)
        counts["total"] += 1
        counts[ctype] += 1
        if is_public_ip(endpoint):
            counts["publicV4" if endpoint.version==4 else "publicV6"] += 1
        else:
            counts["localV4" if endpoint.version==4 else "localV6"] += 1
    return counts


def _norm_state(value, allowed):
    if isinstance(value,Enum):
        value = value.value if isinstance(value.value,str) else value.name
    if not isinstance(value,str):
        return None
    text = value.strip().lower()
    return text if text in allowed else None


class HandshakeTracker:
    """Bounded, privacy-safe ICE and DTLS state transition tracker for one flow."""

    def __init__(self, limit=MAX_STATE_EVENTS):
        self.limit = max(1,int(limit))
        self._last = {"ice":"new","dtls":"new"}
        self._count = {"ice":0,"dtls":0}
        self.candidates_logged = False
        self.dtls_watched = None

    def observe(self, pc):
        events = []
        ice_state = _norm_state(getattr(pc,"iceConnectionState",None),ICE_STATES)
        dtls = getattr(getattr(pc,"sctp",None),"transport",None)
        dtls_state = _norm_state(getattr(dtls,"state",None),DTLS_STATES)
        for layer,state in (("ice",ice_state),("dtls",dtls_state)):
            if state is None:
                continue
            prev = self._last[layer]
            if state==prev:
                continue
            self._last[layer] = state
            if self._count[layer]>=self.limit:
                continue
            self._count[layer] += 1
            events.append((layer,state,prev,self._count[layer]))
        return events


def _handshake_tracker(session):
    tracker = getattr(session,"_handshake_tracker",None)
    if tracker is None:
        tracker = HandshakeTracker()
        session._handshake_tracker = tracker
    return tracker


def _safe_flow(session):
    value = getattr(getattr(session,"connection",None),"flow",0)
    return value if type(value) is int and value>=0 else 0


def observe_handshake(session):
    pc = getattr(session,"pc",None)
    if pc is None:
        return ()
    tracker = _handshake_tracker(session)
    events = tracker.observe(pc)
    if not events:
        return ()
    note = getattr(getattr(session,"host",None),"note",None)
    if not callable(note):
        return tuple(events)
    flow = _safe_flow(session)
    created = getattr(session,"created",None)
    ms = max(0,round((time.monotonic()-created)*1000)) if isinstance(created,(int,float)) else 0
    for layer,state,prev,seq in events:
        note(f"{layer}-state",state,flow=flow,prev=prev,seq=seq,ms=ms)
    return tuple(events)


def record_negotiation(session, offer_sdp, answer_sdp, *, paired=True):
    tracker = _handshake_tracker(session)
    pc = getattr(session,"pc",None)
    dtls = getattr(getattr(pc,"sctp",None),"transport",None)
    handler = getattr(session,"ice_update",None)
    if dtls is not None and tracker.dtls_watched is not dtls and callable(handler) and hasattr(dtls,"on"):
        tracker.dtls_watched = dtls
        dtls.on("statechange",handler)
    if not tracker.candidates_logged:
        tracker.candidates_logged = True
        remote_sdp = ""
        if isinstance(offer_sdp,str):
            try:
                remote_sdp = direct_offer(offer_sdp,paired=paired)
            except ValueError:
                fallback = getattr(getattr(pc,"remoteDescription",None),"sdp",None)
                remote_sdp = fallback if isinstance(fallback,str) else ""
        remote_counts = summarize_candidates(remote_sdp)
        local_counts = summarize_candidates(answer_sdp if isinstance(answer_sdp,str) else "")
        note = getattr(getattr(session,"host",None),"note",None)
        if callable(note):
            note("ice-candidates",flow=_safe_flow(session),paired=bool(paired),
                 remote=remote_counts,local=local_counts)
    observe_handshake(session)


async def addresses(gatherer, servers, budget=.96):
    """Gather host candidates once, probe the same sockets for public endpoints concurrently."""
    await gatherer.gather()
    conn = gatherer._connection
    tasks = set()
    task_iface = {}
    pending_by_iface = {}
    endpoints = {_endpoint_key(c.host,c.port) for c in conn.local_candidates}
    for proto in tuple(conn._protocols):
        host = proto.local_candidate.host
        try:
            local_ip = ipaddress.ip_address(host)
        except ValueError:
            continue
        if local_ip.version==4:
            for name in servers:
                task = asyncio.create_task(server_reflexive_candidate(proto,(name,3478)))
                tasks.add(task)
                task_iface[task] = host
                pending_by_iface[host] = pending_by_iface.get(host,0)+1
    if not tasks:
        return
    deadline = time.monotonic()+budget
    public_ifaces = set()
    multi_deadline_set = False
    single_deadline_set = False
    try:
        while tasks and time.monotonic()<deadline:
            complete,tasks = await asyncio.wait(tasks,timeout=max(.01,deadline-time.monotonic()),
                                                return_when=asyncio.FIRST_COMPLETED)
            if not complete:
                break
            now = time.monotonic()
            for task in complete:
                iface = task_iface.pop(task,None)
                if iface is not None:
                    pending_by_iface[iface] = max(0,pending_by_iface.get(iface,0)-1)
                try:
                    public,_ = task.result()
                except Exception:
                    continue
                if getattr(public,"type",None)!="srflx":
                    continue
                try:
                    mapped = ipaddress.ip_address(public.host)
                    port = int(public.port)
                except (ValueError,TypeError):
                    continue
                if (mapped.is_unspecified or mapped.is_multicast or mapped.is_loopback
                        or not 1<=port<=65535):
                    continue
                address = (mapped.compressed,port)
                if address not in endpoints:
                    endpoints.add(address)
                    conn._local_candidates.append(public)
                if is_public_ip(mapped) and iface is not None:
                    public_ifaces.add(iface)
            if public_ifaces:
                waiting_other = any(count>0 and iface not in public_ifaces
                                    for iface,count in pending_by_iface.items())
                if not waiting_other:
                    if not single_deadline_set:
                        deadline = min(deadline,now+STUN_SINGLE_TAIL)
                        single_deadline_set = True
                elif not multi_deadline_set:
                    deadline = min(deadline,now+STUN_MULTI_TAIL)
                    multi_deadline_set = True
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
