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
once('<head>', '<head><meta name="referrer" content="no-referrer"><script src="./mode.js"></script><script src="./signal.js"></script><script src="./access.js"></script><script src="./recovery.js"></script><script src="./pad-gestures.js" defer></script><script src="./pad.js" defer></script>')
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
 return window.diannowWifi.api(path,{...options,relayAttempt:fullGatherNext},pairingKey);
}
"""+page[end:]
begin = page.index('  const attemptServers=tcpFallback?')
end = page.index('pc=new RTCPeerConnection', begin)
page = page[:begin] + '  const attemptServers=iceServers;' + page[end:]
once('await gatherForOffer(active,relayAvailable,!fullGather);','await gatherForOffer(active,relayAvailable&&fullGather,true);')
once('  const offer=active.localDescription;', '''  const offer=active.localDescription;
  if(!fullGather&&!/^a=candidate:/m.test(offer.sdp)){
   const relay=await window.diannowWifi.waitForRelay(pairingKey);if(!current())return;
   if(relay){fullGatherNext=true;relayNext=true;connecting=false;return connect();}
  }''')
once("let reply;\n try{reply=await api('/api/ice',{cache:'no-store'})}catch{return}","const reply=await api('/api/ice',{cache:'no-store'});")
once("viewerRelayTransport:tcpFallback?'tcp':undefined", 'wifiRelay:fullGather')
once('12.02 · 23</small>','v26 · 跨 Wi-Fi</small>')
once('const VIEWER_BUILD=24;','const VIEWER_BUILD=26;')
once("const mode=document.getElementById('deviceMode').value;pad.hidden=mode!=='trackpad';",
     """const mode=document.getElementById('deviceMode').value;
 if(mode==='trackpad'){window.diannowRecovery.discard();window.diannowMode.select('pad');return;}
 pad.hidden=true;""")
once('<option value="auto">自动 · 优先低延迟','<option value="auto" selected>自动 · 优先低延迟')
once('<option value="480" selected>流畅480P','<option value="480">流畅480P')
once('固定目标 480P / 60fps</span>','从 480P 起步，按网络调整帧率</span>')
once('function updateQualityLabels(){', '''let pickedFps=false,observedRoute=null;
try{
 const choice=sessionStorage.getItem('diannow.wifi.fps');
 if(['30','60','120'].includes(choice)){fpsSelect.value=choice;pickedFps=true;}
}catch{}
fpsSelect.addEventListener('change',()=>{
 pickedFps=true;try{sessionStorage.setItem('diannow.wifi.fps',fpsSelect.value)}catch{}
});
function usedRelayRecently(){
 try{return Number(sessionStorage.getItem('diannow.wifi.relayUntil'))>Date.now();}catch{return false;}
}
function rememberRoute(pair,report){
 if(!pair)return;
 const local=report.get(pair.localCandidateId),remote=report.get(pair.remoteCandidateId);
 if(!local||!remote)return;
 const isRelay=[local.candidateType,remote.candidateType].includes('relay');
 if(observedRoute===isRelay)return;observedRoute=isRelay;
 try{
  if(isRelay)sessionStorage.setItem('diannow.wifi.relayUntil',String(Date.now()+600000));
  else sessionStorage.removeItem('diannow.wifi.relayUntil');
 }catch{}
}
function initialFrameRate(relay){
 if(pickedFps)return;
 fpsSelect.value=relay?'30':'60';
 if(qualitySelect.value!=='auto')document.getElementById('qualityhint').textContent='固定目标 '+qualitySelect.value+'P / '+fpsSelect.value+'fps';
}
function updateQualityLabels(){''')
once('  const iceReady=await loadIce();','  if(usedRelayRecently())fullGatherNext=true;observedRoute=null;\n  const iceReady=await loadIce();')
once('  const attemptServers=iceServers;', '  initialFrameRate(fullGather);\n  const attemptServers=iceServers;')
once('else if(pairCount>1)pair=null;let playbackQuality=null;', 'else if(pairCount>1)pair=null;rememberRoute(pair,report);let playbackQuality=null;')
once('autoRetry=setTimeout(connect,1000)}},12000);','autoRetry=setTimeout(connect,1000)}},fullGather?12000:5500);')
begin=page.index('pc=new RTCPeerConnection({iceServers:attemptServers')
end=page.index('active=pc;connectionDeadline',begin)
page=page[:begin]+"const slot=window.diannowRecovery.take(attemptServers,fullGather);pc=slot.peer;"+page[end:]
begin=page.index("  control=pc.createDataChannel('input'")
end=page.index('remoteStream=new MediaStream();',begin)
page=page[:begin]+"""  control=slot.input;motion=slot.pointer;stateChannel=slot.state;
  bindChannel(control);bindChannel(motion);bindChannel(stateChannel);microphoneSender=slot.audio;
  control.addEventListener('close',()=>{if(pc===active&&attemptConnected&&!intentional)queueReconnect();});
  """+page[end:]
begin=page.index('  const localOffer=await active.createOffer();')
end=page.index('  const offer=active.localDescription;',begin)
page=page[:begin]+"""  if(slot.negotiated){
   if(slot.input.readyState==='open'&&!document.hidden){slot.input.send(JSON.stringify({type:'videoState',enabled:true}));slot.input.send(JSON.stringify({type:'video-recover'}));}
   await slot.negotiated;if(!current())return;
   for(const track of slot.tracks){if(!(track.kind==='video'?remoteStream:remoteAudioStream).getTracks().includes(track))active.ontrack({track,receiver:active.getReceivers().find(r=>r.track===track)});}
   if(active.connectionState==='connected'){active.onconnectionstatechange();if(control.readyState==='open')control.onopen();}
   return;
  }
  await window.diannowRecovery.gather(slot,fullGather);
  if(!current())return;window.desktopBoot.stage('offer-created');
"""+page[end:]
once('separateControl:true,sdp:offer.sdp','separateControl:slot.separate,wifiFast:true,sdp:offer.sdp')
once("window.desktopBoot.stage('connected');clearTimeout(connectionDeadline)","window.desktopBoot.stage('connected');primeRecovery();clearTimeout(connectionDeadline)")
once('async function connect(){',"""function primeRecovery(starting=false){
 if((!connected&&!starting)||intentional||document.hidden||!pairingKey)return;
 window.diannowRecovery.prime(async()=>{const config=await window.diannowWifi.waitForRelay(pairingKey);return config&&normalizeIceServers(config.iceServers)},async desc=>{
  const id=viewerId.slice(0,43)+'-reserve-'+crypto.randomUUID().slice(0,12);
  const payload={viewerId:id,viewerVersion:'wifi-'+VIEWER_BUILD,separateControl:true,wifiFast:true,type:desc.type,sdp:desc.sdp,
   preferences:{display:desiredDisplay,quality:qualitySelect.value==='auto'?'480':qualitySelect.value,fps:Number(fpsSelect.value),fixedProfile:qualitySelect.value!=='auto',videoEnabled:false,wifiRelay:true}};
  const reply=await api('/api/offer',{method:'POST',body:JSON.stringify(payload)});if(!reply.ok)throw Error('备用线路尚未就绪');return reply.json();
 }).catch(()=>{});
}
function queueReconnect(){
 if(intentional||document.hidden||connecting||navigator.onLine===false)return;
 clearTimeout(autoRetry);autoRetry=setTimeout(()=>{if(!intentional)connect()},100);
}
let offlineSeen=false;
window.addEventListener('offline',()=>{offlineSeen=true;});
window.addEventListener('pagehide',()=>{if(control?.readyState==='open'){try{control.send('{"type":"disconnect"}');}catch{}}});
window.addEventListener('online',()=>{if(offlineSeen||!connected){offlineSeen=false;queueReconnect();}});
document.addEventListener('visibilitychange',()=>{if(!document.hidden){if(!connected)queueReconnect();else primeRecovery();}});
setInterval(()=>{if(connected)primeRecovery();},6500);
setInterval(()=>{
 if(!connected||connecting||intentional||document.hidden||navigator.onLine===false)return;
 const now=Date.now();if(lastPong&&now-lastPong>2200&&lastPresentedFrame&&now-lastPresentedFrame>2200)queueReconnect();
},400);
async function connect(){""")
once("active.connectionState==='disconnected'&&!intentional){relayNext=false;fullGatherNext=true;connecting=false;connect()}},12000);",
     "active.connectionState==='disconnected'&&!intentional){relayNext=false;fullGatherNext=true;connecting=false;connect()}},900);")
once('autoRetry=setTimeout(connect,1000)}},fullGather?12000:5500);','autoRetry=setTimeout(connect,150)}},fullGather?8500:3500);')
once("statusEl.textContent='连接超时，正在重试';autoRetry=setTimeout(connect,1000)}},30000);",
     "statusEl.textContent='连接超时，正在重试';autoRetry=setTimeout(connect,150)}},16500);")
once("autoRetry=setTimeout(connect,5000)}}","autoRetry=setTimeout(connect,650)}}")
once("  const response=await api('/api/offer'", "  primeRecovery(true);\n  const response=await api('/api/offer'")
once("const frame=(now,metadata)=>{if(generation!==frameObserverGeneration)return;frameObserverId=null;",
     "const frame=(now,metadata)=>{if(generation!==frameObserverGeneration)return;window.diannowRecovery.clearStill();frameObserverId=null;")
once('async function closeConnection(){resetInputRepair();','async function closeConnection(){if(!intentional)window.diannowRecovery.holdStill(video);else window.diannowRecovery.clearStill();resetInputRepair();')
once("document.getElementById('stop').onclick=async()=>{intentional=true;","document.getElementById('stop').onclick=async()=>{intentional=true;window.diannowRecovery.discard();")
page=page.replace("sessionStorage.getItem('diannow.wifi.relayUntil')","localStorage.getItem('diannow.wifi.relayUntil')").replace("sessionStorage.setItem('diannow.wifi.relayUntil'","localStorage.setItem('diannow.wifi.relayUntil'").replace("sessionStorage.removeItem('diannow.wifi.relayUntil')","localStorage.removeItem('diannow.wifi.relayUntil')")
if 'chatgpt.site' in page:
    raise ValueError('Legacy signaling origin is present')
pad=(root/'web'/'trackpad.html').read_text(encoding='utf8')
style=re.search(r'<style>(.*?)</style>',pad,re.S).group(1)
body=re.search(r'<body>(.*?)</body>',pad,re.S).group(1)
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
 document.body.replaceChildren(content);document.title='DIANNOW 手机触控板';
}
</script>\n"""+page[pos:]
gestures=(root/'web/gestures.mjs').read_text(encoding='utf8')
gesture_source=gestures[gestures.index('export class TrackpadGestures '):].replace('export class TrackpadGestures','window.DiannowPadGestures=class TrackpadGestures',1)
(root/'wifi'/'pad-gestures.js').write_text(gesture_source,encoding='utf8',newline='\n')
for folder in (root/'wifi',root/'docs'/'wifi'):
    folder.mkdir(parents=True,exist_ok=True)
    (folder/'index.html').write_text(page,encoding='utf8',newline='\n')
    (folder/'version.json').write_text('{"build":26}\n',encoding='utf8',newline='\n')
    if folder != root/'wifi':
        for asset in ('signal.js','access.js','recovery.js','mode.js','pad.js','pad-gestures.js','host-directory.json'):
            (folder/asset).write_bytes((root/'wifi'/asset).read_bytes())
subprocess.run(['node','scripts/publish-viewer.mjs'],cwd=root,check=True)
