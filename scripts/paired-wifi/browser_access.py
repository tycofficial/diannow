"""Enroll a browser at the ordinary start page after its owner recognizes it."""
import hashlib
import hmac
import json
import re
import time

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from access_grants import label
from password_access import PasswordAccess

P256_ORDER=int('ffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551',16)
REQUEST=re.compile(r'r-[0-9a-f]{32}\Z')


class BrowserAccess:
    def __init__(self,state,master,host,grants,encode,decode):
        scalar=hmac.digest(master,b'DIANNOW/3/bootstrap','sha256')
        self.private=ec.derive_private_key(int.from_bytes(scalar,'big') % (P256_ORDER-1)+1,ec.SECP256R1())
        self.host,self.grants,self.encode,self.decode=host,grants,encode,decode
        self.pending=state/'browser-requests'
        self.pending.mkdir(exist_ok=True)
        self.password=PasswordAccess(state,grants.protect,host)

    def directory(self):
        pub=self.private.public_key().public_bytes(Encoding.X962,PublicFormat.UncompressedPoint)
        directory={'host':self.host,'publicKey':self.encode(pub)}
        epoch=self.grants.generation()
        if epoch is not None:directory.update(authEpoch=epoch,captchaRequired=True)
        return directory

    def key(self,handle,pub,*,epoch=None):
        point=self.decode(pub)
        if len(point)!=65 or point[0]!=4 or not isinstance(handle,str) or not REQUEST.fullmatch(handle):
            raise ValueError('invalid browser request')
        expected='r-'+hashlib.sha256(point).hexdigest()[:32]
        if not hmac.compare_digest(expected,handle):raise ValueError('wrong browser')
        candidate=ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(),point)
        shared=self.private.exchange(ec.ECDH(),candidate)
        context='DIANNOW/3/open/'+self.host+'/'+pub
        if epoch is not None:context+='/'+epoch
        return hmac.digest(shared,context.encode('ascii'),'sha256')

    def outstanding(self):
        now=time.time();found=[]
        for file in self.pending.glob('r-*'):
            if not REQUEST.fullmatch(file.name):continue
            try:
                item=json.loads(file.read_text(encoding='utf8'))
                if now-item['seen']>600:
                    file.unlink(missing_ok=True)
                else:found.append((file,item))
            except (OSError,ValueError,KeyError):continue
        return found

    def request(self, handle, pub, info, proof=None):
        with self.grants.transaction() as epoch:
            self.password.refresh()
            if epoch is not None and (not self.password.captcha_required or self.password.config.get('authEpoch')!=epoch):
                raise ValueError('password and image verification unavailable')
            key=self.key(handle,pub,epoch=epoch);device=label('d',key)
            try:self.grants.record(device)
            except (FileNotFoundError,ValueError):pass
            else:return {'type':'access','approved':True,'device':device}
            if self.password.config:
                result=self.password.verify(handle,pub,proof)
                if result.get('verified'):
                    self.grants.write(device,{'key':self.encode(key)})
                    (self.pending/handle).unlink(missing_ok=True)
                    return {'type':'access','approved':True,'device':device}
                return {'type':'access','approved':False,**result}
            return self.request_approval(handle,pub,info)

    def request_approval(self,handle,pub,info):
        rows=dict((file.name,item) for file,item in self.outstanding())
        if len(rows)>=32 and handle not in rows:raise ValueError('too many pending browsers')
        now=int(time.time())
        previous=rows.get(handle,{})
        # Store only the public half of the device key and coarse information
        # to help the owner recognize the request. Never authorize from a UA.
        kind=info if info in ('iPhone','iPad','Android','Mac','Windows','其他浏览器') else '其他浏览器'
        if now-previous.get('seen',0)>4:
            record={'public':pub,'device':kind,'first':previous.get('first',now),'seen':now}
            path=self.pending/handle
            temp=path.with_suffix('.tmp')
            temp.write_text(json.dumps(record,ensure_ascii=False),encoding='utf8')
            temp.replace(path)
        return {'type':'access','approved':False}

    def approve(self,handle):
        if not isinstance(handle,str) or not REQUEST.fullmatch(handle):raise ValueError('unknown request')
        with self.grants.transaction() as epoch:
            if epoch is not None:raise ValueError('Use the current password and image verification.')
            rows=dict((file.name,item) for file,item in self.outstanding())
            if handle not in rows:raise ValueError('request expired')
            key=self.key(handle,rows[handle]['public'])
            self.grants.write(label('d',key),{'key':self.encode(key)})
            (self.pending/handle).unlink(missing_ok=True)
