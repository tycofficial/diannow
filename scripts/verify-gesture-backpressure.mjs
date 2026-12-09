import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

const html=readFileSync('wifi/index.html','utf8');
const start=html.indexOf('function send(event,fast=false');
const source=html.slice(start,html.indexOf('\nfunction release()',start));
const control={readyState:'open',bufferedAmount:0},motion={readyState:'open',bufferedAmount:0};
const output=[],receipts={};
const env={window:{},performance:{now:()=>100},control,motion,inputId:0,moveSequence:0,lastMotionSample:-Infinity,
  sessionStates:{accepts:()=>false},backendFeatures:['relativePointer'],reliableInputs:[],flushInputQueue(){},paintCursor(){},
  cursorMovedAt:0,Date,document:{},sourceWidth:1920,sourceHeight:1080,remoteCursorPoint:{x:0,y:0}};
vm.createContext(env);
vm.runInContext(readFileSync('wifi/input-health.js','utf8'),env);
env.inputHealth=env.window.diannowInputHealth;
env.touchTiming=env.inputHealth.actionTiming();
env.gestureReceipts=env.inputHealth.gestureReceipts();
env.writeInput=(ch,e)=>{output.push({...e});env.gestureReceipts.sent(ch,e);return true;};
vm.runInContext(source,env);
for(let i=0;i<1200;i++){env.send({type:'wheel',delta:1});env.send({type:'move',x:i/1200,y:0},true);}
assert.equal(output.filter(e=>e.type==='wheel').length,2);
assert.equal(output.filter(e=>e.type==='move').length,1);
assert(env.send({type:'button',button:0,down:false,x:.98,y:.25}));
assert.equal(output.length,4);
for(const e of output)env.gestureReceipts.ack(control,{id:e.id});
assert(env.send({type:'move',x:1,y:0},true));
assert(env.send({type:'wheel',delta:40}));
assert.equal(output.at(-2).x,1);
const position=output.at(-2);
assert.equal(env.send({type:'move',x:.5,y:0},true),false,'One reliable fallback position is still outstanding');
env.gestureReceipts.ack(control,{type:'inputSuperseded',id:position.id,superseded:true});
assert(env.send({type:'move',x:.7,y:0},true),'A retired fallback position frees its credit without acknowledging execution');
console.log('1,200 scroll updates and 1,200 fallback positions without ACKs admitted 2 scrolls and 1 position. Release crossed the bounded backlog; the next sample resumed on ACK.');

const sent=[];
const pendingTimers=new Map();
let now=0,timerNumber=0,blockFast=false,fastReady=true;
const wheelControl={readyState:'open',bufferedAmount:0};
const wheelMotion={readyState:'open',bufferedAmount:0};
const wheelReceipts=env.inputHealth.gestureReceipts();
const surface={setAttribute(){},addEventListener(){}};
const wheelEnv={
 window:{addEventListener(){}},document:{getElementById:()=>surface,addEventListener(){}},
 ResizeObserver:class {observe(){}},performance:{now:()=>now},
 setTimeout(fn,delay){const id=++timerNumber;pendingTimers.set(id,{fn,at:now+delay});return id;},
 clearTimeout(id){pendingTimers.delete(id);},
 control:wheelControl,motion:wheelMotion,gestureReceipts:wheelReceipts,reliableInputs:[],
 connected:true,backendFeatures:['wheelStream'],inputId:0,pendingWheel:null,pendingMove:null,
 motionQueue:{flush(){}},inputHealth:{ready:()=>fastReady,rtt:()=>12},
 writeInput(channel,event){
  if(channel===wheelMotion&&blockFast)return false;
  sent.push({channel,event:{...event},at:now});
  wheelReceipts.sent(channel,event);return true;
 },
 send(event){sent.push({channel:'legacy',event:{...event},at:now});return true;}
};
function advance(milliseconds){
 const end=now+milliseconds;
 for(;;){
  const next=[...pendingTimers].filter(([,task])=>task.at<=end).sort((a,b)=>a[1].at-b[1].at)[0];
  if(!next)break;
  const [id,{fn,at}]=next;pendingTimers.delete(id);now=at;fn();
 }
 now=end;
}
vm.runInNewContext(readFileSync('scripts/paired-wifi/viewer-pointer.js','utf8'),wheelEnv);
function wheel(delta){wheelEnv.queueWheel({type:'wheel',delta,x:.4,y:.5});wheelEnv.scheduleMotion();}
blockFast=true;wheel(40);
assert.equal(sent.length,0);
blockFast=false;wheelEnv.flushMotion();
assert.deepEqual(sent.map(({event,at})=>[event.seq,event.total,at]),[[1,40,0]],'Fast retry dispatches the original distance immediately');
advance(10);wheel(20);
assert.deepEqual(sent.map(({event,at})=>[event.seq,event.total,at]),[[1,40,0],[2,60,10]]);
advance(35);
assert.equal(sent.at(-1).channel,wheelControl);
assert.deepEqual([sent.at(-1).event.seq,sent.at(-1).event.total],[3,60],'Reliable tail recovers a lost final cumulative sample');
const checkpoint=sent.at(-1).event;
assert.equal(checkpoint.checkpoint,true);
fastReady=false;wheel(-14);advance(15);wheel(-6);
assert.equal(sent.length,3,'A congested ordered stream has at most one cumulative checkpoint in flight');
wheelReceipts.ack(wheelControl,{id:checkpoint.id});wheelEnv.flushMotion();
assert.equal(sent.at(-1).event.total,40,'Fallback carries cumulative distance without double applying previous wheel events');
assert.equal(sent.at(-1).channel,wheelControl);
wheelReceipts.ack(wheelControl,{id:sent.at(-1).event.id});
fastReady=true;wheel(10);wheelEnv.reliableInputs.push({type:'key'});
advance(270);
assert.equal(sent.length,5,'A blocked ordered stream drops an expired checkpoint rather than replaying stale input');
wheelEnv.reliableInputs.length=0;wheel(10);wheelEnv.window.diannowDiscardWheelTail();advance(100);
assert.equal(sent.length,6,'Releasing controls cancels a pending wheel checkpoint');
wheelEnv.window.diannowWindowActive=true;wheel(20);
assert.equal(sent.at(-1).channel,'legacy','A scroll inside application mode retains its dedicated window route');
console.log('Desktop wheel sends immediately on a 12 ms probe, heals a lost final packet, and bounds queued checkpoints.');
