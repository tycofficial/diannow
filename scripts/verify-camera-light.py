"""Offline checks only. Never create a real window or access a device."""
import asyncio
from contextlib import ExitStack
from pathlib import Path
import sys
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent / 'paired-wifi'))
import camera_light as light


def verify_coordinates():
    for previous, current, expected in ((-3, 2, True), (None, 2, True), (None, 1, False)):
        user = Mock()
        user.SetThreadDpiAwarenessContext.return_value = previous
        user.GetAwarenessFromDpiAwarenessContext.return_value = current
        with ExitStack() as stack:
            assert light._physical_coordinates(user, stack) is expected
        user.SetProcessDpiAwarenessContext.assert_not_called()
        if previous:
            user.SetThreadDpiAwarenessContext.assert_called_with(previous)


def verify_panel():
    laptop = NS(target=NS(technology=0x80000000), source='panel')
    clone = NS(target=NS(technology=5), source='clone')
    workspace = NS(target=NS(technology=16), source='workspace')
    active = {1: clone, 2: laptop, 3: workspace}
    desktop = NS(interactive_desktop=lambda: True)
    bounds = (-1920, 0, 1920, 1080)
    ccd = NS(paths=lambda: None, active_paths=lambda s: active,
             target_model=lambda t: (t is not laptop.target,),
             source_bounds=lambda s, p: bounds if p is not workspace else (0, 0, 3840, 2160),
             name=lambda p, _: NS(name=p), monitor_instance=lambda p: 'device')
    assert light._panel(ccd, desktop) == ('device', bounds, 'panel', False)
    for configuration in ({1: clone, 2: workspace}, {1: laptop, 2: laptop}):
        active = configuration
        try:
            light._panel(ccd, desktop)
        except RuntimeError:
            continue
        raise AssertionError('Must reject missing or ambiguous physical panels')
    assert light._hdr_white(12, 480) == 6
    assert light._hdr_white(0, 480) is None and light._hdr_white(12, 0) is None
    ramp = [light._fade(i*light.FADE/20) for i in range(21)]
    assert ramp == sorted(ramp) and ramp[0] == 0 and ramp[-1] == 1


def verify_brightness():
    for old, manual, expected in ((37, None, [100, 37]), (100, None, []), (10, 26, [100])):
        values = [old]
        control = NS(read=lambda: values[-1], set=values.append)
        end = NS(is_set=lambda: False, wait=lambda _: True)

        def report(ok):
            assert ok
            if manual:
                values.append(manual)
            raise BrokenPipeError  # rendering child died

        try:
            light._hold_brightness(control, end, report)
        except BrokenPipeError:
            pass
        assert values[1:] == expected + ([manual] if manual else [])
    control = NS(read=lambda: 25, set=Mock())
    light._hold_brightness(control, NS(is_set=lambda: True), Mock())
    control.set.assert_not_called()


def verify_window():
    panel = ('device', (0, 0, 1920, 1080), 'internal', False)
    for exit_mode in ('esc', 'click', 'timeout', 'eof', 'lid'):
        user = Mock()
        user.IsWindowVisible.return_value = True
        elapsed = [0]
        closed = [False]
        helper, ready, maximum = Mock(), Mock(), Mock()
        ready.is_set.return_value = maximum.is_set.return_value = True
        end = NS(is_set=lambda: closed[0], set=lambda: closed.__setitem__(0, True))

        def tick(_):
            elapsed[0] += 1
            if elapsed[0] == 3 and exit_mode == 'eof':
                end.set()
            assert elapsed[0] <= 5

        def peek(msg, *_):
            if exit_mode == 'click' and elapsed[0] >= 3:
                msg._obj.message = 0x201
                return True
            return False

        end.wait = tick
        user.PeekMessageW.side_effect = peek
        user.GetAsyncKeyState.side_effect = lambda key: 0x8000 if exit_mode == 'esc' and elapsed[0] >= 3 else 0
        current = lambda: None if elapsed[0] >= 3 and exit_mode == 'lid' else panel
        draw, report = Mock(), Mock()
        with patch.object(light, '_surface', return_value=NS(value=1)), \
             patch.object(light, '_hdr_renderer', return_value=None), \
             patch.object(light, '_gdi_fill', return_value=draw), \
             patch.object(light, '_current_panel', current), \
             patch.object(light, '_start_guard', return_value=(helper, ready, maximum)), \
             patch.object(light.time, 'monotonic', lambda: elapsed[0]), \
             patch.object(light, '_report', report), patch.object(light, 'LIMIT', 4), \
             ExitStack() as stack:
            light._frame_loop(user, panel, end, stack)
        assert report.call_args.args[0] == 'on' and 'SDR' in report.call_args.args[1]
        assert draw.call_args.args == (1.,)
        assert elapsed[0] == (4 if exit_mode == 'timeout' else 3)
        helper.stdin.close.assert_called_once()
        helper.wait.assert_called_once()


async def verify_host():
    lightbox = light.CameraLight()
    messages = []
    callback = lambda state, detail: messages.append(state)
    ready = asyncio.Event()
    child = NS(stdin=Mock(), stdout=NS(readline=AsyncMock(return_value=b'["on","SDR"]\n')),
               wait=AsyncMock(return_value=0), returncode=0)
    child.stdin.close.side_effect = ready.set
    child.wait.side_effect = lambda: 0
    with patch.object(light.asyncio, 'create_subprocess_exec', new_callable=AsyncMock) as spawn:
        spawn.return_value = child
        assert not lightbox.active
        lightbox.start(callback)
        lightbox.stop()
        await lightbox._worker
        spawn.assert_not_called()
        lightbox.start(callback)
        lightbox.start(callback)
        await lightbox._worker
        assert messages == ['starting', 'off', 'starting', 'on', 'off']
        assert ready.is_set() and not lightbox.active
        spawn.assert_called_once()
        child.stdin.write.assert_called_once_with(b'light\n')
        child.stdout.readline.return_value = b''
        lightbox.start(callback)
        await lightbox._worker
        assert messages[-2:] == ['starting', 'error'] and not lightbox.active


verify_coordinates()
verify_panel()
verify_brightness()
verify_window()
asyncio.run(verify_host())
print('Camera light panel isolation, SDR/HDR, fade, exits, brightness restoration and host lifecycle verified with mocks.')
