import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

function read(relPath) {
  return fs.readFileSync(path.join(root, relPath), 'utf8');
}

function loadRecovery() {
  const listeners = new Map();
  const windowObj = {
    diannowRoute: { stun: [], relayOnly: false, directOnly: false, mobileLink: () => false },
    diannowMode: { isPad: false },
    diannowInputHealth: { ready: () => false, recent: () => false, probe() {} },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, new Set());
      listeners.get(type).add(fn);
    },
    removeEventListener(type, fn) {
      listeners.get(type)?.delete(fn);
    },
  };
  const sandbox = {
    window: windowObj,
    document: { hidden: false, addEventListener() {}, removeEventListener() {}, createElement() { return {}; } },
    navigator: { onLine: true },
    performance: { now: () => 0 },
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
    requestAnimationFrame: () => 0,
    cancelAnimationFrame() {},
    Date,
    Math,
    Number,
    String,
    Boolean,
    Array,
    Object,
    Set,
    Map,
    WeakMap,
    Promise,
    Error,
  };
  sandbox.globalThis = sandbox;
  vm.runInNewContext(read('wifi/recovery.js'), sandbox, { filename: 'wifi/recovery.js' });
  return windowObj.diannowRecovery;
}

// 1. Static version & wiring checks (v95, rolling-slot 94, extended desktop preserved)
{
  const signal = read('wifi/signal.js');
  assert.match(signal, /const\s+rotatedHostBuild\s*=\s*65\s*;/);
  assert.match(signal, /const\s+previousHostBuild\s*=\s*94\s*;/);
  assert.match(signal, /const\s+currentHostBuild\s*=\s*95\s*;/);
  assert.match(signal, /const\s+viewerBuild\s*=\s*108\s*;/);

  const hostPy = read('scripts/paired-wifi/host.py');
  assert.match(hostPy, /MEDIA_BUILD\s*=\s*95\b/);
  assert.match(hostPy, /--rolling-slot[\s\S]*?\b94,MEDIA_BUILD\b/);

  const buildPy = read('scripts/paired-wifi/build.py');
  assert.match(buildPy, /VIEWER_BUILD=108/);
  assert.match(buildPy, /\?v=108/);
  assert.match(buildPy, /\{"build":108\}/);
  assert.ok(buildPy.includes('createWindowStallGuard'), 'build.py must wire createWindowStallGuard');
  assert.ok(buildPy.includes('recoverWindowVideo'), 'build.py must wire recoverWindowVideo');
  assert.ok(buildPy.includes('recoverVideo(windowStatsSample)'), 'stats loop must pass windowStatsSample to recoverVideo');
  assert.ok(buildPy.includes('diannowStartExtendedDesktop'), 'v91 extended desktop flow must remain intact');
}

const recovery = loadRecovery();
assert.equal(typeof recovery.createWindowStallGuard, 'function', 'recovery.js must export createWindowStallGuard');

function baseSample(now, overrides = {}) {
  return {
    now,
    paused: false,
    playbackBlocked: false,
    hasTrack: true,
    canWinRefresh: true,
    relayed: false,
    receivedDelta: 0,
    decodedDelta: 0,
    presentedDelta: 0,
    keyFramesDelta: 0,
    pliDelta: 0,
    freezeDelta: 0,
    droppedDelta: 0,
    presentationKnown: true,
    frameObserverActive: true,
    inboundMissing: false,
    ...overrides,
  };
}

// No input is required to recover a missing stream. A negotiated
// one-second heartbeat makes a zero-packet stall distinguishable from idle.
for(const proof of [{inboundMissing:true},{expectHeartbeat:true},{expectHeartbeat:true,receivedDelta:null,decodedDelta:null,presentedDelta:null}]){
  const guard=recovery.createWindowStallGuard();
  guard.enter(1000);guard.notePresented(1100);
  const actions=[];
  for(let i=1;i<=32;i++){
    const result=guard.evaluate(baseSample(1100+i*1000,proof));
    if(result.action!=='none')actions.push([i,result.action]);
  }
  assert.deepEqual(actions,[[3,'win-refresh'],[8,'win-refresh'],[13,'keyframe'],[25,'win-refresh']]);
  guard.notePresented(34000);
  for(let i=1;i<=32;i++){
    const result=guard.evaluate(baseSample(34000+i*1000,{expectHeartbeat:true,receivedDelta:1,decodedDelta:1,presentedDelta:1}));
    assert.equal(result.action,'none');
  }
}
{
  const guard=recovery.createWindowStallGuard();guard.enter(1000);guard.notePresented(1100);
  const results=[];
  for(let i=1;i<=20;i++){
    const now=1100+i*200;guard.noteInteraction(now);
    if(i%5===0)results.push(guard.evaluate(baseSample(now)).action);
  }
  assert.equal(results[1],'win-refresh','continuous touch must not restart the stall timer');
}
{
  const html=read('wifi/index.html'),code=html.slice(html.indexOf('function resumeVideoPlayback('),html.indexOf('function applyVideoVisibility('));
  const tasks=new Map(),sandbox={document:{hidden:false},window:{desktopBoot:{stage(){}}},overlay:{},connected:true,
    videoPlaybackBlocked:false,pc:{},video:{srcObject:{},paused:true,readyState:0},
    setTimeout(fn){tasks.set(fn,fn);return fn;},clearTimeout(fn){tasks.delete(fn);}};
  vm.runInNewContext(code,sandbox);
  let plays=0;
  sandbox.video.play=()=>++plays===1?Promise.reject({name:'AbortError'}):Promise.resolve();
  sandbox.resumeVideoPlayback();await Promise.resolve();await Promise.resolve();await Promise.resolve();
  assert.equal(sandbox.videoPlaybackBlocked,false);assert.equal(tasks.size,1);
  [...tasks.values()][0]();await Promise.resolve();
  assert.equal(plays,2);
  sandbox.video.play=()=>{throw {name:'NotAllowedError'}};
  sandbox.resumeVideoPlayback();assert.equal(sandbox.videoPlaybackBlocked,true);
  sandbox.videoPlaybackBlocked=false;
  let late;
  sandbox.video.play=()=>new Promise((_,reject)=>{late=reject});
  sandbox.resumeVideoPlayback();
  sandbox.video.srcObject={};late({name:'NotAllowedError'});
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(sandbox.videoPlaybackBlocked,false);
}

// 2. Normal static window (direct & relay, new & old host) must NEVER trigger recovery or rebind
{
  for (const [relayed, canWinRefresh] of [[false, true], [true, true], [false, false], [true, false]]) {
    const guard = recovery.createWindowStallGuard();
    guard.enter(1000, { width: 2560, height: 1440 });
    guard.notePresented(1200, 2560, 1440);
    for (let t = 2200; t <= 62200; t += 1000) {
      const res = guard.evaluate(baseSample(t, { relayed, canWinRefresh }));
      assert.equal(res.action, 'none', `static window (relayed=${relayed}, refresh=${canWinRefresh}) at t=${t} must stay idle`);
      assert.equal(res.reason, 'static-idle');
    }
    assert.equal(guard.state().recoveryAttempts, 0);
    assert.equal(guard.state().rebound, false);
  }
}

// 3. Post-switch transition stall ("旧内容在左上角6秒") recovers with bounded low-overhead ladder
{
  const guard = recovery.createWindowStallGuard();
  guard.enter(1000, { width: 1280, height: 720 });
  // First 1s tick: only 1 zero-received tick, < 2.5s -> wait
  assert.equal(guard.evaluate(baseSample(2000)).action, 'none');
  // Second 1s tick at 3000ms: still < 2.5s elapsed -> wait
  assert.equal(guard.evaluate(baseSample(3000)).action, 'none');
  // Third tick at 3600ms: >= 2.5s with 0 presented frames and >= 2 zero-received ticks -> win-refresh
  const first = guard.evaluate(baseSample(3600));
  assert.equal(first.action, 'win-refresh');
  assert.equal(first.reason, 'transition-stall');
  assert.equal(first.attempts, 1);

  // Within 4.5s cooldown -> must NOT send duplicate keyframe
  assert.equal(guard.evaluate(baseSample(5600)).reason, 'cooldown');
  assert.equal(guard.evaluate(baseSample(7600)).reason, 'cooldown');

  // After cooldown -> attempt 2 uses win-refresh-reveal
  const second = guard.evaluate(baseSample(8200));
  assert.equal(second.action, 'win-refresh-reveal');
  assert.equal(second.attempts, 2);

  // After next cooldown -> attempt 3 falls back to keyframe
  const third = guard.evaluate(baseSample(12800));
  assert.equal(third.action, 'keyframe');
  assert.equal(third.attempts, 3);

  // Bounded: attempt 4 must NOT fire, and must NOT rebind when no frames are decoding
  const fourth = guard.evaluate(baseSample(18000));
  assert.equal(fourth.action, 'none');
  assert.equal(fourth.reason, 'attempts-exhausted');
  assert.equal(guard.state().rebound, false);
}

// 4. Sustained user interaction during 17s freeze with repeated framesReceived=0 recovers quickly & resets on frame
{
  const guard = recovery.createWindowStallGuard();
  guard.enter(1000, { width: 3840, height: 2160 });
  guard.notePresented(1100, 3840, 2160);

  // Quiet for 3s -> no action
  assert.equal(guard.evaluate(baseSample(2100)).action, 'none');
  assert.equal(guard.evaluate(baseSample(3100)).action, 'none');

  // User starts interacting continuously while framesReceived stays 0
  guard.noteInteraction(4000);
  guard.noteInteraction(4300);
  // 1s later (1.0s since last interaction) -> still below 1.4s threshold
  assert.equal(guard.evaluate(baseSample(5300)).action, 'none');
  // At 5800ms (1.5s since last sustained interaction, zeroReceivedStreak >= 2) -> immediate win-refresh
  const hit = guard.evaluate(baseSample(5800));
  assert.equal(hit.action, 'win-refresh');
  assert.equal(hit.reason, 'interaction-stall');
  assert.equal(hit.attempts, 1);

  // Keyframe arrives before next cooldown -> extends cooldown to prevent duplicate keyframe
  assert.equal(guard.evaluate(baseSample(9000, { receivedDelta: 1, decodedDelta: 1, keyFramesDelta: 1 })).action, 'none');
  assert.equal(guard.evaluate(baseSample(11000)).action, 'none');

  // New frame finally presents -> episode resets cleanly
  guard.notePresented(11200, 3840, 2160);
  assert.equal(guard.state().recoveryAttempts, 0);
  assert.equal(guard.state().unansweredInteractions, 0);
  assert.equal(guard.state().zeroReceivedStreak, 0);
}

// 5. Old host without winRefresh falls back to keyframe ('video-recover'), still bounded
{
  const guard = recovery.createWindowStallGuard();
  guard.enter(1000, { width: 2560, height: 1440 });
  guard.notePresented(1100, 2560, 1440);
  guard.noteInteraction(2000);
  guard.evaluate(baseSample(3000, { canWinRefresh: false }));
  const res = guard.evaluate(baseSample(4200, { canWinRefresh: false }));
  assert.equal(res.action, 'keyframe');
  assert.equal(res.reason, 'interaction-stall');
  assert.equal(res.attempts, 1);
}

// 6. Paused video resumes via 'play' first; decoder-active presentation stall rebinds at most once
{
  const guard = recovery.createWindowStallGuard();
  guard.enter(1000, { width: 2560, height: 1440 });
  guard.notePresented(1100, 2560, 1440);
  const playRes = guard.evaluate(baseSample(2500, { paused: true }));
  assert.equal(playRes.action, 'play');
  assert.equal(playRes.reason, 'video-paused');
  // Cooldown avoids play spam
  assert.equal(guard.evaluate(baseSample(3000, { paused: true })).action, 'none');

  // Unpaused, decoder actively decoding frames but 0 presented for >= 4.5s
  const guard2 = recovery.createWindowStallGuard();
  guard2.enter(1000, { width: 2560, height: 1440 });
  guard2.notePresented(1100, 2560, 1440);
  for (const t of [2200, 3200, 4200]) {
    assert.equal(guard2.evaluate(baseSample(t, { receivedDelta: 30, decodedDelta: 30 })).action, 'none');
  }
  // 4th consecutive tick at 5700ms (>= 4.5s) -> tries 'play' first
  assert.equal(guard2.evaluate(baseSample(5700, { receivedDelta: 30, decodedDelta: 30 })).action, 'play');
  // 5th tick at 6700ms (still < 6 streak, play cooldown) -> 'none'
  assert.equal(guard2.evaluate(baseSample(6700, { receivedDelta: 30, decodedDelta: 30 })).action, 'none');
  // 6th tick at 7800ms -> single bounded 'rebind'
  const rebind = guard2.evaluate(baseSample(7800, { receivedDelta: 30, decodedDelta: 30 }));
  assert.equal(rebind.action, 'rebind');
  assert.equal(rebind.reason, 'renderer-stuck');
  // 7th tick -> never rebinds a second time
  const after = guard2.evaluate(baseSample(9000, { receivedDelta: 30, decodedDelta: 30 }));
  assert.equal(after.action, 'none');
  assert.equal(after.reason, 'rebind-exhausted');
  assert.equal(guard2.evaluate(baseSample(20000,{receivedDelta:8,decodedDelta:8})).action,'rebind');
}

// 7. Decoder fault (frames received > 0, decoded == 0) triggers bounded recovery even without interaction
{
  const guard = recovery.createWindowStallGuard();
  guard.enter(1000, { width: 3840, height: 2160 });
  guard.notePresented(1100, 3840, 2160);
  const res = guard.evaluate(baseSample(2200, { receivedDelta: 12, decodedDelta: 0 }));
  assert.equal(res.action, 'win-refresh');
  assert.equal(res.reason, 'decoder-fault');
}

// 8. Real build.py wired functions integration test (recoverVideo, recoverWindowVideo, diannowSetWindowView, visibleVideoFramePresented)
{
  const buildPy = read('scripts/paired-wifi/build.py');
  const setWindowViewMatch = buildPy.match(/window\.diannowSetWindowView=\(active,shared=false\)=>\{[\s\S]*?\n\};/);
  const visibleFrameMatch = buildPy.match(/function visibleVideoFramePresented\(metadata,now\)\{[\s\S]*?\n\}/);
  const recoverBlockMatch = buildPy.match(/function windowRefreshTarget\(\)\{[\s\S]*?function recoverVideo\(sample\)\{[\s\S]*?\n\}/);
  assert.ok(setWindowViewMatch, 'build.py must define window.diannowSetWindowView');
  assert.ok(visibleFrameMatch, 'build.py must define visibleVideoFramePresented');
  assert.ok(recoverBlockMatch, 'build.py must define windowRefreshTarget..recoverVideo');

  let nowMs = 10000;
  class FakeDate extends Date {
    static now() { return nowMs; }
  }
  const channelSent = [];
  const fakeChannel = {
    readyState: 'open',
    bufferedAmount: 0,
    send(raw) { channelSent.push(JSON.parse(raw)); },
  };
  const refreshBtn = { textContent: '刷新窗口画面', hidden: false };
  const docListeners = new Map();
  const sentEvents = [];
  const bootStages = [];
  let playCalls = 0, observeCalls = 0, connectCalls = 0, clearStillCalls = 0, resetObserverCalls = 0, syncVideoCalls = 0;

  const track = { kind: 'video', id: 'v1' };
  const video = {
    videoWidth: 2560,
    videoHeight: 1440,
    paused: true,
    srcObject: { getVideoTracks: () => [track] },
  };

  const ctx = {
    Date: FakeDate,
    Number,
    Math,
    Boolean,
    JSON,
    MediaStream: class { constructor(tracks) { this.tracks = tracks; } getVideoTracks() { return this.tracks; } },
    window: {
      diannowWindowActive: false,
      diannowWindowVideoActive: false,
      diannowCameraActive: false,
      diannowWindowTypingTarget: () => 'tok-window-1',
      diannowAppChannel: () => fakeChannel,
      diannowRecovery: {
        createWindowStallGuard: recovery.createWindowStallGuard,
        resetReceiverDelay() {},
        discard() {},
        clearStill() { clearStillCalls++; },
        holdStill() {},
      },
      desktopBoot: { stage(s) { bootStages.push(s); } },
    },
    document: {
      hidden: false,
      getElementById(id) {
        if (id === 'windowPicker') return { querySelectorAll: () => [refreshBtn] };
        return null;
      },
      addEventListener(type, fn) {
        if (!docListeners.has(type)) docListeners.set(type, new Set());
        docListeners.get(type).add(fn);
      },
    },
    pc: {},
    video,
    overlay: { textContent: '正在恢复画面…' },
    remoteStream: video.srcObject,
    connected: true,
    primed: true,
    intentional: false,
    observedRoute: false,
    lastVideoStateSent: false, // window mode sets desktop videoState=false!
    videoPlaybackBlocked: false,
    presentationKnown: true,
    frameObserverActive: true,
    lastPresentedFrame: 0,
    lastWindowPresentedFrame: 0,
    windowVideoStartedAt: 0,
    windowRefreshSeq: 0,
    lastDecodedFrame: 0,
    videoRebound: false,
    decoderRecoveryAttempts: 0,
    lastVideoRecovery: 0,
    videoWatchStarted: 1000,
    previousPresentation: null,
    previousStats: null,
    presentationSamples: [],
    presentedWidth: 0,
    presentedHeight: 0,
    windowStallGuard: recovery.createWindowStallGuard(),
    wantsWindowVideo() { return !ctx.document.hidden && ctx.window.diannowWindowVideoActive === true && !ctx.window.diannowCameraActive; },
    wantsDesktopVideo() { return !ctx.document.hidden && !ctx.window.diannowWindowActive && !ctx.window.diannowCameraActive; },
    desktopFrameAge(now) { return now - (ctx.lastPresentedFrame || ctx.videoWatchStarted || now); },
    resetPresentationSamples() { ctx.presentationSamples.length = 0; ctx.presentedWidth = 0; ctx.presentedHeight = 0; },
    resetFrameObserver() { resetObserverCalls++; },
    observeVideoFrames() { observeCalls++; },
    resumeVideoPlayback() { playCalls++; video.paused = false; },
    recordFirstDesktopFrame() {},
    syncVideoState() { syncVideoCalls++; },
    resumeDesktopView() {},
    send(ev) { sentEvents.push(ev); return true; },
    connect() { connectCalls++; },
  };

  vm.runInNewContext(
    `${setWindowViewMatch[0]}\n${visibleFrameMatch[0]}\n${recoverBlockMatch[0]}`,
    ctx,
    { filename: 'build.py:window-stall' },
  );

  // Entering shared window video mode resumes paused video & starts observer
  ctx.window.diannowSetWindowView(true, true);
  assert.equal(observeCalls, 1, 'entering window video must ensure frame observer is active');
  assert.equal(playCalls, 1, 'entering window video while paused must call resumeVideoPlayback');
  assert.equal(video.paused, false);
  assert.equal(syncVideoCalls, 1);

  // Frame presents -> clears still & overlay
  nowMs = 10200;
  ctx.visibleVideoFramePresented({ width: 2560, height: 1440 }, 200);
  assert.equal(ctx.overlay.textContent, '', 'presenting window frame must clear overlay');
  assert.ok(clearStillCalls >= 1);

  // Static window for 10s with lastVideoStateSent=false -> zero messages, zero reconnects, zero settings downgrades
  for (let i = 0; i < 10; i++) {
    nowMs += 1000;
    ctx.recoverVideo({ inboundMissing: false, receivedDelta: 0, decodedDelta: 0, presentedDelta: 0, keyFramesDelta: 0, pliDelta: 0, freezeDelta: 0, droppedDelta: 0 });
  }
  assert.equal(channelSent.length, 0);
  assert.equal(sentEvents.length, 0);
  assert.equal(connectCalls, 0);

  // User clicks inside #windowSurface (capture listener) while framesReceived stays 0
  const pointerDowns = Array.from(docListeners.get('pointerdown') || []);
  assert.ok(pointerDowns.length >= 1, 'document must register capture pointerdown listener for window interaction');
  const fakeEvent = { target: { closest: sel => (sel === '#windowSurface' ? {} : null) } };
  nowMs += 100;
  for (const fn of pointerDowns) fn(fakeEvent);
  nowMs += 300;
  for (const fn of pointerDowns) fn(fakeEvent);

  // 2s later with framesReceived=0 -> sends winRefresh (NOT full reconnect, NOT settings downgrade)
  nowMs += 2000;
  ctx.recoverVideo({ inboundMissing: false, receivedDelta: 0, decodedDelta: 0, presentedDelta: 0, keyFramesDelta: 0, pliDelta: 0, freezeDelta: 0, droppedDelta: 0 });
  assert.equal(channelSent.length, 1);
  assert.equal(channelSent[0].type, 'winRefresh');
  assert.equal(channelSent[0].window, 'tok-window-1');
  assert.equal(channelSent[0].reveal, undefined);
  assert.equal(connectCalls, 0);
  assert.equal(sentEvents.some(e => e.type === 'settings'), false, 'must never downgrade quality/fps');

  // Old host (refresh button hidden) falls back to video-recover after cooldown
  refreshBtn.hidden = true;
  nowMs += 4600;
  ctx.recoverVideo({ inboundMissing: false, receivedDelta: 0, decodedDelta: 0, presentedDelta: 0, keyFramesDelta: 0, pliDelta: 0, freezeDelta: 0, droppedDelta: 0 });
  assert.equal(sentEvents.at(-1)?.type, 'video-recover', 'old host without winRefresh must fall back to video-recover');
  assert.equal(connectCalls, 0);
  assert.equal(bootStages.includes('win-refresh'), true);
  assert.equal(bootStages.includes('window-video-recover'), true);
}

console.log('verify-window-stall: all checks passed');
