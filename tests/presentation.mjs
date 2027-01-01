/** The combined button must use the same trusted browser gesture; no desktop access. */
import assert from 'node:assert/strict'
import { lab,delay } from './browser.mjs'
await lab(['--static','--generated','--width','720','--height','404','--seconds','125'], async({page,base,status})=>{
  const errors=[]
  page.on('pageerror',e=>errors.push(e.name))
  page.setDefaultTimeout(13000)
  await page.goto(base+'/')
  await page.waitForSelector('input[name=password]')
  const init=await status()
  assert.equal(init.clients,0)
  await page.fill('input[name=password]',init.password)
  await page.click('button[type=submit]')
  await page.waitForSelector('input[name=code]')
  const q=await status()
  await page.fill('input[name=code]',q.code)
  await page.click('button[type=submit]')
  await page.waitForSelector('body[data-state=ready] #connect[hidden]',{state:'attached',timeout:27000})
  const hit=(where,what)=>page.locator('#'+where+' [data-tool="'+what+'"]').click()
  const check=(focused,full)=>page.waitForFunction(([focus,full])=>
    document.body.classList.contains('focus')===focus &&
    !!(document.fullscreenElement||document.webkitFullscreenElement)===full &&
    document.getElementById('float').hidden===!focus,[focused,full])
  for(const [width,height] of [[320,568],[390,791],[1024,675],[1366,768]]){
    await page.setViewportSize({width,height})
    await delay(85)
    const button=page.getByRole('button',{name:'全屏无干扰',exact:true})
    const fits=await button.evaluate(b=>{
      const r=b.getBoundingClientRect()
      return r.top>=0 && r.right<=innerWidth && r.bottom<=innerHeight && b.scrollWidth<=b.clientWidth+1 &&
        b.scrollHeight<=b.clientHeight+1
    })
    assert(fits,'combined button clipped '+width)
  }
  await hit('right','immersive')
  await check(true,true)
  await page.waitForFunction(()=>document.querySelector('#float [data-tool="full"]').title==='退出网页全屏')
  await hit('float','keys')
  await page.locator('#keyboard [data-code=Language]').waitFor()
  await hit('float','keys')
  await hit('float','focus')
  await check(false,false)
  await hit('right','focus')
  await check(true,false)
  await hit('float','full')
  await check(true,true)
  await hit('float','full')
  await check(true,false)
  await hit('float','focus')
  await check(false,false)
  await hit('headerTools','full')
  await check(false,true)
  await hit('right','immersive')
  await check(true,true)
  await hit('float','focus')
  await check(false,true)
  await hit('headerTools','full')
  await check(false,false)
  await hit('right','immersive')
  await check(true,true)
  await page.evaluate(()=>document.exitFullscreen())
  await check(false,false)
  await page.evaluate(()=>Object.defineProperty(document.documentElement,'requestFullscreen',{
    value:()=>Promise.reject(new DOMException('Blocked','NotAllowedError'))}))
  await hit('right','immersive')
  await check(true,false)
  await hit('float','focus')
  await check(false,false)
  const current=await status()
  assert.equal(current.joins,1)
  assert.deepEqual(errors,[])
  console.log('One-click fullscreen + focus, keyboard, both orders, browser exit, restricted fallback, 4 sizes passed')
})
