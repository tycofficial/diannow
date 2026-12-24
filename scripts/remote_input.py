"""Input used only by the authenticated remote viewer's WebRTC data channel."""
import ctypes, threading, queue, time, json, os, math
from ctypes import wintypes
from touch_injection import NativeTouch

user32=ctypes.WinDLL('user32',use_last_error=True)
ULONG_PTR=wintypes.WPARAM
class MOUSEINPUT(ctypes.Structure):
    _fields_=[('dx',wintypes.LONG),('dy',wintypes.LONG),('mouseData',wintypes.DWORD),('dwFlags',wintypes.DWORD),('time',wintypes.DWORD),('dwExtraInfo',ULONG_PTR)]
class KEYBDINPUT(ctypes.Structure):
    _fields_=[('wVk',wintypes.WORD),('wScan',wintypes.WORD),('dwFlags',wintypes.DWORD),('time',wintypes.DWORD),('dwExtraInfo',ULONG_PTR)]
class UNION(ctypes.Union): _fields_=[('mi',MOUSEINPUT),('ki',KEYBDINPUT)]
class INPUT(ctypes.Structure): _anonymous_=('u',);_fields_=[('type',wintypes.DWORD),('u',UNION)]
class POINT(ctypes.Structure):_fields_=[('x',wintypes.LONG),('y',wintypes.LONG)]
user32.SendInput.argtypes=[wintypes.UINT,ctypes.POINTER(INPUT),ctypes.c_int]
user32.SendInput.restype=wintypes.UINT
user32.MapVirtualKeyW.argtypes=[wintypes.UINT,wintypes.UINT]
user32.MapVirtualKeyW.restype=wintypes.UINT
user32.VkKeyScanW.argtypes=[wintypes.WCHAR]
user32.VkKeyScanW.restype=ctypes.c_short
user32.WindowFromPoint.argtypes=[POINT];user32.WindowFromPoint.restype=wintypes.HWND
user32.GetAncestor.argtypes=[wintypes.HWND,wintypes.UINT];user32.GetAncestor.restype=wintypes.HWND
user32.SetForegroundWindow.argtypes=[wintypes.HWND];user32.SetForegroundWindow.restype=wintypes.BOOL
user32.GetForegroundWindow.restype=wintypes.HWND
user32.GetWindowRect.argtypes=[wintypes.HWND,ctypes.POINTER(wintypes.RECT)]
user32.GetWindowRect.restype=wintypes.BOOL
user32.GetWindowThreadProcessId.argtypes=[wintypes.HWND,ctypes.POINTER(wintypes.DWORD)]
user32.GetWindow.argtypes=[wintypes.HWND,wintypes.UINT];user32.GetWindow.restype=wintypes.HWND
user32.GetWindowLongW.argtypes=[wintypes.HWND,ctypes.c_int];user32.GetWindowLongW.restype=wintypes.LONG
user32.GetClassNameW.argtypes=[wintypes.HWND,wintypes.LPWSTR,ctypes.c_int];user32.GetClassNameW.restype=ctypes.c_int
user32.GetAsyncKeyState.argtypes=[ctypes.c_int];user32.GetAsyncKeyState.restype=ctypes.c_short
user32.GetCursorPos.argtypes=[ctypes.POINTER(POINT)];user32.GetCursorPos.restype=wintypes.BOOL
user32.MonitorFromPoint.argtypes=[POINT,wintypes.DWORD];user32.MonitorFromPoint.restype=wintypes.HMONITOR
user32.SetCursorPos.argtypes=[ctypes.c_int,ctypes.c_int]
user32.SetCursorPos.restype=wintypes.BOOL
KEYS={'Backspace':8,'Tab':9,'Enter':13,'Shift':16,'Control':17,'Alt':18,'Pause':19,'CapsLock':20,'Escape':27,'Space':32,'PageUp':33,'PageDown':34,'End':35,'Home':36,'ArrowLeft':37,'ArrowUp':38,'ArrowRight':39,'ArrowDown':40,'Insert':45,'Delete':46,'Meta':91}
KEYS.update({'F'+str(i):111+i for i in range(1,13)})
KEYS.update({chr(i):i for i in range(65,91)})
KEYS.update({str(i):48+i for i in range(10)})
PHYSICAL={'ShiftLeft':160,'ShiftRight':161,'ControlLeft':162,'ControlRight':163,'AltLeft':164,'AltRight':165,'MetaLeft':91,'MetaRight':92,'Minus':189,'Equal':187,'BracketLeft':219,'BracketRight':221,'Backslash':220,'Semicolon':186,'Quote':222,'Comma':188,'Period':190,'Slash':191,'Backquote':192,'NumpadAdd':107,'NumpadSubtract':109,'NumpadMultiply':106,'NumpadDivide':111,'NumpadDecimal':110,'NumpadEnter':13}
PHYSICAL.update({'Key'+chr(i):i for i in range(65,91)})
PHYSICAL.update({'Digit'+str(i):48+i for i in range(10)})
PHYSICAL.update({'Numpad'+str(i):96+i for i in range(10)})
PHYSICAL['NumLock']=144

def process_integrity(pid):
    """Read a process's integrity without changing its token or permissions."""
    kernel32=ctypes.WinDLL('kernel32',use_last_error=True);advapi32=ctypes.WinDLL('advapi32',use_last_error=True)
    kernel32.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD];kernel32.OpenProcess.restype=wintypes.HANDLE
    kernel32.CloseHandle.argtypes=[wintypes.HANDLE]
    advapi32.OpenProcessToken.argtypes=[wintypes.HANDLE,wintypes.DWORD,ctypes.POINTER(wintypes.HANDLE)]
    advapi32.GetTokenInformation.argtypes=[wintypes.HANDLE,ctypes.c_int,ctypes.c_void_p,wintypes.DWORD,ctypes.POINTER(wintypes.DWORD)]
    advapi32.GetSidSubAuthorityCount.argtypes=[ctypes.c_void_p];advapi32.GetSidSubAuthorityCount.restype=ctypes.POINTER(ctypes.c_ubyte)
    advapi32.GetSidSubAuthority.argtypes=[ctypes.c_void_p,wintypes.DWORD];advapi32.GetSidSubAuthority.restype=ctypes.POINTER(wintypes.DWORD)
    ctypes.set_last_error(0)
    process=kernel32.OpenProcess(0x1000,False,pid);token=wintypes.HANDLE()
    if not process:
        # Elevated/SYSTEM/PPL processes deny query from a medium-integrity host.
        return 0x4000 if pid and pid!=os.getpid() and ctypes.get_last_error()==5 else None
    try:
        ctypes.set_last_error(0)
        if not advapi32.OpenProcessToken(process,8,ctypes.byref(token)):
            return 0x4000 if pid!=os.getpid() and ctypes.get_last_error()==5 else None
        length=wintypes.DWORD();advapi32.GetTokenInformation(token,25,None,0,ctypes.byref(length))
        if not length.value:return None
        buffer=ctypes.create_string_buffer(length.value)
        if not advapi32.GetTokenInformation(token,25,buffer,len(buffer),ctypes.byref(length)):return None
        sid=ctypes.cast(buffer,ctypes.POINTER(ctypes.c_void_p))[0]
        count=advapi32.GetSidSubAuthorityCount(sid)[0]
        return advapi32.GetSidSubAuthority(sid,count-1)[0]
    finally:
        if token:kernel32.CloseHandle(token)
        kernel32.CloseHandle(process)

def elevated_window(hwnd):
    if not hwnd:return False
    pid=wintypes.DWORD();user32.GetWindowThreadProcessId(hwnd,ctypes.byref(pid))
    if not pid.value:return False
    own_level=process_integrity(os.getpid());target_level=process_integrity(pid.value)
    return own_level is not None and target_level is not None and target_level>own_level


POPUP_CLASSES=frozenset({'#32768','ComboLBox','DropDown','PopupHost'})


def window_belongs_to(target,hwnd):
    if not target or not hwnd:return False
    root=user32.GetAncestor(target,2) or target
    if root==hwnd:return True
    get_window=getattr(user32,'GetWindow',None)
    if get_window:
        owner=root
        for _ in range(6):
            owner=get_window(owner,4)
            if not owner:break
            if owner==hwnd or user32.GetAncestor(owner,2)==hwnd:return True
    get_pid=getattr(user32,'GetWindowThreadProcessId',None)
    if not get_pid:return False
    root_pid=wintypes.DWORD();hwnd_pid=wintypes.DWORD()
    get_pid(root,ctypes.byref(root_pid));get_pid(hwnd,ctypes.byref(hwnd_pid))
    if not root_pid.value or root_pid.value!=hwnd_pid.value:return False
    get_long=getattr(user32,'GetWindowLongW',None)
    if get_long:
        style=get_long(root,-16)&0xffffffff
        ex_style=get_long(root,-20)&0xffffffff
        if (style&0x80000000) or (ex_style&0x88):return True
    get_class=getattr(user32,'GetClassNameW',None)
    if get_class:
        buf=ctypes.create_unicode_buffer(128)
        if get_class(root,buf,128) and buf.value in POPUP_CLASSES:return True
    return False


def input_failure(accepted,total,error):
    message=f'Windows accepted {accepted}/{total} remote input events (Win32 error {error}).'
    try:
        if elevated_window(user32.GetForegroundWindow()):
            message+=' The foreground program has higher Windows privileges than the desktop agent.'
    except Exception:pass
    return message

def emit(inputs):
    if inputs:
        batch=(INPUT*len(inputs))(*inputs)
        ctypes.set_last_error(0)
        accepted=user32.SendInput(len(batch),batch,ctypes.sizeof(INPUT))
        error=ctypes.get_last_error()
        if accepted != len(batch):raise OSError(input_failure(accepted,len(batch),error))
        return accepted
def key(vk,up=False):
    scan=user32.MapVirtualKeyW(vk,4)
    extended=(scan&0xff00) in [0xe000,0xe100] or vk in [33,34,35,36,37,38,39,40,45,46,91,92,111]
    return INPUT(type=1,ki=KEYBDINPUT(wVk=0,wScan=scan&0xff,dwFlags=8|(2 if up else 0)|(1 if extended else 0)))
def mouse(flags,data=0,x=0,y=0): return INPUT(type=0,mi=MOUSEINPUT(dx=x,dy=y,mouseData=data & 0xffffffff,dwFlags=flags))

MOTION_SUPERSEDED=object()
EXTENDED_FOCUS_ERROR='请先点选此扩展屏内的窗口'
EXTENDED_CURSOR_ERROR='指针不在当前扩展屏内'
EXTENDED_BOUNDS_ERROR='输入超出当前扩展屏范围'
ACCESS_ERROR='当前仅可查看，远程输入已暂停。'
_DISPATCH_LOCK=threading.RLock()
_NO_ACCESS_CHECK=object()

class _InputBlocked(PermissionError):
    pass

class MotionInputQueue(queue.Queue):
    """Replace unsent motion while preserving every key/contact boundary."""
    @staticmethod
    def motion_key(item):
        event=item[0]
        if event.get('checkpoint') or (event.get('id') and event.get('motionSample') is not True):return None
        kind=event.get('type')
        if kind=='move' or kind=='relative' and 'totalX' in event and 'totalY' in event or kind=='wheelStream':
            return (event.get('_owner','legacy'),kind,event.get('_inputEpoch'),event.get('_ownerEpoch'))
        if kind=='touch' and event.get('phase')=='move':
            return (event.get('_owner','legacy'),kind,event.get('gesture'),event.get('_inputEpoch'),event.get('_ownerEpoch'))
        return None
    def put_latest(self,item):
        with self.not_full:
            motion=self.motion_key(item)
            if motion is not None:
                sequence='touchSeq' if motion[1]=='touch' else 'seq'
                for index in range(len(self.queue)-1,-1,-1):
                    prior=self.queue[index]
                    previous=self.motion_key(prior)
                    if previous==motion:
                        if item[0].get(sequence,0)<prior[0].get(sequence,0):return item
                        del self.queue[index]
                        self.queue.append(item)
                        return prior
                    # Only cross another owner's snapshots of the same kind in
                    # this input epoch. Keep clicks, checkpoints, gesture and
                    # per-owner generation changes in their exact FIFO slots.
                    if (previous is None or previous[1]!=motion[1] or previous[0]==motion[0]
                            or prior[0].get('_inputEpoch')!=item[0].get('_inputEpoch')):break
            if self.maxsize>0 and self._qsize()>=self.maxsize:raise queue.Full
            self._put(item);self.unfinished_tasks+=1;self.not_empty.notify()

    def request_reset(self,reset):
        # A lid change must not wait behind hundreds of obsolete events.
        # One reserved FIFO slot is enough; leave queued callbacks in place.
        with self.not_full:
            if self.queue and self.queue[0][0].get('type') is reset['type']:
                self.queue[0]=(reset,None)
            else:
                self.queue.appendleft((reset,None))
                self.unfinished_tasks+=1
            self.not_empty.notify()

    def discard_owner(self,owner):
        with self.not_full:
            discarded=[item for item in self.queue if item[0].get('_owner')==owner]
            remaining=[item for item in self.queue if item[0].get('_owner')!=owner]
            self.queue.clear()
            self.queue.extend(remaining)
            self.unfinished_tasks=max(0,self.unfinished_tasks-len(discarded))
            if discarded:self.not_full.notify_all()
            return discarded

class RemoteInput:
    _reset_queue = object()

    def __init__(self):
        self.touch=NativeTouch()
        self.native_touch=True;self.touch_error=None;self.compat_touch=None
        self.owners={};self.touch_owner=None;self.state_lock=threading.RLock()
        self.submission_lock=threading.Lock()
        self._access_epoch=0;self._access_denied=False
        self.bounds=None
        self.strict_bounds_guard=False
        self.events=MotionInputQueue(maxsize=512);self.buttons=set();self.stuck_buttons=set();self.window_drag=None;self.window_drag_restore=None;self.pressed=set();self.running=True;self.error=None;self.enabled=False;self.on_result=None;self.input_epoch=0;self.owner_epochs={}
        self.thread=threading.Thread(target=self.run,name='RemoteInput',daemon=True);self.thread.start()
    def _access_ok(self):
        # Optional per desktop. A broken or unavailable policy must fail closed.
        try:
            check=getattr(self,'access_allowed',_NO_ACCESS_CHECK)
            if check is _NO_ACCESS_CHECK:return True
            if check() is True:
                self._access_denied=False
                return True
        except Exception:
            pass
        # An observed denial invalidates the rest of this backlog even if
        # access returns before the worker catches up. Keep reset barriers.
        if not self._access_denied:
            self._access_denied=True
            self._access_epoch+=1
            if self.enabled and self.running:
                self.events.request_reset({'type':self._reset_queue,'_inputEpoch':self.input_epoch,'_accessReset':True})
        return False
    def _require_access(self):
        if not self._access_ok():raise _InputBlocked(ACCESS_ERROR)
    def _send(self,inputs):
        # Recheck after waiting for the global dispatch lock, focus, or a
        # typing delay. Only cleanup of an owned DOWN bypasses this barrier.
        self._require_access()
        return emit(inputs)
    def _already_down(self,vk):
        # A physical DOWN must never become a key owned by this viewer.
        return hasattr(self,'access_allowed') and bool(user32.GetAsyncKeyState(vk)&0x8000)
    def submit(self,event,on_result=None):
        if not self.running or not self.enabled or not isinstance(event,dict):return
        callback=on_result or self.on_result;discarded=[]
        access_epoch=self._access_epoch
        if not self._access_ok():
            if callback and event.get('id'):callback(event['id'],ACCESS_ERROR)
            return
        # Never make the WebRTC loop wait for SendInput, focus changes, or a
        # held shortcut on the Windows worker. The FIFO owns the reset barrier.
        with self.submission_lock:
            if not self.enabled:return
            owner=event.get('_owner','legacy')
            event={**event,'_inputEpoch':self.input_epoch,'_accessEpoch':access_epoch,
                   '_ownerEpoch':self.owner_epochs.get(owner,0),'_queuedAt':time.monotonic()}
            superseded=None
            try:superseded=self.events.put_latest((event,callback))
            except queue.Full:
                # Releasing alone is unsafe: old DOWNs in the FIFO would press
                # the same buttons again after the reset.
                self.input_epoch+=1
                while True:
                    try:discarded.append(self.events.get_nowait())
                    except queue.Empty:break
                discarded.append((event,callback))
                self.events.put_latest(({'type':self._reset_queue,'_inputEpoch':self.input_epoch},None))
        if superseded:
            previous,reply=superseded
            if reply and previous.get('id'):reply(previous['id'],MOTION_SUPERSEDED)
        for dropped,reply in discarded:
            if reply and dropped.get('id'):reply(dropped['id'],'Input queue overflow; controls were released. Please repeat the action.')
    def release_all(self):
        with self.state_lock:self._release_all()
    def _release_all(self):
        with _DISPATCH_LOCK:
            self._release_touch()
            self.touch_owner=None;self.owners.clear()
            prior=getattr(self,'window_drag_restore',None)
            self.window_drag=None;self.window_drag_restore=None
            for button in list(self.buttons|getattr(self,'stuck_buttons',set())):
                try:self._release_button(button)
                except OSError:pass
            self.buttons.clear()
            self._restore_cursor(prior)
            if self.pressed:emit([key(vk,True) for vk in list(self.pressed)])
            self.pressed.clear()
    def discard_owner_input(self,owner):
        with self.submission_lock:
            self.owner_epochs[owner]=self.owner_epochs.get(owner,0)+1
            discarded=self.events.discard_owner(owner)
        for event,callback in discarded:
            if callback and event.get('id'):
                callback(event['id'],'The input session was released before this action was applied.')

    def release_owner(self,owner,forget=True):
        if forget:self.discard_owner_input(owner)
        with self.state_lock:
            with _DISPATCH_LOCK:
                if self.touch_owner==owner:self._release_touch();self.touch_owner=None
                if getattr(self,'window_drag',None) is not None and not any(0 in value['buttons'] for value in self.owners.values()):
                    self.end_visible_drag(self.window_drag)
                state=self.owners.pop(owner,None)
                if not state:return
                for vk in state['keys']:
                    if not any(vk in value['keys'] for value in self.owners.values()):emit([key(vk,True)]);self.pressed.discard(vk)
                for button in state['buttons']:
                    if not any(button in value['buttons'] for value in self.owners.values()):self._release_button(button)
                if not forget:
                    state['keys'].clear();state['buttons'].clear();state['touchGesture']=None
                    state['pointerArmed']=False
                    self.owners[owner]=state
    def disable(self):
        with self.state_lock:
            with self.submission_lock:
                self.enabled=False;self.input_epoch+=1;self.error=None
                while True:
                    try:self.events.get_nowait()
                    except queue.Empty:break
            self._release_all()
    def close(self):
        # A discarded desktop cannot reuse this worker. Wake an idle get()
        # so it cannot retain the desktop and its access callback forever.
        with self.state_lock:
            if not self.running:return
            self.running=False
            try:self.disable()
            except OSError as error:
                # A secure desktop may refuse even a final key-up. Never
                # retry a stale release after Windows returns to the user.
                self.error=str(error)
            finally:self.events.request_reset({'type':self._reset_queue,'_inputEpoch':self.input_epoch})

    def run(self):
        while self.running:
            event,on_result=self.events.get()
            try:
                with self.state_lock:
                    if not self.running:return
                    if event.get('type') is self._reset_queue:
                        if event['_inputEpoch']==self.input_epoch:
                            if event.get('_accessReset'):self.window_drag_restore=None
                            self._release_all()
                        continue
                    if not self.enabled:raise OSError('The desktop input channel is not connected.')
                    self._require_access()
                    if event.get('_accessEpoch',self._access_epoch)!=self._access_epoch:raise _InputBlocked(ACCESS_ERROR)
                    if event.get('_inputEpoch',self.input_epoch)!=self.input_epoch or event.get('_ownerEpoch',self.owner_epochs.get(event.get('_owner','legacy'),0))!=self.owner_epochs.get(event.get('_owner','legacy'),0):
                        raise OSError('The input session was released before this action was applied.')
                    if time.monotonic()-event.get('_queuedAt',time.monotonic())>.25 and self.events.motion_key((event,on_result)):
                        result=MOTION_SUPERSEDED
                    else:result=self.apply(event)
                # Pointer movement and an empty release do not prove that the
                # user's failed click or key reached its target program.
                if event.get('type') in ['button','wheel','wheelStream','key','text','touch','keyState']:self.error=None
                if on_result and event.get('id'):on_result(event['id'],result)
            except Exception as error:
                self.error=str(error)
                if not isinstance(error,_InputBlocked):
                    print(json.dumps({'remoteInputError':str(error),'eventType':'reset' if event.get('type') is self._reset_queue else event.get('type')}),flush=True)
                if on_result and event.get('id'):on_result(event['id'],self.error)
    def tap(self,vk,modifiers=()):
        self._require_access()
        down=list(dict.fromkeys([*modifiers,vk]))
        existing=set(self.pressed)
        down=[value for value in down if value not in existing and not self._already_down(value)]
        if not down:return
        self._send([key(value) for value in down]);self.pressed.update(down)
        try:time.sleep(.04)
        finally:
            emit([key(value,True) for value in reversed(down)])
            self.pressed.difference_update(down)
    def apply(self,event):
        with self.state_lock:return self._apply(event)
    def _clear_stuck_buttons(self):
        stuck=getattr(self,'stuck_buttons',None)
        if not stuck:return
        fg_fn=getattr(user32,'GetForegroundWindow',None)
        if fg_fn and elevated_window(fg_fn()):return
        for button in list(stuck):
            try:
                emit([mouse({0:4,1:64,2:16}[button])])
            except OSError:
                continue
            stuck.discard(button)

    def _virtual_position(self,x,y):
        left,top,width,height=(user32.GetSystemMetrics(metric) for metric in (76,77,78,79))
        if not left<=x<left+width or not top<=y<top+height:return None
        return mouse(0xc001,x=round((x-left)*65535/max(1,width-1)),y=round((y-top)*65535/max(1,height-1)))

    def _capture_foreign_cursor(self,x,y):
        get_pos=getattr(user32,'GetCursorPos',None)
        mon_fn=getattr(user32,'MonitorFromPoint',None)
        if not get_pos or not mon_fn:return None
        old=POINT()
        if not get_pos(ctypes.byref(old)):return None
        # Only restore when the physical mouse was parked on another monitor
        # (for example, the laptop's primary screen while iPad drives the 4K
        # virtual workspace) so multitasking never strands the user's cursor.
        if mon_fn(old,2)==mon_fn(POINT(x,y),2):return None
        return old.x,old.y

    def _restore_cursor(self,prior):
        if not prior or not self._access_ok():return
        set_pos=getattr(user32,'SetCursorPos',None)
        if set_pos:
            try:set_pos(prior[0],prior[1])
            except Exception:pass

    def click_visible_window(self,hwnd,x,y,current,button=0,settle=0.01):
        with self.state_lock:
            # False asks the caller to try background window messages.
            # Permission denial must abort the entire gesture instead.
            self._require_access()
            self._clear_stuck_buttons()
            if not current() or not self.enabled or self.buttons or self.touch_owner is not None or user32.GetAsyncKeyState(1)&0x8000:
                return False
            target=user32.WindowFromPoint(POINT(x,y))
            if not window_belongs_to(target,hwnd) or elevated_window(hwnd) or elevated_window(target):
                return False
            position=self._virtual_position(x,y)
            if position is None:return False
            prior=self._capture_foreign_cursor(x,y)
            wait=settle if prior else 0
            down_flag,up_flag=(8,16) if button==2 else (2,4)
            pressed=False
            try:
                # Keep the DPI transition delay only when moving between monitors.
                self._send([position])
                if wait>0:time.sleep(wait)
                if not current():return True
                target=user32.WindowFromPoint(POINT(x,y))
                if not window_belongs_to(target,hwnd) or elevated_window(target):
                    return False
                self._send([mouse(down_flag)])
                pressed=True
                if wait>0:time.sleep(wait)
                emit([mouse(up_flag)])
                pressed=False
                if wait>0:time.sleep(min(wait,0.006))
                return True
            finally:
                if pressed:
                    try:emit([mouse(up_flag)])
                    except OSError:getattr(self,'stuck_buttons',set()).add(button)
                self._restore_cursor(prior)

    def start_visible_drag(self,hwnd,x,y,current):
        with self.state_lock:
            self._require_access()
            self._clear_stuck_buttons()
            if not current() or not self.enabled or self.buttons or self.touch_owner is not None or user32.GetAsyncKeyState(1)&0x8000:
                return False
            target=user32.WindowFromPoint(POINT(x,y))
            if not window_belongs_to(target,hwnd) or elevated_window(hwnd) or elevated_window(target):
                return False
            position=self._virtual_position(x,y)
            if position is None:return False
            prior=self._capture_foreign_cursor(x,y)
            self._send([position,mouse(2)])
            self.buttons.add(0)
            self.window_drag=hwnd
            self.window_drag_restore=prior
            return True

    def move_visible_drag(self,hwnd,x,y,current):
        with self.state_lock:
            self._require_access()
            if getattr(self,'window_drag',None)!=hwnd or not current() or not self.enabled:
                return False
            position=self._virtual_position(x,y)
            if position is None:return False
            self._send([position])
            return True

    def end_visible_drag(self,hwnd,x=None,y=None):
        with self.state_lock:
            if not hwnd or getattr(self,'window_drag',None)!=hwnd or 0 not in self.buttons:
                return False
            self.window_drag=None
            prior,self.window_drag_restore=getattr(self,'window_drag_restore',None),None
            try:
                if x is not None and y is not None and self._access_ok():
                    position=self._virtual_position(x,y)
                    if position is not None:
                        try:self._send([position])
                        except OSError:pass
                self._release_button(0)
            except OSError:
                pass
            finally:
                self._restore_cursor(prior)
            return True

    def apply_window_key(self,event,owner,check_focus):
        code=event.get('code')
        down=event.get('down')
        if not isinstance(code,str) or type(down) is not bool:
            raise ValueError('按键无效')
        vk=PHYSICAL.get(code,KEYS.get(code))
        if vk is None:return
        with self.state_lock:
            self._require_access()
            if not self.enabled:raise ValueError('电脑的键盘连接已断开')
            if down:
                try:check_focus()
                except ValueError:
                    self.release_owner(owner,forget=False)
                    raise
            elif vk not in self.owners.get(owner,{}).get('keys',()):
                return
            self._apply({'type':'keyState','code':code,'down':down,'_owner':owner})

    def _touch_failed(self,error):
        # A failed UPDATE can leave the injected Windows contact held. Cancel
        # it before falling back to mouse input, while its state is available.
        try:self.touch.release(True)
        except OSError:pass
        self.native_touch=False;self.touch_error=str(error);self.touch.active=False
        print(json.dumps({'touchFallback':True,'winerror':getattr(error,'winerror',None),'error':str(error)}),flush=True)
    def _release_touch(self):
        try:self.touch.release(True)
        except OSError as error:self._touch_failed(error)
        if self.compat_touch:
            owner=self.compat_touch['owner'];self.compat_touch=None
            state=self.owners.get(owner)
            if state and 0 in state['buttons']:
                self._release_owned_button(state,0)
    def _pointer_target(self,event):
        if not self.bounds or 'x' not in event or 'y' not in event:
            point=POINT()
            if not user32.GetCursorPos(ctypes.byref(point)):return None
        else:
            left,top,width,height=self.bounds
            x=max(0,min(1,float(event['x'])));y=max(0,min(1,float(event['y'])))
            point=POINT(left+round(x*(width-1)),top+round(y*(height-1)))
        hwnd=user32.WindowFromPoint(point)
        return (user32.GetAncestor(hwnd,2) or hwnd) if hwnd else None

    def _allow_pointer_action(self,event):
        if elevated_window(self._pointer_target(event)):
            raise PermissionError('Windows 已拦截管理员窗口的远程点击。可以继续操作普通窗口。')

    def _release_button(self,button):
        try:emit([mouse({0:4,1:64,2:16}[button])])
        except OSError:
            getattr(self,'stuck_buttons',set()).add(button)
            raise
        else:
            getattr(self,'stuck_buttons',set()).discard(button)
        finally:self.buttons.discard(button)
    def _release_owned_button(self,state,button):
        state['buttons'].discard(button)
        if not any(button in value['buttons'] for value in self.owners.values()):self._release_button(button)
    def _touch_drag_target(self,x,y):
        if not self.bounds:return False
        left,top,width,height=self.bounds;point=POINT(left+round(x*(width-1)),top+round(y*(height-1)))
        target=user32.WindowFromPoint(point)
        if not target:return False
        target=user32.GetAncestor(target,2) or target;result=ULONG_PTR()
        user32.SendMessageTimeoutW.argtypes=[wintypes.HWND,wintypes.UINT,wintypes.WPARAM,wintypes.LPARAM,wintypes.UINT,wintypes.UINT,ctypes.POINTER(ULONG_PTR)]
        user32.SendMessageTimeoutW.restype=wintypes.LPARAM
        packed=(point.x&65535)|((point.y&65535)<<16)
        return bool(user32.SendMessageTimeoutW(target,0x84,0,packed,2,10,ctypes.byref(result))) and result.value in [2,10,11,12,13,14,15,16,17]
    def _compatible_touch(self,event,owner):
        phase=event.get('phase');x=max(0,min(1,float(event.get('x',0))));y=max(0,min(1,float(event.get('y',0))))
        def emit_event(kind,**values):self._apply({'type':kind,'_owner':owner,**values})
        if phase=='down':
            if self.compat_touch:self._release_touch()
            drag=self._touch_drag_target(x,y);self.compat_touch={'owner':owner,'start':(x,y),'last':(x,y),'drag':drag,'moved':False}
            emit_event('move',x=x,y=y)
            if drag:emit_event('button',button=0,down=True)
        elif self.compat_touch and self.compat_touch['owner']==owner:
            gesture=self.compat_touch;width,height=self.bounds[2:] if self.bounds else (1920,1080)
            if phase=='move':
                dx=(x-gesture['start'][0])*width;dy=(y-gesture['start'][1])*height
                if abs(dx)+abs(dy)>4:gesture['moved']=True
                if gesture['drag']:emit_event('move',x=x,y=y)
                elif gesture['moved']:
                    delta=round((y-gesture['last'][1])*height*2)
                    if delta:emit_event('wheel',delta=delta,x=x,y=y)
                gesture['last']=(x,y)
            elif phase in ['up','cancel']:
                self.compat_touch=None
                if gesture['drag']:emit_event('move',x=x,y=y);emit_event('button',button=0,down=False)
                elif phase=='up' and not gesture['moved']:
                    emit_event('button',button=0,down=True,x=x,y=y);emit_event('button',button=0,down=False)
    def _point_in_bounds(self,x,y):
        if not self.bounds:return False
        left,top,width,height=self.bounds
        return width>0 and height>0 and left<=x<left+width and top<=y<top+height

    def _foreground_window_in_bounds(self):
        if not self.bounds:return False
        get_fg=getattr(user32,'GetForegroundWindow',None)
        get_rect=getattr(user32,'GetWindowRect',None)
        if not get_fg or not get_rect:return False
        hwnd=get_fg()
        if not hwnd:return False
        get_ancestor=getattr(user32,'GetAncestor',None)
        root=(get_ancestor(hwnd,2) or hwnd) if get_ancestor else hwnd
        rect=wintypes.RECT()
        if not get_rect(root,ctypes.byref(rect)):return False
        if rect.right<=rect.left or rect.bottom<=rect.top:return False
        return self._point_in_bounds((rect.left+rect.right)/2,(rect.top+rect.bottom)/2)

    def check_foreground_guard(self):
        if not self._access_ok():return ACCESS_ERROR
        if not self.strict_bounds_guard:return None
        return None if self._foreground_window_in_bounds() else EXTENDED_FOCUS_ERROR

    def _require_foreground_in_bounds(self):
        if self.strict_bounds_guard and not self._foreground_window_in_bounds():
            raise PermissionError(EXTENDED_FOCUS_ERROR)

    def _cursor_in_bounds(self):
        if not self.bounds:return False
        get_pos=getattr(user32,'GetCursorPos',None)
        if not get_pos:return False
        point=POINT()
        if not get_pos(ctypes.byref(point)):return False
        return self._point_in_bounds(point.x,point.y)

    def _require_cursor_in_bounds(self):
        if self.strict_bounds_guard and not self._cursor_in_bounds():
            raise PermissionError(EXTENDED_CURSOR_ERROR)

    def _require_valid_coords(self,event):
        if not self.strict_bounds_guard:return
        x,y=event.get('x'),event.get('y')
        if (type(x) not in (int,float) or type(y) not in (int,float)
                or not (math.isfinite(x) and math.isfinite(y))
                or not (0<=x<=1 and 0<=y<=1)):
            raise ValueError(EXTENDED_BOUNDS_ERROR)

    def cursor(self):
        point=POINT()
        if not user32.GetCursorPos(ctypes.byref(point)) or not self.bounds:return None
        left,top,width,height=self.bounds
        return {'x':max(0,min(1,(point.x-left)/max(1,width-1))),'y':max(0,min(1,(point.y-top)/max(1,height-1))),'visible':left<=point.x<left+width and top<=point.y<top+height}
    def focus_pointer_window(self):
        if not self._access_ok():return
        point=POINT()
        if user32.GetCursorPos(ctypes.byref(point)):
            target=user32.WindowFromPoint(point)
            if target:
                root=user32.GetAncestor(target,2) or target
                if root!=user32.GetForegroundWindow() and self._access_ok():user32.SetForegroundWindow(root)
    def _apply(self,event):
        self._require_access()
        kind=event.get('type')
        owner=event.get('_owner','legacy')
        state=self.owners.setdefault(owner,{'keys':set(),'buttons':set(),'pointerArmed':False})
        if kind=='button':
            button=int(event.get('button',0))
            if button not in [0,1,2]:return
            if event.get('down'):
                # Opening a viewer must not let passive hover relocate the
                # physical cursor, especially onto a virtual monitor. A real
                # gesture activates pointer control for this viewer only.
                # Arm before applying its embedded final position/snapshot.
                state['pointerArmed']=True
            elif button not in state['buttons']:
                # An unowned UP must neither move the pointer nor release a
                # button currently held by somebody at the physical computer.
                return
        snapshot=event.get('relativeSnapshot')
        if kind=='touch':
            if self.strict_bounds_guard and event.get('phase') in ('down','move') and ('x' in event or 'y' in event):
                self._require_valid_coords(event)
            with _DISPATCH_LOCK:
                if 'gesture' in event:
                    gesture=int(event['gesture']);sequence=int(event.get('touchSeq',0));phase=event.get('phase')
                    if phase=='down':
                        if gesture<=state.get('lastTouchGesture',-1):return
                        state['lastTouchGesture']=gesture;state['touchGesture']=gesture;state['touchSeq']=0
                    if gesture!=state.get('touchGesture') or sequence<=state.get('touchSeq',0):
                        return MOTION_SUPERSEDED if event.get('motionSample') else None
                    state['touchSeq']=sequence
                    if phase in ['up','cancel']:state['touchGesture']=None
                if event.get('phase')=='down':
                    state['pointerArmed']=True
                    try:self._allow_pointer_action(event)
                    except PermissionError:
                        state['touchGesture']=None
                        if self.touch_owner==owner:
                            self.touch_owner=None
                            try:self._release_touch()
                            except OSError:pass
                        raise
                    if self.touch_owner and self.touch_owner!=owner:self._release_touch()
                    self.touch_owner=owner
                if self.touch_owner==owner:
                    self._require_access()
                    if self.native_touch:
                        try:self.touch.apply(event)
                        except OSError as error:
                            self._touch_failed(error)
                            self._compatible_touch({**event,'phase':'down'},owner)
                            if event.get('phase')!='down':self._compatible_touch(event,owner)
                    else:self._compatible_touch(event,owner)
                    if event.get('phase') in ['up','cancel']:self.touch_owner=None
                elif event.get('motionSample'):return MOTION_SUPERSEDED
        elif kind=='relativeAnchor':
            sequence=event.get('seq');x=event.get('totalX');y=event.get('totalY')
            if type(sequence) is int and state.get('relativeSeq',0)<=sequence<=2**53-1 and all(
                    type(n) in (int,float) and -1e9<n<1e9 for n in (x,y)):
                state['relativeSeq']=sequence;state['relativeTotals']=(x,y);state['fraction']=(0,0)
        elif kind=='relative':
            if 'totalX' in event and 'totalY' in event:
                sequence=int(event.get('seq',0))
                if sequence<=state.get('relativeSeq',0):
                    return MOTION_SUPERSEDED if event.get('motionSample') else None
                total_x=float(event['totalX']);total_y=float(event['totalY'])
                if not all(-1e9<value<1e9 for value in [total_x,total_y]):return
                previous_total=state.get('relativeTotals',(0,0));dx=total_x-previous_total[0];dy=total_y-previous_total[1]
                state['relativeTotals']=(total_x,total_y);state['relativeSeq']=sequence
            else:dx=float(event.get('dx',0));dy=float(event.get('dy',0))
            if not all(-1e9<value<1e9 for value in [dx,dy]):return
            if dx or dy:state['pointerArmed']=True
            previous=state.get('fraction',(0,0));x=max(-2000,min(2000,dx))+previous[0];y=max(-2000,min(2000,dy))+previous[1]
            dx=round(x);dy=round(y);state['fraction']=(x-dx,y-dy)
            if dx or dy:
                with _DISPATCH_LOCK:
                    if self.bounds:
                        point=POINT();user32.GetCursorPos(ctypes.byref(point));left,top,width,height=self.bounds
                        x=point.x if left<=point.x<left+width else left+width/2;y=point.y if top<=point.y<top+height else top+height/2
                        self.apply({'type':'move','x':max(0,min(1,(x+dx-left)/max(1,width-1))),'y':max(0,min(1,(y+dy-top)/max(1,height-1))),'_owner':owner})
                    else:self._send([mouse(1,x=dx,y=dy)])
        elif kind=='keyState':
            code=str(event.get('code',''));vk=PHYSICAL.get(code,KEYS.get(code))
            if vk is None:return
            if event.get('down'):
                with _DISPATCH_LOCK:
                    self._require_foreground_in_bounds()
                    if vk not in self.pressed and self._already_down(vk):return
                    self._send([key(vk)]);state['keys'].add(vk);self.pressed.add(vk)
            else:
                with _DISPATCH_LOCK:
                    if vk not in state['keys']:return
                    state['keys'].discard(vk)
                    if not any(vk in value['keys'] for value in self.owners.values()):emit([key(vk,True)]);self.pressed.discard(vk)
        elif kind=='move':
            if not state.get('pointerArmed',False):return MOTION_SUPERSEDED if event.get('motionSample') else None
            sequence=int(event.get('seq',0))
            if sequence and sequence<=state.get('moveSeq',0):return MOTION_SUPERSEDED if event.get('motionSample') else None
            if self.strict_bounds_guard:self._require_valid_coords(event)
            if sequence:state['moveSeq']=sequence
            x=max(0,min(1,float(event.get('x',0))));y=max(0,min(1,float(event.get('y',0))))
            pixels=None
            with _DISPATCH_LOCK:
                if self.bounds:
                    left,top,width,height=self.bounds;vx=user32.GetSystemMetrics(76);vy=user32.GetSystemMetrics(77);vw=user32.GetSystemMetrics(78);vh=user32.GetSystemMetrics(79)
                    pixels=(left+round(x*(width-1)),top+round(y*(height-1)))
                    x=(left+x*(width-1)-vx)/max(1,vw-1);y=(top+y*(height-1)-vy)/max(1,vh-1)
                try:self._send([mouse(0x8001|(0x4000 if self.bounds else 0),x=round(x*65535),y=round(y*65535))])
                except _InputBlocked:raise
                except OSError:
                    # Cursor positioning can still work on the ordinary desktop
                    # while Windows blocks synthetic buttons in the foreground app.
                    if not (pixels and elevated_window(user32.GetForegroundWindow()) and self._access_ok() and user32.SetCursorPos(*pixels)):raise
        elif kind=='button':
            button=int(event.get('button',0));down=bool(event.get('down'))
            if button not in [0,1,2]:return
            with _DISPATCH_LOCK:
                if isinstance(snapshot,dict):
                    self._apply({'type':'relative','_owner':owner,'totalX':snapshot.get('totalX',0),'totalY':snapshot.get('totalY',0),'seq':snapshot.get('seq',0)})
                if down:
                    if 'x' in event or 'y' in event:
                        # Unreliable motion may overtake reliable DOWN/UP. A button
                        # must act at its own coordinates even in that ordering, while
                        # keeping the highest motion fence for later stale packets.
                        self._require_valid_coords(event)
                        state['moveSeq']=max(state.get('moveSeq',0),int(event.get('seq',0)))
                        self.apply({'type':'move','x':event['x'],'y':event['y'],'_owner':owner})
                    else:
                        self._require_cursor_in_bounds()
                    self._clear_stuck_buttons()
                    self._allow_pointer_action(event)
                    if button not in self.buttons:
                        if self._already_down({0:1,1:4,2:2}[button]):return
                        if not self.strict_bounds_guard:
                            fg_fn=getattr(user32,'GetForegroundWindow',None)
                            if fg_fn and elevated_window(fg_fn()):self.focus_pointer_window()
                        if self._send([mouse({0:2,1:32,2:8}[button])]) and not self.strict_bounds_guard:
                            self.focus_pointer_window()
                    state['buttons'].add(button);self.buttons.add(button)
                else:
                    if 'x' in event and 'y' in event:
                        px,py=event.get('x'),event.get('y')
                        if type(px) in (int,float) and type(py) in (int,float) and math.isfinite(px) and math.isfinite(py):
                            state['moveSeq']=max(state.get('moveSeq',0),int(event.get('seq',0)))
                            self.apply({'type':'move','x':max(0,min(1,px)),'y':max(0,min(1,py)),'_owner':owner})
                    self._release_owned_button(state,button)
        elif kind in ('wheel','wheelStream'):
            if kind=='wheelStream':
                seq=event.get('seq');total=event.get('total')
                if type(seq) is not int or type(total) not in (int,float) or not (-1e9<total<1e9):return
                prev_seq,applied=state.get('wheelProgress',(0,0))
                if seq<=prev_seq:return MOTION_SUPERSEDED if event.get('motionSample') else None
                delta=round(total-applied)
                state['wheelProgress']=(seq,applied+delta)
                value=max(-1200,min(1200,delta))
            else:
                value=max(-1200,min(1200,int(event.get('delta',0))))
            if not value:return
            state['pointerArmed']=True
            with _DISPATCH_LOCK:
                batch=[]
                moved_pos=False
                if 'x' in event or 'y' in event:
                    self._require_valid_coords(event)
                if 'x' in event and 'y' in event:
                    px=max(0,min(1,float(event['x'])));py=max(0,min(1,float(event['y'])))
                    last_pos=state.get('lastWheelPos')
                    if self.strict_bounds_guard or last_pos is None or abs(px-last_pos[0])>1e-4 or abs(py-last_pos[1])>1e-4:
                        moved_pos=True
                        state['lastWheelPos']=(px,py)
                        if self.bounds:
                            left,top,width,height=self.bounds;vx=user32.GetSystemMetrics(76);vy=user32.GetSystemMetrics(77);vw=user32.GetSystemMetrics(78);vh=user32.GetSystemMetrics(79)
                            mx=(left+px*(width-1)-vx)/max(1,vw-1);my=(top+py*(height-1)-vy)/max(1,vh-1)
                        else:
                            mx,my=px,py
                        batch.append(mouse(0x8001|(0x4000 if self.bounds else 0),x=round(mx*65535),y=round(my*65535)))
                else:
                    self._require_cursor_in_bounds()
                batch.append(mouse(0x0800,value))
                self._send(batch)
                now=time.monotonic()
                if not self.strict_bounds_guard and 'x' in event and 'y' in event and (moved_pos or now-state.get('lastWheelFocus',0)>.35):
                    state['lastWheelFocus']=now
                    self.focus_pointer_window()
        elif kind=='text':
            if 'draft' in event:
                with _DISPATCH_LOCK:
                    self._require_foreground_in_bounds()
                    draft=state.get('draftInput')
                    if draft is None:
                        from draft_input import DraftInput
                        state['draftInput']=draft=DraftInput()
                    draft.apply(event,self.insert_text,user32.GetForegroundWindow())
            else:
                if self.strict_bounds_guard:
                    with _DISPATCH_LOCK:
                        self._require_foreground_in_bounds()
                self.insert_text(str(event.get('text',''))[:4096],physical_key=True)
        elif kind=='key':
            name=str(event.get('key',''));vk=KEYS.get(name,KEYS.get(name.upper()))
            if vk is None:return
            modifiers=[KEYS[m] for m in event.get('modifiers',[]) if m in ['Control','Alt','Shift','Meta']]
            with _DISPATCH_LOCK:
                self._require_foreground_in_bounds()
                self.tap(vk,modifiers)
        elif kind=='release':self.release_owner(owner,forget=False)

    text_char_delay = 0.004
    text_repeat_delay = 0.018

    @staticmethod
    def _text_units(text):
        # Group UTF-16 code units into logical characters (keeping surrogate
        # pairs atomic) and normalize CRLF/CR into Windows Enter keystrokes.
        raw=text.replace('\r\n','\n').replace('\r','\n').encode('utf-16-le')
        codes=[int.from_bytes(raw[i:i+2],'little') for i in range(0,len(raw),2)]
        result=[];index=0
        while index<len(codes):
            code=codes[index]
            if code==10:
                result.append(('enter',[key(KEYS['Enter']),key(KEYS['Enter'],True)]))
                index+=1
            elif 0xd800<=code<=0xdbff and index+1<len(codes) and 0xdc00<=codes[index+1]<=0xdfff:
                low=codes[index+1]
                result.append(((code,low),[
                    INPUT(type=1,ki=KEYBDINPUT(wScan=code,dwFlags=4)),
                    INPUT(type=1,ki=KEYBDINPUT(wScan=code,dwFlags=6)),
                    INPUT(type=1,ki=KEYBDINPUT(wScan=low,dwFlags=4)),
                    INPUT(type=1,ki=KEYBDINPUT(wScan=low,dwFlags=6)),
                ]))
                index+=2
            else:
                result.append((code,[
                    INPUT(type=1,ki=KEYBDINPUT(wScan=code,dwFlags=4)),
                    INPUT(type=1,ki=KEYBDINPUT(wScan=code,dwFlags=6)),
                ]))
                index+=1
        return result

    def insert_text(self,text,physical_key=False):
        self._require_access()
        if physical_key and len(text)==1 and 32<=ord(text)<127:
            mapped=user32.VkKeyScanW(text)
            if mapped!=-1:
                vk=mapped&255;bits=(mapped>>8)&255
                if text.isalpha() and user32.GetKeyState(20)&1:bits^=1
                with _DISPATCH_LOCK:
                    self._require_foreground_in_bounds()
                    self.tap(vk,[value for mask,value in [(1,16),(2,17),(4,18)] if bits&mask])
                return
        units=self._text_units(text)
        if not units:return
        # Stream one logical character per SendInput call with an explicit
        # pause before identical consecutive units (or Enter). Blasting
        # repeated KEYEVENTF_UNICODE scan codes in one 0 ms batch causes
        # Windows Terminal / TSF to emit extra repeat copies (e.g. nn -> nnn).
        last=getattr(self,'_last_text_unit',None)
        char_delay=max(0.0,float(getattr(self,'text_char_delay',0.004)))
        repeat_delay=max(char_delay,float(getattr(self,'text_repeat_delay',0.018)))
        for idx,(unit_key,batch) in enumerate(units):
            if last is not None:
                prev_key,prev_at=last
                needed=repeat_delay if (unit_key==prev_key or prev_key=='enter') else (char_delay if idx>0 else 0.0)
                if needed>0:
                    wait=needed-(time.monotonic()-prev_at)
                    if wait>0:time.sleep(wait)
            with _DISPATCH_LOCK:
                self._require_foreground_in_bounds()
                self._send(batch)
            last=(unit_key,time.monotonic())
            self._last_text_unit=last
