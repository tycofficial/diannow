"""Local Windows access store and the authenticated signaling protocol.

No password, SDP, device id or handshake body is suitable for a log message.
"""
from __future__ import annotations

import base64
import ctypes as c
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

PROTOCOL = "DiannowPro/1"
PEER = re.compile(r"[a-zA-Z0-9_-]{8,72}")
DEVICE = re.compile(r"[dr]-[a-f0-9]{32}")
TICKET = re.compile(r"[0-9a-f]{32}")
P256 = ec.SECP256R1()


def wire(data: bytes):
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def raw(text, size=0):
    if not isinstance(text, str) or not re.fullmatch(r"[\w-]+", text, re.ASCII):
        raise ValueError("invalid encoding")
    value = base64.urlsafe_b64decode(text + "=" * (-len(text)%4))
    if (size and len(value) != size) or wire(value) != text:
        raise ValueError("invalid length")
    return value


def sign(key, text):
    return hmac.digest(key, text.encode("ascii"), "sha256")


def compact(data):
    return json.dumps(data, ensure_ascii=False, separators=(",",":"), allow_nan=False)


def pack(data):
    return compact(data).encode("utf-8")


def atom(target: Path, data: bytes):
    scratch = target.with_name("." + secrets.token_hex(12) + ".part")
    try:
        with scratch.open("xb") as f:
            f.write(data)
            f.flush()
        os.replace(scratch,target)
    finally:
        scratch.unlink(missing_ok=True)


def vault(value: bytes, save=False):
    """DPAPI in the current interactive Windows account only."""
    class Blob(c.Structure):
        _fields_ = (("size", c.c_uint32), ("data", c.c_void_p))
    buf = c.create_string_buffer(value)
    src = Blob(len(value),c.addressof(buf))
    dest = Blob()
    lib = c.WinDLL("crypt32",use_last_error=True)
    fn = lib.CryptProtectData if save else lib.CryptUnprotectData
    if not fn(c.byref(src),None,None,None,None,1,c.byref(dest)):
        raise OSError("Windows 无法访问本地配对配置")
    try:
        return c.string_at(dest.data,dest.size)
    finally:
        c.memset(dest.data,0,dest.size)
        c.windll.kernel32.LocalFree(c.c_void_p(dest.data))


class Quota:
    """Sliding limit; call from a single event loop."""
    def __init__(self, total, each, period=60):
        self.period, self.limit, self.per = period, total, each
        self.history = deque()

    def take(self, who):
        now = time.monotonic()
        while self.history and now-self.history[0][0] >= self.period:
            self.history.popleft()
        if len(self.history)>=self.limit or sum(1 for t,id_ in self.history if who==id_)>=self.per:
            return False
        self.history.append((now,who))
        return True


def label(key):
    return "d-" + sign(key,"DIANNOW/2/d").hex()[:32]


class Vault:
    """Keep existing paired browsers. Fail closed on a changed account or key."""
    def __init__(self, path, protect=vault):
        self.path = Path(path)
        self.protect = protect
        self.pairs = self.path / "devices"
        self.account = self.path / "password-verifier.dpapi"
        self.box = self.path / "pair.dpapi"
        self.secondary = self.path / "accessory-verifier.json"
        master = protect(self.box.read_bytes())
        if len(master)!=32:
            raise ValueError("配对文件损坏")
        self.host = "dn24-" + sign(master,"DIANNOW/1/host").hex()[:32]
        self.registration = wire(sign(master,"DIANNOW/1/registration"))
        number = int.from_bytes(sign(master,"DIANNOW/3/bootstrap"),"big")
        self.exchange = ec.derive_private_key(1+number%(P256.group_order-1),P256)
        self.public = wire(self.exchange.public_key().public_bytes(Encoding.X962,PublicFormat.UncompressedPoint))
        self.stamp = self.fingerprint()
        data = json.loads(protect(self.account.read_bytes()))
        self.epoch = data["authEpoch"]
        if not TICKET.fullmatch(self.epoch) or set(data)!={"authEpoch","captcha"}:
            raise ValueError("缺少带验证码的登录配置")
        record = data["captcha"]
        self.salt = raw(record["salt"],24)
        self.rounds = record["rounds"]
        self.verifier = raw(record["stored"],32)
        if self.rounds!=600000 or not self.unchanged():
            raise ValueError("登录配置异常")
        self.pairs.mkdir(exist_ok=True)

    def directory(self):
        return dict(publicKey=self.public,host=self.host,authEpoch=self.epoch,captchaRequired=True)

    def fingerprint(self):
        return tuple((p.stat().st_mtime_ns,p.stat().st_size) for p in (self.account,self.box))

    def unchanged(self):
        try:
            return self.fingerprint() == self.stamp
        except OSError:
            return False

    def remember(self):
        secret = secrets.token_bytes(32)
        name = label(secret)
        if not self.unchanged():
            raise PermissionError()
        obj = dict(key=wire(secret),authEpoch=self.epoch,created=int(time.time()))
        atom(self.pairs / name,self.protect(pack(obj),True))
        return name, wire(secret)

    def key(self, name, point=None):
        if not DEVICE.fullmatch(name) or not self.unchanged():
            raise PermissionError()
        if name.startswith("d-"):
            info = json.loads(self.protect((self.pairs / name).read_bytes()))
            secret = raw(info["key"],32)
            if not hmac.compare_digest(label(secret),name) or info["authEpoch"]!=self.epoch:
                raise PermissionError()
            return secret
        buf = raw(point,65)
        if buf[0]!=4 or name != "r-" + hashlib.sha256(buf).hexdigest()[:32]:
            raise PermissionError()
        client = ec.EllipticCurvePublicKey.from_encoded_point(P256,buf)
        shared = self.exchange.exchange(ec.ECDH(),client)
        return sign(shared,"/".join(("DIANNOW","3","open",self.host,point,self.epoch)))

    def valid(self, name, key):
        try:
            return name.startswith("d-") and hmac.compare_digest(key,self.key(name))
        except Exception:
            return False

    def check_accessory(self, password):
        if not isinstance(password,str) or not 0 < len(password.encode()) <= 256:
            return False
        try:
            spec = json.loads(self.secondary.read_bytes())
            salt, expected = (bytes.fromhex(spec[k]) for k in ("salt","hash"))
            if spec["version"] != 1 or len(salt)!=24 or len(expected)!=32:
                return False
            got = hashlib.scrypt(password.encode(), salt=salt,n=32768,r=8,p=1,maxmem=67108864,dklen=32)
            return hmac.compare_digest(expected,got)
        except (ValueError,KeyError,TypeError,OSError):
            return False


def seal_key(secret, phase, client, host, name, rid):
    if phase not in ("ask","reply"):
        raise ValueError()
    extra = "|".join((PROTOCOL,phase,host,client,name,rid)).encode("ascii")
    return AESGCM(sign(secret,PROTOCOL+"/"+phase)),extra


def encrypt(secret, obj, *route):
    cipher, extra = seal_key(secret,*route)
    nonce = secrets.token_bytes(12)
    return wire(nonce + cipher.encrypt(nonce, pack(obj), extra))


def decrypt(secret, payload, *route):
    cipher, extra = seal_key(secret,*route)
    buf = raw(payload)
    if not 30 <= len(buf) <= 49152:
        raise ValueError()
    obj = json.loads(cipher.decrypt(buf[:12], buf[12:], extra))
    if type(obj) is not dict:
        raise ValueError()
    return obj


def captcha(text):
    # Render on demand so the registration process never imports an image stack at startup.
    import cv2
    import numpy as np
    cv2.setNumThreads(1)
    rng = secrets.SystemRandom()
    img = np.full((78,244,3),247,np.uint8)
    for n in range(75):
        cv2.circle(img,(rng.randrange(244),rng.randrange(78)),rng.randrange(1,4),(224,215,205),-1)
    for i,char in enumerate(text):
        dot = (i*55+rng.randint(10,18),rng.randint(53,67))
        cv2.putText(img,char,dot,cv2.FONT_HERSHEY_DUPLEX,rng.uniform(1.56,1.9),
                    (rng.randint(51,109),rng.randint(39,83),30),3,cv2.LINE_AA)
    for n in range(3):
        cv2.line(img,(0,rng.randint(6,72)),(244,rng.randint(6,72)),(157,142,144),1,cv2.LINE_AA)
    gray = cv2.cvtColor(img,cv2.COLOR_BGR2GRAY)
    gray = (gray//16)*16
    return wire(cv2.imencode('.png',gray,[cv2.IMWRITE_PNG_COMPRESSION,5])[1].tobytes())


@dataclass(frozen=True)
class Invitation:
    ends: float
    client: str
    name: str
    code: str


class Gate:
    """All sessions need a fresh challenge; cached offers cannot start a capture."""
    def __init__(self, store):
        self.store = store
        self.openings = {}
        self.visits = Quota(120,24)
        self.drawings = Quota(40,10)
        self.login = Quota(18,5)
        self.accessories = Quota(16,5)

    def challenge(self, client, name):
        t = time.monotonic()
        pending = self.openings
        for nonce in tuple(pending):
            if pending[nonce].ends <= t:
                del pending[nonce]
        if len(pending)>=180 or not self.visits.take(name):
            return dict(error="稍后再试，连接请求过于频繁")
        check = ""
        nonce = wire(secrets.token_bytes(24))
        result = dict(nonce=nonce)
        if name.startswith("r-"):
            if not self.drawings.take(name):
                return dict(error="验证码请求过于频繁，请稍后再试")
            check = "".join(secrets.choice("ABCDEFGHJKLMNPRSTUVWXYZ") for _ in range(4))
            result.update(salt=wire(self.store.salt),rounds=self.store.rounds)
        pending[nonce] = Invitation(t+120,client,name,check)
        return result

    def consume(self, client, name, data):
        nonce = data.get("nonce")
        choice = self.openings.pop(nonce,None)
        if not choice or choice.ends <= time.monotonic() or (choice.client,choice.name)!=(client,name):
            return False
        if name.startswith("d-"):
            return not choice.code
        if not self.login.take(name):
            return False
        pin = str(data.get("code","")).upper()
        if not re.fullmatch("[A-Z]{4}",pin):
            return False
        proof = raw(data.get("proof"),32)
        context = "|".join((PROTOCOL,"login",self.store.host,client,name,nonce,pin))
        mask = sign(self.store.verifier,context)
        match = hashlib.sha256(bytes(a^b for a,b in zip(mask,proof))).digest()
        return hmac.compare_digest(match,self.store.verifier) and hmac.compare_digest(pin,choice.code)
