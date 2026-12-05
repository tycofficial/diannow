/* Gather the next connection's candidates in advance, without a second media stream. */
(() => {
  'use strict';
  let spare=null,epoch=0,preparing=null;
  function create(iceServers,separate=false){
    const peer=new RTCPeerConnection({iceServers,iceTransportPolicy:'all',bundlePolicy:separate?'balanced':'max-bundle'});
    const input=peer.createDataChannel('input',{ordered:true});
    const pointer=peer.createDataChannel('pointer',{ordered:false,maxRetransmits:0});
    const state=peer.createDataChannel('state',{ordered:false,maxRetransmits:0});
    peer.addTransceiver('video',{direction:'recvonly'});
    const audio=peer.addTransceiver('audio',{direction:'sendrecv'}).sender;
    const local=peer.createOffer().then(offer=>peer.setLocalDescription(offer));
    local.catch(()=>{});
    const slot={peer,input,pointer,state,audio,local,separate,at:Date.now(),tracks:[]};
    peer.addEventListener('track',event=>{
      slot.tracks.push(event.track);
      try{if('jitterBufferTarget' in event.receiver)event.receiver.jitterBufferTarget=0;}catch{}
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
    epoch++;preparing=null;
    if(spare){dispose(spare);spare=null;}
  }
  function healthy(){
    return spare?.peer.connectionState==='connected'&&window.diannowInputHealth.ready(spare.input);
  }
  function canTake(routeLost){
    return healthy()||Boolean(routeLost&&spare?.peer.remoteDescription&&
      (Date.now()-spare.at<14000||window.diannowInputHealth.recent(spare.input,10000))&&
      !['failed','closed','disconnected'].includes(spare.peer.connectionState));
  }
  function take(servers,routeLost=false,separate=false){
    if(canTake(routeLost)){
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
  async function gather(slot,relay){
    const pc=slot.peer;
    await slot.local;
    if(pc.iceGatheringState==='complete')return;
    await new Promise(resolve=>{
      let timer,settle;
      const finish=()=>{clearTimeout(timer);clearTimeout(settle);pc.removeEventListener('icecandidate',check);pc.removeEventListener('icegatheringstatechange',check);pc.removeEventListener('signalingstatechange',check);resolve();};
      const pattern=relay?/^a=candidate:[^\r\n]+ typ relay\b/im:/^a=candidate:[^\r\n]+ typ (?:srflx|relay)\b/im;
      const check=()=>{
        if(pc.iceGatheringState==='complete'||pc.signalingState==='closed'){finish();return;}
        const media=(pc.localDescription?.sdp||'').split(/^m=/m).slice(1);
        const used=slot.separate?media.filter((m,i)=>i===0||m.startsWith('application ')):media.slice(0,1);
        if(used.length&&used.every(section=>pattern.test(section))&&!settle)settle=setTimeout(finish,relay?110:40);
      };
      timer=setTimeout(finish,relay?3400:1350);
      pc.addEventListener('icecandidate',check);pc.addEventListener('icegatheringstatechange',check);pc.addEventListener('signalingstatechange',check);check();
    });
  }
  const jitterTargets=new WeakMap();
  function tuneReceiver(peer,inbound,stats,relay){
    if(!Number.isFinite(inbound.jitter))return;
    const receiver=peer.getReceivers().find(r=>r.track?.kind==='video');
    if(!receiver)return;
    const previous=jitterTargets.get(receiver)||0;
    const frameMs=1000/Math.max(24,stats.receivedFps||60);
    const jitterMs=1000*inbound.jitter;
    const late=stats.videoDroppedDelta>0||stats.videoFreezeDelta>0;
    const desired=Math.round(Math.min(relay?35:20,Math.max(0,jitterMs*1.25-2)+(late&&jitterMs>2?frameMs*.35:0)));
    const target=desired>=previous?desired:Math.max(desired,previous-2);
    if(target===previous)return;
    try{
      if('jitterBufferTarget' in receiver)receiver.jitterBufferTarget=target;
      else if('playoutDelayHint' in receiver)receiver.playoutDelayHint=target/1000;
      jitterTargets.set(receiver,target);
    }catch{}
  }
  let still;
  function clearStill(){if(still){still.remove();still=null;}}
  function holdStill(video){
    if(still||!video.videoWidth||video.readyState<2)return;
    try{
      const canvas=document.createElement('canvas');canvas.width=video.videoWidth;canvas.height=video.videoHeight;
      canvas.getContext('2d').drawImage(video,0,0);
      canvas.style.cssText='position:absolute;inset:0;width:100%;height:100%;object-fit:contain;pointer-events:none';
      canvas.setAttribute('aria-hidden','true');video.after(canvas);still=canvas;
    }catch{}
  }
  // Offer/answer exchange here is non-trickle. Do not abandon a candidate
  // merely because a mobile browser is still checking it.
  function watchHandshake(peer,answer,relay,arm,alive,retry){
    const start=performance.now(),budget=relay?8500:6500;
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
  window.diannowRecovery={take,canTake,prime,gather,tuneReceiver,discard,healthy,holdStill,clearStill,watchHandshake};
  window.addEventListener('pagehide',discard);
  window.addEventListener('offline',discard);
})();
