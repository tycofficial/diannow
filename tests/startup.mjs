/** Control the waiting time of same-origin resources. No shaping on the OS,
 * no real host registration or user login and no desktop or audio access. */
import { strict as assert } from 'node:assert'
import { lab,delay } from './browser.mjs'

if (process.env.PRO_REFLECT || process.env.PRO_DIRECT) throw Error('local measurements only')
process.env.PRO_STARTUP_TEST='1'
const timing = []
const hold = 260
await lab(['--generated','--static','--seconds','105'],async({page,base,context,status})=>{
  await page.close()
  for(const preload of [false,true,true,false,false,true]) {
    const p = await context.newPage()
    const resources = []
    p.on('pageerror',err=>console.log('script',err.name,err.message.slice(0,100)))
    p.on('requestfailed',req=>console.log('failed asset',new URL(req.url()).pathname,req.failure()?.errorText))
    p.on('response',res=>{if(res.status()>399)console.log('status',res.status(),new URL(res.url()).pathname)})
    p.on('websocket',socket=>{
      resources.push('dial')
      assert.equal(new URL(socket.url()).hostname,'127.0.0.1')
      if (process.env.PRO_DEBUG_BOOT) {
        socket.on('framereceived',p=>console.log('response',JSON.parse(p.payload).type))
        socket.on('framesent',p=>console.log('send',JSON.parse(p.payload).type))
        socket.on('socketerror',e=>console.log('socket failed',e.name))
      }
    })
    await p.addInitScript(()=>{
      window.notes = []
      new MutationObserver(()=>{
        const note = document.getElementById('phase')?.textContent
        if (note && note!==window.notes.at(-1)) window.notes.push(note)
      }).observe(document,{subtree:true,childList:true})
      // The second stage starts when the directory has been consumed.
      const Observer = new MutationObserver(()=>{
        if(document.querySelector('#phase')?.textContent==='联系电脑'){
          window.dialMs=performance.now()
          Observer.disconnect()
        }
      })
      Observer.observe(document,{childList:true,subtree:true})
    })
    p.on('request',r=>resources.push(new URL(r.url()).pathname.split('/').at(-1)))
    await p.goto(base+(preload?'/':'/?serial=1'))
    await p.waitForSelector('input[name=password]',{timeout:17000}).catch(async error=>{
      console.log('diagnosis',resources,await p.evaluate(()=>[document.title,document.body.dataset.state,
        window.notes,window.dialMs]))
      throw error
    })
    const t = await p.evaluate(()=>({
      dial: Math.round(window.dialMs),
      dom: Math.round(performance.getEntriesByType('navigation')[0].domContentLoadedEventEnd),
      address: Math.round(performance.getEntriesByType('resource').find(r=>r.name.endsWith('/host-directory.json')).startTime)
    }))
    assert.equal(resources.filter(v=>v==='host-directory.json').length,1)
    assert.equal(resources.filter(v=>v==='dial').length,1)
    assert.equal((await status()).authorized,0)
    assert(t.dial>0 && t.address<=t.dial)
    timing.push({preload,...t})
    console.log(preload?'parallel':'serial',t)
    await p.keyboard.press('Escape')
    await delay(200)
    await p.close()
  }
})
const median = (group,field)=>timing.filter(v=>v.preload===group).map(v=>v[field]).sort((a,b)=>a-b)[1]
const after=median(true,'dial'), before=median(false,'dial')
assert(median(true,'address')<median(true,'dom'),'early GET should overlap module loading')
console.log(JSON.stringify({hold,after,before,saved:before-after}))
