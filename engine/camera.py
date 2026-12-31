"""An explicitly selected local webcam. The ordinary screen path never opens it."""
import threading
import time

from .frames import Latest


class Camera:
    backend = "Camera"

    def __init__(self, allowed, enhancement=False):
        self.allowed,self.enhancement = allowed,enhancement
        self.box = Latest(30)
        self.halt = threading.Event()
        self.thread = threading.Thread(target=self._read,daemon=True,name="Diannow-Camera")

    def start(self):
        self.thread.start()

    def _read(self):
        import cv2
        import numpy as np
        cv2.setNumThreads(1)
        stream = None
        try:
            for api in (cv2.CAP_DSHOW,cv2.CAP_MSMF):
                if self.halt.is_set() or not self.allowed():
                    return
                stream = cv2.VideoCapture(0,api)
                if stream.isOpened():
                    break
                stream.release()
            if not stream.isOpened():
                raise OSError()
            stream.set(cv2.CAP_PROP_FRAME_WIDTH,1280)
            stream.set(cv2.CAP_PROP_FRAME_HEIGHT,720)
            stream.set(cv2.CAP_PROP_BUFFERSIZE,1)
            curve = np.uint8(255*np.power(np.arange(256)/255,.62))
            latest = time.monotonic()
            while not self.halt.is_set() and self.allowed():
                ok, pixels = stream.read()
                if not ok or pixels is None:
                    if time.monotonic()-latest>2.5:
                        break
                    self.halt.wait(.03)
                    continue
                latest = time.monotonic()
                if self.enhancement:
                    pixels = cv2.LUT(pixels,curve)
                self.box.publish(cv2.cvtColor(pixels,cv2.COLOR_BGR2BGRA),owned=True)
        except Exception as exc:
            self.box.failure = type(exc).__name__
        finally:
            self.box.close(self.box.failure or "摄像头已断开")
            if stream is not None:
                stream.release()

    async def end(self):
        import asyncio
        self.halt.set()
        self.box.close()
        await asyncio.to_thread(self.thread.join,.7)
