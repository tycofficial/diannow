"""Optional two-way camera stream, independent of desktop capture."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
import threading
import time
import math

import av
from aiortc import MediaStreamTrack
from aiortc.mediastreams import MediaStreamError

CAMERA_FPS = 30


def open_windows_camera():
    import cv2
    profiles=((1920,1440,60),(1920,1080,60),(1920,1440,30),(1920,1080,30),
              (1280,960,60),(1280,720,60),(1280,960,30),(1280,720,30))
    for api in (cv2.CAP_DSHOW, cv2.CAP_MSMF):
        camera=cv2.VideoCapture(0,api)
        if not camera.isOpened():
            camera.release()
            continue
        try:
            camera.set(cv2.CAP_PROP_FOURCC,cv2.VideoWriter_fourcc(*'MJPG'))
            for width,height,fps in profiles:
                camera.set(cv2.CAP_PROP_FRAME_WIDTH,width)
                camera.set(cv2.CAP_PROP_FRAME_HEIGHT,height)
                camera.set(cv2.CAP_PROP_FPS,fps)
                reported=camera.get(cv2.CAP_PROP_FPS)
                if (camera.get(cv2.CAP_PROP_FRAME_WIDTH)>=width and camera.get(cv2.CAP_PROP_FRAME_HEIGHT)>=height
                        and (not reported and fps==30 or reported>=fps-1)):
                    return camera, min(60,reported or fps)
            reported=camera.get(cv2.CAP_PROP_FPS)
            return camera, min(60,reported) if math.isfinite(reported) and reported>0 else CAMERA_FPS
        except cv2.error:
            camera.release()
    raise OSError('电脑摄像头不可用，请检查设备和 Windows 权限。')


class CameraSource:
    """Keep one hardware capture open while any viewer has enabled it."""
    def __init__(self,open_camera=open_windows_camera):
        self.open_camera=open_camera
        self.tracks=set()
        self.worker=None

    def subscribe(self,track):
        self.tracks.add(track)
        self.ensure_worker()

    def unsubscribe(self,track):
        self.tracks.discard(track)

    def ensure_worker(self):
        if self.tracks and self.worker is None:
            self.worker=asyncio.create_task(self.run())

    async def run(self):
        loop=asyncio.get_running_loop()
        executor=ThreadPoolExecutor(1,thread_name_prefix='WindowsCamera')
        camera=None
        try:
            opened=await loop.run_in_executor(executor,self.open_camera)
            camera,fps=opened if isinstance(opened,tuple) else (opened,CAMERA_FPS)
            missed=0
            while self.tracks:
                started=loop.time()
                ok,pixels=await loop.run_in_executor(executor,camera.read)
                if ok and pixels is not None:
                    missed=0
                    captured=time.monotonic()
                    for track in tuple(self.tracks):
                        track.publish(pixels,fps,captured)
                else:
                    missed+=1
                    if missed>=8:
                        raise OSError('电脑摄像头暂时无法出画面。')
                await asyncio.sleep(max(0,1/fps-(loop.time()-started)))
        except (OSError,RuntimeError):
            for track in tuple(self.tracks):
                track.failed()
        finally:
            if camera is not None:
                await loop.run_in_executor(executor,camera.release)
            executor.shutdown(wait=False)
            self.worker=None
            self.ensure_worker()


class WindowsCameraTrack(MediaStreamTrack):
    kind='video'
    def __init__(self,source):
        super().__init__()
        self.source=source
        self.enabled=False
        self.frame=None
        self.signal=asyncio.Event()
        self.feedback=None
        self.announced=False
        self.origin=time.monotonic()
        self.generation=0
        self.relayed=False

    def configure(self,enabled,feedback):
        self.feedback=feedback
        if self.enabled!=enabled:
            self.enabled=enabled
            self.generation+=1
            self.announced=False
            self.frame=None
            if enabled:self.source.subscribe(self)
            else:self.source.unsubscribe(self)
        feedback('starting' if enabled and not self.announced else 'on' if enabled else 'off')

    def publish(self,pixels,fps,captured):
        if not self.enabled:
            return
        self.frame=(pixels,fps,captured)
        self.signal.set()
        if not self.announced:
            self.announced=True
            self.feedback('on')

    def failed(self):
        self.enabled=False
        self.frame=None
        self.source.unsubscribe(self)
        self.feedback('error','电脑摄像头未提供画面，请检查设备和 Windows 权限。')

    async def recv(self):
        while self.readyState=='live':
            await self.signal.wait()
            self.signal.clear()
            if self.frame is not None and self.enabled and self.readyState=='live':
                pixels,fps,captured=self.frame
                self.frame=None
                generation=self.generation
                frame=await asyncio.to_thread(av.VideoFrame.from_ndarray,pixels,format='bgr24')
                if generation!=self.generation or not self.enabled or self.readyState!='live':
                    continue
                frame.pts=round((captured-self.origin)*90000)
                frame.time_base=Fraction(1,90000)
                frame.opaque={'fps':fps,'capturedAt':captured,'wifiRelayVideo':self.relayed}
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
        threading.Thread(target=self.run,name='ViewerCameraPreview',daemon=True).start()

    def publish(self,frame):
        with self.lock:
            self.frame=frame

    def stop(self):
        self.finish.set()

    def run(self):
        import subprocess
        import sys
        from pathlib import Path

        child=None
        try:
            # Tk interpreters remain on their own process's UI thread. A
            # closed preview cannot interrupt another viewer or the desktop.
            child=subprocess.Popen([sys.executable,'-B',str(Path(__file__).with_name('camera_preview.py'))],
                                   stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                                   creationflags=subprocess.CREATE_NO_WINDOW)

            def status():
                if child.stdout.readline()==b'visible\n' and not self.finish.is_set():
                    self.shown()
                child.stdout.read()
                self.finish.set()

            reader=threading.Thread(target=status,name='CameraPreviewStatus',daemon=True)
            reader.start()
            while not self.finish.wait(.04):
                with self.lock:
                    frame,self.frame=self.frame,None
                if frame is None:
                    continue
                scale=min(500/frame.width,305/frame.height,1)
                width,height=max(2,int(frame.width*scale)),max(2,int(frame.height*scale))
                pixels=frame.reformat(width=width,height=height,format='rgb24').to_ndarray()
                image=f'P6\n{width} {height}\n255\n'.encode('ascii')+pixels.tobytes()
                child.stdin.write(len(image).to_bytes(4,'little'))
                child.stdin.write(image)
                child.stdin.flush()
        except (OSError,RuntimeError):
            pass
        finally:
            self.finish.set()
            if child:
                try:child.stdin.close()
                except OSError:pass
                try:child.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    child.terminate();child.wait()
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
