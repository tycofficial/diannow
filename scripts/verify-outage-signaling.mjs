import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import {webcrypto} from 'node:crypto';
import {resolve} from 'node:path';

const root=resolve(process.argv[2]||'.'),baseline=process.argv.includes('--baseline');
const read=name=>readFileSync(resolve(root,name),'utf8');
const html=read('wifi/index.html'),pad=read('wifi/pad.js'),rtt=240;
const pause=ms=>new Promise(done=>setTimeout(done,ms));
const enc=new TextEncoder(),dec=new TextDecoder();
const b64=b=>Buffer.from(b).toString('base64url');
const from=s=>Buffer.from(s,'base64url');
const aad=(direction,from,to,id)=>enc.encode(['DIANNOW/1',direction,from,to,id].join('|'));
function deferred(){
  let resolve;
  const promise=new Promise(done=>{resolve=done;});
  return {promise,resolve};
}
function holdDiscovery(f){
  const gate={entered:deferred(),release:deferred(),answered:deferred()};
  f.route.gate=gate;
  return gate;
}
import {gunzipSync} from 'node:zlib';
async function fixture(){
  const host='test-host',rolling=host+'-media41',secret={host,handle:'d-fixture',
    key:await webcrypto.subtle.generateKey({name:'HMAC',hash:'SHA-256'},false,['sign'])};
  const derive=async(name,usage)=>webcrypto.subtle.importKey('raw',
    await webcrypto.subtle.sign('HMAC',secret.key,enc.encode('DIANNOW/1/'+name)),'AES-GCM',false,[usage]);
  const offerKey=await derive('offer','decrypt'),answerKey=await derive('answer','encrypt');
  const events=[],listeners=new Map(),sockets=[],route={target:rolling},clock={now:100,order:0};
  class WS{
    static OPEN=1;
    constructor(url){
      const query=new URL(url).searchParams;
      this.id=query.get('id');this.token=query.get('token');this.readyState=0;sockets.push(this);
      setImmediate(()=>{if(this.readyState===0){
        if(route.failStartup&&sockets.length<=route.failStartup){this.close();return;}
        this.readyState=1;this.deliver({type:'OPEN'});
      }});
    }
    close(){this.readyState=3;this.onclose?.();}
    deliver(msg){if(this.readyState===1)return this.onmessage?.({data:JSON.stringify(msg)});}
    send(raw){
      const packet=JSON.parse(raw);
      if(packet.type==='OFFER')this.answer(packet,++clock.order,raw).catch(e=>{throw e;});
    }
    async answer(packet,order,raw){
      const {connectionId:id,metadata:m}=packet.payload,dst=packet.dst;
      assert.equal(packet.payload.sdp.type,'offer');
      assert.equal(packet.payload.sdp.sdp,"v=0\r\no=- 1 1 IN IP4 0.0.0.0\r\ns=DIANNOW\r\nt=0 0\r\nm=application 0 UDP/DTLS/SCTP webrtc-datachannel\r\nc=IN IP4 0.0.0.0\r\na=mid:0\r\na=inactive\r\na=sctp-port:5000\r\n",'only the inactive session is public');
      const bytes=await webcrypto.subtle.decrypt({name:'AES-GCM',iv:from(m.iv),additionalData:aad('OFFER',this.id,host,id)},offerKey,from(m.box));
      const data=new Uint8Array(bytes),compressed=data[0]===68&&data[1]===90&&data[2]===1;
      const {value}=JSON.parse(dec.decode(compressed?gunzipSync(data.subarray(3)):data));
      events.push({type:value.type,dst,time:performance.now(),order});
      if(dst!==route.target&&!route.additional?.includes(dst)){this.deliver({type:'EXPIRE',src:dst,payload:{connectionId:id}});return;}
      if(route.receive&&await route.receive({value,raw,packet,id,dst,socket:this,compressed}))return;
      if(value.type==='offer'&&route.heldOffer){
        const held=route.heldOffer;
        held.entered.resolve({id,dst,socket:this});
        await held.release.promise;
      }
      const gate=value.type==='runtime-query'?route.gate:null;
      if(gate){gate.entered.resolve(order);await gate.release.promise;}
      const reply=value.type==='runtime-query'?{type:'runtime',build:45,answerCopy:Number(!!route.heldOffer)}:
        value.type==='ice-config'?{type:'ice-config',iceServers:[],relayAvailable:false}:{type:'answer',sdp:'v=0\r\n'};
      await this.deliver(await this.sealAnswer(id,dst,reply));
      if(gate){await new Promise(setImmediate);gate.answered.resolve();}
    }
    async sealAnswer(id,dst,value,at=Date.now()){
      const iv=webcrypto.getRandomValues(new Uint8Array(12));
      const box=await webcrypto.subtle.encrypt({name:'AES-GCM',iv,additionalData:aad('ANSWER',host,this.id,id)},answerKey,enc.encode(JSON.stringify({at,value})));
      return {type:'ANSWER',src:dst,payload:{connectionId:id,metadata:{v:1,iv:b64(iv),box:b64(box)}}};
    }
  }
  // The scenarios advance lease time and release the ICE grace explicitly.
  // Event-loop load must not fire independent signal retry / idle timers.
  const env=vm.createContext({TextEncoder,TextDecoder,atob,btoa,URL,URLSearchParams,console,WebSocket:WS,crypto:webcrypto,
    Response,Blob,Date,AbortController,performance:{now:()=>clock.now}, setTimeout:()=>({}),
    setInterval:(fn,ms)=>setInterval(fn,ms).unref(),clearTimeout,clearInterval,document:{hidden:false},navigator:{onLine:true},
    window:{diannowRoute:{stun:[],directOnly:true,description:d=>d},diannowRecovery:{},addEventListener:(k,v)=>listeners.set(k,v)}});
  vm.runInContext(read('wifi/signal.js'),env);
  return {env,secret,route,clock,events,sockets,host,rolling,listeners,api:env.window.diannowWifi};
}
function armLoss(f,mode,connect){
  const {env}=f;
  const schedule=env.setTimeout;
  let finishGrace;
  env.setTimeout=callback=>{assert.equal(finishGrace,undefined);finishGrace=callback;return {};};
  if(mode==='desktop'){
    Object.assign(env,{intentional:false,primed:false,pc:{connectionState:'disconnected'},pairingKey:f.secret,observedRoute:false,connect,recoveryTimer:0,connecting:false,relayNext:false,fullGatherNext:false});
    const a=html.indexOf('function waitForLink(peer){'),b=html.indexOf('function checkNetwork(',a);
    vm.runInContext(html.slice(a,b)+'\nwaitForLink(pc);',env);
  }else{
    Object.assign(env,{iceGrace:0,opened:1,credential:f.secret,pc:{iceConnectionState:'disconnected'},heart:10,
      current:()=>true,checkWindowsInput(){},lastApplied:0,retryClosed:connect});env.peer=env.pc;
    const a=pad.indexOf('pc.oniceconnectionstatechange=()=>{'),b=pad.indexOf('await pc.setLocalDescription',a);
    vm.runInContext(pad.slice(a,b)+'\npc.oniceconnectionstatechange();',env);
  }
  env.setTimeout=schedule;
  assert.equal(typeof finishGrace,'function');
  return finishGrace;
}
async function run(mode){
  const f=await fixture(),desc={type:'offer',sdp:'v=0\r\n'};
  const submit=()=>mode==='desktop'?f.api.api('/api/offer',{method:'POST',body:JSON.stringify(desc)},f.secret):f.api.padAnswer(f.secret,desc);
  await submit();f.events.length=0;f.clock.now+=20000;
  f.route.target=f.host;
  const discovery=holdDiscovery(f);
  let picked,graceOrder,submission;
  const finishGrace=armLoss(f,mode,()=>{graceOrder=++f.clock.order;picked=performance.now();submission=submit();});
  if(baseline)finishGrace();
  // A successful preflight must reach and authenticate the newly active host
  // while the original media peer is still within its grace window.
  const lookupOrder=await discovery.entered.promise;
  if(!baseline)assert.equal(submission,undefined);
  await pause(rtt);
  discovery.release.resolve();
  await discovery.answered.promise;
  if(!baseline)finishGrace();
  await submission;
  const offers=f.events.filter(x=>x.type==='offer'),queries=f.events.filter(x=>x.type==='runtime-query');
  assert.equal(offers.length,1);assert.equal(offers[0].dst,f.host);assert.equal(f.sockets.length,1);
  const lag=offers[0].time-picked;
  assert(baseline?lookupOrder>graceOrder:lookupOrder<graceOrder);
  assert(offers[0].order>graceOrder);
  assert(queries.every(q=>baseline?q.order>graceOrder:q.order<graceOrder));
  assert.equal(queries.length,baseline?2:15); // one idempotent request to each published address
  f.api.resetTransport(f.secret);
  console.log(mode,baseline?'baseline':'candidate','SDP dispatched',Math.round(lag),'ms after grace, authenticated broker RTT',rtt,'ms');
}
async function edges(){
  const f=await fixture(),send=()=>f.api.padAnswer(f.secret,{type:'offer',sdp:'v=0\r\n'});
  await send();f.events.length=0;
  f.api.warmForReconnect(f.secret);await send();
  assert.deepEqual(f.events.map(e=>e.type),['offer']);f.events.length=0;
  f.clock.now+=11100;
  f.env.document.hidden=true;f.api.warmForReconnect(f.secret);await send();
  assert.deepEqual(f.events.map(e=>e.type),['offer']);f.events.length=0;
  f.env.document.hidden=false;
  const refresh=holdDiscovery(f);
  f.api.warmForReconnect(f.secret);f.api.warmForReconnect(f.secret);
  await refresh.entered.promise;
  // This offer must finish while the fresh route answer is deliberately held.
  await send();
  refresh.release.resolve();await refresh.answered.promise;
  const queries=f.events.filter(e=>e.type==='runtime-query');
  assert.equal(queries.length,15);
  assert.deepEqual(new Set(queries.map(e=>e.dst)),new Set([f.host+'-media65',f.host+'-media64',f.host+'-media63',f.host+'-media62',f.host+'-media61',f.host+'-media60',f.host+'-media59',f.host+'-media58',f.host+'-media57',f.host+'-media56',f.host+'-media55',f.host+'-media54',f.host+'-media51',f.host,f.rolling]));
  assert.equal(f.events.filter(e=>e.type==='offer').length,1);
  f.clock.now+=21000;const old=holdDiscovery(f);
  f.api.warmForReconnect(f.secret);await old.entered.promise;
  f.listeners.get('diannow-network-change')(new Event('diannow-network-change'));f.route.target=f.host;f.route.gate=null;
  await send();assert.equal(f.sockets.length,2);assert.equal(f.events.at(-1).dst,f.host);
  old.release.resolve();await old.answered.promise;
  f.api.resetTransport(f.secret);
  console.log('Fresh lease, imminent expiry, concurrent read-only refresh, foreground guard and network retirement passed.');
}
async function canceledOfferKeepsRegistration(){
  const f=await fixture();
  const abort=new AbortController(),held={entered:deferred(),release:deferred()};
  f.route.heldOffer=held;
  const request=f.api.api('/api/offer',{method:'POST',body:'{"type":"offer","sdp":"v=0"}',signal:abort.signal},f.secret);
  const rejected=assert.rejects(request,{name:'AbortError'});
  await held.entered.promise;
  abort.abort();await rejected;
  f.route.heldOffer=null;
  held.release.resolve();
  const next=await f.api.api('/api/offer',{method:'POST',body:'{"type":"offer","sdp":"v=0"}'},f.secret);
  assert(next.ok);assert.equal(f.sockets.length,1);
  f.api.resetTransport(f.secret);
  console.log('Abort retires one offer while keeping the existing authenticated signaling socket.');
}
async function newestHostKeepsPriority(){
  const f=await fixture(), preferred=f.host+'-media65',older=f.host+'-media64';
  f.route.target=preferred;f.route.additional=[older];
  const preferredRead=deferred(),oldRead=deferred(),sendPreferred=deferred();
  let probe;
  f.env.setTimeout=(fn,ms)=>{if(ms===400)probe=fn;return {};};
  f.route.receive=async m=>{
    if(m.value.type!=='runtime-query')return false;
    if(m.dst===preferred){preferredRead.resolve();await sendPreferred.promise;}
    await m.socket.deliver(await m.socket.sealAnswer(m.id,m.dst,{type:'runtime',build:m.dst===preferred?65:64}));
    if(m.dst===older)oldRead.resolve();
    return true;
  };
  const response=f.api.api('/api/offer',{method:'POST',body:'{"type":"offer","sdp":"v=0"}'},f.secret);
  await preferredRead.promise;probe();await oldRead.promise;
  assert.equal(f.events.filter(e=>e.type==='offer').length,0);
  sendPreferred.resolve();assert((await response).ok);
  assert.deepEqual(f.events.filter(e=>e.type==='offer').map(e=>e.dst),[preferred]);
  f.api.resetTransport(f.secret);
  console.log('A faster legacy host cannot steal a session from the current registered host.');
}
async function rotatedHostDiscovery(){
  for(const path of ['current','primary','previous','legacy']){
    const f=await fixture(),current=f.host+'-media95',previous=f.host+'-media94',legacy=f.host+'-media65';
    f.secret.authEpoch='a'.repeat(32);
    f.route.target={current,primary:f.host,previous,legacy}[path];
    f.route.receive=async ({value,socket,id,dst})=>{
      if(value.type!=='runtime-query')return false;
      await socket.deliver(await socket.sealAnswer(id,dst,{type:'runtime',build:65}));
      return true;
    };
    const offer=()=>f.api.api('/api/offer',{method:'POST',body:'{"type":"offer","sdp":"v=0"}'},f.secret);
    const response=await offer();
    assert(response.ok);
    assert.deepEqual(f.events.filter(event=>event.type==='runtime-query').map(event=>event.dst),
      {current:[f.host,current],primary:[f.host],previous:[f.host,current,previous],legacy:[f.host,current,previous,legacy]}[path]);
    assert.deepEqual(f.events.filter(event=>event.type==='offer').map(event=>event.dst),[f.route.target]);
    if(path==='current'){
      f.route.target=f.host;f.events.length=0;
      await assert.rejects(offer(),/线路未注册/);
      assert((await offer()).ok);
      assert.deepEqual(f.events.map(event=>[event.type,event.dst]),[
        ['offer',current],['runtime-query',f.host],['offer',f.host],
      ]);
    }
    f.api.resetTransport(f.secret);
  }
  console.log('Viewer update prefers the active primary, retains rolling fallbacks and forgets a retired route.');
}
async function cellularStartup(){
  for(const scenario of ['current','previous','legacy-slot','primary','legacy','pad','redial']){
    const f=await fixture(),current=f.host+'-media95',previous=f.host+'-media94',legacySlot=f.host+'-media65',pad=scenario==='pad';
    f.secret.authEpoch='a'.repeat(32);
    f.env.window.diannowRoute.directOnly=false;
    f.route.target={current,previous,'legacy-slot':legacySlot}[scenario]||f.host;
    if(scenario==='redial'){
      f.route.failStartup=1;
      f.env.setTimeout=(fn,ms)=>{if(ms===200)setImmediate(fn);return {};};
    }
    const registration={build:95,answerCopy:1,answerInbox:1,offerReplayEpoch:'c'.repeat(32)};
    const settings={type:'ice-config',iceServers:[],relayAvailable:false,padProtocol:2};
    f.route.receive=async ({value,socket,id,dst})=>{
      const reply=value.type==='runtime-query'?{type:'runtime',...registration}:
        value.type==='epoch-offer'?{type:'answer',sdp:'v=0'}:
        scenario==='legacy'?settings:{...settings,...registration};
      await socket.deliver(await socket.sealAnswer(id,dst,reply));
      return true;
    };
    f.api.preconnect();f.api.preconnect();
    if(scenario==='primary')await new Promise(setImmediate);
    assert.equal(f.sockets.length,1,'Only one anonymous socket before validating the directory');
    assert.equal(f.events.length,0,'No credential or offer sent before validation');
    const config=pad?f.api.padServers(f.secret):f.api.waitForRelay(f.secret);
    const offer=f.api.padAnswer(f.secret,{type:'offer',sdp:'v=0'});
    assert(await config);assert.equal((await offer).sdp,'v=0');
    const request=pad?'pad-config':'ice-config';
    const expectedProbes={
      current:[f.host,current],
      previous:[f.host,current,previous],
      'legacy-slot':[f.host,current,previous,legacySlot],
    }[scenario]||[f.host];
    assert.deepEqual(f.events.filter(item=>item.type===request).map(item=>item.dst),expectedProbes,scenario);
    assert.deepEqual(f.events.map(item=>item.type),[
      ...expectedProbes.map(()=>request),...(scenario==='legacy'?['runtime-query']:[]),'epoch-offer'
    ],scenario);
    assert.equal(f.events.at(-1).dst,f.route.target);
    assert.equal(f.sockets.length,scenario==='redial'?2:1);
    f.api.resetTransport(f.secret);
  }
  {
    const f=await fixture(),waiting=deferred(),release=deferred(),timer=deferred();
    f.secret.authEpoch='a'.repeat(32);f.env.window.diannowRoute.directOnly=false;
    f.route.target=f.host;
    f.env.setTimeout=(fn,ms)=>{if(ms===750)timer.resolve(fn);return {};};
    f.route.receive=async ({value,socket,id,dst})=>{
      if(value.type==='ice-config'){waiting.resolve();await release.promise;}
      const reply=value.type==='runtime-query'?{type:'runtime',build:95}:
        value.type==='ice-config'?{type:'ice-config',build:95,iceServers:[],relayAvailable:true}:
        {type:'answer',sdp:'v=0'};
      await socket.deliver(await socket.sealAnswer(id,dst,reply));return true;
    };
    const config=f.api.waitForRelay(f.secret);
    await waiting.promise;
    const direct=f.api.padAnswer(f.secret,{type:'offer',sdp:'v=0'});
    (await timer.promise)();
    assert.equal((await direct).sdp,'v=0');
    assert.deepEqual(f.events.map(item=>item.type),['ice-config','runtime-query','offer']);
    release.resolve();assert.equal((await config).relayAvailable,true);
    f.api.resetTransport(f.secret);
  }
  {
    const f=await fixture(),waiting=deferred(),release=deferred(),timer=deferred();
    f.secret.authEpoch='a'.repeat(32);
    Object.assign(f.env.window.diannowRoute,{directOnly:false,mobileLink:()=>true});
    f.route.target=f.host;
    f.env.setTimeout=(fn,ms,...args)=>{if(ms===900)timer.resolve(()=>fn(...args));return {};};
    f.route.receive=async ({value,socket,id,dst})=>{
      assert.equal(value.type,'ice-config');waiting.resolve();await release.promise;
      await socket.deliver(await socket.sealAnswer(id,dst,{type:'ice-config',build:95,iceServers:[],relayAvailable:true}));
      return true;
    };
    const initial=f.api.api('/api/ice',{relayAttempt:true},f.secret);
    await waiting.promise;(await timer.promise)();
    assert.equal((await (await initial).json()).relayAvailable,false);
    const retry=f.api.api('/api/ice',{relayAttempt:true,tcpAttempt:true},f.secret);
    release.resolve();
    assert.equal((await (await retry).json()).relayAvailable,true);
    assert.deepEqual(f.events.map(item=>item.type),['ice-config']);
    f.api.resetTransport(f.secret);
  }
  console.log('Mobile configuration and offer share discovery, retain the authenticated epoch and tolerate a pre-registration close.');
}
async function approvedBeforeStatus(){
  const f=await fixture(),proof=deferred(),status=deferred(),timer=deferred();
  const request={host:f.host,key:f.secret.key,handle:'r-fixture',accessTarget:f.rolling};
  f.env.setTimeout=(fn,ms)=>{if(ms===1100)timer.resolve(fn);return {};};
  f.route.receive=async m=>{
    if(m.value.type!=='request-access')return false;
    (m.value.proof?proof:status).resolve(m);return true;
  };
  const approval=f.api.requestBrowser(request,'iPhone',{nonce:'test'});
  const sent=await proof.promise;
  (await timer.promise)();
  const read=await status.promise;
  const reply=(m,value)=>m.socket.sealAnswer(m.id,m.dst,{type:'access',...value}).then(packet=>m.socket.deliver(packet));
  await reply(sent,{approved:true,mediaBuild:86});
  assert((await approval).approved);
  await reply(read,{approved:false,challenge:{nonce:'test'}});
  await f.api.padAnswer(f.secret,{type:'offer',sdp:'v=0'});
  assert.deepEqual(f.events.map(item=>item.type),['request-access','request-access','offer']);
  f.api.resetTransport(f.secret);
}
async function resumeExistingOffer(){
  const f=await fixture(),sent=deferred();
  let redial;
  f.env.setTimeout=(fn,ms)=>{if(ms===200)redial=fn;return {};};
  f.route.receive=async m=>{
    if(m.value.type==='runtime-query'){
      await m.socket.deliver(await m.socket.sealAnswer(m.id,m.dst,{type:'runtime',build:56,answerCopy:1}));
      return true;
    }
    if(m.value.type==='offer'){sent.resolve(m);return true;}
    if(m.value.type==='answer-copy'){
      const original=await sent.promise;
      assert.equal(m.value.original,original.id);
      assert.equal(m.socket.id,original.socket.id);
      assert.equal(m.socket.token,original.socket.token);
      await m.socket.deliver(await m.socket.sealAnswer(original.id,m.dst,{type:'answer',sdp:'v=0-recovered'}));
      return true;
    }
    return false;
  };
  const answer=f.api.api('/api/offer',{method:'POST',body:'{"type":"offer","sdp":"v=0"}'},f.secret);
  const original=await sent.promise;
  original.socket.close();assert.equal(typeof redial,'function');redial();
  const response=await answer;
  assert.equal((await response.json()).sdp,'v=0-recovered');
  assert.equal(f.sockets.length,2);
  assert.equal(f.events.filter(e=>e.type==='offer').length,1);
  f.api.resetTransport(f.secret);
  console.log('Unexpected broker close resumed the same encrypted request with one SDP offer.');
}
async function cachedReturn(previous=false){
  const f=await fixture(),{env}=f;
  env.window.diannowRoute.directOnly=false;
  await f.api.api('/api/ice',{},f.secret);
  // Obtain the authenticated config through the real automatic-route API.
  const config=await f.api.waitForRelay(f.secret);
  assert.equal(config.type,'ice-config');
  f.listeners.get('pagehide')();
  assert.equal(f.sockets[0].readyState,3);
  f.events.length=0;
  const gate=holdDiscovery(f),start=performance.now();
  const queue=html.indexOf('function queueReconnect(stillNeeded)'),check=html.indexOf('function checkNetwork(');
  const body=i=>html.slice(i,html.indexOf('\n}',i)+2);
  let fire,submitted,offerReady;
  Object.assign(env,{intentional:false,connected:false,connecting:false,pairingKey:f.secret,pc:null,autoRetry:null,
    setTimeout(cb,ms){if(ms===100)fire=cb;return {};},
    connect(){
      submitted=(async()=>{
        await f.api.api('/api/ice',{},f.secret);
        await pause(80); // local offer assembly, for the timing observation only
        offerReady=++f.clock.order;
        await f.api.api('/api/offer',{method:'POST',body:'{"type":"offer","sdp":"v=0"}'},f.secret);
      })();
    }});
  vm.runInContext(body(queue)+'\n'+body(check)+'\ncheckNetwork(false)',env);
  assert.equal(typeof fire,'function');
  assert.equal(f.sockets.length,previous?1:2,'registration begins during resume debounce');
  const reply=gate.entered.promise.then(async order=>{await pause(rtt);gate.release.resolve();return order;});
  if(!previous)await gate.entered.promise;
  await pause(100);fire();await submitted;
  const lookup=await reply;
  assert(previous?lookup>offerReady:lookup<offerReady);
  const offers=f.events.filter(e=>e.type==='offer');
  assert.equal(offers.length,1);assert.equal(f.sockets.length,2);
  assert.equal(f.events.filter(e=>e.type==='ice-config').length,0,'valid ICE configuration was reused');
  f.api.resetTransport(f.secret);
  console.log('cached return',previous?'baseline':'candidate',Math.round(offers[0].time-start),'ms to dispatch one SDP (100ms debounce, 80ms local setup, 240ms discovery)');
}
async function authenticatedPreparing(){
  const f=await fixture(),value={type:'answer-preparing'},at=Date.now();
  let calls=0;
  function start(){
    const gate={entered:deferred(),release:deferred()};f.route.heldOffer=gate;
    const response=f.api.api('/api/offer',{method:'POST',body:JSON.stringify({type:'offer',sdp:'v=0'}),onAnswerPreparing(){calls++;}},f.secret);
    return {gate,response};
  }
  const first=start(),{id,dst,socket}=await first.gate.entered.promise;
  const valid=await socket.sealAnswer(id,dst,value,at);
  await socket.deliver({...valid,src:f.host});
  await socket.deliver({...valid,payload:{...valid.payload,connectionId:'mc_unrelated'}});
  await socket.deliver(await socket.sealAnswer(id,dst,value,at-120500));
  const corrupt=structuredClone(valid),changed=from(corrupt.payload.metadata.box);
  changed[0]^=1;corrupt.payload.metadata.box=b64(changed);await socket.deliver(corrupt);
  await socket.onmessage({data:JSON.stringify(valid)},true);
  assert.equal(calls,0,'only a verified current primary reply can signal progress');
  await socket.deliver(valid);await socket.deliver(valid);await socket.deliver(await socket.sealAnswer(id,dst,value,at-25));
  assert.equal(calls,1,'replayed or older evidence must not signal fresh progress');
  await socket.deliver(await socket.sealAnswer(id,dst,value,at+1));
  assert.equal(calls,2,'fresh evidence for this request is forwarded');
  first.gate.release.resolve();await first.response;
  const second=start(),next=await second.gate.entered.promise;
  await socket.deliver(valid);
  const renamed=structuredClone(valid);renamed.payload.connectionId=next.id;await socket.deliver(renamed);
  assert.equal(calls,2,'old request evidence cannot move to the next offer');
  const rejected=assert.rejects(second.response,/配对信令已断开/);
  f.api.resetTransport(f.secret);
  await next.socket.onmessage({data:JSON.stringify(await next.socket.sealAnswer(next.id,next.dst,value))});
  second.gate.release.resolve();await rejected;
  assert.equal(calls,2,'canceled transport cannot deliver new progress');
  assert.equal(f.events.filter(e=>e.type==='offer').length,2);assert.equal(f.sockets.length,1);
  console.log('Authenticated, per-request, primary-only progress passed ciphertext, age, replay, successor and cancellation checks.');
}
async function offerDelivery(mode){
  const f=await fixture(),epoch='a'.repeat(32),changed='b'.repeat(32),offers=[],reads=[],timers=[];
  const first=deferred(),firstRead=deferred(),second=deferred();
  const supported=mode!=='legacy',advertised=mode==='bad-advertisement'?'invalid':supported?epoch:undefined;
  const options={method:'POST',body:JSON.stringify({type:'offer',sdp:'v=0\r\n'})};
  const hello={answerCopy:1,offerReplayEpoch:advertised};
  f.env.setTimeout=(fn,ms)=>{const t={fn,ms};timers.push(t);return t;};
  f.env.clearTimeout=t=>{if(t)t.canceled=true;};
  f.route.receive=async m=>{
    if(m.value.type==='runtime-query'||m.value.type==='request-access'){
      const value=m.value.type==='runtime-query'?{type:'runtime',build:65}:{type:'access',approved:true,mediaBuild:65};
      await m.socket.deliver(await m.socket.sealAnswer(m.id,m.dst,{...value,...hello}));return true;
    }
    if(m.value.type==='answer-copy'){reads.push(m.value);firstRead.resolve();return true;}
    offers.push(m);(offers.length===1?first:second).resolve();return true;
  };
  if(mode==='enrolled'){
    const request={host:f.host,key:f.secret.key,handle:'r-fixture',accessTarget:f.rolling};
    const approved=await f.api.requestBrowser(request,'iPad',{nonce:'test'});
    assert(approved.approved);
  }
  if(mode==='bootstrap')f.secret.handle='r-fixture';
  const response=f.api.api('/api/offer',options,f.secret);
  await first.promise;
  const m=offers[0],fp=b64(await webcrypto.subtle.digest('SHA-256',from(m.packet.payload.metadata.box)));
  const proof=await m.socket.sealAnswer(m.id,m.dst,{type:'offer-missing',fingerprint:fp,offerReplayEpoch:epoch});
  const resend=()=>m.socket.deliver(proof);
  const complete=async()=>{await m.socket.deliver(await m.socket.sealAnswer(m.id,m.dst,{type:'answer',sdp:'v=0'}));assert((await response).ok);};
  if(!supported||mode==='bootstrap'||mode==='bad-advertisement'){
    assert.equal(m.value.type,'offer');assert.equal(m.value.offerReplayEpoch,undefined);
    await resend();await complete();assert.equal(f.api.signalStats().redeliveries,0);f.api.resetTransport(f.secret);return;
  }
  assert.equal(m.value.type,'epoch-offer');assert.equal(m.value.offerReplayEpoch,epoch);assert.equal(m.value.answerCopy,1);
  await resend();assert.equal(f.api.signalStats().redeliveries,0,'no missing query has been sent');
  const timer=timers.find(t=>!t.canceled&&t.ms===1000);assert(timer);
  f.clock.now+=1000;timer.fn();await firstRead.promise;
  assert.equal(reads[0].checkMissing,true);assert.equal(reads[0].offerReplayEpoch,epoch);
  assert.equal(reads[0].viaInbox,false);assert.equal(reads[0].fingerprint,fp);assert.equal(reads[0].original,m.id);
  if(mode==='canceled'){
    const failed=assert.rejects(response);f.api.resetTransport(f.secret);await failed;
    await m.socket.onmessage({data:JSON.stringify(proof)});assert.equal(f.api.signalStats().redeliveries,0);return;
  }
  if(mode==='progress')await m.socket.deliver(await m.socket.sealAnswer(m.id,m.dst,{type:'answer-preparing'}));
  if(mode==='expired')f.clock.now+=5501;
  await m.socket.deliver({...proof,src:f.host});
  await m.socket.deliver({...proof,payload:{...proof.payload,connectionId:'mc_other'}});
  await m.socket.onmessage({data:JSON.stringify(proof)},true);
  for(const [fingerprint,offerReplayEpoch] of [[fp,changed],['invalid',epoch]]){
    await m.socket.deliver(await m.socket.sealAnswer(m.id,m.dst,{type:'offer-missing',fingerprint,offerReplayEpoch}));
  }
  const bad=structuredClone(proof),corrupt=from(bad.payload.metadata.box);corrupt[0]^=2;bad.payload.metadata.box=b64(corrupt);
  await m.socket.deliver(bad);assert.equal(f.api.signalStats().redeliveries,0);
  await Promise.all([resend(),resend()]);
  if(mode==='progress'||mode==='expired')assert.equal(f.api.signalStats().redeliveries,0);
  else{
    await second.promise;assert.equal(f.api.signalStats().redeliveries,1);
    assert.equal(offers[1].raw,m.raw,'identical full JSON, ciphertext, nonce, and request id');
    assert.equal(offers[1].socket,m.socket);
  }
  await complete();await resend();
  assert.equal(offers.length,mode==='progress'||mode==='expired'?1:2);
  assert.equal(f.sockets.length,1);
  if(mode==='enrolled')assert(!f.events.some(e=>e.type==='runtime-query'),'fresh access reused its own authenticated route');
  f.api.resetTransport(f.secret);
}
async function compressedOffer(){
  const media='v=0\r\n'+'a=rtpmap:96 VP8/90000\r\na=rtcp-fb:96 nack pli\r\n'.repeat(290);
  const sizes=[];
  for(const variant of ['legacy','gzip','unsupported','failed']){
    const f=await fixture(),epoch='c'.repeat(32);
    const opts={type:'offer',sdp:media};
    let admitted=0,sends=0;
    f.env.CompressionStream=variant==='unsupported'?undefined:variant==='failed'?class{constructor(){throw Error('No gzip')}}:CompressionStream;
    f.route.receive=async m=>{
      if(m.value.type==='runtime-query'){
        const hello={type:'runtime',build:95,answerCopy:1,offerReplayEpoch:epoch,offerGzip:Number(variant!=='legacy')};
        await m.socket.deliver(await m.socket.sealAnswer(m.id,m.dst,hello));return true;
      }
      assert.equal(m.value.type,'epoch-offer');
      assert.equal(m.value.sdp,media);
      assert.equal(m.compressed,variant==='gzip');
      assert.equal(sends,1,'send hook must run before an answer arrives');
      sizes.push(m.raw.length);admitted++;
      await m.socket.deliver(await m.socket.sealAnswer(m.id,m.dst,{type:'answer',sdp:'v=0'}));return true;
    };
    await f.api.api('/api/offer',{method:'POST',onSent:()=>sends++,body:JSON.stringify(opts)},f.secret);
    assert.equal(admitted,1);
    f.api.resetTransport(f.secret);
  }
  assert(sizes[1]<sizes[0]/3&&sizes[2]===sizes[0]&&sizes[3]===sizes[0]);
  console.log('Synthetic offer bytes without/with gzip:',sizes[0],sizes[1]);
}
const returnBaseline=process.argv.includes('--return-baseline');
const pending=returnBaseline?cachedReturn(true):Promise.all([run('desktop'),run('pad'),...(!baseline?[compressedOffer(),edges(),cachedReturn(),authenticatedPreparing(),canceledOfferKeepsRegistration(),newestHostKeepsPriority(),rotatedHostDiscovery(),cellularStartup(),approvedBeforeStatus(),resumeExistingOffer(),
  Promise.all(['dropped','enrolled','progress','expired','canceled','legacy','bootstrap','bad-advertisement'].map(offerDelivery)).then(()=>console.log('One byte-identical redelivery after authenticated, per-registration missing proof. Verified fresh enrollment, legacy, cancellation, expiry, tampering, duplicate reports and active preparation.'))]:[])]);
let timeout;
const deadlock=new Promise((_,reject)=>{timeout=setTimeout(()=>reject(Error('Signaling fixture stalled before its expected protocol event')),20000);});
try{await Promise.race([pending,deadlock]);}finally{clearTimeout(timeout);}
