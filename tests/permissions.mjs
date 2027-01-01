/** Browser permission timing in the isolated host. The driver supplies fake media. */
import assert from 'node:assert/strict'
import { delay,lab } from './browser.mjs'

await lab(['--static','--generated','--width','602','--height','340','--seconds','125'],
  async ({page,status,base})=>{
    await page.addInitScript(()=>{
      const original=navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices)
      const media=window.mediaCheck={requests:0,permits:[],tracks:[],defer:true}
      navigator.mediaDevices.getUserMedia=async spec=>{
        if (!spec.audio || spec.video) throw new Error('only test audio')
        media.requests++
        if(media.defer) await new Promise(r=>media.permits.push(r))
        const input=await original(spec)
        media.tracks.push(input.getAudioTracks()[0])
        return input
      }
      const Peer=window.RTCPeerConnection
      window.RTCPeerConnection=class extends Peer {
        constructor(options) {
          super(options)
          this.addEventListener('track',e=>{
            if(e.track.kind==='video') media.picture=e.track
          })
        }
      }
    })
    const faults=[]
    page.on('pageerror',e=>faults.push(e.name))
    const verify = async pred=>{
      const until=Date.now()+23500
      do{
        const h=await status()
        if(pred(h))return h
        await delay(150)
      }while(Date.now()<until)
      throw new Error('Test state did not arrive')
    }
    const waitReady=()=>page.locator('body[data-state=ready] #connect[hidden]').waitFor({state:'attached'})
    page.setDefaultTimeout(26000)
    await page.goto(base+'/')
    const box=page.locator('#modal[open] input[name=password]')
    await box.waitFor()
    const initial=await status()
    assert.equal(initial.authorized,0)
    assert.equal(initial.clients,0)
    assert.equal(await page.evaluate(()=>mediaCheck.requests),0)
    await box.fill(initial.password)
    await page.click('button[type=submit]')
    await page.locator('#modal[open] input[name=code]').waitFor()
    await page.waitForFunction(()=>mediaCheck.picture?.readyState==='live')
    const prior=await status()
    assert.equal(prior.authorized,0)
    await page.evaluate(()=>mediaCheck.picture.dispatchEvent(new Event('ended')))
    await box.waitFor()
    assert.equal((await status()).joins,prior.joins)
    await box.fill(initial.password)
    await page.click('button[type=submit]')
    await verify(s=>s.joins>prior.joins && s.clients===1)
    await page.locator('#modal[open] input[name=code]').waitFor()
    const q=await status()
    assert.equal(q.pairs,0)
    assert(q.metrics.every(m=>!m.videoActive))
    console.log('early track failure recovered, no pre-login video')
    await page.fill('input[name=code]',q.code)
    await page.click('button[type=submit]')
    await waitReady()
    await page.waitForFunction(()=>mediaCheck.permits.length===1)
    const visible=on=>page.evaluate(hidden=>{
      Object.defineProperty(document,'hidden',{value:hidden,configurable:true})
      document.dispatchEvent(new Event('visibilitychange'))
    },!on)
    await visible(false)
    await verify(s=>s.clients===1 && !s.metrics[0].videoActive && !s.audio[0].audio)
    await visible(true)
    await verify(s=>s.metrics[0]?.videoActive && s.audio[0]?.audio)
    await waitReady()
    await page.evaluate(()=>{mediaCheck.defer=false;mediaCheck.permits.shift()()})
    await page.waitForFunction(()=>mediaCheck.tracks.length===2 && mediaCheck.tracks[1].readyState==='live')
    await verify(s=>s.audio[0]?.microphone)
    const mic=page.locator('#right [data-tool=mic]')
    await page.locator('#right [data-tool=mic].on').waitFor()
    const trace=()=>page.evaluate(()=>mediaCheck.tracks.map(t=>t.readyState))
    assert.deepEqual(await trace(),['ended','live'])
    console.log('late grant, old track retired, current microphone running')
    await mic.click()
    await verify(s=>s.audio[0] && !s.audio[0].microphone)
    await page.evaluate(()=>{mediaCheck.defer=true})
    await mic.click()
    await page.waitForFunction(()=>mediaCheck.permits.length===1)
    await mic.click()
    await page.evaluate(()=>{mediaCheck.defer=false;mediaCheck.permits.shift()()})
    await page.waitForFunction(()=>mediaCheck.tracks.length===3 && mediaCheck.tracks[2].readyState==='ended')
    await delay(1150)
    assert.deepEqual(await trace(),['ended','ended','ended'])
    const last=await status()
    assert(!last.audio[0].microphone)
    assert.equal(last.pairs,1)
    assert.equal(last.joins,q.joins)
    assert.deepEqual(faults,[])
    console.log('microphone stayed disabled after manual cancellation')
  })