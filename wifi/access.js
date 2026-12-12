/* Remember this browser using a non-exportable Web Crypto key in IndexedDB. */
(() => {
  'use strict';
  if(window.diannowMode?.alias)return;
  const utf8=new TextEncoder();
  const directoryUrl=new URL('./host-directory.json',document.currentScript.src);
  const release=new URL(document.currentScript.src).searchParams.get('v');
  if(release)directoryUrl.searchParams.set('v',release);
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
  let database;
  function openDatabase(){
    return new Promise((resolve,reject)=>{
      const request=indexedDB.open('diannow-trusted-browser',1);
      request.onupgradeneeded=()=>request.result.createObjectStore('credentials');
      request.onsuccess=()=>{const db=request.result;db.onversionchange=()=>db.close();resolve(db);};
      request.onerror=()=>reject(request.error);
    });
  }
  async function withDatabase(operation){
    // A resumed page can still hold a handle closed by the browser.
    for(let attempt=0;;attempt++){
      const connection=database??=openDatabase();
      let db;
      try{db=await connection;return await operation(db);}
      catch(error){
        const interrupted=['InvalidStateError','AbortError','UnknownError'].includes(error?.name);
        if(!db||interrupted){
          if(database===connection)database=null;
          db?.close();
        }
        if(attempt||!interrupted)throw error;
      }
    }
  }
  function entry(id,value,mode='readwrite'){
    return withDatabase(db=>new Promise((resolve,reject)=>{
      const tx=db.transaction('credentials',value===undefined?'readonly':mode);
      const store=tx.objectStore('credentials');
      const request=value===undefined?store.get(id):store.put(value,id);
      tx.oncomplete=()=>resolve(request.result);tx.onabort=()=>reject(tx.error||new DOMException('浏览器中断了设备记录操作','AbortError'));
    }));
  }
  function accessFor(directory){
    return withDatabase(db=>new Promise((resolve,reject)=>{
      const tx=db.transaction('credentials','readwrite'),store=tx.objectStore('credentials');
      let device;
      const read=store.get('access');
      read.onsuccess=()=>{
        const saved=read.result;
        if(!saved)return;
        if(saved.host===directory.host&&saved.authEpoch===directory.authEpoch)device=saved;
        else store.delete('access');
      };
      tx.oncomplete=()=>resolve(device);tx.onabort=()=>reject(tx.error||new DOMException('浏览器中断了设备记录操作','AbortError'));
    }));
  }
  async function rememberGenerated(name,generate){
    const prior=await entry(name);
    if(prior)return prior;
    const proposed=await generate();
    return withDatabase(db=>new Promise((resolve,reject)=>{
      const tx=db.transaction('credentials','readwrite'),store=tx.objectStore('credentials');
      let chosen;const r=store.get(name);r.onsuccess=()=>{chosen=r.result||proposed;if(!r.result)store.put(chosen,name);};
      tx.oncomplete=()=>resolve(chosen);tx.onabort=()=>reject(tx.error||new DOMException('浏览器中断了设备记录操作','AbortError'));
    }));
  }
  const browserSeed=()=>rememberGenerated('seed',()=>importKey(crypto.getRandomValues(new Uint8Array(32))));
  function loginHint(reply){
    if(reply.error==='expiredChallenge')return '验证码已过期，请使用新图片重新输入。';
    if(reply.incorrect||reply.error==='invalidCredentials')return reply.challenge.captcha?'密码或验证码不正确，请重新输入。':'密码不正确，请重新输入。';
    return '此浏览器首次连接时输入一次即可。';
  }
  function askPassword(approval,refresh){
    let challenge=approval.challenge;
    const form=document.createElement('form');form.id='devicePassword';form.setAttribute('aria-label','连接密码');
    const title=document.createElement('h2');title.textContent='连接这台电脑';
    const label=document.createElement('label');label.textContent='连接密码';
    const input=document.createElement('input');input.name='password';input.type='password';input.autocomplete='off';input.required=true;
    label.append(input);const hint=document.createElement('p');hint.setAttribute('role','status');hint.textContent=loginHint(approval);
    const button=document.createElement('button');button.type='submit';button.textContent='连接电脑';
    const code=document.createElement('input'),image=document.createElement('img'),renew=document.createElement('button');
    form.append(title,label);
    if(challenge.captcha){
      const section=document.createElement('div');section.className='login-captcha';
      const caption=document.createElement('label');caption.htmlFor='loginCaptcha';caption.textContent='图片验证码（不区分大小写）';
      code.id=caption.htmlFor;code.name='captcha';code.required=true;code.autocomplete='off';
      code.spellcheck=false;code.autocapitalize='characters';code.pattern='[a-zA-Z]{4}';code.maxLength=4;
      code.placeholder='4 个字母';code.enterKeyHint='go';
      image.alt='电脑生成的四个字母';renew.type='button';renew.textContent='换一张';
      section.append(caption,image,code,renew);form.append(section);
    }
    form.append(hint,button);document.body.append(form);
    warmDecoderForFirstDesktop();
    for(const event of ['keydown','keyup'])form.addEventListener(event,e=>e.stopPropagation());
    const forget=()=>{input.value=code.value='';};
    window.addEventListener('pagehide',forget);
    function dismiss(){
      forget();window.removeEventListener('pagehide',forget);form.remove();
    }
    function showImage(){
      const png=challenge.captcha?.image;
      button.disabled=true;code.disabled=false;code.value='';
      if(typeof png!=='string'||png.length>131072||!/^iVBORw0KGgo[A-Za-z0-9_-]+$/.test(png)){
        image.removeAttribute('src');hint.textContent='验证码图片无效，请换一张。';return;
      }
      image.onload=()=>{if(!renew.disabled)button.disabled=false;};
      image.onerror=()=>{button.disabled=true;hint.textContent='无法显示验证码，请换一张。';};
      const base64=png.replace(/-/g,'+').replace(/_/g,'/');
      image.src='data:image/png;base64,'+base64+'='.repeat((4-base64.length%4)%4);
    }
    if(challenge.captcha)showImage();
    return new Promise(resolve=>{
      renew.onclick=async()=>{
        if(renew.disabled)return;
        renew.disabled=button.disabled=code.disabled=true;hint.textContent='正在更换验证码…';
        try{
          const reply=await refresh(challenge.nonce);
          if(reply.approved){dismiss();resolve({approval:reply});return;}
          if(reply.retryAfter){hint.textContent='请稍候再换一张，当前图片仍可提交。';return;}
          if(!reply.challenge?.captcha)throw Error('Missing image');
          challenge=reply.challenge;renew.disabled=false;
          hint.textContent='请输入新图片中的四个字母。';showImage();code.focus();
          return;
        }catch{
          hint.textContent='换图失败，可以提交当前验证码或再换一张。';
        }finally{
          if(renew.disabled){renew.disabled=false;code.disabled=false;button.disabled=!image.naturalWidth;}
        }
      };
      form.onsubmit=e=>{
        e.preventDefault();if(button.disabled||code.disabled||!form.reportValidity())return;
        const credentials={challenge,password:input.value,captchaAnswer:code.value.toUpperCase()};
        dismiss();window.dispatchEvent(new Event('diannow-password-submit'));resolve(credentials);
      };
    });
  }
  async function proofFor(password,challenge,req,captchaAnswer){
    if(challenge.rounds!==600000||bytes(challenge.salt).length!==24||bytes(challenge.nonce).length!==24)throw Error('电脑给出的验证参数无效');
    const material=await crypto.subtle.importKey('raw',utf8.encode(password),'PBKDF2',false,['deriveBits']);
    const salted=await crypto.subtle.deriveBits({name:'PBKDF2',hash:'SHA-256',iterations:challenge.rounds,salt:bytes(challenge.salt)},material,256);
    const client=await sign(await importKey(salted),'Client Key'),stored=await crypto.subtle.digest('SHA-256',client);
    const message=challenge.captcha?['DIANNOW/password/2',req.host,req.handle,req.pub,challenge.nonce,captchaAnswer]
      :['DIANNOW/password/1',req.host,req.handle,req.pub,challenge.nonce];
    const signature=await sign(await importKey(stored),message.join('|'));
    const proof={nonce:challenge.nonce,proof:b64(client.map((v,i)=>v^signature[i]))};
    if(challenge.captcha)proof.captchaAnswer=captchaAnswer;
    return proof;
  }
  let triedDecoderWarmup=false;
  function warmDecoderForFirstDesktop(){
    if(triedDecoderWarmup||window.diannowMode?.isPad||!navigator.mediaCapabilities?.decodingInfo)return;
    if(!/Windows NT/.test(navigator.userAgent)||!/(?:Chrome|Chromium)\//.test(navigator.userAgent))return;
    triedDecoderWarmup=true;
    // Windows Chromium may synchronously initialize its media stack in the
    // first RTCPeerConnection constructor. Start a local decoder inquiry
    // after paint while enrollment is in progress. No tracks or ICE are used.
    requestAnimationFrame(()=>requestAnimationFrame(()=>{
      if(document.hidden)return;
      Promise.resolve().then(()=>navigator.mediaCapabilities.decodingInfo({type:'webrtc',
        video:{contentType:'video/VP8',width:640,height:480,bitrate:250000,framerate:30}})).catch(()=>{});
    }));
  }
  async function getDirectory(){
    const early=window.diannowDirectoryRead;
    delete window.diannowDirectoryRead;
    const prefetched=early?.url===directoryUrl.href&&performance.now()-early.started<10000?await early.response:null;
    const response=prefetched?.ok?prefetched:await fetch(directoryUrl,{cache:'no-store',credentials:'omit',referrerPolicy:'no-referrer'});
    if(!response.ok)throw Error('主入口暂时无法取得电脑地址');
    const {host,publicKey,passwordUpgrade,authEpoch,captchaRequired}=await response.json();
    if(!/^dn24-[0-9a-f]{32}$/.test(host)||typeof publicKey!=='string')throw Error('主入口配置无效');
    if(authEpoch!==undefined&&(!/^[0-9a-f]{32}$/.test(authEpoch)||captchaRequired!==true))throw Error('主入口验证配置无效');
    return {host,publicKey,passwordUpgrade,authEpoch,captchaRequired};
  }
  async function ordinaryAccess(directory){
    const {host,publicKey,passwordUpgrade,authEpoch}=directory;
    const params={name:'ECDH',namedCurve:'P-256'};
    const browser=await rememberGenerated('browser-ecdh-v1',()=>crypto.subtle.generateKey(params,false,['deriveBits']));
    const pubBytes=new Uint8Array(await crypto.subtle.exportKey('raw',browser.publicKey)),pub=b64(pubBytes);
    const pinned=await crypto.subtle.importKey('raw',bytes(publicKey),params,false,[]);
    const raw=await crypto.subtle.deriveBits({name:'ECDH',public:pinned},browser.privateKey,256);
    const context='DIANNOW/3/open/'+host+'/'+pub+(authEpoch?'/'+authEpoch:'');
    const key=await importKey(await sign(await importKey(raw),context));
    const digest=new Uint8Array(await crypto.subtle.digest('SHA-256',pubBytes));
    const req={host,key,pub,authEpoch,passwordUpgrade:passwordUpgrade===true,handle:'r-'+Array.from(digest.slice(0,16),n=>n.toString(16).padStart(2,'0')).join('')};
    const device={host,key,authEpoch,handle:await handle('d',key)};
    const ua=navigator.userAgent,kind=/iPad/.test(ua)||navigator.platform==='MacIntel'&&navigator.maxTouchPoints>1?'iPad':/iPhone/.test(ua)?'iPhone':/Android/.test(ua)?'Android':/Windows/.test(ua)?'Windows':/Mac/.test(ua)?'Mac':'其他浏览器';
    let pendingProof,refreshedApproval;
    for(;;){
      const attempt=pendingProof&&!window.diannowMode?.isPad&&typeof AbortController==='function'?new AbortController():null;
      let approval,granted=false;
      try{
        approval=refreshedApproval??await window.diannowWifi.requestBrowser(req,kind,pendingProof,attempt?.signal);
        refreshedApproval=undefined;
        if(approval.approved===true&&approval.device===device.handle){
          await entry('access',device);granted=true;return device;
        }
      }finally{if(!granted)attempt?.abort();}
      pendingProof=undefined;
      if(approval.retryAfter){const s=document.getElementById('status');if(s)s.textContent='尝试次数较多，请稍候再输入密码';await new Promise(r=>setTimeout(r,Math.min(60,Math.max(1,approval.retryAfter))*1000));continue;}
      if(approval.challenge){
        if(authEpoch&&!approval.challenge.captcha)throw Error('电脑尚未启用图形验证');
        const s=document.getElementById('status');if(s)s.textContent=approval.challenge.captcha?'请输入连接密码和验证码':'请输入连接密码';
        const answer=await askPassword(approval,nonce=>window.diannowWifi.requestBrowser(req,kind,{nonce,refresh:true}));
        if(answer.approval){refreshedApproval=answer.approval;continue;}
        if(s)s.textContent='正在验证密码和设备';
        const proof=proofFor(answer.password,answer.challenge,req,answer.captchaAnswer);
        answer.password='';pendingProof=await proof;continue;
      }
      const notice='首次使用此浏览器，设备请求已发到电脑。确认后，本页会自动连接。';
      const status=document.getElementById('status'),overlay=document.getElementById('overlay');
      if(status)status.textContent='等待确认这台'+(kind==='其他浏览器'?'设备':kind);
      if(overlay)overlay.textContent=notice;
      const stats=document.getElementById('stats');if(stats&&!overlay)stats.textContent=notice;
      await new Promise(resolve=>setTimeout(resolve,document.hidden?10000:3000));
    }
  }
  async function establish(){
    window.diannowWifi?.preconnect?.();
    const directory=await getDirectory();
    const existing=directory.authEpoch?await accessFor(directory):await entry('access');
    if(directory.authEpoch){
      try{sessionStorage.removeItem('diannow.pending-open');sessionStorage.removeItem('diannow.paired-wifi.v1');}catch{}
      return existing||ordinaryAccess(directory);
    }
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
    return ordinaryAccess(directory);
  }
  let pending;
  entry('access').then(existing=>{
    if(!existing||invite||oldLink)return;
    return window.diannowAccess.get().then(secret=>window.diannowMode.isPad?
      window.diannowWifi.padServers(secret):window.diannowWifi.waitForRelay(secret));
  }).catch(()=>{});
  window.diannowAccess={get(){
    if(!pending)pending=establish().catch(error=>{pending=null;throw error;});
    return pending;
  }};
})();
