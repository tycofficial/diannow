/* Gather the next connection's candidates in advance, without a second media stream. */
(() => {
  'use strict';
  let spare=null,epoch=0,preparing=null,directPreparation=null;
  const directPathKey='diannow.direct-path-until',directPathLifetime=90000;
  function rememberDirectPath(direct){
    try{
      if(direct)localStorage.setItem(directPathKey,String(Date.now()+directPathLifetime));
      else localStorage.removeItem(directPathKey);
    }catch{}
  }
  function hasRecentDirectPath(){
    try{
      const now=Date.now(),until=Number(localStorage.getItem(directPathKey));
      return until>now&&until<=now+directPathLifetime;
    }catch{return false;}
  }
  function newPeer(iceServers,separate,relayOnly=false){
    return new RTCPeerConnection({iceServers,iceTransportPolicy:relayOnly?'relay':'all',bundlePolicy:separate?'balanced':'max-bundle'});
  }
  function create(iceServers,separate=false,peer=newPeer(iceServers,separate)){
    const input=peer.createDataChannel('input',{ordered:true});
    const pointer=peer.createDataChannel('pointer',{ordered:false,maxRetransmits:0});
    const state=peer.createDataChannel('state',{ordered:false,maxRetransmits:0});
    peer.addTransceiver('video',{direction:'recvonly'});
    const audio=peer.addTransceiver('audio',{direction:'sendrecv'}).sender;
    const camera=peer.addTransceiver('video',{direction:'sendrecv'});
    const local=peer.createOffer().then(offer=>peer.setLocalDescription(offer));
    local.catch(()=>{});
    const slot={peer,input,pointer,state,audio,camera,local,separate,at:Date.now(),tracks:[]};
    peer.addEventListener('track',event=>{
      slot.tracks.push(event.track);
      if(event.track.kind==='video')setReceiverDelay(event.receiver,0);
    });
    return slot;
  }
  function stopBeacon(slot){clearInterval(slot.beacon);}
  function dispose(slot){
    stopBeacon(slot);
    if(slot.input.readyState==='open'){try{slot.input.send('{"type":"disconnect"}');}catch{}}
    slot.peer.close();
  }
  function discard(){
    directPreparation?.finish();
    epoch++;preparing=null;
    if(spare){dispose(spare);spare=null;}
  }
  function prepareDirect(signal,previous){
    if(directPreparation||spare||preparing!==null||signal?.aborted||document.hidden||navigator.onLine===false||
       window.diannowMode?.isPad||typeof RTCPeerConnection!=='function')return;
    const servers=window.diannowRoute.stun;
    const urls=servers.flatMap(s=>s.urls);
    if(!urls.length||urls.some(url=>!/^stuns?:/i.test(url)))return;
    const entry={urls,previous,slot:null,frame:0,work:0,timer:0};
    function cancel(){finish();}
    function onVisibility(){if(document.hidden)finish();}
    function finish(keep=false){
      if(directPreparation!==entry)return null;
      directPreparation=null;cancelAnimationFrame(entry.frame);clearTimeout(entry.work);clearTimeout(entry.timer);
      signal?.removeEventListener('abort',cancel);
      window.removeEventListener('pagehide',cancel);window.removeEventListener('offline',cancel);
      document.removeEventListener('visibilitychange',onVisibility);
      if(!keep&&entry.slot)dispose(entry.slot);
      return keep?entry.slot:null;
    }
    directPreparation=entry;entry.finish=finish;
    signal?.addEventListener('abort',cancel,{once:true});
    window.addEventListener('pagehide',cancel);window.addEventListener('offline',cancel);
    document.addEventListener('visibilitychange',onVisibility);
    entry.timer=setTimeout(cancel,6500);
    entry.frame=requestAnimationFrame(()=>{entry.work=setTimeout(()=>{
      if(directPreparation!==entry||document.hidden||navigator.onLine===false){finish();return;}
      let peer;
      try{peer=newPeer(servers,false);entry.slot=create(servers,false,peer);entry.slot.local.catch(cancel);}
      catch{peer?.close();finish();}
    },0);});
  }
  function afterProof(signal){prepareDirect(signal,null);}
  function prepareReconnect(peer){if(peer)prepareDirect(null,peer);}
  function preparedFor(peer){return Boolean(peer&&directPreparation?.previous===peer);}
  function cancelReconnect(peer){if(preparedFor(peer))directPreparation.finish();}
  function healthy(){
    return spare?.peer.connectionState==='connected'&&window.diannowInputHealth.ready(spare.input);
  }
  function canTake(routeLost){
    return healthy()||Boolean(routeLost&&spare?.peer.remoteDescription&&
      (Date.now()-spare.at<14000||window.diannowInputHealth.recent(spare.input,10000))&&
      !['failed','closed','disconnected'].includes(spare.peer.connectionState));
  }
  function take(servers,routeLost=false,separate=false,previous=null,relayMode=null){
    if(relayMode){discard();return create(servers,false,newPeer(servers,false,relayMode==='only'));}
    if(directPreparation){
      const urls=servers.flatMap(s=>s.urls);
      const entry=directPreparation;
      const sameAttempt=previous?entry.previous===previous:entry.previous===null&&!routeLost;
      const match=sameAttempt&&!separate&&entry.slot&&urls.length===entry.urls.length&&urls.every((url,i)=>url===entry.urls[i]);
      const local=entry.finish(match);if(local)return local;
    }
    if(!previous&&canTake(routeLost)){
      const current=spare;spare=null;epoch++;stopBeacon(current);return current;
    }
    discard();return create(servers,separate);
  }
  async function prime(getServers,negotiate){
    if(preparing!==null||healthy()||spare&&Date.now()-spare.at<18000&&!['failed','closed'].includes(spare.peer.connectionState))return;
    discard();const mark=epoch;preparing=mark;
    let config;
    try{config=await getServers();}finally{if(preparing===mark)preparing=null;}
    if(epoch!==mark||!config?.length)return;
    const slot=create(config,true);spare=slot;
    slot.negotiated=(async()=>{
      await gather(slot,true);
      if(slot.peer.signalingState==='closed')throw Error('standby closed');
      const answer=await negotiate(slot.peer.localDescription,slot.separate);
      if(slot.peer.signalingState==='closed')throw Error('standby closed');
      await slot.peer.setRemoteDescription(answer);
    })();
    const ping=()=>window.diannowInputHealth.probe(slot.input);
    slot.input.addEventListener('open',()=>{if(spare===slot){ping();slot.beacon=setInterval(ping,1800);}}, {once:true});
    try{await slot.negotiated;}catch{if(spare===slot)discard();}
  }
  function candidatePaths(sdp){
    let mapped=false,nativeIPv6=false,relay=false;
    for(const [,protocol,address,type] of sdp.matchAll(/^a=candidate:\S+[ \t]+\d+[ \t]+(UDP|TCP)[ \t]+\d+[ \t]+(\S+)[ \t]+\d+[ \t]+typ[ \t]+(host|srflx|prflx|relay)\b/gim)){
      if(type==='relay'){relay=true;continue;}
      if(protocol.toLowerCase()!=='udp')continue;
      if(type==='srflx'||type==='prflx')mapped=true;
      // A numeric global IPv6 host candidate can cross networks without
      // STUN. Link-local addresses, private IPv6 and mDNS names cannot
      // supply that proof.
      else if (/^[23][a-f\d]{3}:/i.test(address))nativeIPv6=true;
    }
    return {mapped,nativeIPv6,relay};
  }
  function waitForCandidates(pc,{relay,separate=false,retry=false,pad=false}){
    if(pc.iceGatheringState==='complete')return Promise.resolve();
    return new Promise(resolve=>{
      const started=performance.now();
      let timer,settle,settlingForDirect=false;
      const finish=()=>{
        clearTimeout(timer);clearTimeout(settle);
        pc.removeEventListener('icecandidate',check);
        pc.removeEventListener('icegatheringstatechange',check);
        pc.removeEventListener('signalingstatechange',check);
        resolve();
      };
      const check=()=>{
        if(pc.iceGatheringState==='complete'||pc.signalingState==='closed'){finish();return;}
        const sdp=pc.localDescription?.sdp||'';
        const media=sdp.split(/^m=/m).slice(1);
        const used=separate?media.filter((m,i)=>i===0||m.startsWith('application ')):
          media.length?media.slice(0,1):pad?[sdp]:[];
        if(!used.length)return;
        const paths=used.map(candidatePaths);
        const directReady=paths.every(path=>path.mapped||path.nativeIPv6);
        const relayReady=paths.every(path=>path.relay);
        if(directReady&&(!relay||relayReady)){
          if(settlingForDirect)return;
          settlingForDirect=true;clearTimeout(settle);
          // Give the other IP family a short chance to arrive without
          // delaying every connection until all STUN servers answer.
          settle=setTimeout(finish,paths.every(path=>path.mapped)?80:160);
        }else if(relayReady&&!settle){
          // Keep the fallback ready, but let public candidates arrive before
          // framing a non-trickle SDP. This is bounded even on a blocked path.
          const grace=window.diannowRoute?.relayOnly?85:Math.max(85,900-(performance.now()-started));
          settle=setTimeout(finish,relay?grace:85);
        }
      };
      timer=setTimeout(finish,relay||retry?(pad?2600:3400):(pad?1250:1350));
      pc.addEventListener('icecandidate',check);
      pc.addEventListener('icegatheringstatechange',check);
      pc.addEventListener('signalingstatechange',check);
      check();
    });
  }
  async function gather(slot,relay,retry=false){
    await slot.local;
    return waitForCandidates(slot.peer,{relay,separate:slot.separate,retry});
  }
  function gatherPad(pc,relay){
    return waitForCandidates(pc,{relay,pad:true});
  }
  const jitterTargets=new WeakMap();
  function setReceiverDelay(receiver,target){
    try{
      if('jitterBufferTarget' in receiver)receiver.jitterBufferTarget=target;
      else if('playoutDelayHint' in receiver)receiver.playoutDelayHint=target/1000;
      else return;
      jitterTargets.set(receiver,target);
    }catch{}
  }
  function resetReceiverDelay(peer,track){
    if(!track)return;
    const receiver=peer?.getReceivers?.().find(r=>r.track===track);
    if(receiver)setReceiverDelay(receiver,0);
  }
  const audioSamples=new WeakMap();
  function tuneAudioReceiver(peer,track,inbound,camera,relay){
    const receiver=track&&peer?.getReceivers?.().find(item=>item.track===track);
    if(!receiver)return;
    const previous=audioSamples.get(receiver);
    const concealed=inbound?.concealedSamples;
    const received=inbound?.totalSamplesReceived;
    const sameStream=previous?.id===inbound?.id;
    const lost=sameStream&&Number.isFinite(concealed)&&Number.isFinite(previous?.concealed)?concealed-previous.concealed:0;
    const total=sameStream&&Number.isFinite(received)&&Number.isFinite(previous?.received)?received-previous.received:0;
    const jitter=Number.isFinite(inbound?.jitter)?Math.max(0,inbound.jitter*1000):0;
    const late=lost>=480&&total>=4800&&lost/total>.01;
    const floor=camera?(relay===false?24:40):relay?28:12;
    const ceiling=camera?120:80;
    const desired=Math.round(Math.min(ceiling,Math.max(floor,floor/2+jitter*2)+(late?24:0)));
    const current=jitterTargets.get(receiver);
    const target=current===undefined||desired>=current?desired:Math.max(desired,current-4);
    if(target!==current)setReceiverDelay(receiver,target);
    if(inbound)audioSamples.set(receiver,{id:inbound.id,concealed,received});
  }
  function desktopInbound(peer,track,report){
    if(!track)return null;
    const mid=peer.getTransceivers?.().find(t=>t.receiver?.track===track)?.mid;
    const candidates=[...report.values()].filter(item=>
      item.type==='inbound-rtp'&&(item.kind||item.mediaType)==='video'&&
      !/\/(rtx|red|ulpfec|flexfec-03)$/i.test(report.get(item.codecId)?.mimeType||''));
    let unidentified=null,desktop=null;
    for(const item of candidates){
      const id=item.trackIdentifier||report.get(item.trackId)?.trackIdentifier;
      if(id&&id!==track.id||item.mid!=null&&mid!=null&&item.mid!==mid)continue;
      if(id&&id===track.id||mid!=null&&item.mid===mid){
        if(!desktop||(item.lastPacketReceivedTimestamp??0)>(desktop.lastPacketReceivedTimestamp??0))desktop=item;
      }else if(candidates.length===1)unidentified=item;
    }
    return desktop||unidentified;
  }
  function tuneReceiver(peer,track,inbound,stats,relay){
    if(!Number.isFinite(inbound?.jitter))return;
    const receiver=peer.getReceivers().find(r=>r.track===track);
    if(!receiver)return;
    const previous=jitterTargets.get(receiver)||0;
    const frameMs=1000/Math.max(24,stats.receivedFps||60);
    const jitterMs=1000*inbound.jitter;
    const late=stats.videoDroppedDelta>0||stats.videoFreezeDelta>0;
    // Keep healthy direct links at true zero receiver buffering (0 ms for
    // jitter <= 10 ms); only apply a tight 10 ms cushion under severe jitter or drops.
    const desired=relay===true
      ?Math.round(Math.min(25,Math.max(0,jitterMs*1.1-2)+(late&&jitterMs>3?frameMs*.3:0)))
      :Math.round(Math.min(10,Math.max(0,jitterMs-10)+(late&&jitterMs>5?frameMs*.25:0)));
    const decay=relay===true?4:5;
    const target=desired>=previous?desired:Math.max(desired,previous-decay);
    if(target!==previous)setReceiverDelay(receiver,target);
  }
  let still;
  function clearStill(){if(still){still.remove();still=null;}}
  function holdStill(video){
    if(still||!video.videoWidth||!video.videoHeight||video.readyState<2)return;
    try{
      const canvas=document.createElement('canvas');
      const scale=Math.min(1,1920/Math.max(video.videoWidth,video.videoHeight));
      canvas.width=Math.round(video.videoWidth*scale);
      canvas.height=Math.round(video.videoHeight*scale);
      canvas.getContext('2d').drawImage(video,0,0,canvas.width,canvas.height);
      canvas.style.cssText='position:absolute;z-index:1;inset:0;width:100%;height:100%;object-fit:contain;pointer-events:none';
      canvas.setAttribute('aria-hidden','true');video.after(canvas);still=canvas;
    }catch{}
  }
  // Offer/answer exchange here is non-trickle. Do not abandon a candidate
  // merely because a mobile browser is still checking it.
  function watchHandshake(peer,answer,relay,arm,alive,retry,mobile=false){
    const start=performance.now(),budget=mobile?(relay?6500:4200):relay?8500:6500;
    arm(budget);
    let selected=false;
    function onIce(){
      if(selected||!alive()||!['connected','completed'].includes(peer.iceConnectionState))return;
      selected=true;
      const elapsed=performance.now()-start,extra=Math.min(2200,9000-elapsed);
      if(extra>budget-elapsed&&extra>0)arm(extra);
    }
    peer.addEventListener('iceconnectionstatechange',onIce);
    onIce();
    const sdp=answer?.sdp||'';
    if(!/^a=end-of-candidates\s*$/m.test(sdp))return;
    const empty=!/^a=candidate:/m.test(sdp);
    setTimeout(async()=>{
      const checking=()=>alive()&&!selected&&peer.remoteDescription&&
        !['connected','completed'].includes(peer.iceConnectionState);
      if(!checking())return;
      try{
        const report=await peer.getStats(),pairs=[...report.values()].filter(s=>s.type==='candidate-pair');
        if(!checking())return;
        if(peer.iceGatheringState==='complete'&&((empty&&!pairs.length)||(pairs.length&&pairs.every(p=>p.state==='failed'))))retry();
      }catch{/* A browser without pair statistics uses the normal ICE deadline. */}
    },empty?1200:2200);
  }
  window.diannowRecovery={take,canTake,prime,gather,gatherPad,rememberDirectPath,hasRecentDirectPath,desktopInbound,tuneReceiver,tuneAudioReceiver,resetReceiverDelay,discard,healthy,holdStill,clearStill,watchHandshake,afterProof,prepareReconnect,preparedFor,cancelReconnect};
  window.addEventListener('pagehide',()=>{discard();clearStill();});
  window.addEventListener('offline',()=>{rememberDirectPath(false);discard();});
  window.addEventListener('diannow-network-change',event=>{
    if(event.detail?.authenticatedAfterOffline!==true)rememberDirectPath(false);
  });
})();
