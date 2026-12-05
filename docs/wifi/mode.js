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
  window.diannowRoute={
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
  function forgetPreviousNetwork(){
    for(const storage of [sessionStorage,localStorage])try{storage.removeItem('diannow.wifi.relayUntil');storage.removeItem('diannow.pad.relay');}catch{}
    window.dispatchEvent(new Event('diannow-network-change'));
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
