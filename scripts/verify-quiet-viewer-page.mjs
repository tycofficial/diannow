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
        queueMicrotask(()=>reply({...m,type:'quietQualityAck',ok:true,fps:m.fps??15,quietRevision:++revision}));
      }
    }});
  bindChannel(control);
  inputHealth.probe(control,true);
  const power=(mode,limit='480')=>reply({type:'powerState',state:{
    mode,quietRate:true,quietFps:60,quietQuality:true,quietQuality1K:true,quietQualityActive:limit,quietRevision:++revision,
    nightEnabled:true,quietVideoCapable:true,nightWeekly:true,
    nightHistory:{slept:'2026-05-01 23:00:00',planned:'2026-05-02 08:00:00',resumed:'2026-05-02 08:42:00'}
  }});
  window.fixture={power,calls,probe:()=>inputHealth.probe(control,true)};
  // Stub only the WebRTC/AudioContext endpoints, never play device audio.
  const vt={kind:'video'},at={kind:'audio',readyState:'live'},cam={kind:'video'};
  const rxs=[{track:cam,jitterBufferTarget:7},{track:vt,jitterBufferTarget:0},{track:at,jitterBufferTarget:120}];
  pc.getReceivers=()=>rxs;
  Object.defineProperty(video,'srcObject',{configurable:true,value:{getVideoTracks:()=>[vt]}});
  remoteAudioStream={getAudioTracks:()=>[at]};desktopAudioAvailable=true;
  const node=()=>({connect(){},disconnect(){}});
  audioContext={state:'running',destination:{},createMediaStreamSource:stream=>({...node(),mediaStream:stream}),createGain:()=>({...node(),gain:{value:0}})};
  // Only synthetic audio. The paired page must not request device access in this fixture.
  fixture.soundPong=(flag=false)=>{
    pairingKey='paired-test';primed=true;
    reply({type:'pong',lidViewOnly:flag,audio:true,microphoneReady:false,time:performance.now()});
  };
  fixture.testPlayer=blocked=>{
    audioContext=null;
    fixture.plays=0;
    desktopAudio.play=async()=>{fixture.plays++;if(blocked)throw new DOMException('gesture required','NotAllowedError')};
    fixture.allowPlay=()=>{desktopAudio.play=async()=>{fixture.plays++}};
  };
  fixture.movieState=()=>[audioEnabled,window.diannowMovieMode.active(),...rxs.map(r=>r.jitterBufferTarget)];
  power('fake_off');
};
`;
const browser=await chromium.launch(process.env.CHROME_PATH?{executablePath:process.env.CHROME_PATH}:{});
try{
 const phone=process.env.DIANNOW_PHONE==='1',desktop=process.env.DIANNOW_PC==='1';
 const page=await browser.newPage({viewport:phone?{width:375,height:599}:{width:1024,height:740},hasTouch:!desktop,serviceWorkers:'block',
  ...(phone?{isMobile:true,deviceScaleFactor:3,userAgent:'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1'}:{})});
 page.setDefaultTimeout(16000);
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
 await page.addInitScript(()=>{
   localStorage.setItem('diannow.direct-only','tcp'); // A stale old setting must not enable TURN.
   sessionStorage.setItem('diannow.quiet.standby','1');
   sessionStorage.setItem('diannow.quiet.resuming',String(Date.now()+30000));
 });
 if(phone)await page.addInitScript(()=>{
   if(!localStorage.getItem('diannow.start-mode'))localStorage.setItem('diannow.start-mode','desktop');
   localStorage.setItem('diannow.phone-media-fit','cover');
 });
 await page.goto(origin+'/');
 assert.deepEqual(await page.evaluate(()=>[diannowRoute.directOnly,diannowRoute.relayOnly,
   diannowRoute.stun.every(s=>s.urls.startsWith('stun:')),document.querySelector('#routePolicy').value]),[true,false,true,'direct']);
 const booted=await page.evaluate(()=>[typeof window.testPeer,typeof window.diannowQuiet?.receive,document.querySelectorAll('.quiet-quality').length,document.querySelector('#overlay')?.textContent?.slice(0,160)]);
 assert.deepEqual(booted.slice(0,3),['function','function',2],JSON.stringify([booted,failures]));
 assert.deepEqual(await page.evaluate(()=>{
   const q=window.diannowQuiet;
   const start=[q.standby(),sessionStorage.getItem('diannow.quiet.standby'),sessionStorage.getItem('diannow.quiet.resuming')];
   q.receive({mode:'fake_off',supported:true,sleepDisabled:true,nightEnabled:false});
   return [...start,!!document.querySelector('#quietSleepNow'),
     document.querySelector('#quietPowerPanel [data-mode="light_sleep"]').hidden,
     q.receive({mode:'light_sleep'}),q.standby()];
 }),[false,null,null,false,true,false,false]);
 await page.evaluate(()=>window.testPeer());
  // The real main page sees a real pong handler, but never opens a device.
  if(desktop){
    for(const blocked of [false,true]){
      await page.evaluate(blocked=>{fixture.testPlayer(blocked);fixture.soundPong(true)},blocked);
      assert.equal(await page.evaluate(()=>fixture.plays),0,'read-only must not enable sound');
      await page.evaluate(()=>{fixture.probe();fixture.soundPong()});
      await page.waitForFunction(()=>fixture.plays===1);
      if(blocked){
        assert.match(await page.locator('#audio').textContent(),/点按开声/);
        await page.evaluate(()=>{fixture.soundPong();fixture.allowPlay();document.querySelector('#audioMode').value='compatible'});
        assert.equal(await page.evaluate(()=>fixture.plays),1,'no autoplay retry loop');
        await page.locator('#audio').click();
      }
      assert.equal(await page.locator('#audio').getAttribute('aria-pressed'),'true');
      await page.locator('#audio').click();
      await page.evaluate(()=>fixture.soundPong());
      assert.equal(await page.evaluate(()=>fixture.movieState()[0]),false,'manual mute survives a pong');
      await page.goto(origin+'/');
      await page.evaluate(()=>window.testPeer());
    }
  }
  // Use the same stage dispatcher as the connection, without a real peer.
  await page.evaluate(()=>{
    window.desktopBoot.stage('connecting');
    document.querySelector('#status').textContent='正在连接';
    window.desktopBoot.stage('access-ready');
    window.desktopBoot.stage('route-ready');
    window.desktopBoot.stage('offer-sent');
  });
  const meter=page.locator('#connectionProgress');
  await meter.waitFor();
  assert.equal(await meter.getAttribute('aria-valuenow'),'60');
  const loading=page.locator('#glassScreen .link-scene');
  await loading.waitFor();
  await page.waitForFunction(()=>document.querySelector('.link-percent').textContent==='60%');
  await page.evaluate(()=>{
    const boot=window.desktopBoot;
    boot.stage('connection-error');boot.stage('connecting');boot.stage('access-ready');boot.stage('route-ready');
  });
  assert.equal(await meter.getAttribute('aria-valuenow'),'60');
  assert.equal(await loading.getAttribute('data-retained'),'true');
  assert.match(await loading.locator('.link-detail').textContent(),/第 1 次重试/);
  await page.evaluate(()=>{window.desktopBoot.stage('offer-created');window.desktopBoot.stage('offer-sent')});
  assert(await meter.evaluate(el=>{
    const track=el.querySelector('.link-track').getBoundingClientRect(),power=document.querySelector('#quietSleepNow')?.getBoundingClientRect();
    return track.width>=24 && track.height>=5 && (!power?.width||el.getBoundingClientRect().right<=power.left+2);
  }),'the power shortcut must not cover the progress bar');
  await page.evaluate(()=>{
    window.desktopBoot.stage('connected');
    document.querySelector('#status').textContent='已连接 · 操作可用';
  });
  assert.equal(await meter.getAttribute('aria-valuenow'),'94');
  await page.evaluate(()=>window.desktopBoot.stage('visible-frame'));
  await page.locator('.link-ready').waitFor();
  assert.equal(await meter.getAttribute('aria-valuenow'),'100');
  assert(await loading.isHidden(),'Do not cover a usable desktop waiting for the progress animation');
  const channels=page.locator('#channelsMode');
  const checkButton=async(focus=false)=>{
    const box=await channels.evaluate((b,focus)=>{
      const r=b.getBoundingClientRect();
      return [focus?b.parentNode.id==='glassWorkspace':b===document.querySelector('#tools > button:first-of-type'),
        r.y>=0&&r.bottom<=innerHeight&&r.left>innerWidth/2&&r.right<=innerWidth+.5&&r.height>=40,
        b.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)),b.scrollWidth<=b.clientWidth+1];
    },focus);
    if(!box.every(Boolean))console.error(await channels.evaluate(b=>{
      const r=b.getBoundingClientRect(), p=b.parentElement;
      return {w:innerWidth,h:innerHeight,b:r.toJSON(),parent:p.getBoundingClientRect().toJSON(),
        offset:[p.scrollLeft,p.scrollTop,p.scrollWidth],position:getComputedStyle(b).position,hit:document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)?.id};
    }));
    assert.deepEqual(box,[true,true,true,true]);
  };
  await checkButton();
  await page.evaluate(()=>window.diannowQuiet.receive({mode:'normal',supported:true,sleepDisabled:false}));
  assert.equal(await page.locator('#quietSleepNow').evaluate(b=>!!b.closest('#settingsPanel')),true);
  await checkButton();
  await page.evaluate(()=>{
    const q=window.diannowQuiet;
    q.receive({mode:'normal',supported:true,sleepDisabled:true});
    q.receive({mode:'fake_off',supported:true});
  });
  assert.equal(await page.locator('#quietSleepNow').count(),0);
  // The synthetic mode transition invalidates the previous quality ACK.
  await page.evaluate(()=>fixture.power('fake_off'));
  await channels.click();
  assert.deepEqual(await page.evaluate(()=>fixture.movieState()),[true,true,7,250,200]);
  await channels.click();
  assert.deepEqual(await page.evaluate(()=>fixture.movieState()),[false,false,7,0,120]);
  await page.locator('#audio').click();
  await channels.click();await channels.click();
  assert.deepEqual(await page.evaluate(()=>fixture.movieState()),[true,false,7,0,120]);
  await page.locator('#audio').click();

 await page.locator('#settings').click();
 const panel=page.locator('#qualitybar .quiet-quality');
 await panel.waitFor();
 assert(await page.locator('#quality').isHidden()&&await page.locator('#framerate').isHidden());
 assert.match(await panel.innerText(),/上限 480p/);
 assert.deepEqual(await page.evaluate(()=>fixture.calls),[]);
 assert.match(await page.locator('.qp-history').textContent(),/计划唤醒.*08:00:00\n实际恢复.*08:42:00/);
 const up=panel.getByRole('button',{name:'请求本次 2K'}),down=panel.getByRole('button',{name:'恢复 480p'});
 await page.evaluate(()=>fixture.probe());
 assert.equal(await page.evaluate(()=>window.diannowQuietQuality.targetFps()),60);
 for(const rate of [120,60]){
   await panel.getByRole('button',{name:rate+' 帧/秒',exact:true}).click();
   await page.waitForFunction(n=>window.diannowQuietQuality.targetFps()===n,rate);
 }
 assert.deepEqual(await page.evaluate(()=>fixture.calls.splice(0)),['480','480']);
 for(const [name,tier] of [['1K','576'],['1080p','1080']]){
   await panel.getByRole('button',{name,exact:true}).click();
   await panel.getByText(new RegExp('上限 '+name)).waitFor();
   assert.equal(await page.evaluate(()=>fixture.calls.at(-1)),tier);
 }
 await up.click();
 await panel.getByText(/上限 2K/).waitFor();
 assert.match(await page.locator('#windowPicker .quiet-quality').textContent(),/上限 2K/);
 await down.click();
 await panel.getByText(/上限 480p/).waitFor();
 assert.deepEqual(await page.evaluate(()=>fixture.calls),['576','1080','1440','480']);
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
 assert.deepEqual(await page.evaluate(()=>fixture.calls),['576','1080','1440','480']);
 assert.deepEqual(failures,[]);
 const picker=page.locator('#windowPicker');
 await page.evaluate(()=>{
   const events=fixture.windows=[];
   const ch=window.diannowAppChannel(),send=ch.send.bind(ch);
   window.diannowSharedWindow=()=>fixture.shared;
   if(!window.diannowMediaLayout)throw Error('No browser viewport adapter');
   const video=document.getElementById('screen');
   let next=0;const frames=new Map();
    video.requestVideoFrameCallback=cb=>{frames.set(++next,cb);return next;};
    video.cancelVideoFrameCallback=id=>frames.delete(id);
    fixture.frame=(width,height)=>{for(const [id,cb] of [...frames])if(frames.delete(id))cb(performance.now()+500,{width,height})};
   ch.send=data=>{
     const m=JSON.parse(data);
     if(!['winList','winSelect','winEnd','winFit'].includes(m.type))return send(data);
     events.push(m);
     const reply={type:'appsReply',id:m.id,ok:true};
     if(m.type==='winEnd')reply.desktopSize=[640,480];
     if(m.type==='winList')reply.items=Array.from({length:23},(_,i)=>({name:'应用窗口 '+(i+1)+' · 示例报告的长标题',key:'win'+i}));
     if(m.type==='winSelect'||m.type==='winFit')Object.assign(reply,{window:'fixture',name:'示例',video:'shared',
       size:[480,552],fitOwner:true,monitor:'virtual',monitorSize:[800,600],refresh:true,heartbeat:true});
     queueMicrotask(()=>ch.dispatchEvent(new MessageEvent('message',{data:JSON.stringify(reply)})));
   };
 });
 const open=page.locator('#windowWorkspace'), rows=picker.locator('.window-option');
 assert.equal(await page.locator('.glass-brand h1').textContent(),'Diannow next');
   assert.match(await page.locator('.glass-brand h1').getAttribute('data-build'),/^[0-9]+$/);
 const sizes=desktop?[[1366,768],[1920,1080]]:phone?[[375,599],[320,480],[812,300]]:[[320,568],[390,844],[844,390],[768,1024],[1024,768],[1280,720]];
 for(const [width,height] of sizes){
   await page.setViewportSize({width,height});
   await page.evaluate(()=>{fixture.shared=false;});
   await checkButton();
   if(desktop){
     const pct=page.locator('#windowTextAuto'),plus=page.locator('#windowTextPlus');
     const initial=await pct.textContent();
     await plus.click();assert(parseInt(await pct.textContent())>parseInt(initial));
     await page.locator('#windowTextMinus').click();
     await pct.click();assert.equal(await pct.textContent(),initial);
     assert.equal(await pct.getAttribute('aria-pressed'),'true');
   }
   if(width===375){
     if(!await page.locator('#settingsPanel').isVisible())await page.locator('#settings').click();
     await page.locator('#settingsPanel').evaluate(el=>el.scrollTop=0);
     const quick=page.locator('#pickWindowNow');
     await page.waitForFunction(()=>Math.abs(document.querySelector('#glassWorkspace').clientHeight-innerHeight)<3);
     const b=await quick.boundingBox();
     assert(b&&b.y>=0&&b.y+b.height<=height&&b.height>=40,JSON.stringify(b));
     if(process.env.DIANNOW_PICKER_PREVIEW)await page.screenshot({path:process.env.DIANNOW_PICKER_PREVIEW+'-settings.png'});
     await quick.tap();
   }else {
     const quick=page.locator('#quickWindowPicker');
     assert(await quick.isVisible());
     await quick.click();
   }
   await rows.first().waitFor();
   assert.equal(await rows.count(),23);
   const first=await rows.first().boundingBox();
   assert(first&&first.y>=0&&first.y+first.height<=height&&first.height>=40,JSON.stringify({width,height,first}));
   assert(await picker.evaluate(p=>[p,...p.querySelectorAll('.window-picker-body,.window-library,.window-settings')].every(x=>x.scrollWidth<=x.clientWidth+1)),'horizontal overflow '+width);
   if(process.env.DIANNOW_PICKER_PREVIEW && [375,390,844,768].includes(width))await page.screenshot({path:process.env.DIANNOW_PICKER_PREVIEW+'-'+width+'.png'});
   await picker.locator('.glass-close').click({trial:true});
   await rows.first().click({trial:true});
   await page.evaluate(()=>fixture.shared=true);
   assert.equal(await picker.locator('#windowFull').getAttribute('aria-pressed'),'true');
   if(width===375){
     assert.equal(await picker.locator('.window-read').count(),23);
     await picker.locator('.window-read').last().tap();
   }else await rows.last().click();
   await page.waitForFunction(()=>fixture.windows.at(-1).type==='winSelect');
   const choice=await page.evaluate(()=>fixture.windows.at(-1));
   assert.equal(!!choice.mobileRead,width===375);
   assert.equal(choice.browserFit,true);assert.equal(choice.renderProtocol,3);assert.equal(choice.matchAspect,true);assert.equal(choice.key,'win22');
   assert(await page.locator('body').evaluate(b=>b.classList.contains('focusMode')));
   assert(Math.abs(choice.width/choice.height-width/height)<0.02,JSON.stringify(choice));
   const transition=page.locator('#viewTransition');
   await transition.waitFor({timeout:2500});
   assert.equal(await transition.getAttribute('data-mode'),width===375?'reading':'window');
   assert.equal(await transition.locator('.link-ribbon').count(),2);
   assert.equal(await transition.locator('.link-percent').count(),0);
   assert(await transition.evaluate(el=>{
     const box=el.getBoundingClientRect();
     return [...el.querySelectorAll('.link-orbit,.link-caption,.link-detail')].every(node=>{
       const r=node.getBoundingClientRect();
       return r.width>0&&r.left>=box.left-1&&r.right<=box.right+1&&r.top>=box.top-1&&r.bottom<=box.bottom+1;
     });
   }),'transition must fit '+width+'x'+height);
   await page.evaluate(()=>fixture.frame(640,480));
   assert(await transition.isVisible(),'old desktop must not dismiss the handoff');
   assert.equal(await page.evaluate(()=>!!window.diannowWindowVideoActive),false,'a stale desktop frame must not enable the new window');
   await page.evaluate(()=>fixture.frame(480,552));
   assert(await transition.isHidden(),'release the first valid app frame without a timer');
   assert.equal(await page.evaluate(()=>window.diannowWindowHeartbeat()),true);
   const bounds=await page.evaluate(()=>{
     const view=document.querySelector('#windowSurface').getBoundingClientRect();
     const paper=document.querySelector('.window-paper').getBoundingClientRect();
     return {mode:document.getElementById('glassScreen').dataset.mediaFit,
       left:paper.left-view.left,right:view.right-paper.right,top:paper.top-view.top,bottom:view.bottom-paper.bottom,width:paper.width};
   });
   assert(bounds.mode==='contain'&&Math.min(bounds.left,bounds.right,bounds.top,bounds.bottom)>=-1,JSON.stringify(bounds));
   if(width===375)assert(Math.abs(bounds.width-375)<1,JSON.stringify(bounds));
   if(width===1280){
     await page.evaluate(()=>fixture.frame(722,900));
     await page.waitForFunction(()=>fixture.windows.at(-1).type==='winFit');
     const corrected=await page.evaluate(()=>fixture.windows.at(-1));
     assert(Math.abs(corrected.width/corrected.height-16/9)<.01);
     await page.evaluate(()=>fixture.frame(1600,900));
     const margins=await page.evaluate(()=>{
       const view=document.querySelector('#windowSurface').getBoundingClientRect();
       const paper=document.querySelector('.window-paper').getBoundingClientRect();
       return [paper.left-view.left,view.right-paper.right,paper.top-view.top,view.bottom-paper.bottom];
     });
     assert(margins.every(x=>Math.abs(x)<1),JSON.stringify(margins));
   }
   await checkButton(true);
   if([375,768,1366].includes(width)){
     for(const [el,x,y] of [[page.locator('#restoreTools'),width*.31,height*.3],[channels,width*.67,height*.72]]){
       const a=await el.boundingBox();
       await page.mouse.move(a.x+a.width/2,a.y+a.height/2);
       await page.mouse.down();
       await page.mouse.move(x,y,{steps:4});
       await page.mouse.up();
       const b=await el.boundingBox();
       assert(Math.abs(b.x+b.width/2-x)<5&&Math.abs(b.y+b.height/2-y)<5,JSON.stringify({a,b,x,y}));
       assert(await page.locator('body').evaluate(b=>b.classList.contains('focusMode')));
       assert.equal(await page.evaluate(()=>fixture.movieState()[1]),false);
     }
     if(desktop)await page.locator('#restoreTools').click().then(()=>page.locator('#compact').click());
   }
   if(width===375||width===768){
     await channels.tap();assert.deepEqual(await page.evaluate(()=>fixture.movieState()),[true,true,7,250,200]);
     await channels.tap();assert.deepEqual(await page.evaluate(()=>fixture.movieState()),[false,false,7,0,120]);
   }
   await page.locator('#restoreTools').click();
   await open.click();await rows.first().waitFor();
   if(desktop){
     const scale=picker.locator('#windowTextScale');
     assert.equal(await scale.inputValue(),'auto');
     const ratio=await page.evaluate(()=>window.screen.width<=1680?1.35:window.screen.width<=1920?1.25:1.1);
     assert(Math.abs(choice.width*ratio-width)<3,JSON.stringify({choice,width,ratio}));
     const actual=await page.evaluate(()=>fixture.windows.length);
     await scale.selectOption('150');
     await page.waitForFunction(n=>fixture.windows.slice(n).some(e=>e.type==='winFit'),actual);
     const enlarged=await page.evaluate(()=>fixture.windows.filter(e=>e.type==='winFit').at(-1));
     assert(enlarged.width<choice.width,JSON.stringify({enlarged,choice}));
     await open.click();await rows.first().waitFor();
     assert.equal(await scale.inputValue(),'150');
     await scale.selectOption('auto');
     await open.click();await rows.first().waitFor();
   }
   if(width===390){
     await picker.locator('.window-jump').click();
     assert(await picker.locator('.window-settings').isVisible());
     assert(await picker.getByText('屏幕适配').isVisible());
     await page.evaluate(()=>fixture.probe());
     await picker.getByRole('button',{name:'请求本次 2K'}).click();
     await picker.getByText(/上限 2K/).waitFor();
     await picker.locator('.glass-close').click();
     await page.waitForFunction(()=>fixture.windows.at(-1).type==='winFit');
     await page.evaluate(()=>fixture.frame(1182,2560));
     await open.click();await picker.locator('.window-jump').click();
     assert.match(await picker.locator('.quiet-dimensions').textContent(),/1182 × 2560/);
     await picker.getByRole('button',{name:'恢复 480p'}).click();
     await picker.getByText(/上限 480p/).waitFor();
   }
   await picker.getByRole('button',{name:'返回原桌面'}).click();
   assert.equal(await page.evaluate(()=>window.diannowWindowActive),false);
   assert.equal(await transition.getAttribute('data-mode'),'desktop');
   await page.evaluate(()=>fixture.frame(480,552));
   assert(await transition.isVisible(),'old window must not be treated as the desktop');
   await page.evaluate(()=>fixture.frame(640,480));
   assert(await transition.isHidden(),'return only after a fresh desktop frame');
   console.log('Picker, handoff and fullscreen passed',width,height);
 }
 await page.evaluate(()=>window.diannowLid.observe('readonly'));
 const before=await page.evaluate(()=>fixture.windows.length);
 await open.click();
 assert.match(await picker.innerText(),/只读/);
 assert.equal(await page.evaluate(()=>fixture.windows.length),before);
 if(phone){
   await page.evaluate(()=>localStorage.setItem('diannow.start-mode','pad'));
   await page.goto(origin+'/?windows=1&_release=120');
   await page.evaluate(()=>{
     window.testPeer();
     const ch=window.diannowAppChannel(),send=ch.send.bind(ch);
     ch.send=raw=>{
       const m=JSON.parse(raw);if(m.type!=='winList')return send(raw);
       const reply={type:'appsReply',id:m.id,ok:true,items:[{name:'示例窗口',key:'win1'}]};
       queueMicrotask(()=>ch.dispatchEvent(new MessageEvent('message',{data:JSON.stringify(reply)})));
     };
   });
   await picker.locator('.window-option').first().waitFor();
   assert.equal(await page.evaluate(()=>localStorage.getItem('diannow.start-mode')),'pad');
   assert(!new URL(page.url()).searchParams.has('windows'));
   await picker.locator('.glass-close').tap();
   await page.waitForTimeout(940);
   assert(await picker.isHidden());
 }
 assert.deepEqual(failures,[]);
 console.log('PASS: built desktop and mobile layout, matched input probe, trusted 2K click, window sync, restore, timeline, no automatic request.');
}finally{await browser.close();}
