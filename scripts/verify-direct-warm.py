"""Direct startup, relay contention and exact warm-peer ICE policy; no media IO."""
import asyncio
from pathlib import Path
import sys
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parent/'paired-wifi'))
from aiortc import RTCConfiguration, RTCPeerConnection, RTCIceServer
from host import DIRECT_ICE, EXTRA_STUNS, Service, STUN, SupersededOffer
from realtime_clock import run_realtime
from warm_transport import WarmTransport


def servers(conf):
    return [RTCIceServer(**s) for s in conf['iceServers']]


async def check_negotiation():
    service = Service.__new__(Service)
    service.direct_job = service.direct_warm = None
    service.warming = asyncio.get_running_loop().create_future()
    service.warming.set_result(SimpleNamespace(desktop_ice_servers=servers))
    service.relay_configuration = AsyncMock(side_effect=AssertionError('unexpected TURN'))
    direct = servers({'iceServers':DIRECT_ICE})
    service.prime_direct_soon()
    await service.direct_job
    await service.direct_warm.gather
    primed = service.direct_warm.peer
    client = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    client.addTransceiver('video',direction='recvonly')
    ch = client.createDataChannel('proof')
    open_event, reply = asyncio.Event(), asyncio.Event()
    ch.on('open', open_event.set)
    ch.on('message', lambda v:reply.set() if v=='ping' else None)
    await client.setLocalDescription(await client.createOffer())
    start = time.perf_counter()
    peer = await service.take_peer(direct)
    assert peer is primed
    peer.on('datachannel',lambda c:c.on('message',c.send))
    await peer.setRemoteDescription(client.localDescription)
    await peer.setLocalDescription(await peer.createAnswer())
    answer_ms = (time.perf_counter()-start)*1000
    kinds = {line.split(' typ ',1)[1].split()[0] for line in peer.localDescription.sdp.splitlines()
             if line.startswith('a=candidate:')}
    assert 'host' in kinds and 'relay' not in kinds
    await client.setRemoteDescription(peer.localDescription)
    await asyncio.wait_for(open_event.wait(),3)
    ch.send('ping');await asyncio.wait_for(reply.wait(),1)
    await asyncio.gather(client.close(),peer.close())
    await service.direct_job
    fresh = service.direct_warm.peer
    host_only = await service.take_peer([])
    assert fresh is not host_only and host_only.getTransceivers()==[]
    await host_only.close()
    await service.direct_warm.close()
    service.relay_configuration.assert_not_awaited()
    print(f'Warm STUN-only offer to local answer {answer_ms:.1f} ms, actual SCTP echo succeeded')


async def check_credential_contention():
    s = Service.__new__(Service)
    s.gate = asyncio.Lock()
    s.native = SimpleNamespace(desktop_ice_servers=servers)
    paths=[]
    async def answer(desc,session_id,accessory_device=None):
        paths.append((session_id,[url for item in s.agent.ice_servers for url in
                                  ([item.urls] if isinstance(item.urls,str) else item.urls)]))
        return {'sdp':'v=0','type':'answer'}
    s.agent = SimpleNamespace(answer=answer, closed=False)
    s.status = lambda **kw:None
    s.prime_direct_soon = lambda:None
    s.ice = {'iceServers':[STUN, {'urls':'turn:127.0.0.1:3478','username':'qa','credential':'qa'}]}
    s.selected_ice = asyncio.get_running_loop().create_future()
    s.selected_ice.set_result(s.ice)
    waiting, resume=asyncio.Event(),asyncio.Event()
    async def credentials():
        waiting.set();await resume.wait()
    s.relay_configuration=credentials
    async def ask(name,viewer=None,**preferences):
        return await s.create_answer(name,{'viewerId':viewer,'preferences':preferences,'sdp':'v=0'})
    assert s.direct_only
    await asyncio.wait_for(ask('legacy',wifiRelay=True),.25)
    direct_urls = [STUN['urls'], *EXTRA_STUNS['urls']]
    assert not waiting.is_set() and paths.pop()==('legacy',direct_urls)
    s.direct_only=False  # Exercise the optional relay path only in this fixture.
    relay=asyncio.create_task(ask('relay',wifiRelay=True))
    await asyncio.wait_for(waiting.wait(),.25)
    assert not s.gate.locked()
    await asyncio.wait_for(ask('normal',wifiRelay=False),.25)
    await asyncio.wait_for(ask('strict',wifiRelay=True,directOnly=True),.25)
    resume.set();await relay
    direct_urls = [STUN['urls'], *EXTRA_STUNS['urls']]
    assert paths == [('normal',direct_urls),('strict',direct_urls),
                     ('relay',[STUN['urls'],'turn:127.0.0.1:3478'])]
    waiting.clear();resume.clear()
    old=asyncio.create_task(ask('delayed','same',wifiRelay=True))
    await asyncio.wait_for(waiting.wait(),.25)
    await ask('fresh','same',directOnly=True)
    resume.set()
    try:
        await old
        raise AssertionError('late offer retired the newer session')
    except SupersededOffer:
        pass
    assert paths[-1]==('fresh',direct_urls) and not s._pending_offers
    p=WarmTransport();p.start([])
    miss=await p.take(servers({'iceServers':[STUN]}))
    assert miss is not p.peer
    await asyncio.gather(p.close(),miss.close())
    print('Relay credential wait left the offer gate free, strict and ordinary direct ignored cached TURN, relay retained TURN, mismatched warm peer rejected')


async def main():
    await check_credential_contention()
    await check_negotiation()
    from rtc_agent import DesktopAgent
    closed = set()
    all_started = asyncio.Event()
    def record(name,viewer,expired):
        async def close():
            closed.add(name)
            if len(closed)==3:all_started.set()
            await asyncio.wait_for(all_started.wait(),.2)
        return SimpleNamespace(session_id=name, viewer_id=viewer, closed=False,
            expired=lambda:expired, close=close, answer_result=name)
    active=SimpleNamespace(closed=False,sessions=[record('one','old',True),record('two','old',True),
                                     record('replace','same',False),record('keep','other',False),
                                     record('answer','same',False)])
    assert await DesktopAgent.answer(active,{'viewerId':'same'},'answer')=='answer'
    assert closed=={'one','two','replace'}
    print('Expired and replaced sessions retired concurrently without touching another live viewer')

if __name__ == '__main__':
    run_realtime(main())
