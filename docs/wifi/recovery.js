/* Gather the next connection's candidates in advance, without a second media stream. */
(() => {
  'use strict';
  let spare=null,epoch=0,preparing=null,directPreparation=null;
  let emptyUntil=0;
  function nextRoute(attempt){
    if(window.diannowRoute?.directOnly)return 'direct';
    // Mixed still gathers direct candidates. Avoid a redundant STUN-only
    // attempt when that same network just produced an empty description.
    return attempt==='mixed'?'tcp':attempt==='tcp'&&performance.now()>=emptyUntil?'direct':'mixed';
  }
  // Count only separate, previously usable sessions. One ICE failure can
  // trigger several callbacks and must never count as a run of bad links.
  const counted=new WeakSet();
  let mobileDrops=[];
  function afterMobileDrop(peer,relayed,attempt){
    const route=window.diannowRoute;
    if(!peer||route.directOnly||route.relayOnly||!route.mobileLink?.()||counted.has(peer))return null;
    counted.add(peer);
    const now=performance.now();
    mobileDrops=mobileDrops.filter(at=>now-at<90000).slice(-2);
    mobileDrops.push(now);
    if(mobileDrops.length===1)return null;
    if(mobileDrops.length===2)return relayed===true?'direct':'mixed';
    return nextRoute(attempt);
  }
  function clearMobileDrops(){mobileDrops=[];}
  const directPathKey='diannow.direct-path-until',directPathLifetime=90000;
  function rememberDirectPath(direct){
    if(direct)emptyUntil=0;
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
  const gathered=new WeakMap();
  let iceStage='start',iceCount=0;
  function iceDiagnostic(){return {iceStage,iceCount};}
  function compactIceServers(servers,relayOnly,tcp){
    let stun;
    const relays=[],seen=new Set();
    for(const server of servers){
      for(const url of Array.isArray(server.urls)?server.urls:[server.urls]){
        if(typeof url!=='string'||seen.has(url))continue;
        const parts=/^(stun|turn|turns):(?:\[[a-f\d:.]+\]|[a-z\d._~-]+)(?::(\d+))?(?:\?transport=(udp|tcp))?$/i.exec(url);
        if(!parts||parts[2]&&(+parts[2]<1||+parts[2]>65535))continue;
        const kind=parts[1].toLowerCase();
        if(kind==='stun'){
          if(!relayOnly&&!parts[3])stun??={urls:url};
          continue;
        }
        if(tcp&&kind!=='turns'&&parts[3]?.toLowerCase()!=='tcp')continue;
        if(!server.username||!server.credential)continue;
        seen.add(url);
        // Keep the URL attached to its issuing server and credentials.
        relays.push({...server,urls:url});
        if(relays.length===4)break;
      }
      if(relays.length===4)break;
    }
    const direct=stun?[stun]:[];
    return relays.length?relays.map(turn=>[...direct,turn]):!relayOnly&&!tcp&&stun?[direct]:[];
  }
  function newPeer(iceServers,separate=false,relayOnly=false,tcp=relayOnly){
    const config={iceServers,iceTransportPolicy:relayOnly?'relay':'all',bundlePolicy:separate?'balanced':'max-bundle'};
    let peer;
    try{
      peer=new RTCPeerConnection(config);
    }catch(error){
      // Retry rejected URL lists without changing browser transport policy.
      // Never retry a permission denial as a configuration error.
      if(['SyntaxError','TypeError','RangeError','InvalidAccessError','NotSupportedError','OperationError'].includes(error.name)){
        for(const reduced of compactIceServers(iceServers,relayOnly,tcp)){
          try{peer=new RTCPeerConnection({...config,iceServers:reduced});break;}
          catch(next){if(next.name==='NotAllowedError'||next.name==='SecurityError')throw next;}
        }
      }
      if(!peer){iceStage='peer-error';iceCount=0;throw error;}
    }
    const record={events:[],tcp,relayOnly};
    gathered.set(peer,record);
    // Attach before setLocalDescription. Some engines deliver the candidate
    // event before reflecting it in localDescription, including the last one.
    peer.addEventListener('icecandidate',event=>{
      const value=event.candidate;
      if(!value||record.events.length>=128||typeof value.candidate!=='string'||value.candidate.length>1024)return;
      const line=value.candidate;
      if(/[\r\n]/.test(line)||!/^candidate:\S+ 1 (udp|tcp) \d+ \S+ \d+ typ (host|srflx|prflx|relay)\b/i.test(line))return;
      if(relayOnly&&!/ typ relay\b/i.test(line))return;
      record.events.push({line:'a='+line,mid:value.sdpMid,index:value.sdpMLineIndex,ufrag:value.usernameFragment});
    });
    return peer;
  }
  function candidateSdp(peer){
    const sdp=peer.localDescription?.sdp||'',events=gathered.get(peer)?.events;
    if(!events?.length)return sdp;
    const sections=sdp.split(/(?=^m=)/m);
    const start=sections[0].startsWith('m=')?0:1;
    const sessionUfrag=start?/^a=ice-ufrag:(\S+)/m.exec(sections[0])?.[1]:null;
    for(let i=start;i<sections.length;i++){
      const section=sections[i],mid=/^a=mid:(\S+)/m.exec(section)?.[1];
      const ufrag=/^a=ice-ufrag:(\S+)/m.exec(section)?.[1]||sessionUfrag;
      const additions=[];
      const key=line=>line.split(/[ \t]+/,8).join(' ').toLowerCase();
      const existing=new Set((section.match(/^a=candidate:[^\r\n]+/gm)||[]).map(key));
      for(const event of events){
        if(event.mid!=null?event.mid!==mid:event.index!==i-start)continue;
        const id=key(event.line);
        if(event.ufrag&&event.ufrag!==ufrag||existing.has(id))continue;
        existing.add(id);additions.push(event.line);
      }
      if(!additions.length)continue;
      const extra=additions.join('\r\n')+'\r\n';
      sections[i]=/^a=end-of-candidates\b/m.test(section)
        ?section.replace(/^a=end-of-candidates\b/m,()=>extra+'a=end-of-candidates')
        :section.replace(/(?:\r?\n)?$/,()=>'\r\n'+extra);
    }
    return sections.join('');
  }
  function localOffer(peer,allowReverse=false){
    let sdp=candidateSdp(peer);
    const {mapped,nativeIPv6,relay}=candidatePaths(sdp),direct=mapped||nativeIPv6;
    iceCount=Math.min(128,(sdp.match(/^a=candidate:/gm)||[]).length);
    iceStage=relay?(direct?'mixed':'relay'):direct?'routed':iceCount?'local':'empty';
    const route=window.diannowRoute;
    if(direct)emptyUntil=0;
    else if(!iceCount&&!route.relayOnly&&!route.directOnly&&!gathered.get(peer)?.tcp&&/^m=/m.test(sdp)){
      emptyUntil=performance.now()+30000;
      rememberDirectPath(false);
    }
    // A browser without public candidates can still send checks to the
    // host's public endpoint. Keep the peer-reflexive path open on retry.
    if(allowReverse&&!route.relayOnly&&!direct&&!relay&&
       /^m=/m.test(sdp)&&/^a=ice-ufrag:\S+/m.test(sdp)&&/^a=ice-pwd:\S+/m.test(sdp)){
      sdp=sdp.replace(/^a=end-of-candidates[ \t]*(?:\r?\n|$)/gm,'');
      iceStage='reverse';
    }
    return {type:peer.localDescription.type,sdp,reverse:iceStage==='reverse'};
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
      // A returning viewer can isolate SCTP from video on its first direct
      // offer. Keep the ordinary bundled recovery path for failed links.
      const separate=previous===null&&hasRecentDirectPath()&&!window.diannowRoute?.directOnly;
      try{peer=newPeer(servers,separate);entry.slot=create(servers,separate,peer);entry.slot.local.catch(cancel);}
      catch{peer?.close();finish();}
    },0);});
  }
  function afterProof(signal){
    const route=window.diannowRoute;
    if(route.relayOnly||!route.directOnly&&route.mobileLink?.()&&!hasRecentDirectPath())return;
    prepareDirect(signal,null);
  }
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
    if(relayMode){discard();return create(servers,separate,newPeer(servers,separate,relayMode==='only',true));}
    if(directPreparation){
      const urls=servers.flatMap(s=>s.urls);
      const entry=directPreparation;
      const sameAttempt=previous?entry.previous===previous:entry.previous===null&&!routeLost;
      const match=sameAttempt&&entry.slot&&entry.slot.separate===separate&&urls.length===entry.urls.length&&urls.every((url,i)=>url===entry.urls[i]);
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
      const started=performance.now(),record=gathered.get(pc),tcp=record?.tcp;
      let timer,settle,directGrace,settlingForDirect=false;
      const finish=()=>{
        clearTimeout(timer);clearTimeout(settle);clearTimeout(directGrace);
        pc.removeEventListener('icecandidate',check);
        pc.removeEventListener('icegatheringstatechange',check);
        pc.removeEventListener('signalingstatechange',check);
        resolve();
      };
      const check=()=>{
        if(pc.iceGatheringState==='complete'||pc.signalingState==='closed'){finish();return;}
        const sdp=candidateSdp(pc);
        const media=sdp.split(/^m=/m).slice(1);
        const used=separate?media.filter((m,i)=>i===0||m.startsWith('application ')):
          media.length?media.slice(0,1):pad?[sdp]:[];
        if(!used.length)return;
        const paths=used.map(candidatePaths);
        const directReady=paths.every(path=>path.mapped||path.nativeIPv6);
        const relayReady=paths.every(path=>path.relay);
        const forcedRelay=Boolean(record?.relayOnly||window.diannowRoute?.relayOnly);
        if(directReady&&(!relay||relayReady)){
          if(settlingForDirect)return;
          settlingForDirect=true;clearTimeout(settle);
          // Give the other IP family a short chance to arrive without
          // delaying every connection until all STUN servers answer.
          settle=setTimeout(finish,retry&&!relay?260:paths.every(path=>path.mapped)?80:160);
        }else if(directReady&&relay&&!tcp&&!directGrace&&!forcedRelay){
          // A routable direct path and a slow TURN allocation can coexist on
          // mobile and non-mobile links alike, including unknown link types.
          // Let either family and a late relay join this offer, then proceed
          // with the working public candidate. TCP remains the next attempt.
          directGrace=setTimeout(finish,Math.max(300,1100-(performance.now()-started)));
        }else if(relayReady&&!settle){
          // Keep the fallback ready, but let public candidates arrive before
          // framing a non-trickle SDP. This is bounded even on a blocked path.
          const grace=tcp||forcedRelay?85:Math.max(85,900-(performance.now()-started));
          settle=setTimeout(finish,relay?grace:85);
        }
      };
      // A TCP allocation may need DNS, a TCP handshake, TLS and two TURN
      // requests. Do not cut this last fallback off at the UDP deadline.
      timer=setTimeout(finish,tcp?5800:relay||retry?(pad?2600:3400):(pad?1250:1350));
      pc.addEventListener('icecandidate',check);
      pc.addEventListener('icegatheringstatechange',check);
      pc.addEventListener('signalingstatechange',check);
      check();
    });
  }
  async function gather(slot,relay,retry=false){
    iceStage='gathering';iceCount=0;
    try{await slot.local;}catch(error){iceStage='local-error';throw error;}
    return waitForCandidates(slot.peer,{relay,separate:slot.separate,retry});
  }
  function gatherPad(pc,relay){
    iceStage='gathering';iceCount=0;
    return waitForCandidates(pc,{relay,pad:true});
  }
  const jitterTargets=new WeakMap();
  // Pair only the desktop and its sound. Never include the camera receiver.
  const movieReceivers=new WeakSet();
  function createMovieSync(){
    let audio=null,picture=null,base=200,offset=50,lastSize='',lastAt=0;
    const saved=new Map();
    function target(rx,ms){
      if(!saved.has(rx)){
        saved.set(rx,jitterTargets.get(rx)??rx.jitterBufferTarget??Math.round((rx.playoutDelayHint||0)*1000));
        movieReceivers.add(rx);
      }
      if(jitterTargets.get(rx)===ms)return true;
      return setReceiverDelay(rx,ms,true);
    }
    function reset(){
      for(const [rx,prior] of saved){
        movieReceivers.delete(rx);setReceiverDelay(rx,prior,true);
      }
      saved.clear();audio=picture=null;lastSize='';base=200;offset=50;lastAt=0;
    }
    function apply(peer,videoTrack,audioTrack,relay,stats,v,a){
      const receivers=peer?.getReceivers?.()||[];
      const vr=videoTrack&&receivers.find(r=>r.track===videoTrack);
      const ar=audioTrack&&receivers.find(r=>r.track===audioTrack);
      if(!ar||!vr||ar===vr){reset();return null;}
      if(vr!==picture||ar!==audio){
        reset();picture=vr;audio=ar;base=relay?240:200;
      }
      const now=performance.now(), size=stats?.frameWidth+'x'+stats?.frameHeight;
      if(stats&&now-lastAt>=600){
        const late=stats.videoFreezeDelta>0||stats.audioConcealedSamplesDelta>=480;
        const jitter=Math.max(0,Number(v?.jitter)||0,Number(a?.jitter)||0)*1000;
        const wanted=Math.min(370,Math.round((relay?240:200)+Math.max(0,jitter-12)*2+(late?55:0)));
        base=Math.max(wanted,base-6);
        // Use the sender clock if both reports expose it. Otherwise compensate
        // for measured receiver and output latency. Ignore discontinuities.
        const output=Math.min(155,Math.max(stats.audioPlayoutMs||0,(stats.audioBaseLatencyMs||0)+(stats.audioOutputLatencyMs||0)));
        const va=v?.estimatedPlayoutTimestamp,aa=a?.estimatedPlayoutTimestamp;
        let error=null;
        if(Number.isFinite(va)&&Number.isFinite(aa)&&va>0&&aa>0&&Math.abs(va-aa)<350)error=va-aa;
        else if(Number.isFinite(stats.bufferMs)&&Number.isFinite(stats.audioBufferMs)){
          error=stats.audioBufferMs+output-stats.bufferMs-(stats.decodeMs||0);
        }
        if(size===lastSize&&error!==null&&Math.abs(error)>24&&Math.abs(error)<350&&stats.receivedFps>2&&!late){
          offset=Math.round(Math.max(-90,Math.min(155,offset+Math.max(-12,Math.min(12,error*.22)))));
        }
        lastSize=size;lastAt=now;
      }
      const audioMs=base+Math.max(0,-offset),wanted=base+Math.max(0,offset);
      const audioNative=target(ar,audioMs),videoNative=target(vr,wanted);
      // A canvas queues frames AFTER the browser jitter buffer. Only add the
      // missing time. A native target already includes that jitter buffer.
      const received=Number.isFinite(stats?.bufferMs)?Math.max(0,stats.bufferMs):0;
      const videoMs=videoNative?wanted:Math.max(0,Math.round(wanted-received));
      return {audioMs,videoMs,audioNative,videoNative};
    }
    return {apply,reset};
  }
  // WebKit versions without receiver delay controls can keep a small queue
  // of actual video frames. The original player stays live for input and stats.
  function createMoviePicture(video){
    let playing=false,call=null,timer=0,previous=-Infinity,delay=0,shown=null,lastSize='';
    const queue=[],free=[];
    function clear(){
      clearTimeout(timer);timer=0;shown?.remove();shown=null;
      for(const item of queue)item.canvas.width=1;
      queue.length=free.length=0;previous=-Infinity;
    }
    function stop(){
      playing=false;
      if(call!==null){
        if(video.requestVideoFrameCallback)video.cancelVideoFrameCallback?.(call);
        else cancelAnimationFrame(call);
      }
      call=null;clear();lastSize='';
    }
    function release(){
      timer=0;
      if(!playing||document.hidden){stop();return;}
      let next=null;
      const now=performance.now();
      while(queue.length&&queue[0].due<=now+2){
        if(next)free.push(next);
        next=queue.shift().canvas;
      }
      if(next){
        const css=getComputedStyle(video);
        next.style.cssText=video.style.cssText;
        next.style.objectFit=css.objectFit;next.style.objectPosition=css.objectPosition;
        next.id='channelsPicture';next.setAttribute('aria-hidden','true');
        if(shown){shown.replaceWith(next);free.push(shown);}else video.after(next);
        shown=next;
      }
      if(queue.length)timer=setTimeout(release,Math.max(1,queue[0].due-performance.now()));
    }
    function capture(now){
      if(!playing||document.hidden){stop();return;}
      const w=video.videoWidth,h=video.videoHeight;
      if(w&&h&&video.readyState>=2&&now-previous>=48){
        const size=w+'x'+h;
        if(size!==lastSize){clear();lastSize=size;}
        previous=now;
        if(queue.length<12){
          const canvas=free.pop()||document.createElement('canvas');
          const scale=Math.min(1,Math.sqrt(680000/(w*h)));
          const width=Math.max(1,Math.round(w*scale)),height=Math.max(1,Math.round(h*scale));
          if(canvas.width!==width||canvas.height!==height){canvas.width=width;canvas.height=height;}
          try{canvas.getContext('2d',{alpha:false}).drawImage(video,0,0,width,height);}
          catch{stop();return;}
          queue.push({canvas,captured:now,due:now+delay});
          if(!timer)timer=setTimeout(release,delay);
        }
      }
      schedule();
    }
    function schedule(){
      call=video.requestVideoFrameCallback?video.requestVideoFrameCallback(capture):requestAnimationFrame(capture);
    }
    return {start(ms){
      if(!(ms>0)){if(playing)stop();return;}
      if(playing&&ms<delay&&queue.length){
        for(const item of queue)item.due=Math.min(item.due,item.captured+ms);
        clearTimeout(timer);timer=setTimeout(release,Math.max(1,queue[0].due-performance.now()));
      }
      delay=ms;if(!playing){playing=true;schedule();}
    },stop};
  }
  function setReceiverDelay(receiver,target,movie=false){
    if(!movie&&movieReceivers.has(receiver))return false;
    for(const [key,value] of [['jitterBufferTarget',target],['playoutDelayHint',target/1000]]){
      try{if(key in receiver){receiver[key]=value;jitterTargets.set(receiver,target);return true;}}catch{}
    }
    return false;
  }
  function resetReceiverDelay(peer,track){
    if(!track)return;
    const receiver=peer?.getReceivers?.().find(r=>r.track===track);
    if(receiver)setReceiverDelay(receiver,0);
  }
  const audioSamples=new WeakMap();
  function tuneAudioReceiver(peer,track,inbound,camera,relay,stable=false,report=null){
    const receiver=track&&peer?.getReceivers?.().find(item=>item.track===track);
    if(!receiver)return;
    const previous=audioSamples.get(receiver);
    stable=!!stable&&!camera;
    if(stable&&report&&inbound?.transportId){
      const pair=report.get(report.get(inbound.transportId)?.selectedCandidatePairId);
      const types=[report.get(pair?.localCandidateId)?.candidateType,report.get(pair?.remoteCandidateId)?.candidateType];
      if(types.includes('relay'))relay=true;
      else if(types.every(Boolean))relay=false;
    }
    if(stable&&!inbound&&previous?.stable)return;
    const concealed=inbound?.concealedSamples;
    const received=inbound?.totalSamplesReceived;
    const packetsLost=inbound?.packetsLost;
    const delay=inbound?.jitterBufferDelay;
    const emitted=inbound?.jitterBufferEmittedCount;
    const sameStream=!!previous&&!!previous.stable===stable&&previous.id===inbound?.id&&previous.camera===!!camera;
    const lost=sameStream&&Number.isFinite(concealed)&&Number.isFinite(previous?.concealed)?concealed-previous.concealed:0;
    const total=sameStream&&Number.isFinite(received)&&Number.isFinite(previous?.received)?received-previous.received:0;
    const packetLoss=sameStream&&Number.isFinite(packetsLost)&&Number.isFinite(previous?.packetsLost)?packetsLost-previous.packetsLost:0;
    const delayDelta=sameStream&&Number.isFinite(delay)&&Number.isFinite(previous?.delay)?delay-previous.delay:null;
    const emittedDelta=sameStream&&Number.isFinite(emitted)&&Number.isFinite(previous?.emitted)?emitted-previous.emitted:null;
    const bufferedMs=delayDelta!==null&&emittedDelta!==null&&delayDelta>=0&&emittedDelta>0?delayDelta/emittedDelta*1000:null;
    const jitter=Number.isFinite(inbound?.jitter)?Math.max(0,inbound.jitter*1000):0;
    const late=lost>=480&&total>=4800&&lost/total>.01;
    if(stable){
      // Buffer only remote sound. Leave video, camera and control latency alone.
      const base=relay?160:120, current=jitterTargets.get(receiver);
      const gaps=packetLoss>0||lost>=480;
      const penalty=packetLoss>=2||lost>=1440?100:gaps?60:0;
      const desired=Math.min(320,Math.round(base+Math.max(0,jitter-8)*2+penalty));
      const target=!previous?.stable||current===undefined?desired:Math.max(desired,current-6);
      if(target!==current)setReceiverDelay(receiver,target);
      audioSamples.set(receiver,{id:inbound?.id,concealed,received,packetsLost,delay,emitted,camera:false,stable:true});
      return;
    }
    // No extra playout delay just for selecting the camera. Keep protection
    // against actual concealed samples and drain it within a few good reports.
    const floor=camera?(relay===true?22:8):relay?28:12;
    const ceiling=camera?(relay===true?100:72):80;
    const desired=Math.round(Math.min(ceiling,Math.max(floor,floor/2+jitter*(camera?1.5:2))+(late?24:0)));
    const flowing=!Number.isFinite(received)||!Number.isFinite(previous?.received)||total>0;
    const noLoss=sameStream&&Number.isFinite(concealed)&&Number.isFinite(previous?.concealed)&&lost===0&&packetLoss<=0;
    const backlog=!!camera&&noLoss&&flowing&&!late&&Number.isFinite(inbound?.jitter)&&jitter<=12&&bufferedMs!==null&&bufferedMs>150;
    const current=jitterTargets.get(receiver);
    const step=camera&&!late?18:4;
    const target=backlog?floor:!sameStream||current===undefined||desired>=current?desired:Math.max(desired,current-step);
    if(target!==current||backlog)setReceiverDelay(receiver,target);
    if(inbound)audioSamples.set(receiver,{id:inbound.id,concealed,received,packetsLost,delay,emitted,camera:!!camera});
    else audioSamples.delete(receiver);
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
    iceStage='answer';
    const sdp=answer?.sdp||'';
    // Allow a discovered TCP relay pair to finish ICE, DTLS and SCTP over
    // a long path. A missing allocation or silent offer earns no extra time.
    const verifiedTcp=relay&&gathered.get(peer)?.tcp&&candidatePaths(sdp).relay&&candidatePaths(candidateSdp(peer)).relay;
    const start=performance.now(),budget=verifiedTcp?8500:mobile?(relay?6500:4200):relay?8500:6500;
    arm(budget);
    let selected=false,until=budget;
    function allowProgress(extra,max){
      const elapsed=performance.now()-start,deadline=Math.min(elapsed+extra,max);
      if(deadline>until&&deadline>elapsed){until=deadline;arm(deadline-elapsed);}
    }
    function onIce(){
      if(selected||!alive()||!['connected','completed'].includes(peer.iceConnectionState))return;
      selected=true;iceStage='opened';
      if(verifiedTcp)allowProgress(7200,14500);
      else allowProgress(2200,9000);
    }
    peer.addEventListener('iceconnectionstatechange',onIce);
    onIce();
    // On a split TCP fallback one transport can already be exchanging checks
    // while the aggregate browser ICE state is still "checking". Only extend
    // this attempt on actual progress. A silent pair keeps the old deadline.
    if(verifiedTcp&&!selected)setTimeout(async()=>{
      if(!alive()||selected||!peer.remoteDescription)return;
      try{
        const stats=await peer.getStats();
        if(!alive()||selected)return;
        if([...stats.values()].some(s=>s.type==='candidate-pair'&&s.state==='succeeded'))
          allowProgress(5300,12000);
      }catch{}
    },6500);
    if(!/^a=end-of-candidates\s*$/m.test(sdp))return;
    const empty=!/^a=candidate:/m.test(sdp);
    setTimeout(async()=>{
      const checking=()=>alive()&&!selected&&peer.remoteDescription&&
        !['connected','completed'].includes(peer.iceConnectionState);
      if(!checking())return;
      try{
        const report=await peer.getStats(),pairs=[...report.values()].filter(s=>s.type==='candidate-pair');
        if(!checking())return;
        if(peer.iceGatheringState==='complete'&&((empty&&!pairs.length)||(pairs.length&&pairs.every(p=>p.state==='failed')))){iceStage='failed';retry();}
      }catch{/* A browser without pair statistics uses the normal ICE deadline. */}
    },empty?1200:2200);
  }
  function createWindowStallGuard(options={}){
    const maxAttempts=options.maxAttempts??3;
    const cooldownMs=options.cooldownMs??4500;
    const playCooldownMs=options.playCooldownMs??2000;
    const transitionWaitMs=options.transitionWaitMs??2500;
    const interactWaitMs=options.interactWaitMs??2000;
    const sustainedInteractWaitMs=options.sustainedInteractWaitMs??1400;
    const rebindWaitMs=options.rebindWaitMs??4500;
    const pausedRebindWaitMs=options.pausedRebindWaitMs??7000;
    const retryWaitMs=options.retryWaitMs??12000;
    let active=false,enteredAt=0,lastPresentedAt=0,presentedCount=0,lastWidth=0,lastHeight=0;
    let lastInteractionAt=0,firstUnansweredAt=0,unansweredInteractions=0;
    let zeroReceivedStreak=0,zeroDecodedStreak=0,decodeWithoutPresentStreak=0;
    let recoveryAttempts=0,lastRecoveryAt=0,lastPlayResumeAt=0,rebound=false,revealUsed=false;
    function clearEpisode(){
      firstUnansweredAt=0;unansweredInteractions=0;zeroReceivedStreak=0;zeroDecodedStreak=0;decodeWithoutPresentStreak=0;
      recoveryAttempts=0;rebound=false;revealUsed=false;
    }
    function reset(){
      active=false;enteredAt=0;lastPresentedAt=0;presentedCount=0;lastWidth=0;lastHeight=0;
      lastInteractionAt=0;lastRecoveryAt=0;lastPlayResumeAt=0;
      clearEpisode();
    }
    function enter(now,size){
      reset();
      active=true;enteredAt=now;
      lastWidth=size?.width>0?size.width:0;
      lastHeight=size?.height>0?size.height:0;
    }
    function notePresented(now,width=0,height=0){
      if(!active)return;
      const resized=width>0&&height>0&&lastWidth>0&&lastHeight>0&&(width!==lastWidth||height!==lastHeight);
      lastPresentedAt=now;presentedCount++;
      if(width>0&&height>0){lastWidth=width;lastHeight=height;}
      clearEpisode();
      if(resized)enteredAt=now;
    }
    function noteInteraction(now){
      if(!active)return;
      lastInteractionAt=now;
      if(now>lastPresentedAt){
        if(!unansweredInteractions)firstUnansweredAt=now;
        unansweredInteractions++;
      }
    }
    function evaluate(sample){
      if(!active||!sample||sample.playbackBlocked)return {action:'none',reason:'inactive',attempts:recoveryAttempts};
      const now=sample.now;
      const presented=Number.isFinite(sample.presentedDelta)&&sample.presentedDelta>0;
      const received=Number.isFinite(sample.receivedDelta)&&sample.receivedDelta>0;
      const decoded=Number.isFinite(sample.decodedDelta)&&sample.decodedDelta>0;
      const keyFrameArrived=Number.isFinite(sample.keyFramesDelta)&&sample.keyFramesDelta>0;
      if(presented){
        notePresented(now);
        return {action:'none',reason:'presenting',attempts:0};
      }
      // A missing or blocked getStats() must not suppress a negotiated
      // heartbeat watchdog. Require an independent presentation observer.
      const observing=sample.expectHeartbeat===true&&(sample.presentationKnown||sample.frameObserverActive);
      if(received)zeroReceivedStreak=0;
      else if(sample.receivedDelta===0||sample.inboundMissing||observing)zeroReceivedStreak++;
      if(decoded)zeroDecodedStreak=0;
      else if(sample.decodedDelta===0||sample.inboundMissing||observing)zeroDecodedStreak++;
      if(decoded)decodeWithoutPresentStreak++;
      else decodeWithoutPresentStreak=0;
      if(keyFrameArrived&&!rebound&&!recoveryAttempts&&!decodeWithoutPresentStreak)lastRecoveryAt=Math.max(lastRecoveryAt,now);
      const canRebind=!rebound||now-lastRecoveryAt>=retryWaitMs;
      const presentationAge=Math.max(0,now-(lastPresentedAt||enteredAt));
      if(sample.paused){
        if(canRebind&&sample.hasTrack&&presentationAge>=pausedRebindWaitMs){
          rebound=true;lastRecoveryAt=now;lastPlayResumeAt=now;
          return {action:'rebind',reason:'paused-stuck',attempts:recoveryAttempts};
        }
        if(!lastPlayResumeAt||now-lastPlayResumeAt>=playCooldownMs){
          lastPlayResumeAt=now;
          return {action:'play',reason:'video-paused',attempts:recoveryAttempts};
        }
        return {action:'none',reason:'play-cooldown',attempts:recoveryAttempts};
      }
      if(decodeWithoutPresentStreak>=4&&presentationAge>=rebindWaitMs&&(sample.presentationKnown||sample.frameObserverActive)){
        if(decodeWithoutPresentStreak>=6){
          if(canRebind&&sample.hasTrack){
            rebound=true;lastRecoveryAt=now;lastPlayResumeAt=now;
            return {action:'rebind',reason:'renderer-stuck',attempts:recoveryAttempts};
          }
          return {action:'none',reason:'rebind-exhausted',attempts:recoveryAttempts};
        }
        if(!lastPlayResumeAt||now-lastPlayResumeAt>=playCooldownMs){
          lastPlayResumeAt=now;
          return {action:'play',reason:'decoder-active-presentation-stuck',attempts:recoveryAttempts};
        }
        return {action:'none',reason:'play-cooldown',attempts:recoveryAttempts};
      }
      const hasUnansweredInteraction=lastInteractionAt>lastPresentedAt&&unansweredInteractions>0;
      const interactionAge=hasUnansweredInteraction?now-firstUnansweredAt:0;
      const interactionReady=hasUnansweredInteraction&&
        (unansweredInteractions>=2?interactionAge>=sustainedInteractWaitMs:interactionAge>=interactWaitMs);
      const interactionStall=interactionReady&&(zeroReceivedStreak>=2||zeroDecodedStreak>=2||sample.inboundMissing===true);
      const transitionStall=presentedCount===0&&presentationAge>=transitionWaitMs&&
        (zeroReceivedStreak>=2||zeroDecodedStreak>=2||sample.inboundMissing===true);
      const faultSignal=(sample.freezeDelta>0||sample.pliDelta>0||sample.droppedDelta>0);
      const decoderFault=(received&&!decoded)||(faultSignal&&!decoded&&zeroDecodedStreak>=2);
      // An older relay can be intentionally silent on a static page. A new
      // sender promises a heartbeat even if Windows has no fresh pixels.
      const missingStream=sample.inboundMissing===true||sample.expectHeartbeat===true;
      const idleStall=missingStream&&presentationAge>=2900&&zeroReceivedStreak>=2&&
        zeroDecodedStreak>=2&&!received&&!decoded;
      if(!interactionStall&&!transitionStall&&!decoderFault&&!idleStall){
        return {action:'none',reason:'static-idle',attempts:recoveryAttempts};
      }
      if(recoveryAttempts>=maxAttempts){
        if((missingStream||decoderFault)&&now-lastRecoveryAt>=retryWaitMs){
          lastRecoveryAt=now;
          return {action:sample.canWinRefresh?'win-refresh':'keyframe',reason:'still-stalled',attempts:recoveryAttempts};
        }
        return {action:'none',reason:'attempts-exhausted',attempts:recoveryAttempts};
      }
      if(lastRecoveryAt&&now-lastRecoveryAt<cooldownMs){
        return {action:'none',reason:'cooldown',attempts:recoveryAttempts};
      }
      const reason=interactionStall?'interaction-stall':decoderFault?'decoder-fault':transitionStall?'transition-stall':'heartbeat-missing';
      recoveryAttempts++;lastRecoveryAt=now;
      if(sample.canWinRefresh){
        if(recoveryAttempts===1)return {action:'win-refresh',reason,attempts:recoveryAttempts};
        if(recoveryAttempts===2&&(reason==='heartbeat-missing'||(missingStream&&!hasUnansweredInteraction)))return {action:'win-refresh',reason,attempts:recoveryAttempts};
        if(recoveryAttempts===2&&!revealUsed){revealUsed=true;return {action:'win-refresh-reveal',reason,attempts:recoveryAttempts};}
      }
      return {action:'keyframe',reason,attempts:recoveryAttempts};
    }
    return {
      reset,enter,notePresented,noteInteraction,evaluate,
      state:()=>({active,enteredAt,lastPresentedAt,presentedCount,unansweredInteractions,
        zeroReceivedStreak,zeroDecodedStreak,decodeWithoutPresentStreak,recoveryAttempts,rebound,revealUsed})
    };
  }
  window.diannowRecovery={createMovieSync,createMoviePicture,take,canTake,prime,gather,gatherPad,newPeer,localOffer,nextRoute,afterMobileDrop,clearMobileDrops,iceDiagnostic,rememberDirectPath,hasRecentDirectPath,desktopInbound,tuneReceiver,tuneAudioReceiver,resetReceiverDelay,createWindowStallGuard,discard,healthy,holdStill,clearStill,watchHandshake,afterProof,prepareReconnect,preparedFor,cancelReconnect};
  window.addEventListener('pagehide',()=>{discard();clearStill();});
  window.addEventListener('offline',()=>{emptyUntil=0;rememberDirectPath(false);discard();});
  window.addEventListener('diannow-network-change',event=>{
    if(event.detail?.authenticatedAfterOffline!==true){emptyUntil=0;rememberDirectPath(false);}
  });
})();
