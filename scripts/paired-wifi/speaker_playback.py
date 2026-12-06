"""Play audio on the actual Windows render endpoint selected for this request."""
import asyncio
import ctypes as c
from contextlib import contextmanager, suppress
from ctypes import wintypes as w
from itertools import chain
from math import ceil, isfinite
import threading
from time import monotonic

import av
import numpy as np

from audio_routing import CoreAudio, GUID, call, endpoints, release


FORMATS = {
    'wav': 'wav', 'wave': 'wav', 'x-wav': 'wav', 'x-pn-wav': 'wav', 'vnd.wave': 'wav',
    'flac': 'flac', 'x-flac': 'flac',
    'mpeg': 'mp3', 'mp3': 'mp3', 'x-mp3': 'mp3', 'mpga': 'mp3',
    'mp4': 'mov', 'mov': 'mov', 'quicktime': 'mov', 'm4a': 'mov', 'x-m4a': 'mov', 'm4b': 'mov',
    'aacp': 'aac', 'aac': 'aac', 'adts': 'aac',
    'ogg': 'ogg', 'oga': 'ogg', 'opus': 'ogg',
    'webm': 'matroska', 'mka': 'matroska', 'x-matroska': 'matroska',
    'aiff': 'aiff', 'aif': 'aiff', 'aifc': 'aiff', 'x-aiff': 'aiff',
    'caf': 'caf', 'x-caf': 'caf', 'wma': 'asf', 'x-ms-wma': 'asf',
}
VIRTUAL_OUTPUTS = ('virtual', 'cable input', 'vb-audio', 'voicemeeter', 'loopback',
                   'remote audio', 'steam streaming', '虚拟', '远程音频')
SPEAKER_NAMES = ('speaker', 'headphone', 'headset', '扬声器', '耳机')
CHANNELS = ('FL', 'FR', 'FC', 'LFE', 'BL', 'BR', 'FLC', 'FRC', 'BC',
            'SL', 'SR', 'TC', 'TFL', 'TFC', 'TFR', 'TBL', 'TBC', 'TBR')
MMDEVICE_ENUMERATOR_CLSID = 'bcde0395-e52f-467c-8e3d-c4579291692e'
IMMDEVICE_ENUMERATOR = 'a95664d2-9614-4f35-a746-de8db63617e6'
ENDPOINT_VOLUME = '5cdf2c82-841e-4546-9722-0cf74078229a'
AUDIO_CLIENT = '1cb9ad4c-dbfa-4c32-b178-c2f568a703b2'
RENDER_CLIENT = 'f294acfc-3146-4483-a7bf-addca7c260e2'
SESSION_VOLUME = '87ce5498-68d6-44e5-9215-6da47ef883d8'
PCM = bytes(GUID('00000001-0000-0010-8000-00aa00389b71'))
FLOAT = bytes(GUID('00000003-0000-0010-8000-00aa00389b71'))
PLAYER_LIMIT = 512 * 1024 * 1024
MAX_SEEK_SECONDS = 24 * 60 * 60


class SpeakerError(ValueError):
    pass


def audio_format(value):
    if not isinstance(value, str) or len(value) > 160:
        raise SpeakerError('无法识别音频格式。')
    hint = value.partition(';')[0].strip().lower()
    hint = hint.removeprefix('audio/').removeprefix('video/').removeprefix('application/').lstrip('.')
    demuxer = FORMATS.get(hint)
    if demuxer is None:
        raise SpeakerError('请选择 WAV、FLAC、MP3、M4A、AAC、OGG 或 WebM 音频。')
    return demuxer


class SpeakerCoreAudio(CoreAudio):
    def _initialize(self):
        # Playback only needs public MMDevice COM interfaces.
        self.enumerator = self.create(MMDEVICE_ENUMERATOR_CLSID, IMMDEVICE_ENUMERATOR)


def select_speakers(core):
    devices = [(name, key) for name, key in endpoints(0)
               if not any(term in name.lower() for term in VIRTUAL_OUTPUTS)]
    if not devices:
        raise SpeakerError('电脑没有可用的实体扬声器。')
    by_id = {key.casefold(): (name, key) for name, key in devices}
    for role in (1, 0, 2):
        try:
            selected = by_id.get(core.default(0, role).casefold())
        except OSError:
            continue
        if selected:
            return selected
    return next((device for device in devices if any(name in device[0].lower() for name in SPEAKER_NAMES)), devices[0])


@contextmanager
def exclusive_playback():
    """Prevent two viewers or two rolling hosts sharing the same speakers."""
    kernel = c.WinDLL('kernel32', use_last_error=True)
    create = kernel.CreateMutexW
    create.argtypes = [c.c_void_p, w.BOOL, w.LPCWSTR]
    create.restype = w.HANDLE
    wait = kernel.WaitForSingleObject
    wait.argtypes = [w.HANDLE, w.DWORD]
    wait.restype = w.DWORD
    kernel.ReleaseMutex.argtypes = [w.HANDLE]
    kernel.CloseHandle.argtypes = [w.HANDLE]
    lock = create(None, False, r'Local\DIANNOW.Speakers')
    if not lock:
        raise c.WinError(c.get_last_error())
    try:
        state = wait(lock, 0)
        if state == 258:  # WAIT_TIMEOUT
            raise SpeakerError('电脑正在播放另一段音频，请稍后再试。')
        if state not in (0, 128):  # signaled or abandoned
            raise c.WinError(c.get_last_error())
        try:
            yield
        finally:
            kernel.ReleaseMutex(lock)
    finally:
        kernel.CloseHandle(lock)


class MixFormat(c.Structure):
    _pack_ = 1
    _fields_ = [('tag', w.WORD), ('channels', w.WORD), ('rate', w.DWORD),
                ('bytes_per_second', w.DWORD), ('align', w.WORD), ('bits', w.WORD), ('extra', w.WORD)]


class ExtensibleFormat(c.Structure):
    _pack_ = 1
    _fields_ = [('base', MixFormat), ('valid_bits', w.WORD), ('mask', w.DWORD), ('subformat', GUID)]


def describe_mix(pointer):
    mix = c.cast(pointer, c.POINTER(MixFormat)).contents
    kind, layout = {1: PCM, 3: FLOAT}.get(mix.tag), f'{mix.channels}c'
    if mix.tag == 0xfffe and mix.extra >= 22:
        extra = c.cast(pointer, c.POINTER(ExtensibleFormat)).contents
        kind = bytes(extra.subformat)
        names = [name for index, name in enumerate(CHANNELS) if extra.mask & 1 << index]
        if len(names) == mix.channels:
            layout = '+'.join(names)
    names = {PCM: {8: 'u8', 16: 's16', 24: 's32', 32: 's32'}, FLOAT: {32: 'flt', 64: 'dbl'}}
    sample = names.get(kind, {}).get(mix.bits)
    if not sample or not 1 <= mix.channels <= 32 or not mix.rate or mix.align != mix.channels * (mix.bits // 8):
        raise SpeakerError('Windows 扬声器使用了无法播放的输出格式。')
    return sample, layout, mix.rate, mix.align, mix.bits == 24


@contextmanager
def loud_endpoint(volume):
    old_level, old_mute = c.c_float(), w.BOOL()
    get_level = call(volume, 9, c.POINTER(c.c_float))
    get_mute = call(volume, 15, c.POINTER(w.BOOL))
    set_level = call(volume, 7, c.c_float, c.POINTER(GUID))
    set_mute = call(volume, 14, w.BOOL, c.POINTER(GUID))
    get_level(c.byref(old_level))
    get_mute(c.byref(old_mute))
    changed_level = changed_mute = False
    event = GUID('2cea3f14-4250-43f8-bffd-2926d0881a59')
    try:
        if old_level.value < .9999:
            set_level(1.0, c.byref(event))
            changed_level = True
        if old_mute.value:
            set_mute(False, c.byref(event))
            changed_mute = True
        yield
    finally:
        # Restore the fields we changed if Windows still has our values.
        # A local adjustment made during playback takes priority.
        failed = False
        if changed_mute:
            current = w.BOOL()
            try:
                get_mute(c.byref(current))
                if not current.value:
                    set_mute(True, c.byref(event))
            except OSError:
                failed = True
        if changed_level:
            current = c.c_float()
            try:
                get_level(c.byref(current))
                if current.value >= .9999:
                    set_level(old_level.value, c.byref(event))
            except OSError:
                failed = True
        if failed:
            raise SpeakerError('电脑未能恢复扬声器原来的音量。')


class WindowsSpeaker:
    def __init__(self):
        self.core = SpeakerCoreAudio()
        self.device = self.client = self.render = self.volume = self.session = None
        self.started = False
        self.gain = None
        self.written = 0
        mix = c.c_void_p()
        free_mix = self.core.ole.CoTaskMemFree
        free_mix.argtypes = [c.c_void_p]
        free_mix.restype = None
        try:
            self.name, selected = select_speakers(self.core)
            self.device = self.core.device(selected)
            self.client = self.core.activate(self.device, AUDIO_CLIENT)
            call(self.client, 8, c.POINTER(c.c_void_p))(c.byref(mix))
            self.sample, self.layout, self.rate, self.align, self.packed24 = describe_mix(mix)
            # Shared mode at the endpoint's own format and sample rate.
            session_id = GUID('29a079fe-521c-4f63-af2e-e7cf5dd9ed8e')
            call(self.client, 3, c.c_int, w.DWORD, c.c_int64, c.c_int64, c.c_void_p, c.POINTER(GUID))(
                0, 0x80000, 450000, 0, mix, c.byref(session_id))  # NOPERSIST
            buffer_frames, latency = w.UINT(), c.c_int64()
            call(self.client, 4, c.POINTER(w.UINT))(c.byref(buffer_frames))
            self.capacity = buffer_frames.value
            call(self.client, 5, c.POINTER(c.c_int64))(c.byref(latency))
            self.latency = latency.value / 10_000_000
            self.render = self.service(RENDER_CLIENT)
            self.session = self.service(SESSION_VOLUME)
            self.set_gain(1.0)
            call(self.session, 5, w.BOOL, c.POINTER(GUID))(False, None)
            self.volume = self.core.activate(self.device, ENDPOINT_VOLUME)
            self.audio_resampler = av.AudioResampler(format=self.sample, layout=self.layout, rate=self.rate)
        except BaseException:
            self.close()
            raise
        finally:
            free_mix(mix)

    def service(self, identity):
        result = c.c_void_p()
        call(self.client, 14, c.POINTER(GUID), c.POINTER(c.c_void_p))(c.byref(GUID(identity)), c.byref(result))
        return result

    def padding(self):
        frames = w.UINT()
        call(self.client, 6, c.POINTER(w.UINT))(c.byref(frames))
        return frames.value

    def set_gain(self, gain):
        if gain != self.gain:
            call(self.session, 3, c.c_float, c.POINTER(GUID))(gain, None)
            self.gain = gain

    def write(self, frame, cancelled, on_playing, on_tick=None):
        if self.packed24:
            data = np.frombuffer(frame.planes[0], dtype=np.uint8, count=frame.samples * self.align // 3 * 4)
            data = data.reshape(-1, 4)[:, 1:].tobytes()
        else:
            data = bytes(frame.planes[0])[:frame.samples * self.align]
        offset = 0
        get_buffer = call(self.render, 3, w.UINT, c.POINTER(c.c_void_p))
        release_buffer = call(self.render, 4, w.UINT, w.DWORD)
        stalled_since = monotonic()
        while offset < frame.samples and not cancelled.is_set():
            pending = self.padding()
            if on_tick is not None:
                on_tick(pending)
            available = min(self.capacity - pending, frame.samples - offset)
            if available <= 0:
                if monotonic() - stalled_since > 2:
                    raise SpeakerError('Windows 扬声器已停止接收音频。')
                cancelled.wait(.003)
                continue
            target = c.c_void_p()
            get_buffer(available, c.byref(target))
            begin, end = offset * self.align, (offset + available) * self.align
            c.memmove(target, data[begin:end], end - begin)
            release_buffer(available, 0)
            offset += available
            self.written += available
            stalled_since = monotonic()
            if not self.started:
                call(self.client, 10)()
                self.started = True
                on_playing(self.name)

    def drain(self, cancelled):
        deadline = monotonic() + 2
        while self.padding() and not cancelled.wait(.003):
            if monotonic() > deadline:
                raise SpeakerError('Windows 扬声器未完成播放。')
        return not cancelled.wait(max(.01, self.latency))

    def stop(self):
        if self.started:
            self.started = False
            call(self.client, 11)()

    def close(self):
        try:
            self.stop()
        finally:
            for item in (self.session, self.render, self.volume, self.client, self.device):
                release(item)
            self.core.close()


def deny_resource(*args, **kwargs):
    raise OSError('Only the audio buffer sent by the viewer can be opened')


def open_audio(source, demuxer):
    options = {'enable_drefs': '0', 'use_absolute_path': '0'} if demuxer == 'mov' else {}
    return av.open(source, 'r', format=demuxer, options=options, io_open=deny_resource)


def play_audio(source, demuxer, cancelled, on_playing, *, gain=1.0):
    """Receive original bytes and decode them locally without a second encoding."""
    try:
        if cancelled.is_set():
            return False
        with open_audio(source, demuxer) as container:
            if not container.streams.audio:
                raise SpeakerError('文件里没有可播放的音轨。')
            decoded = container.decode(audio=0)
            first = next(decoded, None)
            if first is None:
                raise SpeakerError('文件里没有可播放的音频。')
            if cancelled.is_set():
                return False
            with exclusive_playback():
                output = WindowsSpeaker()
                try:
                    if gain!=1.0:
                        output.set_gain(gain)
                    with loud_endpoint(output.volume):
                        try:
                            for frame in chain((first,), decoded, (None,)):
                                if cancelled.is_set():
                                    return False
                                for native in output.audio_resampler.resample(frame):
                                    output.write(native, cancelled, on_playing)
                            return output.started and output.drain(cancelled)
                        finally:
                            output.stop()
                finally:
                    output.close()
    except av.FFmpegError as error:
        raise SpeakerError('音频无法解码，文件可能不完整或使用了不支持的编码。') from error
    except OSError as error:
        raise SpeakerError('电脑扬声器未能播放，请检查 Windows 的声音输出。') from error


def audio_timing(container, stream):
    base = stream.time_base
    start = float(stream.start_time * base) if stream.start_time is not None and base else 0
    if stream.duration is not None and base:
        duration = float(stream.duration * base)
    else:
        duration = container.duration / av.time_base if container.duration is not None else None
    return start, duration if duration is not None and isfinite(duration) and duration >= 0 else None


def trim_audio(frame, samples):
    data = frame.to_ndarray()
    offset = samples if frame.format.is_planar else samples * len(frame.layout.channels)
    trimmed = av.AudioFrame.from_ndarray(data[:, offset:].copy(), format=frame.format.name, layout=frame.layout.name)
    trimmed.sample_rate = frame.sample_rate
    return trimmed


def seek_audio(container, stream, position, origin, cancelled):
    # Decode from the nearest prior packet, then trim to the exact PCM sample.
    if position > 0:
        if not stream.time_base:
            raise SpeakerError('这段音频不支持跳转，可以重新播放。')
        try:
            container.seek(int((position + origin) / stream.time_base), stream=stream, backward=True)
        except av.FFmpegError as error:
            raise SpeakerError('这段音频不支持跳转，可以重新播放。') from error
    for frame in container.decode(stream):
        if cancelled.is_set():
            return
        if position > 0:
            if frame.time is None:
                raise SpeakerError('音频缺少时间信息，无法跳转。')
            skip = max(0, ceil((position + origin - frame.time) * frame.sample_rate - 1e-6))
            if skip >= frame.samples:
                continue
            if skip:
                frame = trim_audio(frame, skip)
            position = 0
        frame.pts = None
        yield frame


class PlaybackAttempt:
    def __init__(self, position, gain):
        self.start = self.position = position
        self.gain = gain
        self.cancelled = threading.Event()


def play_retained(source, demuxer, attempt, notify):
    cancelled = attempt.cancelled
    try:
        if cancelled.is_set():
            return False
        source.seek(0)
        with open_audio(source, demuxer) as container:
            if not container.streams.audio:
                raise SpeakerError('文件里没有可播放的音轨。')
            stream = container.streams.audio[0]
            origin, duration = audio_timing(container, stream)
            notify('duration', duration)
            frames = seek_audio(container, stream, attempt.start, origin, cancelled)
            first = next(frames, None)
            if first is None or cancelled.is_set():
                if not cancelled.is_set() and not attempt.start:
                    raise SpeakerError('文件里没有可播放的音频。')
                return not cancelled.is_set()
            with exclusive_playback():
                output = WindowsSpeaker()
                try:
                    output.set_gain(attempt.gain)
                    with loud_endpoint(output.volume):
                        last_report = 0

                        def tick(pending):
                            nonlocal last_report
                            output.set_gain(attempt.gain)
                            attempt.position = attempt.start + max(0, output.written - pending) / output.rate
                            now = monotonic()
                            if output.started and now - last_report >= .25:
                                last_report = now
                                notify('progress', attempt.position)

                        try:
                            for frame in chain((first,), frames, (None,)):
                                if cancelled.is_set():
                                    return False
                                for native in output.audio_resampler.resample(frame):
                                    output.write(native, cancelled, lambda name: notify('playing', name), tick)
                            ended = output.started and output.drain(cancelled)
                            if ended:
                                attempt.position = attempt.start + output.written / output.rate
                            return ended
                        finally:
                            if output.started and cancelled.is_set():
                                # Reopen on resume at the last consumed sample. Unplayed WASAPI
                                # padding is intentionally excluded and must be fed again.
                                attempt.position = attempt.start + max(0, output.written - output.padding()) / output.rate
                            output.stop()
                finally:
                    output.close()
    except av.FFmpegError as error:
        raise SpeakerError('音频无法解码，文件可能不完整或使用了不支持的编码。') from error
    except OSError as error:
        raise SpeakerError('电脑扬声器未能播放，请检查 Windows 的声音输出。') from error


class SpeakerPlayer:
    """One retained upload, one playing worker, and at most one desired seek."""
    def __init__(self, source, demuxer, send, gain=1.0):
        self.source, self.demuxer, self.send = source, demuxer, send
        self.loop = asyncio.get_running_loop()
        self.state = 'ready'
        self.position, self.duration, self.gain = 0.0, None, gain
        self.attempt = self.task = None
        self.position_changed = self.closed = False

    @property
    def active(self):
        return self.state in ('ready', 'playing')

    def report(self):
        if not self.closed:
            with suppress(ConnectionError):
                self.send('playerState', state=self.state, position=round(self.position, 3),
                          duration=self.duration, volume=self.gain, canReplay=True)

    def start(self):
        self.report()
        self._move('ready', 0.0)

    def _move(self, state, position=None):
        self.state = state
        if position is not None:
            self.position = position
            self.position_changed = True
        if self.attempt is not None:
            self.attempt.cancelled.set()
        elif self.active:
            if self.task is None:
                self.task = self.loop.create_task(self._drive())
        else:
            self.report()

    def control(self, item):
        kind = item.get('type')
        if kind == 'pause':
            if self.active:
                self._move('paused')
        elif kind == 'resume':
            if not self.active:
                self._move('ready', 0.0 if self.state == 'ended' else None)
        elif kind == 'replay':
            self._move('ready', 0.0)
        elif kind == 'stop':
            self._move('stopped', 0.0)
        elif kind == 'seek':
            position = item.get('position')
            if type(position) not in (int, float) or not 0 <= position <= MAX_SEEK_SECONDS:
                return
            position = min(position, self.duration) if self.duration is not None else float(position)
            self._move('ready' if self.active else 'paused', position)
        elif kind == 'volume':
            gain = item.get('volume')
            if type(gain) in (int, float) and 0 <= gain <= 1:
                self.gain = float(gain)
                if self.attempt is not None:
                    self.attempt.gain = self.gain
                self.report()
        else:
            raise SpeakerError('无效的扬声器操作。')

    def _notify(self, attempt, event, value):
        if self.closed or self.attempt is not attempt or attempt.cancelled.is_set():
            return
        if event == 'duration':
            self.duration = round(value, 3) if value is not None else None
        elif event == 'playing':
            self.state = 'playing'
            with suppress(ConnectionError):
                self.send('playing', device=value)
        elif event == 'progress':
            self.position = min(value, self.duration) if self.duration is not None else value
        self.report()

    async def _drive(self):
        try:
            while self.active and not self.closed:
                self.position_changed = False
                attempt = self.attempt = PlaybackAttempt(self.position, self.gain)

                def notify(event, value):
                    self.loop.call_soon_threadsafe(self._notify, attempt, event, value)

                error = None
                try:
                    finished = await asyncio.to_thread(play_retained, self.source, self.demuxer, attempt, notify)
                except Exception as failed:
                    error = failed
                    finished = False
                self.attempt = None
                if self.closed:
                    return
                if not self.position_changed:
                    self.position = min(attempt.position, self.duration) if self.duration is not None else attempt.position
                if attempt.cancelled.is_set():
                    if not self.active:
                        self.report()
                    continue
                if error or not finished:
                    self.state = 'stopped'
                    message = str(error) if isinstance(error, SpeakerError) else '电脑未能完成音频播放。'
                    with suppress(ConnectionError):
                        self.send('error', message=message)
                    self.report()
                else:
                    self.state = 'ended'
                    if self.duration is None:
                        self.duration = round(self.position, 3)
                    else:
                        self.position = self.duration
                    self.report()
                    with suppress(ConnectionError):
                        self.send('played')
        finally:
            self.task = None

    async def close(self):
        self.closed = True
        if self.attempt is not None:
            self.attempt.cancelled.set()
        task = self.task
        try:
            if task is not None:
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    await asyncio.gather(task, return_exceptions=True)
                    raise
        finally:
            self.source.close()
