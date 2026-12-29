// Offline header test. No pairing, device access or live network needed.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

const source=readFileSync('wifi/glass.js','utf8');
const meterSource=source.match(/  function mountConnectionMeter\([\s\S]*?\n  \}/)?.[0];
assert(meterSource,'missing desktop connection meter');
const build=readFileSync('scripts/paired-wifi/build.py','utf8');
const report=build.match(/"""(function report\(next\)\{[\s\S]*?\n  \})"""/)?.[1];
assert(report);
assert.match(build,/if\(window\.desktopBoot\?\.awaitingFrame\|\|!\(wantsWindowVideo\(\)\?lastWindowPresentedFrame:lastPresentedFrame\)\)window\.desktopBoot\?\.stage\?\.\('visible-frame'\)/);
assert.match(build,/if\(age>=15000\)overlay\.textContent/);

const make=(tag,cls='',textContent='')=>({
  tag,cls,textContent,dataset:{},style:{},children:[],attrs:{},events:{},
  append(...nodes){this.children.push(...nodes);},
  setAttribute(key,value){this.attrs[key]=String(value);},
  getAttribute(key){return this.attrs[key]??null;},
  addEventListener(name,cb){this.events[name]=cb;}
});

function mount(early=[],legacy=false){
  const summary=make('div'),status=make('div','','正在连接电脑…');
  const overlay=make('div','','正在建立加密视频连接…'),screen=make('video');
  if(!legacy)screen.requestVideoFrameCallback=()=>{};
  const context={
    make,document:{hidden:false},window:{desktopBoot:{}},
    setTimeout(cb,ms){assert.equal(ms,550);context.finish=cb;return 1;},
    clearTimeout(){context.finish=null;},
    MutationObserver:class{constructor(fn){context.render=fn;}observe(){}},
  };
  vm.runInNewContext('let stage;\n'+report+'\n'+meterSource,context);
  for(const step of early)context.report(step);
  context.mountConnectionMeter(summary,status,overlay,screen);
  const [meter,ready]=summary.children;
  const progress=()=>Number(meter.attrs['aria-valuenow']);
  const change=(text,info='')=>{status.textContent=text;overlay.textContent=info;context.render();};
  return {context,status,screen,overlay,ready,meter,progress,change,step:context.report};
}
const ok='已连接 · 操作可用';
for(const paintFirst of [false,true]){
  const page=mount(['connecting','access-ready']);
  const {status,meter,overlay,step,change,context,ready,progress}=page;
  assert.equal(progress(),22);assert.equal(meter.hidden,false);
  assert.equal(status.dataset.compact,'true');assert.equal(overlay.dataset.compact,'true');
  step('video-requested');assert.equal(progress(),22,'ignore a previous session during reconnect');
  for(const [phase,value] of [['route-ready',36],['offer-created',48],['offer-sent',60],['answer-received',74],['connected',86]]){
    step(phase);assert.equal(progress(),value);
    assert.equal(meter.children[0].children[0].style.width,value+'%');
    assert.equal(meter.children[1].textContent,value+'%');
  }
  step('answer-received');assert.equal(progress(),86,'late stages cannot regress the meter');
  assert.match(meter.title,/确认操作通道/);
  step('video-requested');assert.equal(progress(),90);assert.match(meter.title,/等待首帧/);
  if(paintFirst)step('visible-frame');else change(ok);
  assert.equal(progress(),94);assert.equal(ready.hidden,true);assert.equal(status.dataset.ready,'false');
  step('video-recover');assert.equal(progress(),94);
  if(paintFirst)change(ok);else step('visible-frame');
  assert.equal(progress(),100);assert.equal(meter.hidden,false);
  context.finish();assert.equal(ready.hidden,false);assert.equal(ready.textContent,'已连接');
  assert.equal(meter.hidden,true);assert.equal(status.dataset.ready,'true');
  step('connection-error');change('连接失败，正在重试','TCP/TLS 中继未提供可用地址');
  assert.equal(overlay.dataset.compact,'true');assert.equal(progress(),0);assert.equal(ready.hidden,true);
  step('connecting');step('connected');change(ok);
  assert.equal(progress(),94,'reconnect needs its own first frame');
  change(ok,'轻点画面恢复播放');assert.equal(overlay.dataset.compact,'false');
  for(const message of ['等待设备授权','请输入连接密码','已断开 · 重新连接可恢复','页面无法启动']){
    change(message,'请确认');assert(meter.hidden);assert.equal(status.dataset.compact,'false');
    assert.equal(overlay.dataset.compact,'false');
  }
}
{
  const {step,change,progress,screen,context}=mount([],true);
  step('connected');change(ok);
  Object.assign(screen,{readyState:2,currentTime:1,srcObject:{},videoHeight:600,videoWidth:800,paused:true});
  screen.events.timeupdate();assert.equal(progress(),94);
  screen.paused=false;context.document.hidden=true;
  screen.events.timeupdate();assert.equal(progress(),94);
  context.document.hidden=false;
  screen.events.timeupdate();assert.equal(progress(),100);
}
{
  const {step,progress,meter,context,change,screen}=mount(['connecting','access-ready','route-ready']);
  let time=0,seq=0;
  const frames=new Map();
  context.window.performance={now:()=>time};
  context.window.requestAnimationFrame=cb=>{frames.set(++seq,cb);return seq};
  context.window.cancelAnimationFrame=id=>frames.delete(id);
  const tick=t=>{time=t;for(const [id,fn] of [...frames])if(frames.delete(id))fn(t);};
  step('offer-created');
  tick(95);
  const mid=parseInt(meter.children[1].textContent);
  assert(mid>36&&mid<48,'Percentage and fill must animate through intermediate values');
  tick(500);tick(7000);
  assert.equal(meter.children[1].textContent,'48%','Waiting must never invent progress');
  for(let i=0;i<3;i++){
    step('connection-error');step('connecting');step('access-ready');step('route-ready');
    assert.equal(progress(),48,'Retry on same outage cannot rewind 48 to 36');
    assert.match(meter.attrs['aria-valuetext'],/最远 48/);
  }
  step('offer-sent');step('answer-preparing');assert.equal(progress(),68);
  step('answer-received');step('connected');change(ok);tick(8000);
  assert.equal(progress(),94);
  step('visible-frame');tick(9000);assert.equal(progress(),100);
  assert.equal(meter.children[1].textContent,'100%');
  assert.equal(context.window.desktopBoot.awaitingFrame,false);
  step('connection-error');change('连接失败，正在重试');
  assert.equal(context.window.desktopBoot.awaitingFrame,true);
  assert.equal(progress(),0);
}

// Drive the actual built callbacks with a fake clock. No real session is opened.
{
  const html=readFileSync('wifi/index.html','utf8').replace(/\r\n/g,'\n');
  function part(a,b){const i=html.indexOf(a),j=html.indexOf(b,i+1);assert(i>=0&&j>i,a);return html.slice(i,j);}
  const sent=part('  function onSent(){','  const response=await api(\'/api/offer\'');
  const deadline=part('  function armDeadline(ms','  function startHandshake(answer)');
  const preparing=part('  function onAnswerPreparing(){','  const offerAbort=');
  const retry=part(' if(manualCheck)return;\n if(connecting){',' rememberDesktopStop(false);');
  const stages=[],resets=[];let timer,clock=5000;
  const env={current:()=>true,connecting:true,attemptConnected:false,connected:false,active:{},attemptUntil:0,
    pairingKey:{},intentional:false,manualCheck:false,missedAnswers:0,lastManualRetry:-Infinity,window:{desktopBoot:{stage:s=>stages.push(s)}},
    waitingForAnswer:false,offerDeadline:0,offerSent:false,budget:6800,connectionDeadline:0,Date:{now:()=>clock},performance:{now:()=>clock},clearTimeout(){},
    setTimeout:fn=>{timer=fn;return 1;},restartPending:reset=>resets.push(reset)};
  vm.createContext(env);vm.runInContext(deadline+sent+preparing+'\nfunction press(){'+retry+'}',env);
  function begin(){env.offerSent=false;env.armDeadline(6800);env.offerDeadline=env.attemptUntil;}
  begin();clock+=5500;env.onSent();assert.deepEqual(stages,['offer-sent']);
  assert.equal(env.attemptUntil-clock,6800);
  clock+=1000;env.onSent();assert.equal(env.attemptUntil-clock,5800);
  timer();
  begin();env.onSent();timer();
  assert.deepEqual(resets,[false,true],'two unacknowledged send deadlines must refresh signaling');
  begin();env.onSent();env.onAnswerPreparing();
  assert.equal(stages.at(-1),'answer-preparing');assert.equal(env.waitingForAnswer,false);
  assert.equal(env.missedAnswers,0);env.press();env.press();
  assert.deepEqual(resets,[false,true,true],'a deliberate click interrupts waiting only once');
  clock+=2000;env.current=()=>false;timer();env.pairingKey=null;env.press();
  assert.equal(resets.length,3,'stale timers and login prompts cannot initiate a restart');
}
console.log('PASS: progress, first presented frame + input confirmation, retries, prompts, older embedded browser.');
