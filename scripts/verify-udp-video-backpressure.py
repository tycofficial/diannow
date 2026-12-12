"""Exercise direct/BUNDLE and TURN/UDP queue bounds without opening sockets."""
import asyncio
from types import SimpleNamespace
from unittest.mock import patch

from rtp_scheduling import PacketPacer

from turn_flow_control import install_turn_flow_control, UDP_VIDEO_HIGH, UDP_VIDEO_LOW, CAMERA_AUDIO_HIGH, CAMERA_AUDIO_LOW


class DatagramWriter(asyncio.DatagramTransport):
    def __init__(self):
        self.queued = 0
        self.closing = False

    def get_write_buffer_size(self):
        return self.queued

    def is_closing(self):
        return self.closing


def candidate(writer, relay=False):
    outer = SimpleNamespace(_TurnTransport__inner_protocol=SimpleNamespace(transport=writer)) if relay else writer
    return SimpleNamespace(protocol=SimpleNamespace(transport=outer),
                           local_candidate=SimpleNamespace(type='relay' if relay else 'host'),
                           remote_candidate=SimpleNamespace(type='host'))


def channel(writer):
    written = []
    connection = SimpleNamespace(_nominated={1: candidate(writer)}, _closed=False, turn_transport='udp')

    async def enqueue(srtp):
        written.append(srtp)

    dtls = SimpleNamespace(transport=SimpleNamespace(_connection=connection), state='connected',
                           _send_rtp=enqueue, _send_data=enqueue)
    return dtls, connection, written, install_turn_flow_control(dtls, [102])


async def camera_voice_priority():
    writer=DatagramWriter()
    dtls,_,written,state=channel(writer)
    desktop_encoder=SimpleNamespace(profile_bitrate=8_000_000,capacity_bitrate=8_000_000,fixed_profile=True)
    camera_encoder=SimpleNamespace(profile_bitrate=2_400_000,requested_bitrate=1_200_000)
    desktop=SimpleNamespace(_RTCRtpSender__rtp_task=asyncio.current_task(),_RTCRtpSender__encoder=desktop_encoder)
    camera=SimpleNamespace(_RTCRtpSender__encoder=camera_encoder)
    install_turn_flow_control(dtls,[102],video_sender=desktop)
    install_turn_flow_control(dtls,[102],video_sender=camera,camera=True)
    state['audioEnabled']=True
    video=bytes([128,102])+bytes(900)
    voice=bytes([128,111])+bytes(100)
    writer.queued=CAMERA_AUDIO_HIGH-10
    sending=asyncio.create_task(dtls._send_rtp(video))
    camera._RTCRtpSender__rtp_task=sending
    await asyncio.sleep(.008)
    assert not sending.done() and not written
    await dtls._send_rtp(voice)
    assert written==[voice]
    writer.queued=CAMERA_AUDIO_LOW
    await asyncio.wait_for(sending,.1)
    assert written==[voice,video]
    assert state['pacingBitsPerSecond']==1_320_000
    assert camera_encoder.capacity_bitrate==1_200_000 and desktop_encoder.capacity_bitrate==8_000_000
    del camera_encoder.requested_bitrate
    camera_encoder.profile_bitrate=10_000_000
    # Both senders use the same BUNDLE transport but have distinct tasks.
    sending=asyncio.create_task(dtls._send_rtp(video))
    camera._RTCRtpSender__rtp_task=sending
    await asyncio.wait_for(sending,.1)
    assert state['pacingBitsPerSecond']==11_000_000
    assert camera_encoder.capacity_bitrate==10_000_000
    assert desktop_encoder.capacity_bitrate==8_000_000


async def direct_keyframe_pacing():
    now = 0.0
    sent = []
    waits = []

    def clock():
        return now

    async def sleep(delay):
        nonlocal now
        waits.append(delay)
        now += delay

    async def enqueue(packet):
        sent.append(packet)

    writer = DatagramWriter()
    connection = SimpleNamespace(_nominated={1: candidate(writer)}, _closed=False)
    dtls = SimpleNamespace(transport=SimpleNamespace(_connection=connection), state='connected', _send_rtp=enqueue)
    sender = SimpleNamespace(_RTCRtpSender__rtp_task=asyncio.current_task())
    simulated_time = SimpleNamespace(monotonic=clock,perf_counter=clock)
    with patch('turn_flow_control.time',simulated_time),patch('turn_flow_control.PacketPacer', side_effect=lambda *args, **kwargs:
            PacketPacer(*args, clock=clock, sleep=sleep, **kwargs)):
        state = install_turn_flow_control(dtls, [102], video_sender=sender)
        feed = state['directFeedback']
        packets = [bytes([128,102,fragment%256])+bytes(1197) for fragment in range(240)]

        async def transmit():
            for packet in packets:
                await dtls._send_rtp(packet)

        await transmit()
        assert sent==packets and not waits and state['pacingBitsPerSecond']==0
        feed(10,1.3,sample=1)
        now+=1
        await transmit()
        feed(25,1.3,1_800_000,sample=2)
        assert not waits and state['pacingBitsPerSecond']==0
        now+=1
        await transmit()
        feed(27,1.3,1_800_000,sample=2)
        feed(27,1.3,1_800_000,sample=1)
        await dtls._send_rtp(packets[0])
        assert state['pacingBitsPerSecond']==0,'A repeated measurement cannot establish queue growth'
        feed(27,1.3,1_800_000,sample=3)
        await transmit()
        assert state['pacingBitsPerSecond']==1_710_000 and waits

        for sample in (4,5):
            now+=.4
            feed(11,1.3,sample=sample)
        waits.clear()
        await transmit()
        assert not waits and state['pacingBitsPerSecond']==0,'Clear feedback releases pacing'

        async def trigger_without_receiver_capacity(now_before,first_sample):
            nonlocal now
            for sample in (first_sample,first_sample+1):
                now=max(now,now_before)+(1 if sample==first_sample else .8)
                await transmit()
                feed(26,1.25,sample=sample)
            await dtls._send_rtp(packets[0])
            assert state['pacingBitsPerSecond']>0
        await trigger_without_receiver_capacity(now,6)
        assert state['pacingBitsPerSecond']==1_300_000
        now+=6.1
        waits.clear()
        await dtls._send_rtp(packets[0])
        assert not waits and state['pacingBitsPerSecond']==0,'Unrefreshed pressure must expire'

        feed(10,1.3,sample=8)
        await trigger_without_receiver_capacity(now,9)
        connection._nominated[1]=candidate(DatagramWriter())
        waits.clear()
        await transmit()
        assert not waits and state['pacingBitsPerSecond']==0,'A new ICE pair cannot inherit pacing'
        assert state['udpWaits']==0

    print('Verified unpaced healthy UDP, measured-capacity and goodput pacing, recovery, expiry and ICE migration.')


async def main():
    await camera_voice_priority()
    await direct_keyframe_pacing()
    writer = DatagramWriter()
    dtls, connection, written, state = channel(writer)
    # Three ordered FU-A fragments of an IDR, then a P frame.
    idr = [bytes([128, 102, 0x7c, frag])+bytes(800) for frag in (0x85, 0x05, 0x45)]
    p_frame = bytes([128, 102, 0x61, 4])+bytes(600)
    await dtls._send_rtp(idr[0])
    writer.queued = UDP_VIDEO_HIGH - 10

    async def remaining():
        for frame in (*idr[1:], p_frame):
            await dtls._send_rtp(frame)

    video = asyncio.create_task(remaining())
    await asyncio.sleep(.008)
    assert not video.done() and written == idr[:1]
    audio, control, rtcp = bytes([128,111,0]), b'DTLS-SCTP input receipt', bytes([128,201,0])
    await dtls._send_rtp(audio)
    await dtls._send_data(control)
    await dtls._send_rtp(rtcp)
    assert written == [idr[0], audio, control, rtcp]
    writer.queued = UDP_VIDEO_LOW + 32
    await asyncio.sleep(.008)
    assert not video.done(), 'A waiting sender must reach the lower watermark'
    writer.queued = UDP_VIDEO_LOW
    await asyncio.wait_for(video,.12)
    assert [data for data in written if data[1] == 102] == [*idr,p_frame]
    assert state['udpWaits'] == 1 and state['udpWaitMs'] > 0 and state['maxUdpQueuedBytes'] == UDP_VIDEO_HIGH-10

    # A fresh selected candidate can make immediate progress; a legacy
    # buffered socket must not block a new direct route.
    writer.queued = UDP_VIDEO_HIGH
    second = DatagramWriter()
    next_packet = asyncio.create_task(dtls._send_rtp(p_frame))
    await asyncio.sleep(.008)
    connection._nominated[1] = candidate(second)
    await asyncio.wait_for(next_packet,.12)
    assert written[-1] == p_frame
    # The nested actual TURN UDP socket has a queue too. Keep RTCP and
    # input moving while waiting, and drop no primary/repair data.
    connection._nominated[1] = candidate(second, relay=True)
    second.queued = UDP_VIDEO_HIGH
    repair_sender = SimpleNamespace(_RTCRtpSender__rtp_task=None, _video_retransmit_task=None)
    install_turn_flow_control(dtls,[102],video_sender=repair_sender)
    rtx = asyncio.create_task(dtls._send_rtp(idr[1]))
    repair_sender._video_retransmit_task = rtx
    await asyncio.sleep(.008)
    assert not rtx.done()
    await dtls._send_data(control)
    second.queued = 0
    await asyncio.wait_for(rtx,.12)
    assert state['repairWireBytes'] > 0
    connection._nominated[1] = candidate(second)
    second.queued = UDP_VIDEO_HIGH
    tail = asyncio.create_task(dtls._send_rtp(idr[2]))
    repair_sender._RTCRtpSender__rtp_task = tail
    await asyncio.sleep(.008)
    assert not state['relayed'] and not tail.done()
    second.closing = True
    try:
        await asyncio.wait_for(tail,.12)
    except ConnectionError:
        pass
    else:
        raise AssertionError('Closing during backpressure must wake video')
    assert state['skippedStaleRetransmits'] == 0

    # A separate viewer's healthy FIFO is independent.
    other, _, out, healthy = channel(DatagramWriter())
    await asyncio.wait_for(other._send_rtp(p_frame),.12)
    assert out == [p_frame] and healthy['udpWaits'] == 0
    print('Verified bounded UDP admission, ordered IDR/P fragments, audio/RTCP/SCTP bypass, '
          'independent viewer, TURN UDP RTX, route migration and shutdown. No network or capture.')


if __name__ == '__main__':
    asyncio.run(main())
