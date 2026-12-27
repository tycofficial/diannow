"""Offline verification for non-blocking login workspace readiness in paired-wifi/host.py."""

import ast
import re
import asyncio
import contextlib
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import types

SCRIPTS = Path(__file__).resolve().parent
PAIRED_WIFI = SCRIPTS / 'paired-wifi'
for _entry in (str(PAIRED_WIFI), str(SCRIPTS)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import host  # noqa: E402


class FakeWS:
    def __init__(self):
        self.closed = False
        self.close_code = None
        self.sent = []
        self._done = asyncio.Event()

    async def send_json(self, payload):
        self.sent.append(payload)

    async def close(self):
        self.closed = True
        self.close_code = 1000
        self._done.set()

    def exception(self):
        return None

    def __aiter__(self):
        return self

    async def __anext__(self):
        await self._done.wait()
        raise StopAsyncIteration


def make_service(state: Path) -> host.Service:
    service = host.Service.__new__(host.Service)
    service.state = state
    service.rolling = False
    service.rolling_slot = 41
    service.drained = False
    service.host = 'dn24-0123456789abcdef0123456789abcdef'
    service.token = 'offline-test-token'
    service.seen = {}
    service.tasks = set()
    service.media_tasks = set()
    service.gate = asyncio.Lock()
    service.media_cleanup_task = None
    service.native = None
    service.warming = None
    service.clock = None
    service.ice = None
    service.selected_ice = None
    service.warm = None
    service.warm_job = None
    service.direct_warm = None
    service.direct_job = None
    service.direct_last_used = 0
    service.relay_last_used = 0
    service.ice_until = 0
    service.ice_lock = asyncio.Lock()
    service.agent = None
    service.pad = None
    service.apps = None
    service.pad_prep_job = None
    service.workspace_task = None
    service._workspace_inflight = None
    service._session_starting = 0
    service.workspace_retry_count = 0
    service.workspace_retry_at = 0
    service.relay_warm_task = None
    service.last_used = time.monotonic()
    service.stats = {
        'registered': False,
        'offers': 0,
        'answers': 0,
        'nativeErrors': 0,
        'framesReceived': 0,
        'unpackRejected': 0,
        'pid': os.getpid(),
        'passwordLogin': False,
        'mediaBuild': host.MEDIA_BUILD,
        'sharedMicrophone': 1,
        'accessoryProtection': False,
    }
    service.prime_direct_soon = lambda: None
    service.warm_relay_soon = lambda *, refresh=False: None
    return service


@contextlib.contextmanager
def patched_env(*, restore_fn, refresh_fn, ws_factory=None):
    fake_workspace = types.ModuleType('display_workspace')
    fake_workspace.restore_configured_workspace = restore_fn
    fake_workspace.ensure_workspace_refresh = refresh_fn

    fake_rtc = types.ModuleType('rtc_agent')

    prev_workspace = sys.modules.get('display_workspace')
    prev_rtc = sys.modules.get('rtc_agent')
    prev_registered_socket = host.registered_socket
    prev_local_proxy = host._local_broker_proxy

    sys.modules['display_workspace'] = fake_workspace
    sys.modules['rtc_agent'] = fake_rtc

    async def no_proxy():
        return None

    host._local_broker_proxy = no_proxy

    if ws_factory is not None:
        @contextlib.asynccontextmanager
        async def fake_registered_socket(client, endpoint, params, registration_seconds=6.0):
            ws = ws_factory(params)
            try:
                yield ws
            finally:
                await ws.close()

        host.registered_socket = fake_registered_socket

    try:
        yield
    finally:
        if prev_workspace is None:
            sys.modules.pop('display_workspace', None)
        else:
            sys.modules['display_workspace'] = prev_workspace
        if prev_rtc is None:
            sys.modules.pop('rtc_agent', None)
        else:
            sys.modules['rtc_agent'] = prev_rtc
        host.registered_socket = prev_registered_socket
        host._local_broker_proxy = prev_local_proxy


async def wait_until(predicate, timeout=2.0, step=0.01):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(step)
    raise AssertionError('Timed out waiting for expected condition')


def read_diag_events(state: Path):
    path = state / 'host-diag.log'
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding='utf8').splitlines() if line.strip()]


def test_media_build_and_rolling_slot_choices():
    signal = (PAIRED_WIFI.parent.parent / 'wifi' / 'signal.js').read_text(encoding='utf8')
    advertised = re.search(r'const\s+currentHostBuild\s*=\s*(\d+);', signal)
    assert advertised and int(advertised.group(1)) == host.MEDIA_BUILD, 'Host and viewer media builds differ'
    tree = ast.parse((PAIRED_WIFI / 'host.py').read_text(encoding='utf8'))
    choices = None
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and node.args
                and isinstance(node.args[0], ast.Constant)
                and node.args[0].value == '--rolling-slot'):
            for kw in node.keywords:
                if kw.arg == 'choices' and isinstance(kw.value, ast.Tuple):
                    resolved = []
                    for elt in kw.value.elts:
                        if isinstance(elt, ast.Constant) and isinstance(elt.value, int):
                            resolved.append(elt.value)
                        elif isinstance(elt, ast.Name) and elt.id == 'MEDIA_BUILD':
                            resolved.append(host.MEDIA_BUILD)
                        else:
                            raise AssertionError(f'Unexpected choices element: {ast.dump(elt)}')
                    choices = tuple(resolved)
    assert choices is not None, 'Could not find --rolling-slot choices in host.py'
    assert 90 in choices, f'90 rolling option missing from choices: {choices}'
    assert 92 in choices, f'Legacy slot 92 missing: {choices}'
    assert host.MEDIA_BUILD in choices, f'Active media build missing: {choices}'


async def test_slow_display_does_not_block_initial_registration():
    with tempfile.TemporaryDirectory() as tmp:
        state = Path(tmp)
        service = make_service(state)
        service.heartbeat_interval = 0.2

        restore_entered = threading.Event()
        release_display = threading.Event()
        restore_calls = 0

        def slow_restore(_state):
            nonlocal restore_calls
            restore_calls += 1
            restore_entered.set()
            assert release_display.wait(5.0), 'release_display was not triggered'
            return {'state': 'restored', 'bounds': (3840, 0, 3840, 2160), 'refresh': 120}

        def unexpected_refresh(_state, *, apply=False):
            raise AssertionError('120 Hz workspace should not invoke ensure_workspace_refresh')

        ws_list = []

        def ws_factory(_params):
            ws = FakeWS()
            ws_list.append(ws)
            return ws

        with patched_env(restore_fn=slow_restore, refresh_fn=unexpected_refresh, ws_factory=ws_factory):
            run_task = asyncio.create_task(service.run())
            try:
                await wait_until(lambda: service.stats.get('registered') is True, timeout=1.0)
                await wait_until(restore_entered.is_set, timeout=1.0)

                assert not release_display.is_set(), 'Registration must complete before slow display finishes'
                status_disk = json.loads((state / 'status.json').read_text(encoding='utf8'))
                assert status_disk['registered'] is True
                assert status_disk['mediaBuild'] == host.MEDIA_BUILD
                assert status_disk['workspaceStartup']['state'] == 'pending'

                # Singleton check: rescheduling while running must return the same task.
                first_task = service.workspace_task
                assert first_task is not None and not first_task.done()
                second_task = service.schedule_workspace_check()
                assert second_task is first_task
                assert restore_calls == 1

                release_display.set()
                await asyncio.wait_for(first_task, timeout=2.0)
                await asyncio.sleep(0)

                assert service.stats['workspaceStartup']['state'] == 'restored'
                assert service.stats['workspaceStartup']['refresh'] == 120
                assert service.workspace_task is None
                assert restore_calls == 1
            finally:
                release_display.set()
                run_task.cancel()
                await asyncio.gather(run_task, return_exceptions=True)
                if service.warming is not None:
                    await asyncio.gather(service.warming, return_exceptions=True)


async def test_workspace_failure_observable_and_retry_recovers():
    with tempfile.TemporaryDirectory() as tmp:
        state = Path(tmp)
        service = make_service(state)
        service.heartbeat_interval = 0.02
        service.workspace_retry_delays = (0.01, 0.01)
        service.workspace_retry_interval = 0.03

        restore_calls = 0
        refresh_calls = 0
        saw_unavailable = False

        def flaky_restore(_state):
            nonlocal restore_calls
            restore_calls += 1
            if restore_calls == 1:
                raise RuntimeError('The configured workspace monitor is not ready')
            if restore_calls == 2:
                raise KeyError('unexpected-driver-state')
            if restore_calls == 3:
                raise OSError('transient display config failure')
            return {'state': 'restored', 'bounds': (3840, 0, 3840, 2160), 'refresh': 60}

        def upgrade_refresh(_state, *, apply=False):
            nonlocal refresh_calls
            refresh_calls += 1
            assert apply is True
            return {'state': 'upgraded', 'bounds': (3840, 0, 3840, 2160), 'refresh': 120}

        def ws_factory(_params):
            return FakeWS()

        with patched_env(restore_fn=flaky_restore, refresh_fn=upgrade_refresh, ws_factory=ws_factory):
            run_task = asyncio.create_task(service.run())
            try:
                await wait_until(lambda: service.stats.get('registered') is True, timeout=1.0)
                await wait_until(
                    lambda: isinstance(service.stats.get('workspaceStartup'), dict)
                    and service.stats['workspaceStartup'].get('state') == 'unavailable',
                    timeout=1.0,
                )
                saw_unavailable = True
                failed = service.stats['workspaceStartup']
                assert failed['error'] == 'OSError'
                assert failed['attempts'] == 3

                # maintain() should automatically retry and recover.
                await wait_until(
                    lambda: isinstance(service.stats.get('workspaceStartup'), dict)
                    and service.stats['workspaceStartup'].get('state') == 'upgraded',
                    timeout=2.0,
                )
                assert saw_unavailable
                assert restore_calls == 4
                assert refresh_calls == 1
                assert service.stats['workspaceStartup']['refresh'] == 120
                assert service.workspace_retry_count == 0

                events = [entry['ev'] for entry in read_diag_events(state)]
                assert events.count('workspace_error') >= 3
                assert 'workspace_ready' in events
            finally:
                run_task.cancel()
                await asyncio.gather(run_task, return_exceptions=True)
                if service.warming is not None:
                    await asyncio.gather(service.warming, return_exceptions=True)


async def test_hung_workspace_timeout_does_not_block_other_sessions():
    with tempfile.TemporaryDirectory() as tmp:
        state = Path(tmp)
        service = make_service(state)
        service.workspace_attempt_timeout = 0.08
        service.workspace_retry_delays = (0.01,)

        entered = threading.Event()
        unstick = threading.Event()
        calls = 0

        def hanging_once(_state):
            nonlocal calls
            calls += 1
            if calls == 1:
                entered.set()
                unstick.wait(5.0)
                return {'state': 'restored', 'refresh': 120}
            return {'state': 'ready', 'refresh': 120}

        with patched_env(restore_fn=hanging_once, refresh_fn=lambda _s, apply=False: {'state': 'ready', 'refresh': 120}):
            try:
                task = service.schedule_workspace_check()
                assert task is not None
                await wait_until(entered.is_set, timeout=1.0)

                # Gate must remain unlocked so incoming create_answer() calls are never blocked.
                assert not service.gate.locked()
                async with asyncio.timeout(0.2):
                    async with service.gate:
                        pass

                await asyncio.wait_for(task, timeout=1.0)
                ws_status = service.stats['workspaceStartup']
                assert ws_status['state'] == 'unavailable'
                assert ws_status['error'] == 'TimeoutError'
                assert ws_status.get('stuck') is True
                assert calls == 1

                # While the hung OS call is still inflight, a retry must not pile up another thread.
                retry_task = service.schedule_workspace_check()
                assert retry_task is not None
                await asyncio.wait_for(retry_task, timeout=1.0)
                assert calls == 1
                assert service.stats['workspaceStartup']['state'] == 'unavailable'
                assert service.stats['workspaceStartup'].get('stuck') is True

                # Once the hung OS call returns, the next retry runs cleanly and succeeds.
                unstick.set()
                await asyncio.wait_for(service._workspace_inflight, timeout=1.0)
                recovered_task = service.schedule_workspace_check()
                assert recovered_task is not None
                await asyncio.wait_for(recovered_task, timeout=1.0)
                assert calls == 2
                assert service.stats['workspaceStartup']['state'] == 'ready'
            finally:
                unstick.set()


async def test_no_topology_change_during_active_session_or_capture_startup():
    with tempfile.TemporaryDirectory() as tmp:
        state = Path(tmp)
        service = make_service(state)
        service.heartbeat_interval = 0.02
        service.workspace_retry_delays = (0.01,)

        restore_calls = 0
        refresh_calls = 0

        def count_restore(_state):
            nonlocal restore_calls
            restore_calls += 1
            return {'state': 'restored', 'bounds': (3840, 0, 3840, 2160), 'refresh': 60}

        def count_refresh(_state, *, apply=False):
            nonlocal refresh_calls
            refresh_calls += 1
            return {'state': 'upgraded', 'bounds': (3840, 0, 3840, 2160), 'refresh': 120}

        with patched_env(restore_fn=count_restore, refresh_fn=count_refresh):
            # 1. Active desktop session.
            service.agent = types.SimpleNamespace(
                closed=False,
                sessions=[types.SimpleNamespace(closed=False)],
                capture_job=None,
                display_switch=types.SimpleNamespace(pending=None, restarting=False),
            )
            assert service.schedule_workspace_check() is None
            assert restore_calls == 0
            assert service.stats['workspaceStartup']['state'] == 'deferred'
            assert service.stats['workspaceStartup']['reason'] == 'desktop-session'

            # 2. Active pad session.
            service.agent = None
            service.pad = types.SimpleNamespace(sessions={'req-1': object()})
            assert service.schedule_workspace_check() is None
            assert restore_calls == 0
            assert service.stats['workspaceStartup']['reason'] == 'pad-session'

            # 3. Capture startup in progress.
            service.pad = None
            service._session_starting = 1
            assert service.schedule_workspace_check() is None
            assert restore_calls == 0
            assert service.stats['workspaceStartup']['reason'] == 'capture-starting'
            service._session_starting = 0

            # 4. Gate locked during capture startup/teardown.
            async with service.gate:
                assert service.schedule_workspace_check() is None
                assert restore_calls == 0
                assert service.stats['workspaceStartup']['reason'] == 'gate-locked'

            # 5. Session starts after restore returns 60 Hz -> must skip 120 Hz refresh topology change.
            def restore_then_start_capture(_state):
                nonlocal restore_calls
                restore_calls += 1
                service._session_starting = 1
                return {'state': 'restored', 'bounds': (3840, 0, 3840, 2160), 'refresh': 60}

            sys.modules['display_workspace'].restore_configured_workspace = restore_then_start_capture
            task = service.schedule_workspace_check()
            assert task is not None
            await asyncio.wait_for(task, timeout=1.0)
            assert restore_calls == 1
            assert refresh_calls == 0
            assert service.stats['workspaceStartup']['refreshDeferred'] == 'capture-starting'
            service._session_starting = 0

            # 6. Deferred workspace automatically runs in maintain() once the session ends.
            service.stats['workspaceStartup'] = {'state': 'deferred', 'reason': 'desktop-session', 'at': int(time.time())}
            sys.modules['display_workspace'].restore_configured_workspace = count_restore
            ws = FakeWS()
            maintain_task = asyncio.create_task(service.maintain(ws))
            try:
                await wait_until(
                    lambda: service.stats['workspaceStartup'].get('state') == 'upgraded',
                    timeout=1.5,
                )
                assert restore_calls == 2
                assert refresh_calls == 1
            finally:
                await ws.close()
                maintain_task.cancel()
                await asyncio.gather(maintain_task, return_exceptions=True)


async def main():
    test_media_build_and_rolling_slot_choices()
    await test_slow_display_does_not_block_initial_registration()
    await test_workspace_failure_observable_and_retry_recovers()
    await test_hung_workspace_timeout_does_not_block_other_sessions()
    await test_no_topology_change_during_active_session_or_capture_startup()
    print(json.dumps({'ok': True, 'mediaBuild': host.MEDIA_BUILD, 'tests': 5}))


if __name__ == '__main__':
    asyncio.run(main())
