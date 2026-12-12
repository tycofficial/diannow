"""Exercise the viewer-to-Windows camera preview without devices or visible windows."""
import ctypes as c
from ctypes import wintypes as w
from io import BytesIO
from pathlib import Path
import struct
import subprocess
import sys
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

import av
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent / 'paired-wifi'))
import camera_preview as preview


class ShortReads(BytesIO):
    def readinto(self, view):
        return super().readinto(view[:16381])


def check_transport():
    # A real WebRTC-size planar frame must retain every source pixel.
    pipe = ShortReads()
    source = np.zeros((1080, 1920, 3), np.uint8)
    source[:540, :960] = (20, 90, 150)
    source[540:, 960:] = (40, 160, 200)
    video = av.VideoFrame.from_ndarray(source, format='bgr24').reformat(format='yuv420p')
    preview.write_frame(pipe, video)
    assert pipe.tell() == preview.HEADER.size + 1920 * 1080 * 3 // 2
    # Odd-sized RGB fallback and rotation metadata can change midstream.
    colors = np.arange(7 * 13 * 4, dtype=np.uint8).reshape(7, 13, 4)
    for angle in (0, 90, -90, 180):
        frame = SimpleNamespace(width=13, height=7, rotation=angle,
                                format=SimpleNamespace(name='bgra'), to_ndarray=lambda format: colors)
        preview.write_frame(pipe, frame)
    pipe.seek(0)
    image = preview.read_frame(pipe)
    assert image.shape == (1080, 1920, 4) and image.flags.c_contiguous
    assert np.allclose(image[20, 20, :3], source[20, 20], atol=3)
    for angle in (0, 90, -90, 180):
        image = preview.read_frame(pipe)
        assert image.flags.c_contiguous and np.array_equal(image, np.rot90(colors, angle // 90))
    for payload in (b'', preview.HEADER.pack(65535, 65535, 0, 0), preview.HEADER.pack(5, 4, 0, 0),
                    preview.HEADER.pack(4, 4, 0, 4), preview.HEADER.pack(4, 4, 1, 0) + b'bad'):
        try:
            preview.read_frame(BytesIO(payload))
        except (ValueError, EOFError):
            continue
        raise AssertionError('invalid frame accepted')


def check_layout():
    assert preview.preview_rect(1920, 1080, 3840, 2160) == (0, 0, 3840, 2160)
    assert preview.preview_rect(1920, 1080, 1280, 960) == (0, 120, 1280, 720)
    assert preview.preview_rect(1080, 1920, 1920, 1080) == (656, 0, 608, 1080)
    for width, height in ((1920, 1080), (1080, 1920), (1440, 1080), (640, 480)):
        for cw, ch in ((1, 1), (831, 517), (1280, 720), (1920, 1080), (2560, 1440), (3840, 2160)):
            x, y, dw, dh = preview.preview_rect(width, height, cw, ch)
            assert 0 <= x and 0 <= y and x + dw <= cw and y + dh <= ch
            assert dw == cw or dh == ch
            assert abs(dw * height - dh * width) <= max(width, height)


def check_preview_lifecycle():
    from camera_share import CameraPreview

    visible, closed, blocked, resume, dismissed = (Event() for _ in range(5))
    output = SimpleNamespace(readline=lambda: b'visible\n', read=lambda: dismissed.wait(3), close=lambda: None)
    child = SimpleNamespace(stdin=BytesIO(), stdout=output, wait=lambda timeout: None)
    sent = []

    def write(pipe, frame):
        sent.append(frame)
        if len(sent) == 1:
            blocked.set()
            resume.wait(3)
        else:
            dismissed.set()

    with patch.object(subprocess, 'CREATE_NO_WINDOW', 0, create=True), \
         patch.object(subprocess, 'Popen', return_value=child), patch.object(preview, 'write_frame', write):
        stream = CameraPreview(visible.set, closed.set)
        try:
            assert visible.wait(2)
            stream.publish('first')
            assert blocked.wait(2)
            stream.publish('old')
            stream.publish('newest')
            resume.set()
            assert closed.wait(2) and stream.finish.is_set()
            assert sent == ['first', 'newest'] and child.stdin.closed
        finally:
            dismissed.set()
            resume.set()
            stream.stop()


def check_windows_renderer():
    # A memory-only device context exercises the same native stretching and
    # letterboxing path as the preview, without reading the user's desktop.
    renderer = preview.WindowRenderer()
    gdi = renderer.gdi
    gdi.CreateCompatibleDC.argtypes = [w.HDC]
    gdi.CreateCompatibleDC.restype = w.HDC
    gdi.CreateDIBSection.argtypes = [w.HDC, c.c_void_p, w.UINT, c.POINTER(c.c_void_p), w.HANDLE, w.DWORD]
    gdi.CreateDIBSection.restype = w.HBITMAP
    gdi.SelectObject.argtypes = [w.HDC, w.HANDLE]
    gdi.SelectObject.restype = w.HANDLE
    gdi.DeleteObject.argtypes = [w.HANDLE]
    gdi.DeleteDC.argtypes = [w.HDC]
    width, height = 1920, 1080
    dc = gdi.CreateCompatibleDC(None)
    bits = c.c_void_p()
    bitmap = struct.pack('<IiiHHIIiiII', 40, width, -height, 1, 32, 0, width * height * 4, 0, 0, 0, 0)
    handle = gdi.CreateDIBSection(dc, bitmap, 0, c.byref(bits), None, 0)
    assert dc and handle and bits.value
    old = gdi.SelectObject(dc, handle)
    try:
        raw = (c.c_uint8 * (width * height * 4)).from_address(bits.value)
        screen = np.ctypeslib.as_array(raw).reshape(height, width, 4)
        for sw, sh in ((1920, 1080), (640, 360), (1080, 1920), (1440, 1080)):
            image = np.full((sh, sw, 4), 255, np.uint8)
            image[:sh//4, :sw//4, :3] = (10, 20, 30)
            image[-sh//4:, -sw//4:, :3] = (100, 120, 140)
            assert renderer.paint(dc, image, width, height)
            gdi.GdiFlush()
            x, y, dw, dh = preview.preview_rect(sw, sh, width, height)
            assert np.allclose(screen[y+5, x+5, :3], (10, 20, 30), atol=2)
            assert np.allclose(screen[y+dh-6, x+dw-6, :3], (100, 120, 140), atol=2)
            assert not screen[:, :x, :3].any() and not screen[:, x+dw:, :3].any()
            assert not screen[:y, :, :3].any() and not screen[y+dh:, :, :3].any()
    finally:
        gdi.SelectObject(dc, old)
        gdi.DeleteObject(handle)
        gdi.DeleteDC(dc)


if __name__ == '__main__':
    check_transport()
    check_layout()
    check_preview_lifecycle()
    if sys.platform == 'win32':
        check_windows_renderer()
    print('Viewer camera preview verified: 1080p pipe, live rotation, full-client scaling and letterboxing.')
