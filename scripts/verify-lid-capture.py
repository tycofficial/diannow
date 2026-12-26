"""Simulate a disappearing laptop panel without changing Windows settings."""
import asyncio
from contextlib import ExitStack
from pathlib import Path
import sys
import threading
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).parent / 'paired-wifi'))
import lid_capture as lid
import rtc_agent as rtc
import wgc_desktop


class Camera:
    def __init__(self, target):
        self.name = target['name']
        self.is_capturing = self.is_released = False

    def start(self, **_):
        assert not self.is_released
        self.is_capturing = True

    def get_latest_frame(self):
        return self.name

    def stop(self):
        self.is_capturing = False

    def release(self):
        self.stop()
        self.is_released = True


def rejected(callback, exception=RuntimeError):
    try:
        callback()
    except exception:
        return
    raise AssertionError('An unavailable or protected monitor was substituted')


async def verify():
    with TemporaryDirectory() as directory, ExitStack() as stack:
        state = Path(directory)
        (state / 'workspace-monitor-id.txt').write_text(r'DISPLAY\MTT1337\APP', encoding='ascii')
        panel = dict(name='panel', primary=True, attached=True, virtual=False, refresh=60,
                     bounds=[0, 0, 1920, 1080], mirrored=True, mirrorHz=30, sourceHz=60)
        mirror = dict(panel, name='mirror', primary=False, virtual=True, captureName='panel')
        primary = dict(name='vdd', primary=True, attached=True, virtual=True, independent=True,
                       bounds=[0, 0, 2560, 1440], refresh=60)
        workspace = dict(primary, name='app', primary=False, bounds=[2560, 0, 3840, 2160])
        devices = [panel, mirror, workspace]
        path = lambda item: SimpleNamespace(source=item['name'], target=item['name'], bounds=tuple(item['bounds']))
        stub = stack.enter_context
        stub(patch.object(lid, 'topology', lambda: tuple(i['name'] for i in devices)))
        stub(patch.object(lid.ccd, 'paths', lambda: devices))
        stub(patch.object(lid.ccd, 'active_paths', lambda snapshot: {i['name']: path(i) for i in snapshot}))
        stub(patch.object(lid.ccd, 'monitor_instance', lambda p: 'display\\mtt1337\\' + p.target))
        stub(patch.object(lid.ccd, 'target_model', lambda t: (t != 'panel', 'mtt1337')))
        stub(patch.object(lid.ccd, 'source_bounds', lambda _, p: p.bounds))
        stub(patch.object(lid.ccd, 'name', lambda source, _: SimpleNamespace(name=source)))
        stub(patch.object(lid.outputs, 'displays', lambda: list(devices)))
        stub(patch.object(lid.outputs, 'get_preference', return_value='original'))
        setter = stub(patch.object(lid.outputs, 'set_preference', side_effect=AssertionError))
        stub(patch.object(lid.ccd, 'set_configuration', side_effect=AssertionError))
        live = stub(patch.object(lid.outputs, 'live_output', return_value=(0, 0, None, None)))
        unlocked = stub(patch.object(lid.outputs, 'interactive_desktop', return_value=True))
        matched = stub(patch.object(wgc_desktop, 'matching_monitor', return_value=(1, 1)))
        stub(patch.object(rtc, 'capture_target', side_effect=AssertionError))
        stub(patch.object(rtc, 'open_capture', Camera))
        stub(patch.object(rtc, 'hardware_bgra_available', lambda: True))
        stub(patch.object(rtc, 'RemoteInput', lambda: SimpleNamespace(touch=SimpleNamespace())))
        stub(patch.object(rtc, 'AudioRouter', Mock))
        stub(patch.object(rtc, 'MediaDevices', Mock))
        stub(patch.object(rtc.ctypes, 'windll', Mock()))

        agent = lid.create_desktop_agent(rtc, state)
        for sid in ('one', 'two'):
            session = rtc.DesktopSession(agent, sid)
            session.pc = SimpleNamespace(connectionState='connected')
            session.requested_quality, session.requested_fps = '1080', 60
            session.track = rtc.DesktopTrack(agent.camera, 1920, 1080, 60, frame_source=agent.frame_source)
            session.video_sender = SimpleNamespace(_encoded_pipeline=Mock())
            agent.sessions.append(session)
        peers = lambda: [(s.pc, s.track, s.video_sender, s.track.frame_source) for s in agent.sessions]
        initial_peers = peers()
        await agent.update_capture_demand()
        assert agent.camera.get_latest_frame() == 'panel'
        await lid.refresh_desktop(agent, state)
        assert live.call_count == 1
        devices[:] = [workspace, primary]  # Deliberately list the app workspace first.
        unlocked.return_value = False
        rejected(lambda: lid.desktop_target(state), PermissionError)
        unlocked.return_value = True
        assert lid.create_desktop_agent(SimpleNamespace(DesktopAgent=lambda desktop_target:
                   SimpleNamespace(display=desktop_target[0])), state).display['name'] == 'vdd'
        # Multiple clones can share exactly one source after the lid closes.
        clones = {k: SimpleNamespace(source='vdd', target=k, bounds=tuple(primary['bounds']))
                  for k in ('mirror', 'extra', 'app')}
        with patch.object(lid.ccd, 'active_paths', return_value=clones):
            assert lid.primary_vdd(state, devices)['name'] == 'vdd'
            with patch.object(lid.outputs, 'interactive_desktop', return_value=False):
                rejected(lambda: lid.primary_vdd(state, devices), PermissionError)
        with patch.object(lid.ccd, 'active_paths', return_value={'app': clones['app']}):
            rejected(lambda: lid.primary_vdd(state, devices))
        other = dict(primary, name='other')
        devices.append(other)
        rejected(lambda: lid.primary_vdd(state, devices))
        devices.pop()
        fake_native = SimpleNamespace(DesktopAgent=lambda desktop_target:
                                      SimpleNamespace(display=desktop_target[0]))
        target = (primary, 0, 0)
        with patch.object(lid.time, 'sleep') as pause, patch.object(lid, 'desktop_target',
                side_effect=[RuntimeError('No verified primary mirror VDD is active'), target]):
            assert lid.create_desktop_agent(fake_native, state).display is primary
            pause.assert_called_once_with(.12)
        with patch.object(lid.time, 'sleep') as pause, patch.object(lid, 'desktop_target',
                side_effect=PermissionError()):
            rejected(lambda: lid.create_desktop_agent(fake_native, state), PermissionError)
            pause.assert_not_called()
        agent.display_switch.pending = {'key': 'manual-switch'}
        await lid.refresh_desktop(agent, state)
        assert agent.camera.get_latest_frame() == 'panel'
        agent.display_switch.pending = None

        entered, release = threading.Event(), threading.Event()
        prepare = agent.camera.prepare_output
        def delayed_prepare():
            entered.set()
            assert release.wait(3)
            prepare()
        with patch.object(agent.camera, 'prepare_output', delayed_prepare):
            transition = asyncio.create_task(lid.refresh_desktop(agent, state))
            assert await asyncio.to_thread(entered.wait, 2)
            transition.cancel()
            await asyncio.sleep(.01)
            assert not transition.done() and agent.display_switch.pending is not None
            agent.display_switch.latest['retired'] = 1
            agent.display_switch.forget_owner('retired')
            assert 'retired' not in agent.display_switch.latest
            release.set()
            result, = await asyncio.gather(transition, return_exceptions=True)
            assert isinstance(result, asyncio.CancelledError)
            assert agent.display_switch.pending is None and not agent.display_changing
        if agent.capture_job:
            await agent.capture_job
        assert agent.display['headless'] and agent.camera.get_latest_frame() == 'vdd'
        assert agent.input.touch.bounds == agent.input.bounds == tuple(primary['bounds'])
        assert peers() == initial_peers and all(s.track.streaming.is_set() for s in agent.sessions)
        for session in agent.sessions:
            session.video_sender._encoded_pipeline.invalidate.assert_called_once()

        # A fresh visible receiver and a verified all-virtual, unlocked desktop
        # are both required. This test must not call any real power API.
        viewer=agent.sessions[0]
        viewer.report_receiver({'viewerVideo':False},now=9)
        assert viewer.visible_video_at is None
        viewer.report_receiver({'viewerVideo':True},now=10)
        assert viewer.visible_video_at==10
        agent.wifi_closed_lid=lambda:True
        agent.quiet_power=SimpleNamespace(mode='fake_off')
        with patch.object(lid,'_pulse_virtual_display',return_value=True) as pulse, \
                patch.object(lid,'time',SimpleNamespace(monotonic=lambda: clock[0])), \
                patch.object(agent.camera,'reopen_if_unchanged',return_value=True) as resume:
            clock=[10]
            agent.camera.source_stamp=(1,123)
            sig=lid.topology()
            lid.keep_virtual_video(agent,sig)
            lid.keep_virtual_video(agent,sig)
            assert pulse.call_count==1 and not resume.called
            clock[0]=18
            lid.keep_virtual_video(agent,sig)
            assert pulse.call_count==1, 'expired reports must release display idle'
            viewer.visible_video_at=18
            unlocked.return_value=False
            lid.keep_virtual_video(agent,sig)
            unlocked.return_value=True
            agent.wifi_closed_lid=lambda:False
            lid.keep_virtual_video(agent,sig)
            agent.wifi_closed_lid=lambda:True
            devices.append(panel)
            lid.keep_virtual_video(agent,lid.topology())
            devices.pop()
            agent.quiet_power.mode='light_sleep'
            lid.keep_virtual_video(agent,sig)
            agent.quiet_power.mode='fake_off'
            assert pulse.call_count==1 and not resume.called
            lid.keep_virtual_video(agent,sig)
            clock[0]=viewer.visible_video_at=26
            lid.keep_virtual_video(agent,sig)
            assert pulse.call_count==3
            resume.assert_called_once_with((1,123))
            clock[0]=viewer.visible_video_at=34
            lid.keep_virtual_video(agent,sig)
            assert resume.call_count==1
        viewer.visible_video_at=None
        del agent.wifi_closed_lid,agent.quiet_power
        agent.camera.source_stamp=None

        live.side_effect = lid.outputs.OutputMissing()
        fallback, adapter, output = lid.desktop_target(state)
        assert fallback['captureBackend'] == 'wgc' and adapter is None and output is None
        matched.assert_called_once_with('vdd', (0, 0, 2560, 1440))
        with patch.object(lid.outputs, '_open_capture', side_effect=AssertionError):
            assert lid.outputs.open_capture(fallback).backend == 'wgc'
            unlocked.return_value = False
            rejected(lambda: lid.outputs.open_capture(fallback), PermissionError)
            unlocked.return_value = True
        live.side_effect = PermissionError()
        rejected(lambda: lid.desktop_target(state), PermissionError)
        matched.assert_called_once()
        live.side_effect = None

        # When the virtual adapters fail Windows can expose only the
        # fallback primary. It is never the independent app workspace.
        with patch.object(lid.outputs, 'live_output', side_effect=AssertionError('unexpected DXGI rebind')):
            agent.wifi_closed_lid = lambda: True
            wintarget = lid.desktop_target(state, closed_lid=True)
            assert wintarget[0]['name']=='vdd' and wintarget[0]['captureBackend']=='wgc'
            with patch.object(lid, 'topology', return_value=('resized-app',)):
                await lid.refresh_desktop(agent, state)
            assert agent.display['captureBackend']=='wgc' and agent.display['name']=='vdd'
            last = agent.display
            with patch.object(lid, 'topology', return_value=('restored-app',)), \
                 patch.object(lid, 'rebind', side_effect=AssertionError('unnecessary output switch')):
                await lid.refresh_desktop(agent, state)
            assert agent.display is last and agent.desktop_topology == ('restored-app',)
            fallback_panel = dict(name='fallback', primary=True, attached=True, virtual=False,
                                  bounds=[0, 0, 1024, 768], refresh=60)
            devices[:] = [fallback_panel]
            unlocked.return_value = False
            rejected(lambda: lid.desktop_target(state, closed_lid=True), PermissionError)
            unlocked.return_value = True
            with patch.object(lid, 'topology', return_value=('fallback',)):
                await lid.refresh_desktop(agent, state)
            if agent.capture_job:await agent.capture_job
            assert agent.display['captureBackend']=='wgc' and agent.display['name']=='fallback'
            assert peers()==initial_peers and all(s.track.streaming.is_set() for s in agent.sessions)
            assert tuple(agent.input.bounds)==(0,0,1024,768)
            devices[:] = [workspace,primary]
            await lid.refresh_desktop(agent, state)
            if agent.capture_job:await agent.capture_job
            del agent.wifi_closed_lid
        devices[:] = [dict(workspace, primary=True, bounds=[0, 0, 3840, 2160])]
        rejected(lambda: lid.desktop_target(state))
        devices[:] = [dict(primary, primary=False)]
        rejected(lambda: lid.desktop_target(state))
        devices[:] = [workspace, primary]
        with patch.object(lid.ccd, 'target_model', return_value=(True, 'unrelated')):
            rejected(lambda: lid.desktop_target(state))

        devices[:] = [panel, mirror, workspace]
        unlocked.return_value = False
        rejected(lambda: lid.probe(agent, state), PermissionError)
        assert agent.display['headless']
        unlocked.return_value = True
        await lid.refresh_desktop(agent, state)
        if agent.capture_job:
            await agent.capture_job
        assert agent.camera.get_latest_frame() == 'panel' and agent.display is panel
        assert agent.input.touch.bounds == agent.input.bounds == tuple(panel['bounds'])
        assert peers() == initial_peers
        setter.assert_not_called()
        for reason, count in [('MemoryError', 3), ('COMError', 2), ('RuntimeError', 1)]:
            agent.camera._stats.update(lastError=reason, consecutiveFailures=count)
            assert lid.probe(agent, state) is None
        agent.camera._stats.update(lastError='RuntimeError', consecutiveFailures=2)
        assert lid.probe(agent, state)[1][0]['captureBackend'] == 'wgc'
        matched.assert_called_with('panel', tuple(panel['bounds']))
        for session in agent.sessions:
            session.track.stop()
        agent.sessions.clear()
        await agent.update_capture_demand(immediate=True)
        devices[:] = [workspace, primary]
        watcher = asyncio.create_task(lid.watch_desktop(agent, state))
        try:
            async with asyncio.timeout(3):
                while not agent.display.get('headless'):
                    await asyncio.sleep(.02)
            assert not agent.camera.is_capturing and not agent.capture_ready_rate
        finally:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
        assert agent.display_switch.pending is None
        agent.frame_source.close()
        agent.camera.release()


asyncio.run(verify())
print('Verified cold and live lid transitions, two retained peers, original input geometry, exact WGC fallback, workspace exclusion and lock-screen refusal using synthetic displays.')
