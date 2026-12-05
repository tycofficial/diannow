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
  const clientKind=/iPad/.test(navigator.userAgent)||navigator.platform==='MacIntel'&&navigator.maxTouchPoints>1?'iPad':phone?'phone':'desktop';
  try{window.diannowWindowActive=!isPad&&/^[a-f0-9]{20}$/.test(sessionStorage.getItem('diannow.selected-window')||'');}catch{}
  window.diannowMode={isPad,alias,clientKind,select(mode){
    if(!['pad','desktop'].includes(mode))return;
    try{localStorage.setItem('diannow.start-mode',mode);}catch{}
    location.reload();
  }};
})();
