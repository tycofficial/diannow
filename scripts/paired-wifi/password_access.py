"""Device enrollment with a salted SCRAM-SHA-256 password and optional CAPTCHA."""
import base64
from collections import deque
from dataclasses import dataclass
import hashlib
import hmac
import json
from math import ceil
from pathlib import Path
import re
import secrets
import time

from login_captcha import generate


ROUNDS = 600000
VERIFIER_NAME = 'password-verifier.dpapi'
CAPTCHA_SECONDS = 120
MAX_PENDING = 128
MAX_CAPTCHA_PER_MINUTE = 60
AUTH_EPOCH = re.compile(r'[0-9a-f]{32}\Z')
ANSWER = re.compile(r'[A-Za-z]{4}\Z')


def b64(value):
    return base64.urlsafe_b64encode(value).rstrip(b'=').decode('ascii')


def raw(text):
    return base64.b64decode(text + '=' * (-len(text) % 4), altchars=b'-_', validate=True)


def validated(verifier, epoch):
    if not isinstance(verifier, dict) or type(verifier.get('rounds')) is not int or verifier['rounds'] != ROUNDS:
        raise ValueError('Invalid password verifier')
    output = {'rounds': ROUNDS}
    for key, size in (('salt', 24), ('stored', 32)):
        value = verifier.get(key)
        if not isinstance(value, str) or not 1 <= len(value) <= 44 or len(raw(value)) != size:
            raise ValueError('Invalid password verifier')
        output[key] = value
    if epoch is not None:
        if not isinstance(epoch, str) or not AUTH_EPOCH.fullmatch(epoch):
            raise ValueError('Invalid password generation')
        output['authEpoch'] = epoch
    return output


def install(state, verifier, protect, *, captcha=False):
    if not isinstance(verifier, dict) or ('authEpoch' in verifier and verifier['authEpoch'] is None):
        raise ValueError('Invalid password verifier')
    config = validated(verifier, verifier.get('authEpoch'))
    if captcha:
        # Earlier hosts can recognize that a verifier exists but cannot issue
        # a password-only challenge from the CAPTCHA-protected record.
        epoch = config.pop('authEpoch', None)
        config = {'captcha': config}
        if epoch is not None:
            config['authEpoch'] = epoch
    dest = Path(state) / VERIFIER_NAME
    temp = dest.with_suffix('.' + secrets.token_hex(8) + '.tmp')
    try:
        temp.write_bytes(protect(json.dumps(config, separators=(',', ':')).encode(), True))
        temp.replace(dest)
    finally:
        temp.unlink(missing_ok=True)


def decode_config(encoded, protect):
    value = json.loads(protect(encoded, False))
    if not isinstance(value, dict) or ('authEpoch' in value and value['authEpoch'] is None):
        raise ValueError('Invalid password verifier')
    required = 'captcha' in value
    if required and value.keys() - {'captcha', 'authEpoch'}:
        raise ValueError('Invalid CAPTCHA verifier')
    config = validated(value['captcha'] if required else value, value.get('authEpoch'))
    return config, required


def enable_captcha(state, protect):
    """Enable CAPTCHA without accepting, changing, or recovering the password."""
    verifier, required = decode_config((Path(state) / VERIFIER_NAME).read_bytes(), protect)
    if not required:
        install(state, verifier, protect, captcha=True)


@dataclass(frozen=True)
class Challenge:
    nonce: str
    expires: float
    issued: float
    answer: str = ''
    image: str = ''


class PasswordAccess:
    def __init__(self, state, protect, host, clock=time.monotonic):
        self.path = Path(state) / VERIFIER_NAME
        self.protect = protect
        self.clock = clock
        self.host = host
        self.config = self.saved = None
        self.captcha_required = False
        self.pending = {}
        self.failures = deque()
        self.failed_devices = {}
        self.issued = deque()
        self.refresh()

    def refresh(self):
        """Reload an atomically replaced DPAPI verifier and invalidate old challenges."""
        try:
            with self.path.open('rb') as source:
                current = source.read(4097)
        except FileNotFoundError:
            if self.saved is not None:
                raise ValueError('The password verifier was removed')
            return False
        if current == self.saved:
            return False
        if len(current) > 4096:
            raise ValueError('Invalid password verifier')
        config, required = decode_config(current, self.protect)
        if self.config and self.config.get('authEpoch') and not config.get('authEpoch'):
            raise ValueError('The password generation was removed')
        if self.captcha_required and not required:
            raise ValueError('The login CAPTCHA configuration was removed')
        self.config, self.captcha_required, self.saved = config, required, current
        self.pending.clear()
        self.failures.clear()
        self.failed_devices.clear()
        self.issued.clear()
        return True

    def challenge(self, now):
        nonce = b64(secrets.token_bytes(24))
        if not self.captcha_required:
            return Challenge(nonce, now + 180, now)
        while self.issued and self.issued[0] <= now - 60:
            self.issued.popleft()
        if len(self.issued) >= MAX_CAPTCHA_PER_MINUTE:
            return None
        self.issued.append(now)
        answer, image = generate()
        return Challenge(nonce, now + CAPTCHA_SECONDS, now, answer, b64(image))

    def reply(self, challenge, now, error=None):
        value = {'challenge': {'salt': self.config['salt'], 'rounds': self.config['rounds'], 'nonce': challenge.nonce},
                 'incorrect': error == 'invalidCredentials'}
        if challenge.image:
            value['challenge']['captcha'] = {'image': challenge.image, 'expiresIn': max(1, ceil(challenge.expires - now))}
        if error and self.captcha_required:
            value['error'] = error
        return value

    def valid(self, challenge, handle, public, response):
        proof = response.get('proof')
        if not isinstance(proof, str) or len(proof) not in (43, 44):
            return False
        try:
            proof = raw(proof)
        except (ValueError, TypeError):
            return False
        if len(proof) != 32:
            return False
        context = ('DIANNOW/password/2' if challenge.answer else 'DIANNOW/password/1',
                   self.host, handle, public, challenge.nonce)
        correct_answer = True
        if challenge.answer:
            answer = response.get('captchaAnswer')
            answer = answer.strip() if isinstance(answer, str) and len(answer) <= 12 else ''
            answer = answer.upper() if ANSWER.fullmatch(answer) else ''
            correct_answer = hmac.compare_digest(answer or '----', challenge.answer)
            context += (answer,)
        stored = raw(self.config['stored'])
        signature = hmac.digest(stored, '|'.join(context).encode(), 'sha256')
        proof_digest = hashlib.sha256(bytes(a ^ b for a, b in zip(proof, signature))).digest()
        return hmac.compare_digest(proof_digest, stored) & correct_answer

    def verify(self, handle, pub, response=None):
        now = self.clock()
        self.pending = {key: v for key, v in self.pending.items() if v.expires > now}
        self.failed_devices = {key: v for key, v in self.failed_devices.items() if v[-1] > now - 120}
        while self.failures and self.failures[0] <= now - 60:
            self.failures.popleft()
        recent = [v for v in self.failed_devices.get(handle, ()) if v > now - 60]
        if len(recent) >= 6 or len(self.failures) >= 45 or (len(self.pending) >= MAX_PENDING and handle not in self.pending):
            return {'retryAfter': 30}
        prior = self.pending.get(handle)
        error = None
        if isinstance(response, dict):
            if prior and response.get('nonce') == prior.nonce:
                if self.captcha_required and response.get('refresh') is True:
                    if now - prior.issued < 1:
                        return {'retryAfter': 1}
                    del self.pending[handle]
                    prior = None
                else:
                    del self.pending[handle]
                    if self.valid(prior, handle, pub, response):
                        self.failed_devices.pop(handle, None)
                        return {'verified': True}
                    self.failures.append(now)
                    self.failed_devices[handle] = recent + [now]
                    prior, error = None, 'invalidCredentials'
            elif self.captcha_required and response.get('refresh') is not True:
                error = 'expiredChallenge'
        if prior is None:
            prior = self.challenge(now)
            if prior is None:
                return {'retryAfter': 10}
            self.pending[handle] = prior
        return self.reply(prior, now, error)
