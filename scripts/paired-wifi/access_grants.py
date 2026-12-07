"""Issue a private, one-use link and remember each browser independently."""
from contextlib import contextmanager
import hashlib
import hmac
import json
import msvcrt
import os
import re
import secrets
import threading
import time

from password_access import VERIFIER_NAME, decode_config

LABEL = re.compile(r'[id]-[0-9a-f]{32}\Z')
AUTH_EPOCH = re.compile(r'[0-9a-f]{32}\Z')
BROWSER_REQUEST = re.compile(r'r-[0-9a-f]{32}\Z')
CURRENT = object()
UNREAD = object()


def label(prefix, secret):
    digest = hmac.new(secret, ('DIANNOW/2/' + prefix).encode(), hashlib.sha256).digest()
    return prefix + '-' + digest[:16].hex()


class Grants:
    def __init__(self, state, protect, encode, decode):
        self.state = state
        self.directory = state / 'devices'
        self.directory.mkdir(exist_ok=True)
        self.protect, self.encode, self.decode = protect, encode, decode
        self.verifier = state / VERIFIER_NAME
        self._transaction = threading.local()
        self._marker = UNREAD, None

    def generation(self):
        """Read the commit record's epoch, never accepting a malformed marker."""
        try:
            with self.verifier.open('rb') as source:
                encrypted = source.read(4097)
        except FileNotFoundError:
            encrypted = None
        cached, previous = self._marker
        if encrypted is None and cached is not UNREAD and cached is not None:
            raise ValueError('The password verifier was removed')
        if encrypted == cached:
            return previous
        epoch = None
        if encrypted is not None:
            if len(encrypted) > 4096:
                raise ValueError('Invalid access verifier')
            record, _ = decode_config(encrypted, self.protect)
            epoch = record.get('authEpoch')
        if epoch is None and previous is not None:
            raise ValueError('The current access generation is unavailable')
        self._marker = encrypted, epoch
        return epoch

    @contextmanager
    def transaction(self):
        """Serialize request/approval writes and password rotation across hosts."""
        if hasattr(self._transaction, 'epoch'):
            yield self._transaction.epoch
            return
        with (self.state / 'access-rotation.lock').open('a+b') as guard:
            # All normal transactions are short synchronous file operations.
            # Retry briefly across concurrent primary/rolling queries before
            # surfacing a retryable error instead of blocking indefinitely.
            for attempt in range(8):
                guard.seek(0)
                try:
                    msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if attempt == 7:
                        raise
                    time.sleep(.015)
            try:
                self._transaction.epoch = self.generation()
                yield self._transaction.epoch
            finally:
                if hasattr(self._transaction, 'epoch'):
                    del self._transaction.epoch
                guard.seek(0)
                msvcrt.locking(guard.fileno(), msvcrt.LK_UNLCK, 1)

    def write(self, name, value):
        if not isinstance(name, str) or not LABEL.fullmatch(name):
            raise ValueError('invalid credential handle')
        with self.transaction() as epoch:
            if self.generation() != epoch:
                raise ValueError('access generation changed')
            record = dict(value)
            record.pop('authEpoch', None)
            if epoch is not None:
                record['authEpoch'] = epoch
            path = self.directory / name
            temp = path.with_suffix('.' + secrets.token_hex(8) + '.tmp')
            try:
                temp.write_bytes(self.protect(json.dumps(record).encode(), True))
                for attempt in range(5):
                    try:
                        os.replace(temp, path)
                        break
                    except PermissionError:
                        if attempt == 4:
                            raise
                        time.sleep(.01)
            finally:
                temp.unlink(missing_ok=True)

    def record(self, name, *, epoch=CURRENT):
        if not isinstance(name, str) or not LABEL.fullmatch(name):
            raise ValueError('invalid credential handle')
        active = self.generation()
        if epoch is not CURRENT and epoch != active:
            raise ValueError('access generation changed')
        obj = json.loads(self.protect((self.directory / name).read_bytes(), False))
        if not isinstance(obj, dict) or obj.get('authEpoch') != active or self.generation() != active:
            raise ValueError('credential revoked')
        if name.startswith('i-') and obj['expires'] < time.time():
            raise ValueError('link expired')
        return obj

    def issue(self, host, page, destination):
        with self.transaction() as epoch:
            if epoch is not None:
                raise ValueError('Use password enrollment for this host')
            ticket = secrets.token_bytes(32)
            self.write(label('i', ticket), {'key':self.encode(ticket), 'expires':int(time.time())+7*86400})
            destination.write_text(page+'#open='+host+'.'+self.encode(ticket), encoding='ascii')

    def enroll(self, ticket_id, serialized):
        device = self.decode(serialized)
        if len(device)!=32 or not isinstance(ticket_id, str) or not ticket_id.startswith('i-'):
            raise ValueError('invalid device')
        with self.transaction() as epoch:
            if epoch is not None:
                raise ValueError('Use password enrollment for this host')
            ticket = self.record(ticket_id, epoch=epoch)
            device_id=label('d',device)
            existing=ticket.get('device')
            if existing is not None and not hmac.compare_digest(existing,device_id):
                raise ValueError('link already used')
            # A retry after interruption may resume the same enrollment.
            if existing is None:
                self.write(ticket_id,{**ticket,'device':device_id})
            self.write(device_id,{'key':serialized})
            return {'type':'enrolled','device':device_id}

    def prune(self):
        """Remove retired records after a committed epoch. Keep the current generation."""
        with self.transaction():
            epoch = self.generation()
            if epoch is None:
                raise ValueError('Rotate the access generation before purging')
            counts = {'devices':0, 'invitations':0, 'requests':0, 'errors':0}
            for folder, pattern, encrypted in ((self.directory,LABEL,True),
                                                (self.state/'browser-requests',BROWSER_REQUEST,False)):
                for path in folder.glob('*'):
                    if not pattern.fullmatch(path.name) or not path.is_file():
                        continue
                    try:
                        record = path.read_bytes()
                        if encrypted:
                            record = self.protect(record, False)
                        item = json.loads(record)
                    except OSError:
                        counts['errors'] += 1
                        continue
                    except (KeyError, TypeError, ValueError):
                        item = None
                    if isinstance(item, dict) and item.get('authEpoch') == epoch:
                        continue
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        counts['errors'] += 1
                    else:
                        kind = 'requests' if not encrypted else 'devices' if path.name.startswith('d-') else 'invitations'
                        counts[kind] += 1
            return counts
