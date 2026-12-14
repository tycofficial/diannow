"""Verify fast datagram drains yield cooperatively and stuck queues back off."""
import asyncio
from types import SimpleNamespace
from unittest.mock import patch

from turn_flow_control import (install_turn_flow_control, UDP_VIDEO_HIGH, UDP_VIDEO_LOW,
                               DATAGRAM_YIELD_LIMIT)


class Writer(asyncio.DatagramTransport):
    def __init__(self, drain_after=None):
        self.queued = UDP_VIDEO_HIGH
        self.closing = False
        self.reads = 0
        self.drain_after = drain_after

    def get_write_buffer_size(self):
        self.reads += 1
        if self.drain_after is not None and self.reads > self.drain_after:
            self.queued = 0
        return self.queued

    def is_closing(self):
        return self.closing


def candidate(writer):
    return SimpleNamespace(protocol=SimpleNamespace(transport=writer),
                           local_candidate=SimpleNamespace(type='host'),
                           remote_candidate=SimpleNamespace(type='host'))


def channel(writer):
    written = []
    connection = SimpleNamespace(_nominated={1: candidate(writer)}, _closed=False, turn_transport='udp')

    async def enqueue(data):
        written.append(data)

    dtls = SimpleNamespace(transport=SimpleNamespace(_connection=connection), state='connected',
                           _send_rtp=enqueue, _send_data=enqueue)
    return dtls, connection, written, install_turn_flow_control(dtls, [102])


def recorder():
    delays = []
    real = asyncio.sleep

    async def sleep(delay, *args):
        delays.append(delay)
        await real(delay, *args)

    return delays, sleep


VIDEO = bytes([128, 102, 1]) + bytes(1000)


async def send_primary(dtls):
    # No registered sender: unknown callers count as primary.
    await asyncio.wait_for(dtls._send_rtp(VIDEO), 1)


async def main():
    # Quick drain: no positive delay may be used.
    writer = Writer(drain_after=5)
    dtls, _, written, state = channel(writer)
    delays, sleep = recorder()
    with patch('asyncio.sleep', sleep):
        await send_primary(dtls)
    assert written == [VIDEO]
    assert delays and all(d == 0 for d in delays), delays
    assert state['udpWaits'] == 1 and state['udpYields'] > 0 and state['udpBackoffs'] == 0

    # Stuck queue: bounded yields, then timed backoff, never dropped.
    writer = Writer()
    dtls, _, written, state = channel(writer)
    delays, sleep = recorder()
    with patch('asyncio.sleep', sleep):
        task = asyncio.create_task(dtls._send_rtp(VIDEO))
        await asyncio.sleep(.03)
        assert not task.done() and not written
        writer.queued = UDP_VIDEO_LOW
        await asyncio.wait_for(task, 1)
    assert written == [VIDEO]
    assert state['udpYields'] <= DATAGRAM_YIELD_LIMIT
    assert state['udpBackoffs'] > 0 and .002 in delays
    # Backoff phase must not busy-poll: reads stay far below an unbounded spin.
    assert writer.reads < 200, writer.reads

    # Writer replacement during the yield phase is re-selected and honoured.
    old, new = Writer(), Writer(drain_after=0)
    new.queued = 0
    dtls, connection, written, state = channel(old)
    task = asyncio.create_task(dtls._send_rtp(VIDEO))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert not task.done()
    connection._nominated[1] = candidate(new)
    await asyncio.wait_for(task, 1)
    assert written == [VIDEO]

    # Closing during the yield phase is detected, with no frame written.
    writer = Writer()
    dtls, _, written, state = channel(writer)
    task = asyncio.create_task(dtls._send_rtp(VIDEO))
    await asyncio.sleep(0)
    writer.closing = True
    try:
        await asyncio.wait_for(task, 1)
    except ConnectionError:
        pass
    else:
        raise AssertionError('closing writer must raise')
    assert not written
    print('Verified cooperative drain without positive sleeps, bounded yields, '
          'timed backoff for stuck queues, writer replacement and close checks.')


if __name__ == '__main__':
    asyncio.run(main())
