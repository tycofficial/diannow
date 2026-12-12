"""Camera microphone capture with synthetic samples, mock devices and real Opus."""
import asyncio
import fractions
from types import SimpleNamespace
from unittest.mock import Mock, patch

import av
import numpy as np
from aiortc.codecs.opus import OpusDecoder
from aiortc.jitterbuffer import JitterFrame

import desktop_audio as audio


def voice_packets():
    for rate in (44100,48000):
        for channels in (1,2):
            voice=audio.CameraVoicePackets(rate,channels,10,0)
            block=voice.samples
            samples=np.arange(4*block)
            pcm=(12000*np.sin(2*np.pi*440*samples/rate)).astype(np.int16)
            raw=np.repeat(pcm,channels).tobytes()
            fragments=[]
            for start,end in ((0,100),(100,block),(block,4*block)):
                fragments.extend(voice.packets(raw[start*channels*2:end*channels*2],end-start,
                    {'input_buffer_adc_time':20+start/rate},0,10+end/rate))
            assert b''.join(frame[0] for frame in fragments)==raw
            assert [frame[1] for frame in fragments]==[i*block for i in range(4)]
            encoder=audio.TimelineOpusEncoder()
            decoder=OpusDecoder()
            stamps=[]
            for data,pts,_ in fragments:
                frame=av.AudioFrame.from_ndarray(np.frombuffer(data,np.int16).reshape(1,-1),
                    format='s16',layout='mono' if channels==1 else 'stereo')
                frame.sample_rate=rate
                frame.pts=pts
                frame.time_base=fractions.Fraction(1,rate)
                frame.opaque='camera-voice'
                packets,stamp=encoder.encode(frame)
                if not packets:continue
                assert len(packets)==1
                stamps.append(stamp)
                decoded=decoder.decode(JitterFrame(data=packets[0],timestamp=stamp))
                assert len(decoded)==1 and decoded[0].samples==480
                assert np.max(np.abs(decoded[0].to_ndarray()))>1500
            assert len(stamps)>=3 and all(b-a==480 for a,b in zip(stamps,stamps[1:]))
            assert encoder.codec.bit_rate==96000

    capture=audio.CameraVoicePackets(48000,1,0,0)
    def stamp(now,adc,flags=0):
        return list(capture.packets(bytes(960),480,{'input_buffer_adc_time':adc},flags,now))[0][1]
    assert stamp(.01,1)==0
    assert stamp(.25,1.01)==480, 'Scheduler delay alone must not disturb the microphone clock'
    assert stamp(.56,1.32)==480+31*480, 'Real ADC loss must advance the RTP timestamp'
    assert stamp(.57,1.33)==480+32*480
    assert stamp(.77,0,audio.pyaudio.paInputOverflow)==480+52*480
    assert capture.gaps==2

    delayed=audio.CameraVoicePackets(48000,1,0,0)
    def driver_age(now,adc,current):
        info={'input_buffer_adc_time':adc,'current_time':current}
        packet,=delayed.packets(bytes(960),480,info,0,now)
        return now-packet[2]
    # A fixed device delay is not a queue. Windows can deliver the next
    # twelve 10 ms blocks together after a scheduling stall.
    assert driver_age(.01,1,1.15)==0
    assert driver_age(.13,1.01,1.27)>.10
    for i in range(2,13):age=driver_age(.13,1+i*.01,1.27)
    assert age<.001
    assert driver_age(.33,1.13,1.47)>.15
    assert driver_age(.38,1.18,1.52)==0,'A changed device clock must not mute the source indefinitely'


async def stalled_sender():
    clock=SimpleNamespace(now=30.0)
    clock.monotonic=lambda:clock.now
    device=Mock()
    device.get_device_info_generator.return_value=[dict(index=1,name='Webcam',hostApi=3,
        maxInputChannels=1,defaultSampleRate=48000)]
    device.get_host_api_info_by_type.return_value={'index':3,'defaultInputDevice':1}
    device.is_format_supported.return_value=True
    with patch.object(audio,'time',clock),patch.object(audio,'AudioComApartment'), \
         patch.object(audio.pyaudio,'PyAudio',return_value=device):
        track=audio.DesktopAudioTrack(camera_source=True)
        try:
            emit=device.open.call_args.kwargs['stream_callback']
            reported=[]
            track.use_camera_input(True,reported.append)
            raw=lambda value:np.full(480,value,dtype=np.int16).tobytes()
            emit(raw(1),480,{'input_buffer_adc_time':50},0)
            original=track.read
            def delayed():
                first=original()
                track.read=original
                # Simulate the event loop resuming after the reader already
                # took the old frame, with a new ADC block now available.
                clock.now+=.30
                emit(raw(2),480,{'input_buffer_adc_time':50.30},0)
                return first
            track.read=delayed
            frame=await asyncio.wait_for(track.recv(),2)
            assert frame.opaque=='camera-voice' and frame.to_ndarray()[0,0]==2
            assert frame.pts==14400 and reported==['on']
            assert track.capture_dropped==1 and track.camera_capture_gaps==1
            assert track.camera_peak_queue_ms==300 and track.camera_queue_ms==0
            track.use_camera_input(False)
            assert track.frames.get_nowait() is None,'A source change must wake a pending read'
            assert track.frames.empty()
        finally:
            await asyncio.to_thread(track.stop)
    assert device.open.call_count==1 and device.terminate.call_count==1


voice_packets()
asyncio.run(stalled_sender())
print('Camera voice passed 44.1/48 kHz mono/stereo, real 10 ms Opus, callback bursts, ADC loss and a simulated 300 ms stall.')
