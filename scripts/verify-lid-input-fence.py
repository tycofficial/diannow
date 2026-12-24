"""Lid transitions must revoke old WebRTC input, even while a worker is busy.
All Windows input, touch, focus and WebRTC adapters are simulated.
"""
import asyncio
from pathlib import Path
from queue import Queue
import sys
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent / 'paired-wifi'))
import remote_input as ri
import pad_host as pad


class Touch:
    active = False

    def apply(self, event):
        self.active = True
        trace.append(('touch', event['phase']))

    def release(self, cancel):
        if self.active:
            trace.append(('cancel', cancel))
            self.active = False


trace = []
physical = set()
windows = SimpleNamespace(
    GetAsyncKeyState=lambda key: 0x8000 if key in physical else 0,
    GetForegroundWindow=lambda: 0, GetCursorPos=lambda _: False,
    MapVirtualKeyW=lambda vk, _: vk,
    SetCursorPos=lambda *xy: trace.append(('cursor', xy)),
    SetForegroundWindow=lambda hwnd: trace.append(('focus', hwnd)),
)


def collect(batch):
    for item in batch:
        if item.type == 1:
            trace.append(('key', item.ki.wScan, item.ki.dwFlags))
        else:
            trace.append(('mouse', item.mi.dwFlags))
    return len(batch)


def assert_denied(call):
    try:
        call()
    except PermissionError:
        return
    raise AssertionError('input accepted after permission was revoked')


def check_worker():
    grant = True
    stream = ri.RemoteInput()
    stream.access_allowed = lambda: grant
    stream.enabled = True
    done = Queue()
    stream.on_result = lambda seq, result: done.put((seq, result))
    try:
        # Do not adopt or release a key or button already down on the laptop.
        physical.update([65, 1])
        for value in (True, False):
            stream.apply(dict(type='keyState', code='KeyA', down=value))
            stream.apply(dict(type='button', button=0, down=value))
        assert not trace
        physical.clear()

        stream.apply(dict(type='keyState', code='KeyB', down=True))
        stream.apply(dict(type='button', button=0, down=True))
        stream.apply(dict(type='touch', phase='down', x=.1, y=.2))
        assert trace == [('key', 66, 8), ('mouse', 2), ('touch', 'down')]
        trace.clear()
        stream.window_drag_restore = (23, 45)
        with stream.state_lock:
            for seq, event in enumerate([
                dict(type='text', text='禁止'),
                dict(type='button', button=1, down=True),
                dict(type='keyState', code='KeyC', down=True),
                dict(type='touch', phase='move', x=.5, y=.5),
                dict(type='wheel', delta=100),
                dict(type='relative', dx=10, dy=0),
            ], 1):
                stream.submit(dict(event, id=seq))
            grant = False
            stream.submit(dict(type='key', key='F1', id=7))
            assert done.get(timeout=2) == (7, ri.ACCESS_ERROR)
            grant = True  # no pre-denial action can run on a new grant
            stream.submit(dict(type='relative', dx=0, dy=0, id=8))
        for seq in range(1, 7):
            assert done.get(timeout=3) == (seq, ri.ACCESS_ERROR)
        assert done.get(timeout=3) == (8, None)
        assert trace == [('cancel', True), ('mouse', 4), ('key', 66, 10)], trace
        assert not stream.pressed and not stream.buttons and not stream.touch_owner

        # A revocation on the Windows thread stops the next Unicode unit.
        trace.clear()
        def revoke(batch):
            nonlocal grant
            grant = False
            return collect(batch)
        with patch.object(ri, 'emit', revoke):
            stream.submit(dict(type='text', id=9, text='甲乙丙'))
            assert done.get(timeout=3) == (9, ri.ACCESS_ERROR)
        assert trace == [('key', ord('甲'), 4), ('key', ord('甲'), 6)], trace
        trace.clear()
        assert_denied(lambda: stream.apply_window_key(dict(code='KeyD', down=True), 'remote', lambda: None))
        assert_denied(lambda: stream.click_visible_window(1, 1, 1, lambda: True))
        assert_denied(lambda: stream.start_visible_drag(1, 1, 1, lambda: True))
        assert_denied(lambda: stream.apply(dict(type='touch', phase='down', x=.1, y=.2)))
        assert_denied(lambda: stream.insert_text('锁定'))
        stream.access_allowed = lambda: 1/0
        stream.submit(dict(type='wheel', delta=20, id=10))
        assert done.get(timeout=2) == (10, ri.ACCESS_ERROR)
        assert not trace
    finally:
        stream.close()
        stream.close()
        stream.thread.join(2)
        assert not stream.thread.is_alive()

    # Windows can refuse even an owned key-up after moving to the lock
    # screen. The retired worker must not retry it in the next session.
    stream = ri.RemoteInput()
    stream.enabled = True
    stream.apply(dict(type='keyState', code='KeyC', down=True))
    with patch.object(ri, 'emit', side_effect=OSError('secure desktop')):
        stream.close()
    stream.thread.join(2)
    assert not stream.thread.is_alive() and stream.error == 'secure desktop'
    trace.clear()


class Events:
    def __init__(self):
        self.callbacks = {}

    def on(self, name, callback=None):
        if callback is None:
            return lambda cb: self.on(name, cb)
        self.callbacks.setdefault(name, []).append(callback)
        return callback

    def dispatch(self, name, *args):
        for cb in self.callbacks.get(name, ()):
            cb(*args)


class Channel(Events):
    label = 'pad'
    ordered = True
    readyState = 'open'

    def close(self):
        self.readyState = 'closed'
        self.dispatch('close')


class Peer(Events):
    connectionState = 'new'
    localDescription = SimpleNamespace(sdp='local')

    async def setRemoteDescription(self, desc):
        self.dispatch('remote')

    async def createAnswer(self):
        return self.localDescription

    async def setLocalDescription(self, answer):
        pass

    async def close(self):
        self.connectionState = 'closed'
        self.dispatch('connectionstatechange')


async def check_pad():
    enabled = False
    seen = []
    host = pad.PadHost(apps=SimpleNamespace(dispatch=lambda *args: seen.append('app')))
    host.access_allowed = lambda: enabled
    desc = dict(sdp='m=application 9')
    async def denied():
        try:
            await host.answer('pad', desc, [])
        except PermissionError:
            return
        raise AssertionError('revoked touchpad answer')
    with patch.object(pad, 'new_peer') as create, patch.object(pad, 'enable_deferred_mdns'), patch.object(pad, 'install_turn_fast_path'):
        host.prepare([])
        await denied()
        create.assert_not_called()
        enabled = True
        pc = create.return_value = Peer()
        def revoke():
            nonlocal enabled
            enabled = False
        pc.on('remote', revoke)
        await denied()
        assert pc.connectionState == 'closed' and not host.sessions

        enabled = True
        pc = create.return_value = Peer()
        await host.answer('pad', desc, [])
        enabled = False
        refused = Channel()
        pc.dispatch('datachannel', refused)
        assert refused.readyState == 'closed' and host.input is None
        enabled = True
        channel = Channel()
        pc.dispatch('datachannel', channel)
        stream = host.input
        assert stream.enabled and stream.access_allowed()
        stream.submit = lambda *args: seen.append('move')
        move = pad.POINT.pack(pad.MOVE, 15, 3, 5)
        channel.dispatch('message', move)
        channel.dispatch('message', '{}')
        assert seen == ['move', 'app']
        seen.clear()
        enabled = False
        channel.dispatch('message', move)
        channel.dispatch('message', '{}')
        assert not seen and not stream.access_allowed()
        await host.close_all()
        assert host.input is None and not stream.running and not host.sessions
        enabled = True
        pc = create.return_value = Peer()
        await host.answer('pad', desc, [])
        new = Channel()
        new.readyState = 'connecting'
        pc.dispatch('datachannel', new)
        assert host.input is not stream and not host.input.enabled
        channel.dispatch('message', move)
        assert not seen
        enabled = False
        new.dispatch('open')
        assert new.readyState == 'closed' and not host.input.enabled
        await host.close_all()


if __name__ == '__main__':
    with patch.object(ri, 'user32', windows), patch.object(ri, 'NativeTouch', Touch), patch.object(ri, 'emit', collect):
        check_worker()
        asyncio.run(check_pad())
    print('Lid guard: stale queue, held controls, interrupted text, physical keys, touchpad revocation and reconnect passed with simulated I/O.')
