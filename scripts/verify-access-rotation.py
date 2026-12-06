"""Exercise atomic host password rotation using only synthetic private state."""
import json
from pathlib import Path
import secrets
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent / 'paired-wifi'))
from access_grants import Grants, label
from password_access import PasswordAccess, b64, raw
from rotate_access import password_verifier, rotate


def protect(value, _encrypt):
    return value


def rejected(operation):
    try:
        return operation()
    except (OSError, ValueError):
        return
    raise AssertionError('A retired credential was accepted')


def verify():
    with TemporaryDirectory() as temporary:
        state = Path(temporary)
        paired = state / 'pair.dpapi'
        accessory = state / 'accessory-verifier.json'
        paired.write_bytes(secrets.token_bytes(32))
        accessory.write_bytes(secrets.token_bytes(32))
        original_pair, original_accessory = paired.read_bytes(), accessory.read_bytes()
        marker = state / 'password-verifier.dpapi'
        pending = state / 'browser-requests'
        pending.mkdir()
        request = pending / ('r-' + 'a'*32)
        request.write_text('{}', encoding='utf-8')
        unrecognized_file = pending / 'keep.txt'
        unrecognized_file.write_text('preserve', encoding='utf-8')
        a, b = (Grants(state, protect, b64, raw) for _ in range(2))
        assert a.generation() is None and b.generation() is None
        old = secrets.token_bytes(32)
        old_id = label('d', old)
        a.write(old_id, {'key':b64(old)})
        assert b.record(old_id, epoch=None)['key'] == b64(old)
        invite_file = state / 'invite.txt'
        a.issue('test', 'https://example.invalid/', invite_file)
        ticket = invite_file.read_text(encoding='ascii').split('.')[-1]
        invite_id = label('i', raw(ticket))
        assert a.record(invite_id)['key'] == ticket

        epoch = secrets.token_hex(16)
        password = secrets.token_urlsafe(32)
        initial = b.generation()
        assert rotate(a, password, epoch, dry_run=True) == {'authEpoch':epoch, 'committed':False}
        assert not marker.exists() and b.generation() == initial
        with patch('rotate_access.install', side_effect=OSError('synthetic write failure')):
            rejected(lambda: rotate(a, password, epoch))
        assert b.record(old_id, epoch=initial)['key'] == b64(old)

        # Two different Windows processes cannot stamp old authentication
        # records while another process is committing the password marker.
        script = (
            "import sys; from pathlib import Path; sys.path.insert(0,sys.argv[1]); "
            "from access_grants import Grants; from password_access import b64,raw\n"
            "s=Grants(Path(sys.argv[2]),lambda d,e:d,b64,raw)\n"
            "try:\n"
            "    with s.transaction(): print('entered')\n"
            "except OSError: print('busy')\n"
        )
        with a.transaction() as generation:
            assert generation is None
            result = subprocess.run([sys.executable,'-B','-c',script, sys.path[0],str(state)],
                                    capture_output=True,text=True,timeout=10,check=True)
            assert result.stdout.strip() == 'busy'
        assert rotate(a, password, epoch) == {'authEpoch':epoch, 'committed':True}
        assert a.generation() == b.generation() == epoch
        assert password.encode() not in marker.read_bytes()
        verifier = PasswordAccess(state, protect, 'test')
        assert verifier.config['authEpoch'] == epoch and verifier.captcha_required
        assert paired.read_bytes() == original_pair and accessory.read_bytes() == original_accessory
        assert (b.directory / old_id).exists(), 'Rejection is independent of deletion'
        rejected(lambda: b.record(old_id))
        rejected(lambda: b.record(old_id, epoch=initial))
        rejected(lambda: b.record(invite_id))
        rejected(lambda: b.enroll(invite_id,b64(secrets.token_bytes(32))))
        rejected(lambda: b.issue('test','https://example.invalid/',invite_file))
        rejected(lambda: rotate(a,password,epoch))
        encoded = marker.read_bytes()
        marker.write_bytes(b'{"authEpoch":null}')
        rejected(b.generation)
        marker.unlink()
        rejected(b.generation)
        marker.write_bytes(encoded)

        new = secrets.token_bytes(32)
        new_id = label('d', new)
        b.write(new_id, {'key':b64(new), 'authEpoch':'caller data cannot set the generation'})
        assert a.record(new_id, epoch=epoch) == {'key':b64(new), 'authEpoch':epoch}
        rejected(lambda: a.record(new_id, epoch=initial))
        new_request = pending / ('r-' + 'b'*32)
        new_request.write_text(json.dumps({'authEpoch':epoch}),encoding='utf-8')
        counts = a.prune()
        assert counts == {'devices':1,'invitations':1,'requests':1,'errors':0}
        assert new_request.exists() and unrecognized_file.exists() and not request.exists()
        assert paired.read_bytes() == original_pair and accessory.read_bytes() == original_accessory
        assert a.record(new_id)['key'] == b64(new)
        assert a.prune() == {'devices':0,'invitations':0,'requests':0,'errors':0}
        rejected(lambda: password_verifier(password, 'bad-epoch'))


if __name__ == '__main__':
    verify()
    print('Verified atomic credential rotation, multi-process exclusion, old invitation and device rejection, and targeted cleanup.')
