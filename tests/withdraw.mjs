/** Remove a synthetic window, never the user's app. Check the actual decoded marker. */
import { lab, delay } from './browser.mjs'
import { strict as assert } from 'node:assert'
import { writeFile,mkdir } from 'node:fs/promises'

process.env.PRO_SWITCH_CHART='1'
process.env.PRO_RELEASE_CHART='1'
const baseline=process.env.PRO_IDLE_REFERENCE==='1'
const rounds=Number(process.env.PRO_HANDOFF_RUNS || 3)
const readings=[]
await lab(['--generated','--static','--width','640','--height','360','--seconds',String(110+rounds*35)],async({page,status,base})=>{
  const errors=[]
  page.on('pageerror',e=>errors.push(e.name))
  const ready=()=>page.locator('body[data-state=ready] #connect[hidden]').waitFor({state:'attached',timeout:25000})
  await page.setViewportSize({width:972,height:690})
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
  await ready()
  await page.evaluate(()=>{
    const v=document.querySelector('#screen')
    const c=document.createElement('canvas')
    c.width=c.height=1
    const g=c.getContext('2d',{willReadFrequently:true})
    window.mark=()=>{
      if(!v.videoWidth||v.readyState<2) return ''
      g.drawImage(v,Math.floor(v.videoWidth/2),Math.floor(v.videoHeight/2),1,1,0,0,1,1)
      const [r,green,b]=g.getImageData(0,0,1,1).data
      if(r-b>110 && green-b>110) return 'next'
      return r-b>110 && r-green>90?'window':b-r>110 && b-green>90?'desktop':'unknown'
    }
    window.painted=[]
    const onFrame=()=>{
      if(document.querySelector('#connect').hidden && !v.dataset.repair && document.body.dataset.state==='ready'){
        window.painted.push(window.mark())
      }
      v.requestVideoFrameCallback(onFrame)
    }
    v.requestVideoFrameCallback(onFrame)
  })
  const marker=async target=>{
    await ready()
    await page.waitForFunction(target=>window.mark()===target,target,{timeout:10000})
  }
  const openWindow=async()=>{
    await page.locator('#left [data-tool=windows]').click()
    await page.locator('button.link-row').filter({hasText:'Chart 1'}).click()
    await marker('window')
    await delay(750)
  }
  const withdraw=async()=>{
    const start=Date.now()
    const data=await status('withdraw')
    await page.getByText('当前画面已暂停',{exact:true}).waitFor({timeout:6500})
    const idle=await status()
    assert.equal(idle.joins,1)
    assert.equal(idle.metrics[0].videoActive,false)
    assert.equal(idle.stats[0][2],0)
    assert(!idle.audio[0].audio && !idle.audio[0].microphone)
    assert.equal(idle.stats[0][1],!baseline,'a clean worker must be idle')
    if(!baseline)assert(idle.metrics[0].workerIdle)
    assert(data.launch[0])
    return {paused:Date.now()-start,launch:data.launch[0]}
  }
  await marker('desktop')
  for(let n=0;n<rounds;n++){
    await openWindow()
    const {paused,launch}=await withdraw()
    await delay(220)
    await page.evaluate(()=>window.painted=[])
    const target=n%2===0?'next':'desktop'
    if(target==='next'){
      await page.getByRole('button',{name:'选择其他窗口',exact:true}).click()
      await page.locator('button.link-row').filter({hasText:'Chart 2'}).waitFor()
    }
    const start=Date.now()
    if(target==='next') await page.locator('button.link-row').filter({hasText:'Chart 2'}).click()
    else await page.getByRole('button',{name:'返回桌面',exact:true}).click()
    await marker(target)
    const visible=Date.now()-start
    await delay(700)
    const result=await status()
    const pictures=await page.evaluate(()=>window.painted)
    assert.deepEqual([...new Set(pictures)],[target],'a held window reappeared after new view')
    assert.equal(result.joins,1)
    assert.equal(result.launch[0]===launch,!baseline)
    assert(result.metrics[0].videoActive)
    const sample={target,paused,visible,same:result.launch[0]===launch,frame:result.metrics[0].selectMs.frame,painted:pictures.length}
    readings.push(sample)
    console.log('Measured',JSON.stringify(sample))
  }
  if(!baseline){
    await openWindow()
    const {launch}=await withdraw()
    await delay(8800)
    const idle=await status()
    assert(!idle.stats[0][1]&&!idle.metrics[0].videoActive&&!idle.metrics[0].workerIdle)
    await page.getByRole('button',{name:'返回桌面',exact:true}).click()
    await marker('desktop')
    const resumed=await status()
    assert.notEqual(resumed.launch[0],launch)
    assert.equal(resumed.joins,1)
    await openWindow()
    await withdraw()
    await status('guard=locked')
    await page.waitForFunction(async()=>!(await window.lab()).stats[0]?.[1],null,{timeout:4500})
    const locked=await status()
    assert.equal(locked.access,'locked')
    assert(!locked.stats[0][1])
    assert(!locked.audio[0].audio&&!locked.audio[0].microphone)
    console.log('Measured expiry-and-lock')
  }
  assert.deepEqual(errors,[])
  await mkdir('reports/sessions',{recursive:true})
  await writeFile('reports/sessions/withdraw-'+Date.now()+'.json',JSON.stringify({baseline,readings}))
})
