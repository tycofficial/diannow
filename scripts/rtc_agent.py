import os
os.environ['OPENBLAS_NUM_THREADS']='1'
os.environ['OMP_NUM_THREADS']='1'
import asyncio, concurrent.futures, fractions, json, time, sys, ctypes, getpass, hashlib, uuid, math
import threading
from collections import deque,OrderedDict
from pathlib import Path
import av, aiohttp
try:
    import cv2
    cv2.setNumThreads(2)
except ImportError:cv2=None
from aiohttp import web
from aiortc import RTCPeerConnection, RTCSessionDescription, RTCConfiguration, RTCIceServer, RTCRtpSender, VideoStreamTrack, MediaStreamTrack, MediaStreamError, sdp
from aiortc.codecs.h264 import H264Encoder
import aiortc.codecs, aiortc.rtcrtpsender
from remote_input import RemoteInput, MOTION_SUPERSEDED
from desktop_audio import DesktopAudioTrack, MicrophoneSink, TimelineOpusEncoder
from audio_receiver import install_audio_receive_buffers
from audio_routing import AudioRouter
from display_target import capture_target,open_capture,displays,set_preference,activate_virtual,STATE as DISPLAY_STATE
from display_switch import DisplaySwitchCoordinator
from low_latency_rtp import configure_video_playout_delay
from rtp_scheduling import install_cooperative_rtp_send
from rtp_send_time import install_rtp_send_time
from ice_consent import install_consent_window
from ice_mdns import enable_deferred_mdns
from turn_flow_control import install_turn_flow_control
from turn_route import select_udp_turn_route
from turn_fast_path import install_turn_fast_path
from capture_recovery import RecoveringCamera
from control_transport import isolate_control
from encoded_pipeline import install_encoded_pipeline
from media_encoder import install_media_encoder
from shared_video import SharedVideoProfiles,install_shared_catchup
from video_retransmission import install_video_retransmission
from bitrate_stability import BitrateStability
from stream_profile import stream_dimensions, stream_bitrate, monitor_profile, camera_bitrate
from session_state import SessionStateGate

import ipaddress
from aioice import ice as _aioice_ice

def _install_clean_host_addresses():
    if getattr(_aioice_ice.get_host_addresses,'_diannow_filtered',False):return
    original=_aioice_ice.get_host_addresses
    def filtered(use_ipv4=True,use_ipv6=True):
        addrs=original(use_ipv4=use_ipv4,use_ipv6=use_ipv6)
        clean=[]
        for addr in addrs:
            try:
                if ipaddress.ip_address(addr).is_link_local:continue
            except ValueError:pass
            clean.append(addr)
        return clean or addrs
    filtered._diannow_filtered=True
    _aioice_ice.get_host_addresses=filtered

_install_clean_host_addresses()

ROOT=Path(__file__).resolve().parent.parent
try:
    _set_dpi=ctypes.windll.user32.SetProcessDpiAwarenessContext
    _set_dpi.argtypes=[ctypes.c_void_p];_set_dpi.restype=ctypes.c_bool
    if not _set_dpi(ctypes.c_void_p(-4)):ctypes.windll.user32.SetProcessDPIAware()
except Exception:
    ctypes.windll.user32.SetProcessDPIAware()

def _effective_refresh(display):
    refresh=int(display.get('refresh') or 0)
    source=round(display.get('sourceHz') or 0)
    return max(30,min(240,max(refresh,source) or 60))

def desktop_ice_servers(config,turn_transport=None):
    servers=[]
    for server in config.get('iceServers',[]):
        urls=server.get('urls',[]);urls=[urls] if isinstance(urls,str) else urls
        # Keep direct candidates and the proved UDP relay first. aiortc uses
        # the first TURN URL, so the asynchronous selector checks reachability
        # before moving a UDP variant ahead of the existing TCP fallback.
        supported=[value for value in urls if isinstance(value,str) and value.startswith(('stun:','turn:','turns:'))]
        if turn_transport=='tcp':supported=[value for value in supported if value.startswith(('stun:','turns:')) or 'transport=tcp' in value]
        if supported:servers.append(RTCIceServer(urls=supported,username=server.get('username'),credential=server.get('credential')))
    return servers

def session_ice_servers(owner, preferences):
    # TURN's client transports are independent on the two legs. A phone
    # needing TCP must not force a working desktop UDP leg onto a slow TCP
    # path. The explicit desktop override exists only for route diagnostics.
    servers=getattr(owner,'ice_servers',[RTCIceServer(urls='stun:stun.hitv.com:3478')])
    if preferences.get('desktopRelayTransport')=='tcp':
        return desktop_ice_servers(getattr(owner,'ice_config',{}),turn_transport='tcp') or servers
    return servers

def video_codec_preferences():
    # RTX is a separate capability. Filtering it out disables the browser's
    # negotiated repair stream even when H264 itself is fully supported.
    return [codec for codec in RTCRtpSender.getCapabilities('video').codecs if codec.mimeType.lower() in ('video/h264','video/rtx')]

class WindowsTimerResolution:
    def __init__(self,milliseconds=1,winmm=None):self.milliseconds=milliseconds;self.winmm=winmm;self.active=False
    def __enter__(self):
        try:
            self.winmm=self.winmm or ctypes.WinDLL('winmm')
            self.active=self.winmm.timeBeginPeriod(self.milliseconds)==0
        except (OSError,AttributeError):self.active=False
        print(json.dumps({'timerResolutionMs':self.milliseconds if self.active else None}),flush=True)
        return self
    def __exit__(self,exc_type,exc_value,traceback):
        if self.active:
            self.active=False
            try:self.winmm.timeEndPeriod(self.milliseconds)
            except (OSError,AttributeError):pass
        return False

def independent_media_sender(sender,identity):
    # aiortc 1.15 exposes send(parameters), but has no setStreams API.
    # Keep the override scoped to this sender and match the advertised SDP.
    sender._stream_id=identity
    original_send=sender.send
    async def send(parameters):
        parameters.rtcp.cname=identity
        await original_send(parameters)
    sender.send=send

def independent_media_description(description,cnames,wifi_microphone=False):
    parsed=sdp.SessionDescription.parse(description.sdp)
    video_count=0
    for media in parsed.media:
        key=media.kind
        if key=='video':
            video_count+=1
            if video_count>1 and 'camera' in cnames:key='camera'
        if key in cnames:
            for source in media.ssrc:source.cname=cnames[key]
        if wifi_microphone and media.kind=='audio':
            for codec in media.rtp.codecs:
                if codec.mimeType.lower()=='audio/opus':
                    # Receiver preferences. Original-sound mode may carry stereo
                    # and quiet ambient audio; speech capture stays mono.
                    codec.parameters.update(stereo=1,maxaveragebitrate=128000,usedtx=0)
    return RTCSessionDescription(sdp=str(parsed),type=description.type)

class DeliveryPolicy:
    relay_rescue_bps=None
    relay_bad=relay_good=0
    relay_seen=None

    def relay_feedback(self, values, now):
        """Protect control and sound on a collapsing TURN route only.

        A quiet desktop, a low REMB or a single delayed packet is not evidence
        of a bad path. Require decoder starvation AND actual loss/repair.
        Keep the resolution and the user's requested profile for recovery.
        """
        if values.get('viewerVisible')!=1 or values.get('videoRequestedEnabled')!=1:return
        if self.relay_seen is not None:
            if now-self.relay_seen<.75:return
            if now-self.relay_seen>6:self.relay_good=self.relay_bad=0
        self.relay_seen=now
        loss=values.get('lossDelta',0)
        decoded=values.get('videoDecodedDelta',values.get('fps'))
        if decoded is None:return
        waiting=values.get('videoPresentationAgeMs',0)>1200 or decoded<=2
        # The receiver can reject incomplete frames and ask for new
        # keyframes before the interval's packetsLost delta catches up.
        # A single PLI on startup or a quiet desktop is not a loss signal.
        pli=values.get('videoPliDelta',0)
        broken=waiting and (loss>=10 or loss>=2 and pli>=1 or decoded==0 and pli>=2)
        self.relay_bad=self.relay_bad+1 if broken else 0
        self.relay_good=self.relay_good+1 if loss<=1 and decoded>2 and not waiting else 0
        if self.relay_rescue_bps is None and (self.relay_bad>=2 or broken and loss>=50):
            mbps=values.get('mbps',0)
            if 0<=mbps<self.bandwidth/1e6:
                self.relay_rescue_bps=max(160000,round(mbps*850000))
                if self.relay_rescue_bps<600000:
                    self.fps=min(self.max_fps,15)
                self.reason='relay-decoder-starvation'
                self.relay_good=0
        elif self.relay_rescue_bps is not None and self.relay_good>=4:
            self.relay_rescue_bps=None
            self.fps=self.max_fps
            self.reason='fixed-profile' if self.fixed else 'healthy-receiver-target'
            self.relay_good=self.relay_bad=0

    def __init__(self,max_fps,fixed=False):
        self.max_fps=max_fps;self.fps=max_fps;self.fixed=bool(fixed);self.bandwidth=14000000;self.frame_bytes=0;self.updated=0
        self.last_feedback=None;self.last_buffer=None;self.congestion_streak=0;self.buffer_growth_streak=0;self.reason='fixed-profile' if self.fixed else 'target-no-confirmed-congestion'
    def observe(self,size,now=None):
        self.frame_bytes=size if not self.frame_bytes else self.frame_bytes*.96+size*.04
        if self.fixed:return
        now=time.monotonic() if now is None else now
        # REMB may measure a mostly static desktop's offered traffic rather
        # than path capacity. Never turn that estimate alone into a hard cap.
        if self.fps<self.max_fps and now-self.updated>=5 and (self.last_feedback is None or now-self.last_feedback>=5):
            self.fps=min(self.max_fps,self.fps+5);self.updated=now;self.reason='probe-without-recent-congestion-feedback'
    def receiver_feedback(self,report,now=None):
        now=time.monotonic() if now is None else now
        # Hidden mobile pages throttle decoding/presentation. Their stale
        # buffer is not evidence that the active network needs a lower FPS.
        if report.get('viewerVisible')==0:return
        buffer=report.get('bufferMs');loss=report.get('lossDelta')
        number=lambda value:isinstance(value,(int,float)) and not isinstance(value,bool) and math.isfinite(value)
        if not number(buffer) or buffer<0:return
        lost=number(loss) and loss>0
        growing=self.last_buffer is not None and buffer-self.last_buffer>=15
        self.buffer_growth_streak=self.buffer_growth_streak+1 if growing and self.last_feedback is not None and now-self.last_feedback<=5 else 0
        congested=buffer>=250 or (lost and (growing or buffer>=80))
        self.last_feedback=now;self.last_buffer=buffer
        # Fixed profiles still need queue observations for transport repair
        # pacing. Recording feedback must never change their FPS or bitrate.
        if self.fixed:return
        self.congestion_streak=self.congestion_streak+1 if congested else 0
        if self.congestion_streak>=2 and now-self.updated>=4:
            floor=min(self.max_fps,20)
            budget=max(floor,min(self.max_fps,int(self.bandwidth*.8/(8*max(1,self.frame_bytes)))))
            gentle=max(floor,int(self.fps*.8))
            self.fps=max(gentle,min(self.fps-1,budget));self.updated=now
            self.reason='confirmed-loss-or-persistent-buffer'
        elif not lost and buffer<=80:
            self.fps=self.max_fps;self.updated=now;self.reason='healthy-receiver-target'
        elif not congested and self.fps<self.max_fps and now-self.updated>=5:
            self.fps=min(self.max_fps,self.fps+5);self.updated=now;self.reason='recovering-receiver-probe'

class FastH264Encoder(H264Encoder):
    minimum_idr_interval = .25

    def __init__(self):
        super().__init__()
        self.ready_pictures = deque()
        # Both codec configurations explicitly disable B frames. In the absence
        # of an AVPacket PTS, output pictures follow input submission order.
        self.submitted_stamps = deque(maxlen=128)
        self.last_picture_stamp = None
        self.single_refresh_from = None
        self.strict_refresh = False
        self.refresh_attempts = 0
        self.pruned_pictures = 0

    def _close_codec(self):
        codec, self.codec = self.codec, None
        if codec is not None:
            try:
                codec.close()
            except Exception:
                pass

    def prune_ready_pictures(self):
        if len(self.ready_pictures) <= 1:
            return 0
        latest_idr = None
        for index, (_, _, is_idr) in enumerate(self.ready_pictures):
            if is_idr:
                latest_idr = index
        if not latest_idr:
            return 0
        for _ in range(latest_idr):
            self.ready_pictures.popleft()
        self.pruned_pictures += latest_idr
        return latest_idr

    def has_ready_picture(self):
        return (
            bool(self.ready_pictures)
            and self.single_refresh_from is None
            and getattr(self, 'shared_stream', None) is None
        )

    def drain_ready_picture(self):
        if not self.has_ready_picture():
            return None
        self.prune_ready_pictures()
        return self.take_picture() if self.ready_pictures else None

    def require_keyframe(self):
        # A source switch or deliberate playback resume invalidates pixels
        # already in the pipeline even if an IDR was just sent.
        self.last_keyframe_seconds = None
        self.strict_refresh = True

    def may_refresh(self, frame):
        previous = getattr(self, 'last_keyframe_seconds', None)
        return previous is None or self.input_stamp(frame)/90000 - previous >= self.minimum_idr_interval

    def input_stamp(self, frame):
        if frame.pts is not None and frame.time_base:
            return round(frame.pts * frame.time_base * 90000)
        previous = self.submitted_stamps[-1] if self.submitted_stamps else self.last_picture_stamp
        return 0 if previous is None else previous + 1

    def picture_stamp(self, packet):
        if packet.pts is None:
            stamp = self.submitted_stamps.popleft() if self.submitted_stamps else self.last_picture_stamp + 1
        else:
            stamp = round(packet.pts * (packet.time_base or self.codec.time_base) * 90000)
            while self.submitted_stamps and self.submitted_stamps[0] <= stamp:
                self.submitted_stamps.popleft()
        if self.last_picture_stamp is not None:
            stamp = max(stamp, self.last_picture_stamp + 1)
        self.last_picture_stamp = stamp
        return stamp

    def take_picture(self):
        units, timestamp, self.last_encoded_idr = self.ready_pictures.popleft()
        return self._packetize(units), timestamp

    def encode_native(self, frame, force_keyframe=False):
        self._submit(frame, force_keyframe)
        self.prune_ready_pictures()
        return self.take_picture() if self.ready_pictures else ([], 0)

    def shared_delivery(self,entry):
        self.shared_serial,payloads,capture=entry
        if payloads:
            self.wait_shared_idr=False
            self.shared_pts=max(self.shared_pts+1,round((capture-self.shared_origin)*90000))
        return payloads,self.shared_pts
    def encode(self,frame,force_keyframe=False):
        meta=frame.opaque if isinstance(frame.opaque,dict) else {}
        window_refresh=meta.get('windowVideo') is True and meta.get('windowRefresh') is True
        if window_refresh:
            # Even with an IDR pending for an older frame, a fresh native
            # window snapshot must be independently decodable.
            self.single_refresh_from=None
            self.require_keyframe()
        force_keyframe=force_keyframe or window_refresh or meta.get('captureResumed') is True
        strict_refresh,self.strict_refresh=self.strict_refresh,False
        pool=meta.get('sharedVideo') if meta.get('fixedProfile') else None
        rescue=getattr(meta.get('delivery'),'relay_rescue_bps',None)
        if rescue and meta.get('wifiRelayVideo') and not meta.get('windowVideo') and not meta.get('cameraVideo'):
            # Snapshot before entering the pool. Feedback changes concurrently.
            pool=None
            frame.opaque={**meta,'relayRescueBps':rescue,'fps':meta['delivery'].fps}
            # A fresh IDR every quarter second can occupy the whole path
            # while the prior IDR is still in flight. A deliberate source
            # change still calls require_keyframe() and clears the timer.
            self.minimum_idr_interval=1.5
        elif meta.get('windowVideo') is True:
            # High-resolution window IDRs are large and slow on AMF.
            # Cooldown repeated RTCP PLI requests to prevent an IDR storm,
            # while deliberate refreshes/resizes still bypass via strict_refresh.
            pixels=frame.width*frame.height
            recent_ms=getattr(self,'recent_encode_ms',0) or 0
            if pixels>1920*1080 or recent_ms>=40:
                self.minimum_idr_interval=1.5 if recent_ms>=40 else 1.0
            else:
                self.minimum_idr_interval=.5
        else:
            self.minimum_idr_interval=type(self).minimum_idr_interval
        profile=(frame.width,frame.height,meta.get('fps'),bool(meta.get('wifiRelayVideo')),frame.format.name)
        if pool is not None:
            if getattr(self,'shared_key',None)!=profile or getattr(self,'shared_pool',None) is not pool:
                self.shared_stream=pool.join(profile,FastH264Encoder)
                self.shared_pool,self.shared_key,self.shared_serial=pool,profile,0
                self._close_codec()
                self.ready_pictures.clear()
                self.single_refresh_from = None
                self.refresh_attempts = 0
                self.wait_shared_idr=True
                self.shared_origin=meta['capturedAt']-float(frame.pts*frame.time_base)
                self.shared_pts=round(frame.pts*frame.time_base*90000)-1
            if force_keyframe and (strict_refresh or not self.shared_stream.recently_delivered_idr(self.shared_serial,meta['capturedAt'])):
                self.wait_shared_idr=True
            entry=self.shared_stream.read(self.shared_serial,frame,meta['capturedAt'],self.wait_shared_idr,FastH264Encoder.encode_native)
            self.fixed_profile=True
            self.relay_window_video=False
            self.profile_bitrate=getattr(self.shared_stream.encoder,'profile_bitrate',None) or stream_bitrate(frame.width,frame.height,meta['fps'])
            self.applied_profile=(frame.width,frame.height,meta['fps'],True)
            self.delivery=meta.get('delivery')
            self.codec_generations=getattr(self.shared_stream.encoder,'codec_generations',0)
            return self.shared_delivery(entry)
        if getattr(self,'shared_stream',None) is not None:
            self.shared_stream=self.shared_key=self.shared_pool=None
            self.last_keyframe_seconds=None
            force_keyframe=True
        # RTCP can repeat a PLI for the IDR just sent. Starting a new gate
        # during the throttle window used to discard .25s of valid P-frames.
        if force_keyframe and self.single_refresh_from is None and (strict_refresh or self.may_refresh(frame)):
            self.ready_pictures.clear()
            self.single_refresh_from = self.input_stamp(frame)
            self.refresh_attempts = 0
        if self.single_refresh_from is None:
            return self.encode_native(frame)
        # A hardware submission can return older P pictures, or even a
        # previously requested IDR, before this recovery picture appears.
        before_gen = getattr(self, 'codec_generations', 0)
        self._submit(frame, True)
        if getattr(self, 'codec_generations', 0) != before_gen:
            self.single_refresh_from = self.input_stamp(frame)
            self.refresh_attempts = 0
        self.prune_ready_pictures()
        missed_target = False
        while self.ready_pictures:
            _, stamp, keyframe = self.ready_pictures[0]
            if keyframe and stamp >= self.single_refresh_from:
                self.single_refresh_from = None
                self.refresh_attempts = 0
                return self.take_picture()
            if not keyframe and stamp >= self.single_refresh_from:
                missed_target = True
            self.ready_pictures.popleft()
        if missed_target and self.refresh_attempts < 2:
            self.refresh_attempts += 1
            self.last_keyframe_seconds = None
        return [], 0
    @property
    def target_bitrate(self):
        if getattr(self,'fixed_profile',False):return self.profile_bitrate
        profile=getattr(self,'profile_bitrate',100000000)
        default_rate=profile if profile<100000000 else 8000000
        capacity=getattr(self,'capacity_bitrate',getattr(self,'requested_bitrate',default_rate))
        if getattr(self,'camera_video',False):capacity=min(capacity,getattr(self,'requested_bitrate',profile))
        return min(profile,capacity)
    @target_bitrate.setter
    def target_bitrate(self,value):
        self.requested_bitrate=max(350000,min(int(value),100000000))
        if getattr(self,'delivery',None) and not getattr(self,'fixed_profile',False):self.delivery.bandwidth=self.requested_bitrate
    def _encode_frame(self, frame, force_keyframe):
        # Raw NAL iterator for callers inspecting SPS/PPS and refresh pictures.
        self._submit(frame,force_keyframe)
        while self.ready_pictures:
            units,_,self.last_encoded_idr=self.ready_pictures.popleft()
            yield from units

    def _submit(self, frame, force_keyframe):
        # PyAV raises MemoryError both for a failed frame conversion and for
        # ENOMEM returned by a hardware encoder. Letting it escape permanently
        # ends aiortc's RTP task, including for every viewer sharing this codec.
        # Discard dependent pictures, back off briefly and restart on an IDR.
        # No packets or successful frames are reported for the failed input.
        retry=getattr(self,'memory_retry_at',0)
        if retry and time.monotonic()<retry:return
        try:
            self._submit_picture(frame,force_keyframe)
        except MemoryError:
            self._close_codec()
            self.ready_pictures.clear()
            self.submitted_stamps.clear()
            self.last_keyframe_seconds=None
            self.memory_retries=getattr(self,'memory_retries',0)+1
            self.memory_retry_at=time.monotonic()+(.25 if retry else .05)
        else:
            if retry:self.memory_retry_at=0

    def _submit_picture(self, frame, force_keyframe):
        metadata=frame.opaque if isinstance(frame.opaque,dict) else {'fps':frame.opaque or 60}
        window_video=metadata.get('windowVideo') is True
        self.camera_video=metadata.get('cameraVideo') is True
        relayed=bool(metadata.get('wifiRelayVideo'))
        relay_window=window_video and relayed
        self.fixed_profile=metadata.get('fixedProfile') is True or window_video and not relayed
        self.profile_bitrate=stream_bitrate(frame.width,frame.height,metadata['fps'])
        if relayed:
            self.profile_bitrate=min(self.profile_bitrate,max(900000,round(self.profile_bitrate*.375)))
        rescue=metadata.get('relayRescueBps') if relayed else None
        if rescue:
            self.profile_bitrate=min(self.profile_bitrate,rescue)
        if rescue!=getattr(self,'active_relay_rescue',None):
            self.active_relay_rescue=rescue
            self._close_codec();force_keyframe=True;self.last_keyframe_seconds=None
        if self.camera_video:
            self.profile_bitrate=camera_bitrate(frame.width,frame.height,metadata['fps'],relayed)
        if relay_window and not getattr(self,'relay_window_video',False):
            # A silent previous source can leave an obsolete low REMB/capacity
            # estimate. Seed the relayed window within the existing route cap,
            # then allow actual feedback to reduce it as with other streams.
            self.requested_bitrate=self.capacity_bitrate=self.profile_bitrate
        self.relay_window_video=relay_window
        self.delivery=metadata.get('delivery')
        if self.delivery:self.delivery.bandwidth=self.target_bitrate
        profile=(frame.width,frame.height,int(metadata['fps']),self.fixed_profile)
        if self.codec and getattr(self,'applied_profile',None)!=profile:
            self._close_codec();force_keyframe=True;self.last_keyframe_seconds=None
        if self.codec and self.codec.name=='h264_amf' and not self.fixed_profile:
            applied=getattr(self,'applied_bitrate',self.codec.bit_rate)
            if not getattr(self,'rate_stability',None):self.rate_stability=BitrateStability()
            if self.rate_stability.should_change(applied,self.target_bitrate,time.monotonic(),self.created):
                self._close_codec();force_keyframe=True;self.last_keyframe_seconds=None
        frame_seconds=self.input_stamp(frame)/90000
        last_refresh=getattr(self,'last_keyframe_seconds',None)
        force_keyframe=last_refresh is None or frame_seconds-last_refresh>=30 or (force_keyframe and frame_seconds-last_refresh>=self.minimum_idr_interval)
        if force_keyframe:self.last_keyframe_seconds=frame_seconds
        frame.pict_type=av.video.frame.PictureType.I if force_keyframe else av.video.frame.PictureType.NONE
        if self.codec is None:
            self.ready_pictures.clear()
            self.submitted_stamps.clear()
            encoders=['h264_amf','libx264'] if frame.format.name=='bgra' and not getattr(self,'hardware_failed',False) else ['libx264']
            if rescue and rescue<600000 and frame.width*frame.height<=1920*1080:
                encoders=['libx264']
            for encoder in encoders:
                try:
                    codec=av.CodecContext.create(encoder,'w');codec.width=frame.width;codec.height=frame.height;codec.pix_fmt='bgra' if encoder=='h264_amf' else 'yuv420p';codec.bit_rate=self.target_bitrate
                    target_fps=metadata['fps']
                    codec.framerate=fractions.Fraction(int(target_fps));codec.time_base=fractions.Fraction(1,90000);codec.gop_size=max(60,int(target_fps*30));codec.max_b_frames=0
                    if encoder=='libx264':codec.profile='Baseline'
                    level='6.0' if frame.width*frame.height*target_fps>3840*2160*60 else ('5.2' if frame.width*frame.height>1920*1080 else '4.2')
                    amf_quality = 'balanced' if self.camera_video else 'speed'
                    amf_detail = '1' if self.camera_video else '0'
                    codec.options=({'usage':'ultralowlatency','quality':amf_quality,'rc':'cbr','profile':'constrained_baseline','forced_idr':'1','async_depth':'1','enforce_hrd':'0','filler_data':'0','latency':'true','preencode':'0','preanalysis':'0','vbaq':amf_detail,'me_quarter_pel':amf_detail,'high_motion_quality_boost_enable':'0'} if encoder=='h264_amf' else {'preset':'ultrafast','tune':'zerolatency','level':level,'x264-params':'bframes=0:rc-lookahead=0:sync-lookahead=0:scenecut=0'})
                    if rescue and encoder=='libx264':
                        kbps=max(1,self.target_bitrate//1000)
                        opts=codec.options
                        codec.options={**opts,'x264-params':opts['x264-params']+f':vbv-maxrate={kbps}:vbv-bufsize={max(64,kbps//2)}:vbv-init=0.85'}
                    codec.thread_count=4;codec.open();self.codec=codec;self.created=time.monotonic();self.applied_bitrate=self.target_bitrate;self.applied_profile=profile;self.parameter_sets={};self.codec_generations=getattr(self,'codec_generations',0)+1
                    details={'encoder':encoder,'targetFps':target_fps,'fixedProfile':self.fixed_profile,'bitrate':self.applied_bitrate,'sessionId':metadata.get('sessionId')}
                    if window_video:
                        details.update(windowVideo=True,width=frame.width,height=frame.height,relayed=relayed)
                    print(json.dumps(details),flush=True);break
                except MemoryError:
                    # Starting a second codec while the first allocation
                    # failed only increases memory pressure.
                    raise
                except Exception as error:
                    if encoder=='h264_amf':self.hardware_failed=True
                    print(json.dumps({'encoderFallback':encoder,'reason':str(error)}),flush=True)
            if self.codec is None:raise RuntimeError('No H264 encoder is available.')
        if self.codec.pix_fmt!=frame.format.name:frame=frame.reformat(format=self.codec.pix_fmt,threads=4)
        if self.codec.name!='h264_amf':self.codec.bit_rate=self.target_bitrate
        self.submitted_stamps.append(self.input_stamp(frame))
        started=time.perf_counter();packets=self.codec.encode(frame)
        elapsed_s=time.perf_counter()-started
        self.encode_total=getattr(self,'encode_total',0)+elapsed_s;self.encode_count=getattr(self,'encode_count',0)+1
        prev_ema=getattr(self,'recent_encode_ms',None)
        self.recent_encode_ms=elapsed_s*1000 if prev_ema is None else (prev_ema*0.8+elapsed_s*200)
        if self.encode_count%300==0:print(json.dumps({'encodeMs':round(1000*self.encode_total/self.encode_count,2),'sessionId':metadata.get('sessionId')}),flush=True)
        # FFmpeg can return several pictures from one hardware submission.
        # Each AVPacket needs its own RTP timestamp and final marker.
        for packet in packets:
            data = bytes(packet)
            units = list(self._split_bitstream(data))
            if not units:
                continue
            if self.delivery and not packet.is_keyframe:
                self.delivery.observe(len(data))
            parameters = getattr(self, 'parameter_sets', {})
            for unit in units:
                kind = unit[0] & 31
                if kind in (7, 8):
                    parameters[kind] = unit
            self.parameter_sets = parameters
            is_idr = any(unit[0] & 31 == 5 for unit in units)
            if is_idr:
                present = {unit[0] & 31 for unit in units}
                units = [parameters[kind] for kind in (7, 8) if kind in parameters and kind not in present] + units
            timestamp = self.picture_stamp(packet)
            self.ready_pictures.append((units, timestamp, is_idr))

original_encoder=aiortc.codecs.get_encoder
def encoder_factory(codec):
    kind=codec.mimeType.lower()
    if kind=='video/h264':return FastH264Encoder()
    if kind=='audio/opus':return TimelineOpusEncoder()
    return original_encoder(codec)
aiortc.codecs.get_encoder=encoder_factory
aiortc.rtcrtpsender.get_encoder=encoder_factory

_HARDWARE_BGRA_CACHE=None

def hardware_bgra_available():
    global _HARDWARE_BGRA_CACHE
    if _HARDWARE_BGRA_CACHE is not None:return _HARDWARE_BGRA_CACHE
    try:
        codec=av.CodecContext.create('h264_amf','w');codec.width=1920;codec.height=1080;codec.pix_fmt='bgra';codec.time_base=fractions.Fraction(1,90000);codec.framerate=60
        codec.options={'usage':'ultralowlatency','quality':'speed','rc':'cqp','qp_i':'16','qp_p':'16','profile':'constrained_baseline'}
        codec.open();frame=av.VideoFrame(1920,1080,'bgra');frame.pts=0
        for plane in frame.planes:plane.update(bytes(plane.buffer_size))
        _HARDWARE_BGRA_CACHE=bool(codec.encode(frame)+codec.encode(None))
        return _HARDWARE_BGRA_CACHE
    except Exception:
        _HARDWARE_BGRA_CACHE=False
        return False

class DesktopCaptureUnavailable(RuntimeError):
    """Recoverable lack of a fresh desktop frame."""


class SharedFrameSource:
    """One latest immutable raw/converted snapshot per source refresh tick."""
    def __init__(self,camera,refresh=60,clock=time.perf_counter,hardware=False):
        self.camera=camera;self.refresh=max(1,refresh);self.clock=clock;self.lock=threading.Lock();self.closed=False
        self.raw=None;self.tick=None;self.captured_at=None;self.converted=OrderedDict();self.reformatter=av.video.reformatter.VideoReformatter()
        self.video_profiles=SharedVideoProfiles()
        self.grabs=0;self.conversions=0;self.hardware=hardware;self.conversion_locks={};self.local=threading.local()
        self.condition=threading.Condition();self.reader=None;self.generation=0;self.reader_error=None
        self.capture_epoch = 0
        self.camera_diagnostics=None
        self.present_stamps=OrderedDict()
    def _capture(self):
        next_sample=0
        last_stamp=None
        last_present=last_publish=0
        while not self.closed:
            if not self.camera.is_capturing:time.sleep(.025);continue
            try:
                # The diagnostics property takes the same lock as native
                # DXGI teardown/startup. Never acquire it on the ICE loop.
                if time.monotonic()>=next_sample:
                    self.camera_diagnostics=getattr(self.camera,'diagnostics',None)
                    next_sample=time.monotonic()+1
                with self.condition:epoch=self.capture_epoch
                # DXcam already paces its producer and blocks this call until
                # the next buffered frame. A second sleep drifts below 60Hz
                # under normal Windows sleep overshoot, then skips frames.
                image=self.camera.get_latest_frame()
                if image is None:time.sleep(.01);continue
                image.setflags(write=False)
                with self.condition:
                    if epoch != self.capture_epoch:continue
                    captured=self.clock()
                    stamp=getattr(self.camera,'source_stamp',None)
                    # Don't push DXcam's synthetic video_mode duplicates through
                    # the GPU at display rate. Flush one delayed AMF picture
                    # after motion, then keep a sparse idle signal for Safari.
                    if stamp is not None and stamp==last_stamp and self.raw is not None:
                        minimum=.026 if last_publish==last_present else .125
                        if captured-last_publish<minimum:continue
                    else:
                        last_present=captured
                    last_stamp,last_publish=stamp,captured
                    self.present_stamps[captured]=stamp
                    if len(self.present_stamps)>256:self.present_stamps.popitem(last=False)
                    self.raw=image;self.captured_at=captured;self.generation+=1;self.grabs+=1;self.reader_error=None;self.condition.notify_all()
            except Exception as error:
                with self.condition:self.reader_error=str(error);self.condition.notify_all()
                time.sleep(.05)
    def snapshot(self,after=None):
        with self.condition:
            if self.reader is None:
                self.reader=threading.Thread(target=self._capture,name='LatestDesktopFrame',daemon=True);self.reader.start()
            # Leave headroom for bounded output-loss recovery before the
            # track's eight-second frame watchdog tears down a healthy peer.
            epoch=self.capture_epoch
            if not self.condition.wait_for(lambda:self.closed or self.capture_epoch!=epoch or (self.raw is not None and (after is None or self.captured_at>after) and self.clock()-self.captured_at<2),timeout=6):
                raise DesktopCaptureUnavailable(self.reader_error or 'Desktop capture is temporarily unavailable.')
            if self.closed:raise RuntimeError('Desktop frame source is closed.')
            if epoch!=self.capture_epoch:raise DesktopCaptureUnavailable('Desktop capture was replaced.')
            return self.raw,self.captured_at,self.generation
    def get_yuv(self,width,height,after=None):
        started=self.clock();key=(width,height)
        with self.lock:
            if self.closed:raise RuntimeError('Desktop frame source is closed.')
            conversion_lock=self.conversion_locks.setdefault(key,threading.Lock())
        # Different resolutions may convert in parallel; viewers at one
        # resolution share one immutable result for the current capture tick.
        raw,captured_at,tick=self.snapshot(after)
        with conversion_lock:
            with self.lock:
                if self.closed:raise RuntimeError('Desktop frame source is closed.')
                if not self.camera.is_capturing:raise DesktopCaptureUnavailable('Desktop capture is restarting.')
                if self.tick is None or tick>self.tick:self.tick=tick;self.converted.clear()
                ready=self.clock()
                if tick==self.tick and key in self.converted:
                    pixels=self.converted[key];self.converted.move_to_end(key)
                    return pixels,captured_at,ready-started,self.clock()-ready
            converted=False
            if self.hardware and raw.shape[:2]==(height,width):pixels=raw
            elif self.hardware and cv2 is not None:
                pixels=cv2.resize(raw,(width,height),interpolation=cv2.INTER_LINEAR);converted=True
            else:
                reformatter=getattr(self.local,'reformatter',None)
                if reformatter is None:self.local.reformatter=reformatter=av.video.reformatter.VideoReformatter()
                frame=av.VideoFrame.from_numpy_buffer(raw,format='bgra')
                frame=reformatter.reformat(frame,width=width,height=height,format='bgra' if self.hardware else 'yuv420p',threads=2,interpolation='BILINEAR')
                pixels=frame.to_ndarray();converted=True
            pixels.setflags(write=False)
            with self.lock:
                if self.closed:raise RuntimeError('Desktop frame source is closed.')
                self.conversions+=int(converted)
                if tick==self.tick:
                    self.converted[key]=pixels
                    while len(self.converted)>4:self.converted.popitem(last=False)
            return pixels,captured_at,ready-started,self.clock()-ready
    def close(self):
        with self.condition:self.closed=True;self.condition.notify_all()
        with self.lock:
            self.closed=True;self.raw=None;self.converted.clear()
    def stop_capture(self):
        # Prevent a concurrent grab() from falling through to DXGI's one-shot
        # path after capture stops. Frame workers only read the ring buffer.
        with self.lock:
            self.camera.stop()
            with self.condition:
                self.capture_epoch+=1;self.raw=None;self.captured_at=None
                self.condition.notify_all()
            self.tick=None;self.converted.clear()

class DesktopTrack(VideoStreamTrack):
    frame_timeout=8
    capture_recovery_limit=12
    def __init__(self,camera,width,height,fps,session_id=None,frame_source=None,fixed_profile=False):
        super().__init__();self.camera=camera;self.width=width;self.height=height;self.fps=fps;self.fixed_profile=bool(fixed_profile);self.session_id=session_id;self.delivery=DeliveryPolicy(fps,fixed=self.fixed_profile);self.last_delivery=0;self.first=None;self.sent=0;self.frame_samples=deque(maxlen=1024);self.frame_source=frame_source or SharedFrameSource(camera,max(60,fps));self.owns_frame_source=frame_source is None;self.capture_pool=concurrent.futures.ThreadPoolExecutor(max_workers=1,thread_name_prefix='FrameRead')
        self.streaming=asyncio.Event();self.streaming.set()
        self.desktop_streaming=True
        self._source_changed=None
        self.window_frames=None
        self.last_output_pts=-1
        self.present_samples=deque(maxlen=1024)
        self.present_count=0
        self.last_present_stamp=None
        self.capture_recovery_started=None
        self.extended_source=False
        self.on_capture_lost=None
    def set_streaming(self,enabled):
        self.desktop_streaming=enabled
        if enabled or self.window_frames is not None and self.window_frames.source is not None:
            self.streaming.set()
        elif self.streaming.is_set():
            self.streaming.clear()
            self.invalidate_source()
    def invalidate_source(self):
        self.stream_epoch = getattr(self, 'stream_epoch', 0) + 1
        # Wake recv immediately. A Windows grab can outlive the source, and
        # cancelling its executor Future alone cannot interrupt native code.
        changed=getattr(self,'_source_changed',None)
        self._source_changed=None
        if changed is not None and not changed.done():changed.set_result(None)
        if hasattr(self,'present_samples'):
            self.present_samples.clear()
            self.frame_samples.clear()
            self.last_present_stamp=None
        self.capture_recovery_started=None
        pending, self.prefetch = getattr(self, 'prefetch', None), None
        if pending is not None:
            pending.add_done_callback(lambda f: None if f.cancelled() else f.exception())
    def switch_source(self,camera,frame_source,width,height,fps,*,extended=False,on_capture_lost=None):
        self.camera=camera
        self.frame_source=frame_source
        self.previous_capture=None
        self.extended_source=bool(extended)
        self.on_capture_lost=on_capture_lost
        self.width=width
        self.height=height
        self.fps=fps
        self.delivery=DeliveryPolicy(fps,fixed=self.fixed_profile)
        self.last_delivery=0
        self.invalidate_source()
    def set_window_source(self,source):
        if self.window_frames is None or self.window_frames.source is source:
            return
        self.invalidate_source()
        self.window_frames.attach(source)
        self.set_streaming(self.desktop_streaming)
    def record_present(self,frame,now):
        meta=getattr(frame,'opaque',None)
        if not isinstance(meta,dict):return
        if meta.get('windowVideo'):
            fresh=meta.get('windowFresh')
        else:
            stamp=getattr(self.frame_source,'present_stamps',{}).get(meta.get('capturedAt'))
            fresh=None if stamp is None else stamp!=self.last_present_stamp
            self.last_present_stamp=stamp
        if fresh is None:
            self.present_samples.clear()
            return
        self.present_count+=int(fresh)
        self.present_samples.append((now,self.present_count))
    def fresh_fps(self,now=None):
        now=time.perf_counter() if now is None else now
        first=next((v for v in self.present_samples if v[0]>=now-3),None)
        if first is None or now-first[0]<.5:return None
        return round((self.present_count-first[1])/(now-first[0]),1)
    def delivery_diagnostics(self,now=None):
        now=time.perf_counter() if now is None else now
        samples=[sample for sample in list(self.frame_samples) if sample[0]>=now-5]
        actual=(samples[-1][1]-samples[0][1])/(samples[-1][0]-samples[0][0]) if len(samples)>1 and samples[-1][0]>samples[0][0] else 0
        return {'deliveryFps':self.delivery.fps,'estimatedMbps':round(self.delivery.bandwidth/1e6,3),'avgFrameKB':round(self.delivery.frame_bytes/1024,2),'actualFps':round(actual,1),'deliveryTargetFps':self.delivery.max_fps,'deliveryReason':self.delivery.reason}
    def read_frame(self):
        epoch=getattr(self,'stream_epoch',0)
        pixels,captured_at,read_time,convert_time=self.frame_source.get_yuv(self.width,self.height,getattr(self,'previous_capture',None))
        if epoch!=getattr(self,'stream_epoch',0):return None
        self.previous_capture=captured_at
        now=time.perf_counter();self.first=self.first or now
        # Never share AVFrame metadata/pict_type across encoder threads.
        frame=av.VideoFrame.from_numpy_buffer(pixels,format='bgra' if pixels.ndim==3 else 'yuv420p')
        frame.opaque={'fps':self.fps,'fixedProfile':self.fixed_profile,'delivery':self.delivery,'sessionId':self.session_id,'preparedAt':now,'capturedAt':captured_at,'wifiRelayVideo':getattr(self,'wifi_relay_video',False)}
        if self.fixed_profile and getattr(self,'share_video',False) and not getattr(self,'extended_source',False):
            frame.opaque={**frame.opaque,'sharedVideo':self.frame_source.video_profiles}
        frame.pts=round((now-self.first)*90000);frame.time_base=fractions.Fraction(1,90000)
        self.read_frames=getattr(self,'read_frames',0)+1
        self.read_total=getattr(self,'read_total',0)+read_time;self.convert_total=getattr(self,'convert_total',0)+convert_time
        if self.read_frames%300==0:print(json.dumps({'sessionId':self.session_id,'width':self.width,'height':self.height,'targetFps':self.fps,'sentFrames':self.sent,'sourceFps':round(self.sent/max(.01,now-self.first),1),'captureWaitMs':round(1000*self.read_total/self.read_frames,2),'convertMs':round(1000*self.convert_total/self.read_frames,2),'sharedGrabs':self.frame_source.grabs,'sharedConversions':self.frame_source.conversions,**self.delivery_diagnostics(now)}),flush=True)
        return frame
    # Only the next video capture yields. Never hold an encoded frame, the
    # input worker, the audio sender or a shared transport lock here.
    control_priority_until=0.0
    encode_pressure_until=0.0
    def control_capture_delay(self,now):
        if not self.frame_samples:return 0.0
        last=self.frame_samples[-1][0]
        return max(0.0,min(self.control_priority_until,last+.1)-now,
                   min(self.encode_pressure_until,last+1/15)-now)
    async def recv(self):
        while True:
            await self.streaming.wait()
            if self.readyState!='live':raise MediaStreamError
            allowed = getattr(self, 'wifi_access_allowed', None)
            if allowed and not allowed():raise MediaStreamError
            if self.control_priority_until or self.encode_pressure_until:
                delay=self.control_capture_delay(time.perf_counter())
                if delay>0:
                    await asyncio.sleep(delay)
                    continue  # recheck access, streaming and source after yielding
            epoch = getattr(self, 'stream_epoch', 0)
            source=self.window_frames.source if self.window_frames else None
            try:
                frame = await self.window_frames.next_frame(source) if source else await self._read_streaming(epoch)
            except (DesktopCaptureUnavailable,MemoryError) as error:
                if epoch!=getattr(self,'stream_epoch',0):continue
                now=time.perf_counter()
                if self.capture_recovery_started is None:
                    self.capture_recovery_started=now
                    print(json.dumps({'sessionId':self.session_id,'videoRecovery':'waiting-for-capture'}),flush=True)
                elif now-self.capture_recovery_started>=self.capture_recovery_limit:
                    if getattr(self,'extended_source',False) and getattr(self,'on_capture_lost',None) is not None:
                        self.prefetch=None
                        self.streaming.clear()
                        self.on_capture_lost(error)
                        continue
                    raise RuntimeError('Desktop capture did not recover.') from error
                self.prefetch=None
                await asyncio.sleep(.05)
                continue
            except RuntimeError as error:
                if epoch == getattr(self, 'stream_epoch', 0):
                    if getattr(self,'extended_source',False) and getattr(self,'on_capture_lost',None) is not None:
                        self.prefetch=None
                        self.streaming.clear()
                        self.on_capture_lost(error)
                        continue
                    raise
                continue
            if frame is not None and epoch == getattr(self, 'stream_epoch', 0):
                # The lid or lock may have changed during native capture.
                if allowed and not allowed():raise MediaStreamError
                if self.capture_recovery_started is not None:
                    self.capture_recovery_started=None
                    frame.opaque={**frame.opaque,'captureResumed':True}
                    print(json.dumps({'sessionId':self.session_id,'videoRecovery':'capture-resumed'}),flush=True)
                if source:
                    now=time.perf_counter()
                    self.first=self.first or now
                    frame.pts=round((now-self.first)*90000)
                    frame.time_base=fractions.Fraction(1,90000)
                    self.sent+=1
                    self.frame_samples.append((now,self.sent))
                if self.window_frames is not None:
                    frame.pts=max(frame.pts,self.last_output_pts+1)
                    self.last_output_pts=frame.pts
                if hasattr(self,'present_samples'):
                    self.record_present(frame,time.perf_counter())
                return frame

    def _producer_paced(self):
        # Streaming is enabled by update_capture_tracks only after a successful
        # start. is_capturing can block for seconds behind the producer lock
        # during recovery. The worker validates availability before conversion.
        return self.camera is not None and self.delivery.fps>=getattr(self.frame_source,'refresh',self.delivery.fps)

    async def _prepared_frame(self,pending):
        # Keep exactly one worker for a frame even when the event loop was
        # descheduled. A delayed timeout can run before an already queued
        # worker callback. Give it one short, bounded chance to drain.
        started=time.perf_counter()
        try:
            if self._source_changed is None:self._source_changed=asyncio.get_running_loop().create_future()
            changed=self._source_changed
            waiting=(pending,changed)
            done,_=await asyncio.wait(waiting,timeout=self.frame_timeout,return_when=asyncio.FIRST_COMPLETED)
            if not done:
                now=time.perf_counter()
                if now-started>=self.frame_timeout+.25 or now<getattr(self,'loop_grace_until',0):
                    await asyncio.wait(waiting,timeout=1,return_when=asyncio.FIRST_COMPLETED)
            if changed.done():
                if pending.done() and not pending.cancelled():pending.exception()
                return None
            if not pending.done():
                raise RuntimeError('Desktop frame preparation stalled; reconnecting.')
            return pending.result()
        finally:
            if not pending.done() and pending is not getattr(self,'prefetch',None):
                pending.cancel()

    def _refresh_raw_frame(self,frame,interval,requested_at=None):
        if frame is None:return False
        if getattr(frame,'width',self.width)!=self.width or getattr(frame,'height',self.height)!=self.height:return True
        metadata=getattr(frame,'opaque',None)
        ready=metadata.get('preparedAt') if isinstance(metadata,dict) else None
        if ready is None:return False
        # A completed worker can sit unobserved while the event loop is busy.
        # Exclude capture/conversion and allow for a normal pacing sleep.
        already_old=requested_at is not None and requested_at-ready>max(.020,1.25*interval)
        if already_old or time.perf_counter()-ready>max(.060,2*interval):
            self.raw_refreshes=getattr(self,'raw_refreshes',0)+1
            return True
        return False

    async def _read_streaming(self, epoch):
        if self.readyState!='live':raise MediaStreamError
        # A video ICE transport may finish before control/audio do. Until the
        # whole peer connects, do not allocate/convert/encode throwaway frames.
        await self.streaming.wait()
        if self.readyState!='live':raise MediaStreamError
        loop=asyncio.get_running_loop()
        # When DXCamera already paces capture at the target display refresh,
        # avoid stacking a second out-of-phase asyncio.sleep timer and a stale
        # prefetched frame on top of it: read the newest hardware frame on demand.
        hardware_paced=self._producer_paced() and getattr(self,'prefetch',None) is None
        if hardware_paced:
            frame=await self._prepared_frame(loop.run_in_executor(self.capture_pool,self.read_frame))
            if epoch != getattr(self, 'stream_epoch', 0):return None
            if self._refresh_raw_frame(frame,1/self.delivery.fps):
                frame=await self._prepared_frame(loop.run_in_executor(self.capture_pool,self.read_frame))
                if epoch != getattr(self, 'stream_epoch', 0):return None
            self.last_delivery=time.perf_counter()
            self.sent+=1;self.frame_samples.append((self.last_delivery,self.sent))
            return frame
        pending=getattr(self,'prefetch',None)
        prefetched=pending is not None
        if not prefetched:
            pending=self.prefetch=loop.run_in_executor(self.capture_pool,self.read_frame)
        interval=1/self.delivery.fps;deadline=self.last_delivery+interval;now=time.perf_counter()
        # Pace frame starts. Conversion and encoding consume this frame's
        # budget instead of being added after a full frame interval.
        if now-deadline>=interval:deadline=now
        pause=deadline-now
        if pause>0:await asyncio.sleep(pause)
        self.last_delivery=deadline
        if epoch != getattr(self, 'stream_epoch', 0):return None
        frame=await self._prepared_frame(pending)
        if epoch != getattr(self, 'stream_epoch', 0):return None
        # Replace at most once, and only before encoding. Never drop an
        # encoded reference picture or spin trying to catch up after a stall.
        if self._refresh_raw_frame(frame,interval,now if prefetched else None):
            self.prefetch=loop.run_in_executor(self.capture_pool,self.read_frame)
            frame=await self._prepared_frame(self.prefetch)
        if epoch != getattr(self, 'stream_epoch', 0):return None
        self.sent+=1;self.frame_samples.append((time.perf_counter(),self.sent))
        # A single prepared frame overlaps conversion with the previous
        # frame's AMF encoder. Never accumulate a queue under CPU load.
        if epoch == getattr(self, 'stream_epoch', 0):
            defer=max(self.control_priority_until,self.encode_pressure_until)>time.perf_counter()
            self.prefetch=None if self._producer_paced() or defer else loop.run_in_executor(self.capture_pool,self.read_frame)
        return frame
    def stop(self):
        super().stop()
        if self.window_frames is not None:self.window_frames.attach(None)
        self.streaming.set() # Wake a paused recv so teardown cannot hang.
        pending=getattr(self,'prefetch',None)
        if pending:
            pending.cancel()
            # Observe errors from a worker that finishes during shutdown.
            def observed(future):
                if not future.cancelled():future.exception()
            pending.add_done_callback(observed)
        self.capture_pool.shutdown(wait=False,cancel_futures=True)
        if self.owns_frame_source:self.frame_source.close()

class MediaDevices:
    """Serialize blocking PortAudio lifecycle away from the media event loop."""
    def __init__(self):
        self.pool=concurrent.futures.ThreadPoolExecutor(max_workers=1,thread_name_prefix='MediaDevices')
        self.cleanup_tasks=set();self.open_tasks=set();self.closed=False
    async def call(self,function,*args):
        return await asyncio.shield(asyncio.get_running_loop().run_in_executor(self.pool,function,*args))
    async def open(self,factory,close_method):
        if self.closed:raise RuntimeError('Media devices are closed.')
        completion=asyncio.get_running_loop().create_future();self.open_tasks.add(completion)
        pending=asyncio.get_running_loop().run_in_executor(self.pool,factory)
        disposed=False
        try:
            resource=await asyncio.shield(pending)
            if self.closed:
                disposed=True
                await self.call(getattr(resource,close_method))
                raise RuntimeError('Media devices closed during setup.')
            return resource
        except BaseException:
            # Cancelling run_in_executor cannot stop its running constructor.
            # Retain ownership until a late resource has been closed.
            async def reclaim():
                try:
                    resource=await asyncio.shield(pending)
                    if not disposed:await self.call(getattr(resource,close_method))
                except Exception as error:print(json.dumps({'mediaCleanupError':str(error)}),flush=True)
            cleanup=asyncio.create_task(reclaim());self.cleanup_tasks.add(cleanup);cleanup.add_done_callback(self.cleanup_tasks.discard)
            raise
        finally:
            self.open_tasks.discard(completion)
            if not completion.done():completion.set_result(None)
    def nonblocking_track_stop(self,track):
        original_stop=track.stop;pending=None
        def stop():
            nonlocal pending
            # aiortc calls stop() directly when its RTP task ends. Emit the
            # public track event here; PortAudio teardown stays on its worker.
            MediaStreamTrack.stop(track)
            if pending is None:pending=self.pool.submit(original_stop)
            return pending
        track.stop=stop
    async def close_track(self,track):
        pending=track.stop()
        if isinstance(pending,concurrent.futures.Future):await asyncio.shield(asyncio.wrap_future(pending))
    async def close(self):
        self.closed=True
        pending=list(self.open_tasks)
        if pending:await asyncio.gather(*pending,return_exceptions=True)
        while self.cleanup_tasks:await asyncio.gather(*list(self.cleanup_tasks),return_exceptions=True)
        await asyncio.to_thread(self.pool.shutdown,wait=True)

class DesktopSession:
    def __init__(self,owner,session_id=None,accessory_device=None):
        self.owner=owner;self.camera=owner.camera
        self.lid_view_only=bool(getattr(owner,'wifi_readonly',False))
        self.input=None if self.lid_view_only else owner.input
        self.source_width=owner.source_width;self.source_height=owner.source_height;self.refresh=owner.refresh
        self.pc=None;self.track=None;self.audio_track=None;self.mic_sink=None;self.mic_task=None;self.closed=False;self.audio_error=None;self.move_sequence=0
        self.session_id=session_id or str(uuid.uuid4());self.created_at=time.monotonic();self.last_activity=self.created_at;self.watchdog=None;self.answer_result=None;self.close_task=None
        self.fps_samples=deque();self.last_report_log=0;self.video_enabled=True
        self.loop_delays=deque(maxlen=60)
        self.input_retired=False
        self._paired_device = isinstance(accessory_device, str) and accessory_device.startswith('d-')
        self._quiet_2k_channel = self._quiet_rate_channel = None
        self._quiet_request_id = 0
        self.quiet_revision = 0
        self._last_quiet_limit = None
        self.state_gate=SessionStateGate()
        self.display_tasks=set();self.legacy_display_request=0
        self.extended_session=None
        accessory_password=None if self.lid_view_only else getattr(owner,'accessory_password',None)
        self.accessory_access=accessory_password.new_session(accessory_device) if accessory_password is not None else None
        self.accessory_unlock_task=None

    def quiet_blocks_fill_light(self):
        qp=getattr(self.owner,'quiet_power',None)
        return bool(qp is not None and qp.blocks_fill_light())

    def quiet_blocks_speaker(self):
        qp=getattr(self.owner,'quiet_power',None)
        return bool(qp is not None and qp.blocks_speaker_playback())

    def notify_power_state(self,state):
        if self.closed or not self.wifi_allowed() or not isinstance(state,dict):
            return False
        if state.get('mode') != 'fake_off':
            self._quiet_2k_channel = self._quiet_rate_channel = None
        state = self.viewer_power(state)
        ch=getattr(self,'primary_input',None)
        if ch is None or getattr(ch,'readyState',None)!='open':
            return False
        try:
            ch.send(json.dumps({'type':'powerState','state':state},ensure_ascii=False,separators=(',',':')))
            return True
        except Exception:
            return False

    @property
    def extended_active(self):
        ext=getattr(self,'extended_session',None)
        return bool(ext is not None and ext.active)

    def active_input(self):
        if self.readonly or not self.wifi_allowed():return None
        ext=getattr(self,'extended_session',None)
        if ext is not None and ext.active and ext.input is not None:
            return ext.input
        return self.input

    @property
    def readonly(self):
        return getattr(self, 'lid_view_only', False) or bool(getattr(getattr(self,'owner',None), 'wifi_readonly', False))

    def wifi_allowed(self):
        """A revoked session cannot become a control session after a lid transition."""
        if getattr(self, '_wifi_revoked', False):
            return False
        owner = getattr(self, 'owner', None)
        mode = bool(getattr(owner, 'wifi_readonly', False))
        check = getattr(owner, 'wifi_access_allowed', None)
        try:
            if (mode == getattr(self, 'lid_view_only', mode)
                    and (not mode if check is None else check() is True)):
                return True
        except Exception:
            pass
        self._wifi_revoked = True
        self._quiet_2k_channel = self._quiet_rate_channel = None
        # Stop pending media and dedicated file/speaker streams without
        # waiting for the next idle check or a potentially slow peer close.
        for name in ('video_sender','camera_sender','audio_sender'):
            sender = getattr(self, name, None)
            if sender is not None:sender._enabled = False
        for name in ('file_channel','speaker_channel'):
            stream = getattr(self, name, None)
            if stream is not None:
                stream.task.cancel()
                stream.channel.close()
        if not getattr(self, 'lid_view_only', False) and getattr(self, 'input', None) is not None:
            self.input.discard_owner_input(self.session_id)
            if getattr(self, 'extended_session', None):self.extended_session.discard_input()
        return False

    def fence_media(self, pc):
        # RTP may have been encoded, queued for pacing or retried from NACK
        # history before the lid changed. Install below those wrappers, once
        # per transport (BUNDLE can share one transport across several tracks).
        if getattr(self.owner, 'wifi_access_allowed', None) is None:
            return
        guarded = set()
        for transceiver in pc.getTransceivers():
            transport = transceiver.sender.transport
            if id(transport) in guarded:
                continue
            guarded.add(id(transport))
            async def send(data, original=transport._send_rtp):
                if not self.closed and self.wifi_allowed():
                    await original(data)
            transport._send_rtp = send

    @staticmethod
    def readonly_control(event, label):
        # Older clients open a pointer channel solely for additional health probes.
        # A probe is acknowledged here and must never reach a Windows input queue.
        kind = event.get('type')
        if kind == 'relative' and label in ('input', 'pointer'):
            identifier = event.get('id')
            prefix = 'input-probe-'
            return (set(event) == {'type','dx','dy','id'} and isinstance(identifier, str)
                    and len(identifier) <= 64 and identifier.startswith(prefix)
                    and identifier.isascii() and identifier[len(prefix):].isdigit()
                    and all(type(event[k]) in (int,float) and event[k] == 0 for k in ('dx','dy')))
        if label not in ('input','state'):
            return False
        if kind == 'sessionState':
            state = event.get('state')
            return isinstance(state, dict) and state.get('type') in ('settings','videoState')
        return (kind in ('ping','settings','videoState','dropPendingInput')
                or label == 'input' and kind in ('retireInputStream','video-recover','quietQuality','disconnect'))

    def active_display(self):
        ext=getattr(self,'extended_session',None)
        if ext is not None and ext.active and ext.display is not None:
            return ext.display
        return self.owner.display

    def accessory_allowed(self,scope):
        return (not self.readonly and self.wifi_allowed() and not self.closed and not self.input_retired
                and (self.accessory_access is None or self.accessory_access.allows(scope)))

    def refresh_camera(self):
        camera=getattr(self,'camera_send',None)
        if not camera or not camera.enabled or not camera.request_keyframe or not self.accessory_allowed('camera'):
            return
        now=time.perf_counter()
        if now-getattr(self,'last_camera_repair',-math.inf)<3:return
        self.last_camera_repair=now
        camera.request_keyframe()

    def camera_control(self,event,channel):
        camera=getattr(self,'camera_send',None)
        if not camera or channel.label!='input' or not channel.ordered:return
        kind=event.get('type')
        request=event.get('cameraRequestId')
        if request is not None and (type(request) is not int or not 0<=request<2**53):return
        def reply(which,state,detail=None):
            if channel.readyState!='open':return
            data={'type':'cameraStatus','direction':which,'state':state,'detail':detail}
            if request is not None:data['cameraRequestId']=request
            try:channel.send(json.dumps(data,separators=(',',':')))
            except Exception:pass
        if kind=='cameraNight':
            mode=event.get('mode')
            if mode not in ('auto','night','off'):return
            if not self.accessory_allowed('camera'):
                reply('night','error','请先验证摄像头密码。')
                return
            if request is None or request!=getattr(self,'camera_request',None):return
            applied=camera.source.set_night_mode(mode)
            reply('night',applied)
            return
        enabled=event.get('enabled')
        if type(enabled) is not bool:return
        light=kind=='cameraLight'
        direction='light' if light else event.get('direction')
        if not light and direction not in ('host','viewer'):return
        if enabled and not self.accessory_allowed('camera'):
            reply(direction,'error','请先验证摄像头密码。')
            return
        if light:
            if request is None or request!=getattr(self,'camera_request',None):return
            if enabled and self.quiet_blocks_fill_light():
                reply('light','error','伪关机模式已开启，禁止开启屏幕补光。')
                return
            camera.source.set_light(camera,enabled,lambda *args:reply('light',*args))
            return
        if direction=='viewer':
            self.camera_receive.configure(enabled,lambda *args:reply('viewer',*args))
            return
        if not enabled and request is not None and request!=getattr(self,'camera_request',None):return
        if enabled and request!=getattr(self,'camera_request',None):
            camera.source.stop_light(camera)
        self.camera_request=request if enabled else None
        audio=getattr(self,'wifi_audio',None)
        def camera_status(state,detail=None):
            if state=='error' and audio:
                audio.set_camera_output(False,None)
                self.update_audio_priority()
            reply('host',state,detail)
            if state=='on':
                reply('night',getattr(camera.source,'night_mode','auto'))
        camera.configure(enabled,camera_status)
        if audio:
            audio.set_camera_output(enabled,lambda *args:reply('hostAudio',*args))
            self.update_audio_priority()

    def unlock_accessory(self,event,channel):
        request_id=event.get('id')
        if type(request_id) is not str or not 1<=len(request_id)<=64:return
        def reply(**fields):
            if not self.closed and not self.input_retired and channel.readyState=='open':
                channel.send(json.dumps({'type':'appsReply','id':request_id,**fields},separators=(',',':')))
        if self.accessory_access is None:
            reply(ok=True,ttl=0);return
        if self.accessory_unlock_task is not None and not self.accessory_unlock_task.done():
            reply(error='正在验证，请稍候。');return
        scope,password=event.get('scope'),event.pop('password',None)
        browser_grant=event.pop('browserGrant',None)
        async def unlock():
            try:
                result=await self.accessory_access.unlock(scope,password,browser_grant)
                if result.get('ok'):
                    saved={'browserGrant':result['browserGrant']} if result.get('browserGrant') else {}
                    reply(ok=True,ttl=result.get('expiresIn',0),**saved)
                elif result.get('discardGrant'):
                    reply(ok=False,discardGrant=True)
                else:
                    reply(error=result.get('error') or '无法验证功能密码。')
            except (OSError,RuntimeError,ValueError):
                reply(error='无法验证功能密码。')
        self.accessory_unlock_task=asyncio.create_task(unlock())
    def submit_input(self,event,input_result,received_at):
        if not self.wifi_allowed() or self.readonly:return
        ext=getattr(self,'extended_session',None)
        if ext is not None:
            rejection=ext.check_input(event)
            if rejection is not None:
                if event.get('id'):input_result(event['id'],rejection)
                return
        if event.get('type') in ('move','button') and event.get('seq'):
            sequence=int(event['seq'])
            if event['type']=='move' and sequence<=self.move_sequence:
                # A delayed reliable position can be overtaken by the pointer
                # channel. Its id still owns the viewer's one fallback credit.
                if event.get('id'):input_result(event['id'],MOTION_SUPERSEDED)
                return
            self.move_sequence=max(self.move_sequence,sequence)
        event['_owner']=self.session_id
        callback=(lambda identifier,error:input_result(identifier,error,received_at)) if event.get('id') else None
        self.active_input().submit(event,callback)
    def recent_fps(self,track,now=None):
        now=time.perf_counter() if now is None else now
        # Measure frame delivery, not heartbeat arrival. A lost / delayed
        # status packet must not turn a healthy sender into a reported 0 FPS.
        # Include idle time since the last frame so a real stall is visible.
        samples=[sample for sample in getattr(track,'frame_samples',()) if now-5<=sample[0]<=now]
        if len(samples)<2:return 0
        started,count=samples[0];elapsed=now-started
        return round((samples[-1][1]-count)/elapsed,1) if elapsed>0 else 0
    def pong(self,event):
        # Heartbeats share the reliable input stream. Keep routine replies in
        # one SCTP fragment; several KiB of unused diagnostics force every
        # later acknowledgement to wait for a lost status fragment.
        track=self.track
        if self.readonly:
            # Do not sample the local cursor, enumerate monitors or probe audio,
            # including for viewers that explicitly request diagnostics.
            value={'type':'pong','time':event.get('time'),'lidViewOnly':True,
                   'sent':track.sent,'stateProtocol':1,'fps':self.recent_fps(track),
                   'videoEnabled':self.video_enabled,
                   'display':{'virtual':True,'mode':'virtual','adaptive':False,
                              'width':self.source_width,'height':self.source_height},
                   'source':{'width':self.source_width,'height':self.source_height,'refresh':self.refresh},
                   'stream':{'width':track.width,'height':track.height,'fps':track.fps},
                   'audio':False,'audioIndependent':False,'microphoneReady':False,
                   'microphoneArmed':False,'microphoneRequested':False,'microphoneReceiving':False,
                   'inputFeatures':['inputStreamRetirement']}
            power=getattr(self.owner,'quiet_power',None)
            if power is not None:
                value['inputFeatures'].append('quietPower')
                value['power']=self.viewer_power({'mode':power.mode,'supported':True})
            return json.dumps(value,separators=(',',':'))
        router=self.owner.audio_router
        microphone_requested=getattr(self,'microphone_requested',False)
        played_at=getattr(self.mic_sink,'last_played_at',0)
        callback_at=getattr(self.mic_sink,'last_callback',0)
        now=time.monotonic()
        features=['keyState','nativeTouch','relativePointer','cooperativeViewers','inputStreamRetirement','textStreaming','windowScrollV2','wheelStream']
        if getattr(self.owner,'wifi_apps',None):features.extend(('windowHardwareKeys','windowIme','windowHover','extendedDesktop'))
        if getattr(self.owner,'wifi_files',None):features.append('fileTransfer')
        if getattr(self.owner,'wifi_files',None):features.extend(('speakerPlayback','speakerPlayer'))
        if getattr(self,'accessory_access',None) is not None:
            features.append('accessoryLock')
            if self.accessory_access.device and self.accessory_access.access.browser_key:
                features.append('accessoryRemember')
        if getattr(self,'camera_send',None):
            features.append('cameraShare')
            features.append('cameraNight')
        if getattr(getattr(getattr(self,'camera_send',None),'source',None),'light',None):features.append('cameraLight')
        if getattr(self,'camera_send',None) and getattr(self,'wifi_audio',None):features.append('cameraAudio')
        if getattr(track,'window_frames',None):features.append('sharedWindowVideo')
        quiet_power=getattr(self.owner,'quiet_power',None)
        if quiet_power is not None:features.append('quietPower')
        encoder=getattr(getattr(self,'video_sender',None),'_RTCRtpSender__encoder',None)
        recent_encode=getattr(encoder,'recent_encode_ms',None)
        if recent_encode is None and getattr(encoder,'shared_stream',None) is not None:
            recent_encode=getattr(encoder.shared_stream.encoder,'recent_encode_ms',None)
        active_input=self.active_input()
        active_display=self.active_display()
        value={'type':'pong','time':event.get('time'),'lidViewOnly':False,'sent':track.sent,'stateProtocol':1,'displayProtocol':1,
               'fps':self.recent_fps(track),'newFrameFps':track.fresh_fps() if hasattr(track,'fresh_fps') else None,'videoEnabled':self.video_enabled,
               'encodeMs':round(recent_encode,1) if isinstance(recent_encode,(int,float)) and math.isfinite(recent_encode) else None,
               'inputError':active_input.error,'touchInputMode':'native' if active_input.native_touch else 'compatible',
               'cursor':active_input.cursor(),'display':{'virtual':bool(active_display.get('virtual')),
                   'mode':'virtual' if active_display.get('virtual') else 'original',
                   'width':self.source_width,'height':self.source_height,'name':active_display.get('name'),
                   'adaptive':bool(active_display.get('virtual') and not active_display.get('mirrored'))},
               'source':{'width':self.source_width,'height':self.source_height,'refresh':self.refresh},
               'stream':{'width':track.width,'height':track.height,'fps':track.fps},
               'audio':self.audio_track is not None or bool(getattr(self,'wifi_audio',None)),
               'audioError':self.audio_error or getattr(self.audio_track,'error',None),
               'microphoneError':getattr(self.mic_sink,'error',None) or getattr(getattr(self,'wifi_audio',None),'mic_error',None),
               'microphoneRequested':microphone_requested,
               'microphoneArmed':bool(microphone_requested and router.microphone_routed and
                                      getattr(self.mic_sink,'stream',None) and callback_at and now-callback_at<1),
               'microphoneReceiving':bool(microphone_requested and self.mic_sink and self.mic_sink.device and played_at and now-played_at<2),
               'microphoneRouteDeferred':bool(getattr(getattr(self.owner.audio_router,'shared_microphone',None),'deferred',False)),
               'audioIndependent':bool(self.audio_track and self.audio_track.independent and self.owner.audio_router.ready),
               'audioRouteError':self.owner.audio_router.error,
               'inputFeatures':features,
               'microphoneReady':bool((getattr(self,'wifi_audio',None) or self.mic_sink and self.mic_sink.device) and self.owner.audio_router.microphone_ready)}
        if active_display.get('mirrored'):
            value['display'].update(mirrored=True,mirrorHz=active_display['mirrorHz'],sourceHz=active_display['sourceHz'])
        if quiet_power is not None:
            value['power']=self.viewer_power({'mode':quiet_power.mode,'supported':True})
        if event.get('diagnostics') is True:
            value.update(videoDiagnostics=self.video_diagnostics(),display={**active_display,**value['display']},displays=displays(),
                         audioCaptureRecoveries=getattr(self.audio_track,'recoveries',0),
                         audioCaptureDropped=getattr(self.audio_track,'capture_dropped',0),
                         microphoneRecoveries=getattr(self.mic_sink,'recoveries',0))
            receiver_buffers=getattr(self,'microphone_buffers',None)
            if receiver_buffers is not None:value['microphoneBuffers']=receiver_buffers.stats
            value['microphoneCallbackStalls']=getattr(self.mic_sink,'callback_stalls',0)
        return json.dumps({key:item for key,item in value.items() if item is not None},separators=(',',':'))
    def report_receiver(self,event,now=None):
        now=time.monotonic() if now is None else now
        # Visibility must still arrive when the browser's getStats() hangs.
        watching=event.get('viewerVideo')
        if type(watching) is bool:self.visible_video_at=now if watching else None
        report=event.get('receiverReport')
        if not isinstance(report,dict):return
        fields=['fps','receivedFps','presentedFps','bufferMs','lossDelta','decodeMs','mbps','inputAckMs','inputAckAgeMs','audioRms','audioEnabled','audioContextState','audioOutputMode','audioElementMuted','audioBufferMs','audioTotalSamplesDuration','audioTotalSamplesReceived','audioConcealedSamplesDelta','audioTotalPlayoutDelay','audioTotalSamplesCount','audioPlayoutMs','audioPlayoutSamplesDuration','audioBaseLatencyMs','audioOutputLatencyMs','videoDecodedDelta','videoReceivedDelta','videoPresentedDelta','videoPresentationSource','videoPresentationAgeMs','viewerVisible','videoPaused','videoRequestedEnabled','videoKeyFramesDelta','videoPliDelta','videoNackDelta','videoFreezeDelta','videoDroppedDelta','playbackFramesDelta','playbackDroppedDelta']
        fields.extend(('frameWidth','frameHeight','videoGapP95Ms'))
        values={key:value for key in fields if isinstance(value:=report.get(key),(int,float)) and not isinstance(value,bool) and math.isfinite(value)}
        requested=values.get('videoRequestedEnabled',values.get('viewerVisible'))
        # Old heartbeats can arrive after a newer declarative playback state.
        # Keep the legacy signal only until this session uses versioned state.
        gate=getattr(self,'state_gate',None)
        if requested in (0,1) and (gate is None or gate.allows_legacy({'type':'videoState'})):self.set_video_enabled(bool(requested))
        window_source=None
        if getattr(self,'track',None):
            self.track.delivery.receiver_feedback(values,now=now)
            # All viewers supporting app mode have a window adapter, even
            # while receiving the desktop. Only an attached source owns video.
            window_source=getattr(getattr(self.track,'window_frames',None),'source',None)
            if getattr(self.track,'wifi_relay_video',False) and window_source is None:
                self.track.delivery.relay_feedback(values,now)
        flow=getattr(self,'turn_flow',None)
        feedback=flow.get('directFeedback') if flow else None
        # App video owns the same sender with desktop video deliberately
        # disabled. Keep pacing feedback alive without enabling desktop capture.
        receiving=values.get('viewerVisible')==1 and (requested!=0 or window_source is not None)
        if type(watching) is not bool:self.visible_video_at=now if receiving else None
        if receiving and getattr(self,'track',None) and getattr(getattr(getattr(self,'owner',None),'quiet_power',None),'is_quiet',False):
            # A long text operation or an intentional movie buffer alone is
            # not congestion. Require two independent, slow control round trips.
            stamp=report.get('heartbeatSample')
            if type(stamp) is int and stamp>getattr(self,'_control_sample',0):
                self._control_sample=stamp
                def slow(ms):return type(ms) in (float,int) and 250<=ms<60000
                if slow(report.get('heartbeatMs')) and slow(report.get('controlAckMs')):
                    self.track.control_priority_until=time.perf_counter()+2.5
        if feedback and receiving:
            # ICE consent RTT can repeat for many seconds. On BUNDLE the
            # fresh state-channel echo traverses the same video socket.
            sctp=getattr(getattr(self,'pc',None),'sctp',None)
            video=getattr(self,'video_sender',None)
            bundled=sctp is not None and video is not None and sctp.transport is video.transport
            rtt=report.get('heartbeatMs' if bundled else 'videoIceRttMs')
            sample=report.get('heartbeatSample' if bundled else 'videoIceResponses')
            if type(sample) is int and sample>0:
                feedback(rtt,values.get('mbps'),report.get('videoAvailableBps'),sample=sample)
        if now-self.last_report_log<5:return
        if values:
            self.last_report_log=now
            timing=getattr(self,'wifi_timing',None)
            if timing and values.get('viewerVisible')==1:
                extra=dict(report)
                extra['hostLoopMaxMs']=self.loop_peak_ms()
                extra['hostVideoEnabled']=int(bool(getattr(self,'video_enabled',False)))
                extra['hostDisplayChanging']=int(bool(getattr(self.owner,'display_changing',False)))
                scene=getattr(self,'window_scene',None)
                extra['hostWindowPending']=int(bool(scene and getattr(scene,'active',False) and not getattr(scene,'task',None)))
                if getattr(getattr(self,'camera_send',None),'enabled',False):
                    extra['cameraActive']=1
                    audio=getattr(self,'audio_track',None)
                    extra['cameraQueueMs']=getattr(audio,'camera_queue_ms',None)
                    extra['cameraPeakQueueMs']=getattr(audio,'camera_peak_queue_ms',None)
                    extra['cameraCaptureGaps']=getattr(audio,'camera_capture_gaps',None)
                    camera_encoder=getattr(getattr(self,'camera_sender',None),'_RTCRtpSender__encoder',None)
                    target=getattr(camera_encoder,'target_bitrate',None)
                    if type(target) in (float,int):extra['cameraTargetKbps']=target/1000
                if hasattr(self.track,'fresh_fps'):
                    extra['newFrameFps']=self.track.fresh_fps()
                    src=getattr(getattr(self.track,'window_frames',None),'source',None)
                    extra['windowActive']=int(src is not None)
                    limit = self.quiet_quality
                    rate = src.placement.target_fps if src else self.track.fps
                    extra['targetFps'] = min(self.quiet_fps, rate) if limit else rate
                    if limit:
                        extra['qualityTier'] = int(limit)
                    elif src:
                        extra['qualityTier'] = {'2k':1440,'4k':2160}.get(src.placement.quality)
                    else:
                        extra['qualityTier'] = {'1440':1440,'2160':2160}.get(getattr(self,'requested_quality',None))
                sender=getattr(self,'video_sender',None)
                rtt=getattr(sender,'_RTCRtpSender__rtt',None)
                if isinstance(rtt,(int,float)) and math.isfinite(rtt):extra['videoRttMs']=round(rtt*1000,1)
                encoder=getattr(sender,'_RTCRtpSender__encoder',None)
                enc_ms=getattr(encoder,'recent_encode_ms',None)
                if enc_ms is None and getattr(encoder,'shared_stream',None) is not None:
                    enc_ms=getattr(encoder.shared_stream.encoder,'recent_encode_ms',None)
                if isinstance(enc_ms,(int,float)) and math.isfinite(enc_ms):extra['encodeMs']=round(enc_ms,1)
                timing('desktop',self.wifi_client,report.get('connectMs'),report.get('heartbeatMs'),report.get('controlAckMs'),values.get('presentedFps'),extra)
            diagnostics=self.track.delivery_diagnostics() if getattr(self,'track',None) else {}
            print(json.dumps({'wallTime':round(time.time(),3),'sessionId':self.session_id,'receiverReport':values,'videoDiagnostics':self.video_diagnostics(),**diagnostics}),flush=True)
    def video_diagnostics(self):
        sender=getattr(self,'video_sender',None)
        encoder=getattr(sender,'_RTCRtpSender__encoder',None)
        result={'videoEnabled':getattr(self,'video_enabled',True),'selectedTurnTransport':getattr(getattr(self,'owner',None),'selected_turn_transport','unchanged'),
                'cameraActive':getattr(getattr(self,'camera_send',None),'enabled',False),
                'audioCaptureDropped':getattr(getattr(self,'audio_track',None),'capture_dropped',0)}
        route=getattr(getattr(self,'owner',None),'ice_config',{})
        result.update({key:route[key] for key in ('turnRouteCandidates','turnRouteSucceeded','turnRouteAllocationMs','turnRouteCached') if key in route})
        track=getattr(self,'track',None)
        result['rawRefreshes']=getattr(track,'raw_refreshes',0)
        result['encodePressure']=getattr(track,'encode_pressure_until',0)>time.perf_counter()
        frame_source=getattr(track,'frame_source',None) or getattr(getattr(self,'owner',None),'frame_source',None)
        capture=getattr(frame_source,'camera_diagnostics',None)
        if isinstance(capture,dict):result['capture']=capture
        producer=getattr(getattr(encoder,'shared_stream',None),'encoder',encoder)
        if producer is not None:
            result['encoderMemoryRetries']=getattr(producer,'memory_retries',0)
            result['encoderReadyPictures']=len(getattr(producer,'ready_pictures',()))
            result['encoderPrunedPictures']=getattr(producer,'pruned_pictures',0)
        connection=getattr(getattr(getattr(sender,'transport',None),'transport',None),'_connection',None)
        if connection is not None:
            result['turnClientTransport']=getattr(connection,'turn_transport',None)
            result['candidatePairs']=[{'local':pair.local_candidate.type,'remote':pair.remote_candidate.type} for pair in getattr(connection,'_nominated',{}).values()]
            result['turnTcpRoutes']=sorted({route for pair in getattr(connection,'_nominated',{}).values() if (route:=getattr(pair.protocol.transport,'_desktop_turn_route',None))})
            result['turnFastPath']=[dict(state) for pair in getattr(connection,'_nominated',{}).values() if (state:=getattr(pair.protocol.transport,'_desktop_turn_fast_path',None)) is not None]
        if encoder is not None:result.update(targetBitrate=getattr(encoder,'target_bitrate',None),fixedProfile=getattr(encoder,'fixed_profile',False),codecGenerations=getattr(encoder,'codec_generations',0))
        window_frames=getattr(getattr(self,'track',None),'window_frames',None)
        if window_frames and window_frames.source is not None:
            result['windowFrames']={'fresh':window_frames.fresh_frames,'repeated':window_frames.repeated_frames}
        group=getattr(encoder,'shared_stream',None)
        if group is not None:result.update(sharedEncodeCalls=group.requests,sharedPayloadReuses=group.reused)
        pipeline=getattr(sender,'_encoded_pipeline',None)
        if pipeline is not None:result['pipeline']=dict(pipeline.stats)
        worker=getattr(sender,'_media_encoder_worker',None)
        if worker is not None:result['encoderWorker']=dict(worker.stats)
        history=getattr(sender,'_video_retransmission',None)
        if history is not None:result['retransmission']=dict(history)
        send_time=getattr(sender,'_desktop_rtp_send_time',None)
        if send_time is not None:result['sendTime']=dict(send_time.state)
        flow=getattr(self,'turn_flow',None)
        if flow is not None:result['pacing']={key:flow.get(key) for key in ('pacingBitsPerSecond','routedDirect','waits','maxQueuedBytes','udpWaits','udpWaitMs','maxUdpQueuedBytes','skippedStaleRetransmits','primaryWireBytes','repairWireBytes','repairWireBitsPerSecond','repairHeadroomBitsPerSecond','repairHeadroomBlocked','repairBlockReason')}
        rtt=getattr(sender,'_RTCRtpSender__rtt',None)
        if isinstance(rtt,(int,float)):result['videoRttMs']=round(rtt*1000,2)
        return result
    def expired(self,now=None):
        now=time.monotonic() if now is None else now
        if self.closed:return True
        state=self.pc.connectionState if self.pc else 'new'
        if state in ['closed','failed']:return True
        # A healthy transport must not be destroyed just because a mobile
        # timer or a busy event loop delayed the optional viewer heartbeat.
        if state=='connected':
            return self.media_failure() not in (None,'window-video-sender-stalled','extended-video-sender-stalled')
        if state=='disconnected':return now-self.last_activity>90
        return now-self.created_at>35
    def set_video_enabled(self,enabled):
        enabled=bool(enabled) and not getattr(getattr(self,'window_scene',None),'active',False)
        track = getattr(self, 'track', None)
        if enabled!=getattr(self,'video_enabled',True):
            self.media_progress=None
            pipeline=getattr(getattr(self,'video_sender',None),'_encoded_pipeline',None)
            # The foreground handshake enables a brand-new track for the first
            # time. Only a track that already delivered raw frames can have
            # an encoded picture from before the suspension.
            if enabled and pipeline is not None and track is not None and track.sent:
                pipeline.invalidate()
        self.video_enabled=enabled
        pc=getattr(self,'pc',None)
        owner = getattr(self, 'owner', None)
        if hasattr(owner, 'update_capture_demand'):
            owner.update_capture_demand()
        elif track is not None:
            track.set_streaming(enabled and pc is not None and pc.connectionState=='connected')
    @property
    def quiet_quality(self):
        """Only an explicit request on the current input channel can lift the cap."""
        power = getattr(self.owner, 'quiet_power', None)
        if not getattr(power, 'is_quiet', False):
            return None
        channel = getattr(self, '_quiet_2k_channel', None)
        if (getattr(power, 'mode', None) == 'fake_off' and channel is not None
                and channel is getattr(self, 'primary_input', None)
                and self.quiet_transport_ready()
                and channel.readyState == 'open' and not self.closed and not self.input_retired):
            return getattr(self, '_quiet_tier', '1440')
        return '480'

    @property
    def quiet_fps(self):
        # Legacy viewers and read-only connections keep the old low-power
        # ceiling. A new paired viewer chooses the rate independently of size.
        if (not getattr(self, 'rate_capable', False) or self.readonly or not self.quiet_video_available()
                or getattr(self.owner.quiet_power, 'mode', None) != 'fake_off'):
            return 15
        channel = getattr(self, '_quiet_rate_channel', None)
        if (channel is not None and channel is getattr(self, 'primary_input', None)
                and self.quiet_transport_ready() and channel.readyState == 'open'
                and not self.closed and not self.input_retired):
            return self._quiet_fps
        return 60

    def quiet_transport_ready(self):
        pc = getattr(self, 'pc', None)
        return (getattr(pc, 'connectionState', None) == 'connected'
                and getattr(pc, 'iceConnectionState', 'connected') in ('connected', 'completed'))

    def quiet_transport_changed(self):
        # A short ICE outage can leave the very same data channel open.
        if (getattr(self, '_quiet_2k_channel', None) is not None or getattr(self, '_quiet_rate_channel', None) is not None) and not self.quiet_transport_ready():
            self.reset_quiet_video()

    @property
    def quiet_window_pixels(self):
        # Manual resolution fitting is leased to the current primary input
        # stream, never inherited from an offer, Auto, or a saved layout.
        return (getattr(self, '_quiet_window_pixels', False) is True
                and self.quiet_quality in ('576', '1080', '1440'))

    def sync_quiet_revision(self):
        # The tile stream and input ACKs travel on independent channels.
        limit = (self.quiet_quality,self.quiet_fps,self.quiet_window_pixels) if self.quiet_quality is not None else None
        if limit != getattr(self, '_last_quiet_limit', None):
            self.quiet_revision = getattr(self, 'quiet_revision', 0) + 1
            self._last_quiet_limit = limit
        return getattr(self, 'quiet_revision', 0)

    def quiet_video_available(self):
        return (getattr(self, '_paired_device', False) and getattr(self, 'wifi_monitor', False)
                and getattr(self.owner, 'quiet_power', None) is not None)

    def viewer_power(self, state):
        if getattr(getattr(self.owner, 'quiet_power', None), 'sleep_disabled', False):
            state = {**state, 'sleepDisabled': True}
        if not self.quiet_video_available():
            return state
        rates = {'quietRate': True, 'quietFps': self.quiet_fps} if getattr(self,'rate_capable',False) and not self.readonly else {}
        return {**state, **rates, 'quietQuality': True, 'quietQuality1K': True, 'quietQualityActive': self.quiet_quality,
                'quietWindowPixels': True,
                'quietRevision': self.sync_quiet_revision()}

    def reset_quiet_video(self):
        self._quiet_window_pixels = False
        self._quiet_2k_channel = self._quiet_rate_channel = None
        if not self.closed and self.track is not None and getattr(self, 'normal_video', None):
            self.apply_state({'type': 'settings', **self.normal_video})

    def request_quiet_quality(self, event, channel):
        if not self.wifi_allowed():return
        # Never grant from the initial offer, persistent viewer settings, a
        # standby channel, or a delayed declaration on the lossy state stream.
        request_id = event.get('requestId')
        if (channel.label != 'input' or not channel.ordered or channel.readyState != 'open'
                or getattr(channel, 'maxRetransmits', None) is not None
                or getattr(channel, 'maxPacketLifeTime', None) is not None
                or self.closed or self.input_retired or type(request_id) is not int
                or not 0 < request_id < 2**53):
            return
        quality = event.get('quality')
        active = (channel is getattr(self, 'primary_input', None)
                  and self.quiet_video_available() and self.track is not None
                  and self.quiet_transport_ready()
                  and self.owner.quiet_power.mode == 'fake_off')
        fps = event.get('fps', self.quiet_fps)
        allowed_rates = (15,30,60,120) if getattr(self,'rate_capable',False) and not self.readonly else (15,)
        ok = (active and quality in ('480', '576', '1080', '1440')
              and type(fps) is int and fps in allowed_rates
              and request_id > self._quiet_request_id)
        if ok:
            self._quiet_request_id = request_id
            # Bind the exact tier to this authenticated, ordered input stream.
            self._quiet_tier = quality
            self._quiet_window_pixels = quality != '480' and event.get('windowPixels') is True
            self._quiet_rate_channel = channel if getattr(self,'rate_capable',False) else None
            self._quiet_fps = fps
            self._quiet_2k_channel = channel if quality != '480' else None
            try:
                self.apply_state({'type': 'settings', **self.normal_video})
            except Exception:
                self.reset_quiet_video()
                ok = False
        reply = {'type': 'quietQualityAck', 'requestId': request_id, 'ok': ok,
                 'quality': self.quiet_quality or '480', 'fps': self.quiet_fps,
                 'quietRevision': self.sync_quiet_revision()}
        if not ok:
            reply['error'] = '请在伪关机模式下通过当前远控连接选择画质。'
        try:
            channel.send(json.dumps(reply, ensure_ascii=False, separators=(',', ':')))
        except Exception:
            if ok and (quality != '480' or self._quiet_rate_channel is not None):
                self.reset_quiet_video()
            raise

    def _update_window_limit(self):
        self.sync_quiet_revision()
        frames = getattr(self.track, 'window_frames', None)
        if frames is not None and (getattr(frames, 'quiet_quality', None) != self.quiet_quality
                                   or getattr(frames,'quiet_fps',15) != self.quiet_fps
                                   or getattr(frames,'quiet_window_pixels',False) != self.quiet_window_pixels):
            frames.quiet_window_pixels = self.quiet_window_pixels
            frames.quiet_quality = self.quiet_quality
            frames.quiet_fps = self.quiet_fps
            scene=getattr(self,'window_scene',None)
            if scene is not None and hasattr(scene,'profile_changed'):
                scene.profile_changed()
            frames.wake()
            return True
        return False

    def _refresh_video_profile(self):
        # Invalidate queued pixels as well as the encoder. Even a stationary
        # desktop should promptly switch to the newly negotiated dimensions.
        track = self.track
        if hasattr(track, 'invalidate_source'):
            track.invalidate_source()
        sender = getattr(self, 'video_sender', None)
        pipeline = getattr(sender, '_encoded_pipeline', None)
        if pipeline is not None:
            pipeline.invalidate()
        elif hasattr(sender, '_send_keyframe'):
            sender._send_keyframe()

    def paired_video_profile(self, settings):
        profile = monitor_profile(settings)
        # Keep the viewer choice separate so normal mode can restore it immediately.
        normal = {k: profile[k] for k in ('quality', 'fps', 'fixedProfile')}
        if self.extended_active:
            normal['quality'] = getattr(self, 'normal_video', {}).get('quality', normal['quality'])
            profile['quality'] = {'2k': '1440', '4k': '2160'}.get(
                getattr(self.extended_session, 'quality', None), profile['quality'])
        self.normal_video = normal
        limit = self.quiet_quality
        if limit is not None:
            profile.update(quality=limit, fps=self.quiet_fps, fixedProfile=True)
        else:
            self._quiet_2k_channel = self._quiet_rate_channel = None
        return profile

    def apply_state(self,event):
        kind=event['type']
        if not self.wifi_allowed() or self.readonly and kind not in ('settings','videoState'):return
        if kind=='settings':
            track=self.track
            if getattr(self,'wifi_monitor',False) or self.quiet_quality is not None:
                event = self.paired_video_profile(event)
            window_changed = self._update_window_limit()
            self.requested_quality=event.get('quality','480')
            self.requested_fps=int(event.get('fps',60))
            width,height=stream_dimensions(self.source_width,self.source_height,self.requested_quality)
            fps=max(15,min(120,self.refresh,self.requested_fps))
            fixed=event.get('fixedProfile',track.fixed_profile) is True
            if (width,height,fps,fixed)==(track.width,track.height,track.fps,track.fixed_profile):
                if window_changed:
                    self._refresh_video_profile()
                return
            track.width,track.height,track.fps,track.fixed_profile=width,height,fps,fixed
            track.delivery=DeliveryPolicy(fps,fixed=fixed)
            self._refresh_video_profile()
            if self.extended_active:
                self.extended_session.update_fps(track.fps)
            elif hasattr(self.owner, 'update_capture_demand'):
                self.owner.update_capture_demand()
            else:
                self.owner.ensure_capture_rate(track.fps)
        elif kind=='videoState' and isinstance(event.get('enabled'),bool):self.set_video_enabled(event['enabled'])
        elif kind=='microphoneState':
            enabled=bool(event.get('enabled'))
            self.microphone_requested=enabled
            self.owner.audio_router.set_microphone(self.session_id,enabled)
            if getattr(self,'wifi_audio',None):self.wifi_audio.set_mic(enabled)
        elif kind=='audioState' and getattr(self,'audio_sender',None):
            enabled=bool(event.get('enabled'))
            if getattr(self,'wifi_audio',None):self.wifi_audio.set_output(enabled)
            else:self.audio_sender._enabled=enabled
            self.update_audio_priority()
    def update_audio_priority(self):
        enabled=getattr(getattr(self,'audio_sender',None),'_enabled',False)
        for flow in (getattr(self,'turn_flow',None),getattr(self,'camera_flow',None)):
            if flow is not None:flow['audioEnabled']=enabled
    async def change_display(self,event,channel):
        if self.readonly or not self.wifi_allowed():return
        def acknowledge(value):
            try:
                if channel.readyState=='open':channel.send(json.dumps(value,separators=(',',':')))
            except Exception as error:print(json.dumps({'displayAckError':type(error).__name__}),flush=True)
        if getattr(self.owner,'has_extended_sessions',lambda:False)():
            acknowledge({'type':'displayAck','requestId':event.get('requestId'),
                         'mode':event.get('mode'),'resolution':event.get('resolution','1440'),
                         'stage':'applied','error':'扩展屏正在使用，请先退出扩展屏再切换显示器'})
            return
        manager=self.owner.display_switch
        reply=await manager.request(self.session_id,event,self.owner.display)
        if not self.wifi_allowed():return
        acknowledge(reply)
        if manager.claim_restart(self.session_id,event.get('requestId')):
            # This acknowledges accepted/persisted intent, not a new frame.
            # The next connection reports the actual newly captured display.
            await asyncio.sleep(.25)
            if not self.wifi_allowed():return
            try:
                reload_capture=getattr(self.owner,'wifi_reload_capture',None)
                if reload_capture:asyncio.create_task(reload_capture(self.owner))
                else:await asyncio.to_thread((DISPLAY_STATE/'restart.request').touch)
            except Exception as error:
                manager.restart_failed(self.session_id,event.get('requestId'),error)
                acknowledge({**reply,'error':str(error)[:240]})
    def observe_encode_cost(self,now):
        # Compare non-overlapping batches, not repeated samples of the same
        # slow IDR. Do not change the user's profile, clock, bitrate or FPS.
        sender=getattr(self,'video_sender',None)
        encoder=getattr(sender,'_RTCRtpSender__encoder',None)
        producer=getattr(getattr(encoder,'shared_stream',None),'encoder',encoder)
        count=getattr(producer,'encode_count',0)
        total=getattr(producer,'encode_total',0)
        before=getattr(self,'encode_sample',None)
        if not count or not before or id(producer)!=before[0] or count<before[1] or now-before[3]>2:
            self.encode_sample=(id(producer),count,total,now)
            self.encode_slow_batches=0
            return
        if count==before[1]:return
        self.encode_sample=(id(producer),count,total,now)
        mean=(total-before[2])/(count-before[1])
        fps=getattr(getattr(self.track,'delivery',None),'fps',0)
        if fps<=15 or mean<max(.045,1.5/fps):
            self.encode_slow_batches=0
            return
        self.encode_slow_batches+=1
        if self.encode_slow_batches>=2:
            self.track.encode_pressure_until=now+1.25

    def record_loop_delay(self,now,delay):
        self.loop_delays.append((now,max(0,delay)))
        # A starved event loop cannot service a heartbeat in time. Give it a
        # short capture breather even if the peer's feedback has not arrived.
        if (getattr(self,'track',None) and
                getattr(getattr(getattr(self,'owner',None),'quiet_power',None),'is_quiet',False)):
            self.observe_encode_cost(now)
            if delay>=.30:
                self.track.control_priority_until=max(getattr(self.track,'control_priority_until',0),now+1.5)
        progress=getattr(self,'media_progress',None)
        if (delay>=.25 and progress is not None and self.track is not None
                and getattr(self,'delayed_progress',None) is not progress):
            # Do not mistake OS scheduling starvation for a dead sender.
            # This is a one-shot allowance per real packet, never a synthetic
            # advance of RTP or FPS, and never extends the ICE consent window.
            self.delayed_progress=progress
            self.track.loop_grace_until=now+1.25

    def loop_peak_ms(self):
        cutoff=time.perf_counter()-15
        return round(max((delay for at,delay in getattr(self,'loop_delays',()) if at>=cutoff),default=0)*1000,2)

    def retry_capture_start(self):
        # A transient DXGI startup failure leaves the reader waiting on
        # streaming.wait(). Re-drive demand without recreating the peer.
        owner=self.owner
        if getattr(getattr(self,'extended_session',None),'uses_own_capture',False):
            return
        if (not self.closed and self.video_enabled and self.pc and self.pc.connectionState=='connected'
                and not owner.closed and not getattr(owner,'display_changing',False)
                and not owner.capture_ready_rate and owner.capture_job is None):
            owner.update_capture_demand()

    def media_failure(self,now=None):
        """A live data channel cannot keep a dead video sender alive forever."""
        track=getattr(self,'track',None);sender=getattr(self,'video_sender',None)
        window_frames=getattr(track,'window_frames',None)
        source=getattr(window_frames,'source',None)
        if source is not getattr(self,'media_window_source',None):
            self.media_window_source=source
            self.media_progress=None
            self.window_stall_recovery=None
        ext=getattr(self,'extended_session',None)
        if ext is not None and (ext.switching or ext.offline):
            self.media_progress=None;return None
        if self.closed or not self.pc or self.pc.connectionState!='connected' or (source is None and not getattr(self,'video_enabled',True)) or getattr(getattr(self,'owner',None),'display_changing',False):
            self.media_progress=None;return None
        if track is None or sender is None:return None
        task=getattr(sender,'_RTCRtpSender__rtp_task',None)
        if task is not None and task.done():return 'video-sender-ended'
        if track.readyState=='ended':return 'video-track-ended'
        now=time.perf_counter() if now is None else now
        packet_count=getattr(sender,'_RTCRtpSender__packet_count',None)
        # Capture can advance while an encoder emits no usable pictures.
        # Use delivered RTP as the primary liveness signal.
        progress=track.sent if packet_count is None else packet_count
        previous=getattr(self,'media_progress',None)
        if previous is None or progress!=previous[0]:self.media_progress=(progress,now)
        elif previous is getattr(self,'delayed_progress',None) and now<getattr(track,'loop_grace_until',0):
            return None
        elif source is not None:
            # Wait for multiple missed heartbeat packets, not the much
            # longer scheduled IDR interval. Keep legacy senders compatible.
            pulse=getattr(window_frames,'heartbeat_interval',None)
            budget=max(4,4*pulse) if pulse else (window_frames.refresh_interval+2 if window_frames.relayed else 3)
            if now-previous[1]>=budget:return 'window-video-sender-stalled'
        elif now-previous[1]>=8:
            recovering=getattr(track,'capture_recovery_started',None)
            if recovering is None or now-recovering>=track.capture_recovery_limit:
                return 'extended-video-sender-stalled' if self.extended_active else 'video-sender-stalled'
        return None

    def recover_stalled_window(self, now=None):
        scene=getattr(self,'window_scene',None)
        stream=getattr(self.track,'window_frames',None)
        source=getattr(stream,'source',None)
        if source is None or not scene or not scene.active or scene.source is not source:
            return
        now=time.perf_counter() if now is None else now
        retry=getattr(self,'window_stall_recovery',None)
        if retry is None or retry[0] is not self.media_progress:
            self.window_stall_recovery=(self.media_progress,now)
            if stream.request_refresh(source):
                print(json.dumps({'sessionId':self.session_id,'windowRecovery':'keyframe-requested'}),flush=True)
                return
        elif now-retry[1]<3 and not source.closed:
            return
        print(json.dumps({'sessionId':self.session_id,'windowRecovery':'return-to-desktop'}),flush=True)
        scene.ended('窗口画面停止更新，已返回桌面')
    async def answer(self,offer):
        if not self.wifi_allowed():raise RuntimeError('桌面连接权限已变更，请重新连接。')
        if not self.readonly:self.owner.audio_router.start()
        self.wifi_timing=getattr(self.owner,'wifi_input_timing',None) if offer.get('wifiFast') else None
        self.wifi_client=offer.get('clientKind')
        offered=sdp.SessionDescription.parse(offer['sdp'])
        print(json.dumps({'sessionId':self.session_id,'offerVersion':str(offer.get('viewerVersion','legacy'))[:32],'separateControlRequested':bool(offer.get('separateControl')),'offeredMedia':[{'kind':media.kind,'mid':media.rtp.muxId,'port':media.port,'candidateTypes':sorted({candidate.type for candidate in media.ice_candidates})} for media in offered.media]}),flush=True)
        preferences=offer.get('preferences',{})
        self.wifi_monitor=bool(offer.get('wifiFast'))
        self.rate_capable=self.wifi_monitor and offer.get('quietRate') is True and not self.readonly
        if self.wifi_monitor or self.quiet_quality is not None:
            preferences = self.paired_video_profile(preferences)
        self.video_enabled=preferences.get('videoEnabled') is not False
        self.requested_fps=int(preferences.get('fps',60))
        self.requested_quality=preferences.get('quality','1080' if offer.get('wifiFast') else '480')
        self.starting_capture_fps=max(15,min(120,self.refresh,self.requested_fps))
        if getattr(self.owner, 'display_changing', False):
            raise RuntimeError('显示器切换中，请等待新画面')
        capture_job = self.owner.update_capture_demand()
        if self.video_enabled and capture_job is not None:
            await asyncio.shield(capture_job)
        servers=session_ice_servers(self.owner,preferences)
        factory=getattr(self.owner,'wifi_peer_factory',None) if offer.get('wifiFast') else None
        self.pc=pc=await factory(servers) if factory else RTCPeerConnection(RTCConfiguration(iceServers=servers))
        if not self.wifi_allowed():raise RuntimeError('桌面连接权限已变更，请重新连接。')
        # Capture startup and ICE preparation can overlap a power-mode change.
        if self.wifi_monitor or self.quiet_quality is not None or getattr(self, 'normal_video', None):
            preferences = self.paired_video_profile(offer.get('preferences', {}))
            self.requested_fps, self.requested_quality = preferences['fps'], preferences['quality']
            self.starting_capture_fps = max(15, min(120, self.refresh, self.requested_fps))
        self.sync_quiet_revision()
        width,height=stream_dimensions(self.source_width,self.source_height,self.requested_quality)
        fps=max(15,min(120,self.refresh,self.requested_fps))
        self.track=track=DesktopTrack(self.camera,width,height,fps,self.session_id,frame_source=self.owner.frame_source,fixed_profile=preferences.get('fixedProfile') is True)
        track.wifi_access_allowed=self.wifi_allowed
        if not self.readonly and offer.get('wifiSharedWindow') is True and getattr(self.owner,'wifi_apps',None) is not None:
            from window_viewport import NativeWindowFrames
            track.window_frames=NativeWindowFrames(session_id=self.session_id)
            track.window_frames.quiet_quality = self.quiet_quality
            track.window_frames.quiet_fps = self.quiet_fps
        track.share_video=bool(offer.get('wifiFast'))
        track.set_streaming(False)
        cnames={'video':self.session_id+'-video','audio':self.session_id+'-audio'}
        self.video_sender=pc.addTrack(track);independent_media_sender(self.video_sender,cnames['video']);self.last_keyframe_request=0
        install_media_encoder(self.video_sender)
        install_shared_catchup(self.video_sender)
        # Let one frame prepare while a paced keyframe is transmitted.
        install_encoded_pipeline(self.video_sender)
        install_video_retransmission(self.video_sender)
        print(json.dumps({'sessionId':self.session_id,'streamStarted':True,'width':width,'height':height,'targetFps':fps}),flush=True)
        fast_audio=getattr(self.owner,'wifi_audio_setup',None) if not self.readonly and offer.get('wifiFast') else None
        prepare_audio=None
        if fast_audio:
            prepare_audio=fast_audio(self,pc,offer,cnames)
        elif not self.readonly and 'm=audio' in offer.get('sdp',''):
            try:
                audio=await asyncio.wait_for(self.owner.media_devices.open(DesktopAudioTrack,'stop'),4)
                if self.closed:
                    await self.owner.media_devices.call(audio.stop)
                    raise RuntimeError('Desktop session closed during audio setup.')
                self.owner.media_devices.nonblocking_track_stop(audio);self.audio_track=audio
                self.audio_sender=pc.addTrack(audio);self.audio_sender._enabled=False
                install_media_encoder(self.audio_sender)
                independent_media_sender(self.audio_sender,cnames['audio']);self.audio_error=None
            except Exception as error:self.audio_error=str(error);print(json.dumps({'desktopAudioError':str(error)}),flush=True)
        if self.closed:raise RuntimeError('Desktop session closed during media setup.')
        if not self.readonly and not fast_audio:
            try:
                sink=await asyncio.wait_for(self.owner.media_devices.open(MicrophoneSink,'close'),4)
                if self.closed:
                    await self.owner.media_devices.call(sink.close)
                    raise RuntimeError('Desktop session closed during microphone setup.')
                self.mic_sink=sink
            except Exception as error:print(json.dumps({'microphoneSetupError':type(error).__name__,'message':str(error)}),flush=True)
        camera_transceiver=None
        if (not self.readonly and getattr(self.owner,'wifi_camera',None) is not None and offer.get('wifiCamera') is True
                and sum(m.kind=='video' for m in offered.media)==2):
            from camera_share import IncomingCamera, WindowsCameraTrack
            self.camera_receive=IncomingCamera()
            self.camera_send=WindowsCameraTrack(self.owner.wifi_camera,session_id=self.session_id)
            camera_transceiver=pc.addTransceiver(self.camera_send,direction='sendrecv')
            self.camera_sender=camera_transceiver.sender
            cnames['camera']=self.session_id+'-camera'
            independent_media_sender(camera_transceiver.sender,cnames['camera'])
            install_media_encoder(camera_transceiver.sender)
            install_encoded_pipeline(camera_transceiver.sender)
            install_video_retransmission(camera_transceiver.sender)
            self.camera_send.request_keyframe=camera_transceiver.sender._send_keyframe
        @pc.on('track')
        def on_remote_track(remote_track):
            if self.readonly or not self.wifi_allowed():
                remote_track.stop()
                return
            if camera_transceiver and camera_transceiver.receiver.track is remote_track:
                self.camera_receive.track=remote_track
            elif remote_track.kind=='audio':
                self.remote_microphone_track=remote_track
                receiver=next(item for item in pc.getReceivers() if item.track is remote_track)
                self.microphone_buffers=install_audio_receive_buffers(receiver)
                if getattr(self,'wifi_audio',None):self.wifi_audio.set_mic(self.wifi_audio.mic_enabled)
                elif self.mic_sink:self.mic_task=asyncio.create_task(self.mic_sink.consume(remote_track))
        for transceiver in pc.getTransceivers():
            if transceiver.kind=='video':transceiver.setCodecPreferences(video_codec_preferences())
        from weakref import WeakSet
        retired_inputs=WeakSet()
        def primary_input(channel):
            if getattr(self, 'primary_input', None) is not channel:
                self.primary_input = channel
                if (getattr(self, '_quiet_2k_channel', None) is not None or
                        getattr(self, '_quiet_rate_channel', None) is not None):
                    self.reset_quiet_video()
        @pc.on('datachannel')
        def on_channel(channel):
            if not self.wifi_allowed() or self.closed or self.input_retired:
                channel.close();return
            if self.readonly:
                if channel.label not in ('input','state','pointer') or (channel.label == 'input' and (
                        not channel.ordered or getattr(channel,'maxRetransmits',None) is not None
                        or getattr(channel,'maxPacketLifeTime',None) is not None)):
                    channel.close();return
            if channel.label in ('diannow-files-v1','diannow-speaker-v1'):
                factory=getattr(self.owner,'wifi_files',None)
                speaker=channel.label=='diannow-speaker-v1'
                slot='speaker_channel' if speaker else 'file_channel'
                existing=getattr(self,slot,None)
                if not factory or not channel.ordered or channel.maxRetransmits is not None or channel.maxPacketLifeTime is not None or (existing and existing.channel.readyState!='closed'):
                    channel.close();return
                if speaker and self.quiet_blocks_speaker():
                    def reject_speaker():
                        if channel.readyState=='open':
                            try:
                                channel.send(json.dumps({'type':'error','message':'伪关机静音模式已开启，禁止使用电脑扬声器播放。'},ensure_ascii=False,separators=(',',':')))
                            except Exception:
                                pass
                            channel.close()
                    if channel.readyState=='open':
                        reject_speaker()
                    else:
                        channel.on('open',reject_speaker)
                    return
                from file_transfer import FileChannel
                if getattr(self.owner, 'wifi_access_allowed', None) is not None:
                    # FileChannel installs its own message listener. Check the
                    # epoch first and cancel its queue before the consumer runs.
                    def verify_transfer(_):
                        if not self.closed and not self.input_retired and self.wifi_allowed():return
                        transfer=getattr(self,slot,None)
                        if transfer is not None and transfer.channel is channel:
                            transfer.task.cancel()
                        channel.close()
                    channel.on('message',verify_transfer)
                try:setattr(self,slot,FileChannel(channel,speaker=True,authorize=lambda:not self.quiet_blocks_speaker() and self.accessory_allowed('speaker')) if speaker else FileChannel(channel,factory()))
                except OSError:channel.close()
                return
            if channel.label=='window-render':
                self.window_render=channel
                return
            if channel.label=='input':
                if not hasattr(self,'input_channels'):self.input_channels=set()
                self.input_channels.add(channel)
                if getattr(getattr(self,'primary_input',None),'readyState',None)!='open':
                    primary_input(channel)
            loop=asyncio.get_running_loop()
            def input_result(identifier,error,received_at=None):
                applied_at=time.perf_counter()
                def reply():
                    if channel.readyState!='open' or self.closed or not self.wifi_allowed():return
                    if error is MOTION_SUPERSEDED:
                        channel.send(json.dumps({'type':'inputSuperseded','id':identifier,'superseded':True},separators=(',',':')))
                        return
                    result={'type':'inputAck','id':identifier,'error':error}
                    if received_at is not None:
                        result['hostQueueApplyMs']=round((applied_at-received_at)*1000,2)
                        result['hostReplyWaitMs']=round((time.perf_counter()-applied_at)*1000,2)
                    channel.send(json.dumps(result,separators=(',',':')))
                loop.call_soon_threadsafe(reply)
            @channel.on('message')
            def on_message(message):
                received_at=time.perf_counter()
                try:
                    if self.closed or self.input_retired or channel in retired_inputs or not self.wifi_allowed():return
                    event=json.loads(message)
                    if not isinstance(event,dict) or not isinstance(event.get('type'),str):return
                    if self.readonly:
                        if not self.readonly_control(event,channel.label):return
                        if event['type']=='relative':
                            self.last_activity=time.monotonic()
                            input_result(event['id'],None,received_at)
                            return
                    if event.get('type')=='quietQuality':
                        self.request_quiet_quality(event, channel)
                        return
                    if event.get('type')=='accessoryUnlock':
                        if channel.label=='input' and channel.ordered:self.unlock_accessory(event,channel)
                        return
                    if event.get('type')=='dropPendingInput' and channel.label in ('input','state','pointer'):
                        self.input_retired=True
                        if not self.readonly:
                            self.input.discard_owner_input(self.session_id)
                            if getattr(self,'extended_session',None):self.extended_session.discard_input()
                        asyncio.create_task(self.close('viewer-reload'))
                        return
                    if event.get('type')=='cameraRefresh' and channel.label=='input':
                        self.refresh_camera()
                        return
                    if event.get('type') in ('cameraState','cameraLight','cameraNight'):
                        self.camera_control(event,channel)
                        return
                    if event.get('type')=='retireInputStream':
                        if channel.label!='input' or not channel.ordered:return
                        previous_id=event.get('previousId')
                        if type(previous_id) is not int:return
                        old=next((c for c in self.input_channels if c is not channel and c.id==previous_id and c.ordered),None)
                        if old is not None:
                            retired_inputs.add(old)
                            primary_input(channel)
                            old.close()
                        return
                    if channel.label=='input' and event.get('type') in ('button','key','keyState','text','touch','release'):
                        primary_input(channel)
                    self.last_activity=time.monotonic()
                    apps=None if self.readonly else getattr(self.owner,'wifi_apps',None)
                    if event.get('type') in ('extList','extStart','extEnd'):
                        if apps and channel.label=='input' and channel.ordered:
                            if not getattr(self,'extended_session',None):
                                from extended_session import ExtendedSession
                                self.extended_session=ExtendedSession(self)
                            self.extended_session.dispatch(event,channel)
                        return
                    if apps and channel.label in ('input','pointer') and event.get('type') in ('winList','winSelect','winEnd','winAct','winConsumed','winFit','winMotion','winRefresh'):
                        if channel.label=='pointer' and event.get('type')!='winMotion':return
                        if event.get('type')=='winSelect' and getattr(getattr(self,'extended_session',None),'blocks_window_mode',False):
                            req=event.get('id')
                            if isinstance(req,str) and 1<=len(req)<=64 and channel.readyState=='open':
                                channel.send(json.dumps({'type':'appsReply','id':req,'error':'扩展屏使用中，请先退出扩展屏再进入单窗口模式'},ensure_ascii=False,separators=(',',':')))
                            return
                        if not getattr(self,'window_scene',None):
                            from window_scene import WindowSession
                            self.window_scene=WindowSession(self)
                        self.window_scene.dispatch(event,channel);return
                    if apps and channel.label=='input' and event.get('type')=='appOpen' and self.extended_active:
                        self.extended_session.dispatch_app_open(apps,event,channel);return
                    if apps and channel.label=='input' and apps.dispatch(event,self.session_id,
                            lambda value:channel.send(json.dumps(value,separators=(',',':'))) if channel.readyState=='open' else None):return
                    if event.get('type')=='sessionState':
                        acknowledgement=self.state_gate.handle(event,self.apply_state)
                        channel.send(json.dumps(acknowledgement,separators=(',',':')))
                        return
                    if not self.state_gate.allows_legacy(event):return
                    if event.get('type')=='ping':
                        self.report_receiver(event)
                        channel.send(self.pong(event))
                    elif event.get('type') in SessionStateGate.TYPES:self.apply_state(event)
                    elif event.get('type')=='display' and event.get('mode') in ['original','virtual']:
                        if 'requestId' not in event:
                            self.legacy_display_request+=1
                            event={**event,'requestId':self.legacy_display_request}
                        task=asyncio.create_task(self.change_display(event,channel))
                        self.display_tasks.add(task)
                        def completed_display(result):
                            self.display_tasks.discard(result)
                            if not result.cancelled() and result.exception() is not None:
                                print(json.dumps({'displaySwitchError':str(result.exception())}),flush=True)
                        task.add_done_callback(completed_display)
                    elif event.get('type')=='video-recover':
                        now=time.monotonic()
                        if now-self.last_keyframe_request>=2:
                            self.last_keyframe_request=now;self.video_sender._send_keyframe()
                            print(json.dumps({'sessionId':self.session_id,'videoRecovery':'keyframe-requested'}),flush=True)
                    elif event.get('type')=='disconnect':asyncio.create_task(self.close('viewer-request'))
                    else:
                        if getattr(getattr(self,'window_scene',None),'active',False):
                            probe=event.get('type')=='relative' and not event.get('dx') and not event.get('dy') and 'totalX' not in event
                            if not probe and event.get('type')!='release':
                                input_result(event.get('id'),'请在当前应用窗口内操作');return
                        self.submit_input(event,input_result,received_at)
                except Exception as error:
                    print(json.dumps({'controlMessageError':type(error).__name__,'message':str(error)}),flush=True)
                    input_result(None,str(error))
            @channel.on('close')
            def on_close():
                scene=getattr(self,'window_scene',None)
                if scene and scene.channel is channel:scene.detach()
                if not self.closed and not self.readonly and self.wifi_allowed() and channel not in retired_inputs and (channel.label!='input' or channel is self.primary_input or not any(c is not channel and c.readyState=='open' for c in self.input_channels)):
                    # Retire pending commands before new input. Let the same
                    # Windows FIFO release held keys in order without taking
                    # its state lock from the ICE receive callback.
                    self.input.discard_owner_input(self.session_id)
                    self.input.submit({'type':'release','_owner':self.session_id},None)
                    if getattr(self,'extended_session',None):self.extended_session.release_held_input()
                if channel.label=='input':
                    self.input_channels.discard(channel)
                    if (getattr(self, '_quiet_2k_channel', None) is channel or
                            getattr(self, '_quiet_rate_channel', None) is channel):
                        self.reset_quiet_video()
                    if not self.readonly and not any(ch.readyState=='open' for ch in self.input_channels):
                        self.microphone_requested=False
                        self.owner.audio_router.set_microphone(self.session_id,False)
                        if getattr(self,'wifi_audio',None):self.wifi_audio.set_mic(False)
                        if getattr(self,'camera_send',None):
                            self.camera_send.configure(False,lambda *_:None)
                            self.camera_receive.stop()
                            if getattr(self,'wifi_audio',None):self.wifi_audio.set_camera_output(False,None)
                            self.update_audio_priority()
        # Use synchronous listeners so even disconnect/reconnect in one loop
        # iteration revokes this connection's grant before any new frames.
        @pc.on('connectionstatechange')
        @pc.on('iceconnectionstatechange')
        def on_quiet_transport():
            self.quiet_transport_changed()

        @pc.on('connectionstatechange')
        async def on_state():
            if not self.wifi_allowed():
                await self.close('access-changed');return
            pairs=[]
            if pc.sctp:
                for pair in pc.sctp.transport.transport._connection._nominated.values():pairs.append({'local':pair.local_candidate.type,'remote':pair.remote_candidate.type})
            print(json.dumps({'sessionId':self.session_id,'connection':pc.connectionState,'ageSeconds':round(time.monotonic()-self.created_at,1),'candidatePairs':pairs}),flush=True)
            if self.track is not None:
                if pc.connectionState=='connected' and offer.get('wifiFast') and self.video_sender:
                    primary=self.video_sender.transport.transport._connection._nominated.values()
                    self.track.wifi_relay_video=any('relay' in (p.local_candidate.type,p.remote_candidate.type) for p in primary)
                    if self.track.window_frames:self.track.window_frames.relayed=self.track.wifi_relay_video
                    if getattr(self,'camera_send',None):self.camera_send.relayed=self.track.wifi_relay_video
                self.owner.update_capture_demand()
            if pc.connectionState=='connected':self.last_activity=time.monotonic()
            elif pc.connectionState in ('disconnected','failed','closed') and getattr(self,'camera_send',None):
                self.camera_send.source.stop_light(self.camera_send)
            self.owner.update_input_state()
            if getattr(self,'extended_session',None):self.extended_session.on_connection_state(pc.connectionState)
            if pc.connectionState in ['failed','closed']:asyncio.create_task(self.close('transport-'+pc.connectionState))
        async def expire_idle():
            next_check=time.perf_counter()+1
            while not self.closed:
                due=time.perf_counter()+.25
                await asyncio.sleep(.25)
                if not self.wifi_allowed():
                    await self.close('access-changed');return
                now=time.perf_counter()
                self.record_loop_delay(now,now-due)
                if now<next_check:continue
                next_check=now+1
                self.retry_capture_start()
                failure=self.media_failure(now)
                if failure=='window-video-sender-stalled':
                    self.recover_stalled_window()
                    continue
                if failure=='extended-video-sender-stalled':
                    if getattr(self,'extended_session',None):
                        self.extended_session.mark_offline('扩展屏画面停止更新，已断开扩展屏')
                    continue
                if failure:
                    print(json.dumps({
                        'sessionId': self.session_id,
                        'mediaFailure': failure,
                        'captureReadyFps': self.owner.capture_ready_rate,
                        'captureOwnerClosed': self.owner.closed,
                        'captureTransitionPending': self.owner.capture_job is not None,
                        'trackStreaming': self.track.streaming.is_set(),
                        'readFrames': getattr(self.track, 'read_frames', 0),
                        'preparedFrames': self.track.sent,
                        'sentRtpPackets': getattr(self.video_sender, '_RTCRtpSender__packet_count', None),
                    }),flush=True)
                    await self.close(failure);return
                if self.expired():
                    print(json.dumps({'sessionId':self.session_id,'expired':True,'connection':pc.connectionState}),flush=True)
                    await self.close()
        self.watchdog=asyncio.create_task(expire_idle())
        remote_description,self.separate_control=isolate_control(RTCSessionDescription(sdp=offer['sdp'],type=offer['type']),bool(offer.get('separateControl')))
        enable_deferred_mdns(pc)
        await pc.setRemoteDescription(remote_description)
        if not self.wifi_allowed():raise RuntimeError('桌面连接权限已变更，请重新连接。')
        if self.readonly:
            # Offers may still contain audio and a second camera m-line. Keep
            # their transceivers inactive, including inbound tracks from old clients.
            for transceiver in pc.getTransceivers():
                transceiver.direction='sendonly' if transceiver.sender is self.video_sender else 'inactive'
        self.fence_media(pc)
        install_rtp_send_time(self.video_sender)
        if camera_transceiver:install_rtp_send_time(camera_transceiver.sender)
        for transceiver in pc.getTransceivers():
            if self.readonly and transceiver.sender is not self.video_sender:continue
            install_cooperative_rtp_send(transceiver.sender.transport,packet_limit=8 if offer.get('wifiFast') else 16,burst_seconds=.001 if offer.get('wifiFast') else .002)
        for transceiver in pc.getTransceivers():
            if transceiver.kind!='video':continue
            if self.readonly and transceiver.sender is not self.video_sender:continue
            camera=transceiver is camera_transceiver
            flow=install_turn_flow_control(transceiver.sender.transport,[codec.payloadType for codec in transceiver._codecs],
                                           video_sender=transceiver.sender,camera=camera)
            if camera:self.camera_flow=flow
            else:self.turn_flow=flow
        playout=configure_video_playout_delay(pc,offer['sdp'],minimum_ms=0,maximum_ms=0,relay_maximum_ms=40)
        print(json.dumps({'sessionId':self.session_id,'videoPlayoutDelay':playout}),flush=True)
        answer=independent_media_description(await pc.createAnswer(),cnames,wifi_microphone=bool(fast_audio))
        if self.separate_control:answer,_=isolate_control(answer)
        await pc.setLocalDescription(answer)
        if not self.wifi_allowed():raise RuntimeError('桌面连接权限已变更，请重新连接。')
        install_turn_fast_path(pc)
        print(json.dumps({'sessionId':self.session_id,'separateControlTransport':bool(pc.sctp and pc.sctp.transport is not self.video_sender.transport)}),flush=True)
        if getattr(self,'audio_sender',None):self.audio_sender._enabled=False
        self.consent_state=install_consent_window(pc)
        if prepare_audio:self.media_setup_task=asyncio.create_task(prepare_audio())
        return {'sdp':pc.localDescription.sdp,'type':pc.localDescription.type}
    async def close(self,reason='cleanup'):
        if self.close_task is None:
            if self.closed:return
            print(json.dumps({'sessionId':self.session_id,'closeReason':reason,'ageSeconds':round(time.monotonic()-self.created_at,1)}),flush=True)
            self.close_task=asyncio.create_task(self._close())
        await asyncio.shield(self.close_task)
    async def _close(self):
        if self.closed:return
        self.closed=True
        if getattr(self,'accessory_access',None) is not None:self.accessory_access.close()
        if getattr(self,'accessory_unlock_task',None) is not None:self.accessory_unlock_task.cancel()
        if hasattr(self.owner, 'update_capture_demand'):
            # Native audio/ICE shutdown can wait on another thread. The last
            # desktop consumer has already left, even if teardown is pending.
            self.owner.update_capture_demand(immediate=True)
        if getattr(self,'window_scene',None):self.window_scene.close()
        if getattr(self,'extended_session',None):await self.extended_session.close()
        if getattr(self,'camera_send',None):
            self.camera_send.stop()
            self.camera_receive.stop()
        if getattr(self,'file_channel',None):
            self.file_channel.channel.close()
        if getattr(self,'speaker_channel',None):
            self.speaker_channel.channel.close()
        if not getattr(self,'lid_view_only',False):
            self.owner.audio_router.set_microphone(self.session_id,False)
            try:await asyncio.to_thread(self.input.release_owner,self.session_id)
            except OSError as error:print(json.dumps({'releaseInputError':str(error)}),flush=True)
        if self.watchdog and self.watchdog is not asyncio.current_task():self.watchdog.cancel()
        self.watchdog=None;self.answer_result=None
        def debug(stage):
            if os.environ.get('DESKTOP_RTC_DEBUG'):print(json.dumps({'disconnectStage':stage}),flush=True)
        debug('start')
        setup=getattr(self,'media_setup_task',None)
        if setup is not None and not setup.done():
            setup.cancel()
            await asyncio.gather(setup,return_exceptions=True)
        if getattr(self,'wifi_audio',None):await self.wifi_audio.close()
        if self.mic_task:
            task=self.mic_task;self.mic_task=None;task.cancel();await asyncio.gather(task,return_exceptions=True)
        if self.mic_sink:
            sink=self.mic_sink;self.mic_sink=None;await self.owner.media_devices.call(sink.close)
        if self.audio_track:
            audio=self.audio_track;self.audio_track=None;await self.owner.media_devices.close_track(audio)
        debug('audio-stopped')
        if self.track:self.track.stop();self.track=None
        debug('track-stopped')
        if self.pc:pc=self.pc;self.pc=None;await pc.close()
        if getattr(self.owner,'display_switch',None):self.owner.display_switch.forget_owner(self.session_id)
        debug('peer-closed')
        if self in self.owner.sessions:self.owner.sessions.remove(self)
        self.owner.update_input_state()
        if hasattr(self.owner, 'update_capture_demand'):
            job = self.owner.update_capture_demand(immediate=not self.owner.sessions)
            if not self.owner.sessions and job is not None:
                await asyncio.shield(job)
        elif not self.owner.sessions and self.camera.is_capturing:
            self.owner.frame_source.stop_capture()
        debug('session-stopped')

class DesktopAgent:
    @staticmethod
    def _independent_target(target):
        bounds = target.get('bounds', ())
        name = target.get('name')
        return (bool(name) and target.get('captureName', name) == name
                and target.get('virtual') is True and target.get('independent') is True
                and target.get('primary') is False and target.get('attached') is True
                and not target.get('mirrored') and len(bounds) == 4
                and tuple(bounds[:2]) != (0, 0) and min(bounds[2:]) > 0)

    def _open_desktop(self):
        if self.wifi_readonly:
            # Recovery must not follow a recycled monitor name to the panel.
            target = self.display
            if not self.access_allowed() or not any(
                    self._independent_target(item) and item['name'] == target['name']
                    and tuple(item['bounds']) == tuple(target['bounds']) for item in displays()):
                raise PermissionError('独立虚拟屏幕已不可用。')
        return open_capture(self.display)

    def __init__(self, *, desktop_target=None, wifi_readonly=False):
        self.wifi_readonly=bool(wifi_readonly)
        if self.wifi_readonly:
            target=desktop_target[0] if desktop_target else {}
            if not self._independent_target(target):
                raise RuntimeError('只读模式需要独立虚拟屏幕。')
        self.display,device_index,output_index=capture_target() if desktop_target is None else desktop_target
        self.capture_output=(device_index,output_index)
        print(json.dumps({'captureDisplay':self.display,'captureDevice':device_index,'captureOutput':output_index}),flush=True)
        async def refresh_displays():return await asyncio.to_thread(displays)
        async def apply_display(mode,resolution,changed):
            if self.wifi_readonly or not self.access_allowed():raise RuntimeError('当前连接不允许切换显示屏。')
            # A DXGI thread following an output that Windows just removed can
            # enter output-loss recovery while teardown waits for it to join.
            # Stop an active producer while its old output is still available.
            from display_clone import describe
            from display_switch import FIT_SIZES
            from display_target import adaptive_preference
            fitting=mode=='virtual' and resolution in FIT_SIZES
            has_extended=self.has_extended_sessions()
            if not has_extended:
                has_extended=await asyncio.to_thread(self.has_reserved_extended_displays)
            if has_extended:
                raise RuntimeError('扩展屏正在使用，请先退出扩展屏再切换显示器')
            has_windows=any(getattr(getattr(getattr(s,'track',None),'window_frames',None),'source',None)
                            is not None for s in self.sessions if not s.closed)
            if fitting and has_windows:
                raise RuntimeError('独立屏正被应用窗口使用，请先退出窗口模式')
            # When leaving the explicit 2K extension, give the dedicated
            # workspace its native 4K surface back. Changing the requested
            # stream quality later must not upscale a still-2K monitor.
            previous_size=tuple(self.display.get('bounds',()))[2:]
            reset_workspace=(not fitting and not has_windows and self.display.get('independent')
                             and adaptive_preference() and previous_size in ((2560,1440),(1440,2560)))
            switching=fitting or mode=='virtual' or adaptive_preference()
            reconfigure=switching and (changed if fitting else not (await asyncio.to_thread(describe))['mirrored'])
            wanted_rate=self.wanted_capture_rate()
            def apply(rebind=False):
                if not self.access_allowed():raise RuntimeError('当前连接不允许切换显示屏。')
                from display_clone import ensure_clone, paths, restore
                snapshot=paths() if switching else None
                try:
                    if rebind:self.camera.prepare_output()
                    if fitting:
                        from display_adaptive import ensure_adaptive
                        ensure_adaptive(*FIT_SIZES[resolution])
                    elif switching:
                        ensure_clone(120)
                        if reset_workspace:
                            from display_adaptive import ensure_adaptive
                            ensure_adaptive(*((3840,2160) if previous_size[0]>previous_size[1] else (2160,3840)))
                    target,adapter,output=capture_target('adaptive' if fitting else mode)
                    if mode=='virtual' and not target.get('virtual'):
                        raise RuntimeError('虚拟屏幕未就绪')
                    rate=min(wanted_rate,_effective_refresh(target))
                    if rebind:
                        self.camera.prepare_output(lambda:open_capture(target))
                        if rate:self.camera.start(target_fps=rate,video_mode=True)
                    if rebind or ((adapter,output)==self.capture_output and tuple(target['bounds'])==tuple(self.display['bounds'])):
                        set_preference(mode,'adaptive' if fitting else 'clone')
                    return target,(adapter,output),rate
                except Exception:
                    try:
                        if rebind:
                            self.frame_source.stop_capture()
                            self.camera.prepare_output()
                    finally:
                        if snapshot is not None:restore(snapshot)
                    raise
            rebind=changed or reconfigure
            if not rebind:
                target,output,_=await asyncio.to_thread(apply)
                rebind=output!=self.capture_output or tuple(target['bounds'])!=tuple(self.display['bounds'])
            if rebind:
                target,output,rate=await self.reconfigure_display_capture(lambda:apply(True))
            try:
                if rebind:
                    self.capture_rate=self.capture_ready_rate=rate
                    self.frame_source.refresh=rate or target.get('refresh') or 60
                    self.frame_source.video_profiles=SharedVideoProfiles()
                self.adopt_capture_display(target,output,rebind)
            finally:
                if rebind:
                    self.display_changing=False
                    self.update_capture_demand()
            return False
        self.display_switch=None if self.wifi_readonly else DisplaySwitchCoordinator(refresh=refresh_displays,apply=apply_display)
        self.camera=RecoveringCamera(self._open_desktop,log=lambda event:print(json.dumps(event),flush=True))
        self.input=None if self.wifi_readonly else RemoteInput()
        self.sessions=[];self.closed=False
        if self.input is not None:
            self.input.bounds=tuple(self.display['bounds']);self.input.touch.bounds=self.input.bounds
        self.source_width=self.display['bounds'][2];self.source_height=self.display['bounds'][3]
        if not self.wifi_readonly:
            ctypes.windll.user32.GetDC.restype=ctypes.c_void_p
            screen_dc=ctypes.windll.user32.GetDC(None)
            ctypes.windll.gdi32.GetDeviceCaps.argtypes=[ctypes.c_void_p,ctypes.c_int]
            ctypes.windll.user32.ReleaseDC.argtypes=[ctypes.c_void_p,ctypes.c_void_p]
            ctypes.windll.user32.ReleaseDC(None,screen_dc)
        self.refresh=_effective_refresh(self.display)
        self.frame_source=SharedFrameSource(self.camera,min(120,self.refresh),hardware=hardware_bgra_available())
        print(json.dumps({'hardwareBgra':self.frame_source.hardware}),flush=True)
        self.media_devices=None if self.wifi_readonly else MediaDevices()
        self.audio_router=None if self.wifi_readonly else AudioRouter()
        self.capture_rate=0
        self.capture_ready_rate=0
        self.capture_job=None
        self.capture_idle_timer=None

    def access_allowed(self):
        check = getattr(self, 'wifi_access_allowed', None)
        try:
            return not getattr(self,'wifi_readonly',False) if check is None else check() is True
        except Exception:
            return False

    def notify_power_state(self,state):
        delivered=False
        for session in list(getattr(self,'sessions',())):
            if getattr(session,'closed',False):continue
            if session.notify_power_state(state):delivered=True
            if state.get('mode')!='light_sleep' and getattr(session,'normal_video',None) and session.track is not None:
                session.apply_state({'type':'settings', **session.normal_video})
        return delivered

    async def enforce_quiet_guards(self):
        camera=getattr(self,'wifi_camera',None)
        if camera is not None:
            owner=getattr(camera,'light_owner',None)
            if owner is not None:
                try:
                    camera.stop_light(owner)
                except Exception:
                    pass
        tasks=[]
        for session in list(getattr(self,'sessions',())):
            if getattr(session,'closed',False):
                continue
            speaker=getattr(session,'speaker_channel',None)
            if speaker is None:
                continue
            ch=getattr(speaker,'channel',None)
            if ch is not None and getattr(ch,'readyState',None)=='open':
                try:
                    ch.send(json.dumps({'type':'error','message':'已进入伪关机静音模式，已停止电脑扬声器播放。'},ensure_ascii=False,separators=(',',':')))
                except Exception:
                    pass
                try:
                    ch.close()
                except Exception:
                    pass
            task=getattr(speaker,'task',None)
            if task is not None and not task.done():
                tasks.append(task)
        if tasks:
            try:
                await asyncio.wait_for(asyncio.gather(*tasks,return_exceptions=True),3.0)
            except asyncio.TimeoutError:
                pass

    def has_extended_sessions(self):
        return any(not s.closed and getattr(getattr(s,'extended_session',None),'blocks_display_switch',False) for s in self.sessions)

    def has_reserved_extended_displays(self):
        pool=getattr(self,'extended_pool',None)
        if pool is None:
            try:
                import extended_pool as pool
            except Exception:
                return False
        try:
            return bool(pool.reserved_names())
        except Exception:
            return False

    def adopt_capture_display(self,target,output,rebind):
        if getattr(self,'wifi_readonly',False):raise RuntimeError('只读连接不能切换显示屏。')
        self.display=target
        self.capture_output=output
        self.refresh=_effective_refresh(target)
        bounds=tuple(target['bounds'])
        self.input.bounds=self.input.touch.bounds=bounds
        self.source_width,self.source_height=bounds[2:4]
        for session in self.sessions:
            if getattr(getattr(session,'extended_session',None),'uses_own_capture',False):continue
            session.source_width,session.source_height=self.source_width,self.source_height
            session.refresh=self.refresh
            if not rebind or session.closed:continue
            if not hasattr(session,'requested_fps'):continue
            session.starting_capture_fps=max(15,min(120,self.refresh,session.requested_fps))
            track=session.track
            if track is None:continue
            track.width,track.height=stream_dimensions(self.source_width,self.source_height,session.requested_quality)
            if track.fps!=session.starting_capture_fps:
                track.fps=session.starting_capture_fps
                track.delivery=DeliveryPolicy(track.fps,fixed=track.fixed_profile)
            pipeline=getattr(session.video_sender,'_encoded_pipeline',None)
            if pipeline is not None:pipeline.invalidate()
            else:session.video_sender._send_keyframe()

    async def reconfigure_display_capture(self, apply):
        """Drain an already admitted hardware operation before changing outputs."""
        if getattr(self,'wifi_readonly',False):raise RuntimeError('只读连接不能切换显示屏。')
        self.display_changing = True
        try:
            self.update_capture_demand()
            if self.capture_job is not None:
                await asyncio.shield(self.capture_job)
            self.capture_ready_rate = 0
            def change():
                if self.camera.is_capturing:
                    self.frame_source.stop_capture()
                return apply()
            # A canceled caller must not allow capture to restart while Win32
            # is still switching/restoring the physical display topology.
            operation = asyncio.create_task(asyncio.to_thread(change))
            try:
                return await asyncio.shield(operation)
            except asyncio.CancelledError:
                await asyncio.gather(operation, return_exceptions=True)
                raise
        except BaseException:
            self.display_changing = False
            self.update_capture_demand()
            raise

    def wanted_capture_rate(self):
        if not DesktopAgent.access_allowed(self):return 0
        wanted = max((getattr(s.track, 'fps', 0) or getattr(s, 'starting_capture_fps', 0)
                      for s in tuple(self.sessions) if not s.closed and getattr(s,'video_enabled',True) and not getattr(s,'_wifi_revoked',False)
                      and not getattr(getattr(s, 'extended_session', None), 'uses_own_capture', False)
                      and getattr(getattr(s, 'pc', None), 'connectionState', None) not in ('disconnected', 'failed', 'closed')), default=0)
        return min(120, self.refresh, wanted)

    def update_capture_tracks(self):
        allowed = DesktopAgent.access_allowed(self)
        ready = self.capture_ready_rate > 0 and not self.closed and not getattr(self, 'display_changing', False)
        for session in self.sessions:
            if session.track is not None:
                active = (allowed and not getattr(session,'_wifi_revoked',False)
                          and session.pc is not None and session.pc.connectionState == 'connected')
                ext = getattr(session, 'extended_session', None)
                if ext is not None and ext.uses_own_capture:
                    session.track.set_streaming(ext.capture_ready and not session.closed and session.video_enabled and active)
                else:
                    session.track.set_streaming(ready and not session.closed and session.video_enabled and active)

    def update_capture_demand(self, *, immediate=False):
        """Serialize hardware changes; audio, input and window capture stay independent."""
        wanted = self.wanted_capture_rate()
        if self.capture_idle_timer is not None:
            if not wanted and not immediate and not self.closed and not getattr(self, 'display_changing', False):
                self.update_capture_tracks()
                return self.capture_job
            self.capture_idle_timer.cancel()
            self.capture_idle_timer = None
        self.update_capture_tracks()
        if self.closed or getattr(self, 'display_changing', False) or self.capture_job is not None:
            return self.capture_job
        lower_for_quiet = (0 < wanted < self.capture_ready_rate and
                           getattr(getattr(self, 'quiet_power', None), 'is_quiet', False))
        if (wanted and wanted <= self.capture_ready_rate and not lower_for_quiet) or (not wanted and not self.capture_ready_rate):
            return None
        if not wanted and not immediate:
            # Avoid restarting DXGI during a quick switch between Safari tabs.
            self.capture_idle_timer = asyncio.get_running_loop().call_later(
                .4, lambda: self.update_capture_demand(immediate=True))
            return None
        self.capture_job = asyncio.create_task(self.reconcile_capture())
        self.capture_job.add_done_callback(lambda f: None if f.cancelled() else f.exception())
        return self.capture_job

    async def reconcile_capture(self):
        try:
            while not self.closed and not getattr(self, 'display_changing', False):
                wanted = self.wanted_capture_rate()
                if (0 < wanted < self.capture_ready_rate and
                        getattr(getattr(self, 'quiet_power', None), 'is_quiet', False)):
                    # Only an explicit low-power mode change can lower a live producer.
                    self.capture_ready_rate = self.capture_rate = 0
                    self.update_capture_tracks()
                    await asyncio.to_thread(self.frame_source.stop_capture)
                elif wanted > self.capture_ready_rate:
                    await asyncio.to_thread(self.ensure_capture_rate, wanted)
                    self.capture_ready_rate = self.capture_rate
                elif not wanted and self.capture_ready_rate:
                    self.capture_ready_rate = 0
                    self.update_capture_tracks()
                    await asyncio.to_thread(self.frame_source.stop_capture)
                else:
                    break
                self.update_capture_tracks()
        except Exception as error:
            # RecoveringCamera.is_capturing means "requested", even if
            # DXGI failed. Do not reuse the previous successful rate or a
            # reconnect can wait forever on a producer which never started.
            self.capture_ready_rate=self.capture_rate=0
            self.update_capture_tracks()
            print(json.dumps({'captureTransitionError':type(error).__name__}),flush=True)
            raise
        finally:
            self.capture_job = None
    def ensure_capture_rate(self, requested):
        # A 120Hz virtual monitor does not require 120 full CPU readbacks for
        # a 60fps stream. Keep one shared producer at the highest requested
        # viewer rate. Never lower it during an active session or restart it
        # because of network feedback; a new session after idle starts fresh.
        rate=min(120,self.refresh,max(int(requested),self.wanted_capture_rate()))
        if self.camera.is_capturing and rate<=getattr(self,'capture_rate',0):return
        self.camera.start(target_fps=rate,video_mode=True)
        self.capture_rate=rate
        self.frame_source.refresh=rate
        print(json.dumps({'captureTargetFps':rate,'displayRefresh':self.refresh}),flush=True)
    def update_input_state(self):
        if getattr(self,'wifi_readonly',False):return
        if (not self.closed and DesktopAgent.access_allowed(self) and any(
                session.pc and session.pc.connectionState=='connected' and not session.closed
                and not getattr(session,'_wifi_revoked',False) for session in self.sessions)):
            self.input.enabled=True
        else:self.input.disable()
    async def wait_for_display(self,deadline):
        # A reconnect can overlap a virtual display rebind. Keep the old
        # viewer intact until capture can be admitted. Never cancel Win32
        # teardown or wait indefinitely behind a hung driver.
        while getattr(self,'display_changing',False):
            if self.closed or not DesktopAgent.access_allowed(self):
                raise RuntimeError('桌面连接权限已变更，请重新连接。')
            left=deadline-time.monotonic()
            if left<=0:raise RuntimeError('显示器切换中，请等待新画面')
            pending=getattr(getattr(self,'display_switch',None),'pending',None)
            task=pending.get('task') if isinstance(pending,dict) else None
            if isinstance(task,asyncio.Future) and not task.done() and task is not asyncio.current_task():
                await asyncio.wait((task,),timeout=min(left,.25))
            else:
                await asyncio.sleep(min(left,.05))
        if self.closed or not DesktopAgent.access_allowed(self):
            raise RuntimeError('桌面连接权限已变更，请重新连接。')

    async def answer(self,offer,session_id=None,accessory_device=None):
        if self.closed:
            raise RuntimeError('Desktop capture service is closing.')
        if not DesktopAgent.access_allowed(self):raise RuntimeError('桌面连接权限已变更，请重新连接。')
        display_deadline=time.monotonic()+3
        if getattr(self,'display_changing',False):
            await DesktopAgent.wait_for_display(self,display_deadline)
        viewer=offer.get('viewerId')
        has_viewer=isinstance(viewer,str) and len(viewer)<=80
        retiring=[s for s in self.sessions if not s.closed and (s.expired() or
                  (has_viewer and s.session_id!=session_id and getattr(s,'viewer_id',None)==viewer))]
        if retiring:
            for s in retiring:
                # Fence stale commands immediately. _close already releases
                # held keys on a worker, so don't contend with a slow Win32
                # foreground operation on the shared ICE/signaling loop.
                if not getattr(self,'wifi_readonly',False):
                    try:self.input.discard_owner_input(s.session_id)
                    except Exception:pass
            # close() shields each owned teardown. Keep reconnects snappy by
            # waiting briefly while slow media teardown finishes asynchronously.
            closing=asyncio.gather(*(s.close() for s in retiring),return_exceptions=True)
            try:await asyncio.wait_for(asyncio.shield(closing),.5)
            except asyncio.TimeoutError:pass
        if getattr(self,'display_changing',False):
            await DesktopAgent.wait_for_display(self,display_deadline)
        if self.closed or not DesktopAgent.access_allowed(self):raise RuntimeError('桌面连接权限已变更，请重新连接。')
        if session_id:
            for session in self.sessions:
                if (session.session_id==session_id and session.answer_result is not None
                        and not session.closed and getattr(session,'close_task',None) is None
                        and not getattr(session,'_wifi_revoked',False) and not session.expired()):
                    return session.answer_result
        if sum(not session.closed for session in self.sessions)>=4:raise RuntimeError('Too many active desktop viewers. Close an unused viewer and retry.')
        session=DesktopSession(self,session_id,accessory_device);session.viewer_id=viewer;self.sessions.append(session)
        try:
            session.answer_result=await session.answer(offer)
            return session.answer_result
        except BaseException:
            asyncio.create_task(session.close());raise
    async def close(self):
        self.closed=True
        pending=getattr(getattr(self,'display_switch',None),'pending',None)
        if pending is not None:
            await asyncio.shield(pending['task'])
        self.update_capture_demand()
        if self.capture_job is not None:
            await asyncio.gather(asyncio.shield(self.capture_job),return_exceptions=True)
        for session in list(self.sessions):await session.close()
        if self.media_devices is not None:await self.media_devices.close()
        if self.audio_router is not None:await asyncio.to_thread(self.audio_router.close)
        if self.input is not None:
            close_input = getattr(self.input, 'close', None) or self.input.disable
            await asyncio.to_thread(close_input)

        def release_capture():
            self.frame_source.close()
            self.camera.stop()
            self.camera.release()

        # DXcam.stop() joins its native producer. Keep signaling responsive
        # while it returns, and retain the caller's device gate on cancellation.
        teardown = asyncio.create_task(asyncio.to_thread(release_capture))
        try:
            await asyncio.shield(teardown)
        except asyncio.CancelledError:
            await asyncio.gather(teardown, return_exceptions=True)
            raise

async def main():
    with WindowsTimerResolution():
        await run_agent()

async def run_agent():
    agent=DesktopAgent()
    try:
        if '--local' in sys.argv:
            app=web.Application()
            async def page(request):
                content=(ROOT/'web'/'viewer.html').read_text(encoding='utf-8').replace('//__GESTURES__',(ROOT/'web'/'gestures.mjs').read_text(encoding='utf-8').replace('export class','class'))
                content=content.replace('//__SESSION_STATE__',(ROOT/'web'/'session-state.mjs').read_text(encoding='utf-8').replace('export class','class'))
                return web.Response(text=content,content_type='text/html')
            async def offer(request):return web.json_response(await agent.answer(await request.json()))
            app.router.add_get('/',page);app.router.add_post('/api/offer',offer)
            runner=web.AppRunner(app);await runner.setup();site=web.TCPSite(runner,'127.0.0.1',18742);await site.start()
            print('Local: http://127.0.0.1:18742',flush=True);await asyncio.Event().wait()
        else:
            print('Ready for private connection configuration on stdin.',flush=True)
            line=await asyncio.to_thread(getpass.getpass,'Private connection configuration (hidden): ') if sys.stdin.isatty() else await asyncio.to_thread(sys.stdin.readline)
            if not line:raise RuntimeError('Supply the private connection configuration through an interactive terminal.')
            config=json.loads(line);url=config['url'];token=config.get('token');agent_key=config.get('agentKey');seen=None
            timeout=aiohttp.ClientTimeout(total=20)
            auth_headers={}
            if token:auth_headers['OAI-Sites-Authorization']='Bearer '+token
            if agent_key:auth_headers['X-Agent-Key']=agent_key
            async with aiohttp.ClientSession(headers=auth_headers,timeout=timeout,trust_env=False,cookie_jar=aiohttp.DummyCookieJar()) as session:
                heartbeat_at=0;ice_refresh=0
                while not agent.closed:
                    if (DISPLAY_STATE/'engine-stop.request').exists():break
                    if time.monotonic()-heartbeat_at>=5:
                        print(json.dumps({'engineHeartbeat':True}),flush=True);heartbeat_at=time.monotonic()
                    phase='poll';started=time.monotonic()
                    try:
                        if time.monotonic()-ice_refresh>60:
                            ice_refresh=time.monotonic();phase='ice-config'
                            async with session.get(url+'/api/ice',proxy=None) as response:
                                if response.status==200:
                                    ice=await select_udp_turn_route(await response.json());servers=desktop_ice_servers(ice)
                                    if servers:
                                        agent.ice_servers=servers
                                        agent.ice_config=ice
                                        selected=ice.get('selectedTurnTransport','unchanged')
                                        if selected!=getattr(agent,'selected_turn_transport',None):print(json.dumps({'selectedTurnTransport':selected}),flush=True)
                                        agent.selected_turn_transport=selected
                        phase='poll'
                        async with session.get(url+'/api/agent/poll',proxy=None) as response:
                            if response.status!=200:raise RuntimeError('Private Site authorization: HTTP '+str(response.status))
                            pending=await response.json()
                        if not getattr(agent,'service_authenticated',False):
                            agent.service_authenticated=True;print(json.dumps({'serviceAuthenticated':True,'waitingForViewer':True}),flush=True)
                        if pending.get('id') and pending['id']!=seen and time.time()*1000-pending.get('createdAt',0)<60000:
                            phase='answer-create';print(json.dumps({'answerStarted':pending['id']}),flush=True)
                            answer=await asyncio.wait_for(agent.answer(pending['offer'],session_id=pending['id']),20)
                            phase='answer-publish'
                            async with session.post(url+'/api/answer/'+pending['id'],json=answer,proxy=None) as response:
                                if response.status!=200:raise RuntimeError('Could not publish WebRTC answer.')
                            print(json.dumps({'sessionReady':pending['id']}),flush=True)
                            seen=pending['id']
                        await asyncio.sleep(.4)
                    except Exception as error:
                        print(json.dumps({'signalingError':type(error).__name__,'phase':phase,'seconds':round(time.monotonic()-started,2),'message':str(error)}),flush=True)
                        await asyncio.sleep(2)
    finally:await agent.close()

if __name__=='__main__':
    if '--local' not in sys.argv:
        kernel32=ctypes.WinDLL('kernel32',use_last_error=True)
        kernel32.CreateMutexW.argtypes=[ctypes.c_void_p,ctypes.c_bool,ctypes.c_wchar_p];kernel32.CreateMutexW.restype=ctypes.c_void_p
        mutex_name='Local\\CodexDesktopAgent_'+hashlib.sha256(str(ROOT).lower().encode()).hexdigest()[:16]
        ctypes.set_last_error(0);instance_mutex=kernel32.CreateMutexW(None,False,mutex_name)
        if not instance_mutex:raise OSError(ctypes.get_last_error(),'Could not initialize the desktop-agent instance lock.')
        if ctypes.get_last_error()==183:
            print('This desktop agent is already running. Duplicate startup was prevented.',flush=True);sys.exit(0)
    from realtime_clock import run_realtime
    try:run_realtime(main())
    except KeyboardInterrupt:pass
