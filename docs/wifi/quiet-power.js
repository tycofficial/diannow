(() => {
  'use strict';
  if (window.diannowMode?.alias || window.diannowQuiet) return;
  const key = 'diannow.quiet.standby';
  const wakeKey = 'diannow.quiet.resuming';
  const sleepLabel = '☾ 进入深度伪关机';
  const resumingLabel = '恢复连接中，请勿再次休眠';
  let resuming = false;
  const names = {normal:'正常', fake_off:'伪关机', light_sleep:'深度伪关机'};
  const pageId = Array.from(crypto.getRandomValues(new Uint8Array(16)), v => v.toString(16).padStart(2,'0')).join('');
  let parked = false, pending = '', state = null, problem = '', unsupported = false, entry, entryState;
  try {
    parked = sessionStorage.getItem(key) === '1';
    resuming = !parked && Number(sessionStorage.getItem(wakeKey)) > Date.now();
    sessionStorage.removeItem(wakeKey);
  } catch {}
  const make = (tag, cls, text) => {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    if (text) el.textContent = text;
    return el;
  };
  const paths = {
    power:'M12 3v9 M6.2 5.9a8.4 8.4 0 1 0 11.6 0',
    fake_off:'M4 4h16a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1ZM12 16v4M8 20h8M9 10h6',
    light_sleep:'M20.5 14.2A9 9 0 0 1 9.8 3.5a8.8 8.8 0 1 0 10.7 10.7Z',
    normal:'M12 3v2m0 14v2M3 12h2m14 0h2M5.6 5.6 7 7m10 10 1.4 1.4M18.4 5.6 17 7M7 17l-1.4 1.4M16 12a4 4 0 1 1-8 0 4 4 0 0 1 8 0Z',
    next:'m9 5 7 7-7 7', close:'M6 6l12 12M18 6 6 18', selected:'m5 12 5 5 9-10'
  };
  function icon(kind) {
    const ns = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(ns,'svg'), path = document.createElementNS(ns,'path');
    svg.setAttribute('viewBox','0 0 24 24'); svg.setAttribute('aria-hidden','true');
    path.setAttribute('d',paths[kind]); svg.append(path); return svg;
  }
  function button(cls, text, fn) {
    const el = make('button',cls,text); el.type = 'button'; el.addEventListener('click',fn); return el;
  }
  const panel = make('dialog');
  panel.id = 'quietPowerPanel';
  panel.setAttribute('aria-labelledby','quietPowerTitle');
  const head = make('div','qp-head'), title = make('h2'), badge = make('span','qp-badge');
  title.id = 'quietPowerTitle';
  const close = button('qp-close','',()=>{
    if (parked) leave();
    else if (typeof panel.close==='function') panel.close();
    else panel.removeAttribute('open');
  });
  close.setAttribute('aria-label','关闭电源面板'); close.append(icon('close'));
  head.append(title,badge,close);
  const notice = make('p','qp-message');
  notice.setAttribute('role','status'); notice.setAttribute('aria-live','polite');
  const choices = make('div','qp-choices');
  const optionDetails = {};
  const options = [
    ['fake_off','伪关机','关屏并静音，桌面降至 480p、15 帧，合盖后仍可远控'],
    ['light_sleep','深度伪关机','暂停所有设备的画面和声音'],
    ['normal','恢复正常','恢复之前的电源和音频设置']
  ].map(([mode,label,detail])=>{
    const row = button('qp-option','',()=>request(mode)), copy=make('span','qp-copy');
    optionDetails[mode]=make('span','',detail);
    row.dataset.mode=mode; copy.append(make('strong','',label),optionDetails[mode]);
    row.append(icon(mode),copy,icon('next')); choices.append(row); return row;
  });
  const wake = button('qp-wake','唤醒并恢复远控',()=>request('wake'));
  wake.prepend(icon('power'));
  const foot = make('div','qp-foot'), note=make('small'), refresh=button('qp-refresh','刷新状态',()=>request('status'));
  foot.append(note,refresh); panel.append(head,notice,choices,wake,foot);
  document.body.append(panel);
  panel.addEventListener('cancel',e=>{ if (parked) e.preventDefault(); });
  for (const name of ['keydown','keyup','keypress']) panel.addEventListener(name,e=>e.stopPropagation());
  panel.addEventListener('click',e=>{
    if(e.target===panel&&!parked){
      const r=panel.getBoundingClientRect();
      if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)close.click();
    }
  });
  function show() {
    if (!panel.open) {
      if (typeof panel.showModal==='function') panel.showModal();
      else panel.setAttribute('open','');
    }
  }
  function draw() {
    const mode=state?.mode;
    const night=state?.nightEnabled===true;
    const seconds=Number(state?.standbyCheckSeconds);
    const cadence=Number.isInteger(seconds)&&seconds>0&&seconds<=86400
      ? (seconds===60?'每分钟检查一次':'每 '+seconds+' 秒检查一次')
      : state&&!night?'每 10 秒检查一次':'定期检查';
    const standby=(night?'在线待机时':'')+cadence+'，收到请求即可唤醒';
    const details=typeof state?.nightSchedule==='string'?state.nightSchedule.trim():'';
    const hours=details||(state?.nightWeekly===true?'按每周计划休眠':'23:00–08:00 系统休眠');
    const schedule='主机当地时间 · '+hours.replace(/[。．.]+$/u,'')+'。系统休眠期间暂停检测，无法远程唤醒。能否按时恢复取决于设备。';
    const warning=state?.nightError?'休眠计划异常，请刷新状态。':'';
    optionDetails.light_sleep.textContent='暂停所有画面和声音。'+standby+'。';
    optionDetails.normal.textContent='恢复原电源和音频设置'+(night?'，退出定时休眠':'');
    quick.title='暂停画面和声音。'+standby+'。'+(night?'系统休眠期间无法远程唤醒。':'');
    quick.textContent=resuming?resumingLabel:pending==='light_sleep'?'正在进入深度伪关机…':pending?'请稍候…':sleepLabel;
    if (resuming) quick.title=resumingLabel;
    quick.disabled=!!pending||resuming;
    quick.style.setProperty('display',parked?'none':'inline-flex','important');
    panel.dataset.parked=String(parked);
    title.textContent=parked?'远程唤醒':'电源与休眠';
    badge.textContent=pending?'请稍候':unsupported?'需更新':problem?'待确认':names[mode]||'待确认';
    badge.dataset.active=String(!problem&&!pending&&!!mode&&mode!=='normal');
    if (entryState) entryState.textContent=problem?'待确认':names[mode]||'';
    close.hidden=parked&&!problem;
    close.setAttribute('aria-label',parked?'退出待机页并重新连接':'关闭电源面板');
    choices.hidden=parked; wake.hidden=!parked;
    panel.setAttribute('aria-busy',String(!!pending));
    for(const row of options){
      const selected=row.dataset.mode===mode;
      row.setAttribute('aria-pressed',String(selected));
      row.disabled=!!pending||selected||unsupported||!mode||!!problem||(resuming&&row.dataset.mode==='light_sleep');
      const mark=selected?'selected':'next';
      if(row.dataset.mark!==mark){ row.lastElementChild.replaceWith(icon(mark)); row.dataset.mark=mark; }
    }
    wake.disabled=!!pending||unsupported;
    refresh.disabled=!!pending;
    refresh.textContent=problem?'重新检查':'刷新状态';
    note.textContent=night?schedule:'散热和电源指示灯由电脑硬件控制。';
    notice.dataset.error=String(!!problem||!!warning);
    notice.textContent=problem||({
      status:'正在读取电脑状态…',wake:'正在唤醒电脑，请等待连接恢复，勿再次点休眠。',normal:'正在恢复原设置…',
      fake_off:'正在应用节能设置…',light_sleep:'正在暂停画面和音频…'
    }[pending])||warning||(resuming?resumingLabel:'')||(parked?(mode==='light_sleep'?standby+'。恢复远控后仍保持伪关机和静音。':'正在确认电脑是否仍在深度伪关机…'):
      night&&mode==='fake_off'?'现在可继续远控。伪关机和深度伪关机均会按时休眠。':
      night&&mode==='normal'?'正常模式不执行定时休眠。选择伪关机或深度伪关机即可启用。':
      mode==='fake_off'?'远控仍可用。需要暂停画面时，请选择深度伪关机。':'选择这台电脑的运行方式。');
  }
  function leave(waking=false) {
    try {
      sessionStorage.removeItem(key);
      if (waking) sessionStorage.setItem(wakeKey,String(Date.now()+30000));
    } catch {}
    location.reload();
  }
  function accept(value, fromReply) {
    const current=value?.state||value;
    if(!current||current.supported===false||!Object.hasOwn(names,current.mode)) return false;
    // Late pongs from the retiring transport must not undo confirmed standby.
    if (parked && current.mode!=='light_sleep' && !fromReply)return false;
    // A compact heartbeat for the same mode carries no replacement diagnostics.
    const scheduleKeys=['standbyCheckSeconds','nightEnabled','nightWeekly','nightSchedule','nightError'];
    if (!fromReply && state?.mode===current.mode && !current.updatedAt &&
        !scheduleKeys.some(k=>Object.hasOwn(current,k)&&current[k]!==state[k]))return true;
    if(state?.updatedAt && current.updatedAt && current.updatedAt<state.updatedAt)return false;
    // A mode-only standby push can precede the full response on the signaling socket.
    const kept=state?.mode===current.mode?state:{};
    if (state && !fromReply && kept!==state) {
      for(const k of scheduleKeys)if(Object.hasOwn(state,k))kept[k]=state[k];
    }
    const changed=state?.mode!==current.mode;
    state={...kept,...current};
    if(changed)window.dispatchEvent(new Event('diannow-quiet-mode'));
    unsupported=false; problem='';
    if(current.mode==='light_sleep'){
      resuming=false;
      const entered=!parked;
      parked=true;
      try {sessionStorage.setItem(key,'1');} catch {}
      draw(); show();
      if(entered)window.dispatchEvent(new Event('diannow-quiet-sleep'));
    }else if(parked){
      leave(true);
    }else draw();
    return true;
  }
  function receive(value) {return accept(value,false);}
  async function request(action){
    if(pending || (action==='wake' && !parked))return;
    pending=action;problem='';draw();
    try{
      if(typeof window.diannowWifi?.quietPower!=='function'){
        unsupported=true;problem='当前网页不支持电源控制，请刷新后重试。'; return;
      }
      const reply=await window.diannowWifi.quietPower(action,pageId);
      if(reply?.state)accept(reply.state,reply.ok===true);
      if(!reply?.ok||!reply.state||!Object.hasOwn(names,reply.state.mode)){
        unsupported=reply?.supported===false;
        problem=reply?.state?.nightError?'休眠计划异常，请刷新状态。':
          String(reply?.error||(unsupported?'请更新电脑端至 v94 或更高版本。':'未能确认电脑状态，请检查网络后重试。')).slice(0,150);
      }
    }catch{
      problem='暂时无法连接电脑，请检查网络后重试。';
    }finally{
      pending='';draw();
    }
  }
  function connected(){
    if(!resuming)return;
    resuming=false;
    draw();
  }
  window.diannowQuiet=Object.freeze({pageId,receive,connected,mode:()=>state?.mode,standby:()=>parked||pending==='light_sleep'});
  const quick=button('',sleepLabel,e=>{
    e.stopPropagation();show();if(!parked)request('light_sleep');
  });
  quick.id='quietSleepNow';
  quick.title='立即暂停所有画面和声音';
  quick.setAttribute('aria-haspopup','dialog');
  quick.style.cssText='position:fixed!important;top:max(7px,env(safe-area-inset-top))!important;right:max(9px,env(safe-area-inset-right))!important;z-index:79!important;display:inline-flex!important;align-items:center;height:36px!important;min-height:36px!important;padding:0 13px!important;border-radius:20px!important;border:1px solid #a3ddff!important;background:#143e64!important;color:white!important;font:600 13px system-ui!important;box-shadow:0 2px 9px #08192955;pointer-events:auto!important;touch-action:manipulation';
  function mount(){
    document.body.append(quick);
    if(resuming){
      draw();
      // Older pages and touchpads may not report a desktop control pong.
      setTimeout(connected,15000);
    }
    const isPad=window.diannowMode?.isPad;
    const anchor=isPad?document.getElementById('status'):document.querySelector('#settingsPanel .panelTitle');
    if(!anchor)return;
    entry=button('qp-entry','',()=>{show();request('status');});
    entry.id='quietPower';entry.setAttribute('aria-haspopup','dialog');entry.setAttribute('aria-controls',panel.id);
    entryState=make('span','qp-current');
    entry.append(icon('power'),make('span','',isPad?'电源':'电源与休眠'),entryState,icon('next'));
    if(isPad){
      const line=make('div','qp-pad-line');
      anchor.before(line);line.append(anchor,entry);
    }else anchor.after(entry);
    draw();
  }
  if(document.readyState==='loading'||document.readyState==='interactive')document.addEventListener('DOMContentLoaded',mount,{once:true});
  else mount();
  if (parked) {
    draw();show();
    document.addEventListener('DOMContentLoaded',()=>{window.dispatchEvent(new Event('diannow-quiet-sleep'));request('status');},{once:true});
  }
  window.addEventListener('pageshow',e=>{if(e.persisted&&parked)request('status');});
  document.addEventListener('visibilitychange',()=>{if(!document.hidden&&parked)request('status');});
})();
