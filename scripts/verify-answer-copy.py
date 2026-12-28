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
from host import AESGCM, AnswerCopies, Service, MEDIA_BUILD, aad, dec, derive, enc


class Socket:
    def __init__(self):
        self.closed=False
        self.sent=[]
    async def send_json(self,frame):
        self.sent.append(frame)


class Peer:
    connectionState='connecting'


def request(host,src,handle,key,request_id,desc,*,packed=False):
    cipher=AESGCM(derive(key,'offer'))
    iv=os.urandom(12)
    plain=json.dumps({'at':time.time()*1000,'value':desc}).encode()
    if packed:
        import gzip
        plain=b'DZ\x01'+gzip.compress(plain)
    box=cipher.encrypt(iv,plain,aad('OFFER',src,host,request_id))
    return {'type':'OFFER','src':src,'payload':{'connectionId':request_id,
           'metadata':{'v':1,'iv':enc(iv),'box':enc(box),'key':handle}}}, enc(hashlib.sha256(box).digest())


async def verify_lost_offer(s, owner, other, keys, src, other_src):
    ws=Socket()
    route=AnswerCopies(ws)
    other_ws=Socket()
    replacement=AnswerCopies(other_ws)
    assert len(route.epoch)==32 and route.epoch!=replacement.epoch
    original='mc_'+'c'*32
    offer={'type':'epoch-offer','offerReplayEpoch':route.epoch,'sdp':'v=0-test','answerCopy':1,
           'answerInbox':'dn-answer-'+'c'*32}
    def pack(desc, ident=original, handle=owner, source=src):
        return request(s.host,source,handle,keys[handle],ident,desc)
    packet,digest=pack(offer)
    cipher=AESGCM(derive(keys[owner],'answer'))
    def value(frame,ident):
        assert frame['dst']==src and frame['payload']['connectionId']==ident
        assert frame['payload']['sdp'] == {'type':'answer', 'sdp':"v=0\r\no=- 1 1 IN IP4 0.0.0.0\r\ns=DIANNOW\r\nt=0 0\r\nm=application 0 UDP/DTLS/SCTP webrtc-datachannel\r\nc=IN IP4 0.0.0.0\r\na=mid:0\r\na=inactive\r\na=sctp-port:5000\r\n"}
        box=frame['payload']['metadata']
        return json.loads(cipher.decrypt(dec(box['iv']),dec(box['box']),aad('ANSWER',s.host,src,ident)))['value']
    async def dispatch(wire,cache=route,socket=ws):
        unpacked=s.unpack(wire,cache)
        if unpacked:await s.respond(socket,*unpacked,copies=cache)
    s.prime_direct_soon=lambda:None
    discovery='mc_'+'f'*32
    await dispatch(pack({'type':'runtime-query'},discovery)[0])
    response=value(ws.sent.pop(),discovery)
    assert response['offerReplayEpoch']==route.epoch and response['offerGzip']==1
    # Only a verified paired media offer may use bounded gzip.
    import gzip
    import zlib
    from host import unpack_offer_json
    media = dict(offer, sdp='v=0\r\n'+('a=rtpmap:96 VP8/90000\r\n'*450))
    packet_id='mc_'+'8'*32
    compressed,_=request(s.host,src,owner,keys[owner],packet_id,media,packed=True)
    opened=s.unpack(compressed,route)
    assert opened and opened[2]['sdp']==media['sdp'] and opened[2]['type']=='offer'
    assert s.unpack(compressed,route) is None
    def wrap(data):return b'DZ\x01'+gzip.compress(data)
    original_json=json.dumps({'value':media}).encode()
    for packet_data,paired in [(wrap(original_json),False),(wrap(b'x'*131073),True),
            (wrap(original_json)[:-3],True),(wrap(original_json)+b'trailing',True),
            (wrap(b'{"value":{"type":"power-set"}}'),True)]:
        try:unpack_offer_json(packet_data,paired)
        except (ValueError,zlib.error):pass
        else:raise AssertionError('Malformed or out-of-scope compressed data accepted')
    for n,kind in enumerate(('ice-config','pad-config')):
        ident='mc_'+format(n+782,'032x')
        await dispatch(pack({'type':kind,'directOnly':True},ident)[0])
        config=value(ws.sent.pop(),ident)
        assert config['type']=='ice-config' and config['build']==MEDIA_BUILD and config['offerGzip']==1
        assert config['offerReplayEpoch']==route.epoch and config['answerAcrossRegistration']==1
        assert config['answerCopy']==config['answerInbox']==1 and not config['relayAvailable']
    s.stats['mediaBuild']=48
    for granted in (False,True):
        s.browsers=SimpleNamespace(request=lambda *args:{'type':'access','approved':granted})
        await s.respond(ws,src,discovery,{'type':'request-access'},'r-test',cipher,copies=route)
        assert value(ws.sent.pop(),discovery).get('offerReplayEpoch')==(route.epoch if granted else None)
    serial=0
    async def query(handle=owner,source=src,cache=route,socket=ws,**overrides):
        nonlocal serial
        serial+=1
        desc={'type':'answer-copy','original':original,'fingerprint':digest,
              'checkMissing':True,'offerReplayEpoch':route.epoch,**overrides}
        wire,_=pack(desc,'mc_'+format(10000+serial,'032x'),handle,source)
        await dispatch(wire,cache,socket)
    # No SDP packet reached the broker. Missing receipts disclose neither SDP
    # nor a reusable allocation token, and are sent only to the original AAD.
    await query(viaInbox=True)
    await query(checkMissing=False)
    await query(offerReplayEpoch='malformed-epoch')
    assert not ws.sent and not other_ws.sent
    await query(offerReplayEpoch=replacement.epoch)
    await query(cache=replacement,socket=other_ws)
    assert value(ws.sent.pop(),original)=={'type':'offer-epoch-expired','offerReplayEpoch':replacement.epoch,'fingerprint':digest}
    assert value(other_ws.sent.pop(),original)=={'type':'offer-epoch-expired','offerReplayEpoch':route.epoch,'fingerprint':digest}
    assert not route.missing and not replacement.missing
    await query()
    assert value(ws.sent[-1],original)=={'type':'offer-missing','offerReplayEpoch':route.epoch,'fingerprint':digest}
    await query(source=other_src)
    await query(handle=other)
    await query(fingerprint='Q'*43)
    assert len(ws.sent)==1 and len(route.missing)==1
    await query();await query()
    assert len(ws.sent)==2
    for conflicting in (pack(offer,handle=other)[0],pack(offer,source=other_src)[0],pack(offer)[0],
                        pack({**offer,'type':'offer'})[0]):
        assert s.unpack(conflicting,route) is None
    assert s.unpack(packet,None) is None
    # Re-delivery races a delayed original and another missing probe. Admit
    # exactly one before create_answer can yield or expose a live media peer.
    in_media=asyncio.Event();finish=asyncio.Event();allocations=[]
    async def create(req,desc,accessory_device=None):
        assert accessory_device==owner
        assert desc['type']=='offer' and req==original
        allocations.append(req);in_media.set();await finish.wait()
        s.agent.sessions.append(SimpleNamespace(session_id=req,closed=False,pc=Peer()))
        return {'type':'answer','sdp':'v=0-once'}
    s.create_answer=create
    picked=s.unpack(packet,route)
    assert picked and not route.missing and s.unpack(packet,route) is None
    await query()
    assert len(ws.sent)==2
    creating=asyncio.create_task(s.respond(ws,*picked,copies=route))
    await in_media.wait();await query()
    assert value(ws.sent[-1],original)['type']=='answer-preparing'
    assert s.unpack(packet,route) is None and len(allocations)==1
    finish.set();await creating;await query()
    assert value(ws.sent[-1],original)['sdp']=='v=0-once' and len(allocations)==1
    # A new broker registration cannot admit an offer made using the previous
    # epoch, even when the original offer never reached the old registration.
    unseen_id='mc_'+'e'*32
    unseen,unseen_digest=pack(offer,unseen_id)
    assert s.unpack(unseen,None) is None
    await dispatch(unseen,replacement,other_ws)
    assert value(other_ws.sent.pop(),unseen_id)=={'type':'offer-epoch-expired','offerReplayEpoch':route.epoch,'fingerprint':unseen_digest}
    assert len(allocations)==1 and not replacement.missing and s.unpack(unseen,replacement) is None
    late=s.unpack(pack(offer,'mc_'+'6'*32)[0],route);assert late
    route.close()
    await s.respond(ws,*late,copies=route)
    assert len(allocations)==1 and not route.missing
    replacement.close()
    print('First SDP loss: encrypted exact retry created one peer; late originals, different grants, socket changes, stale epochs and competing fingerprints were rejected.')


async def main():
    owner='d-'+'a'*32
    other='d-'+'b'*32
    keys={owner:os.urandom(32),other:os.urandom(32)}
    s=Service.__new__(Service)
    s.grants=SimpleNamespace(generation=lambda:None,record=lambda h,**kwargs:{'key':enc(keys[h])})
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
    async def create(req,desc,accessory_device=None):
        assert accessory_device==owner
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
    # Use an enrolled viewer and real encrypted polls while a single media
    # creation remains pending. Times correspond to the viewer schedule.
    gated=asyncio.Event()
    processing=asyncio.Event()
    late_id='mc_'+'1'*32
    async def late_answer(req,desc,accessory_device=None):
        assert accessory_device==owner
        assert req==late_id
        processing.set()
        await gated.wait()
        s.agent.sessions.append(SimpleNamespace(session_id=req,closed=False,pc=peer))
        return {'type':'answer','sdp':'v=0-late'}
    s.create_answer=late_answer
    cache=AnswerCopies(ws)
    original_packet,late_hash=request(s.host,src,owner,prior,late_id,{'type':'offer','sdp':'v=0-late','answerCopy':1,'answerInbox':inbox})
    live=asyncio.create_task(s.respond(ws,*s.unpack(original_packet),copies=cache))
    await processing.wait()
    cipher=AESGCM(derive(prior,'answer'))
    async def poll(via=False):
        await lookup(cache=cache,orig=late_id,fprint=late_hash,viaInbox=via)
    for when,via,expect in [(1000,False,True),(2350,True,False),(2600,True,False),(4900,False,True),
                            (6550,False,True),(6800,True,False),(7000,False,True),(7100,False,False)]:
        before=len(ws.sent)
        await poll(via)
        assert len(ws.sent)==before+expect,when
        if expect:
            packet=ws.sent[-1];m=packet['payload']['metadata']
            assert packet['dst']==src and packet['payload']['connectionId']==late_id
            plain=cipher.decrypt(dec(m['iv']),dec(m['box']),aad('ANSWER',s.host,src,late_id))
            assert json.loads(plain)['value']['type']=='answer-preparing'
    gated.set();await live
    answer=ws.sent[-1];await poll(True)  # 8.2 s, final answer now available
    assert ws.sent[-1]=={**answer,'dst':inbox}
    assert s.stats['offers']==s.stats['answers']==2
    cache.close()
    # The real failure was a broker close while Windows built the answer.
    # A read from the same encrypted device on the replacement registration
    # must get the original result without allocating another Windows peer.
    old,new=Socket(),Socket()
    cache=AnswerCopies(old)
    gated.clear();processing.clear()
    late_id='mc_'+'2'*32
    original_packet,digest=request(s.host,src,owner,prior,late_id,
        {'type':'offer','sdp':'v=0-late','answerCopy':1,'answerInbox':inbox})
    live=asyncio.create_task(s.respond(old,*s.unpack(original_packet),copies=cache))
    await processing.wait()
    epoch=cache.epoch
    old.closed=True
    cache.detach(old)
    gated.set()
    await live
    assert not old.sent and len(cache.records)==1
    cache.attach(new)
    query,unused=request(s.host,src,owner,prior,'mc_'+'9'*32,
        {'type':'answer-copy','original':late_id,'fingerprint':digest,'checkMissing':True,'offerReplayEpoch':epoch})
    await s.respond(new,*s.unpack(query,copies=cache),copies=cache)
    assert len(new.sent)==1 and new.sent[0]['payload']['connectionId']==late_id
    message=new.sent[0]['payload']['metadata']
    plain=cipher.decrypt(dec(message['iv']),dec(message['box']),aad('ANSWER',s.host,src,late_id))
    assert json.loads(plain)['value']=={'type':'answer','sdp':'v=0-late'}
    assert s.stats['offers']==s.stats['answers']==3
    cache.close()
    print('Recovered a completed encrypted answer after the host re-registered; Windows processed its SDP once.')
    await verify_lost_offer(s,owner,other,keys,src,other_src)
    print('Confirmed four encrypted primary progress receipts per offer, an inbox cannot consume them, and the last inbox poll recovers the exact final answer.')
    print('Verified pending, complete, exact ciphertext, two resend cap, expiry, grant revocation, key rotation, socket and peer isolation, cache cap and original replay protection. One synthetic negotiation per offer.')

if __name__=='__main__':asyncio.run(main())
