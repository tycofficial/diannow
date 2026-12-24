// Offline Chromium test of the published entry and assets. No host, credentials
// or live relay: substitute only the connection startup with a local RTC double.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
const {chromium}=await import(process.env.PLAYWRIGHT_MODULE||'playwright');
const base=new URL('../docs/',import.meta.url),origin='https://offline.diannow.test';
const read=name=>readFileSync(new URL(name,base));
const html=read('index.html').toString();
const boot=/window\.desktopBoot\.stage\('ready'\);if\(quietPaused\(\)\).+setInterval\(checkForUpdate,60000\);/;
assert(boot.test(html));
const fake=String.raw`
window.desktopBoot.stage('ready');
window.testPeer=()=>{
  pc=Object.assign(new EventTarget(),{connectionState:'connected',iceConnectionState:'completed'});
  connected=true;intentional=false;connecting=false;
  let revision=1;
  const calls=[];
  const reply=value=>{
    const e=new MessageEvent('message',{data:JSON.stringify(value)});
    control.onmessage(e);control.dispatchEvent(e);
  };
  control=Object.assign(new EventTarget(),{label:'input',readyState:'open',ordered:true,bufferedAmount:0,
    send(raw){
      const m=JSON.parse(raw);
      if(m.type==='relative'&&m.id)queueMicrotask(()=>reply({type:'inputAck',id:m.id}));
      if(m.type==='quietQuality'){
        calls.push(m.quality);
        queueMicrotask(()=>reply({...m,type:'quietQualityAck',ok:true,fps:15,quietRevision:++revision}));
      }
    }});
  bindChannel(control);
  inputHealth.probe(control,true);
  const power=(mode,limit='480')=>reply({type:'powerState',state:{
    mode,quietQuality:true,quietQualityActive:limit,quietRevision:++revision,
    nightEnabled:true,quietVideoCapable:true,nightWeekly:true,
    nightHistory:{slept:'2026-05-01 23:00:00',planned:'2026-05-02 08:00:00',resumed:'2026-05-02 08:42:00'}
  }});
  window.fixture={power,calls,probe:()=>inputHealth.probe(control,true)};
  power('fake_off');
};
`;
const browser=await chromium.launch(process.env.CHROME_PATH?{executablePath:process.env.CHROME_PATH}:{});
try{
 const page=await browser.newPage({viewport:{width:1024,height:740},serviceWorkers:'block'});
 page.setDefaultTimeout(9000);
 const failures=[];
 page.on('pageerror',error=>failures.push(error.message));
 await page.route('**/*',async route=>{
   const url=new URL(route.request().url());
   if(url.origin!==origin)return route.abort();
   if(url.pathname==='/')return route.fulfill({contentType:'text/html;charset=utf-8',body:html.replace(boot,()=>fake)});
   if(url.pathname==='/wifi/host-directory.json')return route.fulfill({json:{}});
   if(!/^\/wifi\/[a-z-]+\.(css|js|webp)$/.test(url.pathname))return route.abort();
   const ext=url.pathname.split('.').at(-1);
   return route.fulfill({contentType:{css:'text/css',js:'application/javascript',webp:'image/webp'}[ext],body:read(url.pathname.slice(1))});
 });
 await page.routeWebSocket('**/*',socket=>socket.close());
 await page.goto(origin+'/');
 const booted=await page.evaluate(()=>[typeof window.testPeer,typeof window.diannowQuiet?.receive,document.querySelectorAll('.quiet-quality').length,document.querySelector('#overlay')?.textContent?.slice(0,160)]);
 assert.deepEqual(booted.slice(0,3),['function','function',2],JSON.stringify([booted,failures]));
 await page.evaluate(()=>window.testPeer());
 await page.locator('#settings').click();
 const panel=page.locator('#qualitybar .quiet-quality');
 await panel.waitFor();
 assert(await page.locator('#quality').isHidden()&&await page.locator('#framerate').isHidden());
 assert.match(await panel.innerText(),/上限 480p/);
 assert.deepEqual(await page.evaluate(()=>fixture.calls),[]);
 assert.match(await page.locator('.qp-history').textContent(),/计划唤醒.*08:00:00\n实际恢复.*08:42:00/);
 const up=panel.getByRole('button',{name:'请求本次 2K'}),down=panel.getByRole('button',{name:'恢复 480p'});
 await page.evaluate(()=>fixture.probe());
 await up.click();
 await panel.getByText(/上限 2K/).waitFor();
 assert.match(await page.locator('#windowPicker .quiet-quality').textContent(),/上限 2K/);
 await down.click();
 await panel.getByText(/上限 480p/).waitFor();
 assert.deepEqual(await page.evaluate(()=>fixture.calls),['1440','480']);
 await page.setViewportSize({width:390,height:740});
 await page.evaluate(()=>fixture.probe());
 await up.scrollIntoViewIfNeeded();
 assert(await panel.evaluate(el=>el.scrollWidth<=el.clientWidth+1),'quality panel overflow');
 for(const button of [up,down]){
   const b=await button.boundingBox();
   assert(b&&b.x>=0&&b.x+b.width<=391&&b.height>=40,JSON.stringify(b));
 }
 await page.evaluate(()=>fixture.power('normal'));
 assert(await panel.isHidden()&&await page.locator('#quality').isVisible());
 await page.evaluate(()=>fixture.power('fake_off'));
 assert.match(await panel.innerText(),/上限 480p/);
 assert.deepEqual(await page.evaluate(()=>fixture.calls),['1440','480']);
 assert.deepEqual(failures,[]);
 console.log('PASS: built desktop and mobile layout, matched input probe, trusted 2K click, window sync, restore, timeline, no automatic request.');
}finally{await browser.close();}
