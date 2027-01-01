/** Production build, browser, RTP and worker. Power/capture/input are isolated
 * from the computer by --generated in the disposable lab. */
import assert from 'node:assert/strict'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { delay, lab } from './browser.mjs'

const cycles = Math.max(1, Math.min(14, +process.env.PRO_CYCLES || 1))
import { freemem } from 'node:os'

const hold = Math.min(14400,Math.max(0,+process.env.PRO_HOLD || 0))
const duration = cycles*(155+hold)+90
await lab(['--static','--generated','--width','720','--height','404','--seconds',String(duration)], async ({page,status,base})=>{
  const timing=[], errors=[], samples=[], wakes=[]
  const deployed = process.env.PRO_PUBLIC_UI === '1'
  const entry = deployed ? 'https://tycofficial.github.io/diannow/' : base+'/'
  let isolatedLookups = 0
  if (deployed) {
    // Only the test browser uses a disposable host. Leave every application
    // resource, its HTTPS origin and the public signaling service untouched.
    assert(process.env.PRO_REFLECT==='1' || process.env.PRO_DIRECT==='1')
    const descriptor = 'wifi/host-directory.json'
    const temporary = await (await fetch(base+'/'+descriptor)).json()
    const normal = JSON.parse(await readFile('docs/'+descriptor,'utf8'))
    assert(temporary.host && temporary.host!==normal.host)
    await page.route('**/host-directory.json*',async route=>{
      if (route.request().url()!==entry+descriptor) return route.abort()
      isolatedLookups++
      await route.fulfill({json:temporary,headers:{'cache-control':'no-store'}})
    })
  }
  const startWatch=async () => {
    const before=await status()
    const initial = {at:Date.now(),joins:before.joins,entries:[]}
    wakes.push(initial)
    return setInterval(async()=>{
      const h=await status().catch(()=>null)
      const b=await page.evaluate(()=>{
        const v=document.querySelector('#screen')
        return [document.body.dataset.state, document.querySelector('h1')?.textContent,
          v.readyState,v.paused,v.videoWidth,v.getVideoPlaybackQuality().totalVideoFrames]
      }).catch(()=>null)
      if (h && b) initial.entries.push([Date.now()-initial.at,h.joins,h.mode,h.stats[0],h.metrics[0]?.deliveryFps,...b,h.metrics[0]?.startupMs])
    },450)
  }
  await mkdir('reports/sessions',{recursive:true})
  const start = Date.now()
  page.on('pageerror',e=>errors.push(e.name))
  page.setDefaultTimeout(22000)
  const mark = label=>{
    timing.push([label,Date.now()-start])
    console.log(label,timing.at(-1)[1])
  }
  const until = async (pred,n=11000)=>{
    const deadline = Date.now()+n
    while (Date.now()<deadline) {
      const s = await status()
      if (pred(s)) return s
      await delay(200)
    }
    throw Error('Media state timed out after '+(timing.at(-1)?.[0]||'launch'))
  }
  const stopped = state=>state.clients===1 && state.metrics.every(m=>!m.videoActive) &&
    state.audio.every(m=>!m.audio && !m.microphone)
  const active = state=>state.clients===1 && state.metrics[0].videoActive && state.metrics[0].deliveryFps>0 &&
    state.audio[0].audio?.role==='desktop' && state.audio[0].microphone?.role==='mic'
  const title = value=>page.waitForFunction(v=>document.querySelector('h1').textContent.includes(v)
      && !document.querySelector('#connect').hidden,value)
  async function visible() {
    await page.waitForSelector('body[data-state=ready] #connect[hidden]', {state:'attached',timeout:28500})
    await until(active)
    const before = await page.evaluate(()=>document.querySelector('#screen').getVideoPlaybackQuality().totalVideoFrames)
    await page.waitForFunction(from=>{
      const v=document.querySelector('#screen')
      return !!v.videoWidth && v.readyState>=2 && !v.paused && v.getVideoPlaybackQuality().totalVideoFrames>from+2
    },before)
  }
  const visibility = hidden=>page.evaluate(value=>{
    Object.defineProperty(document,'hidden',{get:()=>value,configurable:true})
    document.dispatchEvent(new Event('visibilitychange'))
  },hidden)
  try {
    const doc = await page.goto(entry,{waitUntil:'domcontentloaded'})
    await page.locator('input[name=password]').waitFor()
    if (deployed) {
      assert.equal(page.url(),entry)
      assert.equal(await page.title(),'Diannow Pro')
      assert.equal(isolatedLookups,1)
      assert((await doc.body()).equals(await readFile('docs/index.html')),'published entry differs')
      const build = JSON.parse(await readFile('docs/version.json','utf8'))
      const script = await page.locator('script[type=module]').first().getAttribute('data-entry')
      assert.equal(new URL(script,entry).href,entry+'assets/pro-'+build.asset+'/main.js')
      assert.equal((await status()).clients,0,'no connection before password')
    }
    const q = await status()
    assert.equal(q.authorized,0)
    assert.equal(q.clients,0)
    assert(q.metrics.every(m=>!m.videoActive),'no video before confirmation')
    await page.fill('input[name=password]',q.password)
    await page.click('button[type=submit]')
    await page.locator('input[name=code]').waitFor()
    await page.locator('.captcha img').evaluate(img=>img.decode())
    assert.equal(await page.locator('#modal[open] input[name=password]').count(),0)
    await page.fill('input[name=code]','AAAA')
    await page.evaluate(()=>window.dispatchEvent(new Event('online')))
    const initialImage = await page.locator('.captcha img').getAttribute('src')
    await page.click('.captcha')
    await page.waitForFunction(src=>document.querySelector('.captcha img')?.src!==src &&
       document.querySelector('input[name=code]')?.value==='',initialImage)
    const challenge = await status()
    assert.equal(challenge.clients,1)
    assert.equal(challenge.pairs,0)
    assert.equal(await page.locator('#modal[open] input[name=password]').count(),0)
    await page.fill('input[name=code]',challenge.code)
    mark('fresh-code')
    await page.click('button[type=submit]')
    await visible()
    mark('ready')
    if (process.env.PRO_SIGNAL_FAILURE) {
      const current = await status()
      assert(current.registered && current.registrations>0)
      const frames = () => page.evaluate(()=>document.querySelector('#screen').getVideoPlaybackQuality().totalVideoFrames)
      const count = await frames()
      await status('signalFault')
      const restored = await until(s=>s.registered && s.registrations>current.registrations && active(s),24000)
      assert.equal(restored.joins,current.joins)
      assert.equal(restored.stats[0][0],current.stats[0][0])
      const more = await frames()-count
      assert(more>5,'No new video while restoring registration')
      console.log('same authenticated stream',more,'new frames while signal restarts')
      mark('signal-recovered')
    }
    for(let i=1;i<=cycles;i++){
      await page.click('#left [data-tool=power]')
      await page.locator('#panel .link-row').filter({hasText:'深度伪关机'}).click()
      await title('深度伪关机')
      await until(s=>stopped(s) && s.mode==='deep')
      mark('parked')
      if (hold) {
        const began = Date.now(), joins = (await status()).joins
        let low = 0
        while(Date.now()-began < hold*1000) {
          await delay(Math.min(20000,hold*1000-(Date.now()-began)))
          const s = await status()
          const free = Math.floor(freemem()/1048576)
          low = free < 270 ? low+1 : 0
          samples.push({t:Date.now()-start,cycle:i,joins:s.joins,free,cpu:s.cpu,...s.usage})
          await writeFile('reports/sessions/holding-'+start+'.json',JSON.stringify({hold,cycles,timing,samples}))
          assert(stopped(s) && s.joins===joins && s.mode==='deep', 'Unrequested worker or connection change')
          let live = false
          if (process.env.PRO_LIVE_STATUS) {
            try {live = +JSON.parse((await readFile(process.env.PRO_LIVE_STATUS,'utf8')).replace(/^\uFEFF/,'')).desktopSessions>0} catch {}
          }
          if (low>=3 || live) {
            mark(live?'released-for-user':'released-for-memory')
            return
          }
        }
        mark('verified-idle')
      }
      const watch = await startWatch()
      try {
        await page.getByRole('button',{name:'唤醒远控'}).click()
        await visible()
        mark('awake')
      } finally { clearInterval(watch) }
      const awaken = await status()
      const diagnosis = wakes.at(-1)
      diagnosis.elapsed = Date.now()-diagnosis.at
      diagnosis.after = awaken.joins
      diagnosis.audit = awaken.audit.filter(row=>row[0]>=diagnosis.at-50)
      assert.equal(diagnosis.after,diagnosis.joins,'waking must keep the same session')

      await status('guard=locked')
      await title('Windows 已锁定')
      await until(stopped)
      assert(await page.locator('#left [data-tool=windows]').isDisabled())
      mark('locked')
      await status('guard=view')
      await title('当前仅可查看')
      await until(stopped)
      assert(await page.locator('#right [data-tool=keys]').isDisabled())
      mark('no-independent-display')
      await status('guard=control')
      await visible()
      mark('unlocked')

      await status('guard=locked')
      await title('Windows 已锁定')
      await status('guard=control')
      await delay(180)
      await status('guard=locked')
      await title('Windows 已锁定')
      await until(stopped)
      await status('guard=control')
      await visible()
      mark('interrupted-resume')
      await visibility(true)
      await until(stopped,17000)
      mark('hidden')
      await visibility(false)
      await visible()
      mark('foreground')

      const retained = (await status()).joins
      await status('withdraw')
      await title('当前画面已暂停')
      await until(stopped)
      await page.getByRole('button',{name:'返回桌面',exact:true}).click()
      await visible()
      assert.equal((await status()).joins,retained,'lost source must not reconnect')
      mark('source-reselected')
      await status('guard=locked')
      await title('Windows 已锁定')
      await until(stopped)
      await status('nextFails')
      await status('guard=control')
      await title('正在重新获取画面')
      await visible()
      assert.equal((await status()).joins,retained,'first-frame error must reuse the control lane')
      mark('source-retry')

      const old = (await status()).metrics[0].workerRestarts
      await status('crash')
      await until(s=>active(s)&&s.metrics[0].workerRestarts>old,19000)
      await visible()
      mark('worker-recovery')
      const previous=(await status()).joins
      await status('endVideo')
      await until(s=>s.clients===0 || !s.metrics[0].videoActive,5000)
      await until(s=>s.joins>previous && active(s),30500)
      await visible()
      assert.equal((await status()).pairs,1,'ending one sender must not lose trust')
      mark('transport-recreated')
      await status('drop')
      await until(s=>s.clients===0 || !s.metrics[0].videoActive,5000)
      await visible()
      assert.equal((await status()).pairs,1,'existing trust should reconnect')
      mark('reconnected')
      await page.reload({waitUntil:'domcontentloaded'})
      await visible()
      assert.equal((await status()).pairs,1)
      mark('reloaded')
    }
    if (deployed) {
      assert(isolatedLookups>1 && page.url()===entry)
      assert.equal((await status()).authorized,1,'testing host missing authenticated session')
      console.log('verified production UI with disposable host',isolatedLookups)
    }
    assert.equal(errors.length,0)
    mark('passed')
  } finally {
    const current = await status().catch(()=>null)
    const screen = await page.evaluate(()=>[document.body.dataset.state,document.querySelector('h1')?.textContent,
       document.querySelector('#phase')?.textContent,document.querySelector('#toast')?.textContent]).catch(()=>null)
    const report = {deployed,isolatedLookups,hold,cycles,timing,errors,samples,screen,wakes,
      audit:current?.audit,access:current?.access,mode:current?.mode,
      workers:current?.metrics.map(m=>m.videoActive),clients:current?.clients,pairs:current?.pairs}
    await mkdir('reports/sessions',{recursive:true})
    await writeFile('reports/sessions/lifecycle-'+start+'.json', JSON.stringify(report))
    if (timing.at(-1)?.[0]!=='passed') console.log('stopped',screen,report.access,report.mode,report.workers)
  }
})
