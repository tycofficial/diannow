import { strict as assert } from 'node:assert'
import { mkdir } from 'node:fs/promises'
import { delay, lab } from './browser.mjs'

await mkdir('reports/ui',{recursive:true})
await lab(['--seconds','235','--static'], async ({ page, status, base }) => {
  const issues = []
  page.on('pageerror', e => issues.push(e.message))
  page.setDefaultTimeout(18000)
  const click = selector => page.locator(selector).first().click({timeout:8500})
  const by = (rail,id) => '#' + rail + ' [data-tool="' + id + '"]'
  const shot = name => page.screenshot({ path:'reports/ui/' + name + '.png',timeout:16000 })
  const text = async () => page.evaluate(() => ({
    status: document.body.dataset.state, title: document.querySelector('h1').textContent,
    phase: document.querySelector('#phase').textContent, toast: document.querySelector('#toast').textContent,
    drawer: document.querySelector('#panelTitle').textContent, size: document.querySelector('#dimension').textContent,
    ready: document.querySelector('#screen').readyState,
    w: document.querySelector('#screen').videoWidth, h: document.querySelector('#screen').videoHeight
  }))
  const connected = async () => {
    await page.waitForSelector('body[data-state=ready] #connect[hidden]', {state:'attached',timeout:29500})
    await page.waitForFunction(() => document.querySelector('#screen').videoWidth > 0)
  }
  const picture = () => page.evaluate(() => {
    const box = document.querySelector('#stage').getBoundingClientRect()
    const v = document.querySelector('#screen')
    return {frame:[v.videoWidth,v.videoHeight],box:[box.width,box.height],coverage:
      Math.min(v.videoWidth*box.height/v.videoHeight/box.width,box.width*v.videoHeight/box.height/v.videoWidth)}
  })
  const geometry = async () => (await status()).geometry
  const sample = async (label, condition) => {
    const end = Date.now()+13000
    let latest
    do {
      await delay(350)
      latest = {...await picture(),window:await geometry()}
      if (latest.coverage>.978 && condition(latest)) {
        console.log(label,JSON.stringify(latest))
        return latest
      }
    } while (Date.now()<end)
    throw Error(label+' not fitted '+JSON.stringify(latest))
  }
  const option = async name => {
    const b = page.getByRole('button',{name,exact:true})
    await b.click()
    await page.waitForFunction(name => [...document.querySelectorAll('#panel button')].some(b =>
      b.getAttribute('aria-label') === name && b.getAttribute('aria-pressed') === 'true'),name)
  }
  try {
    if (process.env.PRO_DB_DELAY === '1') await page.addInitScript(()=>{
      const original = IDBFactory.prototype.open
      IDBFactory.prototype.open = function(...args) {
        const request = original.apply(this,args)
        const wrapper = {get result(){return request.result},get error(){return request.error}}
        request.onsuccess = e => setTimeout(()=>wrapper.onsuccess?.(e),2650)
        request.onupgradeneeded = e => wrapper.onupgradeneeded?.(e)
        request.onerror = e => wrapper.onerror?.(e)
        return wrapper
      }
    })
    await page.goto(base + '/')
    await page.locator('input[name=password]').waitFor()
    const init = await status()
    assert.equal(init.clients, 0)
    await page.fill('input[name=password]', init.password)
    await click('button[type=submit]')
    await page.locator('input[name=code]').waitFor()
    const q = await status()
    await page.fill('input[name=code]', q.code)
    await click('button[type=submit]')
    await delay(700)
    await shot('connecting')
    await connected()
    const persisted = await page.evaluate(()=>new Promise(resolve=>{
      const req = indexedDB.open('diannow-trusted-browser',1)
      req.onsuccess = () => {
        const db = req.result
        const tx = db.transaction('credentials')
        const count = tx.objectStore('credentials').count('access')
        tx.oncomplete = () => { db.close(); resolve(count.result===1) }
        tx.onerror = () => resolve(false)
      }
      req.onerror = () => resolve(false)
    }))
    assert(persisted,'grant must be durable before first frame')
    const original = await geometry()
    console.log('desktop', await text(),original)
    await shot('desktop')
    await click(by('left','windows'))
    await page.locator('#panel .link-row').first().waitFor()
    await shot('window-list')
    await click('#panel .link-row')
    await page.waitForFunction(() => document.querySelector('#left [data-tool=windows]').classList.contains('on') && document.querySelector('#connect').hidden)
    await delay(500)
    console.log('fit-desktop',await picture())
    await shot('fit')
    for (const [w,h,label] of [[375,600,'phone'],[390,844,'tall'],[820,1050,'pad'],[1140,702,'landscape']]) {
      await page.setViewportSize({width:w,height:h})
      await delay(2200)
      await click(by('left','windows'))
      await page.locator('#panel .link-row').first().waitFor()
      const item = await page.locator('#panel .link-row').first().boundingBox()
      assert(item.y>=0 && item.y+item.height<h, 'window list occluded on '+label)
      const expand = await page.locator('#panel button[aria-label^="全屏打开"]').first().boundingBox()
      assert(expand.x>item.x && expand.x+expand.width<w && expand.y+expand.height<h,'fullscreen control must be inside '+label)
      await shot(label+'-list')
      await click('#panelTools button:last-child')
      await delay(160)
      await sample(label,p=>Math.abs(p.window[2]/p.window[3]-p.box[0]/p.box[1])<.025)
      await shot(label)
    }
    await click(by('right','focus'))
    await click(by('float','keys'))
    const priorCapture=(await status()).stats[0][0]
    const keyboardStart=Date.now()
    const keySelector = '#keyboard [data-code=F8]'
    const firstKey = page.locator(keySelector)
    const early = 6
    for (let i=0;i<early;i++) {
      const pos = await firstKey.boundingBox()
      assert(pos, 'function keys visible immediately')
      await page.mouse.click(pos.x+pos.width/2,pos.y+pos.height/2)
      await delay(104)
    }
    await sample('keyboard',p=>p.box[1]<410 && Math.abs(p.box[0]/p.box[1]-p.window[2]/p.window[3])<.035)
    console.log('keyboard-change-ms',Date.now()-keyboardStart)
    assert(Date.now()-keyboardStart<4700,'keyboard took too long to fit')
    const opening = await status()
    const received = opening.actions.filter(t=>t==='F8 received').length
    const changing = opening.audit.filter(([,label,resize])=>label==='F8' && resize).length
    console.log('keys while opening',received,'of',early,'during resize',changing,
      'capture reopens',opening.stats[0][0]-priorCapture)
    if (received !== early) console.log('received on channel', opening.audit.filter(row=>row[1]==='sent-F8'))
    assert.equal(received,early,'dropped initial keystrokes')
    const keyBox = await page.locator('#keyboard').boundingBox()
    const stage = await page.locator('#stage').boundingBox()
    assert(keyBox.y >= stage.y + stage.height - 1)
    await shot('keyboard')
    const f8 = page.locator('#keyboard [data-code=F8]')
    const pos = await f8.boundingBox()
    await page.evaluate(()=>{
      window.presses=[]
      document.querySelector('#keyboard [data-code=F8]').addEventListener('pointerdown',()=>{
        window.presses.push(Date.now())
      },true)
    })
    const count = 12
    for(let i=0;i<count;i++){
      await page.mouse.click(pos.x+pos.width*.5,pos.y+pos.height*.5)
      await delay(i===0 ? 250 : 93)
    }
    let measured
    for(let limit=0;limit<40;limit++){
      measured = await status()
      if(measured.actions.filter(t=>t==='F8 received').length>=count+early) break
      await delay(45)
    }
    const press = await page.evaluate(()=>window.presses)
    const host = measured.audit.filter(([,label])=>label==='F8').map(([t])=>t).slice(early)
    const app = measured.actions.filter(t=>t.startsWith('key-time ')).map(t=>+t.split(' ')[1]).slice(early)
    function distribution(received) {
      assert.equal(received.length,count,'all F8 presses must arrive once')
      const times=received.map((t,i)=>t-press[i]).sort((a,b)=>a-b)
      return {min:times[0],median:times[Math.floor(count*.5)],max:times.at(-1)}
    }
    assert.equal(press.length,count)
    console.log('F8 (ms) to host and to focused Win32 app',distribution(host),distribution(app))
    const f = page.locator(by("float","focus"))
    const exit = await f.boundingBox()
    await page.mouse.move(exit.x+15,exit.y+15)
    await page.mouse.down()
    await page.mouse.move(exit.x+192,exit.y+108,{steps:6})
    await page.mouse.up()
    const adjusted = await f.boundingBox()
    assert(adjusted?.x > exit.x + 85,'floating close drag')
    const movie = page.locator(by('float','movie'))
    const mpos = await movie.boundingBox()
    await page.mouse.move(mpos.x+16,mpos.y+16)
    await page.mouse.down()
    await page.mouse.move(adjusted.x+16,adjusted.y+16,{steps:5})
    await page.mouse.up()
    const accessible = async () => {
      const unobstructed = await page.evaluate(()=>{
        const keys = [...document.querySelectorAll('#float button')]
        return keys.length===3 && keys.every(k=>{
          const b=k.getBoundingClientRect()
          return [[.5,.5],[.19,.19],[.81,.81]].every(([u,v])=>
            k.contains(document.elementFromPoint(b.x+u*b.width,b.y+v*b.height)))
        })
      })
      assert(unobstructed,'a floating control was obscured')
    }
    await accessible()
    await status('slowfit')
    await click(by('float','keys'))
    for (let i=0;i<35;i++) {
      if((await status()).audit.some(row=>row[1]==='fit-slow')) break
      await delay(45)
    }
    assert((await status()).audit.some(row=>row[1]==='fit-slow'))
    await click(by('float','keys'))
    await delay(2200)
    await sample('keyboard-roundtrip',p=>p.box[1]<410 && Math.abs(p.box[0]/p.box[1]-p.window[2]/p.window[3])<.08)
    await page.setViewportSize({width:393,height:607})
    await delay(650)
    await accessible()
    await page.setViewportSize({width:1140,height:702})
    await delay(650)
    await accessible()
    await click(by('float','keys'))
    await f.click()
    await click(by('left','quality'))
    await option('1K')
    const standard = await sample('1K',p=>p.frame[0]<=1024 && p.frame[1]<=576 && p.frame[1]>=440)
    const logical = standard.box[0]*standard.window[4]/1.2
    assert(Math.abs(standard.window[2]-logical)<12,'Windows scaling')
    await shot('quality')
    for (const [name,px] of [['480p',480],['1080p',1080],['2K',1440]]) {
      await option(name)
      const now = await sample(name,p=>px===480 ? p.frame[1]<=480 : p.frame[1]>standard.frame[1])
      assert.deepEqual(now.window,standard.window,'changed logical size on '+name)
    }
    await option('按画质展开')
    if (process.env.PRO_LARGE === '1') {
      const enlarged = await sample('window-2K',p=>p.window[3]>1385 && p.frame[1]>=1300)
      assert(enlarged.frame[0]>2000)
    } else {
      const constrained = await sample('window-limited',p=>p.frame[1]>=1000 && p.window[3]>=1050)
      assert(constrained.frame[1]<=constrained.window[3]+4,'must not invent extra detail')
      assert(constrained.window[3]>standard.window[3])
    }
    await shot('native')
    await option('1080p')
    await sample('window-1080p',p=>Math.abs(p.window[3]-1080)<8 && p.frame[1]>1000 && p.frame[1]<=1080)
    await option('字号优先')
    await sample('text-size',p=>Math.abs(p.window[2]-standard.window[2])<=4 && p.frame[1]<900 && p.frame[1]>590)
    await option('1K')
    await click('#panelTools button:last-child')
    await click(by('left','files'))
    await page.locator('#chooser').setInputFiles([
      {name:'alpha.txt',mimeType:'text/plain',buffer:Buffer.from('alpha')},
      {name:'beta.dat',mimeType:'application/octet-stream',buffer:Buffer.alloc(340000,17)}])
    await page.locator('#panel .link-row').first().waitFor()
    await shot('files')
    const downloads = page.waitForEvent('download')
    await page.locator('#panel button.link-row').filter({ hasText:'beta.dat' }).click()
    const download = await downloads
    const chunks = []
    for await (const chunk of await download.createReadStream()) chunks.push(chunk)
    assert.deepEqual(Buffer.concat(chunks), Buffer.alloc(340000,17))
    console.log('batch and download OK')
    await click('#panelTools button:last-child')
    // Switch during a held drag, before the pointer-up can arrive.
    const box = await page.locator('#stage').boundingBox()
    await page.mouse.move(box.x+box.width*.6,box.y+box.height*.6)
    await page.mouse.down()
    await page.evaluate(()=>document.querySelector('#left [data-tool=desktop]').click())
    await page.mouse.up()
    await delay(2500)
    const gesture = (await status()).audit.filter(row=>row[1]==='testmouse').map(row=>row[2])
    assert.deepEqual(gesture.slice(-2),['press','release'],'drag left held across switch')
    console.log('return',await text(),await geometry())
    assert.deepEqual(await geometry(),original,'return should restore original Windows geometry')
    const before = await status()
    await status('crash')
    await delay(7800)
    const recovered = await status()
    console.log('recovery',before.clients,recovered.clients,recovered.metrics)
    assert.equal(recovered.clients,1)
    assert(recovered.metrics.some(x=>x.videoActive && x.deliveryFps>0 && x.workerRestarts>=1))
    await page.reload()
    await connected()
    const after = await status()
    assert.equal(after.pairs,1)
    assert.equal(issues.length,0)
    console.log('reused trusted key',await text())
  } catch (e) {
    console.log('at failure',await text().catch(()=>null),'needsLogin',await page.locator('#modal[open] input[name=password]').count(),
        'pairs',(await status()).pairs)
    if (!await page.locator('#modal[open]').count()) await shot('failure').catch(()=>{})
    throw e
  }
})
