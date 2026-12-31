import { chromium } from './driver.mjs'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { randomBytes } from 'node:crypto'

const token = 'Diannow test · ' + randomBytes(5).toString('hex')
const browser = await chromium.launch({ executablePath:process.env.CHROME_PATH || undefined,
  headless:false,args:['--window-size=1010,610','--window-position=32,34','--no-first-run',
    '--mute-audio','--disable-background-networking','--disable-component-update','--disable-extensions'] })
try {
  const page = await browser.newPage({viewport:null})
  await page.setContent('<!doctype html><title>'+token+'</title><style>body{margin:0;background:#171a20;color:white;overflow:hidden;padding:3vw;font:20px/1.8 system-ui}header{display:flex;justify-content:space-between;color:#9cdebe} b{font-size:22px}canvas{width:100%;height:140px}</style><header><b>Diannow Pro　 /　 窗口传输测试</b><span></span></header><canvas width="910" height="140"></canvas><p>正在测试 Windows 浏览器窗口内的动态画面。此页只使用本机生成的图形。</p>')
  await page.evaluate(() => {
    const ctx = document.querySelector('canvas').getContext('2d')
    const label = document.querySelector('span')
    let n = 0
    const t = performance.now()
    const tick = time => {
      n++
      label.textContent = n + '　·　' + Math.round(n*1000/(time-t)) + ' FPS'
      ctx.fillStyle = '#15171d'
      ctx.fillRect(0,0,910,140)
      for (let i=0;i<22;i++) {
        ctx.fillStyle = i%2 ? '#a6b4d5':'#64c791'
        ctx.fillRect((i*43+n*4)%910,20+(i%4)*9,26,66)
      }
      window.rate = n*1000/(time-t)
      requestAnimationFrame(tick)
    }
    requestAnimationFrame(tick)
  })
  await page.bringToFront()
  await page.waitForTimeout(1700)
  const compare = process.env.PRO_COMPARE_INPUT==='1'
  const proc = spawn(process.env.PRO_PYTHON || 'python', ['-B','-c',
    compare ? 'from tests.cadence import *;win.enable_dpi();a=next(w for w in win.windows() if sys.argv[1] in w.title);compare_windows(a)' :
    'from tests.cadence import *; win.enable_dpi(); a=next(w for w in win.windows() if sys.argv[1] in w.title); assert win.foreground()==a.hwnd; asyncio.run(measure(a,"WGC",3.2));asyncio.run(measure(a,"dc",3.5));asyncio.run(measure(a,"print",2.2))',token],
    {stdio:['ignore','inherit','inherit'],windowsHide:true})
  const [code] = await once(proc,'exit')
  console.log('Browser RAF',await page.evaluate(() => Math.round(window.rate*10)/10))
  if (code) throw new Error('Child measurement failed')
} finally {
  await browser.close()
}
