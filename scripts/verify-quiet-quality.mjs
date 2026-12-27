import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

// Offline only. Execute the actual viewer fragments against a fake DOM, RTC
// connection and deterministic clock. No browser, host, network or build.
const read=path=>readFileSync(new URL(path,import.meta.url),'utf8').replaceAll('\r','');
const controller=read('./paired-wifi/viewer-quiet-quality.js');
const builder=read('./paired-wifi/build.py'),scene=read('../wifi/window-scene.js');
const between=(source,from,to)=>{
  const start=source.indexOf(from),end=source.indexOf(to,start);
  assert(start>=0&&end>start,from);return source.slice(start,end);
};
assert.doesNotMatch(controller,/localStorage|sessionStorage|\.setItem\(|\bsend\(/);
assert.match(builder,/closeConnection\(\)\{quietQuality\.reset\(\)/);
assert.match(builder,/if\(!connected\)quietQuality\.reset\(\)/);
assert.match(builder,/if\(channel===control\)\{\s*quietQuality\.reset\(\)/);
assert.match(builder,/if\(pc===peer&&channel===control\)quietQuality\.reset\(\)/);
assert.match(builder,/if\(value.type==='quietQualityAck'\)\{quietQuality.acknowledge\(peer,channel,value\)/);
const element=()=>({
  children:[],hidden:false,textContent:'',
  setAttribute(){},append(...nodes){this.children.push(...nodes);},
  before(node){this.previous=node;},
  addEventListener(type,handler){this[type]=handler;},
});
const select=value=>({value,parentElement:element()});
const channel=()=>({label:'input',ordered:true,readyState:'open'});
const clock=new Map(),writes=[],hint=element(),win=new EventTarget();
let mode='normal',canWrite=true;
win.diannowQuiet={mode:()=>mode};win.devicePixelRatio=2;
let resize;
const listen=win.addEventListener.bind(win);
win.addEventListener=(name,fn,...options)=>{
  if(name==='resize')resize=fn;
  listen(name,fn,...options);
};
const env={fontScale:{value:'auto'},fontLabel:element(),
  document:{createElement:element,getElementById:()=>hint},window:win,Event,
  pc:Object.assign(new EventTarget(),{connectionState:'connected'}),control:channel(),connected:true,connecting:false,intentional:false,
  inputHealth:{ready:()=>true},setTimeout(fn,ms){assert(ms>0);clock.set(fn,ms);return fn;},
  clearTimeout:fn=>clock.delete(fn),
  writeInput(ch,event){assert.equal(ch,env.control);writes.push({...event});return canWrite;},
  sourceHeight:1080,sourceWidth:1920,sourceRefresh:60,
  qualitySelect:select('2160'),fpsSelect:select('120'),
  quality:select('4k'),rate:select('120'),qualityLabel:element(),rateLabel:element(),profileHint:element(),
  rendering:select('video'),lastFullViewportPixels:null,
  phoneLayout:true,innerWidth:375,innerHeight:599,readTip:element(),library:{classList:{toggle(){}}},
  workspace:'',workspaceDetails:'',workspaceHint:element(),requestFit(){},
  main:{getBoundingClientRect:()=>({width:1920,height:1080}),closest:()=>null},
};
vm.runInNewContext([
  controller,
  'const active=pc;',
  between(builder,"active.addEventListener?.('iceconnectionstatechange'","  bindChannel(control);"),
  between(builder,'function desktopProfile(){','"""+page[end:]'),
  between(scene,'function showReading()', 'heading.append(count,'),
  between(scene,'const quietProfile=','zoom.onclick='),
  between(scene,'function isQuiet(){','function updateWorkspace('),
  between(scene,'function targetPixels(){','function fitSignature('),
  'globalThis.api=quietQuality;',
].join('\n'),env);
const desktop=env.qualitySelect.parentElement.previous,app=env.qualityLabel.previous;
const [status,auto,down,oneK,fullHD,up,rateBox,sizes,detail]=desktop.children,[appStatus,,appDown,,,appUp,appRateBox,appSizes]=app.children;
const quality=win.diannowQuietQuality,changes=[];
win.addEventListener('diannow-quiet-quality',()=>changes.push(quality.cap()));
assert.equal(quality.cap(),null);
assert.equal(quality.revision(),0);
assert.equal(quality.mount(env.qualityLabel),app);
const click=button=>button.click({isTrusted:true});
const switchMode=next=>{mode=next;win.dispatchEvent(new Event('diannow-quiet-mode'));};
const observe=(active='480',extra={},source)=>env.api.observe(env.pc,env.control,
  {mode,quietQuality:true,quietQualityActive:active,...extra},source);
const ack=(item=writes.at(-1),change={},pc=env.pc,control=env.control)=>env.api.acknowledge(pc,control,
  {type:'quietQualityAck',ok:true,requestId:item.requestId,quality:item.quality,fps:15,...change});
const expire=()=>{assert.equal(clock.size,1);const [fn]=clock.keys();clock.delete(fn);fn();};
assert(desktop.hidden&&app.hidden);
assert.equal(env.targetPixels().quality,'4k');
switchMode('fake_off');
assert.deepEqual(changes,['480']);
assert.equal(env.readTip.hidden,false,'phone reading is offered at the low cap');
assert.equal(sizes.textContent,'等待画面');
assert(!desktop.hidden&&!app.hidden&&hint.hidden&&env.qualityLabel.hidden&&env.qualitySelect.parentElement.hidden);
assert.deepEqual({...env.desktopProfile()},{quality:'2160',fps:120,fixedProfile:true});
assert.equal(env.targetPixels().quality,'2k');
assert.equal(env.targetPixels().width,1920);
assert.equal(env.targetPixels().height,1080);
assert.equal(win.diannowWindowTargetFps(),null);
click(up);observe('480',{quietQuality:undefined});click(appUp);
assert(up.disabled&&appUp.disabled);
assert.equal(status.textContent,'主机未确认画质上限，请更新');
assert.equal(win.diannowWindowTargetFps(),null);
assert.doesNotMatch(detail.textContent,/480p|15 帧/);
const original=env.control;
for(const bad of [{label:'state'},{ordered:false},{maxRetransmits:0},{maxPacketLifeTime:500}]){
  env.control={...original,...bad};observe();click(up);
}
env.control=original;env.inputHealth.ready=()=>false;observe();click(up);
assert(up.disabled);
env.inputHealth.ready=()=>true;env.api.draw();
observe('480',{},{width:1920,height:1080});
assert.match(sizes.textContent,/桌面源屏 1920 × 1080 · 等待画面/);
assert.equal(win.diannowWindowTargetFps(),15);
assert(rateBox.hidden&&appRateBox.hidden,'No frame-rate requests are available on legacy hosts');
quality.videoFrame(0,1080);quality.videoFrame(NaN,1080);assert.match(sizes.textContent,/等待画面/);
quality.videoFrame(852,480);
assert.match(sizes.textContent,/桌面源屏 1920 × 1080 · 桌面实收 852 × 480/);
assert.equal(appSizes.textContent,sizes.textContent);
assert(!up.disabled&&down.disabled);
win.top={};click(up);env.api.draw();assert(up.disabled&&appUp.disabled);click(appUp);
delete win.top;env.api.draw();assert(!up.disabled);
up.click({isTrusted:false});
env.document.hidden=true;click(up);env.document.hidden=false;
assert.equal(writes.length,0,'Offers, old preferences, background tabs and synthetic clicks must never raise quality');
click(appUp);click(up);
assert.equal(writes.length,1);
assert.deepEqual(writes[0],{type:'quietQuality',requestId:1,quality:'1440'});
assert(up.disabled&&appUp.disabled&&down.disabled&&appDown.disabled);
observe('1440');
ack(writes[0],{},{});ack(writes[0],{},env.pc,channel());ack(writes[0],{requestId:2});ack(writes[0],{fps:60});
assert.match(status.textContent,/正在请求/);
assert.equal(quality.cap(),'480');
ack(writes[0],{quietRevision:1});assert.equal(status.textContent,appStatus.textContent);
assert.equal(quality.revision(),1);
assert.match(status.textContent,/上限 2K/);assert(!down.disabled&&!appDown.disabled);
assert.deepEqual(changes,['480','1440']);
observe('1440',{quietRevision:2});
assert.deepEqual(changes,['480','1440','1440']);
for(const quietRevision of [0,2,NaN,-1,3.5,Number.MAX_SAFE_INTEGER+1,'7'])observe('1440',{quietRevision});
assert.equal(quality.revision(),2);assert.equal(changes.length,3);
env.api.observe(env.pc,channel(),{mode,quietQuality:true,quietRevision:9});
assert.equal(quality.revision(),2);
assert.match(sizes.textContent,/实收 852 × 480/,'Acknowledging a cap cannot invent new frames');
win.diannowWindowActive=true;win.diannowWindowVideoActive=true;quality.clearFrame();
env.workspaceDetails='4K workspace 3840 × 2160';quality.videoFrame(992,560);
assert.match(appSizes.textContent,/窗口实收 992 × 560/);assert.doesNotMatch(appSizes.textContent,/3840/);
env.rendering.value='tiles';env.rendering.onchange();assert(!app.hidden&&!appDown.disabled);
win.diannowWindowVideoActive=false;quality.clearFrame();quality.videoFrame(2560,1440);
quality.tileFrame(channel(),1500,900);assert.match(sizes.textContent,/等待画面/);
quality.tileFrame(env.control,818,460);assert.match(appSizes.textContent,/图块实收 818 × 460/);
click(appDown);assert.equal(writes.at(-1).quality,'480');ack();
assert.equal(changes.at(-1),'480');
win.diannowWindowActive=false;quality.clearFrame();
click(up);ack();
env.rendering.value='video';env.rendering.onchange();assert(!app.hidden&&!appDown.disabled);
const beforeIce=writes.length;
env.pc.iceConnectionState='disconnected';env.pc.dispatchEvent(new Event('iceconnectionstatechange'));
assert.equal(quality.cap(),'480');assert.equal(changes.at(-1),'480');assert.equal(sizes.textContent,'等待画面');
env.pc.iceConnectionState='connected';observe('1440');
assert.deepEqual(writes.slice(beforeIce).map(item=>item.quality),['480']);
ack(writes[beforeIce-1]);assert.equal(quality.cap(),'480');ack();
observe('480');assert(!up.disabled);assert.equal(writes.length,beforeIce+1);
click(up);ack();click(down);assert.equal(writes.at(-1).quality,'480');ack();
assert.match(appStatus.textContent,/上限 480p/);
click(up);ack(writes.at(-1),{ok:false,quality:'480'});assert.match(status.textContent,/480p/);
click(up);const lost=writes.at(-1);expire();
assert.equal(writes.at(-1).quality,'480');ack(lost);assert.match(status.textContent,/恢复 480p/);
expire();assert.match(status.textContent,/未确认/);assert(!down.disabled&&up.disabled);
const before=writes.length;observe('1440');ack(lost);assert.equal(writes.length,before);
observe('480');assert(!up.disabled);
click(up);const retired=writes.at(-1);
env.api.reset();env.control=channel();assert.equal(quality.revision(),0);
observe('480',{quietRevision:1});assert.equal(quality.revision(),1);
env.pc={connectionState:'connected'};assert.equal(quality.revision(),0);observe();ack(retired,{quietRevision:99});
assert.equal(quality.revision(),0);
assert.match(status.textContent,/上限 480p/);assert.equal(clock.size,0);
observe('1440');assert.equal(writes.at(-1).quality,'480');ack();
canWrite=false;click(up);assert.match(status.textContent,/480p/);assert.equal(clock.size,0);canWrite=true;
click(up);ack();assert.match(status.textContent,/上限 2K/);
switchMode('normal');assert(desktop.hidden&&app.hidden&&!hint.hidden&&!env.qualityLabel.hidden);
observe('480',{quietRevision:7});assert.equal(quality.revision(),7);assert.equal(quality.cap(),null);
assert.equal(env.quality.value,'4k');assert.equal(env.targetPixels().width,1920);
assert.equal(win.diannowWindowTargetFps(),120);
assert.equal(env.qualitySelect.value,'2160');assert.match(hint.textContent,/4K · 120 fps/);
switchMode('fake_off');observe();assert.match(appStatus.textContent,/上限 480p/);
click(appUp);switchMode('light_sleep');ack();assert.equal(clock.size,0);
switchMode('fake_off');observe();assert.match(status.textContent,/上限 480p/);
// New tiers must be negotiated on this channel only. Selecting a window in
// auto mode uses its CSS rectangle, while a manual choice is never overridden.
assert(auto.hidden&&oneK.hidden&&fullHD.hidden);
const modern={quietQuality1K:true};
const autoAt=(width,height,isTrusted=true)=>quality.autoForWindow({isTrusted},{width,height});
const logical={...env.targetPixels()};
const count=writes.length;
observe('480',modern);
assert(!auto.hidden&&!oneK.hidden&&!fullHD.hidden&&!down.disabled);
assert.equal(quality.cap(),'480');
autoAt(1920,1080,false);
env.document.hidden=true;autoAt(1920,1080);env.document.hidden=false;
win.top={};autoAt(1920,1080);delete win.top;
env.inputHealth.ready=()=>false;autoAt(1920,1080);env.inputHealth.ready=()=>true;
autoAt(0,540);autoAt(NaN,1080);
assert.equal(writes.length,count);
autoAt(375,750);assert.equal(writes.at(-1).quality,'576');
observe('576',modern);assert.equal(quality.cap(),'480');
ack();assert.equal(quality.cap(),'576');assert.match(status.textContent,/自动 · 上限 1K/);
quality.videoFrame(1024,576);assert.match(sizes.textContent,/1024 × 576/);
autoAt(820,1180);assert.equal(writes.at(-1).quality,'1080');ack();
assert.equal(quality.cap(),'1080');assert.match(status.textContent,/1080p/);
assert.match(sizes.textContent,/1024 × 576/,'Do not label a request as a received resolution');
autoAt(3840,2160);assert.equal(writes.length,count+2,'Automatic selection may not request 2K');
click(oneK);assert.equal(writes.at(-1).quality,'576');ack();
autoAt(2560,1440);assert.equal(quality.cap(),'576');assert.equal(writes.length,count+3);
click(fullHD);assert.equal(writes.at(-1).quality,'1080');ack();
click(appUp);assert.equal(writes.at(-1).quality,'1440');ack();
assert.deepEqual({...env.targetPixels()},logical,'Changing quality must not alter window geometry');
click(down);ack();assert.equal(quality.cap(),'480');
autoAt(2560,1440);assert.equal(writes.length,count+6,'Explicit low mode survives selecting a window');
click(auto);assert.equal(writes.at(-1).quality,'576');ack();
click(fullHD);expire();assert.equal(writes.at(-1).quality,'480');ack();
click(oneK);expire();assert.equal(writes.at(-1).quality,'480');ack();
assert.equal(clock.size,0);
env.api.reset();observe('1080',modern);
assert.equal(quality.cap(),'480');assert.equal(writes.at(-1).quality,'480');ack();
const afterReconnect=writes.length;observe('480',modern);assert.equal(writes.length,afterReconnect);
win.diannowWindowActive=win.diannowWindowVideoActive=true;
const resizeView=()=>resize({isTrusted:true});
resizeView();assert.equal(clock.size,0,'Resize cannot authorize an upgrade on reconnect');
autoAt(375,750);ack();env.innerWidth=1200;env.innerHeight=800;
resizeView();expire();assert.equal(writes.at(-1).quality,'1080');ack();
env.innerWidth=375;env.innerHeight=599;
resizeView();expire();assert.equal(writes.at(-1).quality,'576');ack();
quality.autoForWindow({isTrusted:true},null);
resizeView();assert.equal(clock.size,0,'Phone reading opts out of automatic viewport updates');
click(up);ack();resizeView();assert.equal(clock.size,0);
win.diannowWindowActive=win.diannowWindowVideoActive=false;
assert.equal(clock.size,0);
// Verified target FPS belongs to this connection, independent of resolution and layout.
const adjustable={...modern,quietRate:true,quietFps:60};
env.api.reset();observe('480',adjustable);
assert(!rateBox.hidden&&!appRateBox.hidden);
const [,lowRate,midRate,defaultRate,highRate]=rateBox.children;
const [,appLow,appMid,appDefault,appHigh]=appRateBox.children;
assert.deepEqual(rateBox.children.slice(1).map(n=>n.textContent),['15','30','60','120']);
assert(defaultRate.disabled&&appDefault.disabled&&!highRate.disabled);
assert.equal(quality.targetFps(),60);
assert.equal(win.diannowWindowTargetFps(),60);
assert.match(detail.textContent,/实际帧率.*源屏.*网络/);
const entered=writes.length;
highRate.click({isTrusted:false});env.document.hidden=true;click(appHigh);env.document.hidden=false;
win.top={};click(appHigh);delete win.top;
env.inputHealth.ready=()=>false;click(highRate);env.inputHealth.ready=()=>true;
win.diannowLid={restricted:()=>true};click(appHigh);delete win.diannowLid;
assert.equal(writes.length,entered);
click(appHigh);click(highRate);
assert.equal(writes.length,entered+1);
const highRequest=writes.at(-1);
assert.deepEqual(highRequest,{type:'quietQuality',requestId:highRequest.requestId,quality:'480',fps:120});
assert.equal(quality.targetFps(),60);
assert.match(status.textContent,/正在请求 120/);
ack(highRequest,{fps:'120'});ack(highRequest,{fps:30});ack(highRequest,{fps:121});
assert.equal(quality.targetFps(),60);
ack(highRequest,{fps:120,quietRevision:20});
assert.equal(quality.targetFps(),120);assert(highRate.disabled&&appHigh.disabled);
observe('480',{...adjustable,quietFps:30,quietRevision:19});assert.equal(quality.targetFps(),120);
autoAt(375,750);assert.equal(writes.at(-1).fps,120);assert.equal(writes.at(-1).quality,'576');
ack(writes.at(-1),{fps:120,quietRevision:21});
click(midRate);assert.equal(writes.at(-1).quality,'576');ack(writes.at(-1),{fps:30,quietRevision:22});
assert.equal(quality.cap(),'576');assert.equal(quality.targetFps(),30);assert(appMid.disabled);
click(appUp);assert.equal(writes.at(-1).fps,30);ack(writes.at(-1),{fps:30});
assert.equal(quality.cap(),'1440');
click(appLow);ack();assert.equal(quality.targetFps(),15);assert(lowRate.disabled);
assert.deepEqual({...env.targetPixels()},logical);
click(down);ack();assert.equal(quality.cap(),'480');click(highRate);
const lostRate=writes.at(-1);expire();
assert.equal(writes.at(-1).fps,15,'Timed-out FPS increase revokes without repeating the upgrade');
assert.equal(writes.at(-1).quality,'480');ack(lostRate,{fps:120});ack();
assert.equal(quality.targetFps(),15);
click(appDefault);ack(writes.at(-1),{fps:60});assert.equal(quality.targetFps(),60);
click(highRate);ack(writes.at(-1),{fps:120});env.api.reset();env.control=channel();observe('480',adjustable);
assert.equal(quality.targetFps(),60);observe('480',{...adjustable,quietFps:999});
assert.equal(quality.targetFps(),60);observe('480',modern);
assert(rateBox.hidden&&appRateBox.hidden);assert.equal(quality.targetFps(),15);
// An automatic cap and a manual fit may have the same numeric tier.
env.api.reset();observe('480',{...modern,quietWindowPixels:true},{width:1024,height:768});
autoAt(1280,720);
assert.equal(writes.at(-1).quality,'1080');assert.equal(writes.at(-1).windowPixels,undefined);ack();
assert.match(detail.textContent,/受源屏限制/);
win.diannowWindowActive=win.diannowWindowVideoActive=true;
const beforeManual=writes.length;
click(fullHD);assert.equal(writes.length,beforeManual+1);
assert.equal(writes.at(-1).windowPixels,true);ack();
quality.windowSource({windowSize:[1080,1920],modeNote:'仅放大所选窗口，退出后还原'});
quality.videoFrame(480,720);
assert.match(appSizes.textContent,/源窗口 1080 × 1920 · 窗口实收 480 × 720/);
assert.match(detail.textContent,/还原/);
env.innerWidth=1280;env.innerHeight=720;click(auto);
assert.equal(writes.at(-1).quality,'1080');assert.equal(writes.at(-1).windowPixels,undefined);ack();
click(appUp);assert.equal(writes.at(-1).windowPixels,true);ack();
click(appDown);assert.equal(writes.at(-1).windowPixels,undefined);ack();
quality.windowSource(null);
assert.doesNotMatch(appSizes.textContent,/源窗口/);
win.diannowWindowActive=win.diannowWindowVideoActive=false;
assert(writes.every(({requestId},i)=>Number.isSafeInteger(requestId)&&requestId>(writes[i-1]?.requestId??0)));
console.log('Verified offline quiet quality controls, connection lifetime, explicit requests, ACKs and timeout fallback.');

// Regression for a separate render channel. An old frame may finish decoding
// after the ordered input channel has already confirmed a downgrade.
{
 const sceneCode=between(scene,'  // ACKs and tiles','  const watched=new WeakSet();');
 let revision=1,release,paint=[],acks=[],clears=0;
 const controls={readyState:'open',send:raw=>acks.push(JSON.parse(raw).seq)};
 const render={},canvas={width:0,height:0};
 const context={
  window:Object.assign(new EventTarget(),{diannowQuietQuality:{revision:()=>revision}}),
  token:'fixture',connection:controls,renderChannel:render,canvas,native:false,
  serial:0,size:null,selecting:false,nodes:new Map(),buttons:new Map(),widgets:{replaceChildren(){}},
  ctx:{clearRect(){clears++;},fillRect(){paint.push('flat');},drawImage(){paint.push('image');}},
  fit(){},status(){},info:{textContent:'fixture'},tileImage:()=>new Promise(resolve=>release=resolve),
 };
 vm.runInNewContext(sceneCode+'\nglobalThis.applyTile=apply',context);
 const packet=(seq,quietRevision,data='#112233')=>({window:'fixture',seq,quietRevision,
   size:quietRevision%2?[852,480]:[2560,1440],tiles:[[0,0,1,1,data]]});
 await context.applyTile(packet(1,1),render);
 const decoding=context.applyTile(packet(2,2,'slow'),render);
 revision=3;context.window.dispatchEvent(new Event('diannow-quiet-quality'));
 release({});await decoding;
 await context.applyTile(packet(3,2),render);
 await context.applyTile(packet(4,3),render);
 assert.deepEqual(acks,[1,2,3,4]);assert.deepEqual(paint,['flat','flat']);
 assert.equal(canvas.height,480);
 await context.applyTile(packet(5,4),render);const before=clears;
 revision=4;context.window.dispatchEvent(new Event('diannow-quiet-quality'));
 assert.equal(clears,before);assert.equal(canvas.height,1440);
 await context.applyTile(packet(6,3),render);await context.applyTile(packet(6,3),render);
 assert.deepEqual(acks,[1,2,3,4,5,6]);assert.equal(canvas.height,1440);
 console.log('Verified stale tiles are discarded and consumed exactly once, including async decode.');
}
