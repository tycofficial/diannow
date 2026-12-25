"""Window-local Windows UI Automation tree. All COM objects stay on one worker."""
import ctypes as c
from ctypes import wintypes as w
import hashlib
import math
import time

import comtypes
from comtypes.client import CreateObject, GetModule

user=c.windll.user32
user.ChildWindowFromPointEx.argtypes=[w.HWND,w.POINT,w.UINT]
user.ChildWindowFromPointEx.restype=w.HWND
user.GetForegroundWindow.restype=w.HWND
user.SetForegroundWindow.argtypes=[w.HWND];user.SetForegroundWindow.restype=w.BOOL
user.GetAncestor.argtypes=[w.HWND,w.UINT];user.GetAncestor.restype=w.HWND
user.WindowFromPoint.argtypes=[w.POINT];user.WindowFromPoint.restype=w.HWND
user.GetWindow.argtypes=[w.HWND,w.UINT];user.GetWindow.restype=w.HWND
user.SetWindowPos.argtypes=[w.HWND,w.HWND,c.c_int,c.c_int,c.c_int,c.c_int,w.UINT]
user.BringWindowToTop.argtypes=[w.HWND];user.BringWindowToTop.restype=w.BOOL
user.AttachThreadInput.argtypes=[w.DWORD,w.DWORD,w.BOOL];user.AttachThreadInput.restype=w.BOOL
user.SendMessageTimeoutW.argtypes=[w.HWND,w.UINT,w.WPARAM,w.LPARAM,w.UINT,w.UINT,c.POINTER(c.c_size_t)]
user.PostMessageW.argtypes=[w.HWND,w.UINT,w.WPARAM,w.LPARAM];user.PostMessageW.restype=w.BOOL
enumproc=c.WINFUNCTYPE(w.BOOL,w.HWND,w.LPARAM)
roles={50000:'button',50002:'check',50003:'combo',50004:'edit',50007:'listitem',50011:'menuitem',
       50013:'radio',50019:'tab',50020:'text',50024:'treeitem',50031:'splitbutton',50035:'headeritem'}

def identity(hwnd):
    pid=w.DWORD();tid=user.GetWindowThreadProcessId(hwnd,c.byref(pid))
    return pid.value,tid

def title(hwnd):
    text=c.create_unicode_buffer(256);user.GetWindowTextW(hwnd,text,256);return text.value

def classname(hwnd):
    get_class=getattr(user,'GetClassNameW',None)
    if not get_class or not hwnd:return ''
    buf=c.create_unicode_buffer(128);get_class(hwnd,buf,128);return buf.value

def windows():
    found={}
    @enumproc
    def visit(hwnd,_):
        if not user.IsWindowVisible(hwnd) or user.GetWindowLongW(hwnd,-20)&0x80:return True
        if classname(hwnd) in ('Progman','WorkerW','Shell_TrayWnd','Shell_SecondaryTrayWnd'):return True
        cloaked=w.DWORD()
        if c.windll.dwmapi.DwmGetWindowAttribute(hwnd,14,c.byref(cloaked),4)==0 and cloaked.value:return True
        name=title(hwnd);ident=identity(hwnd)
        if name and ident[0]:
            key=hashlib.sha256(f'{hwnd}:{ident}:{classname(hwnd)}'.encode()).hexdigest()[:20]
            found[key]=(hwnd,ident,name)
        return len(found)<100
    user.EnumWindows(visit,0);return found

def bounds(hwnd,width,height):
    win=w.RECT();ext=w.RECT()
    if not user.GetWindowRect(hwnd,c.byref(win)):raise ValueError('窗口已关闭')
    options=[win]
    if c.windll.dwmapi.DwmGetWindowAttribute(hwnd,9,c.byref(ext),c.sizeof(ext))==0:options.append(ext)
    r=min(options,key=lambda r:abs(r.right-r.left-width)+abs(r.bottom-r.top-height))
    return r.left,r.top,max(1,r.right-r.left),max(1,r.bottom-r.top)

def restore_if_minimized(hwnd):
    if user.IsIconic(hwnd):user.ShowWindowAsync(hwnd,9)

def focus_window(hwnd, expected_identity):
    if identity(hwnd)!=expected_identity:
        raise ValueError('应用窗口已经关闭')
    fg=user.GetForegroundWindow()
    if fg and user.GetAncestor(fg,2)==hwnd:
        return True
    restore_if_minimized(hwnd)
    # Raise the selected window synchronously above sibling non-topmost apps on
    # the shared 4K workspace before activating so native clicks hit it cleanly.
    user.SetWindowPos(hwnd,None,0,0,0,0,0x0001|0x0002|0x0040)
    user.SetForegroundWindow(hwnd)
    fg=user.GetForegroundWindow()
    if fg and user.GetAncestor(fg,2)==hwnd:
        return True
    # Background hosts can hit Windows' foreground lock. Briefly pair thread
    # input queues only when the target thread is different and non-elevated.
    fg_tid=user.GetWindowThreadProcessId(fg,None) if fg else 0
    target_tid=expected_identity[1]
    if fg_tid and target_tid and fg_tid!=target_tid:
        attached=bool(user.AttachThreadInput(fg_tid,target_tid,True))
        try:
            user.BringWindowToTop(hwnd)
            user.SetForegroundWindow(hwnd)
        finally:
            if attached:user.AttachThreadInput(fg_tid,target_tid,False)
    fg=user.GetForegroundWindow()
    return bool(fg and user.GetAncestor(fg,2)==hwnd)

def repaint_window(hwnd, expected_identity):
    # Queue WM_PAINT for this window and its children. No keyboard focus,
    # z-order change, simulated input, screen wake or synchronous paint.
    if not hwnd or not expected_identity[0] or identity(hwnd)!=expected_identity or user.IsIconic(hwnd):
        return False
    return bool(user.RedrawWindow(w.HWND(hwnd),None,None,0x0001|0x0080))

def reveal_window(hwnd, expected_identity):
    if identity(hwnd)!=expected_identity:
        raise ValueError('应用窗口已经关闭')
    # Bring the chosen window forward synchronously without making it
    # permanently topmost or transferring the current keyboard focus.
    flags=0x0001|0x0002|0x0010|0x0200
    return bool(user.SetWindowPos(hwnd,None,0,0,0,0,flags))

class ControlTree:
    def __init__(self):
        # UIA and WGC must describe the same physical pixels at 125–200% DPI.
        user.SetThreadDpiAwarenessContext(c.c_void_p(-4))
        self.types=GetModule('UIAutomationCore.dll')
        self.api=CreateObject(self.types.CUIAutomation,interface=self.types.IUIAutomation)
        self.entries={}

    def scan(self,hwnd,box):
        left,top,width,height=box;root=self.api.ElementFromHandle(hwnd)
        walker=self.api.ControlViewWalker;queue=[(root,0)];items={};entries={}
        # A bounded traversal prevents documents and very large accessibility trees
        # from filling the input channel. Unrepresented content remains in tiles.
        for el,depth in queue:
            try:
                role=roles.get(el.CurrentControlType);password=bool(el.CurrentIsPassword)
                if el.CurrentIsOffscreen:continue
                if depth and role and not password:
                    r=el.CurrentBoundingRectangle;x=max(0,r.left-left);y=max(0,r.top-top)
                    rw=min(width,r.right-left)-x;rh=min(height,r.bottom-top)-y
                    name=str(el.CurrentName or '')[:140]
                    if rw>=3 and rh>=3 and (name or role=='edit'):
                        key=hashlib.blake2s(repr(tuple(el.GetRuntimeId() or ())).encode(),digest_size=8).hexdigest()
                        winclass=str(el.CurrentClassName or '').lower()
                        # Only paint known standard widgets from code. Preserve
                        # original custom-drawn pixels for every other provider.
                        native=winclass in ('button','static') and role in ('button','check','radio','text') and bool(name)
                        items[key]={'role':role,'name':name,'r':[x,y,rw,rh],'paint':native,'enabled':bool(el.CurrentIsEnabled)}
                        if role=='edit':
                            try:
                                pattern=self.pattern(el,10002,'Value')
                                if not pattern.CurrentIsReadOnly:
                                    items[key]['value']=str(pattern.CurrentValue or '')[:2048]
                                    if winclass=='edit' and rh<=52 and '\n' not in items[key]['value']:items[key]['paint']=True
                            except (OSError,ValueError,comtypes.COMError):pass
                        if role=='check':
                            try:items[key]['checked']=int(self.pattern(el,10015,'Toggle').CurrentToggleState)
                            except (OSError,ValueError,comtypes.COMError):pass
                        entries[key]=el
                if password or depth>=9 or len(queue)>=160:continue
                child=walker.GetFirstChildElement(el)
                while child and len(queue)<160:
                    queue.append((child,depth+1));child=walker.GetNextSiblingElement(child)
            except (OSError,ValueError,comtypes.COMError):continue
        self.entries=entries;return items

    def pattern(self,el,code,name):
        ptr=el.GetCurrentPattern(code)
        if not ptr:raise ValueError('此控件没有该操作')
        return ptr.QueryInterface(getattr(self.types,'IUIAutomation'+name+'Pattern'))

    def activate(self,key,kind,value=None):
        el=self.entries.get(key)
        if el is None or el.CurrentIsOffscreen or not el.CurrentIsEnabled or el.CurrentIsPassword:raise ValueError('控件已经变化')
        if kind=='text':
            if el.CurrentControlType!=50004 or not isinstance(value,str) or len(value)>2048:raise ValueError('文本无法提交')
            self.pattern(el,10002,'Value').SetValue(value);return True
        for number,name,method in ((10015,'Toggle','Toggle'),(10010,'SelectionItem','Select'),(10000,'Invoke','Invoke')):
            try:pat=self.pattern(el,number,name)
            except (OSError,ValueError,comtypes.COMError):continue
            getattr(pat,method)();return True
        return False

WHEEL_STEP_LIMIT=960
SCROLL_BURST_STEPS=4
SCROLL_BURST_LIMIT=WHEEL_STEP_LIMIT*SCROLL_BURST_STEPS
SCROLL_TARGET_TTL=.5
_SCROLL_TARGET_CACHE=(0,0,0,0,False,0.0)


def clear_scroll_target_cache():
    global _SCROLL_TARGET_CACHE
    _SCROLL_TARGET_CACHE=(0,0,0,0,False,0.0)


def scroll_steps(delta):
    """Split a cumulative wheel delta into bounded WM_MOUSEWHEEL steps."""
    remaining=max(-SCROLL_BURST_LIMIT,min(SCROLL_BURST_LIMIT,round(delta)))
    steps=[]
    while remaining:
        step=max(-WHEEL_STEP_LIMIT,min(WHEEL_STEP_LIMIT,remaining))
        steps.append(step)
        remaining-=step
    return steps


def pixel_action(hwnd,box,event,held=None,click_visible=None):
    global _SCROLL_TARGET_CACHE
    kind=event.get('kind');x=event.get('x');y=event.get('y')
    if type(x) not in (int,float) or type(y) not in (int,float) or not (math.isfinite(x) and math.isfinite(y) and 0<=x<=1 and 0<=y<=1):raise ValueError('窗口坐标无效')
    sx=box[0]+round(x*(box[2]-1));sy=box[1]+round(y*(box[3]-1))
    if click_visible and click_visible(sx,sy):return
    now=time.monotonic()
    if kind in ('click','right','down'):clear_scroll_target_cache()
    cached_hwnd,cached_sx,cached_sy,cached_target,cached_post,cached_at=_SCROLL_TARGET_CACHE
    if (kind=='scroll' and held is None and cached_hwnd==hwnd and abs(sx-cached_sx)<=4 and abs(sy-cached_sy)<=4
            and 0<=now-cached_at<SCROLL_TARGET_TTL and cached_target):
        # The lookup time is absolute: a long gesture re-resolves the child
        # at least every TTL, so a replaced child can never keep receiving.
        target,use_post=cached_target,cached_post
    else:
        target=held or user.WindowFromPoint(w.POINT(sx,sy))
        if not target or user.GetAncestor(target,2)!=hwnd:
            # WGC can show a covered window. Resolve a point only within that
            # window's own child hierarchy; never deliver to the covering app.
            target=hwnd
            for _ in range(32):
                local=w.POINT(sx,sy);user.ScreenToClient(target,c.byref(local))
                child=user.ChildWindowFromPointEx(target,local,1|2|4)
                if not child:
                    if target==hwnd:raise ValueError('点按的位置在窗口客户区之外')
                    break
                if child==target:break
                if user.GetAncestor(child,2)!=hwnd:raise ValueError('窗口已经变化')
                target=child
        # Chromium/Electron child surfaces (Chrome_RenderWidgetHostHWND and
        # Intermediate D3D Window) ignore synchronous SendMessageTimeoutW wheel and
        # mouse messages. Posting directly to the top-level Chrome_WidgetWin_*
        # delivers scroll/click/drag without moving the physical mouse cursor.
        top_class=classname(hwnd)
        use_post=False
        if top_class.startswith('Chrome_WidgetWin_') and (
                target==hwnd or classname(target) in ('Chrome_RenderWidgetHostHWND','Intermediate D3D Window')):
            target=hwnd
            use_post=hasattr(user,'PostMessageW')
        elif kind=='scroll' and hasattr(user,'PostMessageW'):
            # WM_MOUSEWHEEL is natively an asynchronous queued input message on
            # Windows; posting avoids blocking WindowUI up to 180 ms per tick.
            use_post=True
        if kind=='scroll' and held is None:
            _SCROLL_TARGET_CACHE=(hwnd,sx,sy,target,use_post,now)
    def send(msg,wp,coord,timeout=180):
        if use_post:
            if not user.PostMessageW(target,msg,wp,coord):raise ValueError('软件尚未响应')
            return
        result=c.c_size_t()
        if not user.SendMessageTimeoutW(target,msg,wp,coord,2,timeout,c.byref(result)):raise ValueError('软件尚未响应')
    if kind=='scroll':
        # WM_MOUSEWHEEL takes screen coordinates. A cached target needs only
        # one Win32 call per sample, even for a window on another monitor.
        delta=event.get('delta')
        if type(delta) not in (int,float) or not math.isfinite(delta):raise ValueError('滚动量无效')
        try:
            send(0x20a,(max(-WHEEL_STEP_LIMIT,min(WHEEL_STEP_LIMIT,round(delta)))&65535)<<16,(sx&65535)|((sy&65535)<<16))
        except (OSError,ValueError):
            _SCROLL_TARGET_CACHE=(0,0,0,0,False,0.0)
            raise
        return
    pt=w.POINT(sx,sy)
    user.ScreenToClient(target,c.byref(pt))
    lp=(pt.x&65535)|((pt.y&65535)<<16)
    if kind=='hover':
        send(0x200,0,lp,12)
    elif kind in ('click','right'):
        down,up,state=(0x204,0x205,2) if kind=='right' else (0x201,0x202,1)
        send(down,state,lp);send(up,0,lp)
    elif kind=='down':
        send(0x201,1,lp)
        return target
    elif kind=='move':
        if held:send(0x200,1,lp)
    elif kind=='up':
        if held:
            try:
                if event.get('moveFinal'):send(0x200,1,lp)
            finally:
                send(0x202,0,lp)
    else:raise ValueError('不支持的窗口操作')

class ThreadInfo(c.Structure):
    _fields_=[('size',w.DWORD),('flags',w.DWORD)]+[(n,w.HWND) for n in ('active','focus','capture','menu','move','caret')]+[('rect',w.RECT)]

def window_keyboard_target(hwnd):
    info=ThreadInfo();info.size=c.sizeof(info);thread=user.GetWindowThreadProcessId(hwnd,None)
    user.GetGUIThreadInfo(thread,c.byref(info));target=info.focus or hwnd
    if user.GetAncestor(target,2)!=hwnd or user.GetAncestor(user.GetForegroundWindow(),2)!=hwnd:raise ValueError('请点一下应用内的输入框，让 Windows 聚焦后再键入')
    return target

def window_key(hwnd,event,target=None,current=None):
    if target is None:target=window_keyboard_target(hwnd)
    def send(msg,value,flags=1):
        if current is not None and not current():raise ValueError('此窗口的文字发送已中断')
        res=c.c_size_t()
        if not user.SendMessageTimeoutW(target,msg,value,flags,2,150,c.byref(res)):raise ValueError('窗口没有接收按键')
    if event['kind']=='insert':
        text=event.get('text')
        if not isinstance(text,str) or not 1<=len(text)<=2048:raise ValueError('文本长度无效')
        units=text.replace('\r\n','\n').replace('\n','\r').encode('utf-16-le')
        codes=[int.from_bytes(units[i:i+2],'little') for i in range(0,len(units),2)]
        prev=None
        for idx,code in enumerate(codes):
            if idx>0:
                # Keep surrogate pairs tight while pacing separate characters.
                in_surrogate=prev is not None and 0xd800<=prev<=0xdbff and 0xdc00<=code<=0xdfff
                if not in_surrogate:
                    time.sleep(0.008 if (code==prev or prev==13) else 0.002)
            send(0x102,code)
            prev=code
        return
    code=event.get('code');down=event.get('down')
    keys={'Escape':27,'Enter':13,'Backspace':8,'Tab':9,'Delete':46,'Space':32,'Home':36,'End':35,'PageUp':33,'PageDown':34,'ArrowLeft':37,'ArrowUp':38,'ArrowRight':39,'ArrowDown':40,'Insert':45}
    if isinstance(code,str) and code.startswith('F') and code[1:].isdigit() and 1<=int(code[1:])<=12:keys[code]=111+int(code[1:])
    if code not in keys or type(down) is not bool:raise ValueError('此按键组合请在原桌面中使用')
    vk=keys[code];flags=1|(user.MapVirtualKeyW(vk,0)<<16)
    send(0x100 if down else 0x101,vk,flags if down else flags|(3<<30))
    if down and code in ('Enter','Backspace','Tab','Space'):send(0x102,vk)
