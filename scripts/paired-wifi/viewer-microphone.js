// The capture session belongs to one peer. A late permission result must never
// reopen a device after the user turned it off or the peer was replaced.
const micButton=document.getElementById('microphone');
const micMode=document.getElementById('micMode');
const micInfo=document.getElementById('micInfo');
let micCapture=null;
try{if(localStorage.getItem('diannow.micMode')==='original')micMode.value='original';}catch{}
const micLabels={off:'已关闭',waiting:'等待授权',starting:'连接中',sending:'发送中',on:'已开启',muted:'输入暂停',lost:'连接中断',failed:'未开启'};
function micState(state,detail=''){
 const label='麦克风 · '+micLabels[state];
 if(micButton.dataset.state!==state){
  micButton.dataset.state=state;micButton.textContent=label;
  micButton.setAttribute('aria-pressed',String(['starting','sending','on','muted'].includes(state)));
 }
 const text=detail||label;
 if(micInfo.textContent!==text)micInfo.textContent=text;
}
function micSettings(original){
 return {sampleRate:{ideal:48000},channelCount:{ideal:original?2:1},latency:{ideal:.01},
  echoCancellation:!original,autoGainControl:!original,noiseSuppression:!original};
}
function closeMic(capture){
 if(!capture)return;
 clearTimeout(capture.probe);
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
 if(report&&(!Number.isFinite(report.time)||report.time<capture.enabledAt))return;
 if(track.muted){micState('muted','设备暂时没有提供麦克风输入');return;}
 const mode=capture.original?'原声收音':'语音增强';
 if(report?.microphoneError){micState('sending',mode+' · Windows 音频设备暂未就绪');return;}
 if(report&&typeof report.microphoneReceiving==='boolean'){
  capture.receiving=report.microphoneReceiving;
  capture.receivedFirst||=capture.receiving;
 }
 if(report&&typeof report.microphoneRouteDeferred==='boolean')capture.routeDeferred=report.microphoneRouteDeferred;
 if(capture.receivedFirst){
  clearTimeout(capture.probe);
  micState('on',mode+(capture.routeDeferred?' · 请在 Windows 录音应用中选择 CABLE Output':capture.receiving?' · Windows 正在接收':' · 等待声音'));
 }
 else micState('sending',mode+' · 正在发送，等待 Windows 接收');
}
function checkFirstMicAudio(capture){
 const deadline=performance.now()+2100;
 function probe(){
  if(micCapture!==capture||capture.receivedFirst||!connected||performance.now()>=deadline)return;
  send({type:'ping',time:performance.now()});
  capture.probe=setTimeout(probe,180);
 }
 probe();
}
async function micSenderOptions(sender,original){
 if(!sender.getParameters||!sender.setParameters)return;
 const params=sender.getParameters();if(!params.encodings?.length)return;
 for(const encoding of params.encodings)encoding.maxBitrate=original?128000:64000;
 try{await sender.setParameters(params);}catch{}
}
async function startMic(){
 if(!connected||!pc||!microphoneSender){micState('off','连接电脑后可以开启麦克风');return;}
 if(!microphoneReady){micState('off','Windows 虚拟麦克风尚未就绪');return;}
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
  if(!capture.original){
   const Audio=window.AudioContext||window.webkitAudioContext;
   if(Audio)try{
    capture.context=new Audio({latencyHint:'interactive'});
    capture.context.resume().catch(()=>{});
   }catch{}
  }
  const source=await navigator.mediaDevices.getUserMedia({audio:micSettings(capture.original),video:false});
  if(!current()){stopMicrophoneTracks(source);return;}
  capture.source=source;const input=source.getAudioTracks()[0];
  if(!input||input.readyState==='ended')throw Error('设备没有提供音频');
  let track=input;
  micState('starting');
  // Permission was granted. Start opening the Windows playback endpoint while
  // the browser attaches the audio track to the existing connection.
  capture.enabledAt=performance.now();
  send({type:'microphoneState',enabled:true});
  const context=capture.context;
  if(context?.state==='running'){
   const from=context.createMediaStreamSource(source),filter=context.createBiquadFilter(),gain=context.createGain(),level=context.createDynamicsCompressor();
   filter.type='highpass';filter.frequency.value=80;filter.Q.value=.707;
   gain.gain.value=1.6;
   level.threshold.value=-15;level.knee.value=8;level.ratio.value=4;level.attack.value=.003;level.release.value=.10;
   const out=context.createMediaStreamDestination();
   try{out.channelCount=1;}catch{}
   from.connect(filter).connect(gain).connect(level).connect(out);capture.output=out.stream;track=out.stream.getAudioTracks()[0];
  }else if(context){
   context.close().catch(()=>{});capture.context=null;
  }
  if(!current())return;
  if('contentHint' in track)track.contentHint=capture.original?'music':'speech';
  await sender.replaceTrack(track);
  if(!current())return;
  if(input.readyState==='ended')throw Error('设备停止了麦克风输入');
  microphoneStream=capture.output||source;capture.attached=true;
  micSenderOptions(sender,capture.original);
  input.addEventListener('ended',()=>{if(current()){turnMicOff();micState('failed','设备停止了麦克风输入，再次点按可以开启');}});
  input.addEventListener('mute',()=>{if(current())micFeedback();});
  input.addEventListener('unmute',()=>{if(current())micFeedback();});
  micFeedback();checkFirstMicAudio(capture);
 }catch(e){
  if(current()){
   turnMicOff();
   micState('failed',e.name==='NotAllowedError'?'麦克风权限未开启，可在浏览器网站设置中允许':'麦克风未开启 · '+e.message);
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
