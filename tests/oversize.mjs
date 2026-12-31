/** Enlarge one disposable Windows app, test its own controls past the panel,
 * and confirm minimization only affects the fixture. No desktop I/O. */
import { strict as assert } from 'node:assert'
import { lab,delay } from './browser.mjs'
process.env.PRO_LARGE='1'
process.env.PRO_CHECK_EDGE='1'
if (process.env.PRO_REFLECT || process.env.PRO_DIRECT) throw Error('local fixture only')
await lab(['--seconds','80'],async({page,base,status})=>{
  await page.goto(base+'/empty')
  const original=(await status()).geometry
  await page.evaluate(async ()=>{
    const { Link }=await import('/session.js')
    window.alerts=[]
    const l = window.peerView = new Link(document.querySelector('video'),document.querySelector('audio'),
      (name,value)=>{if(['error','notice'].includes(name)) alerts.push(name)},
      async()=>{const {code,password}=await window.lab();return {code,password}},
      {profile:()=>({tier:'1440',hz:60,explicit:false}),mic:false,sound:false,movie:false})
    await l.connect()
    const items=await l.call('windows')
    await l.view({mode:'window',ref:items[0].ref,viewport:{width:1280,height:720,zoom:1,pixels:'1440'}})
  })
  let requests=0
  const comparisons=[]
  async function verify(points,shape) {
    const at = await status()
    const [,,w,h]=at.geometry
    assert.deepEqual([w,h],shape)
    await page.waitForFunction(([w,h])=>{
      const v=document.querySelector('video')
      return v.videoWidth===w && v.videoHeight===h
    },shape,{timeout:5600})
    console.log('source and decoded video',w,h)
    for (const [u,v,mouse] of points){
      await page.evaluate(([u,v,mouse])=>{
        for (const action of mouse?['press','release']:['tap'])
          peerView.input('pointer',{do:action,u,v,button:'left'})
      },[u,v,mouse])
      const expected=[Math.round(u*(w-1)),Math.round(v*(h-1))]
      let snapshot
      for(let i=0;i<25;i++){
        await delay(60)
        snapshot=await status()
        if (snapshot.actions.filter(s=>s==='released').length>requests) break
      }
      const placement=snapshot.geometry
      assert.deepEqual(placement.slice(2,4),[w,h],'click resized the window')
      const replies=snapshot.actions.filter(s=>s.startsWith('chart '))
      const actual=replies[requests++]?.split(' ').slice(1).map((value,i)=>Number(value)-placement[i])
      console.log(mouse?'mouse':'touch','expected',expected,'actual',actual)
      if (!actual) console.log('guard', snapshot.audit.filter(row=>row[1]==='chart-edge'),
        await page.evaluate(()=>alerts.slice(-3)))
      comparisons.push(actual && actual.every((q,n)=>Math.abs(q-expected[n])<2))
    }
    assert(comparisons.every(Boolean),'input did not reach calibrated position')
  }
  await verify([[.95,.925],[.83,.35,true],[.42,.941]],[2560,1440])
  await page.evaluate(()=>peerView.call('fit',{viewport:{width:720,height:1280,zoom:1,pixels:'1440'}}))
  await verify([[.41,.5,true],[.7,.97],[.45,.47],[.28,.08,true]],[1440,2560])
  assert.equal((await status()).actions.filter(s=>s==='released').length,requests)
  await page.evaluate(()=>peerView.call('windowAction',{action:'minimize'}))
  await delay(280)
  const minimized=await status()
  assert(minimized.minimized,'minimize did not reach test app')
  assert.equal(minimized.joins,1)
  console.log('minimized test app',minimized.minimized,'original size',original.slice(2,4),'pair count',minimized.pairs)
  await page.evaluate(()=>peerView.close())
})