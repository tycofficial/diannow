"""Check decoded audio, dedicated data channel, and volume recovery without playing sound."""
import asyncio
import ctypes as c
import io
import json
from contextlib import nullcontext
from pathlib import Path
import sys
import threading
from unittest.mock import patch
import wave

sys.path.insert(0, str(Path(__file__).resolve().parent / 'paired-wifi'))

import av
import numpy as np

from file_transfer import ACK_EVERY, CHUNK, FileChannel
import speaker_playback as playback


def mock_volume(state, events):
    def get_level(pointer):
        pointer._obj.value = state['level']
    def get_mute(pointer):
        pointer._obj.value = state['mute']
    def set_level(value, context):
        state['level'] = value
        events.append(('level', round(value, 2)))
    def set_mute(value, context):
        state['mute'] = value
        events.append(('mute', value))
    return lambda endpoint, slot, *args: {7: set_level, 9: get_level, 14: set_mute, 15: get_mute}[slot]


volume = {'level': .42, 'mute': True}
events = []
with patch.object(playback, 'call', mock_volume(volume, events)):
    with playback.loud_endpoint(object()):
        assert volume == {'level': 1., 'mute': False}
    assert abs(volume['level'] - .42) < .0001 and volume['mute']
    try:
        with playback.loud_endpoint(object()):
            volume['level'] = .75
            raise RuntimeError('render failed')
    except RuntimeError:
        pass
    assert volume == {'level': .75, 'mute': True}

mix = playback.ExtensibleFormat(
    playback.MixFormat(0xfffe, 2, 48000, 384000, 8, 32, 22),
    32, 3, playback.GUID('00000003-0000-0010-8000-00aa00389b71'),
)
assert playback.describe_mix(c.byref(mix)) == ('flt', 'FL+FR', 48000, 8, False)


def make_wav():
    source = io.BytesIO()
    with wave.open(source, 'wb') as wav:
        wav.setparams((2, 3, 48000, 0, 'NONE', 'not compressed'))
        wav.writeframes((b'\x33\x22\x11' + b'\xcc\xdd\xee') * 5000)
    source.seek(0)
    return source


def encode_for_test(format, codec, rate=48000):
    source = io.BytesIO()
    with av.open(source, 'w', format=format) as container:
        stream = container.add_stream(codec, rate=rate)
        frame = av.AudioFrame.from_ndarray(np.zeros((1, 9600), dtype=np.int16), format='s16', layout='stereo')
        frame.sample_rate = rate
        for packet in stream.encode(frame):
            container.mux(packet)
        for packet in stream.encode(None):
            container.mux(packet)
    source.seek(0)
    return source


def mov_with_video(with_audio=True):
    target = io.BytesIO()
    with av.open(target, 'w', format='mov') as container:
        video = container.add_stream('mpeg4', rate=24)
        video.width, video.height, video.pix_fmt = 48, 32, 'yuv420p'
        audio = container.add_stream('aac', rate=48000) if with_audio else None
        picture = av.VideoFrame.from_ndarray(np.zeros((32, 48, 3), dtype=np.uint8), format='rgb24')
        for packet in video.encode(picture):
            container.mux(packet)
        for packet in video.encode(None):
            container.mux(packet)
        if audio:
            sound = av.AudioFrame.from_ndarray(np.full((1, 8192), 1024, dtype=np.int16), format='s16', layout='stereo')
            sound.sample_rate = 48000
            for packet in audio.encode(sound):
                container.mux(packet)
            for packet in audio.encode(None):
                container.mux(packet)
    target.seek(0)
    return target


class TestOutput:
    events = []
    name = 'Test Speakers'
    volume = object()

    def __init__(self):
        self.started = False
        self.audio_resampler = av.AudioResampler(format='s32', layout='stereo', rate=48000)
        self.events.clear()

    def write(self, frame, cancelled, playing):
        assert frame.sample_rate == 48000
        if not self.started:
            self.started = True
            self.events.append(('samples', frame.to_ndarray()[0, :2].tolist()))
            playing(self.name)

    def drain(self, cancelled):
        self.events.append('drained')
        return not cancelled.is_set()

    def stop(self):
        self.events.append('stopped')

    def close(self):
        self.events.append('closed')


with patch.object(playback, 'WindowsSpeaker', TestOutput), patch.object(playback, 'exclusive_playback', nullcontext), \
     patch.object(playback, 'loud_endpoint', lambda endpoint: nullcontext()):
    descriptions = [
        ('audio/wav', make_wav()),
        ('audio/mp4;codecs=mp4a.40.2', encode_for_test('mp4', 'aac')),
        ('audio/webm;codecs=opus', encode_for_test('webm', 'libopus')),
        ('video/quicktime', mov_with_video()),
        ('.mov', mov_with_video()),
    ]
    for mime, source in descriptions:
        alerts = []
        assert playback.play_audio(source, playback.audio_format(mime), threading.Event(), alerts.append)
        assert alerts == ['Test Speakers']
        assert TestOutput.events[-3:] == ['drained', 'stopped', 'closed']
        if mime == 'audio/wav':
            assert TestOutput.events[0] == ('samples', [0x11223300, -0x11223400])

    cancelled = threading.Event()
    assert not playback.play_audio(make_wav(), 'wav', cancelled, lambda name: cancelled.set())
    assert TestOutput.events[-2:] == ['stopped', 'closed']
    try:
        playback.play_audio(mov_with_video(False), 'mov', threading.Event(), lambda name: None)
    except playback.SpeakerError as error:
        assert '音轨' in str(error)
    else:
        raise AssertionError('A video without an audio track must not start playback')


class Channel:
    def __init__(self):
        self.readyState = 'open'
        self.handlers = {}
        self.sent = asyncio.Queue()

    def on(self, name, handler):
        self.handlers[name] = handler

    def send(self, text):
        self.sent.put_nowait(json.loads(text))

    def receive(self, data):
        self.handlers['message'](data if isinstance(data, bytes) else json.dumps(data))

    def close(self):
        if self.readyState == 'open':
            self.readyState = 'closed'
            self.handlers['close']()

    async def reply(self):
        return await asyncio.wait_for(self.sent.get(), 3)


async def test_channel(closing):
    channel = Channel()
    session = FileChannel(channel, speaker=True)
    body = bytes(range(256)) * (ACK_EVERY // 256 + 2)
    unrestored = threading.Event()
    # The file content used here validates the transfer rather than the codec.
    # It must reach the worker byte-for-byte.
    def render(source, format, cancel, started):
        assert format == 'mov' and source.read() == body
        started('Test Speakers')
        if closing:
            assert cancel.wait(2)
        unrestored.set()
        return not cancel.is_set()

    with patch.object(playback, 'play_audio', render):
        channel.receive({'type': 'playAudio', 'format': 'audio/mp4', 'size': len(body)})
        assert await channel.reply() == {'type': 'ready'}
        for offset in range(0, len(body), CHUNK):
            channel.receive(body[offset:offset + CHUNK])
        channel.receive({'type': 'finish'})
        assert await channel.reply() == {'type': 'ack', 'offset': ACK_EVERY}
        assert await channel.reply() == {'type': 'ack', 'offset': len(body)}
        assert await channel.reply() == {'type': 'playing', 'device': 'Test Speakers'}
        if not closing:
            assert await channel.reply() == {'type': 'played'}
        channel.close()
        await asyncio.gather(session.task, return_exceptions=True)
        assert unrestored.is_set() and channel.sent.empty()


asyncio.run(test_channel(False))
asyncio.run(test_channel(True))
print('Verified 24-bit PCM, Safari M4A, WebM Opus, exact transfer and playback cancellation.')
