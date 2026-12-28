"""One encoded video frame may prepare while the previous frame is sent.

The override belongs to one sender, never to aiortc's global sender class.
No second call to the same encoder starts before the first one has finished.
"""
import asyncio
import time
from aiortc import MediaStreamError
from aiortc.rtcrtpsender import RTCEncodedFrame


class EncodedPipeline:
    # A direct window frame this large (IDR / medium-to-heavy scroll) takes long
    # to send. 8KiB (was 48KiB, which serialized medium scroll frames) overlaps
    # exactly one newer frame's preparation with it; smaller frames stay
    # strictly serial so nothing stale can queue behind them.
    large_frame_bytes=8*1024

    def __init__(self,sender,clock=time.perf_counter,maximum_age=.1,*,direct_zero_queue=False):
        self.last_frame_bytes=0
        self.sender=sender;self.original=sender._next_encoded_frame
        self.clock=clock;self.maximum_age=maximum_age;self.direct_zero_queue=bool(direct_zero_queue)
        self.pending=None;self.closed=False;self.tasks=set();self.invalidated=False
        self.stats={'prepared':0,'returned':0,'agedReturned':0,'staleDiscarded':0,'invalidatedDiscarded':0,'profileDiscarded':0,'keyframeRefreshes':0,'drainedReady':0,'maximumPreparing':0}
        self.preparing=0

    def _observe(self,task):
        self.tasks.discard(task)
        if not task.cancelled():task.exception()

    def _expected_profile(self):
        track=self.sender.track
        if track is None:return None
        window_frames=getattr(track,'window_frames',None)
        if getattr(window_frames,'source',None) is not None:
            getter=getattr(window_frames,'expected_profile',None)
            return getter() if getter is not None else None
        return (getattr(track,'width',None),getattr(track,'height',None),getattr(track,'fps',None),getattr(track,'fixed_profile',False))

    def _profile_changed(self,profile):
        if profile is None:return False
        expected=self._expected_profile()
        return expected is not None and profile!=expected

    def _should_prearm(self):
        track=self.sender.track
        # Stop speculative work during a measured overload. Existing encoded
        # pictures and the normal on-demand sender continue in order.
        if max(getattr(track,'control_priority_until',0),getattr(track,'encode_pressure_until',0))>self.clock():
            return False
        if getattr(track,'wifi_relay_video',False):return True
        if self.direct_zero_queue:return False
        window_frames=getattr(track,'window_frames',None)
        if getattr(window_frames,'source',None) is not None:
            # _arm() never holds more than one pending task, so this bounds
            # the overlap to a single prepared frame.
            return not self.invalidated and self.last_frame_bytes>=self.large_frame_bytes
        return True

    async def _drain_ready(self):
        encoder=getattr(self.sender,'_RTCRtpSender__encoder',None)
        if encoder is None or not getattr(encoder,'has_ready_picture',lambda:False)():
            return None
        if self.invalidated or getattr(self.sender,'_RTCRtpSender__force_keyframe',False):
            return None
        if not getattr(self.sender,'_enabled',True):
            return None
        track=self.sender.track
        if track is None or getattr(track,'readyState','live')!='live':
            return None
        streaming=getattr(track,'streaming',None)
        if streaming is not None and not streaming.is_set():
            return None
        profile=getattr(encoder,'applied_profile',None)
        if self._profile_changed(profile):
            return None
        loop=getattr(self.sender,'_RTCRtpSender__loop',None)
        if getattr(self.sender,'_media_encoder_worker',None) is not None and loop is not None:
            result=await loop.run_in_executor(None,encoder.drain_ready_picture)
        else:
            result=encoder.drain_ready_picture()
        if not result:
            return None
        payloads,timestamp=result
        if not payloads:
            return None
        self.stats['drainedReady']+=1
        return RTCEncodedFrame(payloads,timestamp,None)

    async def _prepare(self,codec):
        self.preparing+=1;self.stats['maximumPreparing']=max(self.stats['maximumPreparing'],self.preparing)
        try:
            frame=await self._drain_ready()
            if frame is None:
                frame=await self.original(codec)
            encoder=getattr(self.sender,'_RTCRtpSender__encoder',None)
            self.stats['prepared']+=int(frame is not None)
            return frame,self.clock(),getattr(encoder,'applied_profile',None)
        finally:self.preparing-=1

    def _arm(self,codec):
        if self.closed:raise MediaStreamError
        if self.pending is None:
            self.pending=asyncio.create_task(self._prepare(codec))
            self.tasks.add(self.pending);self.pending.add_done_callback(self._observe)
        return self.pending

    async def _take(self,codec):
        task=self._arm(codec)
        try:return await task
        finally:
            if self.pending is task:self.pending=None

    def _refresh(self):
        # A discarded encoded P-frame may be referenced by the next P-frame.
        # Force a fresh IDR instead; merely skipping its packets breaks H264.
        encoder=getattr(self.sender,'_RTCRtpSender__encoder',None)
        if hasattr(encoder,'require_keyframe'):encoder.require_keyframe()
        elif hasattr(encoder,'last_keyframe_seconds'):encoder.last_keyframe_seconds=None
        # One IDR request is enough; do not stack another on a pending one.
        if getattr(self.sender,'_RTCRtpSender__force_keyframe',False):return
        self.sender._send_keyframe();self.stats['keyframeRefreshes']+=1

    def invalidate(self):
        """Request fresh pixels/IDR after an explicit playback resume."""
        if not self.closed:self.invalidated=True

    def _discard_obsolete(self,profile):
        changed=self._profile_changed(profile)
        if not changed and not self.invalidated:return False
        self.stats['profileDiscarded' if changed else 'invalidatedDiscarded']+=1
        self.invalidated=False
        self._refresh()
        return True

    async def next_frame(self,codec):
        frame,prepared_at,profile=await self._take(codec)
        if self.closed:raise MediaStreamError
        if frame is not None:
            if self._discard_obsolete(profile):
                # One replacement only: do not build a frame queue or enter
                # an IDR loop while a slow transport is applying backpressure.
                frame,_,profile=await self._take(codec)
                if self.closed:raise MediaStreamError
                # Quality or playback can change again during that encode.
                # Let aiortc retry on its next iteration with a fresh IDR.
                if frame is not None and self._discard_obsolete(profile):
                    frame=None
            elif self.clock()-prepared_at>self.maximum_age:
                # A slow IDR transmission can age its one pending P-frame.
                # Sending that frame preserves the reference chain; dropping
                # it by age would force another IDR and can create an IDR loop.
                # The next raw read already refreshes stale pixels upstream.
                self.stats['agedReturned']+=1
        self.stats['returned']+=int(frame is not None)
        try:self.last_frame_bytes=sum(len(p) for p in frame.payloads) if frame is not None else 0
        except (AttributeError,TypeError):self.last_frame_bytes=0
        if frame is not None and getattr(frame,'payloads',True):
            window_frames=getattr(getattr(self.sender,'track',None),'window_frames',None)
            if getattr(window_frames,'source',None) is not None and hasattr(window_frames,'mark_delivered'):
                window_frames.mark_delivered()
        # On direct low-latency links (including direct single-window streams),
        # skip pre-arming the next encode so zero stale frames queue behind the
        # active frame. Relayed paths still overlap encode with slow TCP send.
        if self._should_prearm():
            self._arm(codec)
        return frame

    def close(self):
        if self.closed:return
        self.closed=True
        if self.pending is not None and not self.pending.done():self.pending.cancel()

    async def wait_closed(self):
        self.close()
        tasks=list(self.tasks)
        if tasks:await asyncio.gather(*tasks,return_exceptions=True)
        # Already-completed tasks need not yield to their done callbacks when
        # awaited. Release payload references here as well as in _observe.
        self.tasks.difference_update(tasks);self.pending=None


def install_encoded_pipeline(sender,*,clock=time.perf_counter,maximum_age=.1,direct_zero_queue=False):
    existing=getattr(sender,'_encoded_pipeline',None)
    if existing is not None:return existing
    pipeline=EncodedPipeline(sender,clock,maximum_age,direct_zero_queue=direct_zero_queue);sender._encoded_pipeline=pipeline
    sender._next_encoded_frame=pipeline.next_frame
    original_stop=sender.stop
    async def stop():
        pipeline.close()
        try:await original_stop()
        finally:await pipeline.wait_closed()
    sender.stop=stop
    track=sender.track
    if track is not None:
        track_stop=track.stop
        def stop_track():
            pipeline.close()
            return track_stop()
        track.stop=stop_track
    return pipeline
