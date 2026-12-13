"""Offline verification for camera light cadence diagnostics, overload fast path, and recovery."""
import asyncio
from pathlib import Path
import sys
import types

import numpy as np

PAIRED_WIFI_DIR = Path(__file__).resolve().parent / 'paired-wifi'
if str(PAIRED_WIFI_DIR) not in sys.path:
    sys.path.insert(0, str(PAIRED_WIFI_DIR))

from camera_device import (  # noqa: E402
    CadenceReporter,
    EnhanceCadenceGuard,
    FAST_HOLD_INITIAL,
    FAST_HOLD_MAX,
    FastBrightnessEnhancer,
)


class FakeClock:
    def __init__(self, start=100.0):
        self.now = float(start)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += float(seconds)


def _assert_purely_numeric(mapping):
    assert isinstance(mapping, dict) and mapping
    for key, value in mapping.items():
        assert isinstance(value, (int, float)) and not isinstance(value, bool), (
            f'Non-numeric diagnostic field {key}={value!r}'
        )


def test_transient_spike_does_not_trigger_fast_path():
    clock = FakeClock()
    guard = EnhanceCadenceGuard(FastBrightnessEnhancer(), clock=clock)
    frame = np.full((720, 1280, 3), 40, dtype=np.uint8)
    full_calls = 0

    def slow_then_fast(pixels, _now):
        nonlocal full_calls
        full_calls += 1
        clock.advance(0.036 if full_calls <= 3 else 0.008)
        return pixels

    for _ in range(4):
        out, _ms, used_fast, transitioned = guard.process(frame, clock(), 'auto', 30, slow_then_fast)
        assert out.shape == frame.shape and out.dtype == np.uint8
        assert not used_fast
        assert not transitioned
        assert not guard.fast_active
        clock.advance(0.033)

    assert full_calls == 4
    assert guard.fast_entries == 0


def test_overload_fast_path_backoff_and_recovery():
    clock = FakeClock()
    guard = EnhanceCadenceGuard(FastBrightnessEnhancer(), clock=clock)
    full_calls = 0
    full_cost_s = 0.042  # 42 ms > 25 ms budget at 30 fps

    def fake_full(pixels, _now):
        nonlocal full_calls
        full_calls += 1
        clock.advance(full_cost_s)
        return pixels

    dark_a = np.full((720, 1280, 3), 36, dtype=np.uint8)
    dark_b = np.full((720, 1280, 3), 52, dtype=np.uint8)

    # 4 consecutive over-budget frames trigger fast path on the 4th frame.
    transitioned = False
    for idx in range(4):
        out, ms, used_fast, transitioned = guard.process(dark_a, clock(), 'night', 30, fake_full)
        assert out.shape == (720, 1280, 3)
        assert not used_fast
        assert ms >= 40.0
        if idx < 3:
            assert not transitioned and not guard.fast_active
        clock.advance(0.033)

    assert transitioned and guard.fast_active
    assert guard.fast_entries == 1
    assert full_calls == 4

    # During the bounded hold window, fast path runs at full resolution,
    # preserves brightness enhancement, does not duplicate frames, and skips full_enhance.
    fast_outputs = []
    for idx in range(10):
        src = dark_a if idx % 2 == 0 else dark_b
        out, _ms, used_fast, transitioned = guard.process(src, clock(), 'night', 30, fake_full)
        assert used_fast and not transitioned
        assert out.shape == src.shape and out.dtype == np.uint8
        assert float(out.mean()) > float(src.mean()) + 30.0
        fast_outputs.append(out)
        clock.advance(0.033)

    assert full_calls == 4
    assert not np.array_equal(fast_outputs[0], fast_outputs[1])

    # Probe 1 after initial hold (4.0s): still slow -> hold doubles to 8.0s.
    clock.advance(FAST_HOLD_INITIAL)
    out, _ms, used_fast, transitioned = guard.process(dark_a, clock(), 'night', 30, fake_full)
    assert not used_fast and not transitioned and guard.fast_active
    assert guard.probes == 1 and full_calls == 5
    assert guard.hold_seconds == FAST_HOLD_INITIAL * 2.0

    # Probe 2 after 8.0s: still slow -> hold doubles to 16.0s (FAST_HOLD_MAX).
    clock.advance(guard.hold_seconds + 0.01)
    guard.process(dark_a, clock(), 'night', 30, fake_full)
    assert guard.fast_active and guard.probes == 2
    assert guard.hold_seconds == FAST_HOLD_MAX

    # Probe 3 after 16.0s: still slow -> hold remains bounded at FAST_HOLD_MAX.
    clock.advance(guard.hold_seconds + 0.01)
    guard.process(dark_a, clock(), 'night', 30, fake_full)
    assert guard.fast_active and guard.probes == 3
    assert guard.hold_seconds == FAST_HOLD_MAX

    # Enhancement load subsides; next probe recovers cleanly to full path.
    full_cost_s = 0.010  # 10 ms <= 21.25 ms recover budget
    clock.advance(guard.hold_seconds + 0.01)
    out, ms, used_fast, transitioned = guard.process(dark_a, clock(), 'night', 30, fake_full)
    assert not used_fast and transitioned and not guard.fast_active
    assert ms <= 12.0
    assert guard.recoveries == 1 and guard.probes == 4

    # Sustained healthy frames reset the backoff duration to FAST_HOLD_INITIAL.
    for _ in range(5):
        clock.advance(0.033)
        _out, _ms, used_fast, transitioned = guard.process(dark_a, clock(), 'night', 30, fake_full)
        assert not used_fast and not transitioned and not guard.fast_active
    assert guard.hold_seconds == FAST_HOLD_INITIAL


def test_raw_off_mode_and_mode_switching():
    clock = FakeClock()
    guard = EnhanceCadenceGuard(FastBrightnessEnhancer(), clock=clock)
    dark = np.full((720, 1280, 3), 30, dtype=np.uint8)
    cost_s = 0.045

    def fake_full(pixels, _now):
        clock.advance(cost_s)
        return pixels

    # Enter fast path in night mode.
    for _ in range(4):
        guard.process(dark, clock(), 'night', 30, fake_full)
        clock.advance(0.033)
    assert guard.fast_active

    # Switching to 'off' (raw mode) exits fast path and preserves unmodified pixels.
    out, _ms, used_fast, transitioned = guard.process(dark, clock(), 'off', 30, fake_full)
    assert not guard.fast_active and not used_fast and transitioned
    assert np.array_equal(out, dark)

    # Raw mode never activates fast path even if slow.
    for _ in range(6):
        out, _ms, used_fast, transitioned = guard.process(dark, clock(), 'off', 30, fake_full)
        assert not guard.fast_active and not used_fast and not transitioned
        assert np.array_equal(out, dark)
        clock.advance(0.033)

    # Re-enter fast path in night mode, then switch to auto when auto is fast -> immediate recovery.
    for _ in range(4):
        guard.process(dark, clock(), 'night', 30, fake_full)
        clock.advance(0.033)
    assert guard.fast_active

    cost_s = 0.008
    out, _ms, used_fast, transitioned = guard.process(dark, clock(), 'auto', 30, fake_full)
    assert not guard.fast_active and not used_fast and transitioned


def test_low_frequency_numeric_cadence_diagnostics():
    reporter = CadenceReporter(interval=5.0)
    emitted = []
    for idx in range(151):
        now = 10.0 + idx / 30.0
        report = reporter.record(
            now=now,
            read_ms=2.5 if idx % 10 else 6.0,
            enhance_ms=9.0 if idx % 15 else 14.0,
            used_fast=False,
            fast_active=False,
            mode='auto',
            fps=30,
            budget_ms=25.0,
            force=False,
        )
        if report is not None:
            emitted.append(report)

    assert len(emitted) == 1
    stats = emitted[0]
    _assert_purely_numeric(stats)
    expected_keys = {
        'frames', 'windowMs', 'captureFps', 'targetFps',
        'readAvgMs', 'readMaxMs', 'enhanceAvgMs', 'enhanceMaxMs',
        'budgetMs', 'fastFrames', 'fastActive', 'modeCode',
    }
    assert expected_keys.issubset(stats.keys())
    assert 29.0 <= stats['captureFps'] <= 31.0
    assert stats['targetFps'] == 30
    assert stats['readMaxMs'] == 6.0
    assert stats['enhanceMaxMs'] == 14.0
    assert stats['fastFrames'] == 0
    assert stats['fastActive'] == 0
    assert stats['modeCode'] == 1


def _import_camera_source():
    try:
        from camera_share import CameraSource
        return CameraSource
    except ModuleNotFoundError:
        # Offline fallback if av/aiortc are absent in the test interpreter.
        if 'av' not in sys.modules:
            sys.modules['av'] = types.ModuleType('av')
        if 'aiortc' not in sys.modules:
            aiortc_mod = types.ModuleType('aiortc')
            aiortc_mod.MediaStreamTrack = type('MediaStreamTrack', (), {})
            sys.modules['aiortc'] = aiortc_mod
        if 'aiortc.mediastreams' not in sys.modules:
            ms_mod = types.ModuleType('aiortc.mediastreams')
            ms_mod.MediaStreamError = type('MediaStreamError', (Exception,), {})
            sys.modules['aiortc.mediastreams'] = ms_mod
        from camera_share import CameraSource
        return CameraSource


def test_camera_source_light_diagnostics_and_no_auto_light():
    CameraSource = _import_camera_source()
    events = []

    def diag(kind, phase=None, **fields):
        events.append((kind, phase, fields))

    class FakeLight:
        def __init__(self, fail=False):
            self.fail = fail
            self.starts = 0
            self.stops = 0
            self.cb = None

        def start(self, status):
            self.starts += 1
            self.cb = status
            if self.fail:
                raise OSError('light failed')
            status('on')

        def stop(self):
            self.stops += 1

    class FakeTrack:
        def __init__(self):
            self.enabled = True
            self.announced = True
            self.frame = None
            self.request_keyframe = None

        def publish(self, pixels, fps, stamp):
            self.frame = (pixels, fps, stamp)

        def notify_starting(self, detail):
            pass

        def failed(self):
            self.enabled = False

    async def scenario():
        light = FakeLight()
        track = FakeTrack()
        cadence_gate = asyncio.Event()
        stop_gate = asyncio.Event()

        async def fake_reader(backend, limit, finished, publish, on_event):
            frame = np.zeros((4, 4, 4), dtype=np.uint8)
            publish(frame, 30, 1.0)
            on_event('cadence', frames=150, windowMs=5000, captureFps=30.0, targetFps=30,
                     readAvgMs=2.0, readMaxMs=4.0, enhanceAvgMs=8.0, enhanceMaxMs=12.0,
                     budgetMs=25.0, fastFrames=0, fastActive=0, modeCode=1)
            await cadence_gate.wait()
            on_event('cadence', frames=150, windowMs=5000, captureFps=30.0, targetFps=30,
                     readAvgMs=2.0, readMaxMs=4.0, enhanceAvgMs=1.2, enhanceMaxMs=2.0,
                     budgetMs=25.0, fastFrames=140, fastActive=1, modeCode=2)
            await stop_gate.wait()
            return 'closed'

        source = CameraSource(reader=fake_reader, diag=diag, light=light)
        source.subscribe(track)
        await asyncio.sleep(0.02)

        # Must never auto-enable light.
        assert light.starts == 0

        light_states = []
        source.set_light(track, True, lambda state, detail=None: light_states.append((state, detail)))
        assert light.starts == 1
        assert light_states[-1][0] == 'on'

        cadence_gate.set()
        await asyncio.sleep(0.02)

        source.set_light(track, False, lambda state, detail=None: light_states.append((state, detail)))
        assert light.stops == 1
        assert light_states[-1][0] == 'off'

        stop_gate.set()
        source.unsubscribe(track)
        await asyncio.sleep(0.02)

        light_events = [fields for _kind, phase, fields in events if phase == 'light']
        cadence_events = [fields for _kind, phase, fields in events if phase == 'cadence']
        assert light_events == [{'on': 1, 'ok': 1}, {'on': 0, 'ok': 1}]
        assert len(cadence_events) == 2
        assert cadence_events[0]['lightOn'] == 0
        assert cadence_events[1]['lightOn'] == 1
        for record in light_events + cadence_events:
            _assert_purely_numeric(record)

        # Failure path reports purely numeric error code without leaking detail text.
        events.clear()
        bad_light = FakeLight(fail=True)
        source_err = CameraSource(reader=fake_reader, diag=diag, light=bad_light)
        source_err.tracks.add(track)
        err_states = []
        source_err.set_light(track, True, lambda state, detail=None: err_states.append((state, detail)))
        assert err_states[-1][0] == 'error'
        err_events = [fields for _kind, phase, fields in events if phase == 'light']
        assert err_events == [{'on': 0, 'ok': 0}]
        _assert_purely_numeric(err_events[0])

    asyncio.run(scenario())


def main():
    test_transient_spike_does_not_trigger_fast_path()
    test_overload_fast_path_backoff_and_recovery()
    test_raw_off_mode_and_mode_switching()
    test_low_frequency_numeric_cadence_diagnostics()
    test_camera_source_light_diagnostics_and_no_auto_light()
    print('verify-light-cadence: ok')


if __name__ == '__main__':
    main()
