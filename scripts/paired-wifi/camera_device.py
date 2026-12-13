"""A disposable Windows camera driver process. No image files or network IO."""
import asyncio
from contextlib import ExitStack, suppress
import json
import mmap
import os
from pathlib import Path
import secrets
import subprocess
import sys
import threading
import time

MAX_PIXELS = 1920 * 1200
STARTUP_LIMIT = 18.2
PREFERRED_LIMIT = 7.0
FALLBACK_LIMIT = 2.6
RECOVERY_WAIT_FROM_TEARDOWN = 36.0
RECOVERY_HINT_TTL = 45.0
RECOVERY_LIMIT = 8.0
CLEANUP_TIMEOUT = 2.0
TIMEOUT_CLEANUP = 0.8
RELEASE_GRACE = 1.8
RETRY_PAUSE = 0.2
REOPEN_COOLDOWN = 0.25
WARMUP_ATTEMPTS = 3
WARMUP_RETRY_PAUSE = 0.025
MODE_BYTES = {'auto': b'A', 'night': b'N', 'off': b'O'}
BYTE_MODES = {value: key for key, value in MODE_BYTES.items()}
MODE_CODES = {'off': 0, 'auto': 1, 'night': 2}
TIMING_KEYS = ('importMs', 'openMs', 'setupMs', 'readMs', 'enhanceMs')
ENHANCE_BUDGET_RATIO = 0.75
ENHANCE_RECOVER_RATIO = 0.85
ENHANCE_OVERLOAD_STREAK = 4
ENHANCE_HEALTHY_RESET_STREAK = 6
FAST_HOLD_INITIAL = 4.0
FAST_HOLD_MAX = 16.0
CADENCE_REPORT_INTERVAL = 5.0
PROTOCOL_DIAGNOSTICS_ARG = '--diagnostics'


def parse_worker_args(argv):
    if not argv or argv[0] not in ('dshow', 'msmf'):
        return None, False
    extras = argv[1:]
    if not extras:
        return argv[0], False
    if extras == [PROTOCOL_DIAGNOSTICS_ARG]:
        return argv[0], True
    return None, False


def build_worker_command(backend, diagnostics=True, executable=None, script_path=None):
    command = [
        executable or sys.executable,
        '-B',
        '-u',
        str(script_path or Path(__file__).resolve()),
        backend,
    ]
    if diagnostics:
        command.append(PROTOCOL_DIAGNOSTICS_ARG)
    return command


class FastBrightnessEnhancer:
    """Bounded, full-resolution LUT brightness enhancement for overload fallback."""
    def __init__(self, cv2_module=None):
        self._cv2 = cv2_module
        self._luma = None
        self._lut_key = None
        self._lut = None

    def reset(self):
        self._luma = None

    def _build_lut(self, gamma, gain):
        key = (round(gamma, 2), round(gain, 2))
        if key == self._lut_key and self._lut is not None:
            return self._lut
        import numpy as np
        x = np.arange(256, dtype=np.float32) / 255.0
        y = np.clip((x ** key[0]) * key[1], 0.0, 1.0)
        self._lut = np.rint(y * 255.0).astype(np.uint8)
        self._lut_key = key
        return self._lut

    def enhance(self, pixels, mode):
        if mode == 'off':
            return pixels
        sample = pixels[::16, ::16]
        mean_luma = float(sample.mean()) if sample.size else 128.0
        if self._luma is None:
            self._luma = mean_luma
        else:
            self._luma = self._luma * 0.75 + mean_luma * 0.25

        if mode == 'night':
            target_luma, min_gamma, max_gain = 128.0, 0.55, 1.65
        else:
            target_luma, min_gamma, max_gain = 112.0, 0.68, 1.45

        ratio = target_luma / max(self._luma, 12.0)
        if ratio <= 1.02:
            if mode == 'night':
                gamma, gain = 0.85, 1.08
            else:
                return pixels
        else:
            gamma = max(min_gamma, min(1.0, 1.0 / (ratio ** 0.45)))
            gain = min(max_gain, max(1.0, ratio ** 0.35))

        lut = self._build_lut(gamma, gain)
        if self._cv2 is not None:
            return self._cv2.LUT(pixels, lut)
        return lut[pixels]


class EnhanceCadenceGuard:
    """Bounded, recoverable fast-path guard for slow frame enhancement."""
    def __init__(
        self,
        fast_enhancer=None,
        budget_ratio=ENHANCE_BUDGET_RATIO,
        recover_ratio=ENHANCE_RECOVER_RATIO,
        overload_streak=ENHANCE_OVERLOAD_STREAK,
        healthy_reset_streak=ENHANCE_HEALTHY_RESET_STREAK,
        initial_hold=FAST_HOLD_INITIAL,
        max_hold=FAST_HOLD_MAX,
        clock=time.perf_counter,
    ):
        self.fast_enhancer = fast_enhancer or FastBrightnessEnhancer()
        self.budget_ratio = budget_ratio
        self.recover_ratio = recover_ratio
        self.overload_limit = max(1, int(overload_streak))
        self.healthy_reset_limit = max(1, int(healthy_reset_streak))
        self.initial_hold = float(initial_hold)
        self.max_hold = max(self.initial_hold, float(max_hold))
        self.clock = clock

        self.fast_active = False
        self.overload_streak = 0
        self.healthy_streak = 0
        self.hold_seconds = self.initial_hold
        self.fast_until = 0.0
        self._last_mode = None
        self.fast_entries = 0
        self.recoveries = 0
        self.probes = 0

    def budget_ms(self, fps):
        return (1000.0 / max(1, int(fps))) * self.budget_ratio

    def process(self, pixels, now, mode, fps, full_enhance):
        """Return (enhanced_pixels, enhance_ms, used_fast, transitioned)."""
        if mode != self._last_mode:
            prev_mode = self._last_mode
            self._last_mode = mode
            self.overload_streak = 0
            if mode == 'off':
                was_fast = self.fast_active
                self.fast_active = False
                self.healthy_streak = 0
                self.hold_seconds = self.initial_hold
                self.fast_until = 0.0
                self.fast_enhancer.reset()
                start = self.clock()
                out = full_enhance(pixels, now)
                elapsed_ms = (self.clock() - start) * 1000.0
                return out, elapsed_ms, False, was_fast
            if prev_mode is not None and self.fast_active:
                self.fast_until = now

        if mode == 'off':
            start = self.clock()
            out = full_enhance(pixels, now)
            elapsed_ms = (self.clock() - start) * 1000.0
            return out, elapsed_ms, False, False

        budget = self.budget_ms(fps)
        recover_budget = budget * self.recover_ratio

        if self.fast_active and now < self.fast_until:
            start = self.clock()
            out = self.fast_enhancer.enhance(pixels, mode)
            elapsed_ms = (self.clock() - start) * 1000.0
            return out, elapsed_ms, True, False

        probing = self.fast_active
        if probing:
            self.probes += 1
        start = self.clock()
        out = full_enhance(pixels, now)
        elapsed_ms = (self.clock() - start) * 1000.0

        if probing:
            if elapsed_ms <= recover_budget:
                self.fast_active = False
                self.overload_streak = 0
                self.healthy_streak = 1
                self.recoveries += 1
                self.fast_enhancer.reset()
                return out, elapsed_ms, False, True
            self.hold_seconds = min(self.max_hold, self.hold_seconds * 2.0)
            self.fast_until = now + self.hold_seconds
            return out, elapsed_ms, False, False

        if elapsed_ms > budget:
            self.overload_streak += 1
            self.healthy_streak = 0
            if self.overload_streak >= self.overload_limit:
                self.fast_active = True
                self.overload_streak = 0
                self.fast_until = now + self.hold_seconds
                self.fast_entries += 1
                return out, elapsed_ms, False, True
        else:
            self.overload_streak = 0
            self.healthy_streak += 1
            if self.healthy_streak >= self.healthy_reset_limit:
                self.hold_seconds = self.initial_hold

        return out, elapsed_ms, False, False


class CadenceReporter:
    """Low-frequency purely numeric cadence diagnostics aggregator."""
    def __init__(self, interval=CADENCE_REPORT_INTERVAL):
        self.interval = float(interval)
        self.window_start = None
        self.frames = 0
        self.fast_frames = 0
        self.read_sum_ms = 0.0
        self.read_max_ms = 0.0
        self.enhance_sum_ms = 0.0
        self.enhance_max_ms = 0.0

    def record(self, now, read_ms, enhance_ms, used_fast, fast_active, mode, fps, budget_ms, force=False):
        if self.window_start is None:
            self.window_start = now
        self.frames += 1
        if used_fast:
            self.fast_frames += 1
        self.read_sum_ms += read_ms
        if read_ms > self.read_max_ms:
            self.read_max_ms = read_ms
        self.enhance_sum_ms += enhance_ms
        if enhance_ms > self.enhance_max_ms:
            self.enhance_max_ms = enhance_ms

        elapsed = now - self.window_start
        if not force and elapsed < self.interval:
            return None
        if self.frames <= 0:
            return None

        fps_denom = elapsed if elapsed > 0.001 else (1.0 / max(1, int(fps)))
        capture_fps = min(float(fps) * 2.0, self.frames / fps_denom)
        report = {
            'frames': self.frames,
            'windowMs': round(max(0.0, elapsed) * 1000.0),
            'captureFps': round(capture_fps, 1),
            'targetFps': int(fps),
            'readAvgMs': round(self.read_sum_ms / self.frames, 1),
            'readMaxMs': round(self.read_max_ms, 1),
            'enhanceAvgMs': round(self.enhance_sum_ms / self.frames, 1),
            'enhanceMaxMs': round(self.enhance_max_ms, 1),
            'budgetMs': round(float(budget_ms), 1),
            'fastFrames': self.fast_frames,
            'fastActive': 1 if fast_active else 0,
            'modeCode': MODE_CODES.get(mode, 1),
        }
        self.window_start = now
        self.frames = 0
        self.fast_frames = 0
        self.read_sum_ms = 0.0
        self.read_max_ms = 0.0
        self.enhance_sum_ms = 0.0
        self.enhance_max_ms = 0.0
        return report


def _is_valid_frame(ok, pixels):
    if not ok or pixels is None:
        return False
    shape = getattr(pixels, 'shape', None)
    return shape is not None and len(shape) >= 2 and min(shape[:2]) >= 2


def _read_warmup_frame(camera, stopped=None):
    for attempt in range(WARMUP_ATTEMPTS):
        if stopped is not None and stopped.is_set():
            return False
        ok, pixels = camera.read()
        if _is_valid_frame(ok, pixels):
            return True
        if attempt + 1 < WARMUP_ATTEMPTS:
            if stopped is not None:
                if stopped.wait(WARMUP_RETRY_PAUSE):
                    return False
            else:
                time.sleep(WARMUP_RETRY_PAUSE)
    return False


def open_windows_camera(backend, stopped=None):
    import cv2
    api = cv2.CAP_DSHOW if backend == 'dshow' else cv2.CAP_MSMF
    camera = cv2.VideoCapture(0, api)
    try:
        if not camera.isOpened():
            raise OSError('open')
        # The integrated camera delivers 1280x720, including in low light.
        # Each DirectShow set can restart the Windows Frame Server. Never
        # cycle through unsupported modes or throw a working stream away.
        width = int(camera.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(camera.get(cv2.CAP_PROP_FRAME_HEIGHT))
        below_720p = width < 1280 or height < 720
        needs_resize = below_720p or width * height > MAX_PIXELS
        warmed_dshow = False
        if needs_resize:
            if backend == 'dshow' and below_720p:
                # Sunplus DirectShow cameras opening at 640x480 hang Windows
                # FrameServer on release if resized before reading a default
                # frame. Discard one valid default frame, then set WIDTH/HEIGHT
                # only and let DirectShow negotiate MJPG 30 fps itself.
                warmed_dshow = _read_warmup_frame(camera, stopped=stopped)
                if stopped is not None and stopped.is_set():
                    return camera, 30
            if backend == 'dshow' and not warmed_dshow:
                mjpg = cv2.VideoWriter_fourcc(*'MJPG')
                if int(camera.get(cv2.CAP_PROP_FOURCC)) != mjpg:
                    camera.set(cv2.CAP_PROP_FOURCC, mjpg)
            if width != 1280:
                camera.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
            if height != 720:
                camera.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
        fps = camera.get(cv2.CAP_PROP_FPS)
        if backend == 'dshow' and not warmed_dshow and fps > 0 and not (24 <= fps <= 35 or 55 <= fps <= 65):
            camera.set(cv2.CAP_PROP_FPS, 30)
            fps = camera.get(cv2.CAP_PROP_FPS)
        return camera, 60 if fps >= 55 else 30
    except BaseException:
        camera.release()
        raise


def run_device():
    # The host passes a random per-attempt memory name via an anonymous pipe.
    # An ad-hoc launch without a host cannot start a capture.
    started = time.perf_counter()
    name = sys.stdin.buffer.readline(100).decode('ascii').strip()
    backend, diagnostics = parse_worker_args(sys.argv[1:])
    if not name.startswith('Local\\diannow-camera-') or backend is None:
        return 2
    stopped, ack, released = threading.Event(), threading.Event(), threading.Event()
    mode_state = ['auto']

    # A blocking CRT read on stdin can also hold the Windows descriptor
    # lock while NumPy/OpenCV loads DLLs. Use the native pipe handle here.
    import ctypes
    import msvcrt
    pipe = ctypes.c_void_p(msvcrt.get_osfhandle(sys.stdin.fileno()))
    read = ctypes.WinDLL('kernel32').ReadFile
    def monitor_host():
        command, count = ctypes.c_char(), ctypes.c_ulong()
        try:
            while read(pipe,ctypes.byref(command),1,ctypes.byref(count),None) and count.value:
                if command.value == b'+':
                    ack.set()
                elif command.value in BYTE_MODES:
                    mode_state[0] = BYTE_MODES[command.value]
                else:
                    break
        finally:
            stopped.set()
            ack.set()
            # A driver stuck in read() must not hold the camera after a host crash.
            if not released.wait(RELEASE_GRACE):
                os._exit(3)
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    os.environ['OPENCV_VIDEOIO_MSMF_ENABLE_HW_TRANSFORMS'] = '0'
    import cv2
    import numpy as np
    from camera_lens import widest_lens
    from camera_low_light import LowLight
    cv2.setNumThreads(4)
    timings = {'importMs': round((time.perf_counter() - started) * 1000)}
    threading.Thread(target=monitor_host, daemon=True).start()
    phase = 'open'
    camera = None
    def emit(**fields):
        sys.stdout.buffer.write(json.dumps(fields,separators=(',',':')).encode('ascii')+b'\n')
        sys.stdout.buffer.flush()
    try:
        with mmap.mmap(-1, MAX_PIXELS*4, tagname=name) as memory:
            if stopped.is_set():
                return 0
            open_at = time.perf_counter()
            camera, fps = open_windows_camera(backend, stopped=stopped)
            timings['openMs'] = round((time.perf_counter() - open_at) * 1000)
            if stopped.is_set():
                return 0
            if diagnostics:
                emit(phase='open', **timings)
            phase = 'first'
            setup_at = time.perf_counter()
            with ExitStack() as settings:
                enhance = LowLight(settings.enter_context(widest_lens(camera)))
                settings.callback(enhance.restore)
                cadence_guard = EnhanceCadenceGuard(FastBrightnessEnhancer(cv2))
                cadence_reporter = CadenceReporter() if diagnostics else None
                timings['setupMs'] = round((time.perf_counter() - setup_at) * 1000)
                read_at = time.perf_counter()
                missing_since = None
                while not stopped.is_set():
                    frame_read_at = time.perf_counter()
                    ok, pixels = camera.read()
                    now = time.perf_counter()
                    if stopped.is_set():
                        break
                    if not ok or pixels is None or min(pixels.shape[:2])<2:
                        if missing_since is None:
                            missing_since = now
                        if now-missing_since > (1.8 if phase=='first' else 1.0):
                            raise OSError('read')
                        stopped.wait(.025)
                        continue
                    missing_since = None
                    frame_read_ms = (now - frame_read_at) * 1000.0
                    if phase == 'first':
                        timings['readMs'] = round((now - read_at) * 1000)
                        if diagnostics:
                            emit(phase='read', setupMs=timings['setupMs'], readMs=timings['readMs'])
                    h,w = pixels.shape[:2]
                    if h%2 or w%2:
                        pixels=cv2.copyMakeBorder(pixels,0,h%2,0,w%2,cv2.BORDER_REPLICATE)
                        h,w=pixels.shape[:2]
                    if h*w>MAX_PIXELS:
                        raise OSError('format')
                    # Do not reuse the single slot until the host owns its copy.
                    enhance_at = time.perf_counter() if phase == 'first' else 0.0
                    mode = mode_state[0]
                    enhance.set_mode(mode)
                    enhanced, enhance_ms, used_fast, transitioned = cadence_guard.process(
                        pixels, now, mode, fps, enhance.enhance
                    )
                    target = np.ndarray((h,w,4), dtype=np.uint8, buffer=memory)
                    cv2.cvtColor(enhanced, cv2.COLOR_BGR2BGRA, dst=target)
                    del target
                    if phase == 'first':
                        timings['enhanceMs'] = round((time.perf_counter() - enhance_at) * 1000)
                        emit(w=w,h=h,fps=fps,at=now,**timings)
                    else:
                        emit(w=w,h=h,fps=fps,at=now)
                    if cadence_reporter is not None:
                        cadence_report = cadence_reporter.record(
                            now,
                            frame_read_ms,
                            enhance_ms,
                            used_fast,
                            cadence_guard.fast_active,
                            mode,
                            fps,
                            cadence_guard.budget_ms(fps),
                            force=transitioned,
                        )
                        if cadence_report is not None:
                            emit(cadence=cadence_report)
                    phase = 'stream'
                    if not ack.wait(2):
                        break
                    ack.clear()
    except (OSError,cv2.error,ValueError,RuntimeError):
        if not stopped.is_set():
            with suppress(OSError):
                emit(error=phase, **timings)
        return 1
    finally:
        if camera is not None:
            with suppress(cv2.error, OSError, RuntimeError):
                camera.release()
        released.set()
    return 0


async def read_stream(backend, limit, stopped, publish, event, mode_control=None):
    """Bound both first picture and subsequent driver reads, including native hangs."""
    import numpy as np
    name = 'Local\\diannow-camera-'+secrets.token_hex(16)
    started = time.perf_counter()
    with mmap.mmap(-1, MAX_PIXELS*4, tagname=name) as memory:
        proc = await asyncio.create_subprocess_exec(
            *build_worker_command(backend, diagnostics=True),
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,limit=1024)
        def write_mode(mode):
            code = MODE_BYTES.get(mode)
            if code and proc.stdin and not proc.stdin.is_closing():
                with suppress(OSError, ConnectionError):
                    proc.stdin.write(code)
        timed_out = False
        stage = 'open'
        timings = {}
        first = True
        try:
            if stopped.done():
                return 'closed'
            proc.stdin.write((name+'\n').encode('ascii'))
            if mode_control is not None:
                mode_control.attach_mode_writer(write_mode)
                write_mode(mode_control.night_mode)
            while not stopped.done():
                read = asyncio.create_task(proc.stdout.readline())
                try:
                    timeout = max(.01, limit-(time.perf_counter()-started)) if first else 2.4
                    await asyncio.wait((read,stopped),timeout=timeout,return_when=asyncio.FIRST_COMPLETED)
                    if stopped.done():
                        return 'closed'
                    if not read.done():
                        timed_out = True
                        event('driver_timeout', backend=backend, stage=stage if first else 'stream',
                              elapsedMs=round((time.perf_counter()-started)*1000), **timings)
                        return 'first_timeout' if first else 'frame_timeout'
                    line = read.result()
                finally:
                    if not read.done():
                        read.cancel()
                if not line:
                    return 'worker_exit'
                message = json.loads(line)
                for key in TIMING_KEYS:
                    if isinstance(message.get(key), (int, float)):
                        timings[key] = message[key]
                if 'phase' in message:
                    if message['phase'] == 'open':
                        stage = 'read'
                    elif message['phase'] == 'read':
                        stage = 'enhance'
                    event('driver_phase', backend=backend, stage=message['phase'],
                          elapsedMs=round((time.perf_counter()-started)*1000), **timings)
                    continue
                if isinstance(message.get('cadence'), dict):
                    stats = {
                        key: value for key, value in message['cadence'].items()
                        if isinstance(value, (int, float)) and not isinstance(value, bool)
                    }
                    if stats:
                        event('cadence', **stats)
                    continue
                if message.get('error') in ('open','first','stream'):
                    event('driver_error', backend=backend, stage=message['error'],
                          elapsedMs=round((time.perf_counter()-started)*1000), **timings)
                    return message['error']
                w,h,fps,stamp = (message[k] for k in ('w','h','fps','at'))
                if not (2<=w<=4096 and 2<=h<=4096 and w*h<=MAX_PIXELS and fps in (30,60)):
                    return 'format'
                if stopped.done():
                    return 'closed'
                # The encoder may retain a frame across subsequent reads.
                pixels = np.ndarray((h,w,4), dtype=np.uint8, buffer=memory).copy()
                proc.stdin.write(b'+')
                if first:
                    event('first',backend=backend,width=w,height=h,targetFps=fps,
                          firstMs=round((time.perf_counter()-started)*1000),**timings)
                    first = False
                publish(pixels,fps,stamp)
            return 'closed'
        except (ValueError,KeyError,OSError,ConnectionError):
            return 'worker_io'
        finally:
            cleanup_started = time.perf_counter()
            killed = False
            if mode_control is not None:
                mode_control.attach_mode_writer(None)
            if proc.stdin and not proc.stdin.is_closing():
                with suppress(OSError, ConnectionError):
                    proc.stdin.write(b'!')
                    proc.stdin.close()
            cleanup_wait = TIMEOUT_CLEANUP if timed_out else CLEANUP_TIMEOUT
            try:
                await asyncio.wait_for(proc.wait(), cleanup_wait)
            except asyncio.TimeoutError:
                killed = True
                with suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()
            except asyncio.CancelledError:
                killed = True
                with suppress(ProcessLookupError):
                    proc.kill()
                with suppress(ProcessLookupError):
                    await proc.wait()
                raise
            finally:
                returncode = proc.returncode
                abnormal = not first and (killed or returncode == 3)
                with suppress(Exception):
                    fields = {
                        'backend': backend,
                        'cleanupMs': round((time.perf_counter()-cleanup_started)*1000),
                        'killed': killed,
                        'abnormal': abnormal,
                    }
                    if returncode is not None:
                        fields['exitCode'] = returncode
                    event('teardown', **fields)


if __name__ == '__main__':
    raise SystemExit(run_device())
