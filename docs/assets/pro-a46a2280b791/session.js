import { PlayoutClock } from './playout.js'
import { FrameGuard } from './display.js'
import { Portal, directory, identifier, defer, deadline } from './portal.js'

function deviceForm() {
  const ua = navigator.userAgent || ''
  if (/iPad/i.test(ua) || (/Macintosh/i.test(ua) && navigator.maxTouchPoints>1)) return 'ipad'
  if (/iPhone|iPod/i.test(ua)) return 'iphone'
  if (/Android/i.test(ua)) return /Mobile/i.test(ua) ? 'android' : 'tablet'
  if (/Windows/i.test(ua)) return 'win'
  if (/Macintosh/i.test(ua)) return 'mac'
  if (/Mobile/i.test(ua)) return 'phone'
  return navigator.maxTouchPoints>1 ? 'tablet' : 'computer'
}

async function defaultModel() {
  if (!['android','tablet'].includes(deviceForm())) return ''
  try {
    const d=await navigator.userAgentData?.getHighEntropyValues?.(['model'])
    if (d?.model) return d.model.slice(0,24)
  } catch { /* model names are optional */ }
  const match = navigator.userAgent.match(/;\s*([^;()]{2,32}?)\s+Build\//)
  const name = match?.[1]?.trim()
  return name && !/^K$|^wv$|^Linux$|^Android\s/i.test(name) ? name.slice(0,24) : ''
}

const page = identifier()
const servers = ['hitv.com', 'chat.bilibili.com', 'miwifi.com', 'cloudflare.com']
  .map(host => ({ urls: 'stun:stun.' + host + ':3478' }))
const sample = performance.now.bind(performance)
const delay = ms => new Promise(resolve => setTimeout(resolve, ms))
const rate = (a, b, dt) => Math.max(0, (a - b) * 1000 / Math.max(dt, 1))
const clamp = (number, fallback = 0) => Number.isFinite(number) ? Math.max(0, number) : fallback

const FAST_ICE_BUDGET_MS = 1180
const FAST_ICE_TAIL_MS = 45
const RETRY_ICE_BUDGET_MS = 3200
const RETRY_ICE_TAIL_MS = 800
const DIRECT_RETRY_KEY = 'pro.directRetry'
const DIRECT_RETRY_TTL_MS = 90000
const SAFE_ANSWER_ERRORS = new Set([
  '未收到电脑应答，请检查远控主机',
  '连接服务已断开',
  '协商请求未发出',
  '信令连接已断开',
  '连接服务暂时无法登记设备',
  '连接服务未接受协商',
  '无法联系连接服务',
  '连接服务暂时没有响应',
  '连接已结束'
])

let memoryDirectRetryAt = 0

function readStoredRetryAt() {
  try {
    const storage = globalThis.sessionStorage
    if (!storage) return { available: false, value: memoryDirectRetryAt }
    const raw = storage.getItem(DIRECT_RETRY_KEY)
    if (raw == null) return { available: true, value: 0 }
    return { available: true, value: Number(raw) }
  } catch {
    return { available: false, value: memoryDirectRetryAt }
  }
}

export function clearDirectRetry() {
  memoryDirectRetryAt = 0
  try { globalThis.sessionStorage?.removeItem(DIRECT_RETRY_KEY) } catch {}
}

export function markDirectRetry(now = Date.now()) {
  const stamp = Math.trunc(now)
  if (!Number.isFinite(stamp) || stamp <= 0) return
  try {
    const storage = globalThis.sessionStorage
    if (storage) {
      storage.setItem(DIRECT_RETRY_KEY, String(stamp))
      memoryDirectRetryAt = 0
      return
    }
  } catch {}
  memoryDirectRetryAt = stamp
}

export function hasDirectRetry(now = Date.now()) {
  const { available, value } = readStoredRetryAt()
  if (!Number.isFinite(value) || value <= 0) {
    if (available) clearDirectRetry()
    else memoryDirectRetryAt = 0
    return false
  }
  const age = now - value
  if (age < 0 || age > DIRECT_RETRY_TTL_MS) {
    clearDirectRetry()
    return false
  }
  return true
}

function candidateInfo(candidate) {
  if (!candidate) return null
  const raw = typeof candidate === 'string' ? candidate : (candidate.candidate || '')
  const trimmed = raw.trim().replace(/^a=/, '')
  if (!trimmed && !candidate.type) return null
  const fields = trimmed ? trimmed.split(/\s+/) : []
  const rawComp = candidate.component
  const component = rawComp === 'rtp' || String(rawComp) === '1'
    ? '1'
    : rawComp != null && rawComp !== '' ? String(rawComp) : (fields[1] || '1')
  const protocol = String(candidate.protocol || fields[2] || '').toLowerCase()
  const address = String(candidate.address || fields[4] || '').toLowerCase()
  const typIndex = fields.indexOf('typ')
  const type = String(candidate.type || (typIndex >= 0 ? fields[typIndex + 1] : '') || '').toLowerCase()
  return { component, protocol, address, type }
}

function isPublicIpv4(address) {
  const match = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(address)
  if (!match) return false
  const a = Number(match[1]), b = Number(match[2]), c = Number(match[3]), d = Number(match[4])
  if (a > 255 || b > 255 || c > 255 || d > 255) return false
  if (a === 0 || a === 10 || a === 127 || a >= 224) return false
  if (a === 100 && b >= 64 && b <= 127) return false
  if (a === 169 && b === 254) return false
  if (a === 172 && b >= 16 && b <= 31) return false
  if (a === 192 && b === 168) return false
  return true
}

function isUdpSrflx(candidate, requirePublicIpv4 = false) {
  const info = candidateInfo(candidate)
  if (!info || info.type !== 'srflx' || info.protocol !== 'udp' || info.component !== '1') return false
  if (requirePublicIpv4) return isPublicIpv4(info.address)
  return true
}

function makeDirectError(message, directStage, connectionCause) {
  return Object.assign(new Error(message), { directStage, connectionCause })
}

function safeAnswerError(err) {
  return SAFE_ANSWER_ERRORS.has(err?.message) ? err.message : '未收到电脑应答，请检查远控主机'
}

function transientSecret(initial = '') {
  let value = typeof initial === 'string' ? initial : ''
  return {
    get present() { return value.trim().length > 0 },
    take() {
      const current = value
      value = ''
      return current
    },
    clear() { value = '' }
  }
}

export class Lane {
  constructor(channel, event) {
    this.channel = channel
    this.jobs = new Map()
    this.serial = 0
    this.ready = defer()
    this.ready.promise.catch(() => {})
    channel.binaryType = 'arraybuffer'
    channel.onopen = () => this.ready.resolve()
    channel.onclose = () => this.dispose()
    channel.onmessage = ({ data }) => {
      if (typeof data !== 'string') return event({ event: 'bytes', data })
      let obj
      try { obj = JSON.parse(data) } catch { return }
      const job = this.jobs.get(obj.id)
      if (!job) { event(obj); return }
      if (obj.ok) job.resolve(obj.data)
      else job.reject(new Error(obj.error || '操作失败'))
    }
  }

  get open() { return this.channel.readyState === 'open' }
  send(message) {
    if (!this.open) return false
    try {
      this.channel.send(ArrayBuffer.isView(message) || message instanceof ArrayBuffer ? message : JSON.stringify(message))
      return true
    } catch { return false }
  }

  async call(op, data = {}, ms = 10500) {
    const id = ++this.serial
    const job = defer()
    this.jobs.set(id, job)
    try {
      if (!this.send({ ...data, op, id })) throw new Error('连接尚未就绪')
      return await deadline(job.promise, ms, '主机响应超时')
    } finally { this.jobs.delete(id) }
  }

  dispose() {
    const err = new Error('连接已结束')
    this.ready.reject(err)
    for (const job of this.jobs.values()) job.reject(err)
    this.jobs.clear()
  }
}

class Telemetry {
  constructor() {
    this.previous = null
    this.seq = 0
    this.displayed = 0
    this.composited = 0
    this.presented = sample()
    this.lastIce = null
    this.ping = this.input = null
    this.inputAt = -Infinity
  }

  async report(peer, movie) {
    const stats = await peer.getStats()
    let video, route
    stats.forEach(row => {
      if (row.type === 'inbound-rtp' && (row.kind || row.mediaType) === 'video' && !row.isRemote) video = row
      if (row.type === 'transport' && row.selectedCandidatePairId) this.lastIce = row.selectedCandidatePairId
      if (row.type === 'candidate-pair' && row.state === 'succeeded' && row.nominated) route = row
    })
    route = stats.get(this.lastIce) || route
    const at = sample()
    const base = this.previous
    this.previous = { video, at, count: this.displayed }
    const report = { op: 'stats', seq: ++this.seq, age: at - this.presented, movie,
      latency: at-this.inputAt < 4800 ? this.input : this.ping,
      measuredInput: at-this.inputAt < 4800,
      ice: Number.isFinite(route?.currentRoundTripTime) ? 1000*route.currentRoundTripTime : null }
    // The host writes a sample every few seconds. Preserve the browser's
    // totals even if a whole freeze fell between two of those samples.
    if (Number.isFinite(video?.freezeCount)) report.freezeTotal = video.freezeCount
    if (Number.isFinite(video?.totalFreezesDuration)) report.freezeMs = Math.round(1000*video.totalFreezesDuration)
    if (!video || !base?.video) return report
    const elapsed = at - base.at
    const change = key => clamp(video[key] - base.video[key])
    const emitted = change('jitterBufferEmittedCount')
    const buffered = video.jitterBufferDelay - base.video.jitterBufferDelay
    return Object.assign(report, {
      fps: rate(this.displayed, base.count, elapsed),
      received: Number.isFinite(video.framesDecoded) && Number.isFinite(base.video.framesDecoded)
        ? rate(video.framesDecoded, base.video.framesDecoded, elapsed) : null,
      loss: change('packetsLost'), freeze: change('freezeCount'), dropped: change('framesDropped'),
      pli: change('pliCount'), fir: change('firCount'), nack: change('nackCount'), keys: change('keyFramesDecoded'),
      arrived: change('framesReceived'), presented: change('framesRendered'),
      // Fraction of this interval spent assembling multi-packet frames.
      // Browsers without this statistic must not report an idle network.
      ...(Number.isFinite(video.totalAssemblyTime) && Number.isFinite(base.video.totalAssemblyTime) &&
          change('framesAssembledFromMultiplePackets') >= 8 && elapsed >= 300
        ? { assembly: 1000 * change('totalAssemblyTime') / elapsed } : {}),
      buffer: emitted > 0 && Number.isFinite(buffered) && buffered >= 0 ? 1000 * buffered / emitted : null,
      decode: 1000 * change('totalDecodeTime') / Math.max(1, change('framesDecoded')),
      bitrate: change('bytesReceived') * 8 / elapsed / 1000,
      width: video.frameWidth, height: video.frameHeight
    })
  }
}

const MIC_BLOCKED_ERROR = '这台设备已被主机停用麦克风'

function readMicBlocked(packet) {
  for (const value of [packet?.micBlocked, packet?.blocked, packet?.value, packet?.data?.micBlocked, packet?.data?.blocked, packet?.data]) {
    if (typeof value === 'boolean') return value
  }
  return undefined
}

export class Link {
  constructor(screen, audio, emit, login, options) {
    this.screen = screen
    this.guard = new FrameGuard(screen, (step,probe) => this.repairDecoder(step,probe))
    this.audio = audio
    this.emit = emit
    this.login = login
    this.options = options
    this.playout = new PlayoutClock()
    this.captureMs = 80
    this.encodeAge = 25
    this.appliedLead = 0
    this.playoutConfirmed = -Infinity
    this.repairBegan = this.repairGrace = -Infinity
    this.pendingMedia = false
    this.localRefresh = -Infinity
    this.markBias = null
    this.motionHz = 60
    this.lastCount = null
    this.lastPlayout = -Infinity
    this.abort = new AbortController()
    this.inFlight = new Map()
    this.telemetry = new Telemetry()
    this.lastControl = sample()
    this.sequence = 0
    this.localCursor = false
    this.nextMotion = -Infinity
    this.motionTimer = 0
    this.pendingMotion = null
    this.latestAppearance = 0
    this.layerMark = 0
    this.popupOpen = false
    this.stopped = false
    this.permission = 'locked'
    this.micBlocked = false
    this.mediaGeneration = 0
    this.streaming = false
    this.hold = true
    this.microphone = null
    this.events = []
    this.lastShown = -1
    this.fix = 0
    this.nextRetry = 0
    this.quality = null
    this.connecting = false
    this.closing = false
    this.failed = false
    this.answerReceived = false
    this.iceConnected = false
    this.controlOpened = false
    this.retryIce = false
  }

  get active() { return !this.closing && !this.abort.signal.aborted }
  get labelKey() {
    const {host,authEpoch}=this.portal.record
    return 'pro.deviceLabel.'+host+'.'+authEpoch
  }
  get localLabel() {
    try { return localStorage.getItem(this.labelKey)?.trim() || '' } catch { return '' }
  }
  get ready() { return this.active && this.authorized && this.ctl?.open }
  phase(value, text) {
    if (!this.active) return
    if (this.stage !== value) this.stageSince = performance.now()
    this.stage = value
    this.emit('progress', { value, text })
  }

  get staleNegotiation() {
    return this.active && !this.authorized && !this.ctl?.open && this.stage < 74 &&
      performance.now() - this.stageSince > 6500
  }

  async askPassword(warning = '') {
    const ask = typeof this.login?.password === 'function'
      ? () => this.login.password(warning, this.abort.signal)
      : typeof this.login === 'function'
        ? () => this.login(null, warning, this.abort.signal)
        : null
    if (!ask) throw new Error('请先输入远控密码')
    const response = await ask()
    if (!this.active) throw new DOMException('已取消', 'AbortError')
    const value = typeof response === 'string' ? response : response?.password
    if (response && typeof response === 'object' && 'password' in response) response.password = ''
    if (typeof value !== 'string' || !value.trim()) {
      const error = new DOMException('已取消配对', 'AbortError')
      error.cancelledByUser = true
      throw error
    }
    return transientSecret(value)
  }

  async connect(force = false, previous, preWarning = '') {
    if (this.connecting || !this.active) return
    this.connecting = true
    this.beganAt = sample()
    this.phase(4, '读取电脑信息')
    const record = directory(this.abort.signal)
    const portal = this.portal = new Portal({}, this.abort.signal)
    let secret = null
    const clearSecret = () => { secret?.clear(); secret = null }
    this.clearSecret = clearSecret
    const prompt = typeof this.login?.captcha === 'function'
      ? (...args) => this.login.captcha(...args)
      : typeof this.login === 'function'
        ? (...args) => this.login(...args)
        : null
    let remembered
    try {
      // Check pairing eligibility against the fresh directory before any
      // signaling socket, peer connection or device access begins.
      const paired = await deadline(portal.inspect(force, record), 11000, '读取电脑信息超时')
      if (!this.active) return
      if (!paired) {
        previous?.close()
        previous = undefined
        this.phase(8, '等待输入远控密码')
        this.askedPassword = true
        secret = await this.askPassword(preWarning)
        if (!this.active) return
        this.phase(10, '联系电脑')
      }
      const retryIce = !previous && (Boolean(this.forceRetryIce) || hasDirectRetry())
      this.retryIce = retryIce
      const identity = paired ? Promise.resolve() : portal.provisional()
      const handoff = previous
      previous = undefined
      const signal = portal.open(handoff)
      const local = deadline(this.establish(retryIce), retryIce ? 6500 : 5500, '准备直连超时')
      const progress = (stage, label) => {
        if (stage > this.stage && !portal.closed) this.phase(stage, label)
      }
      const [, , description] = await deadline(Promise.all([
        identity.then(() => progress(13, '联系电脑')),
        signal.then(() => progress(29, retryIce ? '重新准备直连' : '准备直连')),
        local
      ]), 12500, '联系电脑超时')
      if (!this.active) return
      this.phase(43, '等待电脑应答')
      let answer
      try {
        answer = await deadline(
          portal.offer(page, description, n => this.phase(43, '等待应答 · 已补发 ' + n + ' 次')),
          19800, '未收到电脑应答，请检查远控主机')
      } catch (err) {
        if (!this.active || err?.name === 'AbortError') throw err
        throw makeDirectError(safeAnswerError(err), 'answer', 'handshake')
      }
      if (!this.active) return
      this.answerReceived = true
      this.phase(62, '建立直连')
      try {
        await deadline(this.peer.setRemoteDescription(answer), 5500, '应用电脑应答超时')
      } catch (err) {
        if (!this.active || err?.name === 'AbortError') throw err
        const message = err?.message === '应用电脑应答超时'
          ? '已收到电脑应答，但应用应答超时'
          : '已收到电脑应答，但 ICE 直连未打通'
        throw makeDirectError(message, 'ice', 'network')
      }
      if (!this.active) return
      await this.waitForControlChannel(12500)
      if (!this.active) return
      this.controlOpened = true
      clearDirectRetry()
      this.emit('directReady')
      this.phase(74, '验证设备')
      remembered = await portal.authenticate(this.ctl, prompt, secret)
    } catch (err) {
      previous?.close()
      clearSecret()
      portal.close()
      if (this.answerReceived && !this.controlOpened && this.active &&
          err?.name !== 'AbortError' && !err?.cancelledByUser &&
          err?.connectionCause !== 'video' && err?.connectionCause !== 'media') {
        markDirectRetry()
      }
      if (!this.controlOpened) {
        if (this.peer) {
          this.peer.onconnectionstatechange = null
          this.peer.oniceconnectionstatechange = null
          this.peer.onicecandidate = null
          this.peer.onicegatheringstatechange = null
        }
        this.ctl?.dispose()
        this.files?.dispose()
        this.motion?.dispose()
        this.peer?.close()
      }
      throw err
    } finally {
      clearSecret()
      if (this.clearSecret === clearSecret) this.clearSecret = null
    }
    if (!this.active) return
    this.authenticated = true
    this.emit('authenticated')
    if (this.picture.receiver.track.readyState === 'ended') {
      throw new Error('媒体通道已关闭')
    }
    if (remembered === false) this.emit('notice',{text:'浏览器未保存授权，刷新后可能需要重新配对'})
    this.authorized = true
    this.lastPulse = this.lastControl = sample()
    this.phase(83, '确认控制通道')
    this.timer = setInterval(() => this.pulse().catch(() => {}), 1180)
    const label=this.localLabel
    const initialProfile = this.options.profile()
    const form = deviceForm()
    const localCursor = ['win','mac','computer'].includes(form) &&
      !!window.matchMedia?.('(any-pointer: fine)').matches
    const state = await this.call('state',{form,deviceLabel:label,initialProfile,localCursor,
      connectionKind:this.connectionKind,connectionCause:this.connectionCause})
    this.localCursor = localCursor && state.localCursor === true
    if (!label) defaultModel().then(model=>{
      if (!model || !this.ready || this.named || this.localLabel) return
      this.model=model
      return this.call('state',{deviceLabel:model})
    }).catch(()=>{})
    if (!this.active) return
    this.permission = state.access
    this.setMicBlocked(state?.micBlocked)
    this.emit('state', state)
    this.emit('channel', state)
    if (state.pending || state.access === 'locked' || state.power.mode === 'deep') return
    this.phase(90, '请求画面')
    try {
      if (state.profileAccepted) this.quality = initialProfile
      else await this.setQuality(initialProfile)
      if (!this.active || this.stopped || this.permission!==state.access) return
      await this.view({ mode: state.access === 'control' ? 'desktop' : 'isolated' }, true)
      if (this.ready && !this.stopped && this.permission==='control') this.enableDevices()
    } catch (error) {
      if (!this.active || this.stopped || error?.name==='MediaPaused') return
      if (state.access === 'view') { this.emit('unavailable', error.message); return }
      if (!this.ready) throw error
      return this.videoIssue(error)
    }
    if (!this.active || this.stopped || !this.streaming) return
    this.phase(100, '已连接')
  }

  waitForControlChannel(ms = 12500) {
    const pc = this.peer
    const ctl = this.ctl
    const updateIce = () => {
      const ice = pc?.iceConnectionState
      const conn = pc?.connectionState
      if (ice === 'connected' || ice === 'completed' || conn === 'connected') {
        this.iceConnected = true
        if (!ctl?.open && this.active) this.phase(68, '打开控制通道')
      }
      return { ice, conn }
    }
    if (ctl?.open) {
      this.iceConnected = true
      return Promise.resolve()
    }
    return new Promise((resolve, reject) => {
      let settled = false
      let timer = 0
      const cleanup = () => {
        clearTimeout(timer)
        timer = 0
        if (this.onDirectState === check) this.onDirectState = null
        this.abort.signal.removeEventListener('abort', onAbort)
      }
      const finish = (ok, err) => {
        if (settled) return
        settled = true
        cleanup()
        if (ok) resolve()
        else reject(err)
      }
      const failForState = (preferIce = false) => {
        if (!this.active) {
          finish(false, new DOMException('已取消', 'AbortError'))
          return
        }
        updateIce()
        if (preferIce || !this.iceConnected) {
          finish(false, makeDirectError('已收到电脑应答，但 ICE 直连未打通', 'ice', 'network'))
        } else {
          finish(false, makeDirectError('直连已连通，但控制通道未打开', 'channel', 'channel'))
        }
      }
      const onAbort = () => finish(false, new DOMException('已取消', 'AbortError'))
      const check = () => {
        if (settled) return
        if (!this.active) return onAbort()
        if (ctl?.open) {
          this.iceConnected = true
          finish(true)
          return
        }
        const { ice, conn } = updateIce()
        if (ice === 'failed' || ice === 'closed') {
          failForState(true)
          return
        }
        if (conn === 'failed' || conn === 'closed') {
          failForState(!this.iceConnected)
          return
        }
        const readyState = ctl?.channel?.readyState
        if (readyState === 'closing' || readyState === 'closed') {
          failForState(false)
        }
      }
      this.onDirectState = check
      this.abort.signal.addEventListener('abort', onAbort, { once: true })
      ctl.ready.promise.then(
        () => {
          if (ctl.open) {
            this.iceConnected = true
            finish(true)
          } else {
            failForState(false)
          }
        },
        () => failForState(false)
      )
      check()
      if (!settled) timer = setTimeout(() => failForState(false), ms)
    })
  }

  async establish(retryIce = false) {
    const pc = this.peer = new RTCPeerConnection({ iceServers: servers, bundlePolicy: 'max-bundle',
      rtcpMuxPolicy: 'require', iceCandidatePoolSize: 0 })
    this.picture = pc.addTransceiver('video', { direction: 'recvonly' })
    this.voice = pc.addTransceiver('audio', { direction: 'sendrecv' })
    const preferred = window.RTCRtpReceiver?.getCapabilities?.('video')?.codecs
      ?.filter(c => /video\/(H264|rtx)$/i.test(c.mimeType))
    if (preferred?.some(c => /h264/i.test(c.mimeType)) && this.picture.setCodecPreferences) {
      try { this.picture.setCodecPreferences(preferred) } catch { /* Host selects AVC. */ }
    }
    this.ctl = new Lane(pc.createDataChannel('control'), value => this.control(value))
    this.motion = new Lane(pc.createDataChannel('motion', { ordered: false, maxRetransmits: 0 }), () => {})
    this.motion.channel.bufferedAmountLowThreshold = 192
    this.motion.channel.onbufferedamountlow = () => this.flushMotion()
    this.files = new Lane(pc.createDataChannel('files'), data => this.emit('file', data))
    this.ctl.channel.addEventListener('close', () => {
      if (!this.active) return
      if (!this.controlOpened) {
        this.onDirectState?.()
        return
      }
      this.fail('控制通道已断开','channel')
    })
    pc.ontrack = ({ track }) => {
      if (!this.active) return
      const screen = track.kind === 'video'
      track.addEventListener('ended', () => {
        if (!this.active) return
        if (screen) {
          if (!this.controlOpened) return
          this.fail('画面通道已关闭','video')
        } else this.audioEnded()
      }, {once:true})
      const el = screen ? this.screen : this.audio
      el.srcObject = new MediaStream([track])
      if (screen) {
        el.muted = true
        this.watch()
        el.play().catch(() => this.active && this.emit('tapVideo'))
      }
      this.movie(this.options.movie)
    }
    const onTransportState = () => {
      if (!this.active) return
      const ice = pc.iceConnectionState
      const conn = pc.connectionState
      if (ice === 'connected' || ice === 'completed' || conn === 'connected') {
        this.iceConnected = true
        if (this.answerReceived && !this.controlOpened && !this.ctl?.open) {
          this.phase(68, '打开控制通道')
        }
      }
      if (!this.controlOpened) {
        this.onDirectState?.()
        return
      }
      if (conn === 'failed') this.fail('网络连接已中断','network')
      else if (ice === 'failed') this.fail('两端无法直连','network')
    }
    pc.onconnectionstatechange = onTransportState
    pc.oniceconnectionstatechange = onTransportState

    const iceBudget = retryIce ? RETRY_ICE_BUDGET_MS : FAST_ICE_BUDGET_MS
    const iceTail = retryIce ? RETRY_ICE_TAIL_MS : FAST_ICE_TAIL_MS
    const enough = defer()
    let tailTimer = 0
    let budgetTimer = 0
    let settled = false
    const finish = () => {
      if (settled) return
      settled = true
      clearTimeout(tailTimer)
      clearTimeout(budgetTimer)
      tailTimer = budgetTimer = 0
      pc.onicecandidate = null
      pc.onicegatheringstatechange = null
      this.abort.signal.removeEventListener('abort', finish)
      enough.resolve()
    }
    this.abort.signal.addEventListener('abort', finish, { once: true })
    pc.onicegatheringstatechange = () => {
      if (pc.iceGatheringState === 'complete') finish()
    }
    pc.onicecandidate = e => {
      if (!e.candidate || (!e.candidate.candidate && !e.candidate.type)) {
        finish()
        return
      }
      if (tailTimer) return
      if (isUdpSrflx(e.candidate, retryIce)) {
        tailTimer = setTimeout(finish, iceTail)
      }
    }
    try {
      const offer = await pc.createOffer()
      if (!this.active) throw new DOMException('已取消', 'AbortError')
      const gatherStart = sample()
      await pc.setLocalDescription(offer)
      if (!this.active) throw new DOMException('已取消', 'AbortError')
      if (pc.iceGatheringState === 'complete') finish()
      if (!settled) {
        const remaining = Math.max(1, Math.round(iceBudget - (sample() - gatherStart)))
        budgetTimer = setTimeout(finish, remaining)
        await enough.promise
      }
    } catch (err) {
      if (!this.active || err?.name === 'AbortError') throw err
      throw new Error('准备直连失败')
    } finally {
      finish()
    }
    if (!this.active || !pc.localDescription?.sdp) throw new DOMException('已取消', 'AbortError')
    return pc.localDescription.sdp
  }

  repairDecoder(reset, probe) {
    if (!this.ready || this.stopped || document.hidden || this.permission==='locked') return
    if (reset==='source') {
      this.ctl.send({op:'refresh',restart:true})
      return
    }
    if (reset==='resume') {
      this.videoIssue(new Error('画面解码异常，正在重新获取同一画面')).catch(()=>{})
      return
    }
    if (reset) this.resumePresentation(true)
    this.ctl.send({op:'refresh',decoder:reset,probe})
  }

  resumePresentation(rebind = false) {
    const track = this.picture?.receiver?.track
    if (!this.active || this.stopped || document.hidden || this.permission==='locked' ||
        track?.readyState !== 'live') return false
    if (rebind) {
      try { this.screen.srcObject = new MediaStream([track]) } catch { return false }
      this.localRefresh = sample()
    }
    // A suspended compositor can drop the outstanding one-shot callback.
    // Re-arm the observer without ever acknowledging an undisplayed frame.
    this.watch()
    this.screen.play().catch(() => this.active && this.emit('tapVideo'))
    return true
  }

  watch() {
    const el = this.screen
    if (this.videoCallback != null) el.cancelVideoFrameCallback?.(this.videoCallback)
    if (this.raf != null) cancelAnimationFrame(this.raf)
    this.videoCallback = this.raf = null
    const generation = this.watchGeneration = (this.watchGeneration || 0) + 1
    const onFrame = (at, meta) => {
      if (!this.active || generation !== this.watchGeneration) return
      // Older WebViews can advance currentTime even while the decoder is
      // frozen. Prefer the number of actual, non-dropped video pictures.
      let changed = !!meta, verified = !!meta
      if (!meta) {
        const q = el.getVideoPlaybackQuality?.()
        const count = Number.isFinite(q?.totalVideoFrames)
          ? q.totalVideoFrames-(q.droppedVideoFrames||0) : el.webkitDecodedFrameCount
        changed = Number.isFinite(count) ? count>0 && count!==this.lastCount : el.currentTime!==this.lastShown
        verified = Number.isFinite(count)
        this.lastCount = count
      }
      if (el.readyState >= 2 && el.videoWidth && changed && !this.stopped &&
          this.permission !== 'locked' && !document.hidden && this.guard.accept(meta,sample())) {
        if (this.options.movie && this.options.sound && !this.hold && !this.pendingMedia)
          this.playout.frame(meta,this.voice?.receiver)
        const composed = meta?.presentedFrames
        const last = this.telemetry.composited
        const count = composed && last && composed > last ? Math.min(240, composed-last) : 1
        this.telemetry.composited = composed || 0
        this.lastShown = el.currentTime
        this.latestAppearance = sample()
        this.frameVerified = verified
        if (this.awaitRepairFrame && this.latestAppearance>this.awaitRepairFrame) {
          this.awaitRepairFrame = 0
          this.emit('repairShown')
        }
        this.shownRtp = meta?.rtpTimestamp
        this.presentLayers(true)
        this.telemetry.presented = this.latestAppearance
        this.telemetry.displayed += count
        this.fix = 0
        if (!this.hold) this.frameReady()
      }
      if (el.requestVideoFrameCallback) this.videoCallback = el.requestVideoFrameCallback(onFrame)
      else this.raf = requestAnimationFrame(t => onFrame(t, null))
    }
    if (el.requestVideoFrameCallback) this.videoCallback = el.requestVideoFrameCallback(onFrame)
    else onFrame(0, null)
  }

  frameReady() {
    if (!this.streaming && !this.stopped) {
      this.everShown = this.streaming = true
      this.emit('frame', { width:this.screen.videoWidth,height:this.screen.videoHeight })
    }
    const ticket = this.receipt
    if (!ticket || this.reported || this.reporting || !this.frameVerified) return
    this.reporting = true
    requestAnimationFrame(()=>{
      this.reporting = false
      if (!this.ready || this.receipt!==ticket || this.hold || document.hidden || this.stopped ||
          this.permission==='locked' || this.guard.blocked || !this.frameVerified ||
          this.screen.readyState<2 || this.screen.paused || !this.screen.videoWidth ||
          this.screen.getClientRects().length===0 || !document.getElementById('connect')?.hidden) return
      const browserMs = Math.min(3600000, Math.max(0, Math.round(sample()-this.beganAt)))
      if(this.ctl.send({op:'visible',ticket,browserMs})) this.reported = true
    })
  }

  presentLayers(newFrame) {
    const pending = this.nextLayers
    if (!pending) return
    if (Number.isInteger(pending.rtp) && Number.isInteger(this.shownRtp)) {
      // A reliable control message can beat the video by many frames in
      // movie mode. Compare unsigned RTP ticks, including clock rollover.
      if (((this.shownRtp - pending.rtp) >>> 0) >= 0x80000000) return
    } else if (!newFrame) return
    this.layerMark = pending.mark
    this.popupOpen = pending.popup
    this.nextLayers = null
  }

  control(packet) {
    if (!this.active) return
    this.lastControl = sample()
    const ticket = packet.event === 'state' ? packet.data?.frameTicket : packet.frameTicket
    if (Number.isInteger(ticket) && ticket !== this.motionTicket) {
      this.cancelMotion()
      this.motionTicket = ticket
    }
    if (packet.event==='layers' && Number.isInteger(packet.mark)) {
      this.nextLayers = { mark:packet.mark, popup:packet.popup === true, rtp:packet.rtp }
      this.presentLayers(false)
      return
    }
    if (packet.event==='audioEnded') return this.audioEnded()
    if (packet.event==='decoderCheck') return this.guard.confirm(packet.probe,packet.green)
    if (packet.event==='resumed') {
      this.awaitRepairFrame = sample()
      if (!this.reported && packet.frameTicket && !this.stopped && !this.hold)
        this.receipt = packet.frameTicket
    }
    if (packet.event==='switch' && packet.step==='repair' || packet.event==='fitting' && packet.active) {
      this.mediaRepair(true)
    } else if (packet.event==='resumed' || packet.event==='repairFailed' || packet.event==='fitting') {
      this.mediaRepair(false)
    }
    if (packet.event==='state' || packet.event==='access') {
      const access = packet.access || packet.data?.access
      if (access !== 'control' || packet.pending || packet.data?.pending) this.cancelMotion()
      if (this.permission === 'control' && access !== 'control') this.releaseMic()
      this.permission = access
    }
    if (packet.event === 'state') {
      this.setMicBlocked(packet.data?.micBlocked)
    } else if (packet.event === 'micBlocked') {
      this.setMicBlocked(readMicBlocked(packet))
    }
    if (packet.event === 'pong') this.telemetry.ping = this.lastControl - packet.stamp
    else if (packet.event === 'input') {
      const start = this.inFlight.get(packet.seq)
      if (start) {
        this.telemetry.input = this.lastControl - start
        this.telemetry.inputAt = this.lastControl
      }
      this.inFlight.delete(packet.seq)
    } else if (packet.event === 'state') {
      const queue = packet.data?.audio?.queueMs
      const v = packet.data?.video
      if (packet.data?.switching && !this.hold) this.mediaRepair(true)
      else if (!packet.data?.switching && this.pendingMedia) this.mediaRepair(false)
      // Do not align an audio stream to the age of a static slide. A
      // low-refresh source in motion is different: it can already be late.
      const stable = !this.hold && !this.pendingMedia && !this.stopped && !packet.data?.switching &&
        !this.guard.blocked && !document.hidden && this.permission==='control'
      const moving = stable && v?.sourceState === 'motion' && v.newFrameFps >= 7
      if (moving && Number.isFinite(v.sourceAgeMs)) {
        this.encodeAge += .24*(Math.min(210,Math.max(5,v.sourceAgeMs+(v.pipeMs||0)))-this.encodeAge)
        this.motionHz += .3*(Math.min(120,v.newFrameFps)-this.motionHz)
      }
      if (Number.isFinite(queue)) {
        this.captureMs += .26*(Math.min(210,Math.max(20,queue))-this.captureMs)
        if (stable && this.options.movie && this.options.sound) {
          this.adjustMovie(packet.data?.timing,sample(),moving)
        }
      }
      this.emit('state', packet.data)
    }
    else if (packet.event) this.emit(packet.event, packet)
  }

  mediaRepair(starting, now = sample()) {
    if (starting) {
      // Renewals do not extend this deadline. A lost completion must never
      // leave an overlay or stall recovery indefinitely.
      if (this.latestAppearance>this.repairBegan || !Number.isFinite(this.repairBegan)) this.repairBegan=now
      this.pendingMedia = true
      this.repairGrace = this.repairBegan+16500
    } else if (this.pendingMedia) {
      this.pendingMedia = false
      this.changeSourceTiming(now)
      this.repairGrace = Math.min(this.repairBegan+17500,now+1750)
    }
  }

  recoverVideo(data, now = sample()) {
    if (this.hold || this.stopped || !this.streaming || document.hidden || this.permission==='locked') return
    if (this.guard.blocked && data.age<8000) return
    const busy = now<this.repairGrace && data.age<18500
    if (data.age>1600 && this.fix<1) {
      this.fix = 1
      this.resumePresentation()
      this.ctl.send({op:'refresh'})
    } else if (data.age>3200 && this.fix<2 && !busy) {
      this.fix = 2
      // If the decoder is still producing pictures but the element stopped
      // presenting, rebind that same track once. Never create another peer.
      if (data.received>0 && now-this.localRefresh>12000 && this.resumePresentation(true)) {
        this.ctl.send({op:'refresh'})
        return
      }
      this.ctl.send({op:'refresh',restart:true})
    } else if (data.age>10400 && !busy) {
      return this.videoIssue(new Error('画面接收中断'))
    }
  }

  async pulse() {
    if (!this.ready) return
    const now = sample()
    const late = now-this.lastPulse>3250
    this.lastPulse = now
    const detached = this.peer.iceConnectionState === 'disconnected' || this.peer.connectionState === 'disconnected'
    const silent = this.streaming && !this.stopped && !this.hold && now-this.telemetry.presented>3500
    const maximum = detached ? 4300 : (silent && !this.pendingMedia ? 5600 : 11500)
    const overdue = now-this.lastControl>maximum
    if (!overdue) this.probeDeadline = 0
    if (overdue && !document.hidden) {
      // On a delayed JS turn a pong and a picture may both be queued.
      // Give them a single heartbeat to run. No rolling grace period.
      if (late && !this.probeDeadline && !detached) this.probeDeadline = now+1050
      if (!this.probeDeadline || now>=this.probeDeadline || detached)
        return this.fail(detached ? '网络直连已中断' : '电脑未回应',detached?'network':'timeout')
    }
    this.ctl.send({ op: 'ping', stamp: now })
    if (overdue && this.probeDeadline) return
    if (this.stopped || document.hidden || this.hold) return
    // The stats service can be stalled while control pings continue to work.
    // Always use the most recent compositor time, including after an await.
    const localCheck = () => {
      if (this.ready) return this.recoverVideo({age:sample()-this.telemetry.presented})
    }
    if (this.probing) return localCheck()
    this.probing = true
    try {
      let data
      try { data = await deadline(this.telemetry.report(this.peer, this.options.movie),1600,'统计暂不可用') }
      catch { return await localCheck() }
      if (!this.ready || this.stopped || this.hold || document.hidden) return
      data.age = Math.max(0,sample()-this.telemetry.presented)
      if (data.movie && this.options.sound && this.permission==='control') {
        data.syncLead = this.appliedLead
        const estimate = this.playout.estimate(sample())
        if (estimate!=null) data.syncOffset = estimate
      }
      this.emit('telemetry', data)
      this.ctl.send(data)
      await this.recoverVideo(data)
    } finally { this.probing = false }
  }

  call(op, args, ms) {
    if (!this.ready) return Promise.reject(new Error('请等待电脑连接'))
    const result = this.ctl.call(op, args, ms)
    return op === 'state' ? result.then(state => {
      if (this.active) this.setMicBlocked(state?.micBlocked)
      return state
    }) : result
  }

  cancelMotion() {
    if (this.motionTimer) clearTimeout(this.motionTimer)
    this.pendingMotion = null
    this.motionTimer = 0
    this.nextMotion = -Infinity
  }

  flushMotion() {
    const item = this.pendingMotion
    if (!item) return
    if (!this.ready || this.hold || this.stopped || this.permission !== 'control' ||
        document.hidden || item.mark !== this.layerMark || item.frameTicket !== this.motionTicket) {
      this.cancelMotion()
      return
    }
    const now = sample()
    const lane = this.motion?.open ? this.motion : this.ctl
    // Limit a high-polling mouse to 120 packets/s. If SCTP is busy, keep
    // just the newest position rather than queuing a trail of old points.
    const busy = lane.channel.bufferedAmount > 384
    if (!busy && now >= this.nextMotion && lane.send(item)) {
      this.cancelMotion()
      this.nextMotion = now + 1000/120
      return
    }
    if (!this.motionTimer) {
      this.motionTimer = setTimeout(() => {
        this.motionTimer = 0
        this.flushMotion()
      },busy ? 40 : now >= this.nextMotion ? 20 : Math.max(2,Math.ceil(this.nextMotion-now)))
    }
  }

  input(op, data) {
    const moving = op === 'pointer' && data.do === 'move'
    if (!moving) this.cancelMotion()
    if (!this.ready || this.hold || this.stopped || this.permission !== 'control') return
    const seq = ++this.sequence
    if (moving) {
      this.pendingMotion = { ...data, op, seq, ack:false, mark:this.layerMark, frameTicket:this.motionTicket }
      this.flushMotion()
      return
    }
    const ack = data.do !== 'relative' && data.do !== 'clear'
    if (ack) {
      this.inFlight.set(seq, sample())
      if (this.inFlight.size > 48) this.inFlight.delete(this.inFlight.keys().next().value)
    }
    this.ctl.send({ ...data, op, seq, ack, ...(op==='pointer' ? {mark:this.layerMark} : {}) })
  }

  async nameDevice(value) {
    this.named=true
    const name=Array.from(value.trim()).slice(0,24).join('')
    const deviceLabel=name || this.model || await defaultModel()
    const state=await this.call('state',{form:deviceForm(),deviceLabel})
    try {
      if (name) localStorage.setItem(this.labelKey,name)
      else localStorage.removeItem(this.labelKey)
    } catch { this.emit('notice',{text:'本次已改名，浏览器未保存'}) }
    if (this.active) this.emit('state',state)
  }

  async setQuality(profile, quiet = false) {
    const result = await this.call('quality', profile)
    this.quality = profile
    if (!quiet && result.tip) this.emit('notice', { text: result.tip })
  }

  async view(spec, initial = false) {
    this.cancelMotion()
    this.hold = true
    this.stopped = false
    this.guard.clear()
    const before = this.latestAppearance
    if (!initial) this.emit('transition', spec)
    try {
      this.awaitRepairFrame = 0
      const result = await this.call('view',{...spec,confirmDisplay:true},15500)
      const ack = sample()
      this.guard.begin(result.video,ack,!initial)
      if (initial) this.phase(97, '等待首帧')
      this.screen.play().catch(() => this.emit('tapVideo'))
      const next = initial ? before : ack
      let retry = 0
      while (this.active && this.latestAppearance <= next) {
        if (this.stopped || this.permission === 'locked') throw new DOMException('画面已暂停','MediaPaused')
        const elapsed = sample() - ack
        if (elapsed > 950 && !retry && !this.guard.blocked && !document.hidden) {
          this.resumePresentation()
          this.ctl.send({ op:'refresh' })
          retry = 1
        }
        if (elapsed > 2300 && retry === 1 && !this.guard.blocked && !document.hidden) {
          if (sample()-this.localRefresh>12000) this.resumePresentation(true)
          this.ctl.send({ op:'refresh',restart:true })
          retry = 2
        }
        if (elapsed > 8200) throw new Error('未收到新画面，请重新选择窗口')
        await delay(24)
      }
      if (!this.active) throw new DOMException('已断开','AbortError')
      if (this.stopped || this.permission === 'locked') throw new DOMException('画面已暂停','MediaPaused')
      this.changeSourceTiming(sample())
      this.receipt = result.frameTicket
      this.motionTicket = result.frameTicket
      this.emit('selected', { ...result, spec })
      this.frameReady()
      return result
    } finally {
      this.hold = false
      if (!initial) this.emit('settled')
    }
  }

  async videoIssue(error) {
    if (!this.ready || this.stopped || this.permission === 'locked') return
    const access = this.permission
    try {
      // Keep a working authenticated data channel alive while restarting media.
      // 'hide' releases the worker and audio but retains the chosen target.
      const state = await this.park('stalled')
      if (!this.ready || this.permission !== access || state.pending || state.power.mode === 'deep') return
      const text = error?.message || '画面暂时不可用'
      if (access === 'view') this.emit('unavailable',text)
      else this.emit('sourceLost',{text,retry:true,revision:state.revision})
    } catch {
      if (this.active && this.permission === access) this.fail('电脑未回应画面请求')
    }
  }

  async park(reason='background') {
    this.input('key', { do: 'clear' })
    this.stopped = true
    this.frameVerified = false
    this.receipt = this.awaitRepairFrame = 0
    this.guard.clear()
    this.streaming = false
    this.releaseMic()
    this.audio.pause()
    return this.call('hide',{reason})
  }

  alignment() {
    if (!this.options.sound || this.permission !== 'control') return 0
    // Audio is held before Opus encoding; the video pipeline takes the latest
    // frame. Offset only presentation, leaving the control channel untouched.
    const sourceDelay = Math.min(85,Math.max(0,1000/this.motionHz-17))
    const lead = this.captureMs + 100 - this.encodeAge - .7*sourceDelay
    return Math.round(Math.max(5,Math.min(220,lead))/5)*5
  }

  changeSourceTiming(now) {
    // Preserve the working playout targets and audio track. The new source
    // has its own capture cadence and cannot use the old picture timestamps.
    this.playout.reset()
    this.markBias = null
    this.playoutConfirmed = now
    this.encodeAge = 25
    this.motionHz = 60
  }

  adjustMovie(timing, now, moving = true) {
    const measured = this.playout.observe(timing,now)
    const elapsed = now-this.lastPlayout
    if (Number.isFinite(measured) && this.playout.spread<185) {
      this.playoutConfirmed = now
      if (elapsed<2050) return
      this.markBias = this.markBias==null ? measured : .65*measured+.35*this.markBias
      if (Math.abs(this.markBias)<18) return
      const step = Math.max(-90,Math.min(65,.8*this.markBias))
      const next = Math.max(5,Math.min(220,Math.round((this.appliedLead+step)/5)*5))
      if (Math.abs(next-this.appliedLead)>=10) {
        this.applyPlayout(true,next)
        this.markBias = null
      }
    } else if (moving && now-this.playoutConfirmed>6000 && elapsed>3500) {
      const delta = this.alignment()-this.appliedLead
      if (Math.abs(delta)>=25) this.applyPlayout(true,this.appliedLead+Math.min(40,Math.max(-40,delta)))
    }
  }

  movie(enabled) {
    this.playout.reset()
    this.markBias = null
    this.playoutConfirmed = -Infinity
    this.applyPlayout(enabled, enabled ? this.alignment() : 0)
  }

  applyPlayout(enabled, lead) {
    this.lastPlayout = sample()
    this.appliedLead = lead
    for (const [receiver, normal] of [[this.picture?.receiver, 0], [this.voice?.receiver, 155]]) {
      if (!receiver) continue
      const ms = enabled ? 230+(receiver===this.picture?.receiver ? this.appliedLead : 0) : normal
      try {
        if ('jitterBufferTarget' in receiver) receiver.jitterBufferTarget = ms
        else if ('playoutDelayHint' in receiver) receiver.playoutDelayHint = ms / 1000
      } catch { /* Native lip-sync remains enabled. */ }
    }
  }

  audioEnded() {
    if (this.lostSound || !this.active) return
    this.lostSound = true
    this.audio.pause()
    if (this.options.sound) this.emit('audioError',new Error('声音通道已断开，画面仍可操作。重新连接可恢复声音。'))
  }

  async sound(active) {
    if (active && this.lostSound) throw new Error('重新连接可恢复电脑声音')
    const element = this.audio
    if (!active) element.pause()
    const play = active ? element.play().then(() => true, () => false) : null
    await this.call('audio', { role: 'desktop', enabled: active })
    if (this.options.movie) this.movie(true)
    if (active && !await Promise.race([play, delay(1700).then(() => !element.paused)])) this.emit('tapAudio')
  }

  enableDevices() {
    if (this.options.sound) this.sound(true).catch(e => this.active && this.emit('audioError', e))
    if (this.options.mic && !this.micBlocked && !this.microphone) this.mic(true).catch(e => this.active && this.emit('micError', e))
  }

  micPending() {
    return Boolean(this.micJob &&
      (this.micJob.epoch === this.mediaGeneration || this.micJob.resume === this.mediaGeneration))
  }

  setMicBlocked(blocked) {
    if (typeof blocked !== 'boolean') return
    this.micBlocked = blocked
    if (blocked && (this.microphone || this.micPending())) this.releaseMic()
  }

  get requesting() { return !this.micBlocked && this.micPending() }

  releaseMic() {
    this.mediaGeneration++
    this.microphone?.getTracks().forEach(t => t.stop())
    this.microphone = null
    this.voice?.sender.replaceTrack(null).catch(() => {})
    this.emit('mic', false)
  }

  async mic(enable) {
    if (!enable) {
      this.releaseMic()
      await this.call('audio', { role: 'mic', enabled: false })
      return
    }
    if (this.micBlocked) throw new Error(MIC_BLOCKED_ERROR)
    if (!navigator.mediaDevices?.getUserMedia) throw new Error('此内置浏览器不提供麦克风，请用系统浏览器打开原网址')
    const wanted = () => this.ready && !this.playing && !this.stopped && this.permission === 'control' && this.options.mic && !this.micBlocked
    if (!wanted() || this.microphone) return
    if (this.micJob) {
      // A permission prompt can survive backgrounding the tab. Remember a
      // new explicit request without opening a second prompt in parallel.
      this.micJob.resume = this.mediaGeneration
      return
    }
    const job = this.micJob = { epoch:this.mediaGeneration }
    const valid = () => job.epoch === this.mediaGeneration && wanted()
    let input
    try {
      input = await navigator.mediaDevices.getUserMedia({ audio: {
        echoCancellation: true, noiseSuppression: true, autoGainControl: true }, video: false })
      if (!valid()) {
        input.getTracks().forEach(t => t.stop())
        return
      }
      this.microphone = input
      const track = input.getAudioTracks()[0]
      if (!track || track.readyState === 'ended') throw new Error('麦克风已断开')
      track.onended = () => {
        if (this.active && this.microphone === input) this.mic(false).catch(() => {})
      }
      await this.call('audio', { role: 'mic', enabled: true })
      if (!valid()) {
        if (this.microphone === input) this.releaseMic()
        if (this.ready) this.call('audio', { role:'mic', enabled:false }).catch(() => {})
        return
      }
      await this.voice.sender.replaceTrack(track)
      if (valid() && this.microphone === input) this.emit('mic', true)
    } catch (e) {
      const relevant = valid() || (!input && wanted() && job.resume === this.mediaGeneration)
      if (input && this.microphone === input) this.releaseMic()
      if (this.ready && input) this.call('audio', { role:'mic', enabled:false }).catch(() => {})
      if (relevant) throw e
    } finally {
      this.micJob = null
      if (input && wanted() && !this.microphone && job.resume === this.mediaGeneration &&
          job.epoch !== this.mediaGeneration) await this.mic(true)
    }
  }

  fail(message, cause='media') {
    if (!this.active || this.failed) return
    this.failed = true
    this.emit('error', Object.assign(new Error(message),{connectionCause:cause}))
  }

  close(preserveSignal = false, carry = false) {
    if (!this.active) return
    this.cancelMotion()
    if (this.motion?.channel) this.motion.channel.onbufferedamountlow = null
    this.clearSecret?.()
    this.clearSecret = null
    const transport = preserveSignal && this.authorized ? this.portal?.handoff() : undefined
    const canCarry = Boolean(carry && transport && this.ready && this.permission === 'control' &&
      this.peer?.connectionState === 'connected')
    this.closing = true
    let done = false, expiry
    const finish = () => {
      if (done) return
      done = true
      clearTimeout(expiry)
      this.ctl?.send({ op: 'bye' })
      this.ctl?.dispose()
      this.peer?.close()
    }
    // Only the replacement offer can use this channel, and only on a live
    // same-page reconnect. Immediately detach the UI, mic and user input.
    if (canCarry) {
      const drop = transport.close
      transport.close = () => { finish(); drop() }
      transport.finish = finish
      transport.ask = offer => done ? null : this.ctl.call('rejoin',{offer},1050)
      expiry = setTimeout(finish,3100)
    } else finish()
    this.abort.abort()
    this.guard.clear()
    clearInterval(this.timer)
    this.releaseMic()
    this.files?.dispose()
    this.motion?.dispose()
    if (this.videoCallback) this.screen.cancelVideoFrameCallback?.(this.videoCallback)
    if (this.raf) cancelAnimationFrame(this.raf)
    this.screen.srcObject = null
    this.audio.srcObject = null
    return transport
  }
}
