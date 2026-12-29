"""Paired WebRTC signaling for the DIANNOW desktop, using a user-scoped DPAPI key."""
import argparse
import asyncio
import base64
import contextlib
import gzip
import zlib
import ctypes
from ctypes import wintypes
import hashlib
import hmac
import importlib
import json
import math
import msvcrt
import os
from pathlib import Path
import random
import re
import secrets
import sys
import time
import weakref

import aiohttp
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from lid_access import LidAccess, LidDenied, release_display
from lid_guard import LidGuard
from access_grants import Grants
from browser_access import BrowserAccess
from quiet_power import QuietPowerManager, STANDBY_CHECK_SECONDS
from night_power import NightPower, check_delay
from emergency_shutdown import ACTIONS as SHUTDOWN_ACTIONS, EmergencyShutdown

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))
BROKER = 'wss://0.peerjs.com/peerjs'
# Inactive outer session, matching wifi/signal.js. No private RTC data here.
SIGNALING_SDP = "v=0\r\no=- 1 1 IN IP4 0.0.0.0\r\ns=DIANNOW\r\nt=0 0\r\nm=application 0 UDP/DTLS/SCTP webrtc-datachannel\r\nc=IN IP4 0.0.0.0\r\na=mid:0\r\na=inactive\r\na=sctp-port:5000\r\n"
MEDIA_BUILD = 95
TURN_ISSUER = 'https://desktop-live-tianw-1105.tyc130923.chatgpt.site'
PAGE = 'https://tycofficial.github.io/diannow/'
STUN = {'urls': 'stun:stun.hitv.com:3478'}
EXTRA_STUNS = {'urls': [
    'stun:stun.chat.bilibili.com:3478',
    'stun:stun.miwifi.com:3478',
    'stun:stun.cloudflare.com:3478',
]}
DIRECT_ICE = [STUN, EXTRA_STUNS]
ID = re.compile(r'dn-ipad-[0-9a-f]{32}\Z')
CONNECTION = re.compile(r'mc_[0-9a-f]{32}\Z')
ANSWER_INBOX = re.compile(r'dn-answer-[0-9a-f]{32}\Z')
REGISTRATION_EPOCH = re.compile(r'[0-9a-f]{32}\Z')
MAX_SDP = 100000


def interactive_priority():
    """A logon task inherits BelowNormal. Compete fairly with foreground apps."""
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.GetPriorityClass.argtypes = (wintypes.HANDLE,)
    kernel.SetPriorityClass.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    process = kernel.GetCurrentProcess()
    if kernel.GetPriorityClass(process) == 0x4000:  # BELOW_NORMAL_PRIORITY_CLASS
        kernel.SetPriorityClass(process, 0x20)  # NORMAL_PRIORITY_CLASS
    return kernel.GetPriorityClass(process)


def prioritize_control_loop():
    """Give the network loop one step over normal CPU workers, never boost encoders."""
    try:
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.GetCurrentThread.restype = wintypes.HANDLE
        kernel.GetThreadPriority.argtypes = (wintypes.HANDLE,)
        kernel.SetThreadPriority.argtypes = (wintypes.HANDLE, ctypes.c_int)
        thread = kernel.GetCurrentThread()
        if kernel.GetThreadPriority(thread) == 0:  # THREAD_PRIORITY_NORMAL
            kernel.SetThreadPriority(thread, 1)  # THREAD_PRIORITY_ABOVE_NORMAL
        return kernel.GetThreadPriority(thread) == 1
    except (AttributeError, OSError):
        return False


def awake_seconds():
    """Windows interrupt time excluding sleep and hibernation, in 100 ns ticks."""
    ticks = ctypes.c_ulonglong()
    try:
        if ctypes.windll.kernel32.QueryUnbiasedInterruptTime(ctypes.byref(ticks)):
            return ticks.value / 10_000_000
    except (AttributeError, OSError):
        pass
    return None


def candidate_types(sdp):
    return sorted(set(re.findall(r'^a=candidate:[^\r\n]+\btyp (host|srflx|prflx|relay)\b', sdp, re.M)))


def unpack_offer_json(plain, paired):
    """Decode only after device authentication. Bound both input and inflated data."""
    compressed = plain.startswith(b'DZ\x01')
    if compressed:
        if not paired or len(plain) > 131072:
            raise ValueError('Invalid compressed offer')
        stream = zlib.decompressobj(16 + zlib.MAX_WBITS)
        plain = stream.decompress(plain[3:], 131073)
        if len(plain) > 131072 or not stream.eof or stream.unused_data or stream.unconsumed_tail:
            raise ValueError('Invalid compressed offer length')
    obj = json.loads(plain)
    if compressed:
        value = obj.get('value') if isinstance(obj, dict) else None
        if not isinstance(value, dict) or value.get('type') != 'epoch-offer':
            raise ValueError('Unexpected compressed message')
    return obj


def transport_summary(desc):
    """Only fixed categories and counts, never ICE addresses or the SDP."""
    result = {}
    if desc.get('clientKind') in ('phone','iPad','desktop'):
        result['client'] = desc['clientKind']
    if desc.get('iceStage') in ('start','peer-error','local-error','gathering','empty','local','routed',
                               'relay','mixed','reverse','answer','opened','failed'):
        result['iceStage'] = desc['iceStage']
    count = desc.get('iceCount')
    if type(count) is int and 0 <= count <= 128:
        result['iceCount'] = count
    if desc.get('type') == 'offer':
        result['candidates'] = candidate_types(desc['sdp'])
    return result


@contextlib.asynccontextmanager
async def registered_socket(client, endpoint, params, registration_seconds=6.0):
    # A half-open TLS/WebSocket connection must not hold the host registration
    # slot indefinitely after an interface change. Existing media run separately.
    ws=None
    try:
        async with asyncio.timeout(registration_seconds):
            # PeerServer's JSON heartbeat is separate from WebSocket ping/pong.
            # Fifteen seconds keeps a 7.5s pong window while clearing dead
            # post-reboot or post-resume sockets twice as fast.
            ws=await client.ws_connect(endpoint,params=params,proxy=None,heartbeat=15,
                timeout=aiohttp.ClientWSTimeout(ws_close=1),max_msg_size=180000)
            first=await ws.receive_json()
            if first.get('type')!='OPEN':
                raise ValueError('registration unavailable')
        yield ws
    finally:
        if ws is not None:
            await ws.close()


class Blob(ctypes.Structure):
    _fields_ = [('size', wintypes.DWORD), ('data', ctypes.POINTER(ctypes.c_ubyte))]


def dpapi(data, protect):
    buffer = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    result = Blob()
    lib = ctypes.WinDLL('crypt32', use_last_error=True)
    fn = lib.CryptProtectData if protect else lib.CryptUnprotectData
    if not fn(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        free = ctypes.WinDLL('kernel32').LocalFree
        free.argtypes = [ctypes.c_void_p]
        free(result.data)


def enc(data):
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode('ascii')


def dec(value):
    if not isinstance(value, str) or not 0 < len(value) < 170000 or not re.fullmatch(r'[a-zA-Z0-9_-]+', value):
        raise ValueError('invalid packet')
    return base64.urlsafe_b64decode(value + '=' * (-len(value) % 4))


def derive(master, label):
    return hmac.new(master, ('DIANNOW/1/' + label).encode('ascii'), hashlib.sha256).digest()


def aad(direction, source, target, request):
    return '|'.join(('DIANNOW/1', direction, source, target, request)).encode('ascii')


def write_json(path, value):
    tmp = path.with_name(path.name + '.' + str(os.getpid()) + '.tmp')
    tmp.write_text(json.dumps(value, ensure_ascii=False), encoding='utf8')
    os.replace(tmp, path)


def read_key(state):
    key = dpapi((state / 'pair.dpapi').read_bytes(), False)
    if len(key) != 32:
        raise ValueError('Invalid stored pairing key')
    return key


def init_pair(state):
    state.mkdir(parents=True, exist_ok=True)
    path = state / 'pair.dpapi'
    if not path.is_file():
        value = dpapi(secrets.token_bytes(32), True)
        with path.open('xb') as f:
            f.write(value)


class AnswerCopies:
    """Keep recent encrypted replies through a reconnect of this host identity."""
    lifetime=12
    capacity=16

    def __init__(self,ws):
        self.ws=None
        self.epoch=None
        self.registrations=[]
        self.records={}
        self.preparing={}
        self.missing={}
        if ws is not None:self.attach(ws)

    def attach(self,ws):
        self.ws=ws
        self.epoch=secrets.token_hex(16)
        self.registrations=[*self.registrations[-2:],ws]
        self.missing.clear()

    def detach(self,ws):
        if self.ws is ws:self.ws=None
        self.missing.clear()

    def registered(self,ws,epoch):
        return self.ws is ws and ws is not None and not ws.closed and epoch==self.epoch

    def reserved(self,req,now):
        self.missing={k:v for k,v in self.missing.items() if v[1]>now}
        return self.missing.get(req)

    def confirm_missing(self,ws,epoch,binding,seen):
        """Authorize one byte-identical retry, only to its original source."""
        if not self.registered(ws,epoch):return False
        req=binding[3]
        if any(previous==req for _,previous in seen):return False
        now=time.monotonic()
        item=self.reserved(req,now)
        if item:
            if item[0]!=binding or not item[2]:return False
            item[2]-=1
            return True
        if len(self.missing)>=self.capacity:return False
        # Keep the binding for the entire validity window of the original
        # encrypted packet, including the maximum accepted client clock skew.
        self.missing[req]=[binding,now+245,1]
        return True

    def report_preparing(self,ws,binding):
        item=self.preparing.get(binding)
        if ws is not self.ws or ws.closed or not item or time.monotonic()>=item[0] or not item[1]:return False
        item[1]-=1
        return True

    def save(self,ws,binding,deadline,frame,peer,inbox=None):
        if not any(ws is attached for attached in self.registrations) or not peer or time.monotonic()>=deadline:
            return
        if len(frame['payload']['metadata']['box'])>150000:return
        self.forget(binding)
        if len(self.records)>=self.capacity:
            self.forget(next(iter(self.records)))
        timer=asyncio.get_running_loop().call_later(deadline-time.monotonic(),self.forget,binding)
        self.records[binding]=[deadline,frame,weakref.ref(peer),2,timer,inbox]

    def take(self,ws,binding,peer,via_inbox=False):
        record=self.records.get(binding)
        if ws is not self.ws or ws.closed or not record:return None
        if time.monotonic()>=record[0] or peer is None or record[2]() is not peer:
            self.forget(binding)
            return None
        if via_inbox:
            if not record[5]:return None
            # Only the outer broker address changes. The original ciphertext
            # remains bound to the original authenticated sender and request.
            frame={**record[1],'dst':record[5]}
            record[5]=None
        else:
            if not record[3]:return None
            frame=record[1]
            record[3]-=1
        if not record[3] and not record[5]:self.forget(binding)
        return frame

    def forget(self,binding):
        record=self.records.pop(binding,None)
        if record:record[4].cancel()

    def close(self):
        self.ws=None
        self.registrations.clear()
        self.preparing.clear()
        self.missing.clear()
        for binding in list(self.records):self.forget(binding)


class SupersededOffer(Exception):
    """A newer authenticated attempt by the same viewer already took over."""


class Service(LidAccess):
    # This installation is direct-only, including requests from cached clients.
    direct_only = True
    heartbeat_interval = 5
    standby_check_interval = STANDBY_CHECK_SECONDS
    standby_heartbeat_interval = 10.0  # Transport keepalive, independent of the minute check.
    desktop_gate_timeout = 6
    workspace_retry_delays = (.6, 1.5)
    workspace_attempt_timeout = 15.0
    workspace_retry_interval = 6.0
    workspace_max_retries = 8

    def __init__(self, state):
        self.state = state
        self.rolling = False
        self.rolling_slot = 41
        self.drained = False
        master = read_key(state)
        self.host = 'dn24-' + derive(master, 'host')[:16].hex()
        self.token = enc(derive(master, 'registration'))
        self.offer = AESGCM(derive(master, 'offer'))
        self.answer = AESGCM(derive(master, 'answer'))
        self.grants = Grants(state, dpapi, enc, dec)
        self.browsers = BrowserAccess(state,master,self.host,self.grants,enc,dec)
        from accessory_access import AccessoryPassword
        self.accessory_password=(AccessoryPassword(state,browser_key=derive(master,'accessory-browser-grant'))
                                 if (state/'accessory-verifier.json').exists() else None)
        self.seen = {}
        self.tasks = set()
        self.media_tasks = set()
        self.gate = asyncio.Lock()
        self.media_cleanup_task = None
        self.native = None
        self.warming = None
        self.clock = None
        self.ice = None
        self.selected_ice = None
        self.warm = None
        self.warm_job = None
        self.direct_warm = None
        self.direct_job = None
        self.direct_last_used = 0
        self.relay_last_used = 0
        self.ice_until = 0
        self.ice_lock = asyncio.Lock()
        self.agent = None
        self.pad = None
        self.lid_guard = LidGuard(
            lambda: not self.rolling and self.quiet_power.is_quiet, self._lid_changed)
        self.pad_prep_job = None
        self.workspace_task = None
        self._workspace_inflight = None
        self._session_starting = 0
        self.workspace_retry_count = 0
        self.workspace_retry_at = 0
        self.relay_warm_task = None
        self.last_used = time.monotonic()
        self.quiet_power = QuietPowerManager(
            state_dir=state,
            build=MEDIA_BUILD,
            standby_check_seconds=self.standby_check_interval,
            before_enter_quiet=self._before_enter_quiet,
            on_enter_standby=self._enter_standby,
            on_mode_change=self._on_power_change,
        )
        self.emergency_shutdown = EmergencyShutdown(state)
        self.night_power = NightPower(state)
        self.quiet_power.night = self.night_power
        self._broker_socket = None
        self.stats = {'registered': False, 'offers': 0, 'answers': 0, 'nativeErrors': 0, 'framesReceived': 0, 'unpackRejected': 0, 'pid': os.getpid(), 'passwordLogin':bool(self.browsers.password.config), 'mediaBuild':MEDIA_BUILD, 'sharedMicrophone':1,
                      'accessoryProtection':bool(self.accessory_password and self.accessory_password.configured),
                      'quietPower':self.quiet_power.compact_snapshot()}

    async def _media_module(self):
        # The import belongs to the service, not to a single viewer or prefetch.
        # Closing one while the laptop is slow must not cancel all future offers.
        job = self.warming
        if job is None or job.cancelled():
            job = self.warming = asyncio.create_task(
                asyncio.to_thread(importlib.import_module, 'rtc_agent'))
        return await asyncio.shield(job)

    def is_light_sleep(self):
        qp = getattr(self, 'quiet_power', None)
        return bool(qp is not None and qp.is_light_sleep)

    async def _before_enter_quiet(self):
        agent = getattr(self, 'agent', None)
        if agent is not None and not getattr(agent, 'closed', False):
            enforce = getattr(agent, 'enforce_quiet_guards', None)
            if enforce is not None:
                await enforce()

    def _power_panel_state(self, device):
        state = dict(self.quiet_power.snapshot())
        emergency = getattr(self, 'emergency_shutdown', None)
        state['emergencyShutdown'] = bool(self._lid_access() == 'control' and not getattr(self, 'rolling', True)
                                          and emergency and emergency.enabled(device))
        if not isinstance(device, str) or not device.startswith('d-'):
            state.pop('nightSchedule', None)
        else:
            state['quietVideoCapable'] = True
            state['lidAccess'] = self._lid_access()
        return state

    async def _panel_status(self, device):
        state = self._power_panel_state(device)
        # Only a requested status reply to a paired device may include history.
        # No raw logs, background queries, heartbeats or disk copies.
        if state.get('nightEnabled') and isinstance(device, str) and device.startswith('d-'):
            state['nightHistory'] = None
            with contextlib.suppress(Exception):
                from wake_history import latest_s4
                state['nightHistory'] = await asyncio.wait_for(asyncio.to_thread(latest_s4), 1.0)
        return state

    def _request_shutdown(self, action, device, page_id, access_epoch, confirmation):
        # Device authentication and epoch checks have already run in unpack/respond.
        # No worker, enrollment-only or legacy connection may commit a shutdown.
        state = self._power_panel_state(device)
        result = {'ok': False, 'error': '此设备未获紧急关机授权。'}
        if state['emergencyShutdown'] and self.grants.generation() == access_epoch:
            if getattr(getattr(self, 'night_power', None), 'in_progress', False):
                result = {'ok': False, 'error': '电脑正在进入系统休眠。'}
            else:
                result = self.emergency_shutdown.request(action, device, page_id, access_epoch, confirmation)
        return {'type': 'power-state', 'supported': True, 'action': action, 'state': state, **result}

    def _broadcast_power_state(self, state):
        delivered = False
        agent = getattr(self, 'agent', None)
        if agent is not None and not getattr(agent, 'closed', False):
            notify = getattr(agent, 'notify_power_state', None)
            if notify is not None and notify(state):
                delivered = True
        pad = getattr(self, 'pad', None)
        if pad is not None:
            notify = getattr(pad, 'notify_power_state', None)
            if notify is not None and notify(state):
                delivered = True
        return delivered

    def _on_power_change(self, state):
        self._cpu_changed()
        stats = getattr(self, 'stats', None)
        if isinstance(stats, dict):
            qp = getattr(self, 'quiet_power', None)
            stats['quietPower'] = qp.compact_snapshot() if qp is not None else state
            with contextlib.suppress(OSError):
                self.status()
        if isinstance(state, dict) and state.get('mode') != 'light_sleep':
            self._broadcast_power_state(state)

    async def _cancel_task_attr(self, attr):
        task = getattr(self, attr, None)
        if task is not None:
            setattr(self, attr, None)
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def _enter_standby(self, state):
        # Notify live desktop/pad sessions first so clients enter standby instead
        # of auto-reconnecting when transports tear down.
        notified = self._broadcast_power_state(state)
        if notified:
            await asyncio.sleep(.2)
        await self._drain_media()

    async def _drain_media(self):
        # Retire both established sessions and negotiations started in the old mode.
        pending = [t for t in getattr(self, 'media_tasks', ()) if not t.done() and t is not asyncio.current_task()]
        for t in pending:
            t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        for attr in ('warm_job', 'direct_job', 'pad_prep_job', 'relay_warm_task', 'workspace_task'):
            await self._cancel_task_attr(attr)
        for attr in ('warm', 'direct_warm'):
            transport = getattr(self, attr, None)
            if transport is not None:
                with contextlib.suppress(Exception):
                    await transport.close()
        pad = getattr(self, 'pad', None)
        if pad is not None:
            close_all = getattr(pad, 'close_all', None)
            if close_all is not None:
                await close_all(notify_state=None)
            if self.pad is pad:self.pad=None
        if getattr(self, 'agent', None) is not None:
            gate = getattr(self, 'gate', None)
            if gate is not None:
                async with gate:
                    if getattr(self, 'agent', None) is not None:
                        await self.close_desktop()
            else:
                await self.close_desktop()

    def diag(self, event, **fields):
        # Non-secret connection trace for diagnosing failed client attempts.
        if not getattr(self, 'state', None):
            return
        try:
            prefix='rolling' if getattr(self, 'rolling', False) else 'host'
            samples=event=='video_sample'
            path = self.state / (prefix+('-video.log' if samples else '-diag.log'))
            if path.exists() and path.stat().st_size > (1048576 if samples else 131072):
                prev = path.with_suffix('.prev.log')
                with contextlib.suppress(OSError):
                    path.replace(prev)
            entry = {'t': time.strftime('%Y-%m-%d %H:%M:%S'), 'pid': os.getpid(), 'ev': event, **fields}
            with path.open('a', encoding='utf8') as f:
                f.write(json.dumps(entry, ensure_ascii=False, separators=(',', ':')) + '\n')
        except OSError:
            pass

    def status(self, **values):
        self.stats.update(values)
        if self.lid_guard is not None:
            self.stats.update(lidOpen=self.lid_guard.lid_open, lidAccess=self._lid_access())
        self.stats['desktopSessions'] = sum(not peer.closed for peer in getattr(self.agent,'sessions',()))
        self.stats['padSessions'] = len(getattr(self.pad,'sessions',()))
        self.stats['pendingRequests'] = len(self.tasks)
        path=self.state/(f'rolling-v{self.rolling_slot}-status.json' if self.rolling else 'status.json')
        try:
            write_json(path,{**self.stats,'updated':int(time.time())})
        except OSError:
            # Diagnostic snapshots can be held open by another Windows process.
            # Retain the counters in memory and retry on the next status write.
            self.stats['statusWriteErrors']=self.stats.get('statusWriteErrors',0)+1

    def rolling_can_retire(self):
        if not self.rolling or time.monotonic()-self.last_used<120 or self.tasks:
            return False
        if getattr(self.pad,'sessions',None) or any(not peer.closed for peer in getattr(self.agent,'sessions',())):
            return False
        from shared_microphone import primary_process_alive
        try:
            primary=json.loads((self.state/'status.json').read_text(encoding='utf8'))
            max_age = STANDBY_CHECK_SECONDS + 10 if primary.get('quietPower', {}).get('standby') else 25
            return (primary.get('registered') is True and primary.get('mediaBuild',0)>=MEDIA_BUILD
                    and 0<=time.time()-primary.get('updated',0)<max_age
                    and primary_process_alive(self.state,primary.get('pid')))
        except (ValueError,OSError,TypeError,AttributeError):
            return False

    def input_timing(self, mode, client, connect_ms, heartbeat_ms, applied_ms, rendered=None, action=None):
        # Keep one recent measurement per device class locally. Input contents never enter this record.
        if client not in ('iPad','phone','desktop'):return
        values=(connect_ms,heartbeat_ms,applied_ms)
        if any(type(v) not in (int,float) or not 0<=v<=180000 for v in values):return
        timings=self.stats.setdefault('inputTiming',{})
        key=client+'-'+mode;now=int(time.time())
        if now-timings.get(key,{}).get('at',0)<(4 if mode=='desktop' else 8):return
        item={'at':now,'connectMs':round(connect_ms),'heartbeatMs':round(heartbeat_ms,1),'windowsAckMs':round(applied_ms,1)}
        if type(rendered) in (int,float) and 0<=rendered<=240:item['displayFps']=round(rendered,1)
        if isinstance(action,dict):
            for name in ('firstFrameMs','recoveryGapMs','actionPeakMs','actionLocalQueueMs','actionHostApplyMs','actionHostReplyMs','actionSamples','bufferMs','decodeMs','receivedFps','mbps','controlIceRttMs','videoIceRttMs','videoRttMs','encodeMs','hostLoopMaxMs','controlProbeSamples','controlProbeP50Ms','controlProbeP95Ms','actionPercentileSamples','actionP50Ms','actionP95Ms',
                         'windowActive','qualityTier','targetFps','newFrameFps','frameWidth','frameHeight',
                         'videoRequestedEnabled','videoPaused','videoPresentationAgeMs',
                         'hostVideoEnabled','hostDisplayChanging','hostWindowPending',
                         'pageReadyMs','accessMs','offerAtMs','answerMs',
                         'audioBufferMs','audioPlayoutMs','audioOutputLatencyMs','audioBaseLatencyMs','audioConcealedSamplesDelta',
                         'cameraActive','cameraWidth','cameraHeight','cameraFps','cameraBufferMs','cameraMbps','cameraLoss',
                         'cameraQueueMs','cameraPeakQueueMs','cameraCaptureGaps','cameraTargetKbps',
                         'videoGapP95Ms','videoFreezeDelta','videoDroppedDelta','videoPliDelta','lossDelta'):
                value=action.get(name)
                if type(value) in (int,float) and 0<=value<=180000:item[name]=round(value,1)
        timings[key]=item
        if mode=='desktop' and 'targetFps' in item:
            # Bounded, local rotation in diag(). No window titles, URLs,
            # pointer coordinates, keystrokes or contents in these samples.
            self.diag('video_sample',client=client,**item)
        with contextlib.suppress(OSError):self.status()

    def _reject_unpack(self, reason, src=None, req=None, handle=None, **extra):
        stats = getattr(self, 'stats', None)
        if isinstance(stats, dict):
            stats['unpackRejected'] = stats.get('unpackRejected', 0) + 1
            stats['lastSignal'] = {'at': int(time.time()), 'event': 'unpack-rejected', 'reason': reason}
        self.diag('unpack_reject', reason=reason, src=(src[:14] if isinstance(src, str) else None),
                  req=(req[:12] if isinstance(req, str) else None), handle=(handle[:10] if isinstance(handle, str) else None), **extra)
        if isinstance(stats, dict):
            with contextlib.suppress(OSError):
                self.status()
        return None

    def unpack(self, wire, copies=None):
        if wire.get('type') != 'OFFER':
            return None
        src = wire.get('src')
        payload = wire.get('payload')
        if not isinstance(src, str) or not ID.fullmatch(src) or not isinstance(payload, dict):
            return self._reject_unpack('bad_src_or_payload', src=src)
        req = payload.get('connectionId')
        packet = payload.get('metadata')
        if not isinstance(req, str) or not CONNECTION.fullmatch(req) or not isinstance(packet, dict) or packet.get('v') != 1:
            return self._reject_unpack('bad_req_or_meta', src=src, req=req)
        now = time.monotonic()
        self.seen = {k: v for k, v in self.seen.items() if v > now}
        if (src, req) in self.seen or len(self.seen) >= 256:
            return self._reject_unpack('seen_or_full', src=src, req=req, seen=len(self.seen))
        iv = dec(packet.get('iv'))
        if len(iv) != 12:
            return self._reject_unpack('bad_iv', src=src, req=req)
        handle=packet.get('key')
        access_epoch=self.grants.generation()
        offer_key,answer_key=self.offer,self.answer
        if isinstance(handle,str) and handle.startswith('r-'):
            key=self.browsers.key(handle,packet.get('pub'),epoch=access_epoch)
            offer_key,answer_key=AESGCM(derive(key,'offer')),AESGCM(derive(key,'answer'))
        elif handle is not None:
            key=dec(self.grants.record(handle,epoch=access_epoch)['key'])
            offer_key,answer_key=AESGCM(derive(key,'offer')),AESGCM(derive(key,'answer'))
        elif access_epoch is not None:
            return self._reject_unpack('missing_handle_for_epoch', src=src, req=req)
        ciphertext=dec(packet.get('box'))
        plain = offer_key.decrypt(iv, ciphertext, aad('OFFER', src, self.host, req))
        obj = unpack_offer_json(plain, isinstance(handle, str) and handle.startswith('d-'))
        now_ms = time.time()*1000
        diff_ms = (now_ms-obj['at']) if isinstance(obj, dict) and type(obj.get('at')) in (int, float) and math.isfinite(obj['at']) else None
        if diff_ms is None:
            return self._reject_unpack('bad_timestamp', src=src, req=req, handle=handle)
        if abs(diff_ms) > 120000:
            self._reject_unpack('clock_skew', src=src, req=req, handle=handle, skewMs=round(diff_ms))
            self.seen[(src, req)] = now + 245
            return src, req, {'type': 'clock-sync', 'serverAt': int(now_ms), '_accessEpoch': access_epoch}, handle, answer_key, packet.get('pub')
        desc = obj.get('value')
        if handle and handle.startswith('r-'):
            allowed=('request-access',)
        else:
            allowed=('enroll',) if handle and handle.startswith('i-') else ('offer','epoch-offer','ice-config','pad-config','runtime-query','answer-copy','power-state','power-set')
        if not isinstance(desc, dict) or desc.get('type') not in allowed:
            return self._reject_unpack('disallowed_type', src=src, req=req, handle=handle, got=desc.get('type') if isinstance(desc, dict) else None)
        epoch_offer=desc['type']=='epoch-offer'
        if epoch_offer:
            epoch=desc.get('offerReplayEpoch')
            if (not copies or copies.ws is None or copies.ws.closed or not isinstance(epoch,str)
                    or not REGISTRATION_EPOCH.fullmatch(epoch) or not handle or not handle.startswith('d-')
                    or desc.get('answerCopy')!=1):
                return self._reject_unpack('bad_epoch_offer', src=src, req=req, handle=handle)
            if epoch!=copies.epoch:
                if not isinstance(desc.get('sdp'),str) or not desc['sdp'].startswith('v=0') or len(desc['sdp'])>MAX_SDP:
                    return self._reject_unpack('bad_epoch_offer_sdp', src=src, req=req, handle=handle)
                binding=(src,handle,hashlib.sha256(key).digest(),req,enc(hashlib.sha256(ciphertext).digest()))
                self.seen[(src,req)]=now+245
                self.diag('unpack_ok', kind='offer-epoch-expired', src=src[:14], req=req[:12], handle=handle[:10])
                return src,req,{'type':'offer-epoch-expired','offerReplayEpoch':epoch,'_copyBinding':binding,'_accessEpoch':access_epoch},handle,answer_key,packet.get('pub')
            if any(previous==req for _,previous in self.seen):
                return self._reject_unpack('dup_epoch_req', src=src, req=req, handle=handle)
            desc['type']='offer'
        if desc['type']=='offer' and (not isinstance(desc.get('sdp'),str) or not desc['sdp'].startswith('v=0') or len(desc['sdp']) > MAX_SDP):
            return self._reject_unpack('bad_offer_sdp', src=src, req=req, handle=handle)
        # These fields are local provenance, never values supplied by a browser.
        desc.pop('_copyBinding',None);desc.pop('_copyUntil',None);desc.pop('_offerEpoch',None)
        desc['_accessEpoch']=access_epoch
        if epoch_offer:desc['_offerEpoch']=copies.epoch
        if desc['type']=='answer-copy':
            original=desc.get('original')
            fingerprint=desc.get('fingerprint')
            if (not handle or not handle.startswith('d-') or not isinstance(original,str) or not CONNECTION.fullmatch(original)
                    or not isinstance(fingerprint,str) or not re.fullmatch(r'[A-Za-z0-9_-]{43}',fingerprint)):
                return None
            desc['_copyBinding']=(src,handle,hashlib.sha256(key).digest(),original,fingerprint)
        elif desc['type']=='offer' and desc.get('answerCopy')==1 and handle and handle.startswith('d-'):
            desc['_copyBinding']=(src,handle,hashlib.sha256(key).digest(),req,enc(hashlib.sha256(ciphertext).digest()))
            desc['_copyUntil']=now+AnswerCopies.lifetime
        if copies:
            reservation=copies.reserved(req,now)
            if reservation and (not epoch_offer or reservation[0]!=desc.get('_copyBinding')):return None
            copies.missing.pop(req,None)
        self.seen[(src, req)] = now + 245
        self.diag('unpack_ok', kind=desc['type'], mode='pad' if desc.get('mode')=='pad' else None,
                  src=src[:14], req=req[:12], handle=(handle[:10] if isinstance(handle, str) else None),
                  **({'offerBytes': len(ciphertext), 'offerCompressed': plain.startswith(b'DZ\x01')} if desc['type']=='offer' else {}),
                  **transport_summary(desc))
        return src, req, desc, handle, answer_key,packet.get('pub')

    async def relay_configuration(self, *, refresh=False):
        # A background refresh can involve a network retry. It must not delay
        # an authenticated viewer while the previous credentials are valid.
        margin=60 if refresh else 0
        attempt=getattr(self,'relay_attempt',0)
        if self.ice is not None and time.monotonic()+margin<self.ice_until:
            return self.ice
        async with self.ice_lock:
            if self.ice is not None and time.monotonic()+margin<self.ice_until:
                return self.ice
            # The lock serializes cold lookups. Share the last failure as well
            # as successes with callers that were already queued for that lookup.
            if getattr(self,'relay_attempt',0)!=attempt and getattr(self,'relay_failures',0):
                raise RuntimeError('configured TURN unavailable')
            from desktop_host import load_configuration
            cfg=await asyncio.to_thread(load_configuration)
            origin=cfg['url'].rstrip('/')
            # The installed host owns these headers; send them only to its original TLS origin.
            if origin!=TURN_ISSUER:
                raise ValueError('unrecognized credential issuer')
            headers={'X-Agent-Key':cfg['agentKey']}
            if cfg.get('token'):headers['OAI-Sites-Authorization']='Bearer '+cfg['token']
            async with aiohttp.ClientSession(headers=headers,trust_env=False,cookie_jar=aiohttp.DummyCookieJar(),
                                             timeout=aiohttp.ClientTimeout(total=5)) as client:
                # The paired host always uses the OS route. A failed direct
                # lookup must never silently move any traffic to a local proxy.
                for timeout in (1.8,3.2):
                    try:
                        async with client.get(origin+'/api/ice',proxy=None,allow_redirects=False,
                                              timeout=aiohttp.ClientTimeout(total=timeout)) as reply:
                            reply.raise_for_status()
                            conf=await reply.json()
                        servers=[STUN, EXTRA_STUNS]
                        turn_added=False
                        for item in conf.get('iceServers',[]):
                            urls=item.get('urls',[])
                            if isinstance(urls,str):urls=[urls]
                            urls=[u for u in urls if isinstance(u,str) and u.startswith(('turn:','turns:'))]
                            if urls and isinstance(item.get('username'),str) and isinstance(item.get('credential'),str):
                                servers.append({'urls':urls,'username':item['username'],'credential':item['credential']})
                                turn_added=True
                        if not turn_added:raise ValueError('no configured TURN')
                        self.ice={'iceServers':servers,'relayAvailable':True}
                        self.selected_ice=asyncio.create_task(self.prepare_route(self.ice))
                        self.ice_until=time.monotonic()+300
                        self.relay_attempt=attempt+1
                        self.relay_failures=0
                        self.relay_refresh_at=0
                        self.status(lastRelayConfigRoute='direct')
                        return self.ice
                    except (aiohttp.ClientError,asyncio.TimeoutError,ValueError):
                        continue
            self.relay_attempt=attempt+1
            self.relay_failures=min(5,getattr(self,'relay_failures',0)+1)
            self.relay_refresh_at=time.monotonic()+5*2**(self.relay_failures-1)
            raise RuntimeError('configured TURN unavailable')

    def _refresh_relay_if_due(self, now):
        if self.direct_only:return
        if self.rolling or self.is_light_sleep() or now<getattr(self,'relay_refresh_at',0):
            return
        if getattr(self,'ice',None) is None:
            # Startup has its own warmup. Only retry a confirmed failure.
            # Stop probing while idle after three background retries.
            failures=getattr(self,'relay_failures',0)
            if not failures or (failures>=4 and now-self.last_used>60):
                return
        elif now+60<self.ice_until:
            return
        self.relay_refresh_at=now+25
        self.warm_relay_soon(refresh=True)

    async def prepare_route(self, config):
        try:
            # No TURN socket monkey-patching. ICE chooses a direct or relay
            # candidate without an extra proxy hop.
            await self._media_module()
            # WarmTransport measures the actual sockets for each peer. A
            # previous UDP probe is not proof a later allocation will work.
            return {**config,'selectedTurnTransport':'auto'}
        except Exception:
            return config

    async def resolved_relay_configuration(self, wait_selected=1.5):
        config=await self.relay_configuration()
        selected=getattr(self,'selected_ice',None)
        if selected is not None:
            if not selected.done() and wait_selected>0:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(asyncio.shield(selected),wait_selected)
            if selected.done() and not selected.cancelled() and selected.exception() is None:
                return selected.result()
        return config if isinstance(config,dict) else getattr(self,'ice',{'iceServers':[STUN]})

    def warm_relay_soon(self, *, refresh=False):
        if self.direct_only:return
        if self.rolling or self.is_light_sleep() or not getattr(self,'state',None) or getattr(self,'ice_lock',None) is None:return
        task=getattr(self,'relay_warm_task',None)
        if task is not None and not task.done():return
        async def warm():
            with contextlib.suppress(Exception):
                if refresh:
                    await self.relay_configuration(refresh=True)
                await self.resolved_relay_configuration(wait_selected=5.0)
        self.relay_warm_task=asyncio.create_task(warm())

    async def prime(self):
        if self.is_light_sleep():return
        from warm_transport import WarmTransport
        if self.warm is None:self.warm=WarmTransport()
        await self.relay_configuration()
        config=self.selected_ice.result() if self.selected_ice.done() else self.ice
        native=await self._media_module()
        if self.warm.peer is not None and time.monotonic()-self.warm.created>100:
            await self.warm.close()
        self.warm.start(native.desktop_ice_servers(config))

    def prime_soon(self):
        if self.direct_only:return
        if self.is_light_sleep():return
        if self.warm_job is None or self.warm_job.done():
            self.warm_job=asyncio.create_task(self.prime())
            self.warm_job.add_done_callback(lambda task: None if task.cancelled() else task.exception())

    def prime_direct_soon(self):
        if self.is_light_sleep():return
        self.direct_last_used=time.monotonic()
        if self.direct_job is not None and not self.direct_job.done():return
        async def prepare():
            native=await self._media_module()
            from warm_transport import WarmTransport
            if self.direct_warm is None:self.direct_warm=WarmTransport()
            if self.direct_warm.peer is not None and self.direct_warm.expired():
                await self.direct_warm.close()
            self.direct_warm.start(native.desktop_ice_servers({'iceServers':DIRECT_ICE}))
        self.direct_job=asyncio.create_task(prepare())
        self.direct_job.add_done_callback(lambda task:None if task.cancelled() else task.exception())

    async def take_peer(self, servers):
        from warm_transport import new_peer
        urls = [url for server in servers for url in ([server.urls] if isinstance(server.urls,str) else server.urls)]
        if not any(url.startswith(('turn:','turns:')) for url in urls):
            # A host-only request must also remain host-only.
            if urls!=[STUN['urls'], *EXTRA_STUNS['urls']]:return new_peer(servers)
            self.prime_direct_soon()
            await asyncio.shield(self.direct_job)
            peer=await self.direct_warm.take(servers,claim_gather=True)
            self.prime_direct_soon()
            return peer
        if self.warm is None:return new_peer(servers)
        peer=await self.warm.take(servers,claim_gather=True)
        self.prime_soon()
        return peer

    def prepare_pad(self):
        if self.is_light_sleep() or self._lid_access()!='control':return
        snapshot=self._lid_snapshot()
        if self.pad_prep_job is not None and not self.pad_prep_job.done():return
        async def prepare():
            native=await self._media_module()
            config=await self.selected_ice
            if self._lid_permits(snapshot):
                self._get_pad(snapshot).prepare(native.desktop_ice_servers(config))
        self.pad_prep_job=asyncio.create_task(prepare())
        self.pad_prep_job.add_done_callback(lambda task: None if task.cancelled() else task.exception())

    async def close_desktop(self):
        # The caller holds self.gate until native cleanup has returned.
        try:
            watcher=getattr(self,'desktop_watcher',None)
            if watcher is not None:
                watcher.cancel()
                await asyncio.gather(watcher,return_exceptions=True)
                self.desktop_watcher=None
            await self.agent.close()
        finally:
            release_display(self.agent)
            self.agent = None
            clock, self.clock = self.clock, None
            if clock is not None:
                clock.__exit__(None,None,None)

    async def reload_capture(self, previous):
        async with self.gate:
            if self.agent is not previous:return
            await self.close_desktop()

    async def create_answer(self, req, desc, accessory_device=None):
        if self.direct_only:
            # Stale clients may still offer TURN from a previously cached config.
            desc={**desc, 'preferences':{**(desc.get('preferences') or {}), 'directOnly':True, 'wifiRelay':False},
                  'sdp':re.sub(r'^a=candidate:[^\r\n]*\btyp relay\b[^\r\n]*(?:\r?\n|$)', '', desc['sdp'], flags=re.I|re.M)}
        viewer=desc.get('viewerId')
        key=None
        if desc.get('mode')!='pad' and isinstance(viewer,str) and 0<len(viewer)<=80:
            key=(accessory_device,viewer)
            if not hasattr(self,'_pending_offers'):self._pending_offers={}
            self._pending_offers[key]=req
        self._session_starting = getattr(self, '_session_starting', 0) + 1
        try:
            return await self._create_answer(req, desc, accessory_device=accessory_device, pending_key=key)
        finally:
            self._session_starting -= 1
            if key is not None and self._pending_offers.get(key)==req:
                self._pending_offers.pop(key,None)

    async def _create_answer(self, req, desc, accessory_device=None, pending_key=None):
        if self.is_light_sleep():raise RuntimeError('host-in-light-sleep')
        snapshot=self._require_lid(desc)
        if desc.get('mode')=='pad':
            native=await self._media_module()
            config={'iceServers':DIRECT_ICE}
            if desc.get('preferences',{}).get('wifiRelay') and not desc.get('preferences',{}).get('directOnly'):
                config=await self.resolved_relay_configuration()
            pad=self._get_pad(snapshot)
            answer=await pad.answer(req,desc,native.desktop_ice_servers(config))
            self._require_lid(desc,snapshot)
            if desc.get('padProtocol')==2 and desc.get('preferences',{}).get('wifiRelay') and not self.is_light_sleep():
                self.prepare_pad()
            return answer
        from stream_profile import monitor_profile
        desc={**desc,'preferences':monitor_profile(desc.get('preferences'))}
        strict=desc['preferences'].get('directOnly') is True
        use_relay=bool(desc.get('preferences',{}).get('wifiRelay')) and not strict
        config={'iceServers':DIRECT_ICE}
        if use_relay:
            self.relay_last_used=time.monotonic()
            config=await self.resolved_relay_configuration()
        else:
            self.prime_direct_soon()
        # A stalled idle teardown must not keep all the negotiation slots
        # occupied by offers whose browsers have already given up.
        async with asyncio.timeout(self.desktop_gate_timeout):
            await self.gate.acquire()
        try:
            if pending_key is not None and self._pending_offers.get(pending_key)!=req:
                raise SupersededOffer()
            self.last_used=time.monotonic()
            if self.native is None:self.native=await self._media_module()
            self._require_lid(desc,snapshot)
            if self.agent is not None and self.agent.closed:
                await self.close_desktop()
            if self.agent is None:
                self._require_lid(desc,snapshot)
                await self._open_desktop(snapshot)
            self._require_lid(desc,snapshot)
            allowed=getattr(self.agent,'wifi_access_allowed',None)
            if allowed is not None and not allowed():raise LidDenied('host-view-unavailable')
            if pending_key is not None and self._pending_offers.get(pending_key)!=req:
                raise SupersededOffer()
            self.agent.selected_turn_transport=config.get('selectedTurnTransport','unchanged')
            self.agent.ice_config=config
            self.agent.ice_servers=self.native.desktop_ice_servers(config)
            ans=await asyncio.wait_for(self.agent.answer(desc,session_id=req,accessory_device=accessory_device),21)
            self._require_lid(desc,snapshot)
            self.status(lastRouteAttempt='relay' if use_relay else 'direct',
                        lastOfferCandidates=candidate_types(desc['sdp']),lastAnswerCandidates=candidate_types(ans['sdp']))
            return {'sdp':ans['sdp'],'type':ans['type']}
        finally:
            self.gate.release()

    def live_media_peer(self,req):
        peer=getattr(getattr(self,'pad',None),'sessions',{}).get(req)
        if peer is None:
            peer=next((s.pc for s in getattr(getattr(self,'agent',None),'sessions',()) if s.session_id==req and not s.closed),None)
        return peer if peer and peer.connectionState not in ('closed','failed','disconnected') else None

    def observe_handshake(self, req, desc, answer, reverse_timeout=15):
        peer=self.live_media_peer(req)
        if peer is None or not hasattr(peer,'on'):return
        summary=transport_summary(desc)
        summary['mode']='pad' if desc.get('mode')=='pad' else 'desktop'
        summary['answer']=candidate_types(answer['sdp'])
        began=time.monotonic()
        expiry=None
        def state():
            connection=peer.connectionState
            self._cpu_changed()
            if expiry and connection in ('connected','failed','closed'):
                expiry.cancel()
            pair_types=[]
            transport=getattr(getattr(peer,'sctp',None),'transport',None)
            conn=getattr(getattr(transport,'transport',None),'_connection',None)
            for pair in getattr(conn,'_nominated',{}).values():
                pair_types.append([pair.local_candidate.type,pair.remote_candidate.type])
            checks=getattr(conn,'_check_list',())
            self.diag('media_state', **summary, req=req[:12], state=connection,
                      elapsedMs=round(1000*(time.monotonic()-began)), pairs=pair_types,
                      ice=getattr(peer,'iceConnectionState',None), checks=len(checks),
                      succeeded=sum(getattr(getattr(p,'state',None),'name','')=='SUCCEEDED' for p in checks),
                      incoming=len(getattr(conn,'_early_checks',())))
        def expire_unrouted():
            # Do not hold a negotiation slot for the full desktop idle timeout
            # if a browser offered no addresses and never sent an ICE check.
            if peer.connectionState not in ('new','connecting') or self.live_media_peer(req) is not peer:return
            if getattr(peer,'iceConnectionState',None) in ('connected','completed'):return
            self.diag('reverse_expired',req=req[:12],**summary)
            if summary['mode']=='pad':
                asyncio.create_task(self.pad.close(req))
            else:
                session=next((s for s in self.agent.sessions if s.pc is peer and not s.closed),None)
                if session:asyncio.create_task(session.close('reverse-ice-timeout'))
        if not summary.get('candidates'):
            expiry=asyncio.get_running_loop().call_later(reverse_timeout,expire_unrouted)
        peer.on('connectionstatechange',state)
        state()

    def record_answer_write(self,kind):
        counts=self.stats.setdefault('answerSignal',{})
        counts[kind]=counts.get(kind,0)+1

    def answer_frame(self,src,req,answer_key,outcome,allow_gzip=False):
        outcome['at']=int(time.time()*1000)
        iv=secrets.token_bytes(12)
        body=json.dumps(outcome,separators=(',',':')).encode()
        if allow_gzip and len(body)>1800:
            compressed=b'DZ\x01'+gzip.compress(body,compresslevel=1,mtime=0)
            if len(compressed)<len(body):body=compressed
        box=answer_key.encrypt(iv,body,aad('ANSWER',self.host,src,req))
        return {'type':'ANSWER','dst':src,'payload':{'type':'media','connectionId':req,
                'sdp':{'type':'answer','sdp':SIGNALING_SDP},'metadata':{'v':1,'iv':enc(iv),'box':enc(box)}}}

    async def respond(self, ws, src, req, desc, handle, answer_key, public=None, enrollment_only=False,copies=None):
        access_epoch=desc.pop('_accessEpoch',None)
        if access_epoch!=self.grants.generation():return
        binding=desc.pop('_copyBinding',None)
        deadline=desc.pop('_copyUntil',0)
        epoch=desc.pop('_offerEpoch',None)
        if epoch and (enrollment_only or not copies or not copies.registered(ws,epoch)):return
        requested_epoch=desc.get('offerReplayEpoch')
        stale_check=(desc['type']=='offer-epoch-expired' or
            (desc['type']=='answer-copy' and desc.get('checkMissing') is True and desc.get('viaInbox') is not True
             and copies is not None and binding not in copies.preparing and binding not in copies.records))
        if (stale_check and binding and copies and not enrollment_only and copies.ws is ws and not ws.closed
                and isinstance(requested_epoch,str) and REGISTRATION_EPOCH.fullmatch(requested_epoch) and requested_epoch!=copies.epoch):
            frame=self.answer_frame(src,binding[3],answer_key,{'value':{'type':'offer-epoch-expired',
                'offerReplayEpoch':requested_epoch,'fingerprint':binding[4]}})
            try:await ws.send_json(frame)
            except (aiohttp.ClientError,OSError,RuntimeError):self.record_answer_write('epochExpiredWriteFailed')
            else:self.record_answer_write('epochExpiredWritten')
            return
        if desc['type']=='offer-epoch-expired':return
        if desc['type']=='clock-sync':
            frame=self.answer_frame(src,req,answer_key,{'value':{'type':'clock-sync','serverAt':desc['serverAt']}})
            try:await ws.send_json(frame)
            except (aiohttp.ClientError,OSError,RuntimeError):self.diag('clock_sync_send_failed',req=req[:12])
            else:self.diag('clock_sync_sent',req=req[:12],serverAt=desc['serverAt'])
            return
        if desc['type']=='answer-copy':
            if copies and binding and not enrollment_only:
                via_inbox=desc.get('viaInbox') is True
                frame=copies.take(ws,binding,self.live_media_peer(binding[3]),via_inbox)
                kind='inbox' if via_inbox else 'copy'
                if frame is None and not via_inbox and copies.report_preparing(ws,binding):
                    kind='preparing'
                    frame=self.answer_frame(src,binding[3],answer_key,{'value':{'type':'answer-preparing'}})
                if (frame is None and not via_inbox and desc.get('checkMissing') is True
                        and copies.confirm_missing(ws,desc.get('offerReplayEpoch'),binding,self.seen)):
                    kind='missing'
                    frame=self.answer_frame(src,binding[3],answer_key,{'value':{'type':'offer-missing',
                        'offerReplayEpoch':copies.epoch,'fingerprint':binding[4]}})
                if frame:
                    try:await ws.send_json(frame)
                    except (aiohttp.ClientError,OSError,RuntimeError):self.record_answer_write(kind+'WriteFailed')
                    else:self.record_answer_write(kind+'Written')
                else:self.record_answer_write(kind+'Unavailable')
            return
        inbox=desc.get('answerInbox')
        if not isinstance(inbox,str) or not ANSWER_INBOX.fullmatch(inbox):inbox=None
        if copies and binding and (inbox or epoch) and ws is copies.ws and len(copies.preparing)<4:
            copies.preparing[binding]=[deadline,4]
        outcome={}
        try:
            if desc['type']=='request-access':
                outcome['value']=self.browsers.request(handle,public,desc.get('device'),desc.get('proof'))
                if not enrollment_only and outcome['value'].get('approved'):
                    self.last_used=time.monotonic()
                    outcome['value']['mediaBuild']=self.stats['mediaBuild']
                    outcome['value']['answerCopy']=1
                    outcome['value']['answerInbox']=1
                    if copies and copies.ws is ws and not ws.closed:
                        outcome['value']['offerReplayEpoch']=copies.epoch
                    if getattr(self,'quiet_power',None) is not None:
                        outcome['value']['quietPower']=1
                        outcome['value']['power']=self.quiet_power.compact_snapshot()
                    if not self.is_light_sleep():
                        self.prime_direct_soon()
            elif desc['type']=='runtime-query':
                self.last_used=time.monotonic()
                if not enrollment_only and not self.is_light_sleep():self.prime_direct_soon()
                outcome['value']={'type':'runtime','build':MEDIA_BUILD,'answerCopy':1,'answerInbox':1,'answerAcrossRegistration':1}
                if not enrollment_only and handle and handle.startswith('d-') and copies and copies.ws is ws and not ws.closed:
                    outcome['value']['offerReplayEpoch']=copies.epoch
                if not enrollment_only and getattr(self,'quiet_power',None) is not None:
                    outcome['value']['quietPower']=1
                    outcome['value']['power']=self.quiet_power.compact_snapshot()
            elif desc['type']=='power-state':
                if enrollment_only:
                    outcome['value']={'type':'power-state','ok':False,'supported':False,'error':'当前会话仅用于设备验证，无法读取电源状态。'}
                elif getattr(self,'quiet_power',None) is None:
                    outcome['value']={'type':'power-state','ok':False,'supported':False,'error':'当前电脑端不支持伪关机与轻休眠。'}
                else:
                    self.last_used=time.monotonic()
                    outcome['value']={'type':'power-state','ok':True,'supported':True,'state':await self._panel_status(handle)}
            elif desc['type']=='power-set':
                if enrollment_only:
                    outcome['value']={'type':'power-state','ok':False,'supported':False,'error':'当前会话仅用于设备验证，无法控制电源模式。'}
                elif getattr(self,'quiet_power',None) is None:
                    outcome['value']={'type':'power-state','ok':False,'supported':False,'error':'当前电脑端不支持伪关机与轻休眠。'}
                else:
                    self.last_used=time.monotonic()
                    action=desc.get('action')
                    page_id=desc.get('pageId')
                    if page_id is not None and (not isinstance(page_id,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}',page_id)):
                        page_id=None
                    device=handle if isinstance(handle,str) and handle.startswith('d-') else None
                    access=self._lid_access()
                    if access!='control' and not (access=='readonly' and action=='wake' and self.is_light_sleep()):
                        outcome['value']={'type':'power-state','ok':False,'supported':True,
                                          'error':'电脑锁定或开盖时禁止远程更改电源。','state':self._power_panel_state(device)}
                    elif action in SHUTDOWN_ACTIONS:
                        outcome['value'] = self._request_shutdown(
                            action, device, page_id, access_epoch, desc.get('confirmation'))
                    else:
                        if action not in ('normal','fake_off','light_sleep','wake'):action=None
                        result=await self.quiet_power.apply_action(action,actor_handle=device,page_id=page_id)
                        outcome['value']={'type':'power-state',**result,'state':self._power_panel_state(device)}
            elif desc['type']=='enroll':
                outcome['value']=self.grants.enroll(handle,desc.get('device'))
            elif desc['type'] in ('ice-config','pad-config'):
                self.last_used=time.monotonic()
                if self.direct_only or desc.get('directOnly') is True:
                    config={'iceServers':DIRECT_ICE,'relayAvailable':False}
                else:
                    # Send the usable server list promptly. Picking the fastest
                    # local allocation can continue while the browser gathers.
                    config=await self.resolved_relay_configuration(wait_selected=0)
                if desc['type']=='ice-config' and not self.direct_only and not desc.get('directOnly') and not self.is_light_sleep():
                    self.relay_last_used=self.last_used
                    self.prime_soon()
                outcome['value']={'type':'ice-config',**config,'padProtocol':2}
                # An authenticated config reply is already a proof that this
                # address can answer, so a fresh mobile tab need not do a
                # separate round trip for the current offer capabilities.
                if not enrollment_only and handle and handle.startswith('d-'):
                    outcome['value'].update(build=MEDIA_BUILD,answerCopy=1,answerInbox=1,answerAcrossRegistration=1)
                    if copies and copies.ws is ws and not ws.closed:
                        outcome['value']['offerReplayEpoch']=copies.epoch
                    if getattr(self,'quiet_power',None) is not None:
                        outcome['value']['quietPower']=1
                        outcome['value']['power']=self.quiet_power.compact_snapshot()
                if desc['type']=='pad-config' and not self.direct_only and not desc.get('directOnly') and not self.is_light_sleep():self.prepare_pad()
            else:
                device=handle if isinstance(handle,str) and handle.startswith('d-') else None
                snapshot=self._require_lid(desc)
                qp=getattr(self,'quiet_power',None)
                if qp is not None and qp.is_light_sleep:
                    woke=await qp.wake_for_offer(device,desc)
                    if not woke.get('ok'):
                        if access_epoch!=self.grants.generation():return
                        outcome['error']='host-in-light-sleep'
                        outcome['power']=woke['state']
                        self.diag('offer_rejected_light_sleep',mode=desc.get('mode'),req=req[:12],handle=(handle[:10] if isinstance(handle,str) else None))
                        frame=self.answer_frame(src,req,answer_key,outcome,desc.get('acceptGzip') is True)
                        transport=copies.ws if copies and copies.ws is not None else ws
                        if not transport.closed:
                            with contextlib.suppress(aiohttp.ClientError,OSError,RuntimeError):
                                await transport.send_json(frame)
                        return
                self._require_lid(desc,snapshot)
                self.status(offers=self.stats['offers']+1)
                outcome['value']=await self.create_answer(req,desc,accessory_device=device)
                self._require_lid(desc,snapshot)
                # Observability cannot be allowed to turn a valid answer into a failure.
                with contextlib.suppress(Exception):self.observe_handshake(req,desc,outcome['value'])
                self.status(answers=self.stats['answers']+1,lastNativeError=None,lastAnswer=int(time.time()))
            if (desc['type'] in ('runtime-query','ice-config','pad-config') and not enrollment_only
                    and isinstance(handle,str) and handle.startswith('d-')):
                outcome['value']['lidAccess']=self._lid_access()
                if outcome['value'].get('offerReplayEpoch'):
                    outcome['value']['offerGzip']=1
        except SupersededOffer:
            self.diag('offer_superseded',req=req[:12])
            return
        except LidDenied as error:
            outcome={'error':str(error)}
        except Exception as error:
            if not enrollment_only:
                failure=type(error).__name__
                self.diag('respond_error', kind=desc.get('type'), mode=desc.get('mode'), error=failure, detail=str(error)[:160])
                self.status(nativeErrors=self.stats['nativeErrors']+1,lastNativeError=failure,
                            lastNativeFailure={'at':int(time.time()),'operation':desc.get('type'),'error':failure})
            outcome['error'] = 'media-unavailable'
        else:
            if not enrollment_only and isinstance(getattr(self, 'stats', None), dict):
                self.stats['lastSignal'] = {'at': int(time.time()), 'event': desc.get('type'), 'ok': True}
                self.diag('respond_ok', kind=desc.get('type'), mode=desc.get('mode'), req=req[:12], approved=outcome.get('value',{}).get('approved') if desc.get('type')=='request-access' else None)
        finally:
            if copies and binding:copies.preparing.pop(binding,None)
        if access_epoch!=self.grants.generation():
            if desc['type']=='offer':
                peer=self.live_media_peer(req)
                if peer is not None:await peer.close()
            return
        frame=self.answer_frame(src,req,answer_key,outcome,desc.get('acceptGzip') is True)
        if copies and binding and 'error' not in outcome and desc['type']=='offer':
            copies.save(ws,binding,deadline,frame,self.live_media_peer(req),inbox)
        transport=copies.ws if copies and copies.ws is not None else ws
        if not transport.closed:
            try:await transport.send_json(frame)
            except (aiohttp.ClientError,OSError,RuntimeError):
                if desc['type']=='offer':self.record_answer_write('originalWriteFailed')
            else:
                if desc['type']=='offer':
                    self.record_answer_write('originalWritten' if transport is ws else 'replacementWritten')
        elif desc['type']=='offer':self.record_answer_write('originalSocketClosed')

    async def clean_idle_media(self):
        if self.direct_warm is not None and self.direct_warm.peer is not None and (self.is_light_sleep() or time.monotonic()-self.direct_last_used>90):
            await self.direct_warm.close()
        if not self.direct_only and not self.is_light_sleep() and time.monotonic()-self.relay_last_used < 90:
            self.prime_soon()
        elif self.warm is not None and self.warm.peer is not None and not self.gate.locked():
            await self.warm.close()
        if self.agent is None or self.gate.locked() or time.monotonic()-self.last_used<=60:
            return
        async with self.gate:
            agent = self.agent
            if agent is None or time.monotonic()-self.last_used<=60:
                return
            # A closed session remains in this list until its teardown has
            # finished. Its own watchdog/transport callback owns the close.
            # Leave the desktop available to answer another viewer meanwhile.
            devices = agent.media_devices
            if (agent.sessions or agent.capture_job is not None or getattr(agent.display_switch,'pending',None) is not None
                    or getattr(devices,'open_tasks',None) or getattr(devices,'cleanup_tasks',None)):
                return
            await self.close_desktop()

    def media_cleanup_finished(self, task):
        if not task.cancelled() and (error := task.exception()) is not None:
            print(json.dumps({'mediaCleanupError':type(error).__name__}),flush=True)

    def _interactive_connection(self):
        if self.rolling or self._lid_access() != 'control':
            return False
        now = time.monotonic()
        for session in getattr(getattr(self, 'agent', None), 'sessions', ()):
            if (session.closed or getattr(session, 'readonly', False)
                    or getattr(session, 'input_retired', False) or getattr(session, '_wifi_revoked', False)):
                continue
            seen = getattr(session, 'visible_video_at', None)
            if (getattr(session.pc, 'connectionState', None) == 'connected'
                    and getattr(getattr(session, 'primary_input', None), 'readyState', None) == 'open'
                    and seen is not None and 0 <= now - seen < 10):
                return True
        pad = getattr(self, 'pad', None)
        return any(pc.connectionState == 'connected' and
                   getattr(getattr(pad, 'channels', {}).get(key), 'readyState', None) == 'open'
                   for key, pc in getattr(pad, 'sessions', {}).items())

    def _cpu_changed(self):
        signal = getattr(self, '_cpu_signal', None)
        if signal is not None:
            signal.set()

    async def _watch_session_cpu(self, signal):
        qp = self.quiet_power
        while self._cpu_signal is signal:
            signal.clear()
            changed = await qp.sync_session_cpu(self._interactive_connection)
            if changed:
                self.status(quietPower=qp.compact_snapshot())
            if self._cpu_signal is not signal:
                break
            # No extra wake-ups during standby or while waiting for a peer.
            peers = (getattr(self.agent, 'sessions', None) or getattr(self.pad, 'sessions', None))
            delay = 5 if qp._session_cpu_error else (1 if peers and qp.mode == 'fake_off' else None)
            try:
                await asyncio.wait_for(signal.wait(), delay)
            except asyncio.TimeoutError:
                pass

    def _night_busy(self):
        emergency = getattr(self, 'emergency_shutdown', None)
        if emergency is not None and emergency.submitting:
            return True
        if getattr(self, 'media_tasks', None) or getattr(self, '_session_starting', 0):
            return True
        for session in getattr(getattr(self, 'agent', None), 'sessions', ()):
            channel = getattr(session, 'file_channel', None)
            if getattr(channel, 'transfer_active', False):
                return True
        return False

    async def _power_tick(self):
        if self.rolling:
            return
        qp = self.quiet_power
        previous = self.night_power.error
        entered = await self.night_power.check(qp, busy=self._night_busy)
        if entered:
            # A pre-hibernation TCP session must never be reused after S4.
            socket = getattr(self, '_broker_socket', None)
            if socket is not None and not socket.closed:
                with contextlib.suppress(aiohttp.ClientError, OSError, RuntimeError, asyncio.TimeoutError):
                    await asyncio.wait_for(socket.close(), 4)
        if qp.is_light_sleep or entered or previous != self.night_power.error:
            self.status(quietPower=qp.compact_snapshot(), lastStandbyCheck=int(time.time()))

    async def _power_checks(self):
        # Keep the clock local to this host, including while Wi-Fi is offline.
        # No power transition is permitted from a rolling/secondary instance.
        while not self.rolling:
            try:
                if await self.quiet_power.check_cpu_limit(time.time()):
                    self.status(quietPower=self.quiet_power.compact_snapshot())
                await self._power_tick()
            except (OSError, ValueError, RuntimeError):
                self.night_power.error = 'night-unavailable'
            delay = check_delay(time.time(), self.standby_check_interval, self.night_power.week)
            await asyncio.sleep(self.quiet_power.cpu_check_delay(time.time(), delay))

    async def maintain(self, ws):
        last_announcement=time.monotonic()
        while not ws.closed:
            before_sleep=time.monotonic()
            awake_before=awake_seconds()
            sleeping=self.is_light_sleep()
            interval=self.standby_heartbeat_interval if sleeping else self.heartbeat_interval
            if sleeping:
                await self.quiet_power.wait_standby(interval)
            else:
                await asyncio.sleep(interval)
            if ws.closed:return
            now=time.monotonic()
            elapsed=now-before_sleep
            if elapsed>interval+8:
                # A busy machine can miss a timer without suspending. Keep the
                # registration and probe it with the usual bounded heartbeat.
                awake_after=awake_seconds()
                suspended=None
                if awake_before is not None and awake_after is not None and awake_after>=awake_before:
                    suspended=max(0.0,elapsed-(awake_after-awake_before))
                if suspended is None or suspended>8:
                    # Resume (or an unavailable clock): discard the stale socket.
                    self.diag('resume_check',elapsedMs=round(elapsed*1000),
                              suspendedMs=None if suspended is None else round(suspended*1000))
                    self.workspace_retry_count=0
                    if not self.is_light_sleep():
                        self.schedule_workspace_check()
                    await ws.close()
                    return
                self.diag('delayed_heartbeat',lateMs=round((elapsed-interval)*1000))
            if self.rolling_can_retire():
                self.drained=True;await ws.close();return
            if not self.is_light_sleep():
                self._refresh_relay_if_due(now)
                workspace_state = (self.stats.get('workspaceStartup', {}).get('state')
                                   if isinstance(self.stats.get('workspaceStartup'), dict) else None)
                workspace_task = getattr(self, 'workspace_task', None)
                if (not self.rolling and workspace_state in ('unavailable', 'deferred')
                        and not self.workspace_topology_busy()
                        and (workspace_task is None or workspace_task.done())
                        and getattr(self, 'workspace_retry_count', 0) < self.workspace_max_retries
                        and (workspace_state == 'deferred'
                             or now - getattr(self, 'workspace_retry_at', 0) >= self.workspace_retry_interval)):
                    if workspace_state == 'unavailable':
                        self.workspace_retry_count = getattr(self, 'workspace_retry_count', 0) + 1
                        self.workspace_retry_at = now
                    self.schedule_workspace_check()
            try:
                await asyncio.wait_for(ws.send_json({'type':'HEARTBEAT'}), 6)
            except (aiohttp.ClientError, OSError, RuntimeError, asyncio.TimeoutError):
                with contextlib.suppress(aiohttp.ClientError, OSError, RuntimeError, asyncio.TimeoutError):
                    await asyncio.wait_for(ws.close(), 4)
                return
            if (not self.is_light_sleep() or self.rolling) and now-last_announcement>=2*interval:
                last_announcement=now
                with contextlib.suppress(OSError):self.status()
            if not self.is_light_sleep() and (self.media_cleanup_task is None or self.media_cleanup_task.done()):
                # One service-owned cleanup survives broker reconnects. A
                # slow TURN or Windows teardown cannot stall socket heartbeats.
                self.media_cleanup_task=asyncio.create_task(self.clean_idle_media())
                self.media_cleanup_task.add_done_callback(self.media_cleanup_finished)

    def workspace_topology_busy(self):
        if self._lid_access() != 'control':
            return 'lid-restricted'
        if getattr(self, '_session_starting', 0) > 0:
            return 'capture-starting'
        gate = getattr(self, 'gate', None)
        if gate is not None and gate.locked():
            return 'gate-locked'
        if getattr(self, 'media_tasks', None):
            return 'media-offer'
        pad = getattr(self, 'pad', None)
        if getattr(pad, 'sessions', None):
            return 'pad-session'
        agent = getattr(self, 'agent', None)
        if agent is not None and not getattr(agent, 'closed', False):
            if getattr(agent, 'sessions', None):
                return 'desktop-session'
            if getattr(agent, 'capture_job', None) is not None:
                return 'capture-job'
            switch = getattr(agent, 'display_switch', None)
            if getattr(switch, 'pending', None) is not None or getattr(switch, 'restarting', False):
                return 'display-switch'
            return 'desktop-agent'
        return None

    def _workspace_is_ready(self):
        current = self.stats.get('workspaceStartup') if isinstance(getattr(self, 'stats', None), dict) else None
        return isinstance(current, dict) and current.get('state') in ('ready', 'restored', 'upgraded', 'not-configured', 'unsupported')

    def _workspace_task_done(self, task):
        if getattr(self, 'workspace_task', None) is task:
            self.workspace_task = None
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            name = type(error).__name__
            detail = str(error)[:160]
            self.workspace_retry_at = time.monotonic()
            self.diag('workspace_task_error', error=name, detail=detail)
            self.status(workspaceStartup={'state': 'unavailable', 'error': name,
                                          'detail': detail, 'at': int(time.time())})

    async def _run_workspace_call(self, fn, *args, **kwargs):
        inflight = getattr(self, '_workspace_inflight', None)
        if inflight is not None and not inflight.done():
            raise TimeoutError('previous workspace operation still running')
        call = asyncio.create_task(asyncio.to_thread(fn, *args, **kwargs))
        self._workspace_inflight = call
        call.add_done_callback(lambda t: None if t.cancelled() else t.exception())
        return await asyncio.wait_for(asyncio.shield(call), self.workspace_attempt_timeout)

    def schedule_workspace_check(self):
        if self._lid_access() != 'control':
            return None
        # Do not activate dormant 4K workspaces or promote to 120 Hz in quiet mode.
        if getattr(getattr(self, 'quiet_power', None), 'is_quiet', False):
            return None
        if self.rolling or self.is_light_sleep() or not getattr(self, 'state', None):
            return None
        task = getattr(self, 'workspace_task', None)
        if task is not None and not task.done():
            return task
        busy = self.workspace_topology_busy()
        if busy:
            self.diag('workspace_deferred', reason=busy)
            if not self._workspace_is_ready():
                self.status(workspaceStartup={'state': 'deferred', 'reason': busy, 'at': int(time.time())})
            return None
        task = asyncio.create_task(self.prepare_workspace())
        self.workspace_task = task
        task.add_done_callback(self._workspace_task_done)
        return task

    async def prepare_workspace(self):
        from display_workspace import ensure_workspace_refresh, restore_configured_workspace
        if not self._workspace_is_ready():
            self.status(workspaceStartup={'state': 'pending', 'at': int(time.time())})
        attempts = len(self.workspace_retry_delays) + 1
        for attempt in range(attempts):
            busy = self.workspace_topology_busy()
            if busy:
                self.diag('workspace_deferred', reason=busy, attempt=attempt + 1)
                if not self._workspace_is_ready():
                    self.status(workspaceStartup={'state': 'deferred', 'reason': busy, 'at': int(time.time())})
                return
            try:
                result = await self._run_workspace_call(restore_configured_workspace, self.state)
            except Exception as error:
                name = type(error).__name__
                detail = str(error)[:160]
                self.diag('workspace_error', attempt=attempt + 1, error=name, detail=detail)
                inflight = getattr(self, '_workspace_inflight', None)
                stuck = inflight is not None and not inflight.done()
                if attempt == attempts - 1 or stuck:
                    self.workspace_retry_at = time.monotonic()
                    self.status(workspaceStartup={
                        'state': 'unavailable', 'error': name, 'detail': detail,
                        'at': int(time.time()), 'attempts': attempt + 1,
                        **({'stuck': True} if stuck else {}),
                    })
                    return
                await asyncio.sleep(self.workspace_retry_delays[attempt])
            else:
                # Keep a restored 60 Hz workspace usable if the driver refuses
                # its optional 120 Hz mode. Never retry after a capture starts.
                if (result.get('refresh', 120) < 119 and
                        not getattr(getattr(self, 'quiet_power', None), 'is_quiet', False)):
                    busy = self.workspace_topology_busy()
                    if busy:
                        self.diag('workspace_refresh_deferred', reason=busy)
                        result = {**result, 'refreshDeferred': busy}
                    else:
                        try:
                            result = await self._run_workspace_call(ensure_workspace_refresh, self.state, apply=True)
                        except Exception as error:
                            self.diag('workspace_refresh_error', error=type(error).__name__, detail=str(error)[:160])
                            result = {**result, 'refreshError': type(error).__name__}
                self.workspace_retry_count = 0
                self.diag('workspace_ready', state=result.get('state'), refresh=result.get('refresh'))
                self.status(workspaceStartup=result)
                return

    async def run(self):
        delay = .35
        registration_seconds = 6.0
        # Only the primary host and its local opt-in may manage AC limits.
        cpu_task = None
        self._cpu_signal = None
        qp = getattr(self, 'quiet_power', None)
        if not self.rolling and isinstance(qp, QuietPowerManager) and qp.enable_session_cpu():
            await qp.sync_session_cpu(lambda: False)
            self._cpu_signal = asyncio.Event()
        # Adopt a pre-existing quiet plan before registering or warming media.
        if getattr(self, 'quiet_power', None) is not None:
            await self.quiet_power.startup()
        self._start_lid()
        self.warming=asyncio.create_task(asyncio.to_thread(importlib.import_module,'rtc_agent'))
        self.status(registered=False)
        if not self.rolling and not self.is_light_sleep():
            self.schedule_workspace_check()
        primed=False
        copies=AnswerCopies(None)
        power_checks = None
        if self._cpu_signal is not None:
            cpu_task = asyncio.create_task(self._watch_session_cpu(self._cpu_signal))
        if not self.rolling and getattr(self, 'night_power', None) is not None:
            power_checks = asyncio.create_task(self._power_checks())
        try:
            async with aiohttp.ClientSession(trust_env=False) as client:
                while True:
                    try:
                        params = {'key':'peerjs','id':self.host+(f'-media{self.rolling_slot}' if self.rolling else ''),'token':self.token,'version':'1.5.5'}
                        async with registered_socket(client,BROKER,params,registration_seconds) as ws:
                            delay = .35
                            registration_seconds = 6.0
                            self.status(registered=True, lastRegistration=int(time.time()),
                                        lastBrokerRoute='direct',
                                        lastTransportError=None)
                            self.diag('broker_open', route='direct')
                            if not self.rolling and not self.is_light_sleep():
                                if not primed:
                                    self.prime_direct_soon()
                                    self.warm_relay_soon()
                                    primed=True
                                else:
                                    self.schedule_workspace_check()
                                    self.warm_relay_soon()
                            self._broker_socket = ws
                            ping = asyncio.create_task(self.maintain(ws))
                            copies.attach(ws)
                            try:
                                async for frame in ws:
                                    if frame.type != aiohttp.WSMsgType.TEXT:
                                        continue
                                    wire = None
                                    try:
                                        wire = json.loads(frame.data)
                                        if isinstance(wire, dict) and wire.get('type') == 'OFFER':
                                            self.stats['framesReceived'] = self.stats.get('framesReceived', 0) + 1
                                        obj = self.unpack(wire,copies) if isinstance(wire, dict) else None
                                    except Exception as error:
                                        src = wire.get('src') if isinstance(wire, dict) else None
                                        meta = wire.get('payload', {}).get('metadata') if isinstance(wire, dict) and isinstance(wire.get('payload'), dict) else None
                                        handle = meta.get('key') if isinstance(meta, dict) else None
                                        self._reject_unpack('exc_' + type(error).__name__, src=src, handle=handle)
                                        continue
                                    if obj:
                                        # Discovery never allocates media or consumes a negotiation slot.
                                        if obj[2]['type'] in ('runtime-query','answer-copy','offer-epoch-expired','clock-sync','power-state'):
                                            await self.respond(ws,*obj,copies=copies)
                                            continue
                                        is_media=obj[2]['type']=='offer'
                                        # TURN prefetch or enrollment from one tab
                                        # must not consume another tab's offer slot.
                                        busy=(len(self.media_tasks)>=4 if is_media else len(self.tasks)-len(self.media_tasks)>=4)
                                        if busy:
                                            self.status(skippedOffers=self.stats.get('skippedOffers',0)+int(is_media))
                                            continue
                                        task = asyncio.create_task(self.respond(ws,*obj,copies=copies))
                                        self.tasks.add(task)
                                        task.add_done_callback(self.tasks.discard)
                                        if is_media:
                                            self.media_tasks.add(task)
                                            task.add_done_callback(self.media_tasks.discard)
                            finally:
                                self._broker_socket = None
                                copies.detach(ws)
                                ping.cancel()
                                await asyncio.gather(ping, return_exceptions=True)
                            if not self.drained:
                                error = ws.exception()
                                reason = type(error).__name__ if error is not None else None
                                self.stats['lastBrokerClose'] = {'at': int(time.time()), 'code': ws.close_code, 'error': reason}
                                self.diag('broker_close', code=ws.close_code, error=reason)
                                if reason is not None:
                                    self.stats['lastTransportError'] = reason
                    except (aiohttp.ClientError, OSError, ValueError, asyncio.TimeoutError, TypeError) as error:
                        if isinstance(error,asyncio.TimeoutError):
                            registration_seconds = min(12,registration_seconds * 1.5)
                        self.diag('broker_error', error=type(error).__name__, route='direct')
                        self.status(lastTransportError=type(error).__name__)
                    self.status(registered=False)
                    if self.drained:
                        return
                    await asyncio.sleep(delay+random.uniform(0,.2))
                    delay = min(3, delay*2)
        finally:
            if cpu_task is not None:
                # Let any in-flight powercfg command finish before restoring.
                self._cpu_changed()
                self._cpu_signal = None
                await asyncio.gather(cpu_task, return_exceptions=True)
            if self.lid_guard is not None:
                await asyncio.to_thread(self.lid_guard.close)
            if self._lid_cleanup is not None:
                await asyncio.gather(self._lid_cleanup,return_exceptions=True)
            if power_checks is not None:
                power_checks.cancel()
                await asyncio.gather(power_checks, return_exceptions=True)
                with contextlib.suppress(OSError):
                    self.night_power.close()
            qp = getattr(self, 'quiet_power', None)
            if qp is not None:
                with contextlib.suppress(Exception):
                    await qp.restore_on_shutdown()
            task = getattr(self, 'workspace_task', None)
            if task is not None and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            copies.close()


if __name__ == '__main__':
    args = argparse.ArgumentParser()
    args.add_argument('--state', required=True, type=Path)
    args.add_argument('--init', action='store_true')
    args.add_argument('--invite', type=Path)
    args.add_argument('--directory',action='store_true',help='Print only public host discovery information')
    args.add_argument('--list-requests',action='store_true')
    args.add_argument('--approve-browser',metavar='REQUEST_ID')
    args.add_argument('--password-upgrade',type=int,metavar='PREVIOUS_PID',help='Serve password enrollment while a previous running host drains')
    args.add_argument('--rolling',action='store_true',help='Accept new sessions while the previous host drains')
    args.add_argument('--rolling-slot',type=int,choices=(41,51,52,54,55,56,57,58,59,60,61,62,63,64,65,67,68,69,70,71,72,73,74,75,76,77,78,79,80,81,82,84,86,87,90,92,94,MEDIA_BUILD),default=41)
    opt = args.parse_args()
    if opt.password_upgrade:
        from password_upgrade import serve
        asyncio.run(serve(Service(opt.state),opt.password_upgrade))
    elif opt.directory or opt.list_requests or opt.approve_browser:
        access=Service(opt.state).browsers
        if opt.directory:print(json.dumps(access.directory()))
        elif opt.list_requests:print(json.dumps([{'request':p.name,'device':v['device'],'first':v['first'],'seen':v['seen']} for p,v in access.outstanding()],ensure_ascii=False))
        else:access.approve(opt.approve_browser)
    elif opt.invite:
        if opt.invite.resolve().parent != opt.state.resolve():
            raise ValueError('Save the invitation in the private state directory')
        service=Service(opt.state)
        service.grants.issue(service.host,PAGE,opt.invite)
    elif opt.init:
        init_pair(opt.state)
    else:
        if sys.stdout is None:
            sys.stdout = open(os.devnull,'w')
        if sys.stderr is None:
            sys.stderr = open(os.devnull,'w')
        lock_name=f'rolling-v{opt.rolling_slot}.lock' if opt.rolling else 'running.lock'
        with (opt.state/lock_name).open('a+b') as lock:
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise SystemExit(0)
            if not opt.rolling:
                os.environ['DIANNOW_STATE_DIR']=str(opt.state)
            service=Service(opt.state);service.rolling=opt.rolling;service.rolling_slot=opt.rolling_slot
            service.stats['processPriority']=interactive_priority()
            if service.stats['processPriority']==0x20:
                service.stats['controlLoopPriorityRaised']=prioritize_control_loop()
            from realtime_clock import run_realtime
            from shared_microphone import primary_capability
            with primary_capability(opt.state,opt.rolling):
                run_realtime(service.run())
