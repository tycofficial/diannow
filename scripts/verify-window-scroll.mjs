import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import {TrackpadGestures} from '../web/gestures.mjs';

// Exercise the generated channel selection and both real window gesture
// handlers with a stopped pointer channel and a delayed reliable reply.
const read=name=>readFileSync(new URL('../'+name,import.meta.url),'utf8');
const section=(source,from,to)=>{
  const start=source.indexOf(from),end=source.indexOf(to,start);
  assert(start>=0&&end>start,from);
  return source.slice(start,end);
};
const scene=read('wifi/window-scene.js'),page=read('wifi/index.html');
const listeners={},timers=new Map(),fast=[],reliable=[],confirm=[];
let tick=0,timer=0,reads=0,healthy=true;
const rect={left:40,top:60,width:400,height:600};
const control={readyState:'open',bufferedAmount:0},motion={...control};
const viewport={addEventListener:(name,fn)=>{listeners[name]=fn;},setPointerCapture(){}};
const window={addEventListener(){},diannowWindowScrollV2:()=>true,diannowAppChannel:()=>control};
const padGestures=new TrackpadGestures({emit:e=>window.diannowWindowInput(e),clock:()=>tick});
const env={window,control,motion,padGestures,relativeMode:false,relativeSurface:null,
  inputHealth:{ready:ch=>ch===motion&&healthy},
  wantsWindowVideo:()=>true,
  windowStallGuard:{noteInteraction(){}},
  writeInput(ch,event){assert.equal(ch,motion);fast.push(event);return true;},
  act(event){reliable.push(event);return new Promise(resolve=>confirm.push(resolve));},
  performance:{now:()=>tick},
  setTimeout(fn,delay){timers.set(++timer,{fn,at:tick+delay});return timer;},
  clearTimeout(id){timers.delete(id);},
  viewport,document:{activeElement:viewport},paper:{getBoundingClientRect(){reads++;return rect;}},
  native:true,token:'a',targetPoint:null,touches:new Map(),cachedPaperRect:rect,
  paintCursor(p){env.cursorPoint=p;},cursorPoint:{x:.5,y:.5},selecting:false};
vm.runInNewContext(
  section(page,'window.diannowWindowMotion=','let cameraSlot=')+
  section(page,'function usePadSurface(','window.diannowReleaseWindowPad=')+
  section(scene,'let pendingScroll=','let native=')+
  section(scene,'function point(','function hideCandidate(')+
  section(scene,'function scheduleScroll(',"  viewport.addEventListener('keydown'"),env);
function advance(ms){
  tick+=ms;
  for(const [id,{fn,at}] of [...timers])if(timers.has(id)&&at<=tick){timers.delete(id);fn();}
}
function touch(phase,y,id=1){
  const type='pointer'+phase;
  listeners[type]({type,clientX:240,clientY:y,timeStamp:tick,pointerId:id,pointerType:'touch',
    isPrimary:id===1,button:0,preventDefault(){},target:{closest:()=>false}});
}
async function acknowledge(){confirm.shift()();await Promise.resolve();await Promise.resolve();}

touch('down',120);
for(let i=0;i<120;i++){advance(8);touch('move',126+i);}
assert.equal(reads,1,'Only the initial touch needs a live geometry lookup');
assert.equal(fast.length,120,'Healthy direct scroll does not wait for a timer or an ACK');
assert.equal(fast[0].total,18);assert.equal(fast.at(-1).total,375);
// Simulate a silent pointer blackhole while "send" still succeeds. With a
// delayed control reply there must still be a checkpoint well before lift.
assert.equal(reliable.length,1);
assert.equal(reliable[0].total,fast[15].total);
assert(reliable[0].seq>fast[15].seq);
touch('up',245);await acknowledge();
assert.equal(reliable.at(-1).total,375);await acknowledge();
reliable.shift();

healthy=false;env.relativeMode=true;
touch('down',120);touch('down',120,2);touch('move',128);
assert.equal(fast.length,120,'An open channel without returning probes cannot carry scroll');
assert.equal(reliable.at(-1).total,387,'The first trackpad movement reaches control before lift');
for(let i=1;i<=8;i++){advance(8);touch('move',120+i,2);}
assert.equal(reliable.length,2,'Hold a single reliable request while its ACK is delayed');
await acknowledge();advance(12);
assert.equal(reliable.at(-1).total,399,'The next checkpoint includes every coalesced sample');
healthy=true;touch('move',132);
assert.equal(fast.at(-1).total,405,'Fast delivery resumes even with a pending fallback');
assert(fast.at(-1).seq>reliable.at(-1).seq);
touch('up',132);touch('up',128,2);await acknowledge();
assert.equal(reliable.at(-1).total,405);await acknowledge();

motion.bufferedAmount=512;control.bufferedAmount=512;
for(let i=0;i<20;i++)listeners.wheel({clientX:240,clientY:120,deltaY:.25,deltaMode:0,preventDefault(){}});
assert.equal(reliable.length,4);assert.equal(fast.length,121);
control.bufferedAmount=0;advance(12);
assert.equal(reliable.at(-1).total,400,'A congested pointer lane retains fractional wheel movement');
await acknowledge();advance(100);
assert.equal(reliable.length,5,'The fallback already covered the tail');
assert.equal(timers.size,0);
motion.bufferedAmount=0;
const base=reliable.length;
for(let i=0;i<120;i++){
  advance(8);
  listeners.wheel({clientX:240,clientY:120,deltaY:1,deltaMode:0,preventDefault(){}});
  if(confirm.length)await acknowledge();
}
assert.equal(reliable.length-base,7,'Healthy writes checkpoint every 120 ms without waiting for lift');
advance(36);assert.equal(reliable.at(-1).total,280);await acknowledge();
assert.equal(confirm.length,0);assert.equal(timers.size,0);
console.log('Verified direct window touch, trackpad fallback, recovery and fractional wheel backpressure.');
