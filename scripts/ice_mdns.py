"""Allow numeric ICE checks to start while same-transport mDNS lookup is pending."""
import asyncio
from ipaddress import ip_address
from aioice.mdns import is_mdns_hostname


def has_ip_candidate(transport, component):
    for c in transport.getRemoteCandidates():
        if c.component != component or c.protocol.lower() != 'udp':
            continue
        try:
            ip = ip_address(c.ip)
        except ValueError:
            continue
        if not ip.is_unspecified and not ip.is_multicast:
            return True
    return False


def enable_deferred_mdns(peer):
    transports = {t.receiver.transport.transport for t in peer.getTransceivers()}
    if peer.sctp is not None:
        transports.add(peer.sctp.transport.transport)
    for transport in transports:
        configure(transport)


def configure(transport):
    if hasattr(transport, '_diannow_mdns_tasks'):
        return
    if not hasattr(getattr(transport, '_connection', None), '_remote_candidates_resolving'):
        # Older aioice releases cannot preserve pending candidates across EOC.
        return
    pending = set()
    transport._diannow_mdns_tasks = pending
    native_add, native_stop = transport.addRemoteCandidate, transport.stop

    async def add(candidate):
        if candidate is None or not is_mdns_hostname(candidate.ip):
            return await native_add(candidate)
        # aiortc 1.15 schedules every candidate of one transport together.
        # Let literal-IP siblings be added regardless of their SDP order.
        await asyncio.sleep(0)
        if not has_ip_candidate(transport, candidate.component):
            return await native_add(candidate)
        job = asyncio.create_task(native_add(candidate))
        pending.add(job)
        def observed(result):
            pending.discard(result)
            if not result.cancelled():
                err = result.exception()
                if err is not None:
                    asyncio.get_running_loop().call_exception_handler(
                        {'message':'Deferred remote ICE candidate failed','exception':err})
        job.add_done_callback(observed)
        # Admit this specific name into aioice's pending-resolution count
        # before aiortc calls addRemoteCandidate(None). aioice 0.12.1 keeps
        # checking pairs until all admitted lookups finish, even after EOC.
        await asyncio.sleep(0)
        if job.done():
            return await job

    async def stop():
        jobs = list(pending)
        for job in jobs:
            job.cancel()
        if jobs:
            await asyncio.gather(*jobs, return_exceptions=True)
        await native_stop()

    transport.addRemoteCandidate = add
    transport.stop = stop
