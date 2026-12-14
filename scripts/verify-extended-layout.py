"""Offline verification for extended_layout.py using in-memory CCD snapshots only."""

import contextlib
import ctypes as c
from ctypes import wintypes as w
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from display_clone import APPLY, INVALID, SAVE, SUPPLIED, VALIDATE, Luid, Mode, PathInfo, Rate
import display_workspace as dw
import extended_layout as el


PHYS_ADAPTER = Luid(100, 0)
MIRROR_ADAPTER = Luid(200, 0)
WORK4K_ADAPTER = Luid(300, 0)
NEW_ADAPTER = Luid(400, 0)
EXTRA2_ADAPTER = Luid(500, 0)
REBOOT_MIRROR_ADAPTER = Luid(201, 0)

INST_PHYS = r'display\lcd032\panel'
INST_MIRROR = r'display\mtt1337\old'
INST_4K = r'display\mtt1337\work4k'
INST_NEW = r'display\mtt1337\extnew'
INST_EXTRA2 = r'display\mtt1337\ext2'
INST_EXT_PHYS = r'display\ext999\phys2'


def make_source_mode(source_id, adapter_id, bounds):
    x, y, width, height = bounds
    mode = Mode(type=1, id=source_id, adapter=adapter_id)
    image = dw.SourceMode(width, height, dw.PIXEL_FORMAT_32BPP, w.POINT(x, y))
    c.memmove(c.byref(mode.signal), c.byref(image), c.sizeof(image))
    return mode


def make_target_mode(target_id, adapter_id, width, height, refresh):
    mode = Mode(type=2, id=target_id, adapter=adapter_id)
    mode.signal.active.width, mode.signal.active.height = width, height
    mode.signal.total.width, mode.signal.total.height = width + 280, height + 45
    mode.signal.vertical = Rate(refresh, 1)
    mode.signal.scan = 1
    return mode


def make_virtual_snapshot(specs):
    """Build a virtual-aware CCD snapshot from [(adapter, source_id, target_id, bounds, hz, clone_group)]."""
    records = []
    modes = []
    for adapter_id, source_id, target_id, bounds, hz, clone_group in specs:
        path = PathInfo()
        path.source.id = source_id
        path.source.adapter = adapter_id
        path.target.id = target_id
        path.target.adapter = adapter_id
        path.target.technology = 5
        path.target.available = True
        path.target.rotation = 1
        path.target.scaling = 1
        path.target.scan = 1
        path.target.refresh = Rate(hz, 1)
        path.flags = dw.PATH_ACTIVE | dw.VIRTUAL_MODE
        first = len(modes)
        modes += [
            make_target_mode(target_id, adapter_id, bounds[2], bounds[3], hz),
            make_source_mode(source_id, adapter_id, bounds),
            Mode(type=3, id=target_id, adapter=adapter_id),
        ]
        group = dw.INVALID_INDEX_16 if clone_group is None else clone_group
        path.source.mode = ((first + 1) << 16) | group
        path.target.mode = (first << 16) | (first + 2)
        records.append(path)
    return dw.snapshot_from(records, modes)


def key_of(adapter_id, target_id):
    return (adapter_id.high, adapter_id.low, target_id)


class FakeWindowsCCD:
    def __init__(self, initial_snapshot, target_names, *, reject_validate=False, wrong_apply_size=None,
                 drop_4k_refresh=False):
        self.current = initial_snapshot
        self.target_names = dict(target_names)
        self.calls = []
        self.reject_validate = reject_validate
        self.wrong_apply_size = wrong_apply_size
        self.drop_4k_refresh = drop_4k_refresh

    def paths(self, flags=2):
        assert flags & dw.VIRTUAL_QUERY
        return self.current

    def name(self, record, is_target):
        if not is_target:
            return SimpleNamespace(name='\\\\.\\DISPLAY1')
        key = dw.record_key(record)
        info = self.target_names[key]
        return SimpleNamespace(**info)

    def SetDisplayConfig(self, count, records, mode_count, modes, flags):
        assert flags & SUPPLIED
        assert flags & dw.VIRTUAL_SUPPLIED
        self.calls.append((count, flags))
        if flags & VALIDATE:
            return 1610 if self.reject_validate else 0
        assert flags & APPLY
        cloned_records = [PathInfo.from_buffer_copy(r) for r in records[:count]]
        cloned_modes = [Mode.from_buffer_copy(m) for m in modes[:mode_count]]
        proposed = dw.snapshot_from(cloned_records, cloned_modes)

        # Materialize cleared target modes (INVALID) into concrete virtual-aware target timings.
        new_records = list(cloned_records)
        new_modes = list(cloned_modes)
        for idx, path in enumerate(new_records):
            if path.target.mode == INVALID:
                src_bounds = dw.source_bounds(proposed, path)
                w_px, h_px = src_bounds[2], src_bounds[3]
                hz = int(round(path.target.refresh.hz()))
                key = dw.record_key(path.target)
                if self.wrong_apply_size and key == key_of(NEW_ADAPTER, 1):
                    w_px, h_px = self.wrong_apply_size
                if self.drop_4k_refresh and key == key_of(WORK4K_ADAPTER, 1):
                    hz = 60
                t_idx = len(new_modes)
                new_modes.append(make_target_mode(path.target.id, path.target.adapter, w_px, h_px, hz))
                d_idx = len(new_modes)
                new_modes.append(Mode(type=3, id=path.target.id, adapter=path.target.adapter))
                path = PathInfo.from_buffer_copy(path)
                path.target.mode = (t_idx << 16) | d_idx
                new_records[idx] = path
        self.current = dw.snapshot_from(new_records, new_modes)
        return 0


BASE_NAMES = {
    key_of(PHYS_ADAPTER, 1): {
        'path': r'\\?\DISPLAY#LCD032#PANEL#{e6f07b5f}',
        'friendly': 'Physical Panel',
        'manufacturer': 12,
        'product': 1,
    },
    key_of(MIRROR_ADAPTER, 1): {
        'path': r'\\?\DISPLAY#MTT1337#OLD#{e6f07b5f}',
        'friendly': 'VDD by MTT',
        'manufacturer': 34,
        'product': 2,
    },
    key_of(REBOOT_MIRROR_ADAPTER, 1): {
        'path': r'\\?\DISPLAY#MTT1337#OLD#{e6f07b5f}',
        'friendly': 'VDD by MTT',
        'manufacturer': 34,
        'product': 2,
    },
    key_of(WORK4K_ADAPTER, 1): {
        'path': r'\\?\DISPLAY#MTT1337#WORK4K#{e6f07b5f}',
        'friendly': 'VDD by MTT',
        'manufacturer': 34,
        'product': 2,
    },
    key_of(NEW_ADAPTER, 1): {
        'path': r'\\?\DISPLAY#MTT1337#EXTNEW#{e6f07b5f}',
        'friendly': 'VDD by MTT',
        'manufacturer': 34,
        'product': 2,
    },
    key_of(EXTRA2_ADAPTER, 1): {
        'path': r'\\?\DISPLAY#MTT1337#EXT2#{e6f07b5f}',
        'friendly': 'VDD by MTT',
        'manufacturer': 34,
        'product': 2,
    },
}


def run_cli(argv):
    stdout = io.StringIO()
    with contextlib.redirect_stdout(stdout):
        code = el.main(argv)
    assert code == 0
    return json.loads(stdout.getvalue())


def expect_error(fn, exc_type=RuntimeError, match=None):
    try:
        fn()
    except exc_type as error:
        if match is not None:
            assert match in str(error), f'Expected {match!r} in {str(error)!r}'
    else:
        raise AssertionError(f'Expected {exc_type.__name__} to be raised')


def verify_save_add_rollback_and_multi_independent():
    base_3 = make_virtual_snapshot([
        (PHYS_ADAPTER, 0, 1, (0, 0, 1920, 1080), 60, 0),
        (MIRROR_ADAPTER, 0, 1, (0, 0, 1920, 1080), 120, 0),
        (WORK4K_ADAPTER, 0, 1, (1920, 0, 3840, 2160), 120, None),
    ])
    all_cloned_4 = make_virtual_snapshot([
        (PHYS_ADAPTER, 0, 1, (0, 0, 1920, 1080), 60, 0),
        (MIRROR_ADAPTER, 0, 1, (0, 0, 1920, 1080), 60, 0),
        (WORK4K_ADAPTER, 0, 1, (0, 0, 1920, 1080), 60, 0),
        (NEW_ADAPTER, 0, 1, (0, 0, 1920, 1080), 60, 0),
    ])

    with TemporaryDirectory() as tmp, patch.object(el.time, 'sleep'):
        baseline_file = Path(tmp, 'baseline.json')

        # 1. Save 3-monitor baseline (mirror + independent 4K120).
        ccd = FakeWindowsCCD(base_3, BASE_NAMES)
        with patch.object(dw, 'paths', ccd.paths), patch.object(dw, 'name', ccd.name), patch.object(dw, 'api', ccd):
            saved_out = run_cli(['--save', str(baseline_file)])
            assert saved_out['primaryInstance'] == INST_PHYS
            assert saved_out['mirrorVddInstance'] == INST_MIRROR
            assert saved_out['independentInstances'] == [INST_4K]
            assert saved_out['monitorCount'] == 3
            assert not ccd.calls

        # Reject saving an all-cloned broken layout.
        ccd_broken = FakeWindowsCCD(all_cloned_4, BASE_NAMES)
        with patch.object(dw, 'paths', ccd_broken.paths), patch.object(dw, 'name', ccd_broken.name), \
             patch.object(dw, 'api', ccd_broken):
            expect_error(lambda: el.save_baseline(Path(tmp, 'broken.json')), RuntimeError, 'at (0, 0)')

        # 2. All 4 monitors cloned -> validate-only (2k) does NOT apply.
        ccd = FakeWindowsCCD(all_cloned_4, BASE_NAMES)
        with patch.object(dw, 'paths', ccd.paths), patch.object(dw, 'name', ccd.name), patch.object(dw, 'api', ccd):
            res = run_cli(['--baseline', str(baseline_file), '--quality', '2k'])
            assert res['validated'] is True and res['applied'] is False and res['persisted'] is False
            assert res['addedInstance'] == INST_NEW
            assert res['monitors'][INST_4K]['bounds'] == [1920, 0, 3840, 2160]
            assert res['monitors'][INST_4K]['refresh'] == 120.0
            assert res['monitors'][INST_NEW]['bounds'] == [5760, 0, 2560, 1440]
            assert res['monitors'][INST_NEW]['refresh'] == 60.0
            assert ccd.calls == [(4, SUPPLIED | dw.VIRTUAL_SUPPLIED | VALIDATE)]
            assert ccd.current is all_cloned_4

            # Apply 2k: recovers 4K120 + places new VDD at (5760, 0, 2560, 1440)@60, persists & re-verifies.
            res_apply = run_cli(['--baseline', str(baseline_file), '--quality', '2k', '--apply'])
            assert res_apply['applied'] is True and res_apply['persisted'] is True
            assert ccd.calls[-2:] == [
                (4, SUPPLIED | dw.VIRTUAL_SUPPLIED | APPLY),
                (4, SUPPLIED | dw.VIRTUAL_SUPPLIED | APPLY | SAVE),
            ]
            active_after = dw.active_paths(ccd.current)
            assert dw.source_bounds(ccd.current, active_after[key_of(PHYS_ADAPTER, 1)]) == (0, 0, 1920, 1080)
            assert dw.source_bounds(ccd.current, active_after[key_of(MIRROR_ADAPTER, 1)]) == (0, 0, 1920, 1080)
            assert dw.source_bounds(ccd.current, active_after[key_of(WORK4K_ADAPTER, 1)]) == (1920, 0, 3840, 2160)
            assert dw.target_mode(ccd.current, active_after[key_of(WORK4K_ADAPTER, 1)]).signal.vertical.hz() == 120
            assert dw.source_bounds(ccd.current, active_after[key_of(NEW_ADAPTER, 1)]) == (5760, 0, 2560, 1440)
            assert dw.target_mode(ccd.current, active_after[key_of(NEW_ADAPTER, 1)]).signal.vertical.hz() == 60

            # 3. Save 4-monitor baseline (already has 2 independent screens) and add a 5th screen at 4K@60.
            baseline4_file = Path(tmp, 'baseline4.json')
            saved4 = run_cli(['--save', str(baseline4_file)])
            assert saved4['independentInstances'] == [INST_4K, INST_NEW]

            five_live = make_virtual_snapshot([
                (PHYS_ADAPTER, 0, 1, (0, 0, 1920, 1080), 60, 0),
                (MIRROR_ADAPTER, 0, 1, (0, 0, 1920, 1080), 60, 0),
                (WORK4K_ADAPTER, 0, 1, (1920, 0, 3840, 2160), 120, None),
                (NEW_ADAPTER, 0, 1, (5760, 0, 2560, 1440), 60, None),
                (EXTRA2_ADAPTER, 0, 1, (0, 0, 1920, 1080), 60, 0),
            ])
            ccd.current = five_live
            ccd.calls.clear()
            res5 = run_cli(['--baseline', str(baseline4_file), '--quality', '4k', '--apply'])
            assert res5['addedInstance'] == INST_EXTRA2
            assert res5['monitors'][INST_EXTRA2]['bounds'] == [8320, 0, 3840, 2160]
            assert res5['monitors'][INST_EXTRA2]['refresh'] == 60.0

        # 4. Rollback if Windows applies wrong resolution on new VDD or drops 4K120 to 4K60.
        for kwargs, err_substr in (
            ({'wrong_apply_size': (1920, 1080)}, INST_NEW),
            ({'drop_4k_refresh': True}, INST_4K),
        ):
            ccd_bad = FakeWindowsCCD(all_cloned_4, BASE_NAMES, **kwargs)
            before_sig = dw.state_signature(all_cloned_4)
            with patch.object(dw, 'paths', ccd_bad.paths), patch.object(dw, 'name', ccd_bad.name), \
                 patch.object(dw, 'api', ccd_bad):
                plan = el.plan_add_screen(el.load_baseline(baseline_file), '2k')
                expect_error(lambda: el.apply_layout(plan, persist=True), RuntimeError, err_substr)
                assert dw.state_signature(ccd_bad.current) == before_sig
                assert ccd_bad.calls[-1] == (4, SUPPLIED | dw.VIRTUAL_SUPPLIED | APPLY)

        # 5. Mismatch / refusal tests (zero SetDisplayConfig calls).
        baseline = el.load_baseline(baseline_file)
        # 0 extra monitors
        ccd0 = FakeWindowsCCD(base_3, BASE_NAMES)
        with patch.object(dw, 'paths', ccd0.paths), patch.object(dw, 'name', ccd0.name), patch.object(dw, 'api', ccd0):
            expect_error(lambda: el.plan_add_screen(baseline, '2k'), RuntimeError, 'found 0')
            assert not ccd0.calls
        # 2 extra monitors
        five_cloned = make_virtual_snapshot([
            (PHYS_ADAPTER, 0, 1, (0, 0, 1920, 1080), 60, 0),
            (MIRROR_ADAPTER, 0, 1, (0, 0, 1920, 1080), 60, 0),
            (WORK4K_ADAPTER, 0, 1, (0, 0, 1920, 1080), 60, 0),
            (NEW_ADAPTER, 0, 1, (0, 0, 1920, 1080), 60, 0),
            (EXTRA2_ADAPTER, 0, 1, (0, 0, 1920, 1080), 60, 0),
        ])
        ccd2 = FakeWindowsCCD(five_cloned, BASE_NAMES)
        with patch.object(dw, 'paths', ccd2.paths), patch.object(dw, 'name', ccd2.name), patch.object(dw, 'api', ccd2):
            expect_error(lambda: el.plan_add_screen(baseline, '2k'), RuntimeError, 'found 2')
            assert not ccd2.calls
        # New monitor is physical, not virtual
        phys_names = dict(BASE_NAMES)
        phys_names[key_of(NEW_ADAPTER, 1)] = {
            'path': r'\\?\DISPLAY#EXT999#PHYS2#{e6f07b5f}',
            'friendly': 'External Monitor',
            'manufacturer': 99,
            'product': 9,
        }
        ccd_phys = FakeWindowsCCD(all_cloned_4, phys_names)
        with patch.object(dw, 'paths', ccd_phys.paths), patch.object(dw, 'name', ccd_phys.name), \
             patch.object(dw, 'api', ccd_phys):
            expect_error(lambda: el.plan_add_screen(baseline, '2k'), RuntimeError, 'not a virtual display')
            assert not ccd_phys.calls


def verify_extend_mirror_and_restore():
    base_3 = make_virtual_snapshot([
        (PHYS_ADAPTER, 0, 1, (0, 0, 1920, 1080), 60, 0),
        (MIRROR_ADAPTER, 0, 1, (0, 0, 1920, 1080), 120, 0),
        (WORK4K_ADAPTER, 0, 1, (1920, 0, 3840, 2160), 120, None),
    ])

    with TemporaryDirectory() as tmp, patch.object(el.time, 'sleep'):
        baseline_file = Path(tmp, 'baseline.json')
        ccd = FakeWindowsCCD(base_3, BASE_NAMES)
        with patch.object(dw, 'paths', ccd.paths), patch.object(dw, 'name', ccd.name), patch.object(dw, 'api', ccd):
            run_cli(['--save', str(baseline_file)])

            # Validate-only --extend-mirror
            res_val = run_cli(['--extend-mirror', '--baseline', str(baseline_file)])
            assert res_val['action'] == 'extend-mirror'
            assert res_val['validated'] is True and res_val['applied'] is False
            assert res_val['mirrorPair'] is None
            assert res_val['monitors'][INST_PHYS]['bounds'] == [0, 0, 1920, 1080]
            assert res_val['monitors'][INST_4K]['bounds'] == [1920, 0, 3840, 2160]
            assert res_val['monitors'][INST_MIRROR]['bounds'] == [5760, 0, 2560, 1440]
            assert res_val['monitors'][INST_MIRROR]['refresh'] == 60.0
            assert ccd.calls == [(3, SUPPLIED | dw.VIRTUAL_SUPPLIED | VALIDATE)]

            # Apply --extend-mirror
            res_ext = run_cli(['--extend-mirror', '--baseline', str(baseline_file), '--apply'])
            assert res_ext['applied'] is True and res_ext['persisted'] is True
            active_ext = dw.active_paths(ccd.current)
            assert dw.source_bounds(ccd.current, active_ext[key_of(PHYS_ADAPTER, 1)]) == (0, 0, 1920, 1080)
            assert dw.source_bounds(ccd.current, active_ext[key_of(WORK4K_ADAPTER, 1)]) == (1920, 0, 3840, 2160)
            assert dw.source_bounds(ccd.current, active_ext[key_of(MIRROR_ADAPTER, 1)]) == (5760, 0, 2560, 1440)
            assert dw.target_mode(ccd.current, active_ext[key_of(MIRROR_ADAPTER, 1)]).signal.vertical.hz() == 60

            # --restore validates and restores mirror VDD back to (0, 0, 1920, 1080)@120.
            ccd.calls.clear()
            res_rest_val = run_cli(['--restore', '--baseline', str(baseline_file)])
            assert res_rest_val['action'] == 'restore' and res_rest_val['applied'] is False
            assert ccd.calls == [(3, SUPPLIED | dw.VIRTUAL_SUPPLIED | VALIDATE)]

            res_rest = run_cli(['--restore', '--baseline', str(baseline_file), '--apply'])
            assert res_rest['applied'] is True and res_rest['persisted'] is True
            active_rest = dw.active_paths(ccd.current)
            assert dw.source_bounds(ccd.current, active_rest[key_of(MIRROR_ADAPTER, 1)]) == (0, 0, 1920, 1080)
            assert dw.target_mode(ccd.current, active_rest[key_of(MIRROR_ADAPTER, 1)]).signal.vertical.hz() == 120
            assert dw.source_bounds(ccd.current, active_rest[key_of(WORK4K_ADAPTER, 1)]) == (1920, 0, 3840, 2160)

            # --restore with changed adapter LUID (remapped by monitor_instance).
            rebooted_ext = make_virtual_snapshot([
                (PHYS_ADAPTER, 0, 1, (0, 0, 1920, 1080), 60, None),
                (REBOOT_MIRROR_ADAPTER, 0, 1, (5760, 0, 2560, 1440), 60, None),
                (WORK4K_ADAPTER, 0, 1, (1920, 0, 3840, 2160), 120, None),
            ])
            ccd.current = rebooted_ext
            ccd.calls.clear()
            res_reboot = run_cli(['--restore', '--baseline', str(baseline_file), '--apply'])
            assert res_reboot['applied'] is True
            active_rb = dw.active_paths(ccd.current)
            assert dw.source_bounds(ccd.current, active_rb[key_of(REBOOT_MIRROR_ADAPTER, 1)]) == (0, 0, 1920, 1080)
            assert dw.target_mode(ccd.current, active_rb[key_of(REBOOT_MIRROR_ADAPTER, 1)]).signal.vertical.hz() == 120

            # --restore and --extend-mirror refuse when live device set does not exactly match baseline.
            extra_4 = make_virtual_snapshot([
                (PHYS_ADAPTER, 0, 1, (0, 0, 1920, 1080), 60, 0),
                (MIRROR_ADAPTER, 0, 1, (0, 0, 1920, 1080), 120, 0),
                (WORK4K_ADAPTER, 0, 1, (1920, 0, 3840, 2160), 120, None),
                (NEW_ADAPTER, 0, 1, (5760, 0, 2560, 1440), 60, None),
            ])
            ccd.current = extra_4
            ccd.calls.clear()
            baseline = el.load_baseline(baseline_file)
            expect_error(lambda: el.plan_restore_baseline(baseline), RuntimeError, 'does not exactly match')
            expect_error(lambda: el.plan_extend_mirror(baseline), RuntimeError, 'does not exactly match')
            assert not ccd.calls


def verify_cli_argument_guards():
    for bad_argv in (
        [],
        ['--save', 'a.json', '--apply'],
        ['--save', 'a.json', '--baseline', 'b.json'],
        ['--quality', '2k'],
        ['--extend-mirror'],
        ['--restore'],
        ['--extend-mirror', '--baseline', 'b.json', '--quality', '2k'],
        ['--restore', '--baseline', 'b.json', '--quality', '2k'],
    ):
        with contextlib.redirect_stderr(io.StringIO()):
            expect_error(lambda argv=bad_argv: el.main(argv), SystemExit)


verify_save_add_rollback_and_multi_independent()
verify_extend_mirror_and_restore()
verify_cli_argument_guards()

print('Verified extended_layout baseline save/load, 2K/4K add-screen recovery, rollback, extend-mirror, restore, and mismatch guards.')
