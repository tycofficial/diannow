import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import vm from 'node:vm';

const window=new EventTarget();
vm.runInNewContext(await readFile(new URL('../wifi/mode.js',import.meta.url),'utf8'),{
  window,document:new EventTarget(),navigator:{},location:new URL('https://test.invalid/'),
  sessionStorage:{getItem(){}},localStorage:{getItem(){}}
});
const {channelRoutes}=window.diannowRoute;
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
