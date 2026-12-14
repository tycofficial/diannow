"""Manage multi-display VDD layouts via Windows CCD virtual-aware paths."""

import argparse
import ctypes as c
from ctypes import wintypes as w
from dataclasses import dataclass
import json
from pathlib import Path
import tempfile
import threading
import time

from display_clone import APPLY, INVALID, SAVE, VALIDATE, Mode, PathInfo, Rate, Signal
import display_workspace as dw


SCHEMA_VERSION = 1
BASELINE_KIND = 'extended-layout-baseline'
QUALITY_MODES = {
    '2k': (2560, 1440),
    '4k': (3840, 2160),
}
EXTEND_MIRROR_SIZE = (2560, 1440)
DEFAULT_NEW_REFRESH = 60
LANDSCAPE_ROTATION = 1
DEFAULT_SCALING = 1
PROGRESSIVE_SCAN = 1
LAYOUT_LOCK = threading.Lock()


class LayoutModeUnsupported(RuntimeError):
    """Raised when Windows CCD rejects a proposed layout during validation."""


@dataclass(frozen=True)
class SavedMonitor:
    instance: str
    role: str
    virtual: bool
    model: tuple
    bounds: tuple
    rotation: int
    scaling: int
    refresh: float
    refresh_rate: tuple
    scan: int
    active_size: tuple
    timing_bytes: bytes
    target_key: tuple
    source_key: tuple


@dataclass(frozen=True)
class BaselineLayout:
    snapshot: tuple
    virtual_aware: bool
    monitors: dict
    primary_instance: str
    mirror_vdd_instance: str
    independent_instances: tuple


@dataclass(frozen=True)
class ExpectedMonitor:
    instance: str
    role: str
    bounds: tuple
    rotation: int
    active_size: tuple
    refresh: float
    scan: int
    source_key: tuple | None = None


@dataclass(frozen=True)
class LayoutPlan:
    action: str
    before: tuple
    proposed: tuple
    preserved_signatures: dict
    expected_monitors: dict
    primary_instance: str
    mirror_pair: tuple | None
    changed_instances: tuple
    added_instance: str | None = None


def matches_mode_timing(timing, width, height, refresh, scan=PROGRESSIVE_SCAN):
    return (
        sorted((timing.active.width, timing.active.height)) == sorted((width, height))
        and abs(timing.vertical.hz() - refresh) < 0.2
        and timing.scan == scan
    )


def _valid_instance(value):
    if not isinstance(value, str):
        return False
    normalized = value.casefold()
    parts = normalized.split('\\')
    return len(parts) == 3 and parts[0] == 'display' and all(parts)


def _query_virtual_active():
    current = dw.paths(2 | dw.VIRTUAL_QUERY)
    active = dw.active_paths(current)
    if not active or not all(path.flags & dw.VIRTUAL_MODE for path in active.values()):
        raise RuntimeError('Windows did not expose virtual-aware active display paths')
    by_instance = {}
    for key, path in active.items():
        inst = dw.monitor_instance(path)
        if inst in by_instance:
            raise RuntimeError(f'Duplicate monitor instance ID reported by Windows: {inst}')
        by_instance[inst] = key
    return current, active, by_instance


def _clone_snapshot(snapshot):
    count, records, mode_count, modes, _ = snapshot
    return dw.snapshot_from(
        [PathInfo.from_buffer_copy(path) for path in records[:count]],
        [Mode.from_buffer_copy(mode) for mode in modes[:mode_count]],
    )


def _monitor_payload(snapshot, path, role):
    inst = dw.monitor_instance(path)
    model = dw.target_model(path.target)
    bounds = dw.source_bounds(snapshot, path)
    timing = dw.target_mode(snapshot, path).signal
    refresh_hz = timing.vertical.hz() or path.target.refresh.hz()
    if timing.vertical.denominator:
        rate = (int(timing.vertical.numerator), int(timing.vertical.denominator))
    elif path.target.refresh.denominator:
        rate = (int(path.target.refresh.numerator), int(path.target.refresh.denominator))
    else:
        rate = (round(refresh_hz), 1)
    return {
        'instance': inst,
        'role': role,
        'virtual': bool(model[0]),
        'model': [model[1], int(model[2]), int(model[3]), model[4]],
        'bounds': [int(v) for v in bounds],
        'rotation': int(path.target.rotation),
        'scaling': int(path.target.scaling),
        'refresh': float(refresh_hz),
        'refreshRate': [int(rate[0]), int(rate[1])],
        'scan': int(timing.scan or path.target.scan or PROGRESSIVE_SCAN),
        'activeSize': [int(timing.active.width), int(timing.active.height)],
        'timingHex': bytes(timing).hex(),
        'targetKey': [int(v) for v in dw.record_key(path.target)],
        'sourceKey': [int(v) for v in dw.record_key(path.source)],
    }


def capture_baseline():
    """Read and validate the live mirror + independent screen(s) layout."""
    current, active, by_instance = _query_virtual_active()
    at_origin = [
        (inst, key, active[key])
        for inst, key in by_instance.items()
        if dw.source_bounds(current, active[key])[:2] == (0, 0)
    ]
    if len(at_origin) != 2:
        raise RuntimeError(
            f'Expected exactly 2 mirrored outputs at (0, 0) when saving baseline, found {len(at_origin)}'
        )
    origin_bounds = {dw.source_bounds(current, path) for _, _, path in at_origin}
    if len(origin_bounds) != 1:
        raise RuntimeError('The two outputs at (0, 0) do not share identical mirror bounds')

    physical_origin = [item for item in at_origin if not dw.target_model(item[2].target)[0]]
    virtual_origin = [item for item in at_origin if dw.target_model(item[2].target)[0]]
    if len(physical_origin) != 1 or len(virtual_origin) != 1:
        raise RuntimeError('Baseline mirror must contain exactly one physical primary and one virtual VDD')

    primary_inst, primary_key, primary_path = physical_origin[0]
    mirror_inst, mirror_key, mirror_path = virtual_origin[0]
    mirror_sources = {dw.record_key(primary_path.source), dw.record_key(mirror_path.source)}

    independents = []
    seen_sources = set()
    seen_origins = set()
    for inst, key in by_instance.items():
        if inst in (primary_inst, mirror_inst):
            continue
        path = active[key]
        if not dw.target_model(path.target)[0]:
            raise RuntimeError(f'Independent baseline monitor {inst} is not a virtual display')
        src_key = dw.record_key(path.source)
        if src_key in mirror_sources or src_key in seen_sources:
            raise RuntimeError(f'Independent baseline monitor {inst} does not have a distinct CCD source')
        origin = dw.source_bounds(current, path)[:2]
        if origin in seen_origins:
            raise RuntimeError(f'Independent baseline monitor {inst} overlaps another independent origin')
        seen_sources.add(src_key)
        seen_origins.add(origin)
        independents.append((inst, path))

    if not independents:
        raise RuntimeError('Baseline must include at least one independent virtual display alongside the mirror')

    monitors = {
        primary_inst: _monitor_payload(current, primary_path, 'physical_primary'),
        mirror_inst: _monitor_payload(current, mirror_path, 'mirror_vdd'),
    }
    independent_instances = []
    for inst, path in sorted(independents, key=lambda item: (dw.source_bounds(current, item[1])[:2], item[0])):
        monitors[inst] = _monitor_payload(current, path, 'independent')
        independent_instances.append(inst)

    count, records, mode_count, modes, _ = current
    return {
        'schema': SCHEMA_VERSION,
        'kind': BASELINE_KIND,
        'pathSize': c.sizeof(PathInfo),
        'modeSize': c.sizeof(Mode),
        'virtualAware': True,
        'paths': [bytes(record).hex() for record in records[:count]],
        'modes': [bytes(mode).hex() for mode in modes[:mode_count]],
        'monitors': monitors,
        'primaryInstance': primary_inst,
        'mirrorVddInstance': mirror_inst,
        'independentInstances': independent_instances,
    }


def save_baseline(filepath):
    """Capture the live layout and atomically write the baseline JSON file."""
    with LAYOUT_LOCK:
        payload = capture_baseline()
        target = Path(filepath)
        target.parent.mkdir(parents=True, exist_ok=True)
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode='w',
                encoding='utf-8',
                dir=target.parent,
                prefix=f'.{target.name}.',
                suffix='.tmp',
                delete=False,
            ) as handle:
                temp_path = Path(handle.name)
                json.dump(payload, handle, indent=2, sort_keys=True)
            temp_path.replace(target)
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)
        return payload


def _parse_saved_monitor(key, raw):
    if not isinstance(raw, dict):
        raise ValueError('Invalid monitor entry in baseline file')
    inst = str(raw.get('instance', '')).casefold()
    if inst != key.casefold() or not _valid_instance(inst):
        raise ValueError(f'Invalid monitor instance key in baseline: {key}')
    role = raw.get('role')
    if role not in ('physical_primary', 'mirror_vdd', 'independent'):
        raise ValueError(f'Unknown monitor role in baseline: {role}')
    model = raw.get('model')
    bounds = raw.get('bounds')
    rate = raw.get('refreshRate')
    active_size = raw.get('activeSize')
    target_key = raw.get('targetKey')
    source_key = raw.get('sourceKey')
    if (
        not isinstance(model, list) or len(model) != 4
        or not isinstance(bounds, list) or len(bounds) != 4
        or not isinstance(rate, list) or len(rate) != 2 or int(rate[1]) <= 0
        or not isinstance(active_size, list) or len(active_size) != 2
        or not isinstance(target_key, list) or len(target_key) != 3
        or not isinstance(source_key, list) or len(source_key) != 3
    ):
        raise ValueError(f'Malformed geometry or timing metadata for monitor {inst}')
    timing_bytes = bytes.fromhex(raw['timingHex'])
    if len(timing_bytes) != c.sizeof(Signal):
        raise ValueError(f'Invalid Signal timing payload size for monitor {inst}')
    return SavedMonitor(
        instance=inst,
        role=role,
        virtual=bool(raw.get('virtual')),
        model=(bool(raw.get('virtual')), str(model[0]), int(model[1]), int(model[2]), str(model[3])),
        bounds=tuple(int(v) for v in bounds),
        rotation=int(raw['rotation']),
        scaling=int(raw['scaling']),
        refresh=float(raw['refresh']),
        refresh_rate=(int(rate[0]), int(rate[1])),
        scan=int(raw['scan']),
        active_size=(int(active_size[0]), int(active_size[1])),
        timing_bytes=timing_bytes,
        target_key=tuple(int(v) for v in target_key),
        source_key=tuple(int(v) for v in source_key),
    )


def load_baseline(filepath):
    """Load and strictly validate a saved extended-layout baseline JSON file."""
    raw = json.loads(Path(filepath).read_text(encoding='utf-8-sig'))
    if (
        not isinstance(raw, dict)
        or raw.get('schema') != SCHEMA_VERSION
        or raw.get('kind') != BASELINE_KIND
        or raw.get('pathSize') != c.sizeof(PathInfo)
        or raw.get('modeSize') != c.sizeof(Mode)
    ):
        raise ValueError('Unrecognized or incompatible extended-layout baseline file')
    records = [PathInfo.from_buffer_copy(bytes.fromhex(item)) for item in raw['paths']]
    modes = [Mode.from_buffer_copy(bytes.fromhex(item)) for item in raw['modes']]
    snapshot = dw.snapshot_from(records, modes)
    raw_monitors = raw.get('monitors')
    if not isinstance(raw_monitors, dict) or len(raw_monitors) < 3:
        raise ValueError('Baseline must contain mirror pair and at least one independent display')
    monitors = {}
    for key, value in raw_monitors.items():
        parsed = _parse_saved_monitor(key, value)
        monitors[parsed.instance] = parsed

    primary_inst = str(raw.get('primaryInstance', '')).casefold()
    mirror_inst = str(raw.get('mirrorVddInstance', '')).casefold()
    ind_raw = raw.get('independentInstances')
    if (
        primary_inst not in monitors
        or mirror_inst not in monitors
        or primary_inst == mirror_inst
        or not isinstance(ind_raw, list)
        or not ind_raw
    ):
        raise ValueError('Baseline is missing required primary, mirror, or independent monitor entries')

    independent_instances = tuple(str(item).casefold() for item in ind_raw)
    if (
        len(set(independent_instances)) != len(independent_instances)
        or any(inst not in monitors or inst in (primary_inst, mirror_inst) for inst in independent_instances)
        or len(monitors) != 2 + len(independent_instances)
    ):
        raise ValueError('Baseline independent monitor list does not match monitor map')

    primary = monitors[primary_inst]
    mirror_vdd = monitors[mirror_inst]
    if primary.role != 'physical_primary' or primary.virtual or primary.bounds[:2] != (0, 0):
        raise ValueError('Baseline primary monitor must be a physical display at (0, 0)')
    if mirror_vdd.role != 'mirror_vdd' or not mirror_vdd.virtual or mirror_vdd.bounds != primary.bounds:
        raise ValueError('Baseline mirror VDD must be a virtual display matching primary bounds')
    for inst in independent_instances:
        mon = monitors[inst]
        if mon.role != 'independent' or not mon.virtual or mon.bounds[:2] == (0, 0):
            raise ValueError(f'Baseline independent monitor {inst} is invalid')

    return BaselineLayout(
        snapshot=snapshot,
        virtual_aware=bool(raw.get('virtualAware', True)),
        monitors=monitors,
        primary_instance=primary_inst,
        mirror_vdd_instance=mirror_inst,
        independent_instances=independent_instances,
    )


def _check_monitor_identity(path, saved):
    model = dw.target_model(path.target)
    if model != saved.model:
        raise RuntimeError(
            f'Connected monitor {saved.instance} model changed: observed {model}, expected {saved.model}'
        )


def _check_primary_and_mirror_live(current, active, by_instance, baseline, *, require_mirror_at_origin=True):
    primary_key = by_instance[baseline.primary_instance]
    mirror_key = by_instance[baseline.mirror_vdd_instance]
    primary_path = active[primary_key]
    mirror_path = active[mirror_key]
    saved_primary = baseline.monitors[baseline.primary_instance]
    saved_mirror = baseline.monitors[baseline.mirror_vdd_instance]

    _check_monitor_identity(primary_path, saved_primary)
    _check_monitor_identity(mirror_path, saved_mirror)

    if dw.source_bounds(current, primary_path) != saved_primary.bounds:
        raise RuntimeError('Live physical primary display geometry no longer matches baseline')
    if primary_path.target.rotation != saved_primary.rotation or primary_path.target.scaling != saved_primary.scaling:
        raise RuntimeError('Live physical primary display rotation or scaling no longer matches baseline')
    primary_timing = dw.target_mode(current, primary_path).signal
    if not matches_mode_timing(
        primary_timing,
        saved_primary.active_size[0],
        saved_primary.active_size[1],
        saved_primary.refresh,
        saved_primary.scan,
    ):
        raise RuntimeError('Live physical primary display timing no longer matches baseline')

    if require_mirror_at_origin:
        if dw.source_bounds(current, mirror_path) != saved_mirror.bounds:
            raise RuntimeError('Live mirror VDD geometry no longer matches baseline')
        if mirror_path.target.rotation != saved_mirror.rotation or mirror_path.target.scaling != saved_mirror.scaling:
            raise RuntimeError('Live mirror VDD rotation or scaling no longer matches baseline')

    return primary_key, mirror_key


def _live_matches_saved(snapshot, path, saved):
    if dw.source_bounds(snapshot, path) != saved.bounds:
        return False
    if path.target.rotation != saved.rotation or path.target.scaling != saved.scaling:
        return False
    timing = dw.target_mode(snapshot, path).signal
    return matches_mode_timing(
        timing,
        saved.active_size[0],
        saved.active_size[1],
        saved.refresh,
        saved.scan,
    )


def _set_virtual_source_mode(proposed, candidate, bounds, *, clear_clone_group=True):
    x, y, width, height = bounds
    mode = dw.mode_entry(proposed, candidate.source, dw.SOURCE_MODE, virtual=True)
    source = dw.SourceMode(width, height, dw.PIXEL_FORMAT_32BPP, w.POINT(x, y))
    c.memmove(c.byref(mode.signal), c.byref(source), c.sizeof(source))
    if clear_clone_group:
        candidate.source.mode |= dw.INVALID_INDEX_16


def _apply_target_spec(proposed, candidate, current_timing, *, width, height, rotation, scaling,
                       refresh_rate, scan, saved_timing_bytes=None, mode_strategy='clear'):
    candidate.target.rotation = rotation
    candidate.target.scaling = scaling
    candidate.target.refresh = Rate(refresh_rate[0], refresh_rate[1])
    candidate.target.scan = scan
    refresh_hz = refresh_rate[0] / refresh_rate[1]
    if mode_strategy == 'saved_timing' and saved_timing_bytes is not None:
        dw.target_mode(proposed, candidate).signal = Signal.from_buffer_copy(saved_timing_bytes)
        candidate.target.mode |= dw.INVALID_INDEX_16
    elif mode_strategy == 'keep_if_matching' and matches_mode_timing(current_timing, width, height, refresh_hz, scan):
        candidate.target.mode |= dw.INVALID_INDEX_16
    else:
        candidate.target.mode = INVALID


def _snapshot_bytes(snapshot):
    count, records, mode_count, modes, _ = snapshot
    return (
        tuple(bytes(record) for record in records[:count]),
        tuple(bytes(mode) for mode in modes[:mode_count]),
    )


def _check_distinct_sources(active, mirror_keys, independent_keys):
    mirror_sources = {dw.record_key(active[key].source) for key in mirror_keys}
    seen = set()
    for key in independent_keys:
        src = dw.record_key(active[key].source)
        if src in mirror_sources or src in seen:
            raise RuntimeError('Windows did not expose distinct CCD sources for independent virtual displays')
        seen.add(src)


def _expected_from_saved(saved, source_key):
    return ExpectedMonitor(
        instance=saved.instance,
        role=saved.role,
        bounds=saved.bounds,
        rotation=saved.rotation,
        active_size=saved.active_size,
        refresh=saved.refresh,
        scan=saved.scan,
        source_key=source_key,
    )


def plan_add_screen(baseline, quality):
    """Validate adding exactly one new virtual display on the right while preserving mirror and existing screens."""
    if quality not in QUALITY_MODES:
        raise ValueError(f'Unsupported quality {quality!r}; expected one of {sorted(QUALITY_MODES)}')
    new_width, new_height = QUALITY_MODES[quality]

    current, active, by_instance = _query_virtual_active()
    baseline_instances = set(baseline.monitors)
    live_instances = set(by_instance)
    missing = sorted(baseline_instances - live_instances)
    if missing:
        raise RuntimeError(f'Baseline monitor(s) missing from live display set: {missing}')
    extras = sorted(live_instances - baseline_instances)
    if len(extras) != 1:
        raise RuntimeError(f'Expected exactly 1 newly added virtual display beyond baseline, found {len(extras)}')

    new_inst = extras[0]
    new_key = by_instance[new_inst]
    new_path = active[new_key]
    if not dw.target_model(new_path.target)[0]:
        raise RuntimeError(f'Newly added monitor {new_inst} is not a virtual display')

    primary_key, mirror_key = _check_primary_and_mirror_live(
        current, active, by_instance, baseline, require_mirror_at_origin=True
    )
    ind_keys = [by_instance[inst] for inst in baseline.independent_instances]
    for inst, key in zip(baseline.independent_instances, ind_keys):
        _check_monitor_identity(active[key], baseline.monitors[inst])

    _check_distinct_sources(active, {primary_key, mirror_key}, [*ind_keys, new_key])

    preserved_bounds = [
        baseline.monitors[baseline.primary_instance].bounds,
        baseline.monitors[baseline.mirror_vdd_instance].bounds,
        *(baseline.monitors[inst].bounds for inst in baseline.independent_instances),
    ]
    right_edge = max(b[0] + b[2] for b in preserved_bounds)
    new_bounds = (right_edge, baseline.monitors[baseline.primary_instance].bounds[1], new_width, new_height)

    preserved_signatures = {
        primary_key: dw.signature(current, active[primary_key]),
        mirror_key: dw.signature(current, active[mirror_key]),
    }
    to_restore = []
    for inst, key in zip(baseline.independent_instances, ind_keys):
        saved = baseline.monitors[inst]
        if _live_matches_saved(current, active[key], saved):
            preserved_signatures[key] = dw.signature(current, active[key])
        else:
            to_restore.append((inst, key, saved))

    live_new_timing = dw.target_mode(current, new_path).signal
    strategies = (
        ('keep_if_matching', 'keep_if_matching'),
        ('clear', 'clear'),
        ('saved_timing', 'clear'),
    )
    errors = []
    tried = set()
    for ind_strategy, new_strategy in strategies:
        proposed = _clone_snapshot(current)
        candidate_paths = dw.active_paths(proposed)
        for _inst, key, saved in to_restore:
            candidate = candidate_paths[key]
            _set_virtual_source_mode(proposed, candidate, saved.bounds, clear_clone_group=True)
            _apply_target_spec(
                proposed,
                candidate,
                dw.target_mode(current, active[key]).signal,
                width=saved.active_size[0],
                height=saved.active_size[1],
                rotation=saved.rotation,
                scaling=saved.scaling,
                refresh_rate=saved.refresh_rate,
                scan=saved.scan,
                saved_timing_bytes=saved.timing_bytes,
                mode_strategy=ind_strategy,
            )

        new_candidate = candidate_paths[new_key]
        _set_virtual_source_mode(proposed, new_candidate, new_bounds, clear_clone_group=True)
        _apply_target_spec(
            proposed,
            new_candidate,
            live_new_timing,
            width=new_width,
            height=new_height,
            rotation=LANDSCAPE_ROTATION,
            scaling=DEFAULT_SCALING,
            refresh_rate=(DEFAULT_NEW_REFRESH, 1),
            scan=PROGRESSIVE_SCAN,
            mode_strategy=new_strategy,
        )

        fingerprint = _snapshot_bytes(proposed)
        if fingerprint in tried:
            continue
        tried.add(fingerprint)
        code = dw.set_configuration(proposed, VALIDATE)
        if not code:
            expected = {
                baseline.primary_instance: _expected_from_saved(
                    baseline.monitors[baseline.primary_instance],
                    dw.record_key(active[primary_key].source),
                ),
                baseline.mirror_vdd_instance: ExpectedMonitor(
                    instance=baseline.mirror_vdd_instance,
                    role='mirror_vdd',
                    bounds=dw.source_bounds(current, active[mirror_key]),
                    rotation=active[mirror_key].target.rotation,
                    active_size=(
                        dw.target_mode(current, active[mirror_key]).signal.active.width,
                        dw.target_mode(current, active[mirror_key]).signal.active.height,
                    ),
                    refresh=dw.target_mode(current, active[mirror_key]).signal.vertical.hz(),
                    scan=dw.target_mode(current, active[mirror_key]).signal.scan,
                    source_key=dw.record_key(active[mirror_key].source),
                ),
            }
            for inst, key in zip(baseline.independent_instances, ind_keys):
                expected[inst] = _expected_from_saved(baseline.monitors[inst], dw.record_key(active[key].source))
            expected[new_inst] = ExpectedMonitor(
                instance=new_inst,
                role='independent',
                bounds=new_bounds,
                rotation=LANDSCAPE_ROTATION,
                active_size=(new_width, new_height),
                refresh=float(DEFAULT_NEW_REFRESH),
                scan=PROGRESSIVE_SCAN,
                source_key=dw.record_key(new_path.source),
            )
            changed = tuple([*(inst for inst, _, _ in to_restore), new_inst])
            return LayoutPlan(
                action=f'add-{quality}',
                before=current,
                proposed=proposed,
                preserved_signatures=preserved_signatures,
                expected_monitors=expected,
                primary_instance=baseline.primary_instance,
                mirror_pair=(baseline.primary_instance, baseline.mirror_vdd_instance),
                changed_instances=changed,
                added_instance=new_inst,
            )
        errors.append(code)

    raise LayoutModeUnsupported(
        f'Windows rejected the {quality.upper()} extended display layout ({sorted(set(errors))})'
    )


def plan_extend_mirror(baseline):
    """Explicitly convert the unique mirrored VDD into an independent 2K@60 display, keeping primary and 4K."""
    current, active, by_instance = _query_virtual_active()
    if set(by_instance) != set(baseline.monitors):
        raise RuntimeError(
            'Live display set does not exactly match baseline; refusing to extend mirror VDD'
        )

    primary_key, mirror_key = _check_primary_and_mirror_live(
        current, active, by_instance, baseline, require_mirror_at_origin=True
    )
    ind_keys = [by_instance[inst] for inst in baseline.independent_instances]
    for inst, key in zip(baseline.independent_instances, ind_keys):
        _check_monitor_identity(active[key], baseline.monitors[inst])

    _check_distinct_sources(active, {primary_key}, [mirror_key, *ind_keys])

    preserved_bounds = [
        baseline.monitors[baseline.primary_instance].bounds,
        *(baseline.monitors[inst].bounds for inst in baseline.independent_instances),
    ]
    right_edge = max(b[0] + b[2] for b in preserved_bounds)
    ext_width, ext_height = EXTEND_MIRROR_SIZE
    ext_bounds = (right_edge, baseline.monitors[baseline.primary_instance].bounds[1], ext_width, ext_height)

    preserved_signatures = {
        primary_key: dw.signature(current, active[primary_key]),
    }
    to_restore = []
    for inst, key in zip(baseline.independent_instances, ind_keys):
        saved = baseline.monitors[inst]
        if _live_matches_saved(current, active[key], saved):
            preserved_signatures[key] = dw.signature(current, active[key])
        else:
            to_restore.append((inst, key, saved))

    live_mirror_timing = dw.target_mode(current, active[mirror_key]).signal
    strategies = (
        ('keep_if_matching', 'keep_if_matching'),
        ('clear', 'clear'),
        ('saved_timing', 'clear'),
    )
    errors = []
    tried = set()
    for ind_strategy, mirror_strategy in strategies:
        proposed = _clone_snapshot(current)
        candidate_paths = dw.active_paths(proposed)
        for _inst, key, saved in to_restore:
            candidate = candidate_paths[key]
            _set_virtual_source_mode(proposed, candidate, saved.bounds, clear_clone_group=True)
            _apply_target_spec(
                proposed,
                candidate,
                dw.target_mode(current, active[key]).signal,
                width=saved.active_size[0],
                height=saved.active_size[1],
                rotation=saved.rotation,
                scaling=saved.scaling,
                refresh_rate=saved.refresh_rate,
                scan=saved.scan,
                saved_timing_bytes=saved.timing_bytes,
                mode_strategy=ind_strategy,
            )

        mirror_candidate = candidate_paths[mirror_key]
        _set_virtual_source_mode(proposed, mirror_candidate, ext_bounds, clear_clone_group=True)
        _apply_target_spec(
            proposed,
            mirror_candidate,
            live_mirror_timing,
            width=ext_width,
            height=ext_height,
            rotation=LANDSCAPE_ROTATION,
            scaling=DEFAULT_SCALING,
            refresh_rate=(DEFAULT_NEW_REFRESH, 1),
            scan=PROGRESSIVE_SCAN,
            mode_strategy=mirror_strategy,
        )

        fingerprint = _snapshot_bytes(proposed)
        if fingerprint in tried:
            continue
        tried.add(fingerprint)
        code = dw.set_configuration(proposed, VALIDATE)
        if not code:
            expected = {
                baseline.primary_instance: _expected_from_saved(
                    baseline.monitors[baseline.primary_instance],
                    dw.record_key(active[primary_key].source),
                ),
                baseline.mirror_vdd_instance: ExpectedMonitor(
                    instance=baseline.mirror_vdd_instance,
                    role='independent',
                    bounds=ext_bounds,
                    rotation=LANDSCAPE_ROTATION,
                    active_size=(ext_width, ext_height),
                    refresh=float(DEFAULT_NEW_REFRESH),
                    scan=PROGRESSIVE_SCAN,
                    source_key=dw.record_key(active[mirror_key].source),
                ),
            }
            for inst, key in zip(baseline.independent_instances, ind_keys):
                expected[inst] = _expected_from_saved(baseline.monitors[inst], dw.record_key(active[key].source))
            changed = tuple([*(inst for inst, _, _ in to_restore), baseline.mirror_vdd_instance])
            return LayoutPlan(
                action='extend-mirror',
                before=current,
                proposed=proposed,
                preserved_signatures=preserved_signatures,
                expected_monitors=expected,
                primary_instance=baseline.primary_instance,
                mirror_pair=None,
                changed_instances=changed,
            )
        errors.append(code)

    raise LayoutModeUnsupported(
        f'Windows rejected extending the mirrored VDD to independent 2K ({sorted(set(errors))})'
    )


def plan_restore_baseline(baseline):
    """Validate restoring the exact baseline configuration after strictly checking the live device set."""
    current, active, by_instance = _query_virtual_active()
    if set(by_instance) != set(baseline.monitors):
        raise RuntimeError(
            'Live display set does not exactly match baseline; refusing to restore'
        )
    for inst, saved in baseline.monitors.items():
        _check_monitor_identity(active[by_instance[inst]], saved)

    primary_key = by_instance[baseline.primary_instance]
    mirror_key = by_instance[baseline.mirror_vdd_instance]
    ind_keys = [by_instance[inst] for inst in baseline.independent_instances]
    _check_distinct_sources(active, {primary_key, mirror_key}, ind_keys)

    expected = {
        inst: _expected_from_saved(saved, dw.record_key(active[by_instance[inst]].source))
        for inst, saved in baseline.monitors.items()
    }
    preserved_signatures = {}
    if _live_matches_saved(current, active[primary_key], baseline.monitors[baseline.primary_instance]):
        preserved_signatures[primary_key] = dw.signature(current, active[primary_key])

    exact_keys_match = all(
        by_instance[inst] == saved.target_key
        and dw.record_key(active[by_instance[inst]].source) == saved.source_key
        for inst, saved in baseline.monitors.items()
    )

    candidates = []
    if exact_keys_match:
        candidates.append(_clone_snapshot(baseline.snapshot))

    for strategy in ('clear', 'saved_timing'):
        proposed = _clone_snapshot(current)
        candidate_paths = dw.active_paths(proposed)
        primary_clone_group = candidate_paths[primary_key].source.mode & dw.INVALID_INDEX_16
        for inst, saved in baseline.monitors.items():
            key = by_instance[inst]
            if _live_matches_saved(current, active[key], saved):
                continue
            candidate = candidate_paths[key]
            clear_group = saved.role == 'independent'
            _set_virtual_source_mode(proposed, candidate, saved.bounds, clear_clone_group=clear_group)
            if saved.role == 'mirror_vdd' and primary_clone_group != dw.INVALID_INDEX_16:
                candidate.source.mode = (candidate.source.mode & 0xffff0000) | primary_clone_group
            _apply_target_spec(
                proposed,
                candidate,
                dw.target_mode(current, active[key]).signal,
                width=saved.active_size[0],
                height=saved.active_size[1],
                rotation=saved.rotation,
                scaling=saved.scaling,
                refresh_rate=saved.refresh_rate,
                scan=saved.scan,
                saved_timing_bytes=saved.timing_bytes,
                mode_strategy=strategy,
            )
        candidates.append(proposed)

    errors = []
    tried = set()
    for proposed in candidates:
        fingerprint = _snapshot_bytes(proposed)
        if fingerprint in tried:
            continue
        tried.add(fingerprint)
        code = dw.set_configuration(proposed, VALIDATE)
        if not code:
            changed = tuple(
                inst for inst, saved in baseline.monitors.items()
                if not _live_matches_saved(current, active[by_instance[inst]], saved)
            )
            return LayoutPlan(
                action='restore',
                before=current,
                proposed=proposed,
                preserved_signatures=preserved_signatures,
                expected_monitors=expected,
                primary_instance=baseline.primary_instance,
                mirror_pair=(baseline.primary_instance, baseline.mirror_vdd_instance),
                changed_instances=changed,
            )
        errors.append(code)

    raise LayoutModeUnsupported(
        f'Windows rejected restoring the baseline display configuration ({sorted(set(errors))})'
    )


def verify_layout(plan, snapshot):
    """Strictly verify that a live CCD snapshot satisfies every invariant of plan."""
    active = dw.active_paths(snapshot)
    if not active or not all(path.flags & dw.VIRTUAL_MODE for path in active.values()):
        raise RuntimeError('Live display snapshot is not virtual-aware')
    by_instance = {}
    for key, path in active.items():
        inst = dw.monitor_instance(path)
        if inst in by_instance:
            raise RuntimeError(f'Duplicate monitor instance in verified layout: {inst}')
        by_instance[inst] = key

    if set(by_instance) != set(plan.expected_monitors):
        raise RuntimeError(
            f'Verified display set mismatch: observed {sorted(by_instance)}, expected {sorted(plan.expected_monitors)}'
        )

    for key, expected_sig in plan.preserved_signatures.items():
        if key not in active or dw.signature(snapshot, active[key]) != expected_sig:
            raise RuntimeError('Windows modified a protected primary, mirror, or existing display path')

    independent_sources = set()
    mirror_sources = set()
    if plan.mirror_pair is not None:
        p_inst, m_inst = plan.mirror_pair
        p_path = active[by_instance[p_inst]]
        m_path = active[by_instance[m_inst]]
        if dw.source_bounds(snapshot, p_path) != dw.source_bounds(snapshot, m_path):
            raise RuntimeError('Mirror pair no longer shares identical desktop bounds')
        if dw.source_bounds(snapshot, p_path)[:2] != (0, 0):
            raise RuntimeError('Primary mirror desktop moved away from (0, 0)')
        mirror_sources = {dw.record_key(p_path.source), dw.record_key(m_path.source)}
    else:
        p_path = active[by_instance[plan.primary_instance]]
        if dw.source_bounds(snapshot, p_path)[:2] != (0, 0):
            raise RuntimeError('Primary desktop moved away from (0, 0)')
        mirror_sources = {dw.record_key(p_path.source)}

    seen_independent_origins = set()
    for inst, spec in plan.expected_monitors.items():
        path = active[by_instance[inst]]
        bounds = dw.source_bounds(snapshot, path)
        timing = dw.target_mode(snapshot, path).signal
        source = dw.record_key(path.source)
        if (
            bounds != spec.bounds
            or path.target.rotation != spec.rotation
            or not matches_mode_timing(timing, spec.active_size[0], spec.active_size[1], spec.refresh, spec.scan)
            or (spec.source_key is not None and source != spec.source_key)
        ):
            raise RuntimeError(
                f'Monitor {inst} did not match expected layout: '
                f'observed bounds={bounds} rotation={path.target.rotation} '
                f'timing={timing.active.width}x{timing.active.height}@{timing.vertical.hz()}Hz scan={timing.scan}; '
                f'expected bounds={spec.bounds} rotation={spec.rotation} '
                f'timing={spec.active_size[0]}x{spec.active_size[1]}@{spec.refresh}Hz scan={spec.scan}.'
            )
        if spec.role == 'independent':
            if bounds[:2] == (0, 0) or source in mirror_sources or source in independent_sources:
                raise RuntimeError(f'Independent monitor {inst} is still cloned or shares a source')
            if bounds[:2] in seen_independent_origins:
                raise RuntimeError(f'Independent monitor {inst} overlaps another independent monitor origin')
            independent_sources.add(source)
            seen_independent_origins.add(bounds[:2])
    return snapshot


def wait_for_layout(plan):
    for attempt in range(12):
        try:
            current = dw.read_current(plan.before)
            return verify_layout(plan, current)
        except (OSError, RuntimeError):
            if attempt == 11:
                raise
            time.sleep(0.15)


def apply_layout(plan, *, persist=True):
    """Validate, apply, verify, optionally persist (with re-verification), and rollback on any failure."""
    with LAYOUT_LOCK:
        if dw.state_signature(dw.read_current(plan.before)) != dw.state_signature(plan.before):
            raise RuntimeError('Windows display configuration changed after validation')
        code = dw.set_configuration(plan.proposed, VALIDATE)
        if code:
            raise RuntimeError(f'Windows rejected the validated display layout ({code})')
        applied = False
        saving = False
        try:
            code = dw.set_configuration(plan.proposed, APPLY)
            if code:
                raise RuntimeError(f'Windows could not apply the validated display layout ({code})')
            applied = True
            confirmed = wait_for_layout(plan)
            if persist:
                saving = True
                code = dw.set_configuration(confirmed, APPLY | SAVE)
                if code:
                    raise c.WinError(code)
                confirmed = wait_for_layout(plan)
            return confirmed
        except BaseException:
            if not applied:
                try:
                    applied = dw.state_signature(dw.read_current(plan.before)) != dw.state_signature(plan.before)
                except (OSError, RuntimeError):
                    applied = True
            if applied:
                code = dw.set_configuration(plan.before, APPLY | (SAVE if saving else 0))
                if code:
                    raise RuntimeError(f'Windows could not restore the prior display configuration ({code})')
            raise


def _plan_summary(plan, *, applied, persisted):
    return {
        'action': plan.action,
        'validated': True,
        'applied': applied,
        'persisted': persisted,
        'primaryInstance': plan.primary_instance,
        'mirrorPair': list(plan.mirror_pair) if plan.mirror_pair else None,
        'addedInstance': plan.added_instance,
        'changedInstances': list(plan.changed_instances),
        'monitors': {
            inst: {
                'role': spec.role,
                'bounds': list(spec.bounds),
                'rotation': spec.rotation,
                'refresh': spec.refresh,
            }
            for inst, spec in plan.expected_monitors.items()
        },
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--save', type=Path, help='Save the current mirror + independent layout baseline JSON')
    parser.add_argument('--baseline', type=Path, help='Path to a saved baseline JSON file')
    parser.add_argument('--quality', choices=('2k', '4k'), help='Target resolution (@60Hz) for one newly added virtual display')
    parser.add_argument('--extend-mirror', action='store_true', help='Explicitly convert the unique mirrored VDD into an independent 2K@60 display')
    parser.add_argument('--restore', action='store_true', help='Restore the exact saved baseline layout after verifying the live device set')
    parser.add_argument('--apply', action='store_true', help='Apply, verify, and persist the validated CCD layout (default validates only)')
    args = parser.parse_args(argv)

    modes = sum(bool(flag) for flag in (args.save, args.quality, args.extend_mirror, args.restore))
    if modes != 1:
        parser.error('Specify exactly one of --save, --quality, --extend-mirror, or --restore')

    if args.save:
        if args.baseline or args.apply:
            parser.error('--save cannot be combined with --baseline or --apply')
        payload = save_baseline(args.save)
        print(json.dumps({
            'action': 'save',
            'path': str(args.save),
            'primaryInstance': payload['primaryInstance'],
            'mirrorVddInstance': payload['mirrorVddInstance'],
            'independentInstances': payload['independentInstances'],
            'monitorCount': len(payload['monitors']),
        }))
        return 0

    if not args.baseline:
        parser.error('--baseline is required for --quality, --extend-mirror, and --restore')

    baseline = load_baseline(args.baseline)
    if args.quality:
        plan = plan_add_screen(baseline, args.quality)
    elif args.extend_mirror:
        plan = plan_extend_mirror(baseline)
    else:
        plan = plan_restore_baseline(baseline)

    if args.apply:
        apply_layout(plan, persist=True)

    print(json.dumps(_plan_summary(plan, applied=args.apply, persisted=args.apply)))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
