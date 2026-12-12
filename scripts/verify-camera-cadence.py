"""Verify the shared camera sender against synthetic frames without opening devices."""
import asyncio
from pathlib import Path
import sys
import time
from unittest.mock import patch

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent / 'paired-wifi'))
import camera_share
from stream_profile import camera_bitrate

assert camera_bitrate(1920,1080,30)==6_220_800
assert camera_bitrate(1920,1080,60)>camera_bitrate(1920,1080,30)
assert camera_bitrate(1920,1080,60,True)==3_200_000
assert camera_bitrate(1280,720,30)>2_000_000


def verify_probe():
    start = 0

    class SlowCamera:
        def read(self):
            nonlocal start
            start += 1/30
            return True, np.zeros((48,64,3), dtype=np.uint8)

    size, fps = camera_share.measure_camera(SlowCamera(), lambda: start)
    assert size == (64,48) and 29.9 < fps < 30.1

    class Camera:
        def __init__(self):
            self.settings = {}

        def isOpened(self):
            return True

        def set(self, key, value):
            self.settings[key] = value

        def release(self):
            pass

    # A camera accepts the requested property values but produces 15 fps in
    # the tall mode. Selection uses the measured 1080p30 mode instead.
    def measured(camera, **_):
        size = tuple(camera.settings[key] for key in (cv2.CAP_PROP_FRAME_WIDTH,cv2.CAP_PROP_FRAME_HEIGHT))
        return size, 15 if size[1] in (960, 1200) else 29.8

    with patch.object(cv2,'VideoCapture',side_effect=lambda *args:Camera()), patch.object(camera_share,'measure_camera',side_effect=measured):
        camera, fps = camera_share.open_windows_camera()
    assert fps == 30 and camera.settings[cv2.CAP_PROP_FRAME_HEIGHT] == 1080

    for full_height in (1200, 960):
        def native_60(camera, **_):
            width, height, requested = (camera.settings[key] for key in
                (cv2.CAP_PROP_FRAME_WIDTH, cv2.CAP_PROP_FRAME_HEIGHT, cv2.CAP_PROP_FPS))
            return ((width, height), 59.7) if height == full_height and requested == 60 else (None, 0)

        with patch.object(cv2,'VideoCapture',side_effect=lambda *args:Camera()), patch.object(camera_share,'measure_camera',side_effect=native_60):
            camera, fps = camera_share.open_windows_camera()
        assert fps == 60 and camera.settings[cv2.CAP_PROP_FRAME_HEIGHT] == full_height


class SimulatedCamera:
    def __init__(self, fps):
        self.start = time.monotonic()
        self.sequence = 0
        self.released = False
        self.period = 1/fps

    def read(self):
        self.sequence += 1
        time.sleep(max(0,self.start + self.sequence*self.period - time.monotonic()))
        pixels = np.full((49,65,3), self.sequence % 255, dtype=np.uint8)
        pixels[:,-1,:] = 251  # The original outside edge is visible after padding.
        return True, pixels

    def release(self):
        self.released = True


async def verify_fanout():
    device = SimulatedCamera(60)
    source = camera_share.CameraSource(lambda:(device,60))
    first = camera_share.WindowsCameraTrack(source,session_id='fast-viewer')
    second = camera_share.WindowsCameraTrack(source,session_id='slow-viewer')
    acknowledgements = []
    first.configure(True,lambda state,*_:acknowledgements.append(state))
    second.configure(True,lambda *_:None)

    async def get_frames(track, count, delay):
        frames = []
        for _ in range(count):
            frames.append(await asyncio.wait_for(track.recv(),1))
            if delay:
                await asyncio.sleep(delay)
        return frames

    try:
        fast, slow = await asyncio.gather(get_frames(first,22,0),get_frames(second,8,.065))
        assert acknowledgements == ['starting','on']
        for frames in (fast,slow):
            assert all(frame.format.name=='bgra' and (frame.width,frame.height)==(66,50) for frame in frames)
            assert all(frame.opaque['fps']==60 for frame in frames)
            assert all(a.pts<b.pts for a,b in zip(frames,frames[1:]))
            assert frames[-1].to_ndarray()[15,64,0] == 251
        assert (fast[-1].pts-fast[0].pts)/90000 < .57, 'A slow subscriber must not slow fast capture'
        assert slow[-1].opaque['capturedAt'] >= time.monotonic()-.18, 'A slow subscriber should receive only recent frames'
        first.stop()
        assert not device.released
    finally:
        first.stop()
        second.stop()
        if source.worker:
            await asyncio.wait_for(asyncio.shield(source.worker),2)
    assert device.released


verify_probe()
asyncio.run(verify_fanout())
print('Measured camera mode, uncropped borders, hardware-ready BGRA, two-viewer latest frames, and capture release verified.')
