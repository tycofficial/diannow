"""Fixed manual profiles ignore feedback without recreating the encoder."""
import fractions
import json
from types import SimpleNamespace
from unittest.mock import patch
import av
import rtc_agent as module
from stream_profile import stream_bitrate
from aiortc.codecs.h264 import h264_depayload

policy=module.DeliveryPolicy(60,fixed=True)
route=module.DeliveryPolicy(60,fixed=True)
report=dict(viewerVisible=1,videoRequestedEnabled=1,lossDelta=0,videoDecodedDelta=0,mbps=.1)
for t in (1,3,5):route.relay_feedback(report,t)
assert route.relay_rescue_bps is None
route.relay_feedback(dict(report,lossDelta=20),7)
route.relay_feedback(dict(report,lossDelta=20),7.1)
assert route.relay_rescue_bps is None
route.relay_feedback(dict(report,lossDelta=20),9)
assert route.relay_rescue_bps==160000 and route.fps==15 and route.max_fps==60
for t in (11,13,15,17):route.relay_feedback(dict(report,videoDecodedDelta=50),t)
assert route.relay_rescue_bps is None and route.fps==60
# Exercise the actual session dispatch, including the *idle* app-mode
# adapter that every modern phone and tablet creates on the default desktop.
for is_relay,source,expected in [(True,None,160000),(False,None,None),(True,object(),None)]:
    track=SimpleNamespace(delivery=module.DeliveryPolicy(60,fixed=True),
                          wifi_relay_video=is_relay,window_frames=SimpleNamespace(source=source))
    session=SimpleNamespace(track=track,last_report_log=11,set_video_enabled=lambda enabled:None)
    module.DesktopSession.report_receiver(session,{'receiverReport':dict(report,lossDelta=100)},now=12)
    assert track.delivery.relay_rescue_bps==expected
route=module.DeliveryPolicy(60,fixed=True)
route.relay_feedback(dict(report,videoPliDelta=3),1)
assert route.relay_rescue_bps is None
route.relay_feedback(dict(report,videoPliDelta=2),3)
assert route.relay_rescue_bps==160000
for second in range(1,180):
    policy.bandwidth=350000
    policy.observe(64000,now=second)
    policy.receiver_feedback({'lossDelta':40,'bufferMs':1000,'viewerVisible':1},now=second)
    assert policy.fps==policy.max_fps==60 and policy.reason=='fixed-profile'
assert policy.last_feedback==179 and policy.last_buffer==1000
policy.receiver_feedback({'bufferMs':float('inf'),'viewerVisible':1},now=180)
policy.receiver_feedback({'bufferMs':10,'viewerVisible':0},now=181)
assert policy.last_feedback==179 and policy.last_buffer==1000

class CodecDouble:
    name='h264_amf'
    def __init__(self):self.bit_rate=0
    def open(self):pass
    def encode(self,frame):return []

created=[]
def create(name,mode):
    assert name=='h264_amf';value=CodecDouble();created.append(value);return value
encoder=module.FastH264Encoder()
def frame(index,fps=60,fixed=True,width=1920,height=1080):
    value=av.VideoFrame(width,height,'bgra');value.pts=index*1500;value.time_base=fractions.Fraction(1,90000);value.opaque={'fps':fps,'fixedProfile':fixed,'delivery':policy};return value
with patch.object(module.av,'CodecContext',SimpleNamespace(create=create)):
    for index in range(90):
        encoder.target_bitrate=[350000,40000000,750000][index%3]
        encoder.capacity_bitrate=350000
        list(encoder._encode_frame(frame(index),index==0))
        # Even a sustained downshift after the old minimum hold must not reopen.
        encoder.created=-1000
        encoder.rate_stability=SimpleNamespace(should_change=lambda *args:True)
        assert len(created)==1
        assert encoder.fixed_profile and encoder.target_bitrate==encoder.applied_bitrate==encoder.codec.bit_rate==8_000_000
        assert policy.bandwidth==8_000_000
    original=encoder.codec
    list(encoder._encode_frame(frame(90,fps=30),False))
    assert len(created)==2 and encoder.codec is not original and encoder.applied_bitrate==4_000_000
    list(encoder._encode_frame(frame(91,fps=30,fixed=False),False))
    assert len(created)==3 and not encoder.fixed_profile
    list(encoder._encode_frame(frame(92,fps=30,fixed=False,width=1280,height=720),False))
    assert len(created)==4 and encoder.codec.width==1280
    relay=module.FastH264Encoder()
    for index in range(3):
        sample=frame(index);sample.opaque={**sample.opaque,'wifiRelayVideo':True}
        relay.target_bitrate=350000 if index%2 else 14000000
        list(relay._encode_frame(sample,index==0))
    assert relay.applied_bitrate==3_000_000 and relay.codec.width==1920 and relay.codec.height==1080
    assert len(created)==5 and relay.fixed_profile

    window=module.FastH264Encoder()
    def window_frame(index,relayed=False):
        sample=frame(index,fixed=False)
        sample.opaque={'fps':60,'windowVideo':True,'wifiRelayVideo':relayed}
        return sample
    window.target_bitrate=window.capacity_bitrate=350000
    list(window._encode_frame(window_frame(0),True))
    assert window.fixed_profile and window.applied_bitrate==8_000_000
    list(window._encode_frame(window_frame(1),False))
    assert window.codec_generations==1
    list(window._encode_frame(window_frame(2,True),False))
    assert not window.fixed_profile and window.applied_bitrate==3_000_000
    window.target_bitrate=window.capacity_bitrate=750000
    window.rate_stability=SimpleNamespace(should_change=lambda *args:True)
    list(window._encode_frame(window_frame(3,True),False))
    assert window.applied_bitrate==750000, 'Relay feedback must still handle real congestion'
    list(window._encode_frame(frame(4,fixed=False),False))
    assert not window.relay_window_video and not window.fixed_profile
    assert window.applied_bitrate==750000

def requested_native_snapshots_are_independent():
    encoder=module.FastH264Encoder()
    decoder=av.CodecContext.create('h264','r')
    decoder.thread_count=1
    refreshes=[]
    for index in range(11):
        frame=av.VideoFrame(640,360,'yuv420p')
        for plane in frame.planes:
            plane.update(bytes([96+index])*plane.buffer_size)
        frame.pts=index*1500
        frame.time_base=fractions.Fraction(1,90000)
        frame.opaque={'fps':60,'windowVideo':True,'windowRefresh':index in (3,7)}
        payloads,stamp=encoder.encode(frame)
        assert payloads and stamp==frame.pts
        decoded=decoder.decode(av.Packet(b''.join(h264_depayload(p) for p in payloads)))
        assert len(decoded)==1 and not decoded[0].is_corrupt
        if decoded[0].key_frame:
            refreshes.append(index)
    assert refreshes==[0,3,7], 'Only native refresh requests may bypass duplicate-PLI suppression'


requested_native_snapshots_are_independent()

def test_relay_decoder_recovery():
    delivery=module.DeliveryPolicy(60,fixed=True)
    delivery.relay_feedback(dict(report,lossDelta=100),1)
    encoder=module.FastH264Encoder()
    decoder=av.CodecContext.create('h264','r')
    decoder.thread_count=1
    actual=[]
    for i in range(32):
        if i==28:
            for moment in [3,5,7,9]:
                delivery.relay_feedback(dict(report,videoDecodedDelta=15),moment)
        picture=av.VideoFrame(640,360,'yuv420p')
        for plane in picture.planes:plane.update(bytes([90])*plane.buffer_size)
        picture.pts=i*6000
        picture.time_base=fractions.Fraction(1,90000)
        picture.opaque={'fps':60,'fixedProfile':True,'delivery':delivery,'wifiRelayVideo':True}
        payloads,_=encoder.encode(picture,force_keyframe=True)
        decoded=decoder.decode(av.Packet(b''.join(h264_depayload(p) for p in payloads)))
        assert len(decoded)==1 and not decoded[0].is_corrupt
        if decoded[0].key_frame:actual.append(i)
        assert encoder.applied_profile[:3]==(640,360,15 if i<28 else 60)
    assert actual[:2]==[0,23] and 28 in actual,actual
    assert encoder.codec_generations==2

test_relay_decoder_recovery()

print(json.dumps({'fixed1080Bitrate':8_000_000,'fixed60Fps':True,'relay1080Bitrate':3_000_000,'feedbackChanges':90,'feedbackEncoderRecreates':0,'explicitProfileChangesRecreateOnce':True,'hardwareCallsMocked':True,'desktopCaptured':False,'networkTraffic':False}))
