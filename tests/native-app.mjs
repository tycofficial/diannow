/** Exercise a second, real GPU-composited Windows application without reading a
 * personal window. It has a disposable profile, no network and no user input. */
import { randomBytes } from 'node:crypto'
import { strict as assert } from 'node:assert'
import { mkdir,writeFile } from 'node:fs/promises'
import { chromium } from './driver.mjs'
import { lab,delay } from './browser.mjs'

const nonce = randomBytes(16).toString('hex')
const live = await chromium.launch({headless:false,executablePath:process.env.CHROME_PATH||undefined,
  args:['--window-size=970,605','--window-position=37,33','--mute-audio','--disable-background-networking',
        '--disable-extensions','--disable-component-update','--no-first-run','--no-proxy-server']})
const records = []
try {
  const target = await live.newPage({viewport:null})
  await target.route('**/*',r=>r.abort())
  await target.setContent('<!doctype html><meta charset="utf-8"><title>Diannow Pro test '+nonce+
    '</title><style>body{margin:0;background:#fafafa;color:#161923;font:16px/1.7 system-ui;padding:clamp(10px,3vw,40px)}'+
    'main{max-width:680px;margin:auto} p{overflow-wrap:anywhere} h1{font-size:1.1em}'+
    'section{background:#1362df;color:white;font-weight:600;min-height:42px;display:grid;place-items:center;border-radius:11px}'+
    '.alternate{background:#cc254e} footer{padding:8px 12px;border:1px solid #ccd0d5;border-radius:12px}'+
    '</style><main><h1>Diannow Pro　·　应用画面测试</h1><section>准备就绪</section>'+
    '<p>测试段落会随窗口宽度自然换行。竖屏、横屏、打开键盘后，都应该能看到这一行的完整内容。</p>'+
    '<footer>正在等待下一条消息</footer><p>在测试期间，请保持窗口原样。</p></main>')
  await target.bringToFront()
  process.env.PRO_WINDOW_FIXTURE=nonce
  await delay(1150)
  await lab(['--static','--seconds','215'], async({page,status,base})=>{
    page.setDefaultTimeout(26000)
    const failures=[]
    page.on('pageerror',e=>failures.push(e.name))
    await page.setViewportSize({width:1180,height:724})
    await page.goto(base+'/')
    await page.waitForSelector('input[name=password]')
    const init=await status()
    assert.equal(init.clients,0)
    await page.fill('input[name=password]',init.password)
    await page.click('button[type=submit]')
    await page.waitForSelector('input[name=code]')
    const challenge=await status()
    await page.fill('input[name=code]',challenge.code)
    await page.click('button[type=submit]')
    const ready=async()=>page.waitForSelector('body[data-state=ready] #connect[hidden]',{state:'attached'})
    await ready()
    const levels=async()=>page.evaluate(()=>{
      const v=document.querySelector('#screen')
      const c=document.createElement('canvas')
      c.width=94;c.height=76
      const g=c.getContext('2d',{willReadFrequently:true})
      g.drawImage(v,0,0,c.width,c.height)
      const px=g.getImageData(0,0,c.width,c.height).data
      let blue=0,red=0
      for(let i=0;i<px.length;i+=4){
        if(px[i+2]-px[i]>90 && px[i+2]-px[i+1]>45) blue++
        if(px[i]-px[i+1]>100 && px[i]-px[i+2]>70) red++
      }
      const {width:w,height:h}=document.querySelector('#stage').getBoundingClientRect()
      const frac=v.videoWidth*h/(w*v.videoHeight)
      return {blue,red,video:[v.videoWidth,v.videoHeight],stage:[Math.round(w),Math.round(h)],
        fill:+Math.min(frac,1/frac).toFixed(4),frames:v.getVideoPlaybackQuality().totalVideoFrames}
    })
    const inspect=async label=>{
      const start=Date.now()
      await delay(480)
      let g,s,m
      do {
        await delay(105)
        g=await levels()
        s=await status()
        m=s.metrics[0]||{}
        if(g.fill>.98 && Math.abs(m.sourceWidth-s.geometry[2])<=4 &&
           Math.abs(m.sourceHeight-s.geometry[3])<=4 && g.red+g.blue>15) break
      } while(Date.now()-start<3400)
      const web=await target.evaluate(()=>[innerWidth,innerHeight,document.documentElement.scrollWidth])
      const line={label,settle:Date.now()-start,...g,web,source:s.geometry?.slice(2),restarts:m.workerRestarts,
        backend:m.backend,captured:[m.sourceWidth,m.sourceHeight],joins:s.joins}
      records.push(line)
      console.log(JSON.stringify(line))
      assert(s.authorized===1&&s.joins===1,'lost session')
      assert(web[0]+1>=web[2],'horizontal document clipping')
      assert(g.red+g.blue>15,'missing color marker')
      assert(g.fill>.98 && Math.abs(m.sourceWidth-s.geometry[2])<=4 &&
             Math.abs(m.sourceHeight-s.geometry[3])<=4,'unexpected bars or stale frame: '+label)
    }
    const open=async()=>{
      await page.click('#left [data-tool=windows]')
      await page.locator('#panel .link-row').first().click()
      await page.waitForSelector('#left [data-tool=windows].on')
      await ready()
    }
    await open()
    await inspect('wide')
    for (const [width,height,name] of [[375,600,'handheld'],[390,844,'tall'],[820,1050,'tablet'],[1140,702,'landscape']]){
      await page.setViewportSize({width,height})
      await inspect(name)
      if (name==='tall') {
        const reachable = () => page.evaluate(()=>Array.from(document.querySelectorAll('.rail button')).every(el=>{
          const r=el.getBoundingClientRect()
          return r.height>=42 && r.width>=42 && el.scrollWidth<=el.clientWidth+1 &&
              el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))
        }))
        assert(await reachable(),'phone controls clipped')
        const normal=records.at(-1).web[0]
        await page.click('#left [data-tool=quality]')
        const toggle=page.locator('#panel .link-row').filter({hasText:'窄屏排版'})
        await toggle.click()
        await target.waitForFunction(()=>innerWidth>=496,null,{timeout:6500})
        await toggle.filter({hasText:'已关闭'}).waitFor()
        await toggle.click()
        await target.waitForFunction(w=>Math.abs(innerWidth-w)<4,normal,{timeout:6500})
        await toggle.filter({hasText:'已开启'}).waitFor()
        await page.click('#panelTools button:last-child')
        await page.click('#right [data-tool=focus]')
        await inspect('tall-focus')
        await page.click('#float [data-tool=keys]')
        await inspect('tall-keys')
        assert(Math.abs(records.at(-1).web[0]-normal)<5,'keyboard changed text scale')
        await page.click('#float [data-tool=keys]')
        await page.click('#float [data-tool=focus]')
        await inspect('tall-restored')
      }
    }
    await page.click('#right [data-tool=focus]')
    await page.click('#float [data-tool=keys]')
    await inspect('split')
    await page.click('#float [data-tool=keys]')
    await page.click('#float [data-tool=focus]')
    await inspect('original')
    for(const [n,pause] of [13000,26000,11500].entries()){
      await delay(pause)
      const prior=await levels()
      const at=await target.evaluate(i=>{
        const section=document.querySelector('section')
        section.classList.toggle('alternate',i%2===0)
        section.textContent='内容已自动更新　'+(i+1)
        document.querySelector('footer').textContent='未收到鼠标和键盘操作'
        return Date.now()
      },n)
      let fresh
      do {
        await delay(24)
        fresh=await levels()
        if(fresh.frames>prior.frames && (n%2===0?fresh.red>30:fresh.blue>30)) break
      } while(Date.now()-at<4400)
      const took = Date.now()-at
      console.log('no-input',pause,took,'ms')
      records.push({pause,took})
      assert(took<2000,'change not delivered on its own')
    }
    for(let i=0;i<2;i++){
      await page.click('#left [data-tool=desktop]')
      await page.waitForSelector('#left [data-tool=desktop].on')
      await ready()
      await open()
      await inspect('return-'+i)
    }
    assert.deepEqual(failures,[])
    await page.click('#left [data-tool=desktop]')
    await page.waitForSelector('#left [data-tool=desktop].on')
    await ready()
    assert.deepEqual((await status()).geometry,init.geometry)
  })
} finally {
  await live.close()
  await mkdir('reports/native',{recursive:true})
  await writeFile('reports/native/session-'+Date.now()+'.json',JSON.stringify(records))
}
