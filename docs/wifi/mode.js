(() => {
  'use strict';
  let saved;
  try{saved=localStorage.getItem('diannow.start-mode');}catch{}
  const phone=/iPhone|iPod/i.test(navigator.userAgent)||navigator.maxTouchPoints>0&&Math.min(screen.width,screen.height)<600;
  // The window chooser link opens the desktop once, without changing the saved device mode.
  let pickWindows=false;
  try{pickWindows=new URL(location.href).searchParams.get('windows')==='1';}catch{}
  let isPad=!pickWindows&&(saved==='pad'||(saved!=='desktop'&&phone));
  const alias=/\/wifi\/(?:index\.html)?$/.test(location.pathname);
  if(alias){
    const root=new URL('../',location.href);
    root.search=location.search;root.hash=location.hash;
    location.replace(root.href);
  }else if(document.currentScript?.src&&typeof fetch==='function'){
    // Start only the public directory lookup. Authentication still waits
    // for the fresh directory, its epoch check and the local device key.
    const source=new URL(document.currentScript.src),url=new URL('./host-directory.json',source);
    if(source.searchParams.has('v'))url.searchParams.set('v',source.searchParams.get('v'));
    if(url.origin===location.origin)window.diannowDirectoryRead={url:url.href,started:performance.now(),
      response:fetch(url,{cache:'no-store',credentials:'omit',referrerPolicy:'no-referrer'}).catch(()=>null)};
    // Preflight the release in parallel with the other public assets. Never
    // put a build selector into the address bar, or fetch pairing URLs.
    if(source.origin===location.origin&&location.hostname.endsWith('.github.io')){
      const build=Number(source.searchParams.get('v'));
      const canonical=new URL(location.pathname,location.origin);
      try{
        const here=new URL(location.href);
        if(here.searchParams.has('_release')){
          here.searchParams.delete('_release');
          history.replaceState(history.state,'',here.href);
        }
      }catch{}
      const key='diannow.root-update-at';
      let flight=null,refreshed=false,announced=0;
      async function probe(){
        try{
          const manifest=new URL('version.json',source);
          // This is an internal metadata request only. The page URL never changes.
          manifest.searchParams.set('check',String(Math.floor(Date.now()/15000)));
          const response=await fetch(manifest,{cache:'no-store',credentials:'omit',referrerPolicy:'no-referrer'});
          if(!response.ok)return 0;
          const latest=Number((await response.json()).build);
          if(!Number.isSafeInteger(latest)||latest<=build)return 0;
          const page=await fetch(canonical,{cache:'reload',credentials:'omit',referrerPolicy:'no-referrer'});
          if(!page.ok||page.redirected)return 0;
          const text=await page.text();
          const actual=Number(text.match(/const VIEWER_BUILD=(\d+);/)?.[1]);
          if(!(actual>=latest)||!text.includes('window-scene.js?v='+actual)||!text.includes('glass.js?v='+actual))return 0;
          return actual;
        }catch{return 0;}
      }
      function read(){
        if(!flight)flight=probe().finally(()=>{flight=null;});
        return flight;
      }
      const earliest=read();
      async function apply(check,canReload,ready){
        const latest=await check;
        if(!latest||refreshed)return refreshed;
        if(document.hidden||!canReload()){
          if(ready&&announced!==latest&&!document.hidden){
            announced=latest;ready(latest);
          }
          return false;
        }
        try{
          const [last,at]=(sessionStorage.getItem(key)||'').split('/');
          if(Number(last)===latest&&Date.now()-Number(at)<90000)return false;
          sessionStorage.setItem(key,latest+'/'+Date.now());
        }catch{
          // No session storage: history state still fences repeated reloads.
          if(history.state?.diannowPendingBuild===latest)return false;
          try{history.replaceState({...history.state,diannowPendingBuild:latest},'');}catch{return false;}
        }
        refreshed=true;
        try{location.reload();return true;}catch{refreshed=false;return false;}
      }
      window.diannowRelease={
        beforeConnect(start,allowed){
          let done=false;
          const go=()=>{if(done)return;done=true;clearTimeout(timer);if(allowed())start();};
          // A slow release check must not hold the remote connection hostage.
          const timer=setTimeout(go,1200);
          apply(earliest,()=>!done&&allowed()).then(reloading=>{
            if(reloading){done=true;clearTimeout(timer);}else go();
          },go);
        },
        check(allowed,ready){return apply(read(),allowed,ready);}
      };
    }
  }
  const directKey='diannow.direct-only';
  let policy='auto';
  try{const saved=localStorage.getItem(directKey);policy=saved==='1'?'direct':saved==='tcp'?'tcp':'auto';}catch{}
  const directOnly=policy==='direct';
  const succeededPair=pair=>pair?.type==='candidate-pair'&&pair.state==='succeeded';
  function canonicalIceAddress(value){
    if(!value)return '';
    const address=value.toLowerCase().replace(/\.$/,'');
    if(!address.includes(':'))return address;
    const literal=address.replace(/^\[|\]$/g,'').split('%',1)[0];
    try{return new URL('http://['+literal+']/').hostname;}catch{return address;}
  }
  function compareIceCandidate(candidate,record,remote=false){
    if(!candidate||!record)return null;
    const liveProtocol=candidate.protocol?.toLowerCase(),sampleProtocol=record.protocol?.toLowerCase();
    const livePort=Number.isInteger(candidate.port),samplePort=Number.isInteger(record.port);
    if(liveProtocol&&sampleProtocol&&liveProtocol!==sampleProtocol||livePort&&samplePort&&candidate.port!==record.port)return false;
    const liveType=candidate.type,sampleType=record.candidateType;
    // Chromium can expose a discovered remote peer through its signaled
    // candidate in the getter and as peer-reflexive in the statistics.
    if(liveType&&sampleType&&liveType!==sampleType&&
       !(remote&&(liveType==='prflx'&&['host','srflx'].includes(sampleType)||sampleType==='prflx'&&['host','srflx'].includes(liveType))))return false;
    const liveAddress=canonicalIceAddress(candidate.address),sampleAddress=canonicalIceAddress(record.address||record.ip);
    // An mDNS name and its resolved address describe the same socket.
    if(liveAddress&&sampleAddress&&liveAddress.endsWith('.local')===sampleAddress.endsWith('.local')&&liveAddress!==sampleAddress)return false;
    // Privacy redaction can remove the address altogether. A unique pair of
    // ports and protocols across selected transports still identifies it.
    return livePort&&samplePort&&liveProtocol&&sampleProtocol?true:null;
  }
  function controlIceRtt(pc,report,videoPair){
    const dtls=pc.sctp?.transport,ice=dtls?.iceTransport;
    if(!ice||!['connected','completed'].includes(ice.state))return null;
    const records=[...report.values()];
    const transportPair=record=>report.get(record?.selectedCandidatePairId);
    const selected=[...new Set(records.filter(record=>record.type==='transport').map(transportPair).filter(succeededPair))];
    const sctp=records.find(record=>record.type==='sctp-transport');
    const sctpPair=transportPair(report.get(sctp?.transportId));
    const receivers=pc.getReceivers();
    const media=[...receivers,...pc.getSenders()];
    const sharedVideo=receivers.some(receiver=>receiver.track?.kind==='video'&&receiver.transport===dtls)&&
      receivers.every(receiver=>receiver.track?.kind!=='video'||receiver.transport===dtls);
    let pair=succeededPair(sctpPair)?sctpPair:sharedVideo&&succeededPair(videoPair)?videoPair:null;
    if(!pair&&selected.length===1&&media.every(stream=>!stream.transport||stream.transport===dtls))pair=selected[0];
    let live;
    try{live=ice.getSelectedCandidatePair?.();}catch{/* Older browsers can still identify the transport in stats. */}
    if(live===null)return null;
    if(live){
      const comparison=candidatePair=>{
        const local=compareIceCandidate(live.local,report.get(candidatePair.localCandidateId));
        const remote=compareIceCandidate(live.remote,report.get(candidatePair.remoteCandidateId),true);
        return local===false||remote===false?false:local===true&&remote===true?true:null;
      };
      // A switch can occur after getStats(). Correlate the actual control
      // tuple and withhold stale video/other transport measurements.
      const matching=selected.filter(candidatePair=>comparison(candidatePair)===true);
      if(matching.length===1)pair=matching[0];
      else if((pair&&comparison(pair)===false)||(matching.length>1&&!matching.includes(pair)))return null;
    }
    const seconds=pair?.currentRoundTripTime;
    return Number.isFinite(seconds)&&seconds>=0&&pair.responsesReceived!==0?seconds*1000:null;
  }
  function channelRoutes(pc,report,videoPair,micOn){
    const transports=Array.from(report.values());
    const selected=record=>report.get(report.get(record?.transportId)?.selectedCandidatePairId);
    const videoDtls=pc.getReceivers().find(r=>r.track?.kind==='video')?.transport;
    const unknown='线路测量中';
    const validTypes=['host','srflx','prflx','relay'];
    const format=(local,remote,field)=>{
      const localType=local?.[field],remoteType=remote?.[field];
      if(!validTypes.includes(localType)||!validTypes.includes(remoteType))return unknown;
      const relay=localType==='relay'?local:remoteType==='relay'?remote:null;
      const protocol=(relay?.relayProtocol||local.protocol||remote.protocol||'').toUpperCase();
      return (relay?'中继':'直连')+(protocol?' · '+protocol:'');
    };
    function route(dtls,record){
      const ice=dtls?.iceTransport;
      if(ice?.state&&!['connected','completed'].includes(ice.state))return unknown;
      if(typeof ice?.getSelectedCandidatePair==='function'){
        try{
          const pair=ice.getSelectedCandidatePair();
          // The live getter can report a switch or loss after getStats() sampled the peer.
          return format(pair?.local,pair?.remote,'type');
        }catch{/* Some browsers expose the getter without implementing it. */}
      }
      let pair=selected(record);
      if(!pair&&dtls&&dtls===videoDtls)pair=videoPair;
      if(!pair||pair.state!=='succeeded')return unknown;
      return format(report.get(pair.localCandidateId),report.get(pair.remoteCandidateId),'candidateType');
    }
    const sctp=transports.find(r=>r.type==='sctp-transport');
    const outgoing=transports.find(r=>r.type==='outbound-rtp'&&(r.kind||r.mediaType)==='audio'&&!r.isRemote);
    const mic=pc.getSenders().find(s=>s.track?.kind==='audio');
    let micRoute='关闭';
    if(micOn)micRoute=mic?route(mic.transport,outgoing):unknown;
    return '触控 '+route(pc.sctp?.transport,sctp)+' · 麦克风 '+micRoute;
  }
  window.diannowRoute={
    channelRoutes,
    controlIceRtt,
    directOnly,
    relayOnly:policy==='tcp',
    mobileLink:()=>phone||navigator.connection?.type==='cellular',
    compatibleRelays(servers){
      return servers.flatMap(server=>{
        const urls=(Array.isArray(server.urls)?server.urls:[server.urls])
          .filter(url=>/^turns:/i.test(url)||/^turn:.*[?]transport=tcp$/i.test(url));
        return urls.length?[{...server,urls}]:[];
      });
    },
    stun:[
      {urls:'stun:stun.hitv.com:3478'},
      {urls:'stun:stun.chat.bilibili.com:3478'},
      {urls:'stun:stun.miwifi.com:3478'},
      {urls:'stun:stun.cloudflare.com:3478'}
    ],
    description(desc){
      if(!directOnly||!desc?.sdp)return desc;
      return {...desc,sdp:desc.sdp.replace(/^a=candidate:[^\r\n]*\btyp relay\b[^\r\n]*(?:\r?\n|$)/gmi,'')};
    },
    bind(){
      const selector=document.getElementById('routePolicy');if(!selector)return;
      selector.value=[...selector.options].some(option=>option.value===policy)?policy:directOnly?'direct':'auto';
      selector.onchange=()=>{try{localStorage.setItem(directKey,selector.value==='direct'?'1':selector.value==='tcp'?'tcp':'0');}catch{selector.value=policy;return;}location.reload();};
    }
  };
  function forgetPreviousNetwork(event){
    for(const storage of [sessionStorage,localStorage])try{storage.removeItem('diannow.wifi.relayUntil');storage.removeItem('diannow.pad.relay');}catch{}
    const reason=event?.type==='online'?'online':'link';
    const authenticatedAfterOffline=window.diannowWifi?.authenticatedAfterOffline?.(reason)===true;
    window.dispatchEvent(new CustomEvent('diannow-network-change',{detail:Object.freeze({reason,authenticatedAfterOffline})}));
  }
  // Throughput and RTT estimates can change while the interface stays the same.
  const network=navigator.connection;
  let linkType=network?.type;
  network?.addEventListener?.('change',()=>{
    if(!network.type||network.type===linkType)return;
    linkType=network.type;forgetPreviousNetwork();
  });
  window.addEventListener('online',forgetPreviousNetwork);
  document.addEventListener('DOMContentLoaded',()=>window.diannowRoute.bind());
  // Safari can still apply smart zoom to two taps on a remote input surface.
  // Pointer events keep delivering both taps to Windows.
  const inputSurface=target=>target.closest?.('#trackpad,#desktopInput,#windowSurface,#surface');
  let touchStart=null,lastTap=null;
  document.addEventListener('touchstart',event=>{
    const surface=inputSurface(event.target);
    const touch=event.touches.length===1?event.touches[0]:null;
    touchStart=surface&&touch?{surface,id:touch.identifier,x:touch.clientX,y:touch.clientY,at:event.timeStamp}:null;
    if(!touchStart)lastTap=null;
  },{passive:true,capture:true});
  document.addEventListener('touchcancel',()=>{touchStart=lastTap=null;},{passive:true,capture:true});
  document.addEventListener('touchend',event=>{
    const start=touchStart;
    touchStart=null;
    const touch=Array.from(event.changedTouches).find(item=>item.identifier===start?.id);
    if(!touch||event.touches.length||event.timeStamp-start.at>320||
       Math.hypot(touch.clientX-start.x,touch.clientY-start.y)>12){
      lastTap=null;
      return;
    }
    if(lastTap?.surface===start.surface&&event.timeStamp-lastTap.at<=400&&
       Math.hypot(start.x-lastTap.x,start.y-lastTap.y)<=45){
      if(event.cancelable)event.preventDefault();
    }
    lastTap={...start,at:event.timeStamp};
  },{passive:false,capture:true});
  document.addEventListener('dblclick',event=>{
    if(inputSurface(event.target))event.preventDefault();
  },{capture:true});
  const clientKind=phone?'phone':/iPad/.test(navigator.userAgent)||navigator.platform==='MacIntel'&&navigator.maxTouchPoints>1?'iPad':'desktop';
  window.diannowWindowActive=false;
  const touchTablet=!phone&&navigator.maxTouchPoints>0&&(/Android|Tablet/i.test(navigator.userAgent)||window.matchMedia?.('(pointer:coarse)')?.matches);
  window.diannowMode={isPad,alias,clientKind,touchTablet,pickWindows,select(mode){
    if(!['pad','desktop'].includes(mode))return;
    try{localStorage.setItem('diannow.start-mode',mode);}catch{}
    location.reload();
  }};
})();
