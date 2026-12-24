"""Offline Windows regression test for grouped file uploads."""
import asyncio
import json
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent / 'paired-wifi'))
from file_transfer import DesktopFiles, FileChannel


class Wire:
    def __init__(self):
        self.readyState = 'open'
        self.handlers = {}
        self.events = asyncio.Queue()

    def on(self, name, handler):
        self.handlers[name] = handler

    def send(self, message):
        self.events.put_nowait(json.loads(message))

    def close(self):
        self.readyState = 'closed'

    async def expect(self, kind):
        event = await asyncio.wait_for(self.events.get(), 5)
        assert event['type'] == kind, event
        return event

    def post(self, **item):
        self.handlers['message'](json.dumps(item))

    async def upload(self, name, data, **batch):
        self.post(type='upload', name=name, size=len(data), **batch)
        ready = await self.expect('ready')
        if data:
            self.handlers['message'](data)
        self.post(type='finish')
        saved = await self.expect('saved')
        if batch:
            assert ready['folder'] == saved['folder']
        return saved


async def verify(root):
    inbox = DesktopFiles(root, notify=lambda _: None)
    wire = Wire()
    session = FileChannel(wire, inbox)
    try:
        folders = set()
        for payload in (b'first', b'second'):
            files = {}
            for index, data in enumerate((payload, b'', payload + b'3'), 1):
                saved = await wire.upload('重复.txt', data, batchCount=3, batchIndex=index)
                folder = inbox.inbox() / saved['folder']
                assert folder.parent == inbox.inbox() and '3' in folder.name
                if index == 1:
                    assert folder not in folders
                    folders.add(folder)
                    current = folder
                assert folder == current and saved['name'] not in files
                files[saved['name']] = data
            assert {f.name: f.read_bytes() for f in folder.iterdir()} == files
        single = await wire.upload('single.txt', b'legacy')
        assert (inbox.inbox() / single['name']).read_bytes() == b'legacy'
        wire.post(type='upload', name='invalid.txt', size=0, batchCount=3, batchIndex=2)
        await wire.expect('error')
        await asyncio.wait_for(session.task, 5)
        assert wire.readyState == 'closed'
        assert not list(root.rglob('invalid.txt')) and not list(root.rglob('*.part'))
    finally:
        session.task.cancel()
        await asyncio.gather(session.task, return_exceptions=True)


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as directory:
        asyncio.run(verify(Path(directory).resolve()))
    print('Grouped uploads, duplicates, empty files, legacy and invalid sequence passed.')
