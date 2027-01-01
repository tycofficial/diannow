/** Offline component checks, no host, accounts or media. Exercise actual browser
 * touch events and CSS. tests/ui.mjs separately measures the full Windows path. */
import assert from 'node:assert/strict'
import { readFile, mkdir } from 'node:fs/promises'
import { chromium, webkit } from './driver.mjs'

const flavor = process.env.PRO_WEBKIT ? 'webkit' : 'chromium'
const options = flavor==='webkit' ? {} : {executablePath:process.env.CHROME_PATH || undefined,
  args:['--no-first-run','--no-proxy-server','--disable-extensions','--disable-background-networking','--mute-audio']}
const version = JSON.parse(await readFile('docs/version.json','utf8'))
const prefix = '/assets/pro-'+version.asset+'/'
const index = await readFile('docs/index.html','utf8')
const media = {css:'text/css',js:'text/javascript',svg:'image/svg+xml'}
const inline = /<script type="module" data-entry="[^"]+">[\s\S]*?<\/script>/
assert(inline.test(index))
const html = index.replace(inline,'<script type="module" src=".'+prefix+'touch-fixture.js"></script>')
const incomplete = index.replace(inline,'<script type="module" src=".'+prefix+'main.js"></script>')
const fixture = String.raw`
import { draggable, Keyboard } from './input.js'
import { Drawer } from './panels.js'
import { Tools } from './tools.js'
const $ = s=>document.querySelector(s)
const app = {mode:'window',run:fn=>fn(),reflect(){},viewport(){return {}},
  link:{async call(name){if(name!=='windows') throw Error(name)
    return Array.from({length:19},(_,i)=>({app:'示例',title:'第 '+(i+1)+' 个测试窗口 · 窗口标题自适应',ref:i+1}))}}}
window.eventsSeen = []
window.switchingView = false
app.keys = new Keyboard($('#keyboard'),(op,data)=>{
  if(data.do==='combo')eventsSeen.push(data.codes.join('+'))
  if(data.do==='down')eventsSeen.push('physical:'+data.code)
},()=>{},()=>app.keys.show(false),()=>!window.switchingView)
app.panel = new Drawer(app)
const tool = new Tools(app)
window.showHealth = limit => {
  app.profile = () => ({tier:'1080'})
  app.rate = 60
  app.host = {video:{sourceWidth:1920,sourceHeight:1080,newFrameFps:11.5,
    localLimit:limit,workerRestarts:0,adaptive:limit?'编码负载':'原始画质'}}
  app.sample = {age:46,fps:12.5,buffer:limit?null:23.4}
  app.screen = {videoWidth:1280,videoHeight:720}
  if(app.panel.current==='health')app.panel.tick()
  else tool.diagnostics()
  const box = $('#panel .summary')
  return {values:box.textContent,overflow:box.scrollWidth>box.clientWidth+1}
}
const layer = $('#float')
app.focus = () => {
  document.body.classList.add('focus')
  layer.hidden=false
}
app.switch = (spec,full) => {
  eventsSeen.push((full?'full:':'plain:')+spec.ref)
  app.panel.close()
  if(full)app.focus()
}
draggable(layer,'exit','退出','exit',[0,0],()=>{
  document.body.classList.remove('focus');layer.hidden=true
})
draggable(layer,'movie','视频模式','movie',[1,1],()=>eventsSeen.push('movie'))
draggable(layer,'keys','网页键盘','keyboard',[0,1],()=>app.keys.show(!app.keys.visible))
$('#connect').hidden=true
document.body.dataset.state='ready'
await tool.list('windows')
`
await mkdir('reports/touch',{recursive:true})
const engine = flavor==='webkit' ? webkit : chromium
const browser = await engine.launch({headless:true,...options})
const errors = []
try {
  const context = await browser.newContext({isMobile:true,hasTouch:true,deviceScaleFactor:2,
    viewport:{width:375,height:600},locale:'zh-CN'})
  let missing = false, broken = false
  await context.route('**/*',async route=>{
    const url = new URL(route.request().url())
    if (url.origin!=='https://diannow.test') return route.abort()
    const path=url.pathname
    if(path==='/') return route.fulfill({body:broken?incomplete:missing?index:html,contentType:'text/html; charset=utf-8'})
    if (broken && path===prefix+'main.js') return route.fulfill({status:503,body:'',contentType:'text/javascript'})
    if(path===prefix+'touch-fixture.js') return route.fulfill({body:fixture,contentType:'text/javascript; charset=utf-8'})
    const name=path.slice(prefix.length)
    if(!path.startsWith(prefix)|| !/^[a-z-]+\.(css|js|svg)$/.test(name)) return route.abort()
    return route.fulfill({path:'docs'+path,contentType:media[name.split('.')[1]]+'; charset=utf-8'})
  })
  const page=await context.newPage()
  page.setDefaultTimeout(7000)
  page.on('pageerror',error=>errors.push(error.message.slice(0,126)))
  for (const [width,height] of [[375,600],[390,844],[320,480],[640,480],[844,373],[820,1050],[1140,703]]) {
    await page.setViewportSize({width,height})
    await page.goto('https://diannow.test/')
    const full=page.locator('#panel button[aria-label^="全屏打开"]')
    await full.first().waitFor()
    await page.waitForTimeout(240)
    const before=await full.first().boundingBox()
    assert(before.x>0 && before.x+before.width<=width+1)
    const initial = await full.first().evaluate(el=>{
      const b=el.getBoundingClientRect()
      return el.contains(document.elementFromPoint(b.left+b.width*.5,b.top+b.height*.5))
    })
    await page.screenshot({path:'reports/touch/'+flavor+'-'+width+'.png',scale:'css'})
    if (height>=480) assert(initial,'first window missing on '+width+'x'+height)
    assert.equal(await full.count(),19)
    await full.last().tap()
    await page.locator('#float').waitFor()
    await page.locator('#float [aria-label="视频模式"]').tap()
    await page.locator('#float [aria-label="网页键盘"]').tap()
    const key=page.locator('#keyboard [data-code=KeyQ]')
    await key.tap()
    await page.locator('#keyboard [data-code=ShiftLeft]').first().tap()
    const digit = page.locator('#keyboard [data-code=Digit2]')
    assert.equal(await digit.innerText(),'@','shift must show the new symbol')
    await key.tap()
    assert.equal(await digit.innerText(),'2','sticky shift must reset')
    await page.waitForTimeout(120)
    const seen=await page.evaluate(()=>window.eventsSeen)
    assert.deepEqual(seen,['full:19','movie','KeyQ','ShiftLeft+KeyQ'])
    if (width===390 || width===1140) {
      await page.evaluate(()=>{window.switchingView=true})
      const erase=await page.locator('#keyboard [data-code=Backspace]').first().boundingBox()
      await page.mouse.move(erase.x+erase.width*.5,erase.y+erase.height*.5)
      await page.mouse.down()
      await page.waitForTimeout(120)
      await page.evaluate(()=>{
        window.switchingView=false
        window.dispatchEvent(new KeyboardEvent('keydown',{code:'Backspace',repeat:true}))
      })
      await page.waitForTimeout(560)
      await page.mouse.up()
      assert.deepEqual(await page.evaluate(()=>window.eventsSeen),seen,'key escaped across a view switch')
      await key.tap()
      assert.deepEqual(await page.evaluate(()=>window.eventsSeen),[...seen,'KeyQ'])
    }
    const dims=await page.evaluate(()=>{
      const keyboard=document.querySelector('#keyboard').getBoundingClientRect()
      const stage=document.querySelector('#stage').getBoundingClientRect()
      const clipped=[...document.querySelectorAll('#keyboard button')].filter(el=>{
        const b=el.getBoundingClientRect()
        return b.bottom>innerHeight+1 || b.right>innerWidth+1 || b.left<-1 || el.scrollWidth>el.clientWidth+1
      }).map(el=>el.dataset.code)
      return {h:Math.round(stage.height),kh:Math.round(keyboard.height),overlap:stage.bottom-keyboard.top,clipped}
    })
    console.log(flavor,width,height,initial,JSON.stringify(dims))
    if (width<=375 || height<400) await page.screenshot({path:'reports/touch/'+flavor+'-keys-'+width+'.png',scale:'css'})
    assert.deepEqual(dims.clipped,[],'a key label is clipped')
    assert(Math.abs(dims.overlap)<1 && dims.h>height*.42 && dims.kh>height*.3)
    if(width<640) await page.locator('#keyboard [data-code=More]').tap()
    const functionKeys = await page.evaluate(()=>{
      const keys=[...document.querySelectorAll('#keyboard [data-code]')]
      return {clipped:keys.filter(el=>el.scrollWidth>el.clientWidth+1 ||
                      el.getBoundingClientRect().bottom>innerHeight+1).map(k=>k.dataset.code),
              codes:keys.map(k=>k.dataset.code)}
    })
    assert.deepEqual(functionKeys.clipped,[],'symbol or function keys overflow')
    for(const code of ['PageUp','PageDown',...Array.from({length:12},(_,n)=>'F'+(n+1))])
      assert(functionKeys.codes.includes(code),'missing '+code)
    await page.locator('#keyboard [data-code=F12]').tap()
    if(width<640) await page.locator('#keyboard [data-code=Keys]').tap()
    assert.equal(await page.evaluate(()=>window.eventsSeen.at(-1)),'F12')
    await page.locator('#keyboard [data-code="Dismiss"]').tap()
    await page.locator('#float [aria-label="退出"]').tap()
    assert(!(await page.locator('#float').isVisible()))
    const busy = await page.evaluate(()=>showHealth(true))
    assert(!busy.overflow && busy.values.includes('临时目标 15 帧') &&
      busy.values.includes('1080p · 60 帧') && busy.values.includes('暂无样本'))
    const normal = await page.evaluate(()=>showHealth(false))
    assert(!normal.overflow && !normal.values.includes('主机降载') && normal.values.includes('23.4 ms'))
  }
  missing=true
  await page.addInitScript(()=>{
    Object.defineProperty(window,'RTCPeerConnection',{value:undefined})
    Object.defineProperty(navigator,'clipboard',{value:undefined})
  })
  await page.goto('https://diannow.test/')
  const copy = page.getByRole('button',{name:'复制原网址'})
  await copy.tap()
  const address=page.getByRole('textbox',{name:'原网址'})
  await address.waitFor()
  assert.equal(await address.inputValue(),'https://diannow.test/')
  await page.getByRole('button',{name:'完成'}).tap()
  await page.waitForTimeout(1350)
  assert.match(await page.locator('h1').textContent(),/不支持远控/)
  broken=true
  await page.goto('https://diannow.test/')
  const reload=page.getByRole('button',{name:'重新加载原网址'})
  await reload.waitFor()
  assert.equal(await page.locator('#progressRow').isVisible(),false)
  broken=false
  await reload.tap()
  await page.getByRole('button',{name:'复制原网址'}).waitFor()
  assert.equal(page.url(),'https://diannow.test/')
  assert.deepEqual(errors,[])
  console.log(flavor,version.asset,'touch, unsupported API and clipboard fallback passed')
} catch(e) {
  console.error(errors)
  throw e
} finally { await browser.close() }
