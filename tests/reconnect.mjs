/** Lost answers after an authenticated media drop, with no user intervention.
 * Local signaling only. Neither of the real network interfaces is modified. */
import assert from 'node:assert/strict'
import {lab,delay} from './browser.mjs'

if (process.env.PRO_DIRECT || process.env.PRO_REFLECT) throw Error('Run on the local fixture only')
await lab(['--static','--generated','--width','804','--height','476','--seconds','154'],async ({page,base,status})=>{
  const errors=[]
  const started=Date.now()
  const mark=(label,extra)=>console.log(label,Date.now()-started,extra||'')
  page.on('pageerror',e=>errors.push(e.name))
  page.setDefaultTimeout(24000)
  const ready = async ()=>{
    await page.waitForSelector('body[data-state=ready] #connect[hidden]',{state:'attached',timeout:72000})
    const before=await page.evaluate(()=>document.querySelector('#screen').getVideoPlaybackQuality().totalVideoFrames)
    await page.waitForFunction(last=>{
      const v=document.querySelector('#screen')
      return v.readyState>=2 && !v.paused && v.getVideoPlaybackQuality().totalVideoFrames>last+5
    },before)
  }
  await page.goto(base+'/')
  await page.waitForSelector('input[name=password]')
  const init=await status()
  assert.equal(init.clients,0)
  await page.fill('input[name=password]',init.password)
  await page.click('button[type=submit]')
  await page.waitForSelector('input[name=code]')
  const auth=await status()
  await page.fill('input[name=code]',auth.code)
  await page.click('button[type=submit]')
  await ready()
  mark('connected')
  await page.evaluate(()=>{
    const bar=document.querySelector('#bar'), title=document.querySelector('h1'), v=document.querySelector('#screen')
    window.points=[]
    window.early=[]
    new MutationObserver(()=>{
      const n=+bar.getAttribute('aria-valuenow')
      if (points.at(-1)!==n) points.push(n)
      if (n===100 && (v.readyState<2 || v.paused || !v.videoWidth)) early.push(n)
    }).observe(bar,{attributes:true,attributeFilter:['aria-valuenow']})
    window.changed=[]
    new MutationObserver(()=>changed.push(title.textContent)).observe(title,{childList:true})
  })
  const before=(await status()).joins
  const misses = process.env.PRO_TWO_ATTEMPTS==='1' ? 6 : 4
  await status('loseReplies='+misses+'&drop')
  await page.waitForSelector('body:not([data-state=ready])')
  mark('interrupted')
  await ready()
  const result=await page.evaluate(()=>({points,early,changed}))
  const attempts=[]
  let prev=-1
  for (const n of result.points) {
    assert(n>=0 && n<=100 && (n===0 || n>=prev),'phase went backwards')
    if(n===0 || !attempts.length) attempts.push([])
    attempts.at(-1).push(n)
    prev=n
  }
  const after=await status()
  const receipt=after.audit.filter(row=>row[1]==='join' && row[2]==='visible').at(-1)
  assert.equal(receipt?.[5],'automatic','an unexpected loss must not be counted as a new visit')
  assert(receipt[6]>0)
  const lost=after.audit.filter(row=>row[1]==='test-lost-reply')
  mark('restored',{lost:lost.length,attempts:attempts.map(a=>[a[0],a.at(-1),a.length]),joins:after.joins})
  assert(lost.length===misses && after.losses===0)
  assert.equal(attempts.at(-1).at(-1),100)
  if (misses===4) assert.equal(attempts.length,1)
  else assert(attempts.length>=2 && attempts[0].at(-1)===43)
  assert(attempts.at(-1).length>13 && result.early.length===0)
  if(misses===6)assert(result.changed.some(t=>t.includes('重新连接')))
  assert(after.joins===before+1 && after.pairs===1 && after.authorized===1)
  // A discarded answer can leave a pending (never-authorized) instance.
  // It must expire without evicting the successful one.
  await delay(9200)
  const final=await status()
  assert(final.clients===1 && final.joins===after.joins && final.metrics[0].deliveryFps>0)
  assert.deepEqual(errors,[])
  await ready()
  mark('still delivering on original grant')
  // Trigger pagehide before terminating Chromium so the session and the
  // WebSocket can close normally. Verify that no spare session survives.
  await page.goto('about:blank')
  const until = Date.now()+9000
  while ((await status()).clients && Date.now()<until) await delay(125)
  assert.equal((await status()).clients,0)
  mark('viewer released')
})
