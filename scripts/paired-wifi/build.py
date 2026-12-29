"""Build the independent /wifi/ entry from an already built DIANNOW v24 viewer."""
import subprocess
import re
from pathlib import Path
root = Path(__file__).resolve().parents[2]
page = (root / 'index.html').read_text(encoding='utf8')
if 'const VIEWER_BUILD=24' not in page:
    page = subprocess.check_output(['git','show','c56d60e9241a99b474a79d0fd06a5a2d4671acb5:index.html'],cwd=root).decode('utf8')
def once(old, new):
    global page
    if page.count(old) != 1:
        raise ValueError('Viewer source changed: ' + old[:50])
    page = page.replace(old,new)
once('<head>', '<head><meta name="referrer" content="no-referrer"><script src="./mode.js"></script><script src="./signal.js"></script><script src="./access.js"></script><script src="./input-health.js"></script><script src="./recovery.js"></script><script src="./pad-gestures.js" defer></script><script src="./quiet-power.js" defer></script><script src="./pad.js" defer></script>')
begin = page.index("  var stage='boot',origin=")
end = page.index('  function fail(', begin)
page = page[:begin] + "  var stage='boot';\n  function report(next){stage=next;}\n" + page[end:]
begin=page.index('<form id="pairBox"')
end=page.index('</form>',begin)+len('</form>')
page=page[:begin]+page[end:]
begin=page.index('const signalingOrigin=')
end=page.index('function gatherForOffer(',begin)
page=page[:begin]+"""let pairingKey=null;
function showPairing(){statusEl.textContent='等待设备授权';overlay.textContent='首次打开此浏览器时，确认完成后本页会自动连接。'}
async function api(path,options={}){
 if(!pairingKey)pairingKey=await window.diannowAccess.get();
 return window.diannowWifi.api(path,{...options,relayAttempt:fullGatherNext,tcpAttempt:attemptRoute==='tcp'},pairingKey);
}
"""+page[end:]
begin = page.index('  const attemptServers=tcpFallback?')
end = page.index('pc=new RTCPeerConnection', begin)
page = page[:begin] + '  const attemptServers=iceServers;' + page[end:]
once('await gatherForOffer(active,relayAvailable,!fullGather);','await gatherForOffer(active,relayAvailable&&fullGather,true);')
once('  const offer=active.localDescription;', r'''  const allowReverse=(window.diannowRoute.directOnly&&separateOnRetry)||forceRelay||(attemptRoute==='mixed'&&(!fullGather||!window.diannowRoute.compatibleRelays(iceServers).length));
  const offer=window.diannowRecovery.localOffer(active,allowReverse);
  // A mobile browser with no local candidates cannot use an empty first
  // offer on a UDP-blocked network. Reuse a late authenticated TURN reply
  // immediately, while preserving reverse ICE if no TCP path is configured.
  if(offer.reverse&&!fullGather&&attemptRoute==='mixed'&&!/^a=candidate:/m.test(offer.sdp)){
   const ready=await window.diannowWifi.lateRelay?.(pairingKey);
   if(!current())return;
   if(ready){restartPending(false);return;}
  }
  const candidatePattern=window.diannowRoute.relayOnly?/^a=candidate:[^\r\n]+ typ relay\b/im:/^a=candidate:/m;
  if(!candidatePattern.test(offer.sdp)&&!offer.reverse){
   if(window.diannowRoute.directOnly)throw Error('当前网络尚未找到直连路径');
   if(forceRelay)throw Error('TCP/TLS 中继未提供可用地址');
   throw Error('当前网络未取得可用线路，正在重新连接');
  }''')
once("let reply;\n try{reply=await api('/api/ice',{cache:'no-store'})}catch{return}","const reply=await api('/api/ice',{cache:'no-store'});")
once("viewerRelayTransport:tcpFallback?'tcp':undefined", 'wifiRelay:fullGather')
once('12.02 · 23</small>','Diannow next</small>')
once('const VIEWER_BUILD=24;','const VIEWER_BUILD=120;')
once("const mode=document.getElementById('deviceMode').value;pad.hidden=mode!=='trackpad';",
     """const mode=document.getElementById('deviceMode').value;
 if(mode==='trackpad'){window.diannowRecovery.discard();window.diannowMode.select('pad');return;}
 pad.hidden=true;""")
begin=page.index('<label>清晰度 <select id="quality">')
end=page.index('</select> fps</label>',begin)+len('</select> fps</label>')
page=page[:begin]+'''<label>桌面清晰度 <select id="quality"><option value="1440" selected>2K · 2560 × 1440</option><option value="2160">4K · 3840 × 2160</option></select></label> <label>桌面目标帧率 <select id="framerate"><option value="60" selected>60 fps</option><option value="120">120 fps</option></select></label>'''+page[end:]
once('固定目标 480P / 60fps</span>','桌面目标 2K · 60 fps</span>')
once('function updateQualityLabels(){', '''let observedRoute=null,routeDescription='线路测量中';
qualitySelect.value='1440';fpsSelect.value='60';
try{
 const quality=sessionStorage.getItem('diannow.wifi.quality'),fps=sessionStorage.getItem('diannow.wifi.fps');
 if(quality==='2160'||sessionStorage.getItem('diannow.mirror-fit')==='adaptive4k')qualitySelect.value='2160';
 if(fps==='120')fpsSelect.value='120';
 if(quality&&quality!==qualitySelect.value)sessionStorage.setItem('diannow.wifi.quality',qualitySelect.value);
 if(fps&&fps!==fpsSelect.value)sessionStorage.setItem('diannow.wifi.fps',fpsSelect.value);
}catch{}
function usedRelayRecently(){
 try{return Number(localStorage.getItem('diannow.wifi.relayUntil'))>Date.now()||Number(sessionStorage.getItem('diannow.wifi.relayUntil'))>Date.now();}catch{return false;}
}
function rememberRoute(pair,report){
 if(!pair)return;
 const local=report.get(pair.localCandidateId),remote=report.get(pair.remoteCandidateId);
 if(!local||!remote)return;
 const isRelay=[local.candidateType,remote.candidateType].includes('relay');
 const sctp=pc?.sctp?.transport;
 const media=pc?.getReceivers().filter(receiver=>receiver.track?.kind==='video')||[];
 const bundled=sctp&&media.length>0&&media.every(receiver=>receiver.transport===sctp);
 let controlPair;
 try{controlPair=sctp?.iceTransport?.getSelectedCandidatePair?.()}catch{}
 const controlTypes=[controlPair?.local?.type,controlPair?.remote?.type];
 if(isRelay||controlTypes.includes('relay'))window.diannowRecovery.rememberDirectPath(false);
 else if(bundled||controlTypes.every(type=>['host','srflx','prflx'].includes(type)))window.diannowRecovery.rememberDirectPath(true);
 if(observedRoute===isRelay)return;observedRoute=isRelay;
 try{
  if(isRelay)localStorage.setItem('diannow.wifi.relayUntil',String(Date.now()+86400000));
  else{localStorage.removeItem('diannow.wifi.relayUntil');sessionStorage.removeItem('diannow.wifi.relayUntil');}
 }catch{}
}
function updateQualityLabels(){''')
once('  const iceReady=await loadIce();','  if(usedRelayRecently())fullGatherNext=true;observedRoute=null;\n  const iceReady=await loadIce();')
once('else if(pairCount>1)pair=null;let playbackQuality=null;', 'else if(pairCount>1)pair=null;rememberRoute(pair,report);let playbackQuality=null;')
once('autoRetry=setTimeout(connect,1000)}},12000);','autoRetry=setTimeout(connect,1000)}},fullGather?12000:5500);')
begin=page.index('pc=new RTCPeerConnection({iceServers:attemptServers')
end=page.index('active=pc;connectionDeadline',begin)
page=page[:begin]+"""const forceRelay=attemptRoute==='tcp';
  const fallbackServers=forceRelay&&fullGather?window.diannowRoute.compatibleRelays(iceServers):[];
  if(forceRelay&&!fallbackServers.length)throw Error('电脑未提供 TCP/TLS 中继，正在重新尝试');
  const slot=window.diannowRecovery.take(forceRelay?fallbackServers:attemptServers,routeLost,
    !window.diannowRoute.directOnly&&(forceRelay||(returningDirect&&attemptRoute==='direct')||(!mobile&&(fullGather||separateOnRetry))),retryDirect?previousPeer:null,
    forceRelay?(window.diannowRoute.relayOnly?'only':'preferred'):null);
  pc=slot.peer;"""+page[end:]
begin=page.index("  control=pc.createDataChannel('input'")
end=page.index('remoteStream=new MediaStream();',begin)
page=page[:begin]+"""  control=slot.input;motion=slot.pointer;stateChannel=slot.state;
  active.addEventListener?.('iceconnectionstatechange',()=>{
   if(pc===active&&['disconnected','failed','closed'].includes(active.iceConnectionState))quietQuality.reset();
  });
  bindChannel(control);bindChannel(motion);bindChannel(stateChannel);microphoneSender=slot.audio;
  cameraSlot=slot;
  """+page[end:]
begin=page.index('  const localOffer=await active.createOffer();')
end=page.index('  const allowReverse=',begin)
page=page[:begin]+"""  if(slot.negotiated){
   if(inputHealth.ready(slot.input)&&!document.hidden){slot.input.send(JSON.stringify({type:'videoState',enabled:true}));slot.input.send(JSON.stringify({type:'video-recover'}));}
   await slot.negotiated;if(!current())return;
   for(const track of slot.tracks){if(!(track.kind==='video'?remoteStream:remoteAudioStream).getTracks().includes(track))active.ontrack({track,receiver:active.getReceivers().find(r=>r.track===track)});}
   if(active.connectionState==='connected'){active.onconnectionstatechange();if(control.readyState==='open')control.onopen();}
   return;
  }
  await window.diannowRecovery.gather(slot,fullGather,separateOnRetry);
  if(!current())return;window.desktopBoot.stage('offer-created');
"""+page[end:]
once('separateControl:true,sdp:offer.sdp','separateControl:slot.separate,wifiFast:true,sdp:offer.sdp')
once('async function connect(){',"""function primeRecovery(){
 if(!connected||!inputHealth.ready(control)||intentional||document.hidden||window.diannowWindowActive||!pairingKey)return;
 if(!video.videoWidth||Date.now()-lastPresentedFrame>1800||performance.now()-inputConnectedAt<(inputHealth.rtt(control)>200?4000:1000))return;
 window.diannowRecovery.prime(async()=>{const config=await window.diannowWifi.waitForRelay(pairingKey);return config&&normalizeIceServers(config.iceServers)},async (desc,separate)=>{
  const id=viewerId.slice(0,43)+'-reserve-'+crypto.randomUUID().slice(0,12);
  const payload={viewerId:id,viewerVersion:'wifi-'+VIEWER_BUILD,clientKind:window.diannowMode.clientKind,separateControl:separate,wifiFast:true,wifiCamera:true,wifiSharedWindow:true,quietRate:true,type:desc.type,sdp:desc.sdp,
   preferences:{display:desiredDisplay,...desktopProfile(),videoEnabled:false,wifiRelay:true}};
  const reply=await api('/api/offer',{method:'POST',body:JSON.stringify(payload)});if(!reply.ok)throw Error('备用线路尚未就绪');return reply.json();
 }).catch(()=>{});
}
function queueReconnect(stillNeeded){
 if(intentional||document.hidden||connecting||navigator.onLine===false)return;
 const previous=pc;
 clearTimeout(autoRetry);autoRetry=setTimeout(()=>{
  if(!intentional&&!connecting&&pc===previous&&(!stillNeeded||stillNeeded()))connect();
 },100);
}
let missedAnswers=0,lastManualRetry=-Infinity;
let attemptUntil=0,attemptedMedia=false,resumeProbe=0,attemptRoute='direct',nextAutomaticRoute=null;
function advanceConnectionRoute(){
 const {directOnly,relayOnly}=window.diannowRoute;
 if(!directOnly&&!relayOnly)nextAutomaticRoute=window.diannowRecovery.nextRoute?.(attemptRoute)??{direct:'mixed',mixed:'tcp',tcp:'direct'}[attemptRoute];
 fullGatherNext=relayOnly||nextAutomaticRoute==='mixed'||nextAutomaticRoute==='tcp';
 relayNext=fullGatherNext;
}
function restartPending(resetSignal=false,rotate=true){
 if(!connecting||!attemptUntil||document.hidden||navigator.onLine===false||intentional)return;
 attemptUntil=0;if(resetSignal)window.diannowWifi.resetTransport(pairingKey);
 if(rotate)advanceConnectionRoute();
 connecting=false;connect();
}
function recentInbound(ch,age){
 return Date.now()-Math.max(lastPong||0,lastPresentedFrame||0,lastReceivedFrame||0,lastDecodedFrame||0)<age||
  !!inputHealth.recent?.(ch,age)||!!inputHealth.recent?.(motion,age)||!!window.diannowWindowAlive?.(ch,age);
}
function waitForLink(peer){
 clearTimeout(recoveryTimer);
 if(intentional||document.hidden||navigator.onLine===false)return;
 window.diannowWifi.warmForReconnect?.(pairingKey);
 if(observedRoute===false)window.diannowRecovery.prepareReconnect?.(peer);
 // A brief upload or scheduling spike can make ICE report disconnected
 // while SCTP and the media tracks are still usable. Keep the existing
 // transport alive. A closed channel or actual ICE failure retries quickly.
 const live=()=>peer.sctp?.state==='connected'&&!['failed','closed'].includes(peer.iceConnectionState);
 const mobile=primed&&window.diannowRoute.mobileLink();
 const grace=live()?(mobile?5400:3600):900;
 const since=peer.diannowLinkGap??=performance.now();
 const elapsed=()=>performance.now()-since;
 const expire=()=>{
  if(pc!==peer||!['disconnected','connecting'].includes(peer.connectionState)||intentional||document.hidden||navigator.onLine===false)return;
  // Some browsers deliver frames or Windows acknowledgements before the
  // ICE state changes. Give only this peer a bounded chance to settle.
  const left=(mobile?8400:6200)-elapsed();
  if(live()&&left>0&&recentInbound(control,1600)){
   recoveryTimer=setTimeout(expire,Math.min(left,900));return;
  }
  relayNext=false;fullGatherNext=observedRoute!==false;connecting=false;connect();
 };
 recoveryTimer=setTimeout(expire,Math.max(0,grace-elapsed()));
}
function checkNetwork(changed){
 if(document.hidden||navigator.onLine===false||intentional)return;
 if(connecting){if(attemptUntil&&Date.now()>=attemptUntil||changed&&!pc?.remoteDescription)restartPending(false,!changed);return;}
 if(pc?.connectionState==='disconnected'){waitForLink(pc);return;}
 if(!connected){
  if(pairingKey)window.diannowWifi.warmForReconnect?.(pairingKey);
  queueReconnect();return;
 }
 const peer=pc,ch=control,check=++resumeProbe;
 const budget=changed?(window.diannowRoute.mobileLink()?3200:1800):3600;
 inputHealth.confirm(ch,budget).then(ok=>{
  if(check!==resumeProbe||peer!==pc||ch!==control||document.hidden||intentional||ok)return;
  const quiet=()=>control===ch&&peer===pc&&!recentInbound(ch,budget);
  if(quiet())queueReconnect(quiet);
  else if(backendFeatures.includes('inputStreamRetirement'))startInputRepair(performance.now());
  else checkInput();
 });
}
let resumeDesktopOnShow=false;
function rememberDesktopStop(stopped){
 try{
  if(Boolean(history.state?.diannowDesktopStopped)===stopped)return;
  const next={...history.state};
  if(stopped)next.diannowDesktopStopped=true;else delete next.diannowDesktopStopped;
  history.replaceState(next,'');
 }catch{}
}
function stoppedHistoryReturn(){
 try{return history.state?.diannowDesktopStopped===true&&performance.getEntriesByType('navigation')[0]?.type==='back_forward';}catch{return false;}
}
function showDesktopStopped(){overlay.textContent='连接已断开';statusEl.textContent='已断开 · 重新连接可恢复';}
window.addEventListener('pagehide',event=>{
 resumeDesktopOnShow=event.persisted&&!intentional;
 intentional=true;connectionGeneration++;clearTimeout(autoRetry);clearTimeout(recoveryTimer);
 window.diannowMediaOfferAbort?.abort();
 discardPreviousInput();
 if(event.persisted){
  connecting=false;window.diannowRecovery.discard();if(pc||control)void closeConnection();
 }else{release();writeInput(control,{type:'disconnect'});}
});
window.addEventListener('pageshow',event=>{
 if(!event.persisted||!resumeDesktopOnShow)return;
 resumeDesktopOnShow=false;intentional=false;outageAt=null;checkNetwork(false);
});
document.addEventListener('visibilitychange',()=>{if(!document.hidden)checkNetwork(false);});
setInterval(()=>{if(connected)primeRecovery();},2500);
setInterval(()=>{
 if(!connected||connecting||intentional||document.hidden||navigator.onLine===false)return;
 checkInput();
 const stale=Date.now()-Math.max(lastPong||0,lastPresentedFrame||0)>5500;
 if(stale&&performance.now()-inputConnectedAt>5500&&!inputHealth.ready(control)
    &&!window.diannowWindowAlive?.(control,5500))queueReconnect();
},400);
async function connect(){""")
once("clearTimeout(recoveryTimer);recoveryTimer=setTimeout(()=>{if(pc===active&&active.connectionState==='disconnected'&&!intentional){relayNext=false;fullGatherNext=true;connecting=false;connect()}},12000);","waitForLink(active);")
once('autoRetry=setTimeout(connect,1000)}},fullGather?12000:5500);','autoRetry=setTimeout(connect,150)}},fullGather?8500:3500);')
once("statusEl.textContent='连接超时，正在重试';autoRetry=setTimeout(connect,1000)}},30000);",
     "statusEl.textContent='连接超时，正在重试';autoRetry=setTimeout(connect,150)}},16500);")
once("autoRetry=setTimeout(connect,5000)}}","autoRetry=setTimeout(connect,650)}}")
begin=page.index('let inputRepairTimer=null,lastInputRepair=0;')
end=page.index('async function closeConnection()',begin)
page=page[:begin]+"""const inputHealth=window.diannowInputHealth;
let inputConnectedAt=0,inputOpenedAt=0,repairStarted=0,repairChannel=null,primed=false,lastMotionSample=-Infinity;
let outageAt=0,sessionConnectMs=null,frameTimingStart=0,firstFrameMs=null;
let connectStages={};
window.addEventListener('diannow-password-submit',()=>{
 if(connecting&&!pairingKey){outageAt=performance.now();frameTimingStart=outageAt;}
});
function resetRecoveryInterval(){
 window.diannowInputHealth.recovery.reset();document.getElementById('lastRecoveryInterval')?.remove();
}
document.addEventListener('visibilitychange',resetRecoveryInterval);
window.addEventListener('pagehide',resetRecoveryInterval);
function resetInputRepair(){repairStarted=0;repairChannel=null;inputConnectedAt=inputOpenedAt=0;primed=false;}
let checkingInputPath=null;
function checkReliablePath(peer,channel,wait){
 if(checkingInputPath===channel||repairStarted)return;
 checkingInputPath=channel;
 inputHealth.confirm(channel,wait).then(ok=>{
  if(!ok&&pc===peer&&control===channel&&connected&&!connecting&&!intentional&&!document.hidden)startInputRepair(performance.now());
 }).finally(()=>{if(checkingInputPath===channel)checkingInputPath=null;});
}
function startInputRepair(now){
 if(!repairStarted){
  repairStarted=now;
  inputHealth.probe(control,true);
 }
 statusEl.textContent='正在恢复操作通道，画面继续播放';
 if(!repairChannel||repairChannel.readyState==='closed'){
  try{
   const peer=pc,candidate=pc.createDataChannel('input',{ordered:true});repairChannel=candidate;
   candidate.addEventListener('open',()=>{if(pc===peer&&repairChannel===candidate&&repairStarted)inputHealth.probe(candidate,true);},{once:true});
   candidate.addEventListener('diannowinputconfirmed',()=>{if(pc===peer&&repairChannel===candidate&&repairStarted)checkInput();});
  }catch{}
 }
 if(repairChannel)inputHealth.probe(repairChannel);
}
function checkInput(){
 if(!connected||intentional||document.hidden||pc?.connectionState!=='connected')return;
 const now=performance.now();
 if(!inputConnectedAt)inputConnectedAt=now;
 inputHealth.probe(control);inputHealth.probe(motion);
 const fenced=backendFeatures.includes('inputStreamRetirement');
 const measured=inputHealth.rtt(control)||pingRtt||360;
 // Replacing a stream retires its in-flight input. A slow relay may still be
 // delivering the original Windows probes. Use this channel's recent tail
 // latency for the extra confirmation, never for normal input dispatch.
 const samples=measured>=400&&observedRoute===true?inputHealth.probeStats?.(control):null;
 const tail=samples?.controlProbeSamples>=3?samples.controlProbeP95Ms:0;
 const wait=Math.max(Math.min(2200,Math.max(650,measured*1.8+200)),Math.min(4600,(tail||0)+300));
 if(fenced&&primed&&!repairStarted&&inputHealth.missedProbe(control,motion,wait))checkReliablePath(pc,control,wait);
 let confirmed=fenced&&repairStarted?inputHealth.confirmedSince(control,repairStarted):inputHealth.ready(control);
 if(!fenced&&!confirmed&&!repairStarted&&primed&&window.diannowWindowActive&&control?.readyState==='open'){
  // Older hosts cannot retire one reliable stream. With supported hosts a
  // scene update cannot postpone probing the replacement Windows input path.
  const budget=Math.min(14000,Math.max(7800,(pingRtt||0)*3+2000));
  if(inputHealth.recent(control,budget)||window.diannowWindowAlive?.(control,budget)){
   statusEl.textContent='窗口已连 · 等待操作确认';return;
  }
 }
 if(!confirmed&&repairChannel){
  inputHealth.probe(repairChannel);
  if(fenced?repairStarted&&inputHealth.confirmedSince(repairChannel,repairStarted):inputHealth.ready(repairChannel)){
   const previous=control,candidate=repairChannel;
   if(fenced&&previous&&!writeInput(candidate,{type:'retireInputStream',previousId:previous.id}))return;
   resetInputQueue();release();clearModifiers();resetInputQueue();
   control=candidate;repairChannel=fenced?null:previous;
   bindChannel(control);control.onopen();
   writeInput(control,{type:'release'});
   if(microphoneStream?.getAudioTracks().some(t=>t.readyState==='live'))send({type:'microphoneState',enabled:true});
   confirmed=true;
  }
 }
 if(confirmed){
  if(fenced&&repairStarted&&repairChannel){
   const unused=repairChannel;repairChannel=null;unused.close();
  }
  repairStarted=0;
  if(statusEl.textContent!=='已连接 · 操作可用')statusEl.textContent='已连接 · 操作可用';
 if(!primed){primed=true;nextAutomaticRoute=null;sessionConnectMs=now-(outageAt??now);outageAt=null;inputHealth.recovery?.ready();syncVideoState(true);}
  return;
 }
 statusEl.textContent=video.videoWidth?'画面已连 · 等待电脑确认操作':'已连接电脑 · 正在确认操作';
 if(control?.readyState==='connecting'&&now-inputConnectedAt<6200)return;
 if(control?.readyState==='open'&&now-(inputOpenedAt||inputConnectedAt)<2500)return;
 if(!repairStarted&&checkingInputPath===control&&control?.readyState==='open')return;
 if(!repairStarted)startInputRepair(now);
 const videoActive=Date.now()-Math.max(lastPresentedFrame,lastReceivedFrame,lastDecodedFrame)<2500;
 // A video or window update proves the existing transport is still alive.
 // Give the replacement stream a chance before tearing down the decoder.
 const repairBudget=videoActive||window.diannowWindowAlive?.(control,2500)?(window.diannowRoute?.mobileLink?.()?7800:6200):4200;
 if(now-repairStarted<=repairBudget||!primed&&now-inputConnectedAt<12000||window.diannowSwitchGrace?.(control))return;
 if(!primed)advanceConnectionRoute();
 const started=repairStarted,ch=control;
 // An input receipt can arrive between this check and the reconnect timer.
 const recovered=stream=>fenced?inputHealth.confirmedSince(stream,started):inputHealth.ready(stream);
 queueReconnect(()=>repairStarted===started&&control===ch&&!document.hidden&&!window.diannowSwitchGrace?.(ch)
   &&!recovered(ch)&&!(repairChannel&&recovered(repairChannel)));
}
"""+page[end:]
once('resetInputRepair();lastInputRepair=0;', 'resetInputRepair();')
begin=page.index(' if(inputRepairTimer!==null){')
end=page.index('syncVideoState(true);tryDesktopRecovery()',begin)
page=page[:begin]+""" inputOpenedAt=performance.now();inputHealth.probe(channel);
 writeInput(channel,{type:'ping',time:performance.now()});
 """+page[end:]
once("clearTimeout(answerRecoveryTimer);lastPong=Date.now();sampleStart=Date.now();",
     "clearTimeout(answerRecoveryTimer);inputConnectedAt=performance.now();")
once("statusEl.textContent=control?.readyState==='open'?'已连接 · 操作可用':'画面已连接 · 操作通道连接中';",
     "statusEl.textContent=inputHealth.ready(control)?'已连接 · 操作可用':'画面已连 · 等待电脑确认操作';checkInput();")
once('if(!pc||!connected)return;repairClosedInput();','if(!pc||!connected)return;')
once("if(connected&&control?.readyState==='open')return true;notice('操作通道正在恢复，请稍候');",
     "if(connected&&inputHealth.recent(control,10000))return true;checkInput();notice('正在等待 Windows 确认操作');")
once("const channel=fast&&motion?.readyState==='open'?motion:control;",
     "const channel=fast&&inputHealth.ready(motion)?motion:control;")
once("function bindChannel(channel){const peer=pc;", """function bindChannel(channel){const peer=pc;
 if(channel===control){
  quietQuality.reset();inputHealth.recovery?.bind(channel);
  channel.addEventListener('close',()=>{if(pc===peer&&channel===control)quietQuality.reset();});
 }
 channel.addEventListener('diannowinputready',()=>{if(pc===peer&&channel===control){checkInput();quietQuality.draw();}});
 channel.addEventListener('diannowinputconfirmed',()=>{if(pc===peer&&channel===control&&repairStarted)checkInput();});
 channel.addEventListener('close',()=>setTimeout(()=>{
  if(pc!==peer||intentional||!primed)return;
  if(transportLost())queueReconnect();else if(channel===control)checkInput();
 },0));
 """)
once("connected=state==='connected';","connected=state==='connected';if(!connected)quietQuality.reset();")
once("if(connecting)return;connecting=true;intentional=false;clearTimeout(autoRetry);",
     "if(connecting)return;if(outageAt===null)outageAt=performance.now();frameTimingStart=outageAt;firstFrameMs=null;sessionConnectMs=null;const routeLost=transportLost()||!!pc&&!inputHealth.ready(control);connecting=true;intentional=false;clearTimeout(autoRetry);")
once("viewerVersion:'12.02.'+VIEWER_BUILD,separateControl:slot.separate","viewerVersion:'12.02.'+VIEWER_BUILD,clientKind:window.diannowMode.clientKind,separateControl:slot.separate,wifiCamera:true,wifiSharedWindow:true,quietRate:true")
once("pc.ontrack=event=>{if(!current())return;", "pc.ontrack=event=>{if(!current()||event.track===slot.camera?.receiver.track)return;")
once('receiverReport={receivedFps:', 'receiverReport={connectMs:sessionConnectMs,heartbeatMs:pingRtt,controlAckMs:inputHealth.rtt(control),receivedFps:')
once("const iceReady=await loadIce();","const iceReady=window.diannowRecovery.canTake(routeLost)||await loadIce();")
once('const fullGather=fullGatherNext;', "const fullGather=Boolean(relayAvailable&&fullGatherNext);")
once("document.getElementById('connect').onclick=connect;", """let manualCheck=false;
document.getElementById('connect').onclick=async()=>{
 if(manualCheck||connecting)return;
 if(!connected||intentional||!pc||['closed','failed'].includes(pc.connectionState)){connect();return;}
 const peer=pc,channel=control;
 const wait=Math.min(3200,Math.max(450,2*(inputHealth.rtt(channel)??300)+180,(pingRtt||0)+450));
 manualCheck=true;
 try{
  statusEl.textContent='正在确认电脑操作';
  const ok=await inputHealth.confirm(channel,wait);
  if(pc!==peer||intentional||connecting)return;
  if(ok){
   if(wantsDesktopVideo()&&!videoPlaybackBlocked&&desktopFrameAge(Date.now())>=15000){
    connect();return;
   }
   if(wantsDesktopVideo()&&(video.paused||desktopFrameAge(Date.now())>=1800)){
    writeInput(channel,{type:'video-recover'});resumeVideoPlayback();
   }else if(wantsWindowVideo()&&(video.paused||Date.now()-(lastWindowPresentedFrame||windowVideoStartedAt||Date.now())>=1800)){
    const token=windowRefreshTarget();
    if(!sendWindowRefresh(token,false))writeInput(channel,{type:'video-recover'});
    resumeVideoPlayback();
   }
   checkInput();return;
  }
  if(!transportLost()&&(Date.now()-lastPresentedFrame<3000||Date.now()-lastReceivedFrame<3000||inputHealth.ready(motion)||inputHealth.ready(control))){
   startInputRepair(performance.now());return;
  }
  connect();
 }finally{manualCheck=false;}
};""")
once("function queueReconnect(stillNeeded){", """function transportLost(){
 if(!pc)return false;
 return ['failed','closed','disconnected'].includes(pc.connectionState)||pc.sctp?.state==='closed'||
  [control,motion,stateChannel].every(ch=>ch&&ch.readyState==='closed');
}
function queueReconnect(stillNeeded){""")
once("channel?.bufferedAmount<(fast?4096:critical?8192:65536)","channel?.bufferedAmount<(fast?(channel===motion?1536:512):critical?8192:65536)")
once("writeState:event=>stateChannel?.readyState==='open'&&stateChannel.bufferedAmount<2048&&writeInput(stateChannel,event)",
     """writeState:event=>{
 const target=control?.readyState==='open'&&control.bufferedAmount<2048?control:stateChannel;
 return !!target&&target.bufferedAmount<2048&&writeInput(target,event);
}""")
once("function syncVideoState(force=false){const enabled=!document.hidden,now=Date.now();",
     """window.diannowSetWindowView=(active,shared=false)=>{
 const changed=window.diannowWindowActive!==active;
 const windowVideo=active&&shared,switchedVideo=Boolean(window.diannowWindowVideoActive)!==windowVideo;
 window.diannowWindowActive=active;
 window.diannowWindowVideoActive=windowVideo;
 if(changed||switchedVideo)window.diannowQuietQuality?.clearFrame?.();
 if(switchedVideo){
  const now=Date.now();
  windowVideoStartedAt=windowVideo?now:0;
  lastWindowPresentedFrame=windowVideo?now:0;previousPresentation=null;previousStats=null;
  resetPresentationSamples();
  window.diannowRecovery.resetReceiverDelay?.(pc,video.srcObject?.getVideoTracks?.()[0]);
  if(windowVideo){
   windowStallGuard.enter(now,{width:video.videoWidth||0,height:video.videoHeight||0});
   if(!document.hidden){observeVideoFrames();if(video.paused&&!videoPlaybackBlocked)resumeVideoPlayback();}
  }else windowStallGuard.reset();
 }
 if(active){window.diannowRecovery.discard();window.diannowRecovery.clearStill();}
 const switching=window.diannowViewChanging?.();
 syncVideoState(!switching);
 // winEnd already resumes the sender and invalidates old encoded frames.
 if(!active&&!window.diannowWindowSelecting?.()&&(changed||switching))resumeDesktopView(!switching);
};
function syncVideoState(force=false){const enabled=!document.hidden&&!window.diannowWindowActive,now=Date.now();
 if(!enabled&&firstFrameMs===null)frameTimingStart=null;
 // Confirm the Windows input path before filling a TCP relay with the
 // first keyframe. A local connection still starts video immediately.
 if(enabled&&!primed&&!inputHealth.ready(control)&&(attemptRoute!=='direct'||!connected||control?.readyState!=='open'))return false;""")
once("function syncVideoState(force=false){const enabled=!document.hidden&&!window.diannowWindowActive,now=Date.now();",
     """window.diannowSetCameraView=active=>{
 if(window.diannowCameraActive!==active)window.diannowQuietQuality?.clearFrame?.();
 window.diannowCameraActive=active;
 document.body.classList.toggle('camera-view',active);window.diannowRecovery.clearStill();
 if(active&&(window.diannowWindowActive||window.diannowWindowSelecting?.()))window.diannowReturnToDesktop?.(true);
 syncVideoState(true);
 if(!active)resumeDesktopView();
};
function wantsDesktopVideo(){return !document.hidden&&!window.diannowWindowActive&&!window.diannowWindowSelecting?.()&&!window.diannowCameraActive;}
function resumeDesktopView(refresh=true){
 if(!connected||!wantsDesktopVideo())return;
 beginVideoWatch();resumeVideoPlayback();
 if(refresh)send({type:'video-recover'});
}
window.diannowRetryDesktopFrame=()=>{
 if(!connected||!primed||!wantsDesktopVideo()||videoPlaybackBlocked||intentional)return;
 if(video.paused)resumeVideoPlayback();
 if(!lastVideoRecovery||Date.now()-lastVideoRecovery>1500){
  syncVideoState(true,true);
  if(send({type:'video-recover'}))lastVideoRecovery=Date.now();
 }
};
function syncVideoState(force=false){const enabled=wantsDesktopVideo(),now=Date.now();""")
once("value.videoEnabled!==!document.hidden)syncVideoState(true)", "value.videoEnabled!==wantsDesktopVideo()&&Date.now()-lastVideoStateSentAt>=1000)syncVideoState(true,true)")
once("function syncVideoState(force=false){const enabled=wantsDesktopVideo()", "function syncVideoState(force=false,reassert=false){const enabled=wantsDesktopVideo()")
once("if(!send({type:'videoState',enabled}))return false;", "if(!send({type:'videoState',enabled,reassert}))return false;if(enabled&&connected&&firstFrameMs===null)window.desktopBoot?.stage?.('video-requested');")
once("videoRequestedEnabled:document.hidden?0:1", "videoRequestedEnabled:wantsDesktopVideo()?1:0")
once("function send(event,fast=false,legacyState=false){","""function send(event,fast=false,legacyState=false){
 if(window.diannowLid?.restricted?.()&&['move','relative','touch','button','wheel','key','keyState','text'].includes(event.type))return false;
 if(window.diannowExtendedBusy?.()&&!['videoState','audioState','microphoneState','ping','disconnect','release','dropPendingInput'].includes(event.type))return false;
 if(window.diannowViewChanging?.()&&['move','relative','touch','button','wheel','key','keyState','text'].includes(event.type))return false;
 if(window.diannowWindowActive&&['relative','move','release'].includes(event.type)&&window.diannowWindowInput?.(event))
  return event.type==='release'?writeInput(control,event):true;
 if(window.diannowWindowSelecting?.()&&['key','keyState','text'].includes(event.type))return false;
 if(window.diannowWindowActive&&['key','keyState','text','button','wheel'].includes(event.type)){
  if(wantsWindowVideo())windowStallGuard.noteInteraction(Date.now());
  if(!event.id)event.id=++inputId;
  return !!window.diannowWindowInput?.(event,error=>typingAck({id:event.id,error:error?'Windows 未执行此操作':null}));
 }
""")
once("videoEnabled:!document.hidden,wifiRelay:fullGather", "videoEnabled:false,wifiRelay:fullGather")
once("if(event.type==='ping'&&stateChannel?.readyState==='open'&&stateChannel.bufferedAmount<2048&&writeInput(stateChannel,event))return true;",
     """if(event.type==='ping'){
  const target=control?.readyState==='open'&&control.bufferedAmount<2048?control:stateChannel;
  return !!target&&target.bufferedAmount<2048&&writeInput(target,event);
 }""")
once("' ms · 最近操作确认 '+formatMs(inputAckMs)", """' ms · 操作通道往返 '+formatMs(inputHealth.rtt(control))+' ms · 最近操作确认 '+formatMs(inputAckMs)""")
once("let desiredDisplay='original',actualDisplay=null,","let chosenDisplay=false,desiredDisplay='original',actualDisplay=null,")
once("if(!request&&actual!==desiredDisplay&&!displayError){requestDisplay(desiredDisplay);return}",
     """if(!request&&!chosenDisplay)desiredDisplay=actual;
 if(!request&&actual!==desiredDisplay&&!displayError){requestDisplay(desiredDisplay);return}""")
once('clearDisplayRequest();desiredDisplay=value;displayError=', 'clearDisplayRequest();chosenDisplay=true;desiredDisplay=value;displayError=')
once("if(!backendFeatures.includes('relativePointer')&&event.type==='relative')",
     "if(backendFeatures.length&&!backendFeatures.includes('relativePointer')&&event.type==='relative')")
once("if(!event.id&&(['key','text','button','wheel','keyState'].includes(event.type)",
     """if(!event.id&&['move','relative','touch'].includes(event.type)&&performance.now()-lastMotionSample>=200){
  lastMotionSample=performance.now();event.id=++inputId;
  if(fast&&!event.checkpoint&&(event.type!=='touch'||event.phase==='move'))event.motionSample=true;
 }
 if(!event.id&&(['key','text','button','wheel','keyState'].includes(event.type)""")
once("if(event.type==='move'||event.type==='button'&&event.x!==undefined){cursorMovedAt",
     "if(event.type==='move'||event.type==='touch'&&event.phase!=='cancel'||event.type==='button'&&event.x!==undefined){cursorMovedAt")
once("function resetVideoProgress(){frameObserverGeneration++;try{if(frameObserverId!==null)video.cancelVideoFrameCallback?.(frameObserverId)}catch{}frameObserverId=null;frameObserverActive=false;compositorFrames=0;",
     """let lastDecodedFrame=0,videoRebound=false,lastPlaybackRetry=0,lastWindowPresentedFrame=0,windowVideoStartedAt=0,windowRefreshSeq=0;
const windowStallGuard=window.diannowRecovery.createWindowStallGuard();
function resetFrameObserver(){
 frameObserverGeneration++;try{if(frameObserverId!==null)video.cancelVideoFrameCallback?.(frameObserverId)}catch{}
 frameObserverId=null;frameObserverActive=false;compositorFrames=0;previousPresentation=null;
 resetPresentationSamples();
}
function resetVideoProgress(){resetFrameObserver();lastDecodedFrame=0;videoRebound=false;lastPlaybackRetry=0;lastVideoRecovery=0;lastWindowPresentedFrame=0;if(wantsWindowVideo()){const now=Date.now();windowVideoStartedAt=now;windowStallGuard.enter(now,{width:video.videoWidth||0,height:video.videoHeight||0});}else{windowVideoStartedAt=0;windowStallGuard.reset();}""")
once('''function resumeVideoPlayback(){
 if(document.hidden||!video.srcObject)return;
 const peer=pc,stream=video.srcObject;video.muted=true;video.playsInline=true;
 const current=()=>pc===peer&&video.srcObject===stream&&!document.hidden&&connected;
 try{const playing=video.play();Promise.resolve(playing).then(()=>{if(current())videoPlaybackBlocked=false}).catch(error=>{if(!current())return;videoPlaybackBlocked=true;overlay.textContent='轻点画面恢复播放';window.desktopBoot.stage('video-playback-blocked',error?.name||'play rejected')})}
 catch(error){if(current()){videoPlaybackBlocked=true;overlay.textContent='轻点画面恢复播放';window.desktopBoot.stage('video-playback-blocked',error?.name||'play rejected')}}
}
''', '''function resumeVideoPlayback(retry=0){
 if(document.hidden||!video.srcObject)return;
 const peer=pc,stream=video.srcObject,attempt={};video.muted=true;video.playsInline=true;
 clearTimeout(resumeVideoPlayback.pending);
 resumeVideoPlayback.attempt=attempt;
 const current=()=>resumeVideoPlayback.attempt===attempt&&pc===peer&&video.srcObject===stream&&!document.hidden&&connected;
 function failed(error){
  if(!current())return;
  videoPlaybackBlocked=error?.name==='NotAllowedError';
  if(videoPlaybackBlocked){
   overlay.textContent='轻点画面恢复播放';window.desktopBoot.stage('video-playback-blocked',error.name);return;
  }
  // play() can be aborted by replacing a stream. Do not latch a gesture gate.
  if(retry<3)resumeVideoPlayback.pending=setTimeout(()=>{
   if(current()&&!videoPlaybackBlocked&&(video.paused||video.readyState<2))resumeVideoPlayback(retry+1);
  },[160,480,1100][retry]);
 }
 try{Promise.resolve(video.play()).then(()=>{
  if(!current())return;
  videoPlaybackBlocked=false;
  if(overlay.textContent==='轻点画面恢复播放')overlay.textContent='';
 },failed)}catch(error){failed(error)}
}
window.diannowResumeWindowPlayback=()=>{if(!videoPlaybackBlocked)resumeVideoPlayback();};
''')
once("function observeVideoFrames(){", '''function recordFirstDesktopFrame(metadata){
 if(firstFrameMs!==null||frameTimingStart===null)return;
 const width=metadata?.width??video.videoWidth,height=metadata?.height??video.videoHeight;
 if(width>0&&height>0){
  firstFrameMs=Math.max(0,Math.round(performance.now()-frameTimingStart));
  window.diannowInputHealth?.recovery?.presented();
 }
}
function wantsWindowVideo(){
 return !document.hidden&&window.diannowWindowVideoActive===true&&!window.diannowCameraActive;
}
const presentationSamples=[];
let presentedWidth=0,presentedHeight=0;
function resetPresentationSamples(){
 presentationSamples.length=0;presentedWidth=presentedHeight=0;
}
function videoGapP95Ms(now){
 // Only complete, visible frame intervals count. This statistic is never a
 // liveness signal: a static document can legitimately have no new frames.
 let first=0;
 while(first<presentationSamples.length&&presentationSamples[first]<now-5000)first++;
 if(first)presentationSamples.splice(0,first);
 if(presentationSamples.length<2)return null;
 const gaps=[];
 for(let i=1;i<presentationSamples.length;i++)gaps.push(presentationSamples[i]-presentationSamples[i-1]);
 gaps.sort((a,b)=>a-b);
 return gaps[Math.ceil(gaps.length*.95)-1];
}
function visibleVideoFramePresented(metadata,now){
 const width=metadata?.width??video.videoWidth,height=metadata?.height??video.videoHeight;
 if(!(width>0&&height>0)||!wantsWindowVideo()&&!wantsDesktopVideo())return;
 if(typeof videoPlaybackBlocked!=='undefined')videoPlaybackBlocked=false;
 window.diannowQuietQuality?.videoFrame?.(width,height);
 if(Number.isFinite(now)){
  if(width!==presentedWidth||height!==presentedHeight)resetPresentationSamples();
  presentedWidth=width;presentedHeight=height;
  if(presentationSamples.length>=1024)presentationSamples.splice(0,128);
  presentationSamples.push(now);
 }
 if(wantsWindowVideo()){
  const at=Date.now();
  lastWindowPresentedFrame=at;
  windowStallGuard.notePresented(at,width,height);
  window.diannowRecovery.clearStill();
  if(overlay.textContent)overlay.textContent='';
  return;
 }
 recordFirstDesktopFrame(metadata);
 window.diannowRecovery.clearStill();
 lastPresentedFrame=Date.now();videoRebound=false;lastPlaybackRetry=0;decoderRecoveryAttempts=0;
 if(overlay.textContent)overlay.textContent='';
}
function observeVideoFrames(){''')
once("lastFrame=lastPresentedFrame=Date.now();decoderRecoveryAttempts=0;if(overlay.textContent)overlay.textContent='';schedule()",
     "visibleVideoFramePresented(metadata,now);schedule()")
once("if(source===2&&(!previous||count>previous.count)&&count>0){lastFrame=lastPresentedFrame=Date.now();decoderRecoveryAttempts=0}",
     "if(source===2&&previous?.source===2&&change>0)visibleVideoFramePresented()")
once("if(frameObserverActive){count=compositorFrames;source=1}",
     "if(frameObserverActive){if(presentedWidth){count=compositorFrames;source=1}}")
once("function presentationMetrics(playbackQuality){\n let count=", """function presentationMetrics(playbackQuality){
 const windowVideo=wantsWindowVideo();
 if(!windowVideo&&!wantsDesktopVideo()){presentationKnown=false;previousPresentation=null;resetPresentationSamples();return {fps:null,delta:null,source:null,age:null};}
 let count=""")
once("age:presentationKnown&&videoWatchStarted?Math.max(0,Date.now()-(lastPresentedFrame||videoWatchStarted)):null",
     "age:presentationKnown&&lastFrameAt?Math.max(0,Date.now()-lastFrameAt):null")
once("return {fps:change!==null?change/elapsed:null,delta:change,source,age:",
     "const lastFrameAt=windowVideo?lastWindowPresentedFrame:(lastPresentedFrame||videoWatchStarted);\n return {fps:change!==null?change/elapsed:null,delta:change,source,age:")
once("lastFrame=Date.now();lastPresentedFrame=Date.now();lastReceivedFrame=Date.now();decoderRecoveryAttempts=0;videoWatchStarted=Date.now();observeVideoFrames();",
     "beginVideoWatch();")
once('async function closeConnection(){resetInputRepair();','async function closeConnection(){window.diannowCleanupExtendedDesktop?.(intentional?\'exit\':\'disconnect\');window.diannowResetWheelStream?.();if(intentional)window.diannowRecovery.clearStill();else if(lastPresentedFrame&&wantsDesktopVideo())window.diannowRecovery.holdStill(video);window.diannowMediaOfferAbort?.abort();window.diannowMediaOfferAbort=null;discardPreviousInput();resetInputRepair();')
once("document.getElementById('stop').onclick=async()=>{intentional=true;","document.getElementById('stop').onclick=async()=>{intentional=true;resetRecoveryInterval();window.diannowRecovery.discard();")
once('function writeInput(channel,event){', "window.diannowAppChannel=()=>control?.readyState==='open'?control:null;\nwindow.diannowDistantRoute=()=>observedRoute||(inputHealth.rtt(control)||0)>120||(pingRtt||0)>150;\nfunction writeInput(channel,event){")
once("window.diannowAppChannel=()=>control?.readyState==='open'?control:null;", """window.diannowAppChannel=()=>control?.readyState==='open'?control:null;
window.diannowDesktopFrameReady=()=>connected&&primed&&wantsDesktopVideo()&&video.readyState>=2&&video.videoWidth>0&&
 (firstFrameMs!==null||typeof video.requestVideoFrameCallback!=='function'&&video.currentTime>0);
window.diannowSharedWindow=()=>connected&&backendFeatures.includes('sharedWindowVideo');
window.diannowWindowPadAnchor=()=>motionQueue&&({seq:motionQueue.relativeSeq,totalX:motionQueue.relativeX,totalY:motionQueue.relativeY});
window.diannowWindowScrollV2=()=>backendFeatures.includes('windowScrollV2');
window.diannowWindowHover=()=>backendFeatures.includes('windowHover');
window.diannowWindowHardwareKeys=()=>backendFeatures.includes('windowHardwareKeys');
window.diannowSupportsWindowIme=()=>backendFeatures.includes('windowIme');
window.diannowWindowMotion=event=>{
 if(wantsWindowVideo()&&event?.kind!=='hover')windowStallGuard.noteInteraction(Date.now());
 if(event.kind==='scrollBy')return inputHealth.ready(motion)&&motion.bufferedAmount<512&&writeInput(motion,event);
 const ch=motion?.readyState==='open'?motion:control;
 return ch?.readyState==='open'&&ch.bufferedAmount<2048&&writeInput(ch,event);
};
let cameraSlot=null;
window.diannowAccessoryPeer=feature=>connected&&pc?.connectionState==='connected'&&backendFeatures.includes(feature)?pc:null;
window.diannowAccessoryProtectionActive=()=>backendFeatures.includes('accessoryLock');
window.diannowCanRememberAccessory=()=>backendFeatures.includes('accessoryRemember');
window.diannowCameraConnection=()=>{
 const peer=window.diannowAccessoryPeer('cameraShare'),channel=window.diannowAppChannel();
 if(!peer||!channel||cameraSlot?.peer!==peer||!cameraSlot.camera?.receiver.track)return null;
 return {peer,channel,camera:cameraSlot.camera,withAudio:backendFeatures.includes('cameraAudio'),withLight:backendFeatures.includes('cameraLight'),withNight:backendFeatures.includes('cameraNight'),relayed:()=>observedRoute===true};
};
let previousCameraSound=null;
window.diannowCameraSound=active=>{
 window.diannowRecovery.tuneAudioReceiver?.(pc,remoteAudioStream?.getAudioTracks?.()[0],null,active,observedRoute);
 if(active){
  previousCameraSound=audioEnabled;
  if(!audioEnabled){audioEnabled=true;if(audioTracksReady())void enableAudio(true,true);}
 }else if(previousCameraSound===false&&audioEnabled){
  audioEnabled=false;send({type:'audioState',enabled:false});resetAudioOutput();
 }
 if(!active)previousCameraSound=null;
};
let windowRenderPeer=null,windowRenderChannel=null;
window.diannowRenderChannel=()=>{
 if(!pc||pc.connectionState!=='connected')return null;
 if(windowRenderPeer!==pc||!windowRenderChannel||['closed','closing'].includes(windowRenderChannel.readyState)){
  try{windowRenderPeer=pc;windowRenderChannel=pc.createDataChannel('window-render',{ordered:true});}catch{return null;}
 }
 return windowRenderChannel;
};""")
once("if(event.id){pendingInputTimes.set(event.id,performance.now());",
     "if(event.id){inputHealth.track(channel,event.id);actionFeedback.sent(channel,event);pendingInputTimes.set(event.id,performance.now());")
once("const inputHealth=window.diannowInputHealth;", """const inputHealth=window.diannowInputHealth;
const actionFeedback=inputHealth.actionFeedback((state,detail)=>{
 const el=document.getElementById('actionReceipt');if(!el)return;
 const text=state==='applied'?'Windows 已响应 · '+detail+' ms':state==='waiting'?'等待 Windows 操作回执':state==='unconfirmed'?'本次操作尚未确认':state==='error'?'Windows 未执行本次操作':'';
 el.dataset.state=state;el.textContent=text;el.title=state==='error'?detail:'最近一次鼠标或键盘操作的 Windows 回执';
},async channel=>{
 const peer=pc;if(!peer||channel!==control||document.hidden||intentional)return;
 const wait=Math.min(2200,Math.max(650,(inputHealth.rtt(channel)||pingRtt||360)*1.8+200));
 checkReliablePath(peer,channel,wait);
});""")
once("else if(value.type==='inputAck'){const sentAt=", "else if(value.type==='inputAck'){actionFeedback.ack(channel,value);const sentAt=")
once("function resetInputRepair(){repairStarted=0;", "function resetInputRepair(){actionFeedback.reset();repairStarted=0;")
once("if(!backendFeatures.includes('keyState')&&event.type==='keyState')",
     "if(backendFeatures.length&&!backendFeatures.includes('keyState')&&event.type==='keyState')")
once("if((e.code==='Escape'||e.key==='Escape')&&e.ctrlKey&&e.shiftKey)",
     "if(!window.diannowWindowActive&&!window.diannowWindowSelecting?.()&&(e.code==='Escape'||e.key==='Escape')&&e.ctrlKey&&e.shiftKey)")
once("target&&target!==hardwareInput&&(['INPUT','TEXTAREA','SELECT','BUTTON'].includes(target.tagName)||target.isContentEditable)",
     "target&&target!==hardwareInput&&(['INPUT','TEXTAREA','SELECT'].includes(target.tagName)||target.isContentEditable||target.closest?.('#glassPane')||target.closest?.('button')&&['Space','Enter','Tab'].includes(e.code))")
once('<option value="live">实时发送</option><option value="draft">编辑后发送</option></select></label><button id="sendTyping" hidden>发送</button>',
     '<option value="draft" selected>编辑后发送</option><option value="live">实时发送</option></select></label><button id="sendTyping">发送</button>')
once('<select id="typingMode">','<select id="typingMode" autocomplete="off">')
once('placeholder="在这里打字，内容会实时发送"', 'placeholder="在这里编辑或语音输入，完成后点击发送"')
begin=page.index('function finishTyping(){')
end=page.index('typing.addEventListener(\'compositionstart\'',begin)
page=page[:begin]+(root/'scripts/paired-wifi/viewer-typing.js').read_text(encoding='utf8')+'\n'+page[end:]
begin=page.index('function point(event){')
end=page.index('\n',begin)
page=page[:begin]+"""window.addEventListener('diannow-media-fit',()=>paintCursor(remoteCursorPoint));
function visibleVideoRect(){
 const box=video.getBoundingClientRect(),vw=video.videoWidth||1280,vh=video.videoHeight||720;
 const layout=window.diannowMediaLayout;
 if(layout)return layout.rect(box,vw,vh);
 const scale=Math.min(box.width/vw,box.height/vh),width=vw*scale,height=vh*scale;
 return {left:box.left+(box.width-width)/2,top:box.top+(box.height-height)/2,width,height};
}
function point(event){
 const box=visibleVideoRect(),clamp=value=>Math.max(0,Math.min(1,value));
 return {x:clamp((event.clientX-box.left)/Math.max(1,box.width)),y:clamp((event.clientY-box.top)/Math.max(1,box.height))};
}"""+page[end:]
begin=page.index('const box=video.getBoundingClientRect()',page.index('function paintCursor(value){'))
end=page.index('\n',begin)
page=page[:begin]+"""const element=video.getBoundingClientRect();
 if(!window.diannowWindowActive&&video.videoWidth&&video.videoHeight)window.diannowMediaLayout?.follow(element,video.videoWidth,video.videoHeight,remoteCursorPoint);
 const box=visibleVideoRect(),parent=cursor.parentElement.getBoundingClientRect();
 cursor.hidden=false;cursor.style.left=(box.left-parent.left+remoteCursorPoint.x*box.width)+'px';
 cursor.style.top=(box.top-parent.top+remoteCursorPoint.y*box.height)+'px';
}"""+page[end:]
once("sourceHeight=value.source?.height||sourceHeight;",
     "sourceWidth=value.source?.width||sourceWidth;sourceHeight=value.source?.height||sourceHeight;")
once("originalEvent.dx/(video.videoWidth||1280)", "originalEvent.dx/(sourceWidth||video.videoWidth||1280)")
once("originalEvent.dy/(video.videoHeight||720)", "originalEvent.dy/(sourceHeight||video.videoHeight||720)")
once('<div id="remoteCursor"', '<div id="desktopInput" tabindex="0" role="application"></div><div id="remoteCursor"')
once('<button id="keyboard">','<button type="button" id="pointerMode">直接指向</button><button id="keyboard">')
once('<option value="native">自动手势</option><option value="drag">直接拖动</option><option value="scroll">滑动滚动</option>',
     '<option value="native" selected>Windows 原生触控</option><option value="drag">鼠标拖动窗口与选字</option><option value="scroll">单指滚动 · 轻点点击</option>')
once('<small>轻点点击 · 双指右键／滚动</small>', '<small>轻点点击 · 长按后拖动 · 双指滚动</small>')
once('if(!requireInput())return;e.preventDefault();typing.blur();capturePointer(pad,e);', 'if((!window.diannowWindowActive&&!requireInput())||!usePadSurface(pad))return;e.preventDefault();typing.blur();capturePointer(pad,e);')
once('if(connected)padGestures.move(e)', 'if(window.diannowWindowActive||connected){padGestures.move(e);scheduleMotion()}')
once("if(e.pointerType!=='touch')focusHardware();padGestures.down(e)",
     "if(window.diannowWindowActive)window.diannowFocusWindowInput?.();else if(e.pointerType!=='touch')focusHardware();padGestures.down(e)")
once('motionQueue.checkpointRelative()};pad.onpointercancel', 'motionQueue.checkpointRelative();scheduleMotion()};pad.onpointercancel')
once('},haptic,speed:','},haptic,showHold:active=>{pad.dataset.dragging=String(active);inputSurface.classList.toggle("holding-drag",active)},speed:')
once('<label>触控板速度 <select id="padSpeed"><option value="1">1×</option><option value="1.5" selected>1.5×</option><option value="2">2×</option><option value="3">3×</option></select></label>',
     '<label id="padSpeedControl">速度 <input id="padSpeed" type="range" min="0.5" max="12" step="0.5" value="4"><output id="padSpeedValue" for="padSpeed">4×</output></label>')
once("const n=Number(document.getElementById('padSpeed').value);return n>0&&n<=3?n:1.5",
     """const gain=Number(document.getElementById('padSpeed').value)||4;
 if(relativeSurface!==pad)return gain;
 const scene=window.diannowWindowPointerRange?.();
 const width=scene?.width||sourceWidth||video.videoWidth||2560,height=scene?.height||sourceHeight||video.videoHeight||1440;
 return {x:gain*Math.max(1,width/Math.max(1,pad.clientWidth*5)),y:gain*Math.max(1,height/Math.max(1,pad.clientHeight*4))};""")
once("function resetAudioOutput(){", """function speakerState(state,label){
 const button=document.getElementById('audio');
 button.dataset.state=state;button.setAttribute('aria-pressed',String(state==='on'));button.textContent=label;
}
function resetAudioOutput(){""")
page=page.replace("document.getElementById('audio').textContent='静音'","speakerState('on','声音开启')")
page=page.replace("document.getElementById('audio').textContent='开启声音'","speakerState('off','声音关闭')")
page=page.replace("document.getElementById('audio').textContent='恢复声音'","speakerState('waiting','恢复声音')")
page=page.replace("document.getElementById('audio').textContent='正在开启…'","speakerState('waiting','声音启动中')")
once("document.getElementById('audio').textContent=audioEnabled?'等待声音…':'开启声音'",
     "speakerState(audioEnabled?'waiting':'off',audioEnabled?'等待声音':'声音关闭')")
begin=page.index('function updateQualityLabels(){')
end=page.index('function formatMs(',begin)
quiet_quality=(Path(__file__).with_name('viewer-quiet-quality.js')).read_text(encoding='utf8')
page=page[:begin]+quiet_quality+"""function desktopProfile(){
 const extQuality=window.diannowExtendedQuality?.();
 return {quality:extQuality||(qualitySelect.value==='2160'?'2160':'1440'),fps:fpsSelect.value==='60'?60:120,fixedProfile:true};
}
function updateQualityLabels(){
 const quiet=window.diannowQuiet?.mode?.()==='fake_off';
 const hint=document.getElementById('qualityhint');
 if(quietDesktopProfile.hidden===quiet){
  quietDesktopProfile.hidden=!quiet;
  qualitySelect.parentElement.hidden=fpsSelect.parentElement.hidden=hint.hidden=quiet;
 }
 if(quiet)return;
 const target=desktopProfile();
 const source=sourceHeight&&sourceWidth?'源屏 '+sourceWidth+' × '+sourceHeight+(sourceRefresh?' · '+sourceRefresh+' Hz':'')+'。':'';
 hint.textContent='桌面目标 '+(target.quality==='2160'?'4K':'2K')+' · '+target.fps+' fps。'+source+'实际画质和帧率受源屏与浏览器限制。';
}
function applyQuality(){
 const profile=desktopProfile();
 const extQuality=window.diannowExtendedQuality?.();
 try{
  if(!extQuality)sessionStorage.setItem('diannow.wifi.quality',profile.quality);
  sessionStorage.setItem('diannow.wifi.fps',String(profile.fps));
 }catch{}
 send({type:'settings',...profile});updateQualityLabels();
}
qualitySelect.onchange=()=>{
 if(window.diannowExtendedActive?.()||window.diannowExtendedBusy?.()){renderDisplay();return;}
 if(mirrorFitChoice){
  mirrorFitChoice=qualitySelect.value==='2160'?'adaptive4k':'adaptive';
  try{sessionStorage.setItem('diannow.mirror-fit',mirrorFitChoice);}catch{}
  renderDisplay();
 }else if(!window.diannowWindowActive&&!displayPending&&adaptiveMode(actualDisplay)){
  const mode=qualitySelect.value==='2160'?'adaptive4k':'adaptive';
  if(mode!==actualDisplay){requestDisplay(mode);return;}
 }
 applyQuality();
};
fpsSelect.onchange=applyQuality;
window.addEventListener('diannow-quiet-mode',updateQualityLabels);
updateQualityLabels();
"""+page[end:]
begin=page.index('function recordQuality(')
end=page.index('function notice(message)',begin)
page=page[:begin]+page[end:]
once("let activeQuality='480',sourceHeight=0,sourceRefresh=60,qualitySamples={},sampleStart=0,autoTried=false,qualityBadSamples=0,qualityGoodSeconds=0,qualityHoldUntil=0,connectionDeadline",
     "let sourceWidth=0,sourceHeight=0,sourceRefresh=0,connectionDeadline")
once("qualityBadSamples=0;qualityGoodSeconds=0;sampleStart=Date.now();","")
once("sourceRefresh=value.source?.refresh||60;", "sourceRefresh=value.source?.refresh||0;")
once("'电脑后台独立运行 · 源屏幕 '+sourceHeight+'P / '+sourceRefresh+'Hz'",
     "'源屏 '+(sourceWidth&&sourceHeight?sourceWidth+' × '+sourceHeight:'—')+' · 刷新率 '+(sourceRefresh||'—')+' Hz'")
once("quality:qualitySelect.value==='auto'?'480':qualitySelect.value,fps:Number(fpsSelect.value),fixedProfile:qualitySelect.value!=='auto'", "...desktopProfile()")
once("if(frames!==null)recordQuality(frames,elapsed);","")
begin=page.index('video.onpointerdown=event=>')
end=page.index('let lastRelativeCheckpoint=',begin)
page=page[:begin]+(root/'scripts/paired-wifi/viewer-pointer.js').read_text(encoding='utf8')+'\n'+page[end:]
once("if(Number.isFinite(value.x)&&Number.isFinite(value.y))remoteCursorPoint={x:value.x,y:value.y};if(value.visible===false||",
     "if(value.visible!==false&&Number.isFinite(value.x)&&Number.isFinite(value.y))remoteCursorPoint={x:value.x,y:value.y};if(")
once("if(performance.now()-cursorMovedAt>150)paintCursor(value.cursor);",
     "if(performance.now()-cursorMovedAt>Math.max(180,(pingRtt||0)*1.5))paintCursor(value.cursor);")
once("if(performance.now()-cursorMovedAt>100)paintCursor(value.cursor)",
     "if(performance.now()-cursorMovedAt>Math.max(180,(pingRtt||0)*1.5))paintCursor(value.cursor)")
once("if(!primed){primed=true;nextAutomaticRoute=null;sessionConnectMs=", "if(!primed){primed=true;nextAutomaticRoute=null;paintCursor(remoteCursorPoint);sessionConnectMs=")
once("document.getElementById('right').onclick=()=>{send({type:'move',...lastPoint});send({type:'button',button:2,down:true});",
     "document.getElementById('right').onclick=()=>{if(!requireInput())return;send({type:'button',button:2,down:true,...remoteCursorPoint});")
once('<option value="virtual">虚拟桌面 · 1080P / 120Hz</option><option value="virtual4k">虚拟桌面 · 4K / 120Hz</option>',
     '<option value="virtual">虚拟显示器 · 复制原屏幕</option><option value="adaptive">原桌面 · 跟随方向 · 2K</option><option value="adaptive4k">原桌面 · 跟随方向 · 4K</option><option value="extend2k">独立扩展屏 · 2K</option><option value="extend4k">独立扩展屏 · 4K</option><option value="virtualCustom" hidden disabled>扩展屏 · 自定义尺寸</option>')
once('虚拟桌面是独立屏幕，已有窗口不会自动移入；看不到窗口时点击“原电脑桌面”。',
     '原桌面跟随网页方向适配，画质受原屏限制。独立扩展屏会另开 Windows 桌面，不复制主屏。已开的窗口通常留在原屏，选择「原电脑桌面」即可返回。')
once("value==='virtual4k'?'虚拟桌面 · 4K':'虚拟桌面 · 1080P'","'虚拟显示器 · 镜像'")
once("const actual=value.display.virtual?((value.display.height||value.source?.height||sourceHeight)>=2160?'virtual4k':'virtual'):'original';",
     """const actual=value.display.virtual?'virtual':'original';
 const output=document.getElementById('mirrorInfo');
 if(output)output.textContent=value.display.mirrored?'复制显示器 · 原屏 '+value.display.sourceHz+' Hz · 虚拟屏 '+value.display.mirrorHz+' Hz':'';""")
once('<p id="displayStatus"', '<p id="mirrorInfo" role="status"></p><p id="displayStatus"')
once("Date.now()+86400000", "Date.now()+90000")
once("if(!pair)return;\n const local", "if(!pair){routeDescription='线路测量中';return;}\n const local")
once("if(!local||!remote)return;", """if(!local?.candidateType||!remote?.candidateType){routeDescription='线路测量中';return;}
 const relay=[local,remote].find(c=>c.candidateType==='relay');
 const protocol=(relay?.relayProtocol||local.protocol||remote.protocol||'').toUpperCase();
 routeDescription=(relay?'中继':'直连')+(protocol?' · '+protocol:'');""")
once("sourceFps=Number.isFinite(value.fps)&&value.fps>=0?value.fps:null;",
     "sourceFps=Number.isFinite(value.fps)&&value.fps>=0?value.fps:null;newFrameFps=Number.isFinite(value.newFrameFps)&&value.newFrameFps>=0?value.newFrameFps:null;")
once("pingRtt=null,sourceFps=null,", "pingRtt=null,sourceFps=null,newFrameFps=null,")
once("sourceFps=null;pingRtt=null;", "sourceFps=null;newFrameFps=null;pingRtt=null;")
once("presentedFps:rounded(presentation.fps),", """presentedFps:rounded(presentation.fps),
    frameWidth:presentation.source?(presentedWidth||video.videoWidth||null):null,
    frameHeight:presentation.source?(presentedHeight||video.videoHeight||null):null,
    videoGapP95Ms:presentation.source===1?rounded(videoGapP95Ms(performance.now())):null,""")
once("statsEl.textContent=(video.videoWidth?", """window.diannowRecovery.tuneReceiver(statsPeer,videoTrack,inbound,receiverReport,observedRoute);
   const goal=wantsWindowVideo()?window.diannowWindowTargetFps?.():window.diannowQuiet?.mode?.()==='fake_off'?window.diannowQuietQuality?.targetFps?.():desktopProfile().fps;
   const shown=presentation.source===1&&Number.isFinite(presentation.fps)?presentation.fps.toFixed(1)+' fps':presentation.source===2?'浏览器不支持测量':'—';
   const rateLabel='目标 '+(goal||'—')+' fps · 实显 '+shown;
   if(wantsWindowVideo())window.diannowWindowPresentation?.(rateLabel);
   statsEl.textContent=routeDescription+' · '+(video.videoWidth?""")
once("'解码 '+(frames===null?", "rateLabel+' · 主机新帧 '+(newFrameFps===null?'—':newFrameFps.toFixed(1))+' fps · 解码 '+(frames===null?")
once("' fps · 显示 '+(presentation.fps===null?'—':presentation.fps.toFixed(0))+' fps · 心跳往返 '",
     "' fps · 实显帧间隔 P95（5 秒） '+formatMs(receiverReport.videoGapP95Ms)+' ms · 心跳往返 '")
once("function notice(message)", "window.diannowNotice=notice;\nfunction notice(message)")
once("+' · '+(mbps===null?'—':mbps.toFixed(1))+' Mbps'", "+' · 画面接收 '+(mbps===null?'—':mbps.toFixed(1))+' Mbps'")
once("' ms · 视频往返 '","' ms · 控制 ICE 往返 '+formatMs(controlIceRtt)+' ms · 视频 ICE 往返 '")
once("' ms · 画面缓冲 '","' ms · 本秒丢帧 '+(receiverReport.videoDroppedDelta??'—')+' · 画面缓冲 '")
once("audio:{echoCancellation:true,noiseSuppression:true,autoGainControl:true}", "audio:{channelCount:{ideal:1},sampleRate:{ideal:48000},latency:{ideal:0.01},echoCancellation:true,noiseSuppression:true,autoGainControl:true}")
once('pendingWheel=null;motionQueue?.discardPending();', 'pendingWheel=null;window.diannowDiscardWheelTail?.();motionQueue?.discardPending();')
once('motionQueue.flush();if(pendingMove&&send(pendingMove,true))pendingMove=null;if(pendingWheel&&send(pendingWheel))pendingWheel=null;requestAnimationFrame(moveLoop)', 'if(motionQueue.pendingTouch||motionQueue.pendingRelative||motionQueue.pendingMove||pendingMove||pendingWheel)scheduleMotion();requestAnimationFrame(moveLoop)')
once('const now=performance.now();if(now-lastRelativeCheckpoint>=150)', 'const now=performance.now();if(connected)touchGestures.keepAlive(now);if(now-lastRelativeCheckpoint>=150)')
once("return value==='original'?'原电脑桌面':'虚拟显示器 · 镜像'", "return ({original:'原电脑桌面',virtual:'虚拟显示器 · 镜像',adaptive:'独立扩展屏 · 2K',adaptive4k:'独立扩展屏 · 4K',virtualCustom:'独立扩展屏 · 自定义尺寸'})[value]||value")
once("if(!['original','virtual','virtual4k'].includes(value))return;", "if(!['original','virtual','adaptive','adaptive4k'].includes(value))return;\n if(window.diannowExtendedBusy?.()){notice('正在切换扩展桌面，请稍候');renderDisplay();return;}\n if(window.diannowExtendedActive?.()){notice('请先在“扩展桌面”中返回原桌面，再切换全局显示');renderDisplay();return;}")
once("function requestDisplay(value,started=Date.now()){", """const portraitQuery=matchMedia('(orientation: portrait)');
function adaptiveMode(mode){return mode==='adaptive'||mode==='adaptive4k';}
function fitMode(mode){
 const angle=screen.orientation?.type;
 const portrait=angle?angle.startsWith('portrait'):typeof window.orientation==='number'?Math.abs(window.orientation)%180===0:portraitQuery.matches;
 return 'fit'+(mode==='adaptive4k'?'2160':'1440')+(portrait?'p':'l');
}
let orientationTimer,following=false;
try{following=sessionStorage.getItem('diannow.follow-orientation')==='1'}catch{}
let observedOrientation=fitMode('adaptive'),rotationPending=false;
function discardLocalRotation(){
 clearTimeout(orientationTimer);rotationPending=false;observedOrientation=fitMode('adaptive');
}
function applyLocalRotation(){
 if(!rotationPending||document.hidden||!connected||displayPending||window.diannowExtendedActive?.()||window.diannowExtendedBusy?.())return;
 rotationPending=false;
 if(following&&adaptiveMode(desiredDisplay)&&lastFitMode!==fitMode(desiredDisplay))requestDisplay(desiredDisplay);
}
function rotated(){
 if(document.hidden||!connected||window.diannowExtendedActive?.()||window.diannowExtendedBusy?.()){discardLocalRotation();return;}
 clearTimeout(orientationTimer);orientationTimer=setTimeout(()=>{
  const current=fitMode('adaptive');
  if(current!==observedOrientation){observedOrientation=current;rotationPending=following&&connected&&!document.hidden;}
  if(!connected||document.hidden)rotationPending=false;
  applyLocalRotation();
 },400);
}
screen.orientation?.addEventListener?.('change',rotated);window.addEventListener('orientationchange',rotated);portraitQuery.addEventListener?.('change',rotated);
document.addEventListener('visibilitychange',discardLocalRotation);
let lastFitMode='';
function requestDisplay(value,started=Date.now()){""")
once("resolution:value==='virtual4k'?'2160':'1080'", "resolution:adaptiveMode(value)?fitMode(value):qualitySelect.value==='2160'?'2160':'1440'")
once("function resetDisplayConnection(){displayProtocol=false;", "function resetDisplayConnection(){discardLocalRotation();displayProtocol=false;")
once("clearDisplayRequest();chosenDisplay=true;desiredDisplay=value;", "clearDisplayRequest();observedOrientation=fitMode('adaptive');rotationPending=false;following=adaptiveMode(value);try{sessionStorage.setItem('diannow.follow-orientation',following?'1':'0')}catch{}chosenDisplay=true;desiredDisplay=value;")
once("const actual=value.display.virtual?'virtual':'original';", """window.diannowSyncExtendedPong?.(value);
 if(window.diannowExtendedActive?.()||window.diannowExtendedBusy?.()){
  const output=document.getElementById('mirrorInfo');
  if(output)output.textContent='';
  renderDisplay();
  return;
 }
 const w=value.display.width||value.source?.width||0,h=value.display.height||value.source?.height||0;
 const shortSide=Math.min(w,h),longSide=Math.max(w,h);
 const fit=shortSide===1440&&longSide===2560?'adaptive':shortSide===2160&&longSide===3840?'adaptive4k':'virtualCustom';
 const actual=value.display.virtual?(value.display.adaptive?fit:'virtual'):'original';
 lastFitMode=adaptiveMode(actual)?'fit'+(actual==='adaptive4k'?'2160':'1440')+(h>w?'p':'l'):'';""")
once("value.display.mirrorHz+' Hz':'';", "value.display.mirrorHz+' Hz':value.display.adaptive?'独立虚拟屏 · '+w+' × '+h+' · '+(value.source?.refresh||'—')+' Hz':'';")
once("if(request&&actual===request.value&&(", "if(request&&actual===request.value&&(!adaptiveMode(actual)||request.event.resolution===lastFitMode)&&(")
once("notice('已切换至'+displayName(actual));return", """notice('已切换至'+displayName(actual));if(adaptiveMode(actual))rotated();return""")
once("if(!request&&!chosenDisplay)desiredDisplay=actual;\n if(!request&&actual!==desiredDisplay&&!displayError){requestDisplay(desiredDisplay);return}", """if(!request){desiredDisplay=actual;if(!displayError)applyLocalRotation();}""")
once("if(!request&&actual===desiredDisplay)displayError='';renderDisplay();", "renderDisplay();")
begin=page.index("function recoverVideo(){")
end=page.index("window.diannowSetWindowView=",begin)
page=page[:begin]+"""function desktopFrameAge(now){
 return now-(lastPresentedFrame||videoWatchStarted||now);
}
function beginVideoWatch(){
 resetVideoProgress();previousStats=null;videoWatchStarted=Date.now();
 if(firstFrameMs===null&&frameTimingStart===null)frameTimingStart=performance.now();
 observeVideoFrames();
}
function windowRefreshTarget(){
 const token=window.diannowWindowTypingTarget?.();
 if(!token)return null;
 const picker=document.getElementById('windowPicker');
 const buttons=picker?.querySelectorAll?.('button.window-return')||[];
 for(const btn of buttons){
  if(btn.textContent==='刷新窗口画面')return btn.hidden?null:token;
 }
 return null;
}
function sendWindowRefresh(token,reveal=false){
 const ch=window.diannowAppChannel?.();
 if(!ch||ch.readyState!=='open'||ch.bufferedAmount>=4096||!token)return false;
 const payload={type:'winRefresh',id:'win-stall-'+(++windowRefreshSeq),window:token};
 if(reveal)payload.reveal=true;
 try{ch.send(JSON.stringify(payload));return true;}catch{return false;}
}
for(const type of ['pointerdown','pointerup','wheel','keydown']){
 document.addEventListener(type,e=>{
  if(wantsWindowVideo()&&e.target?.closest?.('#windowSurface'))windowStallGuard.noteInteraction(Date.now());
 },{capture:true,passive:true});
}
function recoverWindowVideo(sample){
 if(!connected||!primed||intentional||!wantsWindowVideo())return 'none';
 const now=Date.now();
 const tracks=video.srcObject?.getVideoTracks?.();
 const token=windowRefreshTarget();
 const decision=windowStallGuard.evaluate({
  now,
  paused:video.paused===true,
  playbackBlocked:videoPlaybackBlocked===true,
  hasTrack:Boolean(tracks?.length),
  canWinRefresh:Boolean(token),
  expectHeartbeat:window.diannowWindowHeartbeat?.()===true,
  relayed:observedRoute===true,
  receivedDelta:sample?.receivedDelta??null,
  decodedDelta:sample?.decodedDelta??null,
  presentedDelta:sample?.presentedDelta??null,
  keyFramesDelta:sample?.keyFramesDelta??null,
  pliDelta:sample?.pliDelta??null,
  freezeDelta:sample?.freezeDelta??null,
  droppedDelta:sample?.droppedDelta??null,
  presentationKnown,
  frameObserverActive,
  inboundMissing:sample?.inboundMissing===true,
 });
 if(decision.action==='none')return decision.action;
 if(decision.action==='play'){
  resumeVideoPlayback();
  window.desktopBoot.stage('window-video-playback-recover');
  return decision.action;
 }
 if(decision.action==='rebind'&&tracks?.length){
  if(lastWindowPresentedFrame)window.diannowRecovery.holdStill?.(video);
  resetFrameObserver();
  remoteStream=new MediaStream(tracks);video.srcObject=remoteStream;
  observeVideoFrames();resumeVideoPlayback();
  window.desktopBoot.stage('window-video-rebind');
  return decision.action;
 }
 if(decision.action==='win-refresh'||decision.action==='win-refresh-reveal'){
  if(!sendWindowRefresh(token,decision.action==='win-refresh-reveal'))send({type:'video-recover'});
  if(video.paused)resumeVideoPlayback();
  window.desktopBoot.stage(decision.action);
  return decision.action;
 }
 if(decision.action==='keyframe'){
  send({type:'video-recover'});
  if(video.paused)resumeVideoPlayback();
  window.desktopBoot.stage('window-video-recover');
  return decision.action;
 }
 return 'none';
}
function recoverVideo(sample){
 if(wantsWindowVideo()){recoverWindowVideo(sample);return;}
 if(!connected||!primed||intentional||!wantsDesktopVideo()||lastVideoStateSent!==true)return;
 const now=Date.now(),age=desktopFrameAge(now);
 if(videoPlaybackBlocked)return;
 const paused=video.paused===true;
 // With evidence of both a stopped decoder and a stopped compositor we
 // can ask for a new picture on the second stats poll. Don't infer this from
 // a quiet desktop's FPS, a hidden tab or an unavailable stats report.
 const stopped=lastPresentedFrame>0&&!document.hidden&&sample?.decodedDelta===0&&
  (sample.presentedDelta===0||sample.presentedDelta==null&&frameObserverActive);
 const stallLimit=stopped?1700:3000;
 const decoderWorking=lastDecodedFrame>0&&now-lastDecodedFrame<stallLimit;
 const startup=!lastPresentedFrame&&!decoderRecoveryAttempts;
 const cooldown=videoRebound||decoderRecoveryAttempts>=3?12000:4500;
 if(!paused&&(age<(startup?1250:stallLimit)||!presentationKnown&&!frameObserverActive&&decoderWorking))return;
 // Retrying play() doesn't ask the sender for a new picture. If decoding
 // stops next, don't spend a keyframe cooldown waiting for that local retry.
 const needFrame=!decoderWorking&&(!paused||age>=stallLimit);
 const canRetryPlayer=!lastPlaybackRetry||now-lastPlaybackRetry>=cooldown;
 if(age>=15000)overlay.textContent='画面仍未更新，可点「重新连接」';
 if(needFrame?(lastVideoRecovery&&now-lastVideoRecovery<cooldown):!canRetryPlayer)return;
 if(canRetryPlayer&&(decoderWorking||paused))lastPlaybackRetry=now;
 let stage='video-playback-recover';
 const tracks=video.srcObject?.getVideoTracks?.();
 // Replacing a live player clears its last decoded picture. A stalled network
 // cannot be fixed by reattaching the same track. Rebind only a stuck renderer.
 if(canRetryPlayer&&age>=7000&&tracks?.length&&(decoderWorking||paused)){
  if(lastPresentedFrame)window.diannowRecovery.holdStill(video);
  resetFrameObserver();
  // Give WebKit and Chromium a new player source while retaining the exact
  // receiver track and the existing WebRTC session for audio and input.
  remoteStream=new MediaStream(tracks);video.srcObject=remoteStream;
  videoRebound=true;observeVideoFrames();
 }
 if(needFrame){
  syncVideoState(true,true);
  if(send({type:'video-recover'})){
   lastVideoRecovery=now;decoderRecoveryAttempts++;
   stage='video-recover';
  }
 }
 resumeVideoPlayback();
 window.desktopBoot.stage(stage);
}
"""+page[end:]
once("let inbound,audioInbound,audioPlayout,pair,pairCount=0;report.forEach(value=>{const kind=value.kind||value.mediaType;if(value.type==='inbound-rtp'&&kind==='video')inbound=value;",
     """const videoTrack=video.srcObject?.getVideoTracks?.()[0];
 const inbound=window.diannowRecovery.desktopInbound(statsPeer,videoTrack,report);
 let audioInbound,audioPlayout,pair,pairCount=0;report.forEach(value=>{const kind=value.kind||value.mediaType;""")
once("if(!inbound){recoverVideo();return}const videoTransport=inbound.transportId?",
     "const videoTransport=inbound?.transportId?")
once("for(const hint of ['jitterBufferTarget','playoutDelayHint'])",
     "if(event.track.kind==='video')for(const hint of ['jitterBufferTarget','playoutDelayHint'])")
once('''<select id="audioMode"><option value="low">''', '''<select id="audioMode"><option value="stable">稳定原声</option><option value="low">''')
once('''let audioContext=null,audioSource=null,audioGain=null,''', '''let audioLimiter=null,audioContext=null,audioSource=null,audioGain=null,''')
once('''for(const node of [audioSource,audioGain])''', '''for(const node of [audioSource,audioGain,audioLimiter])''')
once("audioSource=null;audioGain=null;audioOutputMode='off'", "audioSource=null;audioGain=null;audioLimiter=null;audioOutputMode='off'")
once('''function connectAudioGraph(stream){disconnectAudioGraph();audioSource=audioContext.createMediaStreamSource(stream);audioGain=audioContext.createGain();audioGain.gain.value=0;audioSource.connect(audioGain);audioGain.connect(audioContext.destination);desktopAudio.muted=true;audioGain.gain.value=1;audioOutputMode='webaudio';speakerState('on','声音开启')}
''', '''function connectAudioGraph(stream){
 disconnectAudioGraph();
 audioSource=audioContext.createMediaStreamSource(stream);audioGain=audioContext.createGain();
 audioGain.gain.value=0;audioSource.connect(audioGain);
 const stable=document.getElementById('audioMode').value==='stable'&&!window.diannowCameraActive;
 if(stable&&audioContext.createDynamicsCompressor){
  audioLimiter=audioContext.createDynamicsCompressor();
  audioLimiter.threshold.value=-8;audioLimiter.knee.value=6;audioLimiter.ratio.value=12;
  audioLimiter.attack.value=.002;audioLimiter.release.value=.15;
  audioGain.connect(audioLimiter);audioLimiter.connect(audioContext.destination);
 }else audioGain.connect(audioContext.destination);
 desktopAudio.muted=true;
 const peak=stable ? .94 : 1;
 if(audioGain.gain.linearRampToValueAtTime){
  audioGain.gain.setValueAtTime(0,audioContext.currentTime);
  audioGain.gain.linearRampToValueAtTime(peak,audioContext.currentTime+.025);
 }else audioGain.gain.value=peak;
 audioOutputMode='webaudio';speakerState('on','声音开启');
}
''')
once(''' desktopAudio.muted=true;speakerState('waiting','声音启动中');''', ''' if(current()&&!fromGesture&&audioSource?.mediaStream===stream&&audioContext?.state==='running'&&audioOutputMode==='webaudio')return;
 if(current()&&!fromGesture&&audioOutputMode==='element'&&desktopAudio.srcObject===stream&&!desktopAudio.paused&&!desktopAudio.muted)return;
 desktopAudio.muted=true;speakerState('waiting','声音启动中');''')
once('''new AudioContextClass({latencyHint:'interactive'})''', '''new AudioContextClass({latencyHint:document.getElementById('audioMode').value==='stable'?'playback':'interactive'})''')
once('''try{await desktopAudio.play();if(!current())return;audioFallbackPreferred=true;''', '''try{
    for(let retry=0;;retry++){
     try{await desktopAudio.play();break;}
     catch(error){
      if(!current())return;
      if(error?.name!=='AbortError'||retry>=2)throw error;
      await new Promise(resolve=>setTimeout(resolve,180*(retry+1)));
      if(!current())return;
     }
    }
    if(!current())return;audioFallbackPreferred=true;''')
once('''if(audioEnabled&&audioTracksReady())enableAudio(false)}''', '''if(audioEnabled&&audioTracksReady())enableAudio(false,previousCameraSound===false)}''')
# The ordered cameraState already starts the Windows microphone source.
# A second, independent audioState can arrive ahead of it and open loopback.
once('async function enableAudio(fromGesture){','async function enableAudio(fromGesture,cameraOnly=false){')
once("if(current())send({type:'audioState',enabled:true});",
     "if(current()&&!cameraOnly)send({type:'audioState',enabled:true});")
once("if(audioEnabled)enableAudio(false)}};",
     "if(audioEnabled)enableAudio(false,previousCameraSound===false)}};")
once("  if(previousStats){", """  window.diannowRecovery.tuneAudioReceiver?.(statsPeer,remoteAudioStream?.getAudioTracks?.()[0],audioInbound,window.diannowCameraActive,observedRoute,audioEnabled&&document.getElementById('audioMode').value==='stable',report);
  const presentation=presentationMetrics(playbackQuality);
  if(!inbound&&!window.diannowCameraActive){previousStats=null;recoverVideo({inboundMissing:true});return;}
  let windowStatsSample=null;
  if(previousStats||window.diannowCameraActive){""")
once("const videoReceived=validInterval?delta(inbound,previousStats,'framesReceived'):null,presentation=presentationMetrics(playbackQuality);",
     "const videoReceived=validInterval?delta(inbound,previousStats,'framesReceived'):null;")
once("if(videoReceived>0)lastReceivedFrame=Date.now();if(frames>0){lastFrame=Date.now();decoderRecoveryAttempts=0;if(!presentationKnown||presentation.fps>0)overlay.textContent=''}if(lastFrame&&Date.now()-lastFrame>7000){overlay.textContent='视频暂时中断，正在恢复…'}",
     "if(videoReceived>0)lastReceivedFrame=Date.now();if(decoded>0)lastDecodedFrame=Date.now();")
once("previousStats=null,lastFrame=0,pingRtt=null", "previousStats=null,pingRtt=null")
once("clearTimeout(autoRetry);lastFrame=Date.now();statusEl.textContent=", "clearTimeout(autoRetry);statusEl.textContent=")
once("inputAckMs=Math.max(0,inputAckAt-sentAt);pendingInputTimes.delete(value.id)", "inputAckMs=Math.max(0,inputAckAt-sentAt);lastHostApply=Number.isFinite(value.hostQueueApplyMs)?value.hostQueueApplyMs:null;lastHostDispatch=Number.isFinite(value.hostReplyWaitMs)?value.hostReplyWaitMs:null;pendingInputTimes.delete(value.id)")
once("const pendingInputTimes=new Map();", "let lastHostApply=null,lastHostDispatch=null;const pendingInputTimes=new Map();")
once("+' · 接收完整帧 '+", "+(inputAckAt!==null&&lastHostApply!==null?' · 主机接收到执行 '+formatMs(lastHostApply)+' ms · 执行到发回 '+formatMs(lastHostDispatch)+' ms':'')+' · 接收完整帧 '+")
route_option='<label>网络线路 <select id="routePolicy" disabled><option value="direct">仅直连</option></select></label>'
once('<label>声音播放 ',route_option+'<label>声音播放 ')
once('function primeRecovery(){','function primeRecovery(){if(window.diannowRoute.directOnly||window.diannowRoute.relayOnly||observedRoute!==true||!transportLost())return;')
once("function usedRelayRecently(){","""window.addEventListener('diannow-network-change',event=>{
 if(event.detail?.authenticatedAfterOffline===true){checkNetwork(false);return;}
 fullGatherNext=false;relayNext=false;nextAutomaticRoute=null;observedRoute=null;routeDescription='线路测量中';
 window.diannowRecovery.clearMobileDrops?.();window.diannowRecovery.discard();checkNetwork(true);
});
function usedRelayRecently(){""")
begin=page.index('active=pc;connectionDeadline=setTimeout(')
end=page.index('\n',begin)
page=page[:begin]+'active=pc;'+page[end:]
once("if(usedRelayRecently())fullGatherNext=true;observedRoute=null;", """const accessStart=performance.now();
  if(!pairingKey)pairingKey=await window.diannowAccess.get();
  if(!current())return;
  connectStages={pageReadyMs:Math.max(0,accessStart-frameTimingStart),accessMs:Math.max(0,performance.now()-accessStart)};
  const returningDirect=!attemptedMedia&&!retryDirect&&window.diannowRecovery.hasRecentDirectPath();
  const separateOnRetry=attemptedMedia&&(!retryDirect||window.diannowRoute.directOnly);
  const mobile=window.diannowRoute.mobileLink();
  const budget=mobile?6800:attemptedMedia?7500:9000;attemptedMedia=true;
  let waitingForAnswer=false;
  function armDeadline(ms,resetSignal=false){
   if(!current()||attemptConnected)return;
   clearTimeout(connectionDeadline);
   attemptUntil=Date.now()+ms;
   connectionDeadline=setTimeout(()=>{
      if(!current()||attemptConnected)return;
      // Changing the media route alone does not refresh a silent signal socket.
      if(waitingForAnswer&&++missedAnswers>=2){missedAnswers=0;resetSignal=true;}
      restartPending(resetSignal);
    },ms);
  }
  function startHandshake(answer){
   if(!current()||attemptConnected)return;
   waitingForAnswer=false;missedAnswers=0;
   if(connectStages.offerAtMs!=null&&connectStages.answerMs==null)connectStages.answerMs=Math.max(0,performance.now()-frameTimingStart-connectStages.offerAtMs);
   window.diannowRecovery.watchHandshake(active,answer,fullGather,ms=>armDeadline(ms,false),
     ()=>current()&&!attemptConnected&&connecting,()=>restartPending(false),mobile&&!window.diannowRoute.directOnly);
  }
  const {directOnly,relayOnly}=window.diannowRoute;
  attemptRoute=directOnly?'direct':relayOnly?'tcp':nextAutomaticRoute??
   (fullGatherNext||!retryDirect&&(usedRelayRecently()||window.diannowRoute.mobileLink()&&!window.diannowRecovery.hasRecentDirectPath())?'mixed':'direct');
  routeSelected=true;
  fullGatherNext=attemptRoute!=='direct';
  if(fullGatherNext)statusEl.textContent=attemptRoute==='tcp'?'正在尝试 TCP/TLS 中继…':'正在尝试直连或中继…';
  if(nextAutomaticRoute==='direct')window.diannowRecovery.discard();
  armDeadline(budget+(fullGatherNext&&!window.diannowRoute.directOnly?5000:0),false);
  observedRoute=null;routeDescription='线路测量中';
  if(retryDirect)iceServers=window.diannowRoute.stun;""")
once("const iceReady=window.diannowRecovery.canTake(routeLost)||await loadIce();",
     "const iceReady=retryDirect||(attemptRoute!=='tcp'&&window.diannowRecovery.canTake(routeLost))||await loadIce();")
once("connecting=true;intentional=false;clearTimeout(autoRetry);\n const generation=",
     "const previousPeer=pc;const rotation=pc&&primed&&!intentional&&routeLost&&window.diannowRecovery.afterMobileDrop?.(pc,observedRoute,attemptRoute);if(rotation){nextAutomaticRoute=rotation;fullGatherNext=rotation!=='direct';relayNext=rotation==='tcp';}const retryDirect=!!pc&&!rotation&&observedRoute===false&&!window.diannowRoute.relayOnly&&!fullGatherNext&&(routeLost||window.diannowRecovery.preparedFor?.(pc));connecting=true;intentional=false;clearTimeout(autoRetry);\n const generation=")
once("let active,attemptConnected=false;const current=", "let active,attemptConnected=false,routeSelected=false;const current=")
once("relayNext=relayAvailable&&!tcpFallback;fullGatherNext=true;clearTimeout(autoRetry);autoRetry=setTimeout(connect,1000)",
     """if(attemptConnected){
     window.diannowWifi.warmForReconnect?.(pairingKey);
     fullGatherNext=observedRoute!==false;relayNext=fullGatherNext&&relayAvailable&&!tcpFallback;
    }else advanceConnectionRoute();
    clearTimeout(autoRetry);autoRetry=setTimeout(connect,fullGatherNext?1000:100)""")
once("}catch(error){if(!current())return;window.desktopBoot.stage('connection-error',error.message);",
     """}catch(error){if(!current())return;clearTimeout(connectionDeadline);attemptUntil=0;
  const delay=window.diannowLid?.defer?.(error);
  if(delay){
   connectionGeneration++;connecting=false;clearTimeout(autoRetry);
   statusEl.textContent=error.message;
   overlay.textContent=error.lidError==='host-view-unavailable'?'合盖后会自动重试，开盖时不显示本机主屏。':'';
   closeConnection().catch(()=>{});
   autoRetry=setTimeout(connect,delay);return;
  }
  if(routeSelected)advanceConnectionRoute();window.desktopBoot.stage('connection-error',error.message);""")
once("  const response=await api('/api/offer',{method:'POST',", """  armDeadline(budget);
  let offerDeadline=attemptUntil,offerSent=false;
  function onAnswerPreparing(){
   if(!current()||!connecting||attemptConnected||active.remoteDescription||attemptUntil!==offerDeadline)return;
   waitingForAnswer=false;missedAnswers=0;
   window.desktopBoot.stage('answer-preparing');
   const left=offerDeadline-Date.now();
   // Only a verified progress reply near this offer's deadline earns one grace.
   if(left>0&&left<=2500){armDeadline(left+(fullGather?2500:1500));return true;}
  }
  const offerAbort=typeof AbortController==='function'?new AbortController():null;
  window.diannowMediaOfferAbort=offerAbort;
  connectStages.offerAtMs=Math.max(0,performance.now()-frameTimingStart);
  function onSent(){
   if(offerSent||!current()||!connecting||attemptConnected||active.remoteDescription)return;
   offerSent=true;
   // Broker registration and route discovery can use most of the first
   // deadline. Give the host its answer budget exactly once, at actual send.
   if(offerDeadline-Date.now()<budget-500){
    armDeadline(budget);
    offerDeadline=attemptUntil;
   }
   waitingForAnswer=true;
   window.desktopBoot.stage('offer-sent');
  }
  const response=await api('/api/offer',{method:'POST',signal:offerAbort?.signal,onAnswerPreparing,onSent,""")
once("  window.desktopBoot.stage('offer-sent');\n  if(result.sdp)", "  if(result.sdp)")
once("if(result.sdp){await active.setRemoteDescription(result);", "if(result.sdp){startHandshake(result);await active.setRemoteDescription(result);")
once("if(!current())return;await active.setRemoteDescription(answer);", "if(!current())return;startHandshake(answer);await active.setRemoteDescription(answer);")
once("if(active.connectionState==='connected'){active.onconnectionstatechange();", "if(active.connectionState!=='connected')startHandshake(active.remoteDescription);\n   if(active.connectionState==='connected'){active.onconnectionstatechange();")
begin=page.index('  answerRecoveryTimer=setTimeout(()=>{if(current()&&!attemptConnected)')
end=page.index('\n',begin)
page=page[:begin]+page[end:]
once("attemptConnected=true;relayNext=false;", "attemptConnected=true;attemptUntil=0;delete active.diannowLinkGap;window.diannowRecovery.cancelReconnect?.(active);relayNext=false;")
once("if(connecting)return;if(outageAt===null)", "if(connecting||document.hidden||navigator.onLine===false)return;window.diannowInputHealth?.recovery?.begin(control,!!pc&&primed&&!intentional);if(outageAt===null)")
once("const routeLost=transportLost()", "attemptUntil=0;const routeLost=transportLost()")
once("Number.isInteger(info.build)&&info.build>VIEWER_BUILD", "Number.isSafeInteger(Number(info.build))&&Number(info.build)>VIEWER_BUILD")
once("async function checkForUpdate(){", """function releaseCanReplaceDesktop(){
 return !connected&&(!connecting||attemptedMedia&&outageAt!==null&&performance.now()-outageAt>=18000);
}
async function checkForUpdate(){""")
once("if(updateRequested||connected||connecting||document.hidden", "if(updateRequested||intentional||!releaseCanReplaceDesktop()||document.hidden")
once("resetRecoveryInterval();window.diannowRecovery.discard();connectionGeneration++;clearTimeout(autoRetry);send({type:'disconnect'});await closeConnection();connecting=false;overlay.textContent='连接已断开';statusEl.textContent='已断开 · 重新连接可恢复'", "resetRecoveryInterval();rememberDesktopStop(true);window.diannowRecovery.discard();connectionGeneration++;clearTimeout(autoRetry);await closeConnection();connecting=false;showDesktopStopped()")
once("if(manualCheck||connecting)return;\n if(!connected", "if(manualCheck||connecting)return;\n rememberDesktopStop(false);\n if(!connected")
once("window.desktopBoot.stage('ready');checkForUpdate();connect();setInterval(checkForUpdate,60000);","window.desktopBoot.stage('ready');if(stoppedHistoryReturn()){intentional=true;showDesktopStopped();}else{rememberDesktopStop(false);checkForUpdate();connect();}setInterval(checkForUpdate,60000);")
once("if(!connected&&!connecting&&Number.isSafeInteger(Number(info.build))", "if(!intentional&&!document.hidden&&releaseCanReplaceDesktop()&&Number.isSafeInteger(Number(info.build))")
once("window.addEventListener('pagehide',()=>{intentional=true;connectionGeneration++;clearTimeout(autoRetry);clearTimeout(recoveryTimer);release();writeInput(control,{type:'disconnect'})});\nwindow.addEventListener('pageshow',event=>{if(event.persisted)location.reload()});","")
once('<label>声音播放 <select id="audioMode">','<label>麦克风收音 <select id="micMode"><option value="speech">语音增强</option><option value="original">原声收音</option></select></label><p id="micInfo" role="status" aria-live="polite">麦克风 · 已关闭</p><label>声音播放 <select id="audioMode">')
begin=page.index('function resetMicrophone(){')
end=page.index('\n',begin)
page=page[:begin]+page[end:]
begin=page.index("document.getElementById('microphone').onclick=async()=>{")
end=page.index("document.getElementById('fullscreen').onclick=",begin)
page=page[:begin]+(root/'scripts/paired-wifi/viewer-microphone.js').read_text(encoding='utf8')+'\n'+page[end:]
once("microphoneReady=Boolean(value.microphoneReady);", "microphoneReady=Boolean(value.microphoneReady);micFeedback(value);")
once("'等待 VB-CABLE 安装完成'", "'等待 Windows 音频设备响应'")
once('const pendingInputTimes=new Map();','const pendingInputTimes=new Map();const touchTiming=window.diannowInputHealth.actionTiming();')
once('function send(event,fast=false,legacyState=false){','function send(event,fast=false,legacyState=false){\n touchTiming.start(event);')
once('reliableInputs.push({event:{...event},queuedAt:performance.now()});','reliableInputs.push({event:touchTiming.copy(event),queuedAt:performance.now()});')
once('inputHealth.track(channel,event.id);actionFeedback.sent(channel,event);','touchTiming.sent(event);inputHealth.track(channel,event.id);actionFeedback.sent(channel,event);')
once('actionFeedback.ack(channel,value);const sentAt=', 'touchTiming.ack(value);actionFeedback.ack(channel,value);const sentAt=')
once("try{channel.send(JSON.stringify(event));if(event.id)", "try{if(channel!==motion&&event.motionSample)delete event.motionSample;channel.send(JSON.stringify(event));if(event.id)")
once("else if(value.type==='inputAck'){", """else if(value.type==='inputSuperseded'){
  touchTiming.ack(value);actionFeedback.ack(channel,value);pendingInputTimes.delete(value.id);
 }else if(value.type==='inputAck'){""")
once('pendingInputTimes.clear();inputAckMs=null;', 'pendingInputTimes.clear();touchTiming.reset();inputAckMs=null;')
once('receiverReport={connectMs:sessionConnectMs','receiverReport={...connectStages,...(window.diannowCameraMetrics?.()||{}),...touchTiming.report(),...inputHealth.probeStats(control),controlIceRttMs:rounded(controlIceRtt),videoIceRttMs:rounded(rtt),videoIceResponses:rounded(pair?.responsesReceived),heartbeatSample:Date.now()-lastPong<=5000?lastPong:null,videoAvailableBps:rounded(pair?.availableIncomingBitrate),firstFrameMs,recoveryGapMs:document.hidden?null:inputHealth.recovery.duration,connectMs:sessionConnectMs')
once("document.getElementById('diagnostics').textContent=statsEl.textContent+", "document.getElementById('diagnostics').textContent=statsEl.textContent+(receiverReport.controlProbeSamples>=5?' · 控制探测 P50/P95 '+formatMs(receiverReport.controlProbeP50Ms)+'/'+formatMs(receiverReport.controlProbeP95Ms)+' ms（'+receiverReport.controlProbeSamples+' 次）':'')+(receiverReport.actionPercentileSamples>=5?' · 实际操作 P50/P95 '+formatMs(receiverReport.actionP50Ms)+'/'+formatMs(receiverReport.actionP95Ms)+' ms（'+receiverReport.actionPercentileSamples+' 次）':'')+(Number.isFinite(receiverReport.actionPeakMs)?' · 最近 15 秒操作峰值 '+formatMs(receiverReport.actionPeakMs)+' ms（'+receiverReport.actionSamples+' 次采样），其中本地排队 '+formatMs(receiverReport.actionLocalQueueMs)+' ms、主机执行 '+formatMs(receiverReport.actionHostApplyMs)+' ms':'')+")
once("rememberRoute(pair,report);let playbackQuality=", "rememberRoute(pair,report);const inputAudioRoutes=window.diannowRoute.channelRoutes(statsPeer,report,pair,Boolean(micCapture));const controlIceRtt=window.diannowRoute.controlIceRtt(statsPeer,report,pair);let playbackQuality=")
once("document.getElementById('diagnostics').textContent=statsEl.textContent+", "document.getElementById('diagnostics').textContent=statsEl.textContent+' · '+inputAudioRoutes+")
once("if(request&&actual===request.value&&(!adaptiveMode(actual)||request.event.resolution===lastFitMode)&&(!request.accepted||request.stage==='applied'||request.peer!==pc)){", '''if(request&&adaptiveMode(actual)&&actual===request.value&&request.event.resolution===lastFitMode){
  if(window.diannowWindowActive){window.diannowReturnToDesktop?.();}
  const quality=actual==='adaptive4k'?'2160':'1440';
  if(qualitySelect.value!==quality||!request.profileApplied){request.profileApplied=true;qualitySelect.value=quality;applyQuality();}
  if(lastPresentedFrame<request.started||video.videoWidth!==w||video.videoHeight!==h){renderDisplay();return;}
 }
 if(request&&actual===request.value&&(!adaptiveMode(actual)||request.event.resolution===lastFitMode)&&(!request.accepted||request.stage==='applied'||request.peer!==pc)){''')
once("setInterval(()=>{\n if(!connected||connecting||intentional||document.hidden||navigator.onLine===false)return;\n checkInput();","let silenceProbe=null;\nsetInterval(()=>{\n if(!connected||connecting||intentional||document.hidden||navigator.onLine===false)return;\n checkInput();")
once(" const stale=Date.now()-Math.max(lastPong||0,lastPresentedFrame||0)>5500;\n if(stale&&performance.now()-inputConnectedAt>5500&&!inputHealth.ready(control)\n    &&!window.diannowWindowAlive?.(control,5500))queueReconnect();",''' const ch=control,peer=pc;
 const budget=Math.max(1850,Math.min(4200,(pingRtt||100)*3+1200));
 const silent=()=>!recentInbound(ch,budget);
 if(!primed||silenceProbe===peer||performance.now()-inputConnectedAt<budget||!silent())return;
 silenceProbe=peer;
 window.diannowWifi.warmForReconnect?.(pairingKey);
 const direct=observedRoute===false&&ch?.readyState==='open'&&['connected','completed'].includes(peer.iceConnectionState);
 if(direct)window.diannowRecovery.prepareReconnect?.(peer);
 // A brief Wi-Fi interruption can stop media and input together while ICE is
 // viable. A Windows receipt can end this wait as soon as the path returns.
 const viable=ch?.readyState==='open'&&['connected','completed'].includes(peer.iceConnectionState);
 const wait=viable&&window.diannowRoute?.mobileLink?.()?(direct?4500:4100):direct?3700:viable?3200:Math.min(1300,Math.max(500,(pingRtt||120)*2+260));
 inputHealth.confirm(ch,wait).then(ok=>{
  if(silenceProbe===peer)silenceProbe=null;
  if(pc===peer&&!connecting&&(ok||!silent()))window.diannowRecovery.cancelReconnect?.(peer);
  if(!ok&&pc===peer&&control===ch&&connected&&!connecting&&!document.hidden&&silent()&&!window.diannowSwitchGrace?.(ch))
   queueReconnect(()=>control===ch&&silent()&&!window.diannowSwitchGrace?.(ch));
 });''')
once("}previousStats=inbound;", """windowStatsSample={inboundMissing:false,receivedDelta:videoReceived,decodedDelta:decoded,presentedDelta:presentation.delta,keyFramesDelta:receiverReport.videoKeyFramesDelta,pliDelta:receiverReport.videoPliDelta,freezeDelta:receiverReport.videoFreezeDelta,droppedDelta:receiverReport.videoDroppedDelta};
   if(!document.hidden&&Number.isFinite(firstFrameMs)&&Number.isFinite(sessionConnectMs)){
    const seconds=ms=>(ms/1000).toFixed(2)+' 秒';
    statsEl.textContent+=' · 本次连接：首帧 '+seconds(firstFrameMs)+'，操作就绪 '+seconds(sessionConnectMs);
    const gap=inputHealth.recovery.duration;
    if(Number.isFinite(gap)){
     const span=document.createElement('span');span.id='lastRecoveryInterval';
     span.textContent=' · 上次操作回执至恢复 '+seconds(gap);statsEl.append(span);
    }
   }
  }previousStats=inbound;""")
once("if(document.hidden)statsEl.textContent='后台画面已暂停 · 声音与操作连接保留';recoverVideo();",
     "if(document.hidden)statsEl.textContent='后台画面已暂停 · 声音与操作连接保留';recoverVideo(windowStatsSample);")
if 'chatgpt.site' in page:
    raise ValueError('Legacy signaling origin is present')
pad=(root/'web'/'trackpad.html').read_text(encoding='utf8')
style=re.search(r'<style>(.*?)</style>',pad,re.S).group(1)
body=re.search(r'<body>(.*?)</body>',pad,re.S).group(1).replace('<label>速度 ',route_option+'<label>速度 ')
once('<style>','<style id="desktopStyle">')
original_scripts=list(re.finditer(r'<script>(.*?)</script>',page,re.S))
if len(original_scripts)!=2:raise ValueError('Expected viewer and boot scripts')
for script in reversed(original_scripts):
    replacement='<script>if(!window.diannowMode.isPad&&!window.diannowMode.alias){\n'+script.group(1)+'\n}</script>'
    page=page[:script.start()]+replacement+page[script.end():]
pos=page.index('<script>if(!window.diannowMode')
page=page[:pos]+'<template id="padView"><style>'+style+'</style>'+body+'</template>\n'+"""<script>
if(window.diannowMode.isPad&&!window.diannowMode.alias){
 document.getElementById('desktopStyle').disabled=true;
 const content=document.getElementById('padView').content.cloneNode(true);
 document.body.replaceChildren(content);document.title='Diannow next · 触控板';
}
</script>\n"""+page[pos:]
gestures=(root/'web/gestures.mjs').read_text(encoding='utf8')
begin=page.index('class MotionQueue {')
end=page.index('class SessionStateSync {',begin)
page=page[:begin]+gestures.replace('export class ','class ')+'\n'+page[end:]
session_sync=(root/'web/session-state.mjs').read_text(encoding='utf8')
begin=page.index('class SessionStateSync {')
end=page.index('const VIEWER_BUILD=',begin)
page=page[:begin]+session_sync[session_sync.index('class SessionStateSync {'):].rstrip()+'\n'+page[end:]
once("const channel=fast&&inputHealth.ready(motion)?motion:control;", """const channel=fast&&inputHealth.ready(motion)?motion:control;
 if(fast&&(!channel||channel.readyState!=='open'||channel.bufferedAmount>256))return false;
 const fallbackMotion=fast&&channel===control;
 if(fallbackMotion){if(!gestureReceipts.canSend(channel,'fallbackMotion'))return false;if(!event.id)event.id=++inputId;}
 if((event.type==='wheel'||event.type==='relative'&&event.checkpoint)&&!gestureReceipts.canSend(channel,event.type))return false;""")
once("&&writeInput(channel,event))return accepted();", "&&writeInput(channel,event)){if(fallbackMotion)gestureReceipts.sent(channel,event,'fallbackMotion');return accepted();}")
once("const actionFeedback=inputHealth.actionFeedback", "const gestureReceipts=inputHealth.gestureReceipts();\nconst actionFeedback=inputHealth.actionFeedback")
once("actionFeedback.sent(channel,event);", "gestureReceipts.sent(channel,event);actionFeedback.sent(channel,event);")
page=page.replace('touchTiming.ack(value);actionFeedback.ack(channel,value);','touchTiming.ack(value);gestureReceipts.ack(channel,value);actionFeedback.ack(channel,value);')
once("if(!event.id&&['move','relative','touch']", "if(!event.id&&event.type==='relative'&&event.checkpoint)event.id=++inputId;\n if(!event.id&&['move','relative','touch']")
once("if(critical&&control?.readyState==='open'){", "if(event.type==='relative'&&event.checkpoint)return false;\n if(critical&&control?.readyState==='open'){")
once("channel?.bufferedAmount<(fast?(channel===motion?1536:512):critical?8192:65536)", "channel?.bufferedAmount<(fast?384:event.type==='wheel'||event.checkpoint?512:critical?8192:65536)")
for name in ('event','e'):
    once(f"pendingWheel={{...{name},delta:Math.max(-1200,Math.min(1200,(pendingWheel?.delta||0)+{name}.delta))}}",f"queueWheel({name})")
once("padGestures=new TrackpadGestures({emit:e=>{if(e.type==='wheel')queueWheel(e);else motionQueue.emit(e)}",
     """padGestures=new TrackpadGestures({emit:e=>{
 if(window.diannowWindowActive&&window.diannowWindowInput?.(e))return;
 if(e.type==='wheel')queueWheel(e);else motionQueue.emit(e);
}""")
gesture_source=gestures[gestures.index('export class TrackpadGestures '):].replace('export class TrackpadGestures','window.DiannowPadGestures=class TrackpadGestures',1)
(root/'wifi'/'pad-gestures.js').write_text(gesture_source,encoding='utf8',newline='\n')
once("function renderDisplay(){const select=document.getElementById('displayMode');select.value=displayPending?.value||desiredDisplay;",
     """let mirrorFitChoice='',mirrorFitApplied='';
try{
 const mode=sessionStorage.getItem('diannow.mirror-fit');
 if(mode==='adaptive'||mode==='adaptive4k')mirrorFitChoice=mode;
}catch{}
function updateMirrorFit(){
 if(!mirrorFitChoice||!sourceWidth||!sourceHeight||window.diannowExtendedActive?.()||window.diannowExtendedBusy?.())return;
 const tag=mirrorFitChoice+':'+sourceWidth+'x'+sourceHeight;
 if(tag===mirrorFitApplied)return;
 mirrorFitApplied=tag;
 const quality=mirrorFitChoice==='adaptive4k'?'2160':'1440';
 if(qualitySelect.value!==quality){qualitySelect.value=quality;applyQuality();}
}
function chooseDisplayMode(){
 const choice=document.getElementById('displayMode').value;
 if(!connected){notice('请等待电脑连接后切换屏幕');renderDisplay();return;}
 if(window.diannowExtendedBusy?.()){notice('正在切换扩展桌面，请稍候');renderDisplay();return;}
 if(choice==='extend2k'||choice==='extend4k'){
  const quality=choice==='extend4k'?'4k':'2k';
  if(typeof window.diannowStartExtendedDesktop!=='function'){
   notice('扩展桌面模块未就绪，请刷新页面后重试');renderDisplay();return;
  }
  void window.diannowStartExtendedDesktop(quality);
  return;
 }
 if(window.diannowExtendedActive?.()){
  if(choice==='original'){
   if(typeof window.diannowEndExtendedDesktop==='function')void window.diannowEndExtendedDesktop();
   else{notice('扩展桌面模块未就绪，请刷新页面后重试');renderDisplay();}
   return;
  }
  notice('请先返回原桌面，再切换全局显示');renderDisplay();return;
 }
 const leavingApp=!!(window.diannowWindowActive||window.diannowWindowSelecting?.());
 if(leavingApp)window.diannowReturnToDesktop?.();
 else window.diannowStopHostCamera?.();
 mirrorFitChoice=adaptiveMode(choice)?choice:'';mirrorFitApplied='';
 try{sessionStorage.setItem('diannow.mirror-fit',mirrorFitChoice);}catch{}
 if(choice==='original'){
  // winEnd resumes video on the existing peer. A second display change can
  // tear down that capture while the first desktop frame is still on its way.
  if(displayPending?.value==='original'){renderDisplay();return;}
  if(!displayPending&&(!actualDisplay||actualDisplay==='original'||leavingApp||window.diannowViewChanging?.())){
   following=false;discardLocalRotation();
   try{sessionStorage.setItem('diannow.follow-orientation','0');}catch{}
   desiredDisplay=actualDisplay||'original';displayError='';renderDisplay();
   if(!leavingApp&&!window.diannowViewChanging?.())window.diannowRetryDesktopFrame?.();
   return;
  }
 }
 if(!mirrorFitChoice){requestDisplay(choice);return;}
 following=false;discardLocalRotation();
 if(adaptiveMode(actualDisplay)||actualDisplay==='virtualCustom')requestDisplay('original');
 else{displayError='';renderDisplay();updateMirrorFit();}
}
window.diannowDisplayBusy=()=>Boolean(displayPending);
window.diannowBeforeExtendedSwitch=()=>{clearDisplayRequest();following=false;discardLocalRotation();displayError='';renderDisplay();};
window.diannowRenderDisplay=()=>renderDisplay();
window.diannowReleaseInput=()=>{interruptTyping();composing=false;hardwareComposing=false;liveComposingText='';clearModifiers();clearTimeout(motionTimer);motionTimer=0;pendingMove=null;pendingWheel=null;window.diannowDiscardWheelTail?.();motionQueue?.discardPending();resetInputQueue();release();};
window.diannowResumeDesktopAfterExtended=()=>{if(window.diannowExtendedActive?.()){mirrorFitChoice='';mirrorFitApplied='';try{sessionStorage.setItem('diannow.mirror-fit','');}catch{}}if(connected&&wantsDesktopVideo()){send({type:'settings',...desktopProfile()});updateQualityLabels();resumeDesktopView();}else updateQualityLabels();renderDisplay();};
function renderDisplay(){
 const select=document.getElementById('displayMode'),mode=displayPending?.value||desiredDisplay;
 const extScreen=window.diannowExtendedScreen?.(),extBusy=Boolean(window.diannowExtendedBusy?.());
 const extQuality=window.diannowExtendedQuality?.(),extPending=window.diannowExtendedPendingQuality?.();
 select.disabled=extBusy;
 qualitySelect.disabled=Boolean(extScreen||extBusy);
 select.value=extBusy&&extPending?(extPending==='original'?'original':extPending==='2160'?'extend4k':'extend2k'):extScreen?(extQuality==='2160'?'extend4k':'extend2k'):mirrorFitChoice||(mode==='adaptive4k'?'extend4k':mode==='adaptive'?'extend2k':mode);""")
once("const current=actualDisplay?'当前画面：'+displayName(actualDisplay):'正在确认实际画面';",
     """const current=extBusy?(extPending==='original'?'正在返回原电脑桌面…':'正在切换扩展桌面…')
 :extScreen?'当前画面：扩展桌面 · '+(extScreen.label||extScreen.name)+(extScreen.width&&extScreen.height?' · '+extScreen.width+' × '+extScreen.height:'')+(extScreen.refresh?' / '+extScreen.refresh+' Hz':'')
 :mirrorFitChoice&&sourceWidth&&sourceHeight
 ?'原桌面 · '+sourceWidth+' × '+sourceHeight+' / '+(sourceRefresh||'—')+' Hz · 随网页方向适配'
 :actualDisplay?'当前画面：'+displayName(actualDisplay):'正在确认实际画面';""")
once("document.getElementById('displayMode').onchange=()=>requestDisplay(document.getElementById('displayMode').value);",
     "document.getElementById('displayMode').onchange=chooseDisplayMode;")
once("document.getElementById('originalDesktop').onclick=()=>requestDisplay('original');",
     "document.getElementById('originalDesktop').onclick=()=>{if(window.diannowExtendedActive?.()||window.diannowExtendedBusy?.()){window.diannowEndExtendedDesktop?.();return;}document.getElementById('displayMode').value='original';chooseDisplayMode();};")
once("if(!connected||e.isComposing||hardwareComposing||e.key==='Process'||e.key==='Unidentified')return;",
     "if(!connected||window.diannowExtendedBusy?.()||e.isComposing||hardwareComposing||e.key==='Process'||e.key==='Unidentified')return;")
once("if(!wheelTail||!connected||window.diannowWindowActive||performance.now()-wheelTail.at>250){discardWheelTail();return;}",
     "if(!wheelTail||!connected||window.diannowWindowActive||window.diannowExtendedBusy?.()||performance.now()-wheelTail.at>250){discardWheelTail();return;}")
once("function flushMotion(){\n motionTimer=0;lastMotionFlush=performance.now();",
     "function flushMotion(){\n motionTimer=0;lastMotionFlush=performance.now();\n if(window.diannowExtendedBusy?.()){pendingMove=null;pendingWheel=null;return;}")
once("inputSurface.onpointerdown=e=>{\n if(!requireInput())return;",
     "inputSurface.onpointerdown=e=>{\n if(window.diannowExtendedBusy?.()||!requireInput())return;")
once("if(!connected||!inputHealth.ready(control)||target===undefined){",
     "if(window.diannowExtendedBusy?.()){notice('正在切换扩展桌面，请稍后再发送');return;}\n if(!connected||!inputHealth.ready(control)||target===undefined){")
once("displayPong(value);if(value.inputError)", "displayPong(value);updateMirrorFit();if(value.inputError)")
once("function fitViewport(){if(window.visualViewport&&document.documentElement?.style)document.documentElement.style.setProperty('--app-height',window.visualViewport.height+'px')}",
     """function fitViewport(){
 const el=document.documentElement;if(!el?.style)return;
 const vv=window.visualViewport;
 if(vv?.height>0){
  el.style.setProperty('--app-height',Math.floor(vv.height)+'px');
 }else el.style.removeProperty('--app-height');
}""")
once("typing.addEventListener('compositionstart',()=>composing=true);typing.addEventListener('compositionend',event=>{composing=false;if(typingMode.value==='draft'){manualDraft=typing.value;return}sendLiveTyping(typing.value||event.data)});\ntyping.addEventListener('input',event=>{if(typingMode.value==='draft'){manualDraft=typing.value;return}if(composing||event.isComposing)return;sendLiveTyping(typing.value)});",
     """let liveComposingText='';
typing.addEventListener('compositionstart',()=>{composing=true;liveComposingText='';});
typing.addEventListener('compositionend',event=>{
 composing=false;
 if(typingMode.value==='draft'){manualDraft=typing.value;return;}
 const value=typing.value||(liveComposingText?'' : event.data||'');
 liveComposingText='';
 if(value)sendLiveTyping(value);
});
typing.addEventListener('input',event=>{
 if(typingMode.value==='draft'){manualDraft=typing.value;return;}
 if(composing||event.isComposing)return;
 if(typing.value){liveComposingText=typing.value;sendLiveTyping(typing.value);}
});""")
# Keep the initial desktop boot asleep even before deferred scripts run.
once("function requireInput(){", """function requireInput(){
 if(window.diannowLid?.restricted?.()){notice(window.diannowLid.message());return false;}""")
once("async function closeConnection(){","async function closeConnection(){quietQuality.reset();")
once('async function connect(){', """let quietHadDesktop=false;
function quietPaused(){
 return window.diannowQuiet?.standby?.()===true;
}
window.addEventListener('diannow-lid-change',()=>{
 if(window.diannowLid?.restricted?.())window.diannowReleaseInput?.();
});
window.addEventListener('diannow-quiet-sleep',()=>{
 intentional=true;connecting=false;connectionGeneration++;
 clearTimeout(autoRetry);clearTimeout(recoveryTimer);clearTimeout(connectionDeadline);
 resumeDesktopOnShow=false;resetRecoveryInterval();window.diannowRecovery.discard();
 closeConnection().catch(()=>{});
});
async function connect(){
 if(quietPaused())return;
 const lidDelay=window.diannowLid?.retryIn?.();
 if(lidDelay){clearTimeout(autoRetry);autoRetry=setTimeout(connect,lidDelay);return;}""")
once("const value=JSON.parse(event.data);if(value.type==='displayAck')", """const value=JSON.parse(event.data);
 if(value.type==='quietQualityAck'){quietQuality.acknowledge(peer,channel,value);return;}
 if(value.type==='powerState'){
   if(channel===control)window.diannowLid?.observe?.(value.state?.lidAccess);
   if(window.diannowQuiet?.receive?.(value.state))quietQuality.observe(peer,channel,value.state);
   return;
 }
 if(value.type==='pong'&&(channel===control||channel===stateChannel)&&typeof value.lidViewOnly==='boolean'){
   window.diannowLid?.observe?.(value.lidViewOnly?'readonly':'control');
 }
 if(value.type==='pong'&&channel===control){
   quietHadDesktop=true;
   window.diannowQuiet?.connected?.();
   if(value.power&&window.diannowQuiet?.receive?.(value.power))quietQuality.observe(peer,channel,value.power,value.source);
 }
 if(value.type==='displayAck')""")
once("viewerId,viewerVersion:'12.02.'+VIEWER_BUILD,", "viewerId,autoReconnect:quietHadDesktop,pageId:window.diannowQuiet?.pageId,viewerVersion:'12.02.'+VIEWER_BUILD,")
once("viewerId:id,viewerVersion:'wifi-'+VIEWER_BUILD,", "viewerId:id,autoReconnect:true,viewerVersion:'wifi-'+VIEWER_BUILD,")
once("window.desktopBoot.stage('ready');if(stoppedHistoryReturn())", "window.desktopBoot.stage('ready');if(quietPaused()){intentional=true;}else if(stoppedHistoryReturn())")
once("let observedRoute=null,routeDescription='线路测量中';", "let observedRoute=null,routeDescription='线路测量中';\n// Video Channels is opt-in for this viewer only. No resolution, input,\n// microphone, camera, Windows endpoint or connection settings change.\nwindow.diannowMovieMode=(()=>{\n const sync=window.diannowRecovery.createMovieSync?.();\n const picture=window.diannowRecovery.createMoviePicture?.(video);\n const button=()=>document.getElementById('channelsMode');\n let active=false,openedSound=false,delay=null,output=null;\n function indicate(on){\n  const el=button();if(!el)return;\n  el.setAttribute('aria-pressed',String(on));\n  el.title=on?'退出视频号模式，恢复原设置':'视频号模式 · 同时缓冲画面和声音';\n }\n function soundDelay(ms){\n  const node=audioLimiter||audioGain;\n  if(delay&&(!ms||node!==output)){\n   try{output.disconnect(delay);delay.disconnect();if(output===node)node.connect(audioContext.destination);}catch{}\n   delay=output=null;\n  }\n  if(!ms||!node||!audioContext?.createDelay||audioOutputMode!=='webaudio')return;\n  if(!delay){\n   const next=audioContext.createDelay(.8);\n   next.delayTime.value=ms/1000;\n   next.connect(audioContext.destination);\n   node.connect(next);\n   try{node.disconnect(audioContext.destination);}\n   catch{node.disconnect();node.connect(next);}\n   output=node;delay=next;\n  }\n }\n function pause(){\n  sync?.reset();picture?.stop();soundDelay(0);\n }\n function leave(restore=true){\n  if(!active)return;\n  active=false;indicate(false);pause();\n  if(restore&&openedSound&&audioEnabled){\n   audioEnabled=false;\n   if(connected)send({type:'audioState',enabled:false});\n   resetAudioOutput();\n  }\n  openedSound=false;\n }\n function update(stats,v,a){\n  if(!active)return;\n  if(!audioEnabled||window.diannowCameraActive){leave(false);return;}\n  if(!connected||document.hidden||window.diannowWindowActive&&!window.diannowWindowVideoActive){\n   pause();return;\n  }\n  const pair=sync?.apply(pc,video.srcObject?.getVideoTracks?.()[0],remoteAudioStream?.getAudioTracks?.()[0],observedRoute,stats,v,a);\n  if(!pair){pause();return;}\n  soundDelay(pair.audioNative?0:pair.audioMs);\n  if(pair.videoNative)picture?.stop();\n  else picture?.start(pair.videoMs);\n }\n async function toggle(){\n  if(active){leave();notice('已退出视频号模式，恢复原设置');return;}\n  if(!connected||!pc||!desktopAudioAvailable||!audioTracksReady()||!video.srcObject?.getVideoTracks?.().length){\n   notice('请等待电脑画面和声音通道就绪');return;\n  }\n  if(window.diannowCameraActive||window.diannowWindowActive&&!window.diannowWindowVideoActive){\n   notice('请在远程桌面或视频窗口使用视频号模式');return;\n  }\n  active=true;openedSound=!audioEnabled;indicate(true);\n  if(openedSound||audioOutputMode==='webaudio-suspended'){\n   audioEnabled=true;\n   const starting=enableAudio(true);\n   update();await starting;\n  }\n  if(!active)return;\n  if(!audioEnabled){leave(false);return;}\n  update();notice('视频号模式已开启 · 画面和声音同步缓冲');\n }\n document.addEventListener('visibilitychange',()=>{if(active)document.hidden?pause():update();});\n window.addEventListener('pagehide',()=>leave(),{capture:true});\n return {toggle,leave,pause,update,active:()=>active,viewChanged(){picture?.stop();update();}};\n})();\n")
once("document.getElementById('audio').onclick=async()=>{if(audioEnabled)", "document.getElementById('audio').onclick=async()=>{window.diannowMovieMode?.leave(false);if(audioEnabled)")
once("document.getElementById('audioMode').onchange=async()=>{audioFallbackPreferred=", "document.getElementById('audioMode').onchange=async()=>{window.diannowMovieMode?.leave(false);audioFallbackPreferred=")
# Only an authenticated paired control connection may start remote playback.
# A rejection waits for an explicit gesture instead of retrying on each pong.
once('function speakerState(state,label){', """let firstSoundPending=true;
function startViewerSound(){
 if(!firstSoundPending||!connected||intentional||!pairingKey||document.hidden||window.top!==window.self||
    pc?.connectionState!=='connected'||control?.readyState!=='open'||!inputHealth.ready(control)||
    window.diannowLid?.restricted?.()!==false||!desktopAudioAvailable||!audioTracksReady()||
    window.diannowCameraActive||window.diannowMovieMode?.active?.())return;
 firstSoundPending=false;
 if(!audioEnabled){audioEnabled=true;void enableAudio(false);}
}
function speakerState(state,label){""")
once("desktopAudioAvailable=Boolean(value.audio);displayPong(value);", """desktopAudioAvailable=Boolean(value.audio);
 if(channel===control&&value.lidViewOnly===false){
   startViewerSound();
   window.diannowAutoMicrophone?.(value);
 }
 displayPong(value);""")
once("speakerState('off','声音关闭');notice('请再次点击开启声音，允许浏览器播放')", """speakerState('waiting','点按开声');notice('浏览器暂停了播放，点一下「点按开声」即可听到电脑声音')""")
once("window.diannowMovieMode?.leave(false);if(audioEnabled)", "window.diannowMovieMode?.leave(false);if(audioEnabled||connected&&desktopAudioAvailable&&audioTracksReady())firstSoundPending=false;if(audioEnabled)")
once("window.diannowMovieMode?.leave(false);audioFallbackPreferred=", "window.diannowMovieMode?.leave(false);if(connected&&desktopAudioAvailable&&audioTracksReady())firstSoundPending=false;audioFallbackPreferred=")
once("window.diannowSetCameraView=active=>{", "window.diannowSetCameraView=active=>{\n if(active)window.diannowMovieMode?.leave();")
once("  window.diannowRecovery.resetReceiverDelay?.(pc,video.srcObject?.getVideoTracks?.()[0]);", "  window.diannowRecovery.resetReceiverDelay?.(pc,video.srcObject?.getVideoTracks?.()[0]);\n  window.diannowMovieMode?.viewChanged();")
once("async function closeConnection(){quietQuality.reset();", "async function closeConnection(){if(intentional)window.diannowMovieMode?.leave();else window.diannowMovieMode?.pause();quietQuality.reset();")
once("window.diannowRecovery.tuneReceiver(statsPeer,videoTrack,inbound,receiverReport,observedRoute);", "window.diannowMovieMode?.update(receiverReport,inbound,audioInbound);\n   window.diannowRecovery.tuneReceiver(statsPeer,videoTrack,inbound,receiverReport,observedRoute);")
# Preserve the canonical page URL, including when an old cached page starts.
update_start=page.index('let updateRequested=false;')
update_end=page.index('setInterval(checkForUpdate,60000);',update_start)+len('setInterval(checkForUpdate,60000);')
page=page[:update_start]+r'''
let updateRequested=false;
function releaseCanReplaceDesktop(){
 return !connected&&(!connecting||attemptedMedia&&outageAt!==null&&performance.now()-outageAt>=18000);
}
function safeToReload(){
 return !intentional&&!document.hidden&&releaseCanReplaceDesktop()&&!typing.value&&!oskHeld.size&&!touchGestures?.pointers.size&&!padGestures?.pointers.size;
}
async function checkForUpdate(){
 if(updateRequested||intentional||document.hidden)return;
 if(window.diannowRelease){
  updateRequested=await window.diannowRelease.check(safeToReload,build=>{
   if(connected&&!intentional)notice('Diannow next 已更新，刷新本页即可使用');
  });
  return;
 }
 if(!safeToReload())return;
 try{
  const reply=location.hostname.endsWith('.github.io')?await fetch(new URL('version.json',location.href).href,{cache:'no-store'}):await api('/api/version',{cache:'no-store'});
  if(!reply.ok)return;
  const info=await reply.json();
  if(safeToReload()&&Number.isSafeInteger(Number(info.build))&&Number(info.build)>VIEWER_BUILD){
   updateRequested=true;release();location.reload();
  }
 }catch{}
}
function connectCurrentViewer(){
 if(window.diannowRelease){
  window.diannowRelease.beforeConnect(connect,()=>!intentional&&!connecting&&!connected);
 }else{checkForUpdate();connect();}
}
window.desktopBoot.stage('ready');if(quietPaused()){intentional=true;}else if(stoppedHistoryReturn()){intentional=true;showDesktopStopped();}else{rememberDesktopStop(false);connectCurrentViewer();}setInterval(checkForUpdate,60000);'''+page[update_end:]
# Current desktop and app action samples share one ordered, expiring history.
once(",inputAckMs=null,inputAckAt=null;let lastHostApply=null,lastHostDispatch=null;const pendingInputTimes=new Map();const touchTiming=window.diannowInputHealth.actionTiming();", ";const touchTiming=window.diannowInputHealth.actionTiming();\nwindow.diannowWindowActionTiming=()=>touchTiming.windowAction();")
once("pendingInputTimes.set(event.id,performance.now());if(pendingInputTimes.size>512)pendingInputTimes.delete(pendingInputTimes.keys().next().value)", "")
once("touchTiming.sent(event);", "touchTiming.sent(event,channel);")
once("pendingInputTimes.clear();touchTiming.reset();inputAckMs=null;inputAckAt=null;", "touchTiming.reset();")
once("touchTiming.ack(value);gestureReceipts.ack(channel,value);actionFeedback.ack(channel,value);pendingInputTimes.delete(value.id);", "touchTiming.ack(value,channel);gestureReceipts.ack(channel,value);actionFeedback.ack(channel,value);")
once("touchTiming.ack(value);gestureReceipts.ack(channel,value);actionFeedback.ack(channel,value);const sentAt=pendingInputTimes.get(value.id);if(sentAt!==undefined){inputAckAt=performance.now();inputAckMs=Math.max(0,inputAckAt-sentAt);lastHostApply=Number.isFinite(value.hostQueueApplyMs)?value.hostQueueApplyMs:null;lastHostDispatch=Number.isFinite(value.hostReplyWaitMs)?value.hostReplyWaitMs:null;pendingInputTimes.delete(value.id)}", "touchTiming.ack(value,channel);gestureReceipts.ack(channel,value);actionFeedback.ack(channel,value);")
once(" if(changed||switchedVideo)window.diannowQuietQuality?.clearFrame?.();", " if(changed||switchedVideo){touchTiming.reset();actionFeedback.reset();window.diannowQuietQuality?.clearFrame?.();}")
once("   receiverReport={...connectStages", "   const action=touchTiming.recent(),inputAckAt=action?.at??null,inputAckMs=action?.elapsed??null,lastHostApply=action?.apply??null,lastHostDispatch=action?.dispatch??null;\n   receiverReport={...connectStages")
once("+' fps · 实显帧间隔 P95（5 秒） '+formatMs(receiverReport.videoGapP95Ms)+' ms · 心跳往返 '+formatMs(Date.now()-lastPong<=5000?pingRtt:null)+' ms · 操作通道往返 '+formatMs(inputHealth.rtt(control))+' ms · 最近操作确认 '+formatMs(inputAckMs)+' ms · 控制 ICE 往返 '", "+' fps · 最近操作确认 '+(inputAckMs===null?'暂无':formatMs(inputAckMs)+' ms')+' · 操作通道往返 '+formatMs(inputHealth.rtt(control))+' ms · 心跳往返 '+formatMs(Date.now()-lastPong<=5000?pingRtt:null)+' ms · 画面帧间隔 P95（5 秒，含保活） '+formatMs(receiverReport.videoGapP95Ms)+' ms'+(wantsWindowVideo()&&newFrameFps===0&&presentation.fps>0&&presentation.fps<=1.5?'（窗口暂无新帧）':'')+' · 控制 ICE 往返 '")
once("const ping={type:'ping',time:performance.now()},reportTime=Date.now();",
     "const ping={type:'ping',time:performance.now(),viewerVideo:wantsDesktopVideo()||wantsWindowVideo()},reportTime=Date.now();")
# Preserve the connection code and telemetry. The deferred header may load
# after early negotiation stages; buffer only bounded, non-sensitive stage names.
once('function report(next){stage=next;}', """function report(next){
    stage=next;
    const boot=window.desktopBoot;
    if(boot.progress)boot.progress(next);
    else if((boot.pendingSteps??=[]).length<32)boot.pendingSteps.push(next);
  }""")
once("  if(fullGatherNext)statusEl.textContent=attemptRoute==='tcp'?'正在尝试 TCP/TLS 中继…':'正在尝试直连或中继…';",
     "  statusEl.textContent='正在连接';overlay.textContent='';window.desktopBoot.stage('access-ready');")
once(" if(manualCheck||connecting)return;\n rememberDesktopStop(false);", """ if(manualCheck)return;
 if(connecting){
   if(!intentional&&!connected&&pairingKey&&attemptUntil&&performance.now()-lastManualRetry>=1200){
     lastManualRetry=performance.now();missedAnswers=0;
     restartPending(true);
   }
   return;
 }
 rememberDesktopStop(false);""")
once("  pc=slot.peer;active=pc;", "  pc=slot.peer;active=pc;window.desktopBoot.stage('route-ready');")
once("   if(connectStages.offerAtMs!=null&&connectStages.answerMs==null)",
     "   window.desktopBoot.stage('answer-received');\n   if(connectStages.offerAtMs!=null&&connectStages.answerMs==null)")
once(" window.diannowQuietQuality?.videoFrame?.(width,height);",
     """ if(window.desktopBoot?.awaitingFrame||!(wantsWindowVideo()?lastWindowPresentedFrame:lastPresentedFrame))window.desktopBoot?.stage?.('visible-frame');
 window.diannowQuietQuality?.videoFrame?.(width,height);""")
# Keep the user-facing release name independent of cache generations.
once('<title>远程电脑</title>', '<title>Diannow next</title><meta name="theme-color" content="#17181a">')
page = re.sub(r'<h1>远程电脑 <small[^>]*>Diannow next</small></h1>', '<h1>Diannow next</h1>', page)
begin=page.index('const oskPanel=')
end=page.index("document.getElementById('keyboard').onclick=",begin)
page=page[:begin]+(root/'scripts/paired-wifi/viewer-keyboard.js').read_text(encoding='utf8')+'\n'+page[end:]
once("inputDrainTimer=null;flushInputQueue()},25)", "inputDrainTimer=null;flushInputQueue()},12)")
once('</head>','<meta name="apple-mobile-web-app-capable" content="yes"><meta name="mobile-web-app-capable" content="yes"><link rel="stylesheet" href="./glass.css?v=120"><script defer src="./glass.js?v=120"></script><script defer src="./window-scene.js?v=120"></script><script src="./accessory-lock.js" defer></script><script src="./files.js" defer></script><script src="./camera.js" defer></script><script src="./speaker.js" defer></script></head>')
page=re.sub(r'(<script src="\./[a-z-]+\.js)"',r'\1?v=120"',page)
for folder in (root/'wifi',root/'docs'/'wifi'):
    folder.mkdir(parents=True,exist_ok=True)
    (folder/'index.html').write_text(page,encoding='utf8',newline='\n')
    (folder/'version.json').write_text('{"build":120}\n',encoding='utf8',newline='\n')
    if folder != root/'wifi':
        for asset in ('signal.js','access.js','input-health.js','recovery.js','mode.js','quiet-power.js','pad.js','pad-gestures.js','host-directory.json','glass.js','glass.css','window-scene.js'):
            (folder/asset).write_bytes((root/'wifi'/asset).read_bytes())
subprocess.run(['node','scripts/publish-viewer.mjs'],cwd=root,check=True)
