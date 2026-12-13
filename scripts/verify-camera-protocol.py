"""Offline synthetic protocol verification for scripts/paired-wifi/camera_device.py.

Never opens real camera hardware or reads real logs. Uses a temporary
sitecustomize stub on PYTHONPATH to inject synthetic cv2/camera_lens/
camera_low_light modules into the real worker subprocess.
"""
import asyncio
import importlib.util
import json
import mmap
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import textwrap

ROOT = Path(__file__).resolve().parent.parent
CAMERA_DEVICE_PATH = ROOT / 'scripts' / 'paired-wifi' / 'camera_device.py'


def load_camera_device_module():
    spec = importlib.util.spec_from_file_location('camera_device_under_test', CAMERA_DEVICE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SITECUSTOMIZE_SOURCE = textwrap.dedent("""
    from contextlib import contextmanager
    import os
    import sys
    import time
    import types
    import numpy as np

    class _FakeCV2Error(Exception):
        pass

    class _FakeVideoCapture:
        def __init__(self, index, api):
            self.index = index
            self.api = api
            self.scenario = os.environ.get('DIANNOW_TEST_SCENARIO', 'stream')
            self.opened = self.scenario != 'open_error'
            self.released = False
            self.frame_count = 0

        def isOpened(self):
            return self.opened

        def get(self, prop):
            if prop == 3:  # CAP_PROP_FRAME_WIDTH
                return 1280.0
            if prop == 4:  # CAP_PROP_FRAME_HEIGHT
                return 720.0
            if prop == 5:  # CAP_PROP_FPS
                return 30.0
            if prop == 6:  # CAP_PROP_FOURCC
                return 0.0
            return 0.0

        def set(self, prop, value):
            return True

        def read(self):
            if not self.opened or self.released:
                return False, None
            self.frame_count += 1
            if self.scenario == 'stream_error' and self.frame_count >= 2:
                raise OSError('synthetic_stream_error')
            val = (20 + self.frame_count * 7) % 200
            frame = np.full((720, 1280, 3), val, dtype=np.uint8)
            frame[0, 0, 0] = self.frame_count % 255
            return True, frame

        def release(self):
            self.released = True

    cv2_mod = types.ModuleType('cv2')
    cv2_mod.CAP_DSHOW = 700
    cv2_mod.CAP_MSMF = 1400
    cv2_mod.CAP_PROP_FRAME_WIDTH = 3
    cv2_mod.CAP_PROP_FRAME_HEIGHT = 4
    cv2_mod.CAP_PROP_FPS = 5
    cv2_mod.CAP_PROP_FOURCC = 6
    cv2_mod.BORDER_REPLICATE = 1
    cv2_mod.COLOR_BGR2BGRA = 0
    cv2_mod.error = _FakeCV2Error
    cv2_mod.VideoCapture = _FakeVideoCapture
    cv2_mod.setNumThreads = lambda n: None
    cv2_mod.VideoWriter_fourcc = lambda *chars: 1196444237

    def _lut(src, lut):
        out = lut[src]
        if out.ndim == 3 and out.size:
            out[0, 0, 0] = src[0, 0, 0]
        elif out.ndim == 2 and out.size:
            out[0, 0] = src[0, 0]
        return out

    def _copy_make_border(src, top, bottom, left, right, border_type):
        return np.pad(src, ((top, bottom), (left, right), (0, 0)), mode='edge')

    def _cvt_color(src, code, dst=None):
        h, w = src.shape[:2]
        out = dst if dst is not None else np.empty((h, w, 4), dtype=np.uint8)
        out[..., :3] = src
        out[..., 3] = 255
        return out

    cv2_mod.LUT = _lut
    cv2_mod.copyMakeBorder = _copy_make_border
    cv2_mod.cvtColor = _cvt_color

    lens_mod = types.ModuleType('camera_lens')

    @contextmanager
    def _widest_lens(camera):
        yield camera

    lens_mod.widest_lens = _widest_lens

    low_light_mod = types.ModuleType('camera_low_light')

    class _FakeLowLight:
        def __init__(self, camera):
            self.camera = camera
            self.mode = 'auto'
            self.calls = 0
            self.slow_frames = int(os.environ.get('DIANNOW_TEST_SLOW_FRAMES', '0'))
            self.slow_ms = float(os.environ.get('DIANNOW_TEST_SLOW_MS', '0'))

        def set_mode(self, mode):
            self.mode = mode

        def enhance(self, pixels, now):
            if self.mode != 'off':
                self.calls += 1
                if self.calls <= self.slow_frames and self.slow_ms > 0:
                    time.sleep(self.slow_ms / 1000.0)
            return pixels

        def restore(self):
            pass

    low_light_mod.LowLight = _FakeLowLight

    sys.modules['cv2'] = cv2_mod
    sys.modules['camera_lens'] = lens_mod
    sys.modules['camera_low_light'] = low_light_mod
""").lstrip()


def make_stub_env(stub_dir, scenario='stream', slow_frames=0, slow_ms=0):
    env = os.environ.copy()
    existing = env.get('PYTHONPATH', '')
    env['PYTHONPATH'] = f"{stub_dir}{os.pathsep}{existing}" if existing else str(stub_dir)
    env['DIANNOW_TEST_SCENARIO'] = scenario
    env['DIANNOW_TEST_SLOW_FRAMES'] = str(slow_frames)
    env['DIANNOW_TEST_SLOW_MS'] = str(slow_ms)
    return env


def test_arg_parsing_and_command_builder(camera_device):
    assert camera_device.parse_worker_args(['dshow']) == ('dshow', False)
    assert camera_device.parse_worker_args(['msmf']) == ('msmf', False)
    assert camera_device.parse_worker_args(['dshow', camera_device.PROTOCOL_DIAGNOSTICS_ARG]) == ('dshow', True)
    assert camera_device.parse_worker_args(['msmf', camera_device.PROTOCOL_DIAGNOSTICS_ARG]) == ('msmf', True)
    assert camera_device.parse_worker_args([]) == (None, False)
    assert camera_device.parse_worker_args(['invalid']) == (None, False)
    assert camera_device.parse_worker_args(['dshow', '--unknown']) == (None, False)
    assert camera_device.parse_worker_args(
        ['dshow', camera_device.PROTOCOL_DIAGNOSTICS_ARG, '--extra']
    ) == (None, False)

    legacy_cmd = camera_device.build_worker_command('dshow', diagnostics=False)
    diag_cmd = camera_device.build_worker_command('dshow', diagnostics=True)
    assert legacy_cmd[-1] == 'dshow'
    assert camera_device.PROTOCOL_DIAGNOSTICS_ARG not in legacy_cmd
    assert diag_cmd[-2:] == ['dshow', camera_device.PROTOCOL_DIAGNOSTICS_ARG]


async def run_legacy_v86_host(camera_device, stub_dir, scenario='stream', target_frames=6):
    """Simulate the exact v86 active host launching the new worker with the legacy command."""
    import numpy as np

    name = 'Local\\diannow-camera-' + secrets.token_hex(16)
    env = make_stub_env(
        stub_dir,
        scenario=scenario,
        slow_frames=4 if scenario == 'stream' else 0,
        slow_ms=32 if scenario == 'stream' else 0,
    )
    raw_messages = []
    frames = []

    with mmap.mmap(-1, camera_device.MAX_PIXELS * 4, tagname=name) as memory:
        proc = await asyncio.create_subprocess_exec(
            sys.executable, '-B', '-u', str(CAMERA_DEVICE_PATH), 'dshow',
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW,
            limit=1024,
            env=env,
        )
        try:
            proc.stdin.write((name + '\n').encode('ascii'))
            await proc.stdin.drain()
            while True:
                line = await asyncio.wait_for(proc.stdout.readline(), timeout=5.0)
                if not line:
                    return 'worker_exit', raw_messages, frames, await proc.wait()
                message = json.loads(line)
                raw_messages.append(message)
                # Strict v86 host protocol parser: ONLY accepts error or w/h/fps/at frame.
                if message.get('error') in ('open', 'first', 'stream'):
                    return message['error'], raw_messages, frames, await proc.wait()
                # Any standalone phase or cadence message will raise KeyError here.
                w, h, fps, stamp = (message[k] for k in ('w', 'h', 'fps', 'at'))
                assert 2 <= w <= 4096 and 2 <= h <= 4096 and w * h <= camera_device.MAX_PIXELS
                assert fps in (30, 60)
                assert isinstance(stamp, (int, float))
                pixels = np.ndarray((h, w, 4), dtype=np.uint8, buffer=memory).copy()
                frames.append((w, h, fps, int(pixels[0, 0, 0])))
                if len(frames) == 5:
                    # Trigger a mode switch to 'off' (would force a cadence report if enabled).
                    proc.stdin.write(b'O')
                if len(frames) >= target_frames:
                    proc.stdin.write(b'!')
                    proc.stdin.close()
                    rc = await asyncio.wait_for(proc.wait(), timeout=3.0)
                    return 'ok', raw_messages, frames, rc
                proc.stdin.write(b'+')
                await proc.stdin.drain()
        finally:
            if proc.returncode is None:
                if proc.stdin and not proc.stdin.is_closing():
                    proc.stdin.write(b'!')
                    proc.stdin.close()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
                except asyncio.TimeoutError:
                    proc.kill()
                    await proc.wait()


async def test_legacy_command_stream_and_errors(camera_device, stub_dir):
    result, messages, frames, rc = await run_legacy_v86_host(
        camera_device, stub_dir, scenario='stream', target_frames=6
    )
    assert result == 'ok', f'legacy stream failed: {result}, messages={messages}'
    assert rc == 0, f'unexpected legacy exit code: {rc}'
    assert len(frames) == 6
    assert [marker for _, _, _, marker in frames] == [1, 2, 3, 4, 5, 6]
    assert all('phase' not in m and 'cadence' not in m for m in messages), messages
    assert len(messages) == 6, f'expected only 6 frame messages, got {messages}'

    result_open, messages_open, frames_open, rc_open = await run_legacy_v86_host(
        camera_device, stub_dir, scenario='open_error', target_frames=1
    )
    assert result_open == 'open', f'expected open error, got {result_open}'
    assert rc_open == 1
    assert frames_open == []
    assert len(messages_open) == 1 and messages_open[0].get('error') == 'open'
    assert all('phase' not in m and 'cadence' not in m for m in messages_open)

    result_stream, messages_stream, frames_stream, rc_stream = await run_legacy_v86_host(
        camera_device, stub_dir, scenario='stream_error', target_frames=3
    )
    assert result_stream == 'stream', f'expected stream error, got {result_stream}'
    assert rc_stream == 1
    assert len(frames_stream) == 1
    assert len(messages_stream) == 2 and messages_stream[1].get('error') == 'stream'
    assert all('phase' not in m and 'cadence' not in m for m in messages_stream)


class _DummyModeControl:
    def __init__(self, initial='auto'):
        self.night_mode = initial
        self._writer = None

    def attach_mode_writer(self, writer):
        self._writer = writer

    def set_mode(self, mode):
        self.night_mode = mode
        if self._writer is not None:
            self._writer(mode)


async def test_new_diagnostics_via_read_stream(camera_device, stub_dir):
    old_env = {k: os.environ.get(k) for k in (
        'PYTHONPATH', 'DIANNOW_TEST_SCENARIO', 'DIANNOW_TEST_SLOW_FRAMES', 'DIANNOW_TEST_SLOW_MS'
    )}
    try:
        os.environ.update(make_stub_env(stub_dir, scenario='stream', slow_frames=4, slow_ms=32))
        loop = asyncio.get_running_loop()
        stopped = loop.create_future()
        events = []
        frames = []
        mode_control = _DummyModeControl('auto')

        def on_event(name, **fields):
            events.append((name, fields))

        def on_publish(pixels, fps, stamp):
            frames.append((pixels.shape, fps, int(pixels[0, 0, 0])))
            if len(frames) == 5:
                mode_control.set_mode('off')
            if len(frames) >= 6 and not stopped.done():
                stopped.set_result(None)

        result = await camera_device.read_stream(
            'dshow', 10.0, stopped, on_publish, on_event, mode_control=mode_control
        )
        assert result == 'closed', f'expected closed, got {result}, events={events}'
        assert len(frames) == 6
        assert [marker for _, _, marker in frames] == [1, 2, 3, 4, 5, 6]
        assert all(shape == (720, 1280, 4) and fps == 30 for shape, fps, _ in frames)

        names = [name for name, _ in events]
        phase_stages = [fields['stage'] for name, fields in events if name == 'driver_phase']
        assert phase_stages == ['open', 'read'], f'expected open/read phases, got {phase_stages}'
        assert names.index('driver_phase') < names.index('first')

        first_events = [fields for name, fields in events if name == 'first']
        assert len(first_events) == 1
        for key in camera_device.TIMING_KEYS:
            assert key in first_events[0], f'missing {key} in first event: {first_events[0]}'

        cadence_events = [fields for name, fields in events if name == 'cadence']
        assert len(cadence_events) >= 1, f'expected cadence diagnostics, got events={events}'
        assert any(c.get('fastActive') == 1 for c in cadence_events), cadence_events

        teardown_events = [fields for name, fields in events if name == 'teardown']
        assert len(teardown_events) == 1
        assert teardown_events[0]['abnormal'] is False
        assert teardown_events[0].get('exitCode') == 0

        # Error path with diagnostics enabled via read_stream
        os.environ.update(make_stub_env(stub_dir, scenario='stream_error', slow_frames=0, slow_ms=0))
        stopped_err = loop.create_future()
        err_events = []
        err_frames = []

        result_err = await camera_device.read_stream(
            'dshow',
            10.0,
            stopped_err,
            lambda pixels, fps, stamp: err_frames.append(int(pixels[0, 0, 0])),
            lambda name, **fields: err_events.append((name, fields)),
        )
        assert result_err == 'stream', f'expected stream error, got {result_err}, events={err_events}'
        assert err_frames == [1]
        assert [f['stage'] for n, f in err_events if n == 'driver_phase'] == ['open', 'read']
        assert [f['stage'] for n, f in err_events if n == 'driver_error'] == ['stream']
    finally:
        for key, value in old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


async def test_invalid_worker_arg_rejected(stub_dir):
    name = 'Local\\diannow-camera-' + secrets.token_hex(16)
    proc = await asyncio.create_subprocess_exec(
        sys.executable, '-B', '-u', str(CAMERA_DEVICE_PATH), 'dshow', '--unknown-flag',
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=subprocess.CREATE_NO_WINDOW,
        env=make_stub_env(stub_dir, scenario='stream'),
    )
    stdout, _ = await asyncio.wait_for(proc.communicate((name + '\n').encode('ascii')), timeout=5.0)
    assert proc.returncode == 2, f'expected rc=2, got {proc.returncode}'
    assert stdout == b''


async def main():
    camera_device = load_camera_device_module()
    test_arg_parsing_and_command_builder(camera_device)
    print('PASS arg_parsing_and_command_builder')

    with tempfile.TemporaryDirectory(prefix='diannow-cam-proto-') as tmp:
        stub_dir = Path(tmp)
        (stub_dir / 'sitecustomize.py').write_text(SITECUSTOMIZE_SOURCE, encoding='utf-8')

        await test_legacy_command_stream_and_errors(camera_device, stub_dir)
        print('PASS legacy_command_stream_and_errors (v86 parser: 6 frames + open_error + stream_error, 0 phase/cadence)')

        await test_new_diagnostics_via_read_stream(camera_device, stub_dir)
        print('PASS new_diagnostics_via_read_stream (driver_phase open/read + first + cadence + teardown + stream_error)')

        await test_invalid_worker_arg_rejected(stub_dir)
        print('PASS invalid_worker_arg_rejected (rc=2)')

    print('ALL CAMERA PROTOCOL CHECKS PASSED')


if __name__ == '__main__':
    raise SystemExit(asyncio.run(main()))
