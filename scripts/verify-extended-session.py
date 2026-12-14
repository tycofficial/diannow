"""Simulated dual-session verification for extended desktop integration.

No real Windows displays, DXGI capture, SendInput, filesystem, or network calls.
"""
import asyncio
from collections import deque
import json
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace

import numpy as np

SCRIPTS_DIR = Path(__file__).resolve().parent
PAIRED_DIR = SCRIPTS_DIR / 'paired-wifi'
for path in (str(SCRIPTS_DIR), str(PAIRED_DIR)):
    if path not in sys.path:
        sys.path.insert(0, path)

from extended_session import ExtendedSession
import remote_input as remote_input_mod
from rtc_agent import (
    DesktopCaptureUnavailable,
    DesktopSession,
    DesktopTrack,
    SharedFrameSource,
)


DEFAULT_DISPLAY = {
    'name': r'\\.\DISPLAY1',
    'title': 'Primary Physical',
    'virtual': False,
    'primary': True,
    'attached': True,
    'bounds': [0, 0, 1920, 1080],
    'refresh': 60,
}

EXT_DISPLAYS = {
    'ext-1': {
        'name': r'\\.\DISPLAY2',
        'title': 'Virtual Extended 1',
        'virtual': True,
        'independent': True,
        'primary': False,
        'attached': True,
        'bounds': [1920, 0, 2560, 1440],
        'refresh': 120,
    },
    'ext-2': {
        'name': r'\\.\DISPLAY3',
        'title': 'Virtual Extended 2',
        'virtual': True,
        'independent': True,
        'primary': False,
        'attached': True,
        'bounds': [4480, 0, 3840, 2160],
        'refresh': 60,
    },
}


class FakePool:
    def __init__(self):
        self.lock = threading.Lock()
        self.leases = {}  # owner -> (screen_id, quality, display)
        self.placed = []
        self.claim_log = []
        self.release_log = []
        self.claim_gate = None
        self.fail_next_claim = None
        self.active_claims = 0
        self.max_concurrent_claims = 0

    def inventory(self, owner):
        with self.lock:
            result = []
            for sid, disp in EXT_DISPLAYS.items():
                holder = next((o for o, (s, _, _) in self.leases.items() if s == sid), None)
                result.append({
                    'id': sid,
                    'name': disp['name'],
                    'width': disp['bounds'][2],
                    'height': disp['bounds'][3],
                    'refresh': disp['refresh'],
                    'mine': holder == owner,
                    'busy': holder is not None and holder != owner,
                })
            return result

    def claim(self, owner, screen_id, quality):
        if self.claim_gate is not None:
            self.claim_gate.wait(timeout=3.0)
        with self.lock:
            self.active_claims += 1
            self.max_concurrent_claims = max(self.max_concurrent_claims, self.active_claims)
        try:
            if self.fail_next_claim is not None:
                err = self.fail_next_claim
                self.fail_next_claim = None
                raise RuntimeError(err)
            with self.lock:
                self.claim_log.append((owner, screen_id, quality))
                if quality not in ('2k', '4k'):
                    raise ValueError('清晰度无效')
                if screen_id == '':
                    # Auto-pick first free screen (or already held by owner)
                    chosen = next(
                        (
                            sid for sid in EXT_DISPLAYS
                            if all(o == owner or s != sid for o, (s, _, _) in self.leases.items())
                        ),
                        None,
                    )
                    if chosen is None:
                        raise RuntimeError('没有可用的扩展屏')
                else:
                    if screen_id not in EXT_DISPLAYS:
                        raise RuntimeError('指定的扩展屏不存在')
                    holder = next((o for o, (s, _, _) in self.leases.items() if s == screen_id), None)
                    if holder is not None and holder != owner:
                        raise RuntimeError('扩展屏正被其他设备使用')
                    chosen = screen_id
                disp = dict(EXT_DISPLAYS[chosen])
                disp['bounds'] = list(disp['bounds'])
                self.leases[owner] = (chosen, quality, disp)
                return dict(disp)
        finally:
            with self.lock:
                self.active_claims -= 1

    def release(self, owner):
        with self.lock:
            self.release_log.append(owner)
            self.leases.pop(owner, None)

    def reserved_names(self):
        with self.lock:
            return {disp['name'] for _, _, disp in self.leases.values()}

    def place_app(self, owner, window_key):
        with self.lock:
            if owner not in self.leases:
                raise RuntimeError('未占用扩展屏')
            self.placed.append((owner, window_key))


class FakeRawCamera:
    def __init__(self, display, *, pixel_value=42, fail_frames=False, frame_gate=None):
        self.display = display
        self.pixel_value = pixel_value
        self.fail_frames = fail_frames
        self.frame_gate = frame_gate
        self.is_capturing = False
        self.is_released = False
        self.started_fps = []
        self.stopped = 0
        self.released = 0
        self.counter = 0

    def start(self, target_fps=60, video_mode=True):
        if self.is_released:
            raise RuntimeError('camera already released')
        self.is_capturing = True
        self.started_fps.append(target_fps)

    def get_latest_frame(self, **kwargs):
        if not self.is_capturing or self.is_released:
            return None
        if self.frame_gate is not None:
            self.frame_gate.wait(timeout=3.0)
        if self.fail_frames:
            return None
        self.counter += 1
        w, h = 64, 36
        frame = np.full((h, w, 4), self.pixel_value, dtype=np.uint8)
        if kwargs.get('with_timestamp'):
            return frame, self.counter
        return frame

    def stop(self):
        self.is_capturing = False
        self.stopped += 1

    def release(self):
        self.is_capturing = False
        self.is_released = True
        self.released += 1


class FakeInput:
    def __init__(self):
        self.bounds = None
        self.strict_bounds_guard = False
        self.touch = SimpleNamespace(bounds=None)
        self.native_touch = True
        self.error = None
        self.enabled = False
        self.running = True
        self.submitted = []
        self.discarded = []
        self.released = []
        self.disabled_count = 0
        self.cursor_point = None  # (x, y) in virtual desktop coordinates
        self.foreground_rect = None  # (left, top, right, bottom) of foreground window

    def submit(self, event, callback=None):
        if not self.enabled:
            return
        self.submitted.append(dict(event))
        if callback and event.get('id'):
            callback(event['id'], None)

    def discard_owner_input(self, owner):
        self.discarded.append(owner)

    def release_owner(self, owner, forget=True):
        self.released.append((owner, forget))

    def disable(self):
        self.enabled = False
        self.disabled_count += 1

    def cursor(self):
        if not self.bounds:
            return None
        left, top, width, height = self.bounds
        px, py = self.cursor_point if self.cursor_point is not None else (left + width // 2, top + height // 2)
        return {
            'x': max(0.0, min(1.0, (px - left) / max(1, width - 1))),
            'y': max(0.0, min(1.0, (py - top) / max(1, height - 1))),
            'visible': left <= px < left + width and top <= py < top + height,
        }

    def check_foreground_guard(self):
        if not self.strict_bounds_guard:
            return None
        if not self.bounds or not self.foreground_rect:
            return '请先点选此扩展屏内的窗口'
        l, t, r, b = self.foreground_rect
        if r <= l or b <= t:
            return '请先点选此扩展屏内的窗口'
        cx, cy = (l + r) / 2, (t + b) / 2
        left, top, width, height = self.bounds
        if left <= cx < left + width and top <= cy < top + height:
            return None
        return '请先点选此扩展屏内的窗口'


class FakeChannel:
    def __init__(self, label='input', ordered=True, ready_state='open'):
        self.label = label
        self.ordered = ordered
        self.readyState = ready_state
        self.sent = []

    def send(self, data):
        if self.readyState != 'open':
            raise RuntimeError('channel closed')
        self.sent.append(json.loads(data))


class FakePipeline:
    def __init__(self):
        self.invalidations = 0

    def invalidate(self):
        self.invalidations += 1


class FakeEncoder:
    def __init__(self):
        self.shared_stream = SimpleNamespace(encoder=SimpleNamespace(recent_encode_ms=1.2))
        self.shared_key = ('old',)
        self.shared_pool = object()
        self.ready_pictures = deque([('stale', 1, False)])
        self.keyframe_requests = 0
        self.recent_encode_ms = 2.5

    def require_keyframe(self):
        self.keyframe_requests += 1


class FakeSender:
    def __init__(self):
        self._encoded_pipeline = FakePipeline()
        self._RTCRtpSender__encoder = FakeEncoder()
        self.keyframes = 0

    def _send_keyframe(self):
        self.keyframes += 1


class FakeApps:
    def __init__(self):
        self.received = []

    def dispatch(self, event, owner, reply):
        if event.get('type') != 'appOpen':
            return False
        self.received.append((owner, dict(event)))
        req_id = event.get('id')

        async def work():
            await asyncio.sleep(0.01)
            body = {'type': 'appsReply', 'id': req_id, 'opened': 'Notepad'}
            if event.get('trackWindow') is True:
                body['windowKey'] = 'win-42'
            reply(body)

        asyncio.create_task(work())
        return True


class FakeOwner:
    def __init__(self, pool):
        self.display = dict(DEFAULT_DISPLAY)
        self.source_width = self.display['bounds'][2]
        self.source_height = self.display['bounds'][3]
        self.refresh = self.display['refresh']
        self.camera = FakeRawCamera(self.display, pixel_value=10)
        self.camera.start(60)
        self.frame_source = SharedFrameSource(self.camera, 60, hardware=True)
        self.input = FakeInput()
        self.input.bounds = tuple(self.display['bounds'])
        self.input.touch.bounds = self.input.bounds
        self.input.enabled = True
        self.sessions = []
        self.closed = False
        self.display_changing = False
        self.capture_ready_rate = 60
        self.capture_job = None
        self.wifi_apps = FakeApps()
        self.extended_pool = pool
        self.audio_router = SimpleNamespace(
            microphone_routed=False,
            ready=False,
            error=None,
            microphone_ready=False,
            shared_microphone=None,
            set_microphone=lambda *a: None,
        )
        self.display_switch_calls = []

        async def fake_request(owner_id, event, current_display):
            self.display_switch_calls.append((owner_id, dict(event)))
            return {'type': 'displayAck', 'requestId': event.get('requestId'), 'stage': 'applied'}

        self.display_switch = SimpleNamespace(
            request=fake_request,
            claim_restart=lambda *a: False,
            forget_owner=lambda *a: None,
        )

    def has_extended_sessions(self):
        return any(
            not s.closed and getattr(getattr(s, 'extended_session', None), 'blocks_display_switch', False)
            for s in self.sessions
        )

    def has_reserved_extended_displays(self):
        return bool(self.extended_pool.reserved_names())

    def wanted_capture_rate(self):
        wanted = max(
            (
                getattr(s.track, 'fps', 0)
                for s in self.sessions
                if not s.closed
                and s.video_enabled
                and not getattr(getattr(s, 'extended_session', None), 'uses_own_capture', False)
                and getattr(s.pc, 'connectionState', None) not in ('disconnected', 'failed', 'closed')
            ),
            default=0,
        )
        return min(120, self.refresh, wanted)

    def update_capture_tracks(self):
        ready = self.capture_ready_rate > 0 and not self.closed and not self.display_changing
        for session in self.sessions:
            if session.track is not None:
                active = session.pc is not None and session.pc.connectionState == 'connected'
                ext = getattr(session, 'extended_session', None)
                if ext is not None and ext.uses_own_capture:
                    session.track.set_streaming(ext.capture_ready and not session.closed and session.video_enabled and active)
                else:
                    session.track.set_streaming(ready and not session.closed and session.video_enabled and active)

    def update_capture_demand(self, *, immediate=False):
        self.update_capture_tracks()
        return None

    def update_input_state(self):
        if any(s.pc and s.pc.connectionState == 'connected' for s in self.sessions):
            self.input.enabled = True
        else:
            self.input.disable()


def make_session(owner, session_id):
    session = DesktopSession(owner, session_id=session_id)
    session.pc = SimpleNamespace(connectionState='connected', close=lambda: asyncio.sleep(0))
    session.requested_quality = '1440'
    session.requested_fps = 120
    session.track = DesktopTrack(
        owner.camera,
        1920,
        1080,
        60,
        session_id=session_id,
        frame_source=owner.frame_source,
        fixed_profile=True,
    )
    session.track.share_video = True
    session.video_sender = FakeSender()
    owner.sessions.append(session)
    return session


async def wait_reply(channel, req_id, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for item in channel.sent:
            if item.get('type') == 'appsReply' and item.get('id') == req_id:
                return item
        await asyncio.sleep(0.01)
    raise AssertionError(f'Timed out waiting for appsReply id={req_id}; got={channel.sent}')


def assert_only_handoff_releases(events, expected_owners=None):
    """Strictly allow only switch-to-extended release events; reject any leaked input."""
    for ev in events:
        assert isinstance(ev, dict), f'Unexpected non-dict event in default input: {ev!r}'
        assert ev.get('type') == 'release', f'Leaked non-release event to default input: {ev!r}'
        assert set(ev.keys()) == {'type', '_owner'}, f'Unexpected fields on handoff release: {ev!r}'
    if expected_owners is not None:
        assert [ev['_owner'] for ev in events] == list(expected_owners), (
            f'Unexpected handoff release owners: {[ev["_owner"] for ev in events]!r} != {list(expected_owners)!r}'
        )


def verify_remote_input_runtime_guard():
    """Pure-simulation runtime guard and concurrent isolation test on real RemoteInput."""
    primary_rect = (100, 100, 900, 700)        # center (500, 400) -> Primary [0, 0, 1920, 1080]
    ext1_rect = (1912, -8, 4488, 1448)         # maximized DWM border, center (3200, 720) -> ext-1 [1920, 0, 2560, 1440]
    ext2_rect = (4600, 100, 6000, 1000)        # center (5300, 550) -> ext-2 [4480, 0, 3840, 2160]
    minimized_rect = (-32000, -32000, -31840, -31972)

    state_lock = threading.Lock()
    sim = {
        'fg_hwnd': 101,
        'rects': {101: primary_rect, 202: ext1_rect, 303: ext2_rect, 404: minimized_rect},
        'cursor': (500, 400),
        'set_fg_calls': [],
        'emitted': [],
        'on_emit': None,
    }

    class FakeTouch:
        def __init__(self, api=None):
            self.bounds = None
            self.active = False

        def apply(self, event):
            self.active = event.get('phase') not in ('up', 'cancel')

        def release(self, cancel=False):
            self.active = False

    class FakeUser32:
        def GetForegroundWindow(self):
            with state_lock:
                return sim['fg_hwnd']

        def SetForegroundWindow(self, hwnd):
            with state_lock:
                sim['set_fg_calls'].append(hwnd)
                sim['fg_hwnd'] = hwnd
            return 1

        def GetAncestor(self, hwnd, flag):
            return hwnd

        def GetWindowRect(self, hwnd, rect_ptr):
            with state_lock:
                box = sim['rects'].get(hwnd)
            if box is None:
                return 0
            rect = rect_ptr._obj
            rect.left, rect.top, rect.right, rect.bottom = box
            return 1

        def GetCursorPos(self, point_ptr):
            with state_lock:
                pos = sim['cursor']
            if pos is None:
                return 0
            pt = point_ptr._obj
            pt.x, pt.y = pos
            return 1

        def SetCursorPos(self, x, y):
            with state_lock:
                sim['cursor'] = (int(x), int(y))
            return 1

        def GetSystemMetrics(self, metric):
            return {76: 0, 77: 0, 78: 8320, 79: 2160}[metric]

        def WindowFromPoint(self, point):
            with state_lock:
                for hwnd, (l, t, r, b) in sim['rects'].items():
                    if l <= point.x < r and t <= point.y < b:
                        return hwnd
            return 0

        def MapVirtualKeyW(self, vk, mode):
            return vk

        def VkKeyScanW(self, ch):
            if 'a' <= ch <= 'z':
                return ord(ch.upper())
            if 'A' <= ch <= 'Z':
                return ord(ch) | (1 << 8)
            return -1

        def GetKeyState(self, vk):
            return 0

    def fake_emit(inputs):
        if not inputs:
            return 0
        with state_lock:
            for item in inputs:
                if item.type == 0:
                    flags = item.mi.dwFlags
                    if (flags & 0x8001) == 0x8001:
                        px = round(item.mi.dx * (8320 - 1) / 65535)
                        py = round(item.mi.dy * (2160 - 1) / 65535)
                        sim['cursor'] = (px, py)
                    sim['emitted'].append(('mouse', flags, sim['cursor'], sim['fg_hwnd'], item.mi.mouseData, threading.current_thread().name))
                elif item.type == 1:
                    sim['emitted'].append(('key', item.ki.dwFlags, item.ki.wScan, sim['fg_hwnd'], threading.current_thread().name))
            hook = sim['on_emit']
        if hook is not None:
            hook(inputs)
        return len(inputs)

    orig_user32 = remote_input_mod.user32
    orig_emit = remote_input_mod.emit
    orig_elevated = remote_input_mod.elevated_window
    orig_touch = remote_input_mod.NativeTouch
    instances = []

    def stop_input(inp):
        inp.running = False
        try:
            inp.events.put_nowait(({'type': inp._reset_queue, '_inputEpoch': -1}, None))
        except Exception:
            pass
        if inp.thread.is_alive():
            inp.thread.join(timeout=1.0)

    try:
        remote_input_mod.user32 = FakeUser32()
        remote_input_mod.emit = fake_emit
        remote_input_mod.elevated_window = lambda hwnd: False
        remote_input_mod.NativeTouch = FakeTouch

        primary_inp = remote_input_mod.RemoteInput()
        ext1_inp = remote_input_mod.RemoteInput()
        ext2_inp = remote_input_mod.RemoteInput()
        instances.extend([primary_inp, ext1_inp, ext2_inp])

        primary_inp.bounds = tuple(DEFAULT_DISPLAY['bounds'])
        primary_inp.enabled = True
        assert primary_inp.strict_bounds_guard is False

        ext1_inp.bounds = tuple(EXT_DISPLAYS['ext-1']['bounds'])
        ext1_inp.strict_bounds_guard = True
        ext1_inp.text_char_delay = 0.002
        ext1_inp.text_repeat_delay = 0.004
        ext1_inp.enabled = True

        ext2_inp.bounds = tuple(EXT_DISPLAYS['ext-2']['bounds'])
        ext2_inp.strict_bounds_guard = True
        ext2_inp.text_char_delay = 0.002
        ext2_inp.text_repeat_delay = 0.004
        ext2_inp.enabled = True

        # 1. Foreground on primary -> ext-1 rejects key, keyState down, plain text, draft text
        sim['fg_hwnd'] = 101
        sim['emitted'].clear()
        sim['set_fg_calls'].clear()
        for ev in (
            {'type': 'key', 'key': 'A', '_owner': 'a'},
            {'type': 'keyState', 'code': 'KeyA', 'down': True, '_owner': 'a'},
            {'type': 'text', 'text': 'hi', '_owner': 'a'},
            {'type': 'text', 'text': 'x', '_owner': 'a'},
            {'type': 'text', 'draft': 1, 'offset': 0, 'final': True, 'text': 'ab', '_owner': 'a'},
        ):
            try:
                ext1_inp.apply(ev)
                raise AssertionError(f'Expected foreground guard rejection for {ev}')
            except PermissionError as err:
                assert str(err) == '请先点选此扩展屏内的窗口', f'Unexpected error: {err}'
        assert sim['emitted'] == [], f'Rejected events must not emit: {sim["emitted"]}'
        assert sim['set_fg_calls'] == [], 'Extended guard must never steal global focus'

        # Minimized foreground window -> also rejected
        sim['fg_hwnd'] = 404
        try:
            ext1_inp.apply({'type': 'key', 'key': 'A', '_owner': 'a'})
            raise AssertionError('Expected minimized foreground window rejection')
        except PermissionError as err:
            assert str(err) == '请先点选此扩展屏内的窗口'

        # 2. Foreground maximized on ext-1 (DWM border) -> allowed on ext-1, rejected on ext-2
        sim['fg_hwnd'] = 202
        ext1_inp.apply({'type': 'keyState', 'code': 'KeyA', 'down': True, '_owner': 'a'})
        ext1_inp.apply({'type': 'text', 'text': 'ok', '_owner': 'a'})
        ext1_inp.apply({'type': 'text', 'draft': 1, 'offset': 0, 'final': True, 'text': 'd1', '_owner': 'a'})
        assert len(sim['emitted']) > 0
        try:
            ext2_inp.apply({'type': 'key', 'key': 'B', '_owner': 'b'})
            raise AssertionError('Expected ext-2 to reject key when foreground is on ext-1')
        except PermissionError as err:
            assert str(err) == '请先点选此扩展屏内的窗口'

        # 3. Foreground moves to ext-2 -> ext-1 STILL allows keyState up & release (return held keys/buttons)
        sim['fg_hwnd'] = 303
        before_rel = len(sim['emitted'])
        ext1_inp.apply({'type': 'keyState', 'code': 'KeyA', 'down': False, '_owner': 'a'})
        assert len(sim['emitted']) == before_rel + 1
        assert 65 not in ext1_inp.pressed
        ext1_inp.apply({'type': 'release', '_owner': 'a'})

        # 4. Wheel & coordinate-less click protection on extended screen
        sim['cursor'] = (500, 400)  # on primary, outside ext-1
        sim['emitted'].clear()
        for ev in (
            {'type': 'button', 'button': 0, 'down': True, '_owner': 'a'},
            {'type': 'wheel', 'delta': 120, '_owner': 'a'},
            {'type': 'wheelStream', 'seq': 1, 'total': 120, '_owner': 'a'},
        ):
            try:
                ext1_inp.apply(ev)
                raise AssertionError(f'Expected cursor-out-of-bounds rejection for {ev}')
            except PermissionError as err:
                assert str(err) == '指针不在当前扩展屏内'
        assert sim['emitted'] == []

        # Wheel with coordinates: same (0.5, 0.5) twice after cursor moved to ext-2 must still move back to ext-1
        ext1_inp.apply({'type': 'wheel', 'delta': 120, 'x': 0.5, 'y': 0.5, '_owner': 'a'})
        sim['cursor'] = (5000, 500)  # moved to ext-2 by another device
        sim['emitted'].clear()
        sim['set_fg_calls'].clear()
        ext1_inp.apply({'type': 'wheel', 'delta': 120, 'x': 0.5, 'y': 0.5, '_owner': 'a'})
        wheel_events = [e for e in sim['emitted'] if e[0] == 'mouse' and (e[1] & 0x0800)]
        assert len(wheel_events) == 1
        wx, wy = wheel_events[0][2]
        assert 1920 <= wx < 4480 and 0 <= wy < 1440, f'Wheel landed outside ext-1: {(wx, wy)}'
        assert sim['set_fg_calls'] == [], 'Extended wheel must not call SetForegroundWindow'

        # Button down with coordinates on ext-1 -> lands in ext-1, does not call SetForegroundWindow;
        # then cursor moves to primary -> button up STILL releases cleanly
        sim['emitted'].clear()
        sim['set_fg_calls'].clear()
        ext1_inp.apply({'type': 'button', 'button': 0, 'down': True, 'x': 0.5, 'y': 0.5, '_owner': 'a'})
        assert sim['set_fg_calls'] == [], 'Extended click must not call SetForegroundWindow'
        sim['cursor'] = (500, 400)
        ext1_inp.apply({'type': 'button', 'button': 0, 'down': False, '_owner': 'a'})
        assert 0 not in ext1_inp.buttons

        # 5. Primary screen (strict_bounds_guard=False) completely unaffected even when foreground/cursor on ext-2
        sim['fg_hwnd'] = 303
        sim['cursor'] = (5000, 500)
        sim['emitted'].clear()
        primary_inp.apply({'type': 'key', 'key': 'A', '_owner': 'p'})
        primary_inp.apply({'type': 'text', 'text': 'hi', '_owner': 'p'})
        primary_inp.apply({'type': 'wheel', 'delta': 120, '_owner': 'p'})
        assert len(sim['emitted']) >= 3

        # 6. Concurrent mid-text focus switch: ext-1 typing stops immediately when focus switches to ext-2
        sim['fg_hwnd'] = 202
        sim['emitted'].clear()
        emitted_before_switch = 0

        def switch_fg_after_first_char(inputs):
            nonlocal emitted_before_switch
            emitted_before_switch += 1
            if emitted_before_switch == 1:
                with state_lock:
                    sim['fg_hwnd'] = 303

        sim['on_emit'] = switch_fg_after_first_char
        try:
            ext1_inp.apply({'type': 'text', 'text': 'abcd', '_owner': 'a'})
            raise AssertionError('Expected mid-text foreground switch to abort remaining chars')
        except PermissionError as err:
            assert str(err) == '请先点选此扩展屏内的窗口'
        finally:
            sim['on_emit'] = None
        leaked_to_ext2 = [e for e in sim['emitted'] if e[0] == 'key' and e[3] == 303]
        assert leaked_to_ext2 == [], f'Characters leaked after focus switched to ext-2: {leaked_to_ext2}'
        assert len(sim['emitted']) == 2  # only 1 char (down + up) emitted while fg was 202

        # 7. Concurrent two-device clicks: atomic move+click never lands on the other screen
        sim['emitted'].clear()
        errors = []

        def spam_clicks(inp, owner_name, bounds):
            left, top, width, height = bounds
            try:
                for i in range(15):
                    inp.apply({'type': 'button', 'button': 0, 'down': True, 'x': 0.5, 'y': 0.5, 'seq': i + 1, '_owner': owner_name})
                    inp.apply({'type': 'button', 'button': 0, 'down': False, '_owner': owner_name})
            except Exception as err:
                errors.append(err)

        t1 = threading.Thread(target=spam_clicks, name='ext1-worker', args=(ext1_inp, 'a', EXT_DISPLAYS['ext-1']['bounds']))
        t2 = threading.Thread(target=spam_clicks, name='ext2-worker', args=(ext2_inp, 'b', EXT_DISPLAYS['ext-2']['bounds']))
        t1.start()
        t2.start()
        t1.join(timeout=5.0)
        t2.join(timeout=5.0)
        assert not errors, f'Concurrent click errors: {errors}'
        left_downs = [e for e in sim['emitted'] if e[0] == 'mouse' and (e[1] & 2)]
        assert len(left_downs) == 30
        for _, _, (cx, cy), _, _, worker in left_downs:
            if worker == 'ext1-worker':
                assert 1920 <= cx < 4480 and 0 <= cy < 1440, f'ext-1 click misrouted to {(cx, cy)}'
            else:
                assert worker == 'ext2-worker'
                assert 4480 <= cx < 8320 and 0 <= cy < 2160, f'ext-2 click misrouted to {(cx, cy)}'
    finally:
        for inp in instances:
            stop_input(inp)
        remote_input_mod.user32 = orig_user32
        remote_input_mod.emit = orig_emit
        remote_input_mod.elevated_window = orig_elevated
        remote_input_mod.NativeTouch = orig_touch


async def verify_all():
    pool = FakePool()
    owner = FakeOwner(pool)
    created_cameras = []
    created_inputs = []

    def fake_open_capture(display):
        pixel = 111 if display['name'] == EXT_DISPLAYS['ext-1']['name'] else 222
        cam = FakeRawCamera(display, pixel_value=pixel)
        created_cameras.append(cam)
        return cam

    def fake_input_factory():
        inp = FakeInput()
        created_inputs.append(inp)
        return inp

    session_a = make_session(owner, 'sess-a')
    session_b = make_session(owner, 'sess-b')
    ext_a = ExtendedSession(
        session_a,
        pool=pool,
        open_capture_fn=fake_open_capture,
        input_factory=fake_input_factory,
        start_timeout=2.0,
    )
    ext_b = ExtendedSession(
        session_b,
        pool=pool,
        open_capture_fn=fake_open_capture,
        input_factory=fake_input_factory,
        start_timeout=2.0,
    )
    session_a.extended_session = ext_a
    session_b.extended_session = ext_b

    ch_a = FakeChannel('input', ordered=True)
    ch_b = FakeChannel('input', ordered=True)
    ch_unordered = FakeChannel('input', ordered=False)
    ch_pointer = FakeChannel('pointer', ordered=True)

    # 1. Auth / channel / request-id validation
    assert ext_a.dispatch({'type': 'extList', 'id': 'unord-1'}, ch_unordered) is True
    assert ext_a.dispatch({'type': 'extList', 'id': 'ptr-1'}, ch_pointer) is True
    assert ext_a.dispatch({'type': 'extList', 'id': 'bad id!'}, ch_a) is True
    assert ext_a.dispatch({'type': 'extList', 'id': ''}, ch_a) is True
    await asyncio.sleep(0.05)
    assert ch_unordered.sent == [] and ch_pointer.sent == [] and ch_a.sent == []

    # Invalid quality / screenId -> Chinese error
    ext_a.dispatch({'type': 'extStart', 'id': 'bad-q', 'screenId': '', 'quality': '1080'}, ch_a)
    reply_bad_q = await wait_reply(ch_a, 'bad-q')
    assert 'error' in reply_bad_q and any('\u4e00' <= c <= '\u9fff' for c in reply_bad_q['error'])

    # 2. extList
    ext_a.dispatch({'type': 'extList', 'id': 'list-1'}, ch_a)
    reply_list = await wait_reply(ch_a, 'list-1')
    assert len(reply_list['screens']) == 2
    assert all(not s['mine'] for s in reply_list['screens'])

    # 3. Session A starts extended desktop (auto screen -> ext-1, 2k)
    track_a_before = session_a.track
    track_b_before = session_b.track
    epoch_a_before = getattr(session_a.track, 'stream_epoch', 0)

    ext_a.dispatch({'type': 'extStart', 'id': 'start-a1', 'screenId': '', 'quality': '2k'}, ch_a)
    reply_a1 = await wait_reply(ch_a, 'start-a1')
    assert reply_a1['screen']['id'] == 'ext-1' and reply_a1['screen']['mine'] is True

    # Track reused & stale frames cleared
    assert session_a.track is track_a_before
    assert session_a.track.stream_epoch > epoch_a_before
    assert session_a.track.previous_capture is None
    assert session_a.video_sender._encoded_pipeline.invalidations >= 1
    assert session_a.video_sender._RTCRtpSender__encoder.shared_stream is None
    assert len(session_a.video_sender._RTCRtpSender__encoder.ready_pictures) == 0
    assert session_a.video_sender.keyframes >= 1

    # Global default display & Session B completely unaffected
    assert owner.display['name'] == DEFAULT_DISPLAY['name']
    assert owner.input.bounds == tuple(DEFAULT_DISPLAY['bounds'])
    assert session_b.source_width == 1920 and session_b.source_height == 1080
    assert session_b.track.frame_source is owner.frame_source
    assert not session_b.extended_active

    # 4. Session B starts extended desktop (ext-2, 4k)
    ext_b.dispatch({'type': 'extStart', 'id': 'start-b1', 'screenId': 'ext-2', 'quality': '4k'}, ch_b)
    reply_b1 = await wait_reply(ch_b, 'start-b1')
    assert reply_b1['screen']['id'] == 'ext-2' and reply_b1['screen']['mine'] is True
    assert session_b.track is track_b_before

    # Per-device isolation: separate cameras, frame sources, inputs
    assert ext_a.camera is not ext_b.camera and ext_a.camera is not owner.camera
    assert ext_a.frame_source is not ext_b.frame_source and ext_a.frame_source is not owner.frame_source
    assert ext_a.input is not ext_b.input and ext_a.input is not owner.input
    assert ext_a.input.bounds == (1920, 0, 2560, 1440)
    assert ext_b.input.bounds == (4480, 0, 3840, 2160)
    assert owner.wanted_capture_rate() == 0

    # No cross-source software encoding sharing & distinct frame pixels
    frame_a = session_a.track.read_frame()
    frame_b = session_b.track.read_frame()
    assert 'sharedVideo' not in frame_a.opaque
    assert 'sharedVideo' not in frame_b.opaque
    assert int(frame_a.to_ndarray()[0, 0, 0]) == 111
    assert int(frame_b.to_ndarray()[0, 0, 0]) == 222

    # 5. pong, quality, and cursor coordinates
    ext_a.input.cursor_point = (1920 + 1280, 720)
    pong_a = json.loads(session_a.pong({'type': 'ping', 'time': 101}))
    assert pong_a['display']['name'] == EXT_DISPLAYS['ext-1']['name']
    assert pong_a['source'] == {'width': 2560, 'height': 1440, 'refresh': 120}
    assert pong_a['stream']['width'] == 2560 and pong_a['stream']['height'] == 1440
    assert pong_a['cursor']['visible'] is True
    assert 0.49 <= pong_a['cursor']['x'] <= 0.51 and 0.49 <= pong_a['cursor']['y'] <= 0.51
    assert 'extendedDesktop' in pong_a['inputFeatures']

    ext_b.input.cursor_point = (100, 100)  # cursor on primary monitor, outside ext-2
    pong_b = json.loads(session_b.pong({'type': 'ping', 'time': 102}))
    assert pong_b['display']['name'] == EXT_DISPLAYS['ext-2']['name']
    assert pong_b['source'] == {'width': 3840, 'height': 2160, 'refresh': 60}
    assert pong_b['stream']['width'] == 3840 and pong_b['stream']['height'] == 2160
    assert pong_b['cursor']['visible'] is False

    # 6. Independent input & continuous rejection of input targeting other screens
    acks = []
    def record_ack(ident, error, _=None):
        acks.append((ident, error))

    assert ext_a.input.strict_bounds_guard is True
    assert ext_b.input.strict_bounds_guard is True
    assert owner.input.strict_bounds_guard is False

    # Valid input on session A -> routed ONLY to ext_a.input; default input only has handoff releases
    session_a.submit_input({'type': 'move', 'id': 'm1', 'seq': 1, 'x': 0.5, 'y': 0.5}, record_ack, time.perf_counter())
    assert len(ext_a.input.submitted) == 1 and ext_a.input.submitted[0]['type'] == 'move' and ext_a.input.submitted[0]['id'] == 'm1'
    assert len(ext_b.input.submitted) == 0
    assert_only_handoff_releases(owner.input.submitted, ['sess-a', 'sess-b'])
    assert acks[-1] == ('m1', None)

    # Out-of-bounds input rejected
    session_a.submit_input({'type': 'button', 'id': 'oob1', 'button': 0, 'down': True, 'x': 1.2, 'y': 0.5}, record_ack, time.perf_counter())
    assert acks[-1][0] == 'oob1' and acks[-1][1] is not None and any('\u4e00' <= c <= '\u9fff' for c in acks[-1][1])
    assert len(ext_a.input.submitted) == 1

    # Foreground window on primary monitor -> keyboard/text rejected on extended screens with exact Chinese hint
    ext_a.input.foreground_rect = (100, 100, 900, 700)
    ext_b.input.foreground_rect = (100, 100, 900, 700)
    for ev_id, ev in (
        ('k-fg1', {'type': 'key', 'id': 'k-fg1', 'key': 'A'}),
        ('ks-fg1', {'type': 'keyState', 'id': 'ks-fg1', 'code': 'KeyA', 'down': True}),
        ('tx-fg1', {'type': 'text', 'id': 'tx-fg1', 'text': 'hello'}),
    ):
        session_a.submit_input(ev, record_ack, time.perf_counter())
        assert acks[-1] == (ev_id, '请先点选此扩展屏内的窗口')
    assert len(ext_a.input.submitted) == 1

    # Foreground window on ext-2 -> ext-a still rejected, ext-b allowed; keyState/button up & release always allowed
    ext_a.input.foreground_rect = (4600, 100, 6000, 1000)
    ext_b.input.foreground_rect = (4600, 100, 6000, 1000)
    session_a.submit_input({'type': 'text', 'id': 'tx-fg2', 'text': 'nope'}, record_ack, time.perf_counter())
    assert acks[-1] == ('tx-fg2', '请先点选此扩展屏内的窗口')
    session_b.submit_input({'type': 'text', 'id': 'tx-b-ok', 'text': 'ok'}, record_ack, time.perf_counter())
    assert acks[-1] == ('tx-b-ok', None)
    assert len(ext_b.input.submitted) == 1 and ext_b.input.submitted[0]['id'] == 'tx-b-ok'
    session_a.submit_input({'type': 'keyState', 'id': 'ks-up1', 'code': 'KeyA', 'down': False}, record_ack, time.perf_counter())
    assert acks[-1] == ('ks-up1', None)
    session_b.submit_input({'type': 'button', 'id': 'btn-up1', 'button': 0, 'down': False}, record_ack, time.perf_counter())
    assert acks[-1] == ('btn-up1', None)

    # Button down and wheel/wheelStream without coordinates while cursor is on another screen -> rejected
    before_b = len(ext_b.input.submitted)
    for ev_id, ev in (
        ('foreign1', {'type': 'button', 'id': 'foreign1', 'button': 0, 'down': True}),
        ('foreign-w1', {'type': 'wheel', 'id': 'foreign-w1', 'delta': 120}),
        ('foreign-ws1', {'type': 'wheelStream', 'id': 'foreign-ws1', 'seq': 1, 'total': 120}),
    ):
        session_b.submit_input(ev, record_ack, time.perf_counter())
        assert acks[-1] == (ev_id, '指针不在当前扩展屏内')
    assert len(ext_b.input.submitted) == before_b

    # 7. Global display switch blocked while extended desktop is active
    disp_ch = FakeChannel('input', ordered=True)
    await session_b.change_display({'type': 'display', 'requestId': 1, 'mode': 'virtual', 'resolution': '1440'}, disp_ch)
    assert len(disp_ch.sent) == 1 and disp_ch.sent[0]['type'] == 'displayAck' and disp_ch.sent[0].get('error')
    assert owner.display_switch_calls == []
    assert owner.has_reserved_extended_displays() is True

    # 8. Single-window mode mutual exclusion
    assert ext_a.blocks_window_mode is True
    session_c = make_session(owner, 'sess-c')
    session_c.window_scene = SimpleNamespace(active=True, busy=False)
    ext_c = ExtendedSession(session_c, pool=pool, open_capture_fn=fake_open_capture, input_factory=fake_input_factory)
    session_c.extended_session = ext_c
    ch_c = FakeChannel('input', ordered=True)
    ext_c.dispatch({'type': 'extStart', 'id': 'win-conflict', 'screenId': '', 'quality': '2k'}, ch_c)
    reply_conflict = await wait_reply(ch_c, 'win-conflict')
    assert 'error' in reply_conflict and '单窗口' in reply_conflict['error']
    await ext_c.close()
    owner.sessions.remove(session_c)

    # 9. appOpen forces trackWindow=True and calls place_app on windowKey
    assert ext_a.dispatch_app_open(owner.wifi_apps, {'type': 'appOpen', 'id': 'open-1', 'key': 'notepad'}, ch_a) is True
    reply_open = await wait_reply(ch_a, 'open-1')
    assert reply_open.get('opened') == 'Notepad' and reply_open.get('windowKey') == 'win-42'
    assert owner.wifi_apps.received[-1] == ('sess-a', {'type': 'appOpen', 'id': 'open-1', 'key': 'notepad', 'trackWindow': True})
    assert ('sess-a', 'win-42') in pool.placed

    # 10. Serial switching (session A switches ext-1 2k -> ext-1 4k, then queued second switch)
    prev_cam_a = ext_a.camera
    ext_a.dispatch({'type': 'extStart', 'id': 'sw-1', 'screenId': 'ext-1', 'quality': '4k'}, ch_a)
    ext_a.dispatch({'type': 'extStart', 'id': 'sw-2', 'screenId': 'ext-1', 'quality': '2k'}, ch_a)
    r1 = await wait_reply(ch_a, 'sw-1')
    r2 = await wait_reply(ch_a, 'sw-2')
    assert r1['screen']['id'] == 'ext-1' and r2['screen']['id'] == 'ext-1'
    assert prev_cam_a.is_released is True
    assert pool.max_concurrent_claims == 1
    assert session_a.requested_quality == '1440'

    # 11. Overload protection
    pool.claim_gate = threading.Event()
    ext_a.max_pending = 2
    ext_a.dispatch({'type': 'extStart', 'id': 'ov-1', 'screenId': 'ext-1', 'quality': '2k'}, ch_a)
    ext_a.dispatch({'type': 'extStart', 'id': 'ov-2', 'screenId': 'ext-1', 'quality': '4k'}, ch_a)
    ext_a.dispatch({'type': 'extStart', 'id': 'ov-3', 'screenId': 'ext-1', 'quality': '2k'}, ch_a)
    reply_ov = await wait_reply(ch_a, 'ov-3')
    assert 'error' in reply_ov and '过多' in reply_ov['error']
    pool.claim_gate.set()
    pool.claim_gate = None
    await wait_reply(ch_a, 'ov-1')
    await wait_reply(ch_a, 'ov-2')
    ext_a.max_pending = 4

    # 12. Offline handling: releases claim, pauses track, continuously rejects input until extEnd
    ext_a.mark_offline('扩展屏已离线')
    await asyncio.sleep(0.05)
    assert ext_a.offline is True and ext_a.active is False
    assert 'sess-a' not in pool.leases
    assert not session_a.track.streaming.is_set()
    session_a.submit_input({'type': 'move', 'id': 'off-1', 'seq': 50, 'x': 0.5, 'y': 0.5}, record_ack, time.perf_counter())
    assert acks[-1][0] == 'off-1' and '离线' in acks[-1][1]
    assert_only_handoff_releases(owner.input.submitted)
    releases_before_end = len(owner.input.submitted)
    assert releases_before_end >= 2

    # extEnd exits offline fence and restores default desktop
    ext_a.dispatch({'type': 'extEnd', 'id': 'end-a1'}, ch_a)
    reply_end_a = await wait_reply(ch_a, 'end-a1')
    assert reply_end_a == {'type': 'appsReply', 'id': 'end-a1', 'ended': True}
    assert not ext_a.active and not ext_a.offline
    assert session_a.track.frame_source is owner.frame_source
    assert session_a.source_width == 1920 and session_a.source_height == 1080
    # After extEnd, input flows to default desktop again
    session_a.submit_input({'type': 'move', 'id': 'def-1', 'seq': 51, 'x': 0.5, 'y': 0.5}, record_ack, time.perf_counter())
    non_release = [ev for ev in owner.input.submitted if ev.get('type') != 'release']
    assert len(non_release) == 1 and non_release[0]['type'] == 'move' and non_release[0]['id'] == 'def-1'
    assert len(owner.input.submitted) == releases_before_end + 1

    # 13. First-frame verification failure rolls back cleanly
    def failing_first_frame_source(camera, refresh, *, hardware=False):
        class BrokenSource:
            def snapshot(self):
                raise DesktopCaptureUnavailable('no frame')
            def stop_capture(self):
                pass
            def close(self):
                pass
        return BrokenSource()

    ext_a_broken = ExtendedSession(
        session_a,
        pool=pool,
        open_capture_fn=fake_open_capture,
        frame_source_factory=failing_first_frame_source,
        input_factory=fake_input_factory,
    )
    session_a.extended_session = ext_a_broken
    ext_a_broken.dispatch({'type': 'extStart', 'id': 'no-frame', 'screenId': 'ext-1', 'quality': '2k'}, ch_a)
    reply_nf = await wait_reply(ch_a, 'no-frame')
    assert 'error' in reply_nf and 'sess-a' not in pool.leases
    assert session_a.track.frame_source is owner.frame_source
    await ext_a_broken.close()

    # 14. Timeout & non-blocking main loop
    slow_gate = threading.Event()
    pool.claim_gate = slow_gate
    ext_a_slow = ExtendedSession(
        session_a,
        pool=pool,
        open_capture_fn=fake_open_capture,
        input_factory=fake_input_factory,
        start_timeout=0.12,
    )
    session_a.extended_session = ext_a_slow
    ticks = 0

    async def ticker():
        nonlocal ticks
        for _ in range(5):
            await asyncio.sleep(0.02)
            ticks += 1

    ext_a_slow.dispatch({'type': 'extStart', 'id': 'timeout-1', 'screenId': 'ext-1', 'quality': '2k'}, ch_a)
    tick_task = asyncio.create_task(ticker())
    reply_to = await wait_reply(ch_a, 'timeout-1', timeout=1.0)
    await tick_task
    assert ticks == 5, 'Event loop was blocked by worker thread'
    assert 'error' in reply_to and '超时' in reply_to['error']
    slow_gate.set()
    pool.claim_gate = None
    await asyncio.sleep(0.1)
    assert 'sess-a' not in pool.leases, 'Late timed-out claim was not reclaimed/released'
    await ext_a_slow.close()
    session_a.extended_session = ext_a

    # 15. Session close releases extended screen & cleans up resources
    cam_b = ext_b.camera
    inp_b = ext_b.input
    assert 'sess-b' in pool.leases
    await session_b.close('test-close')
    assert 'sess-b' not in pool.leases
    assert cam_b.is_released is True
    assert inp_b.disabled_count >= 1
    assert not owner.has_extended_sessions()
    assert not owner.has_reserved_extended_displays()

    await session_a.close('test-close')
    owner.frame_source.close()
    owner.camera.release()
    verify_remote_input_runtime_guard()
    print(
        'Verified dual-session extended desktop: auth/id validation, extList/extStart/extEnd, '
        'isolated capture/SharedFrameSource/input, track reuse and stale-frame clearing, '
        'no cross-source software encoding sharing, pong/quality/cursor coordinates, '
        'foreground window center guard & concurrent input isolation, '
        'serial switching, overload, offline fencing, first-frame check, timeout without blocking loop, '
        'window/global-switch mutual exclusion, appOpen trackWindow+place_app, and close cleanup.'
    )


if __name__ == '__main__':
    asyncio.run(verify_all())
