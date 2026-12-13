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
STARTUP_LIMIT = 10.6
MODE_BYTES = {'auto': b'A', 'night': b'N', 'off': b'O'}
BYTE_MODES = {value: key for key, value in MODE_BYTES.items()}


def open_windows_camera(backend):
    import cv2
    api = cv2.CAP_DSHOW if backend == 'dshow' else cv2.CAP_MSMF
    camera = cv2.VideoCapture(0, api)
    try:
        if not camera.isOpened():
            raise OSError('open')
        # The integrated camera delivers 1280x720, including in low light.
        # Each DirectShow set can restart the Windows Frame Server. Never
        # cycle through unsupported modes or throw a working stream away.
        width, height = int(camera.get(3)), int(camera.get(4))
        if width < 1280 or height < 720 or width*height > MAX_PIXELS:
            if backend == 'dshow':
                camera.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*'MJPG'))
            camera.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
            camera.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
        fps = camera.get(cv2.CAP_PROP_FPS)
        if backend == 'dshow' and fps not in (30, 60):
            camera.set(cv2.CAP_PROP_FPS, 30)
        return camera, 60 if camera.get(cv2.CAP_PROP_FPS) >= 55 else 30
    except BaseException:
        camera.release()
        raise


def run_device():
    # The host passes a random per-attempt memory name via an anonymous pipe.
    # An ad-hoc launch without a host cannot start a capture.
    name = sys.stdin.buffer.readline(100).decode('ascii').strip()
    if not name.startswith('Local\\diannow-camera-') or sys.argv[1] not in ('dshow', 'msmf'):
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
            if not released.wait(1.2):
                os._exit(3)
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    os.environ['OPENCV_VIDEOIO_MSMF_ENABLE_HW_TRANSFORMS'] = '0'
    import cv2
    import numpy as np
    from camera_lens import widest_lens
    from camera_low_light import LowLight
    cv2.setNumThreads(4)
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
            camera, fps = open_windows_camera(sys.argv[1])
            phase = 'first'
            with ExitStack() as settings:
                enhance = LowLight(settings.enter_context(widest_lens(camera)))
                settings.callback(enhance.restore)
                missing_since = None
                while not stopped.is_set():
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
                    h,w = pixels.shape[:2]
                    if h%2 or w%2:
                        pixels=cv2.copyMakeBorder(pixels,0,h%2,0,w%2,cv2.BORDER_REPLICATE)
                        h,w=pixels.shape[:2]
                    if h*w>MAX_PIXELS:
                        raise OSError('format')
                    # Do not reuse the single slot until the host owns its copy.
                    enhance.set_mode(mode_state[0])
                    target = np.ndarray((h,w,4), dtype=np.uint8, buffer=memory)
                    cv2.cvtColor(enhance.enhance(pixels,now),cv2.COLOR_BGR2BGRA,dst=target)
                    del target
                    emit(w=w,h=h,fps=fps,at=now)
                    phase = 'stream'
                    if not ack.wait(2):
                        break
                    ack.clear()
    except (OSError,cv2.error,ValueError,RuntimeError):
        if not stopped.is_set():
            with suppress(OSError):
                emit(error=phase)
        return 1
    finally:
        if camera is not None:
            with suppress(cv2.error):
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
            sys.executable,'-B','-u',str(Path(__file__).resolve()),backend,
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,limit=1024)
        def write_mode(mode):
            code = MODE_BYTES.get(mode)
            if code and proc.stdin and not proc.stdin.is_closing():
                with suppress(OSError, ConnectionError):
                    proc.stdin.write(code)
        try:
            if stopped.done():
                return 'closed'
            proc.stdin.write((name+'\n').encode('ascii'))
            if mode_control is not None:
                mode_control.attach_mode_writer(write_mode)
                write_mode(mode_control.night_mode)
            first = True
            while not stopped.done():
                read = asyncio.create_task(proc.stdout.readline())
                try:
                    timeout = max(.01, limit-(time.perf_counter()-started)) if first else 2.4
                    await asyncio.wait((read,stopped),timeout=timeout,return_when=asyncio.FIRST_COMPLETED)
                    if stopped.done():
                        return 'closed'
                    if not read.done():
                        return 'first_timeout' if first else 'frame_timeout'
                    line = read.result()
                finally:
                    if not read.done():
                        read.cancel()
                if not line:
                    return 'worker_exit'
                message = json.loads(line)
                if message.get('error') in ('open','first','stream'):
                    return message['error']
                w,h,fps,stamp = (message[k] for k in ('w','h','fps','at'))
                if not (2<=w<=4096 and 2<=h<=4096 and w*h<=MAX_PIXELS and fps in (30,60)):
                    return 'format'
                # The encoder may retain a frame across subsequent reads.
                pixels = np.ndarray((h,w,4), dtype=np.uint8, buffer=memory).copy()
                proc.stdin.write(b'+')
                if first:
                    event('first',backend=backend,width=w,height=h,targetFps=fps,
                          firstMs=round((time.perf_counter()-started)*1000))
                    first = False
                publish(pixels,fps,stamp)
            return 'closed'
        except (ValueError,KeyError,OSError,ConnectionError):
            return 'worker_io'
        finally:
            if mode_control is not None:
                mode_control.attach_mode_writer(None)
            proc.stdin.close()
            try:
                await asyncio.wait_for(proc.wait(), .7)
            except asyncio.TimeoutError:
                with suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()


if __name__ == '__main__':
    raise SystemExit(run_device())
