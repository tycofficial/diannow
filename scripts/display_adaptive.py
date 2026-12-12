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


def mirror_signature(items):
    return {d['name']: (d.get('mirrorHz'), d.get('sourceHz'))
            for d in items if d.get('mirrored') and not d['virtual']}


def ensure_adaptive(width, height):
    from display_switch import FIT_SIZES
    if (width, height) not in FIT_SIZES.values():
        raise ValueError('未支持的虚拟屏幕大小')
    saved = paths()
    before = displays()
    physical = physical_signature(before)
    independent = [item for item in before if item['virtual'] and item['attached'] and not item.get('mirrored')]
    mirror = mirror_signature(before)
    virtual = independent or [item for item in before if item['virtual'] and item['attached']] or [item for item in before if item['virtual']]
    if len(virtual) != 1 or len(physical) != 1:
        raise RuntimeError('需要一个原屏和一个虚拟显示器')
    orientation = 1 if height > width else 0
    changed = False
    try:
        if not independent and (describe()['mirrored'] or not virtual[0]['attached']):
            for action in (VALIDATE, APPLY):
                code = api.SetDisplayConfig(0,None,0,None,4 | action)
                if code:
                    raise c.WinError(code)
                if action == APPLY:
                    changed = True
        # A clone has one source for two targets. Windows assigns a separate
        # source on extension; its GDI name need not match the old adapter.
        for attempt in range(15):
            active = [d for d in displays() if d['virtual'] and d['attached'] and not d.get('mirrored')]
            if len(active)==1:break
            if attempt<14:time.sleep(.1)
        else:raise RuntimeError('Windows 未提供唯一的独立虚拟屏幕')
        name=active[0]['name']
        candidates = [m for m in supported_modes(name) if
                      (m.width,m.height,m.orientation) == (width,height,orientation)
                      and m.frequency in (60,120) and m.bits == 32]
        if not candidates:raise RuntimeError('虚拟显示驱动未提供所选分辨率或方向')
        current = DEVMODE()
        current.dmSize = c.sizeof(current)
        if not api.EnumDisplaySettingsW(name,-1,c.byref(current)):
            raise RuntimeError('Windows 无法读取独立虚拟屏幕')
        if (current.x,current.y,current.width,current.height)!=tuple(active[0]['bounds']):
            raise RuntimeError('独立虚拟屏幕已发生变化，请重新选择')
        # Keep the physical desktop origin when a left/upper monitor grows.
        px,py,_,_ = next(iter(physical.values()))[0]
        for target in sorted(candidates,key=lambda m:m.frequency,reverse=True):
            if (current.width,current.height,current.orientation,current.frequency) == (width,height,orientation,target.frequency):
                break
            target.x, target.y = current.x, current.y
            if current.x+current.width<=px:target.x+=current.width-width
            if current.y+current.height<=py:target.y+=current.height-height
            # Position, orientation, bit depth, pixel dimensions and frequency.
            target.dmFields = 0x20 | 0x80 | 0x40000 | 0x80000 | 0x100000 | 0x400000
            if api.ChangeDisplaySettingsExW(name,c.byref(target),None,2,None)!=0:continue
            code=api.ChangeDisplaySettingsExW(name,c.byref(target),None,0,None)
            if code:raise RuntimeError(f'Windows 无法启用所选虚拟屏幕模式（{code}）')
            changed=True;break
        else:raise RuntimeError('Windows 未接受虚拟屏幕的 120 Hz 或 60 Hz 模式')
        for attempt in range(12):
            actual = displays()
            out = next((d for d in actual if d['name']==name and d['virtual'] and d['attached']),{})
            retained = not independent or mirror_signature(actual)==mirror
            if (retained and not out.get('mirrored') and tuple(out.get('bounds',()))[2:4]==(width,height)
                    and out.get('refresh')==target.frequency and physical_signature(actual)==physical):
                return out
            if attempt < 11:
                time.sleep(.12)
        raise RuntimeError('Windows 未确认新的虚拟屏幕，已恢复原显示设置')
    except Exception:
        if changed:
            restore(saved)
        raise
