// This approval belongs to one live ordered input channel. Never include it in
// an offer, a saved profile or SessionStateSync (which replays settings).
const quietQuality=(()=>{
 const panels=new Map();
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
  return session?.high&&!session.uncertain&&live(session.peer,session.channel)?'1440':'480';
 }
 function targetFps(){
  return session?.supported&&live(session.peer,session.channel)?15:null;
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
 function draw(){
  const ready=session&&live(session.peer,session.channel);
  const supported=ready&&session.supported;
  const verified=supported&&inputHealth.ready(control);
  const high=supported&&session.high;
  const uncertain=supported&&session.uncertain;
  const status=!ready?'伪关机 · 等待主机确认':
   !supported?'主机未确认画质上限，请更新':
   pending?(pending.quality==='1440'?'正在请求本次 2K…':'正在恢复 480p…'):
   uncertain?'480p 未确认，请再次恢复':
   !verified&&!high?'上限 480p · 正在确认连接':
   session.error?'未能切换，当前上限 480p':
   '伪关机 · 上限 '+(high?'2K（1440p）':'480p');
  const kind=ready?view():'';
  const received=kind&&frame?.kind===kind&&frame.peer===session.peer&&frame.channel===session.channel;
  const sizes=(ready&&session.source?'桌面源屏 '+session.source+' · ':'')+
   (received?kind+'实收 '+frame.text:'等待画面');
  const detail=!supported?'桌面和窗口共用本次连接的画质设置。':
   embedded()?'最高 15 帧/秒。请在独立页面请求本次 2K。':
   window.diannowLid?.restricted?.()?'只读连接保留当前分辨率，最高 15 帧/秒。':
   kind==='图块'?'使用连续画面并重新选择程序，才能调整独立屏分辨率。':
   kind==='窗口'?'2K 会临时调整独立屏，退出应用窗口后恢复。最高 15 帧/秒，实际尺寸以实收为准。':
   '桌面保留原分辨率。请求 2K 后选择应用窗口，可临时提高独立屏分辨率。最高 15 帧/秒。';
  for(const panel of panels.values()){
   if(panel.status.textContent!==status)panel.status.textContent=status;
   if(panel.sizes.textContent!==sizes)panel.sizes.textContent=sizes;
   if(panel.hint.textContent!==detail)panel.hint.textContent=detail;
   panel.high.disabled=!verified||embedded()||!!pending||high||uncertain;
   panel.low.disabled=!supported||!!pending||(!high&&!uncertain);
  }
  const next=cap(),number=revision();
  if(next!==lastCap||number!==lastRevision){
   lastCap=next;lastRevision=number;
   if(typeof Event==='function')window.dispatchEvent?.(new Event('diannow-quiet-quality'));
  }
 }
 function mount(anchor){
  if(panels.has(anchor))return panels.get(anchor).box;
  const box=document.createElement('div'),status=document.createElement('strong'),hint=document.createElement('span');
  const sizes=document.createElement('span');sizes.className='quiet-dimensions';
  box.className='quiet-quality';box.hidden=true;
  status.setAttribute('role','status');
  function button(label,quality){
   const btn=document.createElement('button');
   btn.type='button';btn.textContent=label;
   btn.addEventListener('click',event=>{
    if(!event.isTrusted||btn.disabled||box.hidden||document.hidden||pending||!session?.supported)return;
    if(!live(session.peer,session.channel)||(quality==='1440'&&!inputHealth.ready(control))){draw();return;}
    request(quality);
   });
   return btn;
  }
  const high=button('请求本次 2K','1440'),low=button('恢复 480p','480');
  box.append(status,high,low,sizes,hint);anchor.before(box);
  panels.set(anchor,{box,status,high,low,sizes,hint});draw();
  return box;
 }
 function clearPending(){
  if(pending)clearTimeout(pending.timer);
  pending=null;
 }
 function reset(){
  if(version&&(version.peer!==pc||version.channel!==control||version.channel.readyState==='closed'))version=null;
  clearPending();session=null;frame=null;draw();
 }
 function request(quality){
  if(!session?.supported||pending||!live(session.peer,session.channel)||serial>=Number.MAX_SAFE_INTEGER)return;
  if(quality==='1440'&&embedded())return;
  const requestId=++serial;
  const sent=writeInput(control,{type:'quietQuality',requestId,quality});
  if(!sent){
   session.error=true;session.uncertain=quality==='480';draw();return;
  }
  pending={requestId,quality,timer:setTimeout(()=>{
   if(pending?.requestId!==requestId)return;
   clearPending();
   if(!live(session.peer,session.channel)){reset();return;}
   // A lost reply does not mean the host missed the request. Revoke once,
   // with a larger ID, and never automatically retry an upgrade.
   session.high=false;session.uncertain=true;
   if(quality==='1440')request('480');
   draw();
  },6000)};
  draw();
 }
 function observe(peer,channel,power,source){
  if(!current(peer,channel)||!power||!rememberRevision(peer,channel,power.quietRevision))return;
  if(!quiet()||power.mode!=='fake_off'){draw();return;}
  const supported=power.quietQuality===true;
  if(session?.peer!==peer||session.channel!==channel||session.supported!==supported){
   clearPending();session={peer,channel,supported,high:false,uncertain:false,error:false};
  }
  if(source!==undefined&&view()==='桌面')session.source=dimensions(source?.width,source?.height);
  if(supported&&!pending){
   if(power.quietQualityActive==='480'){
    session.high=false;session.uncertain=false;
   }else if(power.quietQualityActive==='1440'&&!session.high&&!session.uncertain){
    // A heartbeat must never grant 2K after a reconnect or lost reply.
    session.uncertain=true;request('480');
   }
  }
  draw();
 }
 function acknowledge(peer,channel,reply){
  if(!pending||peer!==session.peer||channel!==session.channel||!live(peer,channel)||
     reply.requestId!==pending.requestId||reply.fps!==15||typeof reply.ok!=='boolean'||
     !['480','1440'].includes(reply.quality)||!rememberRevision(peer,channel,reply.quietRevision))return;
  const accepted=reply.ok&&reply.quality===pending.quality;
  clearPending();
  session.high=accepted&&reply.quality==='1440';
  session.error=!accepted;
  session.uncertain=!accepted&&reply.quality!=='480';
  draw();
 }
 window.addEventListener('diannow-quiet-mode',reset);
 window.addEventListener('diannow-quiet-sleep',reset);
 window.diannowQuietQuality=Object.freeze({mount,cap,revision,targetFps,videoFrame,tileFrame,clearFrame});
 return {mount,reset,observe,acknowledge,draw};
})();
const quietDesktopProfile=quietQuality.mount(qualitySelect.parentElement);
