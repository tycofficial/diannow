"""Exercise password proof binding, single use, and retry limits with a synthetic credential."""
import hashlib
import hmac
from pathlib import Path
import secrets
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).parent / 'paired-wifi'))
from password_access import PasswordAccess, ROUNDS, b64, install, raw


def make_proof(client, host, handle, public, nonce):
    stored = hashlib.sha256(client).digest()
    message = '|'.join(('DIANNOW/password/1',host,handle,public,nonce)).encode()
    signature = hmac.digest(stored,message,'sha256')
    return {'nonce':nonce,'proof':b64(bytes(a ^ b for a,b in zip(client,signature)))}


with tempfile.TemporaryDirectory() as folder:
    password, salt = secrets.token_bytes(32), secrets.token_bytes(24)
    salted = hashlib.pbkdf2_hmac('sha256',password,salt,ROUNDS)
    client = hmac.digest(salted,b'Client Key','sha256')
    protect = lambda data, encrypt: data
    install(folder,{'rounds':ROUNDS,'salt':b64(salt),'stored':b64(hashlib.sha256(client).digest())},protect)
    service = PasswordAccess(folder,protect,'test-host')
    handle,public='test-browser','public-key'
    nonce = service.verify(handle,public)['challenge']['nonce']
    proof = make_proof(client,'test-host',handle,public,nonce)
    assert not service.verify('other',public,proof).get('verified')
    assert not service.verify(handle,'other-public',proof).get('verified')
    assert not service.verify(handle,public,proof).get('verified')
    nonce=service.verify(handle,public)['challenge']['nonce']
    proof=make_proof(client,'test-host',handle,public,nonce)
    assert service.verify(handle,public,proof)=={'verified':True}
    assert 'challenge' in service.verify(handle,public,proof)
    assert not service.verify(handle,public,{'nonce':'❄','proof':None}).get('verified')
    for _ in range(6):
        candidate=service.verify('wrong',public)['challenge']['nonce']
        assert service.verify('wrong',public,make_proof(secrets.token_bytes(32),'test-host','wrong',public,candidate))['incorrect']
    assert service.verify('wrong',public)['retryAfter']>0
    assert 'challenge' in service.verify('fresh',public)
print('Password proof, key binding, replay, malformed nonce and per-browser rate limiting passed.')
