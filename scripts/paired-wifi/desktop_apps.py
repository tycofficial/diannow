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


class DesktopApps:
    verbs={'appsList','appIcon','appIcons','appOpen'}
    def __init__(self):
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
        def launch(folder):
            try:item=folder.ParseName(key)
            except OSError:item=None
            if item is None or str(item.Path)!=key:
                items=folder.Items()
                item=next((entry for i in range(items.Count) if str((entry:=items.Item(i)).Path)==key),None)
            if item is None or item.IsFolder:raise ValueError()
            item.InvokeVerb()
        with_folder(launch)
        return {'opened':title}

    def dispatch(self,event,owner,reply):
        verb,request=event.get('type'),event.get('id')
        if not isinstance(verb,str) or verb not in self.verbs:return False
        if not isinstance(request,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}',request):return True
        identity=(owner,request)
        def deliver(body):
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
            if verb=='appOpen':self.launches[identity]=(time.monotonic(),body)
            deliver(body)
        asyncio.create_task(work())
        return True
