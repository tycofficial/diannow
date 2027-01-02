"""Transactional window leases, independent of the encoder resolution."""
from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass

from . import windows as win
from .frames import CAPS


@dataclass(frozen=True)
class Viewport:
    width: int
    height: int
    zoom: float = 1.
    pixels: str = ""
    compact: bool = False

    @classmethod
    def parse(cls, data, tier=None):
        if not isinstance(data,dict):
            raise ValueError("缺少窗口大小")
        w,h,z = data.get("width"),data.get("height"),data.get("zoom",1)
        if type(w) is not int or type(h) is not int or type(z) not in (int,float):
            raise ValueError("窗口参数无效")
        if not (72<=w<=8192 and 64<=h<=8192 and .6<=z<=2.25 and .12<=w/h<=9):
            raise ValueError("窗口太窄，试试横屏或收起键盘")
        native = data.get('pixels','')
        if type(native) is not str or (native and (native not in CAPS or native!=tier)):
            raise ValueError('窗口像素与当前画质不匹配')
        compact = data.get('compact',False)
        if type(compact) is not bool:
            raise ValueError("窗口适配选项无效")
        return cls(w,h,z,native,compact)

    def matches(self, rect):
        w,h = rect.width,rect.height
        if min(w,h)<=0 or abs((w*self.height)/(h*self.width)-1)>.016+2/min(w,h):
            return False
        if self.pixels:
            wanted_w,wanted_h = self.fit()
            return w+4>=wanted_w and h+4>=wanted_h
        return True

    def fit(self, min_w=360,min_h=282,limit=2560,*,density=1.):
        # Change the logical size only for viewport or text-zoom changes.
        # A quality switch cannot silently make the same UI text smaller.
        ratio = self.width/self.height
        scale = density/self.zoom
        if self.pixels:
            wide,short = CAPS[self.pixels]
            if ratio < 1:
                wide,short = short,wide
            scale = min(wide/self.width,short/self.height)
            limit = min(limit,2560)
        w = max(self.width*scale,min_w,min_h*ratio)
        w = min(w,limit,limit*ratio)
        return max(128,round(w)),max(128,round(w/ratio))


class Bounds:
    """Learn the app's minimum and maximum extents from WM_WINDOWPOSCHANGED."""
    def __init__(self,view,initial):
        self.ratio = view.width/view.height
        self.goal = initial[0]
        self.low = max(128,128*self.ratio)
        self.high = min(3200,3200*self.ratio)

    def refine(self,asked,actual):
        for request,measured,weight in zip(asked,actual,(1.,self.ratio)):
            if measured>request+2:
                self.low = max(self.low,measured*weight)
            elif measured<request-2:
                self.high = min(self.high,measured*weight)
        if self.low>self.high+2:
            return None
        width = min(self.high,max(self.low,self.goal))
        return round(width),round(width/self.ratio)


@dataclass
class Target:
    mode: str
    panel: win.Screen | None = None
    app: win.App | None = None
    saved: win.Position | None = None
    view: Viewport | None = None
    detached: bool = False
    help: str = ""
    group: object | None = None
    # Per-viewer presentation choice. Never changes the Windows cursor.
    local_cursor: bool = False

    def rect(self):
        if self.app:
            if not self.app.available():
                raise RuntimeError("所选窗口已关闭")
            return win.window_box(self.app.hwnd)
        if self.panel:
            return self.panel.area
        raise RuntimeError("画面未准备好")

    def permitted(self, access):
        if access=="control":
            return True
        if access!="view" or self.mode!="isolated" or self.app or not self.panel:
            return False
        panels = win.screens()
        return self.panel in panels and win.remote_only(self.panel,panels)


def narrow_browser(app, view, work, density):
    # Normal Chromium chrome defaults to a 500-DIP minimum even for pages
    # supporting a phone viewport. Stay inside the work area for hit testing.
    if (not view.compact or view.pixels or view.width>=view.height or
            app.kind!="Chrome_WidgetWin_1" or
            app.name.casefold() not in ("chrome","msedge","chatgpt","codex")):
        return None
    ratio = view.width/view.height
    minimum = math.ceil(326*density)
    maximum = math.floor(min(work.width-4,(work.height-4)*ratio,2560*ratio))
    if maximum<math.ceil(304*density):
        return None
    width = min(maximum,max(minimum,view.fit(density=density)[0]))
    return width,round(width/ratio)


def normalize_for_fit(app, authorized, limit):
    hwnd = app.hwnd
    if not win.maximized(hwnd) and not win.minimized(hwnd):
        return True
    if not authorized() or not app.available():
        raise RuntimeError("操作权限已变化")
    # A minimized window may have been maximized before the user left it.
    # A GUI thread can finish its restore after its first WM_SIZE.
    fallback = not win.request_normal(app)
    retry = time.monotonic()+.15
    if fallback:
        win.show_async(hwnd,9)
    while time.monotonic()<limit:
        if not authorized() or not app.available():
            raise RuntimeError("操作权限已变化")
        if not win.maximized(hwnd) and not win.minimized(hwnd):
            return True
        if not fallback and time.monotonic()>=retry:
            fallback = True
            win.show_async(hwnd,9)
        time.sleep(.015)
    return not (win.maximized(hwnd) or win.minimized(hwnd))


def adjust(app, view, work, authorized):
    """Account for invisible borders and application minimum window sizes."""
    hwnd = app.hwnd
    if not app.available() or not authorized():
        raise RuntimeError("无法操作此窗口")
    waiting = "Windows 仍在还原窗口，暂时显示完整画面"
    if not normalize_for_fit(app,authorized,time.monotonic()+.55):
        return waiting
    if not authorized() or not app.available():
        raise RuntimeError("窗口不可用")
    win.activate(hwnd)
    if not win.style(hwnd,-16)&0x40000:
        return "该应用限制了窗口尺寸，已保留完整画面"
    density = win.window_density(hwnd)
    width,height = view.fit(density=density)
    bounds = Bounds(view,(width,height))
    tip = ""
    compact = False
    reposted = False
    budget = time.monotonic()+1.08
    for attempt in range(5):
        if time.monotonic()>=budget:
            break
        # Some applications maximize again when activated. Never learn
        # maximum constraints from that intermediate full-screen rectangle.
        if not normalize_for_fit(app,authorized,min(budget,time.monotonic()+.38)):
            return waiting
        outer,inner = win.window_box(hwnd,False),win.window_box(hwnd)
        change_x = inner.x-outer.x
        change_y = inner.y-outer.y
        left = work.x+max(0,(work.width-width)//2)
        top = work.y+max(0,(work.height-height)//2)
        box = win.Box(left-change_x,top-change_y,width+outer.width-inner.width,height+outer.height-inner.height)
        if not app.available() or not authorized():
            raise RuntimeError("操作权限已变化")
        native_check = not view.compact and app.kind=="Chrome_WidgetWin_1" and inner.width<500*density
        if (not native_check and abs(inner.width-width)+abs(inner.height-height)<=3
                and abs(outer.x-box.x)+abs(outer.y-box.y)<=6):
            return tip
        if not win.reposition(hwnd,box,compact=compact):
            break
        # SWP_ASYNCWINDOWPOS can update the position and then the outer
        # bounds before the DWM-visible client size. Do not infer an app's
        # size constraints from its old rectangle or a position-only move.
        end = min(budget,time.monotonic()+.255)
        stable = 0
        last = None
        while time.monotonic()<end:
            time.sleep(.016)
            if not authorized() or not app.available():
                raise RuntimeError("操作权限已变化")
            current = win.window_box(hwnd)
            measured = current.width,current.height
            if abs(current.width-width)+abs(current.height-height) <= 4:
                if not view.pixels and density!=win.window_density(hwnd):
                    break
                return tip
            stable = stable+1 if measured==last else 0
            last = measured
            if stable>=2 and measured!=(inner.width,inner.height) and time.monotonic()>end-.16:
                break
        actual = win.window_box(hwnd)
        moved = win.window_density(hwnd)
        if not view.pixels and moved!=density:
            density = moved
            width,height = view.fit(density=density)
            bounds = Bounds(view,(width,height))
            compact = False
            tip = ""
            continue
        if min(actual.width,actual.height)<2:
            break
        if win.maximized(hwnd) or win.minimized(hwnd):
            continue
        if (not reposted and (actual.width,actual.height)==(inner.width,inner.height)
                and not view.matches(actual) and not compact and attempt<4):
            reposted = True
            # A slow GUI may still be restoring from maximized state. Reuse
            # the same request, never manufacture a rotation or resize jiggle.
            continue
        tip = "受应用尺寸限制，已按可用大小适配" if view.pixels else ""
        if abs(actual.width/actual.height/bounds.ratio-1)<.012 and view.matches(actual):
            return tip
        if compact:
            break
        if actual.width>width+2 and (actual.width/bounds.ratio>work.height or actual.width>1.08*width):
            narrow = narrow_browser(app,view,work,density)
            if narrow:
                width,height = narrow
                compact = True
                continue
        changed = bounds.refine((width,height),(actual.width,actual.height))
        if not changed or changed==(width,height):
            break
        width,height = changed
    return "应用限制了宽高，已按实际比例完整显示"


class Layout:
    """Control the lifecycle of displays and windows on behalf of all viewers."""
    def __init__(self):
        self.mu = threading.RLock()
        self.windows = {}
        self.reserved = {}
        self.created = None
        self.last_attempt = -1e8
        self.original = None
        self.hires = set()

    def _independent(self, panels):
        return next((p for p in panels if win.remote_only(p,panels)),None)

    def _workspace(self, panels):
        ready = self._independent(panels)
        if ready or time.monotonic()-self.last_attempt<45:
            return ready
        self.last_attempt = time.monotonic()
        # Never install or restart a driver, extend a physical panel, or break a clone.
        idle = next((a for a in win.adapters() if win.virtual(a) and not a.flags&1),None)
        if not idle or not panels:
            return None
        x = max(p.area.x+p.area.width for p in panels)
        for w,h in ((1920,1080),(1280,720),(800,600)):
            if win.active_mode(idle.id,w,h,x,0):
                self.created = idle.id
                for _ in range(5):
                    time.sleep(.08)
                    ready = self._independent(win.screens())
                    if ready and ready.name==idle.id:
                        return ready
                self._retire()
                break
        return None

    def _retire(self):
        if not self.created or self.reserved:
            return
        panels = win.screens()
        screen = next((s for s in panels if s.name==self.created),None)
        if screen and win.remote_only(screen,panels):
            if not win.active_mode(screen.name,0,0,screen.area.x,screen.area.y):
                return
        self.created = None

    def release_resolution(self, owner):
        with self.mu:
            self.hires.discard(owner)
            if not self.hires and self.original:
                old = self.original
                now = next((s for s in win.screens() if s.primary and s.name==old.name),None)
                if now and (now.area.width,now.area.height)==(1920,1080):
                    if not win.active_mode(old.name,old.area.width,old.area.height):
                        return False
                self.original = None
            return True

    def desktop(self, owner, *, view_only=False, high=False, index=0):
        with self.mu:
            if not high or view_only:
                self.release_resolution(owner)
            panels = win.screens()
            if view_only:
                selected = self._independent(panels)
                if not selected or selected.name==self.created:
                    raise RuntimeError("电脑已开盖，当前没有可单独查看的虚拟屏")
                return Target("isolated",panel=selected)
            panel = next((p for p in panels if (p.number==index if index else p.primary)),None)
            if not panel or panel.name==self.created:
                raise RuntimeError("该显示器已离线")
            tip = ""
            if high and panel.primary:
                if panel.area.width<1920 and panel.area.height<=1080:
                    if win.active_mode(panel.name,1920,1080):
                        self.original = self.original or panel
                        self.hires.add(owner)
                        time.sleep(.09)
                        panel = next((p for p in win.screens() if p.primary),panel)
                if self.original:
                    self.hires.add(owner)
                if panel.area.width<2560:
                    tip = "原屏实际为 %d × %d，2K 是传输上限" % (panel.area.width,panel.area.height)
            return Target("desktop",panel=panel,help=tip)

    def application(self, owner, app, view, allowed):
        with self.mu:
            if not allowed() or not app.available():
                raise RuntimeError("此窗口已不可用")
            if self.windows.get(app.hwnd,owner)!=owner:
                raise RuntimeError("该窗口正在另一台设备使用")
            previous = self.reserved.get((owner,app.hwnd))
            if previous and previous.app.owner!=app.owner:
                raise RuntimeError("窗口已重新打开，请刷新列表")
            panels = win.screens()
            main = next((p for p in panels if p.primary),None)
            if main is None:
                raise RuntimeError("Windows 尚未提供桌面")
            created = previous is None
            if created:
                saved = win.window_position(app.hwnd)
                previous = Target("window",app=app,saved=saved)
                self.windows[app.hwnd] = owner
                self.reserved[owner,app.hwnd] = previous
            try:
                screen = self._workspace(panels) or main
                hint = adjust(app,view,screen.work,allowed)
                previous.view,previous.panel,previous.help = view,screen,hint
                previous.detached = screen.name!=main.name
                return previous
            except Exception:
                # A rejected resize must not release an existing viewer while
                # they are still capturing the same window.
                if created:
                    self.release(owner,previous)
                raise

    def release(self, owner, target=None, *, minimize_if=None):
        with self.mu:
            for (user,hwnd),lease in tuple(self.reserved.items()):
                if user!=owner or (target is not None and target is not lease):
                    continue
                take_down = bool(target is lease and minimize_if and minimize_if())
                posted = win.restore_window(lease.app,lease.saved,minimize=take_down)
                if take_down and posted:
                    # SetWindowPlacement can be asynchronous across threads.
                    # Wait briefly for the old request before allowing a handoff.
                    deadline = time.monotonic()+.32
                    while (time.monotonic()<deadline and lease.app.available()
                           and not win.minimized(hwnd)):
                        time.sleep(.012)
                self.reserved.pop((user,hwnd),None)
                self.windows.pop(hwnd,None)
            self._retire()
            if target is None:
                self.release_resolution(owner)
