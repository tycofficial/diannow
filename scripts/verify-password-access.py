"""Exercise password proof binding, single use, and retry limits with a synthetic credential."""
import hashlib
import hmac
import json
from pathlib import Path
import secrets
import struct
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent / 'paired-wifi'))
import password_access
from password_access import CAPTCHA_SECONDS, PasswordAccess, ROUNDS, b64, enable_captcha, install, raw


def make_proof(client, host, handle, public, nonce, answer=None):
    stored = hashlib.sha256(client).digest()
    context = ('DIANNOW/password/1' if answer is None else 'DIANNOW/password/2',host,handle,public,nonce)
    if answer is not None:
        context += (answer.upper(),)
    message = '|'.join(context).encode()
    signature = hmac.digest(stored,message,'sha256')
    result = {'nonce':nonce,'proof':b64(bytes(a ^ b for a,b in zip(client,signature)))}
    if answer is not None:
        result['captchaAnswer'] = answer
    return result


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

    verifier = {'rounds':ROUNDS,'salt':b64(salt),'stored':b64(hashlib.sha256(client).digest())}
    clock = [500]
    service = PasswordAccess(folder,protect,'test-host',clock=lambda:clock[0])
    legacy = service.verify(handle,public)['challenge']
    assert 'captcha' not in legacy
    enable_captcha(folder, protect)
    marker = Path(folder) / password_access.VERIFIER_NAME
    assert set(json.loads(marker.read_text())) == {'captcha'}
    assert service.refresh() and service.captcha_required and not service.refresh()
    assert not service.pending
    captcha = service.verify(handle,public)['challenge']
    image = raw(captcha['captcha']['image'])
    assert image[:8] == b'\x89PNG\r\n\x1a\n' and len(image) < 12000
    assert struct.unpack('!II', image[16:24]) == (184,66)
    cursor, chunks = 8, set()
    while cursor<len(image):
        size, tag = struct.unpack('!I4s', image[cursor:cursor+8])
        chunks.add(tag);cursor+=size+12
    assert chunks == {b'IHDR',b'IDAT',b'IEND'}
    assert set(captcha['captcha']) == {'image','expiresIn'}
    assert captcha['captcha']['expiresIn'] == CAPTCHA_SECONDS
    assert captcha['nonce'] != legacy['nonce']
    assert service.verify(handle,public,{'nonce':captcha['nonce'],'refresh':True}) == {'retryAfter':1}
    clock[0] += 2
    refreshed = service.verify(handle,public,{'nonce':captcha['nonce'],'refresh':True})['challenge']
    assert refreshed['nonce'] != captcha['nonce']
    assert refreshed['captcha']['image'] != captcha['captcha']['image']
    assert service.verify(handle,public,{'nonce':captcha['nonce'],'refresh':True})['challenge'] == refreshed
    wrong_version = make_proof(client,'test-host',handle,public,refreshed['nonce'])
    wrong_version['captchaAnswer']=service.pending[handle].answer
    denied = service.verify(handle,public,wrong_version)
    assert denied['incorrect'] and denied['error'] == 'invalidCredentials'
    candidate = denied['challenge']
    answer = service.pending[handle].answer
    wrong = ('A' if answer[0]!='A' else 'B')+answer[1:]
    denied = service.verify(handle,public,make_proof(client,'test-host',handle,public,candidate['nonce'],wrong))
    assert denied['incorrect'] and denied['challenge']['nonce'] != candidate['nonce']
    expired = denied['challenge']['nonce']
    proof = make_proof(client,'test-host',handle,public,expired,service.pending[handle].answer)
    clock[0] += CAPTCHA_SECONDS
    stale = service.verify(handle,public,proof)
    assert stale['error']=='expiredChallenge' and stale['challenge']['nonce']!=expired
    current = stale['challenge']['nonce']
    lower = service.pending[handle].answer.lower()
    proof = make_proof(client,'test-host',handle,public,current,lower)
    assert service.verify(handle,public,proof) == {'verified':True}
    again = service.verify(handle,public,proof)
    assert again['error']=='expiredChallenge' and again['challenge']['nonce']!=current

    for invalid_epoch in (None, 'A'*32, '00'):
        try:
            install(folder,{**verifier,'authEpoch':invalid_epoch},protect,captcha=True)
        except ValueError:
            pass
        else:
            raise AssertionError('Invalid authEpoch was written')
    epoch = secrets.token_hex(16)
    install(folder,{**verifier,'authEpoch':epoch},protect,captcha=True)
    assert json.loads(marker.read_text())['authEpoch'] == epoch
    assert service.refresh() and service.config['authEpoch'] == epoch and not service.pending
    with patch.object(password_access,'MAX_CAPTCHA_PER_MINUTE',2), \
         patch.object(password_access,'generate',return_value=('ABCD',b'png')):
        assert 'challenge' in service.verify('1',public)
        assert 'challenge' in service.verify('2',public)
        assert service.verify('3',public)['retryAfter']>0
        assert 'challenge' in service.verify('1',public)
    install(folder,verifier,protect)
    try:
        service.refresh()
    except ValueError:
        pass
    else:
        raise AssertionError('A running verifier accepted a downgrade')
print('Verified legacy SCRAM, CAPTCHA raster, case folding, proof binding, single use, expiry, refresh and verifier rotation.')
