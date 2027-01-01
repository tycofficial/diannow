/** Production smoke check. No stored identity, user input, screenshots or media. */
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { chromium } from './driver.mjs'
import { milestones, duration } from './milestones.mjs'

const origin = 'https://tycofficial.github.io/diannow/'
const local = JSON.parse(await readFile('version.json','utf8'))
const browser = await chromium.launch({headless:true,executablePath:process.env.CHROME_PATH || undefined,
  args:['--mute-audio','--no-first-run','--no-proxy-server','--disable-extensions','--disable-background-networking']})
try {
  const context = await browser.newContext({viewport:{width:390,height:724},hasTouch:true,permissions:[]})
  const page = await context.newPage()
  await milestones(page)
  const errors = []
  const modules = new Set()
  page.on('pageerror',problem=>errors.push(problem.name))
  page.on('response',response=>{
    if (response.url().startsWith(origin+'assets/pro-'+local.asset+'/') && response.ok()) {
      modules.add(response.url().split('/').at(-1))
    }
  })
  page.setDefaultTimeout(35000)
  const start = Date.now()
  const response = await page.goto(origin,{waitUntil:'domcontentloaded'})
  assert.equal(response.status(),200)
  assert.equal(page.url(),origin)
  assert.equal(await page.title(),'Diannow Pro')
  await page.locator('#modal[open] input[type=password]').waitFor()
  await page.evaluate(()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done))))
  const promptMs = Date.now()-start
  const timing = await duration(page)
  console.log(timing)
  const check = await page.evaluate(()=>{
    const button = document.querySelector('#modal button[type=submit]').getBoundingClientRect()
    return {
      waiting:document.querySelector('input[name=password]').value.length===0,
      captcha:Boolean(document.querySelector('.captcha img')),
      visible:button.y>=0 && button.bottom<=innerHeight && button.right<=innerWidth,
      frames:document.querySelector('#screen').getVideoPlaybackQuality().totalVideoFrames,
      audioPlaying:document.querySelector('#sound').currentTime>0
    }
  })
  assert.deepEqual(check,{waiting:true,captcha:false,visible:true,frames:0,audioPlaying:false})
  assert(!timing.dial && !timing.peer,'no signaling or peer before password')
  const script = page.locator('script[type=module][data-entry]')
  assert.equal(await script.getAttribute('data-entry'),'./assets/pro-'+local.asset+'/main.js')
  const prefix = 'docs/assets/pro-'+local.asset+'/'
  assert((await script.textContent())===(await readFile(prefix+'main.js','utf8')).replaceAll('\r\n','\n'))
  assert((await page.locator('style[data-studio]').textContent())===(await readFile(prefix+'studio.css','utf8')).replaceAll('\r\n','\n'))
  assert(![...modules].some(m=>/\.(js|css)$/.test(m)),'unexpected blocking module')
  await page.keyboard.press('Escape')
  await page.waitForFunction(()=>document.querySelector('h1').textContent==='已取消连接')
  await page.waitForTimeout(900)
  assert.equal(errors.length,0)
  console.log(JSON.stringify({origin,asset:local.asset,resources:modules.size,promptMs,preLogin:check,cancelled:true}))
} finally {
  await browser.close()
}
