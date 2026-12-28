import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

const html=readFileSync(process.argv[2]||'wifi/index.html','utf8');
const recovery=readFileSync('wifi/recovery.js','utf8');
const desktop={id:'desktop',kind:'video'},camera={id:'camera',kind:'video'};
const desktopReceiver={track:desktop,jitterBufferTarget:0},cameraReceiver={track:camera,jitterBufferTarget:0};
const peer={
  getTransceivers:()=>[{mid:'0',receiver:desktopReceiver},{mid:'2',receiver:cameraReceiver}],
  getReceivers:()=>[cameraReceiver,desktopReceiver],
};
const window={addEventListener(){}};
vm.runInNewContext(recovery,{window,performance:{now:()=>100}});
const helpers=window.diannowRecovery;
const inbound=(id,extra={})=>({id,type:'inbound-rtp',kind:'video',...extra});
const report=(...rows)=>new Map(rows.map(row=>[row.id,row]));
const desk=inbound('d',{trackIdentifier:'desktop',mid:'0',jitter:.018});
const cam=inbound('c',{trackIdentifier:'camera',mid:'2',jitter:.3});
const legacy=inbound('l');
assert.equal(helpers.desktopInbound(peer,desktop,report(desk,cam)),desk,'The last video entry can belong to the camera');
assert.equal(helpers.desktopInbound(peer,desktop,report(cam,desk)),desk);
assert.equal(helpers.desktopInbound(peer,desktop,report(cam)),null);
const byMid=inbound('m',{mid:'0'});
assert.equal(helpers.desktopInbound(peer,desktop,report(byMid,cam)),byMid);
assert.equal(helpers.desktopInbound(peer,desktop,report(legacy)),legacy);
assert.equal(helpers.desktopInbound(peer,desktop,report(legacy,inbound('another'))),null);
const repair=inbound('r',{mid:'0',codecId:'codec',lastPacketReceivedTimestamp:200});
assert.equal(helpers.desktopInbound(peer,desktop,report(desk,repair,{id:'codec',mimeType:'video/rtx'})),desk);
helpers.tuneReceiver(peer,desktop,desk,{receivedFps:60},false);
assert(desktopReceiver.jitterBufferTarget>0);
assert.equal(cameraReceiver.jitterBufferTarget,0);
helpers.resetReceiverDelay(peer,desktop);
assert.equal(desktopReceiver.jitterBufferTarget,0);
helpers.tuneReceiver(peer,desktop,desk,{receivedFps:60},false);
assert(desktopReceiver.jitterBufferTarget>0,'The next real sample can tune after a source change');
const legacyReceiver={track:desktop,playoutDelayHint:.030};
helpers.resetReceiverDelay({getReceivers:()=>[legacyReceiver]},desktop);
assert.equal(legacyReceiver.playoutDelayHint,0);

const begin=html.indexOf('let lastDecodedFrame=');
const end=html.indexOf('window.diannowSetWindowView=',begin);
assert(begin>=0&&end>begin,'Generated paired viewer must use presentation recovery');
let now=1000,callback,token=0,plays=0,held=0,cleared=0;
const sent=[],stages=[];
class MediaStream {
  constructor(tracks){this.tracks=tracks}
  getVideoTracks(){return this.tracks}
}
const originalStream=new MediaStream([desktop]);
const video={videoWidth:1920,videoHeight:1080,srcObject:originalStream,readyState:2,paused:false,
  requestVideoFrameCallback(fn){callback=fn;return ++token;},cancelVideoFrameCallback(){}};
const docListeners=new Map();
const scope={Date:{now:()=>now},performance:{now:()=>now},video,MediaStream,pc:peer,
  document:{hidden:false,getElementById(){return null;},
    addEventListener(type,fn){if(!docListeners.has(type))docListeners.set(type,new Set());docListeners.get(type).add(fn);},
    removeEventListener(type,fn){docListeners.get(type)?.delete(fn);}},
  overlay:{textContent:''},
  window:{diannowWindowActive:false,diannowWindowVideoActive:false,diannowCameraActive:false,
    diannowRecovery:{holdStill(){held++;},clearStill(){cleared++;},discard(){},
      resetReceiverDelay:helpers.resetReceiverDelay,
      createWindowStallGuard:helpers.createWindowStallGuard},
    desktopBoot:{stage(value){stages.push(value);}}},
  connected:true,primed:true,intentional:false,observedRoute:false,lastVideoStateSent:true,lastVideoRecovery:0,
  frameObserverGeneration:0,frameObserverId:null,frameObserverActive:false,compositorFrames:0,
  lastPresentedFrame:0,lastReceivedFrame:0,decoderRecoveryAttempts:0,videoWatchStarted:0,
  previousPresentation:null,presentationKnown:false,videoPlaybackBlocked:false,
  firstFrameMs:null,frameTimingStart:1000,remoteStream:originalStream,previousStats:null,
  wantsDesktopVideo:()=>true,resumeVideoPlayback(){plays++;},resumeDesktopView(){},send(event){sent.push(event);return true;},
  syncVideoState(){},
  connect(){assert.fail('A video-only failure closed the current WebRTC peer');},
};
vm.runInNewContext(html.slice(begin,end),scope);
scope.beginVideoWatch();
now=2249;scope.recoverVideo();
assert.equal(sent.length,0);
now=2250;scope.recoverVideo();
assert.equal(sent.pop()?.type,'video-recover','Do not wait for user input on a missing first frame');
assert.equal(scope.overlay.textContent,'');
now=1000;scope.beginVideoWatch();callback(now,{width:1280,height:720});
vm.runInNewContext('lastDecodedFrame=Date.now()',scope);
now=2500;scope.recoverVideo({presentedDelta:0,decodedDelta:0});
now=2800;scope.recoverVideo({presentedDelta:0,decodedDelta:1});
scope.recoverVideo({presentedDelta:1,decodedDelta:0});
scope.recoverVideo();
assert.equal(sent.length,0,'Do not rush a keyframe on a slow, decoding or unmeasured desktop');
scope.recoverVideo({presentedDelta:0,decodedDelta:0});
assert.equal(sent.pop()?.type,'video-recover','Confirmed stalls should recover on the second stats poll');
scope.recoverVideo({presentedDelta:0,decodedDelta:0});
assert.equal(sent.length,0,'Back off after requesting one frame');
assert.equal(video.srcObject,originalStream);
now=1000;plays=0;
scope.beginVideoWatch();
assert.equal(scope.lastPresentedFrame,0,'Visibility alone must not claim a fresh frame');
const frame=()=>callback(now,{width:1920,height:1080});
frame();assert.equal(scope.lastPresentedFrame,1000);assert.equal(scope.firstFrameMs,0);
const tick=(time,decoded=false)=>{
  now=time;
  if(decoded)vm.runInNewContext('lastDecodedFrame=Date.now()',scope);
  scope.recoverVideo();
};
tick(4100,true);assert.equal(sent.length,0,'Active decoder with stalled presentation only needs a player retry');
tick(7200,false);assert.equal(sent.pop()?.type,'video-recover','An earlier player retry must not delay the first keyframe');
tick(8750,false);assert.equal(video.srcObject,originalStream,'Do not erase the last picture while packets stall');
assert.equal(held,0);assert.equal(sent.length,0,'A successful keyframe request is rate limited');
scope.lastVideoRecovery=0;scope.decoderRecoveryAttempts=0;plays=1;
const originalCallback=callback;
tick(9000,true);assert.equal(held,1);assert.notEqual(video.srcObject,originalStream);
assert.equal(video.srcObject.getVideoTracks()[0],desktop);
const afterRebind=cleared;
originalCallback(now,{width:1920,height:1080});
assert.equal(cleared,afterRebind,'A retired callback cannot remove the cached picture');
callback(now,{width:0,height:0});
assert.equal(cleared,afterRebind,'A callback without a picture must not clear the cache');
frame();assert.equal(cleared,afterRebind+1);assert.equal(scope.lastPresentedFrame,9000);
assert.equal(plays,2);

tick(13100);assert.equal(sent.length,1,'A successful rebind must not consume a keyframe slot');
for(const time of [18100,23100,23999])tick(time);
assert.equal(scope.overlay.textContent,'');
tick(24000);assert.match(scope.overlay.textContent,/重新连接/,'A long stall is reported even during backoff');
for(const time of [28100,33100])tick(time);
assert.deepEqual(sent.map(event=>event.type),Array(3).fill('video-recover'),'An unresponsive decoder receives bounded keyframe requests');
assert.match(scope.overlay.textContent,/重新连接/);
tick(35099);assert.equal(sent.length,3,'Retries stay paced after the initial burst');
tick(35100);assert.equal(sent.length,4,'A long stall must not require a click');
scope.videoPlaybackBlocked=true;
const attempts=plays;tick(50000);assert.equal(plays,attempts,'Playback denial waits for the user gesture');
scope.videoPlaybackBlocked=false;scope.wantsDesktopVideo=()=>false;tick(60000);assert.equal(plays,attempts);
scope.wantsDesktopVideo=()=>true;
scope.beginVideoWatch();
const realSend=scope.send;
scope.send=()=>false;tick(62000);
assert.equal(scope.lastVideoRecovery,0,'A blocked write does not use up a keyframe slot');
scope.send=realSend;tick(63000);
assert.equal(sent.pop()?.type,'video-recover','Retry on the next poll when writing becomes possible');

scope.wantsDesktopVideo=()=>true;
video.requestVideoFrameCallback=undefined;
scope.beginVideoWatch();
scope.presentationMetrics({totalVideoFrames:41,droppedVideoFrames:1});
assert.equal(scope.lastPresentedFrame,0,'A resumed player can initially report its old lifetime count');
now+=100;
scope.presentationMetrics({totalVideoFrames:42,droppedVideoFrames:1});
assert.equal(scope.lastPresentedFrame,now);
const desktopFrameAt=scope.lastPresentedFrame;
scope.wantsDesktopVideo=()=>!scope.document.hidden&&!scope.window.diannowWindowActive;
video.requestVideoFrameCallback=fn=>{callback=fn;return ++token;};
scope.observeVideoFrames();
const setWindowViewEnd=html.indexOf('window.diannowSetCameraView=',end);
vm.runInNewContext(html.slice(end,setWindowViewEnd),scope);
desktopReceiver.jitterBufferTarget=18;
scope.previousStats=desk;
let clearedHistory=0,clearedBadge=0;
scope.touchTiming={reset(){clearedHistory++;}};
scope.actionFeedback={reset(){clearedBadge++;}};
scope.window.diannowSetWindowView(true,true);
assert.equal(clearedHistory,1);assert.equal(clearedBadge,1);
assert.equal(desktopReceiver.jitterBufferTarget,0);
assert.equal(scope.previousStats,null);
now+=500;frame();now+=80;
let snapshot=scope.presentationMetrics();
assert.equal(snapshot.age,80,'A shared window reports the age of its own compositor frame');
assert.equal(scope.lastPresentedFrame,desktopFrameAt);
assert.equal(scope.firstFrameMs,0);
// A large lifetime frame counter can survive a track change. The first
// callback sets the baseline; refresh rate is never a presentation sample.
for(let i=1;i<=120;i++){
 now+=1000/120;
 callback(now,{width:2560,height:1440,presentedFrames:50000+i});
 if(i===1)scope.presentationMetrics();
}
assert.ok(Math.abs(scope.presentationMetrics().fps-120)<.01);
assert.ok(Math.abs(scope.videoGapP95Ms(now)-1000/120)<.01);
assert.equal(vm.runInNewContext('presentedWidth+"x"+presentedHeight',scope),'2560x1440');
now+=5001;
assert.equal(scope.videoGapP95Ms(now),null,'An idle document has no completed interval in the trailing five seconds');
assert.equal(scope.presentationMetrics().fps,0,'No callbacks means zero visible motion, even on a 120 Hz source');
callback(now,{width:2560,height:1440,presentedFrames:50121});
for(let i=0;i<20;i++){now+=i<2?30:10;callback(now,{width:2560,height:1440,presentedFrames:50122+i});}
assert.equal(scope.videoGapP95Ms(now),30,'P95 uses observed callback gaps without target-rate clamping');
callback(now,{width:3840,height:2160,presentedFrames:50142});
assert.equal(scope.videoGapP95Ms(now),null,'Never mix samples from different video sizes');
scope.document.hidden=true;now+=300;frame();
assert.equal(scope.presentationMetrics().age,null);
scope.document.hidden=false;scope.window.diannowSetWindowView(true,false);frame();
assert.equal(scope.presentationMetrics().age,null,'A tile window does not report stale video age');
console.log('Verified source-specific RTP and compositor metrics, five-second rVFC gaps, bounded recovery and receiver-delay reset.');

{
  const movie=helpers.createMovieSync(),sound={kind:'audio'},ar={track:sound,jitterBufferTarget:0};
  const vr={track:desktop},pair={getReceivers:()=>[vr,ar]};
  const apply=bufferMs=>movie.apply(pair,desktop,sound,false,{bufferMs},null,null);
  assert.equal(apply(0).videoMs,250);
  assert.equal(apply(210).videoMs,40,'Fallback must subtract the delay already in the browser');
  assert.equal(apply(1020).videoMs,0,'A stalled viewer must not queue more frames');
  assert.equal(ar.jitterBufferTarget,200,'Do not interrupt sound to drain delayed video');
  movie.reset();
  vr.jitterBufferTarget=0;
  assert.equal(apply(210).videoMs,250,'Native video targets are absolute');
  movie.reset();assert.equal(vr.jitterBufferTarget,0);assert.equal(ar.jitterBufferTarget,0);
}
