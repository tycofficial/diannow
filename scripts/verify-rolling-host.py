"""Validate rolling retirement and authenticated discovery without starting a service."""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace

sys.path.insert(0,str(Path(__file__).parent/'paired-wifi'))
from host import AESGCM, MEDIA_BUILD, Service, aad, dec, derive, enc
from shared_microphone import primary_capability, try_lock


def main(state):
    s=Service.__new__(Service)
    s.prime_direct_soon=lambda:None
    s.rolling=True
    s.state=state
    s.tasks=set()
    s.pad=None
    s.agent=None
    s.host='test-primary'
    s.last_used=time.monotonic()-121
    current={'mediaBuild':MEDIA_BUILD,'registered':True,'pid':os.getpid(),'updated':int(time.time())}
    def status(**changes):
        (state/'status.json').write_text(json.dumps({**current,**changes}),encoding='utf8')
    status()
    assert not s.rolling_can_retire()
    with (state/'running.lock').open('a+b') as primary:
        assert try_lock(primary)
        assert not s.rolling_can_retire()
        with primary_capability(state,False):
            for bad in ({'registered':False},{'updated':int(time.time())-30},{'mediaBuild':36},{'pid':0}):
                status(**bad)
                assert not s.rolling_can_retire(),bad
            status()
            assert s.rolling_can_retire()
            s.tasks.add('pending')
            assert not s.rolling_can_retire()
            s.tasks.clear()
            s.pad=SimpleNamespace(sessions={'pad':True})
            assert not s.rolling_can_retire()
            s.pad=None
            s.agent=SimpleNamespace(sessions=[SimpleNamespace(closed=False)])
            assert not s.rolling_can_retire()
            s.agent.sessions[0].closed=True
            assert s.rolling_can_retire()
            master=os.urandom(32)
            s.offer=AESGCM(derive(master,'offer'))
            s.answer=AESGCM(derive(master,'answer'))
            s.seen={}
            s.browsers=SimpleNamespace(key=lambda handle,pub,**kwargs: master)
            s.grants=SimpleNamespace(generation=lambda:None)
            device='dn-ipad-'+'0'*32
            req='mc_'+'0'*32
            iv=os.urandom(12)
            box=s.offer.encrypt(iv,json.dumps({'at':time.time()*1000,'value':{'type':'runtime-query'}}).encode(),aad('OFFER',device,s.host,req))
            packet={'v':1,'iv':enc(iv),'box':enc(box)}
            wire={'type':'OFFER','src':device,'payload':{'connectionId':req,'metadata':packet}}
            packet['key']='r-test'
            assert s.unpack(wire) is None  # Unenrolled browser can only ask to enroll.
            del packet['key']
            request=s.unpack(wire)
            assert request and s.unpack(wire) is None
            sent=[]
            async def send(answer):sent.append(answer)
            asyncio.run(s.respond(SimpleNamespace(closed=False,send_json=send),*request))
            response=sent[0]['payload']['metadata']
            body=json.loads(s.answer.decrypt(dec(response['iv']),dec(response['box']),aad('ANSWER',s.host,device,req)))
            assert body['value']=={'type':'runtime','build':MEDIA_BUILD,'answerCopy':1,'answerInbox':1,'answerAcrossRegistration':1} and not s.rolling_can_retire()
    print('Verified old and dead hosts, fresh matching PID, stale state, pending tasks, pad and desktop survival, authenticated discovery and the post-probe grace period.')


if __name__=='__main__':
    with tempfile.TemporaryDirectory() as folder:
        main(Path(folder))
