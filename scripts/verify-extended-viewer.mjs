import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

function read(relPath) {
  return fs.readFileSync(path.join(root, relPath), 'utf8');
}

// 1. Static checks across signal.js, build.py, glass.css
{
  const signal = read('wifi/signal.js');
  assert.match(signal, /const\s+rotatedHostBuild\s*=\s*65\s*;/, 'signal.js must keep rotatedHostBuild=65');
  assert.match(signal, /const\s+previousHostBuild\s*=\s*94\s*;/, 'signal.js must set previousHostBuild=94');
  assert.match(signal, /const\s+currentHostBuild\s*=\s*95\s*;/, 'signal.js must set currentHostBuild=95');
  assert.match(signal, /const\s+viewerBuild\s*=\s*109\s*;/, 'signal.js must set viewerBuild=109');
  assert.match(signal, /rotatedHost\s*\(/, 'signal.js must retain rotatedHost fallback for older hosts');

  const buildPy = read('scripts/paired-wifi/build.py');
  assert.match(buildPy, /VIEWER_BUILD=109/, 'build.py must set VIEWER_BUILD=109');
  assert.match(buildPy, /\?v=109/, 'build.py must set ?v=109 asset version');
  assert.match(buildPy, /\{"build":109\}/, 'build.py must write version.json build 109');
  for (const symbol of [
    'diannowExtendedActive',
    'diannowExtendedBusy',
    'diannowExtendedScreen',
    'diannowExtendedQuality',
    'diannowExtendedPendingQuality',
    'diannowStartExtendedDesktop',
    'diannowSyncExtendedPong',
    'diannowEndExtendedDesktop',
    'diannowCleanupExtendedDesktop',
    'diannowDisplayBusy',
    'diannowBeforeExtendedSwitch',
    'diannowReleaseInput',
    'diannowResumeDesktopAfterExtended',
  ]) {
    assert.ok(buildPy.includes(symbol), `build.py must wire ${symbol}`);
  }

  const glassCss = read('wifi/glass.css');
  for (const cls of ['.ext-card', '.ext-badge', '.ext-item', '.ext-actions', '.ext-status', '.ext-hint']) {
    assert.ok(glassCss.includes(cls), `glass.css must style ${cls}`);
  }
}

// 2. Offline behavioral harness for wifi/glass.js
class FakeClassList {
  constructor(el) {
    this.el = el;
    this.set = new Set();
  }
  _syncFromString(str) {
    this.set = new Set(String(str || '').trim().split(/\s+/).filter(Boolean));
  }
  _toString() {
    return Array.from(this.set).join(' ');
  }
  add(...names) {
    for (const n of names) if (n) this.set.add(n);
  }
  remove(...names) {
    for (const n of names) this.set.delete(n);
  }
  toggle(name, force) {
    if (force === undefined) {
      if (this.set.has(name)) { this.set.delete(name); return false; }
      this.set.add(name); return true;
    }
    if (force) { this.set.add(name); return true; }
    this.set.delete(name); return false;
  }
  contains(name) {
    return this.set.has(name);
  }
}

class FakeElement {
  constructor(tag, namespaceURI = 'http://www.w3.org/1999/xhtml') {
    this.tagName = String(tag).toUpperCase();
    this.namespaceURI = namespaceURI;
    this.children = [];
    this.parentNode = null;
    this.attributes = new Map();
    this.dataset = {};
    this.listeners = new Map();
    this.classList = new FakeClassList(this);
    this.style = {
      props: new Map(),
      setProperty(k, v) { this.props.set(k, String(v)); },
      removeProperty(k) { this.props.delete(k); },
    };
    this.hidden = false;
    this.disabled = false;
    this.open = false;
    this._id = '';
    this._text = '';
    this._value = '';
    this.onclick = null;
    this.onchange = null;
    this.oninput = null;
    this.type = '';
    this.placeholder = '';
    this.autocomplete = '';
    this.title = '';
    this.alt = '';
    this.src = '';
    this.offsetLeft = 0;
    this.offsetTop = 0;
    this.offsetWidth = 80;
    this.offsetHeight = 40;
  }
  get id() { return this._id; }
  set id(v) { this._id = String(v); }
  get className() { return this.classList._toString(); }
  set className(v) { this.classList._syncFromString(v); }
  get firstChild() { return this.children[0] || null; }
  get isConnected() {
    let cur = this;
    while (cur) {
      if (cur._isRoot) return true;
      cur = cur.parentNode;
    }
    return false;
  }
  get textContent() {
    if (this.children.length === 0) return this._text;
    return this._text + this.children.map(c => c.textContent).join('');
  }
  set textContent(v) {
    this.children = [];
    this._text = String(v ?? '');
  }
  get value() {
    if (this.tagName === 'SELECT') {
      if (this._value && this.children.some(o => o.value === this._value)) return this._value;
      const first = this.children.find(o => !o.disabled);
      return this._value || first?.value || '';
    }
    return this._value;
  }
  set value(v) {
    this._value = String(v ?? '');
  }
  setAttribute(k, v) { this.attributes.set(k, String(v)); }
  getAttribute(k) { return this.attributes.has(k) ? this.attributes.get(k) : null; }
  removeAttribute(k) { this.attributes.delete(k); }
  addEventListener(type, fn) {
    if (!this.listeners.has(type)) this.listeners.set(type, new Set());
    this.listeners.get(type).add(fn);
  }
  removeEventListener(type, fn) {
    this.listeners.get(type)?.delete(fn);
  }
  dispatchEvent(event) {
    const e = event || { type: '' };
    const list = Array.from(this.listeners.get(e.type) || []);
    for (const fn of list) fn.call(this, e);
    return true;
  }
  _detach(node) {
    if (!node || typeof node === 'string') return;
    if (node.parentNode) {
      const idx = node.parentNode.children.indexOf(node);
      if (idx >= 0) node.parentNode.children.splice(idx, 1);
    }
    node.parentNode = this;
  }
  append(...nodes) {
    for (const node of nodes) {
      if (typeof node === 'string') { this._text += node; continue; }
      this._detach(node);
      this.children.push(node);
    }
  }
  prepend(...nodes) {
    for (let i = nodes.length - 1; i >= 0; i--) {
      const node = nodes[i];
      if (typeof node === 'string') { this._text = node + this._text; continue; }
      this._detach(node);
      this.children.unshift(node);
    }
  }
  insertBefore(node, ref) {
    this._detach(node);
    const idx = ref ? this.children.indexOf(ref) : -1;
    if (idx < 0) this.children.push(node);
    else this.children.splice(idx, 0, node);
    return node;
  }
  before(...nodes) {
    if (!this.parentNode) return;
    for (const node of nodes) this.parentNode.insertBefore(node, this);
  }
  after(...nodes) {
    if (!this.parentNode) return;
    const parent = this.parentNode;
    let idx = parent.children.indexOf(this) + 1;
    for (const node of nodes) {
      parent._detach(node);
      parent.children.splice(idx++, 0, node);
    }
  }
  replaceChildren(...nodes) {
    for (const c of this.children) c.parentNode = null;
    this.children = [];
    this._text = '';
    this.append(...nodes);
  }
  remove() {
    if (!this.parentNode) return;
    const idx = this.parentNode.children.indexOf(this);
    if (idx >= 0) this.parentNode.children.splice(idx, 1);
    this.parentNode = null;
  }
  matches(selector) {
    if (!selector) return false;
    if (selector.startsWith('#')) return this.id === selector.slice(1);
    if (selector.startsWith('.')) return this.classList.contains(selector.slice(1));
    return this.tagName === selector.toUpperCase();
  }
  closest(selector) {
    let cur = this;
    while (cur) {
      if (cur.matches(selector)) return cur;
      cur = cur.parentNode;
    }
    return null;
  }
  contains(node) {
    let cur = node;
    while (cur) {
      if (cur === this) return true;
      cur = cur.parentNode;
    }
    return false;
  }
  querySelectorAll(selector) {
    const out = [];
    const walk = node => {
      for (const child of node.children) {
        if (child.matches(selector)) out.push(child);
        walk(child);
      }
    };
    walk(this);
    return out;
  }
  querySelector(selector) {
    return this.querySelectorAll(selector)[0] || null;
  }
  show() { this.open = true; }
  close() {
    if (!this.open) return;
    this.open = false;
    this.dispatchEvent({ type: 'close' });
  }
  focus() {}
  click() {
    if (this.disabled) return;
    this.onclick?.({ target: this, preventDefault() {}, stopPropagation() {} });
  }
  getBoundingClientRect() {
    return { left: 0, top: 0, width: 800, height: 600 };
  }
}

class FakeChannel {
  constructor() {
    this.readyState = 'open';
    this.sent = [];
    this.listeners = new Map();
  }
  addEventListener(type, fn, opts) {
    if (!this.listeners.has(type)) this.listeners.set(type, new Set());
    const wrapped = opts?.once
      ? e => { this.listeners.get(type)?.delete(wrapped); fn(e); }
      : fn;
    this.listeners.get(type).add(wrapped);
  }
  send(raw) {
    if (this.readyState !== 'open') throw new Error('channel closed');
    this.sent.push(JSON.parse(raw));
  }
  emitMessage(obj) {
    const data = JSON.stringify(obj);
    for (const fn of Array.from(this.listeners.get('message') || [])) fn({ data });
  }
  close() {
    if (this.readyState === 'closed') return;
    this.readyState = 'closed';
    for (const fn of Array.from(this.listeners.get('close') || [])) fn({});
  }
}

function makeStorage() {
  const map = new Map();
  return {
    getItem: k => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(k, String(v)),
    removeItem: k => map.delete(k),
  };
}

function createHarness() {
  const body = new FakeElement('body');
  body._isRoot = true;

  const makeEl = (tag, id, text) => {
    const el = new FakeElement(tag);
    if (id) el.id = id;
    if (text) el.textContent = text;
    return el;
  };

  const main = makeEl('main');
  const screen = makeEl('video', 'screen');
  const remoteCursor = makeEl('div', 'remoteCursor');
  const svg = new FakeElement('svg', 'http://www.w3.org/2000/svg');
  const svgPath = new FakeElement('path', 'http://www.w3.org/2000/svg');
  svg.append(svgPath);
  remoteCursor.append(svg);
  main.append(screen, remoteCursor);

  const leftRail = makeEl('aside', 'leftRail');
  const header = makeEl('header');
  const h1 = makeEl('h1', '', '远程电脑');
  const status = makeEl('div', 'status', '已连接 · 操作可用');
  const nav = makeEl('nav');
  const audio = makeEl('button', 'audio', '声音关闭');
  const fullscreen = makeEl('button', 'fullscreen', '网页全屏');
  const connect = makeEl('button', 'connect', '重新连接');
  const settingsBtn = makeEl('button', 'settings', '设置');
  const compact = makeEl('button', 'compact', '无干扰');
  nav.append(audio, fullscreen, connect, settingsBtn, compact);
  header.append(h1, status, nav);
  leftRail.append(header);

  const footer = makeEl('footer');
  const tools = makeEl('div', 'tools');
  const pointerMode = makeEl('button', 'pointerMode', '直接指向');
  const rightBtn = makeEl('button', 'right', '鼠标右键');
  const keyboardBtn = makeEl('button', 'keyboard', '输入文字');
  const webKeyboardBtn = makeEl('button', 'webKeyboard', '屏幕键盘');
  const microphoneBtn = makeEl('button', 'microphone', '麦克风');
  const moreBtn = makeEl('button', 'more', '更多操作');
  const stopBtn = makeEl('button', 'stop', '断开');
  tools.append(pointerMode, rightBtn, keyboardBtn, webKeyboardBtn, microphoneBtn, moreBtn, stopBtn);
  const keys = makeEl('div', 'keys');
  footer.append(tools, keys);

  const overlay = makeEl('div', 'overlay');
  const notice = makeEl('div', 'notice');
  const restoreTools = makeEl('button', 'restoreTools', '工具');
  const oskPanel = makeEl('section', 'oskPanel'); oskPanel.hidden = true;
  const closeOsk = makeEl('button', 'closeOsk', '收起');
  oskPanel.append(closeOsk);
  const keyboardbox = makeEl('div', 'keyboardbox');
  const typingControls = makeEl('div', 'typingControls');
  keyboardbox.append(typingControls);
  const trackpad = makeEl('div', 'trackpad'); trackpad.hidden = true;
  const padSpeedControl = makeEl('label', 'padSpeedControl');
  const padSpeed = makeEl('input', 'padSpeed'); padSpeed.value = '4';
  const padSpeedValue = makeEl('output', 'padSpeedValue', '4×');
  padSpeedControl.append(padSpeed, padSpeedValue);

  const settingsPanel = makeEl('section', 'settingsPanel'); settingsPanel.hidden = true;
  const qualitybar = makeEl('div', 'qualitybar');
  const displayLabel = makeEl('label', '', '电脑屏幕');
  const displayMode = makeEl('select', 'displayMode');
  displayMode.value = 'original';
  displayLabel.append(displayMode);
  const displayStatus = makeEl('p', 'displayStatus', '默认连接原电脑桌面');
  const stats = makeEl('div', 'stats');
  settingsPanel.append(displayLabel, displayStatus);

  body.append(leftRail, main, footer, overlay, notice, restoreTools, oskPanel, keyboardbox, trackpad, padSpeedControl, settingsPanel, qualitybar, stats);

  settingsBtn.onclick = () => { settingsPanel.hidden = !settingsPanel.hidden; };
  webKeyboardBtn.onclick = () => { oskPanel.hidden = !oskPanel.hidden; };
  closeOsk.onclick = () => { oskPanel.hidden = true; };
  keyboardBtn.onclick = () => { keyboardbox.classList.toggle('open'); };

  const docListeners = new Map();
  const winListeners = new Map();
  const document = {
    body,
    documentElement: makeEl('html'),
    hidden: false,
    fullscreenElement: null,
    createElement: tag => new FakeElement(tag),
    createElementNS: (ns, tag) => new FakeElement(tag, ns),
    getElementById(id) {
      if (body.id === id) return body;
      const find = node => {
        for (const c of node.children) {
          if (c.id === id) return c;
          const hit = find(c);
          if (hit) return hit;
        }
        return null;
      };
      return find(body);
    },
    addEventListener(type, fn) {
      if (!docListeners.has(type)) docListeners.set(type, new Set());
      docListeners.get(type).add(fn);
    },
  };

  let activeChannel = new FakeChannel();
  const calls = {
    stopCamera: 0,
    returnToDesktop: 0,
    releaseInput: 0,
    beforeExtended: 0,
    renderDisplay: 0,
    resumeDesktop: 0,
    quickAppSwitch: 0,
    notices: [],
    displayBusy: false,
  };

  const windowObj = {
    diannowMode: { alias: false, isPad: false, clientKind: 'desktop' },
    diannowAppChannel: () => activeChannel,
    diannowInputHealth: { track() {} },
    diannowDistantRoute: () => false,
    diannowStopHostCamera: () => { calls.stopCamera++; },
    diannowWindowActive: false,
    diannowWindowSelecting: () => false,
    diannowReturnToDesktop: () => { calls.returnToDesktop++; windowObj.diannowWindowActive = false; },
    diannowReleaseInput: () => { calls.releaseInput++; },
    diannowBeforeExtendedSwitch: () => { calls.beforeExtended++; },
    diannowRenderDisplay: () => { calls.renderDisplay++; },
    diannowResumeDesktopAfterExtended: () => { calls.resumeDesktop++; },
    diannowDisplayBusy: () => calls.displayBusy,
    diannowNotice: msg => { calls.notices.push(msg); },
    diannowQuickAppSwitch: () => async () => { calls.quickAppSwitch++; },
    addEventListener(type, fn) {
      if (!winListeners.has(type)) winListeners.set(type, new Set());
      winListeners.get(type).add(fn);
    },
    dispatchEvent(event) {
      for (const fn of Array.from(winListeners.get(event.type) || [])) fn(event);
    },
  };

  const sandbox = {
    window: windowObj,
    document,
    sessionStorage: makeStorage(),
    localStorage: makeStorage(),
    matchMedia: () => ({ matches: false }),
    MutationObserver: class { observe() {} disconnect() {} },
    IntersectionObserver: class { observe() {} disconnect() {} },
    ResizeObserver: class { observe() {} disconnect() {} },
    requestAnimationFrame: fn => { fn(); return 1; },
    cancelAnimationFrame() {},
    setTimeout,
    clearTimeout,
    Event: class { constructor(type) { this.type = type; } },
    Error,
    Promise,
    Map,
    Set,
    WeakSet,
    Array,
    Object,
    JSON,
    Math,
    Number,
    String,
    Boolean,
    Date,
    parseInt,
  };
  sandbox.globalThis = sandbox;

  vm.runInNewContext(read('wifi/glass.js'), sandbox, { filename: 'wifi/glass.js' });

  const flush = () => new Promise(resolve => setTimeout(resolve, 0));
  return {
    window: windowObj,
    document,
    calls,
    get channel() { return activeChannel; },
    setChannel(ch) { activeChannel = ch; },
    flush,
  };
}

// Test 1 & 2: Card mounting, Chinese copy, extList busy/free/dimensions/refresh
{
  const h = createHarness();
  const card = h.document.getElementById('extendedDesktopCard');
  assert.ok(card, 'extendedDesktopCard must be mounted in settingsPanel');
  assert.equal(card.parentNode, h.document.getElementById('settingsPanel'));
  const hintText = h.document.getElementById('extHint').textContent;
  assert.ok(hintText.includes('实际分辨率') && hintText.includes('键鼠焦点'), 'extHint must mention actual resolution and shared Windows focus');

  const qualitySel = h.document.getElementById('extQuality');
  assert.equal(qualitySel.value, '2k');
  assert.deepEqual(qualitySel.children.map(o => o.value), ['2k', '4k']);

  h.document.getElementById('extRefresh').click();
  assert.equal(h.channel.sent.length, 1);
  const listReq = h.channel.sent[0];
  assert.equal(listReq.type, 'extList');

  h.channel.emitMessage({
    type: 'appsReply',
    id: listReq.id,
    screens: [
      { id: 'ext-1', name: 'DISPLAY2', label: '扩展屏 1', width: 2560, height: 1440, refresh: 120, used: false, mine: false },
      { id: 'ext-2', name: 'DISPLAY3', label: '扩展屏 2', width: 3840, height: 2160, refresh: 60, used: true, mine: false },
    ],
  });
  await h.flush();

  const items = h.document.getElementById('extScreenList').children;
  assert.equal(items.length, 2);
  assert.equal(items[0].dataset.state, 'free');
  assert.equal(items[0].disabled, false);
  assert.ok(items[0].textContent.includes('2560 × 1440') && items[0].textContent.includes('120 Hz') && items[0].textContent.includes('空闲'));
  assert.equal(items[1].dataset.state, 'used');
  assert.equal(items[1].disabled, true);
  assert.ok(items[1].textContent.includes('3840 × 2160') && items[1].textContent.includes('60 Hz') && items[1].textContent.includes('占用中'));
}

// Test 3: extStart pre-switch cleanup, busy input guard, auto & explicit screen, 4K selection
{
  const h = createHarness();
  h.window.diannowWindowActive = true;
  h.document.getElementById('extQuality').value = '4k';
  h.document.getElementById('extQuality').onchange();

  h.document.getElementById('extStart').click();
  assert.equal(h.calls.stopCamera, 1, 'extStart must stop host camera first');
  assert.equal(h.calls.returnToDesktop, 1, 'extStart must exit single-window mode first');
  assert.equal(h.calls.releaseInput, 1, 'extStart must release held input first');
  assert.equal(h.calls.beforeExtended, 1, 'extStart must cancel global display switch first');
  assert.equal(h.window.diannowExtendedBusy(), true, 'extBusy must be true while extStart is in flight');

  const startReq = h.channel.sent[0];
  assert.equal(startReq.type, 'extStart');
  assert.equal(startReq.screenId, '');
  assert.equal(startReq.quality, '4k');
  assert.equal(h.channel.sent.some(m => m.type === 'display'), false, 'must never reuse legacy global display message');

  // Re-clicking while busy must not send a second request
  h.document.getElementById('extStart').click();
  assert.equal(h.channel.sent.length, 1);

  h.channel.emitMessage({
    type: 'appsReply',
    id: startReq.id,
    screen: { id: 'ext-1', name: 'DISPLAY2', label: '扩展屏 1', width: 3840, height: 2160, refresh: 60, used: true, mine: true },
  });
  await h.flush();

  assert.equal(h.window.diannowExtendedBusy(), false);
  assert.equal(h.window.diannowExtendedActive(), true);
  assert.equal(h.window.diannowExtendedScreen().id, 'ext-1');
  assert.equal(h.calls.resumeDesktop, 1);
  assert.equal(h.document.getElementById('extEnd').hidden, false);
}

// Test 4: Un-upgraded host must NOT falsely show success
{
  const h = createHarness();

  // extList with missing screens array
  h.document.getElementById('extRefresh').click();
  const r1 = h.channel.sent.at(-1);
  h.channel.emitMessage({ type: 'appsReply', id: r1.id, ok: true });
  await h.flush();
  assert.equal(h.document.getElementById('extStatus').dataset.tone, 'error');
  assert.ok(h.document.getElementById('extStatus').textContent.includes('未升级'));

  // extStart with missing screen object
  h.document.getElementById('extStart').click();
  const r2 = h.channel.sent.at(-1);
  h.channel.emitMessage({ type: 'appsReply', id: r2.id, ok: true });
  await h.flush();
  assert.equal(h.window.diannowExtendedActive(), false);
  assert.equal(h.window.diannowExtendedBusy(), false);
  assert.equal(h.document.getElementById('extStatus').dataset.tone, 'error');

  // extStart with valid screen, then extEnd with ended !== true
  h.document.getElementById('extStart').click();
  const r3 = h.channel.sent.at(-1);
  h.channel.emitMessage({
    type: 'appsReply',
    id: r3.id,
    screen: { id: 'ext-1', name: 'DISPLAY2', label: '扩展屏 1', width: 2560, height: 1440, refresh: 120, used: true, mine: true },
  });
  await h.flush();
  assert.equal(h.window.diannowExtendedActive(), true);

  h.document.getElementById('extEnd').click();
  const r4 = h.channel.sent.at(-1);
  h.channel.emitMessage({ type: 'appsReply', id: r4.id, ok: true });
  await h.flush();
  assert.equal(h.window.diannowExtendedActive(), true, 'unconfirmed extEnd must not falsely claim success');
  assert.equal(h.document.getElementById('extStatus').dataset.tone, 'error');
}

// Test 5: appOpen tracks new window in extended mode without entering single-window mode
{
  const h = createHarness();
  h.document.getElementById('extStart').click();
  const startReq = h.channel.sent.at(-1);
  h.channel.emitMessage({
    type: 'appsReply',
    id: startReq.id,
    screen: { id: 'ext-1', name: 'DISPLAY2', label: '扩展屏 1', width: 2560, height: 1440, refresh: 120, used: true, mine: true },
  });
  await h.flush();

  h.document.getElementById('quickApps').click();
  const appsListReq = h.channel.sent.at(-1);
  assert.equal(appsListReq.type, 'appsList');
  const appKey = '0123456789abcdef01234567';
  h.channel.emitMessage({
    type: 'appsReply',
    id: appsListReq.id,
    total: 1,
    items: [{ key: appKey, name: '记事本' }],
  });
  await h.flush();

  const appPicker = h.document.getElementById('appPicker');
  const appButton = appPicker.querySelector('.glass-app');
  assert.ok(appButton, 'appPicker must render app button');
  appButton.click();

  const openReq = h.channel.sent.at(-1);
  assert.equal(openReq.type, 'appOpen');
  assert.equal(openReq.key, appKey);
  assert.equal(openReq.trackWindow, true, 'appOpen in extended mode must request trackWindow:true');

  h.channel.emitMessage({
    type: 'appsReply',
    id: openReq.id,
    windowKey: 'abcdef0123456789abcd',
  });
  await h.flush();
  assert.equal(h.calls.quickAppSwitch, 0, 'appOpen in extended mode must NOT enter single-window mode');
  assert.equal(appPicker.open, false);
}

// Test 6: Mutual exclusion with global display switch
{
  const h = createHarness();
  h.calls.displayBusy = true;
  h.document.getElementById('extStart').click();
  assert.equal(h.channel.sent.length, 0, 'extStart must be blocked while global display switch is pending');
  assert.equal(h.document.getElementById('extStatus').dataset.tone, 'error');
}

// Test 7: Stale extList reply arriving after extStart must be ignored
{
  const h = createHarness();
  h.document.getElementById('extRefresh').click();
  const staleListReq = h.channel.sent.at(-1);

  h.document.getElementById('extStart').click();
  const startReq = h.channel.sent.at(-1);
  h.channel.emitMessage({
    type: 'appsReply',
    id: startReq.id,
    screen: { id: 'ext-2', name: 'DISPLAY3', label: '扩展屏 2', width: 2560, height: 1440, refresh: 120, used: true, mine: true },
  });
  await h.flush();
  assert.equal(h.window.diannowExtendedScreen().id, 'ext-2');

  // Late reply from older extList claiming no mine screen must be ignored
  h.channel.emitMessage({
    type: 'appsReply',
    id: staleListReq.id,
    screens: [
      { id: 'ext-1', name: 'DISPLAY2', label: '扩展屏 1', width: 2560, height: 1440, refresh: 60, used: false, mine: false },
    ],
  });
  await h.flush();
  assert.equal(h.window.diannowExtendedActive(), true, 'stale extList reply must not clear active extended screen');
  assert.equal(h.window.diannowExtendedScreen().id, 'ext-2');
}

// Test 8: extEnd returns to original desktop cleanly
{
  const h = createHarness();
  h.document.getElementById('extStart').click();
  const startReq = h.channel.sent.at(-1);
  h.channel.emitMessage({
    type: 'appsReply',
    id: startReq.id,
    screen: { id: 'ext-1', name: 'DISPLAY2', label: '扩展屏 1', width: 2560, height: 1440, refresh: 120, used: true, mine: true },
  });
  await h.flush();

  h.document.getElementById('extEnd').click();
  const endReq = h.channel.sent.at(-1);
  assert.equal(endReq.type, 'extEnd');
  assert.equal(h.window.diannowExtendedBusy(), true);

  h.channel.emitMessage({ type: 'appsReply', id: endReq.id, ended: true });
  await h.flush();
  assert.equal(h.window.diannowExtendedBusy(), false);
  assert.equal(h.window.diannowExtendedActive(), false);
  assert.equal(h.document.getElementById('extEnd').hidden, true);
}

// Test 9: Disconnect and pagehide cleanup
{
  const h = createHarness();
  h.document.getElementById('extStart').click();
  const startReq = h.channel.sent.at(-1);
  h.channel.emitMessage({
    type: 'appsReply',
    id: startReq.id,
    screen: { id: 'ext-1', name: 'DISPLAY2', label: '扩展屏 1', width: 2560, height: 1440, refresh: 120, used: true, mine: true },
  });
  await h.flush();
  assert.equal(h.window.diannowExtendedActive(), true);

  h.channel.close();
  await h.flush();
  assert.equal(h.window.diannowExtendedActive(), false, 'channel close must clear extended desktop state');
  assert.equal(h.window.diannowExtendedBusy(), false);

  // New session + pagehide sends fire-and-forget extEnd and clears state
  const ch2 = new FakeChannel();
  h.setChannel(ch2);
  h.document.getElementById('extStart').click();
  const req2 = ch2.sent.at(-1);
  ch2.emitMessage({
    type: 'appsReply',
    id: req2.id,
    screen: { id: 'ext-3', name: 'DISPLAY4', label: '扩展屏 3', width: 2560, height: 1440, refresh: 120, used: true, mine: true },
  });
  await h.flush();
  assert.equal(h.window.diannowExtendedActive(), true);

  h.window.dispatchEvent({ type: 'pagehide' });
  assert.equal(ch2.sent.at(-1).type, 'extEnd', 'pagehide while active must send fire-and-forget extEnd');
  assert.equal(h.window.diannowExtendedActive(), false);
}

// Test 10: Built diannowReleaseInput must never emit dropPendingInput or disconnect on real channels
{
  const buildPy = read('scripts/paired-wifi/build.py');
  const releaseMatch = buildPy.match(/window\.diannowReleaseInput\s*=\s*\(\)\s*=>\s*\{[^\r\n]+\};/);
  assert.ok(releaseMatch, 'build.py must define window.diannowReleaseInput');
  assert.equal(releaseMatch[0].includes('discardPreviousInput'), false, 'diannowReleaseInput must not call discardPreviousInput');
  assert.equal(releaseMatch[0].includes('dropPendingInput'), false, 'diannowReleaseInput must not send dropPendingInput');
  assert.match(buildPy, /pagehide[\s\S]*?discardPreviousInput\(\)/, 'pagehide must retain discardPreviousInput');
  assert.match(buildPy, /closeConnection\(\)\{[^\r\n]*discardPreviousInput\(\)/, 'closeConnection must retain discardPreviousInput');

  const control = new FakeChannel();
  const stateChannel = new FakeChannel();
  const motion = new FakeChannel();
  let interrupted = 0, modifiersCleared = 0, wheelTailDiscarded = 0, queueReset = 0, released = 0, motionDiscarded = 0, clearedTimerId = null;
  const ctx = {
    window: {
      diannowDiscardWheelTail: () => { wheelTailDiscarded++; },
    },
    composing: true,
    hardwareComposing: true,
    liveComposingText: '你好',
    motionTimer: 42,
    pendingMove: { type: 'move', x: 0.5, y: 0.5 },
    pendingWheel: { type: 'wheel', delta: 120 },
    motionQueue: { discardPending: () => { motionDiscarded++; } },
    clearTimeout: id => { clearedTimerId = id; },
    interruptTyping: () => { interrupted++; },
    clearModifiers: () => { modifiersCleared++; },
    resetInputQueue: () => { queueReset++; },
    release: () => {
      released++;
      control.send(JSON.stringify({ type: 'release' }));
    },
    discardPreviousInput: () => {
      stateChannel.send(JSON.stringify({ type: 'dropPendingInput' }));
    },
  };
  vm.runInNewContext(releaseMatch[0], ctx, { filename: 'build.py:diannowReleaseInput' });
  ctx.window.diannowReleaseInput();

  assert.equal(interrupted, 1, 'diannowReleaseInput must cancel typing queue');
  assert.equal(ctx.composing, false);
  assert.equal(ctx.hardwareComposing, false);
  assert.equal(ctx.liveComposingText, '');
  assert.equal(modifiersCleared, 1, 'diannowReleaseInput must clear modifiers');
  assert.equal(clearedTimerId, 42, 'diannowReleaseInput must cancel scheduled motion timer');
  assert.equal(ctx.motionTimer, 0);
  assert.equal(ctx.pendingMove, null);
  assert.equal(ctx.pendingWheel, null);
  assert.equal(wheelTailDiscarded, 1);
  assert.equal(motionDiscarded, 1);
  assert.equal(queueReset, 1);
  assert.equal(released, 1);
  assert.deepEqual(control.sent.map(m => m.type), ['release'], 'control channel must only receive release');
  assert.equal(stateChannel.sent.length, 0, 'stateChannel must not receive dropPendingInput');
  assert.equal(motion.sent.length, 0, 'motion channel must not receive disconnect events');

  // Wire built diannowReleaseInput into glass.js harness and verify full extStart -> extEnd cycle
  const h = createHarness();
  h.window.diannowReleaseInput = () => {
    const ch = h.channel;
    const wireCtx = {
      window: { diannowDiscardWheelTail() {} },
      composing: true,
      hardwareComposing: true,
      liveComposingText: '草稿',
      motionTimer: 0,
      pendingMove: { type: 'move', x: 0.1, y: 0.2 },
      pendingWheel: { type: 'wheel', delta: -60 },
      motionQueue: { discardPending() {} },
      clearTimeout() {},
      interruptTyping() {},
      clearModifiers() {},
      resetInputQueue() {},
      release: () => { if (ch.readyState === 'open') ch.send(JSON.stringify({ type: 'release' })); },
      discardPreviousInput: () => { if (ch.readyState === 'open') ch.send(JSON.stringify({ type: 'dropPendingInput' })); },
    };
    vm.runInNewContext(releaseMatch[0], wireCtx, { filename: 'build.py:diannowReleaseInput' });
    wireCtx.window.diannowReleaseInput();
  };

  h.document.getElementById('extStart').click();
  const startReq = h.channel.sent.find(m => m.type === 'extStart');
  assert.ok(startReq, 'extStart must be sent');
  h.channel.emitMessage({
    type: 'appsReply',
    id: startReq.id,
    screen: { id: 'ext-1', name: 'DISPLAY2', label: '扩展屏 1', width: 2560, height: 1440, refresh: 120, used: true, mine: true },
  });
  await h.flush();

  h.document.getElementById('extEnd').click();
  const endReq = h.channel.sent.find(m => m.type === 'extEnd');
  assert.ok(endReq, 'extEnd must be sent');
  h.channel.emitMessage({ type: 'appsReply', id: endReq.id, ended: true });
  await h.flush();

  assert.equal(h.channel.sent.some(m => m.type === 'dropPendingInput' || m.type === 'disconnect'), false,
    'extStart/extEnd must never deliver dropPendingInput or disconnect on the channel');
  assert.equal(h.channel.sent.filter(m => m.type === 'release').length, 2,
    'extStart and extEnd must each send release');
}

// Test 11: Extended 2K/4K quality must not be overwritten by normal settings or mirror-fit pong
{
  const buildPy = read('scripts/paired-wifi/build.py');
  const profileMatch = buildPy.match(/function desktopProfile\(\)\{[\s\S]*?fpsSelect\.onchange=applyQuality;/);
  const mirrorFitMatch = buildPy.match(/function updateMirrorFit\(\)\{[\s\S]*?\n\}/);
  const resumeMatch = buildPy.match(/window\.diannowResumeDesktopAfterExtended\s*=\s*\(\)\s*=>\s*\{[^\r\n]+\};/);
  assert.ok(profileMatch && mirrorFitMatch && resumeMatch, 'build.py must define quality and extended resume helpers');

  const h = createHarness();
  const storage = makeStorage();
  storage.setItem('diannow.wifi.quality', '1440');
  const qualitySelect = new FakeElement('select'); qualitySelect.id = 'quality'; qualitySelect.value = '1440';
  const fpsSelect = new FakeElement('select'); fpsSelect.id = 'framerate'; fpsSelect.value = '120';
  const qualityHint = new FakeElement('span'); qualityHint.id = 'qualityhint';
  const sentSettings = [];
  let displayRequests = 0, resumedVideo = 0;

  const qCtx = {
    window: h.window,
    document: {
      getElementById: id => id === 'qualityhint' ? qualityHint : h.document.getElementById(id),
    },
    sessionStorage: storage,
    qualitySelect,
    fpsSelect,
    quietDesktopProfile: {hidden: true},
    sourceWidth: 3840,
    sourceHeight: 2160,
    sourceRefresh: 60,
    mirrorFitChoice: 'adaptive',
    mirrorFitApplied: '',
    displayPending: null,
    actualDisplay: 'adaptive',
    connected: true,
    wantsDesktopVideo: () => true,
    adaptiveMode: m => m === 'adaptive' || m === 'adaptive4k',
    requestDisplay: () => { displayRequests++; },
    renderDisplay: () => {
      const active = h.window.diannowExtendedActive?.() || h.window.diannowExtendedBusy?.();
      h.document.getElementById('displayMode').disabled = Boolean(active);
      qualitySelect.disabled = Boolean(active);
    },
    resumeDesktopView: () => { resumedVideo++; },
    send: event => { if (event.type === 'settings') sentSettings.push(event); return true; },
  };
  vm.runInNewContext(`${profileMatch[0]}\n${mirrorFitMatch[0]}\n${resumeMatch[0]}`, qCtx, { filename: 'build.py:quality' });
  h.window.diannowRenderDisplay = qCtx.renderDisplay;

  // Choose 4K in extended card while normal qualitySelect is 2K (1440) + mirrorFitChoice is 2K
  h.document.getElementById('extQuality').value = '4k';
  h.document.getElementById('extQuality').onchange();
  h.document.getElementById('extStart').click();
  const startReq = h.channel.sent.at(-1);
  assert.equal(startReq.quality, '4k');
  assert.equal(qualitySelect.disabled, true, 'normal qualitySelect must be disabled while switching extended desktop');

  h.channel.emitMessage({
    type: 'appsReply',
    id: startReq.id,
    screen: { id: 'ext-1', name: 'DISPLAY2', label: '扩展屏 1', width: 3840, height: 2160, refresh: 60, used: true, mine: true },
  });
  await h.flush();

  assert.equal(h.window.diannowExtendedQuality(), '2160');
  assert.equal(qCtx.desktopProfile().quality, '2160', 'desktopProfile must use extended 4K, not normal 2K');
  assert.equal(sentSettings.at(-1)?.quality, '2160', 'extended resume must sync 4K settings');
  assert.equal(storage.getItem('diannow.wifi.quality'), '1440', 'normal saved quality must remain untouched');
  assert.equal(qualitySelect.value, '1440');
  assert.equal(qualitySelect.disabled, true);
  assert.equal(resumedVideo, 1);

  // Incoming pong triggering updateMirrorFit must NOT overwrite extended 4K with 2K
  const countBeforePong = sentSettings.length;
  qCtx.updateMirrorFit();
  assert.equal(sentSettings.length, countBeforePong, 'updateMirrorFit must be skipped while extended desktop is active');

  // Changing fpsSelect in extended mode must keep 4K extended quality
  fpsSelect.value = '60';
  fpsSelect.onchange();
  assert.equal(sentSettings.at(-1)?.quality, '2160', 'fps change in extended mode must not revert to normal 2K');
  assert.equal(sentSettings.at(-1)?.fps, 60);
  assert.equal(storage.getItem('diannow.wifi.quality'), '1440');

  // Normal qualitySelect.onchange while extended active must not trigger global requestDisplay
  qualitySelect.value = '2160';
  qualitySelect.onchange();
  assert.equal(displayRequests, 0, 'normal qualitySelect must not trigger global display switch in extended mode');

  // Return to original desktop: normal quality and UI controls must restore
  qualitySelect.value = '1440';
  h.document.getElementById('extEnd').click();
  const endReq = h.channel.sent.at(-1);
  h.channel.emitMessage({ type: 'appsReply', id: endReq.id, ended: true });
  await h.flush();

  assert.equal(h.window.diannowExtendedQuality(), null);
  assert.equal(qCtx.desktopProfile().quality, '1440', 'returning to original desktop must restore normal 2K quality');
  assert.equal(sentSettings.at(-1)?.quality, '1440');
  assert.equal(qualitySelect.disabled, false);
  assert.equal(h.document.getElementById('displayMode').disabled, false);
}

// Test 12: Image fault / switch failure state sync, truthful UI restore, and global display isolation
{
  const buildPy = read('scripts/paired-wifi/build.py');
  assert.match(buildPy, /window\.diannowSyncExtendedPong\?\.\(value\)/, 'displayPong must sync extended state on pong');
  assert.match(buildPy, /function rotated\(\)\{\s*if\(document\.hidden\|\|!connected\|\|window\.diannowExtendedActive\?\.\(\)\|\|window\.diannowExtendedBusy\?\.\(\)\)/,
    'rotated() must ignore orientation changes during extended desktop');

  // Case A: Host pushes extOffline during image stall -> UI cleanly restores to original desktop
  const h = createHarness();
  h.document.getElementById('extQuality').value = '4k';
  h.document.getElementById('extQuality').onchange();
  h.document.getElementById('extStart').click();
  const r1 = h.channel.sent.at(-1);
  h.channel.emitMessage({
    type: 'appsReply',
    id: r1.id,
    screen: { id: 'ext-1', name: 'DISPLAY2', label: '扩展屏 1', width: 3840, height: 2160, refresh: 60, used: true, mine: true },
  });
  await h.flush();
  assert.equal(h.window.diannowExtendedActive(), true);
  assert.equal(h.window.diannowExtendedQuality(), '2160');

  const resumeBeforeFault = h.calls.resumeDesktop;
  h.channel.emitMessage({ type: 'extOffline', error: '扩展屏画面停止更新，已断开扩展屏' });
  await h.flush();
  assert.equal(h.window.diannowExtendedActive(), false, 'extOffline must clear extended active state');
  assert.equal(h.window.diannowExtendedQuality(), null);
  assert.equal(h.document.getElementById('extStateBadge').dataset.state, 'idle');
  assert.equal(h.document.getElementById('extEnd').hidden, true);
  assert.equal(h.document.getElementById('extStatus').dataset.tone, 'error');
  assert.ok(h.document.getElementById('extStatus').textContent.includes('扩展屏画面停止更新'));
  assert.equal(h.calls.resumeDesktop, resumeBeforeFault + 1, 'extOffline must restore desktop view and controls');

  // Case B: Pong display-name divergence after activation syncs fault
  h.document.getElementById('extStart').click();
  const r2 = h.channel.sent.at(-1);
  h.channel.emitMessage({
    type: 'appsReply',
    id: r2.id,
    screen: { id: 'ext-2', name: '\\\\.\\DISPLAY3', label: '扩展屏 2', width: 2560, height: 1440, refresh: 120, used: true, mine: true },
  });
  await h.flush();
  assert.equal(h.window.diannowExtendedActive(), true);

  assert.equal(h.window.diannowSyncExtendedPong({ time: 100, display: { name: 'DISPLAY3', virtual: true } }), false);
  assert.equal(h.window.diannowExtendedActive(), true);

  assert.equal(h.window.diannowSyncExtendedPong({ time: 200, display: { name: '\\\\.\\DISPLAY1', virtual: false } }), true);
  assert.equal(h.window.diannowExtendedActive(), false);
  assert.equal(h.document.getElementById('extEnd').hidden, true);
  assert.equal(h.document.getElementById('extStatus').dataset.tone, 'error');

  // Case C: extStart failure from original desktop restores desktop UI cleanly
  const resumeBeforeFail = h.calls.resumeDesktop;
  h.document.getElementById('extStart').click();
  const r3 = h.channel.sent.at(-1);
  h.channel.emitMessage({ type: 'appsReply', id: r3.id, error: '扩展屏初始化失败' });
  await h.flush();
  assert.equal(h.window.diannowExtendedActive(), false);
  assert.equal(h.window.diannowExtendedBusy(), false);
  assert.equal(h.document.getElementById('extEnd').hidden, true);
  assert.equal(h.document.getElementById('extStatus').dataset.tone, 'error');
  assert.equal(h.calls.resumeDesktop, resumeBeforeFail + 1);
}

// Test 13: Display dropdown extend2k/extend4k/original reuses per-session extended flow and matches physical resolution
{
  const buildPy = read('wifi/index.html');
  const chooseMatch = buildPy.match(/function chooseDisplayMode\(\)\{[\s\S]*?\n\}/);
  const renderHeadMatch = buildPy.match(/function renderDisplay\(\)\{[\s\S]*?select\.value=[^;]+;/);
  const resumeMatch = buildPy.match(/window\.diannowResumeDesktopAfterExtended\s*=\s*\(\)\s*=>\s*\{[^\r\n]+\};/);
  assert.ok(chooseMatch && renderHeadMatch && resumeMatch, 'build.py must define chooseDisplayMode, renderDisplay, and resume helper');

  const h = createHarness();
  const displayMode = h.document.getElementById('displayMode');
  for (const value of ['original', 'virtual', 'adaptive', 'adaptive4k', 'extend2k', 'extend4k']) {
    const opt = new FakeElement('option');
    opt.value = value;
    displayMode.append(opt);
  }
  displayMode.value = 'original';

  const qualitySelect = new FakeElement('select');
  qualitySelect.value = '1440';
  const storage = makeStorage();
  const globalDisplayCalls = [];
  const dCtx = {
    window: h.window,
    document: h.document,
    sessionStorage: storage,
    qualitySelect,
    connected: true,
    displayPending: null,
    desiredDisplay: 'original',
    actualDisplay: 'original',
    displayError: '',
    mirrorFitChoice: '',
    mirrorFitApplied: '',
    following: false,
    adaptiveMode: m => m === 'adaptive' || m === 'adaptive4k',
    discardLocalRotation() {},
    updateMirrorFit() {},
    wantsDesktopVideo: () => true,
    desktopProfile: () => ({ quality: h.window.diannowExtendedQuality?.() || qualitySelect.value, fps: 120, fixedProfile: true }),
    updateQualityLabels() {},
    resumeDesktopView() {},
    send() { return true; },
    notice: msg => { h.calls.notices.push(msg); },
    requestDisplay: value => { globalDisplayCalls.push(value); },
  };
  vm.runInNewContext(`${chooseMatch[0]}\n${renderHeadMatch[0]}\n}\n${resumeMatch[0]}`, dCtx, { filename: 'build.py:displayMode' });
  h.window.diannowRenderDisplay = dCtx.renderDisplay;

  // Choose extend2k from dropdown: fetches extList, picks free 2K even when 4K is listed first, never sends global fit
  displayMode.value = 'extend2k';
  dCtx.chooseDisplayMode();
  assert.equal(globalDisplayCalls.length, 0, 'extend2k must never call global requestDisplay');
  assert.equal(displayMode.disabled, true, 'displayMode must be disabled while switching');
  assert.equal(displayMode.value, 'extend2k');

  const listReq = h.channel.sent.at(-1);
  assert.equal(listReq.type, 'extList');
  h.channel.emitMessage({
    type: 'appsReply',
    id: listReq.id,
    screens: [
      { id: 'ext-4k', name: 'DISPLAY3', label: '扩展屏 4K', width: 3840, height: 2160, refresh: 60, used: false, mine: false },
      { id: 'ext-2k', name: 'DISPLAY4', label: '扩展屏 2K', width: 2560, height: 1440, refresh: 120, used: false, mine: false },
    ],
  });
  await h.flush();

  const start2k = h.channel.sent.at(-1);
  assert.equal(start2k.type, 'extStart');
  assert.equal(start2k.screenId, 'ext-2k', 'extend2k must match free physical 2K screen');
  assert.equal(start2k.quality, '2k');
  assert.equal(h.channel.sent.some(m => m.type === 'display'), false);

  h.channel.emitMessage({
    type: 'appsReply',
    id: start2k.id,
    screen: { id: 'ext-2k', name: 'DISPLAY4', label: '扩展屏 2K', width: 2560, height: 1440, refresh: 120, used: true, mine: true },
  });
  await h.flush();

  assert.equal(h.window.diannowExtendedActive(), true);
  assert.equal(h.window.diannowExtendedScreen().id, 'ext-2k');
  assert.equal(h.document.getElementById('extQuality').value, '2k');
  assert.equal(displayMode.disabled, false, 'displayMode must stay enabled when extended desktop is active');
  assert.equal(displayMode.value, 'extend2k');
  assert.equal(qualitySelect.disabled, true);

  // Switch 2K -> 4K directly from dropdown
  displayMode.value = 'extend4k';
  dCtx.chooseDisplayMode();
  const start4k = h.channel.sent.at(-1);
  assert.equal(start4k.type, 'extStart');
  assert.equal(start4k.screenId, 'ext-4k', 'switching to extend4k must match free physical 4K screen');
  assert.equal(start4k.quality, '4k');
  assert.equal(globalDisplayCalls.length, 0);

  h.channel.emitMessage({
    type: 'appsReply',
    id: start4k.id,
    screen: { id: 'ext-4k', name: 'DISPLAY3', label: '扩展屏 4K', width: 3840, height: 2160, refresh: 60, used: true, mine: true },
  });
  await h.flush();

  assert.equal(h.window.diannowExtendedScreen().id, 'ext-4k');
  assert.equal(h.document.getElementById('extQuality').value, '4k');
  assert.equal(displayMode.value, 'extend4k');

  // Selecting global virtual while extended active must be blocked and restore selection
  const sentBeforeBlocked = h.channel.sent.length;
  displayMode.value = 'virtual';
  dCtx.chooseDisplayMode();
  assert.equal(globalDisplayCalls.length, 0);
  assert.equal(h.channel.sent.length, sentBeforeBlocked);
  assert.equal(displayMode.value, 'extend4k', 'blocked global switch must keep displayMode synced to extend4k');

  // Return to original desktop directly from dropdown
  displayMode.value = 'original';
  dCtx.chooseDisplayMode();
  assert.equal(globalDisplayCalls.length, 0, 'returning to original from extended mode must use extEnd, not global display');
  assert.equal(displayMode.disabled, true);
  const endReq = h.channel.sent.at(-1);
  assert.equal(endReq.type, 'extEnd');

  h.channel.emitMessage({ type: 'appsReply', id: endReq.id, ended: true });
  await h.flush();

  assert.equal(h.window.diannowExtendedActive(), false);
  assert.equal(displayMode.disabled, false);
  assert.equal(displayMode.value, 'original');
  assert.equal(qualitySelect.disabled, false);
}

// Test 14: Occupied screen feedback, failure state restoration (including mirrorFitChoice), and card/dropdown consistency
{
  const buildPy = read('wifi/index.html');
  const chooseMatch = buildPy.match(/function chooseDisplayMode\(\)\{[\s\S]*?\n\}/);
  const renderHeadMatch = buildPy.match(/function renderDisplay\(\)\{[\s\S]*?select\.value=[^;]+;/);
  const resumeMatch = buildPy.match(/window\.diannowResumeDesktopAfterExtended\s*=\s*\(\)\s*=>\s*\{[^\r\n]+\};/);

  const h = createHarness();
  const displayMode = h.document.getElementById('displayMode');
  for (const value of ['original', 'virtual', 'adaptive', 'adaptive4k', 'extend2k', 'extend4k']) {
    const opt = new FakeElement('option');
    opt.value = value;
    displayMode.append(opt);
  }
  displayMode.value = 'original';

  const qualitySelect = new FakeElement('select');
  qualitySelect.value = '1440';
  const storage = makeStorage();
  const globalDisplayCalls = [];
  const dCtx = {
    window: h.window,
    document: h.document,
    sessionStorage: storage,
    qualitySelect,
    connected: true,
    displayPending: null,
    desiredDisplay: 'original',
    actualDisplay: 'original',
    displayError: '',
    mirrorFitChoice: '',
    mirrorFitApplied: '',
    following: false,
    adaptiveMode: m => m === 'adaptive' || m === 'adaptive4k',
    discardLocalRotation() {},
    updateMirrorFit() {},
    wantsDesktopVideo: () => true,
    desktopProfile: () => ({ quality: h.window.diannowExtendedQuality?.() || qualitySelect.value, fps: 120, fixedProfile: true }),
    updateQualityLabels() {},
    resumeDesktopView() {},
    send() { return true; },
    notice: msg => { h.calls.notices.push(msg); },
    requestDisplay: value => { globalDisplayCalls.push(value); },
  };
  vm.runInNewContext(`${chooseMatch[0]}\n${renderHeadMatch[0]}\n}\n${resumeMatch[0]}`, dCtx, { filename: 'build.py:displayMode-faults' });
  h.window.diannowRenderDisplay = dCtx.renderDisplay;

  // Populate screens where 4K is occupied by another user and 2K is free
  h.document.getElementById('extRefresh').click();
  const listReq = h.channel.sent.at(-1);
  h.channel.emitMessage({
    type: 'appsReply',
    id: listReq.id,
    screens: [
      { id: 'ext-4k', name: 'DISPLAY3', label: '扩展屏 4K', width: 3840, height: 2160, refresh: 60, used: true, mine: false },
      { id: 'ext-2k', name: 'DISPLAY4', label: '扩展屏 2K', width: 2560, height: 1440, refresh: 120, used: false, mine: false },
    ],
  });
  await h.flush();

  // Selecting occupied 4K must report occupied error, send nothing, and revert dropdown to original
  const sentBeforeOccupied = h.channel.sent.length;
  displayMode.value = 'extend4k';
  dCtx.chooseDisplayMode();
  assert.equal(h.channel.sent.length, sentBeforeOccupied, 'occupied 4K must not send extStart');
  assert.equal(globalDisplayCalls.length, 0);
  assert.equal(displayMode.value, 'original', 'failed occupied 4K must revert displayMode to original');
  assert.equal(h.document.getElementById('extStatus').dataset.tone, 'error');
  assert.ok(h.document.getElementById('extStatus').textContent.includes('占用'));

  // Card auto-assign with 2K picks the free 2K screen consistently
  h.document.getElementById('extQuality').value = '2k';
  h.document.getElementById('extStart').click();
  const cardStart = h.channel.sent.at(-1);
  assert.equal(cardStart.type, 'extStart');
  assert.equal(cardStart.screenId, 'ext-2k');
  assert.equal(cardStart.quality, '2k');
  h.channel.emitMessage({
    type: 'appsReply',
    id: cardStart.id,
    screen: { id: 'ext-2k', name: 'DISPLAY4', label: '扩展屏 2K', width: 2560, height: 1440, refresh: 120, used: true, mine: true },
  });
  await h.flush();
  assert.equal(displayMode.value, 'extend2k');

  // Trying to switch to occupied 4K while on 2K must stay on 2K
  const sentBeforeSwitchOccupied = h.channel.sent.length;
  displayMode.value = 'extend4k';
  dCtx.chooseDisplayMode();
  assert.equal(h.channel.sent.length, sentBeforeSwitchOccupied);
  assert.equal(displayMode.value, 'extend2k');
  assert.equal(h.window.diannowExtendedScreen().id, 'ext-2k');

  // Exit extended desktop back to original, then test host failure preserving adaptive mirrorFitChoice
  displayMode.value = 'original';
  dCtx.chooseDisplayMode();
  const endReq = h.channel.sent.at(-1);
  h.channel.emitMessage({ type: 'appsReply', id: endReq.id, ended: true });
  await h.flush();

  displayMode.value = 'adaptive';
  dCtx.chooseDisplayMode();
  assert.equal(dCtx.mirrorFitChoice, 'adaptive');
  assert.equal(displayMode.value, 'adaptive');

  displayMode.value = 'extend2k';
  dCtx.chooseDisplayMode();
  const failStart = h.channel.sent.at(-1);
  assert.equal(failStart.type, 'extStart');
  h.channel.emitMessage({ type: 'appsReply', id: failStart.id, error: '该屏幕已被其他设备占用' });
  await h.flush();

  assert.equal(h.window.diannowExtendedActive(), false);
  assert.equal(displayMode.value, 'adaptive', 'failed extStart must preserve prior adaptive selection');
  assert.equal(h.document.getElementById('extStatus').dataset.tone, 'error');
  assert.equal(globalDisplayCalls.length, 0);
}

console.log('verify-extended-viewer: all checks passed');
