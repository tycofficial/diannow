"""Mock-only lid policy checks. No screen, input, audio, power, or network access."""
import asyncio
from contextlib import ExitStack
import json
import sys
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import rtc_agent as rtc


DISPLAY = dict(name='test-virtual', virtual=True, independent=True, primary=False,
               attached=True, bounds=[1920, 0, 3840, 2160], refresh=60)
OFFER = dict(type='offer', sdp='m=video\nm=audio\nm=video', wifiFast=True,
             wifiCamera=True, wifiSharedWindow=True,
             preferences={'quality': '2160', 'fps': 60, 'fixedProfile': True})


class Events:
    def __init__(self):
        self.callbacks = {}

    def on(self, event, callback=None):
        def register(fn):
            self.callbacks.setdefault(event, []).append(fn)
            return fn
        return register(callback) if callback else register

    def emit(self, event, *args):
        for callback in self.callbacks.get(event, []):
            callback(*args)


class Data(Events):
    def __init__(self, peer, label, number=1, ordered=True, retries=None):
        super().__init__()
        self.label, self.id, self.ordered = label, number, ordered
        self.maxRetransmits, self.maxPacketLifeTime = retries, None
        self.readyState, self.sent = 'open', []
        peer.emit('datachannel', self)

    def msg(self, kind, **values):
        self.emit('message', json.dumps({'type': kind, **values}))

    def send(self, message):
        self.sent.append(json.loads(message))

    def close(self):
        self.readyState = 'closed'
        self.emit('close')


class Peer(Events):
    def __init__(self):
        super().__init__()
        self.transceivers, self.remotes = [], []
        self.sctp, self.connectionState, self.iceConnectionState = None, 'connected', 'connected'

    def addTrack(self, track):
        sender = NS(transport=NS(_send_rtp=AsyncMock()), _send_keyframe=Mock())
        self.transceivers.append(NS(kind=track.kind, sender=sender, direction='sendrecv',
                                    setCodecPreferences=Mock(), _codecs=[]))
        return sender

    def getTransceivers(self):
        return self.transceivers

    async def setRemoteDescription(self, _):
        for kind in ('audio', 'video'):
            remote = NS(kind=kind, stop=Mock())
            self.remotes.append(remote)
            self.transceivers.append(NS(kind=kind, sender=NS(transport=self.transceivers[0].sender.transport), direction='recvonly'))
            self.emit('track', remote)

    async def createAnswer(self):
        return NS(type='answer', sdp='test-answer')

    async def setLocalDescription(self, description):
        self.localDescription = description

    async def close(self):
        self.connectionState = 'closed'


def block_io(stack):
    for name in ('RemoteInput', 'MediaDevices', 'AudioRouter', 'DisplaySwitchCoordinator',
                 'capture_target', 'open_capture', 'displays', 'RTCPeerConnection'):
        stack.enter_context(patch.object(rtc, name, side_effect=AssertionError(name)))
    stack.enter_context(patch.object(rtc, 'hardware_bgra_available', return_value=False))
    stack.enter_context(patch.object(rtc, 'SharedFrameSource', return_value=NS(hardware=False, close=Mock())))
    stack.enter_context(patch.object(rtc, 'RecoveringCamera', return_value=NS(stop=Mock(), release=Mock())))
    media = [NS(kind=k, port=0, rtp=NS(muxId=str(i)), ice_candidates=[])
             for i, k in enumerate(('video', 'audio', 'video'))]
    stack.enter_context(patch.object(rtc.sdp.SessionDescription, 'parse', return_value=NS(media=media)))
    for name in ('video_codec_preferences', 'install_media_encoder', 'install_shared_catchup',
                 'install_encoded_pipeline', 'install_video_retransmission', 'independent_media_sender',
                 'enable_deferred_mdns', 'install_rtp_send_time', 'install_cooperative_rtp_send',
                 'install_turn_flow_control', 'configure_video_playout_delay', 'install_turn_fast_path',
                 'install_consent_window'):
        stack.enter_context(patch.object(rtc, name, return_value=None))
    stack.enter_context(patch.object(rtc, 'isolate_control', side_effect=lambda d, *_: (d, False)))
    stack.enter_context(patch.object(rtc, 'independent_media_description', side_effect=lambda d, *a, **k: d))


async def readonly_check():
    for target in (None, *[({**DISPLAY, **bad}, 0, 1) for bad in (
            dict(virtual=False), dict(primary=True), dict(mirrored=True),
            dict(independent=False), dict(attached=False), dict(attached=None),
            dict(bounds=[0, 0, 1920, 1080]), dict(captureName='physical'))]):
        try:
            rtc.DesktopAgent(desktop_target=target, wifi_readonly=True)
        except RuntimeError:
            continue
        raise AssertionError('Accepted a physical, cloned or unavailable screen')

    agent = rtc.DesktopAgent(desktop_target=(DISPLAY, 0, 1), wifi_readonly=True)
    assert agent.input is agent.audio_router is agent.media_devices is agent.display_switch is None
    assert not agent.access_allowed()
    peer = Peer()
    agent.update_capture_demand = Mock(return_value=None)
    agent.wifi_peer_factory = AsyncMock(return_value=peer)
    agent.wifi_access_allowed = Mock(return_value=True)
    agent.quiet_power = NS(mode='fake_off', is_quiet=True)
    with patch.object(rtc, 'displays', return_value=[DISPLAY]) as monitors, patch.object(rtc, 'open_capture') as capture:
        agent._open_desktop()
        capture.assert_called_once_with(DISPLAY)
        for replacement in (dict(primary=True), dict(virtual=False), dict(mirrored=True), dict(bounds=[800,0,1920,1080])):
            monitors.return_value = [{**DISPLAY, **replacement}]
            try:
                agent._open_desktop()
            except PermissionError:
                continue
            raise AssertionError('Recovery followed a recycled display name')
        assert capture.call_count == 1
    # Even an accidental registration by an old host must never grant side channels.
    agent.wifi_files = agent.wifi_audio_setup = agent.wifi_apps = agent.accessory_password = Mock()
    agent.wifi_camera = object()
    assert (await agent.answer(OFFER, 'readonly', 'd-test'))['sdp'] == 'test-answer'
    s, = agent.sessions
    agent.update_input_state()
    assert s.active_input() is None and s.track.window_frames is None
    assert [t.direction for t in peer.transceivers] == ['sendonly', 'inactive', 'inactive']
    assert all(track.stop.call_count == 1 for track in peer.remotes)
    assert not s.audio_track and not s.mic_sink and not hasattr(s, 'camera_send')
    assert not s.accessory_allowed('camera')
    assert s.quiet_quality == '480' and s.track.height == 480

    for label in ('diannow-files-v1', 'diannow-speaker-v1', 'window-render', 'ext', 'unknown'):
        assert Data(peer, label).readyState == 'closed'
    assert Data(peer, 'input', ordered=False).readyState == 'closed'
    assert Data(peer, 'input', retries=0).readyState == 'closed'
    reliable = Data(peer, 'input')
    state = Data(peer, 'state', 3, ordered=False, retries=0)
    motion = Data(peer, 'pointer', 5, ordered=False, retries=0)
    for ch in (reliable, state):
        ch.msg('ping', time=123, diagnostics=True)
        pong = ch.sent.pop()
        assert pong['lidViewOnly'] and pong['type'] == 'pong' and pong['time'] == 123
        assert not pong['audio'] and not pong['microphoneReady'] and not pong['microphoneArmed']
        assert not set(pong).intersection(('cursor', 'displays', 'videoDiagnostics', 'inputError'))
        assert pong['display']['virtual'] and not pong['display']['adaptive']
        assert pong['power']['quietQualityActive'] == '480' and len(json.dumps(pong)) < 900
        assert set(pong['inputFeatures']) == {'inputStreamRetirement', 'quietPower'}

    for ch in (reliable, motion):
        ch.msg('relative', dx=0, dy=0, id='input-probe-27')
        await asyncio.sleep(0)
        ack = ch.sent.pop()
        assert ack['type'] == 'inputAck' and ack['id'] == 'input-probe-27' and not ack['error']

    for ch in (reliable, state, motion):
        for args in (dict(dx=1), dict(dy=-1), dict(totalX=1), dict(totalY=1),
                     dict(dx=False), dict(button=1), dict(id='not-a-probe'), dict(id='input-probe-')):
            ch.msg('relative', **{'id': 'input-probe-1', 'dx': 0, 'dy': 0, **args})
        for kind in ('key', 'keyState', 'text', 'clipboard', 'copy', 'paste', 'button',
                     'move', 'release', 'wheel', 'touch', 'scrollBy', 'display', 'extStart',
                     'extList', 'extEnd', 'appOpen', 'winSelect', 'winList', 'winMotion',
                     'winAct', 'winFit', 'cameraRefresh', 'cameraState', 'cameraLight',
                     'cameraNight', 'audioState', 'microphoneState', 'accessoryUnlock'):
            ch.msg(kind, id='attempt', enabled=True, mode='original')
        for kind in ('microphoneState', 'audioState', 'display', 'key'):
            ch.msg('sessionState', revision=1, state={'type':kind, 'enabled':True})
        await asyncio.sleep(0)
        assert not ch.sent and not s.display_tasks and not s.extended_session
    s.apply_state({'type':'microphoneState', 'enabled':True})
    s.submit_input({'type':'key'}, None, 0)
    assert not getattr(s, 'microphone_requested', False)
    assert not agent.wifi_apps.mock_calls

    state.msg('sessionState', revision=1, state={'type':'videoState', 'enabled':False})
    assert not s.video_enabled and state.sent.pop()['appliedRevision'] == 1
    state.msg('sessionState', revision=2, state={'type':'videoState', 'enabled':True})
    assert s.video_enabled and state.sent.pop()['appliedRevision'] == 2
    state.msg('sessionState', revision=1, state={'type':'settings', **OFFER['preferences']})
    assert state.sent.pop()['appliedRevision'] == 1 and s.track.height == 480
    reliable.msg('video-recover')
    assert s.video_sender._send_keyframe.called
    reliable.msg('quietQuality', requestId=1, quality='1440')
    assert reliable.sent.pop()['ok'] and s.track.height == 1440 and s.track.fps == 15
    replacement = Data(peer, 'input', 7)
    replacement.msg('retireInputStream', previousId=1)
    assert reliable.readyState == 'closed' and s.track.height == 480
    reliable.msg('quietQuality', requestId=2, quality='1440')
    assert s.track.height == 480 and not reliable.sent

    # An epoch can change *after* a frame is requested and before it is delivered.
    async def revoke_while_reading(_):
        agent.wifi_access_allowed.return_value = False
        return object()
    s.track._read_streaming = revoke_while_reading
    s.track.set_streaming(True)
    try:
        await s.track.recv()
    except rtc.MediaStreamError:
        pass
    else:
        raise AssertionError('Released a stale frame')
    agent.wifi_access_allowed.return_value = True
    replacement.msg('ping', time=456)
    replacement.msg('relative', dx=0, dy=0, id='input-probe-28')
    await asyncio.sleep(0)
    assert not replacement.sent and Data(peer, 'input', 9).readyState == 'closed'
    replacement.close()
    await s.close()
    await agent.close()
    assert not agent.sessions and peer.connectionState == 'closed'
    assert not agent.wifi_apps.mock_calls


async def normal_check():
    # The only input implementation in this test is a mock.
    owner = NS(camera=None, source_width=1920, source_height=1080, refresh=60, input=Mock(),
               display=DISPLAY, wifi_readonly=False, wifi_access_allowed=Mock(return_value=True),
               closed=False, sessions=[])
    session = rtc.DesktopSession(owner, 'control')
    session.pc = Peer()
    owner.sessions.append(session)
    rtc.DesktopAgent.update_input_state(owner)
    assert owner.input.enabled is True
    session.submit_input({'type':'key'}, None, 0)
    assert owner.input.submit.call_count == 1
    owner.wifi_access_allowed.side_effect = RuntimeError('lock state unavailable')
    session.submit_input({'type':'key'}, None, 0)
    owner.input.discard_owner_input.assert_called_once_with('control')
    owner.wifi_access_allowed.side_effect = None
    session.submit_input({'type':'key'}, None, 0)
    assert owner.input.submit.call_count == 1
    rtc.DesktopAgent.update_input_state(owner)
    owner.input.disable.assert_called_once()
    assert session.active_input() is None

    # A permanently retired full-control agent has to close its input worker.
    agent = rtc.DesktopAgent.__new__(rtc.DesktopAgent)
    agent.input = Mock()
    agent.camera, agent.frame_source = Mock(), Mock()
    agent.sessions, agent.capture_job = [], None
    agent.media_devices = agent.audio_router = None
    agent.update_capture_demand = Mock()
    await agent.close()
    agent.input.close.assert_called_once_with()


async def packet_check():
    # Simulate a prepared frame still waiting for pacing and a retransmission
    # requested after the full-control connection has been revoked.
    owner = NS(camera=None, source_width=1920, source_height=1080, refresh=60, input=Mock(),
               wifi_access_allowed=Mock(return_value=True))
    session = rtc.DesktopSession(owner, 'full-control')
    peer = Peer()
    wire = AsyncMock()
    transport = NS(_send_rtp=wire)
    peer.transceivers = [NS(sender=NS(transport=transport))] * 2
    session.fence_media(peer)
    await transport._send_rtp(b'control')
    owner.wifi_access_allowed.return_value = False
    await transport._send_rtp(b'queued')
    owner.wifi_access_allowed.return_value = True
    await transport._send_rtp(b'repair')
    wire.assert_awaited_once_with(b'control')
    owner.input.discard_owner_input.assert_called_once_with('full-control')


async def transfer_check():
    """A previously accepted side channel must stop even without a new input packet."""
    peer = Peer()
    owner = NS(camera=None, source_width=1920, source_height=1080, refresh=60, input=Mock(),
               display=DISPLAY, wifi_readonly=False, wifi_access_allowed=Mock(return_value=True),
               sessions=[], update_capture_demand=Mock(return_value=None), update_input_state=Mock(),
               wifi_files=Mock(), wifi_peer_factory=AsyncMock(return_value=peer),
               wifi_audio_setup=Mock(return_value=None), audio_router=Mock(), frame_source=object())
    session = rtc.DesktopSession(owner, 'existing')
    owner.sessions.append(session)
    peer.setRemoteDescription = AsyncMock()
    await session.answer({**OFFER, 'wifiCamera':False, 'wifiSharedWindow':False})
    class Transfer:
        def __init__(self, ch, *_, **kwargs):
            self.channel, self.task, self.messages = ch, Mock(), []
            ch.on('message', lambda message:self.messages.append(message) if not self.task.cancel.called else None)
    with patch.dict(sys.modules, file_transfer=NS(FileChannel=Transfer)):
        files = Data(peer, 'diannow-files-v1')
        speaker = Data(peer, 'diannow-speaker-v1')
        files.msg('list')
        assert len(session.file_channel.messages) == 1
        owner.wifi_access_allowed.return_value = False
        files.msg('list')
        assert len(session.file_channel.messages) == 1 and session.file_channel.task.cancel.called
        assert session.speaker_channel.task.cancel.called and files.readyState == speaker.readyState == 'closed'
        assert Data(peer, 'input').readyState == 'closed'
        assert session.video_sender._enabled is False
    await session.close()


async def negotiate_check():
    """Use real SDP and transceivers but neither bind sockets nor request frames."""
    config = rtc.RTCConfiguration(iceServers=[])
    viewer = rtc.RTCPeerConnection(config)
    peer = rtc.RTCPeerConnection(config)
    # Never allow this test to gather candidates, start ICE, or read media.
    assert hasattr(peer, '_RTCPeerConnection__gather') and hasattr(peer, '_RTCPeerConnection__connect')
    peer._RTCPeerConnection__gather = AsyncMock(return_value=None)
    peer._RTCPeerConnection__connect = AsyncMock(return_value=None)
    owner = NS(camera=None, source_width=800, source_height=600, refresh=60, input=None,
               display=DISPLAY, wifi_readonly=True, wifi_access_allowed=Mock(return_value=True),
               sessions=[], update_capture_demand=Mock(return_value=None), update_input_state=Mock(),
               wifi_peer_factory=AsyncMock(return_value=peer), frame_source=object())
    session = rtc.DesktopSession(owner, 'negotiation', 'd-test')
    owner.sessions.append(session)
    try:
        viewer.addTransceiver('video', direction='recvonly')
        viewer.addTransceiver('audio', direction='sendrecv')
        viewer.addTransceiver('video', direction='sendrecv')
        viewer.createDataChannel('input')
        offer = await viewer.createOffer()
        result = await session.answer({**OFFER, 'sdp': offer.sdp})
        media = rtc.sdp.SessionDescription.parse(result['sdp']).media
        assert [(m.kind, m.direction) for m in media if m.kind in ('audio', 'video')] == [
            ('video', 'sendonly'), ('audio', 'inactive'), ('video', 'inactive')]
        assert all(not m.ice_candidates for m in media)
        assert session.input is None and not session.audio_track and not session.mic_sink
    finally:
        await session.close()
        await viewer.close()
        await peer.close()


async def main():
    await negotiate_check()
    with ExitStack() as stack:
        block_io(stack)
        await readonly_check()
        await normal_check()
        await transfer_check()
        await packet_check()
    print('PASS: lid view-only video, no local input or devices, channel policy, per-viewer quality and epoch revocation')


if __name__ == '__main__':
    asyncio.run(main())
