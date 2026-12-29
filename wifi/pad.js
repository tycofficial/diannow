(() => {
  'use strict';
  if(!window.diannowMode?.isPad)return;
  const el=id=>document.getElementById(id),surface=el('surface');
  const STUN=window.diannowRoute.stun;
  let peer,channel,credential,generation=0,retry,watch,lastReply=0,lastApplied=0,opened=0,usedRelay=false,stopped=false;
  let x=0,y=0,sentX=0,sentY=0,wheel=0,sentWheel=0,sequence=0;
  let iceRtt=null,heart=null,applied=null,route='测量中',confirmedRelay=null,pings=new Map(),acks=new Map();
  let negotiated=false,legacyOnly=false,actionId=0,manualProbe=null,iceGrace,attemptTimer,attemptUntil=0,attemptedMedia=false,offerAbort=null;
  let outageAt=0,readyMs=null,lastTiming=-Infinity;
  const actions=[],motionInFlight=new Set();
  let nextMotionAt=0,motionTimer=null,lastActionSeq=0;
  function render(){
    const ms=value=>value===null?'—':value.toFixed(1);
    el('stats').textContent=route+' · ICE 网络往返 '+ms(iceRtt)+' ms · 心跳 '+ms(heart)+' ms · 操作确认 '+ms(applied)+' ms';
  }
  function remember(relay){confirmedRelay=usedRelay=relay;window.diannowRecovery.rememberDirectPath(!relay);try{if(relay)localStorage.setItem('diannow.pad.relay',String(Date.now()+600000));else localStorage.removeItem('diannow.pad.relay');}catch{}}
  function cleanup(){
    clearTimeout(retry);clearInterval(watch);clearTimeout(iceGrace);clearTimeout(attemptTimer);attemptUntil=0;
    offerAbort?.abort();offerAbort=null;
    clearTimeout(motionTimer);motionTimer=null;nextMotionAt=0;lastActionSeq=0;motionInFlight.clear();
    clearTimeout(manualProbe?.timer);manualProbe=null;releaseInput();
    if(peer){const old=peer;peer=channel=null;old.close();}
    actions.length=0;pings.clear();acks.clear();x=y=sentX=sentY=wheel=sentWheel=sequence=0;opened=lastApplied=lastReply=0;iceRtt=heart=applied=null;
    route='测量中';lastTiming=-Infinity;readyMs=null;actionId=0;negotiated=false;gestures.cancel();el('drag').setAttribute('aria-pressed','false');
  }
  function transmit(packet,seq,map){
    if(map){map.set(seq,performance.now());if(map.size>40)map.delete(map.keys().next().value);}
    try{channel.send(packet);return true;}catch{map?.delete(seq);return false;}
  }
  function frame(kind,a=0,b=0,button=0,down=false,probeOnly=false){
    if(channel?.readyState!=='open')return false;
    if(kind===1||kind===2)sequence+=(32-sequence%32)%32;
    const size=kind===4?18:kind===1||kind===2?16:8;
    const packet=new ArrayBuffer(size),v=new DataView(packet),seq=++sequence>>>0;
    v.setUint8(0,kind);v.setUint32(4,seq);
    if(size>=16){v.setInt32(8,a);v.setInt32(12,b);}
    if(size===18){v.setUint8(16,button);v.setUint8(17,Number(down));}
    const map=kind===3?pings:kind===4||kind===5||kind===6||(seq&31)===1?acks:null;
    const sent=transmit(packet,seq,map);
    if(sent&&!probeOnly&&(kind===1||kind===2))motionInFlight.add(seq);
    if(sent&&(kind===4||kind===5))lastActionSeq=seq;
    return sent;
  }
  function snapshot(px,py,scroll,action=null){
    if(channel?.readyState!=='open')return false;
    if(!action)sequence+=(32-sequence%32)%32;
    const seq=++sequence,packet=new ArrayBuffer(action?26:24),v=new DataView(packet);
    v.setUint8(0,action?18:17);v.setUint32(4,seq);v.setUint32(8,actionId+(action?1:0));
    v.setInt32(12,px);v.setInt32(16,py);v.setInt32(20,scroll);
    if(action){v.setUint8(24,action.button);v.setUint8(25,Number(action.down));}
    const expectsAck=Boolean(action)||(seq&31)===1;
    if(!transmit(packet,seq,expectsAck?acks:null))return false;
    if(action){actionId++;lastActionSeq=seq;}else motionInFlight.add(seq);
    return true;
  }
  function releaseInput(){
    if(negotiated)return snapshot(Math.round(x),Math.round(y),Math.round(wheel),{button:255,down:false});
    return frame(5);
  }
  function flush(){
    if(channel?.readyState!=='open')return;
    // The button packet carries its own position and barrier. Keep button
    // boundaries independent of credits for ordinary motion.
    while(actions.length){
      const action=actions[0];
      const sent=negotiated?snapshot(action.x,action.y,action.wheel,action):frame(4,action.x,action.y,action.button,action.down);
      if(!sent)return;
      actions.shift();
      if(negotiated)sentWheel=action.wheel;
      sentX=action.x;sentY=action.y;
    }
    const vx=Math.round(x),vy=Math.round(y),vw=Math.round(wheel);
    if(sentX===vx&&sentY===vy&&sentWheel===vw)return;
    if(channel.bufferedAmount>256||motionInFlight.size>=4)return;
    const now=performance.now();
    if(now<nextMotionAt){
      if(motionTimer===null)motionTimer=setTimeout(()=>{motionTimer=null;flush();},Math.ceil(nextMotionAt-now));
      return;
    }
    nextMotionAt=now+((applied||heart||0)>120?24:8);
    if(negotiated){
      if((sentX!==vx||sentY!==vy||sentWheel!==vw)&&snapshot(vx,vy,vw)){sentX=vx;sentY=vy;sentWheel=vw;}
      return;
    }
    if((sentX!==vx||sentY!==vy)&&frame(1,vx,vy)){sentX=vx;sentY=vy;}
    if(sentWheel!==vw&&motionInFlight.size<4&&frame(2,vw)){sentWheel=vw;}
  }
  function checkWindowsInput(){
    // The existing Windows host acknowledges movement sequence numbers 1, 33, 65, ...
    // Re-send already delivered coordinates, without adding movement or 31 dummy packets.
    if(channel?.readyState!=='open'||channel.bufferedAmount>512||actions.length)return 0;
    if(negotiated)return frame(6)?sequence:0;
    sequence+=((32-sequence%32)%32);
    return frame(1,sentX,sentY,0,false,true)?sequence:0;
  }
  const gestures=new window.DiannowPadGestures({speed:()=>Number(el('speed').value),haptic:()=>{},emit:event=>{
    if(channel?.readyState!=='open')return;
    if(event.type==='relative'){x+=event.dx;y+=event.dy;}
    if(event.type==='wheel')wheel+=event.delta;
    if(event.type==='button'){
      if(actions.length>=64){reconnect(true);return;}
      actions.push({x:Math.round(x),y:Math.round(y),wheel:Math.round(wheel),button:event.button,down:event.down});
    }
    flush();
  }});
  surface.onpointerdown=e=>{if(channel?.readyState!=='open')return;e.preventDefault();try{surface.setPointerCapture(e.pointerId);}catch{}gestures.down(e);};
  const move=e=>{
    e.preventDefault();
    const samples=e.getCoalescedEvents?.(),point=samples?.length?samples[samples.length-1]:e;
    const previous=gestures.pointers.get(point.pointerId);
    if(previous&&point.timeStamp>=previous.timeStamp&&(point.clientX!==previous.clientX||point.clientY!==previous.clientY))gestures.move(point);
  };
  surface.addEventListener('pointermove',move,{passive:false});
  if('onpointerrawupdate' in surface)surface.addEventListener('pointerrawupdate',move,{passive:false});
  surface.onpointerup=e=>{e.preventDefault();const last=gestures.pointers.get(e.pointerId);gestures.up(last&&last.timeStamp>e.timeStamp?last:e);flush();};surface.onpointercancel=()=>gestures.cancel();
  surface.oncontextmenu=e=>e.preventDefault();
  el('left').onclick=()=>gestures.click(0);el('right').onclick=()=>gestures.click(2);el('drag').onclick=()=>el('drag').setAttribute('aria-pressed',String(gestures.toggleDrag()));
  try{const s=localStorage.getItem('diannow.pad.speed');if(['1','1.5','2','3'].includes(s))el('speed').value=s;usedRelay=Number(localStorage.getItem('diannow.pad.relay'))>Date.now();}catch{}
  el('speed').onchange=()=>{try{localStorage.setItem('diannow.pad.speed',el('speed').value);}catch{}};
  window.addEventListener('diannow-quiet-sleep',()=>{
    stopped=true;generation++;cleanup();
    el('status').textContent='电脑正在轻休眠';
  });
  function reconnect(immediate=false){
    if(window.diannowQuiet?.standby?.())return;
    if(stopped||navigator.onLine===false)return;
    if(outageAt===null)outageAt=performance.now();
    clearTimeout(retry);retry=setTimeout(start,window.diannowLid?.retryIn?.()||(immediate?50:350));
  }
  async function start(routePreference){
    if(window.diannowQuiet?.standby?.())return;
    if(document.hidden||navigator.onLine===false)return;
    const delay=window.diannowLid?.retryIn?.();
    if(delay){clearTimeout(retry);retry=setTimeout(start,delay);return;}
    if(outageAt===null)outageAt=performance.now();
    const {directOnly:strict,relayOnly:manualRelay}=window.diannowRoute;
    const mobile=window.diannowRoute.mobileLink?.()===true;
    const attempt=strict?'direct':manualRelay?'tcp':routePreference??
      (usedRelay||mobile&&!attemptedMedia&&!window.diannowRecovery.hasRecentDirectPath()?'mixed':'direct');
    const needsRelay=attempt!=='direct';
    const retryDirect=!needsRelay&&confirmedRelay===false&&lastApplied>0;confirmedRelay=null;
    const gen=++generation;cleanup();stopped=false;
    const current=()=>gen===generation&&!stopped;
    el('status').textContent='正在连接电脑…';
    try{
      credential=credential||await window.diannowAccess.get();
      if(!current())return;
      if(!credential){el('status').textContent='等待此浏览器获得设备授权';return;}
      const budget=mobile?6800:attemptedMedia?7500:9000;attemptedMedia=true;
      function retryStage(){
        if(!current()||opened||document.hidden||navigator.onLine===false)return;
        start(window.diannowRecovery.nextRoute(attempt));
      }
      function armDeadline(ms){
        clearTimeout(attemptTimer);attemptUntil=performance.now()+ms;attemptTimer=setTimeout(retryStage,ms);
      }
      armDeadline(budget);
      let servers=STUN;
      if(!retryDirect){
        const relayServers=window.diannowWifi.padServers(credential);
        if(needsRelay)servers=await relayServers;
        else if((strict||mobile||routePreference==='direct')&&window.diannowWifi.padVersion(credential)===2){
          // The saved protocol is sufficient to begin the direct peer while
          // signaling prepares the optional relay for a later fallback.
          relayServers.catch(()=>{});
        }else{
          const recent=await Promise.race([relayServers.catch(()=>null),new Promise(resolve=>setTimeout(()=>resolve(null),120))]);
          if(!strict&&!mobile&&routePreference!=='direct'&&recent?.length)servers=recent;
        }
      }
      if(!current())return;
      if(attempt==='tcp'){
        const fallback=window.diannowRoute.compatibleRelays?.(servers)??[];
        if(!fallback.length){
          if(manualRelay){
            el('status').textContent='电脑尚未提供 TCP/TLS 中继，正在重试';
            return; // The attempt timer retries after acquiring a fresh configuration.
          }
          return start(window.diannowRecovery.nextRoute(attempt));
        }
        servers=fallback;
        // Configuration lookup and the final TCP allocation use separate
        // clocks, just as the desktop does for offer and answer negotiation.
        armDeadline(budget);
      }
      // ICE can still nominate a direct pair during the automatic TCP try.
      const pc=window.diannowRecovery.newPeer(servers,false,manualRelay,attempt==='tcp');peer=pc;
      negotiated=!legacyOnly&&window.diannowWifi.padVersion(credential)===2;
      let ch;
      if(negotiated){
        try{ch=pc.createDataChannel('pad',{negotiated:true,id:0,ordered:false});}
        catch{legacyOnly=true;negotiated=false;}
      }
      if(!ch)ch=pc.createDataChannel('pad',{ordered:true});
      channel=ch;ch.binaryType='arraybuffer';ch.bufferedAmountLowThreshold=256;
      window.diannowAppChannel=()=>ch.readyState==='open'?ch:null;
      window.diannowDistantRoute=()=>usedRelay||(heart||0)>120||(applied||0)>150;
      ch.onbufferedamountlow=()=>{flush();if(manualProbe&&!manualProbe.seq)manualProbe.seq=checkWindowsInput();};
      ch.onmessage=e=>{
        if(current()&&typeof e.data==='string'){
          try{
            const msg=JSON.parse(e.data);
            if(msg.type==='powerState'){
              window.diannowLid?.observe?.(msg.state?.lidAccess);
              window.diannowQuiet?.receive?.(msg.state);
            }
          }catch{}
          return;
        }
        if(!current()||!(e.data instanceof ArrayBuffer)||e.data.byteLength!==8)return;const v=new DataView(e.data),kind=v.getUint8(0),seq=v.getUint32(4),now=performance.now(),map=kind===33?pings:acks;
        if(((kind===32||kind===34||kind===35)&&motionInFlight.has(seq))||(kind===32&&seq===lastActionSeq)){
          for(const old of motionInFlight)if(old<=seq)motionInFlight.delete(old);
          flush();
        }
        if(!map.has(seq))return;const sent=map.get(seq),delay=now-sent;map.delete(seq);
        if(kind===35)return;
        lastReply=now;
        if(kind===33)heart=delay;
        else if(kind===32){
          if(!lastApplied)window.diannowLid?.observe?.('control');
          applied=delay;lastApplied=now;
          if(readyMs===null){readyMs=now-outageAt;outageAt=null;}
          if(manualProbe&&(manualProbe.seq===seq||sent>=manualProbe.at)){clearTimeout(manualProbe.timer);manualProbe=null;}
          if(!manualProbe)el('status').textContent='已连接 · 单通道触控板';
        }
        else if(kind===34)el('status').textContent='电脑未接受本次操作';
        if(negotiated&&readyMs!==null&&heart!==null&&applied!==null&&now-lastTiming>12000&&ch.bufferedAmount<512){
          lastTiming=now;const packet=new ArrayBuffer(16),v=new DataView(packet);
          v.setUint8(0,7);v.setUint32(4,Math.round(readyMs));v.setUint32(8,Math.round(heart*10));v.setUint32(12,Math.round(applied*10));
          try{ch.send(packet);}catch{}
        }
        render();};
      let checkingRoute=false;
      async function updateRoute(){
        if(checkingRoute)return;checkingRoute=true;
        try{
          const stats=await pc.getStats();if(!current())return;
          iceRtt=window.diannowRoute.controlIceRtt?.(pc,stats)??null;
          let pair;
          for(const s of stats.values())if(s.type==='transport'&&s.selectedCandidatePairId){pair=stats.get(s.selectedCandidatePairId);if(pair)break;}
          if(!pair){const nominated=[...stats.values()].filter(s=>s.type==='candidate-pair'&&s.nominated&&s.state==='succeeded');if(nominated.length===1)pair=nominated[0];}
          const a=pair&&stats.get(pair.localCandidateId),b=pair&&stats.get(pair.remoteCandidateId);
          if(a?.candidateType&&b?.candidateType){
            const relay=[a,b].find(c=>c.candidateType==='relay'),protocol=(relay?.relayProtocol||a.protocol||b.protocol||'').toUpperCase();
            remember(Boolean(relay));route=(relay?'中继':'直连')+(protocol?' · '+protocol:'');
          }
          else route='测量中';
          render();
        }catch{if(current()){iceRtt=null;render();}}finally{checkingRoute=false;}
      }
      ch.onopen=()=>{
        if(!current())return;clearTimeout(attemptTimer);opened=performance.now();el('status').textContent='正在等待电脑确认触控板操作';checkWindowsInput();frame(3);render();
        let routeTick=0;updateRoute();
        watch=setInterval(()=>{
          if(!current()||document.hidden)return;
          if(++routeTick%4===0)updateRoute();
          const now=performance.now();
          if(now-(lastReply||opened)>1800&&now-(lastApplied||opened)>1800)window.diannowWifi.warmForReconnect?.(credential);
          // A measured slow path already gets a longer confirmation deadline.
          // Start that confirmation earlier when neither kind of reply arrives.
          const quietLimit=Math.max(3200,4800-(heart??0));
          if(now-(lastReply||opened)>quietLimit||now-(lastApplied||opened)>5200){
            if(!manualProbe)verifyCurrent();
            else if(now-manualProbe.at>=1000)checkWindowsInput();
            return;
          }
          if(now-lastApplied>1800)checkWindowsInput();
          frame(3);
        },1000);
      };
      function retryClosed(){
        if(!opened){retryStage();return;}
        window.diannowWifi.warmForReconnect?.(credential);
        if(retryDirect&&!lastApplied&&!strict)usedRelay=true;
        reconnect(true);
      }
      ch.onclose=()=>{if(current()&&peer===pc)retryClosed();};
      pc.oniceconnectionstatechange=()=>{
        if(!current()||peer!==pc)return;
        clearTimeout(iceGrace);
        if(pc.iceConnectionState==='failed'){retryClosed();return;}
        if(pc.iceConnectionState==='disconnected'){
          if(opened)window.diannowWifi.warmForReconnect?.(credential);
          const lost=performance.now();checkWindowsInput();
          iceGrace=setTimeout(()=>{
            if(current()&&pc.iceConnectionState==='disconnected'&&lastApplied<lost)retryClosed();
          },Math.max(650,Math.min(1900,2*(heart??350)+200)));
        }
      };
      await pc.setLocalDescription(await pc.createOffer());await window.diannowRecovery.gatherPad(pc,needsRelay);if(!current())return;
      const allowReverse=strict||needsRelay&&(attempt==='tcp'||!window.diannowRoute.compatibleRelays?.(servers)?.length);
      const offer=window.diannowRecovery.localOffer(pc,allowReverse);
      const offerHasRelay=/^a=candidate:[^\r\n]+ typ relay\b/im.test(offer.sdp);
      if(!offer.reverse&&(!/^a=candidate:/m.test(offer.sdp)||manualRelay&&!offerHasRelay)){
        if(strict||manualRelay)throw Error(strict?'当前网络尚未找到直连路径':'TCP/TLS 中继未提供可用地址');
        retryStage();return;
      }
      armDeadline(budget);
      offerAbort=typeof AbortController==='function'?new AbortController():null;
      const desc=await window.diannowWifi.padAnswer(credential,{type:'offer',mode:'pad',clientKind:window.diannowMode.clientKind,padProtocol:negotiated?2:1,sdp:offer.sdp,preferences:{directOnly:strict,wifiRelay:!strict&&(needsRelay||offerHasRelay)}},offerAbort?.signal);
      if(!current())return;
      offerAbort=null;
      window.diannowWifi.padVersion(credential,desc.padProtocol||1);
      if(negotiated&&desc.padProtocol!==2){legacyOnly=true;return start(attempt);}
      if(!current())return;
      window.diannowRecovery.watchHandshake(pc,desc,needsRelay||offerHasRelay,armDeadline,
        ()=>current()&&!opened&&ch.readyState!=='open',retryStage,mobile&&!strict);
      await pc.setRemoteDescription(desc);
    }catch(error){
      if(current()){
        el('status').textContent=error.message||'正在重连';
        const delay=window.diannowLid?.defer?.(error);
        if(delay){
          generation++;cleanup();render();
          retry=setTimeout(start,delay);return;
        }
        clearTimeout(attemptTimer);attemptUntil=0;
        retry=setTimeout(()=>start(window.diannowRecovery.nextRoute(attempt)),350);
      }
    }
  }
  function resumeLink(){
    if(stopped||document.hidden||navigator.onLine===false)return;
    if(channel?.readyState==='open'){
      clearTimeout(iceGrace);clearTimeout(manualProbe?.timer);manualProbe=null;
      verifyCurrent(true);
      return;
    }
    // Visibility / online can fire again while the restored offer awaits its
    // answer. Its signalling rejection and existing deadline already retry.
    if(!opened&&attemptUntil>performance.now()&&
       (!peer||!['closed','failed','disconnected'].includes(peer.connectionState)))return;
    reconnect(true);
  }
  document.addEventListener('visibilitychange',()=>{if(document.hidden){gestures.cancel();actions.length=0;releaseInput();}else resumeLink();});
  window.addEventListener('pagehide',()=>{stopped=true;generation++;cleanup();});
  window.addEventListener('pageshow',e=>{if(e.persisted&&stopped){stopped=false;start();}});
  function verifyCurrent(handoff=false){
    if(manualProbe)return;
    if(channel?.readyState!=='open'){start();return;}
    const requested=performance.now(),seq=checkWindowsInput();
    el('status').textContent='正在确认当前操作线路';
    const delay=Math.min(3200,Math.max(handoff?1200:450,2*Math.max(heart??200,applied??200)+250));
    manualProbe={seq,at:requested,timer:setTimeout(()=>{manualProbe=null;if(document.hidden||navigator.onLine===false)return;if(outageAt===null)outageAt=requested;start();},delay)};
  }
  el('retry').onclick=()=>verifyCurrent();
  el('desktop').onclick=()=>window.diannowMode.select('desktop');
  window.addEventListener('diannow-network-change',event=>{
    if(event.detail?.authenticatedAfterOffline!==true){confirmedRelay=null;usedRelay=false;}
    resumeLink();
  });
  if(window.diannowRelease)window.diannowRelease.beforeConnect(()=>start(),()=>!stopped&&!peer&&!attemptUntil);
  else start();
})();
