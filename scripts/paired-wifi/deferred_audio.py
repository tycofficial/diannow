"""Negotiate the audio m-line immediately and open Windows sound devices off the startup path."""
import asyncio


def configure(session, pc, offer, cnames, native):
    if 'm=audio' not in offer.get('sdp',''):
        return None
    sender=pc.addTransceiver('audio',direction='sendrecv').sender
    session.audio_sender=sender
    sender._enabled=False
    native.install_media_encoder(sender)
    native.independent_media_sender(sender,cnames['audio'])

    async def prepare():
        devices=session.owner.media_devices
        try:
            audio=await devices.open(native.DesktopAudioTrack,'stop')
            if session.closed:
                await devices.call(audio.stop)
                return
            devices.nonblocking_track_stop(audio)
            session.audio_track=audio
            sender.replaceTrack(audio)
            session.audio_error=None
        except Exception as error:
            session.audio_error=str(error)
        try:
            sink=await devices.open(native.MicrophoneSink,'close')
            if session.closed:
                await devices.call(sink.close)
                return
            session.mic_sink=sink
            track=getattr(session,'remote_microphone_track',None)
            if track and session.mic_task is None:
                session.mic_task=asyncio.create_task(sink.consume(track))
        except Exception:
            pass
    return prepare
