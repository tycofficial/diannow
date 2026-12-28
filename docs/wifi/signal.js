/* DIANNOW paired WebRTC negotiation. The relay receives encrypted descriptions. */
(() => {
  'use strict';
  const encoder = new TextEncoder();
  const decoder = new TextDecoder();
  const endpoint = 'wss://0.peerjs.com/peerjs';
  const rotatedHostBuild = 65;
  const previousHostBuild = 94;
  const currentHostBuild = 95;
  const viewerBuild = 118;
  // PeerServer expects a complete session description. The outer session
  // has no active transport. Real ICE and media stay in the paired envelope.
  const signalingSDP = "v=0\r\no=- 1 1 IN IP4 0.0.0.0\r\ns=DIANNOW\r\nt=0 0\r\nm=application 0 UDP/DTLS/SCTP webrtc-datachannel\r\nc=IN IP4 0.0.0.0\r\na=mid:0\r\na=inactive\r\na=sctp-port:5000\r\n";
  const ice = {iceServers:window.diannowRoute.stun,relayAvailable:true};
  const clockOffsetKey = 'diannow.host-clock-offset';
  let clockOffsetMs = 0;
  let clockBaseHostMs = null;
  let clockBasePerfMs = null;
  try {
    const rawOffset = sessionStorage.getItem(clockOffsetKey) ?? localStorage.getItem(clockOffsetKey);
    const savedOffset = rawOffset !== null && rawOffset !== '' ? Number(rawOffset) : NaN;
    if (Number.isFinite(savedOffset)) clockOffsetMs = savedOffset;
  } catch {}
  const hostNow = () => (clockBaseHostMs !== null
    ? Math.round(clockBaseHostMs + (performance.now() - clockBasePerfMs))
    : Date.now() + clockOffsetMs);
  // The host enforces access. This page only reflects authenticated hints and
  // slows down *rejected* offers. A runtime hint alone must not prevent the
  // first offer, which can be needed to prepare the independent display.
  const lid = window.diannowLid = (() => {
    const rejected=new Map([
      ['host-session-locked','locked'],
      ['host-view-unavailable','waiting'],
      ['host-pad-readonly','readonly']
    ]);
    let access='',lastStamp=-Infinity,retryAt=0;
    function observe(next,stamp=hostNow()){
      if(!['locked','waiting','readonly','control'].includes(next)||stamp<lastStamp)return;
      lastStamp=stamp;
      if(next==='control'||next==='readonly'&&!window.diannowMode?.isPad)retryAt=0;
      if(access===next)return;
      access=next;
      window.dispatchEvent?.(new Event('diannow-lid-change'));
    }
    function message(mode=access){
      if(mode==='locked')return '电脑已锁定，请在本机解锁';
      if(mode==='waiting')return '开盖时独立虚拟屏暂不可用，请合盖，网页会自动重试';
      if(mode==='readonly')return window.diannowMode?.isPad?'开盖只读 · 暂不支持触控板':'开盖只读 · 独立虚拟屏';
      return '';
    }
    return {
      observe,message,
      restricted:()=>!!access&&access!=='control',
      readonly:()=>access==='readonly',
      retryIn:()=>Math.max(0,Math.ceil(retryAt-performance.now())),
      rejection(code){
        const mode=rejected.get(code);
        return mode?Object.assign(Error(message(mode)),{lidError:code}):null;
      },
      defer(error){
        const mode=rejected.get(error?.lidError);
        if(!mode)return 0;
        observe(mode);
        const delay=15000;
        retryAt=performance.now()+delay;
        return delay;
      }
    };
  })();
  function updateClockOffset(serverAt) {
    if (!Number.isFinite(serverAt) || serverAt <= 0) return false;
    clockBaseHostMs = serverAt;
    clockBasePerfMs = performance.now();
    const next = Math.round(serverAt - Date.now());
    if (Number.isFinite(next)) {
      clockOffsetMs = next;
      try { sessionStorage.setItem(clockOffsetKey, String(next)); } catch {}
      try { localStorage.setItem(clockOffsetKey, String(next)); } catch {}
    }
    return true;
  }

  function binary(bytes) {
    let result = '';
    for (let i=0;i<bytes.length;i+=8192) result+=String.fromCharCode(...bytes.subarray(i,i+8192));
    return result;
  }
  function encode(bytes) { return btoa(binary(bytes)).replace(/\+/g,'-').replace(/\//g,'_').replace(/=+$/,''); }
  function decode(value) {
    if (typeof value!=='string'||!/^[\w-]+$/.test(value)||value.length>170000) throw Error('配对数据无效');
    return Uint8Array.from(atob(value.replace(/-/g,'+').replace(/_/g,'/')),c=>c.charCodeAt(0));
  }
  function hex(bytes) { return Array.from(bytes,n=>n.toString(16).padStart(2,'0')).join(''); }
  const random = n => crypto.getRandomValues(new Uint8Array(n));
  const aad = (direction,from,to,id) => encoder.encode(['DIANNOW/1',direction,from,to,id].join('|'));
  async function keys(secret) {
    const master=typeof secret==='string'?await crypto.subtle.importKey('raw',decode(secret),{name:'HMAC',hash:'SHA-256'},false,['sign']):secret.key;
    const derive=label=>crypto.subtle.sign('HMAC',master,encoder.encode('DIANNOW/1/'+label));
    const aes=async(label,usage)=>crypto.subtle.importKey('raw',await derive(label),'AES-GCM',false,[usage]);
    return {host:secret.host||'dn24-'+hex(new Uint8Array(await derive('host')).slice(0,16)),
      offer:await aes('offer','encrypt'),answer:await aes('answer','decrypt')};
  }
  // Compression is negotiated per registered, paired host. Old or embedded
  // browsers can always send the existing JSON format without a second offer.
  async function packMediaOffer(bytes){
    if(bytes.byteLength<1800||bytes.byteLength>131072||typeof CompressionStream!=='function')return bytes;
    try{
      const stream=new Blob([bytes]).stream().pipeThrough(new CompressionStream('gzip'));
      const data=new Uint8Array(await new Response(stream).arrayBuffer());
      if(data.byteLength+3>=bytes.byteLength)return bytes;
      const packed=new Uint8Array(3+data.byteLength);
      packed.set([68,90,1]);packed.set(data,3);
      return packed;
    }catch{return bytes;}
  }
  async function answerContents(plaintext){
    let body=new Uint8Array(plaintext);
    if(body[0]===68&&body[1]===90&&body[2]===1){
      const reader=new Blob([body.subarray(3)]).stream().pipeThrough(new DecompressionStream('gzip')).getReader();
      const chunks=[];let length=0;
      for(;;){
        const {value,done}=await reader.read();if(done)break;
        length+=value.byteLength;if(length>160000){await reader.cancel();throw Error('应答过大');}
        chunks.push(value);
      }
      body=new Uint8Array(length);let offset=0;
      for(const chunk of chunks){body.set(chunk,offset);offset+=chunk.byteLength;}
    }
    return JSON.parse(decoder.decode(body));
  }
  function wsUrl(id,token=hex(random(24))) {
    const u=new URL(endpoint);
    u.search=new URLSearchParams({key:'peerjs',id,token,version:'1.5.5'}).toString();
    return u.href;
  }

  let active=null;
  const answerSignals={primaryFrames:0,preparing:0,inboxOpened:0,inboxFrames:0,authenticated:0,redeliveries:0,invalid:0};
  function rememberMediaHost(state,address,reply){
    if(reply.offerGzip===1)state.gzipHosts.add(address);else state.gzipHosts.delete(address);
    if(reply.answerCopy===1)state.copyHosts.add(address);
    if(reply.answerInbox===1)state.inboxHosts.add(address);
    if(reply.answerCopy===1&&typeof reply.offerReplayEpoch==='string'&&/^[0-9a-f]{32}$/.test(reply.offerReplayEpoch)){
      state.offerEpochs.set(address,reply.offerReplayEpoch);
    }else state.offerEpochs.delete(address);
  }
  let prepared=null;
  let padConfig=null;
  const padVersions=new WeakMap();
  function padVersion(secret,advertised){
    if(!secret?.host)return 1;
    const name='diannow.pad.protocol.'+secret.host;
    if(advertised!==undefined){
      const version=advertised===2?2:1;
      padVersions.set(secret,version);
      try{if(version===2)sessionStorage.setItem(name,'2');else sessionStorage.removeItem(name);}catch{}
      return version;
    }
    if(padVersions.has(secret))return padVersions.get(secret);
    try{return sessionStorage.getItem(name)==='2'?2:1;}catch{return 1;}
  }
  const relayCache='diannow.relay-config.1',relayLifetime=300000;
  const storageKeys=new WeakMap();
  function relayStorageKey(secret){
    if(!secret?.key||!secret.host)return null;
    if(!storageKeys.has(secret)){
      const purpose=encoder.encode('DIANNOW/relay-cache/1/'+secret.host+'/'+(secret.handle||''));
      storageKeys.set(secret,crypto.subtle.sign('HMAC',secret.key,purpose)
        .then(raw=>crypto.subtle.importKey('raw',raw,'AES-GCM',false,['encrypt','decrypt'])));
    }
    return storageKeys.get(secret);
  }
  async function savedRelay(secret){
    const value=JSON.parse(sessionStorage.getItem(relayCache)||localStorage.getItem(relayCache)||'null');
    if(!value)return null;
    if(value.until<=Date.now()||value.until>Date.now()+relayLifetime){sessionStorage.removeItem(relayCache);localStorage.removeItem(relayCache);return null;}
    const key=await relayStorageKey(secret);
    if(!key)return null;
    const plain=await crypto.subtle.decrypt({name:'AES-GCM',iv:decode(value.iv)},key,decode(value.box));
    const entry=JSON.parse(decoder.decode(plain));
    return entry.until===value.until&&Array.isArray(entry.config?.iceServers)?entry.config:null;
  }
  async function saveRelay(secret,config){
    const key=await relayStorageKey(secret);
    if(!key||!config?.relayAvailable||!Array.isArray(config.iceServers))return;
    const until=Date.now()+relayLifetime,iv=random(12);
    const box=await crypto.subtle.encrypt({name:'AES-GCM',iv},key,encoder.encode(JSON.stringify({until,config})));
    const envelope=JSON.stringify({until,iv:encode(iv),box:encode(new Uint8Array(box))});
    sessionStorage.setItem(relayCache,envelope);
    localStorage.setItem(relayCache,envelope);
  }
  function discoverConfig(state,offer){
    const {secret,mediaRoute}=state;
    if(!secret.authEpoch||!secret.handle?.startsWith('d-')||state.routeLookup||state.configLookup||
       mediaRoute&&state.routeExpiry>performance.now())return exchange(state,offer,'ice-config');
    // The signed configuration also identifies the media registration.
    // Share this lookup with a concurrent offer, including a cached ICE start.
    const discover=(async()=>{
      await state.ready;
      const {host}=await state.keyset;
      const controller=typeof AbortController==='function'?new AbortController():null;
      const hooks={signal:controller?.signal};
      async function ask(address){
        const config=await exchange(state,offer,'ice-config',address,12000,hooks);
        if(!Number.isInteger(config.build)){
          // Older hosts authenticate the active build and answer-copy
          // registration separately. Keep their original runtime check.
          await exchange(state,{type:'runtime-query'},'runtime',address,2500,hooks);
        }else{
          if(config.build<rotatedHostBuild)throw Error('电脑尚未加载当前设备授权');
          rememberMediaHost(state,address,config);
        }
        return {address,config};
      }
      try{return await rotatedHost(host,ask);}
      finally{controller?.abort();}
    })();
    const lookup=discover.then(({address})=>{
      if(!state.closed&&state.mediaRoute===mediaRoute)cacheRoute(state,address);
      return address;
    }).finally(()=>{if(state.configLookup===lookup)state.configLookup=null;});
    lookup.catch(()=>{});
    state.configLookup=lookup;
    return discover.then(result=>result.config);
  }
  function iceConfig(state,kind,onFresh){
    // Start signaling immediately. A recent config lets ICE gather during the WebSocket handshake.
    const fresh=discoverConfig(state,{type:kind,directOnly:window.diannowRoute.directOnly});
    fresh.then(config=>{onFresh(config);return saveRelay(state.secret,config);}).catch(()=>{});
    return savedRelay(state.secret).catch(()=>null).then(local=>local||fresh);
  }
  function idleClose(state) {
    if(state.closed)return;
    clearTimeout(state.idleTimer);
    state.idleTimer=setTimeout(()=>{if(!state.pending.size)state.close();},90000);
  }
  function open(secret) {
    if(secret&&active&&!active.closed&&active.secret===null&&
       (active.socket?.readyState<=WebSocket.OPEN||active.recovering())){
      // Only the anonymous signaling registration ran in parallel with
      // directory validation. Bind the fresh key after the access check.
      clearTimeout(active.idleTimer);
      active.secret=secret;active.keyset=keys(secret);active.keyset.catch(()=>{});
      return active;
    }
    if(active&&active.secret===secret&&(active.socket?.readyState<=WebSocket.OPEN||active.recovering())){
      clearTimeout(active.idleTimer);return active;
    }
    // The bootstrap public key and the remembered device share the same ECDH key.
    // Keep the already registered WebSocket when this specific device is enrolled.
    if(active?.socket.readyState===WebSocket.OPEN&&Array.from(active.pending.values()).every(p=>p.expect==='access')&&active.secret.host===secret.host&&
       active.secret.key===secret.key&&active.secret.handle?.startsWith('r-')&&secret.handle?.startsWith('d-')){
      clearTimeout(active.idleTimer);active.secret=secret;return active;
    }
    if(active)active.close();
    const id='dn-ipad-'+hex(random(16));
    const token=hex(random(24));
    const pending=new Map();
    let resolveOpen,rejectOpen,registered=false,heartbeat,timeout,dialStarted=0;
    let socket,retryTimer,recoverUntil=0,retriedStartup=false;
    const keyset=secret?keys(secret):null;keyset?.catch(()=>{});
    function settleClose(){
      if(state.closed)return;
      state.closed=true;
      clearTimeout(timeout);clearTimeout(retryTimer);clearInterval(heartbeat);clearTimeout(state.idleTimer);
      const error=Error(registered?'配对信令已断开，请重新连接':'无法连接配对信令，请检查网络');
      rejectOpen(error);for(const entry of pending.values())entry.reject(error);pending.clear();
      if(active===state)active=null;
    }
    function close(){settleClose();try{socket?.close();}catch{}}
    const state={id,get socket(){return socket;},secret,ready:null,keyset,pending,close,closed:false,
      recovering:()=>recoverUntil!==0||retriedStartup&&!registered,copyHosts:new Set(),inboxHosts:new Set(),offerEpochs:new Map(),gzipHosts:new Set()};
    function awaitRegistration(){
      state.ready=new Promise((resolve,reject)=>{resolveOpen=resolve;rejectOpen=reject;});
      state.ready.catch(()=>{});
    }
    function resume(current){
      if(state.closed||socket!==current)return;
      clearTimeout(timeout);clearInterval(heartbeat);
      // A transient close before OPEN has no pending exchange to replay.
      // Retain the original registration promise for one bounded redial.
      if(!registered&&!retriedStartup&&navigator.onLine!==false){
        retriedStartup=true;retryTimer=setTimeout(dial,200);return;
      }
      const useful=Array.from(pending.values()).some(entry=>entry.retryReply);
      if(!registered||!useful||navigator.onLine===false){close();return;}
      if(!recoverUntil){
        recoverUntil=performance.now()+4300;
        awaitRegistration();
      }
      if(performance.now()>=recoverUntil){close();return;}
      clearTimeout(retryTimer);
      retryTimer=setTimeout(dial,200);
    }
    function dial(){
      if(state.closed)return;
      if(recoverUntil&&performance.now()>=recoverUntil){close();return;}
      let current;
      try{current=new WebSocket(wsUrl(id,token));}catch{close();return;}
      socket=current;dialStarted=performance.now();
      current.onmessage=(event,viaInbox=false)=>{if(socket===current)return receive(event,viaInbox);};
      current.onerror=()=>{try{current.close();}catch{resume(current);}};
      current.onclose=()=>resume(current);
      timeout=setTimeout(()=>{
        if(socket!==current)return;
        if(recoverUntil){try{current.close();}catch{}resume(current);}
        else close();
      },recoverUntil?Math.max(100,recoverUntil-performance.now()):10000);
    }
    active=state;
    async function receive(event,viaInbox=false){
      if(state.closed)return;
      let m;
      try { m=JSON.parse(event.data); } catch { return; }
      if(m.type==='EXPIRE'||m.type==='LEAVE'){
        const req=pending.get(m.payload?.connectionId);
        if(req&&req.host===m.src){
          if(state.routeAddress===m.src)state.routeExpiry=0;
          req.reject(Error('线路未注册'));
        }
        return;
      }
      if(m.type==='OPEN'){
        const resumed=Boolean(recoverUntil);
        recoverUntil=0;
        registered=true;state.registrationMs=performance.now()-dialStarted;clearTimeout(timeout);resolveOpen();
        clearInterval(heartbeat);
        heartbeat=setInterval(()=>{if(socket.readyState===WebSocket.OPEN)socket.send('{"type":"HEARTBEAT"}')},5000);
        if(resumed){for(const entry of pending.values())entry.retryReply?.();}
        return;
      }
      if(m.type==='ERROR'||m.type==='ID-TAKEN'||m.type==='INVALID-KEY'){
        if(m.type==='ID-TAKEN'&&recoverUntil){const current=socket;try{current.close();}catch{}resume(current);}
        else close();
        return;
      }
      if(m.type!=='ANSWER')return;
      const req=m.payload?.connectionId,entry=pending.get(req);
      if(!entry||m.src!==entry.host)return;
      if(entry.expect==='answer')answerSignals[viaInbox?'inboxFrames':'primaryFrames']++;
      try{
        const packet=m.payload.metadata, k=await state.keyset;
        if(packet?.v!==1||typeof packet.box!=='string')return;
        const plain=await crypto.subtle.decrypt({name:'AES-GCM',iv:decode(packet.iv),additionalData:aad('ANSWER',entry.identity,id,req)},k.answer,decode(packet.box));
        const value=await answerContents(plain);if(state.closed||state.pending.get(req)!==entry)return;
        if(value.value?.type==='clock-sync'&&Number.isFinite(value.value.serverAt)){
          if(updateClockOffset(value.value.serverAt)&&entry.onClockSync){entry.onClockSync();return;}
          entry.reject(Error('设备时间偏差过大，正在同步时间重试'));return;
        }
        if(!Number.isFinite(value.at)||Math.abs(hostNow()-value.at)>120000)return;
        if(clockBaseHostMs===null||value.at>clockBaseHostMs)updateClockOffset(value.at);
        if(entry.expect==='answer'&&value.error==='host-in-light-sleep'){
          try{window.diannowQuiet?.receive?.(value.power||{mode:'light_sleep'});}catch{}
          entry.reject(Error('电脑正在轻休眠，请选择唤醒远控'));return;
        }
        const paired=state.secret.handle?.startsWith('d-')===true;
        if(paired&&entry.expect==='answer'&&value.error){
          const denied=lid.rejection(value.error);
          if(denied){entry.reject(denied);return;}
        }
        if(value.error){entry.reject(Error('电脑端暂时无法建立视频连接，请稍后重试'));return;}
        if(entry.expect==='power-state'&&value.value?.type==='power-state'){
          if(paired)lid.observe(value.value.state?.lidAccess,value.at);
          entry.resolve(value.value);return;
        }
        if(entry.expect==='answer'&&!viaInbox&&value.value?.type==='offer-missing'){
          entry.redeliver?.(value.value);return;
        }
        if(entry.expect==='answer'&&!viaInbox&&value.value?.type==='offer-epoch-expired'){
          entry.expireEpoch?.(value.value);return;
        }
        if(entry.expect==='answer'&&!viaInbox&&value.value?.type==='answer-preparing'){
          if(value.at<=(entry.preparingStamp??-Infinity))return;
          entry.preparingStamp=value.at;entry.preparingAt=performance.now();
          answerSignals.preparing++;
          if(entry.onPreparing?.())entry.graceApplied=true;
          return;
        }
        if(entry.expect==='ice-config'&&value.value?.type==='ice-config'&&Array.isArray(value.value.iceServers)){
          if(paired)lid.observe(value.value.lidAccess,value.at);
          entry.resolve(value.value);
        }
        if(entry.expect==='registration'&&value.value?.type==='runtime'&&value.value.build>=41){
          if(paired)lid.observe(value.value.lidAccess,value.at);
          entry.resolve(value.value);
        }
        if(entry.expect==='runtime'&&value.value?.type==='runtime'&&value.value.build>=41){
          if(state.secret.authEpoch&&value.value.build<rotatedHostBuild){entry.reject(Error('电脑尚未加载当前设备授权'));return;}
          if(paired)lid.observe(value.value.lidAccess,value.at);
          rememberMediaHost(state,entry.host,value.value);
          entry.resolve(entry.host);
        }
        if(entry.expect==='answer'&&value.value?.type==='answer'&&typeof value.value.sdp==='string'){
          answerSignals.authenticated++;entry.resolve(value.value);
        }
        if(entry.expect==='enrolled'&&value.value?.type==='enrolled')entry.resolve(value.value);
        if(entry.expect==='access'&&value.value?.type==='access')entry.resolve(value.value);
      }catch{if(entry.expect==='answer')answerSignals.invalid++;}
    }
    state.receive=receive;
    awaitRegistration();dial();
    return state;
  }
  async function exchange(state,offer,expect='answer',destination,timeoutMs,hooks={}) {
    const sender=state.secret;
    const cancel=hooks.signal;
    if(cancel?.aborted)throw cancel.reason;
    await state.ready;const k=await state.keyset;
    if(state.closed)throw Error('配对信令已断开，请重新连接');
    if(!destination&&['offer','ice-config','pad-config'].includes(offer.type))destination=await runtimeDestination(state,k.host);
    const id='mc_'+hex(random(16)),iv=random(12);
    const canCopy=offer.type==='offer'&&sender.handle?.startsWith('d-')&&state.copyHosts.has(destination);
    const inbox=canCopy&&state.inboxHosts.has(destination)?'dn-answer-'+hex(random(16)):null;
    const epoch=canCopy&&state.offerEpochs.get(destination);
    let value=offer.type==='offer'&&typeof DecompressionStream==='function'?{...offer,acceptGzip:true}:offer;
    if(sender.handle?.startsWith('d-')&&['runtime-query','ice-config','pad-config','offer'].includes(offer.type)){
      // These bounded fields are inside the authenticated envelope. No raw
      // candidates, IPs, peer IDs or user-agent strings enter diagnostics.
      const diagnostic=window.diannowRecovery?.iceDiagnostic?.();
      value={...value,clientKind:value.clientKind||window.diannowMode?.clientKind,
        iceStage:diagnostic?.iceStage,iceCount:diagnostic?.iceCount};
    }
    if(canCopy)value={...value,answerCopy:1};
    if(inbox)value.answerInbox=inbox;
    // A prior host revision cannot accidentally accept a request for this registration.
    if(epoch){value.type='epoch-offer';value.offerReplayEpoch=epoch;}
    const raw=encoder.encode(JSON.stringify({at:hostNow(),value}));
    const body=epoch&&state.gzipHosts.has(destination)?await packMediaOffer(raw):raw;
    if(cancel?.aborted)throw cancel.reason;
    const box=await crypto.subtle.encrypt({name:'AES-GCM',iv,additionalData:aad('OFFER',state.id,k.host,id)},k.offer,body);
    const fingerprint=canCopy?encode(new Uint8Array(await crypto.subtle.digest('SHA-256',box))):null;
    if(cancel?.aborted)throw cancel.reason;
    if(state.closed||state.socket.readyState!==WebSocket.OPEN)throw Error('配对信令已断开，请重新连接');
    const frame=JSON.stringify({type:'OFFER',dst:destination||k.host,payload:{type:'media',browser:'DIANNOW',connectionId:id,
      sdp:{type:'offer',sdp:signalingSDP},metadata:{v:1,key:sender.handle,pub:sender.pub,iv:encode(iv),box:encode(new Uint8Array(box))}}});
    if(expect==='answer-copy'){
      // Replies use the original request's ciphertext, id and listener.
      const original=state.pending.get(offer.original);
      if(original){state.socket.send(frame);if(offer.checkMissing)original.checkedMissing=true;}
      return;
    }
    return new Promise((resolve,reject)=>{
      const checks=[],sentAt=performance.now();
      let receiver,registeredInbox=false,latePrimarySent=false;
      const finish=(fn,value)=>{
        clearTimeout(timer);for(const check of checks)clearTimeout(check);
        cancel?.removeEventListener('abort',abort);
        state.pending.delete(id);if(receiver)try{receiver.close();}catch{}
        if(expect==='answer'&&fn===reject&&!cancel?.aborted){state.mediaRoute=null;state.routeExpiry=0;}fn(value);
      };
      const timer=setTimeout(()=>finish(reject,Error('电脑未应答，请检查电脑端和网络连接')),timeoutMs??(expect==='runtime'?3500:24000));
      const abort=()=>finish(reject,cancel.reason);
      cancel?.addEventListener('abort',abort,{once:true});
      const entry={host:destination||k.host,identity:k.host,expect,onPreparing:canCopy?hooks.onAnswerPreparing:null,
        onClockSync:hooks._clockSynced||hooks.noResubmit?null:()=>finish(resolve,exchange(state,offer,expect,destination,timeoutMs,{...hooks,_clockSynced:true})),
        resolve:v=>{
        if(['runtime','access','ice-config'].includes(expect)){
          const elapsed=performance.now()-sentAt;
          state.setupRtt=Math.max(state.setupRtt||0,elapsed);
        }
        finish(resolve,v);
      },reject:e=>finish(reject,e)};
      state.pending.set(id,entry);
      const sameRegistration=()=>active===state&&!state.closed&&state.secret===sender&&state.pending.get(id)===entry&&state.socket.readyState===WebSocket.OPEN;
      const retireOffer=()=>{
        if(!sameRegistration())return;
        if(state.offerEpochs.get(destination)===epoch)state.offerEpochs.delete(destination);
        entry.reject(Error('电脑信令已重新上线，正在重新查找电脑'));
      };
      if(epoch){
        entry.expireEpoch=proof=>{
          if(proof.offerReplayEpoch===epoch&&proof.fingerprint===fingerprint)retireOffer();
        };
      }
      if(epoch&&frame.length<=170000&&Array.from(state.pending.values()).filter(p=>p.redeliver).length<4){
        entry.redeliver=proof=>{
          if(!entry.checkedMissing||entry.preparingAt!==undefined||proof.offerReplayEpoch!==epoch||proof.fingerprint!==fingerprint||
             state.offerEpochs.get(destination)!==epoch||!sameRegistration()||performance.now()-sentAt>6500)return;
          entry.redeliver=null;state.socket.send(frame);answerSignals.redeliveries++;
          entry.retriedAt=performance.now();
        };
      }
      try{
        state.socket.send(frame);
        if(expect==='answer'){
          answerSignals.offerBytes=frame.length;
          answerSignals.offerCompressed=Number(body!==raw);
          answerSignals.sendQueueBytes=state.socket.bufferedAmount||0;
        }
        hooks.onSent?.();
        if(['runtime','ice-config','access','registration'].includes(expect)){
          entry.retryReply=()=>{if(sameRegistration())state.socket.send(frame);};
        }
        if(canCopy){
          const ask=(viaInbox=false)=>{
            const original=state.pending.get(id);if(!original)return;
            // Keep the first loss probe, but never burst more copies immediately
            // behind a verified redelivery. Preserve the regular late recovery.
            if(original.retriedAt!==undefined&&original.preparingAt===undefined&&performance.now()-original.retriedAt<950)return;
            const query={type:'answer-copy',original:id,fingerprint,viaInbox};
            if(!viaInbox&&original.redeliver&&original.preparingAt===undefined&&performance.now()-sentAt<=6500){
              query.checkMissing=true;query.offerReplayEpoch=epoch;
            }
            exchange(state,query,'answer-copy',destination).catch(()=>{});
          };
          // An inbox can return a finished answer only. The primary can also
          // report that this exact offer is still being prepared.
          const askLatePrimary=()=>{
            const entry=state.pending.get(id);
            if(!registeredInbox||latePrimarySent||!entry?.onPreparing||entry.graceApplied)return;
            latePrimarySent=true;ask();
          };
          entry.retryReply=()=>ask();
          // Keep the existing request budget. On long round trips, ask for the
          // authenticated progress / copy early enough to precede a direct inbox.
          const directInbox=inbox&&!offer.separateControl&&!/\btyp relay\b/.test(offer.sdp);
          const rttBudget=directInbox?1.35*(state.setupRtt||0):0;
          const copyAt=Math.max(250,Math.min(1000,2400-rttBudget));
          if(inbox&&hooks.onAnswerPreparing)checks.push(setTimeout(askLatePrimary,6550));
          for(const ms of [copyAt,2600,4900,6800,8200])checks.push(setTimeout(()=>{
            // A legacy host that took over this address cannot decode an epoch
            // offer. If even the first proof request stayed silent, identify it
            // with a fresh authenticated query instead of waiting for timeout.
            const original=state.pending.get(id);
            if(ms===2600&&original?.redeliver&&original.checkedMissing&&original.preparingAt===undefined){
              exchange(state,{type:'runtime-query'},'registration',destination,2200).then(reply=>{
                if(original.preparingAt!==undefined||!original.redeliver)return;
                const changed=typeof reply.offerReplayEpoch==='string'&&/^[0-9a-f]{32}$/.test(reply.offerReplayEpoch)&&reply.offerReplayEpoch!==epoch;
                const legacy=Number.isInteger(reply.build)&&reply.build>=41&&reply.build<50&&reply.offerReplayEpoch===undefined;
                if(changed&&reply.answerAcrossRegistration!==1||legacy)retireOffer();
              }).catch(()=>{});
            }
            if(ms===6800)askLatePrimary();
            ask(registeredInbox&&ms!==4900);
          },ms));
          const openInbox=()=>{
            const entry=state.pending.get(id);
            if(receiver||state.closed||!entry)return;
            const remaining=2500-(performance.now()-(entry.preparingAt??-Infinity));
            if(remaining>0){
              checks.push(setTimeout(openInbox,Math.min(2600,Math.ceil(remaining)+40)));
              return;
            }
            try{receiver=new WebSocket(wsUrl(inbox));}catch{return;}
            receiver.onclose=()=>{registeredInbox=false;};
            receiver.onmessage=event=>{
              if(!state.pending.has(id))return;
              let m;try{m=JSON.parse(event.data);}catch{return;}
              if(m.type==='OPEN'&&!registeredInbox){
                registeredInbox=true;answerSignals.inboxOpened++;ask(true);
              }else if(m.type==='ANSWER'&&m.src===destination&&m.payload?.connectionId===id){
                state.receive(event,true);
              }
            };
          };
          if(inbox){
            // Give the original authenticated copy probe one measured round trip.
            // A slow socket registration can overlap this wait only on direct offers.
            const direct=state.setupRtt>0&&state.registrationMs>0?
              Math.min(2400,Math.max(1400,2400-state.registrationMs/2,copyAt+rttBudget)):2400;
            const first=directInbox?direct:3900;
            for(const ms of [first,5600,7350])checks.push(setTimeout(openInbox,ms));
          }
        }
      }catch(e){finish(reject,e);}
    });
  }
  function cacheRoute(state,address){
    state.routeAddress=address;
    state.mediaRoute=Promise.resolve(address);
    state.routeExpiry=performance.now()+12000;
  }
  function runtimeDestination(state,host,minValidity=0){
    const now=performance.now(),cached=state.mediaRoute;
    if(cached&&state.routeExpiry-now>minValidity)return cached;
    if(state.routeLookup)return state.routeLookup;
    const ask=address=>exchange(state,{type:'runtime-query'},'runtime',address,2500);
    const probe=()=>state.secret.authEpoch?rotatedHost(host,ask):legacyMediaHost(host,ask);
    // A ready direct or cached offer must not queue behind a slow credential
    // issuer. Let a runtime probe win while keeping the late TURN reply.
    const query=state.configLookup?withBackup(state.configLookup,probe,750):probe();
    // Keep the current route usable during a speculative refresh. Repeat
    // only the read-only lookup. A media offer is submitted exactly once.
    const lookup=query.then(address=>{
      if(!state.closed&&state.mediaRoute===cached)cacheRoute(state,address);
      return state.mediaRoute&&state.routeExpiry>performance.now()?state.mediaRoute:address;
    },()=>host).finally(()=>{if(state.routeLookup===lookup)state.routeLookup=null;});
    state.routeLookup=lookup;
    return lookup;
  }
  function legacyMediaHost(host,ask){
    let legacy;
    const older=()=>legacy||=withBackup(ask(host+'-media64'),
      ()=>Promise.any([host,host+'-media63',host+'-media62',host+'-media61',host+'-media60',host+'-media59',host+'-media58',host+'-media57',host+'-media56',host+'-media55',host+'-media54',host+'-media51',host+'-media41'].map(ask)),350);
    // Start a read-only fallback while preserving priority for the new host.
    const timer=setTimeout(()=>older().catch(()=>{}),400);
    return ask(host+'-media65').catch(older).finally(()=>clearTimeout(timer));
  }
  function withBackup(first,runBackup,delay){
    // A delayed original reply can still win after the alternate has started.
    let start,timer,settled=false;
    const second=new Promise((resolve,reject)=>{
      let started=false;
      start=()=>{
        if(started||settled)return;
        started=true;clearTimeout(timer);Promise.resolve().then(runBackup).then(resolve,reject);
      };
      timer=setTimeout(start,delay);
    });
    first.catch(start);
    return Promise.any([first,second]).catch(error=>{throw error.errors[0];})
      .finally(()=>{settled=true;clearTimeout(timer);});
  }
  function rotatedHost(host,ask){
    // Prefer the canonical primary first, then the current and prior rolling
    // handover slots, and finally the legacy rotated fallback.
    const current=host+'-media'+currentHostBuild;
    const previous=host+'-media'+previousHostBuild;
    return withBackup(ask(host),
      ()=>withBackup(ask(current),
        ()=>withBackup(ask(previous),()=>ask(host+'-media'+rotatedHostBuild),350),350),350);
  }
  async function browserStatus(state,request,device){
    const canonical=request.host,rolling=canonical+'-media41';
    if(request.authEpoch){
      const ask=address=>exchange(state,{type:'request-access',device},'access',address,4200).then(value=>({address,value}));
      return rotatedHost(canonical,ask);
    }
    const first=request.accessTarget===rolling?rolling:canonical,other=first===canonical?rolling:canonical;
    const ask=async address=>({address,value:await exchange(state,{type:'request-access',device},'access',address,4000)});
    // Stay on the same password authority for slow packets and rate limits.
    // Try the other process only if both idempotent status requests fail.
    const read=address=>withBackup(ask(address),()=>ask(address),900);
    let reply;
    try{reply=await read(first);}
    catch(error){if(state.closed)throw error;reply=await read(other);}
    if(request.passwordUpgrade&&reply.value.approved===false&&!reply.value.challenge&&!reply.value.retryAfter){
      try{return await ask(canonical+'-login');}catch(error){if(state.closed)throw error;}
      if(reply.address!==rolling){
        try{return await ask(rolling);}catch(error){if(state.closed)throw error;}
      }
    }
    return reply;
  }
  function retireTransport(){
    prepared=null;padConfig=null;
    active?.close();
  }
  let sawOffline=false;
  window.addEventListener('offline',()=>{sawOffline=true;retireTransport();});
  function authenticatedAfterOffline(reason){
    return reason==='online'&&sawOffline&&active?.setupRtt!==undefined&&!active.closed&&active.socket.readyState===WebSocket.OPEN;
  }
  window.addEventListener('diannow-network-change',event=>{
    const keep=event.detail?.authenticatedAfterOffline===true&&authenticatedAfterOffline(event.detail.reason);
    // A link change still retires the old transport, but it can precede
    // online. Only online consumes the previous offline notification.
    if(event.detail?.reason==='online')sawOffline=false;
    // Offline already retired the previous socket. The restored page may have
    // proved the new route with an authenticated reply before online fires.
    if(!keep)retireTransport();
  });
  function response(value,status=200){return new Response(JSON.stringify(value),{status,headers:{'Content-Type':'application/json'}});}
  function prepareRelay(state) {
    if(prepared?.secret===state.secret&&prepared.expires>performance.now())return prepared;
    const entry={secret:state.secret,expires:performance.now()+45000,config:null,ready:null};
    prepared=entry;
    entry.ready=iceConfig(state,'ice-config',config=>{entry.config=config;})
      .then(config=>{entry.config=entry.config||config;return entry.config;})
      .catch(()=>{entry.expires=0;return null;})
      .finally(()=>idleClose(state));
    return entry;
  }
  // Power control lives on the authenticated signaling socket, independent
  // of video, audio and input channels. Only discovery may try another host.
  const validConfirmation=value=>typeof value==='string'&&/^[A-Za-z0-9_-]{32}$/.test(value);
  async function quietPower(action,pageId,confirmation){
    const fail=(error,supported=true)=>({ok:false,supported,state:null,error});
    const prepare=action==='shutdown_prepare',confirm=action==='shutdown_confirm',shutdown=prepare||confirm;
    const unknown=()=>fail('关机请求已发送，但结果未知，请先核实电脑状态，切勿重复提交。');
    if((!shutdown&&!['status','normal','fake_off','light_sleep','wake'].includes(action))||
       ((shutdown||pageId!=null)&&(typeof pageId!=='string'||!/^[A-Za-z0-9_-]{1,64}$/.test(pageId)))){
      return fail('电源操作或页面标识无效');
    }
    if(confirm&&!validConfirmation(confirmation))return fail('关机确认无效，请重新发起关机确认。');
    let state,submitted=false;
    try{
      const secret=await window.diannowAccess.get();
      if(!secret||secret.handle&&(typeof secret.handle!=='string'||!secret.handle.startsWith('d-')))return fail('请先完成设备授权',false);
      if(shutdown&&(!secret.key||!secret.host||!/^d-[A-Za-z0-9_-]+$/.test(secret.handle||''))){
        return fail('请先完成设备授权',false);
      }
      state=open(secret);
      const {host}=await state.keyset;
      const probe=address=>exchange(state,{type:'runtime-query'},'registration',address,3500);
      let address=host,registration;
      try{registration=await probe(address);}
      catch(error){
        if(shutdown||state.closed)throw error;
        address=host+'-media'+currentHostBuild;
        registration=await probe(address);
      }
      if(registration.quietPower!==1)return fail(shutdown?'当前电脑端不支持远程关机，请更新电脑端。':'当前电脑端不支持伪关机和轻休眠，请更新电脑端',false);
      const read=action==='status';
      const request={type:read?'power-state':'power-set',action,pageId};
      if(confirm)request.confirmation=confirmation;
      // A shutdown request must never move to a rolling host or replay on clock sync.
      const reply=await exchange(state,request,'power-state',address,read?6000:shutdown?10000:50000,
        {noResubmit:shutdown,onSent:()=>{submitted=!read;}});
      if(shutdown&&reply.action!==action)return confirm?unknown():fail('未收到有效的关机确认请求，请检查电脑端版本。');
      if(shutdown&&reply.supported===false)return fail('当前电脑端不支持远程关机，请更新电脑端。',false);
      if(reply.supported===false)return fail(reply.error||'当前电脑端不支持电源控制',false);
      if(reply.supported!==true||typeof reply.ok!=='boolean'||
         !['normal','fake_off','light_sleep'].includes(reply.state?.mode)||
         (reply.action!==undefined&&reply.action!==action))return confirm?unknown():fail('未能确认电脑的电源状态，请刷新状态');
      if(shutdown){
        if(reply.uncertain===true)return confirm?unknown():fail('未收到关机确认信息，尚未发送关机指令。');
        if(!reply.ok){
          const error=typeof reply.error==='string'&&reply.error&&!/[A-Za-z0-9_-]{32}/.test(reply.error)
            ?reply.error:'电脑端拒绝关机请求，请检查授权或确认是否过期。';
          return {ok:false,supported:true,action,state:reply.state,error};
        }
        if(prepare&&(!validConfirmation(reply.confirmation)||reply.expiresIn!==60))return fail('电脑端返回的关机确认信息无效。');
        return {ok:true,supported:true,action,state:reply.state,
          ...(prepare?{confirmation:reply.confirmation,expiresIn:reply.expiresIn}:{})};
      }
      return {ok:reply.ok,supported:true,state:reply.state,...(reply.error?{error:reply.error}:{})};
    }catch{
      if(shutdown&&submitted)return confirm?unknown():fail('未收到关机确认信息，尚未发送关机指令。');
      if(shutdown)return fail('无法连接电脑主实例，未发送关机指令。');
      return fail(submitted?'未收到操作确认，请先刷新电源状态':'暂时无法连接电脑，请检查网络后重试');
    }finally{if(state)idleClose(state);}
  }
  window.diannowWifi={
    quietPower,
    preconnect(){
      if(active||document.hidden||navigator.onLine===false||window.diannowMode?.alias)return;
      const state=open(null);
      if(!state.closed)idleClose(state);
    },
    signalStats:()=>({...answerSignals}),
    async lateRelay(secret){
      const entry=prepared;
      if(!entry||entry.secret!==secret||entry.expires<=performance.now())return false;
      const conf=entry.config||await Promise.race([entry.ready,new Promise(resolve=>setTimeout(resolve,1250,null))]);
      return prepared===entry&&conf?.relayAvailable&&window.diannowRoute.compatibleRelays(conf.iceServers).length>0;
    },
    authenticatedAfterOffline,
    warmForReconnect(secret){
      if(!secret||document.hidden||navigator.onLine===false)return;
      const state=open(secret),now=performance.now();
      if(state.reconnectWarmUntil>now||state.mediaRoute&&state.routeExpiry-now>3500){idleClose(state);return;}
      state.reconnectWarmUntil=now+9000;
      // Re-register after an idle WebSocket and discover the current host while
      // the existing peer still has time to recover. No media offer is sent.
      state.keyset.then(k=>runtimeDestination(state,k.host,3500)).catch(()=>{}).finally(()=>idleClose(state));
    },
    padVersion,
    resetTransport(secret){
      if(!secret)return;
      if(prepared?.secret===secret)prepared=null;
      if(padConfig?.secret===secret)padConfig=null;
      if(active?.secret===secret){const old=active;active=null;clearTimeout(old.idleTimer);old.close();}
    },
    async requestBrowser(request,device,proof,signal){
      const state=open(request);
      let onSent=signal?()=>{window.diannowRecovery?.afterProof?.(signal);}:null;
      try{
        let reply;
        if(proof&&request.accessTarget){
          const address=request.accessTarget;
          const submit=()=>exchange(state,{type:'request-access',device,proof},'access',address,5000,{onSent:()=>{
            const sent=onSent;onSent=null;try{sent?.();}catch{}
          }});
          let checking=true;
          const check=async()=>{
            const value=await exchange(state,{type:'request-access',device},'access',address,3500);
            // If the first proof already ran, its grant, rate limit or new nonce
            // is authoritative. Only an unchanged challenge can be retried.
            if(!checking||value.approved||value.retryAfter||value.challenge?.nonce!==proof.nonce)return value;
            return submit();
          };
          try{reply={address,value:await withBackup(submit(),check,1100)};}
          catch(error){if(state.closed)throw error;}
          finally{checking=false;}
        }
        if(!reply)reply=await browserStatus(state,request,device);
        request.accessTarget=reply.address;
        if(reply.value.approved&&reply.value.mediaBuild>=41&&
           [request.host,request.host+'-media41',request.host+'-media'+rotatedHostBuild,
            request.host+'-media'+previousHostBuild,request.host+'-media'+currentHostBuild].includes(reply.address)){
          rememberMediaHost(state,reply.address,reply.value);
          // Enrollment on a draining process does not pin subsequent media
          // to it. Discover the current peer using the same device grant.
          if(reply.value.mediaBuild>=rotatedHostBuild)cacheRoute(state,reply.address);
        }
        return reply.value;
      }
      finally{onSent=null;idleClose(state);}
    },
    async padServers(secret){
      if(padConfig?.secret===secret&&padConfig.until>performance.now())return padConfig.latest||padConfig.promise;
      const state=open(secret);
      const entry={secret,until:performance.now()+45000};
      padConfig=entry;
      entry.promise=iceConfig(state,'pad-config',config=>{entry.latest=config.iceServers;padVersion(secret,config.padProtocol||1);})
        .then(config=>{if(config.padProtocol)padVersion(secret,config.padProtocol);return config.iceServers;})
        .catch(error=>{if(padConfig===entry)padConfig=null;throw error;})
        .finally(()=>idleClose(state));
      return entry.promise;
    },
    async padAnswer(secret,desc,signal){
      const state=open(secret);
      try{return window.diannowRoute.description(await exchange(state,desc,'answer',undefined,undefined,{signal}));}
      finally{idleClose(state);}
    },
    async enroll(ticket,device){
      const state=open(ticket);
      try{return await exchange(state,{type:'enroll',device},'enrolled');}
      finally{idleClose(state);}
    },
    async waitForRelay(secret) {
      if(!secret||window.diannowRoute.directOnly)return null;
      const entry=prepareRelay(open(secret));
      return entry.config||entry.ready;
    },
    async api(path,options,secret){
      if(path==='/api/version')return response({build:viewerBuild});
      if(!secret)return response({},401);
      if(path==='/api/ice'&&window.diannowRoute.directOnly){
        const state=open(secret);
        state.keyset.then(k=>runtimeDestination(state,k.host)).catch(()=>{});
        return response({...ice,relayAvailable:false});
      }
      if(path==='/api/ice'){
        const state=open(secret);
        const entry=prepareRelay(state);
        if(options.relayAttempt){
          // A TCP-only attempt cannot start without the signed TURN config.
          // Give it the time already reserved by the TCP handshake deadline.
          // On a cold mobile tab the registration and authenticated TURN
          // request can take seconds. Let STUN start while they continue.
          // Keep the same pending reply for lateRelay and the TCP retry.
          const wait=options.tcpAttempt?5500:window.diannowRoute.mobileLink?.()?900:3500;
          const config=entry.config||await Promise.race([entry.ready,new Promise(resolve=>setTimeout(resolve,wait,null))]);
          return response(config||{...ice,relayAvailable:false});
        }
        // Gather direct candidates immediately while the relay credentials load
        // for a later fallback. A cached TURN allocation is unnecessary here.
        return response(ice);
      }
      if(path==='/api/offer'&&options.method==='POST'){
        const state=open(secret);
        try{const offer=JSON.parse(options.body);if(window.diannowRoute.directOnly)offer.preferences={...offer.preferences,wifiRelay:false,directOnly:true};return response(window.diannowRoute.description(await exchange(state,offer,'answer',undefined,undefined,options)));}
        finally{idleClose(state);}
      }
      return response({},404);
    }
  };
  window.addEventListener('pagehide',()=>active?.close());
})();
