"""Mute the built-in notebook speakers without changing volume or virtual cables."""
from __future__ import annotations

import ctypes as c
import hashlib
import json
import winreg

from .access import atom
from .endpoints import guid,instance,invoke,release
from .windows import H,P,S,I,U


def built_in(name, driver):
    name,driver = name.casefold(),driver.casefold()
    return ("realtek" in driver and "vb-audio" not in driver and
            ("speaker" in name or "扬声器" in name or "喇叭" in name))


def outputs():
    key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Render"
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,key) as catalog:
        for n in range(winreg.QueryInfoKey(catalog)[0]):
            item = winreg.EnumKey(catalog,n)
            try:
                with winreg.OpenKey(catalog,item) as device:
                    if winreg.QueryValueEx(device,"DeviceState")[0]!=1:
                        continue
                    with winreg.OpenKey(device,"Properties") as props:
                        name = winreg.QueryValueEx(props,"{a45c254e-df1c-4efd-8020-67d146a850e0},2")[0]
                        driver = winreg.QueryValueEx(props,"{b3f8fa53-0004-438e-9003-51a46e139bfc},6")[0]
                        if built_in(name,driver):
                            yield "{0.0.0.00000000}."+item
            except OSError:
                continue


def muted(name, value=None):
    """Read back the actual IAudioEndpointVolume mute flag. None is read-only."""
    with instance("bcde0395-e52f-467c-8e3d-c4579291692e","a95664d2-9614-4f35-a746-de8db63617e6") as devices:
        endpoint,volume = H(),H()
        try:
            invoke(devices,5,(S,name),(P,c.byref(endpoint)))
            iid = guid("5cdf2c82-841e-4546-9722-0cf74078229a")
            invoke(endpoint,3,(P,iid),(U,23),(P,None),(P,c.byref(volume)))
            if value is not None:
                invoke(volume,14,(I,int(value)),(P,None))
            current = I()
            invoke(volume,15,(P,c.byref(current)))
            return bool(current.value)
        finally:
            release(volume)
            release(endpoint)


class Speakers:
    """Remember only switches made by this host, even across an app restart."""
    def __init__(self, folder, enumerate_devices=outputs, flag=muted):
        self.path = folder/"pro-speaker-restore.json"
        self.enumerate,self.flag = enumerate_devices,flag
        self.count = 0
        self.warning = None

    def _remember(self, saved):
        if saved:
            atom(self.path,json.dumps(sorted(saved)).encode("ascii"))
        else:
            self.path.unlink(missing_ok=True)

    def apply(self, quiet):
        self.warning = None
        try:
            saved = set()
            if self.path.exists():
                items = json.loads(self.path.read_bytes())
                if not isinstance(items,list) or not all(isinstance(v,str) and len(v)==64 for v in items):
                    raise ValueError()
                saved.update(items)
            if not quiet and not saved:
                self.count = 0
                return
            total = 0
            for name in self.enumerate():
                tag = hashlib.sha256(name.casefold().encode()).hexdigest()
                if not quiet and tag not in saved:
                    continue
                current = self.flag(name)
                if quiet:
                    if not current:
                        # Persist the undo record before changing a hardware endpoint.
                        saved.add(tag)
                        self._remember(saved)
                        if not self.flag(name,True):
                            raise RuntimeError()
                    total += 1
                else:
                    if current and self.flag(name,False):
                        raise RuntimeError()
                    saved.discard(tag)
                    self._remember(saved)
            self.count = total
            if quiet and not total:
                self.warning = "未检测到内置扬声器，请检查其他外接音箱"
            if not quiet and saved:
                self.warning = "部分扬声器已离线，可重新连接后再点正常运行"
        except (OSError,RuntimeError,ValueError,TypeError):
            self.warning = "未能确认扬声器静音，请检查电脑音量" if quiet else "未能还原扬声器，请检查电脑音量"
