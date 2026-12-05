"""Recover the exact authenticated answer with no second media creation or input."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import sys
import time
from types import SimpleNamespace

sys.path.insert(0,str(Path(__file__).parent/'paired-wifi'))
from host import AESGCM, AnswerCopies, Service, aad, derive, enc


class Socket:
    def __init__(self):
        self.closed=False
        self.sent=[]
    async def send_json(self,frame):
        self.sent.append(frame)


class Peer:
    connectionState='connecting'


def request(host,src,handle,key,request_id,desc):
    cipher=AESGCM(derive(key,'offer'))
    iv=os.urandom(12)
    plain=json.dumps({'at':time.time()*1000,'value':desc}).encode()
    box=cipher.encrypt(iv,plain,aad('OFFER',src,host,request_id))
    return {'type':'OFFER','src':src,'payload':{'connectionId':request_id,
           'metadata':{'v':1,'iv':enc(iv),'box':enc(box),'key':handle}}}, enc(hashlib.sha256(box).digest())


async def main():
    owner='d-'+'a'*32
    other='d-'+'b'*32
    keys={owner:os.urandom(32),other:os.urandom(32)}
    s=Service.__new__(Service)
    s.grants=SimpleNamespace(record=lambda h:{'key':enc(keys[h])})
    s.seen={};s.stats={'offers':0,'answers':0,'nativeErrors':0}
    s.offer=s.answer=None
    s.status=lambda **vals:s.stats.update(vals)
    s.host='dn24-'+'f'*32
    s.pad=None;s.agent=SimpleNamespace(sessions=[])
    src='dn-ipad-'+'0'*32
    other_src='dn-ipad-'+'1'*32
    ws,other_ws=Socket(),Socket()
    copies=AnswerCopies(ws)
    original='mc_'+'0'*32
    now_processing=asyncio.Event()
    complete=asyncio.Event()
    peer=Peer()
    async def create(req,desc):
        assert req==original and 'sdp' in desc
        now_processing.set()
        await complete.wait()
        s.agent.sessions.append(SimpleNamespace(session_id=req,closed=False,pc=peer))
        return {'type':'answer','sdp':'v=0-test'}
    s.create_answer=create
    wire,fingerprint=request(s.host,src,owner,keys[owner],original,
                       {'type':'offer','sdp':'v=0-test','answerCopy':1,'_copyUntil':1e100})
    task=asyncio.create_task(s.respond(ws,*s.unpack(wire),copies=copies))
    await now_processing.wait()
    serial=1
    async def lookup(socket=ws,handle=owner,source=src,fprint=fingerprint,cache=copies,query_id=None,orig=original,**extra):
        nonlocal serial
        serial+=1
        rid=query_id or 'mc_'+format(serial,'032x')
        query,_=request(s.host,source,handle,keys[handle],rid,{'type':'answer-copy','original':orig,'fingerprint':fprint,**extra})
        unpacked=s.unpack(query)
        if unpacked:await s.respond(socket,*unpacked,copies=cache)
        return query
    await lookup()
    assert not ws.sent and s.unpack(wire) is None
    complete.set();await task
    assert len(ws.sent)==1 and s.stats['offers']==s.stats['answers']==1
    original_frame=ws.sent[0]
    # A new broker connection, browser source, credential, request or content cannot retrieve it.
    await lookup(other_ws)
    await lookup(socket=other_ws,cache=AnswerCopies(other_ws))
    await lookup(handle=other)
    await lookup(source=other_src)
    await lookup(fprint='Q'*43)
    await lookup(orig='mc_'+'3'*32)
    prior=keys[owner];keys[owner]=os.urandom(32)
    await lookup()
    keys[owner]=prior
    revoked,_=request(s.host,src,owner,prior,'mc_'+'8'*32,{'type':'answer-copy','original':original,'fingerprint':fingerprint})
    del keys[owner]
    try:s.unpack(revoked)
    except KeyError:pass
    else:raise AssertionError('Revoked device was accepted')
    keys[owner]=prior
    assert len(ws.sent)==1 and not other_ws.sent and s.stats['offers']==1
    message=await lookup()
    assert ws.sent==[original_frame,original_frame] and s.unpack(message) is None and s.unpack(wire) is None
    await lookup();await lookup()
    assert ws.sent==[original_frame]*3 and not copies.records
    assert s.stats['offers']==s.stats['answers']==1

    key=(src,owner,hashlib.sha256(prior).digest(),original,fingerprint)
    copies.save(ws,key,time.monotonic()+.04,original_frame,peer)
    await asyncio.sleep(.065)
    await lookup()
    assert len(ws.sent)==3 and not copies.records
    copies.save(ws,key,time.monotonic()+10,original_frame,peer)
    s.agent.sessions[0].closed=True
    await lookup()
    assert len(ws.sent)==3 and not copies.records
    s.agent.sessions[0].closed=False
    for i in range(AnswerCopies.capacity+4):
        copies.save(ws,(*key,i),time.monotonic()+10,original_frame,peer)
    assert len(copies.records)==AnswerCopies.capacity and (*key,0) not in copies.records
    copies.save(ws,key,time.monotonic()+10,original_frame,peer)
    copies.close()
    await lookup()
    assert not copies.records and len(ws.sent)==3 and s.unpack(wire) is None
    assert s.stats['offers']==s.stats['answers']==1
    inbox='dn-answer-'+'5'*32
    next_cache=AnswerCopies(ws)
    next_cache.save(ws,key,time.monotonic()+10,original_frame,peer,inbox)
    await lookup(cache=next_cache,source=inbox,viaInbox=True)
    await lookup(cache=next_cache,source=other_src,viaInbox=True)
    await lookup(cache=next_cache,handle=other,viaInbox=True)
    await lookup(cache=next_cache,fprint='A'*43,viaInbox=True)
    assert len(ws.sent)==3
    await lookup(cache=next_cache,viaInbox=True,answerInbox='dn-answer-'+'8'*32)
    assert ws.sent[-1]=={**original_frame,'dst':inbox}
    await lookup(cache=next_cache,viaInbox=True)
    assert len(ws.sent)==4
    next_cache.save(ws,key,time.monotonic()+.03,original_frame,peer,inbox)
    await asyncio.sleep(.06)
    await lookup(cache=next_cache,viaInbox=True)
    next_cache.close()
    assert len(ws.sent)==4 and s.stats['offers']==1
    print('Verified pending, complete, exact ciphertext, two resend cap, expiry, grant revocation, key rotation, socket and peer isolation, cache cap and original replay protection. One synthetic negotiation.')

if __name__=='__main__':asyncio.run(main())
