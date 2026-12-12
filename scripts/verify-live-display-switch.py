"""Exercise a real agent display request with two peers and synthetic camera/Win32."""
import asyncio
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import Mock, patch

import display_adaptive
import display_clone
import display_target
import rtc_agent as rtc


class Output:
    def __init__(self, name):
        self.name = name
        self.is_capturing = self.is_released = False

    def start(self, **options):
        assert not self.is_released
        self.is_capturing = True

    def stop(self):
        self.is_capturing = False

    def release(self):
        self.stop()
        self.is_released = True

    def get_latest_frame(self):
        return self.name


async def main():
    panel = dict(name='panel', virtual=False, primary=True, attached=True,
                 bounds=[0,0,1920,1080], refresh=60, mirrored=True)
    clone = dict(panel, name='clone', virtual=True, primary=False)
    portrait = dict(clone, name='portrait', bounds=[1920,0,2160,3840], refresh=120, mirrored=False)
    topology = [clone]
    preference = ['original']
    outputs = []
    fail_capture = []
    def select(mode=None):
        selected = panel if (mode or preference[0]) == 'original' else topology[0]
        return selected, 0, int(selected is portrait)
    def open_output(target):
        if target['name'] in fail_capture:
            raise OSError('Synthetic DXGI mode unavailable')
        camera = Output(target['name'])
        outputs.append(camera)
        return camera
    def extend(width, height):
        assert (width,height) == (2160,3840)
        topology[0] = portrait
    def mirror(refresh):
        assert refresh == 120
        topology[0] = clone
    with ExitStack() as st:
        stub = st.enter_context
        stub(patch.object(rtc,'capture_target',select))
        stub(patch.object(rtc,'open_capture',open_output))
        stub(patch.object(rtc,'displays',lambda:[panel,topology[0]]))
        stub(patch.object(rtc,'set_preference',lambda mode,layout:preference.__setitem__(0,mode)))
        stub(patch.object(display_clone,'paths',lambda:topology[0]))
        stub(patch.object(display_clone,'restore',lambda old:topology.__setitem__(0,old)))
        stub(patch.object(display_clone,'describe',lambda:{'mirrored':topology[0] is clone}))
        stub(patch.object(display_clone,'ensure_clone',mirror))
        stub(patch.object(display_adaptive,'ensure_adaptive',extend))
        stub(patch.object(display_target,'adaptive_preference',lambda:topology[0] is portrait))
        stub(patch.object(rtc,'hardware_bgra_available',lambda:True))
        stub(patch.object(rtc,'RemoteInput',lambda:SimpleNamespace(touch=SimpleNamespace())))
        stub(patch.object(rtc,'AudioRouter',Mock))
        stub(patch.object(rtc,'MediaDevices',Mock))
        stub(patch.object(rtc.ctypes,'windll',Mock()))
        agent=rtc.DesktopAgent()
        source=agent.frame_source
        sessions=[]
        for name,quality,desired_fps in [('first','1440',60),('second','2160',120)]:
            session=rtc.DesktopSession(agent,name)
            session.pc=SimpleNamespace(connectionState='connected')
            session.requested_fps=desired_fps
            session.requested_quality=quality
            width,height=rtc.stream_dimensions(1920,1080,quality)
            session.track=rtc.DesktopTrack(agent.camera,width,height,60,frame_source=source)
            session.video_sender=SimpleNamespace(_encoded_pipeline=Mock())
            session.primary_input=object()
            session.mic_sink=object()
            session.wifi_audio=object()
            sessions.append(session)
        agent.sessions=sessions
        identity=lambda s:(s.pc,s.track,s.video_sender,s.primary_input,s.mic_sink,s.wifi_audio,s.track.frame_source)
        identities=[identity(s) for s in sessions]
        await agent.update_capture_demand()
        original=outputs[-1]
        assert agent.camera.get_latest_frame()=='panel'
        def request(i,mode,res):
            return agent.display_switch.request('first',{'requestId':i,'mode':mode,'resolution':res},agent.display)
        reply=await request(1,'virtual','fit2160p')
        assert 'error' not in reply and reply['stage']=='applied'
        if agent.capture_job:await agent.capture_job
        assert original.is_released and agent.camera.get_latest_frame()=='portrait'
        assert agent.input.bounds==agent.input.touch.bounds==(1920,0,2160,3840)
        assert [(s.track.width,s.track.height,s.track.fps) for s in sessions]==[(1440,2560,60),(2160,3840,120)]
        assert all(s.track.streaming.is_set() for s in sessions)
        assert [identity(s) for s in sessions]==identities
        for s in sessions:s.video_sender._encoded_pipeline.invalidate.assert_called_once()
        before=len(outputs)
        assert await request(1,'virtual','fit2160p')==reply
        assert len(outputs)==before
        fail_capture.append('panel')
        denied=await request(2,'original','1440')
        assert 'Synthetic DXGI' in denied['error'] and preference==['virtual'] and topology==[portrait]
        if agent.capture_job:await agent.capture_job
        assert agent.camera.get_latest_frame()=='portrait' and not agent.display_changing
        assert [identity(s) for s in sessions]==identities
        fail_capture.clear()
        assert (await request(3,'original','1440'))['stage']=='applied'
        if agent.capture_job:await agent.capture_job
        assert agent.camera.get_latest_frame()=='panel' and agent.input.bounds==(0,0,1920,1080)
        assert [(s.track.width,s.track.height,s.track.fps) for s in sessions]==[(1920,1080,60),(1920,1080,60)]
        assert [identity(s) for s in sessions]==identities
        assert all(s.track.streaming.is_set() for s in sessions)
        for s in sessions:s.track.stop()
        source.close();agent.camera.release()
    print('Two connected peers preserved their PC, track, sender, input and microphone across portrait 4K, DXGI failure/rollback and original desktop restoration. No desktop or network IO.')


asyncio.run(main())
