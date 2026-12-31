import { strict as assert } from 'node:assert'
import { lab, delay } from './browser.mjs'

await lab(['--seconds', '95'], async ({ page, base, status }) => {
  await page.goto(base + '/empty')
  page.on('console', msg => { if (msg.type() === 'log') console.log(msg.text()) })
  await page.evaluate(async () => {
    const { Link } = await import('/session.js')
    window.received = []
    window.count = 0
    window.started = performance.now()
    window.link = new Link(document.querySelector('video'), document.querySelector('audio'),
      (name, data) => {
        if (name === 'telemetry') window.received.push(data)
        if (name === 'frame') window.count++
        if (['progress','error','frame','audioError','micError','notice'].includes(name)) {
          console.log(Math.round(performance.now()-window.started), name, JSON.stringify(data?.message || data))
        }
      }, async () => {
        const { code, password } = await window.lab()
        return { code, password }
      }, { profile: () => ({ tier: '1080', hz: 60, explicit: false }), mic: false, sound: false, movie: false })
    await window.link.connect()
  })
  await delay(3300)
  console.log('first', await page.evaluate(() => window.received.at(-1)))
  const geometry = await page.evaluate(async () => {
    const windows = await link.call('windows')
    const data = await link.view({ mode: 'window', ref: windows[0].ref, viewport: { width: 920, height: 476, zoom: 1 } })
    link.input('key', { do: 'combo', codes: ['F8'] })
    link.input('pointer', { do: 'tap', u: .42, v: .41 })
    return [data.mode, data.video.sourceWidth, data.video.sourceHeight]
  })
  console.log('window', geometry)
  await delay(4500)
  const proof = await status()
  console.log('actions', proof.actions, proof.metrics)
  assert.equal(proof.pairs, 1)
  assert.equal(geometry[0], 'window')
  assert(Math.abs(geometry[1]/geometry[2]-920/476) < .05)
  console.log('shown', await page.evaluate(() => window.received.at(-1)))
  const after = await page.evaluate(async () => {
    await link.view({ mode: 'desktop' })
    const settings = await link.call('state')
    await link.park()
    return [settings.view, settings.video.encoder, link.ready]
  })
  assert.equal(after[0], 'desktop')
  assert(after[2])
  await delay(400)
  const idle = await status()
  console.log('idle', idle.metrics)
  assert(idle.metrics.every(m => !m.videoActive))
  await page.evaluate(() => link.close())
})
