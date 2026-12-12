"""Exercise mixed Windows display planning with in-memory CCD paths only."""

import ctypes as c
from ctypes import wintypes as w
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import display_workspace as desktop
from display_clone import APPLY, INVALID, SAVE, SUPPLIED, VALIDATE, Luid, Mode, PathInfo, Rate


adapter = Luid(100, 0)
virtual_adapter = Luid(111, 0)
physical_key = (0, 100, 1)
clone_key = (0, 100, 2)
workspace_key = (0, 111, 3)


def record(source, target, adapter_id, source_index, target_index, active=True):
    path = PathInfo()
    path.source.id = source
    path.source.adapter = adapter_id
    path.source.mode = source_index
    path.target.id = target
    path.target.adapter = adapter_id
    path.target.mode = target_index
    path.target.technology = 5
    path.target.available = True
    path.target.rotation = path.target.scaling = path.target.scan = 1
    path.target.refresh = Rate(60, 1)
    path.flags = int(active)
    return path


def source_mode(source, adapter_id, bounds):
    x, y, width, height = bounds
    mode = Mode(type=1, id=source, adapter=adapter_id)
    image = desktop.SourceMode(width, height, desktop.PIXEL_FORMAT_32BPP, w.POINT(x, y))
    c.memmove(c.byref(mode.signal), c.byref(image), c.sizeof(image))
    return mode


def target_mode(target, adapter_id, width, height, refresh):
    mode = Mode(type=2, id=target, adapter=adapter_id)
    mode.signal.active.width, mode.signal.active.height = width, height
    mode.signal.total.width, mode.signal.total.height = width + 280, height + 45
    mode.signal.vertical = Rate(refresh, 1)
    mode.signal.scan = 1
    return mode


physical = record(0, 1, adapter, 0, 1)
mirror = record(0, 2, adapter, 0, 2)
mirror.target.refresh = Rate(120, 1)
source = source_mode(0, adapter, (0, 0, 1920, 1080))
physical_mode = target_mode(1, adapter, 1920, 1080, 60)
mirror_mode = target_mode(2, adapter, 1920, 1080, 120)
mirror_state = desktop.snapshot_from([physical, mirror], [source, physical_mode, mirror_mode])
workspace = record(0, 3, virtual_adapter, INVALID, INVALID, active=False)
other = record(5, 4, virtual_adapter, INVALID, INVALID, active=False)


def fake_name(record, is_target):
    if not is_target:
        return SimpleNamespace(name='\\\\.\\DISPLAY3')
    original = desktop.record_key(record) == physical_key
    return SimpleNamespace(path='\\\\?\\DISPLAY#LCD032#PANEL' if original else '\\\\?\\DISPLAY#MTT1337#VDD',
                           friendly='Physical' if original else 'VDD by MTT',
                           manufacturer=12 if original else 34, product=1 if original else 2)


class Windows:
    def __init__(self, *, reject_60=False, wrong_timing=False):
        self.current = mirror_state
        self.available = desktop.snapshot_from([physical, mirror, workspace], [])
        self.calls = []
        self.reject_60 = reject_60
        self.wrong_timing = wrong_timing

    def paths(self, flags=2):
        return self.available if flags == desktop.ALL_PATHS else self.current

    def SetDisplayConfig(self, count, records, mode_count, modes, flags):
        assert flags & SUPPLIED
        self.calls.append((count, flags))
        if count == 2:
            assert flags & APPLY
            self.current = mirror_state
            return 0
        assert count == 3
        config = desktop.snapshot_from(records[:count], modes[:mode_count])
        assert desktop.state_signature(mirror_state) == {
            key: desktop.signature(config, path) for key, path in desktop.active_paths(config).items()
            if key in (physical_key, clone_key)}
        proposed = records[2]
        refresh = proposed.target.refresh.hz()
        if flags & VALIDATE:
            return 1610 if self.reject_60 and refresh == 60 else 0
        assert flags & APPLY
        if proposed.target.mode == INVALID:
            proposed = PathInfo.from_buffer_copy(proposed)
            proposed.target.mode = mode_count
            timing = target_mode(3, virtual_adapter, 1920 if self.wrong_timing else 3840, 2160, int(refresh))
            config = desktop.snapshot_from([records[0], records[1], proposed], [*modes[:mode_count], timing])
        self.current = config
        return 0


with patch.object(desktop, 'name', side_effect=fake_name), patch.object(desktop.time, 'sleep'):
    native = Windows()
    with patch.object(desktop, 'api', native), patch.object(desktop, 'paths', native.paths):
        plan = desktop.plan_workspace(baseline=mirror_state)
        assert plan.target_key == workspace_key and plan.source_key == (0, 111, 0)
        assert plan.bounds == (1920, 0, 3840, 2160) and plan.refresh == 60
        assert native.calls == [(3, SUPPLIED | VALIDATE)]
        assert native.current is mirror_state

        updated = desktop.apply_workspace(plan, persist=True)
        assert desktop.verified_workspace(plan, updated).target.rotation == 1
        assert native.calls[-2:] == [(3, SUPPLIED | APPLY), (3, SUPPLIED | APPLY | SAVE)]

        rotated = desktop.rotate_workspace(
            {'independent': True, 'virtual': True, 'bounds': list(plan.bounds), 'name': '\\\\.\\DISPLAY3'}, True)
        assert rotated['bounds'] == [1920, 0, 2160, 3840] and rotated['refresh'] == 60
        assert desktop.active_paths(native.current)[workspace_key].target.rotation == 2

    native = Windows(reject_60=True, wrong_timing=True)
    with patch.object(desktop, 'api', native), patch.object(desktop, 'paths', native.paths):
        plan = desktop.plan_workspace(portrait=True, baseline=mirror_state)
        assert plan.bounds == (1920, 0, 2160, 3840) and plan.refresh == 120
        assert native.calls == [(3, SUPPLIED | VALIDATE)] * 2
        try:
            desktop.apply_workspace(plan)
        except RuntimeError as error:
            assert 'native 4K' in str(error)
        else:
            raise AssertionError('A 1080-wide signal must not pass as native 4K')
        assert native.current is mirror_state and native.calls[-1] == (2, SUPPLIED | APPLY)

    native = Windows()
    native.available = desktop.snapshot_from([physical, mirror, workspace, other], [])
    with patch.object(desktop, 'api', native), patch.object(desktop, 'paths', native.paths):
        try:
            desktop.plan_workspace()
        except RuntimeError as error:
            assert 'found 2' in str(error)
        else:
            raise AssertionError('An ambiguous extra target must not be guessed')
        assert not native.calls
        assert desktop.plan_workspace(target=workspace_key).target_key == workspace_key


def verify_virtual_aware_paths():
    clone_adapter = Luid(200, 0)
    old_clone = record(0, 1, clone_adapter, 0, 0)
    extra_output = record(0, 1, virtual_adapter, 0, 0)
    # DisplayConfig auto-attached the new signed device to the clone. The
    # legacy APIs see three targets of physical source 0, but the virtual-aware
    # paths retain each device's real adapter output and source.
    legacy_clone = record(0, 2, adapter, 0, 2)
    legacy_extra = record(0, 3, adapter, 0, 3)
    legacy = desktop.snapshot_from([physical, legacy_clone, legacy_extra], [
        source, physical_mode, target_mode(2, adapter, 1920, 1080, 60),
        target_mode(3, adapter, 1920, 1080, 60),
    ])
    virtual_records = []
    virtual_modes = []
    for path in (physical, old_clone, extra_output):
        clone = PathInfo.from_buffer_copy(path)
        clone.flags |= desktop.VIRTUAL_MODE
        first_index = len(virtual_modes)
        virtual_modes += [target_mode(clone.target.id, clone.target.adapter, 1920, 1080, 60),
                          source_mode(0, clone.source.adapter, (0, 0, 1920, 1080)),
                          Mode(type=3, id=clone.target.id, adapter=clone.target.adapter)]
        clone.source.mode = ((first_index + 1) << 16) | 0xffff
        clone.target.mode = (first_index << 16) | (first_index + 2)
        virtual_records.append(clone)
    active = desktop.snapshot_from(virtual_records, virtual_modes)
    original_vdd_key = desktop.record_key(old_clone.target)
    new_key = desktop.record_key(extra_output.target)

    def names(record, target):
        info = fake_name(record, target)
        key = desktop.record_key(record)
        if target and key != physical_key:
            marker = '#OLD' if key in (clone_key, original_vdd_key) else '#NEW'
            info.path = '\\\\?\\DISPLAY#MTT1337' + marker
        return info

    def snapshot(flags=2):
        return active if flags & desktop.VIRTUAL_QUERY else legacy

    def submit(count, records, mode_count, modes, flags):
        nonlocal active
        assert count == 3 and flags & desktop.VIRTUAL_SUPPLIED
        planned = desktop.snapshot_from(records[:count], modes[:mode_count])
        mirror = desktop.active_paths(planned)[original_vdd_key]
        workspace = desktop.active_paths(planned)[new_key]
        assert desktop.target_mode(planned, mirror).signal.vertical.hz() == expected_mirror_hz
        assert desktop.source_bounds(planned, mirror) == (0, 0, 1920, 1080)
        assert desktop.source_bounds(planned, workspace) == (1920, 0, 3840, 2160)
        if flags & APPLY:
            workspace.target.mode = 6 << 16 | 8
            planned[3][6] = target_mode(1, virtual_adapter, 3840, 2160, 60)
            active = planned
        return 0

    expected_mirror_hz = 60
    with patch.object(desktop, 'name', side_effect=names), patch.object(desktop, 'paths', side_effect=snapshot), \
         patch.object(desktop, 'api', SimpleNamespace(SetDisplayConfig=submit)):
        # After boot, legacy and virtual-aware enumeration report different
        # adapter keys for the same three monitors. Match the selected device
        # by its stable PnP ID and preserve the current physical/clone timing.
        before_restore = desktop.state_signature(active)
        restored = desktop.plan_restore_workspace(r'DISPLAY\MTT1337\NEW')
        assert restored.target_key == new_key and restored.bounds == (1920, 0, 3840, 2160)
        assert set(restored.mirror) == {physical_key, original_vdd_key}
        assert desktop.state_signature(active) == before_restore
        assert all(restored.mirror[key] == before_restore[key] for key in restored.mirror)
        for unrelated in (r'DISPLAY\LCD032\PANEL', r'DISPLAY\MTT1337\ABSENT'):
            try:
                desktop.plan_restore_workspace(unrelated)
            except RuntimeError:
                pass
            else:
                raise AssertionError('A physical or unrelated monitor was accepted as the workspace')
        with TemporaryDirectory() as state, patch.object(desktop, 'apply_workspace') as apply:
            assert desktop.restore_configured_workspace(state) == {'state': 'not-configured'}
            Path(state, 'workspace-monitor-id.txt').write_text(r'DISPLAY\MTT1337\NEW', encoding='ascii')
            result = desktop.restore_configured_workspace(state)
            assert result == {'state': 'restored', 'bounds': (1920, 0, 3840, 2160), 'refresh': 60}
            assert apply.call_count == 1 and not apply.call_args.kwargs
            assert apply.call_args.args[0].target_key == new_key

            independent = record(0, 1, virtual_adapter, 3, 4)
            ready = desktop.snapshot_from([physical, legacy_clone, independent], [
                source, physical_mode, target_mode(2, adapter, 1920, 1080, 60),
                source_mode(0, virtual_adapter, (1920, 0, 3840, 2160)),
                target_mode(1, virtual_adapter, 3840, 2160, 60),
            ])
            apply.reset_mock()
            with patch.object(desktop, 'paths', return_value=ready):
                result = desktop.restore_configured_workspace(state)
            assert result == {'state': 'ready', 'bounds': (1920, 0, 3840, 2160), 'refresh': 60}
            apply.assert_not_called()

        expected_mirror_hz = 120
        planned = desktop.plan_workspace(baseline=mirror_state, target=new_key)
        assert planned.source_key == (0, 111, 0) and planned.target_key == new_key
        assert planned.rotation == 1 and planned.refresh == 60
        desktop.verified_workspace(planned, desktop.apply_workspace(planned))

    from display_target import DEVMODE

    def current_mode(device, index, pointer):
        assert device == '\\\\.\\DISPLAY3' and index == -1
        mode = pointer._obj
        mode.x, mode.y, mode.width, mode.height = 1920, 0, 3840, 2160
        return True

    def mode_change(device, pointer, window, flags, reserved):
        nonlocal active
        assert device == '\\\\.\\DISPLAY3' and flags in (0, 2)
        mode = pointer._obj
        assert (mode.x, mode.y, mode.width, mode.height, mode.orientation, mode.frequency) == (
            1920, 0, 2160, 3840, 1, 60)
        assert mode.dmFields == 0x5c00a0
        if flags == 0:
            active = desktop.snapshot_from(
                [PathInfo.from_buffer_copy(path) for path in active[1][:active[0]]],
                [Mode.from_buffer_copy(mode) for mode in active[3][:active[2]]])
            changed = desktop.active_paths(active)[new_key]
            changed.target.rotation = 2
            active[3][7] = source_mode(0, virtual_adapter, (1920, 0, 2160, 3840))
        return 0

    def supports_output(device):
        assert device == '\\\\.\\DISPLAY3'
        rotated = DEVMODE()
        rotated.width, rotated.height, rotated.orientation, rotated.frequency, rotated.bits = 2160, 3840, 1, 60, 32
        return [rotated]

    changes = []

    def fast_output(device):
        wide = DEVMODE()
        wide.width, wide.height, wide.orientation, wide.frequency, wide.bits = 3840, 2160, 0, 120, 32
        return [wide]

    def change_rate(device, pointer, window, flags, reserved):
        nonlocal active
        mode = pointer._obj
        assert device == '\\\\.\\DISPLAY3' and flags in (0, 2)
        assert (mode.x, mode.y, mode.width, mode.height, mode.orientation, mode.frequency) == (
            1920, 0, 3840, 2160, 0, 120)
        changes.append(flags)
        if flags == 0:
            active = desktop.snapshot_from(active[1][:active[0]], active[3][:active[2]])
            active[3][6] = target_mode(1, virtual_adapter, 3840, 2160, 120)
            desktop.active_paths(active)[new_key].target.refresh = Rate(120, 1)
        return 0

    saved = active
    with TemporaryDirectory() as state, patch.object(desktop, 'name', side_effect=names), \
         patch.object(desktop, 'paths', side_effect=snapshot), \
         patch.object(desktop, 'api', SimpleNamespace(EnumDisplaySettingsW=current_mode,
                                                      ChangeDisplaySettingsExW=change_rate)):
        marker = Path(state, 'workspace-monitor-id.txt')
        assert desktop.ensure_workspace_refresh(state, apply=True) == {'state': 'not-configured'}
        for unrelated in (r'DISPLAY\LCD032\PANEL', r'DISPLAY\MTT1337\OLD'):
            marker.write_text(unrelated, encoding='ascii')
            try:
                desktop.ensure_workspace_refresh(state, apply=True)
            except RuntimeError:
                pass
            else:
                raise AssertionError('A physical or mirror monitor was accepted for refresh promotion')
        marker.write_text(r'DISPLAY\MTT1337\NEW', encoding='ascii')
        with patch('display_adaptive.supported_modes', side_effect=supports_output):
            assert desktop.ensure_workspace_refresh(state, apply=True)['state'] == 'unsupported'
            assert not changes
        with patch('display_adaptive.supported_modes', side_effect=fast_output):
            assert desktop.ensure_workspace_refresh(state)['state'] == 'validated'
            assert active is saved and changes == [2]
            result = desktop.ensure_workspace_refresh(state, apply=True)
            assert result == {'state':'upgraded','bounds':(1920,0,3840,2160),'refresh':120}
            assert changes == [2, 2, 2, 0]
            assert desktop.ensure_workspace_refresh(state, apply=True)['state'] == 'ready'
            assert changes == [2, 2, 2, 0]
            for key in (physical_key, original_vdd_key):
                assert desktop.state_signature(saved)[key] == desktop.state_signature(active)[key]
    active = saved

    with patch.object(desktop, 'name', side_effect=names), patch.object(desktop, 'paths', side_effect=snapshot), \
         patch('display_adaptive.supported_modes', side_effect=supports_output), \
         patch.object(desktop, 'api', SimpleNamespace(SetDisplayConfig=submit, EnumDisplaySettingsW=current_mode,
                                                      ChangeDisplaySettingsExW=mode_change)):
        portrait = desktop.plan_workspace_mode(True, target=new_key)
        assert portrait.gdi_mode[0] == '\\\\.\\DISPLAY3'
        result = desktop.apply_workspace(portrait)
        assert desktop.verified_workspace(portrait, result).target.rotation == 2


verify_virtual_aware_paths()


print('Verified supplied mirror, independent real 4K, portrait rotation, rate fallback, persistence and rollback.')
