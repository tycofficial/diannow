"""Read the active Windows display paths and keep the physical desktop mirrored."""
import ctypes as c
from ctypes import wintypes as w

U = w.UINT
QDC_ACTIVE, QDC_DATABASE = 2, 4
CLONE, SUPPLIED, VALIDATE, APPLY, SAVE = 2, 0x20, 0x40, 0x80, 0x200
INVALID = 0xffffffff


class Luid(c.Structure):
    _fields_ = [('low', w.DWORD), ('high', w.LONG)]


class Rate(c.Structure):
    _fields_ = [('numerator', U), ('denominator', U)]

    def hz(self):
        return round(self.numerator / self.denominator, 2) if self.denominator else 0


class Source(c.Structure):
    _fields_ = [('adapter', Luid), ('id', U), ('mode', U), ('status', U)]


class Target(c.Structure):
    _fields_ = [('adapter', Luid), ('id', U), ('mode', U), ('technology', U), ('rotation', U),
                ('scaling', U), ('refresh', Rate), ('scan', U), ('available', w.BOOL), ('status', U)]


class PathInfo(c.Structure):
    _fields_ = [('source', Source), ('target', Target), ('flags', U)]


class Size(c.Structure):
    _fields_ = [('width', U), ('height', U)]


class Signal(c.Structure):
    _fields_ = [('pixelRate', c.c_uint64), ('horizontal', Rate), ('vertical', Rate),
                ('active', Size), ('total', Size), ('standard', U), ('scan', U)]


class Mode(c.Structure):
    _fields_ = [('type', U), ('id', U), ('adapter', Luid), ('signal', Signal)]


class Header(c.Structure):
    _fields_ = [('type', U), ('size', U), ('adapter', Luid), ('id', U)]


class TargetName(c.Structure):
    _fields_ = [('header', Header), ('flags', U), ('technology', U), ('manufacturer', w.WORD),
                ('product', w.WORD), ('connector', U), ('friendly', w.WCHAR * 64), ('path', w.WCHAR * 128)]


class SourceName(c.Structure):
    _fields_ = [('header', Header), ('name', w.WCHAR * 32)]


api = c.windll.user32
api.QueryDisplayConfig.argtypes = [U, c.POINTER(U), c.POINTER(PathInfo), c.POINTER(U), c.POINTER(Mode), c.POINTER(U)]
api.SetDisplayConfig.argtypes = [U, c.POINTER(PathInfo), U, c.POINTER(Mode), U]


def paths(flags=QDC_ACTIVE):
    for _ in range(5):
        np, nm, topology = U(), U(), U()
        code = api.GetDisplayConfigBufferSizes(flags, c.byref(np), c.byref(nm))
        if code:
            raise c.WinError(code)
        path_array, modes = (PathInfo * np.value)(), (Mode * nm.value)()
        code = api.QueryDisplayConfig(flags, c.byref(np), path_array, c.byref(nm), modes,
                                      c.byref(topology) if flags == QDC_DATABASE else None)
        if code == 122:
            continue
        if code:
            raise c.WinError(code)
        return np.value, path_array, nm.value, modes, topology.value
    raise RuntimeError('Windows display paths are changing')


def name(record, target):
    value = TargetName() if target else SourceName()
    value.header = Header(2 if target else 1, c.sizeof(value), record.adapter, record.id)
    code = api.DisplayConfigGetDeviceInfo(c.byref(value))
    if code:
        raise c.WinError(code)
    return value


def describe():
    count, path_array, mode_count, modes, _ = paths()
    targets = []
    for path in path_array[:count]:
        target = path.target
        entry = name(target, True)
        is_virtual = (target.technology in (16, 17) or 'vdd' in entry.friendly.lower()
                      or 'virtual' in entry.friendly.lower() or 'display#mtt' in entry.path.lower())
        hz = target.refresh.hz()
        if target.mode < mode_count and modes[target.mode].type == 2:
            hz = modes[target.mode].signal.vertical.hz() or hz
        targets.append({'source':name(path.source, False).name, 'title':entry.friendly,
                        'virtual':is_virtual, 'refresh':hz})
    try:
        topology = paths(QDC_DATABASE)[-1]
    except OSError:
        topology = 0
    physical_sources = {target['source'] for target in targets if not target['virtual']}
    mirrored = any(target['virtual'] and target['source'] in physical_sources for target in targets)
    return {'mirrored':mirrored, 'topology':topology, 'targets':targets}


def restore(snapshot):
    count, path_array, mode_count, modes, _ = snapshot
    code = api.SetDisplayConfig(count, path_array, mode_count, modes, SUPPLIED | APPLY | SAVE)
    if code:
        raise c.WinError(code)


def ensure_clone(preferred_hz=120):
    before = paths()
    initial = describe()
    if len(initial['targets']) > 2:
        if initial['mirrored']:
            # Keep the existing clone alongside an independent app monitor.
            # The automatic Windows clone operation would replace both.
            return initial
        raise RuntimeError('请先选定要复制的两台显示器')
    if not initial['mirrored']:
        code = api.SetDisplayConfig(0, None, 0, None, CLONE | VALIDATE)
        if code:
            raise RuntimeError(f'Windows 未提供可用的复制模式（{code}）')
        code = api.SetDisplayConfig(0, None, 0, None, CLONE | APPLY)
        if code:
            raise c.WinError(code)
        current = describe()
        if not current['mirrored'] or len(current['targets']) != 2:
            restore(before)
            raise RuntimeError('Windows 无法复制原屏幕到虚拟显示器，已恢复原显示配置')
    current = describe()
    virtual = next(t for t in current['targets'] if t['virtual'])
    if preferred_hz != 120 or virtual['refresh'] >= 119:
        return current
    cloned = paths()
    count, candidate, mode_count, modes, _ = paths()
    for path in candidate[:count]:
        if name(path.target, True).friendly != virtual['title']:
            continue
        path.target.mode = INVALID
        path.target.refresh = Rate(120, 1)
        break
    if api.SetDisplayConfig(count, candidate, mode_count, modes, SUPPLIED | VALIDATE):
        return current
    if api.SetDisplayConfig(count, candidate, mode_count, modes, SUPPLIED | APPLY | SAVE):
        return current
    updated = describe()
    physical = lambda view: sorted((t['title'], round(t['refresh'])) for t in view['targets'] if not t['virtual'])
    if not updated['mirrored'] or physical(updated) != physical(current):
        restore(cloned)
        return describe()
    return updated
