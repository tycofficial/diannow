/* Gather the next connection's candidates in advance, without a second media stream. */
(() => {
  'use strict';
  let spare=null,epoch=0;
  function create(iceServers,separate){
    const peer=new RTCPeerConnection({iceServers,bundlePolicy:separate?'balanced':'max-bundle'});
    const input=peer.createDataChannel('input',{ordered:true});
    const pointer=peer.createDataChannel('pointer',{ordered:false,maxRetransmits:0});
    const state=peer.createDataChannel('state',{ordered:false,maxRetransmits:0});
    peer.addTransceiver('video',{direction:'recvonly'});
    const audio=peer.addTransceiver('audio',{direction:'sendrecv'}).sender;
    const local=peer.createOffer().then(offer=>peer.setLocalDescription(offer));
    local.catch(()=>{});
    const slot={peer,input,pointer,state,audio,local,separate,at:Date.now(),tracks:[],lastReply:0};
    peer.addEventListener('track',event=>{
      slot.tracks.push(event.track);
      try{if('jitterBufferTarget' in event.receiver)event.receiver.jitterBufferTarget=0;}catch{}
    });
    return slot;
  }
  function stopBeacon(slot){clearInterval(slot.beacon);if(slot.echo)slot.input.removeEventListener('message',slot.echo);}
  function dispose(slot){
    stopBeacon(slot);
    if(slot.input.readyState==='open'){try{slot.input.send('{"type":"disconnect"}');}catch{}}
    slot.peer.close();
  }
  function discard(){
    epoch++;
    if(spare){dispose(spare);spare=null;}
  }
  function healthy(){
    return spare?.peer.connectionState==='connected'&&spare.input.readyState==='open'&&Date.now()-spare.lastReply<7000;
  }
  function take(servers,relay){
    if(spare&&(healthy()||spare.negotiated&&Date.now()-spare.at<18000)&&!['failed','closed','disconnected'].includes(spare.peer.connectionState)){
      const current=spare;spare=null;epoch++;stopBeacon(current);return current;
    }
    discard();return create(servers,true);
  }
  async function prime(getServers,negotiate){
    if(healthy()||spare&&Date.now()-spare.at<18000&&!['failed','closed'].includes(spare.peer.connectionState))return;
    discard();const mark=epoch;
    const config=await getServers();
    if(epoch!==mark||!config?.length)return;
    const slot=create(config,true);spare=slot;
    slot.negotiated=(async()=>{
      await gather(slot,true);
      if(slot.peer.signalingState==='closed')throw Error('standby closed');
      const answer=await negotiate(slot.peer.localDescription);
      if(slot.peer.signalingState==='closed')throw Error('standby closed');
      await slot.peer.setRemoteDescription(answer);
    })();
    slot.echo=event=>{try{if(JSON.parse(event.data).type==='pong')slot.lastReply=Date.now();}catch{}};
    slot.input.addEventListener('message',slot.echo);
    const ping=()=>{if(slot.input.readyState==='open')slot.input.send(JSON.stringify({type:'ping',time:performance.now()}));};
    slot.input.addEventListener('open',()=>{if(spare===slot){ping();slot.beacon=setInterval(ping,2200);}}, {once:true});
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
        if(used.length&&used.every(section=>pattern.test(section))&&!settle)settle=setTimeout(finish,relay?240:50);
      };
      timer=setTimeout(finish,relay?4600:1700);
      pc.addEventListener('icecandidate',check);pc.addEventListener('icegatheringstatechange',check);pc.addEventListener('signalingstatechange',check);check();
    });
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
  window.diannowRecovery={take,prime,gather,discard,healthy,holdStill,clearStill};
  window.addEventListener('pagehide',discard);
  window.addEventListener('offline',discard);
})();
