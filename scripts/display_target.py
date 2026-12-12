"""Select a real desktop output and keep capture on that display."""
import ctypes as c,json,os,tempfile,threading
from contextlib import contextmanager
from ctypes import wintypes as w
from pathlib import Path

STATE=Path(os.environ['LOCALAPPDATA'])/'CodexDesktopViewer'/'desktop-service'
PREFERENCE_LOCK=threading.Lock()
class DISPLAY_DEVICE(c.Structure):
    _fields_=[('cb',w.DWORD),('DeviceName',w.WCHAR*32),('DeviceString',w.WCHAR*128),('StateFlags',w.DWORD),('DeviceID',w.WCHAR*128),('DeviceKey',w.WCHAR*128)]
class DEVMODE(c.Structure):
    _fields_=[('dmDeviceName',w.WCHAR*32),('dmSpecVersion',w.WORD),('dmDriverVersion',w.WORD),('dmSize',w.WORD),('dmDriverExtra',w.WORD),('dmFields',w.DWORD),('x',w.LONG),('y',w.LONG),('orientation',w.DWORD),('fixedOutput',w.DWORD),('color',c.c_short),('duplex',c.c_short),('yResolution',c.c_short),('ttOption',c.c_short),('collate',c.c_short),('formName',w.WCHAR*32),('logPixels',w.WORD),('bits',w.DWORD),('width',w.DWORD),('height',w.DWORD),('flags',w.DWORD),('frequency',w.DWORD),('icmMethod',w.DWORD),('icmIntent',w.DWORD),('mediaType',w.DWORD),('ditherType',w.DWORD),('reserved1',w.DWORD),('reserved2',w.DWORD),('panningWidth',w.DWORD),('panningHeight',w.DWORD)]

def displays():
    api=c.windll.user32;result=[];index=0
    while True:
        device=DISPLAY_DEVICE();device.cb=c.sizeof(device)
        if not api.EnumDisplayDevicesW(None,index,c.byref(device),0):break
        index+=1
        if device.StateFlags&8:continue
        mode=DEVMODE();mode.dmSize=c.sizeof(mode)
        if not api.EnumDisplaySettingsW(device.DeviceName,-1,c.byref(mode)) and not api.EnumDisplaySettingsW(device.DeviceName,-2,c.byref(mode)):continue
        virtual=any(word in device.DeviceString.lower() for word in ['virtual display','mttvdd'])
        result.append({'name':device.DeviceName,'title':device.DeviceString,'virtual':virtual,'primary':bool(device.StateFlags&4),'attached':bool(device.StateFlags&1),'bounds':[mode.x,mode.y,mode.width,mode.height],'refresh':mode.frequency})
    return mirror_targets(result)

def mirror_targets(items):
    from display_clone import describe
    try:
        paths = describe()['targets']
    except (OSError, RuntimeError):
        return items
    groups = {}
    for target in paths:
        groups.setdefault(target['source'], []).append(target)
    # A VDD adapter row can report itself attached even when the real desktop
    # source belongs to the physical rendering adapter. It is only an alias.
    aliases = [item for item in items if item['virtual'] and item['name'] not in groups]
    for alias in aliases:
        alias['attached'] = False
    sources = {item['name']: item for item in items if item['attached']}
    for name, targets in groups.items():
        source = sources.get(name)
        if source is None:
            continue
        physical = next((target for target in targets if not target['virtual']), None)
        remote = next((target for target in targets if target['virtual']), None)
        if physical is None:
            source.update(virtual=True, independent=True)
            continue
        source['virtual'] = False
        if remote is None:
            continue
        mirror = dict(mirrored=True, mirrorHz=remote['refresh'], sourceHz=physical['refresh'])
        source.update(mirror)
        alias = next((item for item in aliases if not item['attached'] and item['bounds'] == source['bounds']), None)
        if alias is None:
            alias = {'name':name, 'title':remote['title'], 'primary':False, 'virtual':True}
            items.append(alias)
        alias.update(mirror, attached=True, captureName=name, bounds=list(source['bounds']),
                     refresh=round(remote['refresh']))
    return items

def activate_virtual(width=2560,height=1440,refresh=120):
    # Driver setup may call this to prepare a monitor. Selecting that monitor
    # for remote capture is a separate, explicit set_preference('virtual').
    if (width,height) not in [(2560,1440),(3840,2160)] or refresh not in [60,120]:raise ValueError('Unsupported virtual display mode')
    from display_clone import ensure_clone
    ensure_clone(refresh)
    return displays()

def set_preference(mode,layout='clone'):
    if mode not in ['original','virtual']:raise ValueError('Unknown display preference')
    with PREFERENCE_LOCK:
        STATE.mkdir(parents=True,exist_ok=True);path=STATE/'display-preference.json';temporary=None
        try:
            # Concurrent viewers must not replace/delete each other's temporary
            # file. The final preference is still one complete atomic document.
            with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',dir=STATE,prefix='display-preference-',suffix='.tmp',delete=False) as output:
                temporary=Path(output.name);json.dump({'mode':mode,'layout':layout},output)
            temporary.replace(path)
        finally:
            if temporary:temporary.unlink(missing_ok=True)

def adaptive_preference():
    try:return json.loads((STATE/'display-preference.json').read_text(encoding='utf-8')).get('layout')=='adaptive'
    except (OSError,ValueError,AttributeError):return False

def get_preference():
    with PREFERENCE_LOCK:
        try:value=json.loads((STATE/'display-preference.json').read_text(encoding='utf-8'))
        except (OSError,ValueError):return 'original'
    if not isinstance(value,dict) or value.get('mode')!='virtual':return 'original'
    return 'adaptive' if value.get('layout')=='adaptive' else 'virtual'

def select_capture_display(items,preference='original'):
    active=[item for item in items if item['attached'] and item['bounds'][2]>0 and item['bounds'][3]>0]
    if preference=='adaptive':
        independent=[item for item in active if item['virtual'] and item.get('independent') and not item.get('mirrored')]
        if len(independent)!=1:raise RuntimeError('Windows 未提供唯一的独立虚拟屏幕')
        return independent[0]
    if preference=='virtual':
        virtual = [item for item in active if item['virtual']]
        if virtual:
            return next((item for item in virtual if item.get('mirrored')), virtual[0])
    # A virtual monitor can itself be marked primary by Windows. "Original"
    # means a physical desktop, so never fall back to an arbitrary primary.
    physical=[item for item in active if not item['virtual']]
    target=next((item for item in physical if item['primary']),None)
    if target:return target
    if physical:return physical[0]
    raise RuntimeError('Windows does not expose an attached physical desktop. Select virtual display explicitly to capture a virtual monitor.')

def interactive_desktop():
    """Do not open an alternate capture path on the lock or UAC desktop."""
    api = c.WinDLL('user32')
    api.OpenInputDesktop.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    api.OpenInputDesktop.restype = w.HANDLE
    api.CloseDesktop.argtypes = [w.HANDLE]
    api.GetUserObjectInformationW.argtypes = [w.HANDLE, c.c_int, c.c_void_p, w.DWORD, c.POINTER(w.DWORD)]
    desktop = api.OpenInputDesktop(0, False, 1)  # DESKTOP_READOBJECTS
    if not desktop:
        return False
    try:
        name, needed = c.create_unicode_buffer(64), w.DWORD()
        return bool(api.GetUserObjectInformationW(desktop, 2, name, c.sizeof(name), c.byref(needed))
                    and name.value.casefold() == 'default')
    finally:
        api.CloseDesktop(desktop)


class OutputMissing(RuntimeError):
    """A valid Windows monitor can temporarily have no DXGI output."""


def live_output(target):
    from dxcam.util.io import enum_dxgi_adapters,enum_dxgi_outputs
    from dxcam._libs.dxgi import DXGI_OUTPUT_DESC
    for device_index,adapter in enumerate(enum_dxgi_adapters()):
        for output_index,output in enumerate(enum_dxgi_outputs(adapter)):
            description=DXGI_OUTPUT_DESC();output.GetDesc(c.byref(description))
            if description.DeviceName==target.get('captureName',target['name']) and description.AttachedToDesktop:
                return device_index,output_index,adapter,output
    raise OutputMissing('The selected monitor is not available to DXGI capture.')

@contextmanager
def physical_pixels():
    # A system-DPI-aware process can receive virtualized monitor coordinates
    # when the physical and virtual outputs use different scale factors.
    select = c.windll.user32.SetThreadDpiAwarenessContext
    select.argtypes, select.restype = [c.c_void_p], c.c_void_p
    previous = select(c.c_void_p(-4))
    try:
        yield
    finally:
        if previous:
            select(previous)

def capture_target(preference=None):
    target=select_capture_display(displays(),preference or get_preference())
    device_index,output_index,_,_=live_output(target)
    return target,device_index,output_index

def open_capture(target):
    with physical_pixels():
        if (target.get('headless') or target.get('captureBackend') == 'wgc') and not interactive_desktop():
            raise PermissionError('The Windows user desktop is unavailable')
        if target.get('captureBackend') == 'wgc':
            from wgc_desktop import GraphicsDesktopCapture
            return GraphicsDesktopCapture(target)
        from comtypes import COMError
        from dxcam.core.dxgi_errors import com_error_hresult_u32
        try:
            return _open_capture(target)
        except COMError as error:
            # A confirmed headless VDD can lack desktop duplication support.
            # Otherwise only the DXGI process limit permits a WGC retry.
            hresult = com_error_hresult_u32(error)
            unsupported_vdd = target.get('headless') and hresult == 0x887A0004
            if not unsupported_vdd and hresult != 0x887A0022:
                raise
            from wgc_desktop import GraphicsDesktopCapture
            print(json.dumps({'desktopCaptureBackend':'wgc','dxgiHresult':f'0x{hresult:08X}'}),flush=True)
            return GraphicsDesktopCapture(target)

def _open_capture(target):
    # DXcam's public factory snapshots its output list at import time. After
    # a topology change construct the camera from the matching live handles.
    from dxcam import DXCamera
    from dxcam.core.device import Device
    from dxcam.core.output import Output
    import time
    expected = tuple(target['bounds'][2:4])
    deadline = time.monotonic()+1.5
    while True:
        _,_,adapter,output=live_output(target)
        selected = Output(output)
        if selected.resolution == expected:
            break
        if time.monotonic() >= deadline:
            raise RuntimeError(f'Windows capture dimensions {selected.resolution} do not yet match the selected monitor {expected}')
        time.sleep(.08)
    return DXCamera(output=selected,device=Device(adapter),region=None,
                    output_color='BGRA',max_buffer_len=2,processor_backend='numpy')

if __name__=='__main__':
    import sys
    if '--activate-virtual' in sys.argv:print(json.dumps(activate_virtual()))
    else:print(json.dumps(displays()))
