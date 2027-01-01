"""Private localhost fixture. Uses a disposable pairing and a test-owned window only."""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from aiohttp import web

from engine import windows as win
from engine.access import pack,sign,vault,wire
from engine.host import Host
from engine.layout import Target
from engine.session import Session
from engine.power import Power
from engine.sound import Cushion
from tests.soak import resources
from tests.route import public_candidates,inspect_path

PROJECT = Path(__file__).resolve().parents[1]


def ephemeral(folder, password):
    salt = secrets.token_bytes(24)
    secret = hashlib.pbkdf2_hmac("sha256",password.encode(),salt,600000)
    verifier = hashlib.sha256(sign(secret,"Client Key")).digest()
    account = dict(authEpoch=secrets.token_hex(16),
                   captcha=dict(rounds=600000,salt=wire(salt),stored=wire(verifier)))
    (folder/"password-verifier.dpapi").write_bytes(vault(pack(account),True))
    (folder/"pair.dpapi").write_bytes(vault(secrets.token_bytes(32),True))


class DummyRouter:
    def request(self,*_):
        pass

    def release(self,*_):
        pass


class LabPower(Power):
    """Exercise the service modes but never address a monitor or power plan."""
    def set(self, mode, **ignored):
        return super().set(mode, screen=False)

    def cycle(self):
        raise AssertionError('No machine changes during lab tests')


class SyntheticGuard:
    """Only used by the generated workload. No real input or capture access."""
    mode, epoch, opened = "control", 1, False

    def __init__(self, on_change):
        self.changed = on_change

    def change(self, value):
        if value not in ('locked','control','view'):
            raise ValueError()
        if self.mode!=value:
            self.mode = value
            self.epoch += 1
            self.changed(value)

    def stop(self):
        pass


class SilentLine:
    def __init__(self,role,allowed):
        self.role = role
        self.data = Cushion()
        self.underruns = 0

    @property
    def last_tick(self):
        return time.monotonic()

    def open(self):
        pass

    def close(self):
        pass


class TestLayout:
    def __init__(self, app):
        from engine.layout import Layout
        self.actual = Layout()
        self.actual.last_attempt = float("inf")
        self.app = app
        self.created = None

    def desktop(self,*args,**kwargs):
        return Target("desktop",app=self.app,panel=next(p for p in win.screens() if p.primary))

    def application(self,owner,app,*args):
        assert app==self.app
        return self.actual.application(owner,app,*args)

    def release(self,owner,target=None,*,minimize_if=None):
        if not target or target.mode=="window":
            self.actual.release(owner,target,minimize_if=minimize_if)

    def release_resolution(self,_):
        return True


class DelayedLayout:
    """A synthetic tablet requests a new app while Windows still reports 4:3."""
    def __init__(self):
        from types import SimpleNamespace
        self.app = None
        self.apps = {str(i):SimpleNamespace(hwnd=i,owner=1,title="Chart "+str(i),name="Fixture",kind="Chart",available=lambda:True)
                     for i in (1,2,3)}
        self.current = None
        self.push = None

    def desktop(self,*args,**kwargs):
        return Target("desktop")

    def application(self,owner,app,view,allowed):
        assert app in self.apps.values() and allowed()
        if self.current and self.current.app is app:
            self.current.view=view
            self.current.help=""
            self.current.size=view.fit()
            self.push(dict(op="shape",size=self.current.size))
            return self.current
        target = self.current = Target("window",app=app,view=view,help="应用限制了宽高，已按实际比例完整显示")
        target.size = (800,600) if app.hwnd==1 else (1280,720) if app.hwnd==2 else (900,900)
        target.rect = lambda: win.Box(0,0,*target.size)
        return target

    def release(self,owner,target=None,**kwargs):
        if not target or target is self.current:
            self.current = None

    def release_resolution(self,_):
        pass


class LabSession(Session):
    async def negotiate(self,sdp):
        if not self.host.reflect:
            return await super().negotiate(sdp)
        from engine.ice import answer
        from engine.negotiation import digest
        sdp = public_candidates(sdp)
        def ice_message():
            print("ice-status",self.pc.iceConnectionState,inspect_path(self.pc),file=sys.stderr,flush=True)
        self.pc.on("iceconnectionstatechange",ice_message)
        reply = public_candidates(await answer(self.pc,sdp,self.host.servers,paired=self.device.startswith("d-")))
        print("public-candidate-counts",sdp.count("a=candidate:"),reply.count("a=candidate:"),
              "trusted",self.device.startswith("d-"),file=sys.stderr,flush=True)
        if "a=candidate:" not in reply:
            raise RuntimeError("Gateway reflection needs a server-reflexive address")
        self.answer_digest = digest(reply)
        return reply

    def __init__(self,*args):
        super().__init__(*args)
        self.audio.factory = SilentLine
        if self.host.calibration:
            from tests.calibration import Calibration
            self.audio.factory = Calibration
        if getattr(self.host,'generated',False):
            self.video.worker_module = 'tests.feed'
        real_select = self.video.select
        async def test_selection(target, profile, avoid=''):
            if isinstance(self.host.layout,DelayedLayout):
                loop = asyncio.get_running_loop()
                self.host.layout.push = lambda cmd:loop.call_soon_threadsafe(self.video.push,cmd)
                return await real_select(target,profile,avoid)
            return await real_select(Target('window',app=self.host.layout.app),profile,avoid)
        self.video.select = test_selection
        if os.environ.get("PRO_TIMING")=="1":
            original_settled = self.video.settled
            async def settle(size,since):
                start = time.perf_counter()
                outcome = await original_settled(size,since)
                shape = self.video.bounds
                self.host.audit.append([time.time_ns()//1000000,"fit-bounds",
                    round((start-since)*1000),round((time.perf_counter()-start)*1000),outcome,size,
                    [*shape[:3],round((shape[3]-since)*1000)] if shape else None])
                return outcome
            self.video.settled = settle
        self.files.storage.folder = self.host.path / "receipts"
        original = self.input.handle

        def restricted(target,msg):
            if self.host.generated and os.environ.get("PRO_GESTURE_TEST")=="1" and msg.get("op")=="pointer":
                # Observe only the disposable browser's decoded channel commands.
                # Generated sessions never dispatch mouse messages to Windows.
                self.host.audit.append([time.time_ns()//1000000,"gesture",
                    {k:msg[k] for k in ("do","u","v","button","delta","horizontal") if k in msg}])
                return
            if msg.get("op")=="pointer" and msg.get("do") in ("press","release"):
                self.host.audit.append([time.time_ns()//1000000,"testmouse",msg.get("do")])
            if msg.get("do")=="clear":
                self.input.release()
            elif (self.host.testing and target and target.app==self.host.layout.app
                  and target.app.available() and self.host.test_pid==target.app.owner
                  and win.foreground()==target.app.hwnd):
                if msg.get("op")=="key" and msg.get("codes")==["F8"]:
                    self.host.audit.append([time.time_ns()//1000000,'F8',self.changing])
                    original(target,msg)
                elif msg.get("op")=="pointer":
                    check_edges = os.environ.get("PRO_CHECK_EDGE")=="1"
                    action = msg.get("do")
                    gesture = os.environ.get("PRO_GESTURE_NATIVE")=="1" and target.mode=="window"
                    if gesture and action in ("wheel","move","press","release","tap"):
                        # Every event goes to the test window's visible client area only.
                        # Do not initiate or continue a drag when the real PC is in use.
                        if self.host.guard.mode!="control":
                            return
                        live = os.environ.get("PRO_LIVE_STATUS")
                        if live:
                            try:
                                current = json.loads(Path(live).read_text(encoding="utf-8-sig"))
                            except (ValueError, OSError):
                                return
                            if current.get("desktopSessions") or current.get("pendingLogin") or current.get("lidOpen"):
                                self.input.release(pointer_only=True)
                                return
                        x,y = target.rect().point(msg["u"],msg["v"])
                        self.host.audit.append([int(time.time()*1000),"mapped",action,win.front_at(x,y)==target.app.hwnd,x,y])
                        if win.front_at(x,y)==target.app.hwnd and 0.06 < msg["u"] < .94 and .12 < msg["v"] < .95:
                            original(target,msg)
                        elif self.input.buttons:
                            self.input.release(pointer_only=True)
                        return
                    if action!="tap" and not (check_edges and action in ("press","release")):
                        return
                    x,y = target.rect().point(msg["u"],msg["v"])
                    if check_edges and not any(p.area.x<=x<p.area.x+p.area.width and
                            p.area.y<=y<p.area.y+p.area.height for p in win.screens()):
                        self.host.audit.append([time.time_ns()//1000000,"chart-edge","outside"])
                    elif win.front_at(x,y)==target.app.hwnd:
                        original(target,msg)
            if msg.get("do")=="release" and self.input.buttons:
                self.input.release(pointer_only=True)

        self.input.handle = restricted

    def viewer_input(self,msg):
        if os.environ.get("PRO_GESTURE_NATIVE")=="1" and msg.get("op")=="pointer":
            self.host.audit.append([int(time.time()*1000),"arrival",msg.get("do"),self.can_input(),self.changing])
        if msg.get("codes")==["F8"]:
            self.host.audit.append([time.time_ns()//1000000,"sent-F8",self.changing,self.can_input()])
        return super().viewer_input(msg)

    async def command(self,req):
        if req["op"] in ("view","power","hide"):
            self.host.audit.append([round(time.time()*1000),"request",req["op"],req.get("mode")])
        if req["op"]=="view" and self.host.generated and self.host.fail_views:
            self.host.fail_views -= 1
            raise RuntimeError("暂时没有测试画面")
        if req["op"]=="fit" and getattr(self.host,'pause_fit',False):
            self.host.pause_fit = False
            self.host.audit.append([time.time_ns()//1000000,"fit-slow"])
            await asyncio.sleep(1.1)
        if req["op"]=="windows":
            if not self.control():
                raise PermissionError()
            if isinstance(self.host.layout,DelayedLayout):
                self.window_choices=self.host.layout.apps
                return [dict(ref=key,title="Chart "+key,app="Fixture") for key in self.window_choices]
            return self.catalogue([self.host.layout.app] if self.host.layout.app else [])
        if req["op"]=="apps":
            if not self.control():
                raise PermissionError()
            return [dict(ref="test",title="Diannow test")]
        if req["op"]=="audio" and req.get("role") not in ("mic","desktop"):
            raise PermissionError()
        if req["op"]=="view" and req["mode"] not in ("desktop","window","resume"):
            raise PermissionError()
        if (req["op"]=="windowAction" and self.host.testing and self.can_input()
                and req.get("action")=="minimize" and self.target and self.target.mode=="window"
                and self.target.app==self.host.layout.app and self.host.test_pid==self.target.app.owner):
            return await super().command(req)
        if req["op"]=="power" and self.host.generated:
            return await super().command(req)
        if req["op"] not in ("view","state","quality","fit","audio","hide","monitors","powerOffPrepare","rejoin"):
            raise PermissionError()
        return await super().command(req)


class LabHost(Host):
    servers = ()

    def note(self,event,reason=None,**extra):
        super().note(event,reason,**extra)
        if event=='connected':
            self.connections += 1
        if event=='registered':
            self.registrations = getattr(self,"registrations",0)+1
        if hasattr(self,"audit"):
            row = [round(time.time()*1000),event,reason,extra.get("ms")]
            if event=="join":
                row.extend((extra["flow"],extra["origin"],extra.get("browserMs")))
            self.audit.append(row)
            self.audit = self.audit[-130:]
        if event!="first-frame":
            print(event,reason or "",extra.get('code',""),file=sys.stderr,flush=True)

    async def open(self,device,key,page,sdp,client):
        from engine.connection import Connection
        progress = Connection(self,device.startswith("d-"))
        s = LabSession(self,device,key,page,client)
        s.connection = progress
        self.sessions[s.owner] = s
        try:
            reply = await s.negotiate(sdp)
            if progress.stage=="request":
                progress.step("answer")
            return reply
        except BaseException:
            await s.close()
            raise


async def serve(folder,seconds,width,height,freeze,static,public_broker,generated,calibrate,reflect):
    if reflect and not (public_broker and generated):
        raise ValueError("Use --public-broker and --generated to test gateway reflection")
    key = secrets.token_hex(12)
    display_id = secrets.token_hex(16)
    actual_test_pid = None
    password = secrets.token_urlsafe(20)
    path = PROJECT / ("docs" if static else "client")
    ephemeral(folder,password)
    host = LabHost(folder)
    host.router = DummyRouter()
    host.power = LabPower(folder,host.router)
    host.generated = generated
    host.reflect = reflect
    host.fail_views = 0
    host.calibration = generated and calibrate
    host.connections = 0
    host.audit = []
    if generated:
        host.guard = SyntheticGuard(host.access)
    else:
        host.guard.is_quiet = lambda: False
        host.guard.start()
        await asyncio.to_thread(host.guard.ready.wait,3)
        if host.guard.mode!="control":
            host.guard.stop()
            raise RuntimeError("The test requires a closed lid and unlocked desktop")
    fixture = os.environ.get("PRO_WINDOW_FIXTURE")
    if fixture:
        if (generated or public_broker or len(fixture)!=32 or
                any(c not in "0123456789abcdef" for c in fixture)):
            raise ValueError("Internal display fixture requires local isolation")
        child = None
    elif generated:
        os.environ['PRO_GENERATED_SIZE'] = f'{width}x{height}'
        child = None
    else:
        child = await asyncio.create_subprocess_exec(sys.executable,"-B","-u","-m","tests.window","--token",display_id,
                    "--seconds",str(seconds),"--width",str(width),"--height",str(height),*(["--freeze"] if freeze else []),
                    creationflags=subprocess.CREATE_NO_WINDOW,stdout=subprocess.PIPE,
                    env=dict(os.environ,PRO_HANDOFF="1"))
        hello = await asyncio.wait_for(child.stdout.readline(),12)
        if not hello.startswith(b'chart-process '):
            raise RuntimeError("Missing chart identity")
        # A Python virtual environment can spawn a second executable on
        # Windows. Trust the child pipe plus the complete randomized title.
        actual_test_pid = int(hello.split()[1])
    actions = []

    async def report():
        async for line in child.stdout:
            actions.append(line.decode().strip())

    observer = asyncio.create_task(report()) if child else None
    app = None
    for _ in range(65 if child else 0):
        app = next((item for item in win.windows() if item.owner==actual_test_pid
                    and item.title=="远程窗口适配测试 · Diannow Pro · "+display_id),None)
        if app:
            break
        await asyncio.sleep(.12)
    if fixture:
        matches = [w for w in win.windows() if w.title.startswith('Diannow Pro test '+fixture)
                   and w.kind=='Chrome_WidgetWin_1' and w.hwnd==win.foreground()]
        if len(matches)!=1:
            raise RuntimeError('Controlled browser window is not foreground')
        app = matches[0]
    if app is None and child:
        raise RuntimeError("No test window")
    host.layout = TestLayout(app)
    if generated and static and not public_broker and os.environ.get("PRO_SWITCH_CHART")=="1":
        host.layout = DelayedLayout()
    host.testing = not generated and not fixture
    host.test_pid = actual_test_pid
    network = None
    if public_broker:
        from engine.signal import DOMAINS
        host.servers = DOMAINS
        previous = host.exchange.incoming
        async def measure_broker(packet):
            print('offer-size',len(pack(packet)),file=sys.stderr,flush=True)
            response = await previous(packet)
            print('answer-size',len(pack(response)),file=sys.stderr,flush=True)
            return response
        host.exchange.incoming = measure_broker
        async def register():
            host.signal_job = asyncio.create_task(host.broker.run())
            await host.signal_job
        network = asyncio.create_task(host.maintain("broker",register))
        for _ in range(100):
            if host.broker.live:
                break
            await asyncio.sleep(.1)
    closed = asyncio.Event()
    local = web.Application(client_max_size=98304)

    async def desktop_file(req):
        wanted = req.match_info["name"] or "index.html"
        if generated and static and not public_broker and os.environ.get("PRO_STARTUP_TEST")=="1":
            if wanted=="index.html" and req.query.get("serial")=="1":
                import re
                # Use the same app and stylesheet as separate blocking files
                # for the control group. The production entry is a single page.
                html = (path/"index.html").read_text(encoding="utf8")
                prefix = "./assets/pro-"+json.loads((path/"version.json").read_text())["asset"]+"/"
                html = re.sub(r'<script id="directory-start">.*?</script>', '',html,flags=re.S)
                html = re.sub(r'<style data-studio>.*?</style>',
                              '<link rel="stylesheet" href="'+prefix+'studio.css">',html,flags=re.S)
                html = re.sub(r'<script type="module" data-entry="[^"]+">.*?</script>',
                              '<script type="module" src="'+prefix+'main.js"></script>',html,flags=re.S)
                return web.Response(text=html,content_type="text/html",headers={"Cache-Control":"no-store"})
            if wanted.startswith("assets/") or wanted=="wifi/host-directory.json":
                await asyncio.sleep(.26)
        if wanted=="wifi/host-directory.json":
            return web.json_response(host.store.directory())
        if wanted=='favicon.ico':
            return web.Response(status=204)
        if wanted=="empty":
            return web.Response(text='<video muted autoplay playsinline></video><audio></audio>',content_type="text/html")
        if wanted=="_lab":
            if req.headers.get("X-Lab")!=key:
                raise web.HTTPForbidden()
            answers = [q.code for q in host.exchange.gate.openings.values() if q.code]
            if "stop" in req.query:
                closed.set()
            # Only the local authenticated fixture can delay its own event
            # loop. No operating-system changes or capture of a real display.
            if (generated and not public_broker and static and "pauseLoop" in req.query
                    and os.environ.get("PRO_BLOCK_FIXTURE")=="1"):
                if any(s.authenticated and s.video.accepted for s in host.sessions.values()):
                    time.sleep(1.2 if req.query['pauseLoop']=='short' else 5.)
            if (generated and static and not public_broker and os.environ.get("PRO_VIDEO_FAULTS")=="1"
                    and req.query.get("jam") in ("codec","capture")):
                for s in host.sessions.values():
                    if s.authenticated and s.video.accepted and s.video.worker_module=="tests.feed":
                        s.video.push(dict(op="fixture",fault=req.query["jam"]))
            if generated and not public_broker and "traffic" in req.query:
                from tests.traffic import Bottleneck
                for session in host.sessions.values():
                    if not hasattr(session,'traffic'):
                        session.traffic = Bottleneck(session)
                    mode = req.query['traffic']
                    if mode in Bottleneck.modes:
                        session.traffic.mode = mode
            if generated and public_broker and "signalFault" in req.query:
                host.signal_job.cancel()
            if generated and "guard" in req.query:
                host.guard.change(req.query["guard"])
            if generated and "nextFails" in req.query:
                host.fail_views = 1
            if generated and "withdraw" in req.query:
                for s in list(host.sessions.values()):
                    async with s.operation:
                        await s.lost_source("应用窗口已关闭或最小化。")
            if generated and not public_broker and "loseReplies" in req.query:
                host.lose_replies = 6 if req.query["loseReplies"]=="6" else 4
            if generated and "endVideo" in req.query:
                for s in list(host.sessions.values()):
                    if s.authenticated and s.video.active:
                        s.video.stop()
            if generated and "drop" in req.query:
                for s in list(host.sessions.values()):
                    await s.close()
            if "slowfit" in req.query:
                host.pause_fit = True
            if "crash" in req.query:
                for s in tuple(host.sessions.values()):
                    if s.video.active:
                        s.video.process.kill()
            geometry = None
            if app and app.available():
                area = win.window_box(app.hwnd)
                geometry = [area.x,area.y,area.width,area.height,win.window_density(app.hwnd)]
            minimized = bool(host.testing and app and app.available() and win.minimized(app.hwnd))
            return web.json_response(dict(minimized=minimized,code=answers[-1] if answers else "",password=password,actions=actions,geometry=geometry,
                              clients=len(host.sessions),authorized=sum(s.authenticated for s in host.sessions.values()),pairs=len(list(host.store.pairs.glob("d-*"))),
                              access=host.guard.mode,mode=host.power.info()['mode'],joins=host.connections,
                              registered=host.broker.live,registrations=getattr(host,"registrations",0),
                              losses=getattr(host,"lose_replies",0),
                              usage=resources(),cpu=round(time.process_time(),3),
                              launch=[s.video.launched for s in host.sessions.values()] if generated else [],
                              traffic=[s.traffic.describe() for s in host.sessions.values() if hasattr(s,'traffic')],
                              paths=[inspect_path(s.pc) for s in host.sessions.values()],audit=host.audit,
                              stats=[(s.video.generation,s.video.active,s.video.accepted,round(s.video.delivered,3)) for s in host.sessions.values()],
                              audio=[s.audio.report() for s in host.sessions.values()],
                              metrics=[s.video.metrics() for s in host.sessions.values()]))
        dest = (path/wanted).resolve()
        if not dest.is_relative_to(path.resolve()) or not dest.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(dest,headers={"Cache-Control":"no-store"})

    async def ws(req):
        if req.query.get("lab")!=key or req.headers.get("Origin")!="http://"+req.host:
            raise web.HTTPForbidden()
        socket = web.WebSocketResponse()
        await socket.prepare(req)
        await socket.send_json({"type":"OPEN"})
        async def back(packet):
            if getattr(host,"lose_replies",0)>0:
                host.lose_replies -= 1
                host.note("test-lost-reply")
                return
            result = json.loads(packet)
            result["src"] = host.store.host
            await socket.send_json(result)
        async for msg in socket:
            obj = msg.json()
            if obj.get("type")=="OFFER":
                obj["src"] = req.query["id"]
                host.exchange.receive(obj,back)
        return socket

    local.router.add_get("/peerjs",ws)
    local.router.add_get("/{name:.*}",desktop_file)
    runner = web.AppRunner(local,access_log=None)
    await runner.setup()
    site = web.TCPSite(runner,"127.0.0.1",0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    print(json.dumps(dict(port=port,lab=key)),flush=True)
    try:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(closed.wait(),seconds-1)
    finally:
        host.testing = False
        if network:
            network.cancel()
            await asyncio.gather(network,return_exceptions=True)
        await host.reserve.close()
        await host.exchange.close()
        await asyncio.gather(*(s.close() for s in list(host.sessions.values())),return_exceptions=True)
        await runner.cleanup()
        host.guard.stop()
        if child:
            if app.available():
                win.post(app.hwnd,0x10,0,0)
            await asyncio.wait_for(child.wait(),8)
            await observer
        print("scene",",".join(actions),file=sys.stderr,flush=True)


if __name__=="__main__":
    win.enable_dpi()
    p = argparse.ArgumentParser()
    p.add_argument("--seconds",type=int,default=115)
    p.add_argument("--width",type=int,default=930)
    p.add_argument("--height",type=int,default=534)
    p.add_argument("--freeze",action="store_true")
    p.add_argument("--static",action="store_true")
    p.add_argument('--generated',action='store_true')
    p.add_argument('--calibrate',action='store_true')
    p.add_argument('--public-broker',action='store_true')
    p.add_argument('--reflect',action='store_true')
    with tempfile.TemporaryDirectory(prefix="pro-lab-") as private:
        asyncio.run(serve(Path(private),**vars(p.parse_args())))
