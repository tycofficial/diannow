/** Browser connection state with a deterministic in-memory signal service. */
import assert from 'node:assert/strict'
import {Portal, defer} from '../client/portal.js'
import {Link} from '../client/session.js'

const controller = new AbortController()
const waiting = new Map(), sent = [], started = defer()
const native = { WebSocket: globalThis.WebSocket, setTimeout, clearTimeout }
const host = 'test-computer'
const portal = new Portal({host},controller.signal)
const peer = Object.create(Link.prototype)
Object.assign(peer,{abort:controller,emit:()=>{}})
const packet = value => portal.socket.onmessage({data:JSON.stringify({...value,src:host})})
globalThis.WebSocket = class {
  static OPEN = 1
  readyState = 1
  constructor() { queueMicrotask(()=>packet({type:'OPEN'})) }
  send(raw) {
    if (JSON.parse(raw).type==='OFFER') {
      sent.push(raw)
      started.resolve()
    }
  }
  close() { this.readyState = 3 }
}
try {
  await portal.open()
  portal.account = { handle:'test-device',
    key: await crypto.subtle.generateKey({name:'HMAC',hash:'SHA-256'},false,['sign']) }
  globalThis.setTimeout = (fn,ms) => { waiting.set(ms,fn); return ms }
  globalThis.clearTimeout = ms => waiting.delete(ms)
  const progress = []
  const answer = portal.offer('page','v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\n',n=>progress.push(n))
  await started.promise
  const id = JSON.parse(sent[0]).payload.connectionId
  const reply = connectionId => packet({type:'ANSWER',payload:{type:'media',connectionId,
    sdp:{type:'answer',sdp:'v=0\r\na=fingerprint:test\r\n'}}})
  for (const ms of [1550,3450,6100,9900,14100]) {
    packet({type:'EXPIRE'})
    assert(!portal.closed)
    reply('unrelated')
    assert.equal(typeof waiting.get(ms),'function')
    waiting.get(ms)()
  }
  reply(id)
  assert.equal((await answer).type,'answer')
  assert.deepEqual(progress,[1,2,3,4,5])
  assert.equal(sent.length,6)
  assert.equal(new Set(sent).size,1)
  assert.equal(waiting.size,0)
  assert(!portal.pending)
  portal.account.handle='d-'+'a'.repeat(32)
  let releases = 0
  for (const mode of ['direct','failed','slow','unrelated']) {
    const old = sent.length
    const called = defer(), late = defer()
    const answerFor = offer => ({type:'media',connectionId:offer.payload.connectionId,
      sdp:{type:'answer',sdp:'v=0\r\na=fingerprint:test\r\n'}})
    portal.finishPrevious = ()=>releases++
    portal.direct = async offer => {
      called.resolve(offer)
      if (mode==='failed') throw Error('old channel closed')
      if (mode==='slow') return late.promise
      if (mode==='unrelated') return {...answerFor(offer),connectionId:'wrong'}
      return answerFor(offer)
    }
    const operation=portal.offer('page','v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\n')
    const delivered=await called.promise
    if (mode!=='direct') {
      if (mode==='slow') waiting.get(420)()
      await new Promise(resolve=>setImmediate(resolve))
      assert.equal(sent.length,old+1)
      assert.equal(sent.at(-1),JSON.stringify(delivered))
      reply(delivered.payload.connectionId)
    }
    assert.equal((await operation).type,'answer')
    late.resolve(answerFor(delivered))
    await new Promise(resolve=>setImmediate(resolve))
    assert.equal(sent.length,old+(mode==='direct' ? 0 : 1))
    assert.equal(waiting.size,0)
    assert(!portal.pending && !portal.direct)
  }
  assert.equal(releases,4)
  peer.phase(43,'waiting')
  peer.stageSince -= 7000
  peer.phase(43,'still waiting')
  assert(peer.staleNegotiation)
  peer.phase(62,'changed')
  assert(!peer.staleNegotiation)
  peer.stageSince -= 7000
  peer.ctl = {open:true}
  assert(!peer.staleNegotiation)
  peer.ctl.open = false
  peer.phase(74,'login')
  peer.stageSince -= 7000
  assert(!peer.staleNegotiation)
  peer.authorized = true
  assert(!peer.staleNegotiation)
  console.log('PASS: direct rejoin, channel loss, late replies, fallback, delayed registration, duplicate replies, bounded retries, preserved login and live control')
} finally {
  Object.assign(globalThis,native)
  controller.abort()
  portal.close()
}
