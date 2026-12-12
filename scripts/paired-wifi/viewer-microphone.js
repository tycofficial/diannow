// The capture session belongs to one peer. A late permission result must never
// reopen a device after the user turned it off or the peer was replaced.
const micButton=document.getElementById('microphone');
const micMode=document.getElementById('micMode');
const micInfo=document.getElementById('micInfo');
let micCapture=null;
try{if(localStorage.getItem('diannow.micMode')==='original')micMode.value='original';}catch{}
const micLabels={off:'已关闭',waiting:'等待授权',starting:'连接中',sending:'等待电脑接收',on:'已开启',muted:'输入暂停',lost:'连接中断',failed:'点按重试',denied:'权限未开启',unavailable:'设备不可用'};
micButton.setAttribute('aria-describedby','micInfo');
function micState(state,detail=''){
 const label='麦克风 · '+micLabels[state];
 if(micButton.dataset.state!==state){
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
function micFailure(error){
 switch(error?.name){
  case 'NotAllowedError':case 'SecurityError':return ['denied','请在浏览器的网站设置中允许麦克风，再点按重试'];
  case 'NotFoundError':return ['unavailable','没有可用的麦克风，请检查本机音频输入后点按重试'];
  case 'NotReadableError':case 'AbortError':return ['unavailable','无法读取本机麦克风，请结束其他通话或录音后点按重试'];
  case 'InvalidStateError':return ['failed','请回到当前网页，等电脑连接后点按重试'];
  case 'InvalidModificationError':return ['failed','当前音频连接不支持麦克风，请重新连接后点按重试'];
  default:return ['failed','麦克风未开启 · '+(error?.message||'请再次点按重试')];
 }
}
async function startMic(){
 if(!connected||!pc||!microphoneSender){micState('lost','电脑音频连接尚未就绪，请连接后点按重试');return;}
 if(window.isSecureContext===false||!navigator.mediaDevices?.getUserMedia){micState('unavailable','请用 Safari 等浏览器打开 HTTPS 主入口，再点按麦克风');return;}
 const sender=microphoneSender,peer=pc,generation=++microphoneGeneration;
 const capture={peer,original:micMode.value==='original',source:null,output:null,context:null};
 micCapture=capture;microphoneBusy=true;micState('waiting','请允许浏览器使用麦克风，再次点按可取消');
 const current=()=>micCapture===capture&&generation===microphoneGeneration&&peer===pc&&connected&&sender===microphoneSender;
 capture.onConnection=()=>{
  if(['disconnected','failed','closed'].includes(peer.connectionState)&&micCapture===capture){
   turnMicOff();micState('lost','连接中断，本机麦克风已关闭');
  }
 };
 peer.addEventListener('connectionstatechange',capture.onConnection);
 try{
  micDeadline(capture,30000,()=> '等待麦克风授权超时，请检查网站权限后重新点按');
  let source;
  try{
   // Keep both calls in the original click. Do not wait for Web Audio,
   // permission queries, or a Windows readiness report before capture.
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
   turnMicOff();
   micState(...micFailure(e));
  }
 }finally{if(current())microphoneBusy=false;}
}
function turnMicOff(){
 const sender=microphoneSender;resetMicrophone(false);
 if(sender)Promise.resolve(sender.replaceTrack(null)).catch(()=>{});
 if(connected)send({type:'microphoneState',enabled:false});
}
micButton.onclick=()=>{if(micCapture)turnMicOff();else startMic();};
micMode.onchange=()=>{
 try{localStorage.setItem('diannow.micMode',micMode.value);}catch{}
 if(micCapture){turnMicOff();startMic();}
};
micState('off');
