"""Optional two-way camera stream, independent of desktop capture."""
import asyncio
from contextlib import suppress
from fractions import Fraction
import json
import threading
import time

import av
from aiortc import MediaStreamTrack
from aiortc.mediastreams import MediaStreamError

CAMERA_FPS = 30


def measure_camera(camera, clock=time.perf_counter, stopped=lambda: False):
    """Use delivered frames and elapsed time, rather than CAP_PROP_FPS."""
    seen = []
    size = None
    deadline = clock() + .55
    for _ in range(12):
        if stopped():
            break
        ok, pixels = camera.read()
        if ok and pixels is not None:
            height, width = pixels.shape[:2]
            if size != (width, height):
                seen.clear()
                size = width, height
            seen.append(clock())
            if len(seen) >= 7 and seen[-1] - seen[0] >= .09:
                break
        if clock() >= deadline:
            break
    if len(seen) < 3 or seen[-1] <= seen[0]:
        return size, 0
    return size, (len(seen)-1) / (seen[-1]-seen[0])


def open_windows_camera(stopped=lambda: False):
    import cv2
    # Try full-height modes first. Request 60 so a 60 fps driver can use
    # its faster mode, but accept a full 30 if that is what arrives.
    profiles = ((1600, 1200, 60), (1920, 1080, 60), (1920, 1080, 30),
                (1280, 960, 60), (1280, 960, 30), (1280, 720, 60), (640, 480, 30))
    best = None
    deadline = time.perf_counter() + 6
    for api in (cv2.CAP_DSHOW, cv2.CAP_MSMF):
        if stopped():
            return None
        camera = cv2.VideoCapture(0, api)
        if not camera.isOpened():
            camera.release()
            continue
        keep = False
        try:
            camera.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            camera.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*'MJPG'))
            for width, height, wanted in profiles:
                _set_camera_mode(camera, cv2, width, height, wanted)
                size, measured = measure_camera(camera, stopped=stopped)
                if stopped():
                    return None
                if size and measured:
                    fps = min(wanted, 60 if measured >= 54 else 30 if measured >= 24 else max(5, round(measured)))
                    # Give cadence priority, then prefer a real high-resolution
                    # capture. An unsupported mode can silently return 640×480.
                    rank = (measured >= 24, min(30, round(measured)), size[0]*size[1])
                    if best is None or rank > best[0]:
                        best = (rank, api, width, height, wanted, fps)
                    if size == (width, height) and measured >= 24:
                        keep = True
                        return camera, fps
                if time.perf_counter() >= deadline:
                    break
        except cv2.error:
            pass
        finally:
            if not keep:
                camera.release()
        if time.perf_counter() >= deadline:
            break
    if stopped():
        return None
    if best:
        _, api, width, height, wanted, fps = best
        camera = cv2.VideoCapture(0, api)
        if camera.isOpened():
            try:
                camera.set(cv2.CAP_PROP_BUFFERSIZE, 1)
                camera.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*'MJPG'))
                _set_camera_mode(camera, cv2, width, height, wanted)
                return camera, fps
            except cv2.error:
                pass
        camera.release()
    raise OSError('电脑摄像头不可用，请检查设备和 Windows 权限。')


def _set_camera_mode(camera, cv2, width, height, fps):
    camera.set(cv2.CAP_PROP_FRAME_WIDTH, width)
    camera.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
    camera.set(cv2.CAP_PROP_FPS, fps)


class CameraSource:
    """Keep one hardware capture open while any viewer has enabled it."""
    def __init__(self, open_camera=open_windows_camera):
        self.open_camera = open_camera
        self.tracks = set()
        self.worker = None
        self.finished = None
        self.lock = threading.Lock()
        self.pending = None

    def subscribe(self, track):
        self.tracks.add(track)
        self.ensure_worker()

    def unsubscribe(self, track):
        self.tracks.discard(track)
        if not self.tracks and self.finished is not None:
            self.finished.set()

    def ensure_worker(self):
        if self.tracks and self.worker is None:
            self.finished = threading.Event()
            self.worker = asyncio.create_task(self.run(self.finished))

    def deliver(self):
        with self.lock:
            pending, self.pending = self.pending, None
        if pending is None:
            return
        finished, pixels, fps, captured = pending
        if finished.is_set() or finished is not self.finished:
            return
        for track in tuple(self.tracks):
            track.publish(pixels, fps, captured)

    def capture(self, loop, finished):
        import cv2
        from camera_lens import widest_lens
        if finished.is_set():
            return
        try:
            opened = (open_windows_camera(finished.is_set)
                      if self.open_camera is open_windows_camera else self.open_camera())
        except cv2.error as error:
            raise OSError('电脑摄像头无法打开。') from error
        if opened is None:
            return
        camera, fps = opened if isinstance(opened, tuple) else (opened, CAMERA_FPS)
        try:
            if not finished.is_set():
                with widest_lens(camera):
                    self.capture_frames(camera, fps, cv2, loop, finished)
        except cv2.error as error:
            raise OSError('电脑摄像头停止提供画面。') from error
        finally:
            with suppress(cv2.error):
                camera.release()

    def capture_frames(self, camera, fps, cv2, loop, finished):
        period = 1 / fps
        missed = 0
        ready = 0
        while not finished.is_set():
            ok, pixels = camera.read()
            captured = time.perf_counter()
            if not ok or pixels is None or min(pixels.shape[:2]) < 2:
                missed += 1
                if missed >= 8:
                    raise OSError('电脑摄像头暂时无法出画面。')
                finished.wait(period)
                continue
            missed = 0
            if captured < ready:
                # A blocking hardware read supplies the frame clock itself.
                # Reject duplicate-rate callbacks from an early driver buffer.
                finished.wait(max(0,ready-time.perf_counter()))
                continue
            ready = captured + period*.8
            height, width = pixels.shape[:2]
            if width%2 or height%2:
                pixels = cv2.copyMakeBorder(pixels,0,height%2,0,width%2,cv2.BORDER_REPLICATE)
            # One packed buffer feeds the hardware encoder and is shared
            # by the viewers, each of which wraps it in its own AVFrame.
            packed = cv2.cvtColor(pixels, cv2.COLOR_BGR2BGRA)
            with self.lock:
                schedule = self.pending is None
                self.pending = finished, packed, fps, captured
            if schedule:
                loop.call_soon_threadsafe(self.deliver)

    async def run(self, finished):
        cancelled = False
        try:
            await asyncio.to_thread(self.capture, asyncio.get_running_loop(), finished)
        except asyncio.CancelledError:
            cancelled = True
            raise
        except (OSError,RuntimeError):
            if not finished.is_set():
                for track in tuple(self.tracks):
                    track.failed()
        finally:
            finished.set()
            self.finished = self.worker = None
            if not cancelled:
                self.ensure_worker()


class WindowsCameraTrack(MediaStreamTrack):
    kind='video'
    fixed_profile=False

    def __init__(self,source,session_id=None):
        super().__init__()
        self.source=source
        self.session_id=session_id
        self.enabled=False
        self.frame=None
        self.signal=asyncio.Event()
        self.feedback=None
        self.announced=False
        self.origin=time.perf_counter()
        self.relayed=False
        self.width=self.height=0
        self.fps=CAMERA_FPS
        self.last_pts=-1
        self.request_keyframe=None

    def configure(self,enabled,feedback):
        self.feedback=feedback
        if self.enabled!=enabled:
            self.enabled=enabled
            self.announced=False
            self.frame=None
            if enabled:
                if self.last_pts>=0 and self.request_keyframe:self.request_keyframe()
                self.source.subscribe(self)
            else:self.source.unsubscribe(self)
        feedback('starting' if enabled and not self.announced else 'on' if enabled else 'off')

    def publish(self,pixels,fps,captured):
        if not self.enabled:
            return
        self.height,self.width=pixels.shape[:2]
        self.fps=fps
        self.frame=(pixels,fps,captured)
        self.signal.set()
        if not self.announced:
            self.announced=True
            print(json.dumps({'cameraCapture':{'width':self.width,'height':self.height,'targetFps':fps},
                              'sessionId':self.session_id}),flush=True)
            self.feedback('on')

    def failed(self):
        self.enabled=False
        self.frame=None
        self.source.unsubscribe(self)
        if self.feedback:self.feedback('error','电脑摄像头未提供画面，请检查设备和 Windows 权限。')

    async def recv(self):
        while self.readyState=='live':
            await self.signal.wait()
            self.signal.clear()
            if self.frame is not None and self.enabled and self.readyState=='live':
                pixels,fps,captured=self.frame
                self.frame=None
                frame=av.VideoFrame.from_numpy_buffer(pixels,format='bgra')
                self.last_pts=max(self.last_pts+1,round((captured-self.origin)*90000))
                frame.pts=self.last_pts
                frame.time_base=Fraction(1,90000)
                frame.opaque={'fps':fps,'capturedAt':captured,'wifiRelayVideo':self.relayed,'cameraVideo':True,'sessionId':self.session_id}
                return frame
        raise MediaStreamError

    def stop(self):
        self.enabled=False
        self.frame=None
        self.source.unsubscribe(self)
        super().stop()
        self.signal.set()


class CameraPreview:
    """Windows preview for a camera shared by the viewer."""
    def __init__(self,shown,closed):
        self.shown=shown
        self.closed=closed
        self.frame=None
        self.lock=threading.Lock()
        self.finish=threading.Event()
        self.ready=threading.Event()
        threading.Thread(target=self.run,name='ViewerCameraPreview',daemon=True).start()

    def publish(self,frame):
        with self.lock:
            if self.finish.is_set():
                return
            self.frame=frame
            self.ready.set()

    def stop(self):
        self.finish.set()
        self.ready.set()

    def run(self):
        import subprocess
        import sys
        from pathlib import Path
        from camera_preview import write_frame

        child=reader=None
        try:
            # Tk interpreters remain on their own process's UI thread. A
            # closed preview cannot interrupt another viewer or the desktop.
            child=subprocess.Popen([sys.executable,'-B',str(Path(__file__).with_name('camera_preview.py'))],
                                   stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                                   creationflags=subprocess.CREATE_NO_WINDOW)

            def status():
                try:
                    if child.stdout.readline()==b'visible\n' and not self.finish.is_set():
                        self.shown()
                    child.stdout.read()
                finally:
                    self.stop()

            reader=threading.Thread(target=status,name='CameraPreviewStatus',daemon=True)
            reader.start()
            # Wake on a decoded frame. While the preview is drawing or its
            # pipe is busy, only retain the viewer's newest camera frame.
            while not self.finish.is_set():
                self.ready.wait()
                if self.finish.is_set():
                    break
                with self.lock:
                    frame,self.frame=self.frame,None
                    self.ready.clear()
                if frame is None:
                    continue
                write_frame(child.stdin,frame)
                del frame
        except (OSError,RuntimeError,ValueError):
            pass
        finally:
            self.finish.set()
            with self.lock:
                self.frame=None
            if child:
                try:child.stdin.close()
                except OSError:pass
                try:child.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    child.terminate();child.wait()
                if reader and reader.is_alive():
                    reader.join(timeout=1)
                child.stdout.close()
            self.closed()


class IncomingCamera:
    def __init__(self,preview=CameraPreview):
        self.preview_type=preview
        self.track=None
        self.task=None
        self.generation=0

    def configure(self,enabled,feedback):
        if not enabled:
            self.stop()
            feedback('off')
            return
        if self.task is not None:
            return
        if self.track is None:
            feedback('error','远程摄像头尚未协商，请重新连接。')
            return
        feedback('starting')
        self.generation+=1
        self.task=asyncio.create_task(self.consume(self.generation,feedback))

    def stop(self):
        self.generation+=1
        if self.task is not None:
            self.task.cancel()
            self.task=None

    async def consume(self,generation,feedback):
        loop=asyncio.get_running_loop()
        preview=None
        def notify(state,message=None):
            if self.generation==generation:
                feedback(state,message)
        def shown():
            loop.call_soon_threadsafe(notify,'on')
        def dismissed():
            def stop_preview():
                if self.generation==generation and self.task is not None:
                    feedback('off')
                    self.stop()
            loop.call_soon_threadsafe(stop_preview)
        try:
            preview=self.preview_type(shown,dismissed)
            while not preview.finish.is_set():
                frame=await asyncio.wait_for(self.track.recv(),8)
                preview.publish(frame)
        except (MediaStreamError,TimeoutError,OSError,RuntimeError):
            notify('error','电脑未收到远程摄像头的画面。')
        finally:
            if preview is not None:
                preview.stop()
            if self.generation==generation:
                self.task=None
