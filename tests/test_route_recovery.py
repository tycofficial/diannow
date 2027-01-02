"""Offline replay tests for network-only pacing recovery and moderate congestion."""
from unittest import TestCase

from engine.frames import Latest, Pressure


def _report(seq, *, ice=18, latency=24, received=5, age=95, loss=0, freeze=0, **extra):
    data = dict(seq=seq, ice=ice, latency=latency, received=received, age=age, loss=loss, freeze=freeze)
    data.update(extra)
    return data


class RouteRecovery(TestCase):
    def test_two_connections_brief_congestion_exits_low_fps_early_and_keeps_quality_cooldown(self):
        # Replay two simultaneous connections seeing ~1752/1971 ms ICE RTT,
        # ~2197/2905 ms control RTT, and fast 6-9 ms encoding.
        for ice_peak, control_peak, encode_ms in ((1752, 2197, 6.8), (1971, 2905, 8.7)):
            with self.subTest(ice=ice_peak, control=control_peak, encode_ms=encode_ms):
                p = Pressure()
                source = Latest(60)
                self.assertFalse(
                    p.update(1.0, _report(1, ice=16, latency=22, received=59, age=18), 18, encode_ms, 60, 60, 60)
                )
                self.assertTrue(
                    p.update(
                        2.0,
                        _report(2, ice=ice_peak, latency=control_peak, received=4, age=520),
                        650,
                        encode_ms,
                        60,
                        60,
                        60,
                    )
                )
                self.assertEqual(p.scale, .5)
                self.assertEqual(p.reason, "网络拥塞")
                self.assertAlmostEqual(p.drain_until, 5.5)
                self.assertAlmostEqual(p.local_until, 6.0)
                self.assertAlmostEqual(p.cooldown, 9.0)
                source.limit_until, source.drain_until = p.local_until, p.drain_until
                self.assertEqual(source.cadence(2.5), 5)

                # First fresh clean report is insufficient, even while the 3 s
                # Rate.hz() rolling window and smoothed RTCP RTT still lag.
                self.assertFalse(
                    p.update(3.0, _report(3, ice=20, latency=26, received=5, age=110), 600, encode_ms, 60, 38, 38)
                )
                self.assertAlmostEqual(p.drain_until, 5.5)
                self.assertAlmostEqual(p.local_until, 6.0)
                source.limit_until, source.drain_until = p.local_until, p.drain_until
                self.assertEqual(source.cadence(3.0), 5)

                # Second consecutive fresh clean report exits network-only 3.5/4 s
                # pacing early without lifting scale or cooldown protection.
                self.assertFalse(
                    p.update(4.0, _report(4, ice=19, latency=25, received=5, age=95), 420, encode_ms, 60, 16, 16)
                )
                self.assertLess(p.drain_until, 4.0)
                self.assertLess(p.local_until, 4.0)
                self.assertEqual(p.scale, .5)
                self.assertAlmostEqual(p.cooldown, 9.0)
                source.limit_until, source.drain_until = p.local_until, p.drain_until
                self.assertEqual(source.cadence(4.0), 60)

                # Resolution recovery still obeys the original 7 s cooldown.
                for seq, now in ((5, 5.0), (6, 6.0), (7, 7.0), (8, 8.0), (9, 8.5)):
                    self.assertFalse(
                        p.update(
                            now,
                            _report(seq, ice=18, latency=24, received=58, age=20, assembly=.08, bitrate=2.4),
                            22,
                            encode_ms,
                            60,
                            60,
                            60,
                        )
                    )
                    self.assertEqual(p.scale, .5)
                self.assertTrue(
                    p.update(
                        9.0,
                        _report(10, ice=18, latency=24, received=58, age=20, assembly=.08, bitrate=2.4),
                        22,
                        encode_ms,
                        60,
                        60,
                        60,
                    )
                )
                self.assertEqual(p.scale, 1.)

    def test_route_jump_freeze_pacing_exits_early_without_changing_scale(self):
        p = Pressure()
        self.assertFalse(p.update(1.0, _report(1, ice=12, latency=14, received=2, age=80), 13, 6.5, 60, 2, 2))
        self.assertFalse(
            p.update(2.0, _report(2, ice=5054, latency=14, received=1, age=80, freeze=1), 13, 6.5, 60, 2, 2)
        )
        self.assertEqual(p.scale, 1.)
        self.assertAlmostEqual(p.drain_until, 4.6)
        self.assertAlmostEqual(p.local_until, 5.0)
        self.assertFalse(p.update(2.6, _report(3, ice=15, latency=18, received=2, age=80), 13, 6.5, 60, 2, 2))
        self.assertAlmostEqual(p.drain_until, 4.6)
        self.assertAlmostEqual(p.local_until, 5.0)
        self.assertFalse(p.update(3.2, _report(4, ice=14, latency=17, received=2, age=80), 13, 6.5, 60, 2, 2))
        self.assertLess(p.drain_until, 3.2)
        self.assertLess(p.local_until, 3.2)
        self.assertEqual(p.scale, 1.)

    def test_stale_duplicate_or_too_fast_samples_cannot_exit_early(self):
        p = Pressure()
        p.update(1.0, _report(1, ice=15, latency=20, received=60, age=18), 16, 7.0, 60, 60, 60)
        self.assertTrue(p.update(2.0, _report(2, ice=1800, latency=2200, received=4, age=520), 600, 7.0, 60, 60, 60))
        self.assertFalse(p.update(3.0, _report(3, ice=18, latency=24, received=5, age=90), 300, 7.0, 60, 30, 30))
        self.assertAlmostEqual(p.drain_until, 5.5)
        self.assertAlmostEqual(p.local_until, 6.0)

        for now, bad_seq in ((3.3, 4), (3.6, 3), (3.7, 2), (3.8, "4"), (3.9, True)):
            self.assertFalse(
                p.update(now, _report(bad_seq, ice=18, latency=24, received=5, age=90), 20, 7.0, 60, 20, 20)
            )
            self.assertAlmostEqual(p.drain_until, 5.5)
            self.assertAlmostEqual(p.local_until, 6.0)

        # Next genuinely fresh clean report completes the pair.
        self.assertFalse(p.update(4.0, _report(4, ice=18, latency=24, received=5, age=90), 20, 7.0, 60, 20, 20))
        self.assertLess(p.drain_until, 4.0)
        self.assertLess(p.local_until, 4.0)

    def test_missing_or_invalid_fields_block_and_reset_early_exit(self):
        cases = (
            ("missing_ice", lambda r: r.pop("ice")),
            ("zero_ice", lambda r: r.__setitem__("ice", 0)),
            ("nan_ice", lambda r: r.__setitem__("ice", float("nan"))),
            ("missing_latency", lambda r: r.pop("latency")),
            ("zero_latency", lambda r: r.__setitem__("latency", 0)),
            ("missing_received", lambda r: r.pop("received")),
            ("missing_age", lambda r: r.pop("age")),
            ("missing_loss", lambda r: r.pop("loss")),
            ("bool_loss", lambda r: r.__setitem__("loss", False)),
            ("none_freeze", lambda r: r.__setitem__("freeze", None)),
            ("zero_fps", lambda r: r.__setitem__("fps", 0)),
        )
        for name, mutate in cases:
            with self.subTest(case=name):
                p = Pressure()
                p.update(1.0, _report(1, ice=16, latency=20, received=60, age=18), 18, 7.5, 60, 60, 60)
                self.assertTrue(
                    p.update(2.0, _report(2, ice=1800, latency=2200, received=4, age=520), 600, 7.5, 60, 60, 60)
                )
                p.update(2.6, _report(3, ice=18, latency=24, received=5, age=90), 25, 7.5, 60, 30, 30)
                self.assertAlmostEqual(p.drain_until, 5.5)
                self.assertAlmostEqual(p.local_until, 6.0)

                incomplete = _report(4, ice=18, latency=24, received=5, age=90)
                mutate(incomplete)
                p.update(3.2, incomplete, 25, 7.5, 60, 20, 20)
                self.assertAlmostEqual(p.drain_until, 5.5)
                self.assertAlmostEqual(p.local_until, 6.0)

                # Consecutive counter was reset, so one clean report is not enough.
                p.update(3.8, _report(5, ice=18, latency=24, received=5, age=90), 25, 7.5, 60, 15, 15)
                self.assertAlmostEqual(p.drain_until, 5.5)
                self.assertAlmostEqual(p.local_until, 6.0)

                # Second consecutive clean report exits early before 5.5/6.0 s.
                p.update(4.4, _report(6, ice=18, latency=24, received=5, age=90), 25, 7.5, 60, 10, 10)
                self.assertLess(p.drain_until, 4.4)
                self.assertLess(p.local_until, 4.4)

    def test_sustained_partial_lossy_or_flapping_congestion_keeps_pacing(self):
        sustained_cases = (
            ("both_still_elevated", dict(ice=180, latency=210, loss=0)),
            ("control_still_high", dict(ice=18, latency=300, loss=0)),
            ("ice_still_high", dict(ice=300, latency=22, loss=0)),
            ("small_loss", dict(ice=18, latency=22, loss=1)),
            ("non_movie_buffer", dict(ice=18, latency=22, loss=0, buffer=200, movie=False)),
        )
        for name, fields in sustained_cases:
            with self.subTest(case=name):
                p = Pressure()
                p.update(1.0, _report(1, ice=15, latency=20, received=60, age=18), 16, 7.0, 60, 60, 60)
                self.assertTrue(
                    p.update(2.0, _report(2, ice=1752, latency=2197, received=4, age=520), 600, 7.0, 60, 60, 60)
                )
                for seq, now in ((3, 3.0), (4, 4.0), (5, 5.0)):
                    p.update(now, _report(seq, received=5, age=90, **fields), 20, 7.0, 60, 15, 15)
                    self.assertAlmostEqual(p.drain_until, 5.5)
                    self.assertAlmostEqual(p.local_until, 6.0)

        # Flapping report between two clean reports resets consecutive count.
        p = Pressure()
        p.update(1.0, _report(1, ice=15, latency=20, received=60, age=18), 16, 7.0, 60, 60, 60)
        p.update(2.0, _report(2, ice=1752, latency=2197, received=4, age=520), 600, 7.0, 60, 60, 60)
        p.update(2.6, _report(3, ice=18, latency=24, received=5, age=90), 20, 7.0, 60, 30, 30)
        p.update(3.2, _report(4, ice=18, latency=200, received=5, age=90), 20, 7.0, 60, 20, 20)
        p.update(3.8, _report(5, ice=18, latency=24, received=5, age=90), 20, 7.0, 60, 15, 15)
        self.assertAlmostEqual(p.drain_until, 5.5)
        self.assertAlmostEqual(p.local_until, 6.0)
        p.update(4.4, _report(6, ice=18, latency=24, received=5, age=90), 20, 7.0, 60, 10, 10)
        self.assertLess(p.drain_until, 4.4)
        self.assertLess(p.local_until, 4.4)

        # A NACK burst (congested) between two clean reports also resets count.
        p2 = Pressure()
        p2.update(1.0, _report(1, ice=15, latency=20, received=60, age=18), 16, 7.0, 60, 60, 60)
        p2.update(2.0, _report(2, ice=1752, latency=2197, received=4, age=520), 600, 7.0, 60, 60, 60)
        p2.update(2.6, _report(3, ice=18, latency=24, received=5, age=90), 20, 7.0, 60, 30, 30)
        p2.congested(3.1)
        p2.update(3.4, _report(4, ice=18, latency=24, received=5, age=90), 20, 7.0, 60, 20, 20)
        self.assertAlmostEqual(p2.drain_until, 5.5)
        self.assertAlmostEqual(p2.local_until, 6.0)
        p2.update(4.0, _report(5, ice=18, latency=24, received=5, age=90), 20, 7.0, 60, 15, 15)
        self.assertLess(p2.drain_until, 4.0)
        self.assertLess(p2.local_until, 4.0)

    def test_no_progress_or_stalled_presentation_blocks_early_exit(self):
        draining_cases = (
            ("zero_received", dict(received=0, age=90, freeze=0)),
            ("below_floor_received", dict(received=.3, age=90, freeze=0)),
            ("starved_received", dict(received=1.0, age=90, freeze=0)),
            ("stale_age_draining", dict(received=5, age=750, freeze=0)),
            ("active_freeze", dict(received=5, age=90, freeze=1)),
            ("zero_display_fps", dict(received=5, age=90, freeze=0, fps=0)),
        )
        for name, fields in draining_cases:
            with self.subTest(case=name):
                p = Pressure()
                p.update(1.0, _report(1, ice=15, latency=20, received=60, age=18), 16, 7.0, 60, 60, 60)
                p.update(2.0, _report(2, ice=1752, latency=2197, received=4, age=520), 600, 7.0, 60, 60, 60)
                for seq, now in ((3, 3.0), (4, 4.0)):
                    p.update(now, _report(seq, ice=18, latency=22, loss=0, **fields), 20, 7.0, 60, 5, 5)
                    self.assertAlmostEqual(p.drain_until, 5.5)
                    self.assertAlmostEqual(p.local_until, 6.0)

        # Non-draining 15 fps pacing enforces the tighter 460 ms active age
        # limit and 15 fps expected send floor.
        for name, fields in (
            ("stale_age_active_15fps", dict(received=14, age=500, freeze=0)),
            ("low_received_active_15fps", dict(received=3, age=80, freeze=0)),
        ):
            with self.subTest(case=name):
                p = Pressure()
                p.update(1.0, _report(1, ice=15, latency=20, received=30, age=20), 16, 7.0, 60, 30, 30)
                self.assertFalse(
                    p.update(2.0, _report(2, ice=420, latency=460, received=10, age=600, freeze=1), 20, 7.0, 60, 30, 30)
                )
                self.assertAlmostEqual(p.local_until, 5.0)
                for seq, now in ((3, 3.0), (4, 3.8)):
                    p.update(now, _report(seq, ice=18, latency=22, loss=0, **fields), 20, 7.0, 60, 30, 30)
                    self.assertAlmostEqual(p.local_until, 5.0)

    def test_cpu_low_frequency_guard_not_lifted_by_route_recovery(self):
        # CPU low frequency before congestion: route recovery removes only the
        # network-only extension, preserving the CPU drain and local guards.
        p = Pressure()
        p.update(1.0, _report(1, ice=15, latency=20, received=60, age=18), 16, 7.0, 60, 60, 60)
        self.assertTrue(p.capacity(2.0, 19.0, 97.0))
        self.assertAlmostEqual(p.drain_until, 4.6)
        self.assertAlmostEqual(p.local_until, 6.0)
        self.assertTrue(p.update(2.5, _report(2, ice=1752, latency=2197, received=4, age=520), 600, 7.0, 60, 60, 60))
        self.assertAlmostEqual(p.drain_until, 6.0)
        self.assertAlmostEqual(p.local_until, 6.5)

        p.update(3.2, _report(3, ice=18, latency=22, received=5, age=90), 20, 7.0, 60, 20, 20)
        self.assertAlmostEqual(p.drain_until, 6.0)
        self.assertAlmostEqual(p.local_until, 6.5)
        p.update(3.8, _report(4, ice=18, latency=22, received=5, age=90), 20, 7.0, 60, 10, 10)
        self.assertAlmostEqual(p.drain_until, 4.6)
        self.assertAlmostEqual(p.local_until, 6.0)
        source = Latest(60)
        source.limit_until, source.drain_until = p.local_until, p.drain_until
        self.assertEqual(source.cadence(4.0), 5)
        self.assertEqual(source.cadence(5.0), 15)
        self.assertEqual(source.cadence(6.0), 60)

        # CPU low frequency arriving during congestion is also preserved.
        p2 = Pressure()
        p2.update(1.0, _report(1, ice=15, latency=20, received=60, age=18), 16, 7.0, 60, 60, 60)
        p2.update(2.0, _report(2, ice=1971, latency=2905, received=4, age=520), 600, 7.0, 60, 60, 60)
        self.assertTrue(p2.capacity(3.0, 21.0, 95.0))
        p2.update(3.6, _report(3, ice=18, latency=22, received=5, age=90), 20, 7.0, 60, 15, 15)
        p2.update(4.2, _report(4, ice=18, latency=22, received=5, age=90), 20, 7.0, 60, 10, 10)
        self.assertAlmostEqual(p2.drain_until, 5.6)
        self.assertAlmostEqual(p2.local_until, 7.0)

    def test_slow_encoding_backpressure_and_preview_guards_not_lifted(self):
        # Sustained scheduler backpressure during network congestion stays active
        # after the network-only 5 fps drain exits early.
        p = Pressure()
        p.update(1.0, _report(1, ice=15, latency=20, received=60, age=18), 16, 7.0, 60, 60, 60)
        p.update(2.0, _report(2, ice=1752, latency=2197, received=4, age=520), 600, 7.0, 60, 60, 60)
        self.assertFalse(p.backpressure(2.5))
        self.assertFalse(p.backpressure(3.5))
        self.assertAlmostEqual(p.local_until, 8.0)
        self.assertAlmostEqual(p.cooldown, 13.5)
        p.update(4.1, _report(3, ice=18, latency=22, received=5, age=90), 20, 7.5, 60, 15, 15)
        p.update(4.7, _report(4, ice=18, latency=22, received=5, age=90), 20, 7.5, 60, 10, 10)
        self.assertLess(p.drain_until, 4.7)
        self.assertAlmostEqual(p.local_until, 8.0)
        self.assertAlmostEqual(p.cooldown, 13.5)

        # Actively slow encode_ms blocks early route exit and installs host guards.
        p2 = Pressure()
        p2.update(1.0, _report(1, ice=15, latency=20, received=60, age=18), 16, 7.0, 60, 60, 60)
        p2.update(2.0, _report(2, ice=1752, latency=2197, received=4, age=520), 600, 8.0, 60, 60, 60)
        p2.update(3.0, _report(3, ice=18, latency=22, received=5, age=90), 20, 95.0, 60, 15, 15)
        p2.update(4.0, _report(4, ice=18, latency=22, received=5, age=90), 20, 95.0, 60, 10, 10)
        self.assertAlmostEqual(p2.drain_until, 5.5)
        self.assertAlmostEqual(p2.local_until, 8.5)
        self.assertAlmostEqual(p2.cooldown, 14.0)
        p2.update(4.6, _report(5, ice=18, latency=22, received=5, age=90), 20, 8.0, 60, 10, 10)
        p2.update(5.2, _report(6, ice=18, latency=22, received=5, age=90), 20, 8.0, 60, 10, 10)
        self.assertLess(p2.drain_until, 5.2)
        self.assertAlmostEqual(p2.local_until, 8.5)
        self.assertAlmostEqual(p2.cooldown, 14.0)

        # External preview throttling (Video._cover_gap writing local_until):
        # a no-op max() inside route pacing must not stick; an actual extension
        # beyond route_local_until is preserved as a host limit.
        p3 = Pressure()
        p3.update(1.0, _report(1, ice=15, latency=20, received=60, age=18), 16, 7.0, 60, 60, 60)
        p3.update(2.0, _report(2, ice=1752, latency=2197, received=4, age=520), 600, 7.0, 60, 60, 60)
        p3.local_until = max(p3.local_until, 2.85)
        p3.update(3.0, _report(3, ice=18, latency=22, received=5, age=90), 20, 7.0, 60, 20, 20)
        p3.update(4.0, _report(4, ice=18, latency=22, received=5, age=90), 20, 7.0, 60, 10, 10)
        self.assertLess(p3.drain_until, 4.0)
        self.assertLess(p3.local_until, 4.0)

        p4 = Pressure()
        p4.update(1.0, _report(1, ice=15, latency=20, received=60, age=18), 16, 7.0, 60, 60, 60)
        p4.update(2.0, _report(2, ice=1752, latency=2197, received=4, age=520), 600, 7.0, 60, 60, 60)
        p4.update(5.0, _report(3, ice=18, latency=22, received=5, age=90), 20, 7.0, 60, 10, 10)
        p4.local_until = max(p4.local_until, 6.05)
        p4.update(5.6, _report(4, ice=18, latency=22, received=5, age=90), 20, 7.0, 60, 10, 10)
        self.assertLess(p4.drain_until, 5.6)
        self.assertAlmostEqual(p4.local_until, 6.05)

    def test_repeated_probe_failure_and_quality_recovery_caps_preserved(self):
        # Repeated probe failure 17 s cooldown remains intact after early low-fps exit.
        p = Pressure()
        p.update(1.0, _report(1, ice=15, latency=20, received=60, age=18), 16, 7.0, 60, 60, 60)
        p.congested(2.0)
        for seq, now in ((2, 3.0), (3, 4.0), (4, 5.0), (5, 6.0)):
            self.assertFalse(p.update(now, _report(seq, ice=15, latency=20, received=60, age=18), 16, 7.0, 60, 60, 60))
        self.assertTrue(p.update(7.0, _report(6, ice=15, latency=20, received=60, age=18), 16, 7.0, 60, 60, 60))
        self.assertEqual(p.scale, .65)
        self.assertTrue(p.update(9.0, _report(7, ice=1800, latency=2200, received=4, age=520), 600, 7.0, 60, 60, 60))
        self.assertAlmostEqual(p.cooldown, 26.0)
        p.update(10.0, _report(8, ice=18, latency=22, received=5, age=90), 20, 7.0, 60, 20, 20)
        p.update(11.0, _report(9, ice=18, latency=22, received=5, age=90), 20, 7.0, 60, 10, 10)
        self.assertLess(p.drain_until, 11.0)
        self.assertLess(p.local_until, 11.0)
        for seq, now in enumerate(range(12, 26), start=10):
            self.assertFalse(
                p.update(
                    float(now),
                    _report(seq, ice=18, latency=22, received=60, age=18, assembly=.05, bitrate=2.5),
                    18,
                    7.0,
                    60,
                    60,
                    60,
                )
            )
            self.assertEqual(p.scale, .5)
        self.assertTrue(
            p.update(
                26.0,
                _report(24, ice=18, latency=22, received=60, age=18, assembly=.05, bitrate=2.5),
                18,
                7.0,
                60,
                60,
                60,
            )
        )
        self.assertEqual(p.scale, 1.)

        # UHD gradual scale ramp is preserved after early low-fps exit.
        p_uhd = Pressure()
        uhd = 3840 * 2160
        p_uhd.update(1.0, _report(1, ice=15, latency=20, received=60, age=18), 16, 7.0, 60, 60, 60, uhd)
        p_uhd.update(2.0, _report(2, ice=1752, latency=2197, received=4, age=520), 600, 7.0, 60, 60, 60, uhd)
        p_uhd.update(3.0, _report(3, ice=18, latency=22, received=5, age=90), 20, 7.0, 60, 5, 5, uhd)
        p_uhd.update(4.0, _report(4, ice=18, latency=22, received=5, age=90), 20, 7.0, 60, 5, 5, uhd)
        self.assertLess(p_uhd.drain_until, 4.0)
        self.assertLess(p_uhd.local_until, 4.0)
        for seq, now in ((5, 5.0), (6, 6.0), (7, 7.0), (8, 8.0)):
            self.assertFalse(
                p_uhd.update(
                    now,
                    _report(seq, ice=18, latency=22, received=58, age=18, assembly=.06, bitrate=2.5),
                    18,
                    7.0,
                    60,
                    60,
                    60,
                    uhd,
                )
            )
        self.assertTrue(
            p_uhd.update(
                9.0,
                _report(9, ice=18, latency=22, received=58, age=18, assembly=.06, bitrate=2.5),
                18,
                7.0,
                60,
                60,
                60,
                uhd,
            )
        )
        self.assertEqual(p_uhd.scale, .65)

        # High assembly load still caps quality recovery after early low-fps exit.
        p_asm = Pressure()
        p_asm.update(1.0, _report(1, ice=15, latency=20, received=60, age=18), 16, 7.0, 60, 60, 60)
        p_asm.update(2.0, _report(2, ice=1752, latency=2197, received=4, age=520), 600, 7.0, 60, 60, 60)
        p_asm.update(3.0, _report(3, ice=18, latency=22, received=5, age=90), 20, 7.0, 60, 5, 5)
        p_asm.update(4.0, _report(4, ice=18, latency=22, received=5, age=90), 20, 7.0, 60, 5, 5)
        self.assertLess(p_asm.drain_until, 4.0)
        self.assertLess(p_asm.local_until, 4.0)
        for seq, now in enumerate(range(5, 13), start=5):
            self.assertFalse(
                p_asm.update(
                    float(now),
                    _report(seq, ice=18, latency=22, received=58, age=18, assembly=.45, bitrate=2.5),
                    18,
                    7.0,
                    60,
                    60,
                    60,
                )
            )
        self.assertEqual(p_asm.scale, .5)

    def test_moderate_congestion_early_pacing_requires_dual_rise_and_stall_without_codec_rebuild(self):
        # Dual-channel moderate rise without stall evidence does not pace early.
        p = Pressure()
        p.update(1.0, _report(1, ice=15, latency=20, received=30, age=20), 16, 7.0, 60, 30, 30)
        self.assertFalse(p.update(2.0, _report(2, ice=420, latency=460, received=28, age=35, freeze=0), 20, 7.0, 60, 30, 30))
        self.assertEqual(p.scale, 1.)
        self.assertLess(p.local_until, 0)
        self.assertLess(p.drain_until, 0)

        # Single-channel moderate rise with stall evidence does not pace early.
        for ice, control in ((420, 22), (18, 460)):
            with self.subTest(single_channel=(ice, control)):
                p_one = Pressure()
                p_one.update(1.0, _report(1, ice=15, latency=20, received=30, age=20), 16, 7.0, 60, 30, 30)
                self.assertFalse(
                    p_one.update(
                        2.0, _report(2, ice=ice, latency=control, received=0, age=1600, freeze=1), 20, 7.0, 60, 30, 30
                    )
                )
                self.assertEqual(p_one.scale, 1.)
                self.assertLess(p_one.local_until, 0)
                self.assertLess(p_one.drain_until, 0)

        # Dual-channel moderate rise with stall evidence paces to 15 fps early
        # without changing scale (no encoder rebuild), and exits early on recovery.
        stall_variants = (
            ("freeze", dict(freeze=1, age=120, received=18)),
            ("high_age", dict(freeze=0, age=650, received=18)),
            ("zero_received", dict(freeze=0, age=200, received=0)),
        )
        for name, stall_fields in stall_variants:
            with self.subTest(stall=name):
                p_mod = Pressure()
                p_mod.update(1.0, _report(1, ice=15, latency=20, received=30, age=20), 16, 7.0, 60, 30, 30)
                self.assertFalse(
                    p_mod.update(2.0, _report(2, ice=420, latency=460, **stall_fields), 20, 7.0, 60, 30, 30)
                )
                self.assertEqual(p_mod.scale, 1.)
                self.assertEqual(p_mod.reason, "原始画质")
                self.assertAlmostEqual(p_mod.local_until, 5.0)
                self.assertLess(p_mod.drain_until, 0)

                self.assertFalse(p_mod.update(3.0, _report(3, ice=18, latency=22, received=14, age=60), 20, 7.0, 60, 15, 15))
                self.assertAlmostEqual(p_mod.local_until, 5.0)
                self.assertFalse(p_mod.update(4.0, _report(4, ice=18, latency=22, received=15, age=55), 20, 7.0, 60, 15, 15))
                self.assertLess(p_mod.local_until, 4.0)
                self.assertEqual(p_mod.scale, 1.)

        # Sustained moderate congestion still escalates on the second queued report.
        p_esc = Pressure()
        p_esc.update(1.0, _report(1, ice=15, latency=20, received=30, age=20), 16, 7.0, 60, 30, 30)
        self.assertFalse(
            p_esc.update(2.0, _report(2, ice=420, latency=460, freeze=1, age=120, received=15), 20, 7.0, 60, 30, 30)
        )
        self.assertEqual(p_esc.scale, 1.)
        self.assertAlmostEqual(p_esc.local_until, 5.0)
        self.assertTrue(
            p_esc.update(3.0, _report(3, ice=430, latency=470, freeze=0, age=120, received=12), 20, 7.0, 60, 15, 15)
        )
        self.assertEqual(p_esc.scale, .5)
        self.assertEqual(p_esc.reason, "网络拥塞")
        self.assertAlmostEqual(p_esc.local_until, 7.0)
        self.assertAlmostEqual(p_esc.cooldown, 10.0)

        # Stable high-latency path with stall does not trigger early pacing.
        p_high = Pressure()
        for seq, now in ((1, 1.0), (2, 2.0)):
            self.assertFalse(
                p_high.update(now, _report(seq, ice=420, latency=460, freeze=1, age=1600, received=0), 420, 7.0, 60, 30, 30)
            )
            self.assertEqual(p_high.scale, 1.)
            self.assertLess(p_high.local_until, 0)
            self.assertLess(p_high.drain_until, 0)
