"""Measure DIANNOW RTP pacing and control replies over a deterministic WAN model.

The pacer is the real sender implementation. Propagation, shared upstream
serialization, audio and device replies below are simulated. No Windows input,
packet capture, sign-in, or external packets are involved.
"""
import argparse
import asyncio
import json
import math
import sys
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import patch

from rtp_scheduling import PacketPacer
from turn_flow_control import install_turn_flow_control


class TestClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    async def sleep(self, delay):
        self.now += delay


def percentile_ms(samples, fraction):
    ordered = sorted(samples)
    return round(ordered[math.ceil(fraction * len(ordered)) - 1] * 1000, 2)


def video_frames(seconds, encoder_mbps):
    """Generate an 8 Mb/s-style 60 Hz frame schedule with periodic keyframes."""
    count = int(seconds * 60)
    wire_bytes_per_second = round(encoder_mbps * 1_000_000 / 8)
    keyframe_bytes = min(96_000, wire_bytes_per_second // 3)
    normal_bytes = (wire_bytes_per_second - keyframe_bytes) // 59
    for frame in range(count):
        remaining = keyframe_bytes if frame % 60 == 0 else normal_bytes
        while remaining:
            # Each datagram includes an RTP header and our modeled wire overhead.
            size = min(1264, remaining if remaining <= 1264 else remaining - 76)
            yield frame / 60, size
            remaining -= size


async def video_departures(seconds, encoder_mbps):
    """Ask the production pacer to send the generated workload."""
    clock = TestClock()
    packets = []

    async def enqueue(packet):
        packets.append((clock(), len(packet) + 64))

    pair = SimpleNamespace(
        local_candidate=SimpleNamespace(type="srflx", host="192.0.2.1"),
        remote_candidate=SimpleNamespace(type="prflx", host="198.51.100.2"),
        protocol=SimpleNamespace(transport=None),
    )
    connection = SimpleNamespace(_nominated={1: pair}, _closed=False)
    dtls = SimpleNamespace(
        transport=SimpleNamespace(_connection=connection), state="connected", _send_rtp=enqueue
    )
    bitrate = round(encoder_mbps * 1_000_000)
    sender = SimpleNamespace(
        _RTCRtpSender__rtp_task=asyncio.current_task(),
        _RTCRtpSender__encoder=SimpleNamespace(
            target_bitrate=bitrate,
            profile_bitrate=bitrate,
            requested_bitrate=bitrate,
            fixed_profile=True,
        ),
    )

    def virtual_pacer(*args, **kwargs):
        return PacketPacer(*args, clock=clock, sleep=clock.sleep, **kwargs)

    with patch("turn_flow_control.PacketPacer", side_effect=virtual_pacer):
        flow = install_turn_flow_control(dtls, [102], video_sender=sender)

    for time, size in video_frames(seconds, encoder_mbps):
        clock.now = max(clock.now, time)
        await dtls._send_rtp(b"\x80\x66" + bytes(size - 66))

    return packets, flow["pacingBitsPerSecond"]


def measure(seconds, path_rtt_ms, uplink_mbps, packets, host_ms):
    """Place media and input acks on one finite-bandwidth outgoing FIFO."""
    propagation = path_rtt_ms / 2000
    host_time = host_ms / 1000
    bytes_per_second = uplink_mbps * 1_000_000 / 8
    scheduled = [(time, size, None) for time, size in packets]
    scheduled.extend((packet / 50, 300, None) for packet in range(int(seconds * 50)))
    # 31 per second avoids lining up probe sends on every video frame.
    for packet in range(int(seconds * 31)):
        request_at = packet / 31
        scheduled.append((request_at + propagation + host_time, 156, request_at))

    available_at = 0.0
    replies = []
    queue = []
    for ready_at, size, request_at in sorted(scheduled, key=lambda packet: packet[0]):
        wire_at = max(available_at, ready_at)
        available_at = wire_at + size / bytes_per_second
        if request_at is not None:
            replies.append(available_at + propagation - request_at)
            queue.append(wire_at - ready_at)

    return {
        "pathRttMs": path_rtt_ms,
        "uplinkMbps": uplink_mbps,
        "hostApplyMs": host_ms,
        "samples": len(replies),
        "controlP50Ms": percentile_ms(replies, .5),
        "controlP95Ms": percentile_ms(replies, .95),
        "controlMaxMs": percentile_ms(replies, 1),
        "fifoP95Ms": percentile_ms(queue, .95),
        "under20msPercent": round(100 * sum(rtt < .020 for rtt in replies) / len(replies), 1),
    }



class LoopbackShaper(asyncio.DatagramProtocol):
    """Share one shaped UDP FIFO between SRTP media and SCTP feedback."""

    def __init__(self, delay, mbps):
        self.loop = asyncio.get_running_loop()
        self.delay = delay
        self.bytes_per_second = mbps * 1_000_000 / 8
        self.next_at = 0.0
        self.queued_ms = []
        self.handles = set()
        self.origin = None

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, address):
        if address != self.origin:
            return
        now = self.loop.time()
        start = max(self.next_at, now)
        self.next_at = start + (len(data) + 28) / self.bytes_per_second
        self.queued_ms.append((start - now) * 1000)
        def deliver():
            self.handles.discard(handle)
            if not self.opposite.transport.is_closing():
                self.opposite.transport.sendto(data, self.opposite.origin)
        handle = self.loop.call_at(self.next_at + self.delay, deliver)
        self.handles.add(handle)

    def close(self):
        for handle in self.handles:
            handle.cancel()
        self.transport.close()


async def live_dtls(seconds, encoder_mbps, host_ms, path_rtt_ms, uplink_mbps):
    """Run genuine ICE/DTLS/SCTP and synthetic SRTP through localhost shaping."""
    import re

    from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
    from aiortc.rtp import RtpPacket

    def shaped(description, endpoint):
        line = re.compile(r"(?m)^a=candidate:(\S+) (1) (udp) (\d+) (\S+) (\d+) typ host\r?$")
        original = line.search(description.sdp)
        assert original, "Expected a single local UDP socket"
        def replace(match):
            return (
                f"a=candidate:{match[1]} {match[2]} {match[3]} {match[4]} 127.0.0.1 "
                f"{endpoint[1]} typ srflx raddr {match[5]} rport {match[6]}\r"
            )
        return RTCSessionDescription(sdp=line.sub(replace, description.sdp), type=description.type), (
            original[5], int(original[6])
        )

    loop = asyncio.get_running_loop()
    configuration = RTCConfiguration(iceServers=[])
    desktop, viewer = RTCPeerConnection(configuration), RTCPeerConnection(configuration)
    receive = viewer.createDataChannel("benchmark-control")
    opened = asyncio.Event()
    replies_ready = asyncio.Event()
    receive.on("open", opened.set)
    probe_count = seconds * 31
    sent = {}
    control_rtts = []

    @receive.on("message")
    def ack(cookie):
        if cookie in sent:
            control_rtts.append(loop.time() - sent.pop(cookie))
            if len(control_rtts) == probe_count:
                replies_ready.set()

    @desktop.on("datachannel")
    def new_input(channel):
        @channel.on("message")
        def input_received(cookie):
            loop.call_later(host_ms / 1000, lambda: channel.send(cookie) if channel.readyState == "open" else None)

    half_propagation = path_rtt_ms / 2000
    port = ("127.0.0.1", 0)
    _, from_desktop = await loop.create_datagram_endpoint(
        lambda: LoopbackShaper(half_propagation, uplink_mbps), local_addr=port
    )
    _, from_viewer = await loop.create_datagram_endpoint(
        lambda: LoopbackShaper(half_propagation, 100), local_addr=port
    )
    from_desktop.opposite = from_viewer
    from_viewer.opposite = from_desktop
    try:
        with patch("aioice.ice.get_host_addresses", return_value=["127.0.0.1"]):
            await viewer.setLocalDescription(await viewer.createOffer())
            offer, from_viewer.origin = shaped(viewer.localDescription, from_desktop.transport.get_extra_info("sockname"))
            await desktop.setRemoteDescription(offer)
            await desktop.setLocalDescription(await desktop.createAnswer())
            answer, from_desktop.origin = shaped(desktop.localDescription, from_viewer.transport.get_extra_info("sockname"))
            await viewer.setRemoteDescription(answer)
        await asyncio.wait_for(opened.wait(), 6)
        assert desktop.connectionState == viewer.connectionState == "connected"
        dtls = desktop.sctp.transport
        active_pair = dtls.transport._connection._nominated[1]
        assert active_pair.remote_candidate.type in ("srflx", "prflx")
        bitrate = round(encoder_mbps * 1_000_000)
        sender = SimpleNamespace(
            _RTCRtpSender__rtp_task=None,
            _RTCRtpSender__encoder=SimpleNamespace(
                target_bitrate=bitrate, profile_bitrate=bitrate, requested_bitrate=bitrate, fixed_profile=True
            ),
        )
        flow = install_turn_flow_control(dtls, [102], video_sender=sender)
        started_at = loop.time()
        from_desktop.queued_ms.clear()

        async def media():
            sender._RTCRtpSender__rtp_task = asyncio.current_task()
            for sequence, (time, size) in enumerate(video_frames(seconds, encoder_mbps)):
                await pause_until(started_at + time)
                packet = RtpPacket(
                    payload_type=102,
                    sequence_number=sequence,
                    timestamp=round(time * 90000),
                    ssrc=238,
                    payload=bytes(size - 76),
                )
                await dtls._send_rtp(packet.serialize())
            return flow["primaryWireBytes"]

        async def pause_until(when):
            remaining = when - loop.time()
            if remaining > 0:
                await asyncio.sleep(remaining)

        async def controls():
            for index in range(probe_count):
                await pause_until(started_at + index / 31)
                cookie = index.to_bytes(4, "big")
                sent[cookie] = loop.time()
                receive.send(cookie)
            await asyncio.wait_for(replies_ready.wait(), 2.5)

        wire_bytes, _ = await asyncio.wait_for(asyncio.gather(media(), controls()), seconds + 4)
        assert wire_bytes > 0 and len(control_rtts) == probe_count
        print(json.dumps({
            "measurement": "real SCTP+SRTP over two shaped loopback UDP directions",
            "physicalWanMeasured": False,
            "pathRttMs": path_rtt_ms,
            "uplinkMbps": uplink_mbps,
            "seconds": seconds,
            "samples": len(control_rtts),
            "controlP50Ms": percentile_ms(control_rtts, .50),
            "controlP95Ms": percentile_ms(control_rtts, .95),
            "controlMaxMs": percentile_ms(control_rtts, 1),
            "controlUnder20msPercent": round(100 * sum(rtt < .020 for rtt in control_rtts) / len(control_rtts), 1),
            "givenPacingMbps": round(flow["pacingBitsPerSecond"] / 1_000_000, 2),
            "videoWireBytes": wire_bytes,
            "desktopUdpQueuePeakMs": round(max(from_desktop.queued_ms, default=0), 2),
        }, indent=2))
    finally:
        await asyncio.gather(desktop.close(), viewer.close())
        from_desktop.close()
        from_viewer.close()


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=4)
    parser.add_argument("--encoder-mbps", type=float, default=8)
    parser.add_argument("--host-ms", type=float, default=1.0)
    parser.add_argument("--real-dtls", action="store_true")
    parser.add_argument("--check-routed", action="store_true",
                        help="require p95 below 20 ms for 13 ms path and 12 Mbps uplink at default workload")
    parser.add_argument("--rtt-ms", type=float, default=13)
    parser.add_argument("--uplink-mbps", type=float, default=12)
    args = parser.parse_args()
    if not (1 <= args.seconds <= 30 and .5 <= args.encoder_mbps <= 50 and 0 <= args.host_ms <= 200):
        parser.error("seconds 1–30, encoder Mbps .5–50, host ms 0–200")

    if not (0 < args.rtt_ms <= 300 and 1 <= args.uplink_mbps <= 200):
        parser.error("RTT ms .1–300, uplink Mbps 1–200")
    if args.real_dtls:
        timer = nullcontext()
        if sys.platform == "win32":
            from rtc_agent import WindowsTimerResolution

            timer = WindowsTimerResolution()
        with timer:
            await live_dtls(args.seconds, args.encoder_mbps, args.host_ms, args.rtt_ms, args.uplink_mbps)
        return

    packets, pacing = await video_departures(args.seconds, args.encoder_mbps)
    paths = [(8, 25), (13, 25), (13, 16), (13, 12), (27, 25)]
    cases = []
    for rtt, uplink in paths:
        idle = measure(args.seconds, rtt, uplink, [], args.host_ms)
        active = measure(args.seconds, rtt, uplink, packets, args.host_ms)
        assert active["samples"] == idle["samples"] >= 31
        assert active["controlP95Ms"] >= idle["controlP95Ms"] >= rtt + args.host_ms
        if rtt > 20:
            assert active["under20msPercent"] == 0
        cases.append({"idleVideo": idle, "loadedVideo": active})
    if args.check_routed:
        assert args.encoder_mbps == 8 and args.host_ms == 1, "Use the default workload for the routed regression"
        narrow_uplink = cases[3]["loadedVideo"]
        assert narrow_uplink["controlP95Ms"] < 20, narrow_uplink

    print(json.dumps({
        "measurement": "deterministic WAN model using production RTP pacer",
        "physicalWanMeasured": False,
        "seconds": args.seconds,
        "videoFps": 60,
        "encoderTargetMbps": args.encoder_mbps,
        "directPacingMbps": round(pacing / 1_000_000, 2),
        "videoPackets": len(packets),
        "results": cases,
    }, indent=2))


if __name__ == "__main__":
    from realtime_clock import run_realtime

    run_realtime(main())
