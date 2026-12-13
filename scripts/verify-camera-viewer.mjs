// Exercise the real viewer module in a deterministic offline browser fixture.
// No browser permissions, camera devices, peers or network calls are used.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

const code=readFileSync(process.argv[2]||new URL('../wifi/camera.js',import.meta.url),'utf8');
const clone=value=>JSON.parse(JSON.stringify(value));
const deferred=()=>{
  let resolve;
  const promise=new Promise(done=>{resolve=done;});
  return {promise,resolve};
};

function fixture({relay=false,legacyDelay=false,portrait=false,errors=[],safari=false,hd=false,withLight=false,withNight=false}={}){
  let now=6000,id=0,callback,stats;
  const elements=[],intervals=new Map(),timeouts=new Map();
  const messages=[],views=[],sound=[],grants=[],requests=[],constraints=[],replacements=[],parameters=[];
  function createElement(tag){
    const item={tag,children:[],dataset:{},textContent:'',append(...items){this.children.push(...items);},
      setAttribute(name,value){this[name]=value;},focus(){},close(){this.open=false;}};
    if(tag==='video')Object.assign(item,{
      videoWidth:1920,videoHeight:1080,play:async()=>{},pause(){},
      requestVideoFrameCallback(fn){callback=fn;return ++id;},
      cancelVideoFrameCallback(){callback=null;},
    });
    elements.push(item);
    return item;
  }
  const panel=createElement('dialog');
  const ids={glassScreen:createElement('main'),workspaceTools:createElement('div'),notice:createElement('p')};
  const document=Object.assign(new EventTarget(),{createElement,getElementById:key=>ids[key],hidden:false});
  const channel=Object.assign(new EventTarget(),{readyState:'open',send:data=>messages.push(JSON.parse(data))});
  const receiver={track:{id:'camera-track'},getStats:async()=>stats,
    [legacyDelay?'playoutDelayHint':'jitterBufferTarget']:0};
  const sender={
    track:null,
    async replaceTrack(track){
      replacements.push(track);
      if(track&&errors.length)throw Object.assign(new Error('replaceTrack'),{name:errors.shift()});
      this.track=track;
    },
    getParameters:()=>({encodings:[{active:true,scaleResolutionDownBy:2}]}),
    async setParameters(value){
      parameters.push(clone(value));
      if(safari&&value.degradationPreference)throw Error('Unsupported preference');
    },
  };
  const connection={channel,camera:{receiver,sender},withAudio:true,withLight,withNight,relayed:()=>relay};
  const window=Object.assign(new EventTarget(),{
    diannowWindowTools:{modal:()=>panel,openDialog(node){node.open=true;return true;},decorate(){}},
    diannowCameraConnection:()=>connection,diannowAppChannel:()=>channel,
    diannowUnlockAccessory:async kind=>{grants.push(kind);return true;},
    diannowSetCameraView:value=>views.push(value),diannowCameraSound:value=>sound.push(value),
  });
  class MediaStream{
    constructor(tracks){this.tracks=tracks;}
    getVideoTracks(){return this.tracks;}
    getTracks(){return this.tracks;}
  }
  const tracks=[];
  const mediaDevices={async getUserMedia(options){
    requests.push(clone(options));
    let settings=hd?{width:1920,height:1080}:portrait?{width:2160,height:3840}:{width:3840,height:2160};
    const track=Object.assign(new EventTarget(),{
      kind:'video',readyState:'live',getSettings:()=>({...settings}),
      async applyConstraints(value){
        constraints.push(clone(value));
        settings={width:value.width.max,height:value.height.max};
      },
      stop(){this.readyState='ended';},
    });
    tracks.push(track);
    return new MediaStream([track]);
  }};
  const schedule=entries=>(fn,delay)=>{entries.set(++id,{fn,delay});return id;};
  vm.runInNewContext(code,{window,document,navigator:{mediaDevices},MediaStream,performance:{now:()=>now},
    setInterval:schedule(intervals),clearInterval:key=>intervals.delete(key),
    setTimeout:schedule(timeouts),clearTimeout:key=>timeouts.delete(key)},{filename:'wifi/camera.js'});
  const find=text=>elements.find(item=>item.textContent===text);
  const stage=ids.glassScreen.children[0],video=stage.children[0],tab=ids.workspaceTools.children[0];
  const host=find('开启电脑摄像头'),viewer=find('共享此设备摄像头'),close=find('关闭摄像头');
  const night=find('夜视: 自动'),light=find('屏幕补光'),[soundStatus,lightStatus]=elements.filter(item=>item.tag==='small');
  const status=panel.children.find(item=>item.role==='status'),live=elements.find(item=>item.tag==='span');
  const row={id:'camera',type:'inbound-rtp',kind:'video',trackIdentifier:'camera-track',
    bytesReceived:0,framesDecoded:0,packetsLost:0,framesDropped:0,jitterBufferDelay:0,jitterBufferEmittedCount:0};
  async function tick({bytes=0,decoded=0,presented=0,lost=0,dropped=0,jitter=0,ssrc='camera'}={}){
    now+=1000;
    for(let n=0;n<presented;n++)callback(now,{});
    row.bytesReceived+=bytes;row.framesDecoded+=decoded;row.packetsLost+=lost;row.framesDropped+=dropped;
    row.jitterBufferDelay+=decoded*.02;row.jitterBufferEmittedCount+=decoded;
    // Deliberately put unrelated and repair streams ahead of the camera.
    const rows=[{...row,id:'desk',trackIdentifier:'desktop',bytesReceived:50000000},
      {...row,id:'mic',kind:'audio',bytesReceived:0},{...row,id:'rtx',codecId:'repair',bytesReceived:0},
      {id:'repair',type:'codec',mimeType:'video/rtx'},{...row,id:ssrc,jitter,timestamp:now}];
    stats=new Map(rows.map(item=>[item.id,item]));
    assert.equal(intervals.size,1);
    const [{fn,delay}]=intervals.values();
    assert.equal(delay,1000);
    await fn();
  }
  const notify=(direction,state,cameraRequestId,detail)=>channel.dispatchEvent(new MessageEvent('message',{
    data:JSON.stringify({type:'cameraStatus',direction,state,cameraRequestId,detail})}));
  const enabled=direction=>messages.filter(item=>item.type==='cameraState'&&item.direction===direction).map(item=>item.enabled);
  return {window,document,channel,receiver,sender,mediaDevices,tracks,requests,constraints,replacements,parameters,
    host,viewer,close,stage,panel,video,live,status,views,sound,grants,notify,tick,enabled,intervals,timeouts,
    night,light,lightStatus,soundStatus,frame:()=>callback,
    lights:()=>messages.filter(item=>item.type==='cameraLight'),
    nights:()=>messages.filter(item=>item.type==='cameraNight'),
    hostIds:()=>messages.filter(item=>item.type==='cameraState'&&item.direction==='host').map(item=>item.cameraRequestId),
    open:()=>tab.onclick(),refreshes:()=>messages.filter(item=>item.type==='cameraRefresh').length,
    metrics:()=>clone(window.diannowCameraMetrics())};
}

async function checkUnlock(){
  const f=fixture();
  f.open();
  f.window.diannowUnlockAccessory=async key=>{f.grants.push(key);return false;};
  await f.host.onclick();await f.viewer.onclick();
  assert.deepEqual(f.grants,['camera','camera']);
  assert.equal(f.requests.length,0);assert.equal(f.replacements.length,0);
  assert.deepEqual(f.enabled('host'),[]);assert.deepEqual(f.enabled('viewer'),[]);
  assert.ok(f.stage.hidden);assert.deepEqual(f.sound,[]);
  const gate=deferred();
  f.window.diannowUnlockAccessory=()=>gate.promise;
  const pending=f.viewer.onclick();
  f.window.diannowAppChannel=()=>new EventTarget();
  gate.resolve(true);await pending;
  assert.equal(f.requests.length,0,'A password result cannot authorize a replacement session');
  for(const stop of [f=>f.window.diannowStopHostCamera(),f=>f.window.dispatchEvent(new Event('pagehide')),
      f=>{f.panel.close();f.open();}]){
    const session=fixture(),password=deferred();
    session.window.diannowUnlockAccessory=()=>password.promise;
    session.open();const opening=session.host.onclick();
    stop(session);password.resolve(true);await opening;
    assert.deepEqual(session.enabled('host'),[],'A cancelled activation cannot outlive its password prompt');
  }
}

async function checkHost(){
  const f=fixture();
  f.open();await f.host.onclick();
  assert.equal(f.video.srcObject.getVideoTracks()[0],f.receiver.track);
  assert.equal(f.receiver.jitterBufferTarget,8);assert.equal(f.timeouts.size,1);
  await f.tick({presented:30,bytes:100000,decoded:30});
  assert.equal(f.light.hidden,true,'Older hosts do not expose screen lighting');
  assert.equal(f.night.hidden,true,'Older hosts do not expose night vision mode');
  assert.equal(f.timeouts.size,0);assert.equal(f.metrics().cameraMbps,null);
  await f.tick({presented:24,bytes:625000,decoded:30,lost:2,jitter:.020});
  assert.deepEqual(f.metrics(),{cameraWidth:1920,cameraHeight:1080,cameraFps:24,cameraBufferMs:20,cameraMbps:5,cameraLoss:2});
  assert.match(f.live.textContent,/1920 × 1080.*24 fps.*5\.0 Mbps/);
  assert.equal(f.receiver.jitterBufferTarget,54);
  await f.tick();assert.equal(f.receiver.jitterBufferTarget,40);
  await f.tick();assert.equal(f.refreshes(),0,'Silence is not a decoder stall');
  await f.tick({bytes:125000,decoded:1});
  assert.equal(f.refreshes(),0,'Presentation alone must not request a keyframe');
  assert.match(f.live.textContent,/画面暂未更新/);
  await f.tick({bytes:125000});assert.equal(f.refreshes(),1);
  for(let n=0;n<4;n++)await f.tick({bytes:125000});
  assert.equal(f.refreshes(),1,'Refresh requests must be rate limited');
  await f.tick({bytes:125000,ssrc:'replacement'});
  assert.equal(f.refreshes(),1,'A new stats identity has no valid delta');
  await f.tick({bytes:125000,ssrc:'replacement',presented:1});
  assert.equal(f.refreshes(),1,'A recent presentation must prevent unnecessary refresh');
  f.close.onclick();
  assert.deepEqual(f.enabled('host'),[true,false]);assert.deepEqual(f.views,[true,false]);
  assert.deepEqual(f.sound,[true,false]);assert.deepEqual(f.metrics(),{});
  assert.equal(f.video.srcObject,null);assert.ok(f.stage.hidden);assert.equal(f.intervals.size,0);

  const relay=fixture({relay:true,legacyDelay:true});
  relay.open();await relay.host.onclick();
  assert.equal(relay.receiver.playoutDelayHint,.030);
  await relay.tick({presented:1,jitter:.5});
  assert.equal(relay.receiver.playoutDelayHint,.096);
  const late=deferred();
  relay.receiver.getStats=()=>late.promise;
  const reading=relay.tick();
  relay.channel.dispatchEvent(new Event('close'));
  late.resolve(new Map([['camera',{id:'camera',type:'inbound-rtp',kind:'video',trackIdentifier:'camera-track'}]]));
  await reading;
  assert.equal(relay.intervals.size,0);assert.deepEqual(relay.metrics(),{});
  assert.deepEqual(relay.views,[true,false]);

  const timeout=fixture();
  timeout.open();await timeout.host.onclick();
  const [firstFrame]=timeout.timeouts.values();
  assert.equal(firstFrame.delay,23000);
  firstFrame.fn();
  assert.deepEqual(timeout.enabled('host'),[true,false]);
  assert.equal(timeout.intervals.size,0);assert.equal(timeout.refreshes(),0);
}

async function checkReopen(){
  const f=fixture({withLight:true}),stalePlay=deferred();
  f.video.play=()=>stalePlay.promise.then(()=>{throw Error('Previous play interrupted');});
  f.open();await f.host.onclick();
  const oldStream=f.video.srcObject,oldFrame=f.frame(),[oldTimer]=f.timeouts.values();
  await f.tick({presented:3,bytes:125000,decoded:3});
  f.close.onclick();
  f.video.play=async()=>{};
  f.open();await f.host.onclick();
  const [initial,stopped,current]=f.hostIds();
  assert.ok(Number.isSafeInteger(initial)&&initial>=0&&Number.isSafeInteger(current)&&current>initial);
  assert.equal(stopped,initial);
  assert.notEqual(f.video.srcObject,oldStream);assert.equal(f.video.srcObject.getVideoTracks()[0],f.receiver.track);
  assert.deepEqual(f.grants,['camera','camera']);
  stalePlay.resolve();oldTimer.fn();oldFrame(7100,{});
  f.notify('host','error',initial);f.notify('hostAudio','error',initial);
  f.notify('host','off',initial);f.notify('host','off');
  f.video.onloadeddata?.();
  await f.tick({presented:1,bytes:125000});
  assert.equal(f.stage.hidden,false);assert.equal(f.soundStatus.dataset.state,'starting');
  assert.equal(f.timeouts.size,1,'One cached frame must not satisfy a reopened stream');
  assert.ok(f.light.hidden);
  await f.tick({bytes:125000});
  assert.equal(f.refreshes(),1,'Compressed video without a first decode needs a keyframe');
  await f.tick({bytes:125000});assert.equal(f.refreshes(),1);
  await f.tick({presented:2,decoded:2,bytes:125000});
  assert.equal(f.timeouts.size,0);assert.equal(f.light.hidden,false);
  f.notify('host','error',current);
  assert.equal(f.stage.hidden,true);assert.equal(f.intervals.size,0);
  assert.deepEqual(f.enabled('host'),[true,false,true,false]);
  f.open();await f.host.onclick();
  await f.tick();await f.tick();
  assert.equal(f.refreshes(),1,'An idle camera must not be restarted by recovery');
  f.notify('host','error');
  assert.ok(f.stage.hidden,'An untagged error from an older host still stops the camera');

  const legacy=fixture({withLight:true});
  let frames=0;
  legacy.video.requestVideoFrameCallback=undefined;
  legacy.video.getVideoPlaybackQuality=()=>({totalVideoFrames:frames,droppedVideoFrames:0});
  legacy.open();await legacy.host.onclick();
  frames=30;await legacy.tick();assert.equal(legacy.light.hidden,false);
  legacy.close.onclick();legacy.open();await legacy.host.onclick();
  await legacy.tick();assert.ok(legacy.light.hidden,'Old playback totals are not fresh frames');
  frames=1;await legacy.tick();assert.equal(legacy.timeouts.size,1);
  frames=3;await legacy.tick();assert.equal(legacy.timeouts.size,0);assert.equal(legacy.light.hidden,false);
  legacy.close.onclick();
}

async function checkLight(){
  const f=fixture({withLight:true}),prompts=[];
  let allow=false;
  f.window.confirm=prompt=>{prompts.push(prompt);return allow;};
  f.open();await f.host.onclick();
  const [id]=f.hostIds();
  f.notify('host','on',id);f.light.onclick();
  assert.ok(f.light.hidden);assert.deepEqual(prompts,[]);assert.deepEqual(f.lights(),[]);
  await f.tick({presented:1,decoded:1});
  assert.equal(f.light.hidden,false);assert.deepEqual(f.lights(),[]);
  f.light.onclick();assert.match(prompts[0],/逐渐全屏亮白.*\n.*Esc.*点击.*关闭摄像头/);
  assert.deepEqual(f.lights(),[],'Dismissing the warning must not turn on a screen');
  allow=true;f.light.onclick();
  assert.deepEqual(f.lights(),[{type:'cameraLight',enabled:true,cameraRequestId:id}]);
  assert.equal(f.lightStatus.dataset.state,'starting');
  f.notify('light','on');f.notify('light','on',id+1);
  assert.equal(f.lightStatus.dataset.state,'starting');
  f.notify('light','on',id);
  assert.equal(f.light['aria-pressed'],'true');assert.match(f.lightStatus.textContent,/已开启/);
  f.light.onclick();assert.equal(prompts.length,2);
  assert.deepEqual(f.lights().at(-1),{type:'cameraLight',enabled:false,cameraRequestId:id});
  f.notify('light','on',id);assert.equal(f.lightStatus.dataset.state,'stopping');
  f.notify('light','off',id);assert.equal(f.light['aria-pressed'],'false');
  f.light.onclick();f.notify('light','error',id,'补光不可用');
  assert.equal(f.lightStatus.textContent,'补光不可用');assert.equal(f.light['aria-pressed'],'false');
  f.light.onclick();f.notify('light','on',id);f.notify('light','off',id,'电脑已退出补光');
  assert.equal(f.lightStatus.textContent,'电脑已退出补光');assert.equal(f.light['aria-pressed'],'false');
  f.light.onclick();f.notify('light','on',id);
  f.window.diannowStopHostCamera();
  assert.ok(f.light.hidden);assert.equal(f.lightStatus.textContent,'');assert.equal(f.light['aria-pressed'],'false');
  f.open();await f.host.onclick();await f.tick({presented:2,decoded:2});
  assert.equal(f.lights().length,5,'Reopening the camera never implicitly turns lighting on');
  f.light.onclick();f.notify('light','off',id);
  assert.equal(f.lightStatus.dataset.state,'starting','Old light replies cannot alter a new activation');
  f.notify('host','off',f.hostIds().at(-1));
  assert.ok(f.stage.hidden);assert.ok(f.light.hidden);assert.equal(f.lightStatus.textContent,'');
  f.open();await f.host.onclick();await f.tick({presented:2,decoded:2});
  f.light.onclick();
  f.channel.readyState='closed';f.channel.dispatchEvent(new Event('close'));
  assert.ok(f.light.hidden);assert.equal(f.lightStatus.textContent,'');assert.equal(f.light['aria-pressed'],'false');
}

async function checkUpload(){
  const f=fixture();
  f.open();await f.viewer.onclick();
  const [{video,audio}]=f.requests;
  assert.equal(audio,false);
  assert.deepEqual([video.facingMode.ideal,video.width.ideal,video.height.ideal,video.resizeMode.ideal],['environment',3840,2160,'none']);
  assert.deepEqual(video.frameRate,{ideal:30,max:60});
  assert.deepEqual(f.enabled('viewer'),[true]);assert.equal(f.sender.track,f.tracks[0]);
  assert.match(f.status.textContent,/3840 × 2160/);
  assert.equal(f.parameters[0].degradationPreference,'maintain-resolution');
  assert.equal(f.parameters[0].encodings[0].scaleResolutionDownBy,1);
  assert.equal(f.constraints.length,0);
  f.notify('viewer','off');
  assert.equal(f.tracks[0].readyState,'ended');assert.equal(f.sender.track,null);
  await f.viewer.onclick();f.tracks[0].dispatchEvent(new Event('ended'));
  assert.equal(f.sender.track,f.tracks[1],'Late events must not stop the new camera');
  f.document.hidden=true;f.document.dispatchEvent(new Event('visibilitychange'));
  assert.equal(f.tracks[1].readyState,'ended');assert.equal(f.sender.track,null);
  assert.deepEqual(f.enabled('viewer'),[true,false,true,false]);

  const slow=fixture(),pending=deferred(),entered=deferred();
  const capture=slow.mediaDevices.getUserMedia;
  slow.mediaDevices.getUserMedia=async options=>{entered.resolve();await pending.promise;return capture(options);};
  slow.open();const sharing=slow.viewer.onclick();await entered.promise;
  slow.panel.close();pending.resolve();await sharing;
  assert.equal(slow.tracks[0].readyState,'ended');
  assert.ok(!slow.enabled('viewer').includes(true),'Closing during permission must prevent a late upload');

  const safari=fixture({safari:true});
  safari.open();await safari.viewer.onclick();
  // Upload configuration is intentionally detached from the UI click.
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(safari.parameters.length,2);assert.equal(safari.parameters[1].encodings[0].scaleResolutionDownBy,1);
  assert.equal(safari.parameters[1].degradationPreference,undefined);
  await safari.viewer.onclick();assert.equal(safari.sender.track,null);
}

async function checkSenderRetry(){
  const incompatible='InvalidModificationError';
  for(const portrait of [false,true]){
    const f=fixture({portrait,errors:[incompatible]});
    f.open();await f.viewer.onclick();
    const [width,height]=portrait?[1080,1920]:[1920,1080];
    assert.equal(f.requests.length,1);assert.equal(f.constraints.length,1);
    assert.deepEqual([f.constraints[0].width.max,f.constraints[0].height.max],[width,height]);
    assert.deepEqual(f.replacements,[f.tracks[0],f.tracks[0]]);
    assert.deepEqual(f.enabled('viewer'),[true]);
    assert.ok(f.status.textContent.includes(width+' × '+height));
    f.window.dispatchEvent(new Event('pagehide'));
    assert.equal(f.tracks[0].readyState,'ended');
  }
  for(const options of [{errors:[incompatible,incompatible]},{errors:['NotAllowedError']},{errors:[incompatible],hd:true}]){
    const retries=options.errors.length-1,f=fixture(options);
    f.open();await f.viewer.onclick();
    assert.equal(f.constraints.length,retries);assert.equal(f.replacements.filter(Boolean).length,1+retries);
    assert.equal(f.tracks[0].readyState,'ended');assert.ok(!f.enabled('viewer').includes(true));
  }
}

async function checkNight(){
  const f=fixture({withNight:true,withLight:true});
  f.open();await f.host.onclick();
  const [id]=f.hostIds();
  assert.equal(f.night.hidden,true,'Night mode waits for the first picture');
  f.notify('night','night',id);
  await f.tick({presented:1,decoded:1});
  assert.equal(f.night.hidden,false);
  assert.equal(f.night.textContent,'夜视: 黑白');
  assert.equal(f.night['aria-pressed'],'true');
  f.night.onclick();
  assert.deepEqual(f.nights().at(-1),{type:'cameraNight',mode:'off',cameraRequestId:id});
  assert.equal(f.night.textContent,'夜视: 原画');
  assert.equal(f.night['aria-pressed'],'false');
  f.night.onclick();
  assert.deepEqual(f.nights().at(-1),{type:'cameraNight',mode:'auto',cameraRequestId:id});
  assert.equal(f.night.textContent,'夜视: 自动');
  assert.equal(f.night['aria-pressed'],'true');
  f.notify('night','off',id+1);
  assert.equal(f.night.textContent,'夜视: 自动','Stale night replies are ignored');
  f.close.onclick();
  assert.equal(f.night.hidden,true);
}

async function checkWatchdog(){
  const f=fixture({withLight:true,withNight:true});
  f.open();await f.host.onclick();
  await f.tick({presented:1,decoded:1});
  f.close.onclick();
  f.open();await f.host.onclick();
  const [firstFrame]=f.timeouts.values();
  assert.equal(firstFrame.delay,23000);
  assert.deepEqual(f.grants,['camera','camera']);
  assert.equal(f.close.textContent,'取消打开');
  assert.equal(f.light.hidden,true);assert.equal(f.night.hidden,true);
  f.frame()(7500,{presentedFrames:1});
  f.frame()(7600,{presentedFrames:1});
  assert.equal(f.timeouts.size,1,'Cached or duplicate frames must not satisfy reopen');
  assert.equal(f.light.hidden,true);assert.deepEqual(f.metrics(),{});
  await f.tick();
  assert.match(f.live.textContent,/已等待 1 秒/);
  for(let n=0;n<4;n++)await f.tick();
  assert.match(f.live.textContent,/等待电脑摄像头首帧.*5 秒.*取消/);
  for(let n=0;n<7;n++)await f.tick();
  assert.match(f.live.textContent,/重新初始化.*12 秒.*23 秒.*取消/);
  const [firstId,,currentId]=f.hostIds();
  f.notify('host','starting',firstId,'旧请求进度');
  assert.doesNotMatch(f.live.textContent,/旧请求进度/);
  f.notify('host','starting',currentId,'正在第 2 次尝试打开电脑摄像头…');
  assert.equal(f.live.textContent,'正在第 2 次尝试打开电脑摄像头…');
  for(let n=0;n<7;n++)await f.tick();
  assert.match(f.live.textContent,/第 2 次尝试.*19 秒/);
  assert.equal(f.stage.hidden,false);assert.equal(f.timeouts.size,1);assert.equal(f.refreshes(),0);
  assert.deepEqual(f.metrics(),{});
  f.frame()(27000,{presentedFrames:2});
  await f.tick({decoded:1,bytes:125000});
  assert.equal(f.timeouts.size,0);assert.equal(f.close.textContent,'关闭摄像头');
  assert.equal(f.light.hidden,false);assert.equal(f.night.hidden,false);assert.deepEqual(f.lights(),[]);
  assert.match(f.live.textContent,/1920 × 1080/);
  f.close.onclick();

  const cancel=fixture({withLight:true,withNight:true});
  cancel.open();await cancel.host.onclick();
  const staleFrame=cancel.frame(),[staleTimer]=cancel.timeouts.values(),[reqId]=cancel.hostIds();
  for(let n=0;n<6;n++)await cancel.tick();
  assert.equal(cancel.close.textContent,'取消打开');
  assert.match(cancel.live.textContent,/6 秒.*取消/);
  cancel.close.onclick();
  assert.equal(cancel.stage.hidden,true);assert.equal(cancel.close.textContent,'关闭摄像头');
  assert.equal(cancel.timeouts.size,0);assert.equal(cancel.intervals.size,0);
  assert.deepEqual(cancel.enabled('host'),[true,false]);
  assert.deepEqual(cancel.views,[true,false]);assert.deepEqual(cancel.sound,[true,false]);
  assert.match(cancel.status.textContent,/已取消/);
  staleFrame(15000,{});staleTimer.fn();
  cancel.notify('host','on',reqId);cancel.notify('host','starting',reqId,'迟到的进度');
  assert.equal(cancel.stage.hidden,true);assert.deepEqual(cancel.enabled('host'),[true,false]);
  assert.deepEqual(cancel.views,[true,false]);assert.deepEqual(cancel.sound,[true,false]);
  assert.deepEqual(cancel.lights(),[]);

  const slowTimeout=fixture({withLight:true});
  slowTimeout.open();await slowTimeout.host.onclick();
  await slowTimeout.tick({presented:1,decoded:1});
  slowTimeout.close.onclick();
  slowTimeout.open();await slowTimeout.host.onclick();
  await slowTimeout.tick({presented:1});
  for(let n=0;n<21;n++)await slowTimeout.tick();
  assert.equal(slowTimeout.stage.hidden,false);assert.equal(slowTimeout.timeouts.size,1);
  assert.equal(slowTimeout.light.hidden,true);
  await slowTimeout.tick();
  assert.equal(slowTimeout.stage.hidden,true);
  assert.equal(slowTimeout.timeouts.size,0);assert.equal(slowTimeout.intervals.size,0);
  assert.equal(slowTimeout.close.textContent,'关闭摄像头');
  assert.deepEqual(slowTimeout.enabled('host'),[true,false,true,false]);
  assert.deepEqual(slowTimeout.sound,[true,false,true,false]);
  assert.match(slowTimeout.status.textContent,/首帧超时/);

  const immediateError=fixture();
  immediateError.open();await immediateError.host.onclick();
  await immediateError.tick();await immediateError.tick();
  immediateError.notify('host','error',immediateError.hostIds()[0],'电脑摄像头被其他应用占用。');
  assert.equal(immediateError.stage.hidden,true);
  assert.equal(immediateError.timeouts.size,0);assert.equal(immediateError.intervals.size,0);
  assert.equal(immediateError.status.textContent,'电脑摄像头被其他应用占用。');
  assert.deepEqual(immediateError.enabled('host'),[true,false]);
  assert.deepEqual(immediateError.sound,[true,false]);
}

async function checkRecoveryWatchdog(){
  const recoveryDetail='Windows 正在恢复摄像头服务…';

  // Usual 23s watchdog is preserved for near-match, other, or untagged starting details.
  const usual=fixture({withLight:true});
  usual.open();await usual.host.onclick();
  const [usualId]=usual.hostIds(),[usualTimer]=usual.timeouts.values();
  assert.equal(usualTimer.delay,23000);
  for(let n=0;n<5;n++)await usual.tick();
  usual.notify('host','starting',usualId,'Windows 正在恢复摄像头服务');
  usual.notify('host','starting',undefined,recoveryDetail);
  usual.notify('host','starting',usualId,'正在第 2 次尝试打开电脑摄像头…');
  assert.equal(usual.timeouts.size,1);
  assert.equal([...usual.timeouts.values()][0],usualTimer,'Only exact current-request recovery detail may extend watchdog');
  for(let n=0;n<17;n++)await usual.tick();
  assert.equal(usual.stage.hidden,false);assert.equal(usual.timeouts.size,1);
  await usual.tick();
  assert.equal(usual.stage.hidden,true);
  assert.equal(usual.timeouts.size,0);assert.equal(usual.intervals.size,0);
  assert.match(usual.status.textContent,/首帧超时/);

  // Exceptional recovery path allows bounded 54s total from original open, ignores repeat/stale, succeeds at 35s.
  const recover=fixture({withLight:true,withNight:true});
  recover.open();await recover.host.onclick();
  await recover.tick({presented:1,decoded:1});
  recover.close.onclick();
  recover.open();await recover.host.onclick();
  const [firstId,,currentId]=recover.hostIds();
  const [initialTimer]=recover.timeouts.values();
  assert.equal(initialTimer.delay,23000);
  for(let n=0;n<10;n++)await recover.tick();
  recover.notify('host','starting',firstId,recoveryDetail);
  assert.equal([...recover.timeouts.values()][0],initialTimer,'Stale request recovery detail must not extend new session');
  recover.notify('host','starting',currentId,recoveryDetail);
  assert.equal(recover.timeouts.size,1);
  const [recoveryTimer]=recover.timeouts.values();
  assert.notEqual(recoveryTimer,initialTimer);
  assert.equal(recoveryTimer.delay,44000,'Timer delay must be bounded 54s minus 10s elapsed');
  assert.equal(recover.close.textContent,'取消打开');
  assert.match(recover.live.textContent,/Windows 正在恢复摄像头服务….*10 秒.*54 秒.*取消/);
  initialTimer.fn();
  assert.equal(recover.stage.hidden,false,'Stale 23s timer callback must not stop extended session');
  assert.equal(recover.timeouts.size,1);
  for(let n=0;n<14;n++)await recover.tick();
  assert.equal(recover.stage.hidden,false,'Recovery session must survive past 23s');
  recover.notify('host','starting',currentId,recoveryDetail);
  assert.equal(recover.timeouts.size,1);
  assert.equal([...recover.timeouts.values()][0],recoveryTimer,'Repeated recovery detail must not reset timer');
  assert.equal(recoveryTimer.delay,44000);
  for(let n=0;n<11;n++)await recover.tick();
  assert.equal(recover.stage.hidden,false);
  assert.match(recover.live.textContent,/Windows 正在恢复摄像头服务….*35 秒.*54 秒.*取消/);
  recover.frame()(42000,{presentedFrames:1});
  recover.frame()(42100,{presentedFrames:2});
  await recover.tick({decoded:1,bytes:125000});
  assert.equal(recover.timeouts.size,0);assert.equal(recover.close.textContent,'关闭摄像头');
  assert.equal(recover.light.hidden,false);assert.equal(recover.night.hidden,false);
  assert.match(recover.live.textContent,/1920 × 1080/);
  recoveryTimer.fn();
  recover.notify('host','starting',currentId,recoveryDetail);
  assert.equal(recover.stage.hidden,false);assert.equal(recover.timeouts.size,0);
  assert.match(recover.live.textContent,/1920 × 1080/);
  recover.close.onclick();

  // Recovery path interval and timer agree at 54s total; error and new session isolate cleanly.
  const bounded=fixture({withLight:true});
  bounded.open();await bounded.host.onclick();
  const [boundedId]=bounded.hostIds();
  for(let n=0;n<10;n++)await bounded.tick();
  bounded.notify('host','starting',boundedId,recoveryDetail);
  const [boundedTimer]=bounded.timeouts.values();
  assert.equal(boundedTimer.delay,44000);
  for(let n=0;n<20;n++)await bounded.tick();
  bounded.notify('host','starting',boundedId,recoveryDetail);
  assert.equal([...bounded.timeouts.values()][0],boundedTimer,'Repeat at 30s must not reset 54s deadline');
  for(let n=0;n<23;n++)await bounded.tick();
  assert.equal(bounded.stage.hidden,false);assert.equal(bounded.timeouts.size,1);
  assert.match(bounded.live.textContent,/53 秒.*54 秒.*取消/);
  await bounded.tick();
  assert.equal(bounded.stage.hidden,true);
  assert.equal(bounded.timeouts.size,0);assert.equal(bounded.intervals.size,0);
  assert.equal(bounded.close.textContent,'关闭摄像头');
  assert.match(bounded.status.textContent,/首帧超时/);

  const timerAndError=fixture();
  timerAndError.open();await timerAndError.host.onclick();
  const [id1]=timerAndError.hostIds();
  for(let n=0;n<12;n++)await timerAndError.tick();
  timerAndError.notify('host','starting',id1,recoveryDetail);
  const [t1]=timerAndError.timeouts.values();
  assert.equal(t1.delay,42000);
  t1.fn();
  assert.equal(timerAndError.stage.hidden,true);
  assert.equal(timerAndError.timeouts.size,0);assert.equal(timerAndError.intervals.size,0);
  assert.match(timerAndError.status.textContent,/首帧超时/);
  timerAndError.open();await timerAndError.host.onclick();
  const [t2]=timerAndError.timeouts.values();
  assert.equal(t2.delay,23000,'New session must reset to 23s watchdog');
  timerAndError.notify('host','starting',id1,recoveryDetail);
  assert.equal([...timerAndError.timeouts.values()][0],t2,'Stale recovery notice must not extend new session');
  t1.fn();
  assert.equal(timerAndError.stage.hidden,false,'Stale recovery timer must not stop new session');
  const id2=timerAndError.hostIds().at(-1);
  timerAndError.notify('host','starting',id2,recoveryDetail);
  assert.equal([...timerAndError.timeouts.values()][0].delay,54000);
  timerAndError.notify('host','error',id2,'摄像头服务恢复失败。');
  assert.equal(timerAndError.stage.hidden,true);
  assert.equal(timerAndError.timeouts.size,0);assert.equal(timerAndError.intervals.size,0);
  assert.equal(timerAndError.status.textContent,'摄像头服务恢复失败。');

  // Cancel during recovery cleans up timers/intervals and ignores stale callbacks.
  const cancel=fixture({withLight:true,withNight:true});
  cancel.open();await cancel.host.onclick();
  const [cancelId]=cancel.hostIds();
  for(let n=0;n<8;n++)await cancel.tick();
  cancel.notify('host','starting',cancelId,recoveryDetail);
  const [cancelTimer]=cancel.timeouts.values(),cancelFrame=cancel.frame();
  assert.equal(cancelTimer.delay,46000);
  for(let n=0;n<20;n++)await cancel.tick();
  assert.equal(cancel.stage.hidden,false);
  assert.equal(cancel.close.textContent,'取消打开');
  assert.match(cancel.live.textContent,/Windows 正在恢复摄像头服务….*28 秒.*54 秒.*取消/);
  cancel.close.onclick();
  assert.equal(cancel.stage.hidden,true);assert.equal(cancel.close.textContent,'关闭摄像头');
  assert.equal(cancel.timeouts.size,0);assert.equal(cancel.intervals.size,0);
  assert.deepEqual(cancel.enabled('host'),[true,false]);
  assert.deepEqual(cancel.views,[true,false]);assert.deepEqual(cancel.sound,[true,false]);
  assert.match(cancel.status.textContent,/已取消/);
  cancelTimer.fn();cancelFrame(40000,{});
  cancel.notify('host','starting',cancelId,recoveryDetail);
  cancel.notify('host','on',cancelId);
  assert.equal(cancel.stage.hidden,true);
  assert.equal(cancel.timeouts.size,0);assert.equal(cancel.intervals.size,0);
  cancel.open();await cancel.host.onclick();
  assert.equal([...cancel.timeouts.values()][0].delay,23000,'Post-cancel reopen starts with normal 23s watchdog');
  cancel.close.onclick();
}

async function checkDisplayStallRecovery(){
  // 1. After screen lighting, confirm a real display stall while decoding continues,
  // try play() first without rebinding, reopening, or sending keyframes.
  const f=fixture({withLight:true,withNight:true});
  let plays=0,rejectNextPlay=false;
  f.window.confirm=()=>true;
  f.video.play=async()=>{
    plays++;
    if(rejectNextPlay){rejectNextPlay=false;throw Error('NotAllowedError');}
  };
  f.open();await f.host.onclick();
  const [id]=f.hostIds(),initialStream=f.video.srcObject;
  assert.equal(plays,1);
  await f.tick({presented:30,bytes:125000,decoded:30});
  assert.equal(f.light.hidden,false);assert.equal(f.timeouts.size,0);
  f.light.onclick();f.notify('light','on',id);
  assert.equal(f.lightStatus.dataset.state,'on');
  await f.tick({bytes:125000,decoded:30});
  assert.equal(plays,1,'Single silent presentation tick must not trigger recovery');
  assert.equal(f.video.srcObject,initialStream);assert.equal(f.refreshes(),0);
  await f.tick({bytes:125000,decoded:30});
  assert.equal(plays,2,'Confirmed display stall tries play() first');
  assert.equal(f.video.srcObject,initialStream,'Play recovery must not immediately rebind track');
  assert.equal(f.refreshes(),0,'Decoding display stall must not request keyframe');
  assert.deepEqual(f.enabled('host'),[true]);assert.deepEqual(f.sound,[true]);
  assert.equal(f.lightStatus.dataset.state,'on');
  await f.tick({presented:24,bytes:125000,decoded:30});
  assert.match(f.live.textContent,/24 fps/);
  assert.equal(f.video.srcObject,initialStream);assert.equal(f.refreshes(),0);

  // 2. If play() fails or does not restore presentation, wait for cooldown and rebind
  // only the same remote video track; ignore stale frame callbacks and cap total retries.
  const preRebindFrame=f.frame();
  rejectNextPlay=true;
  await f.tick({bytes:125000,decoded:30});
  assert.equal(plays,2);
  await f.tick({bytes:125000,decoded:30});
  assert.equal(plays,2,'Display recovery must respect cooldown window');
  assert.equal(f.video.srcObject,initialStream);
  await f.tick({bytes:125000,decoded:30});
  assert.equal(plays,3);
  assert.equal(f.stage.hidden,false,'Rejected recovery play() must not close camera');
  assert.equal(f.video.srcObject,initialStream);
  for(let n=0;n<3;n++)await f.tick({bytes:125000,decoded:30});
  assert.equal(plays,3,'Cooldown must prevent retry loops');
  assert.equal(f.video.srcObject,initialStream);
  await f.tick({bytes:125000,decoded:30});
  const reboundStream=f.video.srcObject;
  assert.notEqual(reboundStream,initialStream,'Persistent display stall rebinds MediaStream');
  assert.equal(reboundStream.getVideoTracks()[0],f.receiver.track,'Rebind must reuse the same remote video track');
  assert.equal(plays,4,'Rebind calls play() on the rebound stream');
  assert.notEqual(f.frame(),preRebindFrame,'Rebind re-registers video frame callback');
  assert.deepEqual(f.enabled('host'),[true],'Rebind must not reopen device or reconnect session');
  assert.deepEqual(f.sound,[true]);assert.deepEqual(f.grants,['camera']);
  assert.equal(f.lightStatus.dataset.state,'on');assert.equal(f.refreshes(),0);
  preRebindFrame(17500,{presentedFrames:99});
  assert.notEqual(f.frame(),preRebindFrame,'Stale frame callback must not re-arm itself');
  f.frame()(17800,{presentedFrames:1});
  await f.tick({bytes:125000,decoded:30});
  assert.match(f.live.textContent,/1 fps/);assert.equal(f.refreshes(),0);
  for(let n=0;n<20;n++)await f.tick({bytes:125000,decoded:30});
  const cappedStream=f.video.srcObject,cappedPlays=plays;
  assert.notEqual(cappedStream,reboundStream,'Second rebind is allowed within cap');
  assert.equal(cappedStream.getVideoTracks()[0],f.receiver.track);
  assert.equal(cappedPlays,6,'One more play() plus one more rebind()+play() reaches session cap');
  for(let n=0;n<12;n++)await f.tick({bytes:125000,decoded:30});
  assert.equal(f.video.srcObject,cappedStream,'Rebinds must stop after cap');
  assert.equal(plays,cappedPlays,'Play retries must stop after cap');
  assert.equal(f.refreshes(),0,'Display stall must not emit duplicate keyframes');
  assert.deepEqual(f.enabled('host'),[true]);assert.equal(f.stage.hidden,false);

  // 3. Repeated open/close resets recovery budgets and never runs display recovery before first frame.
  f.close.onclick();
  assert.equal(f.stage.hidden,true);assert.equal(f.video.srcObject,null);
  assert.equal(f.intervals.size,0);assert.equal(f.timeouts.size,0);
  assert.deepEqual(f.enabled('host'),[true,false]);
  f.open();await f.host.onclick();
  const reopenStream=f.video.srcObject,playsAtReopen=plays;
  assert.equal(playsAtReopen,7);
  assert.equal(f.timeouts.size,1);assert.equal([...f.timeouts.values()][0].delay,23000);
  for(let n=0;n<3;n++)await f.tick({bytes:125000,decoded:30});
  assert.equal(plays,playsAtReopen,'Display recovery must not run before first frame');
  assert.equal(f.video.srcObject,reopenStream);assert.equal(f.timeouts.size,1);
  await f.tick({presented:2,bytes:125000,decoded:30});
  assert.equal(f.timeouts.size,0);assert.equal(f.light.hidden,false);
  await f.tick({bytes:125000,decoded:30});
  await f.tick({bytes:125000,decoded:30});
  assert.equal(plays,playsAtReopen+1,'Reopened session gets fresh display recovery budget');
  assert.equal(f.video.srcObject,reopenStream);
  for(let n=0;n<4;n++)await f.tick({bytes:125000,decoded:30});
  assert.notEqual(f.video.srcObject,reopenStream,'Reopened session can rebind same track when stalled');
  assert.equal(f.video.srcObject.getVideoTracks()[0],f.receiver.track);
  assert.equal(plays,playsAtReopen+2);
  assert.equal(f.refreshes(),0);
  f.close.onclick();

  // 4. Closed state (manual close or visibility hide) must never trigger late recovery.
  const closed=fixture({withLight:true});
  let closedPlays=0;
  closed.video.play=async()=>{closedPlays++;};
  closed.open();await closed.host.onclick();
  assert.equal(closedPlays,1);
  await closed.tick({presented:30,bytes:125000,decoded:30});
  await closed.tick({bytes:125000,decoded:30});
  const pendingStats=deferred();
  closed.receiver.getStats=()=>pendingStats.promise;
  const inflight=closed.tick({bytes:125000,decoded:30});
  closed.close.onclick();
  pendingStats.resolve(new Map([['camera',{id:'camera',type:'inbound-rtp',kind:'video',
    trackIdentifier:'camera-track',bytesReceived:500000,framesDecoded:90,timestamp:9000}]]));
  await inflight;
  assert.equal(closed.stage.hidden,true);assert.equal(closed.video.srcObject,null);
  assert.equal(closedPlays,1,'In-flight stats resolving after close must not trigger play or rebind');
  assert.equal(closed.intervals.size,0);assert.equal(closed.refreshes(),0);
  assert.deepEqual(closed.enabled('host'),[true,false]);

  const hidden=fixture({withLight:true});
  let hiddenPlays=0;
  hidden.video.play=async()=>{hiddenPlays++;};
  hidden.open();await hidden.host.onclick();
  await hidden.tick({presented:30,bytes:125000,decoded:30});
  await hidden.tick({bytes:125000,decoded:30});
  const hiddenStats=deferred();
  hidden.receiver.getStats=()=>hiddenStats.promise;
  const hiddenInflight=hidden.tick({bytes:125000,decoded:30});
  hidden.document.hidden=true;hidden.document.dispatchEvent(new Event('visibilitychange'));
  hiddenStats.resolve(new Map([['camera',{id:'camera',type:'inbound-rtp',kind:'video',
    trackIdentifier:'camera-track',bytesReceived:500000,framesDecoded:90,timestamp:9000}]]));
  await hiddenInflight;
  assert.equal(hidden.stage.hidden,true);assert.equal(hidden.video.srcObject,null);
  assert.equal(hiddenPlays,1,'In-flight stats resolving after visibility hide must not trigger recovery');
  assert.equal(hidden.intervals.size,0);assert.equal(hidden.refreshes(),0);
}

await checkUnlock();
await checkHost();
await checkReopen();
await checkWatchdog();
await checkRecoveryWatchdog();
await checkDisplayStallRecovery();
await checkLight();
await checkNight();
await checkUpload();
await checkSenderRetry();
console.log('Verified camera unlock, reopen, 23s/54s recovery watchdog, slow first frame, cancellation, bounded display-stall recovery, explicit screen lighting, night vision modes, teardown, stats, jitter, bounded decoder recovery, full-resolution iPad upload and one orientation-aware retry.');
