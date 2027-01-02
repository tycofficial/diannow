// Browser trust and short-lived signaling. No credential is stored in localStorage.
const utf = new TextEncoder()
const decode = new TextDecoder()
const text = value => utf.encode(value)
const subtle = crypto.subtle
const scope = 'DiannowPro/1'
const algorithm = { name: 'ECDH', namedCurve: 'P-256' }
const signKey = bytes => subtle.importKey('raw', bytes, { name: 'HMAC', hash: 'SHA-256' }, false, ['sign'])
const sign = (key, message) => subtle.sign('HMAC', key, text(message))
const random = count => crypto.getRandomValues(new Uint8Array(count))
export const hex = bytes => Array.from(new Uint8Array(bytes), x => x.toString(16).padStart(2, '0')).join('')
export const identifier = () => hex(random(16))

export function binary(bytes) {
  const value = new Uint8Array(bytes)
  let result = ''
  for (let i = 0; i < value.length; i += 8192) result += String.fromCharCode(...value.subarray(i, i + 8192))
  return btoa(result).replaceAll('+', '-').replaceAll('/', '_').replace(/=+$/, '')
}

export function unbinary(input) {
  const raw = atob(input.replaceAll('-', '+').replaceAll('_', '/'))
  return Uint8Array.from(raw, c => c.charCodeAt(0))
}

export function defer() {
  let resolve, reject
  const promise = new Promise((yes, no) => { resolve = yes; reject = no })
  return { promise, resolve, reject }
}

export function deadline(work, ms, message) {
  let timer
  const expired = new Promise((_, reject) => {
    timer = setTimeout(() => reject(new Error(message)), ms)
  })
  return Promise.race([work, expired]).finally(() => clearTimeout(timer))
}

let dbPromise, delayedUntil = 0
const memory = new Map()
function database() {
  if (!dbPromise) {
    const opening = new Promise((resolve, reject) => {
      const req = indexedDB.open('diannow-trusted-browser', 1)
      req.onupgradeneeded = () => {
        if (!req.result.objectStoreNames?.contains?.('credentials')) req.result.createObjectStore('credentials')
      }
      req.onerror = () => reject(req.error || new Error('浏览器授权记录不可读'))
      req.onsuccess = () => {
        const db = req.result
        delayedUntil = 0
        db.onversionchange = db.onclose = () => {
          db.close()
          if (dbPromise === opening) dbPromise = null
        }
        resolve(db)
      }
    })
    opening.catch(() => { if (dbPromise === opening) dbPromise = null })
    dbPromise = opening
  }
  return dbPromise
}

async function stored(name, value) {
  const write = value !== undefined
  if (write) memory.set(name,value)
  else if (memory.has(name)) return memory.get(name)
  if (Date.now()<delayedUntil && name!=='access') return write ? false : undefined
  try {
    // A slow initial open must not permanently turn all future writes into
    // memory-only operations. A late success is usable for the pairing save.
    const db = await deadline(database(),5500,'浏览器授权记录读取超时')
    const job = new Promise((resolve, reject) => {
      const tx = db.transaction('credentials', write ? 'readwrite' : 'readonly')
      const store = tx.objectStore('credentials')
      const op = write ? store.put(value,name) : store.get(name)
      const fail = () => reject(new Error('授权未能保存在浏览器'))
      tx.oncomplete = () => resolve(write ? true : op.result)
      tx.onerror = tx.onabort = op.onerror = fail
    })
    return await deadline(job,4500,'授权记录处理超时')
  } catch {
    dbPromise = null
    delayedUntil = Date.now()+3500
    return write ? false : memory.get(name)
  }
}

// A fresh, non-redirected directory is required on every reconnect. The
// parser may already have started the first GET, even on a slow mobile link.
export async function directory(signal) {
  if (!isSecureContext || !subtle) throw new Error('请在浏览器中用 HTTPS 打开原网址')
  const head = document.getElementById('directory-start')
  let lookup = head?.lookup
  if (head) delete head.lookup
  if (lookup && performance.now()-lookup.at>=8500) {
    lookup.controller.abort()
    lookup = null
  }
  const controller = lookup?.controller || new AbortController()
  const abort = () => controller.abort()
  if (signal?.aborted) abort()
  else signal?.addEventListener('abort',abort,{once:true})
  const timer = lookup ? null : setTimeout(abort,8500)
  let d
  try {
    if (lookup) d = await lookup.request
    else {
      const response = await fetch('./wifi/host-directory.json',{
        cache:'no-store', credentials:'omit', redirect:'error', signal:controller.signal
      })
      if (!response.ok) throw new Error('暂时读不到电脑信息')
      d = await response.json()
    }
  } catch (error) {
    if (controller.signal.aborted) throw new Error('暂时无法读取电脑信息')
    throw error
  } finally {
    signal?.removeEventListener('abort',abort)
    clearTimeout(timer)
  }
  if (!/^dn24-[a-f0-9]{32}$/.test(d.host) || !/^[\w-]{87}$/.test(d.publicKey)
    || !/^[a-f0-9]{32}$/.test(d.authEpoch) || d.captchaRequired !== true) throw new Error('电脑配对信息不完整')
  return d
}

async function provisional(d) {
  let mine = await stored('browser-ecdh-v1')
  if (!mine?.privateKey || !mine?.publicKey) {
    mine = await subtle.generateKey(algorithm, false, ['deriveBits'])
    await stored('browser-ecdh-v1', mine)
  }
  const pub = await subtle.exportKey('raw', mine.publicKey)
  const point = binary(pub)
  const handle = 'r-' + hex(await subtle.digest('SHA-256', pub)).slice(0, 32)
  const pinned = await subtle.importKey('raw', unbinary(d.publicKey), algorithm, false, [])
  const shared = await subtle.deriveBits({ name: algorithm.name, public: pinned }, mine.privateKey, 256)
  const key = await signKey(await sign(await signKey(shared), ['DIANNOW', '3', 'open', d.host, point, d.authEpoch].join('/')))
  return { handle, point, key }
}

export function hasPairing(saved, record) {
  return Boolean(
    saved && typeof saved === 'object' && record
    && saved.host === record.host && saved.authEpoch === record.authEpoch
    && /^d-[a-f0-9]{32}$/.test(saved.handle) && saved.key
  )
}

async function verify(form, question, route) {
  const rawPassword = text(form.password)
  form.password = ''
  try {
    if (question.rounds !== 600000 || unbinary(question.salt).length !== 24) throw new Error('电脑验证参数异常')
    const material = await subtle.importKey('raw', rawPassword, 'PBKDF2', false, ['deriveBits'])
    rawPassword.fill(0)
    const derived = await subtle.deriveBits({ name: 'PBKDF2', salt: unbinary(question.salt),
      iterations: question.rounds, hash: 'SHA-256' }, material, 256)
    const client = new Uint8Array(await sign(await signKey(derived), 'Client Key'))
    const hash = await subtle.digest('SHA-256', client)
    const code = form.code.trim().toUpperCase()
    const mask = new Uint8Array(await sign(await signKey(hash), [scope, 'login', ...route, question.nonce, code].join('|')))
    const proof = binary(client.map((v, i) => v ^ mask[i]))
    client.fill(0)
    return { action: 'login', nonce: question.nonce, proof, code }
  } finally {
    form.password = ''
    rawPassword.fill(0)
  }
}

async function aes(key, phase, route, bytes) {
  const material = await sign(key, scope + '/' + phase)
  const direction = phase === 'ask' ? 'encrypt' : 'decrypt'
  const cipher = await subtle.importKey('raw', material, 'AES-GCM', false, [direction])
  const additionalData = text([scope, phase, ...route].join('|'))
  if (direction === 'encrypt') {
    const iv = random(12)
    const box = await subtle.encrypt({ name: 'AES-GCM', iv, additionalData }, cipher, text(JSON.stringify(bytes)))
    const all = new Uint8Array(12 + box.byteLength)
    all.set(iv)
    all.set(new Uint8Array(box), 12)
    return binary(all)
  }
  const payload = unbinary(bytes)
  const clear = await subtle.decrypt({ name: 'AES-GCM', iv: payload.slice(0, 12), additionalData }, cipher, payload.slice(12))
  return JSON.parse(decode.decode(clear))
}

// A standard offer/answer with private ICE lines. The encrypted metadata
// authenticates both the actual description and its associated candidates.
const digest = async sdp => hex(await subtle.digest('SHA-256',text(sdp)))
async function transportDescription(sdp) {
  const lines = [], candidates = []
  let section = -1
  for (let line of sdp.trimEnd().split(/\r?\n/)) {
    if (line.startsWith('m=')) {
      section++
      line = line.replace(/^(m=\w+ )([1-9]\d*) /, (_,start) => start + '9 ')
    } else if (line.startsWith('c=')) line = 'c=IN IP4 0.0.0.0'
    else if (line.startsWith('a=rtcp:')) line = 'a=rtcp:9 IN IP4 0.0.0.0'
    else if (line.startsWith('a=candidate:')) { candidates.push([section,line]); continue }
    else if (/^a=(end-of-candidates|remote-candidates:)/.test(line)) continue
    lines.push(line)
  }
  const brief = lines.join('\r\n') + '\r\n'
  return {sdp:brief, candidates, digest:await digest(brief)}
}

export class Portal {
  constructor(record, signal) {
    this.host = record.host
    this.record = record
    this.id = 'pro-' + identifier()
    this.signal = signal
    this.ready = defer()
    this.ready.promise.catch(() => {})
    this.bound = () => this.close()
    signal.addEventListener('abort', this.bound, {once:true})
  }

  async inspect(force = false, recordSource = this.record) {
    const [record, saved] = await Promise.all([recordSource, force ? null : stored('access')])
    if (this.signal.aborted || this.closed) throw new DOMException('已取消','AbortError')
    this.record = record
    this.host = record.host
    if (!force && hasPairing(saved, record)) {
      this.account = saved
      return true
    }
    this.account = null
    return false
  }

  async provisional() {
    this.account = await provisional(this.record)
    if (this.signal.aborted || this.closed) throw new DOMException('已取消','AbortError')
  }

  async identity(force = false, recordSource = this.record) {
    const paired = await this.inspect(force, recordSource)
    if (!paired) await this.provisional()
  }

  dial() {
    const url = new URL('wss://0.peerjs.com/peerjs')
    url.search = new URLSearchParams({key:'peerjs',id:this.id,token:identifier(),version:'1.5.5'})
    return new WebSocket(url)
  }

  async open(previous) {
    // Same document only. A fresh offer, peer and challenge are mandatory,
    // regardless of which route delivers the offer.
    const existing = previous?.take()
    if (existing) {
      this.id = existing.id
      this.direct = previous.ask
      this.finishPrevious = previous.finish
    } else previous?.close()
    const socket = this.socket = existing?.socket || this.dial()
    if (existing) this.ready.resolve()
    socket.onmessage = e => {
      let packet
      try { packet = JSON.parse(e.data) } catch { return }
      if (packet?.type==='OPEN') this.ready.resolve()
      else if (packet?.type==='ANSWER' && packet.src===this.host && packet.payload?.type==='media' &&
               packet.payload.connectionId===this.expected && packet.payload.sdp?.type==='answer') {
        this.accept?.(packet.payload)
      } else if (packet?.type==='EXPIRE' && packet.src===this.host && this.pending) {
        // A single delivery may expire while the host is re-registering.
        // Keep the same authenticated offer until its bounded retry window ends.
        return
      } else if (['ID-TAKEN','ERROR','INVALID-KEY'].includes(packet?.type)) {
        this.close('连接服务暂时无法登记设备')
      }
    }
    socket.onclose = e => this.close(e.code===1008 ? '连接服务未接受协商' : '信令连接已断开')
    socket.onerror = () => this.close('无法联系连接服务')
    await deadline(this.ready.promise, 8500, '连接服务暂时没有响应')
    if (this.closed) throw new Error('信令连接已断开')
    this.timer = setInterval(() => {
      if (socket.readyState === WebSocket.OPEN) {
        try { socket.send('{"type":"HEARTBEAT"}') } catch { this.close() }
      }
    }, 6500)
  }

  async offer(page, sdp, resent) {
    const identity = this.account
    const rid = identifier()
    const route = [this.host,this.id,identity.handle,rid]
    const {sdp:brief,...privateInfo} = await transportDescription(sdp)
    const box = await aes(identity.key,'ask',route,{action:'negotiate',page,...privateInfo})
    const metadata = {handle:identity.handle,v:121,point:identity.point,box}
    this.expected = 'mc_' + rid
    const payload = {connectionId:this.expected,type:'media',
                     sdp:{type:'offer',sdp:brief},metadata}
    const request = {type:'OFFER',dst:this.host,payload}
    const envelope = JSON.stringify(request)
    const response = this.pending = defer()
    this.accept = packet => {
      const sdp = packet.sdp.sdp
      if (typeof sdp==='string' && sdp.length<36000 && sdp.startsWith('v=0') &&
          sdp.includes('a=fingerprint:')) response.resolve({type:'answer',sdp})
    }
    const send = (count = 0) => {
      if (this.closed || this.signal.aborted || this.socket.readyState!==WebSocket.OPEN)
        return response.reject(new Error('连接服务已断开'))
      try {
        this.socket.send(envelope)
        if (count) resent?.(count)
      } catch { response.reject(new Error('协商请求未发出')) }
    }
    let backup, sent = false
    const relay = () => {
      if (sent || this.pending !== response) return
      sent = true
      send()
    }
    if (this.direct && identity.handle.startsWith('d-')) {
      backup = setTimeout(relay,420)
      Promise.resolve().then(()=>this.direct(request)).then(packet=>{
        if (this.pending !== response) return
        if (packet?.type==='media' && packet.connectionId===this.expected && packet.sdp?.type==='answer') {
          this.accept(packet)
        } else relay()
      }).catch(relay)
    } else relay()
    // A retry is byte-for-byte the same authenticated request. While a host
    // is starting it coalesces duplicates. Once ready it reuses the answer.
    const retries = [1550,3450,6100,9900,14100].map((ms,i) => setTimeout(()=>send(i+1),ms))
    try {
      const answer = await deadline(response.promise,17800,'未收到电脑应答，请检查远控主机')
      this.answerDigest = await digest(answer.sdp)
      return answer
    } finally {
      retries.forEach(clearTimeout)
      clearTimeout(backup)
      this.pending = this.accept = null
      this.releasePrevious()
    }
  }

  async authenticate(lane, prompt, secret) {
    const {host,authEpoch} = this.record
    const account = this.account
    const ask = async data => {
      const ticket = identifier()
      const route = [host,this.id,account.handle,ticket]
      const box = await aes(account.key,'ask',route,{...data,answer:this.answerDigest})
      const result = await lane.call('auth',{ticket,box},12000)
      const reply = await aes(account.key,'reply',route,result.box)
      if (!this.answerDigest || reply.answer !== this.answerDigest) throw new Error('无法验证远端身份')
      return reply
    }
    const clearSecret = () => secret?.clear?.()
    let warning = ''
    try {
      while (!this.signal.aborted) {
        let q = await ask({action:'hello'})
        if (this.signal.aborted) throw new DOMException('已取消','AbortError')
        if (q.error || !q.nonce) throw new Error(q.error || '未收到验证请求')
        if (account.handle.startsWith('d-')) {
          const result = await ask({action:'connect',nonce:q.nonce})
          if (!result.accepted) {
            const error = new Error(result.error || '设备授权未通过')
            if (result.retry !== 'challenge') error.needsPairing = true
            throw error
          }
          return
        }
        const form = await prompt(q,warning,this.signal,async () => {
          const next = await ask({action:'hello'})
          if (next.error || !next.nonce || !next.image) throw new Error(next.error || '验证码暂不可用')
          q = next
          return next
        },{ hasPassword: Boolean(secret?.present), clearPassword: clearSecret })
        if (this.signal.aborted) throw new DOMException('已取消','AbortError')
        const supplied = typeof form?.password === 'string' && form.password.length > 0
        const password = supplied ? form.password : (secret?.take?.() || '')
        if (form && typeof form === 'object' && 'password' in form) form.password = ''
        clearSecret()
        if (!password.trim()) {
          warning = '请输入远控密码'
          continue
        }
        const credentials = { password, code: String(form?.code || '') }
        const proof = await verify(credentials,q,[host,this.id,account.handle])
        const identity = await ask(proof)
        if (identity.error) {
          clearSecret()
          warning = identity.error
          continue
        }
        const {handle,secret:deviceSecret} = identity
        const key = await signKey(unbinary(deviceSecret))
        const computed = 'd-' + hex(await sign(key,'DIANNOW/2/d')).slice(0,32)
        if (computed !== handle) throw new Error('设备验证没有完成')
        return stored('access',{host,authEpoch,handle,key})
      }
      throw new DOMException('已取消','AbortError')
    } finally {
      clearSecret()
    }
  }

  handoff() {
    const {socket,id} = this
    if (this.closed || this.pending || !this.answerDigest || socket?.readyState !== WebSocket.OPEN) return
    this.socket = null
    socket.onclose = socket.onerror = socket.onmessage = null
    this.close()
    let available = true
    const close = () => {
      if (available) socket.close()
      available = false
      clearTimeout(timer)
    }
    const timer = setTimeout(close,2500)
    return { close, take() {
      if (!available || socket.readyState!==WebSocket.OPEN) { close(); return }
      available = false
      clearTimeout(timer)
      return {socket,id}
    } }
  }

  releasePrevious() {
    this.finishPrevious?.()
    this.finishPrevious = this.direct = null
  }

  close(reason='连接已结束') {
    if (this.closed) return
    this.closed = true
    clearInterval(this.timer)
    this.releasePrevious()
    this.ready.reject(new Error(reason))
    this.pending?.reject(new Error(reason))
    this.signal.removeEventListener('abort', this.bound)
    if (this.socket && this.socket.readyState<2) this.socket.close()
  }
}
