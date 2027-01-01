/** Two independent mobile pairings with disposable, generated media only. */
import assert from 'node:assert/strict'
import { lab } from './browser.mjs'

const mobile={width:375,height:812}
const iphone='Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148'
const top='#headerTools [data-tool=peers]'
const handles='#float [data-tool=peers]'
const visible = (p,n) => p.locator(top+'[data-count="'+n+'"]').waitFor({state:'visible',timeout:20000})
const see = (p,label) => p.locator('.peer-item:has(.other) strong').filter({hasText:label}).waitFor({timeout:15000})
async function rename(p,name) {
  await p.getByLabel('本机名称').fill(name)
  await p.locator('.peer-name button').click()
}
async function fits(p) {
  const shape=await p.evaluate(()=>{
    const rect=s=>document.querySelector(s).getBoundingClientRect()
    const r=[rect('.brand'),rect('#switcher'),rect('#headerTools')].filter(b=>b.width)
    return r.every((b,i)=>b.left>=-0.5 && b.right<=innerWidth+.5 && (!i || r[i-1].right<=b.left+0.5)) &&
      rect('#headerTools [data-tool=peers]').left>=r.at(-2).right-.5 &&
      rect('#headerTools [data-tool=full]').right<=innerWidth+.5
  })
  assert(shape,'title bar overlaps at width '+p.viewportSize().width)
}
await lab(['--generated','--static','--width','320','--height','180','--seconds','180'],async ({page,newViewer,base,status})=>{
  const errors=[]
  const login=async p=>{
    p.on('pageerror', e=>errors.push(e.name))
    const before=await status()
    await p.goto(base+'/')
    await p.waitForSelector('input[name=password]')
    assert(!(await p.locator(top).isVisible()),'presence before authorization')
    const init=await status()
    assert.equal(init.clients,before.clients)
    await p.fill('input[name=password]',init.password)
    await p.click('button[type=submit]')
    await p.waitForSelector('input[name=code]')
    const auth=await status()
    await p.fill('input[name=code]',auth.code)
    await p.click('button[type=submit]')
    await p.locator('body[data-state=ready] #connect[hidden]').waitFor({state:'attached',timeout:40000})
  }
  await page.setViewportSize(mobile)
  await page.addInitScript(s=>Object.defineProperty(navigator,'userAgent',{value:s}),iphone)
  await login(page)
  await visible(page,1)
  await page.locator(top).click()
  await page.locator('.peer-item strong').filter({hasText:'iPhone 1'}).waitFor({timeout:6000})
  await rename(page,'手机甲')
  await page.locator('.peer-item strong').filter({hasText:'手机甲'}).waitFor({timeout:6000})
  const second=await newViewer({userAgent:iphone,viewport:mobile,hasTouch:true})
  await login(second)
  await Promise.all([visible(page,2),visible(second,2)])
  await second.locator(top).click()
  await see(second,'手机甲')
  await see(page,'iPhone 2')
  const time=Date.now()
  await rename(second,'学习机乙')
  await see(page,'学习机乙')
  const elapsed=Date.now()-time
  assert.equal(await second.locator('.peer-item .self').count(),1)
  assert.equal(await page.locator('.peer-item .other').count(),1)
  await page.keyboard.press('Escape')
  await page.locator('#headerTools [data-tool=focus]').click()
  await page.locator(handles).click()
  await see(page,'学习机乙')
  await page.keyboard.press('Escape')
  await second.close()
  await page.locator(handles).waitFor({state:'hidden',timeout:20000})
  await page.locator('#float [data-tool=focus]').click()
  await visible(page,1)
  const widths=[320,350,375,410,601,650,740,741,820,871,1024,1280]
  for(const width of widths) {
    await page.setViewportSize({width,height:720})
    await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r()))))
    await fits(page)
  }
  assert.deepEqual(errors,[])
  console.log(JSON.stringify({authorizedPhones:2,otherNameUpdatedMs:elapsed,focus:true,remaining:1,widths:widths.length}))
})
