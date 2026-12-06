"""Separate, short-lived camera and speaker grants for authenticated desktop peers."""
import argparse
import asyncio
from collections import deque
import getpass
import hashlib
import hmac
import json
from math import ceil
import os
from pathlib import Path
import secrets
import re
import sys
import tempfile
from time import monotonic
import warnings


PURPOSES = ('camera', 'speaker')
VERIFIER_NAME = 'accessory-verifier.json'
GRANT_SECONDS = 300
ATTEMPT_WINDOW = 60
PEER_ATTEMPTS = 5
HOST_ATTEMPTS = 16
PASSWORD_BYTES = 256
SALT_BYTES = 24
DIGEST_BYTES = 32


def password_bytes(value):
    if not isinstance(value, str) or not 1 <= len(value) <= PASSWORD_BYTES:
        raise ValueError('设备功能密码长度无效。')
    try:
        encoded = value.encode('utf-8')
    except UnicodeError as error:
        raise ValueError('设备功能密码格式无效。') from error
    if len(encoded) > PASSWORD_BYTES:
        raise ValueError('设备功能密码长度无效。')
    return encoded


def derive(password, salt):
    return hashlib.scrypt(password, salt=salt, n=2**15, r=8, p=1,
                          maxmem=64 * 1024**2, dklen=DIGEST_BYTES)


def matches(candidate, verifier):
    salt, digest = verifier
    try:
        return hmac.compare_digest(derive(candidate, salt), digest)
    except (OSError, ValueError, MemoryError):
        return None


def install(state, password):
    encoded = password_bytes(password)
    salt = secrets.token_bytes(SALT_BYTES)
    value = {'version': 1, 'salt': salt.hex(), 'hash': derive(encoded, salt).hex()}
    destination = Path(state) / VERIFIER_NAME
    temporary = None
    try:
        with tempfile.NamedTemporaryFile('wb', prefix='.accessory-', dir=destination.parent, delete=False) as output:
            temporary = Path(output.name)
            output.write((json.dumps(value, separators=(',', ':')) + '\n').encode('ascii'))
            output.flush()
            os.fsync(output.fileno())
        temporary.replace(destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def load_verifier(path):
    try:
        with path.open('rb') as reader:
            record = reader.read(513)
        value = json.loads(record) if len(record) <= 512 else None
        if not isinstance(value, dict) or type(value.get('version')) is not int or value['version'] != 1:
            return None
        salt, digest = bytes.fromhex(value['salt']), bytes.fromhex(value['hash'])
        if len(salt) == SALT_BYTES and len(digest) == DIGEST_BYTES:
            return salt, digest
    except (OSError, TypeError, KeyError, ValueError):
        pass
    return None


def attempt_delay(attempts, limit, now):
    while attempts and attempts[0] <= now - ATTEMPT_WINDOW:
        attempts.popleft()
    return max(1, ceil(attempts[0] + ATTEMPT_WINDOW - now)) if len(attempts) >= limit else 0


class AccessoryPassword:
    def __init__(self, state, clock=monotonic, *, browser_key=None):
        self.verifier = load_verifier(Path(state) / VERIFIER_NAME)
        self.browser_key = hmac.digest(browser_key, b''.join(self.verifier), 'sha256') if browser_key and self.verifier else None
        self.clock = clock
        self.attempts = deque()
        self.worker = None

    @property
    def configured(self):
        return self.verifier is not None

    def new_session(self, device=None):
        return AccessorySession(self, device)

    def browser_grant(self, device, purpose):
        if self.browser_key is None or not isinstance(device,str) or not re.fullmatch(r'd-[0-9a-f]{32}',device):
            return None
        return hmac.digest(self.browser_key, f'{device}:{purpose}'.encode('ascii'), 'sha256').hex()

    async def verify(self, candidate, peer_attempts):
        if self.verifier is None:
            return {'ok': False, 'error': '主机尚未设置设备功能密码。'}
        now = self.clock()
        delay = max(attempt_delay(peer_attempts, PEER_ATTEMPTS, now),
                    attempt_delay(self.attempts, HOST_ATTEMPTS, now))
        if delay:
            return {'ok': False, 'error': '尝试次数过多，请稍后再试。', 'retryAfter': delay}
        if self.worker is not None and not self.worker.done():
            return {'ok': False, 'error': '主机正在验证密码，请稍后再试。', 'retryAfter': 1}
        peer_attempts.append(now)
        self.attempts.append(now)
        self.worker = asyncio.create_task(asyncio.to_thread(matches, candidate, self.verifier))
        verified = await asyncio.shield(self.worker)
        if verified is None:
            return {'ok': False, 'error': '主机暂时无法验证设备功能密码。'}
        if verified:
            return {'ok': True}
        return {'ok': False, 'error': '设备功能密码不正确。'}


class AccessorySession:
    def __init__(self, access, device=None):
        self.access = access
        self.device = device
        self.grants = {}
        self.attempts = deque()
        self.closed = False

    def remaining(self, purpose):
        if self.closed or purpose not in PURPOSES:
            return 0
        expiry = self.grants.get(purpose)
        return max(0, ceil(expiry - self.access.clock())) if expiry is not None else 0

    def allows(self, purpose):
        return self.remaining(purpose) > 0

    async def unlock(self, purpose, password=None, browser_grant=None):
        if self.closed or purpose not in PURPOSES:
            return {'ok': False, 'error': '无效的设备功能请求。'}
        saved = self.access.browser_grant(self.device, purpose)
        remaining = self.remaining(purpose)
        if remaining:
            result = {'ok': True, 'expiresIn': remaining}
        elif browser_grant is not None:
            if (saved is None or not isinstance(browser_grant,str) or
                    not re.fullmatch(r'[0-9a-f]{64}',browser_grant) or not hmac.compare_digest(saved,browser_grant)):
                return {'ok': False, 'discardGrant': True}
            result = {'ok': True}
        else:
            try:
                encoded = password_bytes(password)
            except ValueError as error:
                return {'ok': False, 'error': str(error)}
            result = await self.access.verify(encoded, self.attempts)
        if self.closed:
            return {'ok': False, 'error': '此设备已离开当前连接。'}
        if result['ok']:
            if not remaining:
                self.grants[purpose] = self.access.clock() + GRANT_SECONDS
                result['expiresIn'] = GRANT_SECONDS
            if saved:
                result['browserGrant'] = saved
        return result

    def close(self):
        self.closed = True
        self.grants.clear()
        self.attempts.clear()


def read_password():
    if sys.stdin.isatty():
        with warnings.catch_warnings():
            warnings.simplefilter('error', getpass.GetPassWarning)
            return getpass.getpass('设备功能密码：')
    line = sys.stdin.buffer.readline(PASSWORD_BYTES + 3)
    return line.removesuffix(b'\n').removesuffix(b'\r').decode('utf-8')


def main():
    cli = argparse.ArgumentParser(description='Set the separate DIANNOW camera and speaker password.')
    cli.add_argument('--state', type=Path, required=True, help='Private host state directory')
    cli.add_argument('--set-stdin', action='store_true', required=True, help='Read the password privately from stdin')
    option = cli.parse_args()
    try:
        install(option.state, read_password())
    except (ValueError, RuntimeError, OSError, EOFError, KeyboardInterrupt, MemoryError, getpass.GetPassWarning):
        cli.exit(1, 'Could not save the accessory password.\n')
    print('Accessory password saved.')


if __name__ == '__main__':
    main()
