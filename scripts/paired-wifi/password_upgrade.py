"""Serve enrollment during a rolling update without taking over a live media session."""
import asyncio
import json
import time

import aiohttp

from host import BROKER, derive, enc, read_key


async def serve(service, previous_pid):
    if not service.browsers.password.config:
        raise ValueError('Password verifier is missing')
    report = service.state / 'status.json'

    def status():
        try:
            return json.loads(report.read_text(encoding='utf8'))
        except (OSError, ValueError):
            return {}

    if status().get('pid') != previous_pid:
        raise ValueError('The previous host changed before the update')

    def finished():
        state = status()
        return state.get('pid') != previous_pid and state.get('registered') and state.get('passwordLogin')

    identity = service.host + '-login'
    token = enc(derive(read_key(service.state), 'registration-login'))
    params = {'id':identity, 'key':'peerjs', 'token':token, 'version':'1.5.5'}
    delay = 1
    async with aiohttp.ClientSession(trust_env=False) as client:
        while not finished():
            try:
                async with client.ws_connect(BROKER, params=params, heartbeat=25, max_msg_size=24000) as ws:
                    first = await asyncio.wait_for(ws.receive_json(), 12)
                    if first.get('type') != 'OPEN':
                        raise ValueError('Enrollment registration was not accepted')
                    print('Password enrollment ready',flush=True)
                    delay = 1
                    beacon = time.monotonic()
                    while not finished() and not ws.closed:
                        if time.monotonic() - beacon >= 5:
                            await ws.send_json({'type':'HEARTBEAT'})
                            beacon = time.monotonic()
                        try:
                            frame = await asyncio.wait_for(ws.receive(), 3)
                        except asyncio.TimeoutError:
                            continue
                        if frame.type != aiohttp.WSMsgType.TEXT:
                            break
                        try:
                            wire = json.loads(frame.data)
                            handle = wire.get('payload',{}).get('metadata',{}).get('key')
                            if not isinstance(handle,str) or not handle.startswith('r-'):
                                continue
                            obj = service.unpack(wire)
                        except (ValueError, TypeError, KeyError, AttributeError):
                            continue
                        except Exception:
                            # Invalid peer keys and unauthenticated ciphertext are discarded.
                            continue
                        if obj and obj[2].get('type') == 'request-access':
                            await service.respond(ws,*obj,enrollment_only=True)
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError):
                pass
            if not finished():
                await asyncio.sleep(delay)
                delay = min(8, delay * 2)
    print('New host handles password enrollment',flush=True)
