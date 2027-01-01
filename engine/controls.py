"""Apply normalized viewer input to the current, authorized surface only."""
from __future__ import annotations

import asyncio
import ctypes as c
import math
import time
from ctypes import wintypes as w

from . import windows as win


class Pointer(c.Structure):
    _fields_ = [("dx",w.LONG),("dy",w.LONG),("data",win.U),("flags",win.U),("when",win.U),("extra",win.W)]


class Key(c.Structure):
    _fields_ = [("vk",w.WORD),("scan",w.WORD),("flags",win.U),("when",win.U),("extra",win.W)]


class Detail(c.Union):
    _fields_ = [("pointer",Pointer),("key",Key)]


class Input(c.Structure):
    _anonymous_ = ("detail",)
    _fields_ = [("kind",win.U),("detail",Detail)]


submit = win.entry(win.user,"SendInput",win.U,win.U,win.P,win.I)
metric = win.entry(win.user,"GetSystemMetrics",win.I,win.I)
to_client = win.entry(win.user,"ScreenToClient",win.B,win.H,win.P)
child_hit = win.entry(win.user,"ChildWindowFromPointEx",win.H,win.H,w.POINT,win.U)
as_key = win.entry(win.user,"MapVirtualKeyW",win.U,win.U,win.U)
is_down = win.entry(win.user,"GetAsyncKeyState",c.c_short,win.I)
BUTTON = {"left":(2,4,0x201,0x202,1),"right":(8,16,0x204,0x205,2),"middle":(32,64,0x207,0x208,16)}
CODES = {
    "ControlLeft":0xa2,"ControlRight":0xa3,"ShiftLeft":0xa0,"ShiftRight":0xa1,
    "AltLeft":0xa4,"AltRight":0xa5,"MetaLeft":91,"MetaRight":92,
    "Space":32,"Enter":13,"Tab":9,"Backspace":8,"Delete":46,"Escape":27,
    "ArrowUp":38,"ArrowDown":40,"ArrowLeft":37,"ArrowRight":39,"Home":36,"End":35,
    "PageUp":33,"PageDown":34,"Insert":45,"CapsLock":20,"NumLock":144,"ScrollLock":145,
    "BracketLeft":219,"BracketRight":221,"Backslash":220,"Slash":191,"Minus":189,
    "Equal":187,"Semicolon":186,"Quote":222,"Comma":188,"Period":190,"Backquote":192,
    "NumpadAdd":107,"NumpadDivide":111,"NumpadMultiply":106,"NumpadSubtract":109,
    "NumpadEnter":13,"NumpadDecimal":110,"ContextMenu":93,"Pause":19,
    **{"Key"+chr(i):i for i in range(65,91)},**{"Digit"+str(i):48+i for i in range(10)},
    **{"F"+str(i):111+i for i in range(1,25)},**{"Numpad"+str(i):96+i for i in range(10)}
}
EXTENDED = {*range(33,41),45,46,91,92,93,111,144,163,165}


def dispatch(events):
    if not events:
        return
    data = (Input*len(events))(*events)
    if submit(len(data),data,c.sizeof(Input))!=len(data):
        raise RuntimeError("Windows 未接受输入，请检查锁屏和应用权限")


def key(code, release=False):
    vk = CODES[code]
    flags = (1 if vk in EXTENDED or code=="NumpadEnter" else 0) | (2 if release else 0)
    return Input(kind=1,key=Key(vk,as_key(vk,0)&255,flags))


def mouse(flags, data=0, x=0,y=0):
    return Input(kind=0,pointer=Pointer(x,y,data&0xffffffff,flags))


def number(value,lo,hi):
    if type(value) not in (float,int) or not math.isfinite(value):
        raise ValueError("无效坐标")
    return min(hi,max(lo,value))


def coordinate(x,y):
    left,top,width,height = (metric(n) for n in (76,77,78,79))
    if not (left<=x<left+width and top<=y<top+height):
        return None
    return mouse(0xc001,x=min(65535,((x-left)*65536+32768)//width),
                 y=min(65535,((y-top)*65536+32768)//height))


def local_point(hwnd,x,y):
    pt = w.POINT(x,y)
    win.is_ok(to_client(hwnd,c.byref(pt)),"无法定位窗口")
    return pt


def child_point(hwnd,x,y):
    for _ in range(9):
        p = local_point(hwnd,x,y)
        child = child_hit(hwnd,p,7)
        if not child or child==hwnd:
            return hwnd,p
        hwnd = child
    return hwnd,local_point(hwnd,x,y)


def packed(x,y):
    return (x&65535)|((y&65535)<<16)


def exposed_work(work, window, x, y):
    """Exclude a visible shell bar at the proposed landing point.

    On auto-hide desktops Windows can report rcWork equal to the entire
    monitor, even while the taskbar is covering a strip of that monitor.
    Never infer work-area changes from unrelated foreground applications.
    """
    top = win.front_at(x,y)
    if not top or top==window or win.class_name(top) not in ("Shell_TrayWnd","Shell_SecondaryTrayWnd"):
        return work
    try:
        bar = win.window_box(top,False)
    except RuntimeError:
        return work  # Explorer withdrew the bar during the hit test.
    left,top = max(work.x,bar.x),max(work.y,bar.y)
    right = min(work.x+work.width,bar.x+bar.width)
    bottom = min(work.y+work.height,bar.y+bar.height)
    if not (left<=x<right and top<=y<bottom):
        return work
    width,height = right-left,bottom-top
    if width>=work.width*.75 and height<work.height*.4:
        if top==work.y or bottom==work.y+work.height:
            return win.Box(work.x,bottom if top==work.y else work.y,work.width,work.height-height)
    if height>=work.height*.75 and width<work.width*.4:
        if left==work.x or right==work.x+work.width:
            return win.Box(right if left==work.x else work.x,work.y,work.width-width,work.height)
    return work


class InputDesk:
    def __init__(self, allowed):
        self.allowed = allowed
        self.held = {}
        self.buttons = {}
        self.external = {}
        self.last = time.monotonic()
        self.hover = (.5,.5)
        self.last_number = -1
        self.revision = 0

    def release(self, *, pointer_only=False):
        self.revision += 1
        events = [] if pointer_only else [key(k,True) for k in reversed(self.held)]
        for button,(handle,location) in self.buttons.items():
            info = BUTTON[button]
            if handle:
                win.post(handle,info[3],0,location)
            else:
                events.append(mouse(info[1]))
        self.buttons.clear()
        if not pointer_only:
            self.held.clear()
            self.external.clear()
            self.last_number = -1
        if events:
            try:
                dispatch(events)
            except RuntimeError:
                pass

    def expire(self):
        if (self.held or self.buttons) and time.monotonic()-self.last>12:
            self.release()

    def _focus(self, target):
        if not target.app:
            return
        group = getattr(target,"group",None)
        app = group.key_app() if group else target.app
        if not app.available() or win.minimized(app.hwnd):
            raise RuntimeError("窗口已关闭")
        if not win.enabled(app.hwnd):
            raise RuntimeError("请先操作上层弹窗")
        if win.foreground()!=app.hwnd:
            win.activate(app.hwnd)
        if win.foreground()!=app.hwnd or not app.available():
            raise RuntimeError("请先点选要输入的窗口")
        return app.hwnd

    def keyboard(self, target, msg):
        action = msg["do"]
        if action=="up":
            # Only release keys this viewer actually pressed. Windows key
            # state is global. Reacquiring focus here could leave Ctrl stuck.
            code = msg.get("code")
            if code in self.held:
                dispatch([key(code,True)])
                del self.held[code]
            self.external.pop(code,None)
            return
        focused = self._focus(target)
        if action=="text":
            text = msg["text"]
            if not isinstance(text,str) or not 1<=len(text)<=4096:
                raise ValueError("每次可输入 1 至 4096 字")
            raw = text.replace("\r\n","\n").encode("utf-16-le")
            events = []
            for i in range(0,len(raw),2):
                char = int.from_bytes(raw[i:i+2],"little")
                if char in (10,13):
                    events.extend([key("Enter"),key("Enter",True)])
                else:
                    events.extend(Input(kind=1,key=Key(0,char,flags)) for flags in (4,6))
                if len(events)>=128:
                    if not self.allowed() or (focused and win.foreground()!=focused):
                        raise PermissionError()
                    dispatch(events)
                    events = []
            if not self.allowed() or (focused and win.foreground()!=focused):
                raise PermissionError()
            dispatch(events)
            return
        if action=="combo":
            codes = msg.get("codes")
            if not isinstance(codes,list) or not 1<=len(codes)<=6 or any(code not in CODES for code in codes):
                raise ValueError("快捷键不可用")
            keys = [k for k in codes if k not in self.held]
            dispatch([key(k) for k in keys]+[key(k,True) for k in reversed(keys)])
            return
        code = msg["code"]
        if code not in CODES:
            raise ValueError("该按键暂不支持")
        if action=="down":
            if len(self.held)>=16 and code not in self.held:
                self.release()
                raise ValueError("同时按键过多")
            if code not in self.held and is_down(CODES[code])&0x8000:
                self.external[code] = True
                return
            dispatch([key(code)])
            self.held[code] = True

    def _direct(self, app, x, y, button, action, delta, horizontal=False):
        # An enlarged app can extend beyond the physical desktop. Address its
        # own visible child only. A screen-edge click on a different app is unsafe.
        if not self.allowed() or not app.available():
            raise PermissionError("此时无法操作窗口")
        held = self.buttons.get(button) if action=="release" else None
        if action=="move":
            held = next((v for v in self.buttons.values() if v[0]),None)
        if held and held[0]:
            h = held[0]
            if win.ancestor(h,2)!=app.hwnd:
                raise RuntimeError("原控件已经关闭")
            p = local_point(h,x,y)
        else:
            h,p = child_point(app.hwnd,x,y)
        if win.pid(h)!=app.owner:
            raise RuntimeError("窗口中的内容由另一进程管理，请缩小窗口后重试")
        where = packed(p.x,p.y)
        flags = sum(BUTTON[b][4] for b in self.buttons)
        if action=="move":
            win.post(h,0x200,flags,where)
        elif action=="wheel":
            win.post(h,0x20e if horizontal else 0x20a,flags|((delta&65535)<<16),packed(x,y))
        else:
            info = BUTTON[button]
            if action in ("press","tap","double"):
                win.post(h,info[2],flags|info[4],where)
                self.buttons[button]=(h,where)
            if action in ("release","tap","double"):
                self.buttons.pop(button,None)
                win.post(h,info[3],flags&~info[4],where)
            if action=="double":
                win.post(h,info[2]+2,flags|info[4],where)
                win.post(h,info[3],flags&~info[4],where)

    def reveal_plan(self, target, msg):
        # WGC can see a whole window larger than a monitor, while real cursor
        # input is limited to the visible desktop. Keep the chosen size and
        # move only a leased window, never the monitor or a different app.
        if (msg["op"]!="pointer" or msg.get("do") not in ("tap","press","double","wheel")
                or not target or target.mode!="window" or not target.app or not target.panel
                or not target.view or self.buttons or not self.allowed()
                or getattr(getattr(target,"group",None),"layers",())):
            return None
        area = target.rect()
        work = target.panel.work
        px,py = (number(msg.get(axis,prior),0.,1.) for axis,prior in zip(("u","v"),self.hover))
        x,y = area.point(px,py)
        def origin(start,extent,pos,low,room):
            if low<=pos<low+room:
                return start
            if extent<=room:
                return max(low,min(start,low+room-extent))
            # Either edge alone can miss the middle of a portrait 2K
            # window taller than two work areas. Clamp the nearest feasible
            # placement with this particular control near the work center.
            centered = start + low + room//2 - pos
            return max(low+room-extent,min(low,centered))
        def placement(span):
            return (origin(area.x,area.width,x,span.x,span.width),
                    origin(area.y,area.height,y,span.y,span.height))
        dx,dy = placement(work)
        exposed = exposed_work(work,target.app.hwnd,x+dx-area.x,y+dy-area.y)
        if exposed!=work:
            dx,dy = placement(exposed)
        if (dx,dy)!=(area.x,area.y):
            return dx,dy

    async def reveal(self, target, point, current):
        app = target.app
        if not current() or not app.available() or win.minimized(app.hwnd) or win.maximized(app.hwnd):
            return
        area = target.rect()
        outer = win.window_box(app.hwnd,False)
        dx,dy = point
        # Async, no resize, no focus or z-order changes. Continue servicing
        # frames and heartbeats while the application's UI thread moves.
        if not current() or not win.place(app.hwnd,None,dx+outer.x-area.x,dy+outer.y-area.y,0,0,0x4015):
            return
        until = time.monotonic()+.22
        while current() and time.monotonic()<until:
            await asyncio.sleep(.009)
            if not current():
                return
            after = target.rect()
            if abs(after.x-dx)+abs(after.y-dy)<=3:
                return

    def pointer(self, target, msg):
        action = msg["do"]
        area = target.rect()
        if action=="relative":
            u = self.hover[0]+number(msg.get("dx",0),-8192,8192)/area.width
            v = self.hover[1]+number(msg.get("dy",0),-8192,8192)/area.height
            action = "move"
        else:
            u,v = msg.get("u",self.hover[0]),msg.get("v",self.hover[1])
        self.hover = number(u,0.,1.),number(v,0.,1.)
        x,y = area.point(*self.hover)
        button = msg.get("button","left")
        if button not in BUTTON:
            raise ValueError("未知按键")
        delta = round(number(msg.get("delta",0),-2400,2400))
        if action not in ("press","release","tap","double","move","wheel"):
            return
        app,ime = target.app,False
        group = getattr(target,"group",None)
        if app and group:
            try:
                app,x,y,ime = group.route(area,x,y,msg.get("mark"))
            except (RuntimeError,PermissionError):
                if self.buttons:
                    self.release(pointer_only=True)
                if action not in ("release","relative","move"):
                    raise
                return
        move = coordinate(x,y)
        if app:
            if not app.available() or win.minimized(app.hwnd) or not win.enabled(app.hwnd):
                self.release(pointer_only=True)
                raise RuntimeError("请先恢复当前窗口")
            if move is None or any(h for h,_ in self.buttons.values()):
                if not self.buttons or all(h for h,_ in self.buttons.values()):
                    self._direct(app,x,y,button,action,delta,msg.get("horizontal") is True)
                    return
            else:
                top = win.front_at(x,y)
                # A candidate strip must not steal keyboard focus from its edit.
                decorated = (ime and top and top==win.related(app.hwnd,4)
                             and win.pid(top)==app.owner and win.class_name(top).casefold().startswith(
                                 "wetype.nativecandidate.decoration."))
                if top!=app.hwnd and not decorated:
                    if (not ime and not self.buttons and action not in ("release","move")
                            and not (top and win.ancestor(top,3)==app.hwnd)
                            and not (group and group.layers)):
                        win.activate(app.hwnd)
                    if win.front_at(x,y)!=app.hwnd:
                        if self.buttons:
                            self.release(pointer_only=True)
                        return
                if ime and (not group or not group.ime_focused()):
                    return
        if not move:
            if self.buttons:
                self.release()
            return
        ops = [move]
        if action=="wheel":
            ops.append(mouse(0x1000 if msg.get("horizontal") else 0x0800,delta))
        elif action in ("tap","double"):
            ops.extend([mouse(BUTTON[button][0]),mouse(BUTTON[button][1])]*(2 if action=="double" else 1))
        elif action=="press" and button not in self.buttons:
            ops.append(mouse(BUTTON[button][0]))
            self.buttons[button]=(0,0)
        elif action=="release" and self.buttons.pop(button,None) is not None:
            ops.append(mouse(BUTTON[button][1]))
        if self.allowed():
            dispatch(ops)

    def handle(self, target, msg):
        self.last = time.monotonic()
        if msg.get("do")=="clear":
            self.release()
            return
        if not self.allowed() or not target or target.mode not in ("window","desktop"):
            raise PermissionError("此时无法控制电脑")
        serial = msg.get("seq")
        if type(serial) is int:
            # Unreliable motion may arrive after a later click. Never discard a
            # reliable key-up or button release because a motion overtook it.
            if serial<=self.last_number and msg.get('do')=='move':
                return
            self.last_number = max(serial,self.last_number)
        if msg["op"]=="key":
            self.keyboard(target,msg)
        elif msg["op"]=="pointer":
            self.pointer(target,msg)
