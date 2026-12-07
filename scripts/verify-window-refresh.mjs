import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source=fs.readFileSync(new URL('../wifi/window-scene.js',import.meta.url),'utf8');
const section=(start,end)=>source.slice(source.indexOf(start),source.indexOf(end,source.indexOf(start)));
const code=section('function status(', 'function fit(')+section('function mode(', 'function desktop(')+
  section('function setNativeSize(', "  video.addEventListener('resize'");

function fixture({capable=true,native=true,hasFrameCallback=true}={}){
  const calls=[],timers=new Map(),ch={},noop=()=>{};let now=100,callback,nextTimer=0;
  const e={token:'current',connection:ch,native,refreshAvailable:capable,refreshPending:null,mutation:1,selecting:false,
    clearTimeout:id=>timers.delete(id),setTimeout:(fn,delay)=>{const id=++nextTimer;timers.set(id,{fn,delay});return id;},
    performance:{now:()=>now},window:{diannowAppChannel:()=>ch,diannowSetWindowView:noop,diannowUpdateWindowPointerMode:noop},$:()=>null,cursor:{},
    document:{body:{classList:{toggle:noop}}},refresh:{},info:{},back:{},zoom:{},viewport:{},canvas:{},widgets:{},workspace:'',workspaceHint:{},
    size:[1508,1080],selected:{name:'Codex'},video:{setAttribute:noop},fit:noop,confirmWindowQuality:noop,
    ui:{closePanel:noop,request:(type,data)=>new Promise(resolve=>{calls.push({type,data,resolve});})}};
  if(hasFrameCallback)e.video.requestVideoFrameCallback=fn=>{callback=fn;return 1;};
  vm.createContext(e);vm.runInContext(code,e);e.mode(true);
  if(native&&hasFrameCallback)e.showNative({size:e.size},e.mutation,e.size);
  return {e,calls,timers,frame:(time,metadata={width:1508,height:1080})=>{now=Math.max(now,time);callback(time,metadata);}};
}

for(const options of [{capable:false},{native:false}]){
  const {e,calls}=fixture(options);
  assert.equal(e.refresh.hidden,true);
  await e.refresh.onclick();
  assert.equal(calls.length,0);
}
{
  const {e,calls,timers,frame}=fixture();
  const awaiting=e.refresh.onclick();
  await e.refresh.onclick();
  assert.equal(calls.length,1);
  assert.equal(calls[0].type,'winRefresh');
  assert.equal(calls[0].data.window,'current');
  frame(99);
  calls[0].resolve({ok:true});await awaiting;
  assert.equal(e.refresh.disabled,true);
  assert.equal(e.info.textContent,'正在刷新窗口画面…');
  frame(101,{width:0,height:0});
  assert.equal(e.refresh.disabled,true);
  frame(102);
  assert.equal(e.info.textContent,'已收到新的窗口画面');
  assert.equal(e.refresh.disabled,false);
  assert.equal(timers.size,1);
  const [restore]=timers.values();
  assert.equal(restore.delay,2600);restore.fn();
  assert.match(e.info.textContent,/1508 × 1080/);
}
{
  const {e,calls,frame}=fixture();
  const awaiting=e.refresh.onclick();
  frame(102);
  assert.equal(e.refresh.disabled,true);
  calls[0].resolve({ok:true});await awaiting;
  assert.equal(e.info.textContent,'已收到新的窗口画面');
}
{
  const {e,calls,timers}=fixture();
  const awaiting=e.refresh.onclick();
  calls[0].resolve({ok:true});await awaiting;
  const [deadline]=timers.values();
  assert.equal(deadline.delay,4000);deadline.fn();
  assert.equal(e.refresh.disabled,false);
  assert.equal(e.info.textContent,'已请求刷新，暂未收到新的窗口画面');
}
{
  const {e,calls}=fixture({hasFrameCallback:false});
  const old=e.refresh.onclick();
  e.clearRefresh();e.token='replacement';
  const current=e.refresh.onclick();
  calls[0].resolve({ok:true});await old;
  assert.equal(e.refresh.disabled,true);
  assert.equal(calls[1].data.window,'replacement');
  calls[1].resolve({ok:true});await current;
  assert.equal(e.info.textContent,'电脑已提交窗口画面刷新');
}
console.log('Verified native-window refresh negotiation, backpressure, frame evidence, timeout and replaced windows.');
