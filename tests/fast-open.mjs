/** Repeat the real navigation + trusted-device login with a disposable host.
 * Uses only generated video, isolated credentials and fake audio/input.
 */
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { lab, delay } from './browser.mjs'
import { milestones,duration } from './milestones.mjs'

const times = Math.max(1,Math.min(+process.env.PRO_CYCLES || 3,8))
const deployed = process.env.PRO_PUBLIC_UI === '1'
const remote = process.env.PRO_DIRECT==='1' || process.env.PRO_REFLECT==='1'
const samples=[]
await lab(['--static','--generated','--width','960','--height','540','--seconds',String(100+50*times)],
    async ({page,base,status})=>{
  await milestones(page)
  const errors=[]
  page.setDefaultTimeout(28000)
  page.on('pageerror',e=>errors.push(e.name))
  const entry = deployed?'https://tycofficial.github.io/diannow/':base+'/'
  const directory='wifi/host-directory.json'
  if (deployed) {
    assert(remote)
    const temp = await (await fetch(base+'/'+directory)).json()
    assert(temp.host && temp.host!==JSON.parse(await readFile('docs/'+directory,'utf8')).host)
    // Keep the real origin's DNS, TLS, directory download and caching costs.
    // Hand only the disposable test record to the app, even on retry.
    await page.addInitScript(({target,temp})=>{
      const network=window.fetch.bind(window)
      window.fetch=async (resource,options)=>{
        const url=new URL(resource?.url ?? resource,location.href)
        if (!url.pathname.endsWith('/host-directory.json')) return network(resource,options)
        if (url.href!==target) throw Error('unexpected directory')
        const res=await network(resource,options)
        if(!res.ok || (await res.json()).captchaRequired!==true) throw Error('missing directory')
        return new Response(JSON.stringify(temp),{headers:{'Content-Type':'application/json'}})
      }
    },{target:entry+directory,temp})
  }
  const html=await readFile('docs/index.html')
  let previousFlow=0
  async function visible(expected) {
    const end=Date.now()+4500
    do {
      const s=await status()
      const rows=s.audit.filter(e=>e[1]==='join')
      const last=rows.filter(e=>e[2]==='request').at(-1)?.[4]
      const receipts=rows.filter(e=>e[4]===last && e[2]==='visible')
      if (last>previousFlow && receipts.length && s.clients===1) {
        assert.equal(receipts.length,1)
        assert(expected.includes(receipts[0][5]),'wrong connection reason: '+receipts[0][5])
        assert(receipts[0][6]>0)
        assert.equal(s.authorized,1)
        previousFlow=last
        return s
      }
      await delay(80)
    } while(Date.now()<end)
    throw Error('browser display unconfirmed or previous session not released')
  }
  const limit=Date.now()+22000
  if(remote) while (!(await status()).registered && Date.now()<limit) await delay(120)
  for(let n=0;n<=times;n++){
    const response = await page.goto(entry,{waitUntil:'domcontentloaded'})
    assert.equal(response.status(),200)
    assert((await response.body()).equals(html),'entry mismatch')
    if(!n) {
      await page.waitForSelector('#modal[open] input[type=password]')
      const before = await status()
      assert.equal(before.authorized,0)
      assert.equal(before.clients,0)
      assert(before.password)
      await page.fill('input[name=password]',before.password)
      await page.click('button[type=submit]')
      await page.waitForSelector('#modal[open] input[name=code]')
      await page.locator('.captcha img').evaluate(img=>img.decode())
      assert.equal(await page.locator('#modal[open] input[type=password]').count(),0)
      const gate = await status()
      assert.equal(gate.authorized,0)
      assert.equal(gate.clients,1)
      assert(gate.metrics.every(v=>!v.videoActive))
      assert(gate.code)
      await page.fill('input[name=code]',gate.code)
      await page.evaluate(()=>{timings.submit=Math.round(performance.now())})
      await page.click('button[type=submit]')
    }
    await page.waitForFunction(()=>!!window.timings.picture && document.body.dataset.state==='ready' &&
      document.getElementById('connect').hidden && document.getElementById('screen').videoWidth>0)
    const t=await duration(page)
    assert(t.picture>=t.control && t.control>=t.offer)
    const verified=await visible(['open','reload'])
    assert(verified.authorized>=1 && verified.pairs===1)
    assert.equal(await page.locator('#modal[open] input[type=password]').count(),0)
    assert.equal(await page.evaluate(()=>performance.getEntriesByType('resource')
      .filter(r=>new URL(r.name).pathname.endsWith('/host-directory.json')).length),1)
    const ms=verified.audit.filter(l=>l[1]==='first-frame').at(-1)?.[3]
    const mark=kind=>verified.audit.filter(v=>v[1]===kind).at(-1)?.[0]
    const warm=verified.metrics.some(m=>m.preparedWorker)
    console.log('TIMING', JSON.stringify({n, ...t,hostMs:ms,warm,answerWork:mark('answer')-mark('offer')}))
    if(n) samples.push(t.picture)
    await delay(Number(process.env.PRO_BETWEEN_MS || 380))
  }
  for(let n=0;n<Math.min(6,+process.env.PRO_INAPP || 0);n++) {
    await delay(1600)
    await page.locator('#left [data-tool=settings]').click()
    const button = page.locator('#panel button').filter({hasText:'重新与这台电脑建立直连'})
    const last=await status()
    const start=await button.evaluate(el=>{
      const seen = window.inPage = {}
      const begin = performance.now()
      const observer = new MutationObserver(()=>{
        if(document.body.dataset.state!=='ready') seen.busy=true
        if(seen.busy && document.body.dataset.state==='ready' && document.querySelector('#screen').videoWidth>0 &&
          document.querySelector('#connect').hidden) {
          requestAnimationFrame(()=>{seen.ms=Math.round(performance.now()-begin)})
          observer.disconnect()
        }
      })
      observer.observe(document.body,{attributes:true,subtree:true,childList:true})
      el.click()
      return begin
    })
    await page.waitForFunction(()=>window.inPage?.ms>0)
    const current=await visible(['manual'])
    assert.equal(current.joins,last.joins+1)
    assert.equal(current.pairs,1)
    const t=await page.evaluate(start=>({
      inPage:window.inPage.ms,
      lookups:performance.getEntriesByType('resource').filter(r=>r.startTime>=start &&
        new URL(r.name).pathname.endsWith('/host-directory.json')).length
    }),start)
    assert.equal(t.lookups,1)
    const direct=current.audit.some(v=>v[1]==='direct-rejoin' && v[0] > (last.audit.at(-1)?.[0] || 0))
    if (process.env.PRO_REQUIRE_DIRECT==='1') assert(direct,'same-page channel did not deliver the offer')
    console.log('TIMING',JSON.stringify({...t,direct,hostMs:current.audit.filter(v=>v[1]==='first-frame').at(-1)?.[3],
       warm:current.metrics.some(m=>m.preparedWorker)}))
  }
  assert.deepEqual(errors,[])
})
samples.sort((a,b)=>a-b)
console.log('READY',JSON.stringify({count:samples.length,public:deployed,broker:remote,
  median:samples[Math.floor(samples.length/2)],best:samples[0],max:samples.at(-1)}))
