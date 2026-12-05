"""Bound microphone backlog before and after the aiortc audio decoder.

Pinned aiortc 1.15 otherwise retains every encoded packet and decoded frame.
The sink's playback cap cannot bound either upstream queue. These per-receiver
adapters preserve the original decoder worker and never block RTP reception.
"""
import asyncio
import queue
from aiortc.jitterbuffer import JitterFrame


class MicrophoneJitterBuffer:
    """Each negotiated Opus or G.711 RTP payload is one decodable audio packet.

    Keep one packet of reorder allowance. Once a gap spans two sequence
    numbers, release the next available payload and keep its RTP timestamp.
    """
    def __init__(self):
        self.ssrc=None
        self.next=None
        self.packets={}

    def add(self,packet):
        seq=packet.sequence_number
        if self.next is None or packet.ssrc!=self.ssrc:
            self.next,self.ssrc=seq,packet.ssrc
            self.packets.clear()
        distance=(seq-self.next)&65535
        if distance>=32768 or seq in self.packets:
            return False,None
        if distance>128:
            self.packets.clear()
            self.next=seq
        self.packets[seq]=packet
        order=sorted(self.packets,key=lambda n:(n-self.next)&65535)
        ahead=(order[-1]-self.next)&65535
        if not ahead or (self.next not in self.packets and ahead<2):
            return False,None
        chosen=order[0]
        ready=self.packets.pop(chosen)
        self.next=(chosen+1)&65535
        return False,JitterFrame(data=ready._data,timestamp=ready.timestamp)


class LatestDecoderPackets(queue.Queue):
    def __init__(self, maximum=3):
        super().__init__(maximum)
        self.dropped = 0
        self.maximum_observed = 0
        self.ended = False

    def put(self, item, block=True, timeout=None):
        # A full queue must never stall the event loop waiting for libopus.
        # Preserve the terminal sentinel even if packets arrive during stop.
        with self.not_full:
            if self.ended:
                return
            while self._qsize() and (item is None or self._qsize() >= self.maxsize):
                old = self._get()
                self.unfinished_tasks -= 1
                self.dropped += int(old is not None)
            self.ended = item is None
            self._put(item)
            self.unfinished_tasks += 1
            self.maximum_observed = max(self.maximum_observed, self._qsize())
            self.not_empty.notify()


class LatestDecodedFrames(asyncio.Queue):
    def __init__(self, maximum=3):
        super().__init__(maximum)
        self.dropped = 0
        self.maximum_observed = 0
        self.ended = False

    async def put(self, item):
        self.put_nowait(item)

    def put_nowait(self, item):
        if self.ended:
            return
        while not self.empty() and (item is None or self.full()):
            old = self.get_nowait()
            self.task_done()
            self.dropped += int(old is not None)
        self.ended = item is None
        super().put_nowait(item)
        self.maximum_observed = max(self.maximum_observed, self.qsize())


class AudioReceiveBuffers:
    def __init__(self):
        self.encoded = LatestDecoderPackets(3)
        self.decoded = LatestDecodedFrames(3)

    @property
    def stats(self):
        return {
            'encodedQueued': self.encoded.qsize(),
            'encodedDropped': self.encoded.dropped,
            'encodedMaximum': self.encoded.maximum_observed,
            'decodedQueued': self.decoded.qsize(),
            'decodedDropped': self.decoded.dropped,
            'decodedMaximum': self.decoded.maximum_observed,
        }


def install_audio_receive_buffers(receiver):
    """Call after the remote track exists and before receive/consume starts."""
    installed = getattr(receiver, '_audio_receive_buffers', None)
    if installed is not None:
        return installed
    track = receiver.track
    if track is None or track.kind != 'audio':
        return None
    if getattr(receiver, '_RTCRtpReceiver__decoder_thread', None) is not None:
        raise RuntimeError('Audio receive buffers must be installed before decoding')
    original = getattr(receiver, '_RTCRtpReceiver__decoder_queue', None)
    output = getattr(track, '_queue', None)
    if original is None or output is None:
        return None
    if not original.empty() or not output.empty() or output._getters:
        raise RuntimeError('Audio receive buffers must be installed before consuming')
    # At 20 ms Opus, upstream's four-frame prefetch costs 80 ms. Keep one
    # frame for reordering and limit how long a gap can block later audio.
    receiver._RTCRtpReceiver__jitter_buffer = MicrophoneJitterBuffer()
    installed = AudioReceiveBuffers()
    receiver._RTCRtpReceiver__decoder_queue = installed.encoded
    track._queue = installed.decoded
    receiver._audio_receive_buffers = installed
    return installed
