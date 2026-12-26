"""Temporary per-window reading, 1080p or 1440p source mode for an already active secondary VDD.

The full desktop and a locked/open-lid viewer never call apply(). Do not
save the mode to Windows or restore a whole topology after a lid change.
"""
import ctypes as c
import time
from dataclasses import dataclass

import display_workspace as ccd
from display_adaptive import supported_modes
from display_target import DEVMODE, displays, physical_pixels


FIELDS = 0x20 | 0x80 | 0x40000 | 0x80000 | 0x100000 | 0x400000


def eligible(d):
    return (d.get('virtual') is True and d.get('independent') is True
            and d.get('attached') is True and d.get('primary') is False
            and d.get('name') and d.get('captureName',d['name']) == d['name']
            and not d.get('headless') and not d.get('mirrored')
            and len(d.get('bounds', ())) == 4 and tuple(d['bounds'][:2]) != (0,0))


def spec(mode):
    return (mode.x, mode.y, mode.width, mode.height, mode.orientation, mode.frequency, mode.bits)


@dataclass
class Output:
    display: dict
    identity: tuple
    mode: DEVMODE
    others: dict

    @property
    def name(self):
        return self.display['name']


def same_geometry(mode, bounds, source, rotation):
    # The VDD reports unrotated CCD source pixels for a quarter turn.
    # GDI and the live desktop must agree on both origin and visible size.
    x,y,w,h=spec(mode)[:4]
    if tuple(bounds)!=(x,y,w,h) or mode.orientation+1!=rotation:
        return False
    return tuple(source)==(x,y,w,h) or (rotation in (2,4) and tuple(source)==(x,y,h,w))


def inspect(name):
    from extended_pool import reserved_names
    if name in reserved_names():
        raise RuntimeError('VDD reserved')
    live = [d for d in displays() if d.get('name') == name and eligible(d)]
    if len(live) != 1:
        raise RuntimeError('VDD unavailable')
    display = live[0]
    snap = ccd.paths()
    paths = ccd.active_paths(snap)
    matches = [(key, p) for key,p in paths.items() if ccd.name(p.source,False).name == name]
    if len(matches) != 1:
        raise RuntimeError('VDD must not be cloned')
    key,path = matches[0]
    src = ccd.record_key(path.source)
    identity = (key,src,ccd.monitor_instance(path))
    mode = DEVMODE()
    mode.dmSize = c.sizeof(mode)
    if (not ccd.api.EnumDisplaySettingsW(name,-1,c.byref(mode))
            or not same_geometry(mode,display['bounds'],ccd.source_bounds(snap,path),path.target.rotation)):
        raise RuntimeError('Display geometry is changing')
    return Output(display,identity,mode,{k:ccd.signature(snap,p) for k,p in paths.items() if k!=key})


def submit(name, mode, *, test):
    config = DEVMODE.from_buffer_copy(mode)
    config.dmFields = FIELDS
    return ccd.api.ChangeDisplaySettingsExW(name,c.byref(config),None,2 if test else 0,None) == 0


def target_mode(portrait, mobile, quality='1440'):
    if mobile:
        if not portrait:
            raise ValueError('Reading mode requires a portrait screen')
        return 768,1366,1
    # An app can occupy the same logical workspace at several encoder limits.
    if quality in ('480','576','1080'):
        return (1080,1920,1) if portrait else (1920,1080,0)
    if quality!='1440':
        raise ValueError('Unsupported temporary quality')
    return (1440,2560,1) if portrait else (2560,1440,0)


def candidate(before, portrait, *, mobile=False, quality='1440', fps=15):
    w,h,orientation = target_mode(portrait,mobile,quality)
    old = before.mode
    # Match the requested cap where supported, then try lower refreshes.
    # Only use a higher refresh if all lower choices are unavailable.
    modes = [m for m in supported_modes(before.name)
             if (m.width,m.height,m.orientation,m.bits)==(w,h,orientation,32)
             and m.frequency in (30,60,90,120)]
    target=max(30,min(fps,120))
    for m in sorted(modes,key=lambda m:(m.frequency>target,abs(m.frequency-target))):
        m.x,m.y = old.x,old.y
        if old.x+old.width<=0:
            m.x+=old.width-w
        if old.y+old.height<=0:
            m.y+=old.height-h
        if submit(before.name,m,test=True):
            return m
    raise RuntimeError('Unsupported resolution')


def refreshed(name, identity, expected):
    for i in range(7):
        if i:time.sleep(.07)
        try:
            current=inspect(name)
        except (OSError, ValueError, RuntimeError):
            continue
        if current.identity != identity:
            raise RuntimeError('VDD reassigned')
        if spec(current.mode)==expected:
            return current
    raise RuntimeError('Mode did not settle')


class TemporaryMode:
    def __init__(self):
        self.original = self.expected = None

    def apply(self, display, portrait, allowed, *, mobile=False, quality='1440', fps=15):
        if not eligible(display) or not allowed():
            raise RuntimeError('Only an authorized private virtual output may change')
        with ccd.WORKSPACE_LOCK, physical_pixels():
            before=inspect(display['name'])
            if tuple(before.display['bounds'])!=tuple(display['bounds']):
                raise RuntimeError('Outdated workspace')
            if self.original and (self.original.identity!=before.identity or spec(before.mode)!=self.expected):
                raise RuntimeError('Workspace was changed externally')
            target = target_mode(portrait,mobile,quality)
            same=spec(before.mode)[2:5] == target
            if same and before.mode.frequency==max(30,fps):return before.display
            try:
                mode=candidate(before,portrait,mobile=mobile,quality=quality,fps=fps)
            except RuntimeError:
                if same:return before.display
                raise
            if spec(before.mode)==spec(mode):return before.display
            checked=inspect(before.name)
            if (before.identity != checked.identity or spec(before.mode) != spec(checked.mode)
                    or before.others != checked.others or not allowed()):
                raise RuntimeError('Workspace changed while validating')
            if not submit(before.name,mode,test=False):
                raise RuntimeError('Windows declined workspace')
            self.original=self.original or before
            self.expected=spec(mode)
            try:
                current=refreshed(before.name,before.identity,self.expected)
                if current.others!=before.others or not allowed():
                    raise RuntimeError('Workspace changed while applying')
                return current.display
            except Exception:
                self._restore()
                raise

    def _restore(self):
        saved=self.original
        if not saved:return True
        # Conditional cleanup may run after access revocation. Only undo our
        # own named mode, never overwrite a manual change or another display.
        try:
            current=inspect(saved.name)
            if current.identity!=saved.identity or spec(current.mode)!=self.expected:
                return False
            if not submit(saved.name,saved.mode,test=True):return False
            check=inspect(saved.name)
            if check.identity!=saved.identity or spec(check.mode)!=self.expected:return False
            if not submit(saved.name,saved.mode,test=False):return False
            refreshed(saved.name,saved.identity,spec(saved.mode))
            self.original=self.expected=None
            return True
        except (ValueError, RuntimeError, OSError):
            return False

    def restore(self):
        if not self.original:return True
        with ccd.WORKSPACE_LOCK,physical_pixels():
            return self._restore()
