"""Rendezvous only. Media, input and files never use the signaling socket."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import random
import time
from collections import OrderedDict

import aiohttp

from .access import DEVICE, PEER, TICKET, Gate, Quota, captcha, compact, decrypt
from .negotiation import combine

BROKER = "wss://0.peerjs.com/peerjs"
DOMAINS = ("stun.hitv.com","stun.chat.bilibili.com","stun.miwifi.com","stun.cloudflare.com")


class Exchange:
    """One offer per transport. Challenges run inside its reliable control lane."""
    def __init__(self, vault, on_offer, note):
        self.vault,self.connect,self.note = vault,on_offer,note
        self.gate = Gate(vault)
        self.new_devices = Quota(18,6)
        self.unpaired_pre = Quota(24,6)
        self.known = Quota(80,24)
        self.requests = set()
        self.cache = OrderedDict()
        self.jobs = set()
        self.unpaired_jobs = set()
        self.max_jobs = 32
        self.max_unpaired_jobs = 8
        self.limit = asyncio.Semaphore(4)
        self.unpaired_limit = asyncio.Semaphore(2)
        self.invalid = 0

    async def dispatch(self, client, handle, secret, message):
        action = message.get("action")
        if action=="hello":
            data = self.gate.challenge(client,handle)
            if "salt" in data:
                question = self.gate.openings[data["nonce"]].code
                data["image"] = await asyncio.to_thread(captcha,question)
            return data
        try:
            accepted = self.gate.consume(client,handle,message)
        except (ValueError,TypeError):
            accepted = False
        if not accepted:
            return dict(error="验证未通过，请重新登录",retry="challenge")
        if handle.startswith("r-"):
            if action!="login":
                return dict(error="请先配对")
            name,key = await asyncio.to_thread(self.vault.remember)
            self.note("paired")
            return dict(handle=name,secret=key)
        if action!="connect" or not await asyncio.to_thread(self.vault.valid,handle,secret):
            return dict(error="本次授权已失效")
        return dict(accepted=True)

    async def negotiate(self, src, rid, handle, metadata, public):
        paired = handle.startswith("d-")
        if not paired:
            # Bound unpaired traffic before expensive ECDH / AEAD work while
            # keeping the paired semaphore and job slots reserved for trusted browsers.
            if not self.unpaired_pre.take(src):
                self.note("unpaired-limited")
                return None
            point = metadata.get("point")
            if not isinstance(point,str) or not 1<=len(point)<=128:
                return None
        gate = self.limit if paired else self.unpaired_limit
        async with gate:
            key = await asyncio.to_thread(self.vault.key,handle,metadata.get("point"))
            path = src,self.vault.host,handle,rid
            incoming = decrypt(key,metadata["box"],"ask",*path)
            page = incoming.get("page")
            if incoming.get("action")!="negotiate" or not isinstance(page,str) or not TICKET.fullmatch(page):
                return None
            sdp = combine(public,incoming)
            rate = self.known if paired else self.new_devices
            if not rate.take(handle):
                self.note("offer-limited")
                return None
            self.note("offer")
            try:
                async with asyncio.timeout(14):
                    answer = await self.connect(handle,key,page,sdp,src)
            except TimeoutError:
                self.note("answer-timeout")
                return None
            except Exception as exc:
                self.note("answer-error",type(exc).__name__)
                return None
            # ANSWER has no metadata field in PeerServer. Verify the answer
            # transcript on the new control channel before requesting login.
            self.note("answer")
            return dict(type="ANSWER",dst=src,payload=dict(type="media",connectionId='mc_'+rid,
                        sdp=dict(type="answer",sdp=answer)))

    async def incoming(self, packet):
        if not isinstance(packet,dict) or packet.get("type")!="OFFER":
            return None
        try:
            src,payload = packet["src"],packet["payload"]
            rid,meta = payload["connectionId"].removeprefix('mc_'),payload["metadata"]
            if (not isinstance(meta,dict) or meta.get("v")!=121 or payload["type"]!="media"
                    or payload["sdp"]["type"]!="offer"):
                return None
            handle,public = meta["handle"],payload["sdp"]["sdp"]
            if not (PEER.fullmatch(src) and TICKET.fullmatch(rid) and DEVICE.fullmatch(handle)):
                return None
            if not (isinstance(public,str) and 128<len(public)<36000 and len(meta["box"])<32768):
                return None
            # Coalesce only this exact SDP and the same authenticated envelope.
            cid = (src,rid,handle,hashlib.sha256((meta["box"]+"\0"+public).encode()).digest())
            while self.cache and (len(self.cache)>96 or next(iter(self.cache.values()))[0]<time.monotonic()):
                self.cache.popitem(last=False)
            if cid in self.cache:
                return self.cache[cid][1]
            if cid in self.requests:
                return None
            self.requests.add(cid)
            try:
                reply = await self.negotiate(src,rid,handle,meta,public)
                if reply:
                    self.cache[cid] = (time.monotonic()+32,reply)
                return reply
            finally:
                self.requests.discard(cid)
        except Exception as exc:
            if type(exc) in (NameError,AttributeError,RuntimeError,UnboundLocalError):
                self.note('signal-handler-error',type(exc).__name__)
            self.invalid += 1
            return None

    async def deliver(self, packet, write):
        response = await self.incoming(packet)
        if response:
            try:
                await write(compact(response))
            except Exception as exc:
                self.note("signal-write",type(exc).__name__)

    @staticmethod
    def _is_paired_offer(packet):
        if not isinstance(packet,dict) or packet.get("type")!="OFFER":
            return False
        payload = packet.get("payload")
        if not isinstance(payload,dict):
            return False
        meta = payload.get("metadata")
        handle = meta.get("handle") if isinstance(meta,dict) else None
        return isinstance(handle,str) and handle.startswith("d-") and bool(DEVICE.fullmatch(handle))

    def receive(self, packet, write):
        paired = self._is_paired_offer(packet)
        if len(self.jobs)>=self.max_jobs:
            return
        if not paired and len(self.unpaired_jobs)>=self.max_unpaired_jobs:
            self.note("unpaired-limited")
            return
        task = asyncio.create_task(self.deliver(packet,write))
        self.jobs.add(task)
        if not paired:
            self.unpaired_jobs.add(task)
        def finished(job):
            self.jobs.discard(job)
            self.unpaired_jobs.discard(job)
        task.add_done_callback(finished)

    async def close(self):
        jobs = tuple(self.jobs)
        for task in jobs:
            task.cancel()
        await asyncio.gather(*jobs,return_exceptions=True)
        self.unpaired_jobs.clear()
        self.cache.clear()


class Broker:
    handshake_limit = 9.
    open_limit = 6.
    close_limit = 1.

    def __init__(self, exchange, url=BROKER):
        self.exchange,self.url = exchange,url
        self.note = exchange.note
        self.live = False
        self.pipe = None
        self.registered_at = None

    async def write(self, data):
        ws = self.pipe
        if not self.live or not ws or ws.closed:
            raise ConnectionError("连接服务已断开")
        await asyncio.wait_for(ws.send_str(data),4)

    async def listen(self, ws):
        async def heartbeat():
            while not ws.closed:
                await asyncio.sleep(5)
                try:
                    await asyncio.wait_for(ws.send_str('{"type":"HEARTBEAT"}'),4)
                except Exception:
                    await ws.close()
                    break
        keep = asyncio.create_task(heartbeat())
        self.pipe = ws
        # Only OPEN completes registration. Unrelated frames must not renew it.
        until = time.monotonic()+self.open_limit
        try:
            while True:
                if self.live:
                    msg = await ws.receive()
                else:
                    left = until-time.monotonic()
                    if left<=0:
                        raise TimeoutError()
                    async with asyncio.timeout(left):
                        msg = await ws.receive()
                if msg.type!=aiohttp.WSMsgType.TEXT:
                    code = int(ws.close_code or 0)
                    error = type(ws.exception()).__name__ if ws.exception() else None
                    cause = str(msg.extra or "").lower()
                    category = next((name for name in ("sdp","offer","answer","policy","invalid","limit","restart")
                                     if name in cause),error or msg.type.name)
                    self.note("signal-closed",category,code=code)
                    break
                try:
                    obj = json.loads(msg.data)
                    event = obj.get("type")
                except (ValueError,AttributeError):
                    continue
                if event=="OPEN" and not self.live:
                    self.registered_at = time.monotonic()
                    self.live = True
                    self.note("registered")
                elif event in ("ID-TAKEN","ERROR","INVALID-KEY"):
                    self.note("broker-refused",event)
                    break
                elif event=="OFFER" and self.live:
                    self.exchange.receive(obj,self.write)
        finally:
            self.pipe,self.live = None,False
            keep.cancel()
            await asyncio.gather(keep,return_exceptions=True)

    async def run(self):
        cfg = self.exchange.vault
        args = dict(key="peerjs",id=cfg.host,token=cfg.registration,version="1.5.5")
        failures = 0
        while True:
            at = time.monotonic()
            self.registered_at = None
            phase = "handshake"
            try:
                timeout = aiohttp.ClientTimeout(total=None,connect=8,sock_connect=6)
                async with aiohttp.ClientSession(trust_env=False,timeout=timeout) as client:
                    # TCP can succeed without an HTTP upgrade. Bound the whole
                    # handshake, never the lifetime of an established socket.
                    async with asyncio.timeout(self.handshake_limit):
                        ws = await client.ws_connect(self.url,params=args,heartbeat=12,autoping=True,
                            timeout=aiohttp.ClientWSTimeout(ws_close=self.close_limit),
                            max_msg_size=98304,compress=0)
                    phase = "registration"
                    try:
                        await self.listen(ws)
                    finally:
                        if not ws.closed:
                            with contextlib.suppress(Exception):
                                async with asyncio.timeout(self.close_limit):
                                    await ws.close()
            except Exception as exc:
                self.note("signal-error",type(exc).__name__,
                          phase="online" if self.registered_at is not None else phase,
                          ms=round((time.monotonic()-at)*1000))
            self.note("unregistered")
            if self.registered_at is not None and time.monotonic()-self.registered_at>=12:
                failures = 0
            delay = min(5.,.5*2**failures)+random.uniform(.05,.35)
            failures = min(failures+1,4)
            await asyncio.sleep(delay)
