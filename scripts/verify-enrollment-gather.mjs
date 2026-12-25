import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import {webcrypto} from 'node:crypto';

const js=fs.readFileSync(new URL('../wifi/recovery.js',import.meta.url),'utf8');
const stun=[{urls:'stun:local.invalid'}];
function setup({pad=false,hidden=false,unsupported=false}={}){
 const win=new EventTarget(),doc=new EventTarget(),timers=new Map(),frames=new Map(),peers=[];let id=0;
 win.diannowRoute={stun};win.diannowMode={isPad:pad};doc.hidden=hidden;
 class Peer extends EventTarget{
  constructor(config){super();this.config=config;this.closed=false;peers.push(this);}
  createDataChannel(){return {readyState:'connecting'};}
  addTransceiver(){if(unsupported)throw Error('media unsupported');return {};}
  async createOffer(){return {type:'offer',sdp:''};}
  async setLocalDescription(){}
  close(){this.closed=true;}
 }
 const storage=new Map();
 const localStorage={getItem:k=>storage.get(k),setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)};
 vm.runInNewContext(js,{window:win,document:doc,navigator:{onLine:true},RTCPeerConnection:Peer,Date,localStorage,
   requestAnimationFrame:cb=>{frames.set(++id,cb);return id;},cancelAnimationFrame:i=>frames.delete(i),
   setTimeout:(cb,ms)=>{timers.set(++id,{cb,ms});return id;},clearTimeout:i=>timers.delete(i),clearInterval(){}});
 const api=win.diannowRecovery,life=new AbortController();
 const run=ms=>{for(const [key,timer] of [...timers])if(timer.ms===ms){timers.delete(key);timer.cb();}};
 const paint=()=>{for(const [key,cb] of [...frames]){frames.delete(key);cb();}run(0);};
 return {api,peers,win,doc,paint,life,run};
}
{
 const html=fs.readFileSync(new URL('../wifi/index.html',import.meta.url),'utf8');
 const start=html.match(/const returningDirect=([^;]+);/)?.[1];
 const decision=html.match(/(forceRelay\|\|\(returningDirect[^,]+),retryDirect\?previousPeer/)?.[1];
 assert.ok(start&&decision);
 const x=setup();x.win.diannowRoute.mobileLink=()=>true;
 const choose=(update={})=>vm.runInNewContext('const returningDirect='+start+';'+decision,{
   window:x.win,attemptedMedia:false,retryDirect:false,mobile:true,attemptRoute:'direct',forceRelay:false,
   fullGather:false,separateOnRetry:false,...update});
 assert.equal(choose(),false);
 x.api.rememberDirectPath(true);
 assert.equal(choose(),true);
 assert.equal(choose({attemptRoute:'mixed'}),false);
 assert.equal(choose({attemptedMedia:true,separateOnRetry:true}),false);
 assert.equal(choose({attemptedMedia:true,retryDirect:true}),false);
 assert.equal(choose({attemptRoute:'tcp',forceRelay:true}),true);
 x.api.afterProof(x.life.signal);x.paint();
 assert.equal(x.peers[0].config.bundlePolicy,'balanced');
 const slot=x.api.take(stun,false,choose());
 assert.equal(slot.peer,x.peers[0]);assert.equal(slot.separate,true);
 const old=slot.peer;
 x.api.prepareReconnect(old);x.paint();
 const retry=x.api.take(stun,true,false,old);
 assert.equal(retry.peer.config.bundlePolicy,'max-bundle');
 x.api.rememberDirectPath(false);assert.equal(choose(),false);
 assert.ok(html.includes('画面帧间隔 P95（5 秒，含保活）'));
 assert.ok(html.indexOf('最近操作确认')<html.indexOf('画面帧间隔 P95'));
}
for(const reason of ['denied','offline','pagehide','hidden','timeout','network']){
 const x=setup();x.api.afterProof(x.life.signal);assert.equal(x.peers.length,0);
 x.paint();assert.equal(x.peers.length,1);
 if(reason==='denied')x.life.abort();else if(reason==='timeout')x.run(6500);
 else if(reason==='hidden'){x.doc.hidden=true;x.doc.dispatchEvent(new Event('visibilitychange'));}
 else if(reason==='network')x.api.discard();else x.win.dispatchEvent(new Event(reason));
 assert(x.peers[0].closed,reason);
 x.api.take(stun);assert.equal(x.peers.length,2);
}
{
 const x=setup(),old={},other={};
 x.api.prepareReconnect(old);x.paint();x.api.prepareReconnect(old);x.paint();
 assert.equal(x.peers.length,1);assert.equal(x.api.preparedFor(old),true);
 x.api.cancelReconnect(other);assert(!x.peers[0].closed);
 const slot=x.api.take(stun,true,false,old);assert.equal(slot.peer,x.peers[0]);
 x.api.cancelReconnect(old);x.run(6500);assert(!slot.peer.closed);
}
for(const reason of ['recovered','switched','expired','other-peer','relay-config','separate','fresh-login']){
 const x=setup(),old={};x.api.prepareReconnect(old);x.paint();const local=x.peers[0];
 if(reason==='recovered')x.api.cancelReconnect(old);
 if(reason==='switched')x.api.discard();
 if(reason==='expired')x.run(6500);
 const servers=reason==='relay-config'?[{urls:'turn:local.invalid'}]:stun;
 const previous=reason==='other-peer'?{}:reason==='fresh-login'?null:old;
 const slot=x.api.take(servers,true,reason==='separate',previous);
 assert.notEqual(slot.peer,local,reason);assert(local.closed,reason);
}
for(const opts of [{pad:true},{hidden:true}]){
 const x=setup(opts);x.api.afterProof(x.life.signal);x.paint();assert.equal(x.peers.length,0);
}
for(const policy of [{relayOnly:true},{mobileLink:()=>true},{mobileLink:()=>true,directOnly:true}]){
 const x=setup();Object.assign(x.win.diannowRoute,policy);
 x.api.afterProof(x.life.signal);x.paint();
 assert.equal(x.peers.length,policy.directOnly?1:0,'Skip a direct preflight that would be discarded by mixed or relay-only setup');
 x.life.abort();
}
{
 const x=setup();x.api.afterProof(x.life.signal);x.life.abort();x.paint();assert.equal(x.peers.length,0);
}
{
 const x=setup();x.api.afterProof(x.life.signal);x.paint();x.api.afterProof(x.life.signal);x.paint();
 const result=x.api.take([{urls:['stun:local.invalid']}],false,false);assert.equal(result.peer,x.peers[0]);
 x.run(6500);x.life.abort();assert.equal(x.peers.length,1);assert(!result.peer.closed);
}
for(const [servers,lost,separate] of [[[{urls:'turn:local.invalid'}],false,false],[stun,true,false],[stun,false,true]]){
 const x=setup();x.api.afterProof(x.life.signal);x.paint();const result=x.api.take(servers,lost,separate);
 assert.equal(result.peer,x.peers[1]);assert(x.peers[0].closed);
}
{
 const x=setup({unsupported:true});x.api.afterProof(x.life.signal);x.paint();assert(x.peers[0].closed);
}
{
 const win=new EventTarget(),wire=[],log=[];let sent;
 const warmed=new Promise(resolve=>{sent=resolve;});
 win.diannowRoute={stun};win.diannowRecovery={afterProof(){log.push('prepare');sent();}};
 class Socket{
  static OPEN=1;readyState=1;
  constructor(url){this.id=new URL(url).searchParams.get('id');queueMicrotask(()=>this.onmessage({data:'{"type":"OPEN"}'}));}
  send(frame){wire.push({outer:JSON.parse(frame),id:this.id});log.push('sent');}
  close(){this.readyState=3;}
 }
 vm.runInNewContext(fs.readFileSync(new URL('../wifi/signal.js',import.meta.url),'utf8'),{
  window:win,TextEncoder,TextDecoder,crypto:webcrypto,WebSocket:Socket,URL,URLSearchParams,btoa,atob,
  setTimeout,clearTimeout,setInterval,clearInterval,performance,Date});
 const encoder=new TextEncoder(),master=await webcrypto.subtle.generateKey({name:'HMAC',hash:'SHA-256'},false,['sign']);
 const host='dn24-'+'1'.repeat(32),request={key:master,host,accessTarget:host,handle:'r-'+'2'.repeat(32),pub:'QA'};
 const pending=win.diannowWifi.requestBrowser(request,'iPad',{nonce:'mock nonce',proof:'mock proof'},new AbortController().signal);
 pending.catch(()=>{});
 try{
  await Promise.race([warmed,new Promise((_,reject)=>{const timer=setTimeout(()=>reject(Error('Missing preparation hook')),1500);timer.unref();})]);
  assert.deepEqual(log,['sent','prepare']);assert.equal(wire.length,1);
  const {outer,id}=wire[0],packet=outer.payload.metadata;
  const bytes=await webcrypto.subtle.sign('HMAC',master,encoder.encode('DIANNOW/1/offer'));
  const aes=await webcrypto.subtle.importKey('raw',bytes,'AES-GCM',false,['decrypt']);
  const aad=encoder.encode(['DIANNOW/1','OFFER',id,host,outer.payload.connectionId].join('|'));
  const clear=await webcrypto.subtle.decrypt({name:'AES-GCM',iv:Buffer.from(packet.iv,'base64url'),additionalData:aad},aes,Buffer.from(packet.box,'base64url'));
  const auth=JSON.parse(new TextDecoder().decode(clear)).value;assert.equal(auth.type,'request-access');assert.equal(auth.proof.proof,'mock proof');
 }finally{win.diannowWifi.resetTransport(request);await pending.catch(()=>{});}
}
console.log('Provisional local gathering passed proof-send ordering, paint, denial, cleanup, exact direct reuse, fallback and device-mode checks.');
