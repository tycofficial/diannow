"""Mixed remote ICE candidates, late mDNS fallback, mDNS-only and cancellation."""
import asyncio
from unittest.mock import patch

from aioice import ice
from aioice.mdns import MDnsProtocol
from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
from ice_mdns import enable_deferred_mdns
from realtime_clock import run_realtime


async def exercise(*,numeric,close_early=False):
    config=RTCConfiguration(iceServers=[])
    a,b=RTCPeerConnection(config),RTCPeerConnection(config)
    data=a.createDataChannel('proof')
    b.createDataChannel('gather-only',negotiated=True,id=65534)
    enable_deferred_mdns(b)
    transport=b.sctp.transport.transport
    installed=transport.addRemoteCandidate
    enable_deferred_mdns(b)
    assert installed is transport.addRemoteCandidate
    a_open,pong=asyncio.Event(),asyncio.Event()
    data.on('open',a_open.set)
    data.on('message',lambda v:pong.set() if v=='proof' else None)
    b.on('datachannel',lambda ch:ch.on('message',ch.send))
    entered,resolve,cancelled=asyncio.Event(),asyncio.Event(),asyncio.Event()
    async def lookup(self,name,timeout=1.0):
        assert name=='fixture.local'
        entered.set()
        try:await resolve.wait()
        except asyncio.CancelledError:
            cancelled.set();raise
        return '127.0.0.1'

    with patch.object(ice,'get_host_addresses',return_value=['127.0.0.1']),patch.object(MDnsProtocol,'resolve',lookup):
        try:
            await a.setLocalDescription(await a.createOffer())
            original=a.localDescription.sdp
            cand=next(line for line in original.splitlines() if line.startswith('a=candidate:'))
            parts=cand.split()
            port=int(parts[5])
            name=parts[:];name[4]='fixture.local'
            # No socket listens here. Leave the named candidate's valid port
            # unchanged. Its record must survive EOC and be eligible for ICE.
            other=parts[:];other[5]='9'
            lines=[' '.join(name)]
            if numeric:lines.append(' '.join(other))
            desc=RTCSessionDescription(sdp=original.replace(cand,'\r\n'.join(lines)),type='offer')
            remote=asyncio.create_task(b.setRemoteDescription(desc))
            await asyncio.wait_for(entered.wait(),1)
            if numeric:
                await asyncio.wait_for(asyncio.shield(remote),.4)
                assert transport._connection._remote_candidates_end
                assert transport._connection._remote_candidates_resolving==1
                assert [c.port for c in transport.getRemoteCandidates()]==[9]
                assert 'fixture.local' in b.remoteDescription.sdp
                await b.setLocalDescription(await b.createAnswer())
                if close_early:
                    await asyncio.wait_for(b.close(),1)
                    assert cancelled.is_set() and not transport._diannow_mdns_tasks
                    assert not transport._connection._remote_candidates_resolving
                    return
            else:
                await asyncio.sleep(.02)
                assert not remote.done() and not transport._connection._remote_candidates_end
            resolve.set()
            await asyncio.wait_for(remote,1)
            if transport._diannow_mdns_tasks:
                await asyncio.gather(*tuple(transport._diannow_mdns_tasks))
            assert transport._connection._remote_candidates_end and not transport._connection._remote_candidates_resolving
            assert port in [c.port for c in transport.getRemoteCandidates()]
            if not numeric:await b.setLocalDescription(await b.createAnswer())
            await a.setRemoteDescription(b.localDescription)
            await asyncio.wait_for(a_open.wait(),2)
            data.send('proof');await asyncio.wait_for(pong.wait(),1)
            nominated=transport._connection._nominated[1]
            assert nominated.remote_candidate.port==port
        finally:
            resolve.set()
            await asyncio.gather(a.close(),b.close())


async def main():
    await exercise(numeric=True)
    await exercise(numeric=False)
    await exercise(numeric=True,close_early=True)
    print('Verified late mDNS fallback despite unusable numeric IP/port and EOC, '
          'mDNS-only offer retention, usable DTLS/SCTP echo, idempotency and pending resolution cancellation.')


if __name__=='__main__':run_realtime(main())
