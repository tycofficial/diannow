"""A data-only mobile touchpad. No camera, encoder or audio devices are opened."""
import asyncio
import struct
from aiortc import RTCBundlePolicy, RTCConfiguration, RTCPeerConnection, RTCSessionDescription
from remote_input import RemoteInput

MOVE, WHEEL, PING, BUTTON, RELEASE = 1, 2, 3, 4, 5
ACK, PONG, ERROR = 32, 33, 34
POINT=struct.Struct('!B3xIii')
SHORT=struct.Struct('!B3xI')
BUTTON_EVENT=struct.Struct('!B3xIiiBB')


class PadInput:
    def __init__(self, output, owner, reply):
        self.output=output
        self.owner=owner
        self.reply=reply
        self.wheel_total=0
        self.loop=asyncio.get_running_loop()

    def complete(self, seq, error):
        self.loop.call_soon_threadsafe(self.reply,SHORT.pack(ERROR if error else ACK,seq))

    def receive(self, packet):
        if not isinstance(packet,bytes) or len(packet) not in (SHORT.size,POINT.size,BUTTON_EVENT.size):return
        kind,seq=SHORT.unpack_from(packet)
        if len(packet)==SHORT.size:
            if kind==PING:self.reply(SHORT.pack(PONG,seq))
            elif kind==RELEASE:self.output.submit({'type':'release','_owner':self.owner,'id':seq},self.complete)
            return
        _,_,x,y=POINT.unpack_from(packet)
        if kind==MOVE and len(packet)==POINT.size:
            event={'type':'relative','totalX':x,'totalY':y,'seq':seq}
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


class PadHost:
    def __init__(self):
        self.input=RemoteInput()
        self.sessions={}

    async def close(self, owner):
        pc=self.sessions.pop(owner,None)
        if pc:
            self.input.release_owner(owner)
            if not self.sessions:self.input.disable()
            await pc.close()

    async def answer(self, req, desc, servers):
        if len(self.sessions)>=5:raise RuntimeError('Touchpad session limit')
        media=[line.split(' ',1)[0] for line in desc['sdp'].splitlines() if line.startswith('m=')]
        if media!=['m=application']:raise ValueError('Expected a single data transport')
        pc=RTCPeerConnection(RTCConfiguration(iceServers=servers,bundlePolicy=RTCBundlePolicy.MAX_BUNDLE))
        self.sessions[req]=pc
        channel_seen=False
        @pc.on('datachannel')
        def on_channel(ch):
            nonlocal channel_seen
            if channel_seen or ch.label!='pad' or not ch.ordered:
                ch.close();return
            channel_seen=True
            self.input.enabled=True
            def reply(data):
                if ch.readyState=='open':ch.send(data)
            protocol=PadInput(self.input,req,reply)
            ch.on('message',protocol.receive)
            @ch.on('close')
            def closed():
                asyncio.create_task(self.close(req))
        @pc.on('connectionstatechange')
        def state():
            if pc.connectionState in ('failed','closed'):asyncio.create_task(self.close(req))
        async def expire():
            await asyncio.sleep(32)
            if req in self.sessions and not channel_seen:await self.close(req)
        timeout=asyncio.create_task(expire())
        @pc.on('connectionstatechange')
        def stop_timer():
            if pc.connectionState in ('connected','closed','failed'):timeout.cancel()
        try:
            await pc.setRemoteDescription(RTCSessionDescription(sdp=desc['sdp'],type='offer'))
            await pc.setLocalDescription(await pc.createAnswer())
            return {'type':'answer','sdp':pc.localDescription.sdp}
        except BaseException:
            await self.close(req)
            raise
