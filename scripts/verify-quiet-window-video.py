"""Offline checks for connection-scoped quiet output. No native window or device is opened."""
import asyncio
import json
from pathlib import Path
import sys
from threading import Lock
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent / 'paired-wifi'))
import window_scene as scene
import window_viewport as viewport


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    async def sleep(self, delay):
        assert 0 < delay < .5
        self.now += delay

    async def wait(self, waiter, timeout):
        waiter.close()
        await self.sleep(timeout)
        raise TimeoutError


def sample(width, height):
    return SimpleNamespace(latest=np.zeros((height, width, 4), dtype=np.uint8),
                           lock=Lock(), serial=1, captured=.01, closed=False,
                           placement=SimpleNamespace(quality='4k', source_fps=120, target_fps=120))


def sizes():
    for value, limits in (('480', (854, 480)), ('576', (1024, 576)), ('1080', (1920, 1080)), ('1440', (2560, 1440)), ('4k', (854, 480))):
        for width, height in [(3840, 2160), (2160, 3840), (5600, 700), (931, 1911),
                              (877, 877), (321, 171), (311, 512), (11, 7), (638, 1840)]:
            size = viewport.rendition_size(width, height, '4k', quiet_quality=value)
            x, y = size
            assert max(size) <= limits[0] and min(size) <= limits[1]
            assert x <= width and y <= height and not (x % 2 or y % 2)
            assert abs(x * height - y * width) <= 2 * max(width, height)
            assert scene.tile_size(width, height, value) == size
            if width == 3840:
                assert size == limits
            if height == 3840:
                assert size == limits[::-1]
    assert scene.tile_size(1920, 1080) == (1024, 576)
    assert viewport.rendition_size(3840, 2160, '4k') == (3840, 2160)


async def still_and_pacing():
    clock = Clock()
    source = sample(1080, 1920)
    stream = viewport.NativeWindowFrames(relayed=True, clock=clock)
    stream.quiet_quality = '480'
    stream.attach(source)
    with patch.object(asyncio, 'wait_for', clock.wait):
        for quality, expected in [('480', (480, 854, 15)), ('1440', (1080, 1920, 15)),
                                  ('480', (480, 854, 15)), (None, (1080, 1920, 120))]:
            stream.quiet_quality = quality
            stream.wake()
            assert stream.expected_profile() == (*expected, False)
            frame = await stream.next_frame(source)
            assert (frame.width, frame.height, frame.opaque['fps']) == expected
            if stream.fresh_frames + stream.repeated_frames > 1:
                assert frame.opaque['windowRefresh'] and not frame.opaque['windowFresh']
        assert source.placement.quality == '4k' and source.placement.target_fps == 120
        assert source.latest.shape == (1920, 1080, 4)

        # The limit must hold even when source_fps metadata is absent, a fresh
        # frame is requested repeatedly or another window replaces this one.
        stream.relayed = False
        stream.quiet_quality = '480'
        source = sample(128, 64)
        del source.placement.source_fps
        stream.attach(source)
        previous = clock.now
        for index in range(32):
            if index in (3, 8):
                stream.attach(None)
                source = sample(66, 148)
                stream.attach(source)
                assert stream.quiet_quality == '480'
            if index == 20:
                stream.quiet_quality = '1440'
            source.serial += 1
            source.captured = clock.now
            stream.request_refresh(source)
            frame = await stream.next_frame(source)
            assert frame.opaque['fps'] == 15
            assert clock.now - previous >= 1 / 15 - 1e-9
            previous = clock.now
        source.placement.target_fps = 10
        source.serial += 1
        frame = await stream.next_frame(source)
        assert frame.opaque['fps'] == 10 and clock.now - previous >= .1 - 1e-9

        # A 120 Hz source must actually deliver the negotiated cadence, not
        # just advertise the new rate while the old 15 fps timer keeps running.
        for rate, hz in ((60, 120), (120, 120), (120, 60), (30, 120), (15, 120)):
            stream.quiet_fps = rate
            source = sample(128, 64)
            source.placement.source_fps = source.placement.target_fps = hz
            stream.attach(source)
            expected = min(rate, hz)
            assert stream.expected_profile() == (128, 64, expected, True)
            for _ in range(8):
                previous = clock.now
                source.serial += 1
                source.captured = clock.now
                frame = await stream.next_frame(source)
                assert frame.opaque['windowFresh'] and frame.opaque['fps'] == expected
                assert abs(clock.now - previous - 1 / expected) < 1e-9


async def detach_during_resize():
    stream = viewport.NativeWindowFrames()
    source = sample(960, 540)
    stream.quiet_quality = '480'
    stream.attach(source)
    started = asyncio.Event()
    blocked = asyncio.Event()
    old_buffers = []

    async def resizing(*args, dst, **kw):
        old_buffers.append(dst)
        started.set()
        await blocked.wait()
        return dst

    with patch.object(asyncio, 'to_thread', resizing):
        reader = asyncio.create_task(stream.next_frame(source))
        await asyncio.wait_for(started.wait(), 1)
        stream.attach(None)
        assert await asyncio.wait_for(reader, .75) is None
        assert stream.fresh_frames == 0 and stream.scaled is None
        assert not any(item is old_buffers[0] for item in stream._scale_pool)
        # Normal sender cancellation must propagate, including during resize.
        stream.attach(source)
        started.clear()
        reader = asyncio.create_task(stream.next_frame(source))
        await asyncio.wait_for(started.wait(), 1)
        reader.cancel()
        try:
            await reader
        except asyncio.CancelledError:
            pass
        else:
            raise AssertionError('sender cancellation swallowed during resize')
        finally:
            blocked.set()
            stream.attach(None)


async def concurrent_resize():
    # A high-quality resize finishes after a downgrade. Never hand that
    # intermediate frame to the encoder, including for a static capture.
    stream = viewport.NativeWindowFrames()
    source = sample(2576, 1449)
    stream.quiet_quality = '1440'
    stream.attach(source)
    attempted = []

    async def delayed_resize(function, pixels, size, *, dst, interpolation):
        attempted.append(size)
        if len(attempted) == 1:
            stream.quiet_quality = '480'
            stream.wake()
        else:
            dst.fill(73)
        return dst

    with patch.object(asyncio, 'to_thread', delayed_resize):
        frame = await stream.next_frame(source)
    assert attempted == [(2560, 1440), (854, 480)]
    assert (frame.width, frame.height) == (854, 480)
    assert frame.to_ndarray()[0, 0, 0] == 73 and stream.fresh_frames == 1

    # The quality can remain unchanged during a rate downgrade.
    stream.quiet_fps = 120
    source.serial += 1

    async def lower_rate(function, pixels, size, *, dst, interpolation):
        stream.quiet_fps = 15
        stream.wake()
        dst.fill(74)
        return dst

    with patch.object(asyncio, 'to_thread', lower_rate):
        frame = await stream.next_frame(source)
    assert frame.opaque['fps'] == 15, 'A completed resize must respect a concurrent fps downgrade'


async def selection_and_fit():
    frame_stream = viewport.NativeWindowFrames()
    frame_stream.quiet_quality = '480'
    replies, layouts = [], []
    channel = SimpleNamespace(label='input', readyState='open', send=lambda text: replies.append(json.loads(text)))
    session = scene.WindowSession.__new__(scene.WindowSession)
    session.__dict__.update(desktop=SimpleNamespace(), stream=frame_stream, disposed=False,
                            busy=False, jobs=set(), epoch=2, source=None, detach=lambda: None)

    async def inline(fn, *args):
        return fn(*args)

    session.run = inline
    placement = SimpleNamespace(quality='4k', output='virtual', target_fps=120, fit_owner=False,
                                monitor_size=(3840, 2160), fitted_window_size=(3840, 2160),
                                resize=lambda *args, **kwargs: layouts.append((args, kwargs)))
    source = SimpleNamespace(placement=placement, latest=SimpleNamespace(shape=(2160, 3840, 4)), lock=Lock())
    with patch.object(viewport, 'WindowPlacement', return_value=placement), \
         patch.object(scene, 'windows', return_value={'x': (1, 'id', 'Mock')}), \
         patch.object(scene, 'restore_if_minimized'), patch.object(scene, 'open_selected_window', return_value=source):
        for action, profile, expected in [('winSelect', '480', [854, 480]), ('winFit', '1440', [2560, 1440]),
                                          ('winFit', '480', [854, 480]), ('winSelect', '480', [854, 480])]:
            frame_stream.quiet_quality = profile
            request = dict(type=action, id='request', key='x', renderProtocol=3, quality='4k',
                           width=3840, height=2160, fps=120, quiet_quality='1440',
                           window=getattr(session, 'token', ''))
            assert session.dispatch(request, channel)
            await asyncio.gather(*session.jobs)
            reply = replies[-1]
            assert reply['targetFps'] == 15 and reply['size'] == expected
            assert reply['windowSize'] == [3840, 2160] and reply['fitOwner'] is False
            assert layouts[-1] == ((3840, 2160, '4k'), {'fps': 120, 'match_aspect': False})
    assert frame_stream.quiet_quality == '480'
    assert placement.target_fps == 120 and placement.quality == '4k'


async def tile_path():
    source = scene.WindowSource.__new__(scene.WindowSource)
    source.__dict__.update(hwnd=1, ident='fake', closed=False, lock=Lock(), latest=np.zeros((540, 960, 4), np.uint8),
                           placement=None, tree=SimpleNamespace(scan=lambda *_: {}), nodes={}, sent_nodes={},
                           hashes={}, pending=[], size=None, box=None, serial=1, processed=-1, model={}, scanned=0)
    with patch.object(scene, 'identity', return_value='fake'), patch.object(scene, 'bounds', return_value=(1, 2, 960, 540)):
        full = source.changes('1440')
        assert full['size'] == (960, 540)
        reduced = source.changes('480')
        assert reduced['size'] == (854, 480) and reduced['source'] == (960, 540)
        for x, y, w, h, _ in reduced['tiles']:
            assert x + w <= 854 and y + h <= 480
        assert source.changes(None)['size'] == (960, 540)

    # No NativeWindowFrames instance: old clients must still obey the
    # authenticated session's limit, even during an in-flight downgrade.
    clock = Clock()
    channel = SimpleNamespace(readyState='open', bufferedAmount=0)
    session = scene.WindowSession.__new__(scene.WindowSession)
    session.__dict__.update(desktop=SimpleNamespace(quiet_quality='1440', quiet_revision=1), stream=None, source=source,
                            channel=channel, render_target=None, separate=False, epoch=1, token='t',
                            seq=0, consumed=0, _last_tile_at=-float('inf'))
    times = []
    assert session.output_info(source)['targetFps'] == 15

    async def run(fn, quality):
        if quality == '1440':
            session.desktop.quiet_quality = '480'
            session.desktop.quiet_revision = 2
            return {'size': (960, 540)}
        if session.desktop.quiet_revision == 2:
            # Two quick changes can end on the same limit. This result is still stale.
            session.desktop.quiet_revision = 4
            return {'size': (960, 540)}
        source.size = (854, 480)
        return {'size': source.size}

    def send(value):
        assert value['size'] == (854, 480) and value['quietRevision'] == 4
        times.append(clock.now)
        session.consumed = value['seq']
        if len(times) == 18:
            channel.readyState = 'closed'

    session.run, session.send = run, send
    with patch.object(scene, 'time', SimpleNamespace(perf_counter=clock)), patch.object(asyncio, 'sleep', clock.sleep):
        for rate, hz, expected in ((None, 120, 15), (60, 120, 60), (120, 120, 120), (120, 60, 60)):
            times.clear()
            channel.readyState = 'open'
            if rate is not None:
                session.desktop.quiet_fps = rate
                source.placement = SimpleNamespace(target_fps=hz)
            await session.push(1)
            assert len(times) == 18
            assert all(abs(b - a - 1 / expected) < 1e-9 for a, b in zip(times, times[1:]))


async def idle_recovery():
    source=scene.WindowSource.__new__(scene.WindowSource)
    source.__dict__.update(vars(sample(100,100)),hwnd=123,ident=(1,2))
    source.latest[:,:,3]=255  # opaque black, not a transparent transition frame
    channel=SimpleNamespace(readyState='open')
    session=scene.WindowSession.__new__(scene.WindowSession)
    session.__dict__.update(source=source,epoch=1,channel=channel,_allowed=lambda:True)
    clock=Clock()
    paints,renews=[],[]
    async def worker(callback,*args):
        callback(*args)
    def renew():
        renews.append(clock.now)
        if len(renews)==1:raise OSError('transient')
        source.serial+=1
        source.captured=clock.now
    async def tick(interval):
        clock.now+=interval
        if 14<clock.now<23:
            source.serial+=1
            source.captured=clock.now
        if clock.now>29:
            session.epoch+=1
    source.renew_capture=renew
    session.run=worker
    with patch.object(scene,'time',SimpleNamespace(perf_counter=clock)), \
            patch.object(scene,'identity',return_value=source.ident), \
            patch.object(scene,'request_paint',side_effect=lambda *_:paints.append(clock.now)), \
            patch.object(scene,'reveal_window',side_effect=AssertionError), \
            patch.object(scene.asyncio,'sleep',tick):
        await session.watch_native(1)
    assert 1.5<=paints[0]<=2.1 and len(renews)==3, (paints,renews)
    assert 3.5<=renews[0]<=4.2 and 8.5<=renews[1]<=10 and 26<=renews[2]<28,renews


async def main():
    sizes()
    await idle_recovery()
    await still_and_pacing()
    await concurrent_resize()
    await detach_during_resize()
    await selection_and_fit()
    await tile_path()
    print('PASS: offline quiet 480p/1440p window limits, cadence, profile changes, fit, replacement and tile fallback.')


if __name__ == '__main__':
    asyncio.run(main())
