import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const html=fs.readFileSync(process.argv[2]||'wifi/index.html','utf8');
const section=(a,b)=>html.slice(html.indexOf(a),html.indexOf(b,html.indexOf(a)));
const main=section('async function connect(){','function point(event)'),restart=section('function restartPending(','function checkNetwork(');
async function scenario({answer=0,ice=0,dtls=0,strict=false,relay=false,gather=0,retry=false,silent=false,empty=false,pair='in-progress'},duration=26000){
 let now=0,seq=0;const timers=new Map(),trace=[];
 const defer=(callback,delay)=>{const id=++seq;timers.set(id,{at:now+delay,callback});return id;};
 const delay=ms=>new Promise(resolve=>defer(resolve,ms));
 const noop=()=>{};
 const env={setTimeout:defer,clearTimeout:id=>timers.delete(id),Date:{now:()=>100000+now},performance:{now:()=>now},console,
   window:{addEventListener(){},desktopBoot:{stage:(s,detail)=>{if(s==='connection-error'&&detail?.includes('defined'))throw Error(detail);trace.push([s,now]);}},diannowRoute:{directOnly:strict},diannowMode:{clientKind:'iPad'},
    diannowWifi:{resetTransport:()=>trace.push(['socket-reset',now])}},document:{hidden:false,getElementById:()=>({})},navigator:{onLine:true},
   overlay:{},statusEl:{},MediaStream:class{},video:{},desktopAudio:{},VIEWER_BUILD:40,RTCPeerConnection:class{},
   connecting:false,intentional:false,connected:false,outageAt:null,pc:null,connectionGeneration:0,attemptedMedia:retry,pairingKey:{},
   fullGatherNext:relay,relayNext:false,relayAvailable:!strict,iceServers:[],audioEnabled:false,qualitySelect:{value:'1080'},fpsSelect:{value:'60'},viewerId:'test',desiredDisplay:'original',
   autoRetry:0,recoveryTimer:0,connectionDeadline:0,answerRecoveryTimer:0,bindChannel:noop,usedRelayRecently:()=>false,transportLost:()=>false,
   observeVideoFrames:noop,initialFrameRate:noop,loadIce:async()=>true,checkInput:noop,send:noop,applyVideoVisibility:noop,tryDesktopRecovery:noop,
   inputHealth:{ready:()=>false},release:noop,addEventListener:noop,windowRenderPeer:null};
 env.closeConnection=async()=>{if(env.pc){trace.push(['closed',now]);env.pc.connectionState='closed';env.pc=null;}env.connected=false;for(const id of [env.connectionDeadline,env.answerRecoveryTimer,env.recoveryTimer])timers.delete(id);};
 vm.createContext(env);vm.runInContext(fs.readFileSync('wifi/recovery.js','utf8'),env);
 Object.assign(env.window.diannowRecovery,{canTake:()=>false,take:()=>{
   const p={connectionState:'new',iceConnectionState:'new',iceGatheringState:'complete',localDescription:{sdp:'a=candidate:1',type:'offer'},_listeners:{},addEventListener(name,cb){this._listeners[name]=cb;},
    async getStats(){return new Map(pair?[['pair',{type:'candidate-pair',state:pair}]]:[]);},
    async setRemoteDescription(d){this.remoteDescription=d;trace.push(['answerApplied',now]);this.connectionState='connecting';this.iceConnectionState='checking';if(silent)return;
      defer(()=>{if(this.connectionState==='closed')return;this.iceConnectionState='connected';this.oniceconnectionstatechange?.();this._listeners.iceconnectionstatechange?.();},ice);
      defer(()=>{if(this.connectionState==='closed')return;this.connectionState='connected';this.onconnectionstatechange();},ice+dtls);
    }};
   return {peer:p,input:{readyState:'open'},pointer:{},state:{},audio:{}};
 },gather:()=>delay(gather)});
 env.api=async()=>{trace.push(['offer',now]);await delay(answer);return {ok:true,status:200,json:async()=>({type:'answer',sdp:(empty?'':'a=candidate:1\r\n')+'a=end-of-candidates\r\n'})};};
 vm.runInContext(restart+main,env);env.connect();
 async function drain(){for(let i=0;i<24;i++)await Promise.resolve();}
 while(now<=duration){await drain();const next=[...timers].sort((a,b)=>a[1].at-b[1].at)[0];if(!next||next[1].at>duration)break;now=next[1].at;timers.delete(next[0]);next[1].callback();}
 await drain();return trace;
}
const cases=[
 ['direct checking 4.5s',{strict:true,answer:450,ice:4500,dtls:150},5100],
 ['late authenticated answer on retry',{retry:true,gather:1250,answer:6200,ice:700,dtls:150},8300],
 ['auto direct ICE 4s',{answer:500,ice:4000,dtls:200},4700],
 ['selected path waiting on DTLS',{answer:500,ice:6100,dtls:1950},8550],
 ['prompt connection',{answer:25,ice:25,dtls:10},60],
 ['dead ICE',{silent:true,answer:100},null],
 ['silent signaling',{answer:Infinity},null],
 ['empty answer, no observed pair',{answer:100,empty:true,pair:null,silent:true},null,1300],
 ['all known pairs failed',{answer:100,pair:'failed',silent:true},null,2300],
 ['peer-reflexive pair still checking',{answer:500,empty:true,pair:'in-progress',ice:4500,dtls:200},5200],
];
for(const [name,cfg,wanted,firstRetry] of cases){
 const trace=await scenario(cfg);
 const done=trace.find(e=>e[0]==='connected')?.[1],offers=trace.filter(e=>e[0]==='offer').map(e=>e[1]);
 console.log(name,JSON.stringify({connected:done??null,offers:offers.slice(0,4)}));
 if(process.argv.includes('--baseline'))continue;
 if(wanted!==null){assert.equal(done,wanted);assert.equal(offers.length,1);}
 else{assert(offers.length>=2);assert(offers[1]-offers[0]<10000);if(firstRetry)assert.equal(offers[1],firstRetry);}
}
