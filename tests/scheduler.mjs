/** A healthy capture worker must survive a late host event loop. Local
 * generated images, loopback signaling and test-only devices exclusively. */
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { freemem } from 'node:os'
import { lab,delay } from './browser.mjs'

if (process.env.PRO_DIRECT || process.env.PRO_REFLECT) throw Error('local fixture only')
process.env.PRO_BLOCK_FIXTURE='1'
process.env.PRO_SYNC='1'
const short=process.env.PRO_SHORT_GAP==='1'
const busy=async()=>{
  if(!process.env.PRO_LIVE_STATUS) return false
  const data=JSON.parse((await readFile(process.env.PRO_LIVE_STATUS,'utf8')).replace(/^\ufeff/,''))
  return !!(data.desktopSessions || data.pendingLogin || freemem()<300*1048576)
}
if(await busy()) throw Error('Test deferred for active session or memory')
await lab(['--static','--generated','--width','568','--height','320','--seconds','105'],async({page,status,base})=>{
  const errors=[]
  page.on('pageerror',e=>errors.push(e.name))
  page.setDefaultTimeout(26000)
  await page.addInitScript(()=>{
    const Peer=window.RTCPeerConnection
    window.RTCPeerConnection=class extends Peer {
      constructor(options){ super(options); window.testPC=this }
    }
  })
  await page.goto(base+'/')
  await page.waitForSelector('input[name=password]')
  const init=await status()
  assert.equal(init.clients,0)
  await page.fill('input[name=password]',init.password)
  await page.click('button[type=submit]')
  await page.waitForSelector('input[name=code]')
  const a=await status()
  await page.fill('input[name=code]',a.code)
  await page.click('button[type=submit]')
  await page.locator('body[data-state=ready] #connect[hidden]').waitFor({state:'attached'})
  await page.evaluate(()=>{
    const v=document.querySelector('#screen')
    const c=document.createElement('canvas')
    c.width=c.height=1
    const g=c.getContext('2d',{willReadFrequently:true})
    window.display=[]
    window.transitions=[]
    let nextPixel=0
    let previous=null
    const cb=(ms,m)=>{
      window.display.push([Date.now(),m.rtpTimestamp])
      if (ms>=nextPixel && v.readyState>=2) {
        nextPixel=ms+45
        g.drawImage(v,12,28,8,12,0,0,1,1)
        const bright=g.getImageData(0,0,1,1).data[1]>128
        if (previous!==null && previous!==bright) {
          const t=Math.round(Date.now()+m.expectedDisplayTime-performance.now())
          window.transitions.push([t,(t-(bright?2000:0))%4000])
        }
        previous=bright
      }
      v.requestVideoFrameCallback(cb)
    }
    v.requestVideoFrameCallback(cb)
    window.bufferSamples=[]
    let last=null
    setInterval(async()=>{
      const stats=await window.testPC.getStats()
      stats.forEach(r=>{
        if (r.type!=='inbound-rtp'||r.kind!=='video') return
        const n=last && r.jitterBufferEmittedCount-last.jitterBufferEmittedCount
        if(n>0) window.bufferSamples.push([Date.now(),Math.round(1000*(r.jitterBufferDelay-last.jitterBufferDelay)/n),n])
        last=r
      })
    },500)
  })
  await page.waitForFunction(()=>window.display.length>35)
  await delay(2200)
  if(await busy()) throw Error('Test released for user')
  const before=await status()
  const begin=Date.now()
  await status('pauseLoop='+(short?'short':'long'))
  const resume=Date.now()
  for (let i=0;i<16;i++) {
    await delay(750)
    if(await busy()) throw Error('Test released for user')
  }
  const after=await status()
  const screen=await page.evaluate(()=>[window.display,window.bufferSamples,document.body.dataset.state,window.transitions])
  const shown=screen[0], flow=shown.filter(([t])=>t>=resume-100)
  const delivered=flow[0]?.[0]-resume
  const median=rows=>rows.map(v=>v[1]).sort((a,b)=>a-b)[Math.floor(rows.length/2)]
  const prior=median(screen[1].filter(([t])=>t<begin))
  const tail=median(screen[1].filter(([t])=>t>=resume+5000))
  const changes=after.audit.filter(([at,event])=>event==='recover'&&at>=begin).map(e=>e[2])
  const joined=after.joins
  const swaps=after.metrics[0]?.workerRestarts-before.metrics[0].workerRestarts
  const ticketChanged=after.stats[0]?.[2]!==before.stats[0][2]
  const distinct=new Set(flow.map(p=>p[1])).size
  console.log(JSON.stringify({blockedMs:resume-begin,firstVisibleMs:delivered,prior,tail,
    swaps,ticketChanged,changes,joined,state:screen[2],frames:flow.length,distinct,
    visualDelay:screen[3].filter(([t])=>t>resume+1500).map(v=>v[1]),
    rx:screen[1].filter(([t])=>t>resume).map(v=>v[1])}))
  assert.deepEqual(errors,[])
  assert.equal(after.authorized,1)
  assert.equal(joined,1)
  assert.equal(screen[2],'ready')
  assert(resume-begin>=(short?1150:4900) && flow.length>25 && distinct>25)
  assert.equal(swaps,0)
  assert.equal(ticketChanged,false)
  assert.equal(changes.length,0)
  assert(delivered<1550)
  assert(tail<Math.max(prior+130,180))
  const visual=screen[3].filter(([t])=>t>resume+3000)
  assert(visual.length>=3 && median(visual)<350)
})
