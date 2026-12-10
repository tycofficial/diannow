"""Ephemeral DIANNOW WAN fixture. No desktop capture, input, microphone or production state."""
import argparse
import asyncio
import contextlib
import json
import math
import os
from pathlib import Path
import re
import secrets
import sys
import time
from base64 import urlsafe_b64decode, urlsafe_b64encode
from hashlib import sha256

import aiohttp
from aiortc import RTCIceServer, RTCSessionDescription
from aiortc.rtp import RtpPacket
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa, x25519
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from yarl import URL

ROOT = Path(os.environ.get("DIANNOW_BENCH_ROOT", Path(__file__).resolve().parents[1]))
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "scripts/paired-wifi")]
from realtime_clock import run_realtime
from turn_flow_control import install_turn_flow_control
from types import SimpleNamespace
from warm_transport import new_peer

REPO = "tycofficial/diannow"
WORKFLOW = ".github/workflows/diannow-wan-proof.yml"
BRANCH_PREFIX = "diagnostic/wan-"
OIDC = "https://token.actions.githubusercontent.com"
BROKER = "wss://0.peerjs.com/peerjs"
STUN = ["stun:stun.hitv.com:3478", "stun:stun.chat.bilibili.com:3478", "stun:stun.miwifi.com:3478",
        "stun:stun.cloudflare.com:3478"]
IDLE_SECONDS, LOADED_SECONDS = 2, 5
PROBES_PER_SECOND = 25


def encode(value):
    return urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def decode(value):
    return urlsafe_b64decode(value + "=" * ((-len(value)) % 4))


def exchange_key(private, public, room):
    material = private.exchange(x25519.X25519PublicKey.from_public_bytes(decode(public)))
    return AESGCM(sha256(b"DIANNOW ephemeral test only\0" + decode(room) + material).digest())


def seal(cipher, kind, message):
    iv = secrets.token_bytes(12)
    return encode(iv + cipher.encrypt(iv, json.dumps(message, separators=(",", ":")).encode(), kind.encode()))


def unseal(cipher, kind, payload):
    content = decode(payload)
    return json.loads(cipher.decrypt(content[:12], content[12:], kind.encode()))


def read_sdp(message, kind):
    value = message.get("sdp")
    if not isinstance(value, str) or len(value) > 25_000 or not value.startswith("v=0"):
        raise ValueError("Invalid synthetic SDP")
    return RTCSessionDescription(sdp=value, type=kind)


def audience(room):
    return "diannow-test:" + sha256(decode(room)).hexdigest()


async def request_claim(client, room):
    url = URL(os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"]).update_query(audience=audience(room))
    headers = {"Authorization": "Bearer " + os.environ["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]}
    async with client.get(url, headers=headers) as response:
        response.raise_for_status()
        return (await response.json())["value"]


async def verify_claim(client, room, jwt):
    if len(jwt) > 20_000:
        raise ValueError("Invalid ephemeral identity")
    header, payload, signature = jwt.split(".")
    info, claim = json.loads(decode(header)), json.loads(decode(payload))
    ref = "refs/heads/" + BRANCH_PREFIX + room
    if (info.get("alg") != "RS256" or claim.get("iss") != OIDC or claim.get("aud") != audience(room)
            or claim.get("repository") != REPO or claim.get("ref") != ref
            or claim.get("workflow_ref") != f"{REPO}/{WORKFLOW}@{ref}" or claim.get("event_name") != "push"
            or claim.get("runner_environment") != "github-hosted" or claim["exp"] < time.time()
            or claim["nbf"] > time.time() + 10):
        raise ValueError("Unexpected ephemeral workflow identity")
    async with client.get(OIDC + "/.well-known/jwks") as response:
        response.raise_for_status()
        keys = (await response.json())["keys"]
    key = next(key for key in keys if key["kid"] == info["kid"] and key["kty"] == "RSA")
    public = rsa.RSAPublicNumbers(int.from_bytes(decode(key["e"]), "big"),
                                  int.from_bytes(decode(key["n"]), "big")).public_key()
    public.verify(decode(signature), (header + "." + payload).encode(), padding.PKCS1v15(), hashes.SHA256())


def identity(room, role):
    return "diannow-proof-" + sha256(decode(room)).hexdigest()[:26] + "-" + role


async def read_frame(socket, check):
    while True:
        item = await socket.receive()
        if item.type not in (aiohttp.WSMsgType.TEXT, aiohttp.WSMsgType.BINARY):
            print(json.dumps({"status": "broker-closed", "messageType": item.type.name,
                              "closeCode": socket.close_code}), flush=True)
            raise ConnectionError("PeerBroker socket closed")
        value = json.loads(item.data)
        if check(value):
            return value


@contextlib.asynccontextmanager
async def signaling(client, room, role):
    params = {"key": "peerjs", "id": identity(room, role), "token": secrets.token_hex(16), "version": "1.5.5"}
    async with client.ws_connect(BROKER, params=params, max_msg_size=180_000, heartbeat=15, timeout=aiohttp.ClientWSTimeout(ws_close=1)) as socket:
        await asyncio.wait_for(read_frame(socket, lambda frame: frame.get("type") == "OPEN"), 10)

        async def heartbeat():
            while True:
                await asyncio.sleep(5)
                await socket.send_json({"type": "HEARTBEAT"})

        task = asyncio.create_task(heartbeat())
        try:
            yield socket
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


def candidate_types(peer):
    pair = peer.sctp.transport.transport._connection._nominated.get(1)
    if pair is None:
        return None
    local, remote = pair.local_candidate, pair.remote_candidate
    return {"localCandidateType": local.type, "remoteCandidateType": remote.type,
            "family": "IPv6" if ":" in remote.host else "IPv4",
            "direct": "relay" not in (local.type, remote.type)}


def metric(values):
    values.sort()
    return {"samples": len(values), **{
        name: round(values[math.ceil(q * len(values)) - 1] * 1000, 2)
        for name, q in [("p50Ms", .5), ("p95Ms", .95), ("maxMs", 1.0)]
    }}


async def send_media(peer):
    dtls = peer.sctp.transport
    sender = SimpleNamespace(
        _RTCRtpSender__rtp_task=asyncio.current_task(),
        _RTCRtpSender__encoder=SimpleNamespace(
            fixed_profile=True, target_bitrate=8_000_000, profile_bitrate=8_000_000, requested_bitrate=8_000_000
        ),
    )
    flow = install_turn_flow_control(dtls, [102], video_sender=sender)
    loop = asyncio.get_running_loop()
    start, sequence = loop.time(), 0
    for frame in range((LOADED_SECONDS + 1) * 60):
        remain = 96_000 if frame % 60 == 0 else 15_320
        await asyncio.sleep(max(0, start + frame / 60 - loop.time()))
        while remain:
            wire = min(1264, remain if remain <= 1264 else remain - 76)
            packet = RtpPacket(payload_type=102, sequence_number=sequence, timestamp=frame * 1500,
                               ssrc=111, payload=bytes(wire - 76))
            await dtls._send_rtp(packet.serialize())
            sequence += 1
            remain -= wire
    return flow


def filter_summary(value):
    if not isinstance(value, dict):
        raise ValueError("Invalid aggregate")
    bounded = {}
    for phase, seconds in (("idle", IDLE_SECONDS), ("synthetic8Mbps", LOADED_SECONDS)):
        values = value.get(phase, {})
        count = values.get("samples")
        if count != seconds * PROBES_PER_SECOND:
            raise ValueError("Incomplete aggregate")
        item = {"samples": count}
        for name in ("p50Ms", "p95Ms", "maxMs"):
            number = values.get(name)
            if type(number) not in (int, float) or not 0 <= number <= 10_000:
                raise ValueError("Invalid timing")
            item[name] = number
        bounded[phase] = item
    return bounded


async def host(client, peer):
    private = x25519.X25519PrivateKey.generate()
    room = encode(private.public_key().public_bytes_raw())
    result = asyncio.get_running_loop().create_future()
    job = None
    count = 0

    @peer.on("datachannel")
    def new_channel(channel):
        if channel.label != "diannow-wan-control" or not channel.ordered:
            channel.close()
            return

        @channel.on("message")
        def receive(message):
            nonlocal job, count
            if isinstance(message, bytes) and len(message) == 4:
                count += 1
                if count <= (IDLE_SECONDS + LOADED_SECONDS) * PROBES_PER_SECOND:
                    channel.send(message)
            elif message == "load" and job is None:
                job = asyncio.create_task(send_media(peer))
                channel.send("load-ready")
            elif isinstance(message, str) and message.startswith("result:") and len(message) < 512 and not result.done():
                try:
                    result.set_result(filter_summary(json.loads(message.removeprefix("result:"))))
                except (ValueError, AttributeError):
                    result.set_exception(ValueError("Invalid workflow aggregate"))

    async with signaling(client, room, "host") as socket:
        print(json.dumps({"status": "ready", "branch": BRANCH_PREFIX + room}), flush=True)
        wire = await asyncio.wait_for(read_frame(socket, lambda frame: frame.get("type") == "OFFER"
                                      and frame.get("src") == identity(room, "viewer")), 330)
        payload = wire["payload"]
        cipher = exchange_key(private, payload["pub"], room)
        invitation = unseal(cipher, "offer", payload["box"])
        await verify_claim(client, room, invitation["oidc"])
        cid = payload["connectionId"]
        print(json.dumps({"status": "authenticated-github-hosted-runner"}), flush=True)
        await peer.setRemoteDescription(read_sdp(invitation, "offer"))
        await peer.setLocalDescription(await peer.createAnswer())
        await socket.send_json({"type": "ANSWER", "dst": wire["src"], "payload": {
            "type": "media", "connectionId": cid, "box": seal(cipher, "answer", {"sdp": peer.localDescription.sdp})
        }})
        try:
            timings = await asyncio.wait_for(result, 40)
            proof = {"measurement": "H264-sized synthetic SRTP and SCTP control, no desktop IO",
                     "independentGithubRunner": True, "route": candidate_types(peer), **timings}
            if job is not None:
                flow = await asyncio.wait_for(job, 10)
                proof.update(pacingMbps=round(flow["pacingBitsPerSecond"] / 1_000_000, 2),
                             videoSentBytes=flow["primaryWireBytes"])
            print(json.dumps(proof), flush=True)
        finally:
            if job is not None and not job.done():
                job.cancel()
                await asyncio.gather(job, return_exceptions=True)


async def viewer(client, peer):
    branch = os.environ["GITHUB_REF_NAME"]
    if not re.fullmatch(r"diagnostic/wan-[A-Za-z0-9_-]{43}", branch):
        raise ValueError("Not a synthetic workflow ref")
    room = branch.removeprefix(BRANCH_PREFIX)
    private = x25519.X25519PrivateKey.generate()
    cipher = exchange_key(private, room, room)
    cid = "bench_" + secrets.token_hex(16)
    channel = peer.createDataChannel("diannow-wan-control")
    opened, load_ready = asyncio.Event(), asyncio.Event()
    replies = asyncio.Queue()
    channel.on("open", opened.set)

    @channel.on("message")
    def ack(value):
        if value == "load-ready":
            load_ready.set()
        elif isinstance(value, bytes) and len(value) == 4:
            replies.put_nowait((value, time.perf_counter()))

    async with signaling(client, room, "viewer") as socket:
        print(json.dumps({"status": "broker-ready"}), flush=True)
        token = await request_claim(client, room)
        print(json.dumps({"status": "ephemeral-auth-ready"}), flush=True)
        await peer.setLocalDescription(await peer.createOffer())
        print(json.dumps({"status": "synthetic-offer-ready"}), flush=True)
        payload = {"type": "media", "connectionId": cid, "pub": encode(private.public_key().public_bytes_raw()),
                   "box": seal(cipher, "offer", {"sdp": peer.localDescription.sdp, "oidc": token})}
        await socket.send_json({"type": "OFFER", "dst": identity(room, "host"), "payload": payload})
        wire = await asyncio.wait_for(read_frame(socket, lambda frame: frame.get("type") == "ANSWER"
                                     and frame.get("src") == identity(room, "host")
                                     and frame.get("payload", {}).get("connectionId") == cid), 22)
        await peer.setRemoteDescription(read_sdp(unseal(cipher, "answer", wire["payload"]["box"]), "answer"))
        await asyncio.wait_for(opened.wait(), 18)
        print(json.dumps({"status": "direct-data-channel-open", "route": candidate_types(peer)}), flush=True)

        async def measure(seconds, initial):
            count = seconds * PROBES_PER_SECOND
            sent = {}
            begin = time.perf_counter()
            for index in range(count):
                await asyncio.sleep(max(0, begin + index / PROBES_PER_SECOND - time.perf_counter()))
                key = (initial + index).to_bytes(4, "big")
                sent[key] = time.perf_counter()
                channel.send(key)
            samples = []
            async with asyncio.timeout(7):
                while sent:
                    key, received_at = await replies.get()
                    if key in sent:
                        samples.append(received_at - sent.pop(key))
            return metric(samples)

        idle = await measure(IDLE_SECONDS, 0)
        channel.send("load")
        await asyncio.wait_for(load_ready.wait(), 3)
        loaded = await measure(LOADED_SECONDS, IDLE_SECONDS * PROBES_PER_SECOND)
        result = {"idle": idle, "synthetic8Mbps": loaded}
        channel.send("result:" + json.dumps(result, separators=(",", ":")))
        print(json.dumps(result), flush=True)
        await asyncio.sleep(3)


async def main(role):
    peer = new_peer([RTCIceServer(urls=STUN)])
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as client:
            await (host(client, peer) if role == "host" else viewer(client, peer))
    finally:
        await peer.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=["host", "viewer"])
    options = parser.parse_args()
    try:
        run_realtime(main(options.role))
    except Exception as error:
        # Raw transport exceptions may include private host/port, SDP or URLs.
        print(json.dumps({"status": "ended-before-complete", "errorType": type(error).__name__}), flush=True)
        raise SystemExit(1)
