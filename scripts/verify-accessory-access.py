"""Exercise accessory password installation and grants without using real host credentials."""
import asyncio
import json
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent / 'paired-wifi'))

import accessory_access as access


class Clock:
    def __init__(self):
        self.now = 100

    def __call__(self):
        return self.now


async def verify_grants(state, secret):
    clock = Clock()
    host = access.AccessoryPassword(state, clock)
    camera = host.new_session()
    another = host.new_session()
    assert host.configured and not camera.allows('camera')
    assert (await camera.unlock('camera', 'synthetic incorrect value'))['ok'] is False
    assert (await camera.unlock('camera', secret)) == {'ok': True, 'expiresIn': access.GRANT_SECONDS}
    assert camera.allows('camera') and not camera.allows('speaker') and not another.allows('camera')
    assert not (await camera.unlock('view', secret))['ok']
    assert not (await camera.unlock('speaker', '⚠' * access.PASSWORD_BYTES))['ok']
    clock.now += 100
    with patch.object(access, 'matches', side_effect=AssertionError('already verified peer invoked the KDF')):
        assert (await camera.unlock('camera', secret))['expiresIn'] == access.GRANT_SECONDS - 100
    assert (await camera.unlock('speaker', secret))['ok']
    clock.now += access.GRANT_SECONDS - 100
    assert not camera.allows('camera') and camera.allows('speaker')
    camera.close()
    assert not camera.allows('speaker')
    assert not (await camera.unlock('camera', secret))['ok']
    assert not host.new_session().allows('speaker')


async def verify_remembered_browser(state, secret):
    key=secrets.token_bytes(32)
    first='d-'+'a'*32
    second='d-'+'b'*32
    clock=Clock()
    access1=access.AccessoryPassword(state,clock,browser_key=key)
    reply=await access1.new_session(first).unlock('camera',secret)
    assert reply['ok'] and len(reply['browserGrant'])==64 and reply['browserGrant']!=secret
    saved=reply['browserGrant']
    clock.now+=access.GRANT_SECONDS*2
    restarted=access.AccessoryPassword(state,clock,browser_key=key)
    with patch.object(access,'matches',side_effect=AssertionError('remembered authorization invoked the password KDF')):
        assert (await restarted.new_session(first).unlock('camera',browser_grant=saved))['ok']
        assert (await restarted.new_session(second).unlock('camera',browser_grant=saved))['discardGrant']
        assert (await restarted.new_session(first).unlock('speaker',browser_grant=saved))['discardGrant']
        assert (await restarted.new_session().unlock('camera',browser_grant=saved))['discardGrant']
    access.install(state,secret)
    rotated=access.AccessoryPassword(state,clock,browser_key=key)
    assert (await rotated.new_session(first).unlock('camera',browser_grant=saved))['discardGrant']


async def verify_throttle(state, secret):
    clock = Clock()
    host = access.AccessoryPassword(state, clock)
    first = host.new_session()
    with patch.object(access, 'matches', return_value=False) as check:
        for _ in range(access.PEER_ATTEMPTS):
            assert not (await first.unlock('camera', secret))['ok']
        assert (await first.unlock('speaker', secret))['retryAfter'] == access.ATTEMPT_WINDOW
        # New peers cannot bypass the aggregate attempt bound.
        for _ in range(access.HOST_ATTEMPTS - access.PEER_ATTEMPTS):
            assert not (await host.new_session().unlock('speaker', secret))['ok']
        assert (await host.new_session().unlock('camera', secret))['retryAfter'] == access.ATTEMPT_WINDOW
        assert check.call_count == access.HOST_ATTEMPTS
        clock.now += access.ATTEMPT_WINDOW
        assert 'retryAfter' not in await first.unlock('speaker', secret)
        assert check.call_count == access.HOST_ATTEMPTS + 1


async def verify_disconnect(state, secret):
    host = access.AccessoryPassword(state)
    first, second = host.new_session(), host.new_session()
    started, release = threading.Event(), threading.Event()

    def verify(*args):
        started.set()
        assert release.wait(3)
        return True

    with patch.object(access, 'matches', verify):
        try:
            unlock = asyncio.create_task(first.unlock('camera', secret))
            assert await asyncio.to_thread(started.wait, 2)
            answer = await second.unlock('speaker', secret)
            assert not answer['ok'] and answer['retryAfter'] == 1
            first.close()
        finally:
            release.set()
        assert not (await unlock)['ok']
        assert not first.allows('camera') and not second.allows('speaker')

        release.clear()
        started.clear()
        try:
            unlock = asyncio.create_task(second.unlock('speaker', secret))
            assert await asyncio.to_thread(started.wait, 2)
            unlock.cancel()
            await asyncio.gather(unlock, return_exceptions=True)
            assert not second.allows('speaker')
            assert (await host.new_session().unlock('camera', secret))['retryAfter'] == 1
        finally:
            release.set()
        await host.worker


def main():
    with tempfile.TemporaryDirectory() as directory:
        state = Path(directory)
        primary = state / 'password-verifier.dpapi'
        primary.write_bytes(b'synthetic primary record')
        assert not access.AccessoryPassword(state).configured
        secret = secrets.token_urlsafe(15) + ' 测试 '
        cli = [sys.executable, '-B', str(Path(access.__file__)), '--state', directory, '--set-stdin']
        result = subprocess.run(cli, input=(secret + '\n').encode(), capture_output=True, check=True)
        assert secret.encode() not in result.stdout + result.stderr
        record_path = state / access.VERIFIER_NAME
        original = json.loads(record_path.read_text('ascii'))
        assert set(original) == {'version', 'salt', 'hash'}
        assert secret not in record_path.read_text('ascii')
        assert primary.read_bytes() == b'synthetic primary record'
        asyncio.run(verify_grants(state, secret))
        asyncio.run(verify_throttle(state, secret))
        asyncio.run(verify_disconnect(state, secret))
        asyncio.run(verify_remembered_browser(state, secret))
        access.install(state, secret)
        updated = json.loads(record_path.read_text('ascii'))
        assert updated['salt'] != original['salt'] and updated['hash'] != original['hash']
        assert set(state.iterdir()) == {record_path, primary}
        record_path.write_text('{"version":1,"salt":"00","hash":"00"}', encoding='ascii')
        invalid = access.AccessoryPassword(state)
        assert not invalid.configured
        assert not asyncio.run(invalid.new_session().unlock('camera', secret))['ok']
        print('Verified private provisioning, independent purpose/session expiry, rate limits, and fail-closed disconnects.')


if __name__ == '__main__':
    main()
