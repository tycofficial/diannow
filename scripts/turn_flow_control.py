"""Bound video backlog on the selected ICE transport while preserving control."""
import asyncio,math,socket,time,json
from ipaddress import ip_address
from rtp_scheduling import PacketPacer
from repair_headroom import RepairHeadroom

# The underlying datagram transport can queue writes on Windows even with
# direct UDP ICE. A video burst already admitted to that FIFO is also ahead
# of outgoing SCTP and audio packets. Keep the queue small for both routes.
UDP_VIDEO_HIGH = 16 * 1024
UDP_VIDEO_LOW = 4 * 1024
ROUTED_VIDEO_HIGH = 6 * 1024
ROUTED_VIDEO_LOW = 2 * 1024
CAMERA_AUDIO_HIGH = 6 * 1024
CAMERA_AUDIO_LOW = 2 * 1024
# Short cooperative yields before the timed datagram-room backoff.
DATAGRAM_YIELD_LIMIT = 20
DATAGRAM_YIELD_SECONDS = .0015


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

def routed_direct_pair(pair):
    """Use tighter local queue admission on public direct routes."""
    local = getattr(pair, 'local_candidate', None)
    remote = getattr(pair, 'remote_candidate', None)
    kinds = (getattr(local, 'type', None), getattr(remote, 'type', None))
    if 'relay' in kinds or None in kinds:
        return False
    if any(kind in ('srflx', 'prflx') for kind in kinds):
        return True
    try:
        source = ip_address(local.host)
        target = ip_address(remote.host)
    except (AttributeError, ValueError):
        return False
    if not (source.is_global and target.is_global):
        return False
    prefix_bytes = 8 if source.version == 6 else 3
    return source.version != target.version or source.packed[:prefix_bytes] != target.packed[:prefix_bytes]


class DirectQueuePacing:
    """Make bursts unpaced unless fresh feedback shows active buffer growth."""

    feedback_lifetime = 5.0
    recovery_delay = 2.2
    recovery_step_seconds = 0.5
    recovery_factor = 1.5
    recovery_cap = 24_000_000
    min_budget = 1_000_000
    low_rate_floor = 250_000
    reliable_received = 500_000
    # A near-zero sample taken behind a deep queue says nothing about capacity.
    # Pace it only as a short probe that ramps back up quickly.
    probe_received = 250_000
    probe_step_seconds = .25
    probe_factor = 1.5
    max_recovery_steps = 64

    def __init__(self):
        self.reset()

    def reset(self):
        self.budget = 0
        self.previous = None
        self.minimum_rtt = None
        self.last_rtt = None
        self.budget_updated_at = None
        self.probing = False
        self.congested = 0
        self.clear = 0

    def _expire_feedback(self):
        # Silence expires the temporary cap without forgetting this path's
        # baseline minimum RTT. Only an ICE pair switch calls reset().
        self.budget = 0
        self.previous = None
        self.last_rtt = None
        self.budget_updated_at = None
        self.probing = False
        self.congested = 0
        self.clear = 0

    def active_budget(self, now):
        if self.previous is not None and now - self.previous[0] >= self.feedback_lifetime:
            self._expire_feedback()
        if not self.budget:
            return 0
        if self.budget_updated_at is None:
            return self.budget
        elapsed = now - self.budget_updated_at
        if self.probing:
            delay, step_seconds, factor = 0.0, self.probe_step_seconds, self.probe_factor
        else:
            delay, step_seconds, factor = self.recovery_delay, self.recovery_step_seconds, self.recovery_factor
        if elapsed <= delay:
            return self.budget
        # Bound the exponent so long fresh feedback can never overflow.
        steps = min((elapsed - delay) / step_seconds, self.max_recovery_steps)
        recovered = round(self.budget * (factor ** steps))
        return min(self.recovery_cap, max(self.budget, recovered))

    def feedback(self, now, offered_bytes, rtt, received_mbps, capacity, sample):
        if type(rtt) not in (float, int) or not math.isfinite(rtt) or not 0 < rtt < 60000:
            return
        if type(received_mbps) not in (float, int) or not math.isfinite(received_mbps) or not 0 <= received_mbps <= 10000:
            return
        effective_budget = self.active_budget(now)
        previous = self.previous
        if previous is not None:
            last_time, last_bytes, last_sample = previous
            repeated = sample is not None and sample == last_sample
            reordered = type(sample) in (int, float) and type(last_sample) in (int, float) and sample < last_sample
            if now - last_time < .35 or repeated or reordered:
                return
        previous_rtt = self.last_rtt
        self.previous = (now, offered_bytes, sample)
        self.last_rtt = rtt
        self.minimum_rtt = min(self.minimum_rtt or rtt, rtt)
        if previous is None:
            return

        offered = max(0, offered_bytes - last_bytes) * 8 / (now - last_time)
        received = received_mbps * 1_000_000
        has_capacity = type(capacity) in (float, int) and math.isfinite(capacity) and 96000 <= capacity <= 10_000_000_000
        active = offered >= 250000
        inflated = rtt - self.minimum_rtt
        threshold = max(8, min(25, .20 * self.minimum_rtt))
        severe = inflated >= max(60, 4 * threshold)
        # Throughput by itself is not capacity on a mostly static desktop.
        # Require both RTT inflation and load pressure before pacing.
        pressure = offered > 1.15 * received or has_capacity and offered > .95 * capacity
        if active and inflated >= threshold and pressure:
            self.congested += 1
            self.clear = 0
            if self.congested >= 2 or severe:
                draining = (self.budget > 0 and previous_rtt is not None
                            and rtt <= previous_rtt * .75 and previous_rtt - rtt >= threshold)
                if draining:
                    self.budget = effective_budget or self.budget
                    self.budget_updated_at = now
                    return
                probe = received < self.probe_received and not (has_capacity and capacity >= self.min_budget)
                if received >= self.reliable_received:
                    if not severe and has_capacity and received * .5 <= capacity <= received * 1.5:
                        measured = capacity * .95
                    elif not severe and not has_capacity:
                        measured = received * 1.04
                    else:
                        measured = received * .95
                elif has_capacity and capacity >= self.min_budget:
                    measured = capacity * .95
                else:
                    measured = self.min_budget
                floor = self.min_budget if offered >= self.min_budget else max(self.low_rate_floor, round(offered * .85))
                target = max(floor, round(min(measured, offered * .96)))
                if self.budget > 0 and received < self.reliable_received and not probe:
                    target = max(floor, round(self.budget * .70), target)
                self.budget = target
                self.probing = probe
                self.budget_updated_at = now
        else:
            self.congested = 0
            self.clear = self.clear + 1 if not active or inflated < threshold / 2 else 0
            if self.clear >= 2:
                self.budget = 0
                self.budget_updated_at = None
                self.probing = False
            elif self.clear == 1 and self.budget > 0:
                base = effective_budget or self.budget
                self.budget = min(self.recovery_cap, round(base * 1.35))
                self.probing = False
                self.budget_updated_at = now
            elif self.budget > 0:
                self.budget = effective_budget or self.budget
                self.budget_updated_at = now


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
    dtls._turn_video_flow=state;original=dtls._send_rtp;pacer=PacketPacer();direct_pacer=PacketPacer();headroom=RepairHeadroom(clock=time.monotonic,hold_seconds=0)
    state.update(primaryWireBytes=0,repairWireBytes=0,repairBlockReason='no-feedback',
                 udpWaits=0,udpWaitMs=0.0,maxUdpQueuedBytes=0,routedDirect=False,udpYields=0,udpBackoffs=0)
    state['cameraSender']=video_sender if camera else None
    camera_path={'minimumRtt':None,'congestedUntil':0.0}
    direct_pair=None
    direct_queue=DirectQueuePacing()
    direct_wire_bytes=0

    def selected_pair():
        nonlocal direct_pair
        connection=dtls.transport._connection
        selected=connection._nominated.get(1)
        if selected is not direct_pair:
            direct_pair=selected
            state['routedDirect']=routed_direct_pair(selected)
            direct_queue.reset()
            direct_pacer.next_at=None
        return selected

    def direct_feedback(rtt_ms, received_mbps, available_bps=None, *, sample=None):
        selected=selected_pair()
        kinds=[getattr(getattr(selected,name,None),'type',None) for name in ('local_candidate','remote_candidate')]
        if None in kinds or 'relay' in kinds or nominated_datagram_writer(dtls.transport._connection) is None:
            return
        direct_queue.feedback(time.monotonic(),direct_wire_bytes,rtt_ms,received_mbps,available_bps,sample)

    state['directFeedback']=direct_feedback

    async def await_datagram_room(size,audio_priority,routed):
        connection = dtls.transport._connection
        writer = nominated_datagram_writer(connection)
        waiting_on = None
        began = None
        yields = 0
        if audio_priority:
            high,low=CAMERA_AUDIO_HIGH,CAMERA_AUDIO_LOW
        elif routed:
            high,low=ROUTED_VIDEO_HIGH,ROUTED_VIDEO_LOW
        else:
            high,low=UDP_VIDEO_HIGH,UDP_VIDEO_LOW
        try:
            while writer is not None:
                if dtls.state in ('closed', 'failed') or connection._closed or writer.is_closing():
                    raise ConnectionError('Selected datagram transport closed')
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
                # A Windows Proactor WSASendTo normally completes within a few
                # loop turns, while sleep(.002) really costs 9-15ms. Yield
                # cooperatively first, bounded by count and elapsed time, then
                # fall back to the timed backoff for a stuck queue. State and
                # writer are fully re-evaluated after every wake-up.
                if yields < DATAGRAM_YIELD_LIMIT and time.perf_counter() - began < DATAGRAM_YIELD_SECONDS:
                    yields += 1
                    state['udpYields'] += 1
                    await asyncio.sleep(0)
                else:
                    state['udpBackoffs'] += 1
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
        nonlocal direct_wire_bytes
        routed=False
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
            selected_pair()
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
                fallback=getattr(encoder,'profile_bitrate',2500000) if camera_video else 2500000
                estimate=getattr(encoder,'profile_bitrate',8000000) if fixed else getattr(encoder,'requested_bitrate',fallback)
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
                    budget=max(385000,estimate*1.1 if not state['relayed'] else min(budget,estimate*1.1))
                if encoder is not None:encoder.capacity_bitrate=max(350000,round(budget/1.1))
                state['pacingBitsPerSecond']=round(budget)
                await pacer.wait(len(data)+64,budget)
                state['nextPacketAt']=pacer.next_at
            elif primary or repair:
                budget=0 if camera_video else direct_queue.active_budget(time.monotonic())
                routed=state['routedDirect'] or bool(budget)
                state['pacingBitsPerSecond']=budget
                if budget:
                    direct_pacer.burst_seconds=.0015
                    await direct_pacer.wait(len(data)+64,budget)
                    state['nextPacketAt']=direct_pacer.next_at
                else:
                    direct_pacer.next_at=None
                    state['nextPacketAt']=0.0
            # Only the sender and independent RTX worker may wait here. Socket
            # selection and free space must be checked *after* any pacer sleep.
            if primary or repair:
                await await_datagram_room(len(data)+64,audio_priority,routed)
        await original(data)
        if is_video:
            wire_bytes=len(data)+64
            state['repairWireBytes' if repair else 'primaryWireBytes']+=wire_bytes
            if (primary or repair) and not camera_video and not state['relayed']:direct_wire_bytes+=wire_bytes
            if repair:headroom.record_repair(wire_bytes)
    dtls._send_rtp=send
    return state
