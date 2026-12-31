"""Short, reversible default-device leases for the two existing VB Audio cables."""
from __future__ import annotations

import ctypes as c
import threading
import uuid
import winreg
from contextlib import contextmanager

from .windows import H,P,U,I,S,entry

ole = c.WinDLL("ole32")
init = entry(ole,"CoInitializeEx",I,P,U)
uninit = entry(ole,"CoUninitialize",None)
construct = entry(ole,"CoCreateInstance",I,P,H,U,P,P)
free = entry(ole,"CoTaskMemFree",None,P)


def guid(value):
    return c.create_string_buffer(uuid.UUID(value).bytes_le)


def invoke(ptr,slot,*args):
    vtable = c.cast(ptr,c.POINTER(c.POINTER(P))).contents
    call = c.WINFUNCTYPE(I,H,*(a for a,v in args))(vtable[slot])
    if call(ptr,*(v for a,v in args))<0:
        raise RuntimeError("无法切换系统音频设备")


def release(ptr):
    if ptr:
        invoke(ptr,2)


@contextmanager
def instance(clsid,iid):
    result = init(None,0)
    obj = H()
    try:
        if construct(guid(clsid),None,1,guid(iid),c.byref(obj))<0:
            raise OSError("系统音频服务不可用")
        yield obj
    finally:
        release(obj)
        if result in (0,1):
            uninit()


def defaults(flow):
    with instance("bcde0395-e52f-467c-8e3d-c4579291692e","a95664d2-9614-4f35-a746-de8db63617e6") as devices:
        result = []
        for role in range(3):
            endpoint,id_ = H(),P()
            try:
                invoke(devices,4,(I,flow),(I,role),(P,c.byref(endpoint)))
                invoke(endpoint,5,(P,c.byref(id_)))
                result.append(c.wstring_at(id_))
            finally:
                if id_:
                    free(id_)
                release(endpoint)
        return result


def select(id_,role):
    with instance("870af99c-171d-4f9e-af0d-e63df40c2bc9","f8679f50-850a-41cf-9c72-430f290290c8") as policy:
        invoke(policy,13,(S,id_),(I,role))


def route(flow):
    group,name,card = ("Capture","CABLE Output","VB-Audio Virtual Cable") if flow else (
        "Render","Hi-Fi Cable Input","VB-Audio Hi-Fi Cable")
    path = r"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio"+"\\"+group
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,path) as catalogue:
        for n in range(winreg.QueryInfoKey(catalogue)[0]):
            key = winreg.EnumKey(catalogue,n)
            try:
                with winreg.OpenKey(catalogue,key) as device:
                    if winreg.QueryValueEx(device,"DeviceState")[0]!=1:
                        continue
                    with winreg.OpenKey(device,"Properties") as detail:
                        title = winreg.QueryValueEx(detail,"{a45c254e-df1c-4efd-8020-67d146a850e0},2")[0]
                        vendor = winreg.QueryValueEx(detail,"{b3f8fa53-0004-438e-9003-51a46e139bfc},6")[0]
                        if (title,vendor)==(name,card):
                            return "{0.0."+str(flow)+".00000000}."+key
            except OSError:
                continue
    raise RuntimeError("未找到对应的虚拟音频线，已保持原设备")


class Router:
    def __init__(self):
        self.lock = threading.RLock()
        self.owners = [set(),set()]
        self.previous = [None,None]
        self.selected = [None,None]

    def request(self, user, flow):
        with self.lock:
            owners = self.owners[flow]
            if user in owners:
                return
            if flow==1 and owners:
                raise RuntimeError("另一台设备正在使用麦克风")
            if not owners:
                chosen = route(flow)
                original = defaults(flow)
                self.previous[flow],self.selected[flow] = original,chosen
                try:
                    for role,value in enumerate(original):
                        if chosen.casefold()!=value.casefold():
                            select(chosen,role)
                except Exception:
                    self.release(user,flow)
                    raise
            owners.add(user)

    def release(self, user, flow):
        with self.lock:
            self.owners[flow].discard(user)
            previous = self.previous[flow]
            if self.owners[flow] or not previous:
                return
            current = defaults(flow)
            selected = self.selected[flow].casefold()
            for role,(before,after) in enumerate(zip(previous,current)):
                if after.casefold()==selected and before.casefold()!=selected:
                    select(before,role)
            self.previous[flow] = self.selected[flow] = None
