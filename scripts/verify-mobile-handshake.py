"""Authenticated mobile observations, TURN refresh and abandoned ICE cleanup."""
import asyncio
from pathlib import Path
import sys
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock
sys.path.insert(0,str(Path(__file__).resolve().parent/'paired-wifi'))
from host import Service,transport_summary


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


async def main():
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
