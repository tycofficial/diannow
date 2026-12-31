/** Local, authenticated, generated WebRTC only. No live desktop or native input. */
import assert from 'node:assert/strict'
import {mkdir,writeFile} from 'node:fs/promises'
import {lab,delay} from './browser.mjs'

if (process.env.PRO_DIRECT || process.env.PRO_REFLECT) throw Error('local fixture required')
process.env.PRO_SWITCH_CHART='1'
process.env.PRO_SOURCE_HZ='24'
const sequence=(process.env.PRO_CHARTS||'12321').split('').map(Number)
await lab(['--generated','--static','--width','960','--height','540','--seconds','160'],async ({page,base,status})=>{
  const errors=[],runs=[]
  page.on('pageerror',e=>errors.push(e.name))
  page.setDefaultTimeout(23500)
  await page.setViewportSize({width:+process.env.PRO_TABLET_W||1280,height:+process.env.PRO_TABLET_H||800})
  await page.goto(base+'/')
  await page.waitForSelector('input[name=password]')
  const auth=await status()
  await page.fill('input[name=password]',auth.password)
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
      return {w,h,stage:[stage.width,stage.height],mismatch:Math.abs(w*stage.height/h/stage.width-1),
        chart:pixels[0]>90 && pixels[2]>90,shown:document.querySelector('#connect').hidden && !video.dataset.repair,
        changes:window.changes,ready:document.body.dataset.state==='ready'}
    }
  })
  const start=Date.now()
  try {
    for (const id of sequence) {
      await page.locator('#left [data-tool=windows]').click()
      const open=page.locator('button.link-row').filter({hasText:'Chart '+id})
      await open.waitFor({timeout:8000})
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
    const after=await status()
    const verified=after.audit.filter(e=>e[1]==='window-fit' && e[2]==='matched').length
    const recovered=after.audit.filter(e=>e[1]==='decoder-refresh').length
    const report={runs,verified,recovered,joined:after.joins,paired:after.pairs,
      restarts:after.metrics[0]?.workerRestarts,errors}
    await mkdir('reports/sessions',{recursive:true})
    await writeFile('reports/sessions/landscape-'+start+'.json',JSON.stringify(report))
    console.log(JSON.stringify(report))
    assert.equal(after.joins,1)
    assert.equal(after.pairs,1)
    assert.equal(report.restarts,0)
    assert.deepEqual(errors,[])
    assert.equal(verified,sequence.length)
    assert.equal(recovered,sequence.filter(n=>n===3).length)
  } catch (e) {
    const a=await status()
    console.log(JSON.stringify({runs,last:await page.evaluate(()=>readTest()),ev:a.audit.slice(-17).map(r=>r.slice(1,4)),joins:a.joins}))
    throw e
  }
})
