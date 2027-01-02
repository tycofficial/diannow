/** Exercise the actual static app and RTC transport against a private chart.
 * The disposable host records actions only. Never send input to Windows. */
import assert from 'node:assert/strict'
import {lab,delay} from './browser.mjs'

if (process.env.PRO_DIRECT || process.env.PRO_REFLECT || process.env.PRO_WINDOW_FIXTURE)
  throw Error('Requires the local synthetic viewer')
process.env.PRO_GESTURE_TEST = '1'
process.env.PRO_SWITCH_CHART = '1'
process.env.PRO_SOURCE_HZ = '12'
await lab(['--static','--generated','--width','960','--height','540','--seconds','120'],
async ({page,base,status})=>{
  const errors=[]
  page.on('pageerror',e=>errors.push(e.name))
  page.setDefaultTimeout(22000)
  // Never trace packets other than this fixture's own mouse/key events.
  await page.addInitScript(()=>{
    window.moves=[]
    const frame=HTMLVideoElement.prototype.requestVideoFrameCallback
    window.missingFrame=false
    HTMLVideoElement.prototype.requestVideoFrameCallback=function(callback){
      if (this.id==='screen' && !window.missingFrame) {
        window.missingFrame=true
        return frame.call(this,()=>{})
      }
      return frame.call(this,callback)
    }
    let channel
    const send=RTCDataChannel.prototype.send
    const buffered=Object.getOwnPropertyDescriptor(RTCDataChannel.prototype,'bufferedAmount')
    Object.defineProperty(RTCDataChannel.prototype,'bufferedAmount',{get(){
      if(this.label==='motion') {
        channel=this
        if(window.clogged) return 17000
      }
      return buffered.get.call(this)
    }})
    window.drain=()=>{
      window.clogged=false
      channel.dispatchEvent(new Event('bufferedamountlow'))
    }
    RTCDataChannel.prototype.send=function(s){
      if (typeof s==='string' && ['motion','control'].includes(this.label)) {
        const m=JSON.parse(s)
        if (m.op==='pointer' || m.op==='key')
          window.moves.push([this.label,m.do,m.code,m.u,m.v,m.frameTicket])
      }
      return send.call(this,s)
    }
  })
  await page.goto(base+'/')
  await page.waitForSelector('input[name=password]')
  const auth=await status()
  assert.equal(auth.clients,0)
  await page.fill('input[name=password]',auth.password)
  await page.click('button[type=submit]')
  await page.waitForSelector('input[name=code]')
  await page.fill('input[name=code]',(await status()).code)
  await page.click('button[type=submit]')
  const waitReady=async()=>{
    await page.waitForSelector('body[data-state=ready] #connect[hidden]',{state:'attached'})
    await page.waitForSelector('#stage.local-mouse')
    await page.waitForFunction(()=>document.querySelector('#screen').videoWidth>0)
  }
  await waitReady()
  assert(await page.evaluate(()=>window.missingFrame))
  assert.equal((await status()).audit.filter(x=>x[1]==='request' && x[2]==='hide').length,0)
  console.log('ok recovered dropped initial video callback in the original session')
  const pos=async()=>{
    const b=await page.locator('#stage').boundingBox()
    return {x:Math.round(b.x+b.width/2),y:Math.round(b.y+b.height/2)}
  }
  const events=()=>page.evaluate(()=>moves.slice())
  const reset=()=>page.evaluate(()=>{moves.length=0})
  const cursor=()=>page.locator('#surface').evaluate(el=>getComputedStyle(el).cursor)
  const observed=async()=> (await status()).audit.filter(x=>x[1]==='gesture').map(x=>x[2])
  const {x,y}=await pos()
  await page.mouse.move(x,y)
  assert.match(await cursor(),/image\/svg\+xml/)
  assert.equal(await page.locator('#pointer').isVisible(),false)
  await delay(100)
  await reset()
  // Even if both video callbacks and animation frames pause, a move can
  // leave the browser in the dispatching task without waiting for a frame.
  const synchronous=await page.evaluate(({x,y})=>{
    document.querySelector('#surface').dispatchEvent(new PointerEvent('pointermove',
      {pointerType:'mouse',pointerId:1,bubbles:true,clientX:x+25,clientY:y}))
    return moves.some(([lane,action])=>lane==='motion' && action==='move')
  },{x,y})
  assert(synchronous,'first motion waited for animation')
  await delay(60)
  await reset()
  await page.evaluate(()=>{window.clogged=true})
  await page.mouse.move(x+111,y,{steps:10})
  assert.equal((await events()).length,0)
  assert.match(await cursor(),/image\/svg\+xml/)
  await page.evaluate(()=>drain())
  await delay(160)
  const moved=await events()
  assert.equal(moved.length,1)
  assert(moved[0][3]>.57 && moved[0][5]>0)
  assert(Math.abs((await observed()).at(-1).u-moved[0][3])<.001)
  console.log('ok immediate local cursor and latest-only congestion recovery')

  await page.mouse.down()
  await page.evaluate(()=>{window.clogged=true})
  await page.mouse.move(x-70,y)
  await page.keyboard.press('Escape')
  await page.waitForSelector('#stage.released')
  assert.doesNotMatch(await cursor(),/image\/svg\+xml/)
  await page.evaluate(()=>drain())
  await page.mouse.up()
  await page.mouse.move(x,y)
  await page.mouse.wheel(0,220)
  await page.keyboard.press('A')
  await delay(150)
  const trace=await events()
  assert.deepEqual(trace.map(row=>row[1]),['move','press','release','clear'])
  const before=(await observed()).length
  await page.mouse.click(x,y)
  await page.waitForSelector('#stage.local-mouse')
  await delay(130)
  assert.equal((await observed()).length,before,'re-entry clicked the remote')
  await page.mouse.click(x,y)
  await delay(200)
  assert.deepEqual((await observed()).slice(-2).map(m=>m.do),['press','release'])
  console.log('ok Escape releases drag, clears stale input, re-entry consumes first click')

  await page.locator('#left [data-tool=windows]').click()
  await page.waitForSelector('#drawer:not([hidden])')
  await page.keyboard.press('Escape')
  await page.waitForSelector('#drawer[hidden]',{state:'attached'})
  assert.match(await cursor(),/image\/svg\+xml/)
  assert(!(await events()).some(x=>x[2]==='Escape'))
  await page.locator('#left [data-tool=windows]').click()
  await page.locator('button.link-row').filter({hasText:'Chart 1'}).click()
  await page.waitForSelector('#left [data-tool=windows].on')
  await waitReady()
  await delay(420)
  const p=await pos()
  await reset()
  await page.mouse.move(p.x+40,p.y)
  await delay(120)
  assert((await events()).some(x=>x[1]==='move' && x[5]!==moved[0][5]))
  await page.evaluate(()=>{window.clogged=true})
  await page.mouse.move(p.x-60,p.y)
  await page.evaluate(()=>window.dispatchEvent(new Event('blur')))
  assert.doesNotMatch(await cursor(),/image\/svg\+xml/)
  await page.evaluate(()=>{drain();window.dispatchEvent(new Event('focus'))})
  await delay(120)
  assert.equal((await events()).filter(x=>x[1]==='move').length,1)
  await page.keyboard.press('Escape')
  await page.waitForSelector('#stage.released')
  assert.equal((await status()).joins,1)
  assert.deepEqual(errors,[])
  console.log('passed desktop and window cursor, drawer, focus loss and one continuous connection')
})
