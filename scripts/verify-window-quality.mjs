import assert from 'node:assert/strict';
import {fileURLToPath} from 'node:url';

const {chromium,webkit}=await import(process.env.PLAYWRIGHT_MODULE||'playwright');
const useWebKit=process.argv.includes('--webkit');
const browser=useWebKit?await webkit.launch():await chromium.launch(
  process.env.CHROME_PATH?{executablePath:process.env.CHROME_PATH}:{});
const origin='https://diannow-window-quality.test/';
const markup=[
  '<meta charset="utf-8"><style>#glassScreen{position:relative;width:960px;height:540px}',
  '#windowSurface{position:absolute;inset:0}.window-paper{position:absolute}</style>',
  '<button id="quickApps"></button><button id="pointerMode"></button><div id="status"></div>',
  '<main id="glassScreen"><video id="screen"></video><div id="desktopInput" tabindex="0"></div>',
  '<div id="remoteCursor"><svg></svg></div></main>',
].join('');
try{
  const page=await browser.newPage({viewport:{width:1000,height:720},deviceScaleFactor:2});
  await page.route(origin,route=>route.fulfill({contentType:'text/html',body:markup}));
  await page.goto(origin);
  await page.evaluate(()=>{
    let opened=null,now=100,frameId=0,display=[1920,1080];
    const pendingFrames=new Map(),requests=[],acks=[],notices=[];
    const large=[3840,2160],medium=[2560,1440],small=[1920,1080];
    const video=document.getElementById('screen');
    Object.defineProperties(video,{
      videoWidth:{get:()=>display[0]},
      videoHeight:{get:()=>display[1]},
      readyState:{value:4},
    });
    Object.defineProperty(performance,'now',{value:()=>now});
    video.requestVideoFrameCallback=callback=>{
      const id=++frameId;
      pendingFrames.set(id,callback);
      return id;
    };
    video.cancelVideoFrameCallback=id=>pendingFrames.delete(id);
    window.qualityFixture={
      requests,notices,
      ack(){
        if(!acks.length)throw Error('No fit request is pending');
        acks.shift()();
      },
      frame(level){
        now+=34;display=level==='hd'?small:level==='2k'?medium:large;
        const callbacks=[...pendingFrames.values()];
        pendingFrames.clear();
        for(const callback of callbacks)callback(now,{width:display[0],height:display[1]});
      },
      stats(unhealthy,seconds){
        for(let i=0;i<seconds;i++){
          now+=1000;
          window.diannowWindowQualitySample({
            videoReceivedDelta:60,videoPresentedDelta:60,bufferMs:unhealthy?300:45,
            videoFreezeDelta:unhealthy?1:0,lossDelta:unhealthy?7:0,
          });
        }
      },
    };
    const bus=Object.assign(new EventTarget(),{readyState:'open',send(){}});
    Object.assign(window,{
      diannowMode:{clientKind:'iPad'},
      diannowWindowActive:false,
      diannowDesktopFrameReady:()=>true,
      diannowAppChannel:()=>bus,
      diannowSharedWindow:()=>true,
      diannowNotice:message=>notices.push(message),
      diannowInputHealth:{ready:()=>true},
      diannowSetWindowView:active=>{window.diannowWindowActive=active;},
      diannowWindowTools:{
        decorate(button,_icon,label){button.textContent=label;},
        modal(){
          const dialog=document.createElement('dialog');
          document.body.append(dialog);
          return dialog;
        },
        openDialog(dialog){dialog.show();opened=dialog;return true;},
        closePanel(){opened?.close();opened=null;},
        request(type,payload){
          requests.push({type,payload});
          const result={monitor:'virtual',monitorSize:large,fitOwner:true,targetFps:60};
          if(type==='winList')return Promise.resolve({items:[{key:'fixture',name:'Quality fixture'}]});
          if(type==='winSelect')return Promise.resolve({
            ...result,window:'window-qa',name:'Quality fixture',video:'shared',size:large,windowSize:large,
          });
          if(type==='winFit'){
            const size=payload.quality==='hd'?small:payload.quality==='2k'?medium:large;
            return new Promise(resolve=>acks.push(()=>resolve({...result,size,windowSize:size})));
          }
          return Promise.resolve({ok:true});
        },
      },
    });
  });
  await page.addScriptTag({path:fileURLToPath(new URL('../wifi/window-scene.js',import.meta.url))});
  const picker=page.locator('#windowPicker');
  const quality=picker.locator('label').filter({hasText:'窗口清晰度'}).locator('select');
  const fits=()=>page.evaluate(()=>window.qualityFixture.requests.filter(item=>item.type==='winFit').map(item=>item.payload.quality));
  const pendingFits=count=>page.waitForFunction(count=>
    window.qualityFixture.requests.filter(item=>item.type==='winFit').length>=count,count);
  const readNotices=()=>page.evaluate(()=>window.qualityFixture.notices);
  const frame=level=>page.evaluate(level=>window.qualityFixture.frame(level),level);

  await page.getByRole('button',{name:'应用窗口',exact:true}).click();
  assert.equal(await quality.inputValue(),'auto');
  await quality.selectOption('4k');
  await picker.getByRole('button',{name:'Quality fixture',exact:true}).click();
  await page.waitForFunction(()=>window.qualityFixture.requests.some(item=>item.type==='winSelect'));
  assert.equal(await page.evaluate(()=>window.qualityFixture.requests.find(x=>x.type==='winSelect').payload.quality),'4k');
  await frame('4k');
  await page.waitForFunction(()=>document.getElementById('windowState').textContent.includes('3840 × 2160'));
  await page.evaluate(()=>window.qualityFixture.stats(true,5));
  assert.deepEqual(await fits(),[],'Manual 4K ignores congestion');
  assert.deepEqual(await readNotices(),[]);

  await page.getByRole('button',{name:'应用窗口',exact:true}).click();
  await quality.selectOption('auto');
  await pendingFits(1);
  await page.evaluate(()=>window.qualityFixture.ack());
  await frame('2k');
  await page.waitForFunction(()=>document.getElementById('windowState').textContent.includes('2560 × 1440'));
  await page.evaluate(()=>window.qualityFixture.stats(true,5));
  await pendingFits(2);
  assert.deepEqual(await fits(),['2k','hd']);
  assert.deepEqual(await readNotices(),[],'No automatic announcement before the host accepts the fit');
  await page.evaluate(()=>window.qualityFixture.ack());
  await frame('2k');
  assert.deepEqual(await readNotices(),[],'A Windows fit ACK and another old 2K frame do not mean 1080P reached the browser');
  await frame('hd');
  await page.waitForFunction(()=>window.qualityFixture.notices.length===1);
  assert.match((await readNotices())[0],/1080P/);
  assert.match(await page.locator('#windowState').textContent(),/1920 × 1080/);

  await page.evaluate(()=>window.qualityFixture.stats(false,18));
  await pendingFits(3);
  assert.deepEqual(await fits(),['2k','hd','2k']);
  await page.evaluate(()=>window.qualityFixture.ack());
  await frame('hd');
  assert.equal((await readNotices()).length,1,'No 2K notice while the latest decoded frame remains 1080P');
  await frame('2k');
  await page.waitForFunction(()=>window.qualityFixture.notices.length===2);
  assert.match((await readNotices())[1],/2K/);
  assert.match(await page.locator('#windowState').textContent(),/2560 × 1440/);
  console.log('Explicit window 4K holds through congestion. Auto smoothly adapts between 2K and 1080P.');
}finally{await browser.close();}
