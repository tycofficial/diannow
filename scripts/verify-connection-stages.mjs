import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const html=fs.readFileSync(process.argv[2]||'wifi/index.html','utf8');
const section=(a,b)=>html.slice(html.indexOf(a),html.indexOf(b,html.indexOf(a)));
const main=section('async function connect(){','function point(event)'),restart=section('function advanceConnectionRoute(',"window.addEventListener('pagehide'"),queue=section('function queueReconnect(stillNeeded){','let attemptUntil=');
async function scenario({answer=0,sendDelay=0,extraSendAt=0,ice=0,dtls=0,strict=false,relay=false,gather=0,retry=false,silent=false,empty=false,pair='in-progress',loss,measured=false,secondFails=false,noCandidates=false,handoff,progress=[],relayOnly=false,tcpAvailable=true,rememberRelay=false,confirmOnAttempt=0,mobile=false,loadGap=0,keepSending=false,repeatDrops=0},duration=26000){
 let now=0,seq=0,peers=0;const timers=new Map(),trace=[];
 const defer=(callback,delay)=>{const id=++seq;timers.set(id,{at:now+delay,callback});return id;};
 const delay=ms=>new Promise(resolve=>defer(resolve,ms));
 const noop=()=>{};
 const env={setTimeout:defer,clearTimeout:id=>timers.delete(id),Date:{now:()=>100000+now},performance:{now:()=>now},console,
   window:{addEventListener(){},desktopBoot:{stage:(s,detail)=>{if(s==='connection-error'&&detail?.includes('defined'))throw Error(detail);trace.push([s,now]);}},diannowRoute:{directOnly:strict,relayOnly,mobileLink:()=>mobile,stun:[{urls:'stun:test'}],compatibleRelays:()=>tcpAvailable?[{urls:'turns:test'}]:[]},diannowMode:{clientKind:'iPad'},
    diannowWifi:{waitForRelay:async()=>true,resetTransport:()=>trace.push(['socket-reset',now])}},document:{hidden:false,getElementById:()=>({})},navigator:{onLine:true},
   overlay:{},statusEl:{},MediaStream:class{},video:{},desktopAudio:{},VIEWER_BUILD:40,RTCPeerConnection:class{},
   connecting:false,intentional:false,connected:false,primed:false,quietPaused:()=>false,quietQuality:{reset:noop},quietHadDesktop:false,lastPong:0,lastReceivedFrame:0,lastDecodedFrame:0,lastPresentedFrame:0,outageAt:null,frameTimingStart:0,firstFrameMs:null,pc:null,connectionGeneration:0,attemptedMedia:retry,pairingKey:{},attemptRoute:'direct',nextAutomaticRoute:null,
   fullGatherNext:relay,relayNext:false,relayAvailable:!strict,iceServers:[],audioEnabled:false,desktopProfile:()=>({quality:'1440',fps:120,fixedProfile:true}),viewerId:'test',desiredDisplay:'original',
   autoRetry:0,recoveryTimer:0,connectionDeadline:0,answerRecoveryTimer:0,bindChannel:noop,usedRelayRecently:()=>rememberRelay,transportLost:()=>false,
   observeVideoFrames:noop,initialFrameRate:noop,loadIce:async()=>{trace.push(['ice-config',peers+1]);return true;},checkInput:noop,send:noop,applyVideoVisibility:noop,tryDesktopRecovery:noop,
   inputHealth:{ready:()=>false,recent:()=>false,confirm:async()=>true},resumeProbe:0,release:noop,addEventListener:noop,windowRenderPeer:null};
 env.closeConnection=async()=>{if(env.pc){trace.push(['closed',now]);env.pc.connectionState='closed';env.pc=null;}env.connected=false;env.primed=false;env.inputConnectedAt=env.repairStarted=0;for(const id of [env.connectionDeadline,env.answerRecoveryTimer,env.recoveryTimer])timers.delete(id);};
 vm.createContext(env);vm.runInContext(fs.readFileSync('wifi/recovery.js','utf8'),env);
 Object.assign(env.window.diannowRecovery,{prepareReconnect:()=>trace.push(['prepare-direct',now]),canTake:()=>false,take:(_servers,_routeLost,_separate,_previous,forced)=>{
   const n=++peers;
   trace.push(['route',now,forced?'tcp':env.fullGatherNext?'mixed':'direct']);
   trace.push(['policy',forced,_separate]);
   const candidate=forced?'a=candidate:1 1 UDP 2122260223 192.0.2.1 30001 typ relay':'a=candidate:1';
   const p={connectionState:'new',iceConnectionState:'new',iceGatheringState:'complete',localDescription:{sdp:noCandidates&&n===2?'v=0':candidate,type:'offer'},_listeners:{},addEventListener(name,cb){this._listeners[name]=cb;},
    async getStats(){return new Map(pair?[['pair',{type:'candidate-pair',state:pair}]]:[]);},
    async setRemoteDescription(d){this.remoteDescription=d;trace.push(['answerApplied',now]);this.connectionState='connecting';this.iceConnectionState='checking';if(silent||n===2&&secondFails)return;
      defer(()=>{if(this.connectionState==='closed')return;this.iceConnectionState='connected';this.oniceconnectionstatechange?.();this._listeners.iceconnectionstatechange?.();},ice);
      defer(()=>{if(this.connectionState==='closed')return;this.connectionState='connected';this.onconnectionstatechange();},ice+dtls);
      if(confirmOnAttempt)for(const ms of [6800,11999,12001])
        defer(()=>{if(env.pc===this)env.checkInput();},ice+dtls+ms);
      if(n===1&&handoff){
        if(handoff==='checking'){
          defer(()=>{env.checkNetwork(true);env.checkNetwork(false);},50);
        }else{
          defer(()=>{env.observedRoute=false;env.navigator.onLine=false;this.connectionState='disconnected';this.onconnectionstatechange();},100);
          const resume=handoff==='offline'?2400:230;
          defer(()=>{env.navigator.onLine=true;env.checkNetwork(true);env.checkNetwork(false);},resume);
          if(handoff!=='permanent')defer(()=>{if(env.pc===this){this.connectionState='connected';this.onconnectionstatechange();}},resume+550);
        }
      }
      if(n<=repeatDrops)defer(()=>{
        if(env.pc!==this)return;
        env.primed=true;env.observedRoute=measured;env.nextAutomaticRoute=null;
        this.connectionState='failed';this.onconnectionstatechange();
      },ice+dtls+2000);
      if(n===1&&loadGap){
        env.primed=true;
        if(keepSending)for(let ms=900;ms<loadGap;ms+=800)defer(()=>{if(env.pc===this)env.lastReceivedFrame=env.Date.now();},ms);
        this.sctp={state:'connected'};
        defer(()=>{env.observedRoute=false;this.connectionState='disconnected';this.onconnectionstatechange();},100);
        for(const ms of [450,1250,2200])defer(()=>env.checkNetwork(false),ms);
        defer(()=>{if(env.pc===this){this.connectionState='connected';this.onconnectionstatechange();}},100+loadGap);
      }
      if(loss&&n===1)defer(()=>{env.observedRoute=measured;this.connectionState=loss;this.onconnectionstatechange();},ice+dtls+60);
    }};
   return {peer:p,input:{readyState:'open'},pointer:{},state:{},audio:{}};
 },gather:()=>delay(gather)});
 env.api=async(_path,options)=>{
   trace.push(['offer',now,JSON.parse(options.body).preferences.wifiRelay]);
   if(sendDelay){
    await delay(sendDelay);
    options.onSent?.();
    if(extraSendAt)defer(()=>options.onSent?.(),extraSendAt);
   }
   if(peers===1)for(const ms of progress)defer(()=>options.onAnswerPreparing?.(),ms);
   await delay(answer);
   return {ok:true,status:200,json:async()=>({type:'answer',sdp:(empty?'':'a=candidate:1\r\n')+'a=end-of-candidates\r\n'})};
 };
 if(confirmOnAttempt){
  Object.assign(env,{primed:false,inputConnectedAt:0,repairChannel:null,repairStarted:0,inputOpenedAt:0,lastPresentedFrame:0,
   pingRtt:0,backendFeatures:[],checkingInputPath:null,startInputRepair:ms=>{env.repairStarted=ms;},paintCursor:noop,remoteCursorPoint:{},
   syncVideoState:()=>trace.push(['input-confirmed',now])});
  Object.assign(env.inputHealth,{ready:()=>peers===confirmOnAttempt,probe:noop,rtt:()=>0});
  vm.runInContext(section('function checkInput(){','async function closeConnection('),env);
 }
 vm.runInContext(queue+restart+main,env);env.connect();
 async function drain(){for(let i=0;i<24;i++)await Promise.resolve();}
 while(now<=duration){await drain();const next=[...timers].sort((a,b)=>a[1].at-b[1].at)[0];if(!next||next[1].at>duration)break;now=next[1].at;timers.delete(next[0]);next[1].callback();}
 await drain();return trace;
}
for(const loadGap of [1200,3200,8000]){
 const trace=await scenario({loadGap},9000);
 const offers=trace.filter(e=>e[0]==='offer').map(e=>e[1]);
 assert.deepEqual(offers,loadGap<3600?[0]:[0,3700],'Keep a live SCTP connection during load; do not extend a dead one forever');
}
for(const [loadGap,keepSending,want] of [[3900,false,[0]],[6800,true,[0]],[9000,true,[0,8500]],[7000,false,[0,5500]]]){
 const trace=await scenario({mobile:true,loadGap,keepSending},10000);
 assert.deepEqual(trace.filter(e=>e[0]==='offer').map(e=>e[1]),want,'mobile disconnect '+loadGap);
}
for(const [policy,expected] of [
 [{},['mixed','direct','mixed','tcp']],
 [{strict:true},['direct','direct','direct','direct']],
 [{relayOnly:true,measured:true},['tcp','tcp','tcp','tcp']],
 [{measured:true},['mixed','mixed','direct','mixed']]
]){
 const trace=await scenario({mobile:true,repeatDrops:3,...policy},16000);
 assert.deepEqual(trace.filter(e=>e[0]==='route').map(e=>e[2]),expected,'burst '+JSON.stringify(policy));
}
for(const handoff of ['checking','short','offline','permanent']){
 const trace=await scenario({handoff,ice:handoff==='checking'?3200:20},7000);
 const offers=trace.filter(e=>e[0]==='offer').map(e=>e[1]);
 console.log('handoff',handoff,offers);
 if(process.argv.includes('--observe-handoff'))continue;
 if(handoff==='permanent'){assert.equal(offers.length,2);assert(offers[1]>=1130&&offers[1]<1650);}
 else assert.deepEqual(offers,[0],handoff);
 assert(trace.some(e=>e[0]==='connected'));
}
for(const [cfg,policies,configCalls] of [
 [{loss:'closed'},[false,false],[1]],
 [{loss:'disconnected'},[false,false],[1]],
 [{loss:'failed',secondFails:true},[false,false,true],[1,3]],
 [{loss:'closed',noCandidates:true},[false,true],[1,3]],
 [{loss:'failed',measured:true},[false,true],[1,2]],
 [{loss:'failed',measured:null},[false,true],[1,2]],
 [{loss:'failed',strict:true,secondFails:true},[false,false,false],[1,3]]
]){
 const trace=await scenario(cfg);
 assert.deepEqual(trace.filter(e=>e[0]==='offer').map(e=>e[2]),policies);
 assert.deepEqual(trace.filter(e=>e[0]==='ice-config').map(e=>e[1]),configCalls);
}
const cases=[
 ['slow mobile broker then live host',{mobile:true,sendDelay:5500,answer:4680,ice:100},10280],
 ['duplicate sent notification cannot reset a silent offer',{mobile:true,sendDelay:1200,extraSendAt:4400,answer:Infinity},null,8000],
 ['direct checking 4.5s',{strict:true,answer:450,ice:4500,dtls:150},5100],
 ['late authenticated answer on retry',{retry:true,gather:1250,answer:6200,ice:700,dtls:150},8300],
 ['host still preparing just before timeout',{retry:true,answer:7600,ice:180,dtls:100,progress:[6800]},7880],
 ['initial offer with recent progress',{answer:9600,ice:100,progress:[6800]},9700],
 ['progress too early for late grace',{retry:true,answer:Infinity,progress:[1000,2600]},null,7500],
 ['grace bounded despite repeated progress',{retry:true,answer:Infinity,progress:[6700,7000,8300,8750]},null,9000],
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

if(!process.argv.includes('--baseline')){
 const trace=await scenario({retry:true,answer:Infinity,progress:[6800,15100,15400]},18000);
 assert.deepEqual(trace.filter(e=>e[0]==='offer').map(e=>e[1]),[0,9000,16500],
   'progress from the expired first request must not extend its successor');
 const routeAttempts=result=>result.filter(e=>e[0]==='route').map(e=>e[2]);
 assert.deepEqual(routeAttempts(await scenario({answer:Infinity},32000)),['direct','mixed','tcp','direct','mixed'],
   'Silent signaling must cycle routes even without a first remote description.');
 assert.deepEqual(routeAttempts(await scenario({answer:Infinity,rememberRelay:true},26000)),['mixed','tcp','direct','mixed'],
   'A previously saved relay hint only affects the first attempt.');
 assert.deepEqual(routeAttempts(await scenario({answer:Infinity,tcpAvailable:false},25500)),['direct','mixed','direct','mixed'],
   'Missing TCP configuration should skip that attempt before making a peer.');
 assert.deepEqual(routeAttempts(await scenario({answer:Infinity,strict:true},22000)),['direct','direct','direct']);
 assert.deepEqual(routeAttempts(await scenario({answer:Infinity,relayOnly:true},22000)),['tcp','tcp','tcp']);
 const phoneTrial=await scenario({mobile:true,answer:Infinity},24000);
 assert.deepEqual(routeAttempts(phoneTrial),['mixed','tcp','direct','mixed']);
 assert.deepEqual(phoneTrial.filter(e=>e[0]==='policy').map(e=>e.slice(1)),[
   [null,false],['preferred',true],[null,false],[null,false]
 ],'Keep the normal phone path bundled and isolate TCP controls from queued desktop frames.');
 const manualPhone=await scenario({mobile:true,relayOnly:true,answer:Infinity},8000);
 assert.equal(manualPhone.find(e=>e[0]==='policy')[1],'only');
 const slowRelay=await scenario({relay:true,retry:true,answer:9200,progress:[6700]},11000);
 assert.deepEqual(slowRelay.filter(e=>e[0]==='connected').map(e=>e[1]),[9200],
   'Authenticated preparation progress gives a relay response time to finish.');
 const unconfirmed=await scenario({ice:1,confirmOnAttempt:4},60000);
 assert.deepEqual(routeAttempts(unconfirmed),['direct','mixed','tcp','direct'],
   'A WebRTC connection with no Windows input confirmation advances routes after the repair budget.');
 assert.deepEqual(unconfirmed.filter(e=>e[0]==='input-confirmed').map(e=>e[1]),[36307],
   'Actual Windows confirmation ends route cycling.');
}

async function silentRoute({direct,iceState='connected',recovered=false,foreground=true,primed=true,inbound=false}){
 const channel={readyState:'open'},peer={iceConnectionState:iceState},credential={};
 let tick,complete,waitMs=null,warm=0,retries=0;
 const context={
  connected:true,connecting:false,intentional:false,primed,document:{hidden:!foreground},navigator:{onLine:true},
  checkInput(){},control:channel,motion:{},pc:peer,observedRoute:direct?false:true,pairingKey:credential,
  performance:{now:()=>7000},Date:{now:()=>7000},inputConnectedAt:0,lastPong:1,lastPresentedFrame:1,lastReceivedFrame:0,lastDecodedFrame:0,pingRtt:10,
  setInterval(f){tick=f;},queueReconnect(){retries++;},
  window:{addEventListener(){},diannowWifi:{warmForReconnect(key){assert.equal(key,credential);warm++;}},
    diannowRecovery:{prepareReconnect(old){assert.equal(old,peer);assert(direct);},cancelReconnect(old){assert.equal(old,peer);}}},
  inputHealth:{recent:()=>false,confirm(ch,delay){assert.equal(ch,channel);waitMs=delay;return new Promise(resolve=>{complete=resolve;});}}
 };
 vm.runInNewContext(section('function recentInbound(', 'function waitForLink(')+section('let silenceProbe=null;', 'async function connect(){'),context);
 tick();tick();
 if(inbound)context.lastDecodedFrame=6999;
 if(complete){complete(recovered);await Promise.resolve();await Promise.resolve();}
 return {waitMs,warm,retries};
}
const recovered=await silentRoute({direct:true,recovered:true});
const failed=await silentRoute({direct:true});
const relayLoss=await silentRoute({direct:false});
const brokenIce=await silentRoute({direct:true,iceState:'failed'});
assert.equal((await silentRoute({direct:true,inbound:true})).retries,0);
assert.equal(recovered.warm,1);
assert.equal(recovered.retries,0);
assert.equal(failed.retries,1);
assert(failed.waitMs>relayLoss.waitMs&&failed.waitMs>brokenIce.waitMs);
assert.deepEqual(await silentRoute({direct:true,foreground:false}),{waitMs:null,warm:0,retries:0});
assert.deepEqual(await silentRoute({direct:true,primed:false}),{waitMs:null,warm:0,retries:0});
console.log('A viable direct peer can recover during signaling warmup. A failed path retries, and a hidden page stays idle.');

function verifyFirstPresentation(){
 let callback,now=2800;
 const env={frameObserverId:null,frameObserverGeneration:0,frameObserverActive:false,compositorFrames:0,
  videoWatchStarted:0,quietQuality:{videoFrame(){}},lastPresentedFrame:0,videoRebound:false,decoderRecoveryAttempts:0,firstFrameMs:null,frameTimingStart:1000,
  performance:{now:()=>now},window:{diannowRecovery:{clearStill(){}}},document:{hidden:false},
  video:{requestVideoFrameCallback(fn){callback=fn;return 1;}},overlay:{textContent:''}};
 env.wantsDesktopVideo=()=>!env.document.hidden;
 vm.runInNewContext(section('function recordFirstDesktopFrame(', 'function presentationMetrics('),env);
 env.observeVideoFrames();
 callback(now,{width:0,height:0});assert.equal(env.firstFrameMs,null);
 env.document.hidden=true;callback(now,{width:1920,height:1080});assert.equal(env.firstFrameMs,null);
 env.document.hidden=false;env.frameObserverGeneration++;callback(now,{width:1920,height:1080});assert.equal(env.firstFrameMs,null);
 env.frameObserverId=null;env.observeVideoFrames();callback(now,{width:1920,height:1080});assert.equal(env.firstFrameMs,1800);
 now+=700;callback(now,{width:1920,height:1080});assert.equal(env.firstFrameMs,1800);
}
verifyFirstPresentation();
console.log('Only the first visible compositor callback on the current connection records presentation time.');
