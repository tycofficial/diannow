"""Offline lid/session transition tests. Never start a real Windows listener."""
import asyncio
import ctypes
from pathlib import Path
import struct
import sys
import threading
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent / 'paired-wifi'))
import lid_guard as lid


def check_payloads():
    for value in (0, 1):
        assert lid._lid_value(lid._LID + struct.pack('<II', 4, value)) is bool(value)
    for payload in (b'', b'\0' * 24, lid._LID + struct.pack('<II', 4, 2),
                    lid._LID + struct.pack('<II', 3, 0), lid._LID + b'\0' * 7):
        assert lid._lid_value(payload) is None
    info = lambda level, sid, state, flags: struct.pack('<I4xIII', level, sid, state, flags)
    assert lid._unlocked_info(info(1, 4, 0, 1), 4)
    for invalid in (b'', info(1, 4, 0, 1)[:19], info(2, 4, 0, 1), info(1, 4, 0, 0),
                    info(1, 4, 0, 0xFFFFFFFF), info(1, 4, 4, 1), info(1, 8, 0, 1)):
        assert not lid._unlocked_info(invalid, 4)


def check_edges():
    quiet = False
    guard = lid.LidGuard(lambda: quiet, lambda: None)
    calls = []

    def lock():
        # Even a rejected asynchronous request cannot let an old controller in.
        calls.append((guard.mode, guard.lid_open))
        return False

    assert guard.mode == 'blocked' and guard.locked and guard.epoch == 0
    guard._session(True)
    assert guard.mode == 'view' and guard.lid_open is None
    guard._lid_event(True, lock)
    guard._lid_event(True, lock)
    assert guard.mode == 'view' and not calls
    guard._lid_event(False, lock)
    assert guard.mode == 'full' and guard.lid_open is False
    guard._lid_event(True, lock)
    assert guard.mode == 'view' and not calls
    quiet = True
    guard._lid_event(True, lock)
    assert not calls
    guard._lid_event(False, lock)
    before = guard.epoch
    for spurious in (False, None, 2, 'open'):
        guard._lid_event(spurious, lock)
    assert guard.epoch == before and guard.mode == 'full'
    guard._lid_event(True, lock)
    assert calls == [('blocked', True)] and guard.locked and guard.epoch == before + 1
    guard._lid_event(True, lock)
    guard._session(True)  # Default desktop alone is not an unlock notification.
    guard._lid_event(False, lock)
    assert guard.locked and len(calls) == 1
    guard._session(False, lid._WTS_LOCK)
    guard._session(False, lid._WTS_UNLOCK)
    assert guard.locked  # Unlock announced but secure desktop still active.
    guard._session(True)
    assert guard.mode == 'full'
    guard._lid_event(True, lock)
    assert guard.locked and len(calls) == 2
    guard._session(False, lid._WTS_LOCK)
    guard._session(True, lid._WTS_UNLOCK)
    assert guard.mode == 'view' and not guard.locked
    guard._session(False)
    assert guard.mode == 'blocked'
    guard._session(True)
    assert guard.mode == 'view'
    guard._lid_event(False, lock)
    assert guard.mode == 'full'
    guard.close()
    guard._lid_event(True, lock)
    assert guard.locked and len(calls) == 2


async def check_dispatch():
    loop = asyncio.get_running_loop()
    owner = threading.get_ident()
    threads = []
    notified = asyncio.Event()
    locks = Mock(return_value=True)
    reached = threading.Event()

    def changed():
        threads.append(threading.get_ident())
        notified.set()

    def fake_pump(guard):
        assert threading.get_ident() != owner
        guard._session(True)
        guard._lid_event(False, locks)  # Registration may first report closed.
        assert not locks.called
        guard._lid_event(True, locks)
        reached.set()
        guard._stop.wait(3)

    guard = lid.LidGuard(lambda: True, changed)
    with patch.object(lid, '_pump', side_effect=fake_pump) as pump:
        guard.start()
        guard.start()
        try:
            await asyncio.wait_for(notified.wait(), 2)
            assert await loop.run_in_executor(None, reached.wait, 2)
            assert threads and set(threads) == {owner}
            assert guard.mode == 'blocked' and guard.locked and guard.lid_open is True
            locks.assert_called_once_with()
            pump.assert_called_once()
        finally:
            guard.close()
            guard.close()
        assert not guard._thread.is_alive()
        before = len(threads)
        await asyncio.sleep(0)
        assert len(threads) == before


if __name__ == '__main__':
    # Ensure any accidental access to native Windows functions fails the test.
    with patch.object(ctypes, 'WinDLL', create=True, side_effect=AssertionError('native calls forbidden')) as api:
        check_payloads()
        check_edges()
        asyncio.run(check_dispatch())
        api.assert_not_called()
    print('PASS: synthetic lid edges, session identity, blocked-before-lock, authenticated unlock, read-only/full and loop ownership')
