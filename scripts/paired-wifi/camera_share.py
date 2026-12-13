"""Optional two-way camera stream, independent of desktop capture."""
import asyncio
from fractions import Fraction
import json
import threading
import time

import av
from aiortc import MediaStreamTrack
from aiortc.mediastreams import MediaStreamError

CAMERA_FPS = 30
RECOVERY_STARTING_DETAIL = 'Windows 正在恢复摄像头服务…'


class CameraSource:
    """One disposable driver for all authorized camera viewers on this host."""
    def __init__(self, reader=None, diag=None, light=None):
        from camera_device import read_stream
        self.reader = reader or read_stream
        self.diag = diag
        self.tracks = set()
        self.worker = None
        self.finished = None
        self.preferred = 'dshow'
        self.light = light
        self.light_owner = None
        self.light_feedback = None
        self._light_state = 0
        self.night_mode = 'auto'
        self._mode_writer = None
        self._last_closed = 0.0
        self._bad_teardown_at = None
        self.starting_detail = None

    def attach_mode_writer(self, writer):
        self._mode_writer = writer

    def set_night_mode(self, mode):
        if mode not in ('auto', 'night', 'off'):
            return self.night_mode
        self.night_mode = mode
        if self._mode_writer is not None:
            self._mode_writer(mode)
        return self.night_mode

    def report(self, phase, **fields):
        if self.diag:
            self.diag('camera_capture', phase=phase, **fields)

    def _report_light(self, on, ok=1):
        state = 1 if on else 0
        ok_code = 1 if ok else 0
        if state == self._light_state and ok_code == 1:
            return
        self._light_state = state
        self.report('light', on=state, ok=ok_code)

    def set_light(self, track, enabled, callback):
        if not enabled:
            if self.light_owner is track:
                self.light_owner = self.light_feedback = None
                self.light.stop()
                self._report_light(0, 1)
            callback('off')
            return
        if not self.light or track not in self.tracks or not track.enabled or not track.announced:
            callback('error','请先等待电脑摄像头出画。')
            return
        if self.light_owner is not None:
            callback('on' if self.light_owner is track else 'error',
                     None if self.light_owner is track else '另一台设备正在使用屏幕补光。')
            return
        def status(state, detail=None):
            if self.light_feedback is not status:
                return
            if state == 'on':
                self._report_light(1, 1)
            elif state in ('off','error'):
                self.light_owner = self.light_feedback = None
                self._report_light(0, 0 if state == 'error' else 1)
            callback(state,detail)
        self.light_owner, self.light_feedback = track, status
        try:
            self.light.start(status)
        except (OSError, RuntimeError):
            status('error','电脑屏幕补光启动失败。')

    def stop_light(self, track):
        if self.light_owner is track:
            feedback = self.light_feedback
            self.light.stop()
            feedback('off')

    def subscribe(self, track):
        self.tracks.add(track)
        self.ensure_worker()

    def unsubscribe(self, track):
        self.tracks.discard(track)
        self.stop_light(track)
        if not self.tracks and self.finished is not None and not self.finished.done():
            self.finished.set_result(None)

    def ensure_worker(self):
        if self.tracks and self.worker is None:
            self.finished = asyncio.get_running_loop().create_future()
            self.worker = asyncio.create_task(self.run(self.finished))

    async def _wait(self, finished, timeout):
        if timeout > 0 and not finished.done():
            await asyncio.wait((finished,), timeout=timeout)

    def _notify_starting(self, detail):
        self.starting_detail = detail
        for track in tuple(self.tracks):
            track.notify_starting(detail)

    async def run(self, finished):
        from camera_device import (
            FALLBACK_LIMIT, PREFERRED_LIMIT, RECOVERY_HINT_TTL,
            RECOVERY_LIMIT, RECOVERY_WAIT_FROM_TEARDOWN, REOPEN_COOLDOWN,
            RETRY_PAUSE, STARTUP_LIMIT, TIMEOUT_CLEANUP,
            read_stream as default_reader,
        )
        cancelled = False
        try:
            start = time.perf_counter()
            bad_teardown_at = self._bad_teardown_at
            if bad_teardown_at is not None and not (0.0 <= start - bad_teardown_at <= RECOVERY_HINT_TTL):
                self._bad_teardown_at = None
                bad_teardown_at = None
            if self._last_closed:
                cooldown = REOPEN_COOLDOWN - (start - self._last_closed)
                if cooldown > .01:
                    self.report('cooldown', waitMs=round(cooldown * 1000))
                    await self._wait(finished, cooldown)
                    if finished.done() or not self.tracks:
                        return
            deadline = start + STARTUP_LIMIT
            last_good = None
            recoveries = 0
            attempts = 0
            backend = self.preferred

            async def run_attempt(active_backend, limit, recovery=False):
                nonlocal last_good
                streamed = False
                def publish(pixels, fps, stamp):
                    nonlocal last_good, streamed
                    if finished.done() or finished is not self.finished or not self.tracks:
                        return
                    streamed = True
                    last_good = time.perf_counter()
                    self.preferred = active_backend
                    self._bad_teardown_at = None
                    self.starting_detail = None
                    for track in tuple(self.tracks):
                        track.publish(pixels, fps, stamp)
                def on_event(phase, **fields):
                    if phase == 'teardown' and streamed:
                        if fields.get('abnormal') or fields.get('killed') or fields.get('exitCode') == 3:
                            self._bad_teardown_at = time.perf_counter()
                        else:
                            self._bad_teardown_at = None
                    if phase == 'cadence':
                        fields['lightOn'] = self._light_state
                    self.report(phase, **fields)
                opening_fields = {'backend': active_backend, 'attempt': attempts, 'limitMs': round(limit * 1000)}
                if recovery:
                    opening_fields['recovery'] = True
                self.report('opening', **opening_fields)
                try:
                    if self.reader is default_reader:
                        return await self.reader(active_backend, limit, finished, publish, on_event, mode_control=self)
                    return await self.reader(active_backend, limit, finished, publish, on_event)
                except (OSError, RuntimeError, MemoryError) as exc:
                    return type(exc).__name__

            while not finished.done() and self.tracks:
                remaining = deadline - time.perf_counter()
                budget = remaining - TIMEOUT_CLEANUP
                if budget < .5 or attempts >= 3:
                    break
                attempts += 1
                cap = PREFERRED_LIMIT if backend == self.preferred or backend == 'dshow' else FALLBACK_LIMIT
                limit = min(cap, budget)
                reason = await run_attempt(backend, limit)
                if finished.done() or not self.tracks:
                    return
                self.report('retry', backend=backend, reason=reason, elapsedMs=round((time.perf_counter()-start)*1000))
                if last_good is not None:
                    for track in tuple(self.tracks):
                        self.stop_light(track)
                        track.announced = False
                        track.frame = None
                        if track.request_keyframe:
                            track.request_keyframe()
                    if last_good - start > 30:
                        recoveries = 0
                    recoveries += 1
                    if recoveries > 2:
                        break
                    start = time.perf_counter()
                    deadline = start + STARTUP_LIMIT
                    attempts, last_good = 0, None
                    backend = self.preferred
                else:
                    backend = 'msmf' if backend == 'dshow' else 'dshow'
                    if attempts >= 3 or deadline - time.perf_counter() - TIMEOUT_CLEANUP < .5:
                        break
                await self._wait(finished, RETRY_PAUSE)

            if not finished.done() and self.tracks and bad_teardown_at is not None and recoveries == 0:
                self._notify_starting(RECOVERY_STARTING_DETAIL)
                wait = max(0.0, bad_teardown_at + RECOVERY_WAIT_FROM_TEARDOWN - time.perf_counter())
                self.report('recovery_wait', waitMs=round(wait * 1000),
                            elapsedMs=round((time.perf_counter()-start)*1000))
                if wait > 0:
                    await self._wait(finished, wait)
                if finished.done() or not self.tracks:
                    return
                self._bad_teardown_at = None
                attempts += 1
                reason = await run_attempt('dshow', RECOVERY_LIMIT, recovery=True)
                if finished.done() or not self.tracks:
                    return
                self.report('retry', backend='dshow', reason=reason,
                            elapsedMs=round((time.perf_counter()-start)*1000), recovery=True)

            if not finished.done() and self.tracks:
                self.report('failed', elapsedMs=round((time.perf_counter()-start)*1000))
                for track in tuple(self.tracks):
                    track.failed()
        except asyncio.CancelledError:
            cancelled = True
            raise
        except Exception as error:
            self.report('exception', reason=type(error).__name__)
            if not finished.done():
                for track in tuple(self.tracks):
                    track.failed()
        finally:
            self.starting_detail = None
            if not finished.done():
                finished.set_result(None)
            self._last_closed = time.perf_counter()
            self.finished = self.worker = None
            self.report('closed')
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

    def notify_starting(self,detail):
        if self.enabled and not self.announced and self.feedback:
            self.feedback('starting',detail)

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
        if enabled and not self.announced:
            if self.source.starting_detail:
                feedback('starting',self.source.starting_detail)
            else:
                feedback('starting')
        else:
            feedback('on' if enabled else 'off')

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
        self.announced=False
        self.frame=None
        self.source.unsubscribe(self)
        if self.feedback:self.feedback('error','摄像头重新打开后仍未出画。请检查镜头遮挡、设备占用和 Windows 相机权限后重试。')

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
        self.announced=False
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
