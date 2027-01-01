/** Only disposable pixels, no real display, user input, camera or speaker. */
import assert from 'node:assert/strict'
import {mkdir,writeFile} from 'node:fs/promises'
import {delay,lab} from './browser.mjs'

if (process.env.PRO_DIRECT || process.env.PRO_REFLECT) throw Error('requires the local fixture')
process.env.PRO_SYNC='1'
process.env.PRO_VIDEO_FAULTS='1'
process.env.PRO_SOURCE_HZ='22'
await lab(['--generated','--static','--width','1280','--height','720','--seconds','118'],
async ({base,status,page})=>{
  const errors=[]
  page.on('pageerror',e=>errors.push(e.name))
  page.setDefaultTimeout(26800)
  await page.goto(base+'/')
  await page.waitForSelector('input[name=password]')
  const init = await status()
  assert.equal(init.clients,0)
  await page.fill('input[name=password]',init.password)
  await page.click('button[type=submit]')
  await page.waitForSelector('input[name=code]')
  const auth = await status()
  await page.fill('input[name=code]',auth.code)
  await page.click('button[type=submit]')
  await page.locator('body[data-state=ready] #connect[hidden]').waitFor({state:'attached'})
  await page.evaluate(()=>{
    const v=document.querySelector('#screen')
    window.proof=[]
    const c=document.createElement('canvas')
    c.width=c.height=1
    const g=c.getContext('2d',{willReadFrequently:true})
    const scan=(t,m)=>{
      if (v.readyState>=2) {
        g.drawImage(v,10,25,7,9,0,0,1,1)
        const bright=g.getImageData(0,0,1,1).data[1]>128
        g.drawImage(v,95,114,10,10,0,0,1,1)
        const [red,green,blue]=g.getImageData(0,0,1,1).data
        proof.push([Date.now(),m.rtpTimestamp,v.videoWidth,v.videoHeight,bright,red-Math.max(green,blue)>110])
      }
      v.requestVideoFrameCallback(scan)
    }
    v.requestVideoFrameCallback(scan)
  })
  await delay(3500)
  const before=await status()
  assert.equal(before.authorized,1)
  const started=Date.now()
  await status('jam=codec')
  await delay(7500)
  const mid=await status()
  const closeAt=Date.now()
  await status('jam=capture')
  let after
  for (let n=0;n<20;n++) {
    await delay(600)
    after=await status()
    if (after.audit.some(e=>e[1]==='recover-shown' && e[0]>=closeAt)) break
  }
  const report=await page.evaluate(()=>[proof,document.body.dataset.state])
  const records=report[0],blocked=records.filter(r=>r[0]>=started+450 && r[0]<=started+4400)
  const preview=blocked.filter(r=>r[5])
  assert(records.every(r=>r[2]===1280 && r[3]===720),'decoder size jumped during recovery')
  const resumed=records.find(r=>r[0]>started+4500 && !r[5])
  const renewed=records.find(r=>r[0]>closeAt+200 && r[2]===1280)
  const recover=after.audit.filter(e=>e[1].startsWith('recover') && e[0]>=started)
  const metrics=after.metrics[0]||{}
  const result={joined:after.joins,paired:after.pairs,errors,rendered:records.length,
    changed:new Set(preview.map(r=>r[4])).size,previewDisplayed:preview.length,
    maxGap:Math.max(...records.map((r,i)=>i?r[0]-records[i-1][0]:0)),
    restored:resumed?resumed[0]-started:null,reopened:renewed?renewed[0]-closeAt:null,
    firstBackup:preview.length?preview[0][0]-started:null,previewSent:mid.metrics[0]?.previewFrames,
    switches:metrics.previewCount,sameSource:metrics.sameSourceRefresh,
    restarts:metrics.workerRestarts,initialTicket:before.stats[0][2],finalTicket:after.stats[0]?.[2],
    state:report[1],recover:recover.map(([t,...args])=>[t-closeAt,...args])}
  console.log(JSON.stringify(result))
  await mkdir('reports/sessions',{recursive:true})
  await writeFile('reports/sessions/media-'+started+'.json',JSON.stringify(result))
  assert.deepEqual(errors,[])
  assert.equal(result.joined,1)
  assert.equal(result.paired,1)
  assert.equal(result.state,'ready')
  assert.equal(result.initialTicket,result.finalTicket)
  assert.equal(result.restarts,0)
  assert(result.previewDisplayed>=8 && result.changed===2)
  assert(result.restored && result.restored<=7000 && result.firstBackup<1700)
  assert(result.maxGap<1950)
  assert.equal(result.sameSource,1)
  assert(recover.some(r=>r[1]==='recover-shown' && r[2]==='source'))
})
