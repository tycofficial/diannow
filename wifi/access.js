/* Remember this browser using a non-exportable Web Crypto key in IndexedDB. */
(() => {
  'use strict';
  const utf8=new TextEncoder();
  const url=new URL(location.href),fragment=new URLSearchParams(url.hash.slice(1));
  const invite=fragment.get('open'),oldLink=fragment.get('pair');
  if(invite!==null||oldLink!==null){
    fragment.delete('open');fragment.delete('pair');url.hash=fragment.toString();
    history.replaceState(null,'',url.pathname+url.search+url.hash);
  }
  const b64=bytes=>btoa(String.fromCharCode(...bytes)).replace(/\+/g,'-').replace(/\//g,'_').replace(/=+$/,'');
  const bytes=s=>Uint8Array.from(atob(s.replace(/-/g,'+').replace(/_/g,'/')),c=>c.charCodeAt(0));
  const importKey=raw=>crypto.subtle.importKey('raw',raw,{name:'HMAC',hash:'SHA-256'},false,['sign']);
  const sign=async(key,text)=>new Uint8Array(await crypto.subtle.sign('HMAC',key,utf8.encode(text)));
  async function handle(type,key){
    const digest=await sign(key,'DIANNOW/2/'+type);
    return type+'-'+Array.from(digest.slice(0,16),n=>n.toString(16).padStart(2,'0')).join('');
  }
  const database=new Promise((resolve,reject)=>{
    const request=indexedDB.open('diannow-trusted-browser',1);
    request.onupgradeneeded=()=>request.result.createObjectStore('credentials');
    request.onsuccess=()=>resolve(request.result);request.onerror=()=>reject(request.error);
  });
  async function entry(id,value,mode='readwrite'){
    const db=await database;
    return new Promise((resolve,reject)=>{
      const tx=db.transaction('credentials',value===undefined?'readonly':mode);
      const store=tx.objectStore('credentials');
      const request=value===undefined?store.get(id):store.put(value,id);
      tx.oncomplete=()=>resolve(request.result);tx.onabort=tx.onerror=()=>reject(tx.error||Error('浏览器未能记住此设备'));
    });
  }
  async function browserSeed(){
    const proposed=await importKey(crypto.getRandomValues(new Uint8Array(32)));
    const db=await database;
    return new Promise((resolve,reject)=>{
      const tx=db.transaction('credentials','readwrite'),store=tx.objectStore('credentials');
      let chosen;const r=store.get('seed');r.onsuccess=()=>{chosen=r.result||proposed;if(!r.result)store.put(chosen,'seed');};
      tx.oncomplete=()=>resolve(chosen);tx.onabort=tx.onerror=()=>reject(tx.error);
    });
  }
  async function establish(){
    const existing=await entry('access');
    let pending;
    try{pending=sessionStorage.getItem('diannow.pending-open');}catch{}
    const link=invite||pending;
    if(link){
      const parts=/^(dn24-[0-9a-f]{32})\.([A-Za-z0-9_-]{43})$/.exec(link);
      if(!parts)throw Error('个人入口链接不完整');
      if(existing?.host===parts[1])return existing;
      try{sessionStorage.setItem('diannow.pending-open',link);}catch{}
      const ticketKey=await importKey(bytes(parts[2])),ticketId=await handle('i',ticketKey);
      const raw=await sign(await browserSeed(),'DIANNOW/2/device/'+ticketId),key=await importKey(raw);
      const device={host:parts[1],handle:await handle('d',key),key};
      const reply=await window.diannowWifi.enroll({host:parts[1],handle:ticketId,key:ticketKey},b64(raw));
      if(reply.device!==device.handle)throw Error('设备登记未完成');
      await entry('access',device);
      try{sessionStorage.removeItem('diannow.pending-open');}catch{}
      return device;
    }
    if(existing)return existing;
    let saved=oldLink;
    try{saved=saved||sessionStorage.getItem('diannow.paired-wifi.v1');}catch{}
    if(saved&&/^[A-Za-z0-9_-]{43}$/.test(saved)){
      const key=await importKey(bytes(saved)),digest=await sign(key,'DIANNOW/1/host');
      const device={host:'dn24-'+Array.from(digest.slice(0,16),n=>n.toString(16).padStart(2,'0')).join(''),key};
      await entry('access',device);
      try{sessionStorage.removeItem('diannow.paired-wifi.v1');}catch{}
      return device;
    }
    return null;
  }
  let pending;
  window.diannowAccess={get(){
    if(!pending)pending=establish().catch(error=>{pending=null;throw error;});
    return pending;
  }};
})();
