import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

const recovery=readFileSync(new URL('../wifi/recovery.js',import.meta.url),'utf8');
const ipv4='a=candidate:1 1 UDP 1 203.0.113.4 1234 typ srflx raddr 192.0.2.1 rport 1234';
const ipv6='a=candidate:2 1 udp 2 2001:db8::1 1234 typ host';
const relay='a=candidate:3 1 UDP 3 198.51.100.4 1999 typ relay raddr 0.0.0.0 rport 0';
const video=(...candidates)=>['m=video 9 UDP/TLS/RTP/SAVPF 96',...candidates].join('\r\n')+'\r\n';
const control=(...candidates)=>['m=application 9 UDP/DTLS/SCTP webrtc-datachannel',...candidates].join('\r\n')+'\r\n';

function fixture(relayOnly=false,Peer=EventTarget){
  let now=0,id=0;
  const pending=new Map(),storage=new Map();
  const window=new EventTarget(),pc=new EventTarget();
  window.diannowRoute={relayOnly};
  pc.iceGatheringState='gathering';pc.signalingState='have-local-offer';
  const setTimeout=(action,delay)=>{pending.set(++id,{at:now+delay,action});return id;};
  const clearTimeout=timer=>pending.delete(timer);
  vm.runInNewContext(recovery,{window,RTCPeerConnection:Peer,Date:{now:()=>100000+now},performance:{now:()=>now},
    setTimeout,clearTimeout,localStorage:{
      getItem:key=>storage.get(key),setItem:(key,value)=>storage.set(key,value),removeItem:key=>storage.delete(key)
    }});
  function update(body){
    pc.localDescription={type:'offer',sdp:body};
    pc.dispatchEvent(new Event('icecandidate'));
  }
  const flush=()=>new Promise(resolve=>setImmediate(resolve));
  async function advance(target){
    while(true){
      const next=[...pending].sort((a,b)=>a[1].at-b[1].at)[0];
      if(!next||next[1].at>target)break;
      pending.delete(next[0]);now=next[1].at;next[1].action();
      await flush();
    }
    now=target;
    await flush();
  }
  async function gather({peer=pc,mixed=false,pad=false,separate=false}={}){
    const api=window.diannowRecovery;
    const result={at:null,sdp:null};
    (pad?api.gatherPad(peer,mixed):api.gather({peer,local:Promise.resolve(),separate},mixed)).then(()=>{
      result.at=now;result.sdp=peer.localDescription?.sdp??null;
    });
    await flush();
    return result;
  }
  return {window,pc,gather,advance,flush,update,api:window.diannowRecovery};
}

for(const pad of [false,true]){
  const mixed=fixture();
  const sdp=pad?control:video;
  mixed.update(sdp(relay));
  const proved=await mixed.gather({mixed:true,pad});
  await mixed.advance(480);
  assert.equal(proved.at,null,'A quick TURN path must not exclude a slightly later public IPv4 candidate');
  mixed.update(sdp(relay,ipv4));
  await mixed.advance(560);
  assert.equal(proved.at,560);
  assert.ok(proved.sdp.includes('typ srflx'));

  const onlyRelay=fixture();
  onlyRelay.update(sdp(relay));
  const fallback=await onlyRelay.gather({mixed:true,pad});
  await onlyRelay.advance(900);
  assert.equal(fallback.at,900,'Automatic fallback must retain its bounded deadline');

  const ipv6Ready=fixture();
  ipv6Ready.update(sdp(ipv6));
  const early=await ipv6Ready.gather({pad});
  await ipv6Ready.advance(160);
  assert.equal(early.at,160,'Routable native IPv6 need not wait on a slow IPv4 STUN server');

  const stableIPv6=fixture();
  stableIPv6.update(sdp(relay,ipv6));
  const mixedIPv6=await stableIPv6.gather({mixed:true,pad});
  await stableIPv6.advance(160);
  assert.equal(mixedIPv6.at,160,'Mixed mode retains both native IPv6 and relay');

  const mobile=fixture();
  mobile.window.diannowRoute.mobileLink=()=>true;
  mobile.update(sdp(ipv4));
  const ready=await mobile.gather({mixed:true,pad});
  await mobile.advance(1099);assert.equal(ready.at,null);
  await mobile.advance(1100);assert.equal(ready.at,1100,'A mapped cellular path need not exhaust the TURN timer');

  const lateRelay=fixture();
  lateRelay.window.diannowRoute.mobileLink=()=>true;
  lateRelay.update(sdp(ipv4));
  const both=await lateRelay.gather({mixed:true,pad});
  await lateRelay.advance(800);lateRelay.update(sdp(ipv4,relay));
  await lateRelay.advance(880);assert.equal(both.at,880);
  assert.ok(both.sdp.includes('typ relay'));

  const unproven=fixture();
  unproven.window.diannowRoute.mobileLink=()=>true;
  unproven.update(sdp(ipv6.replace('2001:db8::1','local-only.local')));
  const full=await unproven.gather({mixed:true,pad});
  await unproven.advance(1500);assert.equal(full.at,null,'mDNS alone must not shorten mixed gathering');

  for(const mobileLink of [undefined,()=>false]){
    const nonMobile=fixture();
    if(mobileLink)nonMobile.window.diannowRoute.mobileLink=mobileLink;
    nonMobile.update(sdp(ipv4));
    const fast=await nonMobile.gather({mixed:true,pad});
    await nonMobile.advance(1099);assert.equal(fast.at,null);
    await nonMobile.advance(1100);
    assert.equal(fast.at,1100,'Non-mobile and unknown-link peers with routable direct candidates need not exhaust the mixed TURN timer');
  }

  const nonMobileLateRelay=fixture();
  nonMobileLateRelay.window.diannowRoute.mobileLink=()=>false;
  nonMobileLateRelay.update(sdp(ipv4));
  const nonMobileBoth=await nonMobileLateRelay.gather({mixed:true,pad});
  await nonMobileLateRelay.advance(800);nonMobileLateRelay.update(sdp(ipv4,relay));
  await nonMobileLateRelay.advance(880);assert.equal(nonMobileBoth.at,880);
  assert.ok(nonMobileBoth.sdp.includes('typ relay'),'Non-mobile direct grace must still allow a late TURN candidate');

  const nonMobilePrivate=fixture();
  nonMobilePrivate.window.diannowRoute.mobileLink=()=>false;
  nonMobilePrivate.update(sdp(ipv6.replace('2001:db8::1','192.168.1.3')));
  const nonMobileFull=await nonMobilePrivate.gather({mixed:true,pad});
  await nonMobilePrivate.advance(pad?2599:3399);
  assert.equal(nonMobileFull.at,null,'Private candidates must preserve the full mixed deadline');
  await nonMobilePrivate.advance(pad?2600:3400);
  assert.equal(nonMobileFull.at,pad?2600:3400);

  const forced=fixture(true);
  forced.window.diannowRoute.mobileLink=()=>false;
  forced.update(sdp(ipv4));
  const forcedWait=await forced.gather({mixed:true,pad});
  await forced.advance(pad?2599:3399);
  assert.equal(forcedWait.at,null,'Forced relay must not shorten on direct candidates');
  await forced.advance(pad?2600:3400);
  assert.equal(forcedWait.at,pad?2600:3400);
}

for(const address of ['fe80::1','fd00::2','redacted.local','192.168.1.3']){
  const local=fixture();
  local.update(video(ipv6.replace('2001:db8::1',address)));
  const gathered=await local.gather();
  await local.advance(1300);
  assert.equal(gathered.at,null,'Private or redacted candidates are not proof of a routable link');
  await local.advance(1350);
  assert.equal(gathered.at,1350);
}

{
  const separate=fixture();
  separate.update(video(ipv6)+control());
  const complete=await separate.gather({separate:true});
  await separate.advance(200);
  assert.equal(complete.at,null,'A separate control transport also needs candidates');
  separate.update(video(ipv6)+control(ipv4));
  await separate.advance(360);
  assert.equal(complete.at,360);
}
{
  const splitMixed=fixture();
  splitMixed.window.diannowRoute.mobileLink=()=>false;
  splitMixed.update(video(ipv4)+control());
  const waiting=await splitMixed.gather({mixed:true,separate:true});
  await splitMixed.advance(1200);
  assert.equal(waiting.at,null,'Split mixed gathering must wait until the control section also has a routable direct candidate');
  splitMixed.update(video(ipv4)+control(ipv4));
  await splitMixed.advance(1499);
  assert.equal(waiting.at,null,'A newly direct-ready split offer keeps the 300 ms minimum late-TURN grace');
  await splitMixed.advance(1500);
  assert.equal(waiting.at,1500,'Split mixed gathering finishes once both required sections have direct candidates and grace elapses');
}
{
  const splitLateRelay=fixture();
  splitLateRelay.window.diannowRoute.mobileLink=()=>false;
  splitLateRelay.update(video(ipv6)+control(ipv4));
  const both=await splitLateRelay.gather({mixed:true,separate:true});
  await splitLateRelay.advance(800);
  splitLateRelay.update(video(ipv6,relay)+control(ipv4,relay));
  await splitLateRelay.advance(959);assert.equal(both.at,null);
  await splitLateRelay.advance(960);assert.equal(both.at,960);
  assert.ok(both.sdp.includes('typ relay'));
}
{
  const manual=fixture(true);
  manual.update(control(relay.replace(' UDP ',' TCP ')+' tcptype passive'));
  const ready=await manual.gather({mixed:true,pad:true});
  await manual.advance(85);
  assert.equal(ready.at,85,'Explicit relay does not wait for an excluded direct path');
}
{
  const hint=fixture();
  assert.equal(hint.api.hasRecentDirectPath(),false);
  hint.api.rememberDirectPath(true);
  assert.equal(hint.api.hasRecentDirectPath(),true);
  hint.window.dispatchEvent(new Event('diannow-network-change'));
  assert.equal(hint.api.hasRecentDirectPath(),false);
  hint.api.rememberDirectPath(true);
  hint.window.dispatchEvent(new Event('offline'));
  assert.equal(hint.api.hasRecentDirectPath(),false);
  hint.api.rememberDirectPath(true);
  await hint.advance(90000);
  assert.equal(hint.api.hasRecentDirectPath(),false);
  hint.api.rememberDirectPath(true);
  hint.api.rememberDirectPath(false);
  assert.equal(hint.api.hasRecentDirectPath(),false);
}

console.log('Verified public IPv6, delayed mapped IPv4, bounded relay, separate control and route-hint lifecycle for desktop and touchpad.');

{
  const servers=[
    {urls:['stun:primary.invalid','stun:spare.invalid']},
    {urls:['turn:bad.invalid:0','turn:first.invalid:3478?transport=tcp'],username:'one',credential:'A'},
    {urls:['turns:second.invalid:443','turn:second.invalid:3478?transport=udp'],username:'two',credential:'B'}
  ];
  const configs=[];
  class LimitedPeer extends EventTarget{
    constructor(options){
      super();configs.push(options);
      if(options.iceServers.length>2||options.iceServers.some(s=>String(s.urls).includes('first.invalid')))throw new TypeError('Rejected URL list');
    }
  }
  const {api}=fixture(false,LimitedPeer);
  api.newPeer(servers,true);
  assert.equal(configs.length,3);
  assert.deepEqual(Array.from(configs.at(-1).iceServers,s=>[s.urls,s.username,s.credential]),
    [['stun:primary.invalid',undefined,undefined],['turns:second.invalid:443','two','B']]);
  assert(configs.every(config=>config.iceTransportPolicy==='all'&&config.bundlePolicy==='balanced'));
  configs.length=0;
  api.newPeer(servers,false,true);
  assert(configs.every(config=>config.iceTransportPolicy==='relay'&&config.bundlePolicy==='max-bundle'));
  assert.deepEqual(Array.from(configs.at(-1).iceServers,s=>s.urls),['turns:second.invalid:443']);
  let denied=0;
  const noPermission=fixture(false,class{constructor(){denied++;throw Object.assign(Error('denied'),{name:'NotAllowedError'});}});
  assert.throws(()=>noPermission.api.newPeer(servers),/denied/);
  assert.equal(denied,1);
}

const credentials='a=ice-ufrag:current\r\na=ice-pwd:fixtureonlyfixtureonlyfixture\r\n';
const local='v=0\r\n'+video('a=mid:video',credentials.trim(),'a=end-of-candidates')+
  control('a=mid:input',credentials.trim(),'a=end-of-candidates');
const emit=(pc,line,mid='input',ufrag='current')=>pc.dispatchEvent(Object.assign(new Event('icecandidate'),
  {candidate:{candidate:line.slice(2),sdpMid:mid,sdpMLineIndex:1,usernameFragment:ufrag}}));
{
  const {api,window,advance}=fixture();
  const peer=api.newPeer([]);
  peer.localDescription={type:'offer',sdp:local};
  api.rememberDirectPath(true);api.localOffer(peer);
  assert.equal(api.hasRecentDirectPath(),false);
  assert.equal(api.nextRoute('mixed'),'tcp');
  assert.equal(api.nextRoute('tcp'),'mixed');
  const tcp=api.newPeer([],false,false,true);
  tcp.localDescription={type:'offer',sdp:control(relay)};
  api.localOffer(tcp,true);assert.equal(api.nextRoute('tcp'),'mixed');
  window.dispatchEvent(new Event('diannow-network-change'));
  assert.equal(api.nextRoute('tcp'),'direct');
  api.localOffer(peer);await advance(30000);
  assert.equal(api.nextRoute('tcp'),'direct');
  api.localOffer(peer);api.rememberDirectPath(true);
  assert.equal(api.nextRoute('tcp'),'direct');
}
{
  const {api}=fixture();
  const peer=api.newPeer([]);
  peer.localDescription={type:'offer',sdp:local};
  emit(peer,relay,'video','old');emit(peer,relay,'unknown');
  emit(peer,relay+'\r\na=unexpected');emit(peer,ipv4);
  emit(peer,ipv4+' generation 0 network-id 1');
  emit(peer,relay,'video');
  const offer=api.localOffer(peer);
  assert.equal(offer.sdp.split('a=candidate:').length,3);
  assert(!offer.sdp.includes('unexpected'));
  assert(offer.sdp.includes(relay+'\r\na=end-of-candidates\r\nm=application'));
  assert(offer.sdp.endsWith(ipv4+'\r\na=end-of-candidates\r\n'));
  assert.equal(offer.reverse,false);
  assert.equal(api.iceDiagnostic().iceStage,'mixed');
  assert.equal(peer.localDescription.sdp,local);
}
{
  const {api,window}=fixture();
  const peer=api.newPeer([],false,false,true);
  peer.localDescription={type:'offer',sdp:local};
  assert.equal(api.localOffer(peer).reverse,false,'Ordinary gathering waits for the TCP attempt before reverse ICE');
  const offer=api.localOffer(peer,true);
  assert.equal(offer.reverse,true);
  assert(!offer.sdp.includes('a=end-of-candidates'));
  assert.equal(api.iceDiagnostic().iceCount,0);
  for(const policy of ['relayOnly','directOnly']){
    window.diannowRoute[policy]=true;
    assert.equal(api.localOffer(peer,true).reverse,policy==='directOnly');
    window.diannowRoute[policy]=false;
  }
  peer.localDescription={type:'offer',sdp:'v=0\r\n'};
  assert.equal(api.localOffer(peer,true).reverse,false,'Invalid offers must not escape the address gate');
}
{
  const {api,advance}=fixture();
  const peer=api.newPeer([],false,false,true);
  peer.localDescription={type:'offer',sdp:'v=0\r\n'+control('a=mid:input',credentials.trim())};
  peer.iceGatheringState='gathering';peer.signalingState='have-local-offer';
  let done=false;
  api.gatherPad(peer,true).then(()=>done=true);
  await advance(4200);assert.equal(done,false);
  emit(peer,relay);
  await advance(4285);assert.equal(done,true);
  assert.equal(api.localOffer(peer,true).reverse,false);
  assert.equal(api.iceDiagnostic().iceStage,'relay');
  const deadlines=[];
  api.watchHandshake(peer,{sdp:control(relay)},true,ms=>deadlines.push(ms),()=>true,()=>{},true);
  assert.deepEqual(deadlines,[8500]);
  await advance(9700);
  peer.iceConnectionState='connected';peer.dispatchEvent(new Event('iceconnectionstatechange'));
  assert.deepEqual(deadlines,[8500,7200]);
  const missing=[];
  api.watchHandshake(peer,{sdp:control(ipv4)},true,ms=>missing.push(ms),()=>true,()=>{},true);
  assert.deepEqual(missing,[6500],'The longer TCP budget is reserved for two observed relay candidates');
}
{
  const {api,gather,advance}=fixture();
  const peer=api.newPeer([],false,false,true);
  peer.localDescription={type:'offer',sdp:'v=0\r\n'+video('a=mid:video',credentials.trim(),ipv4)};
  peer.iceGatheringState='gathering';peer.signalingState='have-local-offer';
  const tcp=await gather({peer,mixed:true});
  await advance(5799);assert.equal(tcp.at,null,'TCP fallback must preserve its 5800 ms deadline even when direct candidates exist');
  await advance(5800);assert.equal(tcp.at,5800);
}
{
  const {api,gather,advance}=fixture();
  const peer=api.newPeer([],false,false,true);
  peer.localDescription={type:'offer',sdp:'v=0\r\n'+video('a=mid:video',credentials.trim(),ipv4)};
  peer.iceGatheringState='gathering';peer.signalingState='have-local-offer';
  const tcpLate=await gather({peer,mixed:true});
  await advance(4200);assert.equal(tcpLate.at,null);
  emit(peer,relay,'video');
  await advance(4279);assert.equal(tcpLate.at,null);
  await advance(4280);assert.equal(tcpLate.at,4280);
  const offer=api.localOffer(peer,true);
  assert.equal(offer.reverse,false);
  assert.equal(api.iceDiagnostic().iceStage,'mixed');
  assert.ok(offer.sdp.includes('typ srflx')&&offer.sdp.includes('typ relay'));
}
{
  const {api,gather,advance}=fixture();
  const peer=api.newPeer([],false,true,false);
  peer.localDescription={type:'offer',sdp:'v=0\r\n'+video('a=mid:video',credentials.trim(),ipv4)};
  peer.iceGatheringState='gathering';peer.signalingState='have-local-offer';
  const forced=await gather({peer,mixed:true});
  await advance(3399);assert.equal(forced.at,null,'Peer-level forced relay must not shorten on direct candidates');
  await advance(3400);assert.equal(forced.at,3400);
}
{
  const {api,gather,advance}=fixture();
  const peer=api.newPeer([],false,true,false);
  peer.localDescription={type:'offer',sdp:'v=0\r\n'+video('a=mid:video',credentials.trim())};
  peer.iceGatheringState='gathering';peer.signalingState='have-local-offer';
  const forced=await gather({peer,mixed:true});
  emit(peer,ipv4,'video');
  await advance(100);assert.equal(forced.at,null,'Peer-level forced relay ignores direct candidate events');
  emit(peer,relay,'video');
  await advance(184);assert.equal(forced.at,null);
  await advance(185);assert.equal(forced.at,185,'Peer-level forced relay settles after 85 ms once a relay candidate arrives');
  const offer=api.localOffer(peer);
  assert.ok(offer.sdp.includes('typ relay'));
  assert.ok(!offer.sdp.includes('typ srflx'));
}
for(const state of ['in-progress','succeeded']){
  const {api,advance}=fixture();
  const peer=api.newPeer([],true,false,true);
  peer.localDescription={type:'offer',sdp:video(relay)+control(relay)};
  peer.remoteDescription={type:'answer',sdp:video(relay)+control(relay)};
  peer.iceConnectionState='checking';
  peer.getStats=async()=>new Map([['pair',{type:'candidate-pair',state}]]);
  const delays=[];
  api.watchHandshake(peer,peer.remoteDescription,true,ms=>delays.push(ms),()=>true,()=>{},true);
  await advance(6501);
  assert.deepEqual(delays,state==='succeeded'?[8500,5300]:[8500]);
}
console.log('Verified event-only ICE, delayed TCP allocations, empty offer recovery, policy gates and reduced URL lists.');
