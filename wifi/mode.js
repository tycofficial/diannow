(() => {
  'use strict';
  let saved;
  try{saved=localStorage.getItem('diannow.start-mode');}catch{}
  const phone=navigator.maxTouchPoints>0&&Math.min(screen.width,screen.height)<600;
  let isPad=saved==='pad'||(saved!=='desktop'&&phone);
  const alias=/\/wifi\/(?:index\.html)?$/.test(location.pathname);
  if(alias){
    const root=new URL('../',location.href);
    root.search=location.search;root.hash=location.hash;
    location.replace(root.href);
  }
  const directKey='diannow.direct-only';
  let directOnly=false;
  try{directOnly=localStorage.getItem(directKey)==='1';}catch{}
  function channelRoutes(pc,report,videoPair,micOn){
    const transports=Array.from(report.values());
    const selected=record=>report.get(report.get(record?.transportId)?.selectedCandidatePairId);
    const videoDtls=pc.getReceivers().find(r=>r.track?.kind==='video')?.transport;
    const format=(local,remote)=>{
      if(!local?.candidateType||!remote?.candidateType)return null;
      const relay=[local,remote].find(x=>x.candidateType==='relay');
      const protocol=(relay?.relayProtocol||local.protocol||remote.protocol||'').toUpperCase();
      return (relay?'中继':'直连')+(protocol?' · '+protocol:'');
    };
    function route(dtls,record){
      let selectedPair;
      try{selectedPair=dtls?.iceTransport?.getSelectedCandidatePair?.();}catch{}
      const actual=format(selectedPair?.local,selectedPair?.remote);
      if(actual)return actual;
      let pair=selected(record);
      if(!pair&&dtls&&dtls===videoDtls)pair=videoPair;
      if(!pair||pair.state!=='succeeded')return '线路测量中';
      return format(report.get(pair.localCandidateId),report.get(pair.remoteCandidateId))||'线路测量中';
    }
    const sctp=transports.find(r=>r.type==='sctp-transport');
    const outgoing=transports.find(r=>r.type==='outbound-rtp'&&(r.kind||r.mediaType)==='audio'&&!r.isRemote);
    const mic=pc.getSenders().find(s=>s.track?.kind==='audio');
    return '触控 '+route(pc.sctp?.transport,sctp)+' · 麦克风 '+(micOn?route(mic?.transport,outgoing):'关闭');
  }
  window.diannowRoute={
    channelRoutes,
    directOnly,
    stun:[{urls:'stun:stun.cloudflare.com:3478'},{urls:'stun:stun.l.google.com:19302'}],
    description(desc){
      if(!directOnly||!desc?.sdp)return desc;
      return {...desc,sdp:desc.sdp.replace(/^a=candidate:[^\r\n]*\btyp relay\b[^\r\n]*(?:\r?\n|$)/gmi,'')};
    },
    bind(){
      const selector=document.getElementById('routePolicy');if(!selector)return;
      selector.value=directOnly?'direct':'auto';
      selector.onchange=()=>{const value=selector.value==='direct';try{localStorage.setItem(directKey,value?'1':'0');}catch{selector.value=directOnly?'direct':'auto';return;}location.reload();};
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
  const clientKind=/iPad/.test(navigator.userAgent)||navigator.platform==='MacIntel'&&navigator.maxTouchPoints>1?'iPad':phone?'phone':'desktop';
  try{window.diannowWindowActive=!isPad&&/^[a-f0-9]{20}$/.test(sessionStorage.getItem('diannow.selected-window')||'');}catch{}
  window.diannowMode={isPad,alias,clientKind,select(mode){
    if(!['pad','desktop'].includes(mode))return;
    try{localStorage.setItem('diannow.start-mode',mode);}catch{}
    location.reload();
  }};
})();
