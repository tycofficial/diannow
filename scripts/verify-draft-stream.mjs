import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {createContext,runInContext} from 'node:vm';

const source=readFileSync(new URL('./paired-wifi/viewer-typing.js',import.meta.url),'utf8');

function viewer(features=['textStreaming']){
 const sent=[],control={readyState:'open',bufferedAmount:0},timers=new Map();
 let timerId=0;
 const state={
  pendingTyping:null,inputId:0,typingMode:{value:'live'},typing:{value:''},sendTyping:{},
  control,pc:{},connected:true,stateChannel:{readyState:'open'},backendFeatures:features,
  reliableInputs:[],inputHealth:{ready:()=>true},window:{},composing:false,
  updateTypingMode(){},notice(){},resetInputQueue(){},motionQueue:null,
  send(event){sent.push(event);return true;},
  writeInput(channel,event){sent.push(event);return true;},
  setTimeout(callback,delay){timers.set(++timerId,{callback,delay});return timerId;},
  clearTimeout(id){timers.delete(id);},
 };
 const context=createContext(state);
 runInContext(source,context);
 const start=text=>{state.typing.value=text;state.sendTyping.onclick();};
 const ack=(index,error)=>state.typingAck({id:sent[index].id,error});
 const fire=delay=>{
  const timer=[...timers].find(([,item])=>item.delay===delay);
  assert(timer,'Expected timer at '+delay+' ms');
  timers.delete(timer[0]);timer[1].callback();
 };
 return {sent,state,control,start,ack,fire};
}

{
 const view=viewer();
 assert.equal(view.state.typingMode.value,'draft');
 const text='a'.repeat(63)+'😀'+'b'.repeat(62)+'\r\n'+'尾'.repeat(300);
 view.start(text);
 assert.equal(view.sent.length,2,'Send a bounded streaming window before any ACK');
 assert.equal(view.sent[0].text.length,63);
 assert.equal(view.sent[1].text.length,64);
 view.ack(1);
 assert.equal(view.sent.length,2,'An out-of-order ACK does not advance the prefix');
 view.ack(0);
 assert.equal(view.sent.length,4,'Confirmed chunks replenish the send window');
 assert(view.sent[2].text.startsWith('\r\n'));
 for(let i=2;i<view.sent.length;i++)view.ack(i);
 assert.equal(view.state.typing.value,'');
 assert.equal(view.state.typing.readOnly,false);
 assert.equal(view.sent.map(part=>part.text).join(''),text);
 let position=0;
 for(const part of view.sent){
  assert.equal(part.offset,position);
  position+=part.text.length;
  assert.equal(part.final,position===text.length);
 }
}

{
 const view=viewer(),text='前'.repeat(64)+'后'.repeat(260);
 view.start(text);
 view.ack(1,'Windows refused this chunk');
 assert.equal(view.sent.length,2);
 view.ack(0);
 assert.equal(view.state.typing.value,text.slice(64));
 assert.equal(view.sent.length,2,'A failed draft is never replayed');
}

{
 const view=viewer();
 view.control.bufferedAmount=8192;
 view.start('网'.repeat(512));
 assert.equal(view.sent.length,0);
 view.control.bufferedAmount=0;view.fire(30);
 assert.equal(view.sent.length,2);
 view.ack(0);
 view.state.discardPreviousInput();
 assert.equal(view.sent.at(-1).type,'dropPendingInput');
 view.ack(1);
 assert.equal(view.sent.length,4,'Refresh drops the remaining local queue');
 assert.equal(view.state.typing.value.length,512-64);
}

{
 const view=viewer([]);
 view.start('旧'.repeat(200));
 assert.equal(view.sent.length,1);
 assert.equal(view.sent[0].text.length,64);
 assert.equal(view.sent[0].draft,undefined);
 view.ack(0);
 assert.equal(view.sent.length,2);
 view.fire(8000);
 assert.equal(view.sent.length,2);
 assert.equal(view.state.typing.value.length,200-64);
}

{
 const view=viewer();
 let target='window-1';
 view.state.window.diannowWindowActive=true;
 view.state.window.diannowWindowTypingTarget=()=>target;
 view.start('窗'.repeat(256));
 assert.equal(view.sent.length,2);
 target='window-2';
 view.ack(0);
 assert.equal(view.sent.length,2,'A pending draft cannot jump to another app window');
}

console.log('Draft by default, bounded pipelining, UTF-16/CRLF, backpressure, failure, refresh and legacy paths verified.');
