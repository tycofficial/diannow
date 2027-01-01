/** Compare the same generated application as one response vs blocking asset requests.
 * The temporary server delays assets without touching Windows or real networking.
 */
import { strict as assert } from 'node:assert'
import {lab,delay} from './browser.mjs'
import {milestones,duration} from './milestones.mjs'

if (process.env.PRO_REFLECT || process.env.PRO_DIRECT) throw Error('local measurements only')
process.env.PRO_STARTUP_TEST='1'
const timing=[]
await lab(['--generated','--static','--seconds','160'],async({page,base,context,status})=>{
  await page.close()
  for (const packed of [false,true,true,false,false,true]) {
    const p=await context.newPage()
    await milestones(p)
    const resources=[],errors=[]
    p.on('pageerror',e=>errors.push(e.name))
    p.on('request',r=>resources.push(new URL(r.url()).pathname.split('/').at(-1)))
    p.on('websocket',socket=>{
      assert.equal(new URL(socket.url()).hostname,'127.0.0.1')
      resources.push('dial')
    })
    await p.goto(base+(packed?'/':'/?serial=1'))
    await p.waitForSelector('#modal[open] input[name=password]',{timeout:23000})
    const before=await duration(p)
    assert.equal(resources.filter(x=>x==='host-directory.json').length,1)
    assert.equal(resources.filter(x=>x==='dial').length,0)
    assert(!before.dial && !before.peer,'no signaling before password')
    if (packed) assert(before.directoryStart<=before.dom)
    const gate=await status()
    assert.equal(gate.clients,0)
    await p.fill('input[name=password]',gate.password)
    await p.click('button[type=submit]')
    await p.waitForSelector('#modal[open] input[name=code]',{timeout:23000})
    await p.locator('.captcha img').evaluate(el=>el.decode())
    await p.waitForFunction(()=>window.timings.captcha>0)
    const t=await duration(p)
    assert.equal(resources.filter(x=>x==='host-directory.json').length,1)
    assert.equal(resources.filter(x=>x==='dial').length,1)
    assert.equal(resources.filter(x=>x==='main.js').length,packed?0:1)
    assert.equal(resources.filter(x=>x==='studio.css').length,packed?0:1)
    assert.equal((await status()).authorized,0)
    assert(t.captcha>=t.control && t.control>=t.offer && t.offer>=t.directoryEnd-2)
    assert(t.directoryStart<=t.directoryEnd && t.signal>=t.dial && t.offer>=t.signal)
    if (packed) assert(t.directoryStart<=t.dom)
    timing.push({packed,...t})
    console.log(packed?'inline':'external',t.dial,t.offer,t.captcha)
    await p.keyboard.press('Escape')
    await delay(150)
    assert.deepEqual(errors,[])
    await p.close()
  }
})
const median=(group,field)=>timing.filter(v=>v.packed===group).map(v=>v[field]).sort((a,b)=>a-b)[1]
const after=median(true,'captcha'),before=median(false,'captcha')
console.log(JSON.stringify({after,before,saved:before-after}))
