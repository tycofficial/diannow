/* DIANNOW paired WebRTC negotiation. The relay receives encrypted descriptions. */
(() => {
  'use strict';
  const encoder = new TextEncoder();
  const decoder = new TextDecoder();
  const endpoint = 'wss://0.peerjs.com/peerjs';
  const ice = {iceServers:window.diannowRoute.stun,relayAvailable:true};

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
  function wsUrl(id) {
    const u=new URL(endpoint);
    u.search=new URLSearchParams({key:'peerjs',id,token:hex(random(24)),version:'1.5.5'}).toString();
    return u.href;
  }

  let active=null;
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
  function iceConfig(state,kind,onFresh){
    // Start signaling immediately. A recent config lets ICE gather during the WebSocket handshake.
    const fresh=exchange(state,{type:kind,directOnly:window.diannowRoute.directOnly},'ice-config');
    fresh.then(config=>{onFresh(config);return saveRelay(state.secret,config);}).catch(()=>{});
    return savedRelay(state.secret).catch(()=>null).then(local=>local||fresh);
  }
  function idleClose(state) {
    if(state.closed)return;
    clearTimeout(state.idleTimer);
    state.idleTimer=setTimeout(()=>{if(!state.pending.size)state.close();},90000);
  }
  function open(secret) {
    if(active&&active.secret===secret&&active.socket.readyState<=WebSocket.OPEN){clearTimeout(active.idleTimer);return active;}
    // The bootstrap public key and the remembered device share the same ECDH key.
    // Keep the already registered WebSocket when this specific device is enrolled.
    if(active?.socket.readyState===WebSocket.OPEN&&!active.pending.size&&active.secret.host===secret.host&&
       active.secret.key===secret.key&&active.secret.handle?.startsWith('r-')&&secret.handle?.startsWith('d-')){
      clearTimeout(active.idleTimer);active.secret=secret;return active;
    }
    if(active)active.close();
    const id='dn-ipad-'+hex(random(16));
    const socket=new WebSocket(wsUrl(id));
    const pending=new Map();
    let resolveOpen,rejectOpen,registered=false,heartbeat;
    const ready=new Promise((resolve,reject)=>{resolveOpen=resolve;rejectOpen=reject});
    ready.catch(()=>{});
    const keyset=keys(secret);keyset.catch(()=>{});
    function settleClose(){
      if(state.closed)return;
      state.closed=true;
      clearTimeout(timeout);clearInterval(heartbeat);clearTimeout(state.idleTimer);
      const error=Error(registered?'配对信令已断开，请重新连接':'无法连接配对信令，请检查 Wi-Fi');
      rejectOpen(error);for(const entry of pending.values())entry.reject(error);pending.clear();
      if(active===state)active=null;
    }
    function close(){settleClose();try{socket.close();}catch{}}
    const state={id,socket,secret,ready,keyset,pending,close,closed:false};
    const timeout=setTimeout(close,10000);
    active=state;
    socket.onmessage=async event=>{
      if(state.closed)return;
      let m;
      try { m=JSON.parse(event.data); } catch { return; }
      if(m.type==='EXPIRE'||m.type==='LEAVE'){const req=pending.get(m.payload?.connectionId);if(req&&req.host===m.src)req.reject(Error('线路未注册'));return;}
      if(m.type==='OPEN'){
        registered=true;clearTimeout(timeout);resolveOpen();
        heartbeat=setInterval(()=>{if(socket.readyState===WebSocket.OPEN)socket.send('{"type":"HEARTBEAT"}')},5000);
        return;
      }
      if(m.type==='ERROR'||m.type==='ID-TAKEN'||m.type==='INVALID-KEY'){close();return;}
      if(m.type!=='ANSWER')return;
      const req=m.payload?.connectionId,entry=pending.get(req);
      if(!entry||m.src!==entry.host)return;
      try{
        const packet=m.payload.metadata, k=await keyset;
        if(packet?.v!==1||typeof packet.box!=='string')return;
        const plain=await crypto.subtle.decrypt({name:'AES-GCM',iv:decode(packet.iv),additionalData:aad('ANSWER',entry.identity,id,req)},k.answer,decode(packet.box));
        const value=await answerContents(plain);if(!Number.isFinite(value.at)||Math.abs(Date.now()-value.at)>120000)return;
        if(value.error){entry.reject(Error('电脑端暂时无法建立视频连接，请稍后重试'));return;}
        if(entry.expect==='ice-config'&&value.value?.type==='ice-config'&&Array.isArray(value.value.iceServers))entry.resolve(value.value);
        if(entry.expect==='runtime'&&value.value?.type==='runtime'&&value.value.build>=40)entry.resolve(entry.host);
        if(entry.expect==='answer'&&value.value?.type==='answer'&&typeof value.value.sdp==='string')entry.resolve(value.value);
        if(entry.expect==='enrolled'&&value.value?.type==='enrolled')entry.resolve(value.value);
        if(entry.expect==='access'&&value.value?.type==='access')entry.resolve(value.value);
      }catch{/* Ignore replies that do not authenticate under this pairing. */}
    };
    socket.onerror=close;
    socket.onclose=settleClose;
    return state;
  }
  async function exchange(state,offer,expect='answer',destination) {
    await state.ready;const k=await state.keyset;
    if(state.closed)throw Error('配对信令已断开，请重新连接');
    if(!destination&&['offer','ice-config','pad-config'].includes(offer.type))destination=await runtimeDestination(state,k.host);
    const id='mc_'+hex(random(16)),iv=random(12);
    const value=offer.type==='offer'&&typeof DecompressionStream==='function'?{...offer,acceptGzip:true}:offer;
    const body=encoder.encode(JSON.stringify({at:Date.now(),value}));
    const box=await crypto.subtle.encrypt({name:'AES-GCM',iv,additionalData:aad('OFFER',state.id,k.host,id)},k.offer,body);
    if(state.closed||state.socket.readyState!==WebSocket.OPEN)throw Error('配对信令已断开，请重新连接');
    return new Promise((resolve,reject)=>{
      const finish=(fn,value)=>{clearTimeout(timer);state.pending.delete(id);if(expect==='answer'&&fn===reject)state.routeExpiry=0;fn(value);};
      const timer=setTimeout(()=>finish(reject,Error('电脑未应答，请检查电脑端和网络连接')),expect==='runtime'?3500:24000);
      state.pending.set(id,{host:destination||k.host,identity:k.host,expect,resolve:v=>finish(resolve,v),reject:e=>finish(reject,e)});
      try{
        state.socket.send(JSON.stringify({type:'OFFER',dst:destination||k.host,payload:{type:'media',browser:'DIANNOW',connectionId:id,
          sdp:{type:'offer',sdp:'v=0\r\n'},metadata:{v:1,key:state.secret.handle,pub:state.secret.pub,iv:encode(iv),box:encode(new Uint8Array(box))}}}));
      }catch(e){finish(reject,e);}
    });
  }
  function runtimeDestination(state,host){
    if(!state.mediaRoute||performance.now()>state.routeExpiry){
      state.routeExpiry=performance.now()+12000;
      const query=destination=>exchange(state,{type:'runtime-query'},'runtime',destination);
      // One authenticated, media-free probe per address; submit the SDP just once.
      state.mediaRoute=Promise.any([query(host),query(host+'-media40')]).catch(()=>{state.routeExpiry=0;return host;});
    }
    return state.mediaRoute;
  }
  function retireTransport(){
    prepared=null;padConfig=null;
    active?.close();
  }
  window.addEventListener('offline',retireTransport);
  window.addEventListener('diannow-network-change',retireTransport);
  function response(value,status=200){return new Response(JSON.stringify(value),{status,headers:{'Content-Type':'application/json'}});}
  function prepareRelay(state) {
    if(prepared?.secret===state.secret&&prepared.expires>Date.now())return prepared;
    const entry={secret:state.secret,expires:Date.now()+45000,config:null,ready:null};
    prepared=entry;
    entry.ready=iceConfig(state,'ice-config',config=>{entry.config=config;})
      .then(config=>{entry.config=entry.config||config;return entry.config;})
      .catch(()=>{entry.expires=0;return null;})
      .finally(()=>idleClose(state));
    return entry;
  }
  window.diannowWifi={
    padVersion,
    resetTransport(secret){
      if(!secret)return;
      if(prepared?.secret===secret)prepared=null;
      if(padConfig?.secret===secret)padConfig=null;
      if(active?.secret===secret){const old=active;active=null;clearTimeout(old.idleTimer);old.close();}
    },
    async requestBrowser(request,device,proof){
      const state=open(request);
      try{
        const message={type:'request-access',device,proof};
        if(request.upgrading){
          try{return await exchange(state,message,'access',request.host+'-login');}
          catch{request.upgrading=false;}
        }
        const result=await exchange(state,message,'access');
        if(request.passwordUpgrade&&result.approved===false&&!result.challenge&&!result.retryAfter){
          request.upgrading=true;return await exchange(state,message,'access',request.host+'-login');
        }
        return result;
      }
      finally{idleClose(state);}
    },
    async padServers(secret){
      if(padConfig?.secret===secret&&padConfig.until>Date.now())return padConfig.latest||padConfig.promise;
      const state=open(secret);
      const entry={secret,until:Date.now()+45000};
      padConfig=entry;
      entry.promise=iceConfig(state,'pad-config',config=>{entry.latest=config.iceServers;padVersion(secret,config.padProtocol||1);})
        .then(config=>{if(config.padProtocol)padVersion(secret,config.padProtocol);return config.iceServers;})
        .catch(error=>{if(padConfig===entry)padConfig=null;throw error;})
        .finally(()=>idleClose(state));
      return entry.promise;
    },
    async padAnswer(secret,desc){
      const state=open(secret);
      try{return window.diannowRoute.description(await exchange(state,desc));}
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
      if(path==='/api/version')return response({build:40});
      if(!secret)return response({},401);
      if(path==='/api/ice'&&window.diannowRoute.directOnly)return response({iceServers:window.diannowRoute.stun,relayAvailable:false});
      if(path==='/api/ice'){
        const state=open(secret);
        const entry=prepareRelay(state);
        if(options.relayAttempt){
          const config=entry.config||await Promise.race([entry.ready,new Promise(resolve=>setTimeout(()=>resolve(null),2200))]);
          return response(config||{...ice,relayAvailable:false});
        }
        const early=entry.config||await Promise.race([entry.ready,new Promise(resolve=>setTimeout(()=>resolve(null),120))]);
        return response(early||ice);
      }
      if(path==='/api/offer'&&options.method==='POST'){
        const state=open(secret);
        try{const offer=JSON.parse(options.body);if(window.diannowRoute.directOnly)offer.preferences={...offer.preferences,wifiRelay:false,directOnly:true};return response(window.diannowRoute.description(await exchange(state,offer)));}
        finally{idleClose(state);}
      }
      return response({},404);
    }
  };
  window.addEventListener('pagehide',()=>active?.close());
})();
