"""Maintain decoder entry points for Annex B AVC carried inside RTP."""
from __future__ import annotations

START = b"\0\0\0\1"
PREFIX = START[1:]


def kinds(buf):
    word = buf.find(PREFIX)
    while 0<=word<len(buf)-3:
        pos = word+3
        number = buf[pos]&31
        following = buf.find(PREFIX,pos+1)
        end = len(buf) if following<0 else following
        yield number,pos,end
        word = following


class RandomAccess:
    """Some AMF drivers send SPS/PPS only for the initial IDR.

    Only cache the actual configuration from this encoder instance. An IDR
    sent to satisfy a PLI must work with a newly initialized browser decoder.
    """
    def __init__(self):
        self.sps = self.pps = b""
        self.repeated = 0

    def normalize(self, data):
        got_sps = got_pps = False
        for code,at,stop in kinds(data):
            if code==1:
                break
            if code==7:
                value = data[at:stop].rstrip(b"\0")
                if self.sps!=value:
                    self.pps = b""
                self.sps = value
                got_sps = True
            elif code==8:
                self.pps = data[at:stop].rstrip(b"\0")
                got_pps = True
            elif code==5:
                if (got_sps and got_pps) or not self.pps or not self.sps:
                    return data
                self.repeated += 1
                # Keep AUD before parameter sets and leave the encoded slice bytes untouched.
                packets = []
                for typ,start,end in kinds(data):
                    if typ==5 and not got_pps:
                        if not got_sps:
                            packets.append(self.sps)
                            got_sps = True
                        packets.append(self.pps)
                        got_pps = True
                    elif typ==8 and not got_sps:
                        packets.append(self.sps)
                        got_sps = True
                    packets.append(data[start:end].rstrip(b"\0"))
                return START+START.join(packets)
        return data
