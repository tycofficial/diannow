import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

async function run({gather=0,answer=0,ice=0,dtls=0,empty=false,pair='in-progress',silent=false,loss=false,measuredRelay=false,secondFailure='',strict=true,handoff}){
 let now=0,id=0,peerCount=0;const pending=new Map(),starts=[],opened=[],applied=[],configs=[],policies=[];
 const timeout=(cb,ms)=>{pending.set(++id,{at:now+ms,cb});return id;};
 const delay=ms=>new Promise(r=>timeout(r,ms));
 const elems={},winEvents={},docEvents={};let resumeAckAt=0;
 const ns={addEventListener(name,cb){winEvents[name]=cb;},diannowMode:{isPad:true},diannowRoute:{directOnly:strict,stun:[]},diannowAccess:{get:async()=>({})},
   diannowWifi:{resetTransport(){},padServers:async()=>{configs.push(peerCount+1);return [];},padVersion:()=>2,padAnswer:async(_credential,offer)=>{
    policies.push(offer.preferences.wifiRelay);
    starts.push(now);await delay(answer);return {type:'answer',padProtocol:2,sdp:(empty?'':'a=candidate:1\r\n')+'a=end-of-candidates\r\n'};
   }}};
 class Peer{
   constructor(){this.n=++peerCount;}
   connectionState='new';iceConnectionState='new';iceGatheringState='complete';listeners={};
   addEventListener(name,cb){this.listeners[name]=cb;}
   removeEventListener(){}
   createDataChannel(){const ch={readyState:'connecting',bufferedAmount:0,send:data=>{
     const v=new DataView(data);
     if(v.getUint8(0)!==6)return;
     const packet=new ArrayBuffer(8),ack=new DataView(packet);ack.setUint8(0,32);ack.setUint32(4,v.getUint32(4));
     timeout(()=>{if(ch.readyState==='open'){ch.onmessage({data:packet});applied.push(now);}},this.n===1?Math.max(5,resumeAckAt-now):5);
   }};return this.ch=ch;}
   close(){this.connectionState='closed';this.ch.readyState='closed';}
   async createOffer(){return {type:'offer',sdp:'a=candidate:1'};}
   async getStats(){
     if(loss&&this.n===1)return new Map([['t',{type:'transport',selectedCandidatePairId:'p'}],
       ['p',{type:'candidate-pair',state:'succeeded',nominated:true,localCandidateId:'a',remoteCandidateId:'b'}],
       ['a',{candidateType:measuredRelay?'relay':'host',protocol:'udp'}],['b',{candidateType:'host',protocol:'udp'}]]);
     return new Map(pair?[['p',{type:'candidate-pair',state:pair}]]:[]);
   }
   async setLocalDescription(desc){await delay(gather);this.localDescription=desc;}
   async setRemoteDescription(desc){
     this.remoteDescription=desc;this.connectionState='connecting';this.iceConnectionState='checking';
     if(silent||(this.n===2&&secondFailure==='silent'))return;
     if(this.n===2&&secondFailure==='ice'){timeout(()=>{this.iceConnectionState='failed';this.oniceconnectionstatechange?.();},20);return;}
     timeout(()=>{if(this.connectionState==='closed')return;this.iceConnectionState='connected';this.listeners.iceconnectionstatechange?.();this.oniceconnectionstatechange?.();},ice);
     timeout(()=>{if(this.connectionState==='closed')return;this.connectionState='connected';this.listeners.connectionstatechange?.();this.ch.readyState='open';opened.push(now);this.ch.onopen();},ice+dtls);
     if(loss&&this.n===1)timeout(()=>{this.close();this.ch.onclose?.();},ice+dtls+80);
     if(this.n===1&&handoff){
       const resume=()=>{env.navigator.onLine=true;winEvents['diannow-network-change']?.();winEvents.online?.();docEvents.visibilitychange?.();};
       if(handoff==='checking')timeout(resume,50);
       else{
         const restored=handoff==='offline'?2400:230;
         timeout(()=>{resumeAckAt=handoff==='permanent'?Infinity:restored+850;
           if(handoff==='offline')elems.retry.onclick();
           env.navigator.onLine=false;this.iceConnectionState='disconnected';this.oniceconnectionstatechange();
         },100);
         timeout(resume,restored);
         if(handoff!=='permanent')timeout(()=>{if(this.connectionState!=='closed'){this.iceConnectionState='connected';this.oniceconnectionstatechange();}},restored+700);
       }
     }
   }
 }
 const env={window:ns,localStorage:{getItem(){},removeItem(){},setItem(){}},navigator:{onLine:true},Date:{now:()=>100000+now},performance:{now:()=>now},
    document:{hidden:false,addEventListener(name,cb){docEvents[name]=cb;},getElementById:id=>elems[id]??={value:'1',addEventListener(){},setAttribute(){}}},
    console,DataView,ArrayBuffer,RTCPeerConnection:Peer,setTimeout:timeout,clearTimeout:i=>pending.delete(i),setInterval:()=>1,clearInterval(){}};
 vm.createContext(env);
 const dir=process.argv[2]||'wifi';
 for(const js of ['pad-gestures','recovery','pad'])vm.runInContext(fs.readFileSync(dir+'/'+js+'.js','utf8'),env);
 async function settle(){for(let i=0;i<24;i++)await Promise.resolve();}
 while(now<=26000){await settle();const next=[...pending].sort((a,b)=>a[1].at-b[1].at)[0];if(!next||next[1].at>26000)break;pending.delete(next[0]);now=next[1].at;next[1].cb();}
 await settle();return {opens:opened[0]??null,ack:applied[0]??null,offers:starts.slice(0,4),configs,policies,ackCount:applied.length};
}
for(const handoff of ['checking','short','offline','permanent']){
 const got=await run({handoff,ice:handoff==='checking'?3200:20});
 console.log('handoff',handoff,got.offers,'last confirmed',got.ackCount);
 if(process.argv.includes('--observe-handoff'))continue;
 if(handoff==='permanent'){assert.equal(got.offers.length,2);assert(got.offers[1]>=1430&&got.offers[1]<1800);}
 else assert.deepEqual(got.offers,[0],handoff);
 assert(got.ackCount>=(handoff==='checking'?1:2));
}
for(const [name,options,configs,policies] of [
 ['direct recovered',{},[1],[false,false]],
 ['direct exhausted',{secondFailure:'silent'},[1,3],[false,false,true]],
 ['direct rejected',{secondFailure:'ice'},[1,3],[false,false,true]],
 ['strict direct rejected',{strict:true,secondFailure:'ice'},[1,3],[false,false,false]],
 ['relay recovered',{measuredRelay:true},[1,2],[false,true]]
]){
 const got=await run({ice:10,dtls:10,strict:false,loss:true,...options});
 assert.deepEqual(got.configs,configs,name);
 assert.deepEqual(got.policies,policies,name);
 assert.equal(got.ackCount,2,name);
 console.log(name,JSON.stringify(got));
}
for(const [name,opt,when,next] of [
 ['simple', {answer:30,ice:30,dtls:5},65],
 ['slow direct', {answer:600,ice:4400,dtls:200},5200],
 ['late answer', {gather:1300,answer:6300,ice:1300,dtls:500},9400],
 ['late DTLS', {answer:600,ice:6200,dtls:2000},8800],
 ['empty answer', {answer:100,empty:true,pair:null,silent:true},null,1300],
 ['all failed', {answer:100,pair:'failed',silent:true},null,2300],
 ['slow peer-reflexive', {answer:100,empty:true,pair:'in-progress',ice:4500,dtls:500},5100],
 ['no signaling', {answer:Infinity},null,9000]
]){
 const got=await run(opt);
 console.log(name,JSON.stringify(got));if(process.argv.includes('--baseline'))continue;
 assert.equal(got.opens,when);
 if(when!==null){assert.equal(got.ack,when+5);assert.equal(got.offers.length,1);}
 else assert.equal(got.offers[1],next);
}
