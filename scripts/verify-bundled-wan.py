"""Regression for a browser that only signals ICE on the primary video mid."""
import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parent/'paired-wifi'))
import warm_transport as warm
from aiortc import RTCBundlePolicy, RTCConfiguration, RTCIceServer, RTCPeerConnection, RTCSessionDescription, sdp
from realtime_clock import run_realtime
from control_transport import isolate_control


async def offer_with_camera(separate, prewarmed, missing_input=False, reverse=False):
    browser=RTCPeerConnection(RTCConfiguration(iceServers=[],bundlePolicy=(
        RTCBundlePolicy.BALANCED if separate else RTCBundlePolicy.MAX_BUNDLE)))
    for kind in ('video','audio','video'):browser.addTransceiver(kind)
    channel=browser.createDataChannel('input')
    await browser.setLocalDescription(await browser.createOffer())
    offer=sdp.SessionDescription.parse(browser.localDescription.sdp)
    first=offer.media[0]
    assert first.kind=='video' and first.ice_candidates
    if reverse:
        # The browser can reach the answer, but has no public address in
        # its offer. The host must accept its authenticated inbound check.
        first.ice_candidates.clear()
        first.ice_candidates_complete=False
    expected={(c.ip,c.port) for c in first.ice_candidates}
    for media in offer.media[1:]:
        if missing_input and media.kind=='application':
            media.port=9
            media.ice_candidates.clear()
            media.ice_candidates_complete=True
        elif not separate or media.kind!='application':
            media.ice_candidates.clear()
            media.ice_candidates_complete=False
    if prewarmed:
        pool=warm.WarmTransport()
        pool.start([])
        pc=await pool.take([],claim_gather=True)
    else:
        pc=warm.new_peer([])
    try:
        pc.on('datachannel',lambda ch:ch.on('message',ch.send))
        opened=asyncio.Event()
        channel.on('open',opened.set)
        receipt=asyncio.Event()
        channel.on('message',lambda data:receipt.set() if data=='receipt' else None)
        if prewarmed:pc.getTransceivers()[0].direction='sendonly'
        else:pc.addTransceiver('video',direction='sendonly')
        pc.addTransceiver('audio',direction='sendonly')
        pc.addTransceiver('video',direction='sendonly')
        desc,split=isolate_control(RTCSessionDescription(sdp=str(offer),type='offer'),separate)
        assert split==(separate and not missing_input)
        await pc.setRemoteDescription(desc)
        video=pc.getTransceivers()[0].receiver.transport
        assert all(t.receiver.transport is video for t in pc.getTransceivers())
        assert (pc.sctp.transport is not video)==split
        actual={(c.host,c.port) for c in video.transport._connection.remote_candidates}
        assert actual==expected,(len(actual),len(expected))
        answer,_=isolate_control(await pc.createAnswer(),split)
        await pc.setLocalDescription(answer)
        await browser.setRemoteDescription(pc.localDescription)
        await asyncio.wait_for(opened.wait(),4)
        channel.send('receipt')
        await asyncio.wait_for(receipt.wait(),1)
    finally:
        await asyncio.gather(pc.close(),browser.close())


async def check_allocations():
    routes=warm.relay_endpoints([
        RTCIceServer(['turn:udp.example?transport=udp']*2,'one','test1'),
        RTCIceServer('turn:tcp.example?transport=tcp','two','test2'),
        RTCIceServer('turns:tls.example:443?transport=tcp','three','test3')])
    assert len(routes)==3
    assert [(r['turn_transport'],r['turn_ssl']) for r in routes]==[('udp',False),('tcp',True),('tcp',False)]
    connection=SimpleNamespace(_closed=False,_protocols=[])
    stopped=[]
    async def allocate(**kw):
        name=kw['turn_server'][0].split('.')[0]
        assert kw['turn_username']=={'udp':'one','tcp':'two','tls':'three'}[name]
        if name=='udp':
            try:await asyncio.Future()
            finally:stopped.append('udp')
        if name=='tls':raise OSError('temporarily unreachable')
        return name,SimpleNamespace(transport=SimpleNamespace(close=lambda:stopped.append(name)))
    with patch.object(warm,'relayed_candidate',allocate):
        chosen=await warm.first_live_relay(connection,1,routes,stagger=.001,timeout=.2)
        assert chosen=='tcp' and stopped==['udp'] and connection.turn_transport=='tcp'
        assert len(connection._protocols)==1
        assert await warm.first_live_relay(connection,1,routes[:1],timeout=.01) is None
        assert stopped==['udp','udp']
        pick=asyncio.create_task(warm.first_live_relay(connection,1,routes[:1]))
        await asyncio.sleep(.01)
        pick.cancel()
        await asyncio.gather(pick,return_exceptions=True)
        assert pick.cancelled() and len(stopped)==3


async def main():
    await check_allocations()
    for split in (False,True):
        for ready in (False,True):
            await offer_with_camera(split,ready)
            if not split:await offer_with_camera(split,ready,reverse=True)
            if split:await offer_with_camera(split,ready,missing_input=True)
    print('PASS blocked UDP, TURN credentials, cancellation, camera BUNDLE and split control on cold and warm peers')


if __name__=='__main__':run_realtime(main())
