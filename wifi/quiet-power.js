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
    // A previous tab cannot tell us whether this host is still asleep.
    // Only a fresh authenticated reply may pause the connection.
    sessionStorage.removeItem(key);
    resuming = Number(sessionStorage.getItem(wakeKey)) > Date.now();
    sessionStorage.removeItem(wakeKey);
  } catch {}
  const sleepAvailable = () => !!state && state.sleepDisabled !== true;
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
    discard();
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
    ['fake_off','伪关机','关屏静音，合盖仍可远控。'],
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
  // Authorization comes only from a fresh, paired status response. No shutdown
  // credential is ever written to the DOM, storage or a page-level property.
  let pairedPower=false, statusEpoch=0, phase='', generation=0, deadline=0;
  let secret='', expiryTimer, armTimer, armed=false;
  const emergency=button('qp-emergency','紧急关机',prepareShutdown);
  emergency.prepend(icon('power'));
  emergency.append(make('span','','需再次确认'));
  emergency.hidden=true;
  const review=make('section','qp-review'), warningBox=make('p','qp-warning');
  review.hidden=true;
  warningBox.id='qp-shutdown-warning';
  warningBox.textContent='请先保存工作。关机后远程连接会中断，定时唤醒将失效。需要到电脑旁手动开机，才能再次远控。';
  const actions=make('div','qp-actions');
  const abort=button('qp-abort','取消',cancelShutdown);
  const confirm=button('qp-confirm','确认关机',submitShutdown);
  confirm.setAttribute('aria-describedby',warningBox.id);
  actions.append(abort,confirm);
  review.append(warningBox,actions);
  const historyBox=make('p','qp-history');
  historyBox.hidden=true;
  foot.append(note,refresh); panel.append(head,notice,choices,wake,emergency,review,historyBox,foot);
  document.body.append(panel);
  function revoke(){
    generation++;
    secret=''; deadline=0; armed=false;
    clearTimeout(expiryTimer); clearTimeout(armTimer);
  }
  function discard(){
    pairedPower=false; statusEpoch++;
    if(phase==='preparing'||phase==='review'){
      revoke(); phase='';
    }
  }
  function cancelShutdown(){
    if(!phase||phase==='submitting')return;
    revoke(); phase='';
    draw();
    (emergency.hidden?refresh:emergency).focus();
  }
  function showStep(next){
    phase=next;
    draw();
    panel.scrollTop=0;
    if(phase!=='submitting'&&panel.open&&!document.hidden)abort.focus();
  }
  function expire(){
    revoke();
    showStep('expired');
  }
  async function prepareShutdown(){
    if(!pairedPower||phase||pending||!panel.open||document.hidden)return;
    const id=++generation, start=Date.now();
    showStep('preparing');
    let reply;
    try {reply=await window.diannowWifi.quietPower('shutdown_prepare',pageId);}catch{}
    if(id!==generation||phase!=='preparing')return;
    if(!panel.open||document.hidden){discard();draw();return;}
    if(reply?.ok!==true||reply.supported!==true||reply.state?.emergencyShutdown!==true||
       reply.state.mode!==state?.mode||typeof reply.confirmation!=='string'||
       !/^[A-Za-z0-9_-]{32}$/.test(reply.confirmation)||
       reply.expiresIn!==60){
      pairedPower=false;
      showStep('unavailable');
      return;
    }
    deadline=start+reply.expiresIn*1000;
    const remaining=deadline-Date.now();
    if(remaining<=0){expire();return;}
    secret=reply.confirmation;
    showStep('review');
    // Ignore a second tap carried over from opening the confirmation.
    armTimer=setTimeout(()=>{if(id===generation&&phase==='review'){armed=true;draw();}},650);
    expiryTimer=setTimeout(()=>{if(id===generation&&phase==='review')expire();},remaining);
  }
  async function submitShutdown(){
    if(!pairedPower||phase!=='review'||!armed||!secret||!panel.open||document.hidden)return;
    if(Date.now()>=deadline){expire();return;}
    let request;
    try {
      const value=secret;
      revoke(); pairedPower=false;
      showStep('submitting');
      request=window.diannowWifi.quietPower('shutdown_confirm',pageId,value);
    }catch{showStep('unknown');return;}
    let reply;
    try {reply=await request;}catch{}
    showStep(reply?.ok===true&&reply.supported===true?'submitted':
      reply?.ok===false&&reply.state?'declined':'unknown');
  }
  function drawShutdown(){
    const confirmable=phase==='review';
    emergency.hidden=window.diannowLid?.restricted?.()||!!phase||!pairedPower||!!problem||unsupported;
    emergency.disabled=!!pending;
    review.hidden=!phase;
    warningBox.hidden=!confirmable;
    abort.textContent=confirmable||phase==='preparing'?'取消':'返回电源面板';
    abort.hidden=phase==='submitting';
    confirm.hidden=!confirmable;
    confirm.disabled=window.diannowLid?.restricted?.()||!confirmable||!armed;
    if(!phase)return;
    title.textContent=confirmable?'确认紧急关机？':'紧急关机';
    badge.hidden=close.hidden=foot.hidden=choices.hidden=wake.hidden=true;
    panel.setAttribute('aria-busy',String(phase==='preparing'||phase==='submitting'));
    notice.dataset.error=String(['unavailable','expired','declined','unknown'].includes(phase));
    notice.textContent={
      preparing:'正在向电脑申请关机确认…',
      review:'此操作将关闭电脑。请在申请后 60 秒内确认。',
      submitting:'正在提交关机请求，请勿重复操作…',
      submitted:'已提交关机请求。',
      expired:'确认已过期，未提交关机请求。',
      unavailable:'未能取得关机确认。请刷新电源状态。',
      declined:'电脑未接受关机请求。请核对电源状态。',
      unknown:'未收到明确确认，关机结果未知。请求不会自动重发，请先核实电脑状态。'
    }[phase];
  }
  panel.addEventListener('close',()=>{discard();draw();});
  panel.addEventListener('cancel',e=>{
    if(phase){e.preventDefault();cancelShutdown();}
    else if(parked)e.preventDefault();
  });
  for (const name of ['keydown','keyup','keypress']) panel.addEventListener(name,e=>{
    e.stopPropagation();
    if(e.key==='Enter'&&(e.target===confirm||e.target===emergency))e.preventDefault();
  });
  panel.addEventListener('click',e=>{
    if(e.target===panel&&(!parked||phase)){
      const r=panel.getBoundingClientRect();
      if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom){
        if(phase)cancelShutdown();else close.click();
      }
    }
  });
  function show() {
    if (!panel.open) {
      if (typeof panel.showModal==='function') panel.showModal();
      else panel.setAttribute('open','');
    }
  }
  function drawHistory(record) {
    const valid=value=>typeof value==='string'&&/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/.test(value);
    historyBox.hidden=!!phase||!!problem||!valid(record?.slept)||!valid(record?.resumed);
    if(historyBox.hidden){historyBox.textContent='';return;}
    const stamp=value=>value.slice(5).replace('-','/');
    const plan=valid(record.planned)?stamp(record.planned):'无匹配记录';
    historyBox.textContent='上次系统休眠　'+stamp(record.slept)+'\n计划唤醒　'+plan+
      '\n实际恢复　'+stamp(record.resumed)+'\n主机当地时间，唤醒方式未确认。';
  }
  function draw() {
    const lid=window.diannowLid, restricted=lid?.restricted?.()===true;
    const mode=state?.mode;
    const night=state?.nightEnabled===true;
    const seconds=Number(state?.standbyCheckSeconds);
    const cadence=Number.isInteger(seconds)&&seconds>0&&seconds<=86400
      ? (seconds===60?'每分钟检查一次':'每 '+seconds+' 秒检查一次')
      : state&&!night?'每 10 秒检查一次':'定期检查';
    const standby=(night?'在线待机时':'')+cadence+'，收到请求即可唤醒';
    const details=typeof state?.nightSchedule==='string'?state.nightSchedule.trim():'';
    const hours=details||(state?.nightWeekly===true?'按每周计划休眠':'23:00–08:00 系统休眠');
    const schedule=(state?.nightPausedUntil?'自动休眠已暂停，'+state.nightPausedUntil+' 恢复。':'')+'主机当地时间 · '+hours.replace(/[。．.]+$/u,'')+'。系统休眠期间暂停检测，无法远程唤醒。能否按时恢复取决于设备。';
    const warning=state?.nightError?'休眠计划异常，请刷新状态。':'';
    optionDetails.fake_off.textContent=state?.quietVideoCapable===true?'重连从 480p 开始，可在画质面板选择清晰度和主机支持的帧率。':'关屏静音，合盖仍可远控。';
    optionDetails.light_sleep.textContent='暂停所有画面和声音。'+standby+'。';
    optionDetails.normal.textContent='恢复原电源和音频设置'+(night?'，退出定时休眠':'');
    quick.title='暂停画面和声音。'+standby+'。'+(night?'系统休眠期间无法远程唤醒。':'');
    quick.textContent=resuming?resumingLabel:pending==='light_sleep'?'正在进入深度伪关机…':pending?'请稍候…':sleepLabel;
    if (resuming) quick.title=resumingLabel;
    if(restricted)quick.title=lid.message();
    const allowSleep=sleepAvailable();
    quick.disabled=!allowSleep||restricted||!!pending||resuming||!!phase;
    if(!allowSleep||parked)quick.remove();
    else if(!quick.isConnected)document.body.append(quick);
    panel.dataset.parked=String(parked);
    title.textContent=parked?'远程唤醒':'电源';
    badge.hidden=foot.hidden=false;
    badge.textContent=pending?'请稍候':unsupported?'需更新':problem?'待确认':names[mode]||'待确认';
    badge.dataset.active=String(!problem&&!pending&&!!mode&&mode!=='normal');
    if (entryState) entryState.textContent=problem?'待确认':names[mode]||'';
    close.hidden=parked&&!problem;
    close.setAttribute('aria-label',parked?'退出待机页并重新连接':'关闭电源面板');
    choices.hidden=parked; wake.hidden=!parked;
    panel.setAttribute('aria-busy',String(!!pending));
    for(const row of options){
      if(row.dataset.mode==='light_sleep'){
        row.hidden=!allowSleep;
        if(allowSleep)row.style.removeProperty('display');
        else row.style.setProperty('display','none','important');
      }
      const selected=row.dataset.mode===mode;
      row.setAttribute('aria-pressed',String(selected));
      row.disabled=row.hidden||restricted||!!pending||selected||unsupported||!mode||!!problem||(resuming&&row.dataset.mode==='light_sleep');
      const mark=selected?'selected':'next';
      if(row.dataset.mark!==mark){ row.lastElementChild.replaceWith(icon(mark)); row.dataset.mark=mark; }
    }
    wake.disabled=(restricted&&!lid.readonly())||!!pending||unsupported;
    refresh.disabled=!!pending;
    refresh.textContent=problem?'重新检查':'刷新状态';
    drawHistory(night?state?.nightHistory:null);
    note.textContent=night?schedule:'散热和电源指示灯由电脑硬件控制。';
    notice.dataset.error=String(!!problem||!!warning);
    notice.textContent=problem||(state?.nightPausedUntil&&!pending?'自动休眠暂停至 '+state.nightPausedUntil+'（电脑当地时间）。':'')||(restricted?lid.message()+'。合盖并解锁后可以远程操作。':'')||({
      status:'正在读取电脑状态…',wake:'正在唤醒电脑，请等待连接恢复，勿再次点休眠。',normal:'正在恢复原设置…',
      fake_off:'正在应用节能设置…',light_sleep:'正在暂停画面和音频…'
    }[pending])||warning||(resuming?resumingLabel:'')||(parked?(mode==='light_sleep'?standby+'。恢复远控后仍保持伪关机和静音。':'正在确认电脑是否仍在深度伪关机…'):
      state?.sleepDisabled===true?'这台电脑已停用远控休眠和定时休眠。':
      night&&mode==='fake_off'?'现在可继续远控。伪关机和深度伪关机均按计划尝试休眠。':
      night&&mode==='normal'?'正常模式不执行定时休眠。选择伪关机或深度伪关机即可启用。':
      mode==='fake_off'?'远控仍可用。需要暂停画面时，请选择深度伪关机。':'选择这台电脑的运行方式。');
    drawShutdown();
  }
  function leave(waking=false) {
    discard();
    try {
      sessionStorage.removeItem(key);
      if (waking) sessionStorage.setItem(wakeKey,String(Date.now()+30000));
    } catch {}
    location.reload();
  }
  function accept(value, fromReply) {
    const current=value?.state||value;
    if(!current||current.supported===false||!Object.hasOwn(names,current.mode)) return false;
    if(current.mode==='light_sleep'&&(current.sleepDisabled===true||state?.sleepDisabled===true))return false;
    if(current.sleepDisabled===true)resuming=false;
    // Late pongs from the retiring transport must not undo confirmed standby.
    if (parked && current.mode!=='light_sleep' && !fromReply && current.sleepDisabled!==true)return false;
    // A compact heartbeat for the same mode carries no replacement diagnostics.
    const scheduleKeys=['sleepDisabled','standbyCheckSeconds','nightEnabled','nightWeekly','nightSchedule','nightError','nightHistory','quietVideoCapable'];
    if (!fromReply && state?.mode===current.mode && !current.updatedAt && current.emergencyShutdown!==false &&
        !scheduleKeys.some(k=>Object.hasOwn(current,k)&&current[k]!==state[k]))return true;
    if(state?.updatedAt && current.updatedAt && current.updatedAt<state.updatedAt)return false;
    // A mode-only standby push can precede the full response on the signaling socket.
    const kept=state?.mode===current.mode?state:{};
    if (state && !fromReply && kept!==state) {
      for(const k of scheduleKeys)if(Object.hasOwn(state,k))kept[k]=state[k];
    }
    const changed=state?.mode!==current.mode;
    if((changed||current.emergencyShutdown===false)&&pairedPower)discard();
    state={...kept,...current};
    if(changed)window.dispatchEvent(new Event('diannow-quiet-mode'));
    unsupported=false; problem='';
    if(current.mode==='light_sleep'){
      resuming=false;
      const entered=!parked;
      parked=true;
      draw(); show();
      if(entered){
        window.dispatchEvent(new Event('diannow-quiet-sleep'));
        if(!pending&&!phase&&!document.hidden)request('status');
      }
    }else if(parked){
      leave(true);
    }else draw();
    return true;
  }
  function receive(value) {return accept(value,false);}
  async function request(action){
    if(pending||phase||(action==='wake'&&!parked)||(action==='light_sleep'&&!sleepAvailable()))return;
    const epoch=++statusEpoch;
    pairedPower=false;
    pending=action;problem='';draw();
    try{
      if(typeof window.diannowWifi?.quietPower!=='function'){
        unsupported=true;problem='当前网页不支持电源控制，请刷新后重试。'; return;
      }
      const reply=await window.diannowWifi.quietPower(action,pageId);
      const accepted=reply?.state&&accept(reply.state,reply.ok===true);
      if(action==='status'&&epoch===statusEpoch&&panel.open&&!document.hidden&&accepted&&
         reply.ok===true&&reply.supported===true&&reply.state.emergencyShutdown===true)pairedPower=true;
      if(!reply?.ok||!reply.state||!Object.hasOwn(names,reply.state.mode)){
        unsupported=reply?.supported===false;
        problem=reply?.state?.nightError?'休眠计划异常，请刷新状态。':
          String(reply?.error||(unsupported?'请更新电脑端至 v94 或更高版本。':'未能确认电脑状态，请检查网络后重试。')).slice(0,150);
      }
    }catch{
      problem='暂时无法连接电脑，请检查网络后重试。';
    }finally{
      pending='';draw();
      if(action!=='status'&&action!=='wake'&&!phase&&!problem&&panel.open&&!document.hidden&&epoch===statusEpoch)request('status');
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
    entry.append(icon('power'),make('span','','电源'),entryState,icon('next'));
    if(isPad){
      const line=make('div','qp-pad-line');
      anchor.before(line);line.append(anchor,entry);
    }else anchor.after(entry);
    draw();
  }
  if(document.readyState==='loading'||document.readyState==='interactive')document.addEventListener('DOMContentLoaded',mount,{once:true});
  else mount();
  window.addEventListener('diannow-lid-change',()=>{if(window.diannowLid?.restricted?.()&&['preparing','review'].includes(phase))discard();draw();});
  window.addEventListener('pageshow',e=>{if(e.persisted&&parked)request('status');});
  window.addEventListener('pagehide',()=>{discard();draw();});
  document.addEventListener('visibilitychange',()=>{
    if(document.hidden){discard();draw();}
    else if(panel.open&&!phase)request('status');
  });
})();
