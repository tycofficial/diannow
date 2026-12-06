"""Negotiate Wi-Fi audio on connect and open its devices on explicit demand."""
import asyncio


class DeferredAudio:
    def __init__(self,session,native,sender):
        self.session,self.native,self.sender=session,native,sender
        self.devices=session.owner.media_devices
        self.output_job=self.mic_job=None
        self.finishing=set()
        self.mic_enabled=False
        self.mic_error=None
        self.output_requested=False
        self.camera_output=False
        self.camera_feedback=None

    def enable_output(self):
        if self.session.audio_track is None and (self.output_job is None or self.output_job.done()):
            self.output_job=asyncio.create_task(self.open_output())

    async def open_output(self):
        try:
            factory=self.native.DesktopAudioTrack
            if self.camera_output:
                def camera_track():return self.native.DesktopAudioTrack(camera_source=True)
                factory=camera_track
            audio=await self.devices.open(factory,'stop')
            if self.session.closed:
                await self.devices.call(audio.stop)
                return
            self.devices.nonblocking_track_stop(audio)
            audio.use_camera_input(self.camera_output,self.camera_feedback)
            self.session.audio_track=audio
            self.sender.replaceTrack(audio)
            self.session.audio_error=None
        except Exception as error:
            self.session.audio_error=str(error)
            if self.camera_feedback:self.camera_feedback('error','电脑麦克风未能启动。')

    def set_output(self,enabled):
        self.output_requested=enabled
        self.sender._enabled=enabled or self.camera_output
        if self.sender._enabled:self.enable_output()

    def set_camera_output(self,enabled,feedback):
        event_loop=asyncio.get_running_loop()
        self.camera_output=enabled
        def report(*values):
            def deliver():
                if self.camera_feedback is report and self.camera_output:feedback(*values)
            if not event_loop.is_closed():event_loop.call_soon_threadsafe(deliver)
        self.camera_feedback=report if enabled else None
        audio=self.session.audio_track
        if audio:audio.use_camera_input(enabled,self.camera_feedback)
        self.set_output(self.output_requested)

    def set_mic(self,enabled):
        self.mic_enabled=enabled
        if not enabled:
            job,self.mic_job=self.mic_job,None
            if job and not job.done():
                self.finishing.add(job)
                job.add_done_callback(self.finishing.discard)
                job.cancel()
            self.mic_error=None
        elif getattr(self.session,'remote_microphone_track',None) is not None and (self.mic_job is None or self.mic_job.done()):
            self.mic_error=None
            buffers=getattr(self.session,'microphone_buffers',None)
            if buffers is not None and not buffers.decoded.ended:
                while not buffers.decoded.empty():
                    buffers.decoded.get_nowait()
                    buffers.decoded.task_done()
            self.mic_job=asyncio.create_task(self.receive())

    async def receive(self):
        session=self.session
        job=asyncio.current_task()
        track=session.remote_microphone_track
        delay=.16
        while not session.closed and self.mic_enabled and self.mic_job is job:
            if getattr(track,'readyState','live')!='live':
                self.mic_error='Browser microphone audio track ended'
                return
            sink=None
            try:
                sink=await self.devices.open(self.native.MicrophoneSink,'close')
                if session.closed or not self.mic_enabled or self.mic_job is not job:
                    return
                self.mic_error=None
                session.mic_sink=sink
                await sink.consume(track)
                if self.mic_job is job:
                    self.mic_error=sink.error or 'Browser microphone stopped sending audio'
            except Exception as error:
                if self.mic_job is job:
                    self.mic_error=str(error)
            finally:
                if session.mic_sink is sink:
                    session.mic_sink=None
                if sink:
                    await self.devices.call(sink.close)
            await asyncio.sleep(delay)
            delay=min(2,delay*2)

    async def close(self):
        self.set_mic(False)
        self.camera_output=False
        self.camera_feedback=None
        jobs=list(self.finishing)
        if self.output_job:
            self.output_job.cancel()
            jobs.append(self.output_job)
        if jobs:
            await asyncio.gather(*jobs,return_exceptions=True)


def configure(session,pc,offer,cnames,native):
    if 'm=audio' not in offer.get('sdp',''):
        return
    sender=pc.addTransceiver('audio',direction='sendrecv').sender
    session.audio_sender=sender
    sender._enabled=False
    native.install_media_encoder(sender)
    native.independent_media_sender(sender,cnames['audio'])
    session.wifi_audio=DeferredAudio(session,native,sender)
