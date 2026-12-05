"""Build the independent /wifi/ entry from an already built DIANNOW v24 viewer."""
import subprocess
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
once('<head>', '<head><meta name="referrer" content="no-referrer"><script src="./signal.js"></script><script src="./access.js"></script>')
begin = page.index("  var stage='boot',origin=")
end = page.index('  function fail(', begin)
page = page[:begin] + "  var stage='boot';\n  function report(next){stage=next;}\n" + page[end:]
begin=page.index('<form id="pairBox"')
end=page.index('</form>',begin)+len('</form>')
page=page[:begin]+page[end:]
begin=page.index('const signalingOrigin=')
end=page.index('function gatherForOffer(',begin)
page=page[:begin]+"""let pairingKey=null;
function showPairing(){statusEl.textContent='等待打开个人入口';overlay.textContent='在 Safari 打开聊天里的「连接我的电脑」，此后这个浏览器会自动连接。'}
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
once('12.02 · 23</small>','v25 · 跨 Wi-Fi</small>')
once('const VIEWER_BUILD=24;','const VIEWER_BUILD=25;')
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
if 'chatgpt.site' in page:
    raise ValueError('Legacy signaling origin is present')
for folder in (root/'wifi',root/'docs'/'wifi'):
    folder.mkdir(parents=True,exist_ok=True)
    (folder/'index.html').write_text(page,encoding='utf8',newline='\n')
    (folder/'version.json').write_text('{"build":25}\n',encoding='utf8')
    if folder != root/'wifi':
        for asset in ('signal.js','access.js'):
            (folder/asset).write_bytes((root/'wifi'/asset).read_bytes())

subprocess.run(['node','scripts/publish-viewer.mjs'],cwd=root,check=True)
