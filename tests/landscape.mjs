/** Local, authenticated, generated WebRTC only. No live desktop or native input. */
import assert from 'node:assert/strict'
import {mkdir,writeFile} from 'node:fs/promises'
import {lab,delay} from './browser.mjs'

if (process.env.PRO_DIRECT || process.env.PRO_REFLECT) throw Error('local fixture required')
process.env.PRO_SWITCH_CHART='1'
process.env.PRO_SOURCE_HZ||='24'
const sequence=(process.env.PRO_CHARTS||'12321').split('').map(Number)
await lab(['--generated','--static','--width','960','--height','540','--seconds','160'],async ({page,base,status})=>{
  const errors=[],runs=[]
  page.on('pageerror',e=>errors.push(e.name))
  page.setDefaultTimeout(23500)
  await page.setViewportSize({width:+process.env.PRO_TABLET_W||1280,height:+process.env.PRO_TABLET_H||800})
  if (process.env.PRO_PIXEL_TEST) await page.addInitScript(()=>Object.defineProperty(window,'devicePixelRatio',{value:2}))
  if (process.env.PRO_STUCK_BROWSER) await page.addInitScript(()=>{
    // Keep decoding the genuine chart. Simulate only a broken browser video
    // surface, until a check against the source and one same-source renewal.
    window.surface={armed:false,observed:false,negative:false,restart:false,resumed:false}
    const read=CanvasRenderingContext2D.prototype.getImageData
    CanvasRenderingContext2D.prototype.getImageData=function(...args){
      const data=read.call(this,...args)
      if (surface.armed && this.canvas.width===8 && this.canvas.height===6 &&
          document.querySelector('#screen')?.videoWidth===900) {
        surface.observed=true
        for (let j=0;j<data.data.length;j+=4) data.data.set([0,135,0,255],j)
      }
      return data
    }
    const send=RTCDataChannel.prototype.send
    const installed=new WeakSet()
    RTCDataChannel.prototype.send=function(payload) {
      if (!installed.has(this)) {
        installed.add(this)
        this.addEventListener('message',e=>{
          if (typeof e.data!=='string'||!surface.armed) return
          const packet=JSON.parse(e.data)
          if (packet.event==='decoderCheck' && packet.green===false) surface.negative=true
          if (packet.event==='resumed' && surface.restart) {
            surface.armed=false
            surface.resumed=true
          }
        })
      }
      if (typeof payload==='string' && surface.negative) {
        const packet=JSON.parse(payload)
        if (packet.op==='refresh' && packet.restart) surface.restart=true
      }
      return send.call(this,payload)
    }
  })
  await page.goto(base+'/')
  await page.waitForSelector('input[name=password]')
  const init=await status()
  assert.equal(init.clients,0)
  await page.fill('input[name=password]',init.password)
  await page.click('button[type=submit]')
  await page.waitForSelector('input[name=code]')
  const auth=await status()
  await page.fill('input[name=code]',auth.code)
  await page.click('button[type=submit]')
  await page.locator('body[data-state=ready] #connect[hidden]').waitFor({state:'attached'})
  await page.evaluate(()=>{
    window.changes=0
    window.addEventListener('resize',()=>window.changes++)
    const video=document.querySelector('#screen')
    const c=document.createElement('canvas')
    c.width=c.height=4
    const g=c.getContext('2d',{willReadFrequently:true})
    window.readTest=()=>{
      const stage=document.querySelector('#stage').getBoundingClientRect()
      const w=video.videoWidth,h=video.videoHeight
      if (!w || !h || video.readyState<2) return null
      g.drawImage(video,0,0,4,4)
      const pixels=g.getImageData(0,0,4,4).data
      let background=0
      for (let j=0;j<pixels.length;j+=4) if (pixels[j]>90 && pixels[j+2]>90) background++
      return {w,h,stage:[stage.width,stage.height],mismatch:Math.abs(w*stage.height/h/stage.width-1),
        chart:background>=8,shown:document.querySelector('#connect').hidden && !video.dataset.repair,
        changes:window.changes,ready:document.body.dataset.state==='ready'}
    }
  })
  const start=Date.now()
  try {
    for (const id of sequence) {
      await page.locator('#left [data-tool=windows]').click()
      const open=page.locator('button.link-row').filter({hasText:'Chart '+id})
      await open.waitFor({timeout:8000})
      if (id===3 && process.env.PRO_STUCK_BROWSER) await page.evaluate(()=>surface.armed=true)
      const began=Date.now()
      await open.click()
      await page.waitForFunction(async count=>{
        const audit=(await window.lab()).audit
        return audit.filter(x=>x[1]==='window-fit').length>count
      },runs.length,{timeout:14800,polling:180})
      await page.waitForFunction(()=>{
        const s=window.readTest()
        return s?.shown && s.ready && s.chart && s.mismatch<.019
      },null,{timeout:14800})
      const elapsed=Date.now()-began
      await delay(360)
      const view=await page.evaluate(()=>readTest())
      runs.push({id,elapsed,...view})
      assert(view.ready && view.shown && view.chart && view.mismatch<.019)
      assert.equal(view.changes,0)
    }
    let qualityChecks=0
    if (process.env.PRO_PIXEL_TEST) {
      await page.locator('#left [data-tool=quality]').click()
      await page.getByText('按画质展开',{exact:true}).click()
      await page.getByText(/仅临时调整所选窗口/).waitFor({timeout:7500})
      await page.getByRole('button',{name:'关闭面板'}).click()
      await delay(400)
      qualityChecks=(await status()).audit.filter(e=>e[1]==='window-fit').length-runs.length
      assert(qualityChecks===0 || qualityChecks===1)
      await page.locator('#left [data-tool=windows]').click()
      const n=sequence.at(-1)===1?2:1
      const started=Date.now()
      await page.getByRole('button',{name:'全屏打开 Chart '+n,exact:true}).click()
      await page.waitForFunction(async count=>{
        const a=await window.lab()
        return a.audit.filter(e=>e[1]==='window-fit').length>count && a.metrics[0]?.qualityTier==='1440'
      },runs.length+qualityChecks,{timeout:12500,polling:160})
      await page.waitForFunction(()=>{
        const s=readTest()
        return s?.ready && s.shown && s.chart && s.mismatch<.019 && s.stage[0]>=1100 && s.w>1750
      },null,{timeout:15500})
      const elapsed=Date.now()-started
      for(let i=0;i<4;i++) {
        await delay(120)
        const v=await page.evaluate(()=>readTest())
        assert(v.ready && v.shown && v.chart && v.mismatch<.019 && v.w>1750 && !v.changes)
      }
      runs.push({id:n,elapsed,full:true,...await page.evaluate(()=>readTest())})
      assert.equal(runs.at(-1).changes,0)
      assert(runs.at(-1).chart)
    }
    const after=await status()
    const verified=after.audit.filter(e=>e[1]==='window-fit' && e[2]==='matched').length
    const recovered=after.audit.filter(e=>e[1]==='decoder-refresh').length
    const mock=process.env.PRO_STUCK_BROWSER?await page.evaluate(()=>surface):null
    const report={runs,verified,qualityChecks,recovered,mock,joined:after.joins,paired:after.pairs,
      restarts:after.metrics[0]?.workerRestarts,errors}
    await mkdir('reports/sessions',{recursive:true})
    await writeFile('reports/sessions/landscape-'+start+'.json',JSON.stringify(report))
    console.log(JSON.stringify(report))
    if (mock) assert(mock.observed && mock.negative && mock.restart && mock.resumed && !mock.armed)
    assert.equal(after.joins,1)
    assert.equal(after.pairs,1)
    assert.equal(report.restarts,0)
    assert.deepEqual(errors,[])
    assert.equal(verified,runs.length+qualityChecks)
    assert.equal(recovered,sequence.filter(n=>n===3).length)
  } catch (e) {
    const a=await status()
    console.log(JSON.stringify({runs,last:await page.evaluate(()=>readTest()),ev:a.audit.slice(-17).map(r=>r.slice(1,4)),joins:a.joins}))
    throw e
  }
})
