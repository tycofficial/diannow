"""Offline tests for direct ICE candidate selection, STUN gathering, and handshake diagnostics."""
from __future__ import annotations

import asyncio
from enum import Enum
import json
import time
import types
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from engine.connection import Connection
from engine.ice import (
    MAX_STATE_EVENTS,
    PAIRED_CANDIDATE_LIMIT,
    STUN_MULTI_TAIL,
    STUN_SINGLE_TAIL,
    UNPAIRED_CANDIDATE_LIMIT,
    addresses,
    direct_offer,
    is_public_ip,
    record_negotiation,
    summarize_candidates,
)
from engine.session import Session


def _cand(ip, port, ctype="host", *, proto="udp", component=1, foundation="1", priority=2122260223, tail=""):
    line = f"a=candidate:{foundation} {component} {proto} {priority} {ip} {port} typ {ctype}"
    return f"{line} {tail}" if tail else line


def _make_sdp(
    candidates=(),
    *,
    groups=("video", "audio", "application"),
    bundle=True,
    ufrag="TESTUFRAG",
    pwd="TESTPASSWORD1234567890",
    fingerprint="11:22:33:44:55:66",
    end_of_candidates=True,
    duplicate_across_sections=False,
):
    lines = [
        "v=0",
        "o=- 123456789 2 IN IP4 127.0.0.1",
        "s=-",
        "t=0 0",
    ]
    if bundle:
        mids = " ".join(str(i) for i in range(len(groups)))
        lines.append(f"a=group:BUNDLE {mids}")
    for idx, media in enumerate(groups):
        if media == "application":
            lines.append("m=application 9 UDP/DTLS/SCTP webrtc-datachannel")
        else:
            lines.append(f"m={media} 9 UDP/TLS/RTP/SAVPF 96")
        lines.extend([
            "c=IN IP4 0.0.0.0",
            f"a=mid:{idx}",
            f"a=ice-ufrag:{ufrag}",
            f"a=ice-pwd:{pwd}",
            f"a=fingerprint:sha-256 {fingerprint}",
        ])
        if idx == 0 or duplicate_across_sections:
            lines.extend(candidates)
            if end_of_candidates:
                lines.append("a=end-of-candidates")
    return "\r\n".join(lines) + "\r\n"


def _candidate_lines(sdp):
    return [line for line in sdp.splitlines() if line.startswith("a=candidate:")]


class _FakeDtls:
    def __init__(self, state="new"):
        self.state = state
        self._listeners = {}

    def on(self, event, callback):
        self._listeners.setdefault(event, []).append(callback)

    def emit(self, event):
        for callback in tuple(self._listeners.get(event, ())):
            callback()


class DirectOfferTests(unittest.TestCase):
    def test_public_ip_classification(self):
        for ip in ("1.2.3.4", "8.8.8.8", "93.184.216.10", "2408:8207::1", "2606:4700::1"):
            self.assertTrue(is_public_ip(ip), ip)
        for ip in (
            "192.168.1.10",
            "10.0.0.5",
            "172.16.0.5",
            "100.64.0.1",
            "100.127.255.254",
            "198.18.0.2",
            "127.0.0.1",
            "169.254.1.1",
            "0.0.0.0",
            "224.0.0.1",
            "240.0.0.1",
            "fe80::1",
            "fe80::1%eth0",
            "fd12:3456::1",
            "::1",
            "::",
            "ff02::1",
            "::ffff:1.2.3.4",
            "not-an-ip.local",
        ):
            self.assertFalse(is_public_ip(ip), ip)

    def test_paired_keeps_public_v4_and_v6_past_20_lan_candidates(self):
        lan = [_cand(f"192.168.1.{i}", 40000 + i, "host", foundation=str(i)) for i in range(1, 25)]
        pub = [
            _cand("1.2.3.4", 50001, "srflx", foundation="101", tail="raddr 192.168.1.1 rport 40001"),
            _cand("5.6.7.8", 50002, "srflx", foundation="102", tail="raddr 192.168.1.2 rport 40002"),
            _cand("2408:8207::1", 50003, "host", foundation="103"),
            _cand("2606:4700::1", 50004, "srflx", foundation="104"),
        ]
        filtered = direct_offer(_make_sdp(lan + pub), paired=True)
        kept = _candidate_lines(filtered)
        self.assertEqual(len(kept), PAIRED_CANDIDATE_LIMIT)
        self.assertNotIn("a=end-of-candidates", filtered)
        for expected in ("1.2.3.4 50001", "5.6.7.8 50002", "2408:8207::1 50003", "2606:4700::1 50004"):
            self.assertIn(expected, filtered)
        counts = summarize_candidates(filtered)
        self.assertEqual(counts["total"], 20)
        self.assertEqual(counts["publicV4"], 2)
        self.assertEqual(counts["publicV6"], 2)
        self.assertEqual(counts["localV4"], 16)

    def test_paired_balances_public_v4_v6_and_local_under_flood(self):
        # 24 global IPv6 temporary addresses must not crowd out trailing public IPv4 srflx or LAN host.
        v6_flood = [_cand(f"2408:8207::{i:x}", 51000 + i, "host", foundation=str(i)) for i in range(1, 25)]
        tail = [
            _cand("192.168.1.50", 41001, "host", foundation="90"),
            _cand("192.168.1.51", 41002, "host", foundation="91"),
            _cand("1.2.3.4", 52001, "srflx", foundation="92"),
            _cand("5.6.7.8", 52002, "srflx", foundation="93"),
        ]
        filtered_v6 = direct_offer(_make_sdp(v6_flood + tail), paired=True)
        counts_v6 = summarize_candidates(filtered_v6)
        self.assertEqual(counts_v6["total"], PAIRED_CANDIDATE_LIMIT)
        self.assertEqual(counts_v6["publicV4"], 2)
        self.assertEqual(counts_v6["localV4"], 2)
        self.assertEqual(counts_v6["publicV6"], 16)

        # Balanced flood across all three buckets keeps guaranteed reserves and stays at limit=20.
        mixed = (
            [_cand(f"192.168.2.{i}", 42000 + i, "host", foundation=f"l{i}") for i in range(1, 16)]
            + [_cand(f"93.184.216.{i}", 53000 + i, "srflx", foundation=f"4{i}") for i in range(1, 13)]
            + [_cand(f"2408:8207:1::{i:x}", 54000 + i, "host", foundation=f"6{i}") for i in range(1, 13)]
        )
        filtered_mixed = direct_offer(_make_sdp(mixed), paired=True)
        counts_mixed = summarize_candidates(filtered_mixed)
        self.assertEqual(counts_mixed["total"], PAIRED_CANDIDATE_LIMIT)
        self.assertGreaterEqual(counts_mixed["publicV4"], 6)
        self.assertGreaterEqual(counts_mixed["publicV6"], 6)
        self.assertGreaterEqual(counts_mixed["localV4"], 4)

    def test_paired_filters_relay_tcp_mdns_invalid_and_deduplicates(self):
        candidates = [
            _cand("1.2.3.4", 50001, "relay"),
            _cand("1.2.3.4", 50002, "srflx", proto="tcp"),
            _cand("1.2.3.4", 50003, "srflx", component=2),
            _cand("abc12345.local", 50004, "host"),
            _cand("0.0.0.0", 50005, "host"),
            _cand("224.0.0.1", 50006, "host"),
            _cand("1.2.3.4", 0, "srflx"),
            _cand("1.2.3.4", 70000, "srflx"),
            _cand("fe80::1%eth0", 50007, "host"),
            _cand("2408:0000:8207::1", 50010, "host", foundation="a"),
            _cand("2408:0:8207::1", 50010, "host", foundation="b"),
            _cand("192.168.1.10", 50011, "host"),
            _cand("8.8.8.8", 50012, "srflx"),
            _cand("9.8.7.6", 50013, "prflx"),
        ]
        filtered = direct_offer(_make_sdp(candidates), paired=True)
        kept = _candidate_lines(filtered)
        self.assertEqual(len(kept), 4)
        self.assertNotIn("relay", filtered)
        self.assertNotIn("tcp", filtered)
        self.assertNotIn(".local", filtered)
        self.assertNotIn("%eth0", filtered)

    def test_requires_bundle_and_three_media_sections(self):
        with self.assertRaises(ValueError):
            direct_offer(_make_sdp([], bundle=False), paired=True)
        with self.assertRaises(ValueError):
            direct_offer(_make_sdp([], groups=("video", "audio")), paired=True)
        with self.assertRaises(ValueError):
            direct_offer(_make_sdp([], groups=("audio", "video", "application")), paired=False)

    def test_unpaired_security_keeps_at_most_one_public_ipv4_srflx_high_port(self):
        forbidden = [
            _cand("192.168.1.10", 50001, "host"),
            _cand("192.168.1.11", 50002, "srflx"),
            _cand("10.0.0.5", 50003, "srflx"),
            _cand("172.16.0.5", 50004, "srflx"),
            _cand("100.64.0.5", 50005, "srflx"),
            _cand("198.18.0.5", 50006, "srflx"),
            _cand("127.0.0.1", 50007, "srflx"),
            _cand("169.254.1.1", 50008, "srflx"),
            _cand("240.0.0.1", 50009, "srflx"),
            _cand("224.0.0.1", 50010, "srflx"),
            _cand("2408:8207::1", 50011, "host"),
            _cand("2606:4700::1", 50012, "srflx"),
            _cand("1.2.3.4", 50013, "host"),
            _cand("1.2.3.4", 50014, "prflx"),
            _cand("1.2.3.4", 50015, "relay"),
            _cand("1.2.3.4", 443, "srflx"),
            _cand("1.2.3.4", 1023, "srflx"),
            _cand("1.2.3.4", 50016, "srflx", proto="tcp"),
            _cand("device.local", 50017, "srflx"),
        ]
        only_forbidden = direct_offer(_make_sdp(forbidden), paired=False)
        self.assertEqual(_candidate_lines(only_forbidden), [])

        with_two_public = forbidden + [
            _cand("1.2.3.4", 50100, "srflx", foundation="p1"),
            _cand("5.6.7.8", 50200, "srflx", foundation="p2"),
        ]
        filtered = direct_offer(_make_sdp(with_two_public), paired=False)
        kept = _candidate_lines(filtered)
        self.assertEqual(len(kept), UNPAIRED_CANDIDATE_LIMIT)
        self.assertIn("1.2.3.4 50100 typ srflx", kept[0])
        self.assertNotIn("5.6.7.8", filtered)


class AddressesStunTests(unittest.IsolatedAsyncioTestCase):
    def _make_gatherer(self, local_hosts):
        local = [NS(host=h, port=40000 + i, type="host") for i, h in enumerate(local_hosts)]
        protocols = [NS(local_candidate=c) for c in local]
        conn = NS(local_candidates=local, _local_candidates=local, _protocols=protocols)
        return NS(gather=AsyncMock(), _connection=conn), conn

    async def test_non_public_first_stun_result_does_not_truncate_real_public_mapping(self):
        # Multi-adapter: fast VPN/CGNAT non-public srflx must not cut off slower real WAN public srflx.
        gatherer, conn = self._make_gatherer(["10.8.0.2", "192.168.1.10"])
        plan = {
            ("10.8.0.2", "s1"): (0.01, NS(host="100.64.1.2", port=41001, type="srflx")),
            ("10.8.0.2", "s2"): (0.02, NS(host="198.18.0.2", port=41002, type="srflx")),
            ("192.168.1.10", "s1"): (0.24, NS(host="1.2.3.4", port=51001, type="srflx")),
            ("192.168.1.10", "s2"): (0.26, NS(host="1.2.3.4", port=51001, type="srflx")),
        }

        async def fake_stun(proto, addr):
            delay, cand = plan[(proto.local_candidate.host, addr[0])]
            await asyncio.sleep(delay)
            return cand, addr

        with patch("engine.ice.server_reflexive_candidate", side_effect=fake_stun):
            await addresses(gatherer, ("s1", "s2"), budget=0.96)

        endpoints = {(c.host, c.port) for c in conn._local_candidates}
        self.assertIn(("1.2.3.4", 51001), endpoints)

        # Single-adapter: fast non-public srflx must not trigger the 45ms fast-path cutoff either.
        single_gatherer, single_conn = self._make_gatherer(["192.168.1.10"])
        single_plan = {
            "s1": (0.01, NS(host="10.0.0.5", port=42001, type="srflx")),
            "s2": (0.16, NS(host="8.8.8.8", port=52002, type="srflx")),
        }

        async def fake_single_stun(proto, addr):
            delay, cand = single_plan[addr[0]]
            await asyncio.sleep(delay)
            return cand, addr

        with patch("engine.ice.server_reflexive_candidate", side_effect=fake_single_stun):
            await addresses(single_gatherer, ("s1", "s2"), budget=0.96)

        self.assertIn(("8.8.8.8", 52002), {(c.host, c.port) for c in single_conn._local_candidates})

    async def test_single_adapter_keeps_fast_path_and_cancels_slow_probe(self):
        gatherer, conn = self._make_gatherer(["192.168.1.10"])
        cancelled = []

        async def fake_stun(proto, addr):
            if addr[0] == "fast":
                await asyncio.sleep(0.01)
                return NS(host="1.2.3.4", port=51001, type="srflx"), addr
            try:
                await asyncio.sleep(5.0)
            except asyncio.CancelledError:
                cancelled.append(addr[0])
                raise

        started = time.monotonic()
        with patch("engine.ice.server_reflexive_candidate", side_effect=fake_stun):
            await addresses(gatherer, ("fast", "hung"), budget=0.96)
        elapsed = time.monotonic() - started

        self.assertIn(("1.2.3.4", 51001), {(c.host, c.port) for c in conn._local_candidates})
        self.assertEqual(cancelled, ["hung"])
        self.assertLess(elapsed, STUN_MULTI_TAIL)
        self.assertGreaterEqual(elapsed, STUN_SINGLE_TAIL * 0.5)

    async def test_multi_adapter_waits_for_late_public_mapping_and_bounds_dead_adapter(self):
        # 1. Late real second NIC (0.20s > old 0.14s cutoff) is captured within bounded multi-NIC wait.
        gatherer, conn = self._make_gatherer(["192.168.1.10", "172.16.1.10"])
        cancelled = []

        async def fake_two_real(proto, addr):
            host = proto.local_candidate.host
            if addr[0] == "s1":
                if host == "192.168.1.10":
                    await asyncio.sleep(0.01)
                    return NS(host="1.2.3.4", port=51001, type="srflx"), addr
                await asyncio.sleep(0.20)
                return NS(host="5.6.7.8", port=52002, type="srflx"), addr
            try:
                await asyncio.sleep(5.0)
            except asyncio.CancelledError:
                cancelled.append((host, addr[0]))
                raise

        with patch("engine.ice.server_reflexive_candidate", side_effect=fake_two_real):
            await addresses(gatherer, ("s1", "s2"), budget=0.96)

        endpoints = {(c.host, c.port) for c in conn._local_candidates}
        self.assertIn(("1.2.3.4", 51001), endpoints)
        self.assertIn(("5.6.7.8", 52002), endpoints)
        self.assertEqual(len(cancelled), 2)

        # 2. Dead virtual adapter is cancelled after bounded wait without burning full 0.96s budget.
        dead_gatherer, dead_conn = self._make_gatherer(["192.168.1.10", "172.25.0.1"])
        dead_cancelled = []

        async def fake_with_dead(proto, addr):
            if proto.local_candidate.host == "192.168.1.10":
                await asyncio.sleep(0.01)
                return NS(host="1.2.3.4", port=51001, type="srflx"), addr
            try:
                await asyncio.sleep(5.0)
            except asyncio.CancelledError:
                dead_cancelled.append(proto.local_candidate.host)
                raise

        started = time.monotonic()
        with patch("engine.ice.server_reflexive_candidate", side_effect=fake_with_dead):
            await addresses(dead_gatherer, ("s1",), budget=0.96)
        elapsed = time.monotonic() - started

        self.assertIn(("1.2.3.4", 51001), {(c.host, c.port) for c in dead_conn._local_candidates})
        self.assertEqual(dead_cancelled, ["172.25.0.1"])
        self.assertGreaterEqual(elapsed, STUN_MULTI_TAIL * 0.7)
        self.assertLess(elapsed, 0.75)

        # 3. Overall wait never exceeds caller budget even when budget < STUN_MULTI_TAIL.
        tight_gatherer, _ = self._make_gatherer(["192.168.1.10", "172.25.0.1"])
        started = time.monotonic()
        with patch("engine.ice.server_reflexive_candidate", side_effect=fake_with_dead):
            await addresses(tight_gatherer, ("s1",), budget=0.14)
        self.assertLess(time.monotonic() - started, 0.30)

    async def test_stun_ignores_invalid_and_relay_candidates(self):
        gatherer, conn = self._make_gatherer(["192.168.1.10"])
        responses = {
            "unspec": NS(host="0.0.0.0", port=50001, type="srflx"),
            "loop": NS(host="127.0.0.1", port=50002, type="srflx"),
            "mcast": NS(host="224.0.0.1", port=50003, type="srflx"),
            "relay": NS(host="9.8.7.6", port=50004, type="relay"),
            "badport": NS(host="9.8.7.6", port=0, type="srflx"),
            "good": NS(host="1.2.3.4", port=51001, type="srflx"),
        }

        async def fake_stun(proto, addr):
            name = addr[0]
            if name == "err":
                raise OSError("network unreachable")
            if name == "good":
                await asyncio.sleep(0.08)
            return responses[name], addr

        with patch("engine.ice.server_reflexive_candidate", side_effect=fake_stun):
            await addresses(gatherer, ("unspec", "loop", "mcast", "relay", "badport", "err", "good"), budget=0.6)

        srflx = [(c.host, c.port) for c in conn._local_candidates if c.type != "host"]
        self.assertEqual(srflx, [("1.2.3.4", 51001)])


class HandshakeDiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    def _make_session(self, device, *, paired):
        notes = []
        host = NS(
            note=lambda event, reason=None, **extra: notes.append((event, reason, extra)),
            reserve=None,
            servers=(),
        )
        conn = Connection(host, paired)
        dtls = _FakeDtls("new")
        pc = NS(
            connectionState="new",
            iceConnectionState="new",
            sctp=NS(transport=dtls),
            remoteDescription=None,
        )
        session = NS(
            host=host,
            device=device,
            peer_id="peer-secret-999",
            page="page-secret-777",
            key=b"k" * 32,
            connection=conn,
            pc=pc,
            created=time.monotonic(),
            joined=None,
            activity=time.monotonic(),
            authenticated=False,
            answer_digest=None,
            prime_login=Mock(return_value=None),
            run=Mock(),
            terminal=Mock(),
        )
        session.ice_update = types.MethodType(Session.ice_update, session)
        return session, notes, conn, pc, dtls

    async def test_negotiate_records_per_flow_counts_once_without_leaking_pii(self):
        session, notes, conn, _, _ = self._make_session("d-secretdevice123456", paired=True)
        offer_sdp = _make_sdp(
            [
                _cand("192.168.88.99", 54321, "host", foundation="1"),
                _cand("fe80::2", 54322, "host", foundation="2"),
                _cand("1.2.3.4", 54323, "srflx", foundation="3"),
                _cand("2408:8207:abcd::9", 54324, "host", foundation="4"),
                _cand("5.6.7.8", 54325, "relay", foundation="5"),
            ],
            ufrag="SECRETUFRAG999",
            pwd="SECRETPWD9991234567890",
            fingerprint="AA:BB:CC:DD:EE:FF",
        )
        answer_sdp = _make_sdp(
            [
                _cand("10.20.30.40", 61111, "host", foundation="a"),
                _cand("9.8.7.6", 62222, "srflx", foundation="b"),
                _cand("2606:4700:cafe::1", 63333, "host", foundation="c"),
            ],
            ufrag="HOSTUFRAG888",
            pwd="HOSTPWD8881234567890",
            fingerprint="10:20:30:40:50:60",
            duplicate_across_sections=True,
        )

        with patch("engine.session.answer", AsyncMock(return_value=answer_sdp)):
            returned = await Session.negotiate(session, offer_sdp)

        self.assertEqual(returned, answer_sdp)
        # Re-invoking must not emit a duplicate candidate count note for the same flow.
        record_negotiation(session, offer_sdp, answer_sdp, paired=True)

        cand_notes = [entry for entry in notes if entry[0] == "ice-candidates"]
        self.assertEqual(len(cand_notes), 1)
        _, reason, extra = cand_notes[0]
        self.assertIsNone(reason)
        self.assertEqual(extra["flow"], conn.flow)
        self.assertTrue(extra["paired"])
        self.assertEqual(
            extra["remote"],
            dict(total=4, host=3, srflx=1, prflx=0, publicV4=1, publicV6=1, localV4=1, localV6=1),
        )
        # Bundled candidates repeated across 3 m= sections must be deduplicated in local counts.
        self.assertEqual(
            extra["local"],
            dict(total=3, host=2, srflx=1, prflx=0, publicV4=1, publicV6=1, localV4=1, localV6=0),
        )

        serialized = json.dumps(notes, ensure_ascii=False)
        for forbidden in (
            "192.168.88.99",
            "fe80::2",
            "1.2.3.4",
            "2408:8207",
            "5.6.7.8",
            "10.20.30.40",
            "9.8.7.6",
            "2606:4700",
            "54321",
            "54322",
            "54323",
            "54324",
            "61111",
            "62222",
            "63333",
            "v=0",
            "a=candidate",
            "SECRETUFRAG999",
            "SECRETPWD999",
            "HOSTUFRAG888",
            "HOSTPWD888",
            "AA:BB:CC",
            "10:20:30",
            "d-secretdevice123456",
            "peer-secret-999",
            "page-secret-777",
        ):
            self.assertNotIn(forbidden, serialized)

    async def test_unpaired_negotiate_counts_reflect_strict_filter_without_leaking_handle(self):
        session, notes, conn, _, _ = self._make_session("r-unpairedsecret99", paired=False)
        offer_sdp = _make_sdp([
            _cand("192.168.1.10", 50001, "host"),
            _cand("2408:8207::1", 50002, "host"),
            _cand("1.2.3.4", 50003, "srflx"),
            _cand("5.6.7.8", 50004, "srflx"),
        ])
        answer_sdp = _make_sdp([_cand("192.168.1.20", 60001, "host")])

        with patch("engine.session.answer", AsyncMock(return_value=answer_sdp)):
            await Session.negotiate(session, offer_sdp)

        cand_notes = [entry for entry in notes if entry[0] == "ice-candidates"]
        self.assertEqual(len(cand_notes), 1)
        extra = cand_notes[0][2]
        self.assertEqual(extra["flow"], conn.flow)
        self.assertFalse(extra["paired"])
        self.assertEqual(
            extra["remote"],
            dict(total=1, host=0, srflx=1, prflx=0, publicV4=1, publicV6=0, localV4=0, localV6=0),
        )
        self.assertNotIn("r-unpairedsecret99", json.dumps(notes, ensure_ascii=False))

    async def test_ice_and_dtls_transitions_are_tracked_deduped_bounded_and_sanitized(self):
        session, notes, conn, pc, dtls = self._make_session("d-pairedacct888", paired=True)
        offer_sdp = _make_sdp([_cand("1.2.3.4", 50001, "srflx")])
        answer_sdp = _make_sdp([_cand("9.8.7.6", 60001, "srflx")])

        with patch("engine.session.answer", AsyncMock(return_value=answer_sdp)):
            await Session.negotiate(session, offer_sdp)

        # ICE transitions + duplicate trigger deduplication
        pc.iceConnectionState = "checking"
        pc.connectionState = "connecting"
        session.ice_update()
        session.ice_update()

        pc.iceConnectionState = "completed"
        session.ice_update()

        # DTLS transitions via transport statechange (even while connectionState stays "connecting")
        class _DtlsEnum(Enum):
            CONNECTING = "connecting"
            CONNECTED = 2

        dtls.state = _DtlsEnum.CONNECTING
        dtls.emit("statechange")
        dtls.emit("statechange")

        dtls.state = _DtlsEnum.CONNECTED
        dtls.emit("statechange")

        # Overall connected notification still works and does not duplicate state notes
        pc.connectionState = "connected"
        session.ice_update()
        self.assertIsNotNone(session.joined)
        self.assertEqual(conn.stage, "channel")

        ice_events = [entry for entry in notes if entry[0] == "ice-state"]
        dtls_events = [entry for entry in notes if entry[0] == "dtls-state"]
        self.assertEqual([(e[1], e[2]["prev"], e[2]["seq"]) for e in ice_events], [
            ("checking", "new", 1),
            ("completed", "checking", 2),
        ])
        self.assertEqual([(e[1], e[2]["prev"], e[2]["seq"]) for e in dtls_events], [
            ("connecting", "new", 1),
            ("connected", "connecting", 2),
        ])
        for entry in ice_events + dtls_events:
            self.assertEqual(entry[2]["flow"], conn.flow)

        # Flapping transitions are strictly bounded per layer.
        for i in range(25):
            pc.iceConnectionState = "disconnected" if i % 2 == 0 else "connected"
            dtls.state = "connecting" if i % 2 == 0 else "connected"
            session.ice_update()

        ice_events = [entry for entry in notes if entry[0] == "ice-state"]
        dtls_events = [entry for entry in notes if entry[0] == "dtls-state"]
        self.assertEqual(len(ice_events), MAX_STATE_EVENTS)
        self.assertEqual(len(dtls_events), MAX_STATE_EVENTS)

        # Non-whitelisted/hostile state strings must never be emitted or leak PII.
        clean_session, clean_notes, _, clean_pc, clean_dtls = self._make_session("d-acctleaktest", paired=True)
        clean_pc.iceConnectionState = "failed 1.2.3.4:54321 d-acctleaktest"
        clean_dtls.state = "connecting v=0 a=candidate:1 1 udp 1 9.8.7.6 62222 typ srflx"
        clean_session.ice_update()

        self.assertEqual([e for e in clean_notes if e[0] in ("ice-state", "dtls-state")], [])
        serialized = json.dumps(clean_notes, ensure_ascii=False)
        for forbidden in ("1.2.3.4", "54321", "9.8.7.6", "62222", "d-acctleaktest", "a=candidate", "v=0"):
            self.assertNotIn(forbidden, serialized)


if __name__ == "__main__":
    unittest.main()
