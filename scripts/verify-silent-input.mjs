import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
const dir=new URL('../wifi/',import.meta.url),html=fs.readFileSync(new URL('index.html',dir),'utf8');
const section=(a,b)=>html.slice(html.indexOf(a),html.indexOf(b,html.indexOf(a)));
async function desktop(mode,delay=15,resume=Infinity){
 let t=100,seq=0,repair=null,restored=null,reconnect=null,tasks=new Map();
 const fault=4200,limit=24000,at=(fn,ms)=>{tasks.set(++seq,{fn,at:t+ms});return seq;};
 const env={Date:{now:()=>100000+t},performance:{now:()=>t},setTimeout:at,clearTimeout:id=>tasks.delete(id),
  setInterval(fn,ms){const tick=()=>{fn();at(tick,ms);};return at(tick,ms);},window:{addEventListener(){},diannowMode:{},diannowRecovery:{healthy:()=>false},diannowWifi:{warmForReconnect(){}}},
  document:{hidden:false},navigator:{onLine:true},intentional:false,connected:true,connecting:false,inputConnectedAt:100,inputOpenedAt:100,primed:true,
  repairStarted:0,repairChannel:null,backendFeatures:['inputStreamRetirement'],inputHealth:null,motion:null,control:null,pc:null,
  microphoneStream:null,observedRoute:false,pairingKey:{},pingRtt:delay,video:{videoWidth:1920},statusEl:{},lastPresentedFrame:100100,lastPong:100100,lastReceivedFrame:0,lastDecodedFrame:0,
  queueReconnect(){if(reconnect===null)reconnect=t;},writeInput(){return true;},bindChannel(ch){ch.onopen=()=>{};},release(){},resetInputQueue(){},clearModifiers(){},send(){}};
 let movedAt=100;const windowMode=mode==='window';env.window.diannowWindowActive=windowMode;
 env.window.diannowWindowAlive=(_ch,age)=>windowMode&&t-movedAt<age;
 class Channel extends EventTarget{
   constructor(label){super();this.label=label;this.readyState='open';this.bufferedAmount=0;this.id=++seq;}
   close(){this.readyState='closed';}
   send(raw){const e=JSON.parse(raw);if(e.type!=='relative')return;
     const working=t<fault||t>=fault+resume||this.label==='new'&&mode!=='blackhole'||
                    this.label==='motion'&&mode==='control';
     if(!working)return;
     at(()=>{if(this.readyState==='open')this.dispatchEvent(Object.assign(new Event('message'),{data:JSON.stringify({type:'inputAck',id:e.id})}));},delay);
   }
 }
 env.control=new Channel('control');env.motion=new Channel('motion');
 env.pc={connectionState:'connected',iceConnectionState:'connected',createDataChannel(){repair??=t;const ch=new Channel('new');at(()=>ch.dispatchEvent(new Event('open')),5);return ch;}};
 env.Event=Event;vm.createContext(env);vm.runInContext(fs.readFileSync(new URL('input-health.js',dir),'utf8'),env);
 env.inputHealth=env.window.diannowInputHealth;
 vm.runInContext(section('function recentInbound(', 'function waitForLink(')+section('let checkingInputPath=null;','async function closeConnection(){')+section('let silenceProbe=null;','async function connect(){'),env);
 const frames=()=>{if(t<fault||t>=fault+resume||mode!=='blackhole'){if(!windowMode)env.lastPresentedFrame=100000+t;movedAt=t;}if(t<fault||t>=fault+resume)env.lastPong=100000+t;at(frames,40);};
 frames();
 while(t<limit){
  for(let i=0;i<10;i++)await Promise.resolve();
  const next=[...tasks].sort(([,a],[,b])=>a.at-b.at)[0];if(!next||next[1].at>limit)break;
  t=next[1].at;tasks.delete(next[0]);next[1].fn();
  if(env.control.label==='new'){restored=t;break;}if(reconnect!==null)break;
 }
 return {repair:repair!==null?repair-fault:null,restored:restored!==null?restored-fault:null,reconnect:reconnect!==null?reconnect-fault:null};
}
for(const [name,options] of [
 ['complete silence',['blackhole']],['brief direct interruption',['blackhole',15,3400]],
 ['load spike, 4.8 s',['blackhole',15,4800]],
 ['only reliable input silent',['control']],['both control streams silent, video live',['video']],
 ['both control streams silent, window live',['window']],['high baseline RTT window',['window',1300]]
]){
 const result=await desktop(...options);console.log(name,result);
 if(process.argv.includes('--observe'))continue;
 if(name==='complete silence')assert(result.reconnect>0&&result.reconnect<10000);
 else if(name==='brief direct interruption'||name==='load spike, 4.8 s')assert.equal(result.reconnect,null);
 else {assert.equal(result.reconnect,null);assert(result.restored>0&&result.restored<10000);}
}
