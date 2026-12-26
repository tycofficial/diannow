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
assert.match(build,/if\(!\(wantsWindowVideo\(\)\?lastWindowPresentedFrame:lastPresentedFrame\)\)window\.desktopBoot\?\.stage\?\.\('visible-frame'\)/);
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
  for(const [phase,value] of [['route-ready',36],['offer-created',48],['offer-sent',60],['answer-received',74],['connected',86]]){
    step(phase);assert.equal(progress(),value);
    assert.equal(meter.children[0].children[0].style.width,value+'%');
    assert.equal(meter.children[1].textContent,value+'%');
  }
  step('answer-received');assert.equal(progress(),86,'late stages cannot regress the meter');
  if(paintFirst)step('visible-frame');else change(ok);
  assert.equal(progress(),94);assert.equal(ready.hidden,true);assert.equal(status.dataset.ready,'false');
  step('video-recover');assert.equal(progress(),94);
  if(paintFirst)change(ok);else step('visible-frame');
  assert.equal(progress(),100);assert.equal(meter.hidden,false);
  context.finish();assert.equal(ready.hidden,false);assert.equal(ready.textContent,'已连接');
  assert.equal(meter.hidden,true);assert.equal(status.dataset.ready,'true');
  step('connection-error');change('连接失败，正在重试','TCP/TLS 中继未提供可用地址');
  assert.equal(overlay.dataset.compact,'true');assert.equal(progress(),5);assert.equal(ready.hidden,true);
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
console.log('PASS: progress, first presented frame + input confirmation, retries, prompts, older embedded browser.');
