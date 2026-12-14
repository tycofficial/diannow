"""Add or rotate one independent VDD workspace while preserving a CCD mirror."""

import argparse
import ctypes as c
from ctypes import wintypes as w
from dataclasses import dataclass
import json
from pathlib import Path
import threading
import time

from display_clone import APPLY, INVALID, SAVE, SUPPLIED, VALIDATE, Mode, PathInfo, Rate, api, name, paths


ALL_PATHS = 1
PATH_ACTIVE = 1
VIRTUAL_MODE = 8
VIRTUAL_QUERY = 0x10
VIRTUAL_SUPPLIED = 0x8000
INVALID_INDEX_16 = 0xffff
SOURCE_MODE = 1
TARGET_MODE = 2
PIXEL_FORMAT_32BPP = 4
LANDSCAPE = (3840, 2160, 1)
PORTRAIT = (2160, 3840, 2)
EXTENDED_LAYOUT_FILE = 'extended-layout.json'
WORKSPACE_LOCK = threading.Lock()


class SourceMode(c.Structure):
    _fields_ = [('width', w.UINT), ('height', w.UINT), ('pixel_format', w.UINT), ('position', w.POINT)]


@dataclass(frozen=True)
class WorkspacePlan:
    before: tuple
    proposed: tuple
    mirror: dict
    source_key: tuple
    target_key: tuple
    bounds: tuple
    rotation: int
    refresh: int
    gdi_mode: tuple | None = None


class WorkspaceModeUnsupported(RuntimeError):
    pass


def record_key(record):
    return (record.adapter.high, record.adapter.low, record.id)


def snapshot_from(records, modes):
    return len(records), (PathInfo * len(records))(*records), len(modes), (Mode * len(modes))(*modes), 0


def load_snapshot(path):
    value = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if (value.get('schema'), value.get('pathSize'), value.get('modeSize')) != (
            1, c.sizeof(PathInfo), c.sizeof(Mode)):
        raise ValueError('Unrecognized saved display configuration')
    records = [PathInfo.from_buffer_copy(bytes.fromhex(data)) for data in value['paths']]
    modes = [Mode.from_buffer_copy(bytes.fromhex(data)) for data in value['modes']]
    return snapshot_from(records, modes)


def active_paths(snapshot):
    count, records, _, _, _ = snapshot
    result = {record_key(path.target): path for path in records[:count]}
    if len(result) != count or any(not path.flags & PATH_ACTIVE
                                   or not path.target.available for path in result.values()):
        raise RuntimeError('Active Windows display paths changed or use an unsupported CCD layout')
    return result


def mode_entry(snapshot, record, mode_type, virtual=False):
    index = record.mode >> 16 if virtual else record.mode
    if index >= snapshot[2]:
        raise RuntimeError('An active display has no supplied timing or source mode')
    mode = snapshot[3][index]
    if mode.type != mode_type or record_key(record) != record_key(mode):
        raise RuntimeError('An active display points to a different CCD mode')
    return mode


def source_mode(snapshot, path):
    mode = mode_entry(snapshot, path.source, SOURCE_MODE, path.flags & VIRTUAL_MODE)
    return SourceMode.from_buffer_copy(mode.signal)


def target_mode(snapshot, path):
    return mode_entry(snapshot, path.target, TARGET_MODE, path.flags & VIRTUAL_MODE)


def source_bounds(snapshot, path):
    mode = source_mode(snapshot, path)
    return mode.position.x, mode.position.y, mode.width, mode.height


def signature(snapshot, path):
    target = path.target
    timing = target_mode(snapshot, path).signal
    return (
        record_key(path.source), bytes(source_mode(snapshot, path)), target.technology,
        target.rotation, target.scaling, target.refresh.hz(), target.scan,
        timing.pixelRate, timing.horizontal.hz(), timing.vertical.hz(),
        timing.active.width, timing.active.height, timing.total.width, timing.total.height,
        timing.standard, timing.scan,
    )


def state_signature(snapshot):
    return {key: signature(snapshot, path) for key, path in active_paths(snapshot).items()}


def target_model(target):
    info = name(target, True)
    fields = info.path.casefold().split('#')
    model = fields[1] if len(fields) >= 3 else ''
    virtual = (target.technology in (16, 17) or model.startswith('mtt')
               or any(label in info.friendly.casefold() for label in ('vdd', 'virtual')))
    return virtual, model, info.manufacturer, info.product, info.friendly.casefold()


def mirror_paths(snapshot):
    groups = {}
    for path in active_paths(snapshot).values():
        groups.setdefault(record_key(path.source), []).append(path)
    pair = next((group for group in groups.values() if len(group) == 2), None)
    if pair is None or len(groups) > 2:
        raise RuntimeError('Expected exactly one cloned physical desktop and VDD pair')
    models = [target_model(path.target) for path in pair]
    if sum(model[0] for model in models) != 1 or source_bounds(snapshot, pair[0])[:2] != (0, 0):
        raise RuntimeError('The original mirrored physical primary output was not found')
    return pair, next(model for model in models if model[0])


def workspace_paths(available, current, mirror, old_model, selected):
    mirror_keys = {record_key(path.target) for path in mirror}
    mirror_sources = {record_key(path.source) for path in mirror}
    candidates = {}
    current_extras = active_paths(current).keys() - mirror_keys
    if len(current_extras) > 1:
        raise RuntimeError('An unrelated display is already active')
    for path in available[1][:available[0]]:
        target = record_key(path.target)
        if (target in mirror_keys or selected is not None and target != selected or
                record_key(path.source) in mirror_sources or
                not path.target.available or path.flags & VIRTUAL_MODE):
            continue
        try:
            model = target_model(path.target)
        except OSError:
            continue
        # Match the existing signed VDD's monitor model. A different virtual
        # connector, remote session device, or unrelated display stays untouched.
        if model[0] and model[1:] == old_model[1:]:
            candidates.setdefault(target, []).append(path)
    if len(candidates) != 1:
        count = len(candidates)
        raise RuntimeError(f'Expected exactly one available additional matching VDD target, found {count}')
    target, alternatives = next(iter(candidates.items()))
    if current_extras and current_extras != {target}:
        raise RuntimeError('The selected VDD does not match the independent active target')
    existing = active_paths(current).get(target)
    if existing is not None:
        # Rotate or resize the existing workspace without assigning it a new source.
        alternatives = [existing]
    return target, alternatives, existing


def mirror_copy(snapshot, mirror):
    records, modes, mapped = [], [], {}
    for path in mirror:
        clone = PathInfo.from_buffer_copy(path)
        for record, mode_type in ((clone.source, SOURCE_MODE), (clone.target, TARGET_MODE)):
            mode = mode_entry(snapshot, record, mode_type)
            index = record.mode
            if index not in mapped:
                mapped[index] = len(modes)
                modes.append(Mode.from_buffer_copy(mode))
            record.mode = mapped[index]
        records.append(clone)
    return records, modes


def workspace_configuration(mirror_snapshot, mirror, candidate, bounds, rotation, refresh,
                            existing_snapshot=None):
    records, modes = mirror_copy(mirror_snapshot, mirror)
    path = PathInfo.from_buffer_copy(candidate)
    path.flags |= PATH_ACTIVE
    path.source.mode = len(modes)
    x, y, width, height = bounds
    mode = Mode(type=SOURCE_MODE, id=path.source.id, adapter=path.source.adapter)
    source = SourceMode(width, height, PIXEL_FORMAT_32BPP, w.POINT(x, y))
    c.memmove(c.byref(mode.signal), c.byref(source), c.sizeof(source))
    modes.append(mode)
    old_target = (mode_entry(existing_snapshot, path.target, TARGET_MODE)
                  if existing_snapshot is not None else None)
    path.target.mode = INVALID
    path.target.rotation = rotation
    path.target.scaling = 1
    path.target.refresh = Rate(refresh, 1)
    path.target.scan = 1
    if old_target is not None and matches_timing(old_target.signal, refresh):
        path.target.mode = len(modes)
        modes.append(Mode.from_buffer_copy(old_target))
    return snapshot_from([*records, path], modes)


def matches_timing(timing, refresh):
    return (sorted((timing.active.width, timing.active.height)) == [2160, 3840]
            and abs(timing.vertical.hz() - refresh) < .2 and timing.scan == 1)


def uses_virtual_modes(snapshot):
    return any(path.flags & VIRTUAL_MODE for path in snapshot[1][:snapshot[0]])


def read_current(snapshot):
    return paths(2 | VIRTUAL_QUERY) if uses_virtual_modes(snapshot) else paths()


def set_configuration(snapshot, flags):
    count, records, mode_count, modes, _ = snapshot
    aware = VIRTUAL_SUPPLIED if uses_virtual_modes(snapshot) else 0
    return api.SetDisplayConfig(count, records, mode_count, modes, SUPPLIED | aware | flags)


def monitor_identity(path):
    return name(path.target, True).path.casefold()


def virtual_mirror(current, baseline):
    entries = list(active_paths(current).values())
    if baseline is None:
        mirror = [path for path in entries if source_bounds(current, path)[:2] == (0, 0)]
        virtual = [path for path in mirror if target_model(path.target)[0]]
        if len(mirror) != 2 or len(virtual) != 1:
            raise RuntimeError('The original physical/VDD pair and independent workspace were not found')
        return mirror, virtual[0], None

    old_mirror, _ = mirror_paths(baseline)
    if len(active_paths(baseline)) != 2:
        raise RuntimeError('The saved baseline must contain only the original mirror')
    device_paths = {monitor_identity(path): path for path in entries}
    if len(device_paths) != len(entries) or '' in device_paths:
        raise RuntimeError('Windows did not provide distinct monitor device paths')
    mirror = []
    original_vdd = None
    saved_vdd = None
    for old in old_mirror:
        active = device_paths.get(monitor_identity(old))
        if active is None or source_bounds(current, active) != source_bounds(baseline, old):
            raise RuntimeError('The active mirror geometry no longer matches the saved configuration')
        previous, live = signature(baseline, old), signature(current, active)
        if target_model(old.target)[0]:
            # Windows can lower the original VDD's rate during provisioning.
            # Its source geometry, scaler and rotation must still match.
            if previous[1:5] != live[1:5]:
                raise RuntimeError('The original VDD path was changed during provisioning')
            original_vdd, saved_vdd = active, old
        elif previous[1:] != live[1:]:
            raise RuntimeError('The physical desktop timing changed during provisioning')
        mirror.append(active)
    return mirror, original_vdd, saved_vdd


def plan_virtual_workspace(portrait, baseline=None, target=None):
    current = paths(2 | VIRTUAL_QUERY)
    active = active_paths(current)
    if len(active) != 3 or not all(path.flags & VIRTUAL_MODE for path in active.values()):
        raise RuntimeError('Windows did not expose three distinct virtual-aware paths')
    mirror, original_vdd, saved_vdd = virtual_mirror(current, baseline)
    return _plan_virtual_workspace(current, portrait, mirror, original_vdd, target,
                                   saved_vdd=saved_vdd, baseline=baseline)


def monitor_instance(path):
    # Convert the DisplayConfig monitor interface path to its PnP instance ID.
    device = monitor_identity(path).removeprefix('\\\\?\\').split('#')
    if len(device) < 3 or device[0] != 'display' or not all(device[:3]):
        raise RuntimeError('Windows did not expose the monitor instance ID')
    return '\\'.join(device[:3])


def plan_restore_workspace(workspace_monitor, portrait=False):
    """Restore the identified workspace after Windows reclones all three monitors."""
    if not isinstance(workspace_monitor, str) or not workspace_monitor.casefold().startswith('display\\'):
        raise ValueError('Specify the workspace monitor PnP instance ID')
    legacy = paths()
    cloned = active_paths(legacy)
    if len(cloned) != 3 or len({record_key(path.source) for path in cloned.values()}) != 1:
        raise RuntimeError('Expected exactly three targets on the live cloned desktop')
    clone_modes = {source_bounds(legacy, path) for path in cloned.values()}
    if len(clone_modes) != 1 or next(iter(clone_modes))[:2] != (0, 0):
        raise RuntimeError('The original cloned desktop is not the primary output')

    current = paths(2 | VIRTUAL_QUERY)
    active = active_paths(current)
    if len(active) != 3 or not all(path.flags & VIRTUAL_MODE for path in active.values()):
        raise RuntimeError('Windows did not expose three distinct virtual-aware paths')
    by_instance = {monitor_instance(path): key for key, path in active.items()}
    if len(by_instance) != 3 or by_instance.keys() != {monitor_instance(path) for path in cloned.values()}:
        raise RuntimeError('The connected monitors changed during workspace validation')
    target = by_instance.get(workspace_monitor.casefold())
    if target is None or not target_model(active[target].target)[0]:
        raise RuntimeError('The selected workspace is not a live virtual monitor')
    mirror = [path for key, path in active.items() if key != target]
    virtual = [path for path in mirror if target_model(path.target)[0]]
    if len(virtual) != 1 or any(source_bounds(current, path) not in clone_modes for path in active.values()):
        raise RuntimeError('The remaining physical and virtual monitors do not match the live clone')
    return _plan_virtual_workspace(current, portrait, mirror, virtual[0], target)


def restore_configured_workspace(state):
    """Recover the configured workspace after Windows sign-in or sleep resume."""
    with WORKSPACE_LOCK:
        return _restore_configured_workspace(state)


def _configured_instance(state):
    marker = Path(state) / 'workspace-monitor-id.txt'
    try:
        with marker.open('rb') as file:
            value = file.read(513)
    except FileNotFoundError:
        return None
    if len(value) > 512:
        raise ValueError('Workspace monitor ID is too long')
    instance = value.decode('ascii').strip().casefold()
    parts = instance.split('\\')
    if len(parts) != 3 or parts[0] != 'display' or not all(parts):
        raise ValueError('Workspace monitor ID is invalid')
    return instance


def _validate_ready_workspace(snapshot, active, workspace):
    source = record_key(workspace.source)
    if sum(record_key(path.source) == source for path in active.values()) != 1:
        raise RuntimeError('The configured workspace is not alongside the original mirror')
    groups = {}
    for path in active.values():
        groups.setdefault(record_key(path.source), []).append(path)
    pairs = [group for group in groups.values() if len(group) == 2]
    if len(pairs) != 1 or any(len(group) > 2 for group in groups.values()):
        raise RuntimeError('The configured workspace is not alongside the original mirror')
    mirror = pairs[0]
    mirror_models = [target_model(path.target) for path in mirror]
    if (sum(model[0] for model in mirror_models) != 1
            or len({source_bounds(snapshot, path) for path in mirror}) != 1
            or source_bounds(snapshot, mirror[0])[:2] != (0, 0)):
        raise RuntimeError('The original mirrored physical primary output was not found')
    mirror_keys = {record_key(path.target) for path in mirror}
    mirror_sources = {record_key(path.source) for path in mirror}
    workspace_key = record_key(workspace.target)
    if workspace_key in mirror_keys or source in mirror_sources or not target_model(workspace.target)[0]:
        raise RuntimeError('The configured workspace is not alongside the original mirror')
    extras = [path for key, path in active.items() if key not in mirror_keys and key != workspace_key]
    if any(not target_model(extra.target)[0] or source_bounds(snapshot, extra)[:2] == (0, 0) for extra in extras):
        raise RuntimeError('The configured workspace is not alongside the original mirror')
    bounds = source_bounds(snapshot, workspace)
    timing = target_mode(snapshot, workspace).signal
    if sorted(bounds[2:]) != [2160, 3840] or not any(matches_timing(timing, rate) for rate in (60, 120)):
        raise RuntimeError('The configured workspace does not have a verified native 4K mode')
    return bounds, timing.vertical.hz()


def _restore_cloned_extended_layout(state, instance, legacy_snapshot, legacy_active):
    import extended_layout

    baseline = extended_layout.load_baseline(Path(state) / EXTENDED_LAYOUT_FILE)
    if len(legacy_active) < 4 or len(baseline.monitors) != len(legacy_active):
        raise RuntimeError('Live display count does not match the saved extended-layout baseline')
    if instance not in baseline.independent_instances:
        raise RuntimeError('The configured workspace monitor is not an independent display in the saved baseline')

    if len({record_key(path.source) for path in legacy_active.values()}) != 1:
        raise RuntimeError('Expected all live displays to be in the primary clone group before baseline restore')
    clone_modes = {source_bounds(legacy_snapshot, path) for path in legacy_active.values()}
    if len(clone_modes) != 1 or next(iter(clone_modes))[:2] != (0, 0):
        raise RuntimeError('The live cloned desktop is not at the primary origin')
    legacy_instances = {monitor_instance(path) for path in legacy_active.values()}
    if len(legacy_instances) != len(legacy_active) or legacy_instances != set(baseline.monitors):
        raise RuntimeError('Live display identities do not strictly match the saved extended-layout baseline')

    current = paths(2 | VIRTUAL_QUERY)
    virtual_active = active_paths(current)
    if (len(virtual_active) != len(legacy_active)
            or not all(path.flags & VIRTUAL_MODE for path in virtual_active.values())):
        raise RuntimeError('Windows did not expose matching virtual-aware paths for baseline restore')
    by_instance = {}
    for key, path in virtual_active.items():
        inst = monitor_instance(path)
        if inst in by_instance:
            raise RuntimeError(f'Duplicate monitor instance ID reported by Windows: {inst}')
        by_instance[inst] = key
    if set(by_instance) != set(baseline.monitors):
        raise RuntimeError('Virtual-aware display identities do not strictly match the saved baseline')

    primary_path = virtual_active[by_instance[baseline.primary_instance]]
    mirror_path = virtual_active[by_instance[baseline.mirror_vdd_instance]]
    saved_primary = baseline.monitors[baseline.primary_instance]
    saved_mirror = baseline.monitors[baseline.mirror_vdd_instance]
    if target_model(primary_path.target) != saved_primary.model or target_model(mirror_path.target) != saved_mirror.model:
        raise RuntimeError('Primary or mirror display model no longer matches the saved baseline')
    primary_bounds = saved_primary.bounds
    if next(iter(clone_modes)) != primary_bounds:
        raise RuntimeError('Live cloned desktop bounds do not match the saved primary display')
    if (source_bounds(current, primary_path) != primary_bounds
            or primary_path.target.rotation != saved_primary.rotation
            or primary_path.target.scaling != saved_primary.scaling
            or not extended_layout.matches_mode_timing(
                target_mode(current, primary_path).signal,
                saved_primary.active_size[0],
                saved_primary.active_size[1],
                saved_primary.refresh,
                saved_primary.scan,
            )):
        raise RuntimeError('Live physical primary display no longer matches the saved baseline')
    if (source_bounds(current, mirror_path) != saved_mirror.bounds
            or mirror_path.target.rotation != saved_mirror.rotation
            or mirror_path.target.scaling != saved_mirror.scaling):
        raise RuntimeError('Live mirror VDD no longer matches the saved baseline')

    for ind_inst in baseline.independent_instances:
        saved = baseline.monitors[ind_inst]
        path = virtual_active[by_instance[ind_inst]]
        if not saved.virtual or not target_model(path.target)[0] or target_model(path.target) != saved.model:
            raise RuntimeError(f'Independent baseline monitor {ind_inst} no longer matches the saved virtual display')
        if source_bounds(current, path) != primary_bounds:
            raise RuntimeError(f'Independent baseline monitor {ind_inst} is not erroneously cloned')

    plan = extended_layout.plan_restore_baseline(baseline)
    extended_layout.apply_layout(plan, persist=False)

    restored_snapshot = paths()
    restored_active = active_paths(restored_snapshot)
    restored_selected = [path for path in restored_active.values() if monitor_instance(path) == instance]
    if len(restored_selected) != 1:
        raise RuntimeError('The configured workspace monitor is not ready after baseline restore')
    bounds, refresh = _validate_ready_workspace(restored_snapshot, restored_active, restored_selected[0])
    return {'state': 'restored', 'bounds': bounds, 'refresh': refresh}


def _restore_configured_workspace(state):
    instance = _configured_instance(state)
    if instance is None:
        return {'state': 'not-configured'}
    snapshot = paths()
    active = active_paths(snapshot)
    selected = [path for path in active.values() if monitor_instance(path) == instance]
    if len(selected) == 0 and len(active) == 2:
        available = paths(ALL_PATHS)
        target = next((record_key(path.target) for path in available[1][:available[0]]
                       if path.target.available and monitor_instance(path) == instance), None)
        if target is None:
            raise RuntimeError('The configured workspace monitor is not ready')
        plan = plan_workspace(False, target=target)
        apply_workspace(plan)
        return {'state': 'restored', 'bounds': plan.bounds, 'refresh': plan.refresh}
    if len(selected) != 1:
        raise RuntimeError('The configured workspace monitor is not ready')
    workspace = selected[0]
    source = record_key(workspace.source)
    if sum(record_key(path.source) == source for path in active.values()) == 1:
        bounds, refresh = _validate_ready_workspace(snapshot, active, workspace)
        return {'state': 'ready', 'bounds': bounds, 'refresh': refresh}

    if len(active) >= 4 and (Path(state) / EXTENDED_LAYOUT_FILE).is_file():
        return _restore_cloned_extended_layout(state, instance, snapshot, active)

    plan = plan_restore_workspace(instance)
    apply_workspace(plan)
    return {'state': 'restored', 'bounds': plan.bounds, 'refresh': plan.refresh}


def _plan_virtual_workspace(current, portrait, mirror, original_vdd, target, *, saved_vdd=None, baseline=None):
    active = active_paths(current)
    mirror_keys = {record_key(path.target) for path in mirror}
    workspace_key, = active.keys() - mirror_keys
    workspace = active[workspace_key]
    if (target is not None and target != workspace_key or
            record_key(workspace.source) in {record_key(path.source) for path in mirror}):
        raise RuntimeError('Windows did not expose the selected VDD on its own CCD source')
    model = target_model(workspace.target)
    if not model[0] or model[1:] != target_model(original_vdd.target)[1:]:
        raise RuntimeError('The additional target does not match the installed VDD model')
    width, height, rotation = PORTRAIT if portrait else LANDSCAPE
    x, y, desktop_width, _ = source_bounds(current, mirror[0])
    bounds = (x + desktop_width, y, width, height)
    existing_timing = target_mode(current, workspace).signal
    refreshes = sorted((60, 120), key=lambda rate: abs(existing_timing.vertical.hz() - rate))
    saved_timing = target_mode(baseline, saved_vdd).signal if saved_vdd is not None else None
    old_key = record_key(original_vdd.target)
    errors = []
    originals = (True, False) if saved_timing is not None else (False,)
    for restore_original in originals:
        for refresh in refreshes:
            proposed = snapshot_from([PathInfo.from_buffer_copy(path) for path in active.values()],
                                     [Mode.from_buffer_copy(mode) for mode in current[3][:current[2]]])
            candidate_paths = active_paths(proposed)
            if restore_original:
                restore = candidate_paths[old_key]
                restore.target.refresh = saved_vdd.target.refresh
                restore.target.scan = saved_vdd.target.scan
                target_mode(proposed, restore).signal = saved_timing
            candidate = candidate_paths[workspace_key]
            mode = mode_entry(proposed, candidate.source, SOURCE_MODE, virtual=True)
            source = SourceMode(width, height, PIXEL_FORMAT_32BPP, w.POINT(*bounds[:2]))
            c.memmove(c.byref(mode.signal), c.byref(source), c.sizeof(source))
            candidate.target.rotation = rotation
            candidate.target.refresh = Rate(refresh, 1)
            candidate.target.scan = 1
            if matches_timing(existing_timing, refresh):
                candidate.target.mode |= INVALID_INDEX_16
            else:
                candidate.target.mode = INVALID
            code = set_configuration(proposed, VALIDATE)
            if not code:
                expected = {key: signature(proposed, candidate_paths[key]) for key in mirror_keys}
                return WorkspacePlan(current, proposed, expected, record_key(candidate.source),
                                     workspace_key, bounds, rotation, refresh)
            errors.append(code)
    raise WorkspaceModeUnsupported(f'Windows rejected the exact 4K workspace configuration ({sorted(set(errors))})')


def plan_workspace(portrait=False, *, baseline=None, target=None):
    current = paths()
    active = active_paths(current)
    if baseline is not None and len(active) == 3 and len({record_key(path.source) for path in active.values()}) == 1:
        return plan_virtual_workspace(portrait, baseline=baseline, target=target)
    original = current if baseline is None else baseline
    mirror, old_model = mirror_paths(original)
    expected = {record_key(path.target): signature(original, path) for path in mirror}
    live = state_signature(current)
    if any(live.get(key) != value for key, value in expected.items()):
        raise RuntimeError('The active mirror no longer matches the saved display configuration')
    if baseline is not None and len(active_paths(baseline)) != 2:
        raise RuntimeError('The saved baseline must contain only the original mirror')
    target, alternatives, existing = workspace_paths(paths(ALL_PATHS), current, mirror, old_model, target)
    x, y, width, _ = source_bounds(original, mirror[0])
    work_width, work_height, rotation = PORTRAIT if portrait else LANDSCAPE
    bounds = (x + width, y, work_width, work_height)
    refreshes = (60, 120)
    if existing is not None:
        timing = mode_entry(current, existing.target, TARGET_MODE).signal
        refreshes = tuple(sorted(refreshes, key=lambda rate: abs(timing.vertical.hz() - rate)))
    errors = []
    for refresh in refreshes:
        for candidate in alternatives:
            proposed = workspace_configuration(original, mirror, candidate, bounds, rotation,
                                               refresh, current if existing is not None else None)
            code = set_configuration(proposed, VALIDATE)
            if not code:
                return WorkspacePlan(current, proposed, expected, record_key(candidate.source),
                                     target, bounds, rotation, refresh)
            errors.append(code)
    raise WorkspaceModeUnsupported(f'Windows rejected the exact 4K workspace configuration ({sorted(set(errors))})')


def plan_workspace_mode(portrait, *, target=None, required_refresh=None):
    """Test one named GDI output when CCD cannot express its rotation."""
    from display_adaptive import supported_modes
    from display_target import DEVMODE

    current = paths(2 | VIRTUAL_QUERY)
    active = active_paths(current)
    if len(active) != 3:
        raise RuntimeError('An independent native 4K workspace must already be active')
    mirror, original_vdd, _ = virtual_mirror(current, None)
    protected = {record_key(path.target): signature(current, path) for path in mirror}
    key, = active.keys() - protected.keys()
    workspace = active[key]
    model = target_model(workspace.target)
    if ((target is not None and target != key) or not model[0] or
            model[1:] != target_model(original_vdd.target)[1:] or
            record_key(workspace.source) in {record_key(path.source) for path in mirror}):
        raise RuntimeError('Windows did not expose the selected independent VDD')
    x, y, old_width, old_height = source_bounds(current, workspace)
    timing = target_mode(current, workspace).signal
    rate = next((candidate for candidate in (60, 120) if matches_timing(timing, candidate)), None)
    if sorted((old_width, old_height)) != [2160, 3840] or rate is None:
        raise RuntimeError('The selected independent output is not yet operating at native 4K')
    device = name(workspace.source, False).name
    mode = DEVMODE()
    mode.dmSize = c.sizeof(mode)
    if (not device or not api.EnumDisplaySettingsW(device, -1, c.byref(mode)) or
            (mode.x, mode.y, mode.width, mode.height) != (x, y, old_width, old_height)):
        raise RuntimeError('The selected GDI device no longer matches the independent CCD source')
    width, height, rotation = PORTRAIT if portrait else LANDSCAPE
    choices = [entry for entry in supported_modes(device)
               if (entry.width, entry.height, entry.orientation, entry.bits) == (width, height, rotation - 1, 32)
               and entry.frequency in (60, 120)
               and (required_refresh is None or entry.frequency == required_refresh)]
    for candidate in sorted(choices, key=lambda entry: entry.frequency != rate):
        candidate.x, candidate.y = x, y
        # Position, orientation, bits per pixel, width, height and frequency.
        candidate.dmFields = 0x20 | 0x80 | 0x40000 | 0x80000 | 0x100000 | 0x400000
        if not api.ChangeDisplaySettingsExW(device, c.byref(candidate), None, 2, None):
            return WorkspacePlan(current, current, protected, record_key(workspace.source), key,
                                 (x, y, width, height), rotation, candidate.frequency, (device, candidate))
    raise WorkspaceModeUnsupported('Windows rejected the requested 4K mode on the independent VDD')


def ensure_workspace_refresh(state, *, apply=False):
    """Validate or promote the configured independent 4K60 VDD, without rotating or moving it."""
    with WORKSPACE_LOCK:
        instance = _configured_instance(state)
        if instance is None:
            return {'state': 'not-configured'}
        current = paths(2 | VIRTUAL_QUERY)
        active = active_paths(current)
        mirror, original_vdd, _ = virtual_mirror(current, None)
        mirror_keys = {record_key(path.target) for path in mirror}
        mirror_sources = {record_key(path.source) for path in mirror}
        non_mirror = {key: path for key, path in active.items() if key not in mirror_keys}
        if (not non_mirror
                or len({source_bounds(current, path) for path in mirror}) != 1
                or any(record_key(path.source) in mirror_sources or not target_model(path.target)[0]
                       for path in non_mirror.values())
                or len({record_key(path.source) for path in non_mirror.values()}) != len(non_mirror)):
            raise RuntimeError('Expected a physical mirror and one independent VDD')
        matched = [(key, path) for key, path in non_mirror.items() if monitor_instance(path) == instance]
        if len(matched) != 1:
            raise RuntimeError('The configured VDD is not the independent output')
        key, workspace = matched[0]
        if target_model(workspace.target) != target_model(original_vdd.target):
            raise RuntimeError('The configured VDD is not the independent output')
        bounds = source_bounds(current, workspace)
        rotation = workspace.target.rotation
        timing = target_mode(current, workspace).signal
        if ((*bounds[2:], rotation) not in (LANDSCAPE, PORTRAIT)
                or not any(matches_timing(timing, rate) for rate in (60, 120))):
            raise RuntimeError('The configured VDD is not running native progressive 4K at 60 or 120 Hz')
        result = {'state': 'ready', 'bounds': bounds, 'refresh': timing.vertical.hz()}
        if matches_timing(timing, 120):
            return result
        if len(active) != 3:
            return {**result, 'state': 'unsupported'}
        try:
            plan = plan_workspace_mode(rotation == PORTRAIT[2], target=key, required_refresh=120)
        except WorkspaceModeUnsupported:
            return {**result, 'state': 'unsupported'}
        if (state_signature(current) != state_signature(plan.before) or plan.bounds != bounds
                or plan.rotation != rotation or plan.refresh != 120
                or monitor_instance(active_paths(plan.before)[key]) != instance):
            raise RuntimeError('The selected VDD changed while validating the refresh rate')
        if not apply:
            return {**result, 'state': 'validated', 'targetRefresh': 120}
        confirmed = apply_workspace(plan)
        timing = target_mode(confirmed, verified_workspace(plan, confirmed)).signal
        return {**result, 'state': 'upgraded', 'refresh': timing.vertical.hz()}


def submit_workspace(plan, *, validate=False):
    if plan.gdi_mode is None:
        return set_configuration(plan.proposed, VALIDATE if validate else APPLY)
    device, mode = plan.gdi_mode
    snapshot = read_current(plan.before)
    output = active_paths(snapshot).get(plan.target_key)
    if (output is None or name(output.source, False).name != device or
            state_signature(snapshot) != state_signature(plan.before)):
        raise RuntimeError('The independent VDD was reassigned before rotation')
    return api.ChangeDisplaySettingsExW(device, c.byref(mode), None, 2 if validate else 0, None)


def verified_workspace(plan, snapshot):
    active = active_paths(snapshot)
    if active.keys() != plan.mirror.keys() | {plan.target_key}:
        raise RuntimeError('Windows did not retain both mirror outputs and one independent workspace')
    if any(signature(snapshot, active[key]) != value for key, value in plan.mirror.items()):
        raise RuntimeError('Windows changed an original mirror path or timing')
    workspace = active[plan.target_key]
    timing = target_mode(snapshot, workspace).signal
    source = record_key(workspace.source)
    bounds = source_bounds(snapshot, workspace)
    if (source != plan.source_key or bounds != plan.bounds or workspace.target.rotation != plan.rotation
            or not matches_timing(timing, plan.refresh)):
        raise RuntimeError(
            'Windows did not activate the requested independent native 4K workspace. '
            f'Observed source={source} bounds={bounds} rotation={workspace.target.rotation} '
            f'timing={timing.active.width}x{timing.active.height}@{timing.vertical.hz()}Hz scan={timing.scan}. '
            f'Expected source={plan.source_key} bounds={plan.bounds} rotation={plan.rotation} '
            f'and progressive 4K@{plan.refresh}Hz.'
        )
    return workspace


def wait_for_workspace(plan):
    for attempt in range(12):
        try:
            current = read_current(plan.before)
            verified_workspace(plan, current)
            return current
        except (OSError, RuntimeError):
            if attempt == 11:
                raise
            time.sleep(.15)


def apply_workspace(plan, *, persist=False):
    if state_signature(read_current(plan.before)) != state_signature(plan.before):
        raise RuntimeError('Windows display configuration changed after validation')
    code = submit_workspace(plan, validate=True)
    if code:
        raise RuntimeError(f'Windows rejected the validated display configuration ({code})')
    applied = False
    saving = False
    try:
        code = submit_workspace(plan)
        if code:
            raise RuntimeError(f'Windows could not apply the validated display configuration ({code})')
        applied = True
        confirmed = wait_for_workspace(plan)
        if persist:
            saving = True
            code = set_configuration(confirmed, APPLY | SAVE)
            if code:
                raise c.WinError(code)
            confirmed = wait_for_workspace(plan)
        return confirmed
    except BaseException:
        if not applied:
            try:
                applied = state_signature(read_current(plan.before)) != state_signature(plan.before)
            except (OSError, RuntimeError):
                applied = True
        if applied:
            code = set_configuration(plan.before, APPLY | (SAVE if saving else 0))
            if code:
                raise RuntimeError(f'Windows could not restore the prior supplied display state ({code})')
        raise


def rotate_workspace(screen, portrait):
    if not screen.get('independent') or sorted(screen['bounds'][2:]) != [2160, 3840]:
        raise ValueError('Only the explicit independent 4K workspace may rotate')
    current = paths()
    active = active_paths(current)
    candidates = [key for key, path in active.items()
                  if source_bounds(current, path) == tuple(screen['bounds'])
                  and name(path.source, False).name == screen['name']]
    if len(candidates) != 1:
        raise RuntimeError('Windows could not identify the selected 4K workspace')
    target = candidates[0]
    if active[target].target.rotation == (PORTRAIT if portrait else LANDSCAPE)[2]:
        return screen
    aware = paths(2 | VIRTUAL_QUERY)
    if uses_virtual_modes(aware):
        device = monitor_identity(active[target])
        matches = [key for key, path in active_paths(aware).items() if monitor_identity(path) == device]
        if len(matches) != 1:
            raise RuntimeError('Windows could not identify the virtual-aware workspace target')
        try:
            plan = plan_virtual_workspace(portrait, target=matches[0])
        except WorkspaceModeUnsupported:
            plan = plan_workspace_mode(portrait, target=matches[0])
        current = aware
    else:
        plan = plan_workspace(portrait, target=target)
    if state_signature(plan.before) != state_signature(current):
        raise RuntimeError('The selected workspace changed before rotation')
    updated = apply_workspace(plan)
    workspace = verified_workspace(plan, updated)
    hz = target_mode(updated, workspace).signal.vertical.hz()
    return {**screen, 'name': name(workspace.source, False).name, 'bounds': list(plan.bounds),
            'refresh': hz, 'sourceHz': hz}


def target_argument(text):
    try:
        pieces = tuple(int(part, 0) for part in text.split(':'))
    except ValueError as error:
        raise argparse.ArgumentTypeError('Target must be HIGH:LOW:ID') from error
    if len(pieces) != 3:
        raise argparse.ArgumentTypeError('Target must be HIGH:LOW:ID')
    return pieces


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline', type=Path)
    parser.add_argument('--target', type=target_argument)
    parser.add_argument('--orientation', choices=('landscape', 'portrait'), default='landscape')
    parser.add_argument('--rotate-active', action='store_true', help='Use the exact per-output mode on the existing independent VDD')
    parser.add_argument('--restore-workspace-monitor', help='Recover the specified monitor PnP instance from a live three-way clone')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--persist', action='store_true')
    args = parser.parse_args()
    if args.persist and not args.apply:
        parser.error('--persist requires --apply')
    portrait = args.orientation == 'portrait'
    if args.restore_workspace_monitor:
        if args.baseline or args.target or args.rotate_active:
            parser.error('--restore-workspace-monitor uses the live clone and its selected monitor only')
        plan = plan_restore_workspace(args.restore_workspace_monitor, portrait)
    elif args.rotate_active:
        plan = plan_workspace_mode(portrait, target=args.target)
    else:
        baseline = load_snapshot(args.baseline) if args.baseline else None
        plan = plan_workspace(portrait, baseline=baseline, target=args.target)
    if args.apply:
        apply_workspace(plan, persist=args.persist)
    result = dict(validated=True, applied=args.apply, persisted=args.persist, workspaceBounds=plan.bounds,
                  refresh=plan.refresh, sourceKey=plan.source_key, targetKey=plan.target_key,
                  mirrorTargets=list(plan.mirror))
    if plan.gdi_mode:
        result['workspaceDevice'] = plan.gdi_mode[0]
    print(json.dumps(result))


if __name__ == '__main__':
    main()
