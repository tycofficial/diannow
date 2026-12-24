"""Offline Windows regression test for grouped file uploads."""
import asyncio
from datetime import datetime
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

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
                assert folder.parent == inbox.inbox()
                assert folder.name.startswith('2026-12-24 21-07-09 · 3 个文件')
                if index == 1:
                    assert folder not in folders
                    folders.add(folder)
                    current = folder
                assert folder == current and saved['name'] not in files
                files[saved['name']] = data
            assert {f.name: f.read_bytes() for f in folder.iterdir()} == files
        single = await wire.upload('single.txt', b'legacy')
        assert (inbox.inbox() / single['name']).read_bytes() == b'legacy'
        (inbox.inbox()/'desktop.ini').write_text('theme')
        other=inbox.inbox()/'private'
        other.mkdir()
        (other/'excluded.txt').write_text('not available')
        wire.post(type='list')
        listing=await wire.expect('list')
        assert [e['name'] for e in listing['files']]==['single.txt']
        assert {e['name'] for e in listing['folders']}=={f.name for f in folders}
        batch=listing['folders'][0]
        wire.post(type='list',batch=batch['id'])
        page=await wire.expect('list')
        assert len(page['files'])==3 and not page['more'] and page['folder']==batch['name']
        for item in page['files']:
            path,meta=session.available[item['id']]
            assert path.parent.name==batch['name']
            with inbox.open_download(path,meta['size']) as source:
                assert source.read()==path.read_bytes()
        try:
            inbox.open_download(other/'excluded.txt',13)
            raise AssertionError('unexpected directory access')
        except ValueError:
            pass
        for i in range(32):
            (inbox.inbox()/batch['name']/str(i)).write_bytes(b'')
        wire.post(type='list',batch=batch['id'])
        page=await wire.expect('list')
        assert len(page['files'])==32 and page['more']
        wire.post(type='list',batch=batch['id'],offset=32)
        page=await wire.expect('list')
        assert len(page['files'])==3 and not page['more']
        await wire.upload('unfinished.txt',b'saved',batchCount=2,batchIndex=1)
        wire.post(type='upload', name='invalid.txt', size=0, batchCount=3, batchIndex=2)
        await wire.expect('error')
        await asyncio.wait_for(session.task, 5)
        assert wire.readyState == 'closed'
        assert any(f.name.endswith('（未完成）') and (f/'unfinished.txt').is_file() for f in inbox.inbox().iterdir())
        assert not list(root.rglob('invalid.txt')) and not list(root.rglob('*.part'))
    finally:
        session.task.cancel()
        await asyncio.gather(session.task, return_exceptions=True)


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as directory, patch('file_transfer.datetime') as clock:
        clock.now.return_value = datetime(2026, 12, 24, 21, 7, 9)
        asyncio.run(verify(Path(directory).resolve()))
    print('Grouped uploads, duplicates, empty files, legacy and invalid sequence passed.')
