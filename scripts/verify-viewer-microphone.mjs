import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

const source=readFileSync(new URL('./paired-wifi/viewer-microphone.js',import.meta.url),'utf8');
const mode={value:'speech'},button={dataset:{},setAttribute(){}},info={};
const nodes={microphone:button,micMode:mode,micInfo:info};
const events=[];
const constructors=[];
const gain={value:0};
let now=100,nextTimer=0,permission,attach;
const timers=new Set();
const input={readyState:'live',muted:false,addEventListener(){}};
const output={contentHint:''};
const inputStream={getAudioTracks:()=>[input]},outputStream={getAudioTracks:()=>[output]};
const node=()=>({connect(target){return target;}});
const audioClass=class{
 constructor(){this.state='running';constructors.push(this);}
 resume(){return new Promise(()=>{});}
 createMediaStreamSource(){return node();}
 createBiquadFilter(){return {...node(),frequency:{},Q:{}};}
 createGain(){return {...node(),gain};}
 createDynamicsCompressor(){return {...node(),threshold:{},knee:{},ratio:{},attack:{},release:{}};}
 createMediaStreamDestination(){return {stream:outputStream};}
 close(){this.state='closed';return Promise.resolve();}
};
const env=vm.createContext({
 document:{getElementById:id=>nodes[id]},localStorage:{getItem(){return null;},setItem(){}},
 window:{AudioContext:audioClass},performance:{now:()=>now},
 navigator:{mediaDevices:{getUserMedia(options){
   assert.equal(options.audio.autoGainControl,true);
   assert.equal(options.audio.noiseSuppression,true);
   return new Promise(resolve=>{permission=resolve;});
 }}},
 microphoneSender:{replaceTrack(track){
   events.push(track===null?'detach':'attach');
   if(track===null)return Promise.resolve();
   assert.equal(track,output);
   return new Promise(resolve=>{attach=resolve;});
 }},
 pc:{addEventListener(){},removeEventListener(){}},connected:true,microphoneReady:true,
 microphoneGeneration:0,microphoneStream:null,microphoneBusy:false,
 send(event){events.push(event.type==='ping'?'probe':event.enabled?'open-host':'close-host');return true;},
 stopMicrophoneTracks(stream){if(stream)events.push('stop');},
 setTimeout(){const id=++nextTimer;timers.add(id);return id;},clearTimeout:id=>timers.delete(id)
});
const flush=()=>new Promise(resolve=>setImmediate(resolve));
const feedback=(time,receiving)=>env.micFeedback({time,microphoneReceiving:receiving});
vm.runInContext(source,env);
button.onclick();
assert.equal(button.dataset.state,'waiting');
assert.deepEqual(events,[]);
permission(inputStream);await flush();
assert.deepEqual(events,['open-host','attach'],'Host opens before the track attach resolves');
assert(gain.value>1&&output.contentHint==='speech');
assert.equal(button.dataset.state,'starting');
attach();await flush();
assert.equal(button.dataset.state,'sending');
assert.equal(events.at(-1),'probe');
feedback(99,true);assert.equal(button.dataset.state,'sending');
feedback(100,false);assert.equal(button.dataset.state,'sending');
now=160;feedback(160,true);assert.equal(button.dataset.state,'on');assert.equal(timers.size,0);
feedback(180,false);assert.equal(button.dataset.state,'on','Silence does not turn an active microphone off');
button.onclick();assert.equal(button.dataset.state,'off');assert.equal(constructors[0].state,'closed');
assert.equal(events.at(-1),'close-host');
button.onclick();button.onclick();
permission(inputStream);await flush();
assert.equal(events.filter(item=>item==='open-host').length,1,'Late permission cannot reopen a cancelled mic');
console.log('Verified microphone permission, early Windows open, gain, first PCM confirmation, silence and cancellation.');
