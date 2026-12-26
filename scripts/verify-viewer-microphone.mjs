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
const output={contentHint:'',stop(){}};
const inputStream={getAudioTracks:()=>[input]},outputStream={getAudioTracks:()=>[output],getTracks:()=>[output]};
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

async function browserMic({ready=false,modeValue='speech',audioCapture,Audio,attach,disconnected=false,setup,click=true}={}){
 const attributes=new Map(),button={dataset:{},setAttribute:(k,v)=>attributes.set(k,v)},info={},mode={value:modeValue};
 const tracks=[],actions=[],timers=new Set(),hooks=new Map(),notices=[];
 let time=100;
 const input={readyState:'live',muted:false,addEventListener:(k,f)=>hooks.set(k,f),stop(){this.readyState='ended';}};
 const media={getAudioTracks:()=>[input],getTracks:()=>[input]};
 const local=vm.createContext({document:{getElementById:id=>({microphone:button,micMode:mode,micInfo:info})[id]},localStorage:{getItem(){return null;}},
  window:{AudioContext:Audio,diannowNotice:message=>notices.push(message)},navigator:{mediaDevices:{getUserMedia:options=>{
   tracks.push(options.audio);return audioCapture?audioCapture(media,tracks.length):Promise.resolve(media);
  }}},performance:{now:()=>time},connected:!disconnected,pc:{addEventListener(){},removeEventListener(){}},
  microphoneGeneration:0,microphoneStream:null,microphoneBusy:false,microphoneReady:ready,
  microphoneSender:{replaceTrack(track){actions.push(track);return attach?attach(track,input):Promise.resolve();}},
  stopMicrophoneTracks(stream){for(const track of stream?.getTracks()||[])track.stop();},
  send(e){actions.push(e.type==='ping'?'probe':e.enabled?'enable':'disable');return true;},
  setTimeout(fn,delay){const t={fn,delay};timers.add(t);return t;},clearTimeout:x=>timers.delete(x)
 });
 setup?.(local);
 vm.runInContext(source,local);if(click)button.onclick();await flush();
 function fire(delay,elapsed=delay){
  const t=[...timers].find(t=>t.delay===delay);assert(t,'Missing timer '+delay);
  time+=elapsed;timers.delete(t);t.fn();
 }
 return {local,button,info,mode,input,tracks,actions,attributes,hooks,notices,fire};
}
const early=await browserMic();
assert.equal(early.tracks.length,1,'a real tap invokes browser capture before the first Windows route report');
assert.equal(early.attributes.get('aria-pressed'),'true');assert.equal(early.button.dataset.state,'sending');
early.local.micFeedback({time:100,microphoneReady:false,microphoneReceiving:false});
assert.match(early.info.textContent,/Windows 虚拟麦克风就绪/);
early.local.micFeedback({time:100,microphoneReady:true,microphoneReceiving:false});
assert.equal(early.button.dataset.state,'sending');
early.local.micFeedback({time:101,microphoneRequested:false,microphoneReceiving:false});assert.match(early.info.textContent,/确认开启/);
early.local.micFeedback({time:102,microphoneRequested:true,microphoneArmed:false,microphoneReceiving:false});assert.match(early.info.textContent,/正在打开/);
early.local.micFeedback({time:103,microphoneArmed:true,microphoneReceiving:false});assert.match(early.info.textContent,/等待首个音频包/);
early.local.micFeedback({time:104,microphoneReceiving:true});assert.equal(early.button.dataset.state,'on');
early.local.micFeedback({time:101,microphoneError:'old report'});assert.equal(early.button.dataset.state,'on','an earlier probe cannot undo PCM evidence');
early.local.micFeedback({time:105,microphoneArmed:false,microphoneRouteDeferred:true,microphoneReceiving:true});assert.match(early.info.textContent,/CABLE Output/);
early.button.onclick();assert.equal(early.input.readyState,'ended');
const denied=await browserMic({audioCapture(){return Promise.reject(Object.assign(Error(),{name:'NotAllowedError'}));}});
assert.equal(denied.button.dataset.state,'denied');assert.equal(denied.tracks.length,1);assert(!denied.actions.includes('enable'));
const fallback=await browserMic({audioCapture:(stream,n)=>n===1?Promise.reject(Object.assign(Error(),{name:'OverconstrainedError'})):Promise.resolve(stream)});
assert.equal(fallback.tracks[1],true);assert(fallback.actions.includes(fallback.input));assert.equal(fallback.button.dataset.state,'sending');
const graph=await browserMic({Audio:class extends audioClass{createMediaStreamSource(){throw Error('unsupported graph');}}});
assert(graph.actions.includes(graph.input));assert.equal(graph.button.dataset.state,'sending');
const processed={readyState:'live',stop(){this.readyState='ended';}},processedStream={getAudioTracks:()=>[processed],getTracks:()=>[processed]};
const replaced=await browserMic({Audio:class extends audioClass{createMediaStreamDestination(){return {stream:processedStream};}},
 attach(track){return track===processed?Promise.reject(Error('unsupported processed track')):Promise.resolve();}});
assert.equal(processed.readyState,'ended');assert.deepEqual(replaced.actions.slice(0,3),['enable',processed,replaced.input]);
assert.equal(replaced.button.dataset.state,'sending');assert.equal(replaced.input.readyState,'live');
const raw=await browserMic({modeValue:'original',Audio:class{constructor(){throw Error('must not use a graph');}}});
assert.equal(raw.tracks[0].echoCancellation,false);assert.equal(raw.tracks[0].noiseSuppression,false);assert(raw.actions.includes(raw.input));
const offline=await browserMic({disconnected:true});assert.equal(offline.tracks.length,0);
assert.match(offline.notices[0],/连接.*重试/);
assert.match(denied.notices[0],/允许麦克风.*重试/);
const failure=name=>Object.assign(new Error('private exception message'),{name});
const noMic=async(setup,expected)=>{
 const result=await browserMic({setup});
 assert.deepEqual(result.tracks,[]);assert.deepEqual(result.actions,[]);
 assert.equal(result.attributes.get('aria-pressed'),'false');
 assert.match(result.info.textContent,expected);assert.equal(result.info.textContent,result.notices[0]);
};
await noMic(env=>{env.window.isSecureContext=false;},/HTTPS/);
await noMic(env=>{delete env.navigator.mediaDevices;},/未提供.*Safari.*Chrome/);
await noMic(env=>{env.document.featurePolicy={features:()=>['microphone'],allowsFeature:()=>false};},/策略禁止/);
const unknownPolicy=await browserMic({setup(env){env.document.permissionsPolicy={features:()=>[],allowsFeature:()=>false};}});
assert.equal(unknownPolicy.button.dataset.state,'sending');
const wps=await browserMic({setup(env){env.navigator.userAgent='Mobile WPSOffice/1.0';},
 audioCapture(){return Promise.reject(failure('NotAllowedError'));}});
assert.match(wps.notices[0],/WPS.*可能.*Safari.*Chrome/);assert.equal(wps.tracks.length,1);
assert(!wps.actions.includes('enable'));assert.equal(wps.button.dataset.state,'denied');
for(const [name,hint] of [['NotFoundError',/未检测到/],['NotReadableError',/可能被占用/],['SecurityError',/限制录音/],['NotSupportedError',/基础录音/]]){
 const result=await browserMic({audioCapture(){throw failure(name);}});
 assert.match(result.notices[0],hint);assert(!result.actions.includes('enable'));
 assert.equal(result.tracks.length,name==='NotSupportedError'?2:1);
}
const rejected=await browserMic({attach(){throw failure('NotAllowedError');}});
assert.equal(rejected.button.dataset.state,'failed');assert.equal(rejected.input.readyState,'ended');
assert.match(rejected.notices[0],/传输失败/);assert.equal(rejected.actions.at(-1),'disable');
assert.doesNotMatch(rejected.notices[0],/private exception|允许麦克风/);
let late;
const ignored=await browserMic({audioCapture:media=>new Promise(resolve=>{late=()=>resolve(media);})});
ignored.fire(30000);late();await flush();
assert.equal(ignored.input.readyState,'ended');assert(!ignored.actions.includes('enable'));
assert.equal(ignored.button.dataset.state,'failed');assert.match(ignored.notices[0],/授权超时/);
const stalled=await browserMic({attach:track=>track?new Promise(()=>{}):Promise.resolve()});
stalled.fire(8000);assert.equal(stalled.input.readyState,'ended');assert.match(stalled.notices[0],/连接麦克风超时/);
const unconfirmed=await browserMic();
unconfirmed.local.micFeedback({time:110,microphoneReady:false,microphoneReceiving:false});
unconfirmed.fire(12000);assert.equal(unconfirmed.input.readyState,'ended');
assert.match(unconfirmed.notices[0],/Windows.*重试/);assert.equal(unconfirmed.actions.at(-1),'disable');
const silentGraph=await browserMic({Audio:audioClass});
silentGraph.local.micFeedback({time:110,microphoneArmed:true,microphoneReceiving:false});
silentGraph.fire(180,3000);await flush();
assert(silentGraph.actions.includes(silentGraph.input));assert.equal(silentGraph.tracks.length,1);
assert.equal(silentGraph.local.microphoneStream.getAudioTracks()[0],silentGraph.input);
silentGraph.local.micFeedback({time:3100,microphoneReceiving:true});assert.equal(silentGraph.button.dataset.state,'on');
const order=[];
const retry=await browserMic({Audio:class extends audioClass{constructor(){super();order.push('context');}},
 audioCapture:(stream,n)=>{order.push('capture');return n===1?Promise.reject(Object.assign(Error(),{name:'NotAllowedError'})):Promise.resolve(stream);}});
assert.deepEqual(order,['capture','context']);assert.equal(retry.button.dataset.state,'denied');
retry.button.onclick();await flush();assert.equal(retry.button.dataset.state,'sending');
assert.equal(retry.tracks.length,2);retry.button.onclick();
const basic=await browserMic({audioCapture:(stream,n)=>n===1?Promise.reject(new TypeError('constraint')):Promise.resolve(stream)});
assert.equal(basic.tracks[1],true);assert.equal(basic.button.dataset.state,'sending');
console.log('Verified first-tap startup before Windows readiness, distinct permission refusal, native and basic-constraints fallback, raw recording, closed-session privacy and PCM-only confirmation.');

async function openMicPage(audioCapture){
 const listeners=new Map();
 const page=await browserMic({click:false,audioCapture,setup(env){
  env.pairingKey={};env.intentional=false;env.pc.connectionState='connected';
  env.control={readyState:'open'};env.inputHealth={ready:channel=>channel===env.control&&!env.stale};
  env.document.hidden=false;env.document.visibilityState='visible';
  env.window.diannowLid={restricted:()=>!!env.locked};
  env.window.addEventListener=(name,fn)=>listeners.set(name,fn);
 }});
 const {local}=page;
 function pong(changes={}){
  local.window.diannowAutoMicrophone({type:'pong',lidViewOnly:false,microphoneReady:true,...changes});
 }
 function reconnect(){
  local.resetMicrophone();local.pc={...local.pc};local.control={readyState:'open'};pong();
 }
 return {...page,pong,reconnect,listeners};
}
const auto=await openMicPage();
for(const changes of [{type:'other'},{lidViewOnly:true},{lidViewOnly:undefined},{microphoneReady:false},{microphoneError:true}])auto.pong(changes);
for(const [object,key,value] of [
 [auto.local.window,'top',{}],[auto.local,'connected',false],[auto.local,'pairingKey',null],[auto.local,'intentional',true],
 [auto.local.pc,'connectionState','connecting'],[auto.local.control,'readyState','closed'],
 [auto.local,'stale',true],[auto.local,'locked',true],[auto.local,'microphoneSender',null],
 [auto.local.document,'hidden',true],[auto.local.document,'visibilityState','prerender'],[auto.button,'disabled',true]
]){
 const before=object[key];object[key]=value;auto.pong();object[key]=before;
 assert.equal(auto.tracks.length,0,'No automatic capture while blocked by '+key);
}
auto.pong();auto.pong();
assert.equal(auto.tracks.length,1);assert.deepEqual(auto.actions,[],'Wait for browser authorization');
await flush();assert.equal(auto.button.dataset.state,'sending');assert(auto.actions.includes(auto.input));
auto.button.onclick();auto.reconnect();assert.equal(auto.tracks.length,1,'Manual off survives reconnect');
const refused=await openMicPage(()=>Promise.reject(failure('NotAllowedError')));
refused.pong();await flush();assert.equal(refused.button.dataset.state,'denied');
refused.pong();refused.reconnect();assert.equal(refused.tracks.length,1);assert(!refused.actions.includes('enable'));
const manual=await openMicPage();
manual.button.onclick();await flush();manual.button.onclick();manual.reconnect();
assert.equal(manual.tracks.length,1,'Manual use before a ready pong consumes the automatic request');
for(const cancel of [p=>p.button.onclick(),p=>p.reconnect(),p=>{p.local.document.hidden=true;},
 p=>{p.local.locked=true;},p=>{p.local.control={readyState:'open'};}]){
 let allow;
 const pending=await openMicPage(stream=>new Promise(resolve=>{allow=()=>resolve(stream);}));
 pending.pong();cancel(pending);allow();await flush();
 assert.equal(pending.input.readyState,'ended');assert(!pending.actions.includes('enable'));
 pending.reconnect();assert.equal(pending.tracks.length,1);
}
const reopened=await openMicPage();
reopened.pong();await flush();assert.equal(reopened.tracks.length,1,'A new document can ask once again');
reopened.local.locked=true;reopened.listeners.get('diannow-lid-change')();
assert.equal(reopened.input.readyState,'ended');assert.equal(reopened.actions.at(-1),'disable');
console.log('Verified one foreground request per authenticated page, lock checks, refusal, manual off and late permission across reconnects.');
