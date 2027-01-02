/** Offline, reproducible Node tests for cellular post-answer direct-connect retries:
 * first-attempt fast path, late cellular UDP public candidates (>1180ms or after first),
 * bounded no-candidate exit, same-page reload short-term flag, cleanup on success,
 * distinct error/progress stages without address/key leaks, no duplicate requests/timers,
 * no media misclassification, and zero pre-authorization signaling. */
import assert from 'node:assert/strict'

const utf = new TextEncoder()
const dec = new TextDecoder()
const subtle = crypto.subtle
const scope = 'DiannowPro/1'
const ecdh = { name: 'ECDH', namedCurve: 'P-256' }

const hex = bytes => Array.from(new Uint8Array(bytes), x => x.toString(16).padStart(2, '0')).join('')
const b64u = bytes => Buffer.from(new Uint8Array(bytes)).toString('base64url')
const unb64u = str => new Uint8Array(Buffer.from(str, 'base64url'))
const hmacKey = bytes => subtle.importKey('raw', bytes, { name: 'HMAC', hash: 'SHA-256' }, false, ['sign'])
const hmac = async (key, msg) => new Uint8Array(await subtle.sign('HMAC', key, utf.encode(msg)))
const sha256 = async bytes => new Uint8Array(await subtle.digest('SHA-256', bytes))
const sleep = ms => new Promise(r => setTimeout(r, ms))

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
  focus() {}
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

function makeStorage() {
  const map = new Map()
  return {
    _map: map,
    throwAll: false,
    getItem(k) {
      if (this.throwAll) throw new Error('storage blocked')
      return map.get(k) ?? null
    },
    setItem(k, v) {
      if (this.throwAll) throw new Error('storage blocked')
      map.set(String(k), String(v))
    },
    removeItem(k) {
      if (this.throwAll) throw new Error('storage blocked')
      map.delete(String(k))
    },
    clear() { map.clear() }
  }
}

const idbStore = new Map()
const fakeIndexedDB = {
  open() {
    const req = { result: null, error: null }
    queueMicrotask(() => {
      const db = {
        objectStoreNames: { contains: () => true },
        createObjectStore() {},
        close() {},
        transaction(_store, mode) {
          const tx = {}
          const store = {
            get(key) {
              const op = { result: idbStore.get(key) }
              queueMicrotask(() => tx.oncomplete?.())
              return op
            },
            put(value, key) {
              if (mode !== 'readwrite') throw new Error('readonly')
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

const counters = {
  fetch: [],
  wsUrls: [],
  offers: [],
  peers: [],
  mic: 0,
  logs: []
}

let activeHost = null
let activeHostSession = null
let peerScenario = () => ({})
let wsScenario = () => ({})

class FakeHost {
  constructor(password) {
    this.password = password
    this.host = 'dn24-' + hex(crypto.getRandomValues(new Uint8Array(16)))
    this.authEpoch = hex(crypto.getRandomValues(new Uint8Array(16)))
    this.salt = crypto.getRandomValues(new Uint8Array(24))
    this.pairs = new Map()
    this.openings = new Map()
    this.lastCode = ''
    this.receivedCandidates = []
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
  async seedPairedDevice() {
    const secretBytes = crypto.getRandomValues(new Uint8Array(32))
    const handle = 'd-' + hex(await hmac(await hmacKey(secretBytes), 'DIANNOW/2/d')).slice(0, 32)
    this.pairs.set(handle, secretBytes)
    const key = await hmacKey(secretBytes)
    idbStore.set('access', { host: this.host, authEpoch: this.authEpoch, handle, key })
    return { handle, key }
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
    const shared = await subtle.deriveBits({ name: ecdh.name, public: peerPub }, this.ecdh.privateKey, 256)
    const derived = await hmac(await hmacKey(shared), ['DIANNOW', '3', 'open', this.host, point, this.authEpoch].join('/'))
    return hmacKey(derived)
  }
  async handleOffer(clientId, packet) {
    const { connectionId, metadata } = packet.payload
    const rid = connectionId.replace(/^mc_/, '')
    const key = await this.deriveSessionKey(metadata.handle, metadata.point)
    const route = [this.host, clientId, metadata.handle, rid]
    const req = await aesDecrypt(key, 'ask', route, metadata.box)
    assert.equal(req.action, 'negotiate')
    this.receivedCandidates.push(req.candidates.map(([, line]) => line))
    const answerSdp = 'v=0\r\na=fingerprint:sha-256 AA:BB:CC\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\n'
    const answerDigest = hex(await sha256(utf.encode(answerSdp)))
    activeHostSession = { host: this, clientId, handle: metadata.handle, key, answerDigest, candidates: req.candidates }
    return { type: 'media', connectionId, sdp: { type: 'answer', sdp: answerSdp } }
  }
  async handleAuth(session, { ticket, box }) {
    const route = [this.host, session.clientId, session.handle, ticket]
    const msg = await aesDecrypt(session.key, 'ask', route, box)
    assert.equal(msg.answer, session.answerDigest)
    let reply
    if (msg.action === 'hello') {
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
          ok = hex(await sha256(recovered)) === hex(this.storedKey)
        }
      }
      if (!ok) reply = { error: '验证未通过，请重新登录', retry: 'challenge' }
      else {
        const secretBytes = crypto.getRandomValues(new Uint8Array(32))
        const handle = 'd-' + hex(await hmac(await hmacKey(secretBytes), 'DIANNOW/2/d')).slice(0, 32)
        this.pairs.set(handle, secretBytes)
        reply = { handle, secret: b64u(secretBytes) }
      }
    } else if (msg.action === 'connect') {
      const opening = this.openings.get(msg.nonce)
      this.openings.delete(msg.nonce)
      reply = opening && this.pairs.has(session.handle)
        ? { accepted: true }
        : { accepted: false, error: '本次授权已失效' }
    } else {
      reply = { error: '未知请求' }
    }
    return { box: await aesEncrypt(session.key, 'reply', route, { ...reply, answer: session.answerDigest }) }
  }
}

class FakeWebSocket {
  static OPEN = 1
  constructor(url) {
    this.url = String(url)
    this.clientId = new URL(this.url).searchParams.get('id')
    this.readyState = 1
    this.cfg = wsScenario(counters.wsUrls.length) || {}
    counters.wsUrls.push(this.url)
    queueMicrotask(() => {
      if (this.readyState === 1) this.onmessage?.({ data: JSON.stringify({ type: 'OPEN' }) })
    })
  }
  send(raw) {
    const packet = JSON.parse(raw)
    if (packet.type === 'OFFER') {
      counters.offers.push(packet)
      if (this.cfg.dropAnswerWithClose) {
        queueMicrotask(() => {
          if (this.readyState === 1) {
            this.readyState = 3
            this.onclose?.({ code: 1006 })
          }
        })
        return
      }
      if (activeHost && packet.dst === activeHost.host) {
        activeHost.handleOffer(this.clientId, packet).then(payload => {
          if (this.readyState === 1) {
            this.onmessage?.({ data: JSON.stringify({ type: 'ANSWER', src: activeHost.host, payload }) })
          }
        })
      }
    }
  }
  close() { this.readyState = 3 }
}

class FakeTrack {
  constructor(kind) {
    this.kind = kind
    this.readyState = 'live'
    this.listeners = new Map()
  }
  addEventListener(type, fn, opts) {
    const list = this.listeners.get(type) || []
    list.push({ fn, once: Boolean(opts?.once) })
    this.listeners.set(type, list)
  }
  endNow() {
    this.readyState = 'ended'
    const list = [...(this.listeners.get('ended') || [])]
    this.listeners.delete('ended')
    for (const item of list) item.fn()
  }
  stop() { this.readyState = 'ended' }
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
    const reply = (ok, data, error) => queueMicrotask(() => {
      if (this.readyState !== 'open') return
      this.onmessage?.({ data: JSON.stringify(ok ? { id: msg.id, ok: true, data } : { id: msg.id, ok: false, error }) })
    })
    if (msg.op === 'auth') {
      const session = this.peer.hostSession
      session.host.handleAuth(session, msg).then(data => reply(true, data), err => reply(false, null, err.message))
    } else if (msg.op === 'state') {
      reply(true, { access: 'control', pending: false, power: { mode: 'deep' }, revision: 1, devices: [] })
    } else {
      reply(true, {})
    }
  }
}

class FakeRTCPeerConnection {
  constructor(config) {
    this.index = counters.peers.length
    this.config = config
    this.connectionState = 'new'
    this.iceConnectionState = 'new'
    this.iceGatheringState = 'new'
    this.channels = []
    this.timers = []
    this.videoTrack = new FakeTrack('video')
    this.audioTrack = new FakeTrack('audio')
    this.closed = false
    this.cfg = peerScenario(this.index, this) || {}
    this.gatherStart = 0
    this.gatherEnd = 0
    this.emittedCandidates = []
    counters.peers.push(this)
  }
  schedule(ms, fn) {
    const id = setTimeout(() => {
      if (!this.closed) fn()
    }, ms)
    this.timers.push(id)
    return id
  }
  addTransceiver(kind) {
    return {
      receiver: { track: kind === 'video' ? this.videoTrack : this.audioTrack },
      sender: { replaceTrack: async () => {} }
    }
  }
  createDataChannel(label) {
    const ch = new FakeDataChannel(label, this)
    this.channels.push(ch)
    return ch
  }
  async createOffer() {
    return {
      type: 'offer',
      sdp: [
        'v=0',
        'm=video 9 UDP/TLS/RTP/SAVPF 96',
        'c=IN IP4 127.0.0.1',
        'm=audio 9 UDP/TLS/RTP/SAVPF 111',
        'c=IN IP4 127.0.0.1',
        'm=application 9 UDP/DTLS/SCTP webrtc-datachannel',
        'c=IN IP4 127.0.0.1',
        ''
      ].join('\r\n')
    }
  }
  async setLocalDescription(desc) {
    this.gatherStart = performance.now()
    this.iceGatheringState = 'gathering'
    this.localDescription = { type: desc.type, sdp: desc.sdp }
    const events = this.cfg.candidates || [{ delay: 0, complete: true }]
    for (const item of events) {
      this.schedule(item.delay || 0, () => {
        if (item.complete) {
          this.iceGatheringState = 'complete'
          this.gatherEnd = performance.now()
          if (item.viaStateOnly) this.onicegatheringstatechange?.()
          else this.onicecandidate?.({ candidate: null })
          return
        }
        const line = item.line
        this.localDescription = {
          type: this.localDescription.type,
          sdp: this.localDescription.sdp + 'a=' + line + '\r\n'
        }
        this.emittedCandidates.push(line)
        const evtCandidate = item.rawOnly
          ? { candidate: line }
          : {
              candidate: line,
              type: item.type,
              protocol: item.protocol,
              address: item.address,
              component: item.component
            }
        this.onicecandidate?.({ candidate: evtCandidate })
      })
    }
  }
  async setRemoteDescription(desc) {
    if (this.cfg.setRemoteError) {
      throw new Error(this.cfg.setRemoteError)
    }
    this.remoteDescription = desc
    this.hostSession = activeHostSession
    this.ontrack?.({ track: this.videoTrack })
    this.ontrack?.({ track: this.audioTrack })
    const sdp = this.localDescription?.sdp || ''
    const hasRequired = this.cfg.requireCandidate ? sdp.includes(this.cfg.requireCandidate) : true
    const outcome = this.cfg.outcome || (hasRequired ? 'open' : 'ice-fail')
    if (outcome === 'hang-ice') {
      this.iceConnectionState = 'checking'
      this.connectionState = 'connecting'
      this.oniceconnectionstatechange?.()
      return
    }
    if (outcome === 'ice-fail') {
      this.schedule(this.cfg.failDelay ?? 20, () => {
        if (this.cfg.endVideoBeforeFail) this.videoTrack.endNow()
        this.iceConnectionState = 'failed'
        this.oniceconnectionstatechange?.()
        if (this.cfg.fireMultipleFailures) {
          this.connectionState = 'failed'
          this.onconnectionstatechange?.()
          for (const ch of this.channels) ch.closeNow()
        }
      })
      return
    }
    if (outcome === 'channel-fail') {
      this.schedule(15, () => {
        this.iceConnectionState = 'connected'
        this.oniceconnectionstatechange?.()
      })
      this.schedule(35, () => {
        for (const ch of this.channels) ch.closeNow()
      })
      return
    }
    this.schedule(this.cfg.openDelay ?? 15, () => {
      this.iceConnectionState = 'connected'
      this.connectionState = 'connected'
      this.oniceconnectionstatechange?.()
      this.onconnectionstatechange?.()
      for (const ch of this.channels) ch.openNow()
    })
  }
  close() {
    this.closed = true
    for (const id of this.timers) clearTimeout(id)
    this.timers.length = 0
    this.connectionState = 'closed'
    this.iceConnectionState = 'closed'
    for (const ch of this.channels) ch.closeNow()
  }
}

globalThis.window = globalThis
wireTarget(globalThis, winListeners)
globalThis.innerWidth = 412
globalThis.innerHeight = 915
globalThis.devicePixelRatio = 2
globalThis.matchMedia = q => ({ matches: String(q).includes('prefers-reduced-motion') })
globalThis.ResizeObserver = class { observe() {} disconnect() {} }
globalThis.requestAnimationFrame = fn => setTimeout(() => fn(performance.now()), 0)
globalThis.cancelAnimationFrame = id => clearTimeout(id)
globalThis.location = { href: 'https://example.test/' }
globalThis.isSecureContext = true
globalThis.WebSocket = FakeWebSocket
globalThis.RTCPeerConnection = FakeRTCPeerConnection
globalThis.indexedDB = fakeIndexedDB
globalThis.localStorage = makeStorage()
globalThis.sessionStorage = makeStorage()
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
    userAgent: 'Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 Mobile Safari/537.36',
    maxTouchPoints: 5,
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

const { Link, hasDirectRetry, markDirectRetry, clearDirectRetry } = await import('../client/session.js')
const { Studio } = await import('../client/main.js')

const linkOptions = { sound: false, mic: false, movie: false, profile: () => ({ tier: '1080', hz: 60, explicit: false }) }
const fakeScreen = { play: async () => {}, pause() {}, srcObject: null }
const fakeAudio = { play: async () => {}, pause() {}, srcObject: null }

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

function resetEnv() {
  counters.fetch.length = 0
  counters.wsUrls.length = 0
  counters.offers.length = 0
  counters.peers.length = 0
  counters.mic = 0
  counters.logs.length = 0
  sessionStorage.throwAll = false
  sessionStorage.clear()
  localStorage.clear()
  clearDirectRetry()
  peerScenario = () => ({})
  wsScenario = () => ({})
}

async function waitUntil(pred, label, ms = 8000) {
  const end = Date.now() + ms
  while (Date.now() < end) {
    if (pred()) return
    await sleep(15)
  }
  throw new Error('Timed out waiting for: ' + label)
}

const modalPassword = () => dialogContentEl.find(el => el.tagName === 'INPUT' && el.name === 'password')
const modalCode = () => dialogContentEl.find(el => el.tagName === 'INPUT' && el.name === 'code')
const modalSubmit = () => dialogContentEl.find(el => el.tagName === 'BUTTON' && el.type === 'submit')
const modalButton = label => dialogContentEl.find(el => el.tagName === 'BUTTON' && el.getAttribute('aria-label') === label)
const recoveryButton = label => document.querySelector('#recovery')?.find(el => el.tagName === 'BUTTON' && el.getAttribute('aria-label') === label)

function assertNoLeak(texts, secrets = []) {
  const joined = texts.filter(Boolean).join('\n')
  assert(!/\b(?:\d{1,3}\.){3}\d{1,3}\b/.test(joined), 'IPv4 leaked into UI/error: ' + joined)
  assert(!/\b2409:[0-9a-f:]+\b/i.test(joined), 'IPv6 leaked into UI/error: ' + joined)
  assert(!/\bdn24-[a-f0-9]{8,}\b/i.test(joined), 'host ID leaked into UI/error: ' + joined)
  assert(!/\b[dr]-[a-f0-9]{8,}\b/i.test(joined), 'device handle leaked into UI/error: ' + joined)
  for (const s of secrets) {
    assert(!joined.includes(s), 'secret leaked into UI/error')
  }
}

try {
  // === 1. First-attempt fast path (preserves 45ms srflx tail and immediate complete) ===
  {
    resetEnv()
    const host = activeHost = await new FakeHost('FastPathPwd-1').init()
    await host.seedPairedDevice()
    peerScenario = () => ({
      candidates: [
        { delay: 10, type: 'host', protocol: 'udp', address: '10.0.0.5', component: 'rtp', line: 'candidate:1 1 udp 2122260223 10.0.0.5 50000 typ host' },
        { delay: 30, type: 'srflx', protocol: 'udp', address: '203.0.113.10', component: 'rtp', line: 'candidate:2 1 udp 1686052607 203.0.113.10 54321 typ srflx raddr 10.0.0.5 rport 50000' }
      ],
      requireCandidate: '203.0.113.10'
    })
    const start = performance.now()
    const link = new Link(fakeScreen, fakeAudio, () => {}, null, linkOptions)
    await link.connect(false)
    const elapsed = performance.now() - start
    assert.equal(link.authorized, true)
    assert.equal(link.retryIce, false, 'first connect must use fast path')
    assert.equal(link.controlOpened, true)
    assert(elapsed < 450, 'first connect fast path should finish quickly after srflx, took ' + Math.round(elapsed) + 'ms')
    assert.equal(hasDirectRetry(), false)
    assert.equal(sessionStorage.getItem('pro.directRetry'), null)
    // Verify no STUN proxy or TURN URL was added
    assert(counters.peers[0].config.iceServers.every(s => String(s.urls).startsWith('stun:')))
    link.close()
  }

  // === 2. Cellular late candidate (>1180ms): auto-retry with fresh peer/ICE, error stage, no media misclassification, cleanup on success ===
  {
    resetEnv()
    const pwd = 'CellularLatePwd-2'
    const host = activeHost = await new FakeHost(pwd).init()
    const { handle } = await host.seedPairedDevice()
    mountStudioDom()

    const cellularIp = '203.0.113.42'
    const cellularLine = 'candidate:5 1 udp 1686052607 ' + cellularIp + ' 55100 typ srflx raddr 10.0.0.8 rport 55100'
    const observedErrors = []
    const observedPhases = []
    peerScenario = idx => ({
      candidates: [
        { delay: 15, type: 'host', protocol: 'udp', address: '10.0.0.8', component: 'rtp', line: 'candidate:1 1 udp 2122260223 10.0.0.8 55100 typ host' },
        { delay: 25, type: 'srflx', protocol: 'tcp', address: '198.51.100.9', component: 'rtp', line: 'candidate:2 1 tcp 1518280447 198.51.100.9 9 typ srflx tcptype active' },
        { delay: 35, type: 'srflx', protocol: 'udp', address: '2409:8900::1', component: 'rtp', line: 'candidate:3 1 udp 1686052606 2409:8900::1 55101 typ srflx' },
        { delay: 1380, type: 'srflx', protocol: 'udp', address: cellularIp, component: 'rtp', line: cellularLine },
        { delay: 1420, complete: true }
      ],
      requireCandidate: cellularIp,
      endVideoBeforeFail: idx === 0,
      fireMultipleFailures: idx === 0
    })

    const studio = new Studio()
    const origRetry = studio.retry.bind(studio)
    studio.retry = err => {
      observedErrors.push({
        stage: err?.directStage,
        cause: err?.connectionCause,
        message: err?.message,
        title: document.querySelector('#connectionTitle')?.textContent,
        phase: document.querySelector('#phase')?.textContent
      })
      return origRetry(err)
    }
    const origHandle = studio.handle.bind(studio)
    studio.handle = (name, detail) => {
      if (name === 'progress') observedPhases.push(detail)
      return origHandle(name, detail)
    }
    try {
      await waitUntil(() => observedErrors.length === 1, 'attempt 1 ICE failure')
      const titleAfterFail = document.querySelector('#connectionTitle').textContent
      const phaseAfterFail = document.querySelector('#phase').textContent
      assert.equal(observedErrors[0].stage, 'ice')
      assert.equal(observedErrors[0].cause, 'network', 'pre-open track ended must not misclassify ICE failure as video/media')
      assert.equal(titleAfterFail, 'ICE 直连未通')
      assert.equal(phaseAfterFail, '已收到电脑应答，但 ICE 直连未打通')
      assertNoLeak([titleAfterFail, phaseAfterFail, ...observedPhases.map(p => p.text), ...counters.logs], [pwd, host.host, handle])

      // Verify identity-free short-term flag stored in sessionStorage
      const flagVal = sessionStorage.getItem('pro.directRetry')
      assert.match(flagVal || '', /^\d{13,}$/, 'sessionStorage flag must store only a numeric timestamp')
      assertNoLeak([flagVal], [pwd, host.host, handle, cellularIp])
      assert.equal(hasDirectRetry(), true)
      assert.equal(counters.peers[0].closed, true, 'failed attempt 1 peer must be closed')
      assert(!host.receivedCandidates[0].some(l => l.includes(cellularIp)), 'attempt 1 fast path must not wait past 1180ms')

      // Wait for automatic retry (attempt 2) to succeed with brand new peer & late cellular candidate
      await waitUntil(() => studio.link?.authorized && studio.host?.power?.mode === 'deep', 'attempt 2 cellular recovery')
      assert.equal(counters.peers.length, 2, 'must use a single fresh retry peer without duplicate requests')
      assert.notEqual(counters.peers[1], counters.peers[0], 'retry must use a brand new RTCPeerConnection')
      assert.equal(studio.link.retryIce, true)
      assert.equal(studio.link.controlOpened, true)
      assert(host.receivedCandidates[1].some(l => l.includes(cellularIp)), 'retry offer must include late cellular UDP public candidate')
      const retryGatherMs = counters.peers[1].gatherEnd - counters.peers[1].gatherStart
      assert(retryGatherMs >= 1350 && retryGatherMs < 2400, 'retry must exit promptly on complete after late candidate, got ' + Math.round(retryGatherMs) + 'ms')

      // Success must immediately clear short-term flag
      assert.equal(sessionStorage.getItem('pro.directRetry'), null, 'flag must clear immediately on success')
      assert.equal(hasDirectRetry(), false)
      assert.equal(observedErrors.length, 1, 'multiple simultaneous peer failure events must trigger only one retry')

      // Next fresh connection must return to the fast path
      const nextPeerIdx = counters.peers.length
      peerScenario = () => ({
        candidates: [
          { delay: 20, type: 'srflx', protocol: 'udp', address: cellularIp, component: 'rtp', line: cellularLine }
        ],
        requireCandidate: cellularIp
      })
      const startFast = performance.now()
      const afterSuccessLink = new Link(fakeScreen, fakeAudio, () => {}, null, linkOptions)
      await afterSuccessLink.connect(false)
      const fastMs = performance.now() - startFast
      assert.equal(afterSuccessLink.retryIce, false, 'connection after success must restore fast path')
      assert(fastMs < 400, 'restored fast path should be fast, got ' + Math.round(fastMs) + 'ms')
      assert.equal(counters.peers.length, nextPeerIdx + 1)
      afterSuccessLink.close()
    } finally {
      studio.stop('done', '')
    }
  }

  // === 3. Cellular working candidate arrives AFTER first public srflx (>45ms tail) + manual retry cancels timer ===
  {
    resetEnv()
    const host = activeHost = await new FakeHost('SecondCandidatePwd-3').init()
    await host.seedPairedDevice()
    mountStudioDom()

    const staleWifi = '198.51.100.11'
    const workingCell = '203.0.113.77'
    peerScenario = () => ({
      // Never sends complete (simulates a blackholed STUN server) so supplemental window governs exit.
      candidates: [
        { delay: 25, type: 'srflx', protocol: 'udp', address: staleWifi, component: 'rtp', line: 'candidate:1 1 udp 1686052607 ' + staleWifi + ' 51000 typ srflx raddr 192.168.1.9 rport 51000' },
        { delay: 320, type: 'srflx', protocol: 'udp', address: workingCell, component: 'rtp', line: 'candidate:2 1 udp 1686052606 ' + workingCell + ' 52000 typ srflx raddr 10.0.0.9 rport 52000' }
      ],
      requireCandidate: workingCell
    })

    const studio = new Studio()
    try {
      // Attempt 1 (fast path) cuts off ~45ms after first srflx -> misses workingCell -> fails after answer
      await waitUntil(() => document.querySelector('#connectionTitle')?.textContent === 'ICE 直连未通', 'attempt 1 missed second srflx')
      assert(!host.receivedCandidates[0].some(l => l.includes(workingCell)))
      assert.equal(hasDirectRetry(), true)
      assert(studio.timer > 0, 'auto-retry timer should be scheduled')

      // Manual click "立即重试" cancels pending auto-retry timer and uses fresh peer + supplemental window
      const retryStart = performance.now()
      const btn = recoveryButton('立即重试')
      assert(btn, 'manual retry button missing')
      btn.click()
      assert.equal(studio.timer, 0, 'manual retry must clear pending auto-retry timer')

      await waitUntil(() => studio.link?.authorized && studio.host?.power?.mode === 'deep', 'manual retry succeeded with second srflx')
      const manualMs = performance.now() - retryStart
      assert.equal(counters.peers.length, 2, 'manual retry must not overlap with cancelled auto-retry timer')
      assert.equal(studio.link.retryIce, true)
      assert(host.receivedCandidates[1].some(l => l.includes(workingCell)), 'supplemental window must capture second cellular UDP public candidate')
      assert(manualMs >= 750 && manualMs < 2000, 'supplemental window should exit after ~800ms tail without waiting full 3.2s, took ' + Math.round(manualMs) + 'ms')
      assert.equal(hasDirectRetry(), false, 'manual retry success must clear flag')
      // Wait beyond original backoff to confirm no ghost timer fires
      await sleep(900)
      assert.equal(counters.peers.length, 2, 'cancelled auto-retry timer must never fire later')
    } finally {
      studio.stop('done', '')
    }
  }

  // === 4. Manual retry while stuck at phase 62 + same-page reload short-term retry ===
  {
    resetEnv()
    const host = activeHost = await new FakeHost('ReloadPwd-4').init()
    await host.seedPairedDevice()
    mountStudioDom()

    const cellularIp = '203.0.113.88'
    peerScenario = idx => {
      if (idx === 0) {
        return {
          candidates: [{ delay: 5, complete: true }],
          outcome: 'hang-ice'
        }
      }
      return {
        candidates: [
          { delay: 1350, type: 'srflx', protocol: 'udp', address: cellularIp, component: 'rtp', line: 'candidate:1 1 udp 1686052607 ' + cellularIp + ' 53000 typ srflx' },
          { delay: 1370, complete: true }
        ],
        requireCandidate: cellularIp
      }
    }

    const studio1 = new Studio()
    try {
      await waitUntil(() => studio1.link?.answerReceived && !studio1.link?.controlOpened && studio1.link.stage === 62, 'stuck at phase 62')
      assert.equal(hasDirectRetry(), false)
      // Simulate user reloading the same tab while stuck after receiving answer
      window.dispatchEvent({ type: 'pagehide' })
      assert.equal(hasDirectRetry(), true, 'pagehide while stuck post-answer must save short-term flag')
    } finally {
      studio1.stop('done', '')
    }

    // Mount reloaded page on the SAME sessionStorage
    mountStudioDom()
    const studio2 = new Studio()
    try {
      await waitUntil(() => studio2.link?.authorized && studio2.host?.power?.mode === 'deep', 'reloaded page cellular retry')
      assert.equal(studio2.link.retryIce, true, 'reloaded page must pick up short-term direct retry flag')
      assert(host.receivedCandidates[1].some(l => l.includes(cellularIp)))
      assert.equal(hasDirectRetry(), false, 'reloaded success must clear flag')
    } finally {
      studio2.stop('done', '')
    }
  }

  // === 5. No-candidate exits (immediate complete & bounded ~3.2s timeout) + late candidate capped by 3.2s ceiling ===
  {
    resetEnv()
    const host = activeHost = await new FakeHost('NoCandPwd-5').init()
    await host.seedPairedDevice()

    // 5a. Zero candidates + immediate iceGatheringState complete -> exits immediately
    markDirectRetry()
    peerScenario = () => ({
      candidates: [{ delay: 20, complete: true, viaStateOnly: true }],
      outcome: 'open'
    })
    const t0 = performance.now()
    const linkA = new Link(fakeScreen, fakeAudio, () => {}, null, linkOptions)
    await linkA.connect(false)
    const msA = performance.now() - t0
    assert.equal(linkA.retryIce, true)
    assert(msA < 350, 'zero-candidate complete must exit immediately, got ' + Math.round(msA) + 'ms')
    assert.equal(counters.peers[0].onicecandidate, null)
    assert.equal(counters.peers[0].onicegatheringstatechange, null)
    linkA.close()

    // 5b. Zero candidates + never completes -> bounded exit around 3200ms
    resetEnv()
    await host.seedPairedDevice()
    markDirectRetry()
    peerScenario = () => ({
      candidates: [],
      outcome: 'open'
    })
    const t1 = performance.now()
    const linkB = new Link(fakeScreen, fakeAudio, () => {}, null, linkOptions)
    await linkB.connect(false)
    const msB = performance.now() - t1
    assert.equal(linkB.retryIce, true)
    assert(msB >= 3050 && msB < 3850, 'no-candidate stall must exit at bounded ~3.2s ceiling, got ' + Math.round(msB) + 'ms')
    assert.equal(counters.peers[0].onicecandidate, null)
    assert.equal(counters.peers[0].onicegatheringstatechange, null)
    assert.equal(hasDirectRetry(), false)
    linkB.close()

    // 5c. Late candidate near ceiling (2850ms) -> capped by 3200ms ceiling (not 2850+800=3650ms) and still captured
    resetEnv()
    await host.seedPairedDevice()
    markDirectRetry()
    const lateIp = '203.0.113.99'
    peerScenario = () => ({
      candidates: [
        { delay: 2850, type: 'srflx', protocol: 'udp', address: lateIp, component: 'rtp', line: 'candidate:9 1 udp 1686052607 ' + lateIp + ' 59000 typ srflx' }
      ],
      requireCandidate: lateIp,
      outcome: 'open'
    })
    const t2 = performance.now()
    const linkC = new Link(fakeScreen, fakeAudio, () => {}, null, linkOptions)
    await linkC.connect(false)
    const msC = performance.now() - t2
    assert(msC >= 3050 && msC < 3550, 'tail window must stay bounded by ~3.2s ceiling, got ' + Math.round(msC) + 'ms')
    assert(host.receivedCandidates.at(-1).some(l => l.includes(lateIp)), '2850ms candidate must be included')
    linkC.close()
  }

  // === 6. Error & progress distinction: no answer vs ICE failed vs control channel not opened + sanitization ===
  {
    resetEnv()
    const pwd = 'StagesPwd-6'
    const host = activeHost = await new FakeHost(pwd).init()
    const { handle } = await host.seedPairedDevice()
    mountStudioDom()

    // 6a. Unanswered offer (signaling closes before any answer) -> stage 43, title '未收到电脑应答', does NOT set directRetry
    wsScenario = () => ({ dropAnswerWithClose: true })
    peerScenario = () => ({ candidates: [{ delay: 5, complete: true }] })
    const studioA = new Studio()
    try {
      await waitUntil(() => document.querySelector('#connectionTitle')?.textContent === '未收到电脑应答', 'no-answer failure')
      const msgA = document.querySelector('#phase').textContent
      assertNoLeak([document.querySelector('#connectionTitle').textContent, msgA], [pwd, host.host, handle])
      assert.equal(hasDirectRetry(), false, 'no-answer failure must not trigger cellular ICE retry flag')
    } finally {
      studioA.stop('done', '')
    }

    // 6b. Answer received + raw browser setRemoteDescription error containing IP/secret -> sanitized as ICE error, sets directRetry
    resetEnv()
    await host.seedPairedDevice()
    mountStudioDom()
    peerScenario = () => ({
      candidates: [{ delay: 5, complete: true }],
      setRemoteError: 'Failed to set remote answer sdp: 203.0.113.55 ufrag=' + pwd
    })
    const studioB = new Studio()
    try {
      await waitUntil(() => document.querySelector('#connectionTitle')?.textContent === 'ICE 直连未通', 'sanitized setRemoteDescription failure')
      const msgB = document.querySelector('#phase').textContent
      assert.equal(msgB, '已收到电脑应答，但 ICE 直连未打通')
      assertNoLeak([document.querySelector('#connectionTitle').textContent, msgB], [pwd, host.host, handle, '203.0.113.55'])
      assert.equal(hasDirectRetry(), true)
    } finally {
      studioB.stop('done', '')
    }

    // 6c. Answer received + ICE connected -> phase 68 ('打开控制通道') -> control channel fails before opening -> title '控制通道未打开'
    resetEnv()
    await host.seedPairedDevice()
    mountStudioDom()
    peerScenario = () => ({
      candidates: [{ delay: 5, complete: true }],
      outcome: 'channel-fail'
    })
    const phasesC = []
    const studioC = new Studio()
    const origHandle = studioC.handle.bind(studioC)
    studioC.handle = (name, detail) => {
      if (name === 'progress') phasesC.push(detail)
      return origHandle(name, detail)
    }
    try {
      await waitUntil(() => document.querySelector('#connectionTitle')?.textContent === '控制通道未打开', 'control-channel-not-open failure')
      const msgC = document.querySelector('#phase').textContent
      assert.equal(msgC, '直连已连通，但控制通道未打开')
      assert(phasesC.some(p => p.value === 68 && p.text === '打开控制通道'), 'expected phase 68 before control channel failure')
      assertNoLeak([document.querySelector('#connectionTitle').textContent, msgC, ...phasesC.map(p => p.text)], [pwd, host.host, handle])
      assert.equal(hasDirectRetry(), true)
    } finally {
      studioC.stop('done', '')
    }
  }

  // === 7. Expired/corrupt flag auto-cleared, media failure after control open not misclassified, storage fallback ===
  {
    resetEnv()
    const host = activeHost = await new FakeHost('CleanupPwd-7').init()
    await host.seedPairedDevice()

    // Expired (>90s)
    sessionStorage.setItem('pro.directRetry', String(Date.now() - 95000))
    assert.equal(hasDirectRetry(), false)
    assert.equal(sessionStorage.getItem('pro.directRetry'), null)

    // Future timestamp / corrupt string
    sessionStorage.setItem('pro.directRetry', String(Date.now() + 60000))
    assert.equal(hasDirectRetry(), false)
    assert.equal(sessionStorage.getItem('pro.directRetry'), null)
    sessionStorage.setItem('pro.directRetry', 'corrupt-value')
    assert.equal(hasDirectRetry(), false)
    assert.equal(sessionStorage.getItem('pro.directRetry'), null)

    // In-memory fallback when sessionStorage throws
    sessionStorage.throwAll = true
    markDirectRetry()
    assert.equal(hasDirectRetry(), true)
    clearDirectRetry()
    assert.equal(hasDirectRetry(), false)
    sessionStorage.throwAll = false

    // Media failure AFTER control channel opened must NOT set directRetry
    mountStudioDom()
    peerScenario = () => ({ candidates: [{ delay: 5, complete: true }], outcome: 'open' })
    const studio = new Studio()
    try {
      await waitUntil(() => studio.link?.authorized && studio.host?.power?.mode === 'deep', 'connected before media fail')
      assert.equal(hasDirectRetry(), false)
      const firstPeer = counters.peers[0]
      firstPeer.videoTrack.endNow()
      await waitUntil(() => counters.peers.length >= 2 && studio.link?.authorized, 'reconnected after media fail')
      assert.equal(hasDirectRetry(), false, 'post-open media failure must never mark directRetry')
      assert.equal(studio.link.retryIce, false, 'retry after media failure must keep fast path')
    } finally {
      studio.stop('done', '')
    }
  }

  // === 8. No duplicate parallel requests from connect()/online/visibilitychange or double Link.connect() ===
  {
    resetEnv()
    const host = activeHost = await new FakeHost('ConcurrencyPwd-9').init()
    await host.seedPairedDevice()
    mountStudioDom()

    peerScenario = () => ({
      candidates: [{ delay: 60, complete: true }],
      openDelay: 80
    })

    const studio = new Studio()
    try {
      // Trigger concurrent connect() and rapid online + visibilitychange while attempt is active
      studio.connect()
      studio.connect()
      window.dispatchEvent({ type: 'online' })
      document.dispatchEvent({ type: 'visibilitychange' })
      // Double connect() on the same Link instance must also be a no-op
      studio.link.connect(false)

      await waitUntil(() => studio.link?.authorized && studio.host?.power?.mode === 'deep', 'single concurrent attempt')
      assert.equal(counters.fetch.length, 1, 'must not issue duplicate directory fetches')
      assert.equal(counters.wsUrls.length, 1, 'must not open duplicate signaling sockets')
      assert.equal(counters.peers.length, 1, 'must not create duplicate RTCPeerConnections')
      assert.equal(counters.offers.length, 1, 'must not send duplicate offers')
    } finally {
      studio.stop('done', '')
    }
  }

  // === 9. Zero requests before authorization / password (even when short-term retry flag is active) ===
  // Runs last because real pairing writes credentials into portal.js module memory cache.
  {
    resetEnv()
    idbStore.clear()
    const pwd = 'GatePwd-8'
    const host = activeHost = await new FakeHost(pwd).init()
    markDirectRetry()
    mountStudioDom()

    const cellularIp = '203.0.113.66'
    peerScenario = () => ({
      candidates: [
        { delay: 1350, type: 'srflx', protocol: 'udp', address: cellularIp, component: 'rtp', line: 'candidate:1 1 udp 1686052607 ' + cellularIp + ' 56000 typ srflx' },
        { delay: 1380, complete: true }
      ],
      requireCandidate: cellularIp
    })

    const studio = new Studio()
    try {
      await waitUntil(() => modalEl.open && modalPassword(), 'unpaired pre-password modal with retry flag')
      assert.deepEqual(counters.fetch, ['./wifi/host-directory.json'])
      assert.equal(counters.wsUrls.length, 0, 'WebSocket must not open before password')
      assert.equal(counters.peers.length, 0, 'RTCPeerConnection must not be created before password')
      assert.equal(counters.offers.length, 0, 'OFFER must not be sent before password')
      assert.equal(counters.mic, 0, 'microphone must not be requested before password')

      // Cancel -> still zero signaling / peer / mic
      modalButton('取消').click()
      await waitUntil(() => studio.manual === true && !modalEl.open, 'cancelled unpaired modal')
      assert.equal(counters.wsUrls.length, 0)
      assert.equal(counters.peers.length, 0)
      assert.equal(counters.offers.length, 0)
      assert.equal(counters.mic, 0)

      // Re-open, submit password -> THEN signals with extended cellular ICE -> completes captcha -> clears flag
      studio.reconnect(false)
      await waitUntil(() => modalEl.open && modalPassword(), 'reopened password modal')
      assert.equal(counters.wsUrls.length, 0)
      assert.equal(counters.peers.length, 0)
      modalPassword().value = pwd
      modalSubmit().click()

      await waitUntil(() => modalEl.open && modalCode(), 'captcha modal after cellular retry connect')
      assert.equal(counters.wsUrls.length, 1)
      assert.equal(counters.peers.length, 1)
      assert.equal(studio.link.retryIce, true)
      assert(host.receivedCandidates[0].some(l => l.includes(cellularIp)))
      assert.equal(hasDirectRetry(), false, 'control channel opening before captcha must clear directRetry')

      modalCode().value = host.lastCode
      modalSubmit().click()
      await waitUntil(() => studio.link?.authorized && studio.host?.power?.mode === 'deep', 'paired after cellular retry')

      // Forced re-pairing with active retry flag must also make zero requests before password
      markDirectRetry()
      const wsBefore = counters.wsUrls.length
      const peersBefore = counters.peers.length
      const offersBefore = counters.offers.length
      studio.reconnect(true)
      await waitUntil(() => modalEl.open && modalPassword(), 'forced re-pairing password gate')
      assert.equal(counters.wsUrls.length, wsBefore)
      assert.equal(counters.peers.length, peersBefore)
      assert.equal(counters.offers.length, offersBefore)
      assert.equal(counters.mic, 0)
      modalButton('取消').click()
      await waitUntil(() => studio.manual === true, 'cancelled forced re-pairing')
    } finally {
      studio.stop('done', '')
    }
  }

  origConsole.log('PASS: fast path, cellular >1180ms & second-candidate retry, bounded no-candidate exit, reload flag & cleanup, distinct sanitized errors, media isolation, pre-auth gate, and no duplicate requests/timers')
} finally {
  Object.assign(console, origConsole)
}
