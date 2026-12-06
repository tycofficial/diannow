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

    def enable_output(self):
        if self.session.audio_track is None and (self.output_job is None or self.output_job.done()):
            self.output_job=asyncio.create_task(self.open_output())

    async def open_output(self):
        try:
            audio=await self.devices.open(self.native.DesktopAudioTrack,'stop')
            if self.session.closed:
                await self.devices.call(audio.stop)
                return
            self.devices.nonblocking_track_stop(audio)
            self.session.audio_track=audio
            self.sender.replaceTrack(audio)
            self.session.audio_error=None
        except Exception as error:
            self.session.audio_error=str(error)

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
            if buffers is not None:
                while not buffers.decoded.empty():
                    buffers.decoded.get_nowait()
                    buffers.decoded.task_done()
            self.mic_job=asyncio.create_task(self.receive())

    async def receive(self):
        session=self.session
        sink=None
        try:
            sink=await self.devices.open(self.native.MicrophoneSink,'close')
            if session.closed or not self.mic_enabled or self.mic_job is not asyncio.current_task():
                return
            session.mic_sink=sink
            await sink.consume(session.remote_microphone_track)
        except Exception as error:
            if self.mic_job is asyncio.current_task():
                self.mic_error=str(error)
        finally:
            if session.mic_sink is sink:
                session.mic_sink=None
            if sink:
                await self.devices.call(sink.close)

    async def close(self):
        self.set_mic(False)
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
