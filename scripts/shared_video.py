"""Fan out fixed-profile H.264 access units before per-peer RTP transport."""
from collections import deque
from threading import Lock
from weakref import WeakValueDictionary
from aiortc.rtcrtpsender import RTCEncodedFrame

MINIMUM_SHARED_IDR_INTERVAL = .5


class SharedVideoProfiles:
    def __init__(self):
        self.lock = Lock()
        self.profiles = WeakValueDictionary()

    def join(self, profile, encoder_type):
        with self.lock:
            stream = self.profiles.get(profile)
            if stream is None:
                stream = ProfileStream(profile[2], encoder_type())
                self.profiles[profile] = stream
            return stream


class ProfileStream:
    def __init__(self, fps, encoder):
        self.encoder = encoder
        self.lock = Lock()
        self.producer = Lock()
        self.frames = deque(maxlen=max(8, min(32, round(fps * .25))))
        self.serial = 0
        self.requests = 0
        self.reused = 0
        self.start = None
        self.last_capture = float('-inf')
        self.want_idr = True
        self.last_idr = float('-inf')
        self.last_idr_serial = 0

    def recently_delivered_idr(self, serial, captured):
        with self.lock:
            return (self.last_idr_serial > 0 and serial >= self.last_idr_serial
                    and captured-self.last_idr < MINIMUM_SHARED_IDR_INTERVAL)

    def cached(self, last, want_idr=False, *, reused=True):
        """Caller holds the profile lock. Never send a P frame across a gap."""
        for sequence,payloads,keyframe,captured in self.frames:
            if sequence <= last:
                continue
            if keyframe or (not want_idr and last and sequence == last + 1):
                self.reused += int(reused)
                return sequence,payloads,captured
        return None

    def read(self, last, frame, captured, request_idr, encode):
        # A follower can read published packets even while the producer is
        # in the hardware codec (roughly one whole display interval).
        with self.lock:
            ready = self.cached(last, request_idr)
            if ready:
                return ready
        with self.producer:
            with self.lock:
                request_idr = request_idr or not last or bool(self.frames and last < self.frames[0][0] - 1)
                ready = self.cached(last, request_idr)
                if ready:
                    return ready
            if self.start is None:
                self.start = captured
            self.want_idr |= request_idr
            if captured <= self.last_capture:
                return last, (), captured
            self.last_capture = captured
            self.requests += 1
            # Each DesktopTrack starts its timestamp at a different instant.
            # The common codec needs one monotonic timeline across submitters.
            pts = frame.pts
            frame.pts = round((captured - self.start) / float(frame.time_base))
            try:
                payloads, stamp = encode(self.encoder, frame, self.want_idr and captured-self.last_idr>=MINIMUM_SHARED_IDR_INTERVAL)
            finally:
                frame.pts = pts
            if not payloads:
                return last, (), captured
            with self.lock:
                while True:
                    # Each returned AVPacket is an access unit with the PTS
                    # of the input which actually produced it, even if AMF
                    # returned multiple pictures on a later submission.
                    picture_time=self.start+stamp/90000
                    keyframe=self.encoder.last_encoded_idr
                    if keyframe:
                        self.want_idr=False
                        self.last_idr=picture_time
                        self.last_idr_serial=self.serial+1
                    self.serial+=1
                    self.frames.append((self.serial,tuple(payloads),keyframe,picture_time))
                    if not getattr(self.encoder,'ready_pictures',None):break
                    payloads,stamp=self.encoder.take_picture()
                return self.cached(last,request_idr,reused=False) or (last,(),captured)


def install_shared_catchup(sender):
    """Consume available encoded frames without waiting for another DXGI tick."""
    next_frame=sender._next_encoded_frame
    async def read(codec):
        track=sender.track
        enc=getattr(sender,'_RTCRtpSender__encoder',None)
        group=getattr(enc,'shared_stream',None)
        if (group is None and getattr(enc,'ready_pictures',None) and sender._enabled
                and not sender._RTCRtpSender__force_keyframe and enc.single_refresh_from is None
                and track is not None and track.streaming.is_set()
                and enc.applied_profile==(track.width,track.height,track.fps,track.fixed_profile)):
            payloads,stamp=enc.take_picture()
            return RTCEncodedFrame(payloads,stamp,None)
        if (group is not None and sender._enabled and track is not None and track.streaming.is_set()
                and track.fixed_profile and enc.shared_key[:4]==(track.width,track.height,track.fps,bool(getattr(track,'wifi_relay_video',False)))
                and not enc.wait_shared_idr and not sender._RTCRtpSender__force_keyframe
                and group.lock.acquire(blocking=False)):
            try:
                item=group.cached(enc.shared_serial)
            finally:
                group.lock.release()
            if item:
                payloads,stamp=enc.shared_delivery(item)
                track.sent+=1
                track.frame_samples.append((track.frame_source.clock(),track.sent))
                return RTCEncodedFrame(payloads,stamp,None)
        return await next_frame(codec)
    sender._next_encoded_frame=read
