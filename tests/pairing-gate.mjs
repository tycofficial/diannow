/** Isolated browserless tests for pre-password pairing gate, zero pre-signaling,
 * cancel, captcha refresh, wrong password rejection, re-entry, disconnect wipe,
 * unreadable storage, forced re-pairing, and already-paired direct connect.
 * Uses only ephemeral test keys and in-memory mocks. */
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import vm from 'node:vm'

const utf = new TextEncoder()
const dec = new TextDecoder()
const subtle = crypto.subtle
const scope = 'DiannowPro/1'
const ecdh = { name: 'ECDH', namedCurve: 'P-256' }

function hex(bytes) {
  return Array.from(new Uint8Array(bytes), x => x.toString(16).padStart(2, '0')).join('')
}
function b64u(bytes) {
  return Buffer.from(new Uint8Array(bytes)).toString('base64url')
}
function unb64u(str) {
  return new Uint8Array(Buffer.from(str, 'base64url'))
}
async function hmacKey(bytes) {
  return subtle.importKey('raw', bytes, { name: 'HMAC', hash: 'SHA-256' }, false, ['sign'])
}
async function hmac(key, msg) {
  return new Uint8Array(await subtle.sign('HMAC', key, utf.encode(msg)))
}
async function sha256(bytes) {
  return new Uint8Array(await subtle.digest('SHA-256', bytes))
}
async function aesDecrypt(key, phase, route, box) {
  const material = await hmac(key, scope + '/' + phase)
  const cipher = await subtle.importKey('raw', material, 'AES-GCM', false, ['decrypt'])
  const payload = unb64u(box)
  const clear = await subtle.decrypt(
    { name: 'AES-GCM', iv: payload.slice(0, 12), additionalData: utf.encode([scope, phase, ...route].join('|')) },
    cipher, payload.slice(12)
  )
  return JSON.parse(dec.decode(clear))
}
async function aesEncrypt(key, phase, route, obj) {
  const material = await hmac(key, scope + '/' + phase)
  const cipher = await subtle.importKey('raw', material, 'AES-GCM', false, ['encrypt'])
  const iv = crypto.getRandomValues(new Uint8Array(12))
  const box = await subtle.encrypt(
    { name: 'AES-GCM', iv, additionalData: utf.encode([scope, phase, ...route].join('|')) },
    cipher, utf.encode(JSON.stringify(obj))
  )
  const all = new Uint8Array(12 + box.byteLength)
  all.set(iv)
  all.set(new Uint8Array(box), 12)
  return b64u(all)
}

// --- 1. Static & runtime check of client/index.html #directory-start ---
{
  const html = await readFile(new URL('../client/index.html', import.meta.url), 'utf8')
  const match = html.match(/<script id="directory-start">([\s\S]*?)<\/script>/)
  assert(match, 'missing #directory-start script in client/index.html')
  const script = match[1]
  assert(!/\bnew\s+WebSocket\b/.test(script), 'index.html must not unconditionally open WebSocket')
  assert(!/\btakeSocket\b/.test(script), 'index.html must not expose takeSocket')
  assert(!/\bnew\s+RTCPeerConnection\b/.test(script), 'index.html must not create RTCPeerConnection')

  const fetches = []
  let wsCalls = 0, pcCalls = 0, micCalls = 0
  const currentScript = {}
  const fakeWindow = {
    isSecureContext: true,
    crypto: globalThis.crypto,
    AbortController,
    performance,
    setTimeout,
    clearTimeout,
    fetch: async (url, opts) => {
      fetches.push([String(url), opts?.cache, opts?.credentials])
      return { ok: true, json: async () => ({ ok: true }) }
    },
    WebSocket: class { constructor() { wsCalls++ } },
    RTCPeerConnection: class { constructor() { pcCalls++ } },
    navigator: { mediaDevices: { getUserMedia: async () => { micCalls++ } } },
    document: { currentScript }
  }
  fakeWindow.RTCPeerConnection.prototype.addTransceiver = () => {}
  fakeWindow.window = fakeWindow
  vm.runInNewContext(script, fakeWindow)
  assert.equal(fetches.length, 1)
  assert.deepEqual(fetches[0], ['./wifi/host-directory.json', 'no-store', 'omit'])
  assert.equal(wsCalls, 0, 'homepage script opened WebSocket')
  assert.equal(pcCalls, 0, 'homepage script created RTCPeerConnection')
  assert.equal(micCalls, 0, 'homepage script requested microphone')
  assert.equal(currentScript.takeSocket, undefined)
  assert(currentScript.lookup?.request instanceof Promise)
  await currentScript.lookup.request
}

// --- Minimal DOM & browser environment for testing Popups + Link + Portal + Studio ---
function matchSimple(el, part) {
  if (!part) return false
  if (part.startsWith('#')) return el.id === part.slice(1)
  if (part.startsWith('.')) return el.classList.contains(part.slice(1))
  const attr = part.match(/^\[([^=\]]+)(?:="([^"]*)")?\]$/)
  if (attr) {
    const key = attr[1], want = attr[2]
    const dataKey = key.startsWith('data-') ? key.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase()) : null
    const val = dataKey && dataKey in el.dataset ? String(el.dataset[dataKey]) : el.getAttribute(key)
    return want === undefined ? val !== null : val === want
  }
  return el.tagName === part.toUpperCase()
}

class FakeElement {
  constructor(tag, id = '') {
    this.tagName = tag.toUpperCase()
    this.id = id
    this.className = ''
    this.children = []
    this.parentNode = null
    this.attributes = new Map()
    this.listeners = new Map()
    this.dataset = {}
    this.style = { setProperty() {} }
    this.value = ''
    this.disabled = false
    this.hidden = false
    this.open = false
    this.paused = true
    this.scrollTop = 0
    this.textContent = ''
    this.type = ''
    this.name = ''
    this.src = ''
    this.videoWidth = 0
    this.videoHeight = 0
    this.readyState = 0
    this.currentTime = 0
    this.srcObject = null
    this.clientWidth = 1280
    this.clientHeight = 720
    this.offsetWidth = 40
    this.offsetHeight = 40
    this.offsetParent = null
  }
  get classList() {
    const el = this
    const tokens = () => new Set(el.className ? el.className.trim().split(/\s+/).filter(Boolean) : [])
    const write = set => { el.className = [...set].join(' ') }
    return {
      add(...cls) { const s = tokens(); for (const c of cls) if (c) s.add(c); write(s) },
      remove(...cls) { const s = tokens(); for (const c of cls) s.delete(c); write(s) },
      contains(c) { return tokens().has(c) },
      toggle(c, force) {
        const s = tokens()
        const on = force === undefined ? !s.has(c) : Boolean(force)
        if (on) s.add(c); else s.delete(c)
        write(s)
        return on
      }
    }
  }
  get isConnected() {
    let cur = this
    while (cur) {
      if (cur === rootEl) return true
      cur = cur.parentNode
    }
    return false
  }
  get firstChild() { return this.children[0] || null }
  get firstElementChild() { return this.children[0] || null }
  setAttribute(k, v) { this.attributes.set(k, String(v)) }
  getAttribute(k) { return this.attributes.get(k) ?? null }
  append(...nodes) {
    for (const n of nodes) {
      if (typeof n === 'string') { this.textContent += n; continue }
      if (n.parentNode) n.remove()
      n.parentNode = this
      this.children.push(n)
    }
  }
  insertBefore(node, ref) {
    if (node.parentNode) node.remove()
    const idx = this.children.indexOf(ref)
    node.parentNode = this
    if (idx === -1) this.children.push(node)
    else this.children.splice(idx, 0, node)
  }
  replaceChildren(...nodes) {
    for (const c of this.children) c.parentNode = null
    this.children = []
    this.textContent = ''
    this.append(...nodes)
  }
  replaceWith(...nodes) {
    if (!this.parentNode) return
    const parent = this.parentNode
    const idx = parent.children.indexOf(this)
    if (idx < 0) return
    this.parentNode = null
    const items = []
    for (const n of nodes) {
      if (typeof n === 'string') continue
      if (n.parentNode) n.remove()
      n.parentNode = parent
      items.push(n)
    }
    parent.children.splice(idx, 1, ...items)
  }
  remove() {
    if (!this.parentNode) return
    const idx = this.parentNode.children.indexOf(this)
    if (idx >= 0) this.parentNode.children.splice(idx, 1)
    this.parentNode = null
  }
  addEventListener(type, fn, opts) {
    const list = this.listeners.get(type) || []
    list.push({ fn, once: Boolean(opts?.once) })
    this.listeners.set(type, list)
  }
  removeEventListener(type, fn) {
    const list = this.listeners.get(type)
    if (!list) return
    this.listeners.set(type, list.filter(x => x.fn !== fn))
  }
  dispatchEvent(evt) {
    evt.target ??= this
    const list = [...(this.listeners.get(evt.type) || [])]
    for (const item of list) {
      if (item.once) this.removeEventListener(evt.type, item.fn)
      item.fn(evt)
    }
  }
  focus() { focusedEl = this }
  blur() {}
  showModal() { this.open = true }
  close() { this.open = false }
  play() { this.paused = false; return Promise.resolve() }
  pause() { this.paused = true }
  getBoundingClientRect() { return { x: 0, y: 0, left: 0, top: 0, right: 1280, bottom: 720, width: 1280, height: 720 } }
  getClientRects() { return [] }
  hasPointerCapture() { return false }
  setPointerCapture() {}
  releasePointerCapture() {}
  matches() { return false }
  click() {
    if (this.disabled) return
    const evt = { type: 'click', target: this, preventDefault() {} }
    this.dispatchEvent(evt)
    if (this.tagName === 'BUTTON' && this.type === 'submit') {
      let cur = this.parentNode
      while (cur && cur.tagName !== 'FORM') cur = cur.parentNode
      if (cur?.onsubmit) cur.onsubmit({ type: 'submit', target: cur, preventDefault() {} })
    }
  }
  all() {
    const out = []
    const walk = el => {
      for (const c of el.children) { out.push(c); walk(c) }
    }
    walk(this)
    return out
  }
  find(pred) { return this.all().find(pred) || null }
  findAll(pred) { return this.all().filter(pred) }
  querySelectorAll(sel) {
    const parts = String(sel).trim().split(/\s+/).filter(Boolean)
    if (!parts.length) return []
    let candidates = this.all().filter(el => matchSimple(el, parts[0]))
    for (let i = 1; i < parts.length; i++) {
      const next = []
      for (const c of candidates) {
        for (const d of c.all()) if (matchSimple(d, parts[i]) && !next.includes(d)) next.push(d)
      }
      candidates = next
    }
    return candidates
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null }
}

const docEl = new FakeElement('html')
const rootEl = new FakeElement('body')
const modalEl = new FakeElement('dialog', 'modal')
const dialogContentEl = new FakeElement('div', 'dialogContent')
modalEl.append(dialogContentEl)
rootEl.append(modalEl)
let focusedEl = null

const storageWrites = []
const makeStorage = kind => {
  const map = new Map()
  return {
    getItem: k => map.get(k) ?? null,
    setItem: (k, v) => { storageWrites.push([kind, String(k), String(v)]); map.set(k, String(v)) },
    removeItem: k => map.delete(k)
  }
}

let idbMode = 'ok' // 'ok' | 'throw' | 'error'
let idbStore = new Map()
let idbReads = 0
const idbWrites = []
const fakeIndexedDB = {
  open() {
    if (idbMode === 'throw') throw new Error('IndexedDB blocked')
    const req = { result: null, error: null }
    queueMicrotask(() => {
      if (idbMode === 'error') {
        req.error = new Error('IndexedDB unreadable')
        req.onerror?.()
        return
      }
      const db = {
        objectStoreNames: { contains: () => true },
        createObjectStore() {},
        close() {},
        transaction(_store, mode) {
          const tx = {}
          const store = {
            get(key) {
              idbReads++
              const op = { result: idbStore.get(key) }
              queueMicrotask(() => tx.oncomplete?.())
              return op
            },
            put(value, key) {
              if (mode !== 'readwrite') throw new Error('readonly')
              idbWrites.push([key, value])
              idbStore.set(key, value)
              const op = { result: key }
              queueMicrotask(() => tx.oncomplete?.())
              return op
            }
          }
          return Object.assign(tx, { objectStore: () => store })
        }
      }
      req.result = db
      req.onsuccess?.()
    })
    return req
  }
}

const counters = { fetch: [], wsUrls: [], wsSent: [], peers: 0, mic: 0, rejoinCalls: 0, inputSent: 0, logs: [] }
let activeHost = null
let activeHostSession = null
let authHook = null
let stateHook = null
let endTrackOnNextLogin = false

class FakeHost {
  constructor(password) {
    this.password = password
    this.host = 'dn24-' + hex(crypto.getRandomValues(new Uint8Array(16)))
    this.authEpoch = hex(crypto.getRandomValues(new Uint8Array(16)))
    this.salt = crypto.getRandomValues(new Uint8Array(24))
    this.pairs = new Map()
    this.revoked = new Set()
    this.openings = new Map()
    this.offerCount = 0
    this.offerHandles = []
    this.connectHandles = []
    this.loginHandles = []
    this.authAttempts = 0
    this.helloCount = 0
    this.lastCode = ''
    this.png = new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])
  }
  async init() {
    this.ecdh = await subtle.generateKey(ecdh, false, ['deriveBits'])
    this.publicKey = b64u(await subtle.exportKey('raw', this.ecdh.publicKey))
    const mat = await subtle.importKey('raw', utf.encode(this.password), 'PBKDF2', false, ['deriveBits'])
    const derived = await subtle.deriveBits(
      { name: 'PBKDF2', salt: this.salt, iterations: 600000, hash: 'SHA-256' }, mat, 256
    )
    const clientKey = await hmac(await hmacKey(derived), 'Client Key')
    this.storedKey = await sha256(clientKey)
    return this
  }
  directoryRecord() {
    return { host: this.host, publicKey: this.publicKey, authEpoch: this.authEpoch, captchaRequired: true }
  }
  async deriveSessionKey(handle, point) {
    if (handle.startsWith('d-')) {
      const secret = this.pairs.get(handle)
      if (!secret) throw new Error('unknown device')
      return hmacKey(secret)
    }
    const peerPub = await subtle.importKey('raw', unb64u(point), ecdh, false, [])
    const shared = await subtle.deriveBits({ name: 'ECDH', public: peerPub }, this.ecdh.privateKey, 256)
    const derived = await hmac(await hmacKey(shared), ['DIANNOW', '3', 'open', this.host, point, this.authEpoch].join('/'))
    return hmacKey(derived)
  }
  async handleOffer(clientId, packet) {
    this.offerCount++
    const { connectionId, metadata } = packet.payload
    this.offerHandles.push(metadata.handle)
    const rid = connectionId.replace(/^mc_/, '')
    const key = await this.deriveSessionKey(metadata.handle, metadata.point)
    const route = [this.host, clientId, metadata.handle, rid]
    const req = await aesDecrypt(key, 'ask', route, metadata.box)
    assert.equal(req.action, 'negotiate')
    const answerSdp = 'v=0\r\na=fingerprint:sha-256 AA:BB:CC\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\n'
    const answerDigest = hex(await sha256(utf.encode(answerSdp)))
    activeHostSession = { host: this, clientId, handle: metadata.handle, key, answerDigest }
    return { type: 'media', connectionId, sdp: { type: 'answer', sdp: answerSdp } }
  }
  async handleAuth(session, { ticket, box }) {
    const route = [this.host, session.clientId, session.handle, ticket]
    const msg = await aesDecrypt(session.key, 'ask', route, box)
    assert.equal(msg.answer, session.answerDigest)
    let reply
    if (msg.action === 'hello') {
      this.helloCount++
      const nonce = b64u(crypto.getRandomValues(new Uint8Array(24)))
      if (session.handle.startsWith('r-')) {
        const alphabet = 'ABCDEFGHJKLMNPQRSTUVWXYZ'
        const code = Array.from(crypto.getRandomValues(new Uint8Array(4)), n => alphabet[n % alphabet.length]).join('')
        this.lastCode = code
        this.openings.set(nonce, { code })
        reply = { nonce, rounds: 600000, salt: b64u(this.salt), image: b64u(this.png) }
      } else {
        this.openings.set(nonce, { code: '' })
        reply = { nonce }
      }
    } else if (msg.action === 'login') {
      this.authAttempts++
      const opening = this.openings.get(msg.nonce)
      this.openings.delete(msg.nonce)
      const code = String(msg.code || '').trim().toUpperCase()
      let ok = false
      if (opening && code === opening.code && typeof msg.proof === 'string') {
        const mask = await hmac(
          await hmacKey(this.storedKey),
          [scope, 'login', this.host, session.clientId, session.handle, msg.nonce, code].join('|')
        )
        const proof = unb64u(msg.proof)
        if (proof.length === mask.length) {
          const recovered = proof.map((v, i) => v ^ mask[i])
          const candidate = await sha256(recovered)
          ok = hex(candidate) === hex(this.storedKey)
        }
      }
      if (!ok) {
        reply = { error: '验证未通过，请重新登录', retry: 'challenge' }
      } else {
        const secretBytes = crypto.getRandomValues(new Uint8Array(32))
        const handle = 'd-' + hex(await hmac(await hmacKey(secretBytes), 'DIANNOW/2/d')).slice(0, 32)
        this.pairs.set(handle, secretBytes)
        this.loginHandles.push(handle)
        reply = { handle, secret: b64u(secretBytes) }
      }
    } else if (msg.action === 'connect') {
      this.connectHandles.push(session.handle)
      const opening = this.openings.get(msg.nonce)
      this.openings.delete(msg.nonce)
      const ok = Boolean(opening && this.pairs.has(session.handle) && !this.revoked.has(session.handle))
      reply = ok ? { accepted: true } : { accepted: false, error: '本次授权已失效' }
    } else {
      reply = { error: '未知请求' }
    }
    const outBox = await aesEncrypt(session.key, 'reply', route, { ...reply, answer: session.answerDigest })
    return { box: outBox }
  }
}

class FakeWebSocket {
  static OPEN = 1
  constructor(url) {
    this.url = String(url)
    this.clientId = new URL(this.url).searchParams.get('id')
    this.readyState = 1
    counters.wsUrls.push(this.url)
    queueMicrotask(() => {
      if (this.readyState === 1) this.onmessage?.({ data: JSON.stringify({ type: 'OPEN' }) })
    })
  }
  send(raw) {
    counters.wsSent.push(String(raw))
    const packet = JSON.parse(raw)
    if (packet.type === 'OFFER' && activeHost && packet.dst === activeHost.host) {
      activeHost.handleOffer(this.clientId, packet).then(payload => {
        if (this.readyState === 1) {
          this.onmessage?.({ data: JSON.stringify({ type: 'ANSWER', src: activeHost.host, payload }) })
        }
      })
    }
  }
  close() {
    this.readyState = 3
  }
}

class FakeDataChannel {
  constructor(label, peer) {
    this.label = label
    this.peer = peer
    this.readyState = 'connecting'
    this.listeners = new Map()
  }
  addEventListener(type, fn) {
    const list = this.listeners.get(type) || []
    list.push(fn)
    this.listeners.set(type, list)
  }
  openNow() {
    if (this.readyState === 'open') return
    this.readyState = 'open'
    this.onopen?.()
  }
  closeNow() {
    if (this.readyState === 'closed') return
    this.readyState = 'closed'
    this.onclose?.()
    for (const fn of this.listeners.get('close') || []) fn()
  }
  send(raw) {
    if (typeof raw !== 'string') return
    const msg = JSON.parse(raw)
    if (msg.op === 'bye') return
    if (msg.op === 'key' || msg.op === 'pointer') {
      counters.inputSent++
      return
    }
    const reply = (ok, data, error) => queueMicrotask(() => {
      if (this.readyState !== 'open') return
      this.onmessage?.({ data: JSON.stringify(ok ? { id: msg.id, ok: true, data } : { id: msg.id, ok: false, error }) })
    })
    if (msg.op === 'auth') {
      if (authHook?.(this, msg, reply) === true) return
      const session = this.peer.hostSession
      const beforeLogins = session.host.loginHandles.length
      session.host.handleAuth(session, msg).then(data => {
        if (endTrackOnNextLogin && session.host.loginHandles.length > beforeLogins) {
          endTrackOnNextLogin = false
          this.peer.videoTrack.readyState = 'ended'
        }
        reply(true, data)
      }, err => reply(false, null, err.message))
    } else if (msg.op === 'state') {
      if (stateHook?.(this, msg, reply) === true) return
      reply(true, { access: 'control', pending: false, power: { mode: 'deep' }, revision: 1, devices: [] })
    } else if (msg.op === 'rejoin') {
      counters.rejoinCalls++
      const session = this.peer.hostSession
      session.host.handleOffer(session.clientId, msg.offer).then(
        payload => reply(true, payload),
        err => reply(false, null, err.message)
      )
    } else {
      reply(true, {})
    }
  }
}

class FakeRTCPeerConnection {
  constructor() {
    counters.peers++
    this.connectionState = 'new'
    this.iceConnectionState = 'new'
    this.channels = []
    this.videoTrack = { kind: 'video', readyState: 'live', addEventListener() {}, stop() {} }
  }
  addTransceiver(kind) {
    return {
      receiver: { track: kind === 'video' ? this.videoTrack : { kind: 'audio', readyState: 'live' } },
      sender: { replaceTrack: async () => {} }
    }
  }
  createDataChannel(label) {
    const ch = new FakeDataChannel(label, this)
    this.channels.push(ch)
    return ch
  }
  async createOffer() {
    return { type: 'offer', sdp: 'v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\nc=IN IP4 127.0.0.1\r\na=candidate:1 1 udp 1 127.0.0.1 9 typ host\r\n' }
  }
  async setLocalDescription(desc) {
    this.localDescription = desc
    queueMicrotask(() => this.onicecandidate?.({ candidate: null }))
  }
  async setRemoteDescription(desc) {
    this.remoteDescription = desc
    this.hostSession = activeHostSession
    this.connectionState = 'connected'
    this.iceConnectionState = 'connected'
    queueMicrotask(() => {
      for (const ch of this.channels) ch.openNow()
    })
  }
  close() {
    this.connectionState = 'closed'
    this.iceConnectionState = 'closed'
    for (const ch of this.channels) ch.closeNow()
  }
}

// Wire globals before importing production client modules.
const winListeners = new Map()
const docListeners = new Map()
function wireTarget(target, map) {
  target.addEventListener = (type, fn, opts) => {
    const list = map.get(type) || []
    list.push({ fn, once: Boolean(opts?.once) })
    map.set(type, list)
  }
  target.removeEventListener = (type, fn) => {
    const list = map.get(type)
    if (list) map.set(type, list.filter(x => x.fn !== fn))
  }
  target.dispatchEvent = evt => {
    const list = [...(map.get(evt.type) || [])]
    for (const item of list) {
      if (item.once) target.removeEventListener(evt.type, item.fn)
      item.fn(evt)
    }
  }
}

globalThis.window = globalThis
wireTarget(globalThis, winListeners)
globalThis.innerWidth = 1280
globalThis.innerHeight = 720
globalThis.devicePixelRatio = 1
globalThis.matchMedia = q => ({ matches: String(q).includes('prefers-reduced-motion') })
globalThis.ResizeObserver = class { observe() {} disconnect() {} }
globalThis.requestAnimationFrame = fn => setTimeout(() => fn(performance.now()), 0)
globalThis.cancelAnimationFrame = id => clearTimeout(id)
globalThis.location = { href: 'https://example.test/' }
globalThis.isSecureContext = true
globalThis.WebSocket = FakeWebSocket
globalThis.RTCPeerConnection = FakeRTCPeerConnection
globalThis.indexedDB = fakeIndexedDB
globalThis.localStorage = makeStorage('localStorage')
globalThis.sessionStorage = makeStorage('sessionStorage')
globalThis.MediaStream = class { constructor(tracks = []) { this.tracks = tracks } getTracks() { return this.tracks } }
globalThis.document = {
  hidden: false,
  body: rootEl,
  documentElement: docEl,
  fullscreenElement: null,
  webkitFullscreenElement: null,
  querySelector: sel => rootEl.querySelector(sel),
  querySelectorAll: sel => rootEl.querySelectorAll(sel),
  getElementById: id => rootEl.find(el => el.id === id),
  createElement: tag => new FakeElement(tag),
  createElementNS: (_ns, tag) => new FakeElement(tag)
}
wireTarget(globalThis.document, docListeners)
Object.defineProperty(globalThis, 'navigator', {
  configurable: true,
  value: {
    userAgent: 'Mozilla/5.0 (Windows NT 10.0)',
    maxTouchPoints: 0,
    onLine: true,
    mediaDevices: {
      getUserMedia: async () => { counters.mic++; throw new Error('unexpected getUserMedia') }
    }
  }
})
globalThis.fetch = async url => {
  counters.fetch.push(String(url))
  assert.equal(String(url), './wifi/host-directory.json', 'unexpected fetch URL: ' + url)
  return { ok: true, json: async () => activeHost.directoryRecord() }
}
const origConsole = { log: console.log, warn: console.warn, error: console.error }
for (const level of ['log', 'warn', 'error']) {
  console[level] = (...args) => counters.logs.push(args.map(String).join(' '))
}

const { Link } = await import('../client/session.js')
const { Popups } = await import('../client/panels.js')
const { Studio } = await import('../client/main.js')

const popups = new Popups()
const linkOptions = { sound: false, mic: false, movie: false, profile: () => ({ tier: '1080', hz: 60, explicit: false }) }
const screen = { play: async () => {}, pause() {}, srcObject: null }
const audio = { play: async () => {}, pause() {}, srcObject: null }

function makeLink(loginObj) {
  return new Link(screen, audio, () => {}, loginObj, linkOptions)
}
function studioLogin() {
  return {
    password: (warning, signal) => popups.preLogin(warning, signal),
    captcha: (...args) => popups.login(...args)
  }
}
async function waitUntil(pred, label, ms = 4000) {
  const end = Date.now() + ms
  while (Date.now() < end) {
    if (pred()) return
    await new Promise(r => setTimeout(r, 10))
  }
  throw new Error('Timed out waiting for: ' + label)
}
const modalPassword = () => dialogContentEl.find(el => el.tagName === 'INPUT' && el.name === 'password')
const modalCode = () => dialogContentEl.find(el => el.tagName === 'INPUT' && el.name === 'code')
const modalSubmit = () => dialogContentEl.find(el => el.tagName === 'BUTTON' && el.type === 'submit')
const modalButton = label => dialogContentEl.find(el => el.tagName === 'BUTTON' && el.getAttribute('aria-label') === label)
const modalCaptchaBtn = () => dialogContentEl.find(el => el.tagName === 'BUTTON' && el.className.includes('captcha'))
const modalCaptchaImg = () => dialogContentEl.find(el => el.tagName === 'IMG')
const modalHint = () => dialogContentEl.find(el => el.tagName === 'P')

const allTestPasswords = []
const makeSecretPassword = tag => {
  const pwd = 'TestPwd-' + tag + '-' + hex(crypto.getRandomValues(new Uint8Array(6)))
  allTestPasswords.push(pwd)
  return pwd
}

function resetCounts() {
  counters.fetch.length = 0
  counters.wsUrls.length = 0
  counters.wsSent.length = 0
  counters.peers = 0
  counters.mic = 0
  counters.rejoinCalls = 0
  counters.inputSent = 0
}

function mountStudioDom() {
  winListeners.clear()
  docListeners.clear()
  document.hidden = false
  rootEl.className = ''
  rootEl.dataset = {}
  rootEl.replaceChildren()
  modalEl.listeners.clear()
  modalEl.open = false
  dialogContentEl.replaceChildren()
  const el = (tag, id, ...kids) => {
    const n = new FakeElement(tag, id)
    n.append(...kids)
    return n
  }
  rootEl.append(
    el('div', 'switcher'),
    el('div', 'headerTools', el('button', 'health', el('i', ''), el('span', '', '连接中'))),
    el('nav', 'left'),
    el('section', 'stage', el('video', 'screen'), el('div', 'pointer')),
    el('nav', 'right'),
    el('div', 'keyboard'),
    el('span', 'viewTitle'),
    el('small', 'dimension'),
    el('span', 'currentQuality'),
    el('span', 'frameRate'),
    el('span', 'latency'),
    el('section', 'connect',
      el('h1', 'connectionTitle'),
      el('div', 'progressRow', el('div', 'bar', el('i', '')), el('b', 'percent')),
      el('p', 'phase'),
      el('div', 'recovery')
    ),
    el('aside', 'float'),
    el('audio', 'sound'),
    el('div', 'shade'),
    el('aside', 'drawer', el('h2', 'panelTitle'), el('div', 'panelTools'), el('section', 'panel')),
    modalEl,
    el('div', 'toast'),
    el('div', 'cues'),
    el('input', 'chooser'),
    el('input', 'music')
  )
}

try {
  // --- 2. Unpaired browser: zero signaling before password, empty blocked, cancel ---
  {
    const pwd = makeSecretPassword('cancel')
    activeHost = await new FakeHost(pwd).init()
    idbMode = 'ok'
    idbStore.clear()
    resetCounts()

    const link = makeLink(studioLogin())
    const run = link.connect(false)
    await waitUntil(() => modalEl.open && modalPassword(), 'pre-password modal')

    assert.deepEqual(counters.fetch, ['./wifi/host-directory.json'])
    assert.equal(counters.wsUrls.length, 0, 'WebSocket opened before password')
    assert.equal(counters.peers, 0, 'RTCPeerConnection created before password')
    assert.equal(counters.mic, 0, 'microphone requested before password')
    assert.equal(activeHost.offerCount, 0)
    assert.equal(modalCode(), null, 'captcha shown before password')
    assert.equal(modalCaptchaImg(), null)

    // Empty and whitespace-only passwords must be rejected locally with zero signaling.
    modalPassword().value = ''
    modalSubmit().click()
    assert.equal(modalEl.open, true)
    assert.equal(modalHint().textContent, '请输入远控密码')
    assert.equal(counters.wsUrls.length, 0)
    assert.equal(counters.peers, 0)

    modalPassword().value = '   '
    modalSubmit().click()
    assert.equal(modalEl.open, true)
    assert.equal(modalHint().textContent, '请输入远控密码')
    assert.equal(counters.wsUrls.length, 0)
    assert.equal(counters.peers, 0)

    // Type a password then click Cancel -> input wiped, zero signaling, cancelledByUser.
    const pwdInput = modalPassword()
    pwdInput.value = pwd
    modalButton('取消').click()
    const err = await run.then(() => null, e => e)
    assert(err && err.name === 'AbortError' && err.cancelledByUser === true)
    assert.equal(pwdInput.value, '', 'password input not cleared on cancel')
    assert.equal(modalEl.open, false)
    assert.equal(counters.wsUrls.length, 0)
    assert.equal(counters.peers, 0)
    assert.equal(counters.mic, 0)
    link.close()
  }

  // --- 3. Unreadable storage triggers pre-password with zero signaling ---
  for (const mode of ['throw', 'error']) {
    const pwd = makeSecretPassword('idb-' + mode)
    activeHost = await new FakeHost(pwd).init()
    idbMode = mode
    resetCounts()

    const link = makeLink(studioLogin())
    const run = link.connect(false)
    await waitUntil(() => modalEl.open && modalPassword(), 'unreadable storage modal (' + mode + ')')
    assert.equal(counters.wsUrls.length, 0, 'WebSocket opened when storage unreadable')
    assert.equal(counters.peers, 0, 'RTCPeerConnection opened when storage unreadable')
    // Cancel via dialog Escape / cancel event.
    modalEl.dispatchEvent({ type: 'cancel', preventDefault() {} })
    const err = await run.then(() => null, e => e)
    assert(err && err.cancelledByUser === true)
    assert.equal(counters.wsUrls.length, 0)
    assert.equal(counters.peers, 0)
    link.close()
  }

  // --- 3b. Cold already-paired browser (reads IndexedDB directly, zero modals) ---
  {
    const coldHost = await new FakeHost(makeSecretPassword('cold-paired')).init()
    const secretBytes = crypto.getRandomValues(new Uint8Array(32))
    const handle = 'd-' + hex(await hmac(await hmacKey(secretBytes), 'DIANNOW/2/d')).slice(0, 32)
    coldHost.pairs.set(handle, secretBytes)
    const key = await hmacKey(secretBytes)
    idbMode = 'ok'
    idbStore.clear()
    idbStore.set('access', { host: coldHost.host, authEpoch: coldHost.authEpoch, handle, key })
    activeHost = coldHost
    const readsBefore = idbReads
    resetCounts()

    let prompted = 0
    const link = makeLink({
      password: () => { prompted++; throw new Error('unexpected pre-password on cold paired browser') },
      captcha: () => { prompted++; throw new Error('unexpected captcha on cold paired browser') }
    })
    await link.connect(false)
    assert.equal(link.authorized, true)
    assert.equal(prompted, 0)
    assert(idbReads > readsBefore, 'expected cold paired browser to read IndexedDB')
    assert.equal(counters.wsUrls.length, 1)
    assert.equal(counters.peers, 1)
    assert.equal(counters.mic, 0)
    link.close()
  }

  // --- 4. Normal initial flow: password once -> captcha & refresh -> bind ---
  const pairedHost = await new FakeHost(makeSecretPassword('normal')).init()
  {
    activeHost = pairedHost
    idbMode = 'ok'
    idbStore.clear()
    resetCounts()

    const link = makeLink(studioLogin())
    const run = link.connect(false)
    await waitUntil(() => modalEl.open && modalPassword(), 'normal flow pre-password')
    assert.equal(counters.wsUrls.length, 0)
    assert.equal(counters.peers, 0)

    const pwdInput = modalPassword()
    pwdInput.value = pairedHost.password
    modalSubmit().click()
    assert.equal(pwdInput.value, '', 'DOM password input must be cleared on submit')

    // Now secure channel establishes and Dialog 2 opens WITHOUT password input.
    await waitUntil(() => modalEl.open && modalCode(), 'captcha modal')
    assert.equal(counters.wsUrls.length, 1)
    assert.equal(counters.peers, 1)
    assert.equal(pairedHost.offerCount, 1)
    assert.equal(pairedHost.helloCount, 1)
    assert.equal(modalPassword(), null, 'initial normal flow must not ask for password again')
    assert(modalButton('重新输入密码'), 're-enter button missing')
    assert(modalButton('取消'), 'cancel button missing')

    // Refresh captcha without re-entering password.
    const firstSrc = modalCaptchaImg().src
    const firstCode = pairedHost.lastCode
    modalCode().value = 'AAAA'
    modalCaptchaBtn().click()
    await waitUntil(() => pairedHost.helloCount === 2 && modalCaptchaImg().src !== firstSrc, 'captcha refresh')
    assert.equal(modalCode().value, '', 'code input must clear after captcha refresh')
    assert.equal(modalPassword(), null, 'captcha refresh must not ask for password again')

    // Submit refreshed 4-letter captcha code.
    modalCode().value = pairedHost.lastCode.toLowerCase()
    modalSubmit().click()
    await run
    assert.equal(link.authorized, true)
    assert.equal(pairedHost.pairs.size, 1)
    assert(idbStore.has('access'), 'device pairing must be stored in IndexedDB')
    assert.equal(idbStore.get('access').host, pairedHost.host)
    assert.equal(idbStore.get('access').authEpoch, pairedHost.authEpoch)
    assert.match(idbStore.get('access').handle, /^d-[a-f0-9]{32}$/)
    assert.equal(counters.mic, 0)

    // --- 5. Already-paired direct connect + same-page quick reconnect + auto-recovery ---
    // 5a. Same-page quick reconnect (handoff + direct rejoin) without any modal.
    resetCounts()
    const handoff = link.close(true, true)
    assert(handoff, 'expected live handoff from authorized link')
    let modalShown = 0
    const noPrompt = {
      password: () => { modalShown++; throw new Error('unexpected pre-password on paired browser') },
      captcha: () => { modalShown++; throw new Error('unexpected captcha on paired browser') }
    }
    const quick = makeLink(noPrompt)
    await quick.connect(false, handoff)
    assert.equal(quick.authorized, true)
    assert.equal(modalShown, 0)
    assert.equal(counters.wsUrls.length, 0, 'same-page handoff should reuse existing WebSocket')
    assert.equal(counters.rejoinCalls, 1, 'same-page handoff should use direct rejoin')
    assert.equal(counters.peers, 1)

    // 5b. Auto-recovery after disconnect (no handoff) still connects directly without modal.
    quick.close()
    resetCounts()
    const recovered = makeLink(noPrompt)
    await recovered.connect(false)
    assert.equal(recovered.authorized, true)
    assert.equal(modalShown, 0)
    assert.equal(counters.wsUrls.length, 1)
    assert.equal(counters.peers, 1)
    recovered.close()

    // 5c. Forced re-pairing (even with valid stored pairing & handoff) requires pre-password with zero signaling.
    resetCounts()
    let handoffClosed = false
    const forced = makeLink(studioLogin())
    const forcedRun = forced.connect(true, { close() { handoffClosed = true }, take() { return null } })
    await waitUntil(() => modalEl.open && modalPassword(), 'forced re-pairing pre-password')
    assert.equal(handoffClosed, true, 'stale handoff must be closed before forced re-pairing')
    assert.equal(counters.wsUrls.length, 0)
    assert.equal(counters.peers, 0)
    modalButton('取消').click()
    const forcedErr = await forcedRun.then(() => null, e => e)
    assert(forcedErr && forcedErr.cancelledByUser === true)
    assert.equal(counters.wsUrls.length, 0)
    assert.equal(counters.peers, 0)
    forced.close()

    // 5d. authEpoch mismatch triggers pre-password with zero signaling.
    const savedEpoch = pairedHost.authEpoch
    pairedHost.authEpoch = hex(crypto.getRandomValues(new Uint8Array(16)))
    resetCounts()
    const epochLink = makeLink(studioLogin())
    const epochRun = epochLink.connect(false)
    await waitUntil(() => modalEl.open && modalPassword(), 'authEpoch mismatch pre-password')
    assert.equal(counters.wsUrls.length, 0)
    assert.equal(counters.peers, 0)
    modalButton('取消').click()
    await assert.rejects(epochRun, e => e.cancelledByUser === true)
    epochLink.close()
    pairedHost.authEpoch = savedEpoch

    // 5e. Host mismatch triggers pre-password with zero signaling.
    const otherHost = await new FakeHost(makeSecretPassword('other-host')).init()
    activeHost = otherHost
    resetCounts()
    const hostLink = makeLink(studioLogin())
    const hostRun = hostLink.connect(false)
    await waitUntil(() => modalEl.open && modalPassword(), 'host mismatch pre-password')
    assert.equal(counters.wsUrls.length, 0)
    assert.equal(counters.peers, 0)
    modalButton('取消').click()
    await assert.rejects(hostRun, e => e.cancelledByUser === true)
    hostLink.close()
  }

  // --- 6. Wrong password fails, clears transient password, and requires re-entry ---
  {
    const rightPwd = makeSecretPassword('right')
    const wrongPwd1 = makeSecretPassword('wrong1')
    const wrongPwd2 = makeSecretPassword('wrong2')
    activeHost = await new FakeHost(rightPwd).init()
    idbMode = 'ok'
    resetCounts()

    const link = makeLink(studioLogin())
    const run = link.connect(false)
    await waitUntil(() => modalEl.open && modalPassword(), 'wrong-pwd step 1')
    assert.equal(counters.wsUrls.length, 0)
    modalPassword().value = wrongPwd1
    modalSubmit().click()

    await waitUntil(() => modalEl.open && modalCode(), 'wrong-pwd step 2')
    assert.equal(modalPassword(), null)
    modalCode().value = activeHost.lastCode
    modalSubmit().click()

    // Host rejects wrong password -> password cleared -> retry modal shows warning + empty password input.
    await waitUntil(() => modalEl.open && modalPassword() && modalHint().textContent === '验证未通过，请重新登录', 'wrong-pwd rejection')
    assert.equal(link.authorized, undefined)
    assert.equal(activeHost.pairs.size, 0)
    assert.equal(modalPassword().value, '', 'failed password must be cleared')
    assert.equal(modalButton('重新输入密码'), null, 'no redundant re-enter button once password input is visible')

    // Second wrong password must also fail.
    modalPassword().value = wrongPwd2
    modalCode().value = activeHost.lastCode
    const beforeAttempts = activeHost.authAttempts
    modalSubmit().click()
    await waitUntil(() => activeHost.authAttempts > beforeAttempts && modalEl.open && modalPassword(), 'second wrong-pwd rejection')
    assert.equal(activeHost.pairs.size, 0)
    assert.equal(modalPassword().value, '')

    // Now correct password + fresh captcha succeeds.
    modalPassword().value = rightPwd
    modalCode().value = activeHost.lastCode
    modalSubmit().click()
    await run
    assert.equal(link.authorized, true)
    assert.equal(activeHost.pairs.size, 1)
    link.close()
  }

  // --- 7. Re-enter password button & Cancel in Dialog 2 ---
  {
    const rightPwd = makeSecretPassword('reenter-right')
    const wrongPwd = makeSecretPassword('reenter-wrong')
    activeHost = await new FakeHost(rightPwd).init()
    idbMode = 'ok'
    resetCounts()

    const link = makeLink(studioLogin())
    const run = link.connect(false)
    await waitUntil(() => modalEl.open && modalPassword(), 'reenter step 1')
    modalPassword().value = wrongPwd
    modalSubmit().click()

    await waitUntil(() => modalEl.open && modalCode(), 'reenter step 2')
    assert.equal(modalPassword(), null)
    modalButton('重新输入密码').click()
    assert(modalPassword(), 'clicking re-enter must show password input')
    assert.equal(modalPassword().value, '', 're-enter password input must be empty')
    assert.equal(focusedEl, modalPassword())
    assert.equal(modalButton('重新输入密码'), null)

    modalPassword().value = rightPwd
    modalCode().value = activeHost.lastCode
    modalSubmit().click()
    await run
    assert.equal(link.authorized, true)
    link.close()

    // Cancel during Dialog 2 clears transient password and closes connection.
    const cancelHost = await new FakeHost(makeSecretPassword('cancel-step2')).init()
    activeHost = cancelHost
    const link2 = makeLink(studioLogin())
    const run2 = link2.connect(false)
    await waitUntil(() => modalEl.open && modalPassword(), 'cancel-step2 step 1')
    modalPassword().value = cancelHost.password
    modalSubmit().click()
    await waitUntil(() => modalEl.open && modalCode(), 'cancel-step2 step 2')
    modalButton('取消').click()
    const err2 = await run2.then(() => null, e => e)
    assert(err2 && err2.cancelledByUser === true)
    assert.equal(link2.clearSecret, null)
    assert.equal(cancelHost.pairs.size, 0)
    link2.close()
  }

  // --- 8. Disconnect clears transient password ---
  {
    const discHost = await new FakeHost(makeSecretPassword('disconnect')).init()
    activeHost = discHost
    idbMode = 'ok'
    let observedState = null
    const link = makeLink({
      password: () => discHost.password,
      captcha: (_q, _w, signal, _refresh, state) => {
        observedState = state
        return new Promise((_, reject) => {
          signal.addEventListener('abort', () => reject(new DOMException('已取消', 'AbortError')), { once: true })
        })
      }
    })
    const run = link.connect(false)
    await waitUntil(() => observedState !== null, 'disconnect test reached captcha')
    assert.equal(observedState.hasPassword, true)
    let clearCalled = false
    const origClear = link.clearSecret
    link.clearSecret = () => { clearCalled = true; origClear() }
    link.close()
    assert.equal(clearCalled, true, 'disconnect must clear transient password immediately')
    await assert.rejects(run, e => e.name === 'AbortError')
    assert.equal(link.clearSecret, null)
  }

  // --- 8b. Studio forced re-pairing lifecycle: pre-auth never reuses old auth;
  // post-auth track-closed / pre-state disconnect / pre-state timeout immediately
  // end forcing, clear preWarning, keep controls locked, and reuse new auth on retry ---
  {
    const pwd = makeSecretPassword('studio-forced')
    const studioHost = await new FakeHost(pwd).init()
    activeHost = studioHost
    idbMode = 'ok'
    idbStore.clear()
    resetCounts()
    mountStudioDom()

    const studio = new Studio()
    try {
      // Initial pairing through Studio to establish an existing valid pairing (oldHandle).
      await waitUntil(() => modalEl.open && modalPassword(), 'studio initial pre-password')
      modalPassword().value = pwd
      modalSubmit().click()
      await waitUntil(() => modalEl.open && modalCode(), 'studio initial captcha')
      modalCode().value = studioHost.lastCode
      modalSubmit().click()
      await waitUntil(() => studio.link?.authorized && studio.host?.power?.mode === 'deep', 'studio initial paired')
      const oldHandle = idbStore.get('access')?.handle
      assert.match(oldHandle || '', /^d-[a-f0-9]{32}$/)
      assert.equal(studio.forcing, false)
      assert.equal(studio.preWarning, '')

      // Case A: Forced re-pairing fails BEFORE portal.authenticate succeeds ->
      // forcing MUST stay true, stale/inactive link cannot clear forcing, and retry MUST NOT reuse oldHandle.
      const offersBeforeA = studioHost.offerHandles.length
      const connectsBeforeA = studioHost.connectHandles.length
      let droppedPreAuth = false
      authHook = ch => {
        if (!droppedPreAuth) {
          droppedPreAuth = true
          queueMicrotask(() => ch.closeNow())
          return true
        }
        return false
      }
      resetCounts()
      studio.reconnect(true)
      assert.equal(studio.forcing, true)
      await waitUntil(() => modalEl.open && modalPassword(), 'studio forced pre-auth modal 1')
      assert.equal(counters.wsUrls.length, 0, 'forced re-pairing must not signal before password')
      assert.equal(counters.peers, 0)
      const failingLink = studio.link
      modalPassword().value = pwd
      modalSubmit().click()

      // Control channel drops during auth before portal.authenticate completes.
      await waitUntil(() => droppedPreAuth && studio.link !== failingLink, 'studio pre-auth drop handled')
      assert.equal(failingLink.authenticated, undefined, 'failed link must not be marked authenticated')
      assert.equal(studio.forcing, true, 'forcing must remain true before auth succeeds')
      if (!studio.link) {
        assert.equal(studio.preWarning, '控制通道已断开', 'preWarning should carry pre-auth failure reason')
        studio.handle('authenticated')
        assert.equal(studio.forcing, true, 'inactive/missing link must not clear forcing')
        assert.equal(studio.preWarning, '控制通道已断开', 'inactive/missing link must not clear preWarning')
      }
      assert.equal(studio.online, false)
      assert.notEqual(document.body.dataset.state, 'ready')

      // Stale/closed Link emitting authenticated must NOT clear forcing or preWarning.
      failingLink.emit('authenticated')
      assert.equal(studio.forcing, true, 'stale link must not clear forcing')

      // Automatic retry must still require password (showing preWarning) and MUST NOT reuse oldHandle.
      authHook = null
      const wsBeforeARetry = counters.wsUrls.length
      const peersBeforeARetry = counters.peers
      await waitUntil(() => modalEl.open && modalPassword(), 'studio forced pre-auth retry modal')
      assert.equal(studio.forcing, true)
      assert.equal(modalHint().textContent, '控制通道已断开')
      assert.equal(counters.wsUrls.length, wsBeforeARetry, 'retry before auth success must not signal before password')
      assert.equal(counters.peers, peersBeforeARetry)
      assert.deepEqual(
        studioHost.connectHandles.slice(connectsBeforeA), [],
        'old authorization must not be reused before forced auth succeeds'
      )
      assert(
        studioHost.offerHandles.slice(offersBeforeA).every(h => h.startsWith('r-')),
        'forced re-pairing before auth success must never offer old device handle'
      )

      // Case B: Complete forced re-pairing auth, pause BEFORE first state returns ->
      // verify forcing & preWarning cleared immediately, controls stay locked & not connected,
      // then disconnect BEFORE first state returns -> automatic retry reuses newHandle with zero modals.
      let pausedStateCh = null
      stateHook = ch => {
        if (!pausedStateCh) {
          pausedStateCh = ch
          return true
        }
        return false
      }
      modalPassword().value = pwd
      modalSubmit().click()
      await waitUntil(() => modalEl.open && modalCode(), 'studio forced captcha B')
      modalCode().value = studioHost.lastCode
      modalSubmit().click()

      await waitUntil(() => pausedStateCh !== null, 'studio waiting for first state after forced auth')
      const newHandleB = idbStore.get('access')?.handle
      assert.match(newHandleB || '', /^d-[a-f0-9]{32}$/)
      assert.notEqual(newHandleB, oldHandle, 'forced re-pairing must produce a new handle')
      assert.equal(studio.forcing, false, 'forcing must end immediately after auth succeeds before state')
      assert.equal(studio.preWarning, '', 'preWarning must be cleared immediately after auth succeeds')
      assert.equal(studio.online, false, 'must not show online before state/frame')
      assert.equal(document.body.dataset.state, 'connecting', 'dataset.state must remain connecting before state')
      assert.equal(document.querySelector('#health span').textContent, '连接中', 'health label must not show connected early')
      assert.equal(studio.access, 'locked', 'access must stay locked before state')
      assert.equal(studio.link.permission, 'locked', 'link permission must stay locked before state')
      assert.equal(studio.link.hold, true, 'link hold must remain true before view')
      for (const toolId of ['desktop', 'windows', 'power', 'quality', 'keys']) {
        for (const btn of studio.buttons[toolId]) {
          assert.equal(btn.disabled, true, 'control button ' + toolId + ' must stay disabled before state')
        }
      }
      assert.equal(studio.keys.allow(), false, 'keyboard input must stay blocked before state')
      counters.inputSent = 0
      studio.link.input('key', { do: 'down', code: 'KeyA' })
      assert.equal(counters.inputSent, 0, 'link.input must not send before control access is granted')

      // Now disconnect BEFORE first state returns!
      let unexpectedModal = false
      const origPreLogin = studio.popups.preLogin.bind(studio.popups)
      const origLogin = studio.popups.login.bind(studio.popups)
      studio.popups.preLogin = (...args) => { unexpectedModal = true; return origPreLogin(...args) }
      studio.popups.login = (...args) => { unexpectedModal = true; return origLogin(...args) }
      const connectsBeforeBRetry = studioHost.connectHandles.length
      stateHook = null
      const preDisconnectLink = studio.link
      pausedStateCh.closeNow()

      await waitUntil(
        () => studio.link && studio.link !== preDisconnectLink && studio.link.authorized && studio.host?.power?.mode === 'deep',
        'studio auto-retry after pre-state disconnect'
      )
      assert.equal(unexpectedModal, false, 'retry after forced auth succeeded must not prompt for password or captcha')
      assert.equal(studio.forcing, false)
      assert.equal(studio.preWarning, '')
      assert.deepEqual(
        studioHost.connectHandles.slice(connectsBeforeBRetry), [newHandleB],
        'retry after pre-state disconnect must reuse the new authorization'
      )
      studio.popups.preLogin = origPreLogin
      studio.popups.login = origLogin

      // Case C: Forced re-pairing succeeds, then video track is already ended before media check ->
      // forcing & preWarning clear immediately, failed link is NOT authorized/ready,
      // and automatic retry reuses the new pairing with zero modals.
      endTrackOnNextLogin = true
      studio.reconnect(true)
      await waitUntil(() => modalEl.open && modalPassword(), 'studio forced pre-password C')
      modalPassword().value = pwd
      modalSubmit().click()
      await waitUntil(() => modalEl.open && modalCode(), 'studio forced captcha C')
      const trackFailLink = studio.link
      const connectsBeforeCRetry = studioHost.connectHandles.length
      modalCode().value = studioHost.lastCode
      modalSubmit().click()
      unexpectedModal = false
      studio.popups.preLogin = (...args) => { unexpectedModal = true; return origPreLogin(...args) }
      studio.popups.login = (...args) => { unexpectedModal = true; return origLogin(...args) }

      await waitUntil(() => studio.link !== trackFailLink, 'studio track-ended failure handled')
      const newHandleC = idbStore.get('access')?.handle
      assert.notEqual(newHandleC, newHandleB)
      assert.equal(trackFailLink.authenticated, true)
      assert.equal(trackFailLink.authorized, undefined, 'track-ended link must not be marked authorized')
      assert.equal(trackFailLink.ready, false)
      assert.equal(studio.forcing, false, 'forcing must be cleared even when media track is ended')
      assert.equal(studio.preWarning, '', 'preWarning must not be polluted after auth succeeded')
      assert.equal(studio.online, false)

      await waitUntil(
        () => studio.link && studio.link !== trackFailLink && studio.link.authorized && studio.host?.power?.mode === 'deep',
        'studio auto-retry after track-ended'
      )
      assert.equal(unexpectedModal, false, 'retry after track-ended post-auth must not prompt again')
      assert.deepEqual(
        studioHost.connectHandles.slice(connectsBeforeCRetry), [newHandleC],
        'retry after track-ended post-auth must reuse new authorization'
      )
      studio.popups.preLogin = origPreLogin
      studio.popups.login = origLogin

      // Case D: Forced re-pairing succeeds, then first state call times out / fails ->
      // automatic retry reuses new authorization with zero modals.
      let timedOutState = false
      stateHook = (_ch, _msg, reply) => {
        if (!timedOutState) {
          timedOutState = true
          reply(false, null, '主机响应超时')
          return true
        }
        return false
      }
      studio.reconnect(true)
      await waitUntil(() => modalEl.open && modalPassword(), 'studio forced pre-password D')
      modalPassword().value = pwd
      modalSubmit().click()
      await waitUntil(() => modalEl.open && modalCode(), 'studio forced captcha D')
      const timeoutLink = studio.link
      const connectsBeforeDRetry = studioHost.connectHandles.length
      modalCode().value = studioHost.lastCode
      modalSubmit().click()
      unexpectedModal = false
      studio.popups.preLogin = (...args) => { unexpectedModal = true; return origPreLogin(...args) }
      studio.popups.login = (...args) => { unexpectedModal = true; return origLogin(...args) }

      await waitUntil(
        () => timedOutState && studio.link && studio.link !== timeoutLink && studio.link.authorized && studio.host?.power?.mode === 'deep',
        'studio auto-retry after pre-state timeout'
      )
      const newHandleD = idbStore.get('access')?.handle
      assert.notEqual(newHandleD, newHandleC)
      assert.equal(studio.forcing, false)
      assert.equal(studio.preWarning, '')
      assert.equal(unexpectedModal, false, 'retry after pre-state timeout must not prompt again')
      assert.deepEqual(
        studioHost.connectHandles.slice(connectsBeforeDRetry), [newHandleD],
        'retry after pre-state timeout must reuse new authorization'
      )
      stateHook = null
      studio.popups.preLogin = origPreLogin
      studio.popups.login = origLogin

      // Case E: Revoked authorization (needsPairing) triggers forced re-pairing,
      // and user cancel stops cleanly without auto-retry.
      studioHost.revoked.add(newHandleD)
      studio.reconnect(false)
      await waitUntil(() => modalEl.open && modalPassword(), 'studio revoked auth transitions to forced re-pairing')
      assert.equal(studio.forcing, true, 'revoked auth must enter forcing mode')
      modalButton('取消').click()
      await waitUntil(() => studio.manual === true && !modalEl.open, 'studio cancel stops cleanly')
      assert.equal(studio.forcing, false)
      assert.equal(studio.preWarning, '')
    } finally {
      authHook = null
      stateHook = null
      endTrackOnNextLogin = false
      studio.stop('done', '')
      clearTimeout(studio.toastHide)
    }
  }

  // --- 9. Zero password leakage audit ---
  const serialized = [
    ...counters.fetch,
    ...counters.wsUrls,
    ...counters.wsSent,
    ...counters.logs,
    ...storageWrites.map(x => JSON.stringify(x)),
    ...idbWrites.map(([k, v]) => k + ':' + JSON.stringify(v, (_key, val) => (val?.type === 'secret' ? '[CryptoKey]' : val)))
  ].join('\n')
  for (const secret of allTestPasswords) {
    assert(!serialized.includes(secret), 'password leaked into network, storage or logs')
  }

  origConsole.log('PASS: zero pre-signaling, cancel, unreadable storage, captcha & refresh, re-enter, wrong password rejection, disconnect wipe, already-paired direct connect, quick reconnect and zero leakage')
} finally {
  Object.assign(console, origConsole)
}
