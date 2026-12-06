"""Replace the main password verifier and revoke former browser credentials."""
import argparse
import getpass
import hashlib
import hmac
import json
from pathlib import Path
import secrets
import sys
import warnings

from access_grants import AUTH_EPOCH, Grants
from password_access import ROUNDS, b64, install


MAX_PASSWORD_BYTES = 1024


def password_verifier(password, epoch):
    if not isinstance(epoch, str) or not AUTH_EPOCH.fullmatch(epoch):
        raise ValueError('The access generation must be 32 lowercase hexadecimal characters.')
    try:
        encoded = password.encode('utf-8')
    except (AttributeError, UnicodeError) as error:
        raise ValueError('The main password is invalid.') from error
    if not 1 <= len(encoded) <= MAX_PASSWORD_BYTES:
        raise ValueError('The main password is invalid.')
    salt = secrets.token_bytes(24)
    salted = hashlib.pbkdf2_hmac('sha256', encoded, salt, ROUNDS)
    client = hmac.digest(salted, b'Client Key', 'sha256')
    return {'rounds':ROUNDS, 'salt':b64(salt), 'stored':b64(hashlib.sha256(client).digest()),
            'authEpoch':epoch}


def rotate(grants, password, epoch, *, dry_run=False, prune=False):
    verifier = password_verifier(password, epoch)
    if dry_run:
        return {'authEpoch':epoch, 'committed':False}
    with grants.transaction() as current:
        if current == epoch:
            raise ValueError('Generate a new access generation for each password rotation.')
        # One atomic replace commits both the new password and the revocation
        # fence. Any cleanup that fails is retriable after the credentials expire.
        install(grants.state, verifier, grants.protect, captcha=True)
        result = {'authEpoch':epoch, 'committed':True}
        if prune:
            result['pruned'] = grants.prune()
        return result


def read_password(from_stdin):
    if from_stdin:
        if sys.stdin.isatty():
            raise ValueError('Use the private password prompt at a terminal.')
        line = sys.stdin.buffer.readline(MAX_PASSWORD_BYTES + 3)
        return line.removesuffix(b'\n').removesuffix(b'\r').decode('utf-8')
    if not sys.stdin.isatty():
        raise ValueError('A redirected password requires --set-stdin.')
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        first = getpass.getpass('New main connection password: ')
        second = getpass.getpass('Repeat the main connection password: ')
    if not hmac.compare_digest(first.encode('utf-8'), second.encode('utf-8')):
        raise ValueError('Passwords do not match.')
    return first


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--state', type=Path, required=True, help='Existing private host state directory')
    cli.add_argument('--auth-epoch', help='Public 32-character hexadecimal generation for this release')
    cli.add_argument('--set-stdin', action='store_true', help='Read the new password privately through stdin')
    cli.add_argument('--dry-run', action='store_true', help='Validate and derive the verifier without writing')
    cli.add_argument('--prune', action='store_true', help='Remove retired browser and invitation records after commit')
    cli.add_argument('--prune-only', action='store_true', help='Remove existing retired records without rotating')
    args = cli.parse_args()
    if args.prune_only and (args.auth_epoch or args.set_stdin or args.dry_run or args.prune):
        cli.error('--prune-only cannot be combined with a password rotation')
    if not (args.state / 'pair.dpapi').is_file():
        cli.error('Supply the existing private host state directory.')
    try:
        from host import dec, dpapi, enc

        if args.prune_only:
            grants = Grants(args.state, dpapi, enc, dec)
            with grants.transaction() as epoch:
                result = {'authEpoch':epoch, 'committed':False, 'pruned':grants.prune()}
        else:
            epoch = args.auth_epoch or secrets.token_hex(16)
            password = read_password(args.set_stdin)
            if args.dry_run:
                password_verifier(password, epoch)
                result = {'authEpoch':epoch, 'committed':False}
            else:
                grants = Grants(args.state, dpapi, enc, dec)
                result = rotate(grants, password, epoch, prune=args.prune)
    except (OSError, TypeError, ValueError, EOFError, RuntimeError, KeyboardInterrupt, getpass.GetPassWarning):
        cli.exit(1, 'Could not complete the main password operation.\n')
    print(json.dumps(result,separators=(',',':')))


if __name__ == '__main__':
    main()
