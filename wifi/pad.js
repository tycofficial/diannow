(() => {
  'use strict';
  if(!window.diannowMode?.isPad)return;
  const el=id=>document.getElementById(id),surface=el('surface');
  const STUN=[{urls:'stun:stun.cloudflare.com:3478'}];
  let peer,channel,credential,generation=0,retry,watch,probe,lastReply=0,lastApplied=0,opened=0,usedRelay=false,stopped=false;
  let x=0,y=0,sentX=0,sentY=0,wheel=0,sentWheel=0,sequence=0,lastSample=-Infinity;
  let heart=null,applied=null,route='测量中',pings=new Map(),acks=new Map();
  const actions=[];
  function render(){el('stats').textContent=route+' · 心跳 '+(heart===null?'—':heart.toFixed(1))+' ms · 操作确认 '+(applied===null?'—':applied.toFixed(1))+' ms';}
  function remember(relay){usedRelay=relay;try{if(relay)localStorage.setItem('diannow.pad.relay',String(Date.now()+300000));else localStorage.removeItem('diannow.pad.relay');}catch{}}
  function cleanup(){
    clearTimeout(retry);clearInterval(watch);clearTimeout(probe);
    if(channel?.readyState==='open'){const b=new ArrayBuffer(8),v=new DataView(b);v.setUint8(0,5);v.setUint32(4,++sequence);try{channel.send(b);}catch{}}
    if(peer){const old=peer;peer=channel=null;old.close();}
    actions.length=0;pings.clear();acks.clear();x=y=sentX=sentY=wheel=sentWheel=sequence=0;opened=lastApplied=lastReply=0;heart=applied=null;
    lastSample=-Infinity;gestures.cancel();el('drag').setAttribute('aria-pressed','false');
  }
  function frame(kind,a=0,b=0,button=0,down=false){
    if(channel?.readyState!=='open')return false;
    if((kind===1||kind===2)&&performance.now()-lastSample>=200){
      sequence+=(32-sequence%32)%32;lastSample=performance.now();
    }
    const size=kind===4?18:kind===1||kind===2?16:8;
    const packet=new ArrayBuffer(size),v=new DataView(packet),seq=++sequence>>>0;
    v.setUint8(0,kind);v.setUint32(4,seq);
    if(size>=16){v.setInt32(8,a);v.setInt32(12,b);}
    if(size===18){v.setUint8(16,button);v.setUint8(17,Number(down));}
    const map=kind===3?pings:kind===4||kind===5||(seq&31)===1?acks:null;
    if(map){map.set(seq,performance.now());if(map.size>40)map.delete(map.keys().next().value);}
    try{channel.send(packet);return true;}catch{map?.delete(seq);return false;}
  }
  function flush(){
    if(channel?.readyState!=='open')return;
    while(actions.length&&channel.bufferedAmount<2048){
      const action=actions.shift();
      if(!frame(4,action.x,action.y,action.button,action.down))return;
      sentX=action.x;sentY=action.y;
    }
    if(actions.length||channel.bufferedAmount>512)return;
    const vx=Math.round(x),vy=Math.round(y),vw=Math.round(wheel);
    if((sentX!==vx||sentY!==vy)&&frame(1,vx,vy)){sentX=vx;sentY=vy;}
    if(sentWheel!==vw&&frame(2,vw)){sentWheel=vw;}
  }
  function checkWindowsInput(){
    // The existing Windows host acknowledges movement sequence numbers 1, 33, 65, ...
    // Re-send already delivered coordinates, without adding movement or 31 dummy packets.
    if(channel?.readyState!=='open'||channel.bufferedAmount>512||actions.length)return;
    sequence+=((32-sequence%32)%32);
    frame(1,sentX,sentY);
  }
  const gestures=new window.DiannowPadGestures({speed:()=>Number(el('speed').value),haptic:()=>{},emit:event=>{
    if(channel?.readyState!=='open')return;
    if(event.type==='relative'){x+=event.dx;y+=event.dy;}
    if(event.type==='wheel')wheel+=event.delta;
    if(event.type==='button'){
      if(actions.length>=64){reconnect(true);return;}
      actions.push({x:Math.round(x),y:Math.round(y),button:event.button,down:event.down});
    }
    flush();
  }});
  surface.onpointerdown=e=>{if(channel?.readyState!=='open')return;e.preventDefault();try{surface.setPointerCapture(e.pointerId);}catch{}gestures.down(e);};
  const move=e=>{
    e.preventDefault();
    const samples=e.getCoalescedEvents?.(),point=samples?.length?samples[samples.length-1]:e;
    const previous=gestures.pointers.get(point.pointerId);
    if(previous&&point.timeStamp>=previous.timeStamp)gestures.move(point);
  };
  surface.addEventListener('pointermove',move,{passive:false});
  if('onpointerrawupdate' in surface)surface.addEventListener('pointerrawupdate',move,{passive:false});
  surface.onpointerup=e=>{e.preventDefault();gestures.up(e);};surface.onpointercancel=()=>gestures.cancel();
  surface.oncontextmenu=e=>e.preventDefault();
  el('left').onclick=()=>gestures.click(0);el('right').onclick=()=>gestures.click(2);el('drag').onclick=()=>el('drag').setAttribute('aria-pressed',String(gestures.toggleDrag()));
  try{const s=localStorage.getItem('diannow.pad.speed');if(['1','1.5','2','3'].includes(s))el('speed').value=s;usedRelay=Number(localStorage.getItem('diannow.pad.relay'))>Date.now();}catch{}
  el('speed').onchange=()=>{try{localStorage.setItem('diannow.pad.speed',el('speed').value);}catch{}};
  function gather(pc,needsRelay){
    return new Promise(resolve=>{
      let timer;const end=()=>{clearTimeout(timer);pc.removeEventListener('icecandidate',check);pc.removeEventListener('icegatheringstatechange',check);resolve();};
      function check(){const sdp=pc.localDescription?.sdp||'',re=needsRelay?/^a=candidate:[^\r\n]+ typ relay\b/im:/^a=candidate:[^\r\n]+ typ (?:srflx|relay)\b/im;if(pc.iceGatheringState==='complete'||re.test(sdp))end();}
      timer=setTimeout(end,needsRelay?2600:1250);pc.addEventListener('icecandidate',check);pc.addEventListener('icegatheringstatechange',check);check();
    });
  }
  function reconnect(immediate=false){
    if(stopped)return;clearTimeout(retry);retry=setTimeout(()=>start(usedRelay),immediate?50:350);
  }
  async function start(needsRelay=false){
    const gen=++generation;cleanup();stopped=false;
    const current=()=>gen===generation&&!stopped;
    el('status').textContent='正在连接电脑…';
    try{
      credential=credential||await window.diannowAccess.get();
      if(!current())return;
      if(!credential){el('status').textContent='等待此浏览器获得设备授权';return;}
      const relayServers=window.diannowWifi.padServers(credential);
      relayServers.catch(()=>{});
      const servers=needsRelay?await relayServers:STUN;
      if(!current())return;
      const pc=new RTCPeerConnection({iceServers:servers,bundlePolicy:'max-bundle'});peer=pc;
      const ch=pc.createDataChannel('pad',{ordered:true});channel=ch;ch.binaryType='arraybuffer';ch.bufferedAmountLowThreshold=256;
      ch.onbufferedamountlow=flush;
      ch.onmessage=e=>{if(!current()||!(e.data instanceof ArrayBuffer)||e.data.byteLength!==8)return;const v=new DataView(e.data),kind=v.getUint8(0),seq=v.getUint32(4),now=performance.now(),map=kind===33?pings:acks;
        if(!map.has(seq))return;const delay=now-map.get(seq);map.delete(seq);lastReply=now;
        if(kind===33)heart=delay;
        else if(kind===32){applied=delay;lastApplied=now;el('status').textContent='已连接 · 单通道触控板';}
        else if(kind===34)el('status').textContent='电脑未接受本次操作';
        render();};
      ch.onopen=async()=>{
        if(!current())return;clearTimeout(probe);opened=performance.now();el('status').textContent='正在等待电脑确认触控板操作';checkWindowsInput();frame(3);render();
        watch=setInterval(()=>{
          if(!current()||document.hidden)return;
          const now=performance.now();
          if(now-(lastReply||opened)>4800||now-(lastApplied||opened)>5200){el('status').textContent='电脑确认中断，正在恢复';reconnect(true);return;}
          if(now-lastApplied>1800)checkWindowsInput();
          frame(3);
        },1000);
        const stats=await pc.getStats();if(!current())return;
        for(const s of stats.values())if(s.type==='transport'&&s.selectedCandidatePairId){
          const pair=stats.get(s.selectedCandidatePairId),a=stats.get(pair.localCandidateId),b=stats.get(pair.remoteCandidateId);
          const relay=[a?.candidateType,b?.candidateType].includes('relay');remember(relay);route=relay?'公网中继':'直连';render();
        }
      };
      ch.onclose=()=>{if(current()&&peer===pc)reconnect(true);};
      pc.oniceconnectionstatechange=()=>{if(current()&&peer===pc&&['failed','disconnected'].includes(pc.iceConnectionState))reconnect();};
      await pc.setLocalDescription(await pc.createOffer());await gather(pc,needsRelay);if(!current())return;
      if(!/^a=candidate:/m.test(pc.localDescription.sdp)&&!needsRelay){return start(true);}
      const desc=await window.diannowWifi.padAnswer(credential,{type:'offer',mode:'pad',sdp:pc.localDescription.sdp,preferences:{wifiRelay:needsRelay}});
      if(!current())return;await pc.setRemoteDescription(desc);if(!current()||ch.readyState==='open')return;
      probe=setTimeout(()=>{if(current()&&!opened)start(!needsRelay);},needsRelay?8200:2800);
    }catch(error){if(current()){el('status').textContent=error.message||'正在重连';usedRelay=!needsRelay;reconnect();}}
  }
  document.addEventListener('visibilitychange',()=>{if(document.hidden){gestures.cancel();frame(5);}else if(channel?.readyState==='open'){opened=performance.now();lastApplied=lastReply=0;el('status').textContent='正在等待电脑确认触控板操作';checkWindowsInput();frame(3);}else reconnect(true);});
  window.addEventListener('online',()=>{if(channel?.readyState!=='open')reconnect(true);});
  window.addEventListener('pagehide',()=>{stopped=true;generation++;cleanup();});
  window.addEventListener('pageshow',e=>{if(e.persisted&&stopped)start(usedRelay);});
  el('retry').onclick=()=>start(usedRelay);
  el('desktop').onclick=()=>window.diannowMode.select('desktop');
  start(usedRelay);
})();
