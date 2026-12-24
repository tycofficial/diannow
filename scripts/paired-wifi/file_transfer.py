"""Bounded, authenticated data channel for copying files to and from Windows."""
import asyncio
from datetime import datetime
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import threading

LABEL = 'diannow-files-v1'
SPEAKER_LABEL = 'diannow-speaker-v1'
CHUNK = 32 * 1024
WINDOW = 2 * 1024 * 1024
ACK_EVERY = 256 * 1024
MAX_SIZE = 2**53 - 1
DESKTOP_FOLDER = 'DIANNOW 文件'
BATCH_NAME = re.compile(r'\d{4}-\d{2}-\d{2} \d{2}-\d{2}-\d{2} · [1-9]\d{0,4} 个文件(?: \([1-9]\d{0,4}\))?(?:（未完成）)?')
RESERVED = re.compile(r'(?i)^(CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)')


def desktop_directory():
    import ctypes as c
    import uuid
    guid = (c.c_ubyte * 16).from_buffer_copy(uuid.UUID('b4bfcc3a-db2c-424c-b029-7fe99a87c641').bytes_le)
    result = c.c_wchar_p()
    error = c.windll.shell32.SHGetKnownFolderPath(c.byref(guid), 0, None, c.byref(result))
    if error:
        raise OSError('Windows 无法读取桌面目录')
    try:
        return Path(result.value).resolve(strict=True)
    finally:
        c.windll.ole32.CoTaskMemFree(c.cast(result,c.c_void_p))


def safe_name(value):
    if not isinstance(value,str) or not value or len(value)>180:
        raise ValueError('文件名为空或太长')
    if any(ch in '<>:"/\\|?*' or ord(ch)<32 for ch in value) or value.endswith((' ','.')) or RESERVED.match(value):
        raise ValueError('文件名包含 Windows 不支持的字符')
    return value


def plain_file(path):
    info=path.stat(follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or getattr(info,'st_file_attributes',0)&stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError('此文件不可传输')
    return info


def notify_file(path):
    if os.name!='nt':
        return
    pythonw=Path(sys.executable).with_name('pythonw.exe')
    if not pythonw.is_file():
        pythonw=Path(sys.executable)
    subprocess.Popen([str(pythonw),'-B',str(Path(__file__).with_name('file_notice.py')),str(path)],
                     creationflags=subprocess.CREATE_NO_WINDOW,stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)


class DesktopFiles:
    def __init__(self, desktop=None, notify=notify_file):
        self.desktop=Path(desktop).resolve(strict=True) if desktop is not None else desktop_directory()
        self.notify=notify

    def inbox(self):
        folder=self.desktop/DESKTOP_FOLDER
        folder.mkdir(exist_ok=True)
        if folder.resolve()!=folder or getattr(folder.lstat(),'st_file_attributes',0)&stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise OSError('桌面接收目录不可用')
        return folder

    def batch_directory(self,count):
        root=self.inbox()
        title=datetime.now().strftime('%Y-%m-%d %H-%M-%S')+f' · {count} 个文件'
        for suffix in range(1,10001):
            path=root/(title if suffix==1 else f'{title} ({suffix})')
            try:
                path.mkdir()
                return path
            except FileExistsError:
                continue
        raise OSError('同名文件夹过多')

    def valid_batch(self,folder):
        if folder.parent != self.inbox() or not BATCH_NAME.fullmatch(folder.name):
            return False
        info=folder.lstat()
        return (stat.S_ISDIR(info.st_mode) and not getattr(info,'st_file_attributes',0)&stat.FILE_ATTRIBUTE_REPARSE_POINT
                and folder.resolve(strict=True)==folder)

    def recent_batches(self):
        folders=[]
        for folder in self.inbox().iterdir():
            try:
                if BATCH_NAME.fullmatch(folder.name) and self.valid_batch(folder):
                    folders.append((folder.stat().st_mtime_ns,folder))
            except OSError:
                continue
        return {secrets.token_hex(12):folder for _,folder in sorted(folders,reverse=True)[:32]}

    def new_upload(self,name,size,folder=None):
        safe_name(name)
        if type(size) is not int or not 0<=size<=MAX_SIZE:
            raise ValueError('无效的文件大小')
        root=self.inbox()
        if folder is None:
            folder=root
        elif not self.valid_batch(folder):
            raise ValueError('接收文件夹已经变更')
        if shutil.disk_usage(folder).free<size:
            raise OSError('电脑可用磁盘空间不足')
        return tempfile.NamedTemporaryFile(mode='wb',dir=folder,prefix='.diannow-',suffix='.part',delete=False)

    def finish_upload(self,temp,name):
        for number in range(1,10001):
            original=Path(name)
            final=temp.parent/(name if number==1 else f'{original.stem} ({number}){original.suffix}')
            try:
                # Windows rename does not replace an existing destination.
                os.rename(temp,final)
                return final
            except FileExistsError:
                continue
        raise OSError('同名文件太多，请修改文件名')

    def items(self,batch=None,offset=0):
        entries={}
        if batch is not None and not self.valid_batch(batch):
            raise ValueError('接收文件夹已经变更')
        roots=[(batch,'批量接收')] if batch else [(self.inbox(),'接收目录'),(self.desktop,'桌面')]
        for folder,group in roots:
            candidates=[]
            for path in folder.iterdir():
                if path.name.startswith('.diannow-') or path.name.lower()=='desktop.ini':
                    continue
                try:
                    info=plain_file(path)
                    title=safe_name(path.name)
                except (OSError,ValueError):
                    continue
                if info.st_size<=MAX_SIZE:
                    candidates.append((info.st_mtime_ns,title,path,info.st_size))
            for _,title,path,size in sorted(candidates,reverse=True)[offset:offset+(33 if batch else 32)]:
                key=secrets.token_hex(12)
                entries[key]=(path,{'id':key,'name':title,'size':size,'group':group})
        return entries

    def open_download(self,path,previous):
        if (path.resolve(strict=True)!=path or
                (path.parent not in (self.desktop,self.inbox()) and not self.valid_batch(path.parent))):
            raise ValueError('此文件已经移动，请刷新列表')
        plain_file(path)
        source=path.open('rb')
        info=os.fstat(source.fileno())
        if info.st_size!=previous:
            source.close()
            raise ValueError('文件大小已变化，请刷新列表')
        return source


class FileChannel:
    def __init__(self, channel, files=None, *, speaker=False, authorize=None):
        self.channel=channel
        self.files=files
        self.speaker=speaker
        self.transfer_active=False
        self.authorize=authorize
        self.player=None
        self.messages=asyncio.Queue(maxsize=WINDOW//CHUNK+12)
        self.available={}
        self.batch=None
        self.folders={}
        self.task=asyncio.create_task(self.run())
        channel.bufferedAmountLowThreshold=WINDOW//4
        channel.on('message',self.receive)
        channel.on('close',self.task.cancel)

    def receive(self,message):
        if self.task.done():
            return
        try:
            self.messages.put_nowait(message)
        except asyncio.QueueFull:
            self.channel.close()

    def send(self,kind,**values):
        if self.channel.readyState!='open':
            raise ConnectionError('文件连接已关闭')
        self.channel.send(json.dumps({'type':kind,**values},ensure_ascii=False,separators=(',',':')))

    async def next(self,timeout=60):
        item=await asyncio.wait_for(self.messages.get(),timeout)
        if isinstance(item,str):
            if len(item)>4096:
                raise ValueError('文件命令太长')
            item=json.loads(item)
            if not isinstance(item,dict):
                raise ValueError('无效的文件命令')
        return item

    async def run(self):
        try:
            while self.channel.readyState=='open':
                try:
                    item=await self.next(900)
                except TimeoutError:
                    if self.player is None:
                        raise
                    if self.player.active:
                        continue
                    return
                if not isinstance(item,dict):
                    raise ValueError('未开始文件传输')
                kind=item.get('type')
                if self.speaker:
                    if (kind in ('playAudio','resume','replay','seek') and self.authorize is not None and not self.authorize()):
                        self.send('playerLocked',message='请先验证发送音频密码。');continue
                    if kind=='playAudio':
                        await self.play_audio(item)
                    elif self.player is not None:
                        self.player.control(item)
                    else:
                        raise ValueError('无效的扬声器操作。')
                elif kind=='list':
                    folder=self.folders.get(item.get('batch'))
                    if folder is not None:
                        offset=item.get('offset',0)
                        if type(offset) is not int or not 0<=offset<=10000:
                            raise ValueError('文件页码无效')
                        self.available=await asyncio.to_thread(self.files.items,folder,offset)
                        more=len(self.available)>32
                        if more:self.available.popitem()
                        details=dict(folder=folder.name,batch=item['batch'],offset=offset,more=more)
                    else:
                        self.available=await asyncio.to_thread(self.files.items)
                        self.folders=await asyncio.to_thread(self.files.recent_batches) if hasattr(self.files,'recent_batches') else {}
                        details=dict(folders=[dict(id=key,name=path.name) for key,path in self.folders.items()])
                    self.send('list',files=[value for _,value in self.available.values()],**details)
                elif kind in ('upload','download'):
                    self.transfer_active=True
                    try:
                        if kind=='upload':
                            await self.upload(item)
                        else:
                            path,meta=self.available[item.get('id')]
                            await self.download(path,meta)
                    finally:
                        self.transfer_active=False
                else:
                    raise ValueError('无效的文件命令')
        except asyncio.CancelledError:
            raise
        except (OSError,ValueError,KeyError,TypeError,TimeoutError) as error:
            print(json.dumps({'fileTransferError':type(error).__name__}),file=sys.stderr,flush=True)
            if self.channel.readyState=='open':
                if isinstance(error,ValueError) and not isinstance(error,json.JSONDecodeError):
                    message=str(error)
                elif self.speaker:
                    message='音频传输中断，请检查连接或电脑磁盘空间后重试。'
                else:
                    message='文件传输中断。请检查磁盘空间或文件是否已移动，再重试。'
                self.send('error',message=message)
        finally:
            try:
                if self.batch:
                    folder=self.batch[2]
                    try:
                        if self.files.valid_batch(folder):
                            folder.rename(folder.with_name(folder.name+'（未完成）'))
                    except OSError:
                        pass
                if self.player is not None:
                    await self.player.close()
            finally:
                if self.channel.readyState=='open':
                    self.channel.close()

    async def upload(self,item):
        name=item.get('name');size=item.get('size')
        # Open synchronously: no disk block is written on the media event loop.
        # This also avoids losing the temp handle if the peer closes mid-open.
        count=item.get('batchCount')
        index=item.get('batchIndex')
        meta={}
        if 'batchCount' in item or 'batchIndex' in item or self.batch:
            if (type(count) is not int or type(index) is not int or not 1<=index<=count
                or not 2<=count<=10000 or (count,index)!=(self.batch[:2] if self.batch else (count,1))):
                raise ValueError('批量传输序号不正确，请重新选择文件')
            safe_name(name)
            folder=self.batch[2] if self.batch else self.files.batch_directory(count)
            self.batch=(count,index,folder)
            meta={'folder':folder.name}
            out=self.files.new_upload(name,size,folder)
        else:
            out=self.files.new_upload(name,size)
        temp=Path(out.name)
        try:
            await self.receive_upload(out,size,**meta)
            await self.disk_io(out.close)
            path=self.files.finish_upload(temp,name)
            if meta:
                self.batch=(count,index+1,folder) if index<count else None
            self.send('saved',name=path.name,**meta)
            if self.batch:
                return
            try:self.files.notify(path.parent if meta else path)
            except OSError:pass
        finally:
            out.close()
            temp.unlink(missing_ok=True)

    async def receive_upload(self,out,size,**ready):
        offset=acked=0
        batch=bytearray()
        self.send('ready',**ready)
        while offset+len(batch)<size:
            chunk=await self.next()
            if not isinstance(chunk,bytes) or not 0<len(chunk)<=CHUNK or offset+len(batch)+len(chunk)>size:
                raise ValueError('无效的文件分块')
            batch.extend(chunk)
            if len(batch)>=ACK_EVERY or offset+len(batch)==size:
                data=bytes(batch);batch.clear()
                written=await self.disk_io(out.write,data)
                if written!=len(data):
                    raise OSError('文件分块未完整写入')
                offset+=written
                if offset-acked>=ACK_EVERY:
                    self.send('ack',offset=offset);acked=offset
        if await self.next()!={'type':'finish'}:
            raise ValueError('文件未完整上传')
        if self.speaker and acked<offset:
            self.send('ack',offset=offset)

    async def play_audio(self,item):
        from speaker_playback import PLAYER_LIMIT, SpeakerError, SpeakerPlayer, audio_format, play_audio
        size=item.get('size')
        if type(size) is not int or not 0<size<=MAX_SIZE:
            raise SpeakerError('音频文件大小无效。')
        opted_in=item.get('player') is True
        gain=item.get('volume',1) if opted_in else 1
        if type(gain) not in (int,float) or not 0<=gain<=1:
            raise SpeakerError('音量无效。')
        player=opted_in and size<=PLAYER_LIMIT
        demuxer=audio_format(item.get('format'))
        if shutil.disk_usage(tempfile.gettempdir()).free<size:
            raise SpeakerError('电脑临时文件空间不足。')
        if self.player is not None:
            previous,self.player=self.player,None
            await previous.close()
        if player:
            source=tempfile.TemporaryFile()
            try:
                await self.receive_upload(source,size,player=True)
                self.player=SpeakerPlayer(source,demuxer,self.send,float(gain))
                self.player.start()
            except BaseException:
                source.close()
                raise
            return
        loop=asyncio.get_running_loop()
        cancelled=threading.Event()

        def playing(name):
            def report():
                if not cancelled.is_set() and self.channel.readyState=='open':
                    self.send('playing',device=name)
            loop.call_soon_threadsafe(report)

        with tempfile.TemporaryFile() as source:
            await self.receive_upload(source,size)
            await self.disk_io(source.seek,0)
            job=asyncio.create_task(asyncio.to_thread(play_audio,source,demuxer,cancelled,playing,gain=float(gain)))
            try:
                if not await asyncio.shield(job):
                    raise SpeakerError('音频没有产生可播放的声音。')
            except asyncio.CancelledError:
                cancelled.set()
                await asyncio.gather(job,return_exceptions=True)
                raise
        self.send('played')

    async def disk_io(self,function,*args):
        # Closing a channel waits for its current disk operation before
        # closing or unlinking the underlying file.
        task=asyncio.create_task(asyncio.to_thread(function,*args))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            await asyncio.gather(task,return_exceptions=True)
            raise

    async def download(self,path,meta):
        size=meta['size']
        with self.files.open_download(path,size) as source:
            self.send('download',**meta)
            if await self.next()!={'type':'ready'}:
                raise ValueError('浏览器尚未准备保存文件')
            offset=ack=0
            while offset<size:
                while offset-ack>=WINDOW:
                    reply=await self.next()
                    if not isinstance(reply,dict) or reply.get('type')!='ack' or type(reply.get('offset')) is not int or not ack<reply['offset']<=offset:
                        raise ValueError('无效的文件回执')
                    ack=reply['offset']
                while self.channel.bufferedAmount>WINDOW//2:
                    if self.channel.readyState!='open':
                        raise ConnectionError('文件连接已关闭')
                    await asyncio.sleep(.008)
                chunk=await self.disk_io(source.read,min(CHUNK,size-offset))
                if not chunk:
                    raise OSError('文件在传输期间被修改')
                self.channel.send(chunk)
                offset+=len(chunk)
            self.send('finish',size=offset)
            while True:
                reply=await self.next()
                if reply=={'type':'saved'}:
                    break
                if not isinstance(reply,dict) or reply.get('type')!='ack':
                    raise ValueError('浏览器未完成保存')
