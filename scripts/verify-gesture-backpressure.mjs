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
