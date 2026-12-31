import { lab, delay } from './browser.mjs'
import { strict as assert } from 'node:assert'
import { writeFile, mkdir } from 'node:fs/promises'

const seconds = +process.env.PRO_SECONDS || 27
const resolution = process.env.PRO_RESOLUTION || '936x536'
const [w,h] = resolution.split('x').map(Number)
const setup = ['--seconds',String(seconds+48),'--width',String(w),'--height',String(h)]
if (process.env.PRO_GENERATED) setup.push('--generated')
if (process.env.PRO_FREEZE) setup.push('--freeze')
await lab(setup,async({ page,base,status }) => {
  await page.goto(base+'/empty')
  await page.evaluate(async ([selected,freeze]) => {
    const { Link } = await import('/session.js')
    window.readings = []
    window.phases = []
    const start = performance.now()
    window.frames = 0
    window.composite = []
    const v = document.querySelector('video')
    // This element only contains the controlled test window. Record marker
    // timing, never save screenshot pixels in a performance report.
    window.colors = []
    window.samples = []
    let lastSample = 0
    const gauge = document.createElement('canvas')
    gauge.width = 4
    gauge.height = 40
    const ctx = gauge.getContext('2d', {willReadFrequently:true})
    const readSignal = () => {
      if (!freeze || colors.length>1) return
      ctx.drawImage(v, 252,0,15,120,0,0,4,40)
      const pixels = ctx.getImageData(0,0,4,40).data
      let detected = 0, avg = [0,0,0], n = 0
      for (let i=0; i<pixels.length; i+=4) {
        const [r,g,b] = pixels.subarray(i,i+3)
        if (i>=4*4*15 && i<4*4*24) {avg[0]+=r;avg[1]+=g;avg[2]+=b;n++}
        // AVC color matrices and range conversion can move absolute values.
        if (colors.length===0 ? r-Math.max(g,b)>105 : g-Math.max(r,b)>105) detected++
      }
      if (performance.now()-lastSample>840) {
        samples.push([Date.now(),...avg.map(x=>Math.round(x/n)),detected])
        lastSample = performance.now()
      }
      if (detected > 12) colors.push(Date.now())
    }
    const watch = (now,meta) => {
      readSignal()
      const elapsed = performance.now()
      if (window.previous) window.composite.push([elapsed-window.previous,meta.presentedFrames,meta.mediaTime])
      window.previous = elapsed
      v.requestVideoFrameCallback(watch)
    }
    v.requestVideoFrameCallback(watch)
    window.link = new Link(v,document.querySelector('audio'),(name,d) => {
      if (name==='progress') phases.push([d.value, Math.round(performance.now()-start)])
      if (name==='telemetry') readings.push({ ...d,host:window.host })
      if (name==='state') window.host=d.video
      if (name==='frame') window.frames++
      if (name==='error') window.faulted = true
    }, async () => {
      const {code,password} = await window.lab()
      return {code,password}
    },{profile:()=>({tier:selected,hz:60,explicit:false}),mic:false,sound:false,movie:false})
    await link.connect()
  },[process.env.PRO_TIER || '1080',!!process.env.PRO_FREEZE])
  await delay(3500)
  await page.evaluate(() => { window.composite=[];window.readings=[];window.previous=null })
  const pauses = []
  for (let n=0;n<seconds;n+=5) {
    await delay(Math.min(5,seconds-n)*1000)
    const mark = await page.evaluate(() => window.readings.at(-1))
    if (process.env.PRO_FREEZE) {
      const {actions,metrics} = await status()
      pauses.push([Math.min(seconds,n+5),actions.at(-1) || '',metrics[0]?.observations,metrics[0]?.sourceClock,metrics[0]?.newFrameFps])
    }
    if (mark) console.log(Math.min(n+5,seconds),mark.width,mark.height,mark.host?.backend,mark.host?.newFrameFps,mark.host?.sendFps,Math.round(mark.fps*10)/10,mark.dropped,mark.freeze)
  }
  const data = await page.evaluate(() => ({readings,composite,phases,frames,colors,samples,failed:window.faulted}))
  const summary = {source:process.env.PRO_GENERATED?'Generated':'Windows',signal:process.env.PRO_DIRECT || process.env.PRO_REFLECT ? 'broker':'local'}
  function quantify(key, list) {
    const values = list.filter(Number.isFinite).sort((a,b)=>a-b)
    const pick = k => +values[Math.min(values.length-1,Math.floor(k*values.length))]?.toFixed(1)
    summary[key] = {min:pick(0),p10:pick(.1),p50:pick(.5),p90:pick(.9),max:pick(1)}
  }
  for (const key of ['fps','received','decode','latency','buffer','bitrate']) quantify(key,data.readings.map(s=>s[key]))
  for (const key of ['sourceFps','sendFps','newFrameFps','encodeMs','sourceAgeMs']) quantify(key,data.readings.map(s=>s.host?.[key]))
  quantify('gapMs',data.composite.map(a=>a[0]))
  summary.total = data.composite.length
  summary.missed = data.readings.reduce((n,e)=>n+e.dropped,0)
  summary.loss = data.readings.reduce((n,e)=>n+e.loss,0)
  summary.frozen = data.readings.reduce((n,e)=>n+e.freeze,0)
  summary.duration = data.composite.reduce((n,e)=>n+e[0],0)/1000
  summary.callbacksPerSecond = +(summary.total/summary.duration).toFixed(2)
  summary.presented = +((data.composite.at(-1)[1]-data.composite[0][1]+1)/summary.duration).toFixed(2)
  const result = await status()
  summary.route = result.paths[0]
  if (process.env.PRO_REFLECT) assert(summary.route?.globalRemote, 'gateway reflection not used')
  if (process.env.PRO_FREEZE) {
    const stamps = result.actions.filter(s=>s.startsWith('marker ')).map(s=>Number(s.split(' ')[1]))
    summary.markerMs = [0,1].map(idx=>(data.colors[idx]-stamps[idx]))
  }
  console.log('final',JSON.stringify(summary),result.clients)
  await mkdir('reports/performance',{recursive:true})
  await writeFile('reports/performance/'+resolution+'-'+Date.now()+'.json',JSON.stringify({summary,pauses,...data}))
  if (process.env.PRO_FREEZE) {
    const resting = pauses.filter(([,action]) => action==='paused True')
    const resumed = pauses.filter(([,action]) => action==='paused False')
    assert(resting.length>=3 && resumed.length>=2, 'Insufficient before/after observations')
    assert(resumed.some(([, , , serial, fps]) => serial>resting.at(-1)[3] && fps>2), 'Motion did not resume')
    assert(resting.some(([ , , checks, serial, fps], i) => i && checks>resting[i-1][2] && serial===resting[i-1][3] && fps===0),
      'No proof of live static capture')
    assert(summary.markerMs.every(ms=>ms>=0&&ms<1600),'Missing or excessively delayed pixel change')
    console.log('static',resting.length,'motion',resumed.length,'visible',summary.markerMs)
  }
  assert(result.clients===1 && !data.failed)
  assert(data.frames===1 && data.composite.length>0)
  await page.evaluate(()=>link.close())
})
