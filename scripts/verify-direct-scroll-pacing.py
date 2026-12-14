"""Deterministic, no-network regression checks for direct 2K/4K scroll pacing."""
import asyncio
from types import SimpleNamespace
from unittest.mock import patch

from rtp_scheduling import PacketPacer, install_cooperative_rtp_send
from turn_flow_control import (
    DirectQueuePacing,
    ROUTED_VIDEO_HIGH,
    ROUTED_VIDEO_LOW,
    install_turn_flow_control,
)


class FakeDatagramWriter(asyncio.DatagramTransport):
    def __init__(self, queued=0):
        self.queued = queued
        self._closing = False

    def get_write_buffer_size(self):
        return self.queued

    def is_closing(self):
        return self._closing


def make_direct_pair(writer, local_host='192.168.1.10', remote_host='192.168.1.20'):
    return SimpleNamespace(
        protocol=SimpleNamespace(transport=writer),
        local_candidate=SimpleNamespace(type='host', host=local_host),
        remote_candidate=SimpleNamespace(type='host', host=remote_host),
    )


def verify_self_recovery_unit():
    """Verify DirectQueuePacing collapse prevention, draining hold, and recovery."""
    pacing = DirectQueuePacing()
    # Baseline 10ms direct link.
    pacing.feedback(100.0, 0, 10.0, 1.0, None, sample=1)
    assert pacing.active_budget(100.0) == 0
    assert pacing.minimum_rtt == 10.0

    # Uncongested 4K burst: high offered, low RTT -> stays unpaced.
    pacing.feedback(101.0, 3_000_000, 11.0, 24.0, None, sample=2)
    assert pacing.active_budget(101.0) == 0

    # Single mild jitter spike (10ms -> 20ms, < severe) -> no false positive.
    pacing.feedback(102.0, 6_000_000, 20.0, 10.0, None, sample=3)
    assert pacing.active_budget(102.0) == 0
    pacing.feedback(103.0, 9_000_000, 11.0, 24.0, None, sample=4)
    assert pacing.active_budget(103.0) == 0

    # Severe 4K scroll congestion: RTT spikes 10ms -> 2498ms, received collapses to 0.0 Mbps.
    pacing.feedback(104.0, 11_500_000, 2498.0, 0.0, None, sample=5)
    budget = pacing.active_budget(104.0)
    assert budget == pacing.min_budget, f'Expected min_budget floor on 0 Mbps collapse, got {budget}'

    # Repeated or reordered stale samples must not refresh timers or corrupt budget.
    pacing.feedback(106.5, 11_800_000, 2498.0, 0.1, None, sample=5)
    pacing.feedback(106.6, 11_800_000, 2498.0, 0.1, None, sample=4)
    # Past recovery_delay (2.2s since 104.0), silent/stale feedback must self-recover upward.
    ramped = pacing.active_budget(107.0)
    assert ramped > budget, f'Expected silent-feedback ramp above {budget}, got {ramped}'

    # Fresh draining RTT (2498ms -> 400ms) holds budget instead of slashing on 0.1 Mbps.
    pacing.feedback(107.0, 12_100_000, 400.0, 0.1, None, sample=6)
    held = pacing.active_budget(107.0)
    assert held == ramped, f'Draining RTT should hold effective budget {ramped}, got {held}'

    # First clear sample (RTT back to 12ms) immediately steps budget up; second clears to 0.
    pacing.feedback(108.0, 12_400_000, 12.0, 2.5, None, sample=7)
    stepped = pacing.active_budget(108.0)
    assert stepped >= held, f'First clear sample must not lower {held}, got {stepped}'
    pacing.feedback(109.0, 12_700_000, 11.0, 2.5, None, sample=8)
    assert pacing.active_budget(109.0) == 0, 'Second clear sample must return to unpaced'

    # Full feedback silence expires budget to 0 WITHOUT forgetting minimum_rtt.
    pacing.feedback(110.0, 15_200_000, 1200.0, 0.1, None, sample=9)
    assert pacing.active_budget(110.0) >= pacing.min_budget
    assert pacing.active_budget(110.0 + pacing.feedback_lifetime) == 0
    assert pacing.minimum_rtt == 10.0, 'Feedback silence must preserve baseline minimum_rtt'

    # After silence, a new severe RTT spike is still measured against the 10ms baseline.
    pacing.feedback(116.0, 15_200_000, 15.0, 1.0, None, sample=10)
    pacing.feedback(117.0, 17_700_000, 300.0, 0.1, None, sample=11)
    assert pacing.active_budget(117.0) >= pacing.min_budget


def verify_normal_low_bandwidth_no_overshoot():
    """A genuine 1.5 Mbps direct link must pace near capacity without overshooting."""
    pacing = DirectQueuePacing()
    pacing.feedback(200.0, 0, 20.0, 1.5, None, sample=1)

    # Burst on a 1.5 Mbps link: RTT jumps 20ms -> 120ms, received is steady 1.5 Mbps.
    pacing.feedback(201.0, 1_250_000, 120.0, 1.5, None, sample=2)
    budget = pacing.active_budget(201.0)
    assert 1_300_000 <= budget <= 1_500_000, f'Expected ~1.425 Mbps cap, got {budget}'

    # Production 2.0s feedback interval must NOT trigger premature ramp-up (< 2.2s recovery_delay).
    assert pacing.active_budget(203.0) == budget, '2.0s feedback cadence must not overshoot'

    # Stale tiny REMB (150 kbps) while actually receiving 1.5 Mbps must not collapse budget.
    pacing.feedback(203.0, 1_750_000, 115.0, 1.5, 150_000, sample=3)
    assert pacing.active_budget(203.0) == 1_425_000

    # Overestimated REMB (20 Mbps) while actually receiving 1.5 Mbps must not overshoot.
    pacing.feedback(205.0, 2_250_000, 118.0, 1.5, 20_000_000, sample=4)
    assert pacing.active_budget(205.0) == 1_425_000


def verify_near_zero_probe_recovers_quickly():
    """Near-zero goodput behind a deep queue is a probe, not a permanent cap."""
    pacing = DirectQueuePacing()
    for now, offered, rtt, mbps, sample in ((0, 0, 10, 2, 1), (1, 350_000, 140, .15, 2), (2, 700_000, 525, .12, 3)):
        pacing.feedback(float(now), offered, float(rtt), mbps, None, sample)
    assert pacing.active_budget(2.0) == pacing.min_budget and pacing.probing
    # Pace a 407259-byte frame without dumping it, yet without multi-second waits.
    now, remaining = 2.0, 407_259
    while remaining > 0:
        size = min(1264, remaining)
        now += 8 * size / pacing.active_budget(now)
        remaining -= size
    elapsed = now - 2.0
    assert 0.3 <= elapsed <= 1.5, f'Probe pacing must be bounded yet not a burst, got {elapsed:.2f}s'

    # A sustained low but reliable-ish goodput keeps the old protective ratchet.
    low = DirectQueuePacing()
    for now, offered, rtt, sample in ((0, 0, 20, 1), (1, 400_000, 140, 2), (2, 800_000, 200, 3)):
        low.feedback(float(now), offered, float(rtt), .3, None, sample)
    assert not low.probing and low.budget >= low.min_budget

    # Long, fresh feedback must not overflow the recovery exponent.
    pacing.budget_updated_at = -1e9
    pacing.previous = (2.0, 700_000, 3)
    assert pacing.active_budget(3.0) == pacing.recovery_cap
    slow = DirectQueuePacing()
    slow.budget, slow.budget_updated_at, slow.previous = 2_000_000, -1e9, (0.0, 0, 1)
    assert slow.active_budget(1.0) == slow.recovery_cap


async def verify_4k_large_frame_and_control_yield():
    """Exercise real install_turn_flow_control + PacketPacer + cooperative send on a 4K frame."""
    now = [100.0]
    sent = []
    control_turns = []
    real_sleep = asyncio.sleep

    async def fake_sleep(delay):
        now[0] += delay
        await real_sleep(0)

    async def base_send(data):
        sent.append((now[0], data))

    clock = SimpleNamespace(monotonic=lambda: now[0], perf_counter=lambda: now[0])
    writer = FakeDatagramWriter(queued=0)
    pair = make_direct_pair(writer)
    connection = SimpleNamespace(_nominated={1: pair}, _closed=False, turn_transport='udp')
    dtls = SimpleNamespace(transport=SimpleNamespace(_connection=connection), state='connected', _send_rtp=base_send)
    sender = SimpleNamespace(
        _RTCRtpSender__rtp_task=None,
        _video_retransmit_task=None,
        _RTCRtpSender__rtt=0.01,
        _RTCRtpSender__encoder=SimpleNamespace(fixed_profile=True, profile_bitrate=24_000_000),
    )

    with (
        patch('turn_flow_control.time', clock),
        patch('turn_flow_control.PacketPacer', lambda **kw: PacketPacer(clock=lambda: now[0], sleep=fake_sleep, **kw)),
        patch('turn_flow_control.asyncio.sleep', fake_sleep),
    ):
        install_cooperative_rtp_send(
            dtls,
            packet_limit=8,
            burst_seconds=0.001,
            clock=lambda: now[0],
            yield_now=lambda: real_sleep(0),
        )
        state = install_turn_flow_control(dtls, [102, 103], video_sender=sender)
        sender._RTCRtpSender__rtp_task = asyncio.current_task()

        # Baseline feedback + initial unpaced 4K burst (~2.5 MB in 1s -> 20 Mbps offered).
        state['directFeedback'](10.0, 1.0, None, sample=1)
        assert state['pacingBitsPerSecond'] == 0
        probe_packet = bytes([128, 102]) + bytes(1198)
        for _ in range(2000):
            await dtls._send_rtp(probe_packet)
        assert state['pacingBitsPerSecond'] == 0, 'Uncongested direct video must remain unpaced'

        # Scroll congestion hits: RTT 10ms -> 2498ms, received collapses to 0.1 Mbps.
        now[0] += 1.0
        state['directFeedback'](2498.0, 0.1, None, sample=2)
        sent.clear()

        # Send a 300 KB 4K frame (240 packets x 1200 bytes) with NO further feedback.
        frame_packets = [bytes([128, 102, i >> 8, i & 255]) + bytes(1196) for i in range(240)]
        audio_packet = bytes([128, 111]) + bytes(120)
        start = now[0]

        async def control_and_audio_interleaver():
            for idx in range(5):
                await real_sleep(0)
                control_turns.append((idx, len(sent), now[0]))
                if idx == 2:
                    await dtls._send_rtp(audio_packet)

        interleaver = asyncio.create_task(control_and_audio_interleaver())
        for packet in frame_packets:
            await dtls._send_rtp(packet)
        await interleaver
        elapsed = now[0] - start

        # Verify RTP reference chain: every video packet arrived in exact order.
        video_sent = [data for _, data in sent if (data[1] & 127) == 102]
        audio_sent = [data for _, data in sent if (data[1] & 127) == 111]
        assert video_sent == frame_packets, 'All 4K frame RTP packets must be preserved in order'
        assert len(audio_sent) == 1, 'Audio packet must pass without waiting on video pacer'
        assert any(0 < count < len(frame_packets) for _, count, _ in control_turns), (
            f'Control/input tasks must interleave during 4K frame send: {control_turns}'
        )
        # At old 104 kbps budget, 240 x 1264 bytes took ~23.3s. With floor + recovery, < 2.6s.
        assert 0.5 <= elapsed <= 2.6, f'Expected paced yet non-frozen 4K frame duration, got {elapsed:.3f}s'
        assert state['pacingBitsPerSecond'] >= DirectQueuePacing.min_budget

        # Verify congested LAN direct pair tightens local UDP admission to ROUTED_VIDEO_HIGH (6KB).
        writer.queued = ROUTED_VIDEO_HIGH
        blocked = asyncio.create_task(dtls._send_rtp(probe_packet))
        sender._RTCRtpSender__rtp_task = blocked
        await real_sleep(0)
        await real_sleep(0)
        assert not blocked.done(), 'Congested direct video must wait above ROUTED_VIDEO_HIGH (6KB)'
        writer.queued = ROUTED_VIDEO_LOW
        await blocked
        sender._RTCRtpSender__rtp_task = asyncio.current_task()
        assert state['udpWaits'] >= 1

        # Verify cancelled repair wait rolls back PacketPacer.next_at cleanly.
        pacer = PacketPacer(clock=lambda: now[0], sleep=fake_sleep, burst_seconds=0.0015)
        await pacer.wait(1264, 1_000_000)
        first_end = pacer.next_at

        async def blocking_sleep(delay):
            await asyncio.Future()

        pacer.sleep = blocking_sleep
        repair_wait = asyncio.create_task(pacer.wait(1264, 1_000_000))
        await real_sleep(0)
        assert pacer.next_at > first_end
        repair_wait.cancel()
        try:
            await repair_wait
        except asyncio.CancelledError:
            pass
        assert pacer.next_at == first_end, 'Cancelled pacer wait must roll back its reserved slot'

        # Verify camera audio priority path remains protected and independent of DirectQueuePacing.
        cam_writer = FakeDatagramWriter(queued=0)
        cam_pair = make_direct_pair(cam_writer)
        cam_conn = SimpleNamespace(_nominated={1: cam_pair}, _closed=False, turn_transport='udp')
        cam_dtls = SimpleNamespace(transport=SimpleNamespace(_connection=cam_conn), state='connected', _send_rtp=base_send)
        cam_sender = SimpleNamespace(
            _RTCRtpSender__rtp_task=asyncio.current_task(),
            _video_retransmit_task=None,
            _RTCRtpSender__rtt=0.02,
            _RTCRtpSender__encoder=SimpleNamespace(fixed_profile=False, requested_bitrate=800_000, profile_bitrate=3_200_000),
        )
        cam_state = install_turn_flow_control(cam_dtls, [104], video_sender=cam_sender, camera=True)
        cam_state['audioEnabled'] = True
        await cam_dtls._send_rtp(bytes([128, 104]) + bytes(1198))
        assert cam_state['pacingBitsPerSecond'] == 880_000, 'Camera audio priority pacing must remain intact'


async def main():
    verify_self_recovery_unit()
    verify_normal_low_bandwidth_no_overshoot()
    verify_near_zero_probe_recovers_quickly()
    await verify_4k_large_frame_and_control_yield()
    print(
        'Verified direct 4K large-frame pacing without multi-second collapse, '
        'control/audio interleaving, silent-feedback & draining self-recovery, '
        'normal low-bandwidth non-overshoot, cancelled pacer rollback, and camera audio priority. '
        'No network traffic.'
    )


if __name__ == '__main__':
    asyncio.run(main())
