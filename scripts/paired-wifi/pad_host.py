"""A data-only mobile touchpad. No camera, encoder or audio devices are opened."""
import asyncio
import json
import struct
from aiortc import RTCBundlePolicy, RTCSessionDescription
from remote_input import RemoteInput, MOTION_SUPERSEDED
from turn_fast_path import install_turn_fast_path
from ice_mdns import enable_deferred_mdns
from warm_transport import DirectPeer, new_peer

MOVE, WHEEL, PING, BUTTON, RELEASE = 1, 2, 3, 4, 5
CHECK = 6
ACK, PONG, ERROR, SUPERSEDED = 32, 33, 34, 35
POINT=struct.Struct('!B3xIii')
SHORT=struct.Struct('!B3xI')
BUTTON_EVENT=struct.Struct('!B3xIiiBB')
SNAPSHOT, ACTION = 17, 18
MOTION_V2 = struct.Struct('!B3xIIiii')
ACTION_V2 = struct.Struct('!B3xIIiiiBB')
TIMING = struct.Struct('!B3xIII')


class PadInput:
    def __init__(self, output, owner, reply):
        self.output=output
        self.owner=owner
        self.reply=reply
        self.wheel_total=0
        self.loop=asyncio.get_running_loop()

    def complete(self, seq, error):
        code=SUPERSEDED if error is MOTION_SUPERSEDED else ERROR if error else ACK
        self.loop.call_soon_threadsafe(self.reply,SHORT.pack(code,seq))

    def receive(self, packet):
        if not isinstance(packet,bytes) or len(packet) not in (SHORT.size,POINT.size,BUTTON_EVENT.size):return
        kind,seq=SHORT.unpack_from(packet)
        if len(packet)==SHORT.size:
            if kind==PING:self.reply(SHORT.pack(PONG,seq))
            elif kind==RELEASE:self.output.submit({'type':'release','_owner':self.owner,'id':seq},self.complete)
            return
        _,_,x,y=POINT.unpack_from(packet)
        if kind==MOVE and len(packet)==POINT.size:
            event={'type':'relative','totalX':x,'totalY':y,'seq':seq,'motionSample':True}
        elif kind==WHEEL and len(packet)==POINT.size:
            delta=x-self.wheel_total;self.wheel_total=x
            event={'type':'wheel','delta':max(-1200,min(1200,delta))}
        elif kind==BUTTON and len(packet)==BUTTON_EVENT.size:
            button,down=packet[-2:]
            if button>2 or down>1:return
            event={'type':'button','button':button,'down':bool(down),'relativeSnapshot':{'totalX':x,'totalY':y,'seq':seq}}
        else:return
        # Windows input runs on its established input thread. A sampled move
        # or a click is acknowledged after the OS input call returns.
        event['_owner']=self.owner
        event['id']=seq if kind==BUTTON or (seq&31)==1 else 0
        self.output.submit(event,self.complete)


class UnorderedPadInput(PadInput):
    """Apply cumulative motion immediately, with ordered boundaries for clicks and releases."""
    def __init__(self, output, owner, reply, close):
        super().__init__(output, owner, reply)
        self.close = close
        self.action = 0
        self.sequence = 0
        self.actions = {}
        self.motion = {}
        self.sample_ids = {}

    def snapshot(self, seq, x, y, wheel, acknowledge):
        if seq <= self.sequence:
            if acknowledge:self.complete(seq,MOTION_SUPERSEDED)
            return
        self.sequence = seq
        delta = wheel - self.wheel_total
        self.wheel_total = wheel
        identifier = seq if acknowledge else 0
        self.output.submit({'type':'relative', '_owner':self.owner, 'totalX':x, 'totalY':y,
                            'seq':seq, 'id':0 if delta else identifier,'motionSample':acknowledge}, self.complete)
        if delta:
            self.output.submit({'type':'wheel', '_owner':self.owner, 'delta':max(-1200,min(1200,delta)),
                                'id':identifier}, self.complete)

    def receive(self, packet):
        if not isinstance(packet,bytes):
            return
        if len(packet)==SHORT.size:
            kind,seq=SHORT.unpack(packet)
            if kind==PING:
                self.reply(SHORT.pack(PONG,seq))
            elif kind==CHECK and seq:
                self.output.submit({'type':'relative','dx':0,'dy':0,'_owner':self.owner,'id':seq},self.complete)
            return
        if len(packet) not in (MOTION_V2.size,ACTION_V2.size):
            return
        kind,seq,barrier,x,y,wheel=MOTION_V2.unpack_from(packet)
        if not seq or any(abs(value)>1_000_000_000 for value in (x,y,wheel)):
            return
        if kind==SNAPSHOT and len(packet)==MOTION_V2.size and (seq&31)==1:
            # A retransmitted sample must not retire an id that the Windows
            # worker still owns. Other packets never enter this small history.
            if seq in self.sample_ids:return
            self.sample_ids[seq]=None
            if len(self.sample_ids)>512:del self.sample_ids[next(iter(self.sample_ids))]
        if barrier<self.action:
            if kind==SNAPSHOT and (seq&31)==1:self.complete(seq,MOTION_SUPERSEDED)
            return
        if barrier-self.action>64:
            self.close()
            return
        if kind==SNAPSHOT and len(packet)==MOTION_V2.size:
            sample=(seq,x,y,wheel,(seq&31)==1)
            if barrier==self.action:
                self.snapshot(*sample)
            else:
                previous=self.motion.get(barrier)
                if previous is None or seq>previous[0]:
                    self.motion[barrier]=sample
                    if previous and previous[-1]:self.complete(previous[0],MOTION_SUPERSEDED)
                elif seq<previous[0] and sample[-1]:
                    self.complete(seq,MOTION_SUPERSEDED)
            return
        if kind!=ACTION or len(packet)!=ACTION_V2.size or barrier==self.action:
            return
        button,down=packet[-2:]
        if button not in (0,1,2,255) or down>1 or (button==255 and down):
            return
        self.actions.setdefault(barrier,(seq,x,y,wheel,button,down))
        while self.action+1 in self.actions:
            self.action+=1
            seq,x,y,wheel,button,down=self.actions.pop(self.action)
            self.snapshot(seq,x,y,wheel,False)
            event={'type':'release'} if button==255 else {'type':'button','button':button,'down':bool(down)}
            self.output.submit({**event,'_owner':self.owner,'id':seq},self.complete)
            pending=self.motion.pop(self.action,None)
            if pending:self.snapshot(*pending)


class PadHost:
    def __init__(self, timing=None, apps=None):
        self.timing=timing
        self.apps=apps
        self.input=None
        self.sessions={}
        self.channels={}
        self.prepared=None
        self.access_allowed=lambda: True

    def _allowed(self):
        try:return self.access_allowed() is True
        except Exception:return False

    def _require_access(self):
        if not self._allowed():raise PermissionError('host-pad-readonly')

    def notify_power_state(self, state):
        if not isinstance(state, dict):
            return False
        payload = json.dumps({'type': 'powerState', 'state': state}, ensure_ascii=False, separators=(',', ':'))
        delivered = False
        for ch in list(self.channels.values()):
            if getattr(ch, 'readyState', None) == 'open':
                try:
                    ch.send(payload)
                    delivered = True
                except Exception:
                    pass
        return delivered

    async def close_prepared(self):
        item = self.prepared
        if item is None:
            return
        self.prepared = None
        pc, _, gathering, expiry, _ = item
        expiry.cancel()
        if not gathering.done():
            gathering.cancel()
        await asyncio.gather(expiry, gathering, return_exceptions=True)
        await pc.close()

    async def close_all(self, notify_state=None):
        if notify_state is not None and self.notify_power_state(notify_state):
            await asyncio.sleep(.02)
        for owner in list(self.sessions):
            await self.close(owner)
        if self.input is not None:
            self.input.close()
            self.input=None
        await self.close_prepared()

    def prepare(self, servers):
        if not self._allowed() or self.prepared is not None:return
        pc=new_peer(servers, RTCBundlePolicy.MAX_BUNDLE)
        channel=pc.createDataChannel('pad',ordered=False,negotiated=True,id=0)
        if isinstance(pc, DirectPeer):
            pc.prepare_direct_stun()
        gathering=asyncio.create_task(pc.sctp.transport.transport.iceGatherer.gather())
        async def expire():
            try:
                await asyncio.sleep(35)
                if self.prepared and self.prepared[0] is pc:
                    self.prepared=None
                    await pc.close()
            except asyncio.CancelledError:pass
        self.prepared=(pc,channel,gathering,asyncio.create_task(expire()),tuple(servers))
        # Consume a failed background gather even if nobody requests an offer.
        gathering.add_done_callback(lambda t: None if t.cancelled() else t.exception())

    async def take(self, servers):
        self._require_access()
        item=self.prepared
        if item is not None and item[4]==tuple(servers):
            self.prepared=None
            pc,ch,gathering,expiry,_=item
            expiry.cancel()
            try:
                await gathering
                return pc,ch
            except asyncio.CancelledError:
                await pc.close()
                raise
            except Exception:
                await pc.close()
        self._require_access()
        pc=new_peer(servers, RTCBundlePolicy.MAX_BUNDLE)
        return pc,pc.createDataChannel('pad',ordered=False,negotiated=True,id=0)

    async def close(self, owner):
        self.channels.pop(owner,None)
        pc=self.sessions.pop(owner,None)
        if pc:
            if self.input is not None:
                try:
                    self.input.release_owner(owner)
                    if not self.sessions:self.input.disable()
                except OSError as error:
                    # Windows may already have switched to the lock screen.
                    self.input.error=str(error)
                    if not self.sessions:
                        self.input.close()
                        self.input=None
            await pc.close()

    async def answer(self, req, desc, servers):
        self._require_access()
        if len(self.sessions)>=5:raise RuntimeError('Touchpad session limit')
        media=[line.split(' ',1)[0] for line in desc['sdp'].splitlines() if line.startswith('m=')]
        if media!=['m=application']:raise ValueError('Expected a single data transport')
        fast=desc.get('padProtocol')==2
        if fast:pc,fixed=await self.take(servers)
        else:pc,fixed=new_peer(servers, RTCBundlePolicy.MAX_BUNDLE),None
        if not self._allowed() or len(self.sessions)>=5:
            await pc.close()
            self._require_access()
            raise RuntimeError('Touchpad session limit')
        self.sessions[req]=pc
        channel_seen=False
        def current():
            return self.sessions.get(req) is pc and self._allowed()
        def require_current():
            if not current():raise PermissionError('host-pad-readonly')
        def bind(ch):
            nonlocal channel_seen
            if not current() or channel_seen or ch.label!='pad' or (ch is not fixed and (fast or not ch.ordered)):
                ch.close();return
            channel_seen=True
            self.channels[req]=ch
            if self.input is None:
                self.input=RemoteInput()
                self.input.access_allowed=self._allowed
            def connected():
                return current() and self.channels.get(req) is ch
            def enable():
                if connected():self.input.enabled=True
                else:ch.close()
            if ch.readyState=='open':enable()
            else:ch.on('open',enable)
            def reply(data):
                if connected() and ch.readyState=='open':ch.send(data)
            protocol=UnorderedPadInput(self.input,req,reply,ch.close) if fast else PadInput(self.input,req,reply)
            def receive(packet):
                if not connected():return
                if isinstance(packet,str):
                    if self.apps is not None and len(packet)<512:
                        try:event=json.loads(packet)
                        except ValueError:return
                        if isinstance(event,dict) and connected():self.apps.dispatch(event,req,lambda value:reply(json.dumps(value,separators=(',',':'))))
                    return
                if fast and isinstance(packet,bytes) and len(packet)==TIMING.size and packet[0]==7:
                    _,elapsed,heartbeat,applied=TIMING.unpack(packet)
                    if self.timing:self.timing('pad',desc.get('clientKind'),elapsed,heartbeat/10,applied/10)
                    return
                protocol.receive(packet)
            ch.on('message',receive)
            @ch.on('close')
            def closed():
                if self.channels.get(req) is ch:asyncio.create_task(self.close(req))
        pc.on('datachannel',bind)
        if fixed is not None:bind(fixed)
        @pc.on('connectionstatechange')
        def state():
            if self.sessions.get(req) is pc and pc.connectionState in ('failed','closed'):asyncio.create_task(self.close(req))
        async def expire():
            await asyncio.sleep(32)
            if self.sessions.get(req) is pc and (not channel_seen or fixed is not None and fixed.readyState!='open'):
                await self.close(req)
        timeout=asyncio.create_task(expire())
        @pc.on('connectionstatechange')
        def stop_timer():
            if pc.connectionState in ('closed','failed'):timeout.cancel()
        try:
            require_current()
            enable_deferred_mdns(pc)
            await pc.setRemoteDescription(RTCSessionDescription(sdp=desc['sdp'],type='offer'))
            require_current()
            answer=await pc.createAnswer()
            require_current()
            await pc.setLocalDescription(answer)
            require_current()
            install_turn_fast_path(pc)
            return {'type':'answer','sdp':pc.localDescription.sdp,'padProtocol':2}
        except BaseException:
            if self.sessions.get(req) is pc:await self.close(req)
            raise
