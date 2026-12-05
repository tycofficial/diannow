"""Device enrollment with a salted SCRAM-SHA-256 client proof."""
import base64
from collections import deque
import hashlib
import hmac
import json
from pathlib import Path
import secrets
import time

ROUNDS=600000
def b64(raw):return base64.urlsafe_b64encode(raw).rstrip(b'=').decode('ascii')
def raw(text):return base64.b64decode(text+'='*(-len(text)%4),altchars=b'-_',validate=True)

def install(state,verifier,protect):
    if verifier['rounds']!=ROUNDS or len(raw(verifier['salt']))!=24 or len(raw(verifier['stored']))!=32:raise ValueError('Invalid password verifier')
    dest=Path(state)/'password-verifier.dpapi'
    temp=dest.with_suffix('.'+secrets.token_hex(8)+'.tmp')
    try:temp.write_bytes(protect(json.dumps({k:verifier[k] for k in ('rounds','salt','stored')}).encode(),True));temp.replace(dest)
    finally:temp.unlink(missing_ok=True)

class PasswordAccess:
    def __init__(self,state,protect,host):
        path=Path(state)/'password-verifier.dpapi'
        self.config=json.loads(protect(path.read_bytes(),False)) if path.exists() else None
        self.host=host;self.pending={};self.failures=deque();self.failed_devices={}

    def verify(self,handle,pub,response=None):
        now=time.monotonic()
        self.pending={key:v for key,v in self.pending.items() if v[1]>now}
        self.failed_devices={key:v for key,v in self.failed_devices.items() if v[-1]>now-120}
        while self.failures and self.failures[0]<now-60:self.failures.popleft()
        recent=[v for v in self.failed_devices.get(handle,()) if v>now-60]
        if len(recent)>=6 or len(self.failures)>=45 or len(self.pending)>=128 and handle not in self.pending:
            return {'retryAfter':30}
        prior=self.pending.get(handle)
        incorrect=False
        if response is not None and isinstance(response,dict) and prior:
            if response.get('nonce')==prior[0]:
                self.pending.pop(handle,None);incorrect=True
                try:
                    proof=raw(response.get('proof',''))
                    stored=raw(self.config['stored'])
                    message=('DIANNOW/password/1|'+self.host+'|'+handle+'|'+pub+'|'+prior[0]).encode()
                    signature=hmac.digest(stored,message,'sha256')
                    if len(proof)==32 and hmac.compare_digest(hashlib.sha256(bytes(a^b for a,b in zip(proof,signature))).digest(),stored):
                        self.failed_devices.pop(handle,None);return {'verified':True}
                except (ValueError,TypeError):pass
                self.failures.append(now);self.failed_devices[handle]=recent+[now];prior=None
        if not prior:
            prior=(b64(secrets.token_bytes(24)),now+180);self.pending[handle]=prior
        return {'challenge':{'salt':self.config['salt'],'rounds':self.config['rounds'],'nonce':prior[0]},'incorrect':incorrect}
