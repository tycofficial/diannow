import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source=fs.readFileSync(new URL('../wifi/window-scene.js',import.meta.url),'utf8');
const styles=fs.readFileSync(new URL('../wifi/glass.css',import.meta.url),'utf8');
const section=(start,end)=>source.slice(source.indexOf(start),source.indexOf(end,source.indexOf(start)));
const code=section('function windowStatus(', 'function clearRefresh(')+
  section('function placeWindowPicture(', '  new ResizeObserver(')+section('function point(', 'function hideCandidate(')+
  section('function setNativeSize(', 'function showNative(');
const near=(actual,expected)=>assert.ok(Math.abs(actual-expected)<1e-8,actual+' ≠ '+expected);
const bounds={x:83,y:167,left:83,top:167,width:795,height:1090};
const timers=new Map(),sent=[],labels=[],notices=[];
const saved=new Map();
let panel=false,sequence=0,closed=0,now=0;
const runTimers=()=>{
  for(const [id,{callback}] of [...timers]){timers.delete(id);callback();}
};
const drain=async()=>{for(let i=0;i<8;i++)await Promise.resolve();};
const paper={style:{},getBoundingClientRect(){
  const scale=Number(this.style.transform.match(/^scale\(([^,()]+)\)$/)?.[1]);
  return {x:bounds.x+parseFloat(this.style.left),y:bounds.y+parseFloat(this.style.top),
    left:bounds.x+parseFloat(this.style.left),top:bounds.y+parseFloat(this.style.top),
    width:parseFloat(this.style.width)*scale,height:parseFloat(this.style.height)*scale};
}};
const env={paper,size:[1508,1080],native:true,fill:false,viewport:{getBoundingClientRect:()=>bounds},
  main:{getBoundingClientRect:()=>bounds,closest:selector=>selector==='.with-panel'&&panel},
  window:{devicePixelRatio:2,diannowNotice:message=>notices.push(message)},document:{hidden:false},performance:{now:()=>now},
  paintCursor(){},fitCandidate(){},selecting:false,token:'window-a',layoutSignature:'',resizeTimer:0,
  lastFullViewportPixels:null,fitFlight:null,fitOwner:false,correctionTimer:0,correctedFit:null,
  quality:{value:'hd'},qualityKey:'diannow.window-quality',
  autoQuality:'4k',congestedSamples:0,healthySince:null,lastQualitySample:null,qualityNotice:null,encodeOverloaded2k:false,qualitySamplesAfter:0,
  sessionStorage:{setItem:(key,value)=>saved.set(key,value)},
  ui:{closePanel(){panel=false;closed++;},
    request:async(type,event)=>{sent.push({type,event});return {monitor:'virtual',monitorSize:[2160,3840],targetFps:60};}},
  selected:{name:'Codex'},status:message=>labels.push(message),workspace:'',workspaceHint:{},refreshPending:null,
  setTimeout:(callback,delay)=>{const id=++sequence;timers.set(id,{callback,delay});return id;},clearTimeout:id=>timers.delete(id)};
vm.createContext(env);vm.runInContext(code,env);
assert.match(styles,/#glassScreen #screen\{[^}]*object-fit:contain/);
assert.doesNotMatch(styles,/\.window-view\.window-video #glassScreen>#screen\{[^}]*object-fit:fill/);

env.fit();
let painted=paper.getBoundingClientRect();
near(painted.x,83);near(painted.y,167+(bounds.height-painted.height)/2);
near(painted.width,bounds.width);near(painted.width/painted.height,1508/1080);
const center=env.point({clientX:painted.x+painted.width/2,clientY:painted.y+painted.height/2});
near(center.x,.5);near(center.y,.5);
assert.equal(env.point({clientX:painted.x+20,clientY:painted.y-5}),null,'The upper gutter cannot click the Windows window');
const drag=env.point({clientX:painted.x+painted.width*1.1,clientY:painted.y-5},true);
near(drag.x,1);near(drag.y,0);

env.setNativeSize(786,1080);
painted=paper.getBoundingClientRect();
near(painted.width/painted.height,786/1080);
assert.ok(painted.height>bounds.height*.99,'The native portrait aspect fills the iPad area');
env.setNativeSize(786,1080);
assert.deepEqual(labels,['Codex · 786 × 1080']);
env.window.diannowMode={clientKind:'phone'};
env.window.diannowMediaLayout={rect(box,w,h){
  const scale=Math.max(box.width/w,box.height/h);
  return {left:box.x+(box.width-w*scale)/2,top:box.y+(box.height-h*scale)/2,width:w*scale,height:h*scale};
}};
assert.equal(env.targetPixels().phone,true);
for(const [width,height] of [[293,720],[704,300]]){
  bounds.width=width;bounds.height=height;env.fit();
  const r=paper.getBoundingClientRect();
  assert.ok(r.width>=width-1e-8&&r.height>=height-1e-8,'Phone app fills both screen dimensions');
  near(r.width/r.height,786/1080);
  const displayed={x:bounds.x+width*.8,y:bounds.y+height*.8};
  const remote=env.point({clientX:displayed.x,clientY:displayed.y});
  near(r.x+remote.x*r.width,displayed.x);
  near(r.y+remote.y*r.height,displayed.y);
}
env.window.diannowMode={clientKind:'iPad'};
bounds.width=817;bounds.height=837;
env.setNativeSize(2300,1000);
const mismatched=paper.getBoundingClientRect();
assert.ok(mismatched.width>bounds.width&&mismatched.height>=bounds.height,
  'An iPad with an old landscape source immediately fills the screen and can pan to its edges');
assert.equal(env.targetPixels().phone,false);
assert.equal(env.targetPixels().matchAspect,true,'The iPad requests aspect-matched native layout');
env.setNativeSize(1634,1674);
const fitted=paper.getBoundingClientRect();
near(fitted.left,bounds.left);near(fitted.top,bounds.top);
near(fitted.width,bounds.width);near(fitted.height,bounds.height);
const pointAfterFit=env.point({clientX:bounds.left+bounds.width*.82,clientY:bounds.top+bounds.height*.15});
near(pointAfterFit.x,.82);near(pointAfterFit.y,.15);
delete env.window.diannowMediaLayout;
delete env.window.diannowMode;
bounds.width=795;bounds.height=1090;
env.setNativeSize(786,1080);
env.targetPixels();

env.requestFit();
assert.equal(timers.size,1);
bounds.height=700;panel=true;env.fit();env.requestFit();
assert.equal(timers.size,0,'Opening a local panel cancels pending host resize');
near(paper.getBoundingClientRect().height,700);
assert.equal(env.targetPixels().height,2180,'A local panel must not change the target used by a reopened app');
panel=false;bounds.width=1024;bounds.height=475;env.fit();env.requestFit();
runTimers();
assert.equal(sent.length,1);
assert.equal(sent[0].type,'winFit');assert.equal(sent[0].event.window,'window-a');
assert.equal(sent[0].event.width,2048);assert.equal(sent[0].event.height,950);
assert.equal(sent[0].event.quality,'hd');
await drain();
assert.equal(env.workspaceHint.textContent,'独立屏 · 2160 × 3840 · 目标 60 fps');
assert.equal(env.workspaceHint.hidden,false);
assert.equal(labels.at(-1),'Codex · 786 × 1080 · 独立屏');
env.updateWorkspace({monitor:'unknown',monitorSize:[720,1280],targetFps:60});
assert.equal(env.workspaceHint.hidden,true);
assert.equal(labels.at(-1),'Codex · 786 × 1080');
env.updateWorkspace({monitor:'desktop',monitorSize:[0,Infinity],targetFps:59.94});
assert.equal(env.workspaceHint.textContent,'主屏 · 目标 60 fps');
env.requestFit();
runTimers();
assert.equal(sent.length,1,'An unchanged layout does not resize Windows again');
panel=true;
env.quality.value='4k';env.quality.onchange();
assert.equal(closed,1,'Changing quality closes the local picker before measuring');
assert.equal(saved.get('diannow.window-quality'),'4k');
runTimers();await drain();
assert.equal(sent.length,2,'Changing quality requests a fit even at unchanged geometry');
assert.equal(sent[1].event.quality,'4k');
assert.equal(sent[1].event.width,2048);assert.equal(sent[1].event.height,950);
env.quality.value='hd';env.quality.onchange();
runTimers();await drain();
assert.equal(sent[2].event.quality,'hd');
assert.equal(saved.get('diannow.window-quality'),'hd');

const optionSetup=section("const quality=make('select')","  renderLabel.append(");
for(const [savedValue,expected] of [[null,'auto'],['unexpected','auto'],['hd','hd'],['2k','2k'],['4k','4k']]){
  const initial={rendering:{append(){}},make:()=>({append(){}}),sessionStorage:{getItem:()=>savedValue}};
  vm.createContext(initial);vm.runInContext(optionSetup,initial);
  assert.equal(vm.runInContext('quality.value',initial),expected);
}
const selection=section('async function select(', '  back.onclick=');
assert.match(selection,/const pixels=targetPixels\(\)/);
assert.match(selection,/const options=\{[^}]*\.\.\.pixels\}/);
assert.match(selection,/ui\.request\('winSelect',options\)/);
const settle=async()=>{
  runTimers();await drain();
};
const samples=(report,times)=>{
  for(let i=0;i<times;i++){now+=1000;env.window.diannowWindowQualitySample(report);}
};
const buffered={videoReceivedDelta:24,bufferMs:300};
const smooth={videoReceivedDelta:24,bufferMs:30};
samples(buffered,8);await settle();
assert.equal(sent.length,3,'Manual HD ignores adaptive samples');
env.size=[2560,1440];
env.quality.value='auto';env.quality.onchange();await settle();
assert.equal(sent.at(-1).event.quality,'2k','Automatic starts at fluid 2K');
samples(buffered,2);samples({fps:0,bufferMs:300,videoReceivedDelta:0},1);
samples({fps:0},5);await settle();
assert.equal(sent.length,4,'Idle or partially congested samples cannot reduce image quality');
env.document.hidden=true;samples(buffered,5);env.document.hidden=false;
samples(buffered,2);await settle();
assert.equal(sent.length,4);
samples({lossDelta:6,videoFreezeDelta:1},1);await settle();
assert.equal(sent.at(-1).event.quality,'hd');
assert.equal(notices.length,0,'A host acknowledgement alone cannot confirm the decoded quality');
env.setNativeSize(1520,1080);now+=1800;await settle();
assert.match(notices.at(-1),/1080P/);
samples(smooth,9);samples(buffered,1);samples(smooth,12);await settle();
assert.equal(sent.length,5,'A brief healthy spell cannot immediately restore 2K');
samples(smooth,1);await settle();
assert.equal(sent.at(-1).event.quality,'2k');
assert.match(notices.at(-1),/1080P/,'Keep the previous notice until the new frame');
env.setNativeSize(2560,1440);await settle();
assert.match(notices.at(-1),/2K/);
{
  Object.assign(bounds,{x:71,y:166,width:818,height:1092});
  env.size=[2156,2186];env.layoutSignature='';env.fitOwner=true;
  const requests=[];
  env.ui.request=(type,event)=>new Promise(resolve=>requests.push({type,event,resolve}));
  env.fit();
  const visible=paper.getBoundingClientRect();
  near(visible.width,818);
  near(visible.height,818*2186/2156);
  near(visible.y,166+(1092-visible.height)/2);
  env.requestFit();await settle();
  assert.equal(requests.length,1);
  assert.equal(requests[0].event.width,1636);assert.equal(requests[0].event.height,2184);

  Object.assign(bounds,{width:1092,height:818});
  env.requestFit();await settle();
  assert.equal(requests.length,1,'A rotation waits for the previous Windows fit');
  Object.assign(bounds,{width:1180,height:860});
  env.requestFit();await settle();
  requests[0].resolve({monitor:'virtual',fitOwner:true});await drain();
  await settle();
  assert.equal(requests.length,2);
  assert.equal(requests[1].event.width,2360);assert.equal(requests[1].event.height,1720);

  env.size=[1650,1200];
  requests[1].resolve({monitor:'virtual',fitOwner:true});await drain();
  assert.equal(timers.size,0);
  env.setNativeSize(2156,2186);
  assert.equal(timers.size,1);
  assert.equal(timers.values().next().value.delay,1000);
  await settle();
  assert.equal(requests.length,2);
  await settle();
  assert.equal(requests.length,3,'One attempt corrects a sustained aspect drift in the unchanged viewport');
  assert.equal(requests[2].event.width,2360);assert.equal(requests[2].event.height,1720);
  requests[2].resolve({monitor:'virtual',fitOwner:true});await drain();
  env.setNativeSize(2134,2174);env.fit();await settle();
  assert.equal(requests.length,3,'A persistent mismatch cannot produce a resize loop');
  env.fitOwner=false;env.correctedFit=null;env.fit();await settle();
  assert.equal(requests.length,3,'A second or older viewer cannot correct the shared Windows layout');
}

Object.assign(bounds,{width:3,height:11});
env.size=[786,1080];env.fit();painted=paper.getBoundingClientRect();
near(painted.width,3);near(painted.width/painted.height,786/1080);
env.native=false;env.size=[300,200];Object.assign(bounds,{width:800,height:800});
env.fit();near(paper.getBoundingClientRect().width,300);
env.fill=true;env.fit();near(paper.getBoundingClientRect().width,800);

{
  const checkpoints=[],ends=[];
  let blocked=false,confirm;
  const scroll={token:'window-a',scrollTimer:null,scrollEndTimer:0,scrollTotal:0,scrollSequence:0,
    scrollCommit:null,scrollTail:null,scrollBusy:false,pendingScroll:null,lastScrollSent:-Infinity,
    performance:env.performance,setTimeout:env.setTimeout,clearTimeout:env.clearTimeout,
    window:{diannowWindowScrollV2:()=>true,diannowWindowMotion:event=>{
      if(blocked)return false;checkpoints.push(event);return true;
    }},act:event=>new Promise(resolve=>{ends.push(event);confirm=resolve;})};
  vm.createContext(scroll);vm.runInContext(section('function scheduleScroll(', "  viewport.addEventListener('pointerdown'"),scroll);
  const p={x:.5,y:.5};
  scroll.scheduleScroll(p,8);
  assert.equal(checkpoints[0].total,8,'The first movement is independent of the paint schedule');
  blocked=true;
  now+=12;scroll.scheduleScroll(p,11);scroll.scheduleScroll(p,10);
  assert.equal(checkpoints.length,1);
  blocked=false;
  const retry=timers.get(scroll.scrollTimer);timers.delete(scroll.scrollTimer);now+=12;retry.callback();
  assert.equal(checkpoints.at(-1).total,29,'Backpressure collapses movement into the newest total');
  scroll.finishScroll();assert.equal(ends[0].total,29);
  now+=12;scroll.scheduleScroll(p,9);scroll.finishScroll();assert.equal(ends.length,1);
  confirm();await drain();assert.equal(ends[1].total,38,'A new gesture keeps its final checkpoint behind one in-flight receipt');
  now+=12;scroll.scheduleScroll(p,12);scroll.finishScroll();now+=300;
  confirm();await drain();assert.equal(ends.length,2,'An expired scroll tail is dropped instead of replayed');
}
console.log('Verified coherent window fit, adaptive quality and bounded cumulative scroll.');
