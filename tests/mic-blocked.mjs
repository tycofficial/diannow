/** Offline Node tests for per-device host micBlocked enforcement in client/session.js:
 * initial & subsequent state.micBlocked, micBlocked events, skipping auto-mic,
 * rejecting manual mic(true) before getUserMedia, releaseMic & generation cancellation
 * for active and pending requests (including late streams), isolation of desktop audio,
 * video and control input, legacy host compatibility, and manual restart after unblock. */
import assert from 'node:assert/strict'

const trackedTimers = new Set()
const origSetTimeout = globalThis.setTimeout
const origClearTimeout = globalThis.clearTimeout
globalThis.setTimeout = (fn, ms, ...args) => {
  const id = origSetTimeout(() => {
    trackedTimers.delete(id)
    fn(...args)
  }, ms)
  trackedTimers.add(id)
  return id
}
globalThis.clearTimeout = id => {
  trackedTimers.delete(id)
  return origClearTimeout(id)
}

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
const flush = (ms = 12) => new Promise(resolve => origSetTimeout(resolve, ms))

function deferred() {
  let resolve, reject
  const promise = new Promise((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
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

function makeStorage() {
  const map = new Map()
  return {
    getItem(k) { return map.get(k) ?? null },
    setItem(k, v) { map.set(String(k), String(v)) },
    removeItem(k) { map.delete(String(k)) },
    clear() { map.clear() }
  }
}

const idbStore = new Map()
const fakeIndexedDB = {
  open() {
    const req = { result: null, error: null }
    queueMicrotask(() => {
      req.result = {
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
      req.onsuccess?.()
    })
    return req
  }
}

class FakeTrack {
  constructor(kind = 'audio') {
    this.kind = kind
    this.readyState = 'live'
    this.stopCount = 0
    this.onended = null
    this.listeners = new Map()
  }
  addEventListener(type, fn, opts) {
    const list = this.listeners.get(type) || []
    list.push({ fn, once: Boolean(opts?.once) })
    this.listeners.set(type, list)
  }
  stop() {
    this.stopCount++
    this.readyState = 'ended'
  }
}

class FakeMediaStream {
  constructor(tracks = []) {
    this.tracks = [...tracks]
  }
  getTracks() { return [...this.tracks] }
  getAudioTracks() { return this.tracks.filter(t => t.kind === 'audio') }
}

function makeMicStream() {
  const track = new FakeTrack('audio')
  return { stream: new FakeMediaStream([track]), track }
}

let activeHost = null
let activeHostSession = null
let lastPeer = null
let rpcHandler = () => ({})

class FakeHost {
  constructor() {
    this.host = 'dn24-' + hex(crypto.getRandomValues(new Uint8Array(16)))
    this.authEpoch = hex(crypto.getRandomValues(new Uint8Array(16)))
  }
  async init() {
    this.ecdh = await subtle.generateKey(ecdh, false, ['deriveBits'])
    this.publicKey = b64u(await subtle.exportKey('raw', this.ecdh.publicKey))
    const secretBytes = crypto.getRandomValues(new Uint8Array(32))
    this.key = await hmacKey(secretBytes)
    this.handle = 'd-' + hex(await hmac(this.key, 'DIANNOW/2/d')).slice(0, 32)
    idbStore.set('access', { host: this.host, authEpoch: this.authEpoch, handle: this.handle, key: this.key })
    return this
  }
  directoryRecord() {
    return { host: this.host, publicKey: this.publicKey, authEpoch: this.authEpoch, captchaRequired: true }
  }
  async handleOffer(clientId, packet) {
    const { connectionId, metadata } = packet.payload
    const rid = connectionId.replace(/^mc_/, '')
    const route = [this.host, clientId, metadata.handle, rid]
    const req = await aesDecrypt(this.key, 'ask', route, metadata.box)
    assert.equal(req.action, 'negotiate')
    const answerSdp = 'v=0\r\na=fingerprint:sha-256 AA:BB:CC\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\n'
    const answerDigest = hex(await sha256(utf.encode(answerSdp)))
    activeHostSession = { host: this, clientId, handle: metadata.handle, key: this.key, answerDigest }
    return { type: 'media', connectionId, sdp: { type: 'answer', sdp: answerSdp } }
  }
  async handleAuth(session, { ticket, box }) {
    const route = [this.host, session.clientId, session.handle, ticket]
    const msg = await aesDecrypt(session.key, 'ask', route, box)
    assert.equal(msg.answer, session.answerDigest)
    const reply = msg.action === 'hello' ? { nonce: 'n-' + ticket } : { accepted: true }
    return { box: await aesEncrypt(session.key, 'reply', route, { ...reply, answer: session.answerDigest }) }
  }
}

class FakeWebSocket {
  static OPEN = 1
  constructor(url) {
    this.url = String(url)
    this.clientId = new URL(this.url).searchParams.get('id')
    this.readyState = 1
    queueMicrotask(() => {
      if (this.readyState === 1) this.onmessage?.({ data: JSON.stringify({ type: 'OPEN' }) })
    })
  }
  send(raw) {
    const packet = JSON.parse(raw)
    if (packet.type === 'OFFER' && activeHost && packet.dst === activeHost.host) {
      activeHost.handleOffer(this.clientId, packet).then(payload => {
        if (this.readyState === 1) {
          this.onmessage?.({ data: JSON.stringify({ type: 'ANSWER', src: activeHost.host, payload }) })
        }
      })
    }
  }
  close() { this.readyState = 3 }
}

class FakeDataChannel {
  constructor(label, peer) {
    this.label = label
    this.peer = peer
    this.readyState = 'connecting'
    this.bufferedAmount = 0
    this.bufferedAmountLowThreshold = 0
    this.listeners = new Map()
    this.sent = []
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
  push(packet) {
    if (this.readyState !== 'open') return
    this.onmessage?.({ data: JSON.stringify(packet) })
  }
  send(raw) {
    if (typeof raw !== 'string') return
    const msg = JSON.parse(raw)
    this.sent.push(msg)
    if (msg.id == null) return
    const reply = (ok, data, error) => queueMicrotask(() => {
      if (this.readyState !== 'open') return
      this.onmessage?.({ data: JSON.stringify(ok ? { id: msg.id, ok: true, data } : { id: msg.id, ok: false, error }) })
    })
    if (msg.op === 'auth') {
      const session = this.peer.hostSession
      session.host.handleAuth(session, msg).then(data => reply(true, data), err => reply(false, null, err.message))
      return
    }
    Promise.resolve(rpcHandler(msg, this)).then(
      data => reply(true, data ?? {}),
      err => reply(false, null, err?.message || '操作失败')
    )
  }
}

class FakeRTCPeerConnection {
  constructor() {
    this.connectionState = 'new'
    this.iceConnectionState = 'new'
    this.iceGatheringState = 'new'
    this.channels = new Map()
    this.videoTrack = new FakeTrack('video')
    this.audioTrack = new FakeTrack('audio')
    this.replacedAudioTracks = []
    this.closed = false
    lastPeer = this
  }
  addTransceiver(kind) {
    return {
      receiver: { track: kind === 'video' ? this.videoTrack : this.audioTrack },
      sender: {
        replaceTrack: async track => {
          if (kind === 'audio') this.replacedAudioTracks.push(track)
        }
      }
    }
  }
  createDataChannel(label) {
    const ch = new FakeDataChannel(label, this)
    this.channels.set(label, ch)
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
    this.localDescription = { type: desc.type, sdp: desc.sdp }
    this.iceGatheringState = 'complete'
    queueMicrotask(() => {
      if (!this.closed) this.onicecandidate?.({ candidate: null })
    })
  }
  async setRemoteDescription(desc) {
    this.remoteDescription = desc
    this.hostSession = activeHostSession
    this.ontrack?.({ track: this.videoTrack })
    this.ontrack?.({ track: this.audioTrack })
    queueMicrotask(() => {
      if (this.closed) return
      this.iceConnectionState = 'connected'
      this.connectionState = 'connected'
      this.oniceconnectionstatechange?.()
      this.onconnectionstatechange?.()
      for (const ch of this.channels.values()) ch.openNow()
    })
  }
  async getStats() { return new Map() }
  close() {
    this.closed = true
    this.connectionState = 'closed'
    this.iceConnectionState = 'closed'
    for (const ch of this.channels.values()) ch.closeNow()
  }
}

let getUserMediaCalls = 0
let mediaDevicesEnabled = true
let mediaHandler = async () => { throw new Error('unexpected getUserMedia') }

const fakeMediaDevices = {
  getUserMedia(constraints) {
    getUserMediaCalls++
    return mediaHandler(constraints)
  }
}

globalThis.window = globalThis
globalThis.isSecureContext = true
globalThis.matchMedia = () => ({ matches: false })
globalThis.requestAnimationFrame = fn => setTimeout(() => fn(performance.now()), 0)
globalThis.cancelAnimationFrame = id => clearTimeout(id)
globalThis.WebSocket = FakeWebSocket
globalThis.RTCPeerConnection = FakeRTCPeerConnection
globalThis.indexedDB = fakeIndexedDB
globalThis.localStorage = makeStorage()
globalThis.sessionStorage = makeStorage()
globalThis.MediaStream = FakeMediaStream
globalThis.document = {
  hidden: false,
  getElementById: () => null,
  createElement: () => ({})
}
Object.defineProperty(globalThis, 'navigator', {
  configurable: true,
  value: {
    userAgent: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)',
    maxTouchPoints: 0,
    get mediaDevices() { return mediaDevicesEnabled ? fakeMediaDevices : undefined }
  }
})
globalThis.fetch = async url => {
  assert.equal(String(url), './wifi/host-directory.json')
  return { ok: true, json: async () => activeHost.directoryRecord() }
}

const { Link, clearDirectRetry } = await import('../client/session.js')

const BLOCKED_MSG = '这台设备已被主机停用麦克风'

function baseState(extra = {}) {
  return {
    access: 'control',
    pending: false,
    power: { mode: 'normal' },
    profileAccepted: true,
    revision: 1,
    devices: [],
    ...extra
  }
}

function makeScreen() {
  let frames = 0
  return {
    readyState: 2,
    videoWidth: 1280,
    videoHeight: 720,
    currentTime: 0,
    paused: false,
    muted: true,
    srcObject: null,
    dataset: {},
    async play() { this.paused = false },
    pause() { this.paused = true },
    getVideoPlaybackQuality: () => ({ totalVideoFrames: ++frames, droppedVideoFrames: 0 }),
    getClientRects: () => []
  }
}

function makeAudio() {
  return {
    paused: true,
    srcObject: null,
    async play() { this.paused = false },
    pause() { this.paused = true }
  }
}

async function connectSession({ initialState, options = {}, onAudio } = {}) {
  clearDirectRetry()
  getUserMediaCalls = 0
  mediaDevicesEnabled = true
  let currentState = initialState
  rpcHandler = msg => {
    if (msg.op === 'state') return typeof currentState === 'function' ? currentState(msg) : currentState
    if (msg.op === 'view') return { mode: msg.mode, frameTicket: 1, video: { frameWidth: 1280, frameHeight: 720 } }
    if (msg.op === 'audio') return onAudio ? onAudio(msg) : {}
    return {}
  }
  const screen = makeScreen()
  const audio = makeAudio()
  const events = []
  const opts = {
    sound: true,
    mic: true,
    movie: false,
    profile: () => ({ tier: '1080', hz: 60, explicit: false }),
    ...options
  }
  const link = new Link(screen, audio, (name, data) => events.push([name, data]), null, opts)
  await link.connect()
  await flush()
  const peer = lastPeer
  const ctl = peer.channels.get('control')
  return {
    link,
    peer,
    ctl,
    screen,
    audio,
    events,
    opts,
    setStateReply(next) { currentState = next },
    audioRpcs: () => ctl.sent.filter(m => m.op === 'audio')
  }
}

try {
  activeHost = await new FakeHost().init()

  // === 1. Initial state.micBlocked=true: skips auto-mic, manual mic(true) fails before getUserMedia, keeps sound/video/control ===
  {
    mediaHandler = async () => { throw new Error('getUserMedia must not be called while blocked') }
    const ctx = await connectSession({ initialState: baseState({ micBlocked: true }) })
    try {
      assert.equal(ctx.link.micBlocked, true)
      assert.equal(getUserMediaCalls, 0, 'auto-mic must be skipped when initial state has micBlocked=true')
      assert.equal(ctx.link.microphone, null)
      assert.equal(ctx.events.some(([n]) => n === 'micError'), false, 'skipping auto-mic must not emit micError')
      assert.deepEqual(
        ctx.audioRpcs().filter(m => m.role === 'mic'),
        [],
        'no mic audio RPC should be sent while blocked'
      )

      // Desktop audio, video, and control inputs remain unaffected
      assert.equal(ctx.audio.paused, false, 'desktop audio must still start')
      assert(ctx.audioRpcs().some(m => m.role === 'desktop' && m.enabled === true))
      assert.equal(ctx.link.streaming, true, 'video must still stream')
      assert.equal(ctx.link.permission, 'control')
      ctx.link.input('key', { do: 'down', code: 'KeyA' })
      assert(ctx.ctl.sent.some(m => m.op === 'key' && m.code === 'KeyA'), 'control input must still work')

      // Manual mic(true) rejects with exact message before touching getUserMedia
      await assert.rejects(() => ctx.link.mic(true), { message: BLOCKED_MSG })
      assert.equal(getUserMediaCalls, 0, 'manual mic(true) must not invoke getUserMedia while blocked')

      // Even without navigator.mediaDevices, blocked error takes precedence
      mediaDevicesEnabled = false
      await assert.rejects(() => ctx.link.mic(true), { message: BLOCKED_MSG })
      assert.equal(getUserMediaCalls, 0)
    } finally {
      ctx.link.close()
    }
  }

  // === 2. Active mic disabled via event='micBlocked': releases via releaseMic without disrupting desktop sound/video/control ===
  {
    const first = makeMicStream()
    mediaHandler = async () => first.stream
    const ctx = await connectSession({ initialState: baseState({ micBlocked: false }) })
    try {
      assert.equal(ctx.link.micBlocked, false)
      assert.equal(getUserMediaCalls, 1)
      assert.equal(ctx.link.microphone, first.stream)
      assert.equal(first.track.readyState, 'live')
      assert.equal(ctx.peer.replacedAudioTracks.at(-1), first.track)
      assert.deepEqual(ctx.events.filter(([n]) => n === 'mic'), [['mic', true]])

      let releaseCalls = 0
      const origRelease = ctx.link.releaseMic.bind(ctx.link)
      ctx.link.releaseMic = () => { releaseCalls++; return origRelease() }
      const genBefore = ctx.link.mediaGeneration

      ctx.ctl.push({ event: 'micBlocked', micBlocked: true })

      assert.equal(ctx.link.micBlocked, true)
      assert.equal(releaseCalls, 1, 'blocking active mic must call existing releaseMic')
      assert.equal(ctx.link.mediaGeneration, genBefore + 1, 'releaseMic must advance mediaGeneration')
      assert.equal(first.track.readyState, 'ended', 'active mic track must be stopped')
      assert.equal(first.track.stopCount, 1)
      assert.equal(ctx.link.microphone, null)
      assert.equal(ctx.peer.replacedAudioTracks.at(-1), null, 'audio sender track must be detached')
      assert.deepEqual(ctx.events.filter(([n]) => n === 'mic'), [['mic', true], ['mic', false]])

      // Repeated periodic state packets with micBlocked=true must not spam releaseMic
      ctx.ctl.push({ event: 'state', data: baseState({ micBlocked: true }) })
      assert.equal(releaseCalls, 1)

      // Desktop audio, video, and control inputs remain unaffected
      assert.equal(ctx.audio.paused, false)
      assert.equal(ctx.audioRpcs().some(m => m.role === 'desktop' && m.enabled === false), false)
      assert.equal(ctx.link.streaming, true)
      assert.equal(ctx.link.stopped, false)
      ctx.link.input('key', { do: 'down', code: 'KeyB' })
      assert(ctx.ctl.sent.some(m => m.op === 'key' && m.code === 'KeyB'))

      // Manual restart is blocked before getUserMedia
      await assert.rejects(() => ctx.link.mic(true), { message: BLOCKED_MSG })
      assert.equal(getUserMediaCalls, 1)
    } finally {
      ctx.link.close()
    }
  }

  // === 3. Disabled while awaiting getUserMedia (via state.data.micBlocked): late stream stopped, generation cancels even if unblocked later ===
  {
    const gate1 = deferred()
    mediaHandler = () => gate1.promise
    const ctx = await connectSession({ initialState: baseState({ micBlocked: false }) })
    try {
      assert.equal(getUserMediaCalls, 1)
      assert.equal(ctx.link.requesting, true)
      assert.equal(ctx.link.microphone, null)

      let releaseCalls = 0
      const origRelease = ctx.link.releaseMic.bind(ctx.link)
      ctx.link.releaseMic = () => { releaseCalls++; return origRelease() }
      const genBefore = ctx.link.mediaGeneration

      // Host blocks via subsequent state event while permission prompt is pending
      ctx.ctl.push({ event: 'state', data: baseState({ micBlocked: true }) })

      assert.equal(ctx.link.micBlocked, true)
      assert.equal(releaseCalls, 1, 'blocking during pending authorization must call releaseMic')
      assert.equal(ctx.link.mediaGeneration, genBefore + 1)
      assert.equal(ctx.link.requesting, false)
      assert.deepEqual(ctx.events.filter(([n]) => n === 'mic'), [['mic', false]])

      // Manual mic(true) while old getUserMedia is still pending rejects immediately without calling getUserMedia
      await assert.rejects(() => ctx.link.mic(true), { message: BLOCKED_MSG })
      assert.equal(getUserMediaCalls, 1)

      // Late stream resolves after block -> tracks immediately stopped, never attached, no audio RPC
      const late1 = makeMicStream()
      gate1.resolve(late1.stream)
      await flush()

      assert.equal(late1.track.readyState, 'ended', 'late stream track must be stopped immediately')
      assert.equal(late1.track.stopCount, 1)
      assert.equal(ctx.link.microphone, null)
      assert.equal(ctx.link.micJob, null)
      assert.deepEqual(ctx.audioRpcs().filter(m => m.role === 'mic'), [])
      assert.equal(ctx.peer.replacedAudioTracks.includes(late1.track), false)
      assert.equal(ctx.events.some(([n, d]) => n === 'mic' && d === true), false)
      assert.equal(ctx.events.some(([n]) => n === 'micError'), false)

      // Desktop audio, video and control still work
      assert.equal(ctx.audio.paused, false)
      assert.equal(ctx.link.streaming, true)
      ctx.link.input('key', { do: 'down', code: 'KeyC' })
      assert(ctx.ctl.sent.some(m => m.op === 'key' && m.code === 'KeyC'))

      // Sub-case 3b: unblocked BEFORE cancelled late stream arrives -> generation still discards late stream and does not auto-start
      ctx.ctl.push({ event: 'micBlocked', micBlocked: false })
      const gate2 = deferred()
      mediaHandler = () => gate2.promise
      const pending2 = ctx.link.mic(true)
      assert.equal(getUserMediaCalls, 2)
      ctx.ctl.push({ event: 'micBlocked', micBlocked: true })
      ctx.ctl.push({ event: 'micBlocked', micBlocked: false })
      const late2 = makeMicStream()
      gate2.resolve(late2.stream)
      await pending2
      assert.equal(late2.track.readyState, 'ended', 'cancelled late stream must stay discarded even after unblock')
      assert.equal(ctx.link.microphone, null)
      assert.equal(getUserMediaCalls, 2, 'must not auto-restart cancelled request on unblock')

      // Sub-case 3c: cancelled pending getUserMedia later rejects -> swallowed silently
      const gate3 = deferred()
      mediaHandler = () => gate3.promise
      const pending3 = ctx.link.mic(true)
      assert.equal(getUserMediaCalls, 3)
      ctx.ctl.push({ event: 'micBlocked', micBlocked: true })
      gate3.reject(Object.assign(new Error('denied'), { name: 'NotAllowedError' }))
      await pending3
      assert.equal(ctx.link.microphone, null)
    } finally {
      ctx.link.close()
    }
  }

  // === 4. Disabled mid-flight while audio(role='mic', enabled=true) RPC is in flight ===
  {
    const mid = makeMicStream()
    const rpcGate = deferred()
    mediaHandler = async () => mid.stream
    const ctx = await connectSession({
      initialState: baseState({ micBlocked: false }),
      options: { mic: false },
      onAudio: msg => {
        if (msg.role === 'mic' && msg.enabled === true) return rpcGate.promise
        return {}
      }
    })
    try {
      ctx.opts.mic = true
      const pending = ctx.link.mic(true)
      await flush()
      assert.equal(ctx.link.microphone, mid.stream)
      assert.equal(ctx.audioRpcs().filter(m => m.role === 'mic' && m.enabled === true).length, 1)

      ctx.ctl.push({ event: 'micBlocked', micBlocked: true })
      assert.equal(mid.track.readyState, 'ended')
      assert.equal(ctx.link.microphone, null)
      assert.equal(ctx.peer.replacedAudioTracks.at(-1), null)

      rpcGate.resolve({})
      await pending
      await flush()

      assert.equal(ctx.peer.replacedAudioTracks.includes(mid.track), false, 'must not replaceTrack with cancelled mic')
      assert.equal(ctx.events.some(([n, d]) => n === 'mic' && d === true), false)
      assert(ctx.audioRpcs().some(m => m.role === 'mic' && m.enabled === false), 'stale mic enable should clean up on host')
    } finally {
      ctx.link.close()
    }
  }

  // === 5. Unblock recovery (micBlocked=false via event='micBlocked' & event='state') allows manual restart ===
  {
    const recovered = makeMicStream()
    mediaHandler = async () => recovered.stream
    const ctx = await connectSession({ initialState: baseState({ micBlocked: true }) })
    try {
      assert.equal(ctx.link.micBlocked, true)
      assert.equal(getUserMediaCalls, 0)

      // Unblock via micBlocked event -> does NOT auto-request mic, allows manual mic(true)
      ctx.ctl.push({ event: 'micBlocked', micBlocked: false })
      await flush()
      assert.equal(ctx.link.micBlocked, false)
      assert.equal(getUserMediaCalls, 0, 'unblocking must not spontaneously request getUserMedia')

      await ctx.link.mic(true)
      assert.equal(getUserMediaCalls, 1)
      assert.equal(ctx.link.microphone, recovered.stream)
      assert.equal(recovered.track.readyState, 'live')
      assert.equal(ctx.peer.replacedAudioTracks.at(-1), recovered.track)
      assert(ctx.audioRpcs().some(m => m.role === 'mic' && m.enabled === true))
      assert.deepEqual(ctx.events.filter(([n]) => n === 'mic'), [['mic', true]])

      // Block via { event: 'micBlocked', blocked: true }, then unblock via state.data.micBlocked=false
      ctx.ctl.push({ event: 'micBlocked', blocked: true })
      assert.equal(ctx.link.micBlocked, true)
      assert.equal(recovered.track.readyState, 'ended')
      assert.equal(ctx.link.microphone, null)
      await assert.rejects(() => ctx.link.mic(true), { message: BLOCKED_MSG })
      assert.equal(getUserMediaCalls, 1)

      const restarted = makeMicStream()
      mediaHandler = async () => restarted.stream
      ctx.ctl.push({ event: 'state', data: baseState({ micBlocked: false }) })
      assert.equal(ctx.link.micBlocked, false)
      assert.equal(getUserMediaCalls, 1)

      await ctx.link.mic(true)
      assert.equal(getUserMediaCalls, 2)
      assert.equal(ctx.link.microphone, restarted.stream)
      assert.equal(restarted.track.readyState, 'live')
      assert.equal(ctx.peer.replacedAudioTracks.at(-1), restarted.track)
    } finally {
      ctx.link.close()
    }
  }

  // === 6. Legacy host omitting micBlocked continues original behavior; call('state') (resume path) syncs when present ===
  {
    const legacy = makeMicStream()
    mediaHandler = async () => legacy.stream
    const ctx = await connectSession({ initialState: baseState() })
    try {
      assert.equal(ctx.link.micBlocked, false)
      assert.equal(getUserMediaCalls, 1, 'legacy host without micBlocked must still auto-start mic')
      assert.equal(ctx.link.microphone, legacy.stream)
      assert.equal(legacy.track.readyState, 'live')

      // Subsequent legacy state without micBlocked leaves mic running
      ctx.ctl.push({ event: 'state', data: baseState() })
      assert.equal(ctx.link.micBlocked, false)
      assert.equal(ctx.link.microphone, legacy.stream)
      assert.equal(legacy.track.readyState, 'live')

      // call('state') (used on resume) updates micBlocked when host sends boolean and skips auto-mic in enableDevices()
      ctx.setStateReply(baseState({ micBlocked: true }))
      await ctx.link.call('state')
      assert.equal(ctx.link.micBlocked, true)
      assert.equal(legacy.track.readyState, 'ended')
      assert.equal(ctx.link.microphone, null)

      ctx.link.enableDevices()
      await flush()
      assert.equal(getUserMediaCalls, 1, 'enableDevices after resume state micBlocked=true must not invoke getUserMedia')
    } finally {
      ctx.link.close()
    }
  }

  console.log('PASS: micBlocked initial/subsequent state, micBlocked event, auto-mic skip, manual pre-getUserMedia error, releaseMic & generation cancellation for active/late streams, media/control isolation, legacy compatibility, and unblock recovery')
} finally {
  for (const id of [...trackedTimers]) origClearTimeout(id)
  trackedTimers.clear()
}
