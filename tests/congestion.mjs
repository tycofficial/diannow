/** Congestion and recovery on a local generated chart. No device networking
 * or public signaling is touched. Observe displayed frames and control RTT. */
import { strict as assert } from 'node:assert'
import { mkdir,writeFile } from 'node:fs/promises'
import { lab,delay } from './browser.mjs'
if (process.env.PRO_DIRECT || process.env.PRO_REFLECT) throw Error('loopback only')
const deficient = process.env.PRO_RATE || 'narrow'
assert(['narrow','medium','slow'].includes(deficient))
const seconds=Number(process.env.PRO_PRESSURE) || 24
assert(seconds>8 && seconds<=120)
const entries=[]
await lab(['--seconds',String(100+seconds),'--generated','--width','1920','--height','1080'],async({page,base,status})=>{
  await page.goto(base+'/empty')
  await page.evaluate(async ()=>{
    const {Link} = await import('/session.js')
    window.terminal = false
    window.report = {}
    const video = document.querySelector('video')
    const l = window.studio = new Link(video,document.querySelector('audio'),
      (name,v)=>{
        if(name==='telemetry') window.report=v
        if(name==='error') window.terminal=true
      }, async()=>{const {code,password}=await window.lab();return {code,password}},
      {profile:()=>({tier:'1080',hz:60,explicit:false}),mic:false,sound:false,movie:false})
    await l.connect()
    window.gap=0
    window.gapCount=0
    const watch=(now,meta)=>{
      const at=performance.now()
      if(window.lastVideo) {
        window.gap=Math.max(window.gap,at-window.lastVideo)
        if(at-window.lastVideo>250) window.gapCount++
      }
      window.lastVideo = at
      window.frames=meta.presentedFrames
      video.requestVideoFrameCallback(watch)
    }
    video.requestVideoFrameCallback(watch)
  })
  const path='reports/performance/traffic-'+deficient+'-'+Date.now()+'.json'
  await mkdir('reports/performance',{recursive:true})
  try {
    for(const [mode,duration] of [['normal',8],[deficient,seconds],['normal',23]]){
      const start=Date.now()
      await status('traffic='+mode)
      let last=0
      while(Date.now()-start<duration*1000){
        await delay(865)
        const sample=await page.evaluate(async()=>{
          const begin=performance.now()
          let ok=true
          try { await studio.call('state',{},2100) } catch { ok=false }
          const v=document.querySelector('video')
          let assembly
          const data=await studio.peer.getStats()
          data.forEach(item=>{
            if(item.type==='inbound-rtp' && item.kind==='video')
              assembly=[item.totalAssemblyTime,item.framesAssembledFromMultiplePackets,item.bytesReceived,item.framesReceived]
          })
          const gap = Math.round(window.gap)
          window.gap=0
          return {ok,assembly,rtt:Math.round(performance.now()-begin),terminal:window.terminal,gap,gapCount:window.gapCount,
            frames:window.frames,age:Math.round(performance.now()-window.lastVideo),
            width:v.videoWidth,height:v.videoHeight,stats:window.report}
        })
        const raw = await status()
        const m=raw.metrics[0]
        entries.push({mode,elapsed:Date.now()-start,...sample,traffic:raw.traffic[0],
          joins:raw.joins,rate:m?.sendFps,quality:m?.scale,reason:m?.adaptive,
          processed:m?.deliveryFps,restarts:m?.workerRestarts,bursts:m?.burstCuts})
        assert(!sample.terminal && raw.joins===1,'session lost')
        if (Date.now()-start-last>3600) {
          last=Date.now()-start
          console.log(mode,Math.round(last/1000),sample.width, m?.scale,Math.round(sample.stats?.fps),
              sample.rtt,sample.age,sample.stats?.loss,Math.round(sample.stats?.buffer),raw.traffic[0]?.lost)
        }
      }
    }
    const min=Math.min(...entries.map(x=>x.quality || 1)), latest=entries.at(-1)
    console.log('quality',min,'restored',latest.quality,'missed replies',entries.filter(x=>!x.ok).length,
      'longest display interval',Math.max(...entries.map(x=>x.gap)),'ms',
      'over 250ms', latest.gapCount, 'worst control',Math.max(...entries.map(x=>x.rtt)))
    const limited=entries.filter(e=>e.mode===deficient)
    const restored=entries.slice(-3)
    assert(limited.length>=5 && limited.every(e=>Number.isFinite(e.frames) && e.age<1900))
    for(let i=2;i<limited.length;i++)
      assert(limited[i].frames>limited[i-2].frames,'no new picture during constrained interval')
    assert(limited.some(e=>e.width<1800 && e.quality<1),'bitrate did not adapt')
    assert(limited.every(e=>e.gap<1900),'extended freeze during congestion')
    assert(restored.every(e=>e.mode==='normal' && e.width===1920 && e.height===1080 &&
      e.quality===1 && e.age<500 && e.ok),'full definition did not hold')
    assert(latest.frames>entries[0].frames && latest.width>=1800 && latest.age<500)
    assert(entries.every(x=>x.ok && x.restarts===0))
    assert(entries.some(x=>x.traffic?.sent>50 && x.traffic.rate<=9))
  } finally {
    await writeFile(path,JSON.stringify(entries))
    await page.evaluate(()=>studio.close())
  }
})
