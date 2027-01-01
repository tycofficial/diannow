/** Local, test-owned Windows app. Never select, move or type in another app. */
import { strict as assert } from 'node:assert'
import { readFile } from 'node:fs/promises'
import { lab, delay } from './browser.mjs'

if (process.env.PRO_REFLECT || process.env.PRO_DIRECT || process.env.PRO_WINDOW_FIXTURE) {
  throw Error('Use only the local disposable Windows test window')
}
process.env.PRO_GESTURE_NATIVE='1'
process.env.PRO_LARGE='1'
const statusFile=process.env.PRO_LIVE_STATUS
const available = async()=>{
  if (!statusFile) return true
  const s = JSON.parse((await readFile(statusFile,'utf8')).replace(/^\uFEFF/,''))
  return s.registered && !s.desktopSessions && !s.pendingLogin && !s.lidOpen && s.lidAccess==='control'
}
if (!await available()) throw Error('Waiting for an idle host')
await lab(['--static','--seconds','114','--width','680','--height','425'],async({page,context,base,status})=>{
  const cdp = await context.newCDPSession(page)
  await cdp.send('Emulation.setTouchEmulationEnabled',{enabled:true,maxTouchPoints:5})
  await page.setViewportSize({width:1040,height:712})
  const check = setInterval(async()=>{
    if (!await available().catch(()=>false)) {
      clearInterval(check)
      await page.close().catch(()=>{})
    }
  },500)
  const waitFor = async (condition,ms=8000)=>{
    const end=Date.now()+ms
    while (Date.now()<end) {
      if (!await available()) throw Error('yield to active user')
      const snap=await status()
      if (condition(snap)) return snap
      await delay(90)
    }
    const snap=await status()
    console.log('timeout',snap.geometry,snap.audit.slice(-8))
    throw Error('Timed out waiting for the application to settle')
  }
  try {
    page.setDefaultTimeout(19000)
    await page.goto(base+'/')
    await page.waitForSelector('input[name=password]')
    const init = await status()
    assert.equal(init.clients,0)
    await page.fill('input[name=password]',init.password)
    await page.click('button[type=submit]')
    await page.waitForSelector('input[name=code]')
    const q = await status()
    await page.fill('input[name=code]',q.code)
    await page.click('button[type=submit]')
    await page.waitForSelector('body[data-state=ready] #connect[hidden]',{state:'attached'})
    await page.click('#left [data-tool=windows]')
    const choices=page.locator('#panel .link-row')
    await choices.first().waitFor()
    assert.equal(await choices.count(),1)
    await choices.first().click()
    await page.waitForSelector('#left [data-tool=windows].on')
    await delay(1100)
    const checkGestures=async(label,u=.50,v=.50)=>{
      await page.waitForSelector('#connect[hidden]',{state:'attached'})
      await delay(660)
      const [x,y,w,h] = await page.evaluate(([u,v])=>{
        const el=document.querySelector('#screen')
        const box=el.getBoundingClientRect()
        const scale=Math.min(box.width/el.videoWidth,box.height/el.videoHeight)
        return [Math.round(box.x+box.width/2+(u-.5)*scale*el.videoWidth),
                Math.round(box.y+box.height/2+(v-.5)*scale*el.videoHeight),el.videoWidth,el.videoHeight]
      },[u,v])
      const send=(type,...points)=>cdp.send('Input.dispatchTouchEvent',{type,touchPoints:points.map(
        ([id,dx=0,dy=0])=>({id,x:x+dx,y:y+dy,radiusX:3,radiusY:3}))})
      const touch=(...points)=>send('touchStart',...points)
      const move=(...points)=>send('touchMove',...points)
      const up=()=>send('touchEnd')
      const hit=await page.evaluate(([x,y])=>document.elementFromPoint(x,y)?.id,[x,y])
      assert(['surface','grip','stage'].includes(hit),'touch surface covered by '+hit)
      const count = (await status()).actions.length
      await touch([1])
      await move([1,0,-14])
      await move([1,0,-40])
      await up()
      await waitFor(s=>s.actions.slice(count).some(x=>x.startsWith('wheel -')))
      await touch([1],[2,23])
      await delay(50)
      await up()
      await waitFor(s=>s.actions.slice(count).includes('right-up'))
      await touch([1])
      await delay(454)
      await move([1,-12,-9])
      await delay(90)
      await move([1,-28,-12])
      await delay(80)
      await up()
      const after=await waitFor(s=>s.actions.slice(count).includes('left-up'))
      const actions=after.actions.slice(count)
      const withoutMotion=actions.filter(x=>!x.startsWith('held-motion'))
      assert.deepEqual(withoutMotion,['wheel -120','right-down','right-up','click received','left-up'])
      assert(actions.includes('held-motion'))
      assert.equal(after.joins,1)
      console.log(label,'source',after.geometry.slice(2,4).join('x'),'decoded',w+'x'+h,'wheel right drag OK')
    }
    await checkGestures('window')
    await page.click('#left [data-tool=quality]')
    await page.getByRole('button',{name:'2K',exact:true}).click()
    await page.getByRole('button',{name:'按画质展开',exact:true}).click()
    await waitFor(s=>s.geometry[2]>1920)
    await page.waitForFunction(()=>document.querySelector('#screen').videoWidth>1920)
    await page.click('#panelTools button:last-child')
    await checkGestures('work area near lower edge',.86,.72)
    await page.click('#right [data-tool=focus]')
    await page.setViewportSize({width:1280,height:720})
    await waitFor(s=>s.geometry[2]===2560 && s.geometry[3]===1440)
    await page.waitForFunction(()=>document.querySelector('#screen').videoWidth===2560)
    await checkGestures('enlarged',.88,.58)
    await page.setViewportSize({width:720,height:1280})
    await waitFor(s=>s.geometry[3]===2560 && s.geometry[2]===1440)
    await page.waitForFunction(()=>document.querySelector('#screen').videoHeight===2560)
    await checkGestures('portrait',.43,.80)
    await page.click('#float [data-tool=focus]')
    await page.click('#left [data-tool=desktop]')
    await waitFor(s=>s.geometry.slice(2,4).every((n,i)=>Math.abs(n-q.geometry[i+2])<4))
    console.log('original window size restored')
  } finally { clearInterval(check) }
})
