"""Exercise the host registration deadline with a local WebSocket broker."""
import asyncio
import sys
import time
from pathlib import Path

import aiohttp
from aiohttp import web

sys.path.insert(0, str(Path(__file__).resolve().parent / 'paired-wifi'))
from host import registered_socket


async def verify():
    closed=asyncio.Event()
    async def register(request):
        socket=web.WebSocketResponse()
        await socket.prepare(request)
        mode=request.query.get('mode')
        if mode=='stall':
            await socket.receive()
            closed.set()
        else:
            await socket.send_json({'type':'ID-TAKEN' if mode=='taken' else 'OPEN'})
            async for _ in socket:
                pass
        return socket

    app=web.Application()
    app.router.add_get('/peer', register)
    runner=web.AppRunner(app)
    await runner.setup()
    try:
        site=web.TCPSite(runner,'127.0.0.1',0)
        await site.start()
        endpoint='http://127.0.0.1:'+str(runner.addresses[0][1])+'/peer'
        async with aiohttp.ClientSession(trust_env=False) as client:
            began=time.monotonic()
            try:
                async with registered_socket(client,endpoint,{'mode':'stall'},registration_seconds=.2):
                    raise AssertionError('Missing registration was accepted')
            except asyncio.TimeoutError:
                pass
            await asyncio.wait_for(closed.wait(),1)
            assert time.monotonic()-began<1.5
            try:
                async with registered_socket(client,endpoint,{'mode':'taken'}):
                    raise AssertionError('Rejected name was accepted')
            except ValueError:
                pass
            async with registered_socket(client,endpoint,{'mode':'ok'}) as socket:
                assert not socket.closed
            assert socket.closed
        print('Stalled and rejected registrations closed cleanly; next broker connection registered.')
    finally:
        await runner.cleanup()


if __name__=='__main__':
    asyncio.run(verify())
