"""Offline regression tests for Windows camera open/warmup call order and fallback."""
from contextlib import contextmanager
import json
from pathlib import Path
import sys
import threading
import types

sys.path.insert(0, str(Path(__file__).resolve().parent / 'paired-wifi'))
import camera_device

CAP_DSHOW = 700
CAP_MSMF = 1400
CAP_PROP_FRAME_WIDTH = 3
CAP_PROP_FRAME_HEIGHT = 4
CAP_PROP_FPS = 5
CAP_PROP_FOURCC = 6


def _fourcc(a, b, c, d):
    return ord(a) | (ord(b) << 8) | (ord(c) << 16) | (ord(d) << 24)


MJPG = _fourcc(*'MJPG')
YUY2 = _fourcc(*'YUY2')


class FakeFrame:
    def __init__(self, shape):
        self.shape = shape


class StubCapture:
    def __init__(self, index, api, *, opened=True, width=640, height=480,
                 fps=30.0, fourcc=YUY2, reads=None, log=None):
        self.index = index
        self.api = api
        self._opened = opened
        self._props = {
            CAP_PROP_FRAME_WIDTH: float(width),
            CAP_PROP_FRAME_HEIGHT: float(height),
            CAP_PROP_FPS: float(fps),
            CAP_PROP_FOURCC: float(fourcc),
        }
        self._reads = list(reads) if reads is not None else []
        self.log = log if log is not None else []
        self.released = False
        self.log.append(('open', index, api))

    def isOpened(self):
        self.log.append(('isOpened',))
        return self._opened

    def get(self, prop):
        self.log.append(('get', prop))
        return self._props.get(prop, 0.0)

    def set(self, prop, value):
        self.log.append(('set', prop, value))
        self._props[prop] = float(value)
        return True

    def read(self):
        self.log.append(('read',))
        if self._reads:
            return self._reads.pop(0)
        return False, None

    def release(self):
        self.log.append(('release',))
        self.released = True


@contextmanager
def stub_cv2(**capture_kwargs):
    log = []
    fourcc_calls = []
    created = []

    def video_capture(index, api):
        cap = StubCapture(index, api, log=log, **capture_kwargs)
        created.append(cap)
        return cap

    def video_writer_fourcc(a, b, c, d):
        fourcc_calls.append((a, b, c, d))
        return _fourcc(a, b, c, d)

    module = types.SimpleNamespace(
        CAP_DSHOW=CAP_DSHOW,
        CAP_MSMF=CAP_MSMF,
        CAP_PROP_FRAME_WIDTH=CAP_PROP_FRAME_WIDTH,
        CAP_PROP_FRAME_HEIGHT=CAP_PROP_FRAME_HEIGHT,
        CAP_PROP_FPS=CAP_PROP_FPS,
        CAP_PROP_FOURCC=CAP_PROP_FOURCC,
        VideoCapture=video_capture,
        VideoWriter_fourcc=video_writer_fourcc,
    )
    previous = sys.modules.get('cv2')
    sys.modules['cv2'] = module
    try:
        yield log, fourcc_calls, created
    finally:
        if previous is None:
            sys.modules.pop('cv2', None)
        else:
            sys.modules['cv2'] = previous


def test_dshow_sunplus_640x480_warmup_exact_call_order():
    warmup_frame = FakeFrame((480, 640, 3))
    with stub_cv2(width=640, height=480, fps=15.0, fourcc=YUY2,
                  reads=[(True, warmup_frame)]) as (log, fourcc_calls, created):
        camera, fps = camera_device.open_windows_camera('dshow')
    assert camera is created[0]
    assert fps == 30
    assert not camera.released
    assert log == [
        ('open', 0, CAP_DSHOW),
        ('isOpened',),
        ('get', CAP_PROP_FRAME_WIDTH),
        ('get', CAP_PROP_FRAME_HEIGHT),
        ('read',),
        ('set', CAP_PROP_FRAME_WIDTH, 1280),
        ('set', CAP_PROP_FRAME_HEIGHT, 720),
        ('get', CAP_PROP_FPS),
    ], f'Unexpected Sunplus DirectShow call order: {log}'
    assert not fourcc_calls, f'FOURCC must not be queried on warmed path: {fourcc_calls}'


def test_dshow_partial_below_720p_only_sets_needed_dimension():
    warmup_frame = FakeFrame((480, 1280, 3))
    with stub_cv2(width=1280, height=480, fps=0.0, fourcc=YUY2,
                  reads=[(True, warmup_frame)]) as (log, fourcc_calls, _):
        _, fps = camera_device.open_windows_camera('dshow')
    assert fps == 30
    assert log == [
        ('open', 0, CAP_DSHOW),
        ('isOpened',),
        ('get', CAP_PROP_FRAME_WIDTH),
        ('get', CAP_PROP_FRAME_HEIGHT),
        ('read',),
        ('set', CAP_PROP_FRAME_HEIGHT, 720),
        ('get', CAP_PROP_FPS),
    ], f'Unexpected partial-resize call order: {log}'
    assert not fourcc_calls


def test_dshow_already_720p_or_1080p_skips_warmup_and_setters():
    with stub_cv2(width=1280, height=720, fps=30.0, fourcc=MJPG,
                  reads=[(True, FakeFrame((720, 1280, 3)))]) as (log, fourcc_calls, _):
        _, fps = camera_device.open_windows_camera('dshow')
    assert fps == 30
    assert log == [
        ('open', 0, CAP_DSHOW),
        ('isOpened',),
        ('get', CAP_PROP_FRAME_WIDTH),
        ('get', CAP_PROP_FRAME_HEIGHT),
        ('get', CAP_PROP_FPS),
    ], f'Already-720p path must not warmup or set: {log}'
    assert not fourcc_calls

    with stub_cv2(width=1920, height=1080, fps=60.0, fourcc=MJPG) as (log, fourcc_calls, _):
        _, fps = camera_device.open_windows_camera('dshow')
    assert fps == 60
    assert log == [
        ('open', 0, CAP_DSHOW),
        ('isOpened',),
        ('get', CAP_PROP_FRAME_WIDTH),
        ('get', CAP_PROP_FRAME_HEIGHT),
        ('get', CAP_PROP_FPS),
    ], f'Already-1080p path must not warmup or set: {log}'
    assert not fourcc_calls


def test_dshow_warmup_unavailable_uses_safe_fallback():
    with stub_cv2(width=640, height=480, fps=15.0, fourcc=YUY2,
                  reads=[(False, None), (True, FakeFrame((1, 1, 3))), (False, None)]) as (log, fourcc_calls, _):
        _, fps = camera_device.open_windows_camera('dshow')
    assert fps == 30
    assert fourcc_calls == [('M', 'J', 'P', 'G')]
    assert log == [
        ('open', 0, CAP_DSHOW),
        ('isOpened',),
        ('get', CAP_PROP_FRAME_WIDTH),
        ('get', CAP_PROP_FRAME_HEIGHT),
        ('read',),
        ('read',),
        ('read',),
        ('get', CAP_PROP_FOURCC),
        ('set', CAP_PROP_FOURCC, MJPG),
        ('set', CAP_PROP_FRAME_WIDTH, 1280),
        ('set', CAP_PROP_FRAME_HEIGHT, 720),
        ('get', CAP_PROP_FPS),
        ('set', CAP_PROP_FPS, 30),
        ('get', CAP_PROP_FPS),
    ], f'Unexpected fallback call order: {log}'

    # When already MJPG and 30 fps, fallback must not repeat redundant setters.
    with stub_cv2(width=640, height=480, fps=30.0, fourcc=MJPG,
                  reads=[]) as (log, _, _):
        _, fps = camera_device.open_windows_camera('dshow')
    assert fps == 30
    setters = [entry for entry in log if entry[0] == 'set']
    assert setters == [
        ('set', CAP_PROP_FRAME_WIDTH, 1280),
        ('set', CAP_PROP_FRAME_HEIGHT, 720),
    ], f'Fallback repeated redundant setters: {setters}'


def test_msmf_resizes_without_dshow_warmup_or_fourcc():
    with stub_cv2(width=640, height=480, fps=30.0, fourcc=YUY2) as (log, fourcc_calls, _):
        _, fps = camera_device.open_windows_camera('msmf')
    assert fps == 30
    assert not fourcc_calls
    assert log == [
        ('open', 0, CAP_MSMF),
        ('isOpened',),
        ('get', CAP_PROP_FRAME_WIDTH),
        ('get', CAP_PROP_FRAME_HEIGHT),
        ('set', CAP_PROP_FRAME_WIDTH, 1280),
        ('set', CAP_PROP_FRAME_HEIGHT, 720),
        ('get', CAP_PROP_FPS),
    ], f'Unexpected MSMF call order: {log}'


def test_stop_and_error_cleanup_paths():
    stopped = threading.Event()
    stopped.set()
    with stub_cv2(width=640, height=480, fps=30.0, fourcc=YUY2) as (log, _, _):
        _, fps = camera_device.open_windows_camera('dshow', stopped=stopped)
    assert fps == 30
    assert not any(entry[0] in ('read', 'set') for entry in log), f'Stopped open must skip warmup/setters: {log}'

    with stub_cv2(opened=False) as (log, _, created):
        try:
            camera_device.open_windows_camera('dshow')
        except OSError as error:
            assert str(error) == 'open'
        else:
            raise AssertionError('Expected OSError when camera fails to open')
    assert created[0].released
    assert log == [('open', 0, CAP_DSHOW), ('isOpened',), ('release',)]

    assert camera_device.CLEANUP_TIMEOUT > 0
    assert camera_device.TIMEOUT_CLEANUP > 0
    assert camera_device.RELEASE_GRACE > 0


def main():
    test_dshow_sunplus_640x480_warmup_exact_call_order()
    test_dshow_partial_below_720p_only_sets_needed_dimension()
    test_dshow_already_720p_or_1080p_skips_warmup_and_setters()
    test_dshow_warmup_unavailable_uses_safe_fallback()
    test_msmf_resizes_without_dshow_warmup_or_fourcc()
    test_stop_and_error_cleanup_paths()
    print(json.dumps({
        'sunplusWarmupOrderVerified': True,
        'noWarmupWhenAlreadySized': True,
        'fallbackPreserved': True,
        'msmfPathPreserved': True,
        'stopAndCleanupPreserved': True,
        'hardwareIO': False,
        'networkTraffic': False,
    }))


if __name__ == '__main__':
    main()
