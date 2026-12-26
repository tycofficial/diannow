import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../wifi/window-scene.js', import.meta.url), 'utf8');

class EventBus {
  constructor() {
    this._listeners = new Map();
  }
  addEventListener(type, fn, options) {
    const capture = typeof options === 'boolean' ? options : Boolean(options?.capture);
    const once = typeof options === 'object' && Boolean(options?.once);
    if (!this._listeners.has(type)) this._listeners.set(type, []);
    this._listeners.get(type).push({ fn, capture, once });
  }
  removeEventListener(type, fn, options) {
    const capture = typeof options === 'boolean' ? options : Boolean(options?.capture);
    const list = this._listeners.get(type);
    if (!list) return;
    const idx = list.findIndex(item => item.fn === fn && item.capture === capture);
    if (idx !== -1) list.splice(idx, 1);
  }
  dispatchEvent(event) {
    const list = this._listeners.get(event.type);
    if (!list?.length) return true;
    for (const capture of [true, false]) {
      for (const entry of list.slice()) {
        if (entry.capture !== capture) continue;
        if (entry.once) this.removeEventListener(event.type, entry.fn, capture);
        entry.fn.call(this, event);
      }
    }
    return true;
  }
}

class MockChannel extends EventBus {
  constructor(label = 'input') {
    super();
    this.label = label;
    this.readyState = 'open';
    this.bufferedAmount = 0;
    this.sent = [];
  }
  send(raw) {
    if (this.readyState !== 'open') throw new Error('channel not open');
    this.sent.push(JSON.parse(raw));
  }
  receive(payload) {
    this.dispatchEvent({ type: 'message', data: typeof payload === 'string' ? payload : JSON.stringify(payload) });
  }
  close() {
    if (this.readyState === 'closed') return;
    this.readyState = 'closed';
    this.dispatchEvent({ type: 'close' });
  }
}

class MockElement extends EventBus {
  constructor(tag, registerId) {
    super();
    this.tagName = tag.toUpperCase();
    this._registerId = registerId;
    this._id = '';
    this.className = '';
    this.textContent = '';
    this.hidden = false;
    this.disabled = false;
    this.type = '';
    this.value = '';
    this.tabIndex = 0;
    this.draggable = false;
    this.alt = '';
    this.src = '';
    this.inert = false;
    this.open = false;
    this.width = 0;
    this.height = 0;
    this.videoWidth = 1280;
    this.videoHeight = 720;
    this.readyState = 4;
    this.dataset = {};
    this.attributes = new Map();
    this.children = [];
    this.options = [];
    this.focused = false;
    this._classes = new Set();
    this.classList = {
      toggle: (name, force) => {
        const on = force === undefined ? !this._classes.has(name) : Boolean(force);
        if (on) this._classes.add(name);
        else this._classes.delete(name);
        return on;
      },
      add: (...names) => names.forEach(n => this._classes.add(n)),
      remove: (...names) => names.forEach(n => this._classes.delete(n)),
      contains: name => this._classes.has(name),
    };
    this.style = {
      setProperty: (k, v) => { this.style[k] = v; },
      removeProperty: k => { delete this.style[k]; },
    };
  }
  get id() { return this._id; }
  set id(value) {
    this._id = value;
    if (value && this._registerId) this._registerId(value, this);
  }
  append(...nodes) {
    for (const node of nodes) {
      this.children.push(node);
      if (this.tagName === 'SELECT') {
        this.options.push(node);
        if (this.options.length === 1 && !this.value) this.value = node.value;
      }
    }
  }
  before() {}
  after() {}
  replaceChildren(...nodes) {
    this.children = [...nodes];
    if (this.tagName === 'SELECT') this.options = [...nodes];
  }
  remove() {}
  setAttribute(k, v) { this.attributes.set(k, String(v)); }
  getAttribute(k) { return this.attributes.get(k) ?? null; }
  removeAttribute(k) { this.attributes.delete(k); }
  getBoundingClientRect() { return { left: 0, top: 0, right: 1280, bottom: 720, width: 1280, height: 720 }; }
  closest() { return null; }
  contains() { return false; }
  focus() { this.focused = true; }
  show() { this.open = true; }
  close() { this.open = false; }
  querySelector(selector) {
    if (selector === 'svg') {
      const svg = new MockElement('svg', this._registerId);
      svg.cloneNode = () => new MockElement('svg', this._registerId);
      return svg;
    }
    return null;
  }
  getContext() {
    return { clearRect() {}, drawImage() {}, fillRect() {}, fillStyle: '' };
  }
}

function createStorage(initial = {}) {
  const map = new Map(Object.entries(initial));
  return {
    getItem: key => (map.has(key) ? map.get(key) : null),
    setItem: (key, value) => { map.set(key, String(value)); },
    removeItem: key => { map.delete(key); },
    clear: () => { map.clear(); },
    _map: map,
  };
}

function createHarness({ storage = createStorage(), onIndexPageHide } = {}) {
  let nowMs = 1000;
  let timerSeq = 0;
  let rafSeq = 0;
  const timeouts = new Map();
  const intervals = new Map();
  const elements = new Map();
  const registerId = (id, el) => elements.set(id, el);

  const makeEl = tag => new MockElement(tag, registerId);
  for (const [id, tag] of [
    ['glassScreen', 'main'],
    ['screen', 'video'],
    ['quickApps', 'button'],
    ['remoteCursor', 'div'],
    ['status', 'div'],
    ['desktopInput', 'div'],
    ['pointerMode', 'button'],
  ]) {
    const el = makeEl(tag);
    el.id = id;
  }

  let frameCb = null;
  let frameCbId = 0;
  const video = elements.get('screen');
  video.requestVideoFrameCallback = cb => { frameCb = cb; return ++frameCbId; };
  video.cancelVideoFrameCallback = () => { frameCb = null; };

  const win = new EventBus();
  const doc = new EventBus();
  doc.hidden = false;
  doc.activeElement = null;
  doc.body = makeEl('body');
  doc.getElementById = id => elements.get(id) ?? null;
  doc.createElement = tag => makeEl(tag);

  let activeChannel = new MockChannel('input');
  let reqSeq = 0;
  const pending = new Map();
  const observed = new WeakSet();
  const dialogs = [];

  function request(type, data = {}) {
    const ch = win.diannowAppChannel?.();
    if (ch?.readyState !== 'open') return Promise.reject(new Error('电脑连接后即可读取应用'));
    if (!observed.has(ch)) {
      observed.add(ch);
      ch.addEventListener('message', e => {
        if (typeof e.data !== 'string' || !e.data.includes('appsReply')) return;
        let reply;
        try { reply = JSON.parse(e.data); } catch { return; }
        const p = pending.get(reply.id);
        if (reply.type !== 'appsReply' || !p || p.channel !== ch) return;
        reply.error ? p.done(new Error(reply.error)) : p.done(null, reply);
      });
      ch.addEventListener('close', () => {
        for (const p of Array.from(pending.values())) {
          if (p.channel === ch) p.done(new Error('电脑连接已断开'));
        }
      }, { once: true });
    }
    const id = 'apps-' + (++reqSeq);
    return new Promise((resolve, reject) => {
      function done(err, value) {
        pending.delete(id);
        err ? reject(err) : resolve(value);
      }
      pending.set(id, { channel: ch, done });
      try {
        ch.send(JSON.stringify({ type, id, ...data }));
      } catch {
        done(new Error('电脑未连接'));
      }
    });
  }

  // Register index.html's bubble-phase pagehide listener BEFORE window-scene.js loads.
  win.addEventListener('pagehide', event => {
    if (onIndexPageHide) {
      onIndexPageHide(event, activeChannel);
    } else if (activeChannel?.readyState === 'open') {
      activeChannel.send(JSON.stringify({ type: 'disconnect' }));
      activeChannel.close();
    }
  });

  win.devicePixelRatio = 1;
  win.diannowMode = { clientKind: 'desktop' };
  win.diannowWindowActive = false;
  win.diannowWindowVideoActive = false;
  win.diannowCameraActive = false;
  win.diannowAppChannel = () => (activeChannel?.readyState === 'open' ? activeChannel : null);
  win.diannowSharedWindow = () => true;
  win.diannowDesktopFrameReady = () => true;
  win.diannowWindowPadAnchor = () => ({ seq: 7, totalX: 12, totalY: 34 });
  win.diannowInputHealth = { ready: ch => ch?.readyState === 'open' };
  win.diannowSetWindowView = (active, shared = false) => {
    win.diannowWindowActive = active;
    win.diannowWindowVideoActive = active && shared;
  };
  win.diannowUpdateWindowPointerMode = () => {};
  win.visualViewport = new EventBus();
  win.diannowWindowTools = {
    request,
    modal: () => {
      const dialog = makeEl('dialog');
      dialogs.push(dialog);
      return dialog;
    },
    openDialog: dialog => {
      dialog.show();
      return true;
    },
    closePanel: () => {
      for (const dialog of dialogs) dialog.close();
    },
    decorate: () => {},
  };

  const sandbox = {
    window: win,
    document: doc,
    sessionStorage: storage,
    screen: { orientation: new EventBus() },
    performance: { now: () => nowMs },
    ResizeObserver: class { observe() {} disconnect() {} },
    setTimeout: (fn, ms = 0) => {
      const id = ++timerSeq;
      timeouts.set(id, { fn, due: nowMs + ms });
      return id;
    },
    clearTimeout: id => { timeouts.delete(id); },
    setInterval: (fn, ms = 0) => {
      const id = ++timerSeq;
      intervals.set(id, { fn, ms });
      return id;
    },
    clearInterval: id => { intervals.delete(id); },
    requestAnimationFrame: () => ++rafSeq,
    cancelAnimationFrame: () => {},
    Promise, Map, Set, WeakSet, Error, Number, Array, Object, JSON, Math, Boolean, String,
  };

  vm.runInNewContext(source, sandbox, { filename: 'wifi/window-scene.js' });

  async function flushMicrotasks(rounds = 8) {
    for (let i = 0; i < rounds; i++) await Promise.resolve();
  }

  function lastSent(ch = activeChannel, type = null) {
    const list = type ? ch.sent.filter(m => m.type === type) : ch.sent;
    return list[list.length - 1] ?? null;
  }

  async function openPickerAndSelect(item, replyPayload) {
    const pickerBtn = elements.get('windowWorkspace');
    const dialog = elements.get('windowPicker');
    const clickPromise = pickerBtn.onclick();
    await flushMicrotasks();
    const listReq = lastSent(activeChannel, 'winList');
    assert.ok(listReq, 'expected winList request');
    activeChannel.receive({ type: 'appsReply', id: listReq.id, items: [item] });
    await clickPromise;
    await flushMicrotasks();
    const findList=el=>el.className==='window-list'?el:Array.from(el.children||[],findList).find(Boolean);
    const listEl = findList(dialog);
    assert.ok(listEl?.children.length === 1, 'expected window list row');
    const selectPromise = listEl.children[0].onclick();
    await flushMicrotasks();
    const selectReq = lastSent(activeChannel, 'winSelect');
    assert.ok(selectReq, 'expected winSelect request');
    if (replyPayload) {
      activeChannel.receive({ type: 'appsReply', id: selectReq.id, ...replyPayload });
      await selectPromise;
      await flushMicrotasks();
    }
    return { selectReq, selectPromise };
  }

  function presentFrame(width = 1280, height = 720) {
    video.videoWidth = width;
    video.videoHeight = height;
    nowMs += 16;
    if (frameCb) {
      const cb = frameCb;
      frameCb = null;
      cb(nowMs, { width, height });
    }
  }

  async function tickInterval() {
    for (const { fn } of intervals.values()) {
      await fn();
    }
    await flushMicrotasks();
  }

  function setChannel(next) {
    activeChannel = next;
  }

  return {
    win, doc, storage, elements,
    get channel() { return activeChannel; },
    setChannel,
    openPickerAndSelect,
    presentFrame,
    advance(ms) {
      const until=nowMs+ms;
      for(;;){
        const next=[...timeouts.entries()].filter(([,t])=>t.due<=until).sort((a,b)=>a[1].due-b[1].due)[0];
        if(!next)break;
        const [id,t]=next;timeouts.delete(id);nowMs=Math.max(t.due,nowMs);t.fn();
      }
      nowMs=until;
    },
    tickInterval,
    flushMicrotasks,
    lastSent,
  };
}

const KEY_A = 'aaaaaaaaaaaaaaaaaaaa';
const KEY_B = 'bbbbbbbbbbbbbbbbbbbb';

// Stale/shared frames must not disarm the first-picture retry.
{
  const h=createHarness();
  await h.openPickerAndSelect({key:KEY_A,name:'A'},
    {window:'new-a',name:'A',video:'shared',size:[480,766],refresh:true,heartbeat:true});
  h.presentFrame(800,600);
  h.advance(500);h.presentFrame(1280,720);
  assert.equal(h.win.diannowWindowActive,false);
  h.advance(400);
  const request=h.lastSent(h.channel,'winRefresh');
  assert.equal(request?.window,'new-a');
  assert.equal(request.reveal,undefined);
  h.presentFrame(480,766);
  assert.equal(h.win.diannowWindowActive,true);
  assert.equal(h.win.diannowWindowHeartbeat(),true);
  h.advance(11000);
  assert.equal(h.channel.sent.filter(m=>m.type==='winRefresh').length,1);
  assert.equal(h.lastSent(h.channel,'winEnd'),null);
}
{
  const h=createHarness();
  await h.openPickerAndSelect({key:KEY_A,name:'A'},
    {window:'same',name:'A',video:'shared',size:[1280,720],refresh:true,heartbeat:true});
  h.presentFrame();assert.equal(h.win.diannowWindowActive,false);
  h.advance(120);h.presentFrame();assert.equal(h.win.diannowWindowActive,true);
}
{
  const h=createHarness(),video=h.elements.get('screen');
  delete video.requestVideoFrameCallback;video.readyState=1;
  await h.openPickerAndSelect({key:KEY_B,name:'B'},
    {window:'late',name:'B',video:'shared',size:[480,766],refresh:true,heartbeat:true});
  h.advance(1050);assert.equal(h.win.diannowWindowActive,false);
  video.readyState=2;video.videoWidth=480;video.videoHeight=766;
  h.advance(190);assert.equal(h.win.diannowWindowActive,true);
  h.advance(11000);assert.equal(h.lastSent(h.channel,'winEnd'),null);
}
{
  const h=createHarness();
  await h.openPickerAndSelect({key:KEY_B,name:'B'},
    {window:'exit',name:'B',video:'shared',size:[480,766],refresh:true,heartbeat:true});
  h.win.dispatchEvent({type:'pagehide',persisted:false});h.advance(12000);
  assert.equal(h.lastSent(h.channel,'winRefresh'),null);
  assert.equal(h.win.diannowWindowHeartbeat(),false);
}

// 1. pagehide synchronously sends winEnd BEFORE channel closes / disconnect, and clears saved window
{
  const storage = createStorage();
  const h = createHarness({ storage });
  await h.openPickerAndSelect(
    { key: KEY_A, name: 'App A' },
    { window: 'tok-a', name: 'App A', video: 'shared', size: [1280, 720] }
  );
  h.presentFrame(1280, 720);
  assert.equal(h.win.diannowWindowActive, true);
  assert.equal(storage.getItem('diannow.selected-window'), KEY_A);

  const ch = h.channel;
  h.win.dispatchEvent({ type: 'pagehide', persisted: false });

  const winEndIdx = ch.sent.findIndex(m => m.type === 'winEnd');
  const disconnectIdx = ch.sent.findIndex(m => m.type === 'disconnect');
  assert.ok(winEndIdx !== -1, 'pagehide must synchronously send winEnd');
  assert.ok(disconnectIdx !== -1, 'index.html pagehide must still send disconnect');
  assert.ok(winEndIdx < disconnectIdx, 'winEnd must be sent before disconnect/channel close');
  assert.equal(ch.sent[winEndIdx].resume, false);
  assert.equal(typeof ch.sent[winEndIdx].id, 'string');
  assert.ok(ch.sent[winEndIdx].id.length >= 1 && ch.sent[winEndIdx].id.length <= 64);
  assert.equal(storage.getItem('diannow.selected-window'), null, 'pagehide must clear saved window');
  assert.equal(h.win.diannowWindowActive, false);

  // Reopening page with same sessionStorage must stay on desktop (not jump back to single window)
  const reopened = createHarness({ storage });
  await reopened.tickInterval();
  assert.equal(reopened.channel.sent.filter(m => m.type === 'winList' || m.type === 'winSelect').length, 0);
  assert.equal(reopened.win.diannowWindowActive, false);
}

// 2. pagehide while selecting (before winSelect reply) sends winEnd and prevents late reply from re-saving window
{
  const storage = createStorage();
  const h = createHarness({ storage });
  const { selectReq, selectPromise } = await h.openPickerAndSelect({ key: KEY_A, name: 'App A' }, null);
  const ch = h.channel;

  h.win.dispatchEvent({ type: 'pagehide', persisted: true });
  const winEndIdx = ch.sent.findIndex(m => m.type === 'winEnd');
  const disconnectIdx = ch.sent.findIndex(m => m.type === 'disconnect');
  assert.ok(winEndIdx !== -1 && winEndIdx < disconnectIdx, 'pagehide during selecting must send winEnd first');
  assert.equal(storage.getItem('diannow.selected-window'), null);

  // Even if the stale winSelect reply somehow settled, it must not restore saved window
  ch.receive({ type: 'appsReply', id: selectReq.id, window: 'tok-late', name: 'App A', video: 'shared', size: [1280, 720] });
  await selectPromise;
  await h.flushMicrotasks();
  assert.equal(storage.getItem('diannow.selected-window'), null);
  assert.equal(h.win.diannowWindowActive, false);
}

// 3. Normal backgrounding (visibilitychange) keeps saved window and restores on foreground;
//    pagehide after backgrounding clears saved window without sending duplicate winEnd
{
  const storage = createStorage();
  const h = createHarness({ storage });
  await h.openPickerAndSelect(
    { key: KEY_A, name: 'App A' },
    { window: 'tok-a', name: 'App A', video: 'shared', size: [1280, 720] }
  );
  h.presentFrame(1280, 720);

  // Switch to background
  h.doc.hidden = true;
  h.doc.dispatchEvent({ type: 'visibilitychange' });
  assert.equal(h.channel.sent.filter(m => m.type === 'winEnd').length, 1);
  assert.equal(h.win.diannowWindowActive, false);
  assert.equal(storage.getItem('diannow.selected-window'), KEY_A, 'normal backgrounding must keep saved window');

  // Return to foreground -> interval queries winList and restores App A
  h.doc.hidden = false;
  const tickPromise = h.tickInterval();
  await h.flushMicrotasks();
  const listReq = h.lastSent(h.channel, 'winList');
  assert.ok(listReq, 'returning from background must query winList');
  h.channel.receive({ type: 'appsReply', id: listReq.id, items: [{ key: KEY_A, name: 'App A' }] });
  await h.flushMicrotasks();
  const selectReq = h.lastSent(h.channel, 'winSelect');
  assert.equal(selectReq?.key, KEY_A, 'returning from background must re-select saved window');
  h.channel.receive({ type: 'appsReply', id: selectReq.id, window: 'tok-a2', name: 'App A', video: 'shared', size: [1280, 720] });
  await tickPromise;
  h.presentFrame(1280, 720);
  assert.equal(h.win.diannowWindowActive, true);

  // Background again, then close page -> clears saved window without duplicate winEnd
  h.doc.hidden = true;
  h.doc.dispatchEvent({ type: 'visibilitychange' });
  const endCountBeforeHide = h.channel.sent.filter(m => m.type === 'winEnd').length;
  h.win.dispatchEvent({ type: 'pagehide', persisted: false });
  assert.equal(h.channel.sent.filter(m => m.type === 'winEnd').length, endCountBeforeHide, 'pagehide after pause must not duplicate winEnd');
  assert.equal(storage.getItem('diannow.selected-window'), null, 'pagehide after background must clear saved window');
}

// 4. Brief reconnect preserves saved window and restores on new channel
{
  const storage = createStorage();
  const h = createHarness({ storage });
  await h.openPickerAndSelect(
    { key: KEY_A, name: 'App A' },
    { window: 'tok-a', name: 'App A', video: 'shared', size: [1280, 720] }
  );
  h.presentFrame(1280, 720);

  h.channel.close();
  assert.equal(h.win.diannowWindowActive, false);
  assert.equal(storage.getItem('diannow.selected-window'), KEY_A, 'brief disconnect must keep saved window');

  const ch2 = new MockChannel('input');
  h.setChannel(ch2);
  const tickPromise = h.tickInterval();
  await h.flushMicrotasks();
  const listReq = h.lastSent(ch2, 'winList');
  assert.ok(listReq, 'reconnect must query winList');
  ch2.receive({ type: 'appsReply', id: listReq.id, items: [{ key: KEY_A, name: 'App A' }] });
  await h.flushMicrotasks();
  const selectReq = h.lastSent(ch2, 'winSelect');
  assert.equal(selectReq?.key, KEY_A, 'reconnect must restore saved window');
  ch2.receive({ type: 'appsReply', id: selectReq.id, window: 'tok-a3', name: 'App A', video: 'shared', size: [1280, 720] });
  await tickPromise;
  h.presentFrame(1280, 720);
  assert.equal(h.win.diannowWindowActive, true);
}

// 5. Manual exit returns to desktop, sends winEnd(resume: true), and clears saved window
{
  const storage = createStorage();
  const h = createHarness({ storage });
  await h.openPickerAndSelect(
    { key: KEY_A, name: 'App A' },
    { window: 'tok-a', name: 'App A', video: 'shared', size: [1280, 720] }
  );
  h.presentFrame(1280, 720);

  h.win.diannowReturnToDesktop();
  const endMsg = h.lastSent(h.channel, 'winEnd');
  assert.ok(endMsg, 'manual exit must send winEnd');
  assert.equal(endMsg.resume, true);
  assert.equal(h.win.diannowWindowActive, false);
  assert.equal(storage.getItem('diannow.selected-window'), null);

  await h.tickInterval();
  assert.equal(h.channel.sent.filter(m => m.type === 'winList').length, 1, 'manual exit must not auto-restore window');
}

// 6. Stale windowDelta(ended: true) must NOT clean up a new window; current app exit returns to desktop
{
  const storage = createStorage();
  const h = createHarness({ storage });
  await h.openPickerAndSelect(
    { key: KEY_A, name: 'App A' },
    { window: 'tok-a', name: 'App A', video: 'shared', size: [1280, 720] }
  );
  h.presentFrame(1280, 720);

  // Switch to App B; while selecting (token === ''), stale ended messages arrive
  const { selectReq, selectPromise } = await h.openPickerAndSelect({ key: KEY_B, name: 'App B' }, null);
  const endBefore = h.channel.sent.filter(m => m.type === 'winEnd').length;
  h.channel.receive({ type: 'windowDelta', window: '', ended: true, reason: 'stale empty' });
  h.channel.receive({ type: 'windowDelta', window: 'tok-a', ended: true, reason: 'stale A' });
  assert.equal(h.channel.sent.filter(m => m.type === 'winEnd').length, endBefore, 'stale ended during selecting must not trigger desktop()');

  // Complete App B selection
  h.channel.receive({ type: 'appsReply', id: selectReq.id, window: 'tok-b', name: 'App B', video: 'shared', size: [1280, 720] });
  await selectPromise;
  await h.flushMicrotasks();
  h.presentFrame(1280, 720);
  assert.equal(h.win.diannowWindowActive, true);
  assert.equal(storage.getItem('diannow.selected-window'), KEY_B);

  // Stale ended message for App A arrives while App B is active -> must be ignored
  h.channel.receive({ type: 'windowDelta', window: 'tok-a', ended: true, reason: 'stale A' });
  assert.equal(h.win.diannowWindowActive, true, 'old window ended must not close new window');
  assert.equal(storage.getItem('diannow.selected-window'), KEY_B);

  // Matching ended message for App B arrives -> returns to desktop and clears saved window
  h.channel.receive({ type: 'windowDelta', window: 'tok-b', ended: true, reason: '应用已退出' });
  assert.equal(h.win.diannowWindowActive, false, 'current app exit must return to desktop');
  assert.equal(storage.getItem('diannow.selected-window'), null, 'current app exit must clear saved window');
  assert.equal(h.elements.get('windowState').textContent, '应用已退出');
}

// 7. pagehide on desktop (no active window) does not send spurious winEnd
{
  const storage = createStorage();
  const h = createHarness({ storage });
  const ch = h.channel;
  h.win.dispatchEvent({ type: 'pagehide', persisted: false });
  assert.equal(ch.sent.filter(m => m.type === 'winEnd').length, 0, 'desktop pagehide must not send spurious winEnd');
}

// 8. View progress is independent of connectivity. Only a post-ack frame
// from the target desktop can release the cover over the old window.
{
  const h=createHarness();
  const {selectReq,selectPromise}=await h.openPickerAndSelect({key:KEY_A,name:'A'});
  const scene=h.elements.get('viewTransition');
  assert.equal(scene.dataset.mode,'window');
  assert.equal(scene.hidden,false);
  assert.equal(h.win.diannowSwitchGrace(h.channel),true);
  assert.equal(h.win.diannowSwitchGrace({readyState:'open'}),false);
  h.channel.receive({type:'appsReply',id:selectReq.id,window:'a',name:'A',video:'shared',size:[440,820],heartbeat:true});
  await selectPromise;
  h.presentFrame(1280,720);
  assert.equal(scene.hidden,false);
  h.presentFrame(440,820);
  assert.equal(scene.hidden,true);
  h.win.diannowReturnToDesktop();
  assert.equal(scene.dataset.mode,'desktop');
  assert.equal(scene.hidden,false);
  const end=h.lastSent(h.channel,'winEnd');
  h.presentFrame(1280,720);
  assert.equal(scene.hidden,false,'do not uncover in-flight video before the reply');
  h.channel.receive({type:'appsReply',id:end.id,ok:true,desktopSize:[1280,720]});
  await h.flushMicrotasks();
  h.presentFrame(440,820);
  assert.equal(scene.hidden,false);
  h.presentFrame(1280,720);
  assert.equal(scene.hidden,true);
  h.advance(4000);
  assert.equal(h.channel.sent.filter(m=>m.type==='winEnd').length,1);
}

// 9. A late return receipt cannot dismiss a newer application handoff.
{
  const h=createHarness();
  await h.openPickerAndSelect({key:KEY_A,name:'A'},{window:'a',name:'A',video:'shared',size:[440,820]});
  h.presentFrame(440,820);
  h.win.diannowReturnToDesktop();
  const end=h.lastSent(h.channel,'winEnd');
  const {selectReq,selectPromise}=await h.openPickerAndSelect({key:KEY_B,name:'B'});
  h.channel.receive({type:'appsReply',id:end.id,ok:true,desktopSize:[1280,720]});
  await h.flushMicrotasks();
  h.advance(8100);
  assert.equal(h.win.diannowSwitchGrace(h.channel),false,'a dead connection must still recover');
  assert.equal(h.win.diannowViewChanging(),true);
  assert.equal(h.channel.sent.filter(m=>m.type==='winEnd').length,1);
  h.channel.receive({type:'appsReply',id:selectReq.id,window:'b',name:'B',video:'shared',size:[800,600]});
  await selectPromise;
  h.presentFrame(800,600);
  assert.equal(h.win.diannowWindowActive,true);
  assert.equal(h.win.diannowViewChanging(),false);
}

// 10. Returning to a desktop of the same resolution still waits for fresh
// video. A real close clears pending observers, even without a media callback.
{
  const h=createHarness();
  await h.openPickerAndSelect({key:KEY_A,name:'A'},{window:'a',name:'A',video:'shared',size:[1280,720]});
  h.presentFrame();
  h.win.diannowReturnToDesktop();
  const end=h.lastSent(h.channel,'winEnd');
  h.channel.receive({type:'appsReply',id:end.id,ok:true,desktopSize:[1280,720]});
  await h.flushMicrotasks();h.presentFrame();
  assert(h.win.diannowViewChanging());
  h.advance(120);h.presentFrame();
  assert(!h.win.diannowViewChanging());
  await h.openPickerAndSelect({key:KEY_B,name:'B'},{window:'b',name:'B',video:'shared',size:[440,820]});
  h.channel.close();
  assert(!h.win.diannowViewChanging());
  h.presentFrame(440,820);
  assert.equal(h.win.diannowWindowActive,false);
}

{
  const h=createHarness();
  await h.openPickerAndSelect({key:KEY_A,name:'A'},
    {window:'layout',name:'A',video:'shared',size:[440,820],refresh:true,heartbeat:true});
  h.presentFrame(1280,720);h.advance(200);h.presentFrame(1280,720);
  assert(h.win.diannowViewChanging());
  h.advance(700);
  const refresh=h.lastSent(h.channel,'winRefresh');
  assert.equal(h.channel.sent.filter(m=>m.type==='winConsumed'&&m.seq===0&&m.window==='layout').length,2);
  h.channel.receive({type:'appsReply',id:refresh.id,ok:true,size:[1280,720]});
  await h.flushMicrotasks();
  assert.equal(h.win.diannowWindowActive,true,'validated frames should not wait for another interaction');
  assert.equal(h.win.diannowViewChanging(),false);
}

console.log('verify-window-exit: exit, handoff and cancellation passed');
