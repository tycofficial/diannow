"""Small private messages between the session loop and its disposable video worker."""
import json
import struct

class NoFirstFrame(RuntimeError):
    """A capture API completed without a frame. The same source can be retried."""


HEADER = struct.Struct("!cIIIQ")
MAX = 8388608


def payload(kind, epoch, body=b"", sequence=0, tick=0):
    if isinstance(body, dict):
        body = json.dumps(body,ensure_ascii=True,allow_nan=False,separators=(",",":")).encode("ascii")
    return HEADER.pack(kind, epoch, len(body), sequence, tick)+body


async def receive(reader):
    kind,epoch,length,sequence,tick = HEADER.unpack(await reader.readexactly(HEADER.size))
    if length>MAX:
        raise ValueError("视频帧超出限制")
    data = await reader.readexactly(length)
    return kind,epoch,sequence,tick,data


async def command_lines(fd):
    """Release the worker immediately even when the input pipe is idle.

    An executor readline can hold asyncio.run open indefinitely on Windows.
    Raw pipe reads here own no Python buffered-file lock. Only the daemon
    may block on the pipe, and it cannot outlive the disposable process.
    """
    import asyncio
    import os
    import threading
    from concurrent.futures import CancelledError

    loop = asyncio.get_running_loop()
    queue = asyncio.Queue(4)
    stopped = threading.Event()

    def pump():
        try:
            while not stopped.is_set():
                try:
                    data = os.read(fd,16384)
                except OSError:
                    data = b""
                if stopped.is_set():
                    return
                enqueue = queue.put(data)
                try:
                    pending = asyncio.run_coroutine_threadsafe(enqueue,loop)
                except RuntimeError:
                    enqueue.close()
                    return
                pending.result()
                if not data:
                    return
        except (RuntimeError,CancelledError):
            return

    threading.Thread(target=pump,daemon=True,name="Diannow-VideoPipe").start()
    tail = b""
    try:
        while block:=await queue.get():
            *lines,tail = (tail+block).split(b"\n")
            if len(tail)>32768 or any(len(item)>32768 for item in lines):
                raise ValueError("视频配置超长")
            for line in lines:
                yield line
    finally:
        stopped.set()
