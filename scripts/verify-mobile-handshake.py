"""Authenticated mobile observations, TURN refresh and abandoned ICE cleanup."""
import asyncio
from pathlib import Path
import sys
import time
from types import SimpleNamespace
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch
sys.path.insert(0,str(Path(__file__).resolve().parent/'paired-wifi'))
from host import Service,transport_summary,TURN_ISSUER


class Peer:
    connectionState='connecting'
    iceConnectionState='checking'

    def on(self, name, callback):
        assert name=='connectionstatechange'
        self.callback=callback


async def check(mode, success, with_candidate):
    s=Service.__new__(Service)
    pc=Peer()
    session=SimpleNamespace(pc=pc,session_id='a',closed=False,close=AsyncMock())
    s.agent=SimpleNamespace(sessions=[session] if mode=='desktop' else [])
    s.pad=SimpleNamespace(sessions={'a':pc} if mode=='pad' else {},close=AsyncMock())
    summary=[]
    s.diag=lambda name,**info:summary.append((name,info))
    candidate='a=candidate:1 1 UDP 42 192.0.2.45 2345 typ srflx\r\n'
    desc={'type':'offer','sdp':'v=0\r\n'+(candidate if with_candidate else ''),'clientKind':'phone',
          'iceStage':'routed' if with_candidate else 'reverse','iceCount':int(with_candidate),'mode':mode}
    s.observe_handshake('a',desc,{'sdp':candidate},reverse_timeout=.02)
    if success:
        pc.connectionState='connected'
        pc.callback()
    await asyncio.sleep(.05)
    assert '192.0.2.45' not in str(summary)
    assert summary[0][1]['answer']==['srflx']
    should_close=not success and not with_candidate
    assert session.close.await_count==int(mode=='desktop' and should_close)
    assert s.pad.close.await_count==int(mode=='pad' and should_close)


async def check_cold_retry():
    # No real credentials, network requests or proxy allocations.
    s=Service.__new__(Service)
    s.rolling=False
    s.ice_lock=asyncio.Lock()
    s.ice=None
    s.stats={}
    s.last_used=time.monotonic()
    s.status=lambda **values:s.stats.update(values)
    s.prepare_route=AsyncMock(return_value={})
    s.is_light_sleep=lambda: False
    first=asyncio.Event()
    release=asyncio.Event()
    requests=[]
    warm=[]
    s.warm_relay_soon=lambda **kwargs:warm.append(kwargs)
    assert s.direct_only
    s._refresh_relay_if_due(time.monotonic())
    assert not warm
    s.direct_only=False  # Exercise the opt-in path with a simulated server.
    class Client:
        def __init__(self, **kwargs):assert kwargs['trust_env'] is False
        async def __aenter__(self):return self
        async def __aexit__(self,*args):pass
        @asynccontextmanager
        async def get(self,*args,**kwargs):
            assert kwargs['allow_redirects'] is False
            requests.append((bool(kwargs.get('proxy')),kwargs['timeout'].total))
            if len(requests)<=2:
                first.set()
                await release.wait()
                raise asyncio.TimeoutError()
            conf={'iceServers':[{'urls':['turn:test.invalid:3478'],'username':'test','credential':'example'}]}
            yield SimpleNamespace(raise_for_status=lambda:None,json=AsyncMock(return_value=conf))
    cfg={'url':TURN_ISSUER,'agentKey':'test'}
    stub=SimpleNamespace(load_configuration=lambda:cfg)
    with patch.dict(sys.modules,{'desktop_host':stub}),patch('host.aiohttp.ClientSession',Client):
        one=asyncio.create_task(s.relay_configuration())
        await asyncio.wait_for(first.wait(),2)
        two=asyncio.create_task(s.relay_configuration())
        await asyncio.sleep(0)
        release.set()
        results=await asyncio.gather(one,two,return_exceptions=True)
        assert all(isinstance(value, RuntimeError) for value in results)
        assert requests==[(False,1.8),(False,3.2)] and s.relay_failures==1 and s.ice is None
        due=s.relay_refresh_at
        s._refresh_relay_if_due(due-.1)
        s.rolling=True
        s._refresh_relay_if_due(due)
        s.rolling=False
        s.is_light_sleep=lambda: True
        s._refresh_relay_if_due(due)
        assert not warm
        s.is_light_sleep=lambda: False
        s._refresh_relay_if_due(due)
        s._refresh_relay_if_due(due+1)
        assert warm==[{'refresh':True}]
        restored=await s.relay_configuration(refresh=True)
        assert restored['relayAvailable'] and s.relay_failures==0
        assert requests[-1]==(False,1.8) and s.stats.get('lastRelayConfigRoute')=='direct'
        await s.selected_ice
        s._refresh_relay_if_due(due+30)
        assert len(warm)==1
        s.ice=None
        s.relay_failures=4
        s._refresh_relay_if_due(s.last_used+90)
        assert len(warm)==1


async def main():
    await check_cold_retry()
    assert transport_summary({'iceStage':'secret','iceCount':True,'clientKind':'unknown'})=={}
    assert transport_summary({'iceStage':['bad'],'iceCount':129,'clientKind':None})=={}
    for mode in ('desktop','pad'):
        for success in (True,False):
            for with_candidate in (True,False):
                await check(mode,success,with_candidate)
    s=Service.__new__(Service)
    s.ice_lock=asyncio.Lock()
    s.ice={'iceServers':[]}
    s.ice_until=time.monotonic()+20
    async with s.ice_lock:
        # An ongoing refresh never puts a viewer behind the network operation.
        assert await asyncio.wait_for(s.relay_configuration(),.2) is s.ice
    print('PASS mobile diagnostics, concurrent TURN refresh and idle reverse handshake cleanup')


if __name__=='__main__':asyncio.run(main())
