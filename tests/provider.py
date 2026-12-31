"""Direct WebRTC echo between two disposable clients on loopback.
Only the initial negotiation goes through the configured signaling server.
"""
import asyncio
import json
import re
import secrets
import time
from unittest.mock import patch

import aiohttp
from aiortc import RTCPeerConnection, RTCConfiguration, RTCSessionDescription

from engine.signal import BROKER


async def exchange():
    base = time.perf_counter()
    digest = lambda:secrets.token_hex(16)
    a,b,ref = "diag-"+digest(),"diag-"+digest(),"dc_"+digest()
    async def read(ws, target):
        while True:
            msg = await ws.receive()
            if msg.type!=aiohttp.WSMsgType.TEXT:
                reason = re.sub(r'[A-Za-z0-9_+/=-]{18,}', '[omitted]',str(msg.extra or ''))[:80]
                print("closed",target,msg.type.name,ws.close_code,reason)
                raise ConnectionError()
            event = json.loads(msg.data)
            if event.get("type")==target:
                print(target,round(time.perf_counter()-base,3),flush=True)
                return event
            if event.get("type") in {"ERROR","INVALID-KEY","ID-TAKEN","EXPIRE"}:
                raise ConnectionError(event["type"])

    async def arrive(ws, other, kind):
        jobs = [asyncio.create_task(read(ws,kind)),asyncio.create_task(read(other,'LEAVE'))]
        try:
            done,pending = await asyncio.wait(jobs,return_when=asyncio.FIRST_COMPLETED)
            return await next(iter(done))
        finally:
            for j in jobs:
                j.cancel()
            await asyncio.gather(*jobs,return_exceptions=True)

    async with aiohttp.ClientSession(trust_env=False) as client:
        join = lambda who:client.ws_connect(BROKER,params=dict(id=who,key='peerjs',token=digest(),version="1.5.5"))
        async with join(a) as wa, join(b) as wb:
            await asyncio.gather(read(wa,"OPEN"),read(wb,"OPEN"))
            pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
            pc2 = RTCPeerConnection(RTCConfiguration(iceServers=[]))
            signal = asyncio.Event()
            try:
                dc = pc.createDataChannel("health")
                dc.on("open",lambda:dc.send("ready"))
                dc.on("message",lambda data:signal.set() if data=="ready" else None)
                @pc2.on('datachannel')
                def echo(channel):
                    channel.on("message",lambda data:channel.send(data))
                await pc.setLocalDescription(await pc.createOffer())
                payload = dict(type='data',connectionId=ref,browser="DiannowPro",label="health",
                               serialization="raw",reliable=True,
                               sdp=dict(type="offer",sdp=pc.localDescription.sdp))
                await wa.send_json(dict(type='OFFER',dst=b,payload=payload))
                arrived = await arrive(wb,wa,"OFFER")
                assert arrived["src"]==a
                await pc2.setRemoteDescription(RTCSessionDescription(**arrived["payload"]["sdp"]))
                await pc2.setLocalDescription(await pc2.createAnswer())
                answer = dict(type='data',connectionId=ref,browser="DiannowPro",
                               sdp=dict(type="answer",sdp=pc2.localDescription.sdp))
                await wb.send_json(dict(type="ANSWER",dst=a,payload=answer))
                reply = await arrive(wa,wb,"ANSWER")
                assert reply["src"]==b
                await pc.setRemoteDescription(RTCSessionDescription(**reply["payload"]["sdp"]))
                await asyncio.wait_for(signal.wait(),6)
                print("echo-ok",round(time.perf_counter()-base,3),flush=True)
            finally:
                await asyncio.gather(pc.close(),pc2.close())


async def main():
    with patch('aioice.ice.get_host_addresses',return_value=['127.0.0.1']):
        try:
            await asyncio.wait_for(exchange(),22)
        except Exception as exc:
            print('failed',type(exc).__name__)
            raise SystemExit(1)


if __name__=="__main__":
    asyncio.run(main())
