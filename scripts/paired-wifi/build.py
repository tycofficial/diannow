"""Build the independent /wifi/ entry from an already built DIANNOW v24 viewer."""
import json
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
once('<head>', '<head><meta name="referrer" content="no-referrer"><script src="./signal.js"></script>')
begin = page.index("  var stage='boot',origin=")
end = page.index('  function fail(', begin)
page = page[:begin] + "  var stage='boot';\n  function report(next){stage=next;}\n" + page[end:]
begin = page.index('const signalingOrigin=')
end = page.index('function showPairing()',begin)
page = page[:begin]+"""const keySlot='diannow.paired-wifi.v1';
let pairingKey='';
const fragment=new URLSearchParams(location.hash.slice(1));
const supplied=fragment.get('pair');
if(supplied!==null){
 history.replaceState(null,'',location.pathname+location.search);
 if(/^[A-Za-z0-9_-]{43}$/.test(supplied)){
  pairingKey=supplied;
  try{sessionStorage.setItem(keySlot,supplied)}catch{}
 }
}
if(!pairingKey){try{pairingKey=sessionStorage.getItem(keySlot)||''}catch{}}
""" + page[end:]
begin=page.index('async function api(path,options={})')
end=page.index('function gatherForOffer(',begin)
page=page[:begin]+"""function api(path,options={}){return window.diannowWifi.api(path,{...options,relayAttempt:fullGatherNext},pairingKey)}
"""+page[end:]
begin = page.index('  const attemptServers=tcpFallback?')
end = page.index('pc=new RTCPeerConnection', begin)
page = page[:begin] + '  const attemptServers=iceServers;' + page[end:]
once('await gatherForOffer(active,relayAvailable,!fullGather);','await gatherForOffer(active,relayAvailable&&fullGather,true);')
once("try{reply=await api('/api/ice',{cache:'no-store'})}catch{return}","try{reply=await api('/api/ice',{cache:'no-store'})}catch(error){throw error}")
once("viewerRelayTransport:tcpFallback?'tcp':undefined", 'wifiRelay:fullGather')
once('autoRetry=setTimeout(connect,1000)}},12000);','autoRetry=setTimeout(connect,1000)}},fullGather?12000:5500);')
if 'chatgpt.site' in page:
    raise ValueError('Legacy signaling origin is present')
for folder in (root/'wifi',root/'docs'/'wifi'):
    folder.mkdir(parents=True,exist_ok=True)
    (folder/'index.html').write_text(page,encoding='utf8',newline='\n')
    (folder/'version.json').write_text('{"build":24}\n',encoding='utf8')
    if folder != root/'wifi':
        (folder/'signal.js').write_bytes((root/'wifi'/'signal.js').read_bytes())
