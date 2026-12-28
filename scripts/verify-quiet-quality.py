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


def request(session, request_id, quality, channel=None, **options):
    ch = channel or session.primary_input
    before = len(ch.sent)
    session.request_quiet_quality({'type': 'quietQuality', 'quality': quality,
                                   'requestId': request_id, **options}, ch)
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

    def make(name, trusted=True, *, rate_capable=False):
        s = fx['make_session'](owner, name)
        s.wifi_monitor = True
        s._paired_device = trusted
        s.rate_capable = rate_capable
        s.primary_input = Channel()
        s.source_width, s.source_height, s.refresh = 3840, 2160, 120
        # A previously saved 4K preference and a forged offer field must not opt in.
        s.apply_state({**PROFILE, 'quietQuality': '1440', 'quietQualityActive': '1440', 'quietFps': 120})
        assert size(s) == (852, 480, 60 if trusted and rate_capable else 15)
        assert s.normal_video['quality'] == '2160' and s.normal_video['fps'] == 120
        return s

    a, b, legacy = make('one'), make('two'), make('legacy', False)
    modern = make('modern', rate_capable=True)
    power.sleep_disabled = True
    status = json.loads(modern.pong({'time': 1}))['power']
    assert status['sleepDisabled'] is True
    power.sleep_disabled = False
    assert 'sleepDisabled' not in json.loads(modern.pong({'time': 1}))['power']
    assert status['quietRate'] is True and status['quietFps'] == 60
    assert {'quietRate', 'quietFps'}.isdisjoint(json.loads(b.pong({'time': 1}))['power'])
    assert not request(b, 1, '480', fps=120)['ok'] and b.quiet_fps == 15
    stream = modern.track.window_frames = NativeWindowFrames(session_id='modern')
    modern.apply_state(PROFILE)
    assert stream.quiet_fps == 60
    revision = modern.quiet_revision
    for invalid in (None, False, 0, -15, 24, 90, 121, 120.0, '120', [], {}):
        ack = request(modern, 1, '1440', fps=invalid)
        assert not ack['ok'] and ack['fps'] == 60 and ack['quietRevision'] == revision, ack
        assert size(modern) == (852, 480, 60)
    for i, rate in enumerate((15, 30, 60, 120), 1):
        ack = request(modern, i, '480', fps=rate)
        assert ack['ok'] and ack['fps'] == stream.quiet_fps == rate, ack
        assert ack['quietRevision'] > revision and size(modern) == (852, 480, rate)
        revision = ack['quietRevision']
    assert size(b) == (852, 480, 15)
    assert not request(modern, 4, '480', fps=15)['ok'] and stream.quiet_fps == 120
    modern.refresh = 60
    assert request(modern, 5, '1080')['fps'] == 120
    assert size(modern) == (1920, 1080, 60) and modern.requested_fps == 120
    modern.refresh = 120
    modern.apply_state(PROFILE)
    assert size(modern) == (1920, 1080, 120)
    # A 480p rate grant has no higher-resolution grant to trigger its reset.
    for i, attr in enumerate(('connectionState', 'iceConnectionState'), 6):
        ack = request(modern, i, '480', fps=120)
        assert ack['ok'] and size(modern) == (852, 480, 120)
        setattr(modern.pc, attr, 'disconnected')
        modern.quiet_transport_changed()
        assert not request(modern, i + 1, '480', fps=120)['ok']
        setattr(modern.pc, attr, 'connected')
        modern.quiet_transport_changed()
        assert modern.quiet_fps == stream.quiet_fps == 60 and size(modern) == (852, 480, 60)
        assert modern.quiet_revision > ack['quietRevision']
    modern.track.window_frames = None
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
    assert request(modern, 8, '480', fps=30)['ok']
    power.mode, power.is_quiet = 'normal', False
    DesktopAgent.notify_power_state(owner, {'mode': 'normal'})
    assert size(modern) == (3840, 2160, 120)
    assert size(a) == (2160, 3840, 120) and frames.quiet_quality is None
    assert not request(a, 5, '1440')['ok']
    power.mode, power.is_quiet = 'fake_off', True
    DesktopAgent.notify_power_state(owner, {'mode': 'fake_off'})
    assert size(modern) == (852, 480, 60)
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

    # Capture and transmission share the source cap, while the viewer's
    # requested rate survives a round trip to a slower extended display.
    owner.refresh = modern.refresh = 120
    assert request(modern, 9, '480', fps=120)['ok']
    assert size(modern) == (852, 480, 120)
    ext = modern.extended_session = fx['ExtendedSession'](
        modern, pool=pool, open_capture_fn=lambda display: fx['FakeRawCamera'](display, pixel_value=23),
        input_factory=fx['FakeInput'], start_timeout=5.0)
    ch = modern.primary_input
    ext.dispatch({'type': 'extStart', 'id': 'slow', 'quality': '4k', 'screenId': 'ext-2'}, ch)
    assert 'error' not in await fx['wait_reply'](ch, 'slow', timeout=7)
    assert modern.quiet_fps == 120 and modern.track.fps == ext.capture_rate == 60
    for i, rate in enumerate((30, 120), 10):
        assert request(modern, i, '480', fps=rate)['ok']
        await asyncio.gather(*list(ext._aux_tasks))
        assert modern.track.fps == ext.capture_rate == min(rate, 60)
    ext.dispatch({'type': 'extEnd', 'id': 'resume'}, ch)
    assert 'error' not in await fx['wait_reply'](ch, 'resume', timeout=7)
    assert size(modern) == (852, 480, 120)
    # High bitrate alone never grants a larger application window.
    direct = make('window-fit', rate_capable=True)
    direct.track.window_frames = NativeWindowFrames(session_id='window-fit')
    assert request(direct, 1, '1080')['ok'] and not direct.quiet_window_pixels
    old_revision = direct.quiet_revision
    assert request(direct, 2, '1080', windowPixels=True)['ok']
    assert direct.quiet_window_pixels and direct.track.window_frames.quiet_window_pixels
    assert direct.quiet_revision > old_revision
    assert request(direct, 3, '1080')['ok'] and not direct.quiet_window_pixels
    assert request(direct, 4, '1440', windowPixels=True)['ok'] and direct.quiet_window_pixels
    direct.pc.iceConnectionState='disconnected'
    direct.quiet_transport_changed()
    assert not direct.quiet_window_pixels and not direct.track.window_frames.quiet_window_pixels
    direct.track.window_frames = None
    for session in list(owner.sessions):
        await session.close('test-close')
    owner.frame_source.close()
    owner.camera.release()


if __name__ == '__main__':
    asyncio.run(check())
    print('PASS: explicit paired quiet video, session isolation, fresh connection, mode reset, 4K and extended displays')
