"""Check Windows input ordering under every permutation of a short touchpad drag."""
import asyncio
import itertools
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / 'paired-wifi'))
from pad_host import ACK, ACTION, ACTION_V2, CHECK, MOTION_V2, PING, PONG, SHORT, SNAPSHOT, SUPERSEDED, UnorderedPadInput


class Cursor:
    def __init__(self):
        self.x = self.wheel = 0
        self.edges = []

    def submit(self, event, complete):
        kind = event['type']
        if kind == 'relative':
            self.x = event['totalX'] if 'totalX' in event else self.x + event['dx']
        elif kind == 'wheel':
            self.wheel += event['delta']
        elif kind == 'button':
            self.edges.append((event['down'], self.x, self.wheel))
        elif kind == 'release':
            self.edges.append(('release', self.x, self.wheel))
        if event.get('id'):
            complete(event['id'], None)


async def main():
    packets = (
        MOTION_V2.pack(SNAPSHOT, 1, 0, 4, 0, 10),
        ACTION_V2.pack(ACTION, 2, 1, 6, 0, 10, 0, 1),
        MOTION_V2.pack(SNAPSHOT, 3, 1, 10, 0, 16),
        ACTION_V2.pack(ACTION, 4, 2, 12, 0, 20, 0, 0),
        MOTION_V2.pack(SNAPSHOT, 5, 2, 14, 0, 22),
    )
    for order in itertools.permutations(packets):
        sink, replies, closed = Cursor(), [], []
        protocol = UnorderedPadInput(sink, 'test', lambda data: replies.append(SHORT.unpack(data)), lambda: closed.append(True))
        for packet in order:
            protocol.receive(packet)
            protocol.receive(packet)
        protocol.receive(SHORT.pack(PING, 61))
        assert replies == [(PONG, 61)]
        await asyncio.sleep(0)
        assert not closed and sink.edges == [(True, 6, 10), (False, 12, 20)]
        assert (sink.x, sink.wheel) == (14, 22) and not protocol.motion and not protocol.actions
        assert replies.count((ACK, 2)) == replies.count((ACK, 4)) == 1
        protocol.receive(SHORT.pack(CHECK, 3))
        await asyncio.sleep(0)
        assert replies.count((ACK, 3)) == 1 and (sink.x, sink.wheel) == (14, 22)
        protocol.receive(ACTION_V2.pack(ACTION, 6, 3, 14, 0, 22, 255, 0))
        assert sink.edges[-1] == ('release', 14, 22)
        protocol.receive(MOTION_V2.pack(SNAPSHOT, 7, 72, 999, 0, 0))
        assert closed == [True] and sink.x == 14
    sink,replies=Cursor(),[]
    pad=UnorderedPadInput(sink,'test',lambda data:replies.append(SHORT.unpack(data)),lambda:None)
    for seq in (1,33,33,1,65):
        pad.receive(MOTION_V2.pack(SNAPSHOT,seq,1,seq,0,0))
    pad.receive(ACTION_V2.pack(ACTION,2,1,0,0,0,0,1))
    await asyncio.sleep(0)
    assert replies.count((SUPERSEDED,1))==replies.count((SUPERSEDED,33))==1
    assert (ACK,1) not in replies and (ACK,33) not in replies
    assert replies.count((ACK,65))==replies.count((ACK,2))==1
    print('120 drag delivery orders passed with duplicate packets, independent heartbeats, releases and bounded buffering.')


if __name__ == '__main__':
    asyncio.run(main())
