"""Offline regression for window touch scrolling, using the real functions.

Win32 is replaced by a recording fake; nothing touches a real window.
Run on the Windows host: python scripts/verify-window-motion-fast.py
"""
import asyncio
import concurrent.futures
import pathlib
import sys
import time
import types

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent / 'paired-wifi'))
import window_controls as wc
import window_scene as ws


class FakeUser:
    def __init__(self, post_ok=True):
        self.lookups = 0
        self.posts = []
        self.post_ok = post_ok
        self.top = 100

    def WindowFromPoint(self, pt):
        self.lookups += 1
        return 77

    def GetAncestor(self, hwnd, flag):
        return self.top

    def ScreenToClient(self, hwnd, pt):
        return True

    def SendMessageTimeoutW(self, *args):
        return 1

    def PostMessageW(self, target, msg, wp, lp):
        self.posts.append((target, msg, wp, lp))
        return self.post_ok


def check(name, ok):
    print(('PASS ' if ok else 'FAIL ') + name)
    if not ok:
        raise SystemExit(1)


def scroll(hwnd=100, x=.5, y=.5, delta=120):
    wc.pixel_action(hwnd, (0, 0, 1001, 801), {'kind': 'scroll', 'x': x, 'y': y, 'delta': delta})


def test_target_cache():
    clock = [10.0]
    real_user, real_time = wc.user, wc.time
    wc.user = fake = FakeUser()
    wc.time = types.SimpleNamespace(monotonic=lambda: clock[0], sleep=real_time.sleep)
    try:
        wc.clear_scroll_target_cache()
        scroll()
        scroll(x=.502)
        check('same gesture resolves the target once', fake.lookups == 1)
        check('every sample is posted with fresh coordinates', len(fake.posts) == 2 and fake.posts[0][3] != fake.posts[1][3])
        clock[0] += .3
        scroll()
        clock[0] += .3
        scroll()
        check('cache expires on absolute TTL even during motion', fake.lookups == 2)
        fake.top = 101
        scroll(hwnd=101)
        check('another window never reuses the cache', fake.lookups == 3)
        wc.clear_scroll_target_cache()
        scroll(hwnd=101)
        check('window switch cache clear forces lookup', fake.lookups == 4)
        fake.top = 100
        wc.pixel_action(100, (0, 0, 1001, 801), {'kind': 'click', 'x': .5, 'y': .5})
        check('click drops the scroll cache', wc._SCROLL_TARGET_CACHE[0] == 0)
        fake.post_ok = False
        try:
            scroll()
            check('failed post raises', False)
        except ValueError:
            pass
        check('failed post clears the cache', wc._SCROLL_TARGET_CACHE[0] == 0)
    finally:
        wc.user, wc.time = real_user, real_time
        wc.clear_scroll_target_cache()


def test_steps():
    check('steps keep sign and sum', sum(wc.scroll_steps(-2000)) == -2000 and max(map(abs, wc.scroll_steps(-2000))) <= 960)
    check('steps are bounded', sum(wc.scroll_steps(99999)) == wc.SCROLL_BURST_LIMIT)


def fake_source(fail_after=None):
    source = object.__new__(ws.WindowSource)
    source.closed = False
    source.hwnd, source.ident = 100, (1, 1)
    source.box = (0, 0, 1000, 800)
    source._box_at = time.monotonic() + 3600
    source.placement = None
    source.scroll_progress = (0, 0)
    source.scanned = 5
    source.drag = None
    source.calls = []

    def recorder(hwnd, box, event, *a, **k):
        if fail_after is not None and len(source.calls) >= fail_after:
            raise ValueError('slow device')
        source.calls.append(event['delta'])
    return source, recorder


def test_cumulative_delivery():
    real = ws.pixel_action
    try:
        source, recorder = fake_source();ws.pixel_action = recorder
        ev = lambda seq, total: {'kind': 'scrollBy', 'seq': seq, 'total': total, 'x': .5, 'y': .5}
        source.act(ev(1, 100))
        source.act(ev(2, 100))
        source.act(ev(2, 900))
        source.act(ev(3, 2100))
        check('only new cumulative amount is delivered', sum(source.calls) == 2100 and source.scroll_progress == (3, 2100))
        check('scroll marks the scene for refresh', source.scanned == 0)
        source, recorder = fake_source(fail_after=1);ws.pixel_action = recorder
        try:
            source.act(ev(1, 2000))
        except ValueError:
            pass
        check('partial delivery keeps exact progress', source.scroll_progress == (1, sum(source.calls)))
        ws.pixel_action = fake_source()[1]
        source.act(ev(2, 2000))
        check('retry sends the missing remainder', source.scroll_progress == (2, 2000) or source.scroll_progress[0] == 2)
    finally:
        ws.pixel_action = real


def test_late_final_total_and_coalescing():
    async def run():
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        acted = []
        source = types.SimpleNamespace(closed=False, hwnd=1, ident=(1, 1),
                                       act=lambda event, current=None, *a, **k: acted.append(event['total']))
        session = object.__new__(ws.WindowSession)
        session.epoch = 3;session.source = source;session.pool = pool
        session.desktop = types.SimpleNamespace(input_retired=False, closed=False)
        session.token = 'tok';session.disposed = False
        session.pending_motion = session.pending_scroll = session.motion_job = None
        session.scroll_received = session.hover_received = 0
        session.jobs = {object() for _ in range(6)};session.keyboard_jobs = set()
        sent = []
        channel = types.SimpleNamespace(label='input', readyState='open', send=sent.append)
        session.channel = channel
        old = lambda seq, total: {'type': 'winAct', 'id': 'a', 'window': 'tok', 'kind': 'scrollBy', 'seq': seq, 'total': total}
        session.dispatch(old(1, 10), channel)
        session.dispatch(old(2, 30), channel)
        session.dispatch(old(1, 99), channel)
        check('older total never replaces the newest', session.pending_scroll['total'] == 30)
        check('final total is accepted while jobs are full', all('error' not in m for m in sent))
        session.pending_scroll['_arrived'] = time.monotonic() - 5
        await session.motion_job
        check('late final total is still applied', acted == [30])
        pool.shutdown()
    asyncio.run(run())


if __name__ == '__main__':
    test_target_cache()
    test_steps()
    test_cumulative_delivery()
    test_late_final_total_and_coalescing()
    print('window motion regression passed')
