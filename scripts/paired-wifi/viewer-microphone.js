// The capture session belongs to one peer. A late permission result must never
// reopen a device after the user turned it off or the peer was replaced.
const micButton=document.getElementById('microphone');
const micMode=document.getElementById('micMode');
const micInfo=document.getElementById('micInfo');
let micCapture=null,micAttempted=false;
try{if(localStorage.getItem('diannow.micMode')==='original')micMode.value='original';}catch{}
const micLabels={off:'已关闭',waiting:'等待授权',starting:'连接中',sending:'等待电脑接收',on:'已开启',muted:'输入暂停',lost:'连接中断',failed:'点按重试',denied:'未获授权',unavailable:'无法收音'};
micButton.setAttribute('aria-describedby','micInfo');
function micState(state,detail='',shortLabel=micLabels[state]){
 const label='麦克风 · '+shortLabel;
 if(micButton.dataset.state!==state||micButton.textContent!==label){
  micButton.dataset.state=state;micButton.textContent=label;
  micButton.setAttribute('aria-pressed',String(['waiting','starting','sending','on','muted'].includes(state)));
 }
 const text=detail||label;
 if(micInfo.textContent!==text){
  micInfo.textContent=text;
  if(detail&&['denied','unavailable','failed','lost'].includes(state))window.diannowNotice?.(detail);
 }
}
function micSettings(original){
 return {sampleRate:{ideal:48000},channelCount:{ideal:original?2:1},latency:{ideal:.01},
  echoCancellation:!original,autoGainControl:!original,noiseSuppression:!original};
}
function closeMic(capture){
 if(!capture)return;
 clearTimeout(capture.probe);clearTimeout(capture.deadline);
 if(capture.onConnection)capture.peer.removeEventListener('connectionstatechange',capture.onConnection);
 stopMicrophoneTracks(capture.source);stopMicrophoneTracks(capture.output);
 if(capture.context&&capture.context.state!=='closed')capture.context.close().catch(()=>{});
}
function resetMicrophone(interrupted=true){
 const prior=micCapture;microphoneGeneration++;micCapture=null;microphoneStream=null;
 microphoneBusy=false;closeMic(prior);
 micState(interrupted&&(prior||micButton.dataset.state==='lost')?'lost':'off');
}
function micFeedback(report){
 const capture=micCapture,track=capture?.source?.getAudioTracks()[0];
 if(!capture?.attached||!track||track.readyState!=='live')return;
 if(report){
  if(!Number.isFinite(report.time)||report.time<capture.enabledAt||report.time<capture.lastReport)return;
  capture.lastReport=report.time;
 }
 if(track.muted){micState('muted','设备暂时没有提供麦克风输入');return;}
 const mode=capture.basic?'设备收音':capture.original?'原声收音':'语音增强';
 if(report){
  capture.error=Boolean(report.microphoneError);
  if(typeof report.microphoneReady==='boolean')capture.ready=report.microphoneReady;
  if(typeof report.microphoneRequested==='boolean')capture.requested=report.microphoneRequested;
  if(typeof report.microphoneArmed==='boolean')capture.armed=report.microphoneArmed;
 }
 if(capture.error){micState('sending',mode+' · Windows 音频设备暂未就绪');return;}
 if(report&&typeof report.microphoneReceiving==='boolean'){
  capture.receiving=report.microphoneReceiving;
  capture.receivedFirst||=capture.receiving;
 }
 if(report&&typeof report.microphoneRouteDeferred==='boolean')capture.routeDeferred=report.microphoneRouteDeferred;
 if(capture.receivedFirst&&(capture.receiving||capture.requested!==false&&(capture.armed!==false||capture.routeDeferred))){
  clearTimeout(capture.probe);clearTimeout(capture.deadline);
  micState('on',mode+(capture.routeDeferred?' · 请在 Windows 录音应用中选择 CABLE Output':capture.receiving?' · Windows 正在接收':' · 等待声音'));
 }
 else{
  const status=capture.requested===false?'等待 Windows 确认开启':capture.ready===false?'已采集，等待 Windows 虚拟麦克风就绪':
   capture.armed===true?'Windows 已就绪，等待首个音频包':capture.routeDeferred?'请在 Windows 录音应用中选择 CABLE Output':
   capture.requested===true?'Windows 正在打开虚拟麦克风':'正在发送，等待 Windows 接收';
  micState('sending',mode+' · '+status);
 }
}
function micDeadline(capture,ms,reason){
 clearTimeout(capture.deadline);
 capture.deadline=setTimeout(()=>{
  if(micCapture!==capture)return;
  const detail=reason();
  turnMicOff();micState('failed',detail);
 },ms);
}
function checkFirstMicAudio(capture,sender){
 micDeadline(capture,12000,()=>{
  if(capture.source.getAudioTracks()[0]?.muted)return '本机麦克风输入暂停，请检查其他通话或录音应用后点按重试';
  if(capture.error||capture.ready===false)return 'Windows 虚拟麦克风未就绪，请检查电脑音频设备后点按重试';
  return '电脑尚未确认收到声音，麦克风已关闭。请检查连接后点按重试';
 });
 const started=performance.now();
 function probe(){
  const elapsed=performance.now()-started;
  if(micCapture!==capture||capture.receivedFirst||!connected||elapsed>=12000)return;
  // Some mobile audio contexts suspend while the permission sheet is open.
  // Try the already authorized track once if the processed stream stalls.
  if(capture.output&&!capture.triedInput&&elapsed>=2700&&
     (capture.context?.state!=='running'||capture.armed===true)){
   capture.triedInput=true;
   const input=capture.source.getAudioTracks()[0];
   if(input?.readyState==='live')Promise.resolve().then(()=>{
    if(micCapture!==capture||capture.receivedFirst)return;
    return sender.replaceTrack(input).then(()=>{
     if(micCapture!==capture)return;
     discardMicProcessing(capture);capture.basic=true;microphoneStream=capture.source;
    });
   }).catch(()=>{});
  }
  send({type:'ping',time:performance.now()});
  capture.probe=setTimeout(probe,elapsed<2200?180:elapsed<4500?360:1000);
 }
 probe();
}
async function micSenderOptions(sender,original){
 if(!sender.getParameters||!sender.setParameters)return;
 const params=sender.getParameters();if(!params.encodings?.length)return;
 for(const encoding of params.encodings)encoding.maxBitrate=original?128000:64000;
 try{await sender.setParameters(params);}catch{}
}
function discardMicProcessing(capture){
 stopMicrophoneTracks(capture.output);capture.output=null;
 if(capture.context&&capture.context.state!=='closed')capture.context.close().catch(()=>{});
 capture.context=null;
}
function micTrack(capture,source){
 const input=source.getAudioTracks()[0],context=capture.context;
 if(context?.state==='running'){
  try{
   const from=context.createMediaStreamSource(source),filter=context.createBiquadFilter(),gain=context.createGain(),level=context.createDynamicsCompressor();
   filter.type='highpass';filter.frequency.value=80;filter.Q.value=.707;
   gain.gain.value=1.6;
   level.threshold.value=-15;level.knee.value=8;level.ratio.value=4;level.attack.value=.003;level.release.value=.10;
   const out=context.createMediaStreamDestination();capture.output=out.stream;
   try{out.channelCount=1;}catch{}
   from.connect(filter).connect(gain).connect(level).connect(out);
   const processed=out.stream.getAudioTracks()[0];
   if(processed&&processed.readyState!=='ended')return processed;
  }catch{}
 }
 discardMicProcessing(capture);return input;
}
const micExternalHint='请用 Safari 或 Chrome 打开原网址，允许麦克风后重试。';
function micEnvironmentFailure(){
 if(window.isSecureContext===false)return ['unavailable','当前页面不安全，请用 HTTPS 打开原网址。','需 HTTPS'];
 // Unknown features also return false in some engines. Only diagnose a
 // Permissions Policy block when the browser recognises the directive.
 try{
  const policy=document.permissionsPolicy||document.featurePolicy;
  if(policy?.features?.().includes('microphone')&&policy.allowsFeature('microphone')===false)
   return ['denied','当前页面策略禁止麦克风。请在 Safari 或 Chrome 直接打开原网址。','网页受限'];
 }catch{}
 try{
  if(typeof navigator.mediaDevices?.getUserMedia==='function')return null;
 }catch(error){return micFailure(error);}
 return ['unavailable','此浏览器未提供网页录音功能。请用 Safari 或 Chrome 打开原网址。','浏览器受限'];
}
function micFailure(error){
 switch(error?.name){
  case 'NotAllowedError':case 'PermissionDeniedError':
   return ['denied',/\b(?:wps|kingsoftoffice)/i.test(navigator.userAgent||'')
    ?'已给 WPS 授权时，内置网页仍可能受限。'+micExternalHint
    :'请在系统和网站设置中允许麦克风后重试。应用内网页可改用 Safari 或 Chrome。'];
  case 'SecurityError':return ['denied','当前浏览环境限制录音。请在 Safari 或 Chrome 打开原网址并允许麦克风。','网页受限'];
  case 'NotFoundError':case 'DevicesNotFoundError':return ['unavailable','未检测到麦克风，请检查本机音频输入后重试。','无输入设备'];
  case 'NotReadableError':case 'TrackStartError':case 'AbortError':
   return ['unavailable','麦克风可能被占用或暂时无法读取，请结束通话或其他录音后重试。','读取失败'];
  case 'OverconstrainedError':case 'NotSupportedError':case 'TypeError':
   return ['unavailable','当前浏览器无法启动基础录音。请用 Safari 或 Chrome 打开原网址重试。','无法录音'];
  case 'InvalidStateError':return ['failed','请回到当前网页，等电脑连接后点按重试'];
  default:return ['failed','本机麦克风启动失败。'+micExternalHint];
 }
}
function canAutoStartMic(){
 return window.top===window.self&&!!pairingKey&&!intentional&&connected&&pc?.connectionState==='connected'&&
  control?.readyState==='open'&&inputHealth.ready(control)&&!!microphoneSender&&
  !document.hidden&&document.visibilityState==='visible'&&!micButton.disabled&&
  window.diannowLid?.restricted?.()===false;
}
// Only the current control channel's authenticated pong calls this hook.
// A manual attempt also consumes the one automatic request for this page.
window.diannowAutoMicrophone=value=>{
 if(micAttempted||micCapture||microphoneBusy||value?.type!=='pong'||value.lidViewOnly!==false||
    value.microphoneReady!==true||value.microphoneError||!canAutoStartMic())return;
 void startMic(control);
};
window.addEventListener?.('diannow-lid-change',()=>{
 if(micCapture&&window.diannowLid?.restricted?.())turnMicOff();
});
async function startMic(autoChannel=null){
 if(!connected||!pc||!microphoneSender){micState('lost','电脑音频连接尚未就绪，请连接后点按重试');return;}
 if(window.diannowLid?.restricted?.()){micState('unavailable','当前连接不允许使用麦克风');return;}
 micAttempted=true;
 const blocked=micEnvironmentFailure();
 if(blocked){micState(...blocked);return;}
 const sender=microphoneSender,peer=pc,generation=++microphoneGeneration;
 const capture={peer,original:micMode.value==='original',source:null,output:null,context:null};
 micCapture=capture;microphoneBusy=true;micState('waiting','请允许浏览器使用麦克风，再次点按可取消');
 const current=()=>{
  if(micCapture!==capture||generation!==microphoneGeneration||peer!==pc||!connected||sender!==microphoneSender)return false;
  if(autoChannel&&!capture.attached&&(control!==autoChannel||!canAutoStartMic())){
   turnMicOff();return false;
  }
  return true;
 };
 capture.onConnection=()=>{
  if(['disconnected','failed','closed'].includes(peer.connectionState)&&micCapture===capture){
   turnMicOff();micState('lost','连接中断，本机麦克风已关闭');
  }
 };
 peer.addEventListener('connectionstatechange',capture.onConnection);
 try{
  micDeadline(capture,30000,()=> '等待麦克风授权超时。'+micExternalHint);
  let source;
  try{
   // Manual retries must reach getUserMedia in the original click.
   const requested=navigator.mediaDevices.getUserMedia({audio:micSettings(capture.original),video:false});
   if(!capture.original){
    const Audio=window.AudioContext||window.webkitAudioContext;
    if(Audio)try{
     capture.context=new Audio({latencyHint:'interactive'});
     capture.context.resume().catch(()=>{});
    }catch{}
   }
   source=await requested;
  }
  catch(error){
   if(!current()||!['OverconstrainedError','NotSupportedError','TypeError'].includes(error?.name))throw error;
   source=await navigator.mediaDevices.getUserMedia({audio:true,video:false});capture.basic=true;
  }
  if(!current()){stopMicrophoneTracks(source);return;}
  capture.source=source;const input=source.getAudioTracks()[0];
  if(!input||input.readyState==='ended')throw Error('设备没有提供音频');
  micDeadline(capture,8000,()=> '连接麦克风超时，请重新连接电脑后点按重试');
  micState('starting');
  // Permission was granted. Start opening the Windows playback endpoint while
  // the browser attaches the audio track to the existing connection.
  capture.enabledAt=performance.now();
  send({type:'microphoneState',enabled:true});
  const track=micTrack(capture,source);
  if(!current())return;
  try{if('contentHint' in track)track.contentHint=capture.original?'music':'speech';}catch{}
  try{await sender.replaceTrack(track);}
  catch(error){
   if(!current()||track===input)throw error;
   discardMicProcessing(capture);await sender.replaceTrack(input);
  }
  if(!current())return;
  if(input.readyState==='ended')throw Error('设备停止了麦克风输入');
  microphoneStream=capture.output||source;capture.attached=true;
  micSenderOptions(sender,capture.original).catch(()=>{});
  input.addEventListener('ended',()=>{if(current()){turnMicOff();micState('failed','设备停止了麦克风输入，再次点按可以开启');}});
  input.addEventListener('mute',()=>{if(current())micFeedback();});
  input.addEventListener('unmute',()=>{if(current())micFeedback();});
  micFeedback();checkFirstMicAudio(capture,sender);
 }catch(e){
  if(current()){
   // An identically named exception from replaceTrack is a connection
   // failure. The microphone may already have been authorised and live.
   const failure=!capture.source?micFailure(e):capture.source.getAudioTracks()[0]?.readyState!=='live'
    ?['unavailable','设备未提供有效麦克风输入，请检查本机录音设备后重试。','输入中断']
    :['failed','本机已获授权，但音频传输失败。请重新连接电脑后重试。','传输失败'];
   turnMicOff();
   micState(...failure);
  }
 }finally{if(current())microphoneBusy=false;}
}
function turnMicOff(){
 const sender=microphoneSender;resetMicrophone(false);
 if(sender)try{Promise.resolve(sender.replaceTrack(null)).catch(()=>{});}catch{}
 if(connected)send({type:'microphoneState',enabled:false});
}
micButton.onclick=()=>{if(micCapture)turnMicOff();else startMic();};
micMode.onchange=()=>{
 try{localStorage.setItem('diannow.micMode',micMode.value);}catch{}
 if(micCapture){turnMicOff();startMic();}
};
micState('off');
