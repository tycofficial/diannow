/** End-to-end inactivity and stability run. The authenticated browser never
 * sends user input after login. Only generated graphics and dummy devices. */
import assert from 'node:assert/strict'
import { freemem } from 'node:os'
import { mkdir,readFile,writeFile } from 'node:fs/promises'
import { delay,lab } from './browser.mjs'

const minutes = Math.min(200,Math.max(2,Number(process.env.PRO_MINUTES)||2))
const reflect=process.env.PRO_REFLECT==='1'
process.env.PRO_ALTERNATING='1'
await lab(['--static','--generated','--width','682','--height','384','--seconds',String(minutes*60+180)],
  async ({page,status,base})=>{
    const samples=[], faults=[], movements=[]
    const started=Date.now()
    const report='reports/sessions/watch-'+started+'.json'
    let outcome='running'
    const save=async()=>writeFile(report,JSON.stringify({started,minutes,outcome,samples,faults,movements}))
    await mkdir('reports/sessions',{recursive:true})
    page.on('pageerror',err=>faults.push([Date.now()-started,err.name]))
    page.setDefaultTimeout(29000)
    try {
      await page.goto(base+'/')
      await page.locator('input[name=password]').waitFor()
      const init=await status()
      assert.equal(init.clients,0)
      await page.fill('input[name=password]',init.password)
      await page.click('button[type=submit]')
      await page.locator('input[name=code]').waitFor()
      const q=await status()
      await page.fill('input[name=code]',q.code)
      await page.click('button[type=submit]')
      await page.locator('body[data-state=ready] #connect[hidden]').waitFor({state:'attached'})
      const start=Date.now()
      let last=0, missed=0, pressure=0, prior, lastMark
      while(Date.now()-start < minutes*60000){
        await delay(1250)
        const ui=await page.evaluate(()=>{
          const v=document.querySelector('#screen')
          let bright=null
          if(v.readyState>=2 && v.videoWidth>0) {
            const c=document.createElement('canvas')
            c.width=c.height=1
            const g=c.getContext('2d',{willReadFrequently:true})
            g.drawImage(v,10,28,7,10,0,0,1,1)
            bright=g.getImageData(0,0,1,1).data[1]>128
          }
          return {at:Date.now(),state:document.body.dataset.state,bright,
            frames:v.getVideoPlaybackQuality().totalVideoFrames,playing:!v.paused}
        })
        const s=await status()
        const m=s.metrics[0]||{}
        const phase=(ui.at%60000)/1000
        const free=Math.floor(freemem()/1048576)
        pressure=free<275?pressure+1:0
        const live=process.env.PRO_LIVE_STATUS &&
          +JSON.parse((await readFile(process.env.PRO_LIVE_STATUS,'utf8')).replace(/^\uFEFF/, '')).desktopSessions>0
        if(live || pressure>=4){
          outcome=live?'released-for-user':'released-for-memory'
          return
        }
        const refreshed=ui.playing && ui.frames>last
        const visible=ui.state==='ready' && s.authorized===1 && ui.bright!==null
        const match=phase<2 || (phase>=8 && phase<10) || ui.bright===(phase<8)
        const ready=visible && refreshed && match
        missed=ready?0:missed+1
        const mark=Math.floor(ui.at/60000)
        if(visible && ui.bright && phase<8 && lastMark!==mark){
          movements.push({at:ui.at,first:phase,joins:s.joins,hang:missed})
          lastMark=mark
        }
        samples.push({...ui,t:ui.at-start,phase,joins:s.joins,worker:m.workerRestarts,
          source:m.newFrameFps,send:m.sendFps,fail:missed,cpu:s.cpu,free,
          private:s.usage.privateMb,handles:s.usage.handles,public:s.paths[0]?.globalRemote})
        if(prior!==s.joins || samples.length%10===0) await save()
        prior=s.joins
        last=ui.frames
        if(missed>=22) throw Error('No automatic recovery within the observation window')
      }
      const confirmed=samples.filter(p=>!p.fail && (!reflect || p.public))
      console.log({elapsed:Date.now()-start,samples:samples.length,valid:confirmed.length,
        changes:movements.length,joins:prior,stalls:Math.max(...samples.map(r=>r.fail)),errors:faults.length})
      assert(!faults.length && confirmed.length/samples.length>.96,'insufficient good samples')
      assert(movements.length>=minutes-1,'missing periodic content change')
      assert.equal((await status()).pairs,1,'repeated pairing')
      outcome='passed'
    } finally {
      if(outcome==='running') outcome='incomplete'
      await save()
    }
  })