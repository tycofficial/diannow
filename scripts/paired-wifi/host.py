"""Paired WebRTC signaling for the DIANNOW desktop, using a user-scoped DPAPI key."""
import argparse
import asyncio
import base64
import contextlib
import ctypes
from ctypes import wintypes
import hashlib
import hmac
import io
import importlib
import json
import msvcrt
import os
from pathlib import Path
import random
import re
import secrets
import sys
import time

import aiohttp
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from access_grants import Grants

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))
BROKER = 'wss://0.peerjs.com/peerjs'
PAGE = 'https://tycofficial.github.io/diannow/wifi/'
STUN = {'urls': 'stun:stun.cloudflare.com:3478'}
ID = re.compile(r'dn-ipad-[0-9a-f]{32}\Z')
CONNECTION = re.compile(r'mc_[0-9a-f]{32}\Z')
MAX_SDP = 100000


class Blob(ctypes.Structure):
    _fields_ = [('size', wintypes.DWORD), ('data', ctypes.POINTER(ctypes.c_ubyte))]


def dpapi(data, protect):
    buffer = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    result = Blob()
    lib = ctypes.WinDLL('crypt32', use_last_error=True)
    fn = lib.CryptProtectData if protect else lib.CryptUnprotectData
    if not fn(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        free = ctypes.WinDLL('kernel32').LocalFree
        free.argtypes = [ctypes.c_void_p]
        free(result.data)


def enc(data):
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode('ascii')


def dec(value):
    if not isinstance(value, str) or not 0 < len(value) < 170000 or not re.fullmatch(r'[a-zA-Z0-9_-]+', value):
        raise ValueError('invalid packet')
    return base64.urlsafe_b64decode(value + '=' * (-len(value) % 4))


def derive(master, label):
    return hmac.new(master, ('DIANNOW/1/' + label).encode('ascii'), hashlib.sha256).digest()


def aad(direction, source, target, request):
    return '|'.join(('DIANNOW/1', direction, source, target, request)).encode('ascii')


def write_json(path, value):
    tmp = path.with_name(path.name + '.' + str(os.getpid()) + '.tmp')
    tmp.write_text(json.dumps(value, ensure_ascii=False), encoding='utf8')
    os.replace(tmp, path)


def read_key(state):
    key = dpapi((state / 'pair.dpapi').read_bytes(), False)
    if len(key) != 32:
        raise ValueError('Invalid stored pairing key')
    return key


def init_pair(state):
    import qrcode
    from qrcode.image.svg import SvgPathImage
    state.mkdir(parents=True, exist_ok=True)
    path = state / 'pair.dpapi'
    if not path.is_file():
        value = dpapi(secrets.token_bytes(32), True)
        with path.open('xb') as f:
            f.write(value)
    key = enc(read_key(state))
    link = PAGE + '#pair=' + key
    qr = qrcode.make(link, image_factory=SvgPathImage, border=4, box_size=6)
    stream = io.BytesIO()
    qr.save(stream)
    svg = stream.getvalue().decode('utf8')
    svg = svg[svg.index('<svg'):]
    doc = ('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="referrer" content="no-referrer">'
           '<meta name="viewport" content="width=device-width,initial-scale=1"><title>DIANNOW · 我的 iPad 配对码</title>'
           '<style>body{font:18px system-ui;max-width:32rem;margin:3rem auto;padding:0 1.25rem;color:#172332}svg{width:min(100%,310px);height:auto;background:#fff}code{overflow-wrap:anywhere}a{color:#1456a4}</style>'
           '<h1>用 iPad 配对 DIANNOW</h1><p>打开 iPad 相机，扫这个码即可连接。持有码的人可以操作这台电脑，请保存在自己手里。</p>'
           + svg + '<p><a href="' + link + '" rel="noreferrer">用此设备连接</a></p><details><summary>手动输入配对码</summary><p><code>'
           + key + '</code></p></details></html>')
    (state / '我的iPad配对码.html').write_text(doc, encoding='utf8')


class Service:
    def __init__(self, state):
        self.state = state
        master = read_key(state)
        self.host = 'dn24-' + derive(master, 'host')[:16].hex()
        self.token = enc(derive(master, 'registration'))
        self.offer = AESGCM(derive(master, 'offer'))
        self.answer = AESGCM(derive(master, 'answer'))
        self.grants = Grants(state, dpapi, enc, dec)
        self.seen = {}
        self.tasks = set()
        self.gate = asyncio.Lock()
        self.native = None
        self.warming = None
        self.clock = None
        self.ice = None
        self.selected_ice = None
        self.warm = None
        self.warm_job = None
        self.ice_until = 0
        self.ice_lock = asyncio.Lock()
        self.agent = None
        self.last_used = 0
        self.stats = {'registered': False, 'offers': 0, 'answers': 0, 'nativeErrors': 0, 'pid': os.getpid()}

    def status(self, **values):
        self.stats.update(values)
        write_json(self.state / 'status.json', {**self.stats, 'updated': int(time.time())})

    def unpack(self, wire):
        if wire.get('type') != 'OFFER':
            return None
        src = wire.get('src')
        payload = wire.get('payload')
        if not isinstance(src, str) or not ID.fullmatch(src) or not isinstance(payload, dict):
            return None
        req = payload.get('connectionId')
        packet = payload.get('metadata')
        if not isinstance(req, str) or not CONNECTION.fullmatch(req) or not isinstance(packet, dict) or packet.get('v') != 1:
            return None
        now = time.monotonic()
        self.seen = {k: v for k, v in self.seen.items() if v > now}
        if (src, req) in self.seen or len(self.seen) >= 256:
            return None
        iv = dec(packet.get('iv'))
        if len(iv) != 12:
            return None
        handle=packet.get('key')
        offer_key,answer_key=self.offer,self.answer
        if handle is not None:
            key=dec(self.grants.record(handle)['key'])
            offer_key,answer_key=AESGCM(derive(key,'offer')),AESGCM(derive(key,'answer'))
        plain = offer_key.decrypt(iv, dec(packet.get('box')), aad('OFFER', src, self.host, req))
        obj = json.loads(plain)
        if not isinstance(obj, dict) or not isinstance(obj.get('at'), (int, float)) or abs(time.time()*1000-obj['at']) > 120000:
            return None
        desc = obj.get('value')
        allowed=('enroll',) if handle and handle.startswith('i-') else ('offer','ice-config')
        if not isinstance(desc, dict) or desc.get('type') not in allowed:
            return None
        if desc['type']=='offer' and (not isinstance(desc.get('sdp'),str) or not desc['sdp'].startswith('v=0') or len(desc['sdp']) > MAX_SDP):
            return None
        self.seen[(src, req)] = now + 245
        return src, req, desc, handle, answer_key

    async def relay_configuration(self):
        async with self.ice_lock:
            if self.ice is not None and time.monotonic()<self.ice_until:
                return self.ice
            from desktop_host import load_configuration
            cfg=load_configuration()
            origin=cfg['url'].rstrip('/')
            # The installed host owns these headers; send them only to its original TLS origin.
            if origin!='https://desktop-live-tianw-1105.tyc130923.chatgpt.site':
                raise ValueError('unrecognized credential issuer')
            headers={'X-Agent-Key':cfg['agentKey']}
            if cfg.get('token'):headers['OAI-Sites-Authorization']='Bearer '+cfg['token']
            async with aiohttp.ClientSession(headers=headers,trust_env=False,cookie_jar=aiohttp.DummyCookieJar(),
                                             timeout=aiohttp.ClientTimeout(total=5)) as client:
                proxy='http://127.0.0.1:7890'
                routes=((proxy,4),(None,5)) if self.stats.get('lastRelayConfigRoute')=='desktop-proxy' else ((None,1.5),(proxy,4),(None,5))
                for route,timeout in routes:
                    try:
                        async with client.get(origin+'/api/ice',proxy=route,allow_redirects=False,
                                              timeout=aiohttp.ClientTimeout(total=timeout)) as reply:
                            reply.raise_for_status()
                            conf=await reply.json()
                        servers=[STUN]
                        for item in conf.get('iceServers',[]):
                            urls=item.get('urls',[])
                            if isinstance(urls,str):urls=[urls]
                            urls=[u for u in urls if isinstance(u,str) and u.startswith(('turn:','turns:'))]
                            if urls and isinstance(item.get('username'),str) and isinstance(item.get('credential'),str):
                                servers.append({'urls':urls,'username':item['username'],'credential':item['credential']})
                        if len(servers)<2:raise ValueError('no configured TURN')
                        self.ice={'iceServers':servers,'relayAvailable':True}
                        self.selected_ice=asyncio.create_task(self.prepare_route(self.ice))
                        self.ice_until=time.monotonic()+60
                        self.status(lastRelayConfigRoute='desktop-proxy' if route else 'direct')
                        return self.ice
                    except (aiohttp.ClientError,asyncio.TimeoutError,ValueError):
                        continue
            raise RuntimeError('configured TURN unavailable')

    async def prepare_route(self, config):
        try:
            native=await self.warming
            return await native.select_udp_turn_route(config)
        except Exception:
            return config

    async def prime(self):
        from warm_transport import WarmTransport
        if self.warm is None:self.warm=WarmTransport()
        await self.relay_configuration()
        config=await self.selected_ice
        native=await self.warming
        if self.warm.peer is not None and time.monotonic()-self.warm.created>100:
            await self.warm.close()
        self.warm.start(native.desktop_ice_servers(config))

    def prime_soon(self):
        if self.warm_job is None or self.warm_job.done():
            self.warm_job=asyncio.create_task(self.prime())
            self.warm_job.add_done_callback(lambda task: None if task.cancelled() else task.exception())

    async def take_peer(self, servers):
        from warm_transport import new_peer
        if self.warm is None:return new_peer(servers)
        peer=await self.warm.take(servers)
        self.prime_soon()
        return peer

    async def create_answer(self, req, desc):
        async with self.gate:
            self.last_used=time.monotonic()
            if self.native is None:self.native=await self.warming
            if self.agent is None:
                self.agent=self.native.DesktopAgent()
                self.agent.wifi_peer_factory=self.take_peer
                self.clock=self.native.WindowsTimerResolution()
                self.clock.__enter__()
            use_relay=bool(desc.get('preferences',{}).get('wifiRelay'))
            config={'iceServers':[STUN]}
            if use_relay:
                await self.relay_configuration()
                config=self.selected_ice.result() if self.selected_ice.done() else self.ice
            elif self.selected_ice is not None and self.selected_ice.done() and time.monotonic()<self.ice_until:
                config=self.selected_ice.result()
            self.agent.selected_turn_transport=config.get('selectedTurnTransport','unchanged')
            self.agent.ice_config=config
            self.agent.ice_servers=self.native.desktop_ice_servers(config)
            ans=await asyncio.wait_for(self.agent.answer(desc,session_id=req),21)
            def candidate_types(sdp):
                return sorted(set(re.findall(r'^a=candidate:[^\r\n]+\btyp (host|srflx|prflx|relay)\b', sdp, re.M)))
            self.status(lastRouteAttempt='relay' if use_relay else 'direct',
                        lastOfferCandidates=candidate_types(desc['sdp']),lastAnswerCandidates=candidate_types(ans['sdp']))
            return {'sdp':ans['sdp'],'type':ans['type']}

    async def respond(self, ws, src, req, desc, handle, answer_key):
        outcome={}
        try:
            if desc['type']=='enroll':
                outcome['value']=self.grants.enroll(handle,desc.get('device'))
            elif desc['type']=='ice-config':
                self.last_used=time.monotonic()
                self.prime_soon()
                outcome['value']={'type':'ice-config',**await self.relay_configuration()}
            else:
                self.status(offers=self.stats['offers']+1)
                outcome['value']=await self.create_answer(req,desc)
                self.status(answers=self.stats['answers']+1,lastNativeError=None,lastAnswer=int(time.time()))
        except Exception as error:
            self.status(nativeErrors=self.stats['nativeErrors']+1, lastNativeError=type(error).__name__)
            outcome['error'] = 'media-unavailable'
        outcome['at'] = int(time.time()*1000)
        iv = secrets.token_bytes(12)
        box = answer_key.encrypt(iv, json.dumps(outcome, separators=(',', ':')).encode(), aad('ANSWER', self.host, src, req))
        frame = {'type':'ANSWER','dst':src,'payload':{'type':'media','connectionId':req,
                 'sdp':{'type':'answer','sdp':'v=0\r\n'},'metadata':{'v':1,'iv':enc(iv),'box':enc(box)}}}
        if not ws.closed:
            with contextlib.suppress(aiohttp.ClientError, OSError, RuntimeError):
                await ws.send_json(frame)

    async def maintain(self, ws):
        while not ws.closed:
            await asyncio.sleep(5)
            await ws.send_json({'type':'HEARTBEAT'})
            sessions=self.agent.sessions if self.agent is not None else []
            if time.monotonic()-self.last_used < 90 or any(not s.closed and s.pc and s.pc.connectionState=='connected' for s in sessions):
                self.prime_soon()
            elif self.warm is not None and self.warm.peer is not None and not self.gate.locked():
                await self.warm.close()
            if self.agent is not None and not self.gate.locked() and time.monotonic()-self.last_used > 60:
                async with self.gate:
                    for session in list(self.agent.sessions):
                        if not session.closed and session.pc and session.pc.connectionState!='connected' and session.expired():
                            await session.close()
                    if self.agent is not None and not any(not s.closed for s in self.agent.sessions):
                        await self.agent.close()
                        self.agent = None
                        if self.clock is not None:
                            self.clock.__exit__(None,None,None)
                            self.clock=None

    async def run(self):
        delay = 1
        self.warming=asyncio.create_task(asyncio.to_thread(importlib.import_module,'rtc_agent'))
        self.status(registered=False)
        async with aiohttp.ClientSession(trust_env=False) as client:
            while True:
                try:
                    params = {'key':'peerjs','id':self.host,'token':self.token,'version':'1.5.5'}
                    async with client.ws_connect(BROKER, params=params, heartbeat=25, max_msg_size=180000) as ws:
                        first = await asyncio.wait_for(ws.receive_json(), 10)
                        if first.get('type') != 'OPEN':
                            raise ValueError('registration unavailable')
                        delay = 1
                        self.status(registered=True, lastRegistration=int(time.time()))
                        ping = asyncio.create_task(self.maintain(ws))
                        try:
                            async for frame in ws:
                                if frame.type != aiohttp.WSMsgType.TEXT or len(self.tasks)>=3:
                                    continue
                                try:
                                    wire = json.loads(frame.data)
                                    obj = self.unpack(wire) if isinstance(wire, dict) else None
                                except Exception:
                                    continue
                                if obj:
                                    task = asyncio.create_task(self.respond(ws, *obj))
                                    self.tasks.add(task)
                                    task.add_done_callback(self.tasks.discard)
                        finally:
                            ping.cancel()
                            await asyncio.gather(ping, return_exceptions=True)
                except (aiohttp.ClientError, OSError, ValueError, asyncio.TimeoutError, TypeError) as error:
                    self.status(lastTransportError=type(error).__name__)
                self.status(registered=False)
                await asyncio.sleep(delay+random.random())
                delay = min(30, delay*2)


if __name__ == '__main__':
    args = argparse.ArgumentParser()
    args.add_argument('--state', required=True, type=Path)
    args.add_argument('--init', action='store_true')
    args.add_argument('--invite', type=Path)
    opt = args.parse_args()
    if opt.invite:
        if opt.invite.resolve().parent != opt.state.resolve():
            raise ValueError('Save the invitation in the private state directory')
        service=Service(opt.state)
        service.grants.issue(service.host,PAGE,opt.invite)
    elif opt.init:
        init_pair(opt.state)
    else:
        if sys.stdout is None:
            sys.stdout = open(os.devnull,'w')
        if sys.stderr is None:
            sys.stderr = open(os.devnull,'w')
        with (opt.state/'running.lock').open('a+b') as lock:
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise SystemExit(0)
            asyncio.run(Service(opt.state).run())
