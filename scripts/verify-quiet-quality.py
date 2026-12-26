"""Offline tests for explicit per-connection quiet video. No real desktop, network or power changes."""
import asyncio
import json
from pathlib import Path
import runpy
from types import SimpleNamespace
from unittest.mock import Mock

fx = runpy.run_path(str(Path(__file__).with_name('verify-extended-session.py')))
from rtc_agent import DesktopAgent
from window_viewport import NativeWindowFrames

Channel = fx['FakeChannel']
PROFILE = {'type': 'settings', 'quality': '2160', 'fps': 120, 'fixedProfile': True}


def request(session, request_id, quality, channel=None):
    ch = channel or session.primary_input
    before = len(ch.sent)
    session.request_quiet_quality({'type': 'quietQuality', 'quality': quality,
                                   'requestId': request_id}, ch)
    if len(ch.sent) == before:
        return None
    reply = ch.sent[-1]
    assert reply['type'] == 'quietQualityAck' and reply['requestId'] == request_id
    return reply


def size(session):
    return session.track.width, session.track.height, session.track.fps


async def check():
    pool = fx['FakePool']()
    owner = fx['FakeOwner'](pool)
    power = owner.quiet_power = SimpleNamespace(mode='fake_off', is_quiet=True)

    def make(name, trusted=True):
        s = fx['make_session'](owner, name)
        s.wifi_monitor = True
        s._paired_device = trusted
        s.primary_input = Channel()
        s.source_width, s.source_height, s.refresh = 3840, 2160, 120
        # A previously saved 4K preference and a forged offer field must not opt in.
        s.apply_state({**PROFILE, 'quietQuality': '1440', 'quietQualityActive': '1440'})
        assert size(s) == (852, 480, 15)
        assert s.normal_video['quality'] == '2160' and s.normal_video['fps'] == 120
        return s

    a, b, legacy = make('one'), make('two'), make('legacy', False)
    frames = a.track.window_frames = NativeWindowFrames(session_id='one')
    frames.quiet_quality = a.quiet_quality
    frames.wake = Mock(wraps=frames.wake)
    assert not request(legacy, 1, '1440')['ok']
    assert not request(a, 1, '1440', Channel())['ok']
    assert request(a, 1, '1440', Channel('state')) is None
    assert request(a, 1, '1440', Channel(ordered=False)) is None
    assert request(a, 1, '1440', Channel(ready_state='closed')) is None
    for attr in ('maxRetransmits', 'maxPacketLifeTime'):
        setattr(a.primary_input, attr, 0)
        assert request(a, 1, '1440') is None
        setattr(a.primary_input, attr, None)
    for value in [0, -1, True, 1.0, '1', 2**53]:
        assert request(a, value, '1440') is None
    assert not request(a, 1, '2160')['ok']
    assert size(a) == size(b) == (852, 480, 15)
    before = a.video_sender._encoded_pipeline.invalidations
    assert request(a, 2, '1440')['ok']
    assert size(a) == (2560, 1440, 15) and size(b) == (852, 480, 15)
    assert a.video_sender._encoded_pipeline.invalidations > before
    assert frames.quiet_quality == '1440' and frames.wake.called
    assert json.loads(a.pong({'time': 1}))['power']['quietQualityActive'] == '1440'
    assert json.loads(b.pong({'time': 1}))['power']['quietQualityActive'] == '480'
    assert 'quietQuality' not in json.loads(legacy.pong({'time': 1}))['power']
    a.apply_state(PROFILE)
    assert size(a) == (2560, 1440, 15)
    a.source_width, a.source_height = 1024, 768
    a.apply_state(PROFILE)
    assert size(a) == (1024, 768, 15)  # Never manufacture pixels for a small source.
    a.source_width, a.source_height = 2160, 3840
    a.apply_state(PROFILE)
    assert size(a) == (1440, 2560, 15)
    assert request(a, 3, '480')['ok']
    assert not request(a, 2, '1440')['ok'] and size(a) == (480, 852, 15)
    assert frames.quiet_quality == '480'
    assert request(a, 4, '1440')['ok']
    power.mode, power.is_quiet = 'normal', False
    DesktopAgent.notify_power_state(owner, {'mode': 'normal'})
    assert size(a) == (2160, 3840, 120) and frames.quiet_quality is None
    assert not request(a, 5, '1440')['ok']
    power.mode, power.is_quiet = 'fake_off', True
    DesktopAgent.notify_power_state(owner, {'mode': 'fake_off'})
    assert size(a) == (480, 852, 15) and frames.quiet_quality == '480'
    assert request(a, 6, '1440')['ok']
    old = a.primary_input
    a.primary_input = Channel()
    a.reset_quiet_video()
    assert not request(a, 7, '1440', old)['ok'] and size(a) == (480, 852, 15)
    upgrade = request(a, 8, '1440')
    assert upgrade['ok'] and upgrade['quietRevision'] == a.quiet_revision
    channel = a.primary_input
    for ix, attr in enumerate(('connectionState', 'iceConnectionState')):
        old_revision = a.quiet_revision
        setattr(a.pc, attr, 'disconnected')
        assert a.quiet_quality == '480'
        a.quiet_transport_changed()
        assert not request(a, 10 + ix, '1440')['ok']
        setattr(a.pc, attr, 'connected')
        a.quiet_transport_changed()
        assert channel is a.primary_input and channel.readyState == 'open'
        assert a.quiet_quality == frames.quiet_quality == '480' and size(a) == (480, 852, 15)
        assert json.loads(a.pong({'time': 1}))['power']['quietRevision'] > old_revision
        assert request(a, 10 + ix, '1440')['ok']
    fresh = make('reconnected')
    assert fresh.quiet_quality == '480'
    assert json.loads(fresh.pong({'time':1}))['power']['quietQuality1K'] is True
    assert not request(fresh,1,'720')['ok']
    for i,(tier,w,h) in enumerate([('576',1024,576),('1080',1920,1080),('1440',2560,1440),('480',852,480)],1):
        ack=request(fresh,i,tier)
        assert ack['ok'] and ack['quality']==tier and size(fresh)==(w,h,15),ack
        assert size(b)==(852,480,15)
    fresh.source_width,fresh.source_height=2160,3840
    assert request(fresh,5,'576')['ok'] and size(fresh)==(576,1024,15)
    assert request(fresh,6,'1080')['ok'] and size(fresh)==(1080,1920,15)
    power.mode = 'light_sleep'
    DesktopAgent.notify_power_state(owner, {'mode': 'light_sleep'})
    assert not request(a, 12, '1440')['ok']
    power.mode = 'fake_off'
    DesktopAgent.notify_power_state(owner, {'mode': 'fake_off'})
    assert a.quiet_quality == '480'
    a.track.window_frames = None

    # A 4K extended display remains a distinct source, with the same transmit cap.
    ext = b.extended_session = fx['ExtendedSession'](
        b, pool=pool, open_capture_fn=lambda display: fx['FakeRawCamera'](display, pixel_value=22),
        input_factory=fx['FakeInput'], start_timeout=5.0)
    ch = b.primary_input
    ext.dispatch({'type': 'extStart', 'id': 'ext', 'quality': '4k', 'screenId': 'ext-2'}, ch)
    assert 'error' not in await fx['wait_reply'](ch, 'ext', timeout=7)
    assert size(b) == (852, 480, 15) and ext.capture_rate == 15
    assert request(b, 1, '1440')['ok'] and size(b) == (2560, 1440, 15)
    assert request(b, 2, '480')['ok'] and size(b) == (852, 480, 15)
    power.mode, power.is_quiet = 'normal', False
    DesktopAgent.notify_power_state(owner, {'mode': 'normal'})
    if ext._aux_tasks:
        await asyncio.gather(*list(ext._aux_tasks))
    assert size(b) == (3840, 2160, 60) and ext.capture_rate == 60
    power.mode, power.is_quiet = 'fake_off', True
    DesktopAgent.notify_power_state(owner, {'mode': 'fake_off'})
    if ext._aux_tasks:
        await asyncio.gather(*list(ext._aux_tasks))
    assert size(b) == (852, 480, 15) and ext.capture_rate == 15
    ext.dispatch({'type': 'extEnd', 'id': 'exit'}, ch)
    assert 'error' not in await fx['wait_reply'](ch, 'exit', timeout=7)
    assert size(b) == (852, 480, 15)
    for session in list(owner.sessions):
        await session.close('test-close')
    owner.frame_source.close()
    owner.camera.release()


if __name__ == '__main__':
    asyncio.run(check())
    print('PASS: explicit paired quiet video, session isolation, fresh connection, mode reset, 4K and extended displays')
