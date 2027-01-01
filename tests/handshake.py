"""Exercise the production Host.open path with a disposable paired device.

The peers bind only the loopback address. Default tests keep the guard locked.
Optional --generated uses a synthetic test guard and a chart-only source.
No request to view or control hardware is made, even after verification.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import secrets
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

import aiohttp

from engine.access import compact, decrypt, encrypt
from engine.host import Host
from engine.negotiation import digest, split
from engine.signal import BROKER
from tests.soak import temporary_identity


async def relay(host, client, offer, public):
    if not public:
        return await host.exchange.incoming(dict(offer,src=client))
    params = dict(id=client, key="peerjs", token=secrets.token_hex(16), version="1.5.5")
    async with aiohttp.ClientSession(trust_env=False) as endpoint:
        async with asyncio.timeout(24), endpoint.ws_connect(BROKER,params=params,max_msg_size=98304) as socket:
            while True:
                msg = await socket.receive()
                if msg.type!=aiohttp.WSMsgType.TEXT:
                    raise ConnectionError("Close code " + str(socket.close_code))
                result = msg.json()
                if result.get("type")=="OPEN":
                    await socket.send_str(compact(offer))
                if result.get("type")=="ANSWER" and result.get("src")==host.store.host:
                    return result


async def roundtrip(host, handle, key, public):
    from aiortc import RTCConfiguration,RTCBundlePolicy,RTCPeerConnection,RTCSessionDescription
    client = "test-"+secrets.token_hex(16)
    page = secrets.token_hex(16)
    ticket = secrets.token_hex(16)
    base = time.perf_counter()
    peer = RTCPeerConnection(RTCConfiguration(iceServers=[],bundlePolicy=RTCBundlePolicy.MAX_BUNDLE))
    picture = peer.addTransceiver("video", direction="recvonly")
    charts = getattr(host,"generated",False)
    peer.addTransceiver("audio", direction="sendrecv")
    lane = peer.createDataChannel("control")
    replies = asyncio.Queue()
    opened = asyncio.Event()
    lane.on("message", lambda data:replies.put_nowait(json.loads(data)))
    lane.on("open", opened.set)
    cid = iter(range(1,100))
    try:
        await peer.setLocalDescription(await peer.createOffer())
        description,ice = split(peer.localDescription.sdp)
        sealed = encrypt(key,dict(action="negotiate",page=page,**ice),
                         "ask",client,host.store.host,handle,ticket)
        payload = dict(type="media",connectionId="mc_"+ticket,sdp=dict(type="offer",sdp=description),
                       metadata=dict(v=121,handle=handle,box=sealed))
        ack = await relay(host,client,dict(type="OFFER",dst=host.store.host,payload=payload),public)
        assert ack is not None and ack["payload"]["connectionId"]==payload["connectionId"]
        answer = ack["payload"]["sdp"]
        await peer.setRemoteDescription(RTCSessionDescription(**answer))
        await asyncio.wait_for(opened.wait(),8)
        elapsed = lambda:round((time.perf_counter()-base)*1000)
        ready = elapsed()
        assert host.snapshot()["pendingLogin"]==1
        assert not host.snapshot()["desktopSessions"]
        session = next(s for s in host.sessions.values() if s.page==page)
        assert not session.authenticated and not session.control()
        assert not session.video.accepted and (charts or not session.video.active)
        assert not session.can_send() and not session.can_input()

        async def call(op, **fields):
            message_id = next(cid)
            lane.send(compact(dict(id=message_id,op=op,**fields)))
            async with asyncio.timeout(6):
                while True:
                    received = await replies.get()
                    if received.get('id')==message_id:
                        assert received.get("ok")
                        return received["data"]

        async def auth(action, **fields):
            ticket = secrets.token_hex(16)
            path = client,host.store.host,handle,ticket
            message = dict(action=action,answer=digest(answer["sdp"]),**fields)
            response = await call("auth",ticket=ticket,box=encrypt(key,message,"ask",*path))
            body = decrypt(key,response["box"],"reply",*path)
            assert body["answer"]==digest(answer["sdp"])
            return body

        hello = await auth("hello")
        assert not session.authenticated and not session.video.accepted
        assert charts or not session.video.active
        reply = await auth("connect",nonce=hello["nonce"])
        assert reply["accepted"] and session.authenticated
        state = await call("state",connectionKind="open")
        assert state["access"]==("control" if charts else "locked") and state["view"]=="off"
        assert not state["video"]["videoActive"] and host.snapshot()["desktopSessions"]==1
        metrics={}
        if charts:
            assert not public and session.video.worker_module=="tests.feed"
            view=await call("view",mode="desktop",confirmDisplay=True)
            first=await asyncio.wait_for(picture.receiver.track.recv(),5)
            assert (first.width,first.height)==(480,270)
            metrics.update(decodeMs=elapsed(),warm=session.video.prepared)
            assert not session.connection.shown
            lane.send(compact(dict(op="visible",ticket=view["frameTicket"],browserMs=elapsed())))
            second=await asyncio.wait_for(picture.receiver.track.recv(),4)
            assert second.pts>first.pts
            async with asyncio.timeout(2):
                while not session.connection.shown:
                    await asyncio.sleep(.01)
            assert session.connection.stage=="visible"
        lane.send(compact(dict(op="bye")))
        await asyncio.wait_for(session.closed.wait(),6)
        assert len(host.sessions)==0
        assert not session.video.active and not session.video.accepted
        return dict(openMs=ready,verifiedAndClosedMs=elapsed(),**metrics)
    finally:
        await peer.close()


async def main(path, public, cycles=2, charts=False):
    handle,key = temporary_identity(path)
    host = Host(path)
    host.servers = ()
    if charts:
        if public:
            raise ValueError("Generated media is local only")
        from types import SimpleNamespace
        from tests.lab import LabSession, SyntheticGuard, DummyRouter, DelayedLayout, LabPower
        os.environ["PRO_GENERATED_SIZE"]="480x270"
        os.environ["PRO_SOURCE_HZ"]="6"
        host.guard=SyntheticGuard(host.access)
        host.layout=DelayedLayout()
        host.router=DummyRouter()
        host.power=LabPower(path,host.router)
        host.loaded=SimpleNamespace(Session=LabSession)
        host.generated=True
        host.calibration=host.reflect=host.testing=False
        host.fail_views=0
        host.audit=[]
    job = asyncio.create_task(host.broker.run()) if public else None
    try:
        if job:
            async with asyncio.timeout(17):
                while not host.broker.live:
                    await asyncio.sleep(.1)
        for i in range(cycles):
            print(dict(attempt=i+1,**await roundtrip(host,handle,key,public)),flush=True)
            await asyncio.sleep(.5)
    finally:
        if job:
            job.cancel()
            await asyncio.gather(job,return_exceptions=True)
        await host.reserve.close()
        await host.exchange.close()
        await asyncio.gather(*(s.close() for s in tuple(host.sessions.values())), return_exceptions=True)


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument('--public',action='store_true')
    parser.add_argument('--cycles',type=int,default=2,choices=range(1,21))
    parser.add_argument('--generated',action='store_true')
    opts = parser.parse_args()
    if opts.public and opts.generated:
        parser.error('use local signaling for generated frames')
    if opts.public and opts.cycles>2:
        parser.error('use local signaling for repeated connections')
    with tempfile.TemporaryDirectory(prefix='pro-join-') as path:
        with patch('aioice.ice.get_host_addresses',return_value=['127.0.0.1']):
            asyncio.run(main(Path(path),opts.public,opts.cycles,opts.generated))
