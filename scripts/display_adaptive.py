"""Apply an explicitly selected, rotated VDD mode without rotating the physical panel."""
import ctypes as c
import time

from display_clone import APPLY, VALIDATE, api, describe, paths, restore
from display_target import DEVMODE, displays


def supported_modes(name):
    index = 0
    while True:
        mode = DEVMODE()
        mode.dmSize = c.sizeof(mode)
        if not api.EnumDisplaySettingsExW(name, index, c.byref(mode), 4):
            return
        index += 1
        yield mode


def physical_signature(items):
    return {d['name']: (tuple(d['bounds']), d['refresh'], d['primary'])
            for d in items if d['attached'] and not d['virtual']}


def ensure_adaptive(width, height):
    if (width, height) not in ((1920,1080),(1080,1920),(3840,2160),(2160,3840)):
        raise ValueError('未支持的虚拟屏幕大小')
    saved = paths()
    before = displays()
    physical = physical_signature(before)
    virtual = [item for item in before if item['virtual']]
    if len(virtual) != 1 or len(physical) != 1:
        raise RuntimeError('需要一个原屏和一个虚拟显示器')
    name = virtual[0]['name']
    orientation = 1 if height > width else 0
    candidates = [m for m in supported_modes(name) if
                  (m.width,m.height,m.orientation) == (width,height,orientation)
                  and m.frequency in (60,120) and m.bits == 32]
    if not candidates:
        raise RuntimeError('虚拟显示驱动未提供所选分辨率或方向')
    target = max(candidates,key=lambda m:m.frequency)
    changed = False
    try:
        if describe()['mirrored'] or not virtual[0]['attached']:
            for action in (VALIDATE, APPLY):
                code = api.SetDisplayConfig(0,None,0,None,4 | action)
                if code:
                    raise c.WinError(code)
                if action == APPLY:
                    changed = True
        current = DEVMODE()
        current.dmSize = c.sizeof(current)
        if not api.EnumDisplaySettingsW(name,-1,c.byref(current)):
            raise RuntimeError('Windows 无法读取独立虚拟屏幕')
        if (current.width,current.height,current.orientation,current.frequency) != (width,height,orientation,target.frequency):
            target.x, target.y = current.x, current.y
            # Position, orientation, bit depth, pixel dimensions and frequency.
            target.dmFields = 0x20 | 0x80 | 0x40000 | 0x80000 | 0x100000 | 0x400000
            for flag in (2,0):
                code = api.ChangeDisplaySettingsExW(name,c.byref(target),None,flag,None)
                if code != 0:
                    raise RuntimeError(f'Windows 无法启用所选虚拟屏幕模式（{code}）')
                if flag == 0:
                    changed = True
        for attempt in range(12):
            actual = displays()
            out = next((d for d in actual if d['name']==name and d['virtual'] and d['attached']),{})
            if (not out.get('mirrored') and tuple(out.get('bounds',()))[2:4]==(width,height)
                    and out.get('refresh')==target.frequency and physical_signature(actual)==physical):
                return out
            if attempt < 11:
                time.sleep(.12)
        raise RuntimeError('Windows 未确认新的虚拟屏幕，已恢复原显示设置')
    except Exception:
        if changed:
            restore(saved)
        raise
