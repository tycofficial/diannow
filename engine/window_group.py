"""Window-only capture membership and reversible placement. Never take a desktop crop."""
from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import PureWindowsPath

from . import windows as win


CANDIDATE = "wetype.nativecandidate.direct2d."
DECORATION = "wetype.nativecandidate.decoration."
SKIP = {"ime","msctfime ui","tooltips_class32","sysshadow","workerw","progman",
        "shell_traywnd","shell_secondarytraywnd","taskswitcherwnd","xamlexplorerhostislandwindow"}
WEIXIN = {"weixin","wechat","wechatappex"}
MAX_PANELS = 3
MAX_PIXELS = 12_000_000


def owner_reaches(hwnd, roots):
    seen = {hwnd}
    for _ in range(12):
        hwnd = win.related(hwnd,4)  # GW_OWNER is not the process ID.
        if not hwnd or hwnd in seen:
            return False
        if hwnd in roots:
            return True
        seen.add(hwnd)
    return False


def wetype(app):
    if not app.kind.casefold().startswith(CANDIDATE):
        return False
    path = win.process_path(app.owner).casefold()
    return path.endswith("\\wetype_renderer.exe") and "\\tencent\\wetype\\" in path


def wx_relation(root, pid):
    if root.name.casefold() not in WEIXIN:
        return False
    if pid==root.owner:
        return True
    base = win.process_path(root.owner).casefold()
    path = win.process_path(pid).casefold()
    if not base or not path:
        return False
    if base==path:
        # A different desktop WeChat process can be a different account.
        return PureWindowsPath(path).stem=="wechatappex"
    return (PureWindowsPath(path).name=="wechatappex.exe" and
            ("\\xplugin\\plugins\\radiumwmpf\\" in path or "\\tencent\\weixin\\" in path)
            and PureWindowsPath(base).stem in WEIXIN)


def fit_layer(root, box, ime=False):
    """Keep every edge reachable, including a menu beyond the main frame."""
    w,h = root.width,root.height
    if min(w,h,box.width,box.height)<=0:
        raise ValueError()
    x,y = box.x-root.x,box.y-root.y
    margin = min(6,w//30,h//30)
    scale = min(1.,(w-2*margin)/box.width,(h-2*margin)/box.height)
    if ime:
        # Keep tiny candidate rows usable when the viewer downscales a large app.
        scale = min((w-2*margin)/box.width,(h-2*margin)/box.height,2.5,
                    max(1.,min(w,h)*.055/box.height))
    elif 0<=x and 0<=y and x+box.width<=w and y+box.height<=h:
        return win.Box(x,y,box.width,box.height)
    width,height = max(1,round(box.width*scale)),max(1,round(box.height*scale))
    if not ime and (x+box.width<=0 or x>=w or y+box.height<=0 or y>=h):
        x,y = (w-width)//2,(h-height)//2
    if ime and y+height>h and y>=height+30:
        y -= height+30
    x = min(w-width-margin,max(margin,x))
    y = min(h-height-margin,max(margin,y))
    return win.Box(x,y,width,height)


@dataclass(frozen=True)
class Layer:
    app: win.App
    source: win.Box
    dest: win.Box
    ime: bool = False

    def contains(self,x,y):
        d = self.dest
        return d.x<=x<d.x+d.width and d.y<=y<d.y+d.height

    def point(self,x,y):
        d = self.dest
        return self.source.point((x-d.x)/max(1,d.width-1),(y-d.y)/max(1,d.height-1))

    def live(self):
        a = self.app
        try:
            return (a.available() and not win.minimized(a.hwnd) and not win.cloaked(a.hwnd)
                    and win.window_box(a.hwnd)==self.source)
        except (RuntimeError,OSError):
            return False

    def message(self):
        b = self.dest
        return dict(hwnd=self.app.hwnd,pid=self.app.owner,kind=self.app.kind,ime=self.ime,
                    dest=[b.x,b.y,b.width,b.height])


def above(hwnd):
    handles = []
    @win.win_cb
    def collect(h,unused):
        if h==hwnd:
            return False
        if win.visible(h) and not win.minimized(h):
            handles.append(h)
        return True
    win.enum_windows(collect,0)
    return handles


def discover(root, remembered, armed):
    """Read only identities, rectangles and owner chains. Never scrape text."""
    if not root.available() or win.minimized(root.hwnd) or win.cloaked(root.hwnd):
        return None,(),()
    area = win.window_box(root.hwnd)
    if min(area.width,area.height)<2:
        return None,(),()
    front = win.foreground()
    anchors = {root.hwnd}
    # Keep a verified independent chat linked only while it stays visible.
    for item in remembered:
        if item.available() and not win.minimized(item.hwnd) and not win.cloaked(item.hwnd):
            anchors.add(item.hwnd)
    candidates,normal,linked = [],[],[]
    family = root.name.casefold() in WEIXIN
    if family and armed and front and front!=root.hwnd and win.visible(front) and not win.cloaked(front):
        if wx_relation(root,win.pid(front)):
            anchors.add(front)
    used = 0
    for hwnd in above(root.hwnd):
        kind = win.class_name(hwnd)
        low = kind.casefold()
        if not kind or low in SKIP or low.startswith(DECORATION):
            continue
        ime = low.startswith(CANDIDATE)
        if not ime and len(normal)>=MAX_PANELS:
            continue
        pid = win.pid(hwnd)
        if not pid:
            continue
        item = win.App(hwnd,pid,"","",kind)
        if ime:
            if candidates or not wetype(item):
                continue
        else:
            if win.style(hwnd,-20)&0x20:  # WS_EX_TRANSPARENT helper
                continue
            owned = owner_reaches(hwnd,anchors)
            # System popup menus sometimes have no GW_OWNER. Limit them to the
            # foreground window's UI thread, never a whole process or desktop.
            if (not owned and low=="#32768" and front in anchors and pid==win.pid(front)
                    and win.thread_of(hwnd,None)==win.thread_of(front,None)):
                owned = True
            if not owned and hwnd not in anchors:
                continue
            if pid!=root.owner and not wx_relation(root,pid):
                continue
            if not owned and (not family or hwnd!=front and item not in remembered):
                continue
            if not owned and (win.style(hwnd,-20)&0x08000000 or low.startswith("wetype.")):
                continue
        if win.cloaked(hwnd):
            continue
        try:
            rect = win.window_box(hwnd)
            pixels = rect.width*rect.height
            if min(rect.width,rect.height)<12 or max(rect.width,rect.height)>8192:
                continue
            if pixels>MAX_PIXELS or (not ime and used+pixels>MAX_PIXELS):
                continue
            layer = Layer(item,rect,fit_layer(area,rect,ime),ime)
        except (RuntimeError,OSError,ValueError):
            continue
        if ime:
            candidates.append(layer)
        else:
            if not owned:
                linked.append(item)
            normal.append(layer)
            used += pixels
    # The candidate window is owned by a system-wide service. It belongs here
    # only while the selected application or a verified popup owns focus.
    if front!=root.hwnd and not any(x.app.hwnd==front for x in normal):
        candidates.clear()
    return area,tuple(reversed(normal))+tuple(candidates),tuple(linked)


class WindowGroup:
    def __init__(self, root):
        self.root = root
        self.ticket = self.version = self.painted = 0
        self.area = None
        self.layers = self.links = ()
        self.recent = self.armed = 0.
        self.checked = 0.

    def note(self, msg):
        action = msg.get("do")
        if action in ("move","relative","clear","up"):
            return
        now = time.monotonic()
        self.recent = now+1.25
        if action in ("press","tap","double","release","combo","down"):
            self.armed = now+4.

    def inspect(self):
        return discover(self.root,self.links,time.monotonic()<self.armed)

    def revise(self, sample, ticket, version):
        area,layers,links = sample
        self.links = links
        if area is None:
            layers = ()
        changed = (self.layers!=layers or self.ticket!=ticket or self.area!=area)
        had = bool(self.layers) or self.version and self.ticket==ticket
        self.area,self.layers,self.ticket = area,layers,ticket
        if not changed:
            return None
        if not layers and not had:
            self.version = self.painted = 0
            return None
        self.version = version
        self.painted = -1
        return dict(op="layers",ticket=ticket,version=version,
                    size=[area.width,area.height] if area else [1,1],
                    items=[item.message() for item in layers])

    def present(self,ticket,mark):
        if ticket!=self.ticket or mark>>4!=self.version or self.painted==mark:
            return False
        self.painted = mark
        return True

    def shown(self,index):
        return self.painted>=0 and bool(self.painted & (1<<index))

    def foremost_popup(self):
        for layer in reversed(self.layers):
            if not layer.ime:
                return layer
        return None

    def key_app(self):
        front = win.foreground()
        for layer in reversed(self.layers):
            if not layer.ime and layer.app.hwnd==front and layer.live() and win.enabled(front):
                return layer.app
        if front==self.root.hwnd and win.enabled(front):
            return self.root
        layer = self.foremost_popup()
        if layer and layer.live() and win.enabled(layer.app.hwnd):
            return layer.app
        if not win.enabled(self.root.hwnd):
            raise RuntimeError("请先操作上层弹窗")
        return self.root

    def route(self,area,x,y,mark):
        if self.painted<0 or (mark is not None and mark!=self.painted):
            raise RuntimeError("窗口正在更新，请稍后再点")
        if self.layers and area!=self.area:
            raise RuntimeError("窗口位置已变化")
        for i in range(len(self.layers)-1,-1,-1):
            layer = self.layers[i]
            if not layer.contains(x-area.x,y-area.y):
                continue
            if not self.shown(i) or not layer.live() or not win.enabled(layer.app.hwnd):
                raise RuntimeError("弹窗正在更新，请稍后再点")
            if layer.ime and not self.ime_focused():
                raise PermissionError()
            return layer.app,*layer.point(x-area.x,y-area.y),layer.ime
        if not win.enabled(self.root.hwnd):
            raise RuntimeError("请先操作上层弹窗")
        return self.root,x,y,False

    def ime_focused(self):
        front = win.foreground()
        return front==self.root.hwnd or any(
            not r.ime and r.app.hwnd==front and r.live() for r in self.layers)

    def cursor(self,area,x,y):
        for i in range(len(self.layers)-1,-1,-1):
            r = self.layers[i]
            box = r.source
            if (self.shown(i) and box.x<=x<box.x+box.width and box.y<=y<box.y+box.height
                    and win.front_at(x,y)==r.app.hwnd):
                dx,dy = r.dest.point((x-box.x)/max(1,box.width-1),(y-box.y)/max(1,box.height-1))
                return area.x+dx,area.y+dy
        return x,y
