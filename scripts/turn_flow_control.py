"""Bound video backlog on the selected ICE transport while preserving control."""
import asyncio,socket,time,json
from rtp_scheduling import PacketPacer
from repair_headroom import RepairHeadroom

# The underlying datagram transport can queue writes on Windows even with
# direct UDP ICE. Keep generous room for full-speed direct frames/IDRs while
# bounding extreme backpressure and preserving audio/control priority.
UDP_VIDEO_HIGH = 128 * 1024
UDP_VIDEO_LOW = 32 * 1024
CAMERA_AUDIO_HIGH = 6 * 1024
CAMERA_AUDIO_LOW = 2 * 1024


def nominated_datagram_writer(connection):
    pair = connection._nominated.get(1)
    if pair is None:
        return None
    writer = pair.protocol.transport
    inner = getattr(writer, '_TurnTransport__inner_protocol', None)
    if inner is not None:
        writer = inner.transport
    if isinstance(writer, asyncio.DatagramTransport):
        return writer
    return None

def install_turn_flow_control(dtls,video_payload_types,high_water=8192,video_sender=None,*,camera=False):
    existing=getattr(dtls,'_turn_video_flow',None)
    if existing is not None:
        existing['videoPayloadTypes'].update(video_payload_types)
        if video_sender is not None:existing['videoSenders'].append(video_sender)
        if camera:existing['cameraSender']=video_sender
        return existing
    state={'videoPayloadTypes':set(video_payload_types),'videoSenders':[video_sender] if video_sender is not None else [],'waits':0,'skippedStaleRetransmits':0,'maxQueuedBytes':0,'configuredWriters':set(),'lastLog':0.0,'nextPacketAt':0.0,'audioEnabled':False,'pacingBitsPerSecond':0,'relayed':False,'minimumRtt':None,'congestedUntil':0.0}
    # This wrapper already keeps congestion active for ten seconds. Do not
    # append a second ten-second hold after that window in the repair policy.
    dtls._turn_video_flow=state;original=dtls._send_rtp;pacer=PacketPacer();direct_pacer=PacketPacer(burst_seconds=.008);headroom=RepairHeadroom(clock=time.monotonic,hold_seconds=0)
    configured_udp=set()
    state.update(primaryWireBytes=0,repairWireBytes=0,repairBlockReason='no-feedback',
                 udpWaits=0,udpWaitMs=0.0,maxUdpQueuedBytes=0)
    state['cameraSender']=video_sender if camera else None
    camera_path={'minimumRtt':None,'congestedUntil':0.0}

    async def await_datagram_room(size,audio_priority):
        connection = dtls.transport._connection
        writer = nominated_datagram_writer(connection)
        waiting_on = None
        began = None
        high,low=(CAMERA_AUDIO_HIGH,CAMERA_AUDIO_LOW) if audio_priority else (UDP_VIDEO_HIGH,UDP_VIDEO_LOW)
        try:
            while writer is not None:
                if dtls.state in ('closed', 'failed') or connection._closed or writer.is_closing():
                    raise ConnectionError('Selected datagram transport closed')
                if id(writer) not in configured_udp:
                    configured_udp.add(id(writer))
                    try: sock = writer.get_extra_info('socket')
                    except (AttributeError, OSError): sock = None
                    if sock is not None:
                        try: sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 524288)
                        except OSError: pass
                queued = writer.get_write_buffer_size()
                state['maxUdpQueuedBytes'] = max(state['maxUdpQueuedBytes'], queued)
                # Preserve every fragment, including the rest of an IDR. Admit
                # new video only after a backed-up writer drains to low water.
                if writer is waiting_on:
                    if queued <= low:
                        return
                elif not queued or queued + size <= high:
                    return
                waiting_on = writer
                if began is None:
                    state['udpWaits'] += 1
                    began = time.perf_counter()
                await asyncio.sleep(.002)
                writer = nominated_datagram_writer(connection)
            if dtls.state in ('closed', 'failed') or connection._closed:
                raise ConnectionError('ICE transport closed')
        finally:
            if began is not None:
                state['udpWaitMs'] += (time.perf_counter() - began) * 1000
    def queue_size():
        queued=0
        for pair in dtls.transport._connection._nominated.values():
            state['relayed']=any(getattr(getattr(pair,name,None),'type',None)=='relay' for name in ['local_candidate','remote_candidate'])
            inner=getattr(pair.protocol.transport,'_TurnTransport__inner_protocol',None)
            # UDP has no TCP stream backlog or head-of-line queue. On Windows
            # its asynchronous datagram writer may briefly report pending
            # bytes; applying the 8KB TCP gate adds 5ms stalls to paced UDP.
            writer=getattr(inner,'transport',None)
            if writer is None or not hasattr(writer,'get_write_buffer_size'):continue
            if isinstance(writer,asyncio.DatagramTransport) or getattr(dtls.transport._connection,'turn_transport',None)=='udp':continue
            if id(writer) not in state['configuredWriters']:
                stream=writer.get_extra_info('socket')
                if stream is not None:
                    try:stream.setsockopt(socket.SOL_SOCKET,socket.SO_SNDBUF,262144);stream.setsockopt(socket.IPPROTO_TCP,socket.TCP_NODELAY,1)
                    except OSError:pass
                state['configuredWriters'].add(id(writer))
            queued=max(queued,writer.get_write_buffer_size())
        state['maxQueuedBytes']=max(state['maxQueuedBytes'],queued)
        return queued
    async def send(data):
        is_video=len(data)>=2 and (data[1]&127) in state['videoPayloadTypes'];repair=False
        if is_video:
            # RTCP NACK handling runs inside the DTLS receive loop. Waiting
            # there blocks incoming keyboard, pointer and SCTP ACK packets.
            # Original video and the owned repair worker may wait. Unexpected
            # callers (including a legacy RTCP handler) must remain nonblocking.
            task=asyncio.current_task()
            primary_sender=next((sender for sender in state['videoSenders'] if task is getattr(sender,'_RTCRtpSender__rtp_task',None)),None)
            repair_sender=next((sender for sender in state['videoSenders'] if task is getattr(sender,'_video_retransmit_task',None)),None)
            primary=not state['videoSenders'] or primary_sender is not None
            repair=repair_sender is not None
            sender=primary_sender or repair_sender
            camera_video=sender is not None and sender is state['cameraSender']
            audio_priority=camera_video and state['audioEnabled']
            video_limit=min(high_water,CAMERA_AUDIO_HIGH) if audio_priority else high_water
            if not primary and not repair and queue_size()>video_limit:
                state['skippedStaleRetransmits']+=1;return
            while queue_size()>video_limit:
                if dtls.state in ['closed','failed'] or dtls.transport._connection._closed:raise ConnectionError('TURN transport closed')
                state['waits']+=1;now=time.perf_counter()
                if now-state['lastLog']>5:
                    state['lastLog']=now;print(json.dumps({'turnVideoBackpressure':True,'queuedBytes':queue_size(),'maxQueuedBytes':state['maxQueuedBytes']}),flush=True)
                await asyncio.sleep(.005)
            if (primary or repair) and (state['relayed'] or audio_priority):
                # The relay's outgoing queue is beyond our local TCP socket.
                # Respect receiver bandwidth feedback as well as local drain.
                encoder=getattr(sender,'_RTCRtpSender__encoder',None)
                fixed=getattr(encoder,'fixed_profile',False)
                estimate=getattr(encoder,'profile_bitrate',8000000) if fixed else getattr(encoder,'requested_bitrate',2500000)
                estimate=min(estimate,getattr(encoder,'profile_bitrate',100000000))
                rtt=getattr(sender,'_RTCRtpSender__rtt',None)
                path=camera_path if camera_video else state
                if isinstance(rtt,(int,float)) and 0<rtt<60:path['minimumRtt']=min(path['minimumRtt'] or rtt,rtt)
                delivery=getattr(encoder,'delivery',None)
                buffered=getattr(delivery,'last_buffer',None)
                feedback_at=getattr(delivery,'last_feedback',None)
                feedback_fresh=isinstance(feedback_at,(int,float)) and 0<=time.monotonic()-feedback_at<=5
                # Loss recovery itself enlarges playout delay on a distant
                # route. Only sustained growth indicates a growing queue for
                # a fixed profile; a constant 600ms playout delay is not a
                # measurement of the link's bandwidth.
                buffer_queue=feedback_fresh and isinstance(buffered,(int,float)) and buffered>=150 and (not fixed or getattr(delivery,'buffer_growth_streak',0)>=2)
                rtt_queue=isinstance(rtt,(int,float)) and (rtt>1.5 or path['minimumRtt'] is not None and rtt-path['minimumRtt']>max(.075,path['minimumRtt']*.25 if fixed else 0))
                queued=rtt_queue or buffer_queue
                now=time.perf_counter()
                if queued:path['congestedUntil']=now+10
                queued=queued or now<path['congestedUntil']
                # Offered traffic on a static screen is not link capacity.
                # Use a usable budget until RTT growth / receiver buffering
                # confirms an actual queue. Audio is already reflected by
                # receiver bandwidth feedback; do not subtract it twice.
                budget=max(96000,min(40000000,estimate*1.15)) if fixed else max(96000,min(8000000,estimate*1.1 if queued else max(900000,estimate*1.1)))
                if fixed:
                    budget=min(40000000,headroom.budget(estimate,budget,congested=queued,feedback_fresh=feedback_fresh))
                    state.update(headroom.state)
                    state['repairBlockReason']='rtt-growth' if rtt_queue else 'buffer-growth' if buffer_queue else 'congestion-hold' if queued else 'no-feedback' if not feedback_fresh else 'none'
                if audio_priority:
                    # A low receiver estimate is a real cap for the camera.
                    # Keep the video queue small and leave room for audio.
                    budget=max(385000,min(budget,estimate*1.1))
                if encoder is not None:encoder.capacity_bitrate=max(350000,round(budget/1.1))
                state['pacingBitsPerSecond']=round(budget)
                await pacer.wait(len(data)+64,budget)
                state['nextPacketAt']=pacer.next_at
            elif primary or repair:
                # Wire-speed direct transmission: allow full P-frames and large
                # IDRs (up to ~250 KiB burst in 8 ms) out with zero artificial
                # sleep while preventing runaway unbounded kernel overflow.
                encoder=getattr(sender,'_RTCRtpSender__encoder',None)
                estimate=getattr(encoder,'profile_bitrate',24000000)
                direct_budget=max(250000000,round(estimate*8))
                if direct_pacer.next_at is None:
                    direct_pacer.next_at=direct_pacer.clock()-direct_pacer.burst_seconds
                await direct_pacer.wait(len(data)+64,direct_budget)
            # Only the sender and independent RTX worker may wait here. Socket
            # selection and free space must be checked *after* any pacer sleep.
            if primary or repair:
                await await_datagram_room(len(data)+64,audio_priority)
        await original(data)
        if is_video:
            wire_bytes=len(data)+64
            state['repairWireBytes' if repair else 'primaryWireBytes']+=wire_bytes
            if repair:headroom.record_repair(wire_bytes)
    dtls._send_rtp=send
    return state
