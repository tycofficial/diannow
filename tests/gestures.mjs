/** Deliver touch through the browser's hit testing, UI and WebRTC stack.
 * A disposable host records the decoded pointer events instead of dispatching
 * them to a real desktop. No authentication or production host state is used. */
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { lab, delay } from './browser.mjs'

process.env.PRO_GESTURE_TEST = '1'
await lab(['--static','--generated','--width','720','--height','404','--seconds','125'], async ({page,context,base,status}) => {
  const remote = process.env.PRO_PUBLIC_UI === '1'
  const origin = remote ? 'https://tycofficial.github.io/diannow/' : base+'/'
  if (remote) {
    assert(process.env.PRO_DIRECT==='1' || process.env.PRO_REFLECT==='1')
    const descriptor = 'wifi/host-directory.json'
    const temp = await (await fetch(base+'/'+descriptor)).json()
    assert(temp.host && temp.host!==JSON.parse(await readFile('docs/'+descriptor,'utf8')).host)
    await page.route('**/host-directory.json*',route=>route.request().url()===origin+descriptor
      ? route.fulfill({json:temp,headers:{'cache-control':'no-store'}}) : route.abort())
  }
  const errors = []
  page.on('pageerror',e=>errors.push(e.name))
  const cdp = await context.newCDPSession(page)
  await cdp.send('Emulation.setTouchEmulationEnabled',{enabled:true,maxTouchPoints:5})
  await page.setViewportSize({width:390,height:680})
  const doc = await page.goto(origin)
  assert.equal(page.url(),origin)
  assert((await doc.body()).equals(await readFile('docs/index.html')))
  await page.waitForSelector('input[name=password]')
  const initial = await status()
  assert.equal(initial.authorized,0)
  assert.equal(initial.clients,0)
  assert(initial.password)
  await page.fill('input[name=password]',initial.password)
  await page.click('button[type=submit]')
  await page.waitForSelector('input[name=code]')
  const login = await status()
  assert.equal(login.authorized,0)
  assert(login.code)
  await page.fill('input[name=code]',login.code)
  await page.click('button[type=submit]')
  const waitVideo=async()=>{
    await page.waitForSelector('body[data-state=ready] #connect[hidden]',{state:'attached'})
    await page.waitForFunction(()=>document.querySelector('#screen').videoWidth>0)
    await delay(480)
  }
  await waitVideo()
  const observed=async()=> (await status()).audit.filter(x=>x[1]==='gesture').map(x=>x[2])
  let passed = 0
  const check=async(label,gesture,verify)=>{
    const start=(await observed()).length
    await gesture()
    await delay(230)
    const seen=(await observed()).slice(start)
    try {verify(seen)} catch(e) {
      console.log('failed',label,seen.map(v=>[v.do,v.button,v.delta]).slice(0,12))
      throw e
    }
    passed++
    console.log('ok',label,seen.length)
  }
  let x,y
  const center = async()=>{
    const surface=await page.locator('#screen').boundingBox()
    x=Math.round(surface.x+surface.width/2)
    y=Math.round(surface.y+surface.height/2)
  }
  await center()
  const touch=(type,...points)=>cdp.send('Input.dispatchTouchEvent',{type,
    touchPoints:points.map(([id,dx=0,dy=0])=>({id,x:x+dx,y:y+dy,radiusX:3,radiusY:3,force:.5}))})
  const down=(...points)=>touch('touchStart',...points)
  const move=(...points)=>touch('touchMove',...points)
  const up=()=>touch('touchEnd')
  const swipe=async(dx,dy,two=false)=>{
    const fingers=(a,b)=>two ? [[1,a,b],[2,a+28,b]] : [[1,a,b]]
    await down(...fingers(0,0))
    for (const f of [.22,.57,1]) await move(...fingers(Math.round(f*dx),Math.round(f*dy)))
    await up()
  }
  const wheel=(sign,horizontal=false)=>seen=>{
    assert(seen.length>0)
    assert(seen.every(m=>m.do==='wheel' && m.horizontal===horizontal && m.delta*sign>0 && m.delta%120===0))
    assert(seen.every(m=>Math.abs(m.u-seen[0].u)<.001 && Math.abs(m.v-seen[0].v)<.001),'wheel drift')
  }
  const tap=button=>seen=>assert.deepEqual(seen.map(m=>[m.do,m.button]),[['tap',button]])
  const twoTap=async()=>{await down([1],[2,25]);await delay(55);await up()}
  const hold=async()=>{await down([1]);await delay(445)}
  const drag=async()=>{await hold();await move([1,14,5]);await delay(50);await move([1,45,19]);await up()}
  const dragged=seen=>{
    assert.equal(seen[0]?.do,'press')
    assert.equal(seen.at(-1)?.do,'release')
    assert.deepEqual(seen.filter(v=>v.do!=='move').map(v=>v.button),['left','left'])
    assert(seen.some(v=>v.do==='move') && seen.at(-1).u>seen[0].u,'drag position')
  }
  await check('phone up',()=>swipe(0,-48),wheel(-1))
  await check('short down',()=>swipe(0,16),wheel(1))
  await check('swipe left',()=>swipe(-62,1),wheel(1,true))
  await check('tap with jitter',async()=>{await down([1]);await move([1,2,2]);await up()},tap('left'))
  await check('hold then drag',drag,dragged)
  await check('two-finger right',twoTap,tap('right'))
  await check('cancel hold',async()=>{await hold();await touch('touchCancel')},seen=>{
    assert.deepEqual(seen.map(v=>v.do),['press','release'])
  })
  await check('scroll never turns into hold',async()=>{
    await down([1]);await move([1,0,-26]);await delay(430);await move([1,0,-52]);await up()
  },wheel(-1))
  await check('second finger after hold',async()=>{await hold();await down([1],[2,22]);await up()},
    seen=>assert.deepEqual(seen.map(v=>v.do),['press','release']))
  await check('two-finger scroll',()=>swipe(1,-51,true),wheel(-1))
  await check('three fingers do not click',async()=>{await down([1],[2,20],[3,-20]);await up()},seen=>assert.equal(seen.length,0))
  const tool=async id=>page.locator('#right [data-tool='+id+']').click()
  await tool('pad')
  await delay(160)
  await check('trackpad motion',()=>swipe(39,1),seen=>assert(seen.length && seen.every(v=>v.do==='move')))
  await check('trackpad scroll',()=>swipe(0,52,true),wheel(1))
  await check('trackpad right',twoTap,tap('right'))
  await tool('pad')
  await page.setViewportSize({width:1130,height:706})
  await delay(900)
  await tool('focus')
  await page.waitForSelector('body.focus')
  await delay(670)
  await center()
  await check('landscape focus scroll',()=>swipe(2,-145),wheel(-1))
  await check('landscape focus drag',drag,dragged)
  await check('landscape focus right',twoTap,tap('right'))
  await page.locator('#float [data-tool=keys]').click()
  await page.locator('#keyboard').waitFor()
  await delay(650)
  await center()
  await check('focus with keyboard scroll',()=>swipe(0,52),wheel(1))
  await check('focus with keyboard right',twoTap,tap('right'))
  assert.deepEqual(errors,[])
  assert.equal((await status()).joins,1)
  console.log('passed',passed,'gesture cases with one authenticated link',remote?'public':'local')
})
