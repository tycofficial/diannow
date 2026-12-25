"""Real 20ms Opus packets, signal energy and timestamp gaps, without devices."""
import fractions,av,numpy as np
from aiortc.codecs.opus import OpusDecoder
from aiortc.jitterbuffer import JitterFrame
from desktop_audio import TimelineOpusEncoder
for rate in [44100,48000]:
    for channels in [1,2]:
        encoder=TimelineOpusEncoder();decoder=OpusDecoder();samples=rate//50;previous=None;count=0;levels=[];gap_stamp=None
        for index in range(200):
            pts=index*samples+(rate*18//10 if index>=100 else 0)
            mono=(np.sin(2*np.pi*440*(np.arange(samples)+pts)/rate)*12000).astype(np.int16)
            source=av.AudioFrame.from_ndarray(np.repeat(mono[:,None],channels,axis=1).reshape(1,-1),format='s16',layout='stereo' if channels==2 else 'mono');source.sample_rate=rate;source.pts=pts;source.time_base=fractions.Fraction(1,rate)
            packets,stamp=encoder.encode(source)
            assert len(packets)<=1,'No multi-packet batches may share an RTP timestamp'
            if not packets:continue
            assert previous is None or stamp>previous
            if index>=100:
                gap_stamp=gap_stamp or stamp
                assert stamp>=round((100*samples/rate+1.8)*48000)-960,'No stale pre-gap audio'
            for packet in packets:
                frames=decoder.decode(JitterFrame(data=packet,timestamp=stamp))
                assert len(frames)==1 and frames[0].samples==960
                levels.append(float(np.sqrt(np.mean(frames[0].to_ndarray().astype(np.float64)**2))));count+=1
            previous=stamp
        assert count>=196 and min(levels)>500
        print(rate,channels,count,round(min(levels)),gap_stamp)
encoder=TimelineOpusEncoder();decoder=OpusDecoder();pts=0
for camera_voice in [False,True,False]:
    samples=480 if camera_voice else 960
    for _ in range(12):
        mono=(np.sin(2*np.pi*440*(np.arange(samples)+pts)/48000)*12000).astype(np.int16)
        source=av.AudioFrame.from_ndarray(mono.reshape(1,-1),format='s16',layout='mono')
        source.sample_rate=48000;source.pts=pts;source.time_base=fractions.Fraction(1,48000)
        if camera_voice:source.opaque='camera-voice'
        packets,stamp=encoder.encode(source)
        assert len(packets)==1 and stamp==pts
        frames=decoder.decode(JitterFrame(data=packets[0],timestamp=stamp))
        assert len(frames)==1 and frames[0].samples==samples
        # Source changes are bounded to the packet boundary and retain the
        # RTP timeline even though the Opus application and frame size change.
        pts+=samples
print('20ms loopback, 10ms camera voice, source switches and capture timeline passed.')
