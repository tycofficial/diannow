/** Input-free, real application resize timing. Uses the test chart only. */
import { strict as assert } from 'node:assert'
import { lab,delay } from './browser.mjs'
import { mkdir,writeFile } from 'node:fs/promises'

process.env.PRO_TIMING='1'
if (process.env.PRO_DIRECT || process.env.PRO_REFLECT) throw Error('local only')
await lab(['--seconds','94'],async ({page,base,status})=>{
  await page.goto(base+'/empty')
  await page.evaluate(async ()=>{
    const {Link}=await import('/session.js')
    const l = window.temporaryLink = new Link(document.querySelector('video'),document.querySelector('audio'),
      ()=>{},async()=>{const {code,password}=await window.lab();return {code,password}},
      {profile:()=>({tier:'1080',hz:60,explicit:false}),mic:false,sound:false,movie:false})
    await l.connect()
    const items = await l.call('windows')
    await l.view({mode:'window',ref:items[0].ref,viewport:{width:1004,height:620,zoom:1.2}})
  })
  const log=[]
  const plan=[[1140,379],[1140,702],[1140,379],[390,620],[285,534],[704,978],[1004,620],[1140,379]]
  await delay(600)
  for(const [width,height] of plan){
    const start=Date.now()
    const result=await page.evaluate(async ({width,height})=>{
      const v=document.querySelector('video')
      const request=performance.now()
      let shown=0,ended=false
      const fn=()=>{
        if (ended) return
        if (v.videoWidth>0 && Math.abs(v.videoWidth/v.videoHeight-width/height)<.024) {
          shown=performance.now()-request
        } else v.requestVideoFrameCallback(fn)
      }
      v.requestVideoFrameCallback(fn)
      await window.temporaryLink.call('fit',{viewport:{width,height,zoom:1.2}})
      const ack=Math.round(performance.now()-request)
      for(let i=0;!shown && i<110;i++) await new Promise(r=>setTimeout(r,32))
      ended=true
      return {ack,shown:Math.round(shown),frame:[v.videoWidth,v.videoHeight]}
    },{width,height})
    const info=await status()
    const last=info.audit.findLast(row=>row[0]>=start && row[1]==='fit-bounds')
    if(last) result.bound=last.slice(2)
    log.push(result)
    console.log('resize',JSON.stringify(result))
    assert(result.shown>0 && result.shown<3600,'display did not follow application')
    assert(info.joins===1 && info.metrics[0]?.workerRestarts===0,'stream must stay open')
    await delay(230)
  }
  console.log('transitions',log.length,'reused',log.filter(row=>row.bound?.[2]).length)
  await page.evaluate(()=>window.temporaryLink.close())
  await mkdir('reports/native',{recursive:true})
  await writeFile('reports/native/reflow-'+Date.now()+'.json',JSON.stringify(log))
})
