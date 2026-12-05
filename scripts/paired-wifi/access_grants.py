"""Issue a private, one-use link and remember each browser independently."""
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import time

LABEL = re.compile(r'[id]-[0-9a-f]{32}\Z')


def label(prefix, secret):
    digest = hmac.new(secret, ('DIANNOW/2/' + prefix).encode(), hashlib.sha256).digest()
    return prefix + '-' + digest[:16].hex()


class Grants:
    def __init__(self, state, protect, encode, decode):
        self.directory = state / 'devices'
        self.directory.mkdir(exist_ok=True)
        self.protect, self.encode, self.decode = protect, encode, decode

    def write(self, name, value):
        path = self.directory / name
        temp = path.with_suffix('.' + secrets.token_hex(8) + '.tmp')
        try:
            temp.write_bytes(self.protect(json.dumps(value).encode(), True))
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)

    def record(self, name):
        if not isinstance(name, str) or not LABEL.fullmatch(name):
            raise ValueError('invalid credential handle')
        obj = json.loads(self.protect((self.directory / name).read_bytes(), False))
        if name.startswith('i-') and obj['expires'] < time.time():
            raise ValueError('link expired')
        return obj

    def issue(self, host, page, destination):
        ticket = secrets.token_bytes(32)
        self.write(label('i', ticket), {'key':self.encode(ticket), 'expires':int(time.time())+7*86400})
        destination.write_text(page+'#open='+host+'.'+self.encode(ticket), encoding='ascii')

    def enroll(self, ticket_id, serialized):
        device = self.decode(serialized)
        if len(device)!=32 or not ticket_id.startswith('i-'):
            raise ValueError('invalid device')
        ticket = self.record(ticket_id)
        device_id=label('d',device)
        existing=ticket.get('device')
        if existing is not None and not hmac.compare_digest(existing,device_id):
            raise ValueError('link already used')
        # A single desktop listener handles claims synchronously. A retry after
        # a crash may finish the same enrollment but cannot replace the device.
        if existing is None:
            self.write(ticket_id,{**ticket,'device':device_id})
        self.write(device_id,{'key':serialized})
        return {'type':'enrolled','device':device_id}
