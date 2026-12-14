"""Offline simulation tests for extended desktop pool leases and app placement."""
from contextlib import contextmanager
import ctypes as c
from ctypes import wintypes as w
import hashlib
from pathlib import Path
import sys
import threading
import types


ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'paired-wifi'))


class FakeUser32:
    def __init__(self, windows_state, work_areas):
        self.windows_state = windows_state
        self.work_areas = work_areas
        self.move_calls = []

    def IsWindow(self, hwnd):
        return int(hwnd in self.windows_state)

    def IsWindowVisible(self, hwnd):
        entry = self.windows_state.get(hwnd)
        return int(bool(entry and entry.get('visible', True)))

    def IsZoomed(self, hwnd):
        entry = self.windows_state.get(hwnd)
        return int(bool(entry and entry.get('zoomed', False)))

    def IsIconic(self, hwnd):
        entry = self.windows_state.get(hwnd)
        return int(bool(entry and entry.get('iconic', False)))

    def ShowWindowAsync(self, hwnd, cmd):
        entry = self.windows_state.get(hwnd)
        if not entry:
            return 0
        if cmd in (4, 9):
            entry['zoomed'] = False
            entry['iconic'] = False
        return 1

    def GetWindowRect(self, hwnd, rect_ref):
        entry = self.windows_state.get(hwnd)
        if not entry:
            return 0
        x, y, width, height = entry['rect']
        rect = rect_ref._obj
        rect.left, rect.top, rect.right, rect.bottom = x, y, x + width, y + height
        return 1

    def GetWindowPlacement(self, hwnd, placement_ref):
        entry = self.windows_state.get(hwnd)
        if not entry:
            return 0
        x, y, width, height = entry.get('normal_rect', entry['rect'])
        placement = placement_ref._obj
        placement.normal = w.RECT(x, y, x + width, y + height)
        return 1

    def SetWindowPos(self, hwnd, after, x, y, width, height, flags):
        entry = self.windows_state.get(hwnd)
        if not entry:
            return 0
        entry['rect'] = (x, y, width, height)
        entry['normal_rect'] = (x, y, width, height)
        self.move_calls.append((hwnd, (x, y, width, height), flags))
        return 1

    def SetWindowPlacement(self, hwnd, placement_ref):
        entry = self.windows_state.get(hwnd)
        if not entry:
            return 0
        r = placement_ref._obj.normal
        entry['rect'] = (r.left, r.top, r.right - r.left, r.bottom - r.top)
        entry['normal_rect'] = entry['rect']
        return 1

    def MonitorFromPoint(self, pt, flags):
        for idx, (bounds, _) in enumerate(self.work_areas, start=1):
            bx, by, bw, bh = bounds
            if bx <= pt.x < bx + bw and by <= pt.y < by + bh:
                return idx
        return 0

    def GetMonitorInfoW(self, hmon, info_ref):
        if not 1 <= hmon <= len(self.work_areas):
            return 0
        bounds, work = self.work_areas[hmon - 1]
        info = info_ref._obj
        info.monitor = w.RECT(bounds[0], bounds[1], bounds[0] + bounds[2], bounds[1] + bounds[3])
        info.work = w.RECT(work[0], work[1], work[0] + work[2], work[1] + work[3])
        return 1


def make_window_key(hwnd, ident, cls_name):
    return hashlib.sha256(f'{hwnd}:{ident}:{cls_name}'.encode()).hexdigest()[:20]


class OfflineHarness:
    def __init__(self):
        self.display_list = []
        self.preference = 'original'
        self.windows_state = {}
        self.work_areas = []
        self.user = FakeUser32(self.windows_state, self.work_areas)
        self.claimed = {}
        self.wp_lock = threading.Lock()
        self._install_modules()

    def _install_modules(self):
        dt_mod = types.ModuleType('display_target')
        dt_mod.displays = lambda: list(self.display_list)
        dt_mod.get_preference = lambda: self.preference

        def select_capture_display(items, preference='original'):
            active = [item for item in items if item['attached'] and item['bounds'][2] > 0 and item['bounds'][3] > 0]
            if preference == 'adaptive':
                independent = [item for item in active if item['virtual'] and item.get('independent') and not item.get('mirrored')]
                if len(independent) != 1:
                    raise RuntimeError('Windows 未提供唯一的独立虚拟屏幕')
                return independent[0]
            if preference == 'virtual':
                virtual = [item for item in active if item['virtual']]
                if virtual:
                    return next((item for item in virtual if item.get('mirrored')), virtual[0])
            physical = [item for item in active if not item['virtual']]
            target = next((item for item in physical if item['primary']), None)
            if target:
                return target
            if physical:
                return physical[0]
            raise RuntimeError('No attached physical desktop')

        @contextmanager
        def physical_pixels():
            yield

        dt_mod.select_capture_display = select_capture_display
        dt_mod.physical_pixels = physical_pixels

        wc_mod = types.ModuleType('window_controls')
        wc_mod.user = self.user
        wc_mod.identity = lambda hwnd: self.windows_state[hwnd]['ident'] if hwnd in self.windows_state else (0, 0)
        wc_mod.classname = lambda hwnd: self.windows_state[hwnd]['class'] if hwnd in self.windows_state else ''

        def windows():
            found = {}
            for hwnd, entry in self.windows_state.items():
                if not entry.get('visible', True):
                    continue
                key = make_window_key(hwnd, entry['ident'], entry['class'])
                found[key] = (hwnd, entry['ident'], entry['title'])
            return found

        wc_mod.windows = windows

        wv_mod = types.ModuleType('window_viewport')

        class FakeWindowPlacement:
            claimed = self.claimed
            lock = self.wp_lock

        wv_mod.WindowPlacement = FakeWindowPlacement

        sys.modules['display_target'] = dt_mod
        sys.modules['window_controls'] = wc_mod
        sys.modules['window_viewport'] = wv_mod

    def add_window(self, hwnd, pid, tid, title, rect, *, cls='Notepad', visible=True, zoomed=False, iconic=False):
        ident = (pid, tid)
        self.windows_state[hwnd] = {
            'ident': ident,
            'title': title,
            'class': cls,
            'rect': rect,
            'normal_rect': rect,
            'visible': visible,
            'zoomed': zoomed,
            'iconic': iconic,
        }
        return make_window_key(hwnd, ident, cls)


def expect_error(exc_type, fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except exc_type as exc:
        return exc
    raise AssertionError(f'Expected {exc_type.__name__} from {fn.__name__}')


def reset_pool(pool):
    for owner in list(pool._OWNER_TO_NAME.keys()):
        pool.release(owner)


def run_tests():
    harness = OfflineHarness()
    import extended_pool as pool

    d_phys = {
        'name': r'\\.\DISPLAY1', 'title': 'Primary LCD', 'virtual': False,
        'primary': True, 'attached': True, 'bounds': [0, 0, 1920, 1080], 'refresh': 60,
    }
    d_mirror = {
        'name': r'\\.\DISPLAY2', 'title': 'MttVDD Mirror', 'virtual': True,
        'primary': False, 'attached': True, 'mirrored': True, 'independent': False,
        'captureName': r'\\.\DISPLAY1', 'bounds': [0, 0, 1920, 1080], 'refresh': 120,
    }
    d_detached = {
        'name': r'\\.\DISPLAY3', 'title': 'MttVDD Detached', 'virtual': True,
        'primary': False, 'attached': False, 'independent': True,
        'bounds': [1920, 0, 2560, 1440], 'refresh': 120,
    }
    d_vprimary = {
        'name': r'\\.\DISPLAY4', 'title': 'MttVDD Primary', 'virtual': True,
        'primary': True, 'attached': True, 'independent': True,
        'bounds': [0, 0, 2560, 1440], 'refresh': 60,
    }
    d_2k = {
        'name': r'\\.\DISPLAY5', 'title': 'MttVDD 2K', 'virtual': True,
        'primary': False, 'attached': True, 'independent': True,
        'bounds': [1920, 0, 2560, 1440], 'refresh': 120,
    }
    d_4k = {
        'name': r'\\.\DISPLAY6', 'title': 'MttVDD 4K', 'virtual': True,
        'primary': False, 'attached': True, 'independent': True,
        'bounds': [4480, 0, 3840, 2160], 'refresh': 120,
    }
    d_single = {
        'name': r'\\.\DISPLAY7', 'title': 'MttVDD SingleApp', 'virtual': True,
        'primary': False, 'attached': True, 'independent': True,
        'bounds': [8320, 0, 3840, 2160], 'refresh': 60,
    }

    harness.display_list[:] = [d_phys, d_mirror, d_detached, d_vprimary, d_2k, d_4k, d_single]
    harness.work_areas[:] = [
        ((0, 0, 1920, 1080), (0, 0, 1920, 1040)),
        ((1920, 0, 2560, 1440), (1920, 0, 2560, 1400)),
        ((4480, 0, 3840, 2160), (4480, 0, 3840, 2100)),
        ((8320, 0, 3840, 2160), (8320, 0, 3840, 2100)),
    ]

    # Single-app window occupying DISPLAY7 via WindowPlacement.claimed real fields
    single_hwnd = 7001
    single_key = harness.add_window(single_hwnd, 4001, 1, 'Single App', (8400, 100, 1280, 720))
    harness.claimed[(single_hwnd, (4001, 1))] = {
        'viewers': 1,
        'saved': None,
        'restore': {},
        'display': ('virtual', 60, (3840, 2160)),
        'geometry': ((r'\\.\DISPLAY7', (8320, 0, 3840, 2160), False, '2k'), (8400, 100, 1280, 720)),
        'actual': (8400, 100, 1280, 720),
    }

    # 1. Inventory filtering and schema
    inv = pool.inventory('dev-a')
    assert [item['name'] for item in inv] == [r'\\.\DISPLAY5', r'\\.\DISPLAY6'], inv
    for item in inv:
        assert set(item.keys()) == {'id', 'name', 'label', 'width', 'height', 'refresh', 'used', 'mine'}
        assert isinstance(item['id'], str) and 4 <= len(item['id']) <= 16
        assert item['label'].startswith('扩展屏 ')
        assert item['used'] is False and item['mine'] is False
    id_2k, id_4k = inv[0]['id'], inv[1]['id']
    assert [item['id'] for item in pool.inventory('dev-b')] == [id_2k, id_4k]

    # Cannot claim single-app occupied screen explicitly
    expect_error(RuntimeError, pool.claim, 'dev-a', pool._screen_id(r'\\.\DISPLAY7'), '4k')

    # Host default capture display exclusion (when preference='virtual' and no mirror)
    harness.preference = 'virtual'
    harness.display_list[:] = [d_phys, d_2k, d_4k]
    inv_default = pool.inventory('dev-a')
    assert [item['name'] for item in inv_default] == [r'\\.\DISPLAY6'], inv_default
    expect_error(RuntimeError, pool.claim, 'dev-a', id_2k, '2k')
    harness.preference = 'original'
    harness.display_list[:] = [d_phys, d_mirror, d_detached, d_vprimary, d_2k, d_4k, d_single]

    # 2. Quality preference & 4K allowed for 2K transport without topology change
    got_a = pool.claim('dev-a', '', '2k')
    assert got_a is d_2k
    got_b = pool.claim('dev-b', '', '4k')
    assert got_b is d_4k
    assert pool.reserved_names() == {r'\\.\DISPLAY5', r'\\.\DISPLAY6'}

    # Idempotent re-claim
    assert pool.claim('dev-a', '', '2k') is d_2k
    assert pool.claim('dev-a', id_2k, '2k') is d_2k
    assert pool.claim('dev-b', id_4k, '4k') is d_4k

    # Inventory flags per device
    inv_a = pool.inventory('dev-a')
    assert inv_a[0]['used'] is True and inv_a[0]['mine'] is True
    assert inv_a[1]['used'] is True and inv_a[1]['mine'] is False
    inv_b = pool.inventory('dev-b')
    assert inv_b[0]['used'] is True and inv_b[0]['mine'] is False
    assert inv_b[1]['used'] is True and inv_b[1]['mine'] is True

    # 3. Busy errors must NOT steal another device's screen or drop caller's own lease
    expect_error(RuntimeError, pool.claim, 'dev-a', id_4k, '4k')
    expect_error(RuntimeError, pool.claim, 'dev-b', id_2k, '2k')
    expect_error(RuntimeError, pool.claim, 'dev-c', '', '2k')
    expect_error(ValueError, pool.claim, 'dev-c', '', '1080p')
    assert pool.reserved_names() == {r'\\.\DISPLAY5', r'\\.\DISPLAY6'}
    assert pool.claim('dev-a', '', '2k') is d_2k
    assert pool.claim('dev-b', '', '4k') is d_4k

    # 4. Release & 4K fallback for 2K quality without changing bounds
    assert pool.release('dev-a') is True
    assert pool.release('dev-a') is False
    assert pool.reserved_names() == {r'\\.\DISPLAY6'}
    assert pool.release('dev-b') is True
    assert pool.reserved_names() == set()

    harness.display_list[:] = [d_phys, d_4k]
    got_fallback = pool.claim('dev-a', '', '2k')
    assert got_fallback is d_4k
    assert d_4k['bounds'] == [4480, 0, 3840, 2160]
    pool.release('dev-a')

    # Restore two eligible screens
    harness.display_list[:] = [d_phys, d_mirror, d_2k, d_4k, d_single]

    # 5. place_app tests (valid move, reject stealing from other device & single-app lease)
    pool.claim('dev-a', id_2k, '2k')
    pool.claim('dev-b', id_4k, '4k')

    app_a_key = harness.add_window(5001, 2001, 1, 'Editor', (100, 100, 1200, 800))
    app_b_key = harness.add_window(5002, 2002, 1, 'Browser', (4600, 100, 1600, 900))
    res = pool.place_app('dev-a', app_a_key)
    assert res['placed'] is True and res['screenName'] == r'\\.\DISPLAY5'
    moved_x, moved_y, moved_w, moved_h = harness.windows_state[5001]['rect']
    assert 1920 <= moved_x and moved_x + moved_w <= 1920 + 2560
    assert 0 <= moved_y and moved_y + moved_h <= 1400

    # Reject stealing window located on dev-b's leased screen
    expect_error(RuntimeError, pool.place_app, 'dev-a', app_b_key)
    assert harness.windows_state[5002]['rect'] == (4600, 100, 1600, 900)

    # Reject stealing window held by single-window WindowPlacement.claimed
    expect_error(RuntimeError, pool.place_app, 'dev-a', single_key)
    assert harness.windows_state[single_hwnd]['rect'] == (8400, 100, 1280, 720)

    # Invalid windowKey and missing lease
    expect_error(ValueError, pool.place_app, 'dev-a', 'not-a-valid-key')
    expect_error(RuntimeError, pool.place_app, 'dev-c', app_a_key)

    # 6. Screen drop (掉屏) detection
    harness.display_list[:] = [d_phys, d_4k]
    expect_error(RuntimeError, pool.claim, 'dev-a', id_2k, '2k')
    expect_error(RuntimeError, pool.place_app, 'dev-a', app_a_key)
    assert pool.reserved_names() == {r'\\.\DISPLAY6'}
    assert pool.claim('dev-b', '', '4k') is d_4k
    reset_pool(pool)

    # 7. Concurrent atomic claim & lock-inversion stress test
    harness.display_list[:] = [d_phys, d_2k, d_4k]
    workers = 12
    barrier = threading.Barrier(workers)
    winners = []
    errors = []
    result_lock = threading.Lock()

    def race_claim(idx):
        barrier.wait()
        try:
            chosen = pool.claim(f'race-{idx}', '', '2k')
            with result_lock:
                winners.append((f'race-{idx}', chosen['name']))
        except RuntimeError as exc:
            with result_lock:
                errors.append(str(exc))

    threads = [threading.Thread(target=race_claim, args=(i,)) for i in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)
        assert not t.is_alive(), 'Race claim thread stalled'
    assert len(winners) == 2
    assert len({name for _, name in winners}) == 2
    assert len(errors) == workers - 2
    reset_pool(pool)

    # Lock-inversion test: WindowPlacement.lock holder calls reserved_names()
    # while another thread repeatedly runs claim/inventory/release.
    stop_flag = threading.Event()
    stress_errors = []

    def wp_holder():
        try:
            for _ in range(200):
                with harness.wp_lock:
                    names = pool.reserved_names()
                    assert isinstance(names, set)
        except BaseException as exc:
            stress_errors.append(exc)
        finally:
            stop_flag.set()

    def pool_mutator():
        try:
            i = 0
            while not stop_flag.is_set() and i < 200:
                pool.claim('stress-a', '', '2k')
                pool.inventory('stress-a')
                pool.release('stress-a')
                i += 1
        except BaseException as exc:
            stress_errors.append(exc)

    t1 = threading.Thread(target=wp_holder)
    t2 = threading.Thread(target=pool_mutator)
    t1.start()
    t2.start()
    t1.join(timeout=5)
    t2.join(timeout=5)
    assert not t1.is_alive() and not t2.is_alive(), 'Potential lock inversion deadlock detected'
    assert not stress_errors, stress_errors

    print('verify-extended-pool: all offline tests passed')


if __name__ == '__main__':
    run_tests()
