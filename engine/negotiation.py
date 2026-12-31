"""Protect the offer's ICE candidate lines separately from its public SDP.

The signaling server sees a normal answer, including the host ICE candidates.
The authenticated control handshake checks its digest before granting access.
"""
from __future__ import annotations

import hashlib
import hmac
import re


def digest(sdp):
    return hashlib.sha256(sdp.encode("utf-8")).hexdigest()


def split(sdp):
    lines, candidates = [], []
    section = -1
    for line in sdp.splitlines():
        if line.startswith("m="):
            section += 1
            line = re.sub(r"^(m=\w+ )([1-9]\d*) ",r"\g<1>9 ",line)
        elif line.startswith("c="):
            line = "c=IN IP4 0.0.0.0"
        elif line.startswith("a=rtcp:"):
            line = "a=rtcp:9 IN IP4 0.0.0.0"
        elif line.startswith("a=candidate:"):
            candidates.append([section,line])
            continue
        elif line.startswith(("a=remote-candidates:", "a=end-of-candidates")):
            continue
        lines.append(line)
    public = "\r\n".join(lines)+"\r\n"
    return public,dict(digest=digest(public),candidates=candidates)


def combine(public, private):
    stamp = private["digest"]
    if not isinstance(stamp,str) or not hmac.compare_digest(digest(public),stamp):
        raise ValueError("协商描述不匹配")
    if not public.startswith("v=0\r\n") or "a=fingerprint:" not in public or "a=ice-ufrag:" not in public:
        raise ValueError("缺少直连信息")
    blocks = public.rstrip("\r\n").split("\r\nm=")
    candidates = private["candidates"]
    if len(blocks)!=4 or not isinstance(candidates,list) or len(candidates)>96:
        raise ValueError("直连地址数量异常")
    for index, line in candidates:
        if (type(index) is not int or not 0<=index<3 or not isinstance(line,str)
                or not re.fullmatch(r"a=candidate:[\x20-\x7e]{12,780}",line)):
            raise ValueError("直连地址格式不正确")
        blocks[index+1]+="\r\n"+line
    return "\r\nm=".join(blocks)+"\r\n"
