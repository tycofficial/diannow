import { spawn } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { freemem } from 'node:os'
import { once } from 'node:events'
import { createInterface } from 'node:readline'
import { chromium as fallback } from './driver.mjs'

export const delay = ms => new Promise(r => setTimeout(r, ms))

export async function lab(options, run) {
  // Optional for hardware testing on a shared machine. Never use the live
  // pairing or contact the installed host. Release the disposable browser
  // and its worker when a real viewer arrives, even before authorization.
  const quietOnly = process.env.PRO_IDLE_LAB === '1'
  const memoryFloor = Math.max(0, Number(process.env.PRO_MIN_FREE_MB)||0)
  let baseline
  const check = () => {
    if (memoryFloor && freemem() < memoryFloor * 1024 * 1024)
      throw new Error('Low memory, closing the disposable viewer')
    if (!quietOnly) return
    const status = JSON.parse(readFileSync(process.env.PRO_LIVE_STATUS,'utf8').replace(/^\uFEFF/, ''))
    baseline ??= [status.pid,status.offers]
    if (!status.registered || Date.now()/1000-status.updated>55 ||
        status.desktopSessions || status.pendingRequests ||
        status.pid!==baseline[0] || status.offers!==baseline[1]) {
      throw new Error('Live viewer takes precedence')
    }
  }
  check()
  const reflect = process.env.PRO_REFLECT === '1'
  const direct = reflect || process.env.PRO_DIRECT === '1'
  if (reflect) options.push('--reflect')
  if (direct) options.push('--public-broker')
  const child = spawn(process.env.PRO_PYTHON || 'python', ['-B', '-u', '-m', 'tests.lab', ...options], {
    windowsHide: true, stdio: ['ignore', 'pipe', 'inherit']
  })
  const exit = once(child, 'exit')
  let browser, status, guard
  try {
    const lines = createInterface({ input: child.stdout })
    const first = await Promise.race([once(lines, 'line'), exit.then(() => { throw new Error('Lab exited') })])
    const { lab, port } = JSON.parse(first[0])
    const base = 'http://127.0.0.1:' + port
    status = (q = '') => fetch(base + '/_lab?' + q, { headers: { 'X-Lab': lab } }).then(r => r.json())
    check()
    browser = await fallback.launch({ headless: true, executablePath: process.env.CHROME_PATH || undefined,
      args: ['--no-first-run', '--no-proxy-server', '--disable-background-networking', '--mute-audio', '--use-fake-device-for-media-stream',
        '--use-fake-ui-for-media-stream', '--disable-component-update', '--disable-extensions'] })
    const context = await browser.newContext({ viewport: { width: 1280, height: 780 }, permissions: ['microphone'], locale: 'zh-CN' })
    const prepare = context => context.addInitScript(({ base, lab, direct, reflect }) => {
      window.lab = async () => (await fetch('/_lab', { headers: { 'X-Lab': lab } })).json()
      if (reflect) {
        const PC = RTCPeerConnection
        window.RTCPeerConnection = class extends PC {
          constructor(configuration) {
            super(configuration)
            this.addEventListener('icecandidate',e=>console.warn('candidate-type',e.candidate?.type || 'complete'))
            this.addEventListener('iceconnectionstatechange',()=>console.warn('browser-ice',this.iceConnectionState))
            this.addEventListener('icecandidateerror',e=>console.warn('gathering',e.errorCode))
            setTimeout(async()=>{
              if (this.connectionState==='closed') return
              const stats=await this.getStats()
              stats.forEach(s=>{
                if(s.type==='candidate-pair') console.warn('path',s.state,stats.get(s.localCandidateId)?.candidateType,
                  stats.get(s.remoteCandidateId)?.candidateType,s.requestsSent,s.responsesReceived)
              })
            },6100)
          }
        }
      }
      if (direct) {
        const Original = window.WebSocket
        window.WebSocket = class extends Original {
          constructor(url, protocols) {
            super(url,protocols)
            this.addEventListener('close',e=>console.warn('signal end',e.code,e.wasClean))
            this.addEventListener('message',e=>console.warn('signal got',JSON.parse(e.data).type,e.data.length))
          }
          send(data) { console.warn('signal wrote',JSON.parse(data).type,data.length); return super.send(data) }
        }
        return
      }
      const Original = window.WebSocket
      window.WebSocket = class extends Original {
        constructor(value, protocols) {
          const url = new URL(value)
          if (url.hostname !== '0.peerjs.com') throw new Error('Unexpected broker')
          const endpoint = new URL(base.replace('http:', 'ws:') + '/peerjs' + url.search)
          endpoint.searchParams.set('lab', lab)
          super(endpoint.href, protocols)
        }
      }
      const Peer = window.RTCPeerConnection
      window.RTCPeerConnection = class extends Peer {
        constructor(settings) { super({ ...settings, iceServers: [] }) }
      }
    }, { base, lab, direct, reflect })
    await prepare(context)
    const newViewer = async options => {
      const viewer = await browser.newContext({ permissions: ['microphone'], locale:'zh-CN', ...options })
      await prepare(viewer)
      return viewer.newPage()
    }
    const page = await context.newPage()
    page.on('pageerror', e => console.error('page', e.message, e.stack?.slice(0, 360)))
    page.on('console', msg => {
      if (['error','warning'].includes(msg.type()) && !msg.text().includes('favicon')) console.error(msg.type(), msg.text().slice(0, 180))
    })
    check()
    const work = run({ page, context, browser, base, status, newViewer })
    if (!quietOnly && !memoryFloor) await work
    else await Promise.race([work, new Promise((_,reject)=>{
      guard = setInterval(()=>{
        try { check() } catch (error) { reject(error) }
      }, memoryFloor ? 450 : 900)
    })])
  } finally {
    clearInterval(guard)
    await browser?.close()
    if (status) await status('stop').catch(() => {})
    else child.kill()
    const [code] = await exit
    if (code) throw new Error('Fixture exit ' + code)
  }
}
