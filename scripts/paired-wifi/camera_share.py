"""Optional two-way camera stream, independent of desktop capture."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
import threading
import time

import av
from aiortc import MediaStreamTrack
from aiortc.mediastreams import MediaStreamError

CAMERA_FPS = 20


def open_windows_camera():
    import cv2
    for api in (cv2.CAP_DSHOW, cv2.CAP_MSMF):
        camera=cv2.VideoCapture(0,api)
        if camera.isOpened():
            camera.set(cv2.CAP_PROP_FRAME_WIDTH,640)
            camera.set(cv2.CAP_PROP_FRAME_HEIGHT,360)
            camera.set(cv2.CAP_PROP_FPS,CAMERA_FPS)
            return camera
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
            camera=await loop.run_in_executor(executor,self.open_camera)
            missed=0
            while self.tracks:
                started=loop.time()
                ok,pixels=await loop.run_in_executor(executor,camera.read)
                if ok and pixels is not None:
                    missed=0
                    for track in tuple(self.tracks):
                        track.publish(pixels)
                else:
                    missed+=1
                    if missed>=8:
                        raise OSError('电脑摄像头暂时无法出画面。')
                await asyncio.sleep(max(0,1/CAMERA_FPS-(loop.time()-started)))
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

    def configure(self,enabled,feedback):
        self.feedback=feedback
        if self.enabled!=enabled:
            self.enabled=enabled
            self.announced=False
            self.frame=None
            if enabled:self.source.subscribe(self)
            else:self.source.unsubscribe(self)
        feedback('starting' if enabled and not self.announced else 'on' if enabled else 'off')

    def publish(self,pixels):
        if not self.enabled:
            return
        self.frame=pixels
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
                frame=av.VideoFrame.from_ndarray(self.frame,format='bgr24')
                self.frame=None
                frame.pts=round((time.monotonic()-self.origin)*90000)
                frame.time_base=Fraction(1,90000)
                frame.opaque={'fps':CAMERA_FPS}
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
        import tkinter as tk
        root=None
        try:
            root=tk.Tk()
            root.title('DIANNOW · 远程设备摄像头')
            root.configure(bg='#151d27')
            root.geometry('520x365')
            root.attributes('-topmost',True)
            photo=tk.Label(root,text='等待摄像头画面',bg='#151d27',fg='#ebf0f7')
            photo.pack(expand=True,fill='both',padx=8,pady=8)
            tk.Button(root,text='关闭预览',command=self.stop).pack(pady=(0,8))
            root.protocol('WM_DELETE_WINDOW',self.stop)
            first=True

            def paint():
                nonlocal first
                if self.finish.is_set():
                    root.destroy()
                    return
                with self.lock:
                    frame,self.frame=self.frame,None
                if frame is not None:
                    scale=min(500/frame.width,305/frame.height,1)
                    width,height=max(2,int(frame.width*scale)),max(2,int(frame.height*scale))
                    pixels=frame.reformat(width=width,height=height,format='rgb24').to_ndarray()
                    header=f'P6\n{width} {height}\n255\n'.encode('ascii')
                    image=tk.PhotoImage(data=header+pixels.tobytes(),format='PPM')
                    photo.configure(image=image,text='')
                    photo.image=image
                    if first:
                        self.shown()
                        first=False
                root.after(50,paint)

            root.after(0,paint)
            root.mainloop()
        except (OSError,RuntimeError,tk.TclError):
            if root:
                try:root.destroy()
                except tk.TclError:pass
        finally:
            self.finish.set()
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
