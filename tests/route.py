"""Limited STUN timing and ICE loopback for the two ephemeral endpoints created here.

No argument accepts an arbitrary target. No address or credential is logged.
The public-only round trip measures NAT hairpin support, not a separate network.
"""
import asyncio
import ipaddress
import json
import secrets
import time

from aioice import Connection
from aioice.ice import server_reflexive_candidate
from engine.signal import DOMAINS


def public_candidates(sdp):
    """Only test sessions call this. Restrict both endpoints before negotiation."""
    lines = []
    for row in sdp.splitlines():
        if row.startswith("a=candidate:"):
            parts = row.split()
            if len(parts)<8 or parts[7]!="srflx" or not ipaddress.ip_address(parts[4]).is_global:
                continue
        if row.startswith("c="):
            row = "c=IN IP4 0.0.0.0"
        lines.append(row)
    return "\r\n".join(lines)+"\r\n"


def inspect_path(peer):
    if not peer.sctp:
        return None
    pairs = peer.sctp.transport.transport._connection._nominated
    active = next(iter(pairs.values()),None)
    if active is None:
        return None
    return dict(globalRemote=ipaddress.ip_address(active.remote_candidate.host).is_global,
                kind=active.remote_candidate.type,protocol=active.remote_candidate.transport)


async def discover(protocol, domain):
    start = time.perf_counter()
    try:
        async with asyncio.timeout(2.4):
            result,_ = await server_reflexive_candidate(protocol,(domain,3478))
            return result, round((time.perf_counter()-start)*1000)
    except Exception:
        return None,None


async def trial(public,passive=False):
    peers = [Connection(ice_controlling=i==0,use_ipv6=not public) for i in range(2)]
    result = {"path":"gateway-reflection" if public else "local","passive":passive,"echo":False}
    try:
        await asyncio.gather(*(p.gather_candidates() for p in peers))
        advertised = []
        for p in peers:
            if public:
                protocols = [pr for pr in p._protocols if pr.local_candidate.component==1]
                if len(protocols)!=1:
                    result["skipped"]="multiple-interfaces" if protocols else "offline"
                    return result
                entries = await asyncio.gather(*(discover(protocols[0],name) for name in DOMAINS))
                unique = {(c.host,c.port):c for c,t in entries if c and ipaddress.ip_address(c.host).is_global}
                result.setdefault("discovery",[]).append({
                    "ms":[t for _,t in entries],
                    "withinBudget":sum(t is not None and t<=960 for _,t in entries),
                    "publicMappings":len(unique)})
                advertised.append(list(unique.values()))
            else:
                advertised.append(p.local_candidates)
        if not all(advertised):
            result["skipped"]="no-public-candidate" if public else "no-interface"
            return result
        for idx,p in enumerate(peers):
            partner = peers[1-idx]
            p.remote_username = partner.local_username
            p.remote_password = partner.local_password
            if passive and idx==1:
                continue
            for candidate in advertised[1-idx]:
                await p.add_remote_candidate(candidate)
            await p.add_remote_candidate(None)
        start = time.perf_counter()
        async with asyncio.timeout(5):
            await asyncio.gather(*(p.connect() for p in peers))
            result["setupMs"] = round((time.perf_counter()-start)*1000)
            a,b = peers
            latency=[]
            for _ in range(5):
                data = secrets.token_bytes(24)
                t = time.perf_counter()
                await a.send(data)
                packet = await b.recv()
                if packet!=data:
                    return result
                await b.send(packet)
                if await a.recv()!=data:
                    return result
                latency.append(round((time.perf_counter()-t)*1000,2))
                await asyncio.sleep(.045)
            result.update(echo=True,medianMs=sorted(latency)[2])
    except Exception as exc:
        result["error"]=type(exc).__name__
    finally:
        await asyncio.gather(*(p.close() for p in peers),return_exceptions=True)
    return result


async def main():
    for public,passive in ((False,False),(True,True),(True,False)):
        print(json.dumps(await trial(public,passive)),flush=True)


if __name__=="__main__":
    asyncio.run(main())
