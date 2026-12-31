"""Three independently flow-controlled SCTP channels."""
from __future__ import annotations

import asyncio
import json
import time

from .access import compact
from .storage import CHUNK,Transfers


def read(data):
    if not isinstance(data,str) or len(data)>40000:
        raise ValueError()
    obj = json.loads(data,parse_constant=lambda _:None)
    if not isinstance(obj,dict) or not isinstance(obj.get("op"),str):
        raise ValueError()
    return obj


def human(exc):
    if isinstance(exc,PermissionError):
        return "当前仅能查看，无法执行此操作"
    if isinstance(exc,(KeyError,TypeError,OverflowError)):
        return "请求参数不正确，请刷新列表"
    if isinstance(exc,TimeoutError):
        return "等待超时，操作未完成"
    if isinstance(exc,(ValueError,RuntimeError)) and any("\u4e00"<=x<="\u9fff" for x in str(exc)):
        return str(exc)[:105]
    return "操作没有完成，请重试"


def deliver(channel, obj):
    if not channel or channel.readyState!="open":
        return False
    try:
        channel.send(compact(obj))
        return True
    except Exception:
        return False


class Files:
    def __init__(self, session):
        self.session = session
        self.storage = Transfers()
        self.lane = None
        self.queue = asyncio.Queue(58)
        self.reader = None
        self.active = True
        self.stop_download = False

    def attach(self, channel):
        self.lane = channel
        channel.on("message",self.message)
        self.reader = asyncio.create_task(self.run())

    def message(self, data):
        if self.active and self.session.control():
            if self.queue.full() or len(data)>(CHUNK if isinstance(data,bytes) else 40000):
                self.abort()
                return
            if isinstance(data,str):
                try:
                    if read(data).get("op")=="cancel":
                        self.stop_download = True
                except Exception:
                    return
            self.queue.put_nowait(data)

    def abort(self):
        self.stop_download = True
        while not self.queue.empty():
            self.queue.get_nowait()
        self.queue.put_nowait(None)

    async def run(self):
        while self.active:
            data = await self.queue.get()
            if data is None:
                await asyncio.to_thread(self.storage.cancel)
                continue
            rid = None
            try:
                if not self.session.control():
                    raise PermissionError()
                if isinstance(data,bytes):
                    await asyncio.to_thread(self.storage.chunk,data)
                    continue
                req = read(data)
                action,rid = req["op"],req.get("id")
                if action=="list":
                    reply = await asyncio.to_thread(self.storage.catalogue)
                elif action=="begin":
                    reply = await asyncio.to_thread(self.storage.start,req["items"])
                elif action=="check":
                    if self.storage.received!=req["size"] or not self.storage.temp:
                        raise ValueError("文件传输中断")
                    reply = dict(bytes=self.storage.received)
                elif action=="commit":
                    reply = await asyncio.to_thread(self.storage.commit)
                elif action=="cancel":
                    await asyncio.to_thread(self.storage.cancel)
                    reply = {}
                elif action=="get":
                    await self.download(rid,req["file"])
                    continue
                else:
                    raise ValueError()
                if self.session.control():
                    deliver(self.lane,dict(id=rid,ok=True,data=reply))
            except Exception as exc:
                await asyncio.to_thread(self.storage.cancel)
                deliver(self.lane,dict(id=rid,ok=False,error=human(exc)))

    async def download(self, rid, token):
        self.stop_download = False
        stream,n,name = await asyncio.to_thread(self.storage.download,token)
        try:
            if not self.session.control():
                raise PermissionError()
            deliver(self.lane,dict(id=rid,ok=True,data=dict(name=name,size=n)))
            count = 0
            while count<n:
                while self.lane.bufferedAmount>6*CHUNK and self.active and not self.stop_download:
                    if self.lane.readyState!="open":
                        raise ConnectionError()
                    await asyncio.sleep(.035)
                if not self.active or self.stop_download or not self.session.control():
                    raise PermissionError()
                group = await asyncio.to_thread(stream.read,min(6*CHUNK,n-count))
                if not group:
                    raise IOError()
                for offset in range(0,len(group),CHUNK):
                    if (not self.active or self.stop_download or not self.session.control()
                            or self.lane.readyState!="open"):
                        raise PermissionError()
                    self.lane.send(group[offset:offset+CHUNK])
                count += len(group)
                await asyncio.sleep(.016)
            if not self.stop_download and self.session.control() and self.lane.readyState=="open":
                deliver(self.lane,dict(event="complete",size=count))
        finally:
            stream.close()

    async def close(self):
        self.active = False
        self.abort()
        if self.reader:
            try:
                await asyncio.wait_for(self.reader,2)
            except (Exception,asyncio.CancelledError):
                pass
        await asyncio.to_thread(self.storage.cancel)
