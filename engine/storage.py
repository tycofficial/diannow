"""Confined, transactional batch transfer. No client-supplied paths."""
from __future__ import annotations

import datetime as dt
import os
import re
import secrets
import shutil
import stat
import time
import unicodedata
from pathlib import Path

CHUNK = 12288
MAX_SIZE = 2*1024**3
MAX_FILES = 128
RESERVED = re.compile(r"^(?:con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³]|conin\$|conout\$)(?:\.|$)",re.I)


def safe_name(value):
    if not isinstance(value,str):
        raise ValueError("文件名无效")
    name = unicodedata.normalize("NFC",value)
    if (not 1<=len(name.encode("utf-16le"))<=264 or name!=name.strip(" .")
            or RESERVED.match(name) or any(ch in name for ch in '/\\*?"<>:|')
            or any(unicodedata.category(ch) in ("Cc","Cf") for ch in name)):
        raise ValueError("文件名不能包含路径或系统保留字符")
    return name


def separate(folder, proposed, reserved=(), *, directory=False):
    p = Path(safe_name(proposed))
    stem,extension = (p.name,'') if directory else (p.stem,p.suffix)
    for k in range(4096):
        candidate = p.name if k==0 else f"{stem} ({k}){extension}"
        if not os.path.lexists(folder/candidate) and candidate.casefold() not in reserved:
            return folder/candidate
    raise ValueError("同名文件过多，请重新命名")


def plain(p):
    if p.is_symlink() or getattr(p,"is_junction",lambda:False)():
        return False
    flags = getattr(p.lstat(),"st_file_attributes",0)
    return not flags & getattr(stat,"FILE_ATTRIBUTE_REPARSE_POINT",1024)


def existing(folder, file):
    if not file.is_relative_to(folder) or not plain(folder):
        return False
    parent = folder
    for part in file.relative_to(folder).parts:
        parent = parent / part
        if not plain(parent):
            return False
    return file.resolve(strict=True).is_relative_to(folder.resolve(strict=True))


def mark(file):
    if os.name=="nt":
        try:
            with open(str(file)+":Zone.Identifier","xb") as stream:
                stream.write(b"[ZoneTransfer]\r\nZoneId=3\r\n")
        except OSError:
            pass


class Transfers:
    def __init__(self, root=None):
        self.folder = root
        self.choices = {}
        self.temp = self.batch = self.output = None
        self.writer = None
        self.files = []
        self.index = self.offset = self.received = 0
        self.expected = 0
        self.failed = False
        self.changed = 0

    def root(self):
        if not self.folder:
            from .windows import known_folder
            self.folder = known_folder(16) / "DIANNOW 文件"
        self.folder.mkdir(exist_ok=True)
        if not plain(self.folder) or not self.folder.is_dir():
            raise RuntimeError("收件目录不可访问")
        return self.folder

    def start(self, items):
        if self.temp:
            raise RuntimeError("请先结束本次传输")
        if not isinstance(items,list) or not 1<=len(items)<=MAX_FILES:
            raise ValueError("一次请选 1 至 128 个文件")
        parsed = []
        total = 0
        for spec in items:
            n = spec.get("size")
            if type(n) is not int or n<0 or total+n>MAX_SIZE:
                raise ValueError("本批文件总计最多 2 GB")
            total += n
            parsed.append((safe_name(spec["name"]),n))
        folder = self.root()
        if shutil.disk_usage(folder).free<total+96*1024**2:
            raise RuntimeError("本机磁盘空间不足")
        temp = folder/(".transfer-"+secrets.token_hex(14))
        temp.mkdir()
        self.temp = temp
        self.index = self.received = self.offset = 0
        self.expected = total
        self.changed = time.monotonic()
        self.files = []
        self.failed = False
        used = set()
        for name,n in parsed:
            path = separate(temp,name,used)
            used.add(path.name.casefold())
            self.files.append((path,n))
        stamp = dt.datetime.now().strftime("%Y-%m-%d %H.%M.%S")
        self.batch = f"{stamp} · {len(parsed)} 项文件" if len(parsed)>1 else None
        self._next()
        return dict(count=len(parsed),bytes=total)

    def _next(self):
        while self.index<len(self.files):
            file,n = self.files[self.index]
            if not existing(self.root(),self.temp):
                raise PermissionError()
            self.writer = file.open("xb")
            self.offset = 0
            if n:
                break
            self._finish_file()

    def _finish_file(self):
        self.writer.close()
        self.writer = None
        mark(self.files[self.index][0])
        self.index += 1

    def chunk(self, buf):
        if not self.writer or not self.temp or self.failed or not 0<len(buf)<=CHUNK:
            raise ValueError("文件分块无效")
        path,n = self.files[self.index]
        if self.offset+len(buf)>n:
            raise ValueError("收到的内容超过声明的大小")
        if self.writer.write(buf)!=len(buf):
            raise OSError("磁盘写入不完整")
        self.offset += len(buf)
        self.received += len(buf)
        self.changed = time.monotonic()
        if self.offset==n:
            self._finish_file()
            self._next()

    def commit(self):
        if not self.temp or self.failed or self.writer or self.index!=len(self.files) or self.received!=self.expected:
            raise ValueError("文件尚未完整传输")
        root = self.root()
        for file,n in self.files:
            if not existing(root,file) or file.stat().st_size!=n or not file.is_file():
                raise RuntimeError("文件校验未通过")
        if self.batch:
            dest = separate(root,self.batch,directory=True)
            self.temp.rename(dest)
        else:
            source = self.files[0][0]
            dest = separate(root,source.name)
            source.rename(dest)
            self.temp.rmdir()
        self.temp = None
        self.files = []
        return dict(name=dest.name,bytes=self.received)

    def cancel(self):
        if self.writer:
            self.writer.close()
            self.writer = None
        directory,self.temp = self.temp,None
        if not directory:
            return
        try:
            if directory.parent!=self.root() or not directory.name.startswith(".transfer-") or not existing(self.folder,directory):
                return
            for path,_ in self.files:
                if path.parent==directory and path.is_file() and plain(path):
                    path.unlink(missing_ok=True)
            directory.rmdir()
        except OSError:
            pass
        self.files = []

    def catalogue(self):
        folder = self.root()
        result = []
        self.choices.clear()

        def add(path):
            if len(result)>=200 or not path.is_file() or not existing(folder,path):
                return
            info = path.stat()
            if info.st_nlink!=1 or info.st_size>MAX_SIZE or path.name.casefold()=="desktop.ini":
                return
            token = secrets.token_hex(10)
            self.choices[token]=(path,info.st_size,info.st_mtime_ns,info.st_ino)
            result.append(dict(id=token,name=path.name,folder="" if path.parent==folder else path.parent.name,
                               size=info.st_size,when=int(info.st_mtime)))

        top = [f for f in folder.iterdir() if not f.name.startswith(".") and plain(f)]
        for path in sorted(top,key=lambda f:f.stat().st_mtime,reverse=True)[:240]:
            if path.is_dir() and existing(folder,path):
                for file in path.iterdir():
                    if not file.name.startswith("."):
                        add(file)
                    if len(result)>=200:
                        break
            else:
                add(path)
            if len(result)>=200:
                break
        return sorted(result,key=lambda x:-x["when"])

    def download(self, token):
        if token not in self.choices:
            raise ValueError("请刷新文件列表")
        path,n,mtime,inode = self.choices[token]
        if not existing(self.root(),path):
            raise FileNotFoundError()
        reader = path.open("rb")
        info = os.fstat(reader.fileno())
        if info.st_nlink!=1 or (info.st_size,info.st_mtime_ns,info.st_ino)!=(n,mtime,inode):
            reader.close()
            raise RuntimeError("文件已更新，请重新选择")
        return reader,n,path.name
