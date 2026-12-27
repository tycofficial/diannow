// This approval belongs to one live ordered input channel. Never include it in
// an offer, a saved profile or SessionStateSync (which replays settings).
const quietQuality=(()=>{
 const panels=new Map(),rates=[15,30,60,120];
 const labels={auto:'自动',480:'480p',576:'1K',1080:'1080p',1440:'2K'};
 let serial=0,session=null,pending=null,frame=null,lastCap=null;
 let version=null,lastRevision=0;
 const quiet=()=>window.diannowQuiet?.mode?.()==='fake_off';
 const embedded=()=>window.self!==window.top;
 const live=(peer,channel)=>quiet()&&current(peer,channel);
 function current(peer,channel){
  return connected&&!connecting&&!intentional&&peer===pc&&channel===control&&
   peer?.connectionState==='connected'&&!['disconnected','failed','closed'].includes(peer.iceConnectionState)&&
   channel?.readyState==='open'&&channel.label==='input'&&
   channel.ordered===true&&channel.maxRetransmits==null&&channel.maxPacketLifeTime==null;
 }
 function revision(){
  return version&&version.peer===pc&&version.channel===control?version.number:0;
 }
 function rememberRevision(peer,channel,number){
  if(!Number.isSafeInteger(number)||number<0)return true;
  if(number<revision())return false;
  version={peer,channel,number};
  return true;
 }
 function cap(){
  if(!quiet())return null;
  return session?.supported&&!session.uncertain&&live(session.peer,session.channel)?session.tier:'480';
 }
 function targetFps(){
  return session?.supported&&live(session.peer,session.channel)?session.fps:null;
 }
 function view(){
  if(document.hidden||window.diannowCameraActive||window.diannowWindowSelecting?.())return '';
  return window.diannowWindowActive?(window.diannowWindowVideoActive?'窗口':'图块'):'桌面';
 }
 function dimensions(width,height){
  return Number.isSafeInteger(width)&&width>0&&Number.isSafeInteger(height)&&height>0?width+' × '+height:'';
 }
 // Only count presented media or a completed canvas. Screen/workspace bounds,
 // the requested profile and the last connection's video are not frame data.
 function record(kind,width,height){
  if(!kind||!live(pc,control))return;
  if(frame?.peer===pc&&frame.channel===control&&frame.kind===kind&&frame.width===width&&frame.height===height)return;
  const text=dimensions(width,height);
  if(text){frame={peer:pc,channel:control,kind,width,height,text};draw();}
 }
 function videoFrame(width,height){
  if(!quiet())return;
  const kind=view();
  if(kind!=='图块')record(kind,width,height);
 }
 function tileFrame(channel,width,height){
  if(quiet()&&channel===control&&view()==='图块')record('图块',width,height);
 }
 function clearFrame(){
  if(frame){frame=null;draw();}
 }
 function windowSource(reply){
  if(!session||!live(session.peer,session.channel))return;
  const [w,h]=Array.isArray(reply?.windowSize)?reply.windowSize:[];
  session.appSource=dimensions(w,h);
  session.appNote=typeof reply?.modeNote==='string'?reply.modeNote:'';
  draw();
 }
 function draw(){
  const ready=session&&live(session.peer,session.channel);
  const supported=ready&&session.supported;
  const modern=!!(supported&&session.modern);
  const adjustable=!!(supported&&session.adjustable);
  const restricted=window.diannowLid?.restricted?.()===true;
  const verified=supported&&inputHealth.ready(control);
  const uncertain=supported&&session.uncertain;
  const tier=cap()||'480',auto=modern&&session.choice==='auto';
  const status=!ready?'伪关机 · 等待主机确认':
   !supported?'主机未确认画质上限，请更新':
   pending?.rateOnly?'正在请求 '+pending.fps+' 帧/秒…':
   pending?(pending.quality==='480'?'正在恢复 480p…':'正在请求 '+labels[pending.quality]+'…'):
   uncertain?'480p 未确认，请再次恢复':
   !verified&&tier==='480'?'上限 480p · 正在确认连接':
   session.error?'未能切换，当前上限 '+labels[tier]:
   (auto?'自动':'伪关机')+' · 上限 '+labels[tier];
  const kind=ready?view():'';
  const received=kind&&frame?.kind===kind&&frame.peer===session.peer&&frame.channel===session.channel;
  const sizes=(ready&&session.source&&kind==='桌面'?'桌面源屏 '+session.source+' · ':
   ready&&kind==='窗口'&&session.appSource?'源窗口 '+session.appSource+' · ':'')+
   (received?kind+'实收 '+frame.text:'等待画面');
  const limit={576:[1024,576],1080:[1920,1080],1440:[2560,1440]}[tier];
  const sourceLimited=limit&&session?.sourceWidth&&session.sourceHeight&&
   Math.max(session.sourceWidth,session.sourceHeight)<limit[0]&&Math.min(session.sourceWidth,session.sourceHeight)<limit[1];
  const detail=!supported?'桌面和窗口共用本次连接的画质设置。':
   embedded()?'请在独立页面调整画质。':
   restricted?'只读连接保留当前画质和帧率。':
   kind==='图块'?'切换到连续画面并重新选择程序，可调整独立屏。':
   kind==='桌面'&&sourceLimited?'当前桌面受源屏限制。可进入应用窗口，手动选档放大所选窗口。':
   kind==='窗口'&&session.appNote&&!pending?session.appNote:
   kind==='窗口'&&session.pixelCapable&&!pending?'手动选档可放大所选窗口，退出后还原。':
   (auto?'按浏览器自动匹配，最高 1080p。':tier==='576'?'1K 为 1024 × 576。':'')+
   (adjustable?'实际帧率受源屏、电脑性能和网络限制。':'最高 15 帧/秒。重连恢复 480p。');
  for(const panel of panels.values()){
   if(panel.status.textContent!==status)panel.status.textContent=status;
   if(panel.sizes.textContent!==sizes)panel.sizes.textContent=sizes;
   if(panel.hint.textContent!==detail)panel.hint.textContent=detail;
   panel.rateBox.hidden=!adjustable;
   for(const [fps,btn] of panel.rates){
    const selected=adjustable&&!uncertain&&fps===session.fps;
    btn.setAttribute('aria-pressed',String(selected));
    btn.disabled=!adjustable||!verified||restricted||embedded()||!!pending||uncertain||selected;
   }
   for(const [choice,btn] of panel.buttons){
    btn.hidden=!modern&&choice!=='480'&&choice!=='1440';
    const selected=!!supported&&!uncertain&&(auto?choice==='auto':tier===choice);
    btn.setAttribute('aria-pressed',String(selected));
    btn.disabled=btn.hidden||!supported||restricted||!!pending||
     (choice==='480'?selected:(!verified||embedded()||uncertain||(selected&&choice!=='auto')));
   }
  }
  const next=cap(),number=revision();
  if(next!==lastCap||number!==lastRevision){
   lastCap=next;lastRevision=number;
   if(typeof Event==='function')window.dispatchEvent?.(new Event('diannow-quiet-quality'));
  }
 }
 function screenRect(){
  return document.getElementById('glassScreen')?.getBoundingClientRect?.()||
   {width:innerWidth,height:innerHeight};
 }
 function automaticTier(rect){
  const {width,height}=rect||{};
  if(!Number.isFinite(width)||!Number.isFinite(height)||Math.min(width,height)<=0)return null;
  // CSS geometry determines the layout elsewhere. Limit oversampling on
  // high-DPI phones and allow for a little browser chrome near a boundary.
  const density=Math.min(1.5,Math.max(1,Number(window.devicePixelRatio)||1));
  const w=Math.max(width,height)*density,h=Math.min(width,height)*density;
  return w<=875&&h<=500?'480':w<=1200&&h<=650?'576':'1080';
 }
 function choose(event,choice,rect){
  if(!event?.isTrusted||document.hidden||window.diannowLid?.restricted?.()||pending||!session?.supported||
     !live(session.peer,session.channel))return;
  if(choice!=='480'&&(embedded()||session.uncertain||!inputHealth.ready(control)))return;
  if(!session.modern&&choice!=='480'&&choice!=='1440')return;
  const tier=choice==='auto'?automaticTier(rect):choice;
  if(!tier)return;
  session.choice=choice;session.adapt=choice==='auto';session.error=false;
  const manual=session.pixelCapable&&choice!=='auto'&&tier!=='480';
  if(tier===session.tier&&!session.uncertain&&manual===session.pixels){draw();return;}
  request(tier);
 }
 function autoForWindow(event,rect){
  if(session?.choice!=='auto'||!event?.isTrusted||document.hidden)return;
  if(!rect){session.adapt=false;return;} // Explicit phone reading stays at 480p.
  choose(event,'auto',rect);
 }
 // A page resize alone never authorizes an upgrade. Follow the live app
 // viewport only after a trusted Auto or app-selection gesture on this peer.
 let resizeTimer=null;
 window.addEventListener('resize',event=>{
  clearTimeout(resizeTimer);
  const owner=session;
  if(!event.isTrusted||!owner?.adapt||owner.choice!=='auto'||document.hidden||
     !window.diannowWindowVideoActive||window.diannowWindowSelecting?.())return;
  resizeTimer=setTimeout(()=>{
   resizeTimer=null;
   if(owner!==session||!owner.adapt||owner.choice!=='auto'||!window.diannowWindowVideoActive||
      window.diannowCameraActive||window.diannowWindowSelecting?.()||
      document.getElementById('glassScreen')?.closest?.('.with-panel'))return;
   choose(event,'auto',screenRect());
  },450);
 },{passive:true});
 function mount(anchor){
  if(panels.has(anchor))return panels.get(anchor).box;
  const box=document.createElement('div'),status=document.createElement('strong'),hint=document.createElement('span');
  const sizes=document.createElement('span');sizes.className='quiet-dimensions';
  box.className='quiet-quality';box.hidden=true;
  status.setAttribute('role','status');
  const buttons=new Map();
  for(const choice of ['auto','480','576','1080','1440']){
   const btn=document.createElement('button');
   btn.type='button';btn.textContent=labels[choice];
   if(choice==='auto')btn.className='quiet-auto';
   if(choice==='1440'||choice==='480')btn.setAttribute('aria-label',choice==='1440'?'请求本次 2K':'恢复 480p');
   if(choice==='576')btn.title='1024 × 576';
   btn.addEventListener('click',event=>{
    if(btn.disabled||btn.hidden||box.hidden)return;
    choose(event,choice,choice==='auto'?screenRect():null);
   });
   buttons.set(choice,btn);
  }
  const rateBox=document.createElement('div'),rateTitle=document.createElement('span'),rateButtons=new Map();
  rateBox.className='quiet-rate';rateBox.setAttribute('role','group');rateBox.setAttribute('aria-label','目标帧率');
  rateTitle.textContent='目标帧率 · 帧/秒';rateBox.append(rateTitle);
  for(const fps of rates){
   const btn=document.createElement('button');
   btn.type='button';btn.textContent=String(fps);btn.setAttribute('aria-label',fps+' 帧/秒');
   btn.addEventListener('click',event=>{
    if(!event?.isTrusted||btn.disabled||box.hidden||rateBox.hidden||document.hidden||
       !session?.adjustable||session.uncertain||pending||embedded()||!inputHealth.ready(control)||
       !live(session.peer,session.channel)||window.diannowLid?.restricted?.()||session.fps===fps)return;
    request(session.tier,fps);
   });
   rateButtons.set(fps,btn);rateBox.append(btn);
  }
  box.append(status,...buttons.values(),rateBox,sizes,hint);anchor.before(box);
  panels.set(anchor,{box,status,buttons,rateBox,rates:rateButtons,sizes,hint});draw();
  return box;
 }
 function clearPending(){
  if(pending)clearTimeout(pending.timer);
  pending=null;
 }
 function reset(){
  clearTimeout(resizeTimer);resizeTimer=null;
  if(version&&(version.peer!==pc||version.channel!==control||version.channel.readyState==='closed'))version=null;
  clearPending();session=null;frame=null;draw();
 }
 function request(quality,fps=session?.fps,revoking=false){
  if(!session?.supported||pending||!live(session.peer,session.channel)||serial>=Number.MAX_SAFE_INTEGER)return;
  if(quality!=='480'&&(embedded()||document.hidden||!inputHealth.ready(control)))return;
  const requestId=++serial;
  const rateOnly=!revoking&&quality===session.tier&&fps!==session.fps;
  const pixels=session.pixelCapable&&quality!=='480'&&session.choice===quality;
  const sent=writeInput(control,{type:'quietQuality',requestId,quality,...(session.adjustable?{fps}:{}),
   ...(pixels?{windowPixels:true}:{})});
  if(!sent){
   session.error=true;session.adapt=false;session.uncertain=quality==='480';draw();return;
  }
  pending={requestId,quality,fps,rateOnly,pixels,timer:setTimeout(()=>{
   if(pending?.requestId!==requestId)return;
   clearPending();
   if(!live(session.peer,session.channel)){reset();return;}
   // A lost reply does not mean the host missed the request. Revoke once,
   // with a larger ID, and never automatically retry an upgrade.
   session.tier='480';session.pixels=false;session.uncertain=true;session.choice='480';
   if(!revoking&&(quality!=='480'||rateOnly))request('480',Math.min(session.fps,fps),true);
   draw();
  },6000)};
  draw();
 }
 function observe(peer,channel,power,source){
  if(!current(peer,channel)||!power||!rememberRevision(peer,channel,power.quietRevision))return;
  if(!quiet()||power.mode!=='fake_off'){draw();return;}
  const supported=power.quietQuality===true;
  const modern=supported&&power.quietQuality1K===true;
  const adjustable=supported&&power.quietRate===true;
  if(session?.peer!==peer||session.channel!==channel||session.supported!==supported||session.modern!==modern||session.adjustable!==adjustable){
   clearPending();session={peer,channel,supported,modern,adjustable,fps:adjustable?60:15,
    choice:modern?'auto':'480',tier:'480',pixels:false,uncertain:false,error:false};
  }
  session.pixelCapable=modern&&power.quietWindowPixels===true;
  if(source!==undefined&&view()==='桌面'){
   session.source=dimensions(source?.width,source?.height);
   session.sourceWidth=source?.width;session.sourceHeight=source?.height;
  }
  if(supported&&!pending){
   if(adjustable&&rates.includes(power.quietFps))session.fps=power.quietFps;
   if(power.quietQualityActive==='480'){
    session.tier='480';session.pixels=false;session.uncertain=false;
   }else if(['576','1080','1440'].includes(power.quietQualityActive)&&power.quietQualityActive!==session.tier&&!session.uncertain){
    // A heartbeat cannot approve an upgrade, including after a lost reply.
    session.uncertain=true;request('480');
   }
  }
  draw();
 }
 function acknowledge(peer,channel,reply){
  if(!pending||peer!==session.peer||channel!==session.channel||!live(peer,channel)||
     reply.requestId!==pending.requestId||typeof reply.ok!=='boolean'||
     !(session.adjustable?rates.includes(reply.fps):reply.fps===15)||(reply.ok&&reply.fps!==pending.fps)||
     !(session.modern?['480','576','1080','1440']:['480','1440']).includes(reply.quality)||!rememberRevision(peer,channel,reply.quietRevision))return;
  const accepted=reply.ok&&reply.quality===pending.quality;
  session.pixels=accepted&&pending.pixels;
  clearPending();
  session.fps=reply.fps;
  session.tier=accepted?reply.quality:'480';
  if(!accepted)session.choice='480';
  session.error=!accepted;
  session.uncertain=!accepted&&reply.quality!=='480';
  draw();
 }
 window.addEventListener('diannow-quiet-mode',reset);
 window.addEventListener('diannow-quiet-sleep',reset);
 window.diannowQuietQuality=Object.freeze({mount,cap,revision,targetFps,videoFrame,tileFrame,clearFrame,autoForWindow,windowSource});
 return {mount,reset,observe,acknowledge,draw};
})();
const quietDesktopProfile=quietQuality.mount(qualitySelect.parentElement);
