"""Pair media clocks using only relative source times and RTP timestamps.

A sender calls recv again after sending its previous frame. An unavailable
timestamp disables this feedback, never the stream. No payload is retained.
"""
from collections import deque
import time


class Marks:
    def __init__(self, spacing=.0, capacity=1):
        self.sender = None
        self.spacing = spacing
        self.samples = deque(maxlen=capacity)
        self.next = None
        self.last_rtp = None

    def reset(self):
        self.samples.clear()
        self.next = None
        self.last_rtp = None

    def sent(self):
        # aiortc 1.15 updates this RTCP sender-report field after RTP send.
        # Never patch packet timestamps or alter the transport.
        captured,self.next = self.next,None
        if captured is None or self.sender is None:
            return
        stamp = getattr(self.sender,"_RTCRtpSender__rtp_timestamp",None)
        if type(stamp) is not int or not 0<=stamp<=0xffffffff or stamp==self.last_rtp:
            return
        self.last_rtp = stamp
        if self.samples and captured-self.samples[-1][1]<self.spacing:
            return
        self.samples.append((stamp,captured))

    def relative_to(self, sound, now=None):
        if not self.samples or not sound.samples:
            return None
        now = time.perf_counter() if now is None else now
        audio,at = sound.samples[-1]
        if not 0<=now-at<1.:
            return None
        video = [[stamp,round((created-at)*1000,1)] for stamp,created in self.samples
                 if 0<=now-created<3.4]
        if video:
            return dict(audio=audio,video=video)
