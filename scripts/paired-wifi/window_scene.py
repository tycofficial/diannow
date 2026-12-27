"""Replicate one selected Windows window as UI nodes and changed visual tiles."""
import asyncio
import base64
import concurrent.futures
import contextlib
import json
import math
import secrets
import sys
import threading
import time
import zlib

import cv2
import numpy as np
from desktop_apps import desktop_control_allowed, owner_control_allowed
from draft_input import DraftInput
from window_controls import ControlTree, bounds, focus_window, identity, pixel_action, restore_if_minimized, reveal_window, scroll_steps, window_keyboard_target, window_key, windows
try:from window_controls import clear_scroll_target_cache
except ImportError:
    def clear_scroll_target_cache():pass

def tile_size(width, height, quiet_quality=None):
    if quiet_quality is not None:
        from window_viewport import rendition_size
        return rendition_size(width, height, quiet_quality=quiet_quality)
    scale=min(1,1024/width,800/height)
    return max(1,round(width*scale)),max(1,round(height*scale))


def flat_label(region,name):
    """Describe ordinary monochrome text if its original backdrop is flat."""
    h,w=region.shape[:2]
    if not name.strip() or not 7<=h<=64 or not 6<=w<=850:return None
    rgb=region[:,:,:3].astype('int16')
    edge=np.concatenate((rgb[0],rgb[-1],rgb[:,0],rgb[:,-1]))
    bg=np.median(edge,axis=0).astype('int16')
    if np.mean(np.max(np.abs(edge-bg),axis=1)<=10)<.84:return None
    diff=np.max(np.abs(rgb-bg),axis=2);ink=diff>44;coverage=float(ink.mean())
    if not .025<coverage<.43:return None
    ys,xs=np.nonzero(ink);glyph_h=int(ys.max()-ys.min()+1);glyph_w=int(xs.max()-xs.min()+1)
    if glyph_h<6 or glyph_h>40 or glyph_w<min(180,len(name.strip())*2.5):return None
    fg=np.median(rgb[diff>=np.percentile(diff[ink],80)],axis=0)
    # Colored art and gradients do not lie on the single ink/background line.
    vector=fg-bg;norm=float(np.dot(vector,vector))
    if norm<2000:return None
    sample=rgb[::2,::2];alpha=np.clip(np.sum((sample-bg)*vector,axis=2)/norm,0,1)
    if np.mean(np.max(np.abs(sample-(bg+alpha[:,:,None]*vector)),axis=2)>14)>.045:return None
    hexcolor=lambda v:'#%02x%02x%02x'%tuple(int(i) for i in v[::-1])
    return {'bg':hexcolor(bg),'fg':hexcolor(fg),'font':round(glyph_h*1.18),'indent':int(xs.min())}

class WindowSource:
    def __init__(self,hwnd,ident,placement=None,wake=None,*,compatible=False):
        import windows_capture
        self.hwnd=hwnd;self.ident=ident;self.latest=None;self.closed=False;self.lock=threading.Lock()
        self.placement=placement;self.captured=0;self.duplicate_frames=0
        self.capture_stamp=None
        self.first=threading.Event();self.nodes={};self.sent_nodes={};self.hashes={};self.size=None
        self.scanned=0;self.serial=0;self.processed=-1;self.pending=[];self.box=None;self.model={}
        self.drag=None
        self.scroll_progress=(0,0)
        self._box_at=0.0
        self._scroll_at=-10.0;self._scan_done=0.0
        clear_scroll_target_cache()
        self._frame_pool=[]
        self._frame_shape=None
        self.tree=None if placement else ControlTree()
        # windows-capture 2.0.1 keeps the mapped texture alive through the
        # ndarray's buffer view. Older backends expose callback-only memory.
        mapped_frame = windows_capture.Frame if placement and hasattr(windows_capture,'NativeMappedFrame') else ()
        def start_capture(include_secondary):
            # Do not recycle generations on rollback. Late callbacks from a
            # failed replacement must never close the next successful stream.
            generation=object()
            starting=True
            interrupted=False
            with self.lock:
                self._capture_epoch=generation
                self.capture_stamp=None
            kwargs={'window_hwnd':hwnd,'cursor_capture':False}
            if include_secondary:
                kwargs.update(secondary_window=True,minimum_update_interval=0 if placement else 32)
            # Compatibility capture uses native WGC defaults for both optional
            # properties, but stays bound to exactly the original HWND.
            capture=windows_capture.WindowsCapture(**kwargs)
            @capture.event
            def on_frame_arrived(frame,control):
                if self.closed or generation!=self._capture_epoch:return
                captured=time.perf_counter()
                # WGC exposes a presentation timestamp independent of Python
                # callback timing. Reject known repeats without scanning a
                # 4K image or guessing from samples that can miss small edits.
                timestamp=getattr(frame,'timespan',None)
                stamp=(timestamp,frame.frame_buffer.shape) if timestamp else None
                if placement and stamp and stamp==self.capture_stamp:
                    self.duplicate_frames+=1
                    return
                # Preserve the original row pitch for PyAV. Never put an
                # owned mapping in the reusable pool for borrowed buffers.
                pixels = (frame.frame_buffer.view() if isinstance(frame,mapped_frame)
                          else self._copy_pixels(frame.frame_buffer))
                pixels.setflags(write=False)
                with self.lock:
                    if self.closed or generation!=self._capture_epoch:return
                    self.capture_stamp=stamp
                    self.latest=pixels;self.serial+=1;self.captured=captured
                if self.serial==1:self.first.set()
                if wake:wake()
            @capture.event
            def on_closed():
                nonlocal interrupted
                with self.lock:
                    if generation!=self._capture_epoch:return
                    if starting:
                        interrupted=True
                    else:
                        self.closed=True;self.first.set()
            control=capture.start_free_threaded()
            with self.lock:
                if not interrupted:
                    starting=False
                    return capture,control
            with contextlib.suppress(Exception):control.stop()
            raise RuntimeError('Window capture closed during startup')
        self._start_capture=start_capture
        try:
            self.capture,self.control=start_capture(not compatible)
        except Exception:
            if compatible:raise
            with self.lock:
                self._capture_epoch=None
                self.latest=None;self.serial=0;self.first.clear()
            self.capture,self.control=start_capture(False)

    def renew_capture(self):
        # Called only on the existing serial window worker. Keep the last
        # usable frame and placement alive through a stalled WGC replacement.
        if self.closed or not self.placement or identity(self.hwnd)!=self.ident:return False
        old=self.control
        previous=self._capture_epoch
        try:
            capture,control=self._start_capture(False)
        except Exception:
            with self.lock:
                self._capture_epoch=previous
                self.capture_stamp=None
            return False
        self.capture,self.control=capture,control
        with contextlib.suppress(Exception):old.stop()
        return True

    def _copy_pixels(self,src_buf):
        if self._frame_shape!=src_buf.shape:
            self._frame_shape=src_buf.shape
            self._frame_pool=[]
        for candidate in self._frame_pool:
            if candidate is not self.latest and sys.getrefcount(candidate)<=3:
                candidate.setflags(write=True)
                np.copyto(candidate,src_buf)
                return candidate
        pixels=src_buf.copy()
        if len(self._frame_pool)<4:
            self._frame_pool.append(pixels)
        return pixels

    def close(self):
        placement,self.placement=self.placement,None
        try:
            self.release_drag()
            self.closed=True
            clear_scroll_target_cache()
            with contextlib.suppress(Exception):self.control.stop()
            if self.tree:self.tree.entries.clear()
            with self.lock:
                self.latest=None
                self._frame_pool.clear()
        finally:
            if placement:placement.close()

    def changes(self,quiet_quality=None):
        if self.closed or identity(self.hwnd)!=self.ident:raise ValueError('应用窗口已关闭')
        with self.lock:raw,serial=self.latest,self.serial
        if raw is None:return None
        h,w=raw.shape[:2]
        if w<2 or h<2:return None
        box=bounds(self.hwnd,w,h)
        size=tile_size(w,h,quiet_quality)
        new_size=(self.size!=size or self.box is None or self.box[2:]!=box[2:]
                  or getattr(self,'_tile_quality',None)!=quiet_quality)
        self._tile_quality=quiet_quality
        self.box=box;now=time.monotonic();scan=new_size or now-self.scanned>1.1
        previous=self.nodes
        # Keep slow UIA walks off the single worker while a finger is still
        # scrolling; the pending refresh runs as soon as input pauses.
        if scan and not new_size and now-getattr(self,'_scroll_at',-10.0)<.3 and now-getattr(self,'_scan_done',0.0)<2:scan=False
        if scan:
            self.scanned=now;self._scan_done=now
            try:self.nodes=self.tree.scan(self.hwnd,box)
            except (OSError,ValueError):self.nodes={};self.tree.entries.clear()
        if new_size:self.size=size;self.hashes.clear();self.sent_nodes={};self.pending=[]
        patch={}
        if new_size:patch.update(size=size,source=box[2:])
        if serial!=self.processed or new_size or scan and self.nodes!=previous:
            self.processed=serial
            frame=cv2.resize(raw,size,interpolation=cv2.INTER_AREA) if size!=(w,h) else raw.copy()
            sx=size[0]/box[2];sy=size[1]/box[3];plain={}
            for key,original in self.nodes.items():
                node=dict(original);x,y,rw,rh=original['r']
                a,b,ww,hh=round(x*sx),round(y*sy),max(1,round(rw*sx)),max(1,round(rh*sy))
                node['r']=[a,b,ww,hh]
                region=frame[b:b+hh,a:a+ww]
                label=flat_label(region,node['name']) if node['role']=='text' and region.size else None
                if label:
                    node.update(label,paint=True)
                    region[:,:,:3]=[int(label['bg'][i:i+2],16) for i in (5,3,1)]
                elif node['paint'] and region.size:
                    sample=region[::max(1,hh//12),::max(1,ww//18),:3].reshape(-1,3)
                    color=np.median(sample,axis=0).astype('uint8')
                    node['bg']='#%02x%02x%02x'%tuple(int(v) for v in color[::-1])
                    region[:,:,:3]=color
                plain[key]=node
            self.model=plain
            tiles=[]
            for y in range(0,size[1],96):
                for x in range(0,size[0],96):
                    tile=np.ascontiguousarray(frame[y:y+96,x:x+96,:3]);hashvalue=zlib.crc32(memoryview(tile))
                    if self.hashes.get((x,y))!=hashvalue:tiles.append((x,y,hashvalue,tile))
            self.pending=sorted(tiles,key=lambda t:(t[0],t[1]) in self.hashes)
        changes={};remaining=7000
        for k,v in self.model.items():
            if self.sent_nodes.get(k)==v:continue
            weight=len(json.dumps(v,ensure_ascii=False).encode('utf8'))+24
            if changes and weight>remaining:break
            changes[k]=v;self.sent_nodes[k]=v;remaining-=weight
        if changes:patch['nodes']=changes
        gone=list(self.sent_nodes.keys()-self.model.keys())
        if gone:
            patch['remove']=gone
            for k in gone:self.sent_nodes.pop(k)
        # One small packet at a time, also when the first view has many images.
        budget=8200;encoded=[]
        while self.pending and len(encoded)<16:
            x,y,checksum,tile=self.pending[0]
            if np.all(tile==tile[0,0]):
                encoding='#%02x%02x%02x'%tuple(int(v) for v in tile[0,0,::-1])
            else:
                ok,buf=cv2.imencode('.webp',tile,[cv2.IMWRITE_WEBP_QUALITY,75])
                if not ok:raise ValueError('窗口图块编码失败')
                encoding=base64.b64encode(buf).decode('ascii')
            if encoded and len(encoding)>budget:break
            self.pending.pop(0);self.hashes[(x,y)]=checksum
            encoded.append([x,y,tile.shape[1],tile.shape[0],encoding]);budget-=len(encoding)
        if encoded:patch['tiles']=encoded
        return patch or None

    def act(self,event,current=None,click_visible=None,drag_visible=None):
        kind=event.get('kind');key=event.get('node')
        now=time.monotonic()
        fast_motion=kind in ('hover','move','scrollBy')
        if self.closed:raise ValueError('窗口已经变化')
        if not fast_motion or not self.box or now-getattr(self,'_box_at',0.0)>=.05:
            if identity(self.hwnd)!=self.ident:raise ValueError('窗口已经变化')
            if self.placement:
                with self.lock:raw=self.latest
                if raw is not None:self.box=bounds(self.hwnd,raw.shape[1],raw.shape[0])
                elif self.box:self.box=bounds(self.hwnd,*self.box[2:])
            elif self.box:
                self.box=bounds(self.hwnd,*self.box[2:])
            if not self.box:raise ValueError('窗口已经变化')
            self._box_at=now
        def check():
            if current is not None and not current():
                raise ValueError('应用窗口已经变化')
        check()
        if kind=='hover':
            if not self.drag:pixel_action(self.hwnd,self.box,event)
            return
        if kind in ('down','move','up','cancel'):
            def screen_xy(ev):
                px=ev.get('x');py=ev.get('y')
                if type(px) not in (int,float) or type(py) not in (int,float) or not (math.isfinite(px) and math.isfinite(py) and 0<=px<=1 and 0<=py<=1):
                    raise ValueError('窗口坐标无效')
                return self.box[0]+round(px*(self.box[2]-1)),self.box[1]+round(py*(self.box[3]-1))
            if kind=='down':
                self.release_drag()
                check()
                focus_window(self.hwnd,self.ident)
                check()
                # A drag may cross the desktop edge on a larger WGC surface.
                # Keep the entire gesture in the selected window's coordinate space.
                lease=getattr(getattr(self,'placement',None),'lease',None)
                if drag_visible is not None and not (lease and lease.get('oversized')):
                    sx,sy=screen_xy(event)
                    if drag_visible('down',sx,sy):
                        self.drag=('native',event['gesture'],event['x'],event['y'],drag_visible)
                        self.drag_seq=0
                        return
                check()
                target=pixel_action(self.hwnd,self.box,event)
                self.drag=(target,event['gesture'],event['x'],event['y'])
                self.drag_seq=0
            elif self.drag and self.drag[1]==event.get('gesture'):
                if self.drag[0]=='native':
                    _,gesture,x,y,handler=self.drag
                    if kind=='move':
                        seq=event.get('seq')
                        if seq is not None:
                            if type(seq) is not int or not self.drag_seq<seq<=2**53-1:return
                            self.drag_seq=seq
                        sx,sy=screen_xy(event)
                        handler('move',sx,sy)
                        self.drag=('native',gesture,event['x'],event['y'],handler)
                    else:
                        self.drag=None
                        if kind=='cancel':
                            handler('up',None,None)
                        else:
                            sx,sy=screen_xy(event)
                            handler('up',sx,sy)
                    return
                target,gesture,x,y=self.drag
                if kind=='move':
                    seq=event.get('seq')
                    if seq is not None:
                        if type(seq) is not int or not self.drag_seq<seq<=2**53-1:return
                        self.drag_seq=seq
                    pixel_action(self.hwnd,self.box,event,target)
                    self.drag=(target,gesture,event['x'],event['y'])
                else:
                    self.drag=None
                    if kind=='cancel':event={**event,'kind':'up','x':x,'y':y}
                    elif (x,y)!=(event.get('x'),event.get('y')):event={**event,'moveFinal':True}
                    pixel_action(self.hwnd,self.box,event,target)
            return
        if kind=='scrollBy':
            seq,total=event.get('seq'),event.get('total')
            previous,applied=getattr(self,'scroll_progress',(0,0))
            if type(seq) is not int or not previous<seq<=2**53-1:return
            if type(total) not in (int,float) or not math.isfinite(total) or abs(total)>=10**9:return
            delta=round(total-applied)
            if delta==0:
                self.scroll_progress=(seq,applied)
                return
            delivered=0
            completed=False
            try:
                for step in scroll_steps(delta):
                    if self.closed or (current is not None and not current()):
                        raise ValueError('应用窗口已经变化')
                    pixel_action(self.hwnd,self.box,{**event,'kind':'scroll','delta':step})
                    delivered+=step
                completed=True
            finally:
                self.scroll_progress=(seq,applied+delta if completed else applied+delivered)
                if delivered:
                    self.scanned=0;self._scroll_at=time.monotonic()
            return
        if kind=='insert' and 'draft' in event:
            draft=getattr(self,'draft_input',None)
            if draft is None:self.draft_input=draft=DraftInput()
            target=window_keyboard_target(self.hwnd)
            draft.apply(event,lambda value:window_key(self.hwnd,{**event,'text':value},target,current),target)
            self.scanned=0;return
        if kind in ('insert','key'):
            window_key(self.hwnd,event,current=current);self.scanned=0;return
        if kind in ('activate','text'):
            if not isinstance(key,str) or key not in self.nodes:raise ValueError('请等待窗口更新')
            if self.tree.activate(key,kind,event.get('value')):self.scanned=0;return
            if kind=='text':raise ValueError('软件不支持直接编辑该控件')
            x,y,w,h=self.nodes[key]['r'];event={'kind':'click','x':(x+w/2)/self.box[2],'y':(y+h/2)/self.box[3]}
        if event.get('kind') in ('click','right'):
            check()
            focus_window(self.hwnd,self.ident)
            check()
        if event.get('kind') in ('click','right') and click_visible is not None:
            # Chromium menus depend on the real Windows pointer sequence.
            # Prefer native input only while the click still hits this app.
            pixel_action(self.hwnd,self.box,event,click_visible=click_visible)
        else:
            pixel_action(self.hwnd,self.box,event)
        self.scanned=0

    def release_drag(self):
        drag,self.drag=self.drag,None
        if not drag:return
        if drag[0]=='native':
            with contextlib.suppress(OSError,ValueError):
                drag[4]('up',None,None)
            return
        if self.box and identity(self.hwnd)==self.ident:
            target,_,x,y=drag
            with contextlib.suppress(OSError,ValueError):
                pixel_action(self.hwnd,self.box,{'kind':'up','x':x,'y':y},target)

def blank_preview(pixels):
    # Sparse inspection of a transition frame only. A white document is
    # legitimate, so never reject it permanently or inspect full frames.
    if not isinstance(pixels,np.ndarray) or pixels.ndim!=3 or min(pixels.shape[:2])<48:return False
    h,w=pixels.shape[:2]
    sample=pixels[h//12:-h//14:max(1,h//64),w//20:-w//20:max(1,w//64)]
    transparent=pixels.shape[2]==4 and not sample.any()
    return transparent or np.mean(sample[:,:,:3].min(axis=2)>=242)>.997

def request_paint(hwnd,ident):
    try:
        from window_controls import repaint_window
        return repaint_window(hwnd,ident)
    except (ImportError,AttributeError,ValueError,OSError):
        return False

def open_selected_window(hwnd, ident, placement, wake, current):
    # A mode change and application redraw can take several seconds on an
    # idle GPU. Share one bounded budget across attempts, never wait it out
    # if the user has left, locked the session or chosen another window.
    deadline=time.monotonic()+6.5
    def check():
        if not current():raise ValueError('已取消切换窗口')
        if identity(hwnd)!=ident:raise ValueError('应用窗口已经关闭')
    def ready(source, wait):
        until=min(deadline,time.monotonic()+wait)
        while True:
            check()
            if source.closed:return False
            left=until-time.monotonic()
            if source.first.wait(max(0,min(.12,left))):break
            if time.monotonic()>=until:return False
        check()
        if source.closed or source.latest is None:return False
        if not placement or not blank_preview(source.latest):return True
        request_paint(hwnd,ident)
        until=min(deadline,time.monotonic()+.4)
        while time.monotonic()<until and not source.closed:
            check()
            if not blank_preview(source.latest):break
            time.sleep(.04)
        check()
        return not source.closed and source.latest is not None

    check()
    source=WindowSource(hwnd,ident,placement,wake)
    try:
        if ready(source,.35):return source
        check()
        if not source.closed:
            request_paint(hwnd,ident)
            if ready(source,.65):return source
            check()
        if not source.closed:
            reveal_window(hwnd,ident)
            if ready(source,1.3):return source
            check()
        # Keep the placement across capture replacement. Do not substitute
        # the desktop (even cropped) or another window with a matching title.
        source.placement=None
        source.close()
        check()
        source=WindowSource(hwnd,ident,placement,wake,compatible=True)
        if ready(source,.45):return source
        check()
        if not source.closed:
            request_paint(hwnd,ident)
            if ready(source,deadline-time.monotonic()):return source
        check()
        raise ValueError('Windows 未提供此窗口的画面')
    except BaseException:
        source.close()
        raise

class WindowSession:
    def __init__(self,desktop):
        import comtypes, ctypes
        def init_worker():
            comtypes.CoInitialize()
            with contextlib.suppress(Exception):
                setter=ctypes.windll.user32.SetThreadDpiAwarenessContext
                setter.argtypes=[ctypes.c_void_p];setter.restype=ctypes.c_void_p
                setter(ctypes.c_void_p(-4))
        self.desktop=desktop;self.pool=concurrent.futures.ThreadPoolExecutor(max_workers=1,thread_name_prefix='WindowUI',initializer=init_worker)
        self.source=None;self.active=False;self.channel=None;self.epoch=0;self.token='';self.seq=0;self.consumed=0
        self.task=None;self.jobs=set();self.busy=False;self.disposed=False;self.separate=False;self.render_target=None
        self.stream=getattr(desktop.track,'window_frames',None)
        self._last_tile_at=-math.inf
        self.pending_motion=None
        self.pending_scroll=None
        self.scroll_received=0
        self.hover_received=0
        self.motion_job=None
        self.keyboard_owner=desktop.session_id+'/window'
        self.keyboard_epoch=0
        self.keyboard_jobs=set()
        self.keyboard_reset=None
        self.ime_enabled=False
        self.ime_task=None
        self.ime_until=0
        self.ime_display=None
        self.ime_revision=0

    async def run(self,func,*args):
        return await asyncio.get_running_loop().run_in_executor(self.pool,func,*args)

    def private_workspace(self):
        desktop=self.desktop
        owner=getattr(desktop,'owner',None)
        return (self._allowed() and getattr(owner,'wifi_readonly',True) is False
                and getattr(owner,'wifi_closed_lid',lambda:False)() is True
                and not getattr(desktop,'extended_active',False)
                and not any(s is not desktop and not s.closed for s in getattr(owner,'sessions',())))

    def window_tier(self):
        tier=getattr(self.desktop,'quiet_quality',None)
        if (tier in ('576','1080','1440') and getattr(self.desktop,'_quiet_2k_channel',None) is not None
                and self.private_workspace()):
            return tier
        return None

    def allow_window_2k(self):
        # Neither winFit parameters nor stored settings authorize a mode switch.
        return self.window_tier()=='1440'

    def allow_reading(self, channel):
        d=self.desktop
        return (channel is not None and channel is getattr(d,'primary_input',None)
                and channel.label=='input' and channel.ordered and channel.readyState=='open'
                and not d.closed and not d.input_retired and d.quiet_transport_ready()
                and getattr(d.owner.quiet_power,'mode',None)=='fake_off'
                and d.quiet_quality=='480' and self.private_workspace())

    def profile_changed(self):
        # The ordered input channel may change quality with a picker open.
        # Re-fit on the existing window worker, including when ICE drops.
        src=self.source
        place=getattr(src,'placement',None)
        params=getattr(place,'last_fit',None)
        if not params or self.disposed:return
        epoch=self.epoch
        def apply():
            if self.source is not src or self.epoch!=epoch or not self._allowed():return
            try:
                self.fit_owned(place,place.last_fit)
                if self.stream:self.stream.wake()
            except (ValueError,RuntimeError,OSError):
                place.mode_note='应用窗口尺寸变化，请重新选择'
        self.pool.submit(apply)

    def fit_owned(self,placement,event):
        placement.last_fit={k:event.get(k) for k in ('width','height','quality','fps','phone','matchAspect','browserFit','windowZoom') if k in event}
        placement.quiet_fit=self.quiet_quality is not None
        placement.quiet_fps=getattr(self.desktop,'quiet_fps',15) if placement.quiet_fit else None
        placement.allow_2k=self.allow_window_2k
        placement.allow_1k=lambda:self.window_tier()=='576'
        placement.allow_1080=lambda:self.window_tier()=='1080'
        placement.browser_fit=event.get('browserFit') is True
        placement.window_pixels=getattr(self.desktop,'quiet_window_pixels',False) is True
        zoom=event.get('windowZoom')
        placement.pixel_zoom=zoom if type(zoom) is int and 100<=zoom<=200 else 100
        self.fit_window(placement,event)

    @staticmethod
    def fit_window(placement,event):
        from window_viewport import DEFAULT_WINDOW_FPS, DEFAULT_WINDOW_QUALITY
        placement.resize(event.get('width'), event.get('height'), event.get('quality', DEFAULT_WINDOW_QUALITY),
                         fps=event.get('fps', DEFAULT_WINDOW_FPS),
                         match_aspect=event.get('matchAspect') is True or event.get('phone') is True)

    @staticmethod
    def workspace(placement):
        if placement is None:
            return {}
        return {'monitor':placement.output,'monitorSize':placement.monitor_size,
                'windowSize':placement.fitted_window_size,'fitOwner':placement.fit_owner,
                'targetFps':placement.target_fps,'modeNote':getattr(placement,'mode_note','')}

    @property
    def quiet_quality(self):
        # Legacy tile-only clients can omit wifiSharedWindow, in which case
        # only the desktop session carries the connection's authorization.
        if self.stream is not None:
            return getattr(self.stream,'quiet_quality',None)
        return getattr(self.desktop,'quiet_quality',None)

    def output_info(self, source, *, fitting=False):
        placement=source.placement
        result=self.workspace(placement)
        quiet=self.quiet_quality
        if quiet is not None:
            from window_viewport import QUIET_WINDOW_FPS
            rate=getattr(self.desktop,'quiet_fps',QUIET_WINDOW_FPS)
            result['targetFps']=min(result.get('targetFps',rate),rate)
        if fitting and quiet is None:
            return result
        if placement is None and quiet is None:
            return dict(result,size=None)
        # windowSize and monitorSize continue to describe the physical
        # layout. size is the rendition the receiver should expect.
        dimensions=result.get('windowSize') if fitting else None
        if not dimensions:
            with source.lock:
                if source.latest is None:
                    raise ValueError('应用窗口已经变化')
                height,width=source.latest.shape[:2]
        else:
            width,height=dimensions
        if placement is not None:
            from window_viewport import rendition_size
            result['size']=rendition_size(width,height,placement.quality,quiet_quality=quiet)
        else:
            result['size']=tile_size(width,height,quiet)
        return result

    def _allowed(self):
        return not getattr(self, 'disposed', False) and desktop_control_allowed(getattr(self, 'desktop', None))

    def act_current(self,source,epoch,event):
        def current():
            return self.epoch==epoch and self.source is source and self._allowed()
        if not current():raise ValueError('应用窗口已经变化')
        if event.get('kind')=='keyState':
            if event['_keyboardEpoch']!=self.keyboard_epoch:return
            if event.get('down') is True and time.monotonic()-event['_arrived']>.5:
                self.desktop.input.release_owner(self.keyboard_owner,forget=False)
                raise ValueError('按键排队超时，请重新键入')
            def check_focus():
                if not current() or event['_keyboardEpoch']!=self.keyboard_epoch or source.closed or identity(source.hwnd)!=source.ident:
                    raise ValueError('应用窗口已经变化')
                window_keyboard_target(source.hwnd)
            self.desktop.input.apply_window_key(event,self.keyboard_owner,check_focus)
            return
        if event.get('kind')=='imeClick':
            self.click_candidate(source,event,current)
            return
        # scrollBy totals are merged to the newest one while queued, but an
        # already expired gesture must not be replayed after a slow worker.
        if '_arrived' in event and time.monotonic()-event['_arrived']>(.45 if event.get('kind')=='move' else .25):return
        kind=event.get('kind')
        if kind in ('click','right'):
            btn=2 if kind=='right' else 0
            source.act(event,current,lambda x,y:self.desktop.input.click_visible_window(source.hwnd,x,y,current,button=btn))
        elif kind in ('down','move','up','cancel') and hasattr(self.desktop.input,'start_visible_drag'):
            def drag_visible(phase,x,y):
                if phase=='down':return self.desktop.input.start_visible_drag(source.hwnd,x,y,current)
                if phase=='move':return self.desktop.input.move_visible_drag(source.hwnd,x,y,current)
                return self.desktop.input.end_visible_drag(source.hwnd,x,y)
            source.act(event,current,drag_visible=drag_visible)
        else:source.act(event,current)

    @staticmethod
    def ime_box(source):
        with source.lock:
            pixels=source.latest
        return bounds(source.hwnd,pixels.shape[1],pixels.shape[0]) if pixels is not None else None

    def click_candidate(self,source,event,current):
        from window_ime import candidate_window
        display=self.ime_display
        x,y=event.get('x'),event.get('y')
        if (not display or event.get('revision')!=display[0] or
                any(type(n) not in (int,float) or not 0<=n<=1 for n in (x,y))):
            raise ValueError('输入法候选已更新')
        candidate=candidate_window(source.hwnd,source.ident,self.ime_box(source))
        if candidate!=display[1]:
            raise ValueError('输入法候选已更新')
        cx,cy,width,height=candidate[2]
        def still_focused():
            return current() and candidate_window(source.hwnd,source.ident,self.ime_box(source))==candidate
        if not self.desktop.input.click_visible_window(candidate[0],cx+round(x*(width-1)),cy+round(y*(height-1)),still_focused):
            raise ValueError('请用数字键或空格选字')

    def schedule_ime(self):
        if not self.ime_enabled:return
        self.ime_until=time.monotonic()+2.5
        if self.ime_task is None or self.ime_task.done():
            self.ime_task=asyncio.create_task(self.watch_ime(self.epoch,self.source,self.channel,self.token))

    async def watch_ime(self,epoch,source,channel,token):
        from window_ime import CandidateCapture
        popup=CandidateCapture()
        pending=None
        def message(**fields):
            if not self._allowed():return
            channel.send(json.dumps({'type':'windowIme','window':token,**fields},separators=(',',':')))
        def read():
            if not self._allowed() or source.closed or identity(source.hwnd)!=source.ident:return None,None
            return popup.read(source.hwnd,source.ident,self.ime_box(source))
        try:
            while epoch==self.epoch and channel.readyState=='open' and self._allowed():
                if self.ime_display is None and time.monotonic()>self.ime_until:break
                candidate,image=await asyncio.to_thread(read)
                if epoch!=self.epoch or channel.readyState!='open' or not self._allowed():break
                if candidate is None:
                    pending=None
                    if self.ime_display is not None:
                        self.ime_display=None
                        message(hidden=True)
                elif identity(source.hwnd)==source.ident:
                    if image:pending=(candidate,image)
                    if pending and pending[0]==candidate and getattr(channel,'bufferedAmount',0)<2048:
                        self.ime_revision+=1
                        self.ime_display=(self.ime_revision,candidate)
                        message(revision=self.ime_revision,**pending[1])
                        pending=None
                await asyncio.sleep(.085)
        except (OSError,RuntimeError,ValueError):
            if epoch==self.epoch and channel.readyState=='open' and self.ime_display is not None:
                self.ime_display=None
                message(hidden=True)
        finally:
            await asyncio.to_thread(popup.close)

    def reset_keyboard(self):
        self.keyboard_epoch+=1
        if self.keyboard_reset is None or self.keyboard_reset.done():
            self.keyboard_reset=self.pool.submit(self.desktop.input.release_owner,self.keyboard_owner,False)

    def queue_scroll(self,event):
        """Keep only the newest cumulative scroll total; False when it is invalid."""
        seq,total=event.get('seq'),event.get('total')
        if type(seq) is not int or not getattr(self,'scroll_received',0)<seq<=2**53-1:return True
        if type(total) not in (int,float) or not math.isfinite(total) or abs(total)>=10**9:return False
        self.scroll_received=seq
        self.pending_scroll={**event,'_arrived':time.monotonic()}
        job=getattr(self,'motion_job',None)
        if job is None or job.done():
            self.motion_job=asyncio.create_task(self.apply_motion(self.epoch))
        return True

    def send(self,value):
        if not self._allowed():return
        target=self.render_target or self.channel
        if target and target.readyState=='open':target.send(json.dumps(value,ensure_ascii=False,separators=(',',':')))

    def _close_source(self,source):
        if not self.disposed:
            try:
                self.pool.submit(source.close)
                return
            except RuntimeError:
                pass
        threading.Thread(target=source.close,name='WindowClose',daemon=True).start()

    def detach(self):
        self.epoch+=1;self.active=False;self.token='';self.render_target=None
        self.ime_enabled=False;self.ime_display=None;self.ime_task=None;self.ime_until=0
        if self.task:self.task.cancel();self.task=None
        if self.stream:
            track = getattr(self.desktop, 'track', None)
            if track is not None:
                track.set_window_source(None)
            else:
                self.stream.attach(None)
        self.pending_motion=None
        self.pending_scroll=None
        self.scroll_received=0
        self.hover_received=0
        clear_scroll_target_cache()
        if self.motion_job:self.motion_job.cancel();self.motion_job=None
        source,self.source=self.source,None
        if source:
            if not self.disposed:
                self.reset_keyboard()
            self._close_source(source)

    def close(self):
        if self.disposed:return
        self.detach()
        for job in self.jobs|self.keyboard_jobs:job.cancel()
        self.pool.submit(self.desktop.input.release_owner,self.keyboard_owner)
        self.disposed=True;self.pool.shutdown(wait=False)

    def ended(self,reason=''):
        if self._allowed() and self.channel and self.channel.readyState=='open':
            message={'type':'windowDelta','window':self.token,'ended':True}
            if isinstance(reason,str) and reason:
                message['reason']=reason[:160]
            self.channel.send(json.dumps(message,ensure_ascii=False,separators=(',',':')))
        self.detach()
        if self._allowed():self.desktop.set_video_enabled(True)

    async def watch_native(self,epoch):
        source=self.source
        def current():
            return (epoch==self.epoch and source is not None and self.source is source
                    and self.channel.readyState=='open' and self._allowed())
        def recover(serial,renew):
            if not current() or source.closed or source.serial!=serial:return
            if renew:source.renew_capture()
            elif identity(source.hwnd)==source.ident:request_paint(source.hwnd,source.ident)
        start=time.perf_counter()
        check_blank=start+.7
        paint_at=start+1.6
        renew_at=start+3.6
        retry_gap=5
        last_renew_serial=None
        while current():
            if source.closed:
                self.ended();return
            now=time.perf_counter()
            if isinstance(source,WindowSource):
                with source.lock:serial,captured,image=source.serial,source.captured,source.latest
                age=now-captured
                # New receiver frames may all contain the same old WGC image.
                # Only sustained source activity resets the idle retry backoff.
                if last_renew_serial is not None and serial-last_renew_serial>=4:
                    last_renew_serial=None
                    retry_gap=5
                    renew_at=now
                    paint_at=now
                blank=now>=check_blank and blank_preview(image)
                if now>=check_blank:check_blank=math.inf
                del image
                renew=blank or (age>=3.6 and now>=renew_at)
                if renew or (age>=1.6 and now>=paint_at):
                    paint_at=now+(4 if renew else 5)
                    if renew:
                        last_renew_serial=serial
                        renew_at=now+retry_gap
                        retry_gap=min(30,retry_gap*2)
                    # Only touch this HWND on its own serial worker. A
                    # transient Win32 error must not terminate the watcher.
                    try:await self.run(recover,serial,renew)
                    except (OSError,ValueError,RuntimeError):pass
            await asyncio.sleep(.4)
        if epoch==self.epoch and self.source is not None:
            self.detach()

    async def apply_motion(self,epoch):
        while epoch==self.epoch and self._allowed() and (getattr(self,'pending_motion',None) is not None or getattr(self,'pending_scroll',None) is not None):
            move,self.pending_motion=getattr(self,'pending_motion',None),None
            scroll,self.pending_scroll=getattr(self,'pending_scroll',None),None
            for event in (move,scroll):
                if event is None or epoch!=self.epoch:continue
                # Age is measured from dispatch to the worker, so the newest
                # merged total survives queue time but a slow worker drops it.
                if event is scroll:event={**event,'_arrived':time.monotonic()}
                try:await self.run(self.act_current,self.source,epoch,event)
                except (OSError,ValueError):continue

    async def push(self,epoch):
        try:
            if self.separate:
                for _ in range(12):
                    candidate=getattr(self.desktop,'window_render',None)
                    if epoch!=self.epoch or not self._allowed():return
                    if candidate and candidate.readyState=='open':self.render_target=candidate;break
                    await asyncio.sleep(.05)
            target=self.render_target or self.channel
            while epoch==self.epoch and self.source and self.channel.readyState=='open' and self._allowed():
                diff=None
                if self.seq-self.consumed<2 and self.channel.bufferedAmount<4096 and target.bufferedAmount<8192:
                    source=self.source
                    quiet=self.quiet_quality
                    revision=getattr(self.desktop,'quiet_revision',0)
                    clock=getattr(self.stream,'clock',time.perf_counter)
                    if quiet is not None:
                        from window_viewport import QUIET_WINDOW_FPS
                        previous=getattr(self.stream,'last_output_at',self._last_tile_at)
                        rate=getattr(self.desktop,'quiet_fps',QUIET_WINDOW_FPS)
                        placement=getattr(source,'placement',None)
                        rate=min(rate,getattr(placement,'target_fps',rate))
                        delay=previous+1/max(1,rate)-clock()
                        if delay>0:
                            await asyncio.sleep(delay)
                            continue
                    # A fast downgrade followed by another upgrade can finish
                    # at the same dimensions with different in-flight tiles.
                    if revision!=getattr(self,'_tile_revision',revision):source.size=None
                    self._tile_revision=revision
                    diff=await self.run(source.changes,quiet)
                    if epoch!=self.epoch or not self._allowed():return
                    if quiet!=self.quiet_quality or revision!=getattr(self.desktop,'quiet_revision',0):
                        # A worker may finish encoding after a downgrade.
                        # Rebuild even unchanged tiles with the new dimensions.
                        source.size=None
                        continue
                    if diff:
                        initial_tiles=source.size and ((source.size[0]+95)//96)*((source.size[1]+95)//96)
                        self.seq+=1
                        self.send({'type':'windowDelta','window':self.token,'seq':self.seq,
                                   'quietRevision':revision,'moreTiles':len(source.hashes)<initial_tiles,**diff})
                        self._last_tile_at=clock()
                        if self.stream is not None:self.stream.last_output_at=self._last_tile_at
                        if quiet is not None:continue
                await asyncio.sleep(.025 if diff or self.seq>self.consumed else .075)
        except asyncio.CancelledError:raise
        except Exception:
            if epoch==self.epoch:self.ended()

    def dispatch(self,event,channel):
        verb=event.get('type')
        if not self._allowed():return True
        if verb=='winMotion':
            if not self.disposed and self.source and event.get('window')==self.token and channel.label in ('input','pointer'):
                if event.get('kind')=='scrollBy':
                    self.queue_scroll(event)
                elif event.get('kind')=='hover':
                    seq=event.get('seq')
                    if type(seq) is not int or not self.hover_received<seq<=2**53-1:return True
                    self.hover_received=seq
                    if not self.pending_motion or self.pending_motion.get('kind')=='hover':
                        self.pending_motion={**event,'_arrived':time.monotonic()}
                else:
                    seq=event.get('seq')
                    queued=self.pending_motion
                    if queued and event.get('gesture')==queued.get('gesture') and type(seq) is int and type(queued.get('seq')) is int and seq<=queued['seq']:
                        return True
                    self.pending_motion={**event,'kind':'move','_arrived':time.monotonic()}
                if self.motion_job is None or self.motion_job.done():
                    self.motion_job=asyncio.create_task(self.apply_motion(self.epoch))
            return True
        if verb not in ('winList','winSelect','winEnd','winAct','winConsumed','winFit','winRefresh'):return False
        if channel.label!='input' or self.disposed:return True
        if verb=='winConsumed':
            n=event.get('seq')
            if channel is self.channel and event.get('window')==self.token and type(n) is int:
                if n==0 and self.source and not self.task:
                    if self.source.placement:
                        self.desktop.track.set_window_source(self.source)
                        sender=self.desktop.video_sender
                        sender._encoded_pipeline.invalidate()
                        self.stream.request_refresh(self.source)
                        self.desktop.set_video_enabled(False)
                        self.task=asyncio.create_task(self.watch_native(self.epoch))
                    else:self.task=asyncio.create_task(self.push(self.epoch))
                if self.consumed<n<=self.seq:self.consumed=n
            return True
        req=event.get('id')
        if not isinstance(req,str) or not 1<=len(req)<=64:return True
        def reply(**fields):
            if self._allowed() and channel.readyState=='open':channel.send(json.dumps({'type':'appsReply','id':req,**fields},ensure_ascii=False,separators=(',',':')))
        if verb=='winRefresh':
            source=self.source
            if channel is not self.channel or event.get('window')!=self.token or not source or not source.placement or not self.stream.request_refresh(source):
                reply(error='窗口画面已切换，请重新选择应用')
            else:
                if isinstance(source,WindowSource) and time.monotonic()>=getattr(self,'next_paint',0):
                    self.next_paint=time.monotonic()+1
                    def paint_current():
                        if self.source is source and not source.closed and self._allowed():
                            request_paint(source.hwnd,source.ident)
                    self.pool.submit(paint_current)
                if event.get('reveal') is True and getattr(self,'revealed_epoch',None)!=self.epoch:
                    epoch=self.revealed_epoch=self.epoch
                    def reveal_current():
                        if self.epoch==epoch and self.source is source and not source.closed and self._allowed():
                            reveal_window(source.hwnd,source.ident)
                    self.pool.submit(reveal_current)
                profile=self.stream.expected_profile() if hasattr(self.stream,'expected_profile') else None
                reply(ok=True,**({'size':profile[:2]} if profile else {}))
            return True
        kind=event.get('kind') if verb=='winAct' else None
        if kind=='scrollBy':
            # The final cumulative total must never be refused because older
            # window jobs are queued: coalesce it with the newest pending total.
            if channel is not self.channel or event.get('window')!=self.token or self.source is None:
                reply(error='应用窗口已经变化')
            elif self.queue_scroll(event):
                # Reliable totals must be awaitable by callers gathering self.jobs,
                # whether motion_job was just created or already running.
                job=self.motion_job
                if job is not None and job not in self.jobs:
                    self.jobs.add(job);job.add_done_callback(self.jobs.discard)
                reply(ok=True)
            else:reply(error='滚动量无效')
            return True
        keyboard=kind in ('keyState','releaseKeys')
        jobs=self.keyboard_jobs if keyboard else self.jobs
        if keyboard:
            if channel is not self.channel or not self.source or event.get('window')!=self.token:
                reply(error='应用窗口已经变化');return True
            if kind=='releaseKeys':
                self.reset_keyboard();reply(ok=True);return True
            if len(jobs)>=24:
                self.reset_keyboard()
                reply(error='按键排队超时，请重新键入');return True
            event={**event,'_arrived':time.monotonic(),'_keyboardEpoch':self.keyboard_epoch}
        if kind=='scrollBy':
            event={**event,'_arrived':time.monotonic()}
        release=kind in ('up','cancel')
        # Reserve space for an in-flight drag to release even when the
        # window worker is processing text and other window requests.
        # Returning to the desktop invalidates queued window actions. Never
        # reject it behind the obsolete work the viewer is trying to stop.
        if verb!='winEnd' and not keyboard and len(jobs)>=(8 if release else 6):reply(error='请等待上一次窗口操作');return True
        async def handle():
            try:
                if not self._allowed():return
                if verb=='winList':
                    options=await self.run(windows);reply(items=[{'key':k,'name':v[2]} for k,v in options.items()]);return
                if verb=='winEnd':
                    anchor=event.get('anchor')
                    if isinstance(anchor,dict):
                        self.desktop.input.submit({'type':'relativeAnchor','_owner':self.desktop.session_id,
                                                   'seq':anchor.get('seq'),'totalX':anchor.get('totalX'),'totalY':anchor.get('totalY')})
                    self.detach()
                    resume=event.get('resume') is not False
                    self.desktop.set_video_enabled(resume)
                    track=getattr(self.desktop,'track',None)
                    size=[getattr(track,'width',0),getattr(track,'height',0)]
                    reply(ok=True,**({'desktopSize':size} if resume and all(size) else {}));return
                if verb in ('winAct','winFit'):
                    if event.get('window')!=self.token or self.source is None:raise ValueError('应用窗口已经变化')
                    if verb=='winAct':
                        epoch=self.epoch
                        await self.run(self.act_current,self.source,epoch,event)
                        reply(ok=True)
                        if self._allowed() and epoch==self.epoch and (kind in ('click','down','imeClick') or kind=='keyState' and event.get('down') is True):
                            self.schedule_ime()
                        return
                    source=self.source;epoch=self.epoch;placement=source.placement
                    if not placement:raise ValueError('此窗口使用原窗口尺寸')
                    def fit_current():
                        if epoch!=self.epoch or source is not self.source or not self._allowed():raise ValueError('应用窗口已经变化')
                        self.fit_owned(placement,event)
                    await self.run(fit_current)
                    if epoch!=self.epoch or source is not self.source or not self._allowed():raise ValueError('应用窗口已经变化')
                    self.stream.wake()
                    reply(ok=True,**self.output_info(source,fitting=True));return
                if self.busy:raise ValueError('正在切换窗口')
                replacement=event.get('replaceWindow')
                if replacement is not None and (replacement!=self.token or channel is not self.channel or not self.source):
                    raise ValueError('应用窗口已经变化')
                self.busy=True
                try:
                    if replacement is None:self.detach()
                    epoch=self.epoch
                    native=self.stream is not None and event.get('renderProtocol')==3
                    def current():
                        return epoch==self.epoch and self._allowed()
                    def select():
                        if not current():raise ValueError('已取消切换窗口')
                        found=windows().get(event.get('key'))
                        if not found:raise ValueError('应用窗口已经关闭')
                        hwnd,ident,name=found
                        placement=None
                        if native:
                            from window_viewport import WindowPlacement
                            owner=getattr(self.desktop,'owner',None)
                            placement=WindowPlacement(hwnd,ident,access_allowed=lambda:owner_control_allowed(owner))
                        try:
                            if not current():raise ValueError('已取消切换窗口')
                            restore_if_minimized(hwnd)
                            if not current():raise ValueError('已取消切换窗口')
                            if placement:
                                placement.initial_high=self.window_tier()
                                # One explicit selection, never a fit, page reload or restored window.
                                if (event.get('mobileRead') is True and event.get('phone') is True
                                        and event.get('focus') is True and self.allow_reading(channel)):
                                    placement.allow_reading=lambda:self.allow_reading(channel)
                                elif event.get('browserFit') is True and event.get('focus') is True:
                                    # Only a selected app may keep its browser-sized layout at 480p.
                                    placement.allow_layout=lambda:self.allow_reading(channel)
                                self.fit_owned(placement,event)
                            if not current():raise ValueError('已取消切换窗口')
                            if event.get('focus') is True:focus_window(hwnd,ident)
                            src=open_selected_window(hwnd,ident,placement,self.stream.wake if placement else None,current)
                        except BaseException:
                            if placement:placement.close()
                            raise
                        if not current():src.close();raise ValueError('已取消切换窗口')
                        return src,name
                    pending=asyncio.ensure_future(self.run(select))
                    try:
                        src,name=await asyncio.shield(pending)
                    except BaseException:
                        def cleanup_late(fut):
                            if fut.cancelled():return
                            try:late_src,_=fut.result()
                            except BaseException:return
                            self._close_source(late_src)
                        pending.add_done_callback(cleanup_late)
                        raise
                    if not current():
                        self._close_source(src)
                        return
                    if replacement is not None:
                        self.detach()
                        epoch=self.epoch
                    self.source=src;self.channel=channel;self.active=True;self.token=secrets.token_hex(8);self.seq=self.consumed=0
                    if native and (replacement is not None or getattr(src.placement,'initial_high',None)!=self.window_tier()):
                        self.profile_changed()
                    self.separate=event.get('renderProtocol')==2
                    self.ime_enabled=event.get('ime') is True
                    if not native:self.desktop.set_video_enabled(False)
                    reply(window=self.token,name=name,video='shared' if native else False,
                          refresh=native,heartbeat=bool(native and getattr(self.stream,'heartbeat_interval',None)),
                          **self.output_info(src))
                    if not self.separate and not native:self.task=asyncio.create_task(self.push(epoch))
                finally:self.busy=False
            except ValueError as err:reply(error=str(err))
            except Exception:reply(error='Windows 无法完成窗口操作')
        job=asyncio.create_task(handle());jobs.add(job);job.add_done_callback(jobs.discard);return True
