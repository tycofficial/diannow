"""List and open entries in the interactive user's Windows AppsFolder."""
import asyncio
import base64
import contextlib
import ctypes as c
import hashlib
import os
import re
import struct
import threading
import time
import zlib
from ctypes import wintypes as w


def icon_png(key, side=48):
    from comtypes import COMMETHOD, GUID, HRESULT, IUnknown
    class Factory(IUnknown):
        _iid_ = GUID('{bcc18b79-ba16-442f-80c4-8a59c30c463b}')
        _methods_ = [COMMETHOD([], HRESULT, 'GetImage', (['in'], w.SIZE, 'size'), (['in'], w.UINT, 'flags'),
                               (['out'], c.POINTER(c.c_void_p), 'bitmap'))]
    factory = c.POINTER(Factory)()
    create = c.windll.shell32.SHCreateItemFromParsingName
    create.argtypes = [w.LPCWSTR, c.c_void_p, c.POINTER(GUID), c.POINTER(c.POINTER(Factory))]
    create.restype = HRESULT
    source = key if os.path.isabs(key) else 'shell:AppsFolder' + chr(92) + key
    if create(source, None, c.byref(Factory._iid_), c.byref(factory)) < 0:
        return None
    bitmap = factory.GetImage(w.SIZE(side, side), 4)
    if not bitmap:return None
    gdi = c.windll.gdi32
    class Bitmap(c.Structure):
        _fields_ = [('type',w.LONG),('width',w.LONG),('height',w.LONG),('stride',w.LONG),('planes',w.WORD),
                    ('bits',w.WORD),('data',c.c_void_p)]
    info = Bitmap()
    gdi.GetObjectW.argtypes = [w.HANDLE, c.c_int, c.c_void_p]
    gdi.DeleteObject.argtypes = [w.HANDLE]
    gdi.GetDIBits.argtypes = [w.HDC,w.HBITMAP,w.UINT,w.UINT,c.c_void_p,c.c_void_p,w.UINT]
    gdi.CreateCompatibleDC.argtypes = [w.HDC]
    gdi.CreateCompatibleDC.restype = w.HDC
    gdi.DeleteDC.argtypes = [w.HDC]
    dc = gdi.CreateCompatibleDC(None)
    try:
        if not gdi.GetObjectW(bitmap, c.sizeof(info), c.byref(info)):return None
        width, height = info.width, abs(info.height)
        if not 0<width<=96 or not 0<height<=96:return None
        header = c.create_string_buffer(struct.pack('<IiiHHIIiiII',40,width,-height,1,32,0,0,0,0,0,0))
        pixels = c.create_string_buffer(width*height*4)
        if gdi.GetDIBits(dc,bitmap,0,height,pixels,header,0)!=height:return None
        raw = pixels.raw
        transparent = any(raw[3::4])
        rows = bytearray()
        for y in range(height):
            rows.append(0)
            for x in range(width):
                i = 4*(y*width+x)
                blue,green,red,alpha = raw[i:i+4]
                if not transparent:alpha=255
                if 0<alpha<255:
                    red,green,blue=(min(255,round(v*255/alpha)) for v in (red,green,blue))
                rows.extend((red,green,blue,alpha))
        def chunk(kind, data):
            return struct.pack('!I',len(data))+kind+data+struct.pack('!I',zlib.crc32(kind+data))
        png=b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('!IIBBBBB',width,height,8,6,0,0,0))
        png+=chunk(b'IDAT',zlib.compress(rows,5))+chunk(b'IEND',b'')
        if side<=32:
            try:
                import cv2
                import numpy
            except ImportError:pass
            else:
                try:
                    rgba=numpy.frombuffer(rows,dtype=numpy.uint8).reshape(height,width*4+1)[:,1:].reshape(height,width,4)
                    ok,webp=cv2.imencode('.webp',cv2.cvtColor(rgba,cv2.COLOR_RGBA2BGRA),[cv2.IMWRITE_WEBP_QUALITY,72])
                    if ok and len(webp)<len(png):png=webp.tobytes()
                except (cv2.error,ValueError,RuntimeError):pass
        return base64.b64encode(png).decode('ascii')
    finally:
        if dc:gdi.DeleteDC(dc)
        gdi.DeleteObject(bitmap)


@contextlib.contextmanager
def apartment():
    import comtypes
    comtypes.CoInitialize()
    try:yield
    finally:comtypes.CoUninitialize()


def with_folder(work):
    from comtypes.client import CreateObject
    with apartment():
        shell=CreateObject('Shell.Application',dynamic=True)
        folder=shell.NameSpace('shell:AppsFolder')
        return work(folder)


def launch_identity(item, key):
    def property_value(name):
        try:return str(item.ExtendedProperty(name) or '')
        except Exception:return ''

    app_id = property_value('System.AppUserModel.ID')
    path = property_value('System.Link.TargetParsingPath') or (key if os.path.isabs(key) else '')
    arguments = property_value('System.Link.Arguments')
    # A browser PWA or a particular profile may share an executable with
    # ordinary tabs. In that case a matching app ID is required.
    if re.search(r'(?:^|\s)--(?:app(?:-id)?|profile-directory)(?:=|\s|$)', arguments, re.I):
        path = ''
    return app_id.casefold(), os.path.normcase(os.path.normpath(path)) if os.path.isabs(path) else ''


def process_identity(pid):
    kernel = c.windll.kernel32
    kernel.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    kernel.OpenProcess.restype = w.HANDLE
    kernel.CloseHandle.argtypes = [w.HANDLE]
    kernel.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, c.POINTER(w.DWORD)]
    kernel.GetApplicationUserModelId.argtypes = [w.HANDLE, c.POINTER(w.UINT), w.LPWSTR]
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:return '', ''
    try:
        app_id, path = c.create_unicode_buffer(256), c.create_unicode_buffer(32768)
        app_len, path_len = w.UINT(len(app_id)), w.DWORD(len(path))
        named = kernel.GetApplicationUserModelId(handle, c.byref(app_len), app_id) == 0
        located = kernel.QueryFullProcessImageNameW(handle, 0, path, c.byref(path_len))
        return app_id.value.casefold() if named else '', os.path.normcase(os.path.normpath(path.value)) if located else ''
    finally:
        kernel.CloseHandle(handle)


def launched_window(target, existing, previous_foreground):
    from window_controls import classname, enumproc, identity, user, windows

    app_id, path = target
    if not (app_id or path):return None
    deadline = time.monotonic()+6
    start = time.monotonic()
    while time.monotonic() < deadline:
        foreground = user.GetAncestor(user.GetForegroundWindow(), 2)
        matches, processes = {}, {}
        def matches_process(pid):
            if pid not in processes:
                processes[pid] = process_identity(pid)
            actual_app, actual_path = processes[pid]
            return bool((app_id and actual_app == app_id) or
                        (path and actual_path == path and (not app_id or not actual_app)))

        for key, (hwnd, ident, _) in windows().items():
            matching = matches_process(ident[0])
            if not matching and app_id and classname(hwnd) == 'ApplicationFrameWindow':
                @enumproc
                def child(candidate, _):
                    nonlocal matching
                    matching = matches_process(identity(candidate)[0])
                    return not matching
                user.EnumChildWindows(hwnd, child, 0)
            if matching:
                matches[key] = hwnd
        active = next((key for key, hwnd in matches.items() if hwnd == foreground), None)
        fresh = [key for key in matches if key not in existing]
        elapsed = time.monotonic()-start
        if active is not None and (foreground != previous_foreground or elapsed >= .8):
            return active
        if len(fresh) == 1:
            return fresh[0]
        if len(matches) == 1 and elapsed >= 2:
            return next(iter(matches))
        time.sleep(.12)
    return None


def access_permitted(check):
    try:
        return check is None or check() is True
    except Exception:
        return False


def owner_control_allowed(owner):
    return (not getattr(owner, 'wifi_readonly', False)
            and access_permitted(getattr(owner, 'wifi_access_allowed', None)))


def desktop_control_allowed(desktop):
    """Thread-safe check, including work already queued by a previous lid epoch."""
    owner = getattr(desktop, 'owner', None)
    return not (
        getattr(desktop, 'closed', False)
        or getattr(desktop, 'input_retired', False)
        or getattr(desktop, '_wifi_revoked', False)
        or getattr(desktop, 'lid_view_only', False)
    ) and owner_control_allowed(owner)


class DesktopApps:
    verbs={'appsList','appIcon','appIcons','appOpen'}
    def __init__(self, access_allowed=None):
        self.access_allowed=access_allowed
        self.catalog={}
        self.icons={}
        self.expires=0
        self.lock=threading.Lock()
        self.pending=set()
        self.launches={}

    def refresh(self):
        def collect(folder):
            result={}
            items=folder.Items()
            for i in range(items.Count):
                item=items.Item(i)
                if item.IsFolder:continue
                key,title=str(item.Path or ''),str(item.Name or '').strip()
                if not key or not title or '://' in key or title.lower().startswith(('uninstall','卸载')):continue
                handle=hashlib.sha256(key.encode('utf8')).hexdigest()[:24]
                result[handle]=(key,title[:110])
            return dict(sorted(result.items(),key=lambda row:row[1][1].casefold()))
        with self.lock:
            if time.monotonic()>=self.expires:
                self.catalog=with_folder(collect)
                self.expires=time.monotonic()+90
                self.icons={k:v for k,v in self.icons.items() if k[0] in self.catalog}
            return self.catalog

    def run(self,event):
        if not access_permitted(self.access_allowed):raise ValueError('远控权限已变化')
        catalog=self.refresh()
        verb=event['type']
        if verb=='appsList':
            offset=event.get('offset',0)
            if type(offset) is not int or not 0<=offset<=len(catalog):raise ValueError()
            rows=list(catalog.items())[offset:offset+36]
            return {'items':[{'key':k,'name':v[1]} for k,v in rows],'total':len(catalog)}
        if verb=='appIcons':
            keys=event.get('keys')
            if not isinstance(keys,list) or not 1<=len(keys)<=4:raise ValueError()
            icons={}
            for handle in keys:
                if not isinstance(handle,str) or handle not in catalog:raise ValueError()
                value=self.run({'type':'appIcon','key':handle})['icon']
                if icons and sum(len(v or '') for v in icons.values())+len(value or '')>11500:break
                icons[handle]=value
            return {'icons':icons}
        handle=event.get('key')
        if not isinstance(handle,str) or handle not in catalog:raise ValueError()
        key,title=catalog[handle]
        if verb=='appIcon':
            size=28 if event.get('small') is True else 48
            cache=(handle,size)
            if cache not in self.icons:
                with apartment():
                    try:self.icons[cache]=icon_png(key,size)
                    except (OSError,ValueError):self.icons[cache]=None
            return {'icon':self.icons[cache]}
        track_window = event.get('trackWindow') is True
        if track_window:
            from window_controls import user, windows
            existing = windows().keys()
            foreground = user.GetAncestor(user.GetForegroundWindow(), 2)
        def launch(folder):
            try:item=folder.ParseName(key)
            except OSError:item=None
            if item is None or str(item.Path)!=key:
                items=folder.Items()
                item=next((entry for i in range(items.Count) if str((entry:=items.Item(i)).Path)==key),None)
            if item is None or item.IsFolder:raise ValueError()
            target = launch_identity(item, key) if track_window else None
            # The shell lookup above may block long enough to outlive this session.
            if not access_permitted(self.access_allowed):raise ValueError('远控权限已变化')
            item.InvokeVerb()
            return target
        target = with_folder(launch)
        result = {'opened':title}
        if target:
            window = launched_window(target, existing, foreground)
            if window:result['windowKey'] = window
        return result

    def dispatch(self,event,owner,reply):
        verb,request=event.get('type'),event.get('id')
        if not isinstance(verb,str) or verb not in self.verbs:return False
        if not isinstance(request,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}',request):return True
        if not access_permitted(self.access_allowed):return True
        identity=(owner,request)
        def deliver(body):
            if not access_permitted(self.access_allowed):return
            try:reply({'type':'appsReply','id':request,**body})
            except (OSError,RuntimeError):pass
        if identity in self.pending:return True
        now=time.monotonic()
        self.launches={k:v for k,v in self.launches.items() if now-v[0]<45}
        if verb=='appOpen' and identity in self.launches:
            deliver(self.launches[identity][1]);return True
        if len(self.pending)>=8:
            deliver({'error':'电脑正在读取应用，请重试'});return True
        self.pending.add(identity)
        async def work():
            try:body=await asyncio.to_thread(self.run,event)
            except Exception:body={'error':'Windows 无法打开此应用' if verb=='appOpen' else 'Windows 无法读取此应用'}
            finally:self.pending.discard(identity)
            if not access_permitted(self.access_allowed):return
            if verb=='appOpen':self.launches[identity]=(time.monotonic(),body)
            deliver(body)
        asyncio.create_task(work())
        return True
