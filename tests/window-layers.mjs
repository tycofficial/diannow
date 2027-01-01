/** Browser-only input/overlay checks. No link to a real desktop. */
import { strict as assert } from 'node:assert'
import { lab } from './browser.mjs'

await lab(['--generated','--seconds','80'], async ({ page, base, context }) => {
  const issues = []
  page.on('pageerror',e=>issues.push(e.name))
  page.setDefaultTimeout(10000)
  const touch = await context.newCDPSession(page)
  await touch.send('Emulation.setTouchEmulationEnabled', { enabled:true, maxTouchPoints:5 })
  const press = async code => {
    const b = await page.locator('[data-code='+code+']').boundingBox()
    assert(b)
    await touch.send('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[{x:b.x+b.width/2,y:b.y+b.height/2}]})
    await touch.send('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]})
  }
  await page.goto(base+'/empty')
  await page.addStyleTag({url:base+'/studio.css'})
  await page.evaluate(async () => {
    const { Keyboard } = await import('/input.js')
    const { Link } = await import('/session.js')
    const { Tools } = await import('/tools.js')
    document.body.replaceChildren()
    Object.assign(document.body.style,{display:'block',width:'100vw',height:'100vh'})
    const el = document.createElement('div')
    el.id='keyboard'
    el.style.cssText='position:fixed;left:0;right:0;bottom:0;height:45vh;'
    document.body.append(el)
    window.packets=[]
    window.keys = new Keyboard(el,(op,data)=>window.packets.push([op,data]),()=>{},()=>{},()=>true)
    window.Link = Link
    window.Tools = Tools
  })
  for (const [width,height] of [[320,650],[390,690],[640,360],[1024,768],[1366,768]]) {
    await page.setViewportSize({width,height})
    const shape = await page.evaluate(() => {
      window.keys.show(true)
      window.packets=[]
      const k=document.querySelector('[data-code=Language]')
      const b=k.getBoundingClientRect()
      return [b.left,b.width,b.right,b.bottom,k.scrollWidth-k.clientWidth]
    })
    assert(shape[0]>=0 && shape[1]>14 && shape[2]<=width && shape[3]<=height,JSON.stringify(shape))
    assert(shape[4]<3,JSON.stringify([width,shape]))
    await press('Language')
    assert.deepEqual(await page.evaluate(()=>window.packets),[['key',{do:'combo',codes:['MetaLeft','Space']}]])
    if (width<640) {
      await press('More')
      assert.equal(await page.locator('[data-code=F12]').count(),1)
      assert.equal(await page.locator('[data-code=Language]').count(),1)
      await press('Keys')
      assert.equal(await page.locator('[data-code=F8]').count(),1)
    }
  }
  const result = await page.evaluate(async () => {
    const { Link, Tools } = window
    window.keys.show(false)
    const sent=[], menu=[]
    const fake = { active:true,ready:true,permission:'control',layerMark:0,popupOpen:false,
      ctl:{send:msg=>sent.push(msg.mark)},inFlight:new Map(),sequence:0,
      presentLayers:Link.prototype.presentLayers,shownRtp:0xffffffe0,
      call:async (method,data)=>{if (method==='windowAction') menu.push([method,data]);return []} }
    const tap=()=>Link.prototype.input.call(fake,'pointer',{do:'tap',u:.5,v:.5})
    const layers=(mark,rtp,popup)=>Link.prototype.control.call(fake,{event:'layers',mark,rtp,popup})
    const show=rtp=>{fake.shownRtp=rtp;fake.presentLayers(true)}
    layers(17,25,true)
    tap()
    show(0xffffffff)
    tap()
    show(23)
    tap()
    show(28)
    tap()
    const panel = {open:()=>{},close:()=>{},tool:()=>{},add:(...args)=>document.body.append(...args),explain:()=>{}}
    const tools = new Tools({panel,mode:'window',link:fake,run:fn=>fn()})
    await tools.list('windows')
    const button=Array.from(document.querySelectorAll('button')).find(k=>k.textContent==='关闭当前弹窗')
    button.click()
    layers(32,22,false)
    tap()
    layers(49,null,true)
    tap()
    show(undefined)
    tap()
    return {sent,menu,popup:fake.popupOpen}
  })
  assert.deepEqual(result,{sent:[0,0,0,17,32,32,49],menu:[['windowAction',{action:'closePopup',mark:17}]],popup:true})
  assert.deepEqual(issues,[])
  console.log('5 keyboard sizes, IME tap, F8/F12, popup close, timestamp rollover and WebView fallback passed')
})
