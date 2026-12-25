import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import vm from 'node:vm';

const window=new EventTarget();
vm.runInNewContext(await readFile(new URL('../wifi/mode.js',import.meta.url),'utf8'),{
  window,document:new EventTarget(),navigator:{},URL,location:new URL('https://test.invalid/'),
  sessionStorage:{getItem(){}},localStorage:{getItem(){}}
});
const {channelRoutes,controlIceRtt}=window.diannowRoute;
const unknown='线路测量中',direct='直连 · UDP',relay='中继 · TCP';
const receiver={track:{kind:'video'}},sender={track:{kind:'audio'}};
const pc={getReceivers:()=>[receiver],getSenders:()=>[sender],sctp:{}};
const stats=new Map();
function statsPair(id,localType,remoteType){
  const pair={type:'candidate-pair',state:'succeeded',localCandidateId:id+'L',remoteCandidateId:id+'R'};
  stats.set(pair.localCandidateId,{type:'local-candidate',candidateType:localType,protocol:'udp'});
  stats.set(pair.remoteCandidateId,{type:'remote-candidate',candidateType:remoteType,protocol:'udp',relayProtocol:'tcp'});
  stats.set(id,pair);
  return pair;
}
const videoPair=statsPair('video','prflx','host');
const micPair=statsPair('mic','host','relay');
const nativePair=type=>({local:{type,protocol:'udp',relayProtocol:'tcp'},remote:{type:'host',protocol:'udp'}});
let pair=nativePair('relay');
const ice={state:'connected',getSelectedCandidatePair:()=>pair},bundled={iceTransport:ice};
pc.sctp.transport=receiver.transport=sender.transport=bundled;
function expectRoutes(touch,mic,micOn=true){
  assert.equal(channelRoutes(pc,stats,videoPair,micOn),'触控 '+touch+' · 麦克风 '+mic);
}
// A previously sampled direct video pair must not mask the current relay.
expectRoutes(relay,relay);
pair=nativePair('srflx');
expectRoutes(direct,direct);
pair=null;
expectRoutes(unknown,unknown);
pair=nativePair('not-a-candidate-type');
expectRoutes(unknown,unknown);
ice.state='disconnected';pair=nativePair('host');
expectRoutes(unknown,unknown);
ice.state='connected';delete ice.getSelectedCandidatePair;
expectRoutes(direct,direct); // A bundled transport can reuse the selected video pair.
sender.transport={iceTransport:{state:'completed'}};
expectRoutes(direct,unknown); // A separate transport cannot borrow the video's route.
stats.set('audio',{type:'outbound-rtp',kind:'audio',transportId:'T'});
stats.set('T',{type:'transport',selectedCandidatePairId:'mic'});
expectRoutes(direct,relay);
sender.transport.iceTransport.getSelectedCandidatePair=()=>nativePair('prflx');
expectRoutes(direct,direct); // A current direct microphone supersedes an old relay measurement.
sender.transport.iceTransport.getSelectedCandidatePair=()=>{throw new Error('unsupported')};
expectRoutes(direct,relay);
micPair.state='failed';
expectRoutes(direct,unknown);
micPair.state='succeeded';
sender.track=null;
expectRoutes(direct,unknown);
expectRoutes(direct,'关闭',false);
console.log('Verified current ICE routes, bundled and separate transports, statistics fallbacks, unknown routes and inactive microphones.');

const controlPair=statsPair('control','srflx','prflx');
const videoTiming={type:'transport',selectedCandidatePairId:'video'};
const controlTiming={type:'transport',selectedCandidatePairId:'control'};
stats.set('videoTransport',videoTiming);
stats.set('controlTransport',controlTiming);
const currentPair=(candidatePair,localPort,remotePort,rtt)=>{
  candidatePair.currentRoundTripTime=rtt;
  return Object.fromEntries(['local','remote'].map(side=>{
    const record=stats.get(candidatePair[side+'CandidateId']);
    const address=side==='local'?'192.0.2.3':'198.51.100.2';
    const port=side==='local'?localPort:remotePort;
    Object.assign(record,{address,port});
    return [side,{type:record.candidateType,protocol:record.protocol,address,port}];
  }));
};
const liveVideo=currentPair(videoPair,20000,30000,.008);
const liveControl=currentPair(controlPair,20001,30001,.0195);
const controlIce={state:'connected',getSelectedCandidatePair:()=>liveControl};
const separate={iceTransport:controlIce};
pc.sctp.transport=separate;
assert.equal(controlIceRtt(pc,stats,videoPair),19.5,'The selected SCTP pair is distinct from the 8 ms video pair');
const controlLocal=stats.get(controlPair.localCandidateId),controlRemote=stats.get(controlPair.remoteCandidateId);
const redactedPair={
  local:{...liveControl.local,address:'dummy.local'},
  remote:{...liveControl.remote,address:'[2001:db8:0:0:0:0:0:2]',type:'host'}
};
delete controlLocal.address;
controlRemote.address='2001:db8::2';
controlIce.getSelectedCandidatePair=()=>redactedPair;
assert.equal(controlIceRtt(pc,stats,videoPair),19.5,'Match the selected Chromium tuple through mDNS redaction, IPv6 notation and a peer-reflexive stats alias');
controlRemote.address='2001:db8::3';
assert.equal(controlIceRtt(pc,stats,videoPair),null,'Distinct known IP addresses with identical port numbers do not match');
delete controlRemote.address;
const ambiguous=statsPair('secondControl','srflx','prflx');
Object.assign(stats.get(ambiguous.localCandidateId),controlLocal);
Object.assign(stats.get(ambiguous.remoteCandidateId),controlRemote);
stats.set('secondTransport',{type:'transport',selectedCandidatePairId:'secondControl'});
assert.equal(controlIceRtt(pc,stats,videoPair),null,'Two transports with indistinguishable redacted tuples cannot provide a trustworthy RTT');
stats.delete('secondTransport');
controlLocal.address=liveControl.local.address;
controlRemote.address=liveControl.remote.address;
controlIce.getSelectedCandidatePair=()=>({...liveControl,local:{...liveControl.local,port:20002}});
assert.equal(controlIceRtt(pc,stats,videoPair),null,'Withhold RTT while a newly selected pair is absent from stats');
delete controlIce.getSelectedCandidatePair;
assert.equal(controlIceRtt(pc,stats,videoPair),null,'A split control transport cannot borrow video RTT');
stats.set('sctp',{type:'sctp-transport',transportId:'controlTransport'});
assert.equal(controlIceRtt(pc,stats,videoPair),19.5,'An explicit SCTP transport ID is authoritative when the getter is absent');
controlIce.getSelectedCandidatePair=()=>null;
assert.equal(controlIceRtt(pc,stats,videoPair),null,'No currently selected pair means no current RTT');
stats.delete('sctp');
pc.sctp.transport=bundled;
ice.getSelectedCandidatePair=()=>liveVideo;
assert.equal(controlIceRtt(pc,stats,videoPair),8,'BUNDLE shares the current ICE pair');
ice.getSelectedCandidatePair=()=>{throw new Error('unavailable')};
assert.equal(controlIceRtt(pc,stats,videoPair),8,'BUNDLE can use the identified video statistics');
ice.state='disconnected';
assert.equal(controlIceRtt(pc,stats,videoPair),null);
ice.state='connected';
delete videoPair.currentRoundTripTime;
assert.equal(controlIceRtt(pc,stats,videoPair),null,'A browser without RTT support leaves the number blank');
stats.delete('videoTransport');
stats.delete('T');
const pad={sctp:{transport:separate},getReceivers:()=>[],getSenders:()=>[]};
delete controlIce.getSelectedCandidatePair;
assert.equal(controlIceRtt(pad,stats),19.5,'A touchpad-only peer has a single identified stats transport');
controlPair.responsesReceived=0;
controlPair.currentRoundTripTime=0;
assert.equal(controlIceRtt(pad,stats),null,'Do not report zero when ICE has yet to receive an RTT sample');
console.log('Verified selected control ICE RTT with split, bundled, touchpad-only, switched, and unavailable candidate pairs.');

vm.runInNewContext(await readFile(new URL('../wifi/recovery.js',import.meta.url),'utf8'),{window});
const {tuneAudioReceiver}=window.diannowRecovery;
const audioTrack={kind:'audio'},videoTrack={kind:'video'};
const audioReceiver={track:audioTrack,jitterBufferTarget:0},videoReceiver={track:videoTrack,jitterBufferTarget:0};
const cameraPeer={getReceivers:()=>[audioReceiver,videoReceiver]};
tuneAudioReceiver(cameraPeer,audioTrack,{id:'camera',jitter:.006,concealedSamples:0,totalSamplesReceived:48000},true,true);
assert.equal(audioReceiver.jitterBufferTarget,22);
tuneAudioReceiver(cameraPeer,audioTrack,{id:'camera',jitter:.030,concealedSamples:1200,totalSamplesReceived:96000},true,true);
assert.equal(audioReceiver.jitterBufferTarget,80);
tuneAudioReceiver(cameraPeer,audioTrack,{id:'camera',jitter:.006,concealedSamples:1200,totalSamplesReceived:144000},true,true);
assert.equal(audioReceiver.jitterBufferTarget,62,'The buffer drains gradually after late packets stop');
for(let i=4;i<=6;i++)tuneAudioReceiver(cameraPeer,audioTrack,{id:'camera',jitter:.006,concealedSamples:1200,totalSamplesReceived:48000*i},true,true);
assert.equal(audioReceiver.jitterBufferTarget,22,'Healthy voice does not retain a past burst for tens of seconds');
tuneAudioReceiver(cameraPeer,audioTrack,null,true,false);
assert.equal(audioReceiver.jitterBufferTarget,8);
tuneAudioReceiver(cameraPeer,audioTrack,{id:'camera',jitter:.002,concealedSamples:6000,totalSamplesReceived:400000},true,false);
assert.equal(audioReceiver.jitterBufferTarget,8,'The preceding audio source cannot inflate a new session');
assert.equal(videoReceiver.jitterBufferTarget,0);
const alternative={track:audioTrack,playoutDelayHint:0};
tuneAudioReceiver({getReceivers:()=>[alternative]},audioTrack,null,true,false);
assert.equal(alternative.playoutDelayHint,.008);

// Camera backlog recovery after a long pause: when jitter is low and no new loss
// occurs, a >150 ms jitterBufferDelay/EmittedCount delta returns immediately to floor.
const relayRx={track:audioTrack,jitterBufferTarget:0};
const relayPeer={getReceivers:()=>[relayRx]};
tuneAudioReceiver(relayPeer,audioTrack,{id:'cam-relay',jitter:.006,concealedSamples:0,totalSamplesReceived:48000,packetsLost:0,jitterBufferDelay:1056,jitterBufferEmittedCount:48000},true,true);
assert.equal(relayRx.jitterBufferTarget,22);
tuneAudioReceiver(relayPeer,audioTrack,{id:'cam-relay',jitter:.030,concealedSamples:1200,totalSamplesReceived:96000,packetsLost:2,jitterBufferDelay:10656,jitterBufferEmittedCount:96000},true,true);
assert.equal(relayRx.jitterBufferTarget,80);
tuneAudioReceiver(relayPeer,audioTrack,{id:'cam-relay',jitter:.006,concealedSamples:1200,totalSamplesReceived:144000,packetsLost:2,jitterBufferDelay:19296,jitterBufferEmittedCount:144000},true,true);
assert.equal(relayRx.jitterBufferTarget,22,'Relay camera backlog >150ms returns immediately to 22ms floor once jitter and loss recover');

const directRx={track:audioTrack,jitterBufferTarget:0};
const directPeer={getReceivers:()=>[directRx]};
tuneAudioReceiver(directPeer,audioTrack,{id:'cam-direct',jitter:.002,concealedSamples:0,totalSamplesReceived:48000,packetsLost:0,jitterBufferDelay:384,jitterBufferEmittedCount:48000},true,false);
assert.equal(directRx.jitterBufferTarget,8);
tuneAudioReceiver(directPeer,audioTrack,{id:'cam-direct',jitter:.030,concealedSamples:1200,totalSamplesReceived:96000,packetsLost:1,jitterBufferDelay:9984,jitterBufferEmittedCount:96000},true,false);
assert.equal(directRx.jitterBufferTarget,72);
tuneAudioReceiver(directPeer,audioTrack,{id:'cam-direct',jitter:.006,concealedSamples:1200,totalSamplesReceived:144000,packetsLost:1,jitterBufferDelay:18624,jitterBufferEmittedCount:144000},true,false);
assert.equal(directRx.jitterBufferTarget,8,'Direct camera backlog >150ms returns immediately to 8ms floor without raising to 13ms');
tuneAudioReceiver(directPeer,audioTrack,{id:'cam-direct',jitter:.006,concealedSamples:1200,totalSamplesReceived:192000,packetsLost:1,jitterBufferDelay:27264,jitterBufferEmittedCount:192000},true,false);
assert.equal(directRx.jitterBufferTarget,8,'Ongoing direct backlog keeps 8ms floor instead of inflating target');

// Boundary <=150ms, new concealed samples, new packet loss, high jitter, and invalid deltas keep protection.
const guardedRx={track:audioTrack,jitterBufferTarget:0};
const guardedPeer={getReceivers:()=>[guardedRx]};
tuneAudioReceiver(guardedPeer,audioTrack,{id:'cam-guard',jitter:.006,concealedSamples:0,totalSamplesReceived:48000,packetsLost:0,jitterBufferDelay:1056,jitterBufferEmittedCount:48000},true,true);
tuneAudioReceiver(guardedPeer,audioTrack,{id:'cam-guard',jitter:.030,concealedSamples:1200,totalSamplesReceived:96000,packetsLost:2,jitterBufferDelay:10656,jitterBufferEmittedCount:96000},true,true);
assert.equal(guardedRx.jitterBufferTarget,80);
// Exactly 150ms average delay does not trigger fast jump.
tuneAudioReceiver(guardedPeer,audioTrack,{id:'cam-guard',jitter:.006,concealedSamples:1200,totalSamplesReceived:144000,packetsLost:2,jitterBufferDelay:17856,jitterBufferEmittedCount:144000},true,true);
assert.equal(guardedRx.jitterBufferTarget,62,'150ms boundary keeps gradual drain');
// New packet loss with >150ms backlog keeps gradual drain.
tuneAudioReceiver(guardedPeer,audioTrack,{id:'cam-guard',jitter:.006,concealedSamples:1200,totalSamplesReceived:192000,packetsLost:3,jitterBufferDelay:26496,jitterBufferEmittedCount:192000},true,true);
assert.equal(guardedRx.jitterBufferTarget,44,'Packet loss prevents fast drop');
// New concealed samples with >150ms backlog keeps gradual drain.
tuneAudioReceiver(guardedPeer,audioTrack,{id:'cam-guard',jitter:.006,concealedSamples:1300,totalSamplesReceived:240000,packetsLost:3,jitterBufferDelay:35136,jitterBufferEmittedCount:240000},true,true);
assert.equal(guardedRx.jitterBufferTarget,26,'New concealed samples prevent fast drop');
// High jitter with >150ms backlog keeps jitter-derived target.
tuneAudioReceiver(guardedPeer,audioTrack,{id:'cam-guard',jitter:.025,concealedSamples:1300,totalSamplesReceived:288000,packetsLost:3,jitterBufferDelay:43776,jitterBufferEmittedCount:288000},true,true);
assert.equal(guardedRx.jitterBufferTarget,49,'High jitter keeps protection despite >150ms backlog');
// Zero emitted delta / non-monotonic delay does not trigger fast drop.
tuneAudioReceiver(guardedPeer,audioTrack,{id:'cam-guard',jitter:.006,concealedSamples:1300,totalSamplesReceived:336000,packetsLost:3,jitterBufferDelay:43776,jitterBufferEmittedCount:288000},true,true);
assert.equal(guardedRx.jitterBufferTarget,31,'Zero emitted count delta does not trigger fast drop');

// Desktop mode (camera=false) is unchanged even with >150ms backlog.
const desktopRx={track:audioTrack,jitterBufferTarget:0};
const desktopPeer={getReceivers:()=>[desktopRx]};
tuneAudioReceiver(desktopPeer,audioTrack,{id:'desk',jitter:.002,concealedSamples:0,totalSamplesReceived:48000,packetsLost:0,jitterBufferDelay:576,jitterBufferEmittedCount:48000},false,false);
assert.equal(desktopRx.jitterBufferTarget,12);
tuneAudioReceiver(desktopPeer,audioTrack,{id:'desk',jitter:.030,concealedSamples:1200,totalSamplesReceived:96000,packetsLost:1,jitterBufferDelay:10176,jitterBufferEmittedCount:96000},false,false);
assert.equal(desktopRx.jitterBufferTarget,80);
tuneAudioReceiver(desktopPeer,audioTrack,{id:'desk',jitter:.002,concealedSamples:1200,totalSamplesReceived:144000,packetsLost:1,jitterBufferDelay:18816,jitterBufferEmittedCount:144000},false,false);
assert.equal(desktopRx.jitterBufferTarget,76,'Desktop mode keeps original 4ms step even when backlog >150ms');

// Stable desktop sound can absorb jitter independently of video and camera.
const stableRx={track:audioTrack,jitterBufferTarget:0};
const stablePeer={getReceivers:()=>[stableRx]};
const sampleSound=packetsLost=>tuneAudioReceiver(stablePeer,audioTrack,{id:'s',jitter:.002,packetsLost},false,false,true);
sampleSound(0);assert.equal(stableRx.jitterBufferTarget,120);
sampleSound(2);assert.equal(stableRx.jitterBufferTarget,220);
tuneAudioReceiver(stablePeer,audioTrack,null,false,false,true);
assert.equal(stableRx.jitterBufferTarget,220);
sampleSound(2);assert.equal(stableRx.jitterBufferTarget,214);
const fallbackRx={track:audioTrack,set jitterBufferTarget(v){throw Error('unsupported')},playoutDelayHint:0};
tuneAudioReceiver({getReceivers:()=>[fallbackRx]},audioTrack,{id:'hint',jitter:.001},false,true,true);
assert.equal(fallbackRx.playoutDelayHint,.16);

// PlayoutDelayHint fallback also recovers immediately on camera backlog.
const hintRx={track:audioTrack,playoutDelayHint:0};
const hintPeer={getReceivers:()=>[hintRx]};
tuneAudioReceiver(hintPeer,audioTrack,{id:'cam-hint',jitter:.002,concealedSamples:0,totalSamplesReceived:48000,jitterBufferDelay:384,jitterBufferEmittedCount:48000},true,false);
tuneAudioReceiver(hintPeer,audioTrack,{id:'cam-hint',jitter:.030,concealedSamples:1200,totalSamplesReceived:96000,jitterBufferDelay:9984,jitterBufferEmittedCount:96000},true,false);
assert.equal(hintRx.playoutDelayHint,.072);
tuneAudioReceiver(hintPeer,audioTrack,{id:'cam-hint',jitter:.004,concealedSamples:1200,totalSamplesReceived:144000,jitterBufferDelay:18624,jitterBufferEmittedCount:144000},true,false);
assert.equal(hintRx.playoutDelayHint,.008,'playoutDelayHint fallback returns to 8ms floor on backlog');

console.log('Verified camera audio buffering, late-packet recovery, and isolation from video playout.');

// The ordered cameraState message already enables the host voice source.
// There must be no desktop audioState racing it via the reliable state lane.
const built=await readFile(new URL('../wifi/index.html',import.meta.url),'utf8');
const commands=[];
const playback=vm.createContext({connected:true,audioEnabled:false,audioGeneration:0,remoteAudioStream:{},
  pc:{},observedRoute:false,window:{diannowRecovery:{}},desktopAudio:{play:async()=>{}},
  document:{getElementById:()=>({value:'compatible'})},send:event=>commands.push(event),
  speakerState(){},notice(){},disconnectAudioGraph(){},resetAudioOutput(){},audioTracksReady:()=>true});
vm.runInContext(built.slice(built.indexOf('async function enableAudio('),built.indexOf('let observedRoute='))+
  built.slice(built.indexOf('let previousCameraSound='),built.indexOf('let windowRenderPeer=')),playback);
playback.window.diannowCameraSound(true);
assert.equal(commands.length,0);
playback.window.diannowCameraSound(false);
assert.equal(commands.length,1);
assert.equal(commands[0].enabled,false);
