// The capture session belongs to one peer. A late permission result must never
// reopen a device after the user turned it off or the peer was replaced.
const micButton=document.getElementById('microphone');
const micMode=document.getElementById('micMode');
const micInfo=document.getElementById('micInfo');
let micCapture=null,micEnabledAck=false;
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
 if(capture.onConnection)capture.peer.removeEventListener('connectionstatechange',capture.onConnection);
 stopMicrophoneTracks(capture.source);stopMicrophoneTracks(capture.output);
 if(capture.context&&capture.context.state!=='closed')capture.context.close().catch(()=>{});
}
function resetMicrophone(interrupted=true){
 const prior=micCapture;microphoneGeneration++;micCapture=null;microphoneStream=null;
 micEnabledAck=false;microphoneBusy=false;closeMic(prior);
 micState(interrupted&&(prior||micButton.dataset.state==='lost')?'lost':'off');
}
function micFeedback(report){
 const capture=micCapture,track=capture?.source?.getAudioTracks()[0];
 if(!capture||!track||!microphoneStream||track.readyState!=='live')return;
 if(track.muted){micState('muted','设备暂时没有提供麦克风输入');return;}
 const mode=capture.original?'原声收音':capture.output?'语音增强':'浏览器语音处理';
 if(report?.microphoneError){micState('sending',mode+' · Windows 音频设备暂未就绪');return;}
 if(report&&typeof report.microphoneReceiving==='boolean')capture.receiving=report.microphoneReceiving;
 if(report&&typeof report.microphoneRouteDeferred==='boolean')capture.routeDeferred=report.microphoneRouteDeferred;
 if(micEnabledAck&&capture.receiving===true)micState('on',mode+(capture.routeDeferred?' · Windows 已收音，请在录音应用中选择 CABLE Output':' · Windows 正在接收'));
 else if(micEnabledAck&&capture.receiving===undefined)micState('on',mode+' · Windows 已确认开启');
 else micState('sending',mode+' · 正在发送，等待 Windows 接收');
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
  let resumed;
  if(!capture.original){
   const Audio=window.AudioContext||window.webkitAudioContext;
   if(Audio)try{
    capture.context=new Audio({latencyHint:'interactive'});
    resumed=capture.context.resume().then(()=>true,()=>false);
   }catch{}
  }
  const source=await navigator.mediaDevices.getUserMedia({audio:micSettings(capture.original),video:false});
  if(!current()){stopMicrophoneTracks(source);return;}
  capture.source=source;const input=source.getAudioTracks()[0];
  if(!input||input.readyState==='ended')throw Error('设备没有提供音频');
  let track=input;
  micState('starting');
  const context=capture.context;
  if(context&&await Promise.race([resumed,new Promise(r=>setTimeout(()=>r(false),300))])&&current()){
   const from=context.createMediaStreamSource(source),filter=context.createBiquadFilter(),level=context.createDynamicsCompressor();
   filter.type='highpass';filter.frequency.value=80;filter.Q.value=.707;
   level.threshold.value=-18;level.knee.value=12;level.ratio.value=2.5;level.attack.value=.006;level.release.value=.12;
   const out=context.createMediaStreamDestination();
   try{out.channelCount=1;}catch{}
   from.connect(filter).connect(level).connect(out);capture.output=out.stream;track=out.stream.getAudioTracks()[0];
  }
  if(!current())return;
  if('contentHint' in track)track.contentHint=capture.original?'music':'speech';
  microphoneStream=capture.output||source;await sender.replaceTrack(track);
  if(!current())return;
  if(input.readyState==='ended')throw Error('设备停止了麦克风输入');
  micSenderOptions(sender,capture.original);
  input.addEventListener('ended',()=>{if(current()){turnMicOff();micState('failed','设备停止了麦克风输入，再次点按可以开启');}});
  input.addEventListener('mute',()=>{if(current())micFeedback();});
  input.addEventListener('unmute',()=>{if(current())micFeedback();});
  send({type:'microphoneState',enabled:true});micFeedback();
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
