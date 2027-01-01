"""48 kHz Opus audio. Callbacks move bytes only; no format changes on the real-time thread."""
from __future__ import annotations

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction

import av
from aiortc import MediaStreamTrack
from aiortc.mediastreams import MediaStreamError
from .playout import Marks

CLOCK = Fraction(1,48000)
SAMPLES = 960
STRIDE = 4
UNIT = STRIDE*SAMPLES


class Cushion:
    """Frame aligned jitter buffer. Priming and starvation are separate states."""
    def __init__(self, periods=3):
        self.content = bytearray()
        self.minimum = periods*UNIT
        self.ceiling = self.minimum+UNIT*15
        self.priming = True
        self.tail = None
        self.starved = self.skipped = 0
        self.expected = None
        self.gaps = self.missing = 0
        self.lock = threading.Lock()

    def clear(self):
        with self.lock:
            self.content.clear()
            self.expected = None
            self.tail = None
            self.priming = True

    def put(self, data, stamp=None):
        if not data or len(data)%STRIDE:
            return
        with self.lock:
            # Incoming decoded audio may skip an entire RTP packet. Preserve
            # its time slot with a short, smoothed gap instead of losing one
            # queue period on every drop and re-priming the whole microphone.
            if stamp is not None and self.expected is not None:
                gap = stamp-self.expected
                if 2 < gap <= SAMPLES*6 and not self.priming:
                    room = self.ceiling-len(self.content)-len(data)
                    length = min(gap,max(0,room//STRIDE))*STRIDE
                    if length:
                        previous = self.content[-STRIDE:] if self.content else self.tail
                        self.content.extend(self.bridge(previous,bytes(length)))
                        data = self.bridge(bytes(STRIDE),data)
                        self.gaps += 1
                        self.missing += length//STRIDE
            self.expected = None if stamp is None else stamp+len(data)//STRIDE
            self.content.extend(data)
            if len(self.content)>self.ceiling:
                del self.content[:len(self.content)-self.minimum]
                self.skipped += 1
                self.priming = True

    @staticmethod
    def bridge(previous, frame):
        # Smooth only the first 2 ms after a discontinuity. No modification in
        # the steady state, no audio allocation beyond this block, no clipping.
        if not previous or len(frame)<2*STRIDE:
            return frame
        count = min(96,len(frame)//STRIDE)
        samples = bytearray(frame[:count*STRIDE])
        channels = memoryview(samples).cast("h")
        last = memoryview(previous).cast("h")
        for i in range(count):
            for channel in (0,1):
                index = 2*i+channel
                channels[index] = (last[channel]*(count-1-i)+channels[index]*i)//(count-1)
        return bytes(samples)+frame[count*STRIDE:]

    def take(self, n=UNIT, *, marks=None):
        with self.lock:
            available = len(self.content)
            if marks is not None:
                # The producer can fill or trim the FIFO between two reads.
                # Time exactly the block returned under this same lock.
                if available<n or self.priming:
                    marks.reset()
                else:
                    marks.next = time.perf_counter()-available/(48000*STRIDE)
            if available<n or (self.priming and available<self.minimum):
                if self.priming:
                    return bytes(n)
                self.starved += 1
                self.priming = True
                frame = self.bridge(self.tail,bytes(n))
                self.tail = bytes(STRIDE)
                return frame
            frame = bytes(self.content[:n])
            del self.content[:n]
            if self.priming:
                frame = self.bridge(self.tail,frame)
                self.priming = False
            self.tail = frame[-STRIDE:]
            return frame


# PortAudio initializes Windows COM on the thread of its first PyAudio
# instance. Other simultaneous instances share that initialization. Run only
# open/close here so streams live and terminate on their owning thread. Audio
# callbacks, transport, video and device routing do not wait on this queue.
_DEVICE_THREAD = ThreadPoolExecutor(max_workers=1,thread_name_prefix="DiannowAudio")


async def device_call(operation):
    return await asyncio.get_running_loop().run_in_executor(_DEVICE_THREAD,operation)


class Port:
    """A stream stays open only while a paired browser actually needs it."""
    creating = threading.RLock()

    def __init__(self, role, allowed):
        self.role,self.allowed = role,allowed
        self.data = Cushion(4 if role=="desktop" else 10 if role=="mic" else 7)
        self.driver = self.stream = None
        self.last_tick = 0.
        self.stopping = False
        self.underruns = 0

    def open(self):
        import pyaudiowpatch as pa
        with self.creating:
            if self.stopping or not self.allowed():
                raise PermissionError()
            self.driver = pa.PyAudio()
            try:
                self._start(pa)
            except Exception:
                self.close()
                raise

    def _start(self, pa):
        read = self.role=="desktop"
        api = self.driver.get_host_api_info_by_type(pa.paWASAPI)["index"]
        choices = []
        for device in self.driver.get_device_info_generator():
            name = device["name"].casefold()
            if device["hostApi"]!=api or device.get("isLoopbackDevice"):
                continue
            if device["maxInputChannels" if read else "maxOutputChannels"]<2:
                continue
            if int(device["defaultSampleRate"])!=48000:
                continue
            if read and "hi-fi cable output" in name:
                choices.append(device["index"])
            if self.role=="mic" and "vb-audio virtual cable" in name and "16 ch" not in name:
                choices.append(device["index"])
            if self.role=="speaker" and ("realtek" in name and any(k in name for k in ("speaker","扬声器"))):
                choices.append(device["index"])
        if not choices:
            raise RuntimeError("找不到支持 48 kHz 的指定音频设备")

        def transfer(data,count,stamp,status):
            if self.stopping:
                return None,pa.paComplete
            self.last_tick = time.monotonic()
            if status:
                self.underruns += 1
            permitted = self.allowed()
            if read:
                if permitted:
                    self.data.put(data)
                return None,pa.paContinue
            return self.data.take(count*STRIDE) if permitted else bytes(count*STRIDE),pa.paContinue

        opts = {"input_device_index" if read else "output_device_index":choices[0]}
        self.last_tick = time.monotonic()
        self.stream = self.driver.open(format=pa.paInt16,channels=2,rate=48000,input=read,output=not read,
                                       frames_per_buffer=SAMPLES,stream_callback=transfer,**opts)

    def close(self):
        self.stopping = True
        with self.creating:
            if self.stream:
                try:
                    self.stream.close()
                except Exception:
                    pass
                self.stream = None
            if self.driver:
                self.driver.terminate()
                self.driver = None
        self.data.clear()


class Audio(MediaStreamTrack):
    kind = "audio"

    def __init__(self, router, owner, allowed, port=Port, *, speaker_allowed=lambda: False):
        super().__init__()
        self.router,self.owner,self.allowed = router,owner,allowed
        self.factory = port
        self.speaker_allowed = speaker_allowed
        self.ready = asyncio.Event()
        self.output = None
        self.input = None
        self.origin = time.perf_counter()
        self.marks = Marks()
        self.deadline = 0.
        self.pts = -SAMPLES
        self.gate = asyncio.Lock()
        self.disposed = False
        self.reader = None
        self.last_mic = 0.
        self.retries = 0

    async def set(self, role, active, *, restart=None):
        if role not in ("desktop","mic","speaker"):
            raise ValueError()
        output = role=="desktop"
        async with self.gate:
            now = self.output if output else self.input
            if restart and now is not restart:
                return
            if not active and now and role!=now.role:
                return
            def allowed():
                return (not self.disposed and self.allowed() and
                        (role!="speaker" or self.speaker_allowed()))
            if active and now and now.role==role and allowed() and not restart:
                return
            if now:
                if output:
                    self.output = None
                    self.marks.reset()
                    self.ready.clear()
                else:
                    self.input = None
                await device_call(now.close)
                if now.role!="speaker":
                    await asyncio.to_thread(self.router.release,self.owner,int(not output))
            if not active:
                return
            if not allowed():
                raise PermissionError()
            flow = int(not output)
            device = self.factory(role,allowed)
            try:
                if role!="speaker":
                    await asyncio.to_thread(self.router.request,self.owner,flow)
                try:
                    await device_call(device.open)
                except OSError as exc:
                    # Only a fresh desktop capture may retry. Keep this viewer's
                    # cable lease while the first device instance is disposed.
                    if not output or restart or isinstance(exc,PermissionError) or not allowed():
                        raise
                    await device_call(device.close)
                    device = None
                    await asyncio.sleep(.16)
                    if not allowed():
                        raise PermissionError()
                    device = self.factory(role,allowed)
                    await device_call(device.open)
                if not allowed():
                    raise PermissionError()
            except BaseException:
                try:
                    if device is not None:
                        await device_call(device.close)
                finally:
                    if role!="speaker":
                        await asyncio.to_thread(self.router.release,self.owner,flow)
                raise
            if output:
                self.output = device
                self.deadline = 0.
                self.ready.set()
            else:
                self.input = device

    def listen(self, track):
        if not self.reader:
            self.reader = asyncio.create_task(self.consume(track))

    async def consume(self, track):
        converter = previous = None
        while not self.disposed:
            try:
                sample = await track.recv()
            except MediaStreamError:
                break
            device = self.input
            if not device or not self.allowed() or (device.role=="speaker" and not self.speaker_allowed()):
                converter = previous = None
                continue
            try:
                key = (device,sample.format.name,sample.layout.name,sample.sample_rate)
                if previous!=key:
                    converter = av.AudioResampler(format="s16",layout="stereo",rate=48000)
                    previous = key
                for part in converter.resample(sample):
                    pts = round(part.pts*part.time_base*48000) if part.pts is not None and part.time_base else None
                    device.data.put(bytes(part.planes[0])[:part.samples*STRIDE],pts)
                    self.last_mic = time.monotonic()
            except (ValueError,av.FFmpegError):
                converter = previous = None
                continue

    async def recv(self):
        self.marks.sent()
        while self.readyState=="live" and not self.disposed:
            await self.ready.wait()
            if self.disposed:
                break
            now = time.perf_counter()
            if self.deadline>now:
                await asyncio.sleep(self.deadline-now)
            dev = self.output
            if not dev or not self.allowed():
                if self.output is None:
                    self.ready.clear()
                else:
                    await asyncio.sleep(.04)
                continue
            if not dev.data.priming and len(dev.data.content)<UNIT:
                # The WASAPI producer can wake one tick late. Give the same
                # source one block of slack before inserting silence. Only
                # the outgoing audio coroutine sleeps, never the callback.
                end = time.perf_counter()+.020
                while len(dev.data.content)<UNIT and time.perf_counter()<end:
                    await asyncio.sleep(.005)
                    if self.disposed or self.output is not dev or not self.allowed():
                        break
                if self.disposed or self.output is not dev or not self.allowed():
                    continue
                if len(dev.data.content)>=UNIT:
                    self.deadline = max(self.deadline,time.perf_counter())
            now = time.perf_counter()
            if not self.deadline or now-self.deadline>1.:
                self.deadline = now
                self.pts = max(self.pts,round((now-self.origin)/.02)*SAMPLES-SAMPLES)
            elif now-self.deadline>.06:
                # Limit the burst after a scheduling stall. Do not introduce
                # missing RTP samples while PCM is still waiting in the FIFO.
                self.deadline = now-.04
            surplus = (len(dev.data.content)-dev.data.minimum)//UNIT
            refill = .0002 if surplus < -1 and not dev.data.priming else 0.
            self.deadline += .02+refill-min(.003,max(0,surplus-1)*.0007)
            frame = av.AudioFrame(format="s16",layout="stereo",samples=SAMPLES)
            frame.planes[0].update(dev.data.take(marks=self.marks))
            frame.sample_rate,frame.time_base = 48000,CLOCK
            self.pts += SAMPLES
            frame.pts = self.pts
            return frame
        raise MediaStreamError

    def report(self):
        def describe(device):
            if not device:
                return None
            return dict(role=device.role,starved=device.data.starved,overruns=device.data.skipped,
                        errors=device.underruns,gaps=device.data.gaps,missingMs=round(device.data.missing/48),
                        queueMs=round(len(device.data.content)/192))
        return dict(audio=describe(self.output),microphone=describe(self.input))

    async def inspect(self):
        for port in (self.output,self.input):
            if port and time.monotonic()-port.last_tick>2.4:
                self.retries += 1
                role = port.role
                restart = role!="speaker" and self.allowed() and self.retries<=3
                await self.set(role,restart,restart=port)

    async def pause(self):
        await asyncio.gather(*(self.set(role,False) for role in ("desktop","mic","speaker")),return_exceptions=True)

    async def close(self):
        self.disposed = True
        self.ready.set()
        if self.reader:
            self.reader.cancel()
            await asyncio.gather(self.reader,return_exceptions=True)
        await self.pause()
        self.stop()
