(() => {
  'use strict';
  if(window.diannowMode.alias)return;
  const $=id=>document.getElementById(id);
  const make=(tag,cls,text)=>{const e=document.createElement(tag);if(cls)e.className=cls;if(text)e.textContent=text;return e;};
  const lines={
    logo:'M5 7.5 12 4l7 3.5v6.7L12 18l-7-3.8z M5 7.5 12 11l7-3.5 M12 11v7 M7.5 18.4l4.5 2.2 4.5-2.2',
    channels:'M5 4.5h14a2 2 0 0 1 2 2v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-11a2 2 0 0 1 2-2z M10 8.5l5.5 3.5-5.5 3.5z',
    apps:'M4 4h6v6H4z M14 4h6v6h-6z M4 14h6v6H4z M14 14h6v6h-6z',
    screen:'M4 4.5h16a1 1 0 0 1 1 1v11a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1v-11a1 1 0 0 1 1-1z M12 18v3 M8.5 21h7',
    audio:'M3 10h4l5-4v12l-5-4H3z M15.5 8a6 6 0 0 1 0 8 M18.5 5.8a9 9 0 0 1 0 12.4',
    fullscreen:'M4 9V4h5 M15 4h5v5 M20 15v5h-5 M9 20H4v-5',
    connect:'M19 8a7.5 7.5 0 1 0 .5 7 M19.5 3.5v5.3h-5.3',
    settings:'M4 7h7m4 0h5 M4 17h2m4 0h10 M11 4v6 M7 14v6',
    compact:'M3 6h18v12H3z M8 9l-3 3 3 3 M12 12h6', keyboard:'M2.5 6h19v12h-19z M6 10h.1m3 0h.1m3 0h.1m3 0h.1m3 0h.1 M7 14h10',
    microphone:'M9 6a3 3 0 1 1 6 0v6a3 3 0 0 1-6 0z M5.8 11a6.2 6.2 0 0 0 12.4 0 M12 17.5v3 M8.5 21h7',
    more:'M5 12h.1 M12 12h.1 M19 12h.1', close:'M6 6l12 12 M18 6 6 18',
    search:'M10 3.8a6.2 6.2 0 1 0 .1 0z M15.2 15.2l5 5',
    pointer:'M5 3.5 19.8 13l-7 1.7-3.2 6.1z', pad:'M3 5h18v14H3z M3 15h18',
    files:'M3 7h7l2 2h9v10H3z M12 13v3 M10 15l2 2 2-2',
    camera:'M3 6h12v12H3z M15 10l6-4v12l-6-4',
    tools:'M4 6h16 M4 12h16 M4 18h16 M8 4v4 M16 10v4 M10 16v4'};
  function icon(key){
    const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');
    svg.setAttribute('viewBox','0 0 24 24');svg.setAttribute('class','glass-icon');svg.setAttribute('aria-hidden','true');
    const path=document.createElementNS(svg.namespaceURI,'path');path.setAttribute('d',lines[key]);svg.append(path);return svg;
  }
  function decorate(button,key,label,show=false){
    if(!button)return;
    const caption=make('span',show?'glass-label':'glass-visually-hidden',label);
    const paint=()=>{button.setAttribute('aria-label',caption.textContent);button.title=caption.textContent;button.replaceChildren(icon(key),caption);};
    button.classList.add('glass-button');paint();
    const observer=new MutationObserver(()=>{
      if(button.firstChild?.namespaceURI==='http://www.w3.org/2000/svg')return;
      const updated=button.textContent.trim();if(updated)caption.textContent=updated;paint();
    });
    observer.observe(button,{childList:true});
  }
  const pane=make('section','glass-pane');pane.id='glassPane';pane.hidden=true;
  pane.setAttribute('aria-label','操作面板');
  let activePanel=null;
  function paneVisible(value){
    pane.hidden=!value;
    const workspace=$('glassWorkspace');
    workspace?.classList.toggle('with-panel',value);
    workspace?.classList.toggle('with-window-picker',value&&activePanel?.id==='windowPicker');
    body.classList.toggle('picking-window',value&&activePanel?.id==='windowPicker');
    workspace?.classList.toggle('with-accessories',value&&activePanel?.id==='accessoryPanel');
    window.diannowMediaLayout?.setInputPanel(value&&['accessoryPanel','keyboardbox'].includes(activePanel?.id));
  }
  function closePanel(){
    const active=activePanel;if(!active)return;
    activePanel=null;
    if(active.tagName==='DIALOG'){if(active.open)active.close();}
    else if(active.id==='keyboardbox'){
      if(active.classList.contains('open'))$('keyboard').click();
    }else if(active.id==='accessoryPanel'){
      $('closeOsk').click();window.diannowReleaseScreenPad?.();$('trackpad').hidden=true;active.hidden=true;
    }
    else active.hidden=true;
    paneVisible(!!activePanel);
  }
  function selectPanel(panel){
    if(activePanel!==panel)closePanel();
    activePanel=panel;paneVisible(true);
  }
  function collapse(panel){
    if(activePanel!==panel)return;
    activePanel=null;paneVisible(false);
  }
  function openDialog(dialog){
    if(dialog.open){closePanel();return false;}
    selectPanel(dialog);dialog.show();return true;
  }
  function modal(title){
    const dialog=make('dialog','glass-dialog');
    const heading=make('div','glass-heading'),h=make('h2','',title),close=make('button','glass-close');
    h.id='glass-title-'+pane.querySelectorAll('.glass-dialog').length;dialog.setAttribute('aria-labelledby',h.id);
    close.type='button';decorate(close,'close','关闭',true);close.onclick=()=>dialog.close();
    heading.append(h,close);dialog.append(heading);pane.append(dialog);
    dialog.addEventListener('close',()=>collapse(dialog));
    return dialog;
  }
  pane.addEventListener('keydown',e=>{
    if(e.key==='Escape'&&!e.isComposing){e.preventDefault();closePanel();}
    e.stopPropagation();
  });
  pane.addEventListener('keyup',e=>e.stopPropagation());
  function logo(){const block=make('span','glass-logo');block.setAttribute('aria-hidden','true');block.append(icon('logo'));return block;}
  const pending=new Map(),observed=new WeakSet();let seq=0;
  function request(type,data={}){
    const lid=window.diannowLid;
    if(lid?.restricted?.()&&type!=='winEnd')return Promise.reject(Error(lid.message()));
    const ch=window.diannowAppChannel?.();
    if(ch?.readyState!=='open')return Promise.reject(Error('电脑连接后即可读取应用'));
    if(!observed.has(ch)){
      observed.add(ch);
      ch.addEventListener('message',e=>{
        if(typeof e.data!=='string'||!e.data.includes('appsReply'))return;
        let reply;try{reply=JSON.parse(e.data);}catch{return;}
        const p=pending.get(reply.id);
        if(reply.type!=='appsReply'||!p||p.channel!==ch)return;
        reply.error?p.done(Error(typeof reply.error==='string'&&reply.error.trim()?reply.error:'操作失败，请重试')):p.done(null,reply);
      });
      ch.addEventListener('close',()=>{for(const p of Array.from(pending.values()))if(p.channel===ch)p.done(Error('电脑连接已断开'));},{once:true});
    }
    const id='apps-'+(++seq);
    return new Promise((resolve,reject)=>{
      const timer=setTimeout(()=>done(Error('电脑应答超时，请重试')),14000);
      function done(error,value){clearTimeout(timer);pending.delete(id);error?reject(error):resolve(value);}
      pending.set(id,{channel:ch,done});
      try{
        if(type==='winSelect'||type==='winAct')window.diannowInputHealth.track(ch,id);
        ch.send(JSON.stringify({type,id,...data}));
      }catch{done(Error('电脑未连接'));}
    });
  }
  // Keep transport progress separate from the raw status/error channel.
  // An ICE connection alone does not mean the viewer has a usable picture.
  function mountConnectionMeter(summary,status,overlay,screen){
    const boot=window.desktopBoot;
    if(!boot)return;
    const meter=make('span','link-meter'),track=make('span','link-track'),fill=make('span','link-fill');
    const number=make('span','link-number'),ready=make('span','link-ready','已连接');
    meter.id='connectionProgress';meter.setAttribute('role','progressbar');
    meter.setAttribute('aria-label','连接进度');meter.setAttribute('aria-valuemin','0');meter.setAttribute('aria-valuemax','100');
    ready.setAttribute('role','status');track.append(fill);meter.append(track,number);summary.append(meter,ready);
    const scene=make('div','link-scene'),content=make('div','link-content'),orbit=make('div','link-orbit');
    const label=make('span','link-percent'),caption=make('div','link-caption'),detail=make('div','link-detail');
    const retry=make('button','link-retry','立即重试');
    retry.type='button';retry.hidden=true;retry.onclick=()=>document.getElementById('connect')?.click();
    orbit.setAttribute('aria-hidden','true');caption.setAttribute('role','status');
    orbit.append(make('i','link-halo'),make('i','link-ribbon'),make('i','link-ribbon link-inner'),label);
    content.append(orbit,caption,detail,retry);scene.append(content);scene.hidden=true;
    screen.closest?.('main')?.append(scene);
    const steps=new Map([['access-ready',22],['route-ready',36],['offer-created',48],['offer-sent',60],
                         ['answer-preparing',68],['answer-received',74],['connected',86]]);
    const titles={'connecting':'正在验证设备','access-ready':'正在选择线路','route-ready':'正在准备连接',
      'offer-created':'正在发送请求','offer-sent':'等待电脑应答','answer-preparing':'电脑正在准备画面',
      'answer-received':'正在建立连接','connected':'正在接收画面','connection-error':'正在恢复连接'};
    let peak=0,phase='connecting',linked=false,painted=false,finishTimer=0,finished=false,completed=false;
    let retries=0,began=false,started=0,ticker=0,frame=0,shown=0,target=-1;
    const reduce=window.matchMedia?.('(prefers-reduced-motion: reduce)');
    const now=()=>window.performance?.now?.()??Date.now();
    function draw(value){
      shown=value;
      const text=Math.round(value)+'%';
      fill.style.width=value+'%';
      if(number.textContent!==text)label.textContent=number.textContent=text;
    }
    // Interpolate between two real milestones only. Time never raises the target.
    function move(value){
      if(value===target)return;
      const from=shown,at=now(),duration=Math.min(490,240+(value-from)*8);
      target=value;
      meter.setAttribute('aria-valuenow',String(value));
      if(frame)window.cancelAnimationFrame(frame);
      frame=0;
      if(value<=from||!window.requestAnimationFrame||document.hidden||reduce?.matches){draw(value);return;}
      const tick=stamp=>{
        frame=0;
        const t=Math.max(0,Math.min(1,(stamp-at)/duration));
        if(t>=1||document.hidden||reduce?.matches){draw(value);return;}
        draw(Math.max(from,Math.min(value-.51,from+(value-from)*(1-(1-t)**3))));
        frame=window.requestAnimationFrame(tick);
      };
      frame=window.requestAnimationFrame(tick);
    }
    function updateDetail(){
      const seconds=began?Math.max(0,Math.floor((now()-started)/1000)):0;
      const time=seconds<60?seconds+' 秒':Math.floor(seconds/60)+' 分 '+seconds%60+' 秒';
      detail.textContent=(retries?'第 '+retries+' 次重试 · ':'')+'已用 '+time;
      retry.hidden=seconds<8||phase==='connecting'||linked;
    }
    function render(){
      const message=status.textContent;
      const confirmed=message==='已连接 · 操作可用';
      const pending=confirmed||/^(正在连接|正在验证密码和设备|正在尝试|已连接电脑 · |画面已连 · |窗口已连 · |网络短时波动|连接失败，正在重试|连接超时，正在重试)/.test(message)
        ||(message==='连接已断开'&&overlay.textContent==='连接中断，正在重试…');
      const complete=confirmed&&linked&&painted;
      if(linked&&(painted||confirmed))peak=Math.max(peak,94);
      if(complete)completed=true;
      status.dataset.ready=String(complete);
      status.dataset.compact=String(pending);
      overlay.dataset.compact=String(pending&&/^(正在建立.*视频连接|连接中断，正在重试|正在恢复画面|TCP\/TLS 中继|电脑未提供 TCP\/TLS)/.test(overlay.textContent));
      meter.hidden=!pending||complete&&finished;ready.hidden=!complete||!finished;
      // Leave login, manual stop, playback prompts and the first usable frame unobstructed.
      scene.hidden=!pending||complete||completed||painted&&linked||/轻点画面|点击画面/.test(overlay.textContent);
      const title=linked?(painted?'正在确认操作':'正在接收画面'):titles[phase];
      const actual=linked?painted||confirmed?94:86:steps.get(phase)||0;
      const retained=!complete&&peak>actual;
      const hint=retained?'本轮最远 '+peak+'%，'+title:title;
      if(caption.textContent!==title)caption.textContent=title;
      scene.dataset.retained=String(retained);
      meter.setAttribute('aria-valuetext',complete?'已连接':retained?hint:title+' '+peak+'%');
      meter.title=complete?'已连接':hint;
      if(!scene.hidden&&!document.hidden){
        updateDetail();
        if(!ticker&&window.setInterval)ticker=window.setInterval(updateDetail,1000);
      }else if(ticker){window.clearInterval(ticker);ticker=0;}
      move(complete?100:completed?100:peak);
      if(complete&&!finished&&!finishTimer){
        finishTimer=setTimeout(()=>{finishTimer=0;finished=true;render();},550);
      }
    }
    function advance(step){
      if(step==='connecting'||step==='connection-error'){
        clearTimeout(finishTimer);finishTimer=0;
        if(!began||completed){
          began=true;started=now();retries=0;peak=0;completed=false;
        }else if(step==='connecting')retries++;
        linked=painted=finished=false;phase=step;boot.awaitingFrame=true;
      }else if(step==='visible-frame'){
        if(painted)return;
        painted=true;boot.awaitingFrame=false;
      }else if(steps.has(step)){
        if(!began){began=true;started=now();}
        if(steps.get(step)<(steps.get(phase)||0))return;
        peak=Math.max(peak,steps.get(step));phase=step;
        if(step==='connected')linked=true;
      }else return;
      render();
    }
    const observer=new MutationObserver(render);
    for(const el of [status,overlay])observer.observe(el,{subtree:true,childList:true,characterData:true});
    document.addEventListener?.('visibilitychange',render);
    if(!screen.requestVideoFrameCallback&&!screen.getVideoPlaybackQuality){
      screen.addEventListener('timeupdate',()=>{
        if(linked&&!painted&&!document.hidden&&screen.srcObject&&!screen.paused&&screen.readyState>=2&&
           screen.videoWidth>0&&screen.videoHeight>0&&screen.currentTime>0)advance('visible-frame');
      });
    }
    boot.progress=advance;
    for(const step of boot.pendingSteps||[])advance(step);
    delete boot.pendingSteps;
    render();
  }
  const isPad=window.diannowMode.isPad,body=document.body;
  body.classList.add(isPad?'glass-pad':'glass-desktop');
  const side=make('nav','glass-side');side.setAttribute('aria-label','快捷操作');
  const appsButton=make('button');appsButton.type='button';appsButton.id='quickApps';decorate(appsButton,'apps','打开应用',true);
  side.append(appsButton);body.append(side);
  if(!isPad){
    const main=$('screen').closest('main'),header=$('leftRail').querySelector('header'),nav=header.querySelector('nav');
    const workspace=make('div');workspace.id='glassWorkspace';main.id='glassScreen';
    const top=make('header','glass-top'),brand=make('div','glass-brand'),summary=make('div','glass-summary');
    const title=header.querySelector('h1');title.textContent='DIANNOW';brand.append(logo(),title);
    const status=$('status'),overlay=$('overlay'),receipt=make('span');
    receipt.id='actionReceipt';summary.append(status,receipt,overlay,$('notice'));
    mountConnectionMeter(summary,status,overlay,$('screen'));
    top.append(brand,summary);body.prepend(workspace);
    const right=$('tools');right.className='glass-rail';right.setAttribute('role','toolbar');right.setAttribute('aria-label','播放和操作工具');
    nav.className='glass-rail';nav.setAttribute('aria-label','桌面工具');nav.id='workspaceTools';
    const left=$('leftRail'),foot=right.closest('footer'),keys=$('keys');foot.id='glassFooter';
    const restore=$('restoreTools');decorate(restore,'close','退出无干扰');
    workspace.append(top,left,main,foot,pane,restore);
    const settings=$('settingsPanel');settings.insertBefore($('qualitybar'),settings.querySelector('label'));settings.append($('stats'));
    const extQualityKey='diannow.ext-quality';
    const extCard=make('section','ext-card');extCard.id='extendedDesktopCard';extCard.setAttribute('aria-label','扩展桌面');
    const extHead=make('div','ext-head'),extTitle=make('h3','','扩展桌面');
    const extBadge=make('span','ext-badge','未启用');extBadge.id='extStateBadge';extBadge.dataset.state='idle';
    const extRefreshBtn=make('button','ext-refresh','刷新空闲屏幕');extRefreshBtn.id='extRefresh';extRefreshBtn.type='button';
    extHead.append(extTitle,extBadge,extRefreshBtn);
    const extControls=make('div','ext-controls');
    const extScreenLabel=make('label','ext-field','扩展屏幕'),extScreenSelect=make('select');extScreenSelect.id='extScreen';
    extScreenLabel.append(extScreenSelect);
    const extQualityLabel=make('label','ext-field','扩展清晰度'),extQualitySelect=make('select');extQualitySelect.id='extQuality';
    for(const [value,text] of [['2k','2K · 2560 × 1440'],['4k','4K · 3840 × 2160']]){
      const opt=make('option','',text);opt.value=value;extQualitySelect.append(opt);
    }
    extQualitySelect.value='2k';
    try{if(sessionStorage.getItem(extQualityKey)==='4k')extQualitySelect.value='4k';}catch{}
    extQualityLabel.append(extQualitySelect);
    extControls.append(extScreenLabel,extQualityLabel);
    const extListEl=make('div','ext-list');extListEl.id='extScreenList';extListEl.hidden=true;extListEl.setAttribute('aria-label','扩展屏幕列表');
    const extActions=make('div','ext-actions');
    const extStartBtn=make('button','ext-primary','启用扩展桌面');extStartBtn.id='extStart';extStartBtn.type='button';
    const extEndBtn=make('button','','返回原桌面');extEndBtn.id='extEnd';extEndBtn.type='button';extEndBtn.hidden=true;
    extActions.append(extStartBtn,extEndBtn);
    const extStatusEl=make('p','ext-status','未启用 · 可自动分配或按空闲屏幕启用');extStatusEl.id='extStatus';extStatusEl.setAttribute('role','status');
    const extHintEl=make('p','ext-hint','实际分辨率与刷新率以所选屏幕及电脑显卡为准；Windows 键鼠焦点与主屏共享，新开应用会尽量跟踪到扩展桌面。');extHintEl.id='extHint';
    extCard.append(extHead,extControls,extListEl,extActions,extStatusEl,extHintEl);
    const displayStatusEl=$('displayStatus');
    if(displayStatusEl?.parentNode===settings)displayStatusEl.after(extCard);
    else settings.append(extCard);
    let extScreens=[],extSelectedId='',extActiveScreen=null,extActiveQuality='',extActivatedAt=0,extChannel=null,extBusy=false,extLoading=false;
    let extPendingMode='',extListPromise=null;
    let extSessionGen=0,extListGen=0,extOpGen=0;
    let extStatusText='未启用 · 可自动分配或按空闲屏幕启用',extStatusTone='';
    const extObserved=new WeakSet();
    const extNow=()=>typeof performance!=='undefined'&&typeof performance.now==='function'?performance.now():0;
    const normalizeDisplayName=name=>typeof name==='string'?name.trim().replace(/^\\\\\.\\/,'').toLowerCase():'';
    function extResolutionTier(s){
      if(!s||!s.width||!s.height)return '';
      const longSide=Math.max(s.width,s.height),shortSide=Math.min(s.width,s.height);
      if(longSide===3840&&shortSide===2160)return '4k';
      if(longSide===2560&&shortSide===1440)return '2k';
      return '';
    }
    function inferExtQuality(s,fallback){
      const exact=extResolutionTier(s);
      if(exact)return exact;
      if(s?.width&&s?.height){
        const longSide=Math.max(s.width,s.height),shortSide=Math.min(s.width,s.height);
        if(longSide>=3840&&shortSide>=2160)return '4k';
        if(longSide>=2560&&shortSide>=1440)return '2k';
      }
      return fallback==='4k'?'4k':'2k';
    }
    function pickExtScreen(quality,explicitId=''){
      if(explicitId){
        const chosen=extScreens.find(s=>s.id===explicitId);
        if(chosen&&chosen.used&&!chosen.mine){
          return {error:'该屏幕正在被占用，请选择空闲屏幕或自动分配'};
        }
        return {screenId:explicitId};
      }
      if(!extScreens.length)return {screenId:''};
      const available=extScreens.filter(s=>!s.used||s.mine);
      if(!available.length){
        return {error:'当前没有空闲扩展屏幕，请稍后刷新重试'};
      }
      const exactAll=extScreens.filter(s=>extResolutionTier(s)===quality);
      const exactAvail=available.filter(s=>extResolutionTier(s)===quality);
      if(exactAvail.length){
        exactAvail.sort((a,b)=>(b.mine?1:0)-(a.mine?1:0)||(b.refresh-a.refresh));
        return {screenId:exactAvail[0].id,screen:exactAvail[0]};
      }
      if(exactAll.length){
        return {error:'对应 '+quality.toUpperCase()+' 扩展屏正在被占用，请选择其他空闲屏幕或稍后重试'};
      }
      const ranked=[...available].sort((a,b)=>{
        const areaA=a.width*a.height,areaB=b.width*b.height;
        const pref=quality==='4k'?(areaB-areaA):(Math.abs(areaA-2560*1440)-Math.abs(areaB-2560*1440));
        return pref||(b.refresh-a.refresh)||(b.mine?1:0)-(a.mine?1:0);
      });
      return {screenId:ranked[0].id,screen:ranked[0]};
    }
    function normalizeExtScreen(raw){
      if(!raw||typeof raw!=='object')return null;
      const id=typeof raw.id==='string'?raw.id.trim():'';
      if(!id)return null;
      const name=typeof raw.name==='string'?raw.name.trim():'';
      const label=typeof raw.label==='string'?raw.label.trim():'';
      const width=Number(raw.width),height=Number(raw.height),refresh=Number(raw.refresh);
      return {
        id,name:name||label||id,deviceName:name,label:label||name||id,
        width:Number.isFinite(width)&&width>0?Math.round(width):0,
        height:Number.isFinite(height)&&height>0?Math.round(height):0,
        refresh:Number.isFinite(refresh)&&refresh>0?Math.round(refresh):0,
        used:raw.used===true,mine:raw.mine===true
      };
    }
    function formatExtMeta(s){
      const parts=[];
      if(s.width&&s.height)parts.push(s.width+' × '+s.height);
      if(s.refresh)parts.push(s.refresh+' Hz');
      return parts.join(' · ')||'尺寸由主机决定';
    }
    function formatExtState(s){return s.mine?'当前使用':s.used?'占用中':'空闲';}
    function extErrorText(error,fallback){
      const msg=typeof error?.message==='string'?error.message.trim():'';
      if(msg==='电脑连接后即可读取应用'||msg==='电脑未连接')return '请等待电脑连接后再操作扩展桌面';
      if(msg==='电脑应答超时，请重试')return '电脑未应答，请确认电脑端已升级后重试';
      if(msg&&/[\u4e00-\u9fff]/.test(msg))return msg;
      return fallback;
    }
    let lastExtListError='';
    function syncExtendedFault(message,{ended=false}={}){
      if(!extActiveScreen&&!extBusy)return false;
      const prevId=extActiveScreen?.id;
      extOpGen++;extListGen++;
      extActiveScreen=null;extActiveQuality='';extActivatedAt=0;extChannel=null;extBusy=false;extPendingMode='';extLoading=false;extListPromise=null;
      if(prevId)extScreens=extScreens.map(s=>s.id===prevId?{...s,mine:false,used:false}:s);
      extStatusText=(typeof message==='string'&&message.trim())||(ended?'已返回原电脑桌面':'扩展屏画面异常，已返回原桌面');
      extStatusTone=ended?'':'error';
      renderExt();
      window.diannowResumeDesktopAfterExtended?.();
      window.diannowNotice?.(extStatusText);
      return true;
    }
    function watchExtChannel(ch){
      if(!ch||extObserved.has(ch))return;
      extObserved.add(ch);
      ch.addEventListener('message',e=>{
        if(typeof e.data!=='string')return;
        if(!e.data.includes('"extOffline"')&&!e.data.includes('"extEnded"')&&!e.data.includes('"extState"')&&!e.data.includes('"extError"'))return;
        let msg;try{msg=JSON.parse(e.data);}catch{return;}
        if(ch!==extChannel&&ch!==window.diannowAppChannel?.())return;
        if(msg.type==='extOffline'||msg.type==='extError'){
          syncExtendedFault(msg.error||msg.reason||msg.message||'扩展屏画面异常，已返回原桌面',{ended:false});
        }else if(msg.type==='extEnded'){
          syncExtendedFault(msg.error||msg.reason||msg.message||'已返回原电脑桌面',{ended:!msg.error});
        }else if(msg.type==='extState'&&(msg.active===false||msg.offline===true||msg.ended===true)){
          const cleanEnd=Boolean(msg.ended&&!msg.offline&&!msg.error);
          syncExtendedFault(msg.error||msg.reason||msg.message||(cleanEnd?'已返回原电脑桌面':'扩展屏画面异常，已返回原桌面'),{ended:cleanEnd});
        }
      });
      ch.addEventListener('close',()=>{
        if(extChannel===ch||extActiveScreen||extBusy||extLoading)cleanupExtended('disconnect');
      },{once:true});
    }
    function renderExt(){
      extBadge.dataset.state=extBusy?'busy':extActiveScreen?'active':'idle';
      extBadge.textContent=extBusy?'切换中':extActiveScreen?'已启用':'未启用';
      const autoOpt=make('option','','自动分配空闲屏幕');autoOpt.value='';
      extScreenSelect.replaceChildren(autoOpt);
      for(const s of extScreens){
        const opt=make('option','',s.label+' · '+formatExtMeta(s)+' · '+formatExtState(s));
        opt.value=s.id;opt.disabled=s.used&&!s.mine;
        extScreenSelect.append(opt);
      }
      if(extSelectedId&&!extScreens.some(s=>s.id===extSelectedId&&(!s.used||s.mine)))extSelectedId='';
      extScreenSelect.value=extSelectedId;
      extScreenSelect.disabled=extBusy;
      extQualitySelect.disabled=extBusy;
      extListEl.replaceChildren();
      extListEl.hidden=extScreens.length===0;
      for(const s of extScreens){
        const item=make('button','ext-item');item.type='button';
        item.dataset.id=s.id;item.dataset.state=s.mine?'mine':s.used?'used':'free';
        item.setAttribute('aria-pressed',String(extSelectedId===s.id));
        item.disabled=extBusy||(s.used&&!s.mine);
        const topRow=make('span','ext-item-top');
        topRow.append(make('span','ext-item-name',s.label),make('span','ext-item-tag',formatExtState(s)));
        item.append(topRow,make('span','ext-item-meta',formatExtMeta(s)));
        item.onclick=()=>{
          if(extBusy||(s.used&&!s.mine))return;
          extSelectedId=extSelectedId===s.id?'':s.id;
          renderExt();
        };
        extListEl.append(item);
      }
      extStartBtn.disabled=extBusy;
      extStartBtn.textContent=extActiveScreen?'切换扩展屏幕':'启用扩展桌面';
      extEndBtn.hidden=!extActiveScreen&&!extBusy;
      extEndBtn.disabled=extBusy||!extActiveScreen;
      extRefreshBtn.disabled=extBusy||extLoading;
      extRefreshBtn.textContent=extLoading?'刷新中…':'刷新空闲屏幕';
      extStatusEl.textContent=extStatusText;
      if(extStatusTone)extStatusEl.dataset.tone=extStatusTone;
      else delete extStatusEl.dataset.tone;
    }
    function cleanupExtended(reason='disconnect'){
      if((reason==='exit'||reason==='pagehide')&&extActiveScreen){
        const target=extChannel?.readyState==='open'?extChannel:window.diannowAppChannel?.();
        if(target?.readyState==='open'){
          try{target.send(JSON.stringify({type:'extEnd',id:'apps-'+(++seq)}));}catch{}
        }
      }
      extSessionGen++;extListGen++;extOpGen++;
      const hadState=Boolean(extActiveScreen||extBusy||extScreens.length);
      extActiveScreen=null;extActiveQuality='';extActivatedAt=0;extChannel=null;extBusy=false;extPendingMode='';extLoading=false;extListPromise=null;extScreens=[];extSelectedId='';lastExtListError='';
      extStatusText=reason==='exit'||reason==='pagehide'?'已退出扩展桌面':'连接已断开，扩展桌面状态已重置';
      extStatusTone='';
      renderExt();
      if(hadState)window.diannowRenderDisplay?.();
    }
    async function refreshExtScreens({quiet=false}={}){
      const ch=window.diannowAppChannel?.();
      if(!ch||ch.readyState!=='open'){
        lastExtListError='请等待电脑连接后再刷新空闲屏幕';
        if(!quiet){extStatusText=lastExtListError;extStatusTone='error';renderExt();}
        return false;
      }
      watchExtChannel(ch);
      const gen=++extListGen,sGen=extSessionGen;
      extLoading=true;lastExtListError='';
      if(!quiet&&!extActiveScreen&&!extBusy){extStatusText='正在读取空闲扩展屏幕…';extStatusTone='busy';}
      renderExt();
      const task=(async()=>{
        try{
          const reply=await request('extList');
          if(gen!==extListGen||sGen!==extSessionGen||ch!==window.diannowAppChannel?.())return false;
          if(!Array.isArray(reply?.screens))throw Error('电脑端尚未升级，暂不支持扩展桌面');
          const list=reply.screens.map(normalizeExtScreen).filter(Boolean);
          extScreens=list;
          const mine=list.find(s=>s.mine);
          if(mine){
            extActiveScreen=mine;extChannel=ch;
            if(!extActiveQuality)extActiveQuality=inferExtQuality(mine,extQualitySelect.value);
            extQualitySelect.value=extActiveQuality;
            if(!extActivatedAt)extActivatedAt=extNow();
          }else if(extActiveScreen&&!extBusy){extActiveScreen=null;extActiveQuality='';extActivatedAt=0;extChannel=null;}
          if(extSelectedId&&!list.some(s=>s.id===extSelectedId&&(!s.used||s.mine)))extSelectedId=extActiveScreen?.id||'';
          if(!extBusy){
            if(extActiveScreen){
              extStatusText='当前使用：'+extActiveScreen.label+'（'+formatExtMeta(extActiveScreen)+'）';extStatusTone='active';
            }else{
              const freeCount=list.filter(s=>!s.used).length;
              extStatusText=list.length?'空闲屏幕 '+freeCount+' / '+list.length+' 台，可自动分配或按屏选择':'电脑暂未检测到可用扩展屏幕';
              extStatusTone='';
            }
          }
          extLoading=false;renderExt();window.diannowRenderDisplay?.();
          return true;
        }catch(e){
          if(gen!==extListGen||sGen!==extSessionGen||ch!==window.diannowAppChannel?.())return false;
          extLoading=false;
          lastExtListError=extErrorText(e,'读取扩展屏幕失败，请重试');
          if(!quiet){extStatusText=lastExtListError;extStatusTone='error';}
          renderExt();
          return false;
        }finally{
          if(extListPromise===task)extListPromise=null;
        }
      })();
      extListPromise=task;
      return task;
    }
    async function startExtendedDesktop(opts={}){
      if(extBusy){
        window.diannowNotice?.('正在切换扩展桌面，请稍候');
        window.diannowRenderDisplay?.();
        return false;
      }
      if(window.diannowDisplayBusy?.()){
        extStatusText='正在切换全局显示，请等待完成后再启用扩展桌面';extStatusTone='error';
        renderExt();window.diannowRenderDisplay?.();window.diannowNotice?.(extStatusText);return false;
      }
      const ch=window.diannowAppChannel?.();
      if(!ch||ch.readyState!=='open'){
        extStatusText='请等待电脑连接后再启用扩展桌面';extStatusTone='error';
        renderExt();window.diannowRenderDisplay?.();window.diannowNotice?.(extStatusText);return false;
      }
      const autoMatch=Boolean(opts.autoMatch),ensureList=Boolean(opts.ensureList);
      const quality=opts.quality==='4k'?'4k':opts.quality==='2k'?'2k':(extQualitySelect.value==='4k'?'4k':'2k');
      let gen=0,sGen=extSessionGen;
      if(ensureList&&!extScreens.length){
        gen=++extOpGen;
        extBusy=true;extPendingMode=quality;
        extStatusText='正在读取空闲扩展屏幕…';extStatusTone='busy';
        renderExt();window.diannowRenderDisplay?.();
        const ok=await (extListPromise||refreshExtScreens({quiet:false}));
        if(gen!==extOpGen||sGen!==extSessionGen||ch!==window.diannowAppChannel?.())return false;
        if(!ok){
          extBusy=false;extPendingMode='';
          extStatusText=lastExtListError||'读取扩展屏幕失败，请重试';extStatusTone='error';
          renderExt();window.diannowRenderDisplay?.();window.diannowNotice?.(extStatusText);
          return false;
        }
        if(!extScreens.length){
          extBusy=false;extPendingMode='';
          extStatusText='电脑暂未检测到可用扩展屏幕';extStatusTone='error';
          renderExt();window.diannowRenderDisplay?.();window.diannowNotice?.(extStatusText);
          return false;
        }
        extBusy=false;extPendingMode='';
      }
      if(autoMatch&&extActiveScreen&&extActiveQuality===quality&&(!extResolutionTier(extActiveScreen)||extResolutionTier(extActiveScreen)===quality)){
        renderExt();window.diannowRenderDisplay?.();
        return true;
      }
      const sameActiveMismatch=!autoMatch&&extSelectedId&&extSelectedId===extActiveScreen?.id&&extResolutionTier(extActiveScreen)&&extResolutionTier(extActiveScreen)!==quality;
      const explicitId=autoMatch||sameActiveMismatch?'':(extSelectedId||'');
      const pick=pickExtScreen(quality,explicitId);
      if(pick.error){
        extStatusText=pick.error;extStatusTone='error';
        renderExt();window.diannowRenderDisplay?.();window.diannowNotice?.(extStatusText);
        return false;
      }
      window.diannowStopHostCamera?.();
      if(window.diannowWindowActive||window.diannowWindowSelecting?.())window.diannowReturnToDesktop?.(true);
      window.diannowReleaseInput?.();
      window.diannowBeforeExtendedSwitch?.();
      watchExtChannel(ch);
      if(!gen)gen=++extOpGen;
      extListGen++;
      extBusy=true;extPendingMode=quality;extLoading=false;
      const screenId=pick.screenId||'';
      extStatusText='正在启用扩展桌面（'+quality.toUpperCase()+'）…';extStatusTone='busy';
      renderExt();window.diannowRenderDisplay?.();
      try{
        const reply=await request('extStart',{screenId,quality});
        if(gen!==extOpGen||sGen!==extSessionGen||ch!==window.diannowAppChannel?.())return false;
        const screen=normalizeExtScreen(reply?.screen);
        if(!screen)throw Error('电脑端尚未升级或未返回扩展屏信息');
        screen.mine=true;screen.used=true;
        extActiveScreen=screen;
        extActiveQuality=reply?.quality==='4k'||reply?.quality==='2k'?reply.quality:inferExtQuality(screen,quality);
        extQualitySelect.value=extActiveQuality;
        try{sessionStorage.setItem(extQualityKey,extActiveQuality);}catch{}
        extActivatedAt=extNow();extChannel=ch;extSelectedId=screen.id;
        let updated=false;
        extScreens=extScreens.map(s=>{
          if(s.id===screen.id){updated=true;return screen;}
          return s.mine?{...s,mine:false,used:false}:s;
        });
        if(!updated)extScreens=[...extScreens,screen];
        extBusy=false;extPendingMode='';
        extStatusText='已启用：'+screen.label+'（'+formatExtMeta(screen)+'）';extStatusTone='active';
        renderExt();
        window.diannowResumeDesktopAfterExtended?.();
        window.diannowNotice?.('已切换至扩展桌面：'+screen.label);
        return true;
      }catch(e){
        if(gen!==extOpGen||sGen!==extSessionGen||ch!==window.diannowAppChannel?.())return false;
        extBusy=false;extPendingMode='';
        extStatusText=extErrorText(e,'启用扩展桌面失败，请重试');extStatusTone='error';
        renderExt();
        if(extActiveScreen)window.diannowRenderDisplay?.();
        else window.diannowResumeDesktopAfterExtended?.();
        window.diannowNotice?.(extStatusText);
        return false;
      }
    }
    async function endExtendedDesktop(){
      if(extBusy){
        window.diannowNotice?.('正在切换扩展桌面，请稍候');
        window.diannowRenderDisplay?.();
        return false;
      }
      const ch=window.diannowAppChannel?.();
      if(!ch||ch.readyState!=='open'){cleanupExtended('disconnect');return false;}
      window.diannowStopHostCamera?.();
      if(window.diannowWindowActive||window.diannowWindowSelecting?.())window.diannowReturnToDesktop?.(true);
      window.diannowReleaseInput?.();
      watchExtChannel(ch);
      const gen=++extOpGen,sGen=extSessionGen;extListGen++;
      extBusy=true;extPendingMode='original';extLoading=false;
      extStatusText='正在返回原电脑桌面…';extStatusTone='busy';
      renderExt();window.diannowRenderDisplay?.();
      try{
        const reply=await request('extEnd');
        if(gen!==extOpGen||sGen!==extSessionGen||ch!==window.diannowAppChannel?.())return false;
        if(reply?.ended!==true)throw Error('电脑端未确认返回原桌面，请确认电脑端已升级');
        const endedId=extActiveScreen?.id;
        extActiveScreen=null;extActiveQuality='';extActivatedAt=0;extChannel=null;extBusy=false;extPendingMode='';
        if(endedId){
          extScreens=extScreens.map(s=>s.id===endedId?{...s,mine:false,used:false}:s);
          if(extSelectedId===endedId)extSelectedId='';
        }
        extStatusText='已返回原电脑桌面';extStatusTone='';
        renderExt();
        window.diannowResumeDesktopAfterExtended?.();
        window.diannowNotice?.('已返回原电脑桌面');
        return true;
      }catch(e){
        if(gen!==extOpGen||sGen!==extSessionGen||ch!==window.diannowAppChannel?.())return false;
        extBusy=false;extPendingMode='';
        extStatusText=extErrorText(e,'返回原桌面失败，请重试');extStatusTone='error';
        renderExt();window.diannowRenderDisplay?.();
        window.diannowNotice?.(extStatusText);
        return false;
      }
    }
    extScreenSelect.onchange=()=>{extSelectedId=extScreenSelect.value;renderExt();};
    extQualitySelect.onchange=()=>{try{sessionStorage.setItem(extQualityKey,extQualitySelect.value==='4k'?'4k':'2k');}catch{}};
    extRefreshBtn.onclick=()=>{void refreshExtScreens({quiet:false});};
    extStartBtn.onclick=()=>{void startExtendedDesktop();};
    extEndBtn.onclick=()=>{void endExtendedDesktop();};
    new MutationObserver(()=>{
      if(!settings.hidden&&!extBusy&&!extLoading&&window.diannowAppChannel?.()?.readyState==='open'){
        void refreshExtScreens({quiet:true});
      }
    }).observe(settings,{attributes:true,attributeFilter:['hidden']});
    window.addEventListener('pagehide',()=>cleanupExtended('pagehide'),{capture:true});
    window.diannowExtendedActive=()=>Boolean(extActiveScreen);
    window.diannowExtendedBusy=()=>extBusy;
    window.diannowExtendedScreen=()=>extActiveScreen?{...extActiveScreen}:null;
    window.diannowExtendedQuality=()=>extActiveScreen?(extActiveQuality==='4k'?'2160':'1440'):null;
    window.diannowExtendedPendingQuality=()=>extBusy?(extPendingMode==='4k'?'2160':extPendingMode==='2k'?'1440':extPendingMode||null):null;
    window.diannowStartExtendedDesktop=quality=>startExtendedDesktop({quality:quality==='4k'?'4k':'2k',autoMatch:true,ensureList:true});
    window.diannowSyncExtendedPong=value=>{
      if(!extActiveScreen||extBusy||!value||typeof value!=='object')return false;
      if(value.extended&&typeof value.extended==='object'){
        if(value.extended.active===false||value.extended.offline===true){
          const cleanEnd=Boolean(value.extended.ended&&!value.extended.offline&&!value.extended.error);
          return syncExtendedFault(value.extended.error||value.extended.reason||(cleanEnd?'已返回原电脑桌面':'扩展屏画面异常，已返回原桌面'),{ended:cleanEnd});
        }
        return false;
      }
      if(!value.display||typeof value.display!=='object')return false;
      if(Number.isFinite(value.time)&&extActivatedAt&&value.time<extActivatedAt)return false;
      const pongName=normalizeDisplayName(value.display.name);
      const activeName=normalizeDisplayName(extActiveScreen.deviceName);
      if(pongName&&activeName&&pongName!==activeName){
        return syncExtendedFault(value.inputError||'扩展屏已断开，已恢复原桌面',{ended:false});
      }
      return false;
    };
    window.diannowEndExtendedDesktop=()=>endExtendedDesktop();
    window.diannowCleanupExtendedDesktop=reason=>cleanupExtended(reason);
    renderExt();
    const phone=window.diannowMode.clientKind==='phone';
    {
      const tablet=window.diannowMode.clientKind==='iPad'||window.diannowMode.touchTablet;
      body.classList.toggle('glass-phone',phone);
      const label=make('label','glass-media-fit',phone?'画面适配':'应用窗口画面适配'),choice=make('select');
      const key=phone?'diannow.phone-fit-v2':tablet?'diannow.tablet-fit-v2':'diannow.desktop-fit-v2';
      for(const [value,text] of [['contain','完整显示 · 不裁切'],['cover','铺满 · 可能裁边']]){
        const option=make('option','',text);option.value=value;choice.append(option);
      }
      try{choice.value=localStorage.getItem(key)==='cover'?'cover':'contain';}catch{choice.value='contain';}
      label.append(choice);settings.insertBefore(label,$('stats'));
      let x=.5,y=.5,windowView=false,inputPanel=false;
      // Desktop video, the window overlay and pointer hit testing all use
      // this rectangle. A docked keyboard must not crop a previously full view.
      const cover=()=>!inputPanel&&choice.value==='cover'&&(phone||windowView);
      function rect(box,width,height){
        const fill=cover(),scale=(fill?Math.max:Math.min)(box.width/width,box.height/height);
        const w=width*scale,h=height*scale;
        return {left:box.left+(box.width-w)*(fill?x:.5),top:box.top+(box.height-h)*(fill?y:.5),width:w,height:h};
      }
      function position(nextX,nextY){
        x=nextX;y=nextY;
        main.style.setProperty('--media-fit-x',(x*100)+'%');
        main.style.setProperty('--media-fit-y',(y*100)+'%');
      }
      function follow(box,width,height,pointer){
        if(!cover()||!width||!height||!pointer)return false;
        const frame=rect(box,width,height);
        const clamp=(n,low,high)=>Math.min(high,Math.max(low,n));
        function axis(visible,full,anchor,point){
          const extra=full-visible;
          if(extra<1)return anchor;
          const margin=Math.min(24,visible*.12),here=point*full-anchor*extra;
          const offset=here-clamp(here,margin,visible-margin);
          return Math.abs(offset)<1?anchor:clamp(anchor+offset/extra,0,1);
        }
        const nx=axis(box.width,frame.width,x,pointer.x),ny=axis(box.height,frame.height,y,pointer.y);
        if(nx===x&&ny===y)return false;
        position(nx,ny);return true;
      }
      function apply(){
        main.dataset.mediaFit=cover()?'cover':'contain';
        position(.5,.5);
      }
      window.diannowMediaLayout={cover,rect,follow,
        get fit(){return choice.value;},
        setFit(value){if(['contain','cover'].includes(value)){choice.value=value;choice.onchange();}},
        setInputPanel(open){
        if(inputPanel===open)return;
        inputPanel=open;
        main.dataset.mediaFit=cover()?'cover':'contain';
        window.dispatchEvent(new Event('diannow-media-fit'));
      },setWindowView(active){
        windowView=active;
        apply();
      }};
      choice.onchange=()=>{
        try{localStorage.setItem(key,choice.value);}catch{}
        apply();
        window.dispatchEvent(new Event('diannow-media-fit'));
      };
      apply();
    }
    const osk=$('oskPanel'),typing=$('keyboardbox'),trackpad=$('trackpad'),accessories=make('section','glass-accessories');
    accessories.id='accessoryPanel';accessories.hidden=true;accessories.setAttribute('aria-label','屏幕键盘和触控板');
    trackpad.setAttribute('role','application');trackpad.setAttribute('aria-label','屏幕触控板，轻点点击，长按后拖动，双指滚动');
    const padDock=make('div','glass-trackpad-dock'),speed=$('padSpeed'),speedValue=$('padSpeedValue');
    padDock.append(trackpad,$('padSpeedControl'));accessories.append(osk,padDock);pane.append(settings,accessories,typing);
    try{const previous=Number(localStorage.getItem('diannow.trackpad-speed'));if(previous>=.5&&previous<=12)speed.value=previous;}catch{}
    const updateSpeed=()=>{speedValue.value=speed.value+'×';speed.setAttribute('aria-valuetext',speed.value+' 倍');};
    speed.addEventListener('input',()=>{updateSpeed();try{localStorage.setItem('diannow.trackpad-speed',speed.value);}catch{}});
    updateSpeed();
    left.replaceChildren(nav);foot.replaceChildren(right);side.remove();
    const display=make('button');display.type='button';decorate(display,'screen','显示器',true);
    display.onclick=()=>{
      window.diannowStopHostCamera?.();
      if(settings.hidden)$('settings').click();
      const target=$('displayMode')?.disabled?$('extEnd')?.hidden?$('extStart'):$('extEnd'):$('displayMode');
      target?.focus();
    };
    nav.prepend(appsButton,display);
    for(const [id,label] of [['audio','声音关闭'],['fullscreen','网页全屏'],['connect','重新连接'],['settings','设置'],['compact','无干扰']])decorate($(id),id,label,true);
    $('audio').dataset.state='off';$('audio').setAttribute('aria-pressed','false');
    for(const [id,key,label] of [['pointerMode','pad',$('pointerMode').textContent],['right','pointer','鼠标右键'],['keyboard','keyboard','输入文字'],['webKeyboard','keyboard','屏幕键盘'],['microphone','microphone',$('microphone').textContent],['more','more','更多操作']])decorate($(id),key,label,true);
    const padButton=make('button');padButton.id='screenTrackpad';padButton.type='button';padButton.setAttribute('aria-controls','trackpad');
    decorate(padButton,'pad','触控板',true);right.append(padButton);
    const channels=make('button');channels.type='button';channels.id='channelsMode';
    decorate(channels,'channels','视频号模式',true);
    channels.setAttribute('aria-pressed','false');
    channels.onclick=()=>window.diannowMovieMode?.toggle();
    right.append(channels);
    const primaryIds=['channelsMode','pointerMode','right','keyboard','webKeyboard','screenTrackpad','microphone','more'];
    const extra=modal('更多操作'),actions=make('div','glass-other');extra.append(actions);
    for(const el of Array.from(right.children)){
      if(!primaryIds.includes(el.id))actions.append(el);
    }
    if(keys){keys.classList.add('glass-extra-keys');actions.append(keys);}
    // Keep every original button node, including its input handler.
    for(const id of primaryIds)right.append($(id));
    // Keep focus controls independent from the video element and its remote
    // pointer handlers. Store relative positions so rotation keeps them in reach.
    function floatingTools(workspace,buttons){
      const items=buttons.map((button,i)=>({button,u:i,v:i,x:0,y:0}));
      let enabled=false,drag=null,bounds;
      const clamp=(n,min,max)=>Math.max(min,Math.min(max,n));
      function place(item,x,y,other){
        const {left,top,right,bottom,step}=bounds;
        x=clamp(x,left,right);y=clamp(y,top,bottom);
        if(other&&Math.abs(x-other.x)<step&&Math.abs(y-other.y)<step){
          // Pick the nearest available edge of the other button's hit area.
          const choices=[[other.x-step,y],[other.x+step,y],[x,other.y-step],[x,other.y+step]]
            .filter(([a,b])=>a>=left&&a<=right&&b>=top&&b<=bottom);
          const cost=([a,b])=>Math.abs(a-x)+Math.abs(b-y);
          if(choices.length)[x,y]=choices.sort((a,b)=>cost(a)-cost(b))[0];
        }
        item.x=x;item.y=y;
        item.button.style.inset=y+'px auto auto '+x+'px';
      }
      function layout(){
        if(!enabled)return;
        const box=workspace.getBoundingClientRect(),style=getComputedStyle(workspace),vv=window.visualViewport;
        const inset=edge=>Math.max(6,parseFloat(style.getPropertyValue('--float-'+edge))||0);
        const size=Math.max(...items.map(({button})=>Math.max(button.offsetWidth,button.offsetHeight)));
        const left=Math.max(0,(vv?.offsetLeft||0)-box.left)+inset('left');
        const top=Math.max(0,(vv?.offsetTop||0)-box.top)+inset('top');
        const width=vv?Math.min(box.width,vv.offsetLeft+vv.width-box.left):box.width;
        const height=vv?Math.min(box.height,vv.offsetTop+vv.height-box.top):box.height;
        const right=Math.max(left,width-size-inset('right')),bottom=Math.max(top,height-size-inset('bottom'));
        bounds={left,top,right,bottom,step:size+4};
        items.forEach((item,i)=>place(item,left+item.u*(right-left),top+item.v*(bottom-top),i?items[0]:null));
      }
      items.forEach((item,index)=>{
        const {button}=item;
        let suppress=false;
        function move(e){
          if(drag?.id!==e.pointerId||drag.item!==item)return;
          e.stopPropagation();
          const dx=e.clientX-drag.x,dy=e.clientY-drag.y;
          if(!suppress&&Math.hypot(dx,dy)<6)return;
          suppress=true;
          place(item,drag.left+dx,drag.top+dy,items[1-index]);
          const {left,top,right,bottom}=bounds;
          item.u=(item.x-left)/Math.max(1,right-left);
          item.v=(item.y-top)/Math.max(1,bottom-top);
        }
        button.addEventListener('pointerdown',e=>{
          if(!enabled||e.button!==0||!e.isPrimary||drag)return;
          e.stopPropagation();
          suppress=false;
          // Touch already has implicit capture. Some embedded WebKit views
          // reject explicit capture when the pointer type has just changed.
          if(e.pointerType!=='touch'){
            try{button.setPointerCapture(e.pointerId);}catch{return;}
          }
          drag={id:e.pointerId,item,x:e.clientX,y:e.clientY,left:item.x,top:item.y};
        });
        button.addEventListener('pointermove',move);
        for(const type of ['pointerup','pointercancel','lostpointercapture']){
          button.addEventListener(type,e=>{
            if(drag?.id!==e.pointerId||drag.item!==item)return;
            if(type==='pointerup')move(e);else suppress=true;
            e.stopPropagation();
            drag=null;
          });
        }
        button.addEventListener('click',e=>{
          // Suppress the compatibility click only. Keyboard activation and
          // restoreTools.click() on window exit must still work after a drag.
          if(enabled&&suppress&&(e.detail||e.pointerType)){
            e.preventDefault();e.stopImmediatePropagation();
          }
        },true);
        button.addEventListener('contextmenu',e=>{if(enabled)e.preventDefault();});
      });
      new ResizeObserver(layout).observe(workspace);
      for(const type of ['scroll','resize'])window.visualViewport?.addEventListener(type,layout,{passive:true});
      return focus=>{
        if(focus===enabled)return;
        enabled=focus;drag=null;
        if(enabled)layout();
        else for(const {button} of items)button.style.removeProperty('inset');
      };
    }
    const toggleFloating=floatingTools(workspace,[restore,channels]);
    // One physical control in both layouts. Fullscreen hides the entire rail.
    function placeChannels(){
      const focus=body.classList.contains('focusMode');
      if(focus&&channels.parentNode!==workspace)workspace.append(channels);
      if(!focus&&channels.parentNode!==right)right.prepend(channels);
      toggleFloating(focus);
    }
    new MutationObserver(placeChannels).observe(body,{attributes:true,attributeFilter:['class']});
    placeChannels();
    $('more').onclick=()=>openDialog(extra);
    function panelButton(button,panel,isOpen){
      const run=button.onclick;
      button.onclick=event=>{
        const open=isOpen();
        if(!open)selectPanel(panel);
        run.call(button,event);
        if(isOpen())selectPanel(panel);else collapse(panel);
      };
      new MutationObserver(()=>{if(!isOpen())collapse(panel);}).observe(panel,{attributes:true,attributeFilter:['class','hidden']});
    }
    panelButton($('settings'),settings,()=>!settings.hidden);
    const webKeys=$('webKeyboard'),runWebKeys=webKeys.onclick;
    webKeys.setAttribute('aria-controls','oskPanel');
    function refreshAccessories(){
      padDock.hidden=trackpad.hidden;
      accessories.hidden=osk.hidden&&trackpad.hidden;
      accessories.classList.toggle('with-both',!osk.hidden&&!trackpad.hidden);
      webKeys.setAttribute('aria-pressed',String(!osk.hidden));
      padButton.setAttribute('aria-pressed',String(!trackpad.hidden));
      if(accessories.hidden)collapse(accessories);
    }
    webKeys.onclick=event=>{
      if(osk.hidden){selectPanel(accessories);trackpad.hidden=false;}
      runWebKeys.call(webKeys,event);
      refreshAccessories();
    };
    padButton.onclick=()=>{
      if(trackpad.hidden)selectPanel(accessories);
      else window.diannowReleaseScreenPad?.();
      trackpad.hidden=!trackpad.hidden;refreshAccessories();
    };
    const accessoriesObserver=new MutationObserver(refreshAccessories);
    for(const panel of [osk,trackpad])accessoriesObserver.observe(panel,{attributes:true,attributeFilter:['hidden']});
    refreshAccessories();
    panelButton($('keyboard'),typing,()=>typing.classList.contains('open'));
    const compact=$('compact'),full=$('fullscreen');
    compact.setAttribute('aria-pressed','false');
    compact.onclick=()=>{closePanel();body.classList.add('focusMode');compact.setAttribute('aria-pressed','true');restore.focus({preventScroll:true});};
    restore.onclick=()=>{body.classList.remove('focusMode');compact.setAttribute('aria-pressed','false');compact.focus({preventScroll:true});};
    const fullElement=()=>document.fullscreenElement||document.webkitFullscreenElement;
    function showFull(){
      const active=Boolean(fullElement());full.setAttribute('aria-pressed',String(active));
      full.textContent=active?'退出全屏':'网页全屏';
    }
    full.onclick=async()=>{
      try{
        if(fullElement())await (document.exitFullscreen||document.webkitExitFullscreen).call(document);
        else if(document.documentElement.requestFullscreen)await document.documentElement.requestFullscreen({navigationUI:'hide'});
        else if(document.documentElement.webkitRequestFullscreen)await document.documentElement.webkitRequestFullscreen();
        else compact.click();
      }catch{if(!fullElement())compact.click();}
      showFull();
    };
    document.addEventListener('fullscreenchange',showFull);document.addEventListener('webkitfullscreenchange',showFull);showFull();
    for(const el of [settings,osk,typing])el.classList.add('glass-panel');
    // The native soft keyboard must be requested inside the original tap.
    const done=make('button','typing-close','收起输入');done.type='button';done.onclick=()=>$('keyboard').click();$('typingControls').append(done);
    const cursor=$('remoteCursor'),path=cursor.querySelector('path');
    cursor.querySelector('svg').setAttribute('viewBox','0 0 24 28');
    path.setAttribute('d','M2 2 L20.6 15.8 L12.5 16.5 L16.1 24 Q16.7 25.4 15.2 26 L13.3 26.8 Q12 27.2 11.4 25.8 L8 18.6 L2 23 Z');
    path.setAttribute('stroke-width','1.45');path.setAttribute('stroke-linejoin','round');
    window.diannowWindowTools={request,modal,openDialog,closePanel,decorate};
    attachLiquidLens(nav);attachLiquidLens(right);
    installGlassOptics([brand,nav,right],[summary,pane]);
  }else{
    const h=body.querySelector('header h1'),brand=make('div','glass-brand');h.before(brand);h.textContent='触控板';brand.append(logo(),h);
    const bar=body.querySelector('header');bar.append(side,$('desktop'));$('surface').after(pane);
    decorate($('desktop'),'screen','桌面',true);
    const padNav=body.querySelector('nav[aria-label="鼠标按钮"]');
    attachLiquidLens(padNav);
    installGlassOptics([brand,padNav,$('surface')],[pane]);
  }
  // Keep the access notice in the existing status row, including on a phone
  // where the power panel moves #status into its own row at DOMContentLoaded.
  function mountLidStatus(){
    const lid=window.diannowLid,status=$('status');
    if(!lid||!status)return;
    const line=make('span','lid-status');
    line.setAttribute('role','status');line.setAttribute('aria-atomic','true');
    status.before(line);
    function draw(){
      line.textContent=lid.message();
      if(lid.readonly())line.append(make('small','','合盖并解锁后恢复控制'));
    }
    window.addEventListener('diannow-lid-change',draw);draw();
  }
  if(document.readyState==='complete')mountLidStatus();
  else document.addEventListener('DOMContentLoaded',mountLidStatus,{once:true});
  const dialog=modal('快速打开应用');dialog.id='appPicker';
  const searchLabel=make('label','glass-search'),search=make('input');search.type='search';search.placeholder='搜索电脑上的应用';search.setAttribute('aria-label','搜索电脑上的应用');search.autocomplete='off';
  searchLabel.append(icon('search'),search);const hint=make('p','glass-hint'),grid=make('div','glass-grid');
  hint.setAttribute('role','status');grid.setAttribute('aria-label','电脑应用');dialog.append(searchLabel,hint,grid);
  let apps=[],loadedAt=0,loading=null,launching=false,iconsInFlight=0,retryTimer,attempts=0,pickerGeneration=0;
  const icons=new Map(),queued=new Map();
  function showIcon(el,name,img){const node=make('img');node.alt='';node.src=(img.startsWith('UklGR')?'data:image/webp;base64,':'data:image/png;base64,')+img;el.replaceChildren(node);}
  async function drain(){
    if(!dialog.open||loading)return;
    const distant=window.diannowDistantRoute?.();
    while(iconsInFlight<(distant?1:2)&&queued.size){const batch=[];
      for(const [key,el] of queued){queued.delete(key);if(el.isConnected)batch.push([key,el]);if(batch.length===(distant?1:4))break;}
      if(!batch.length)continue;
      iconsInFlight++;
      const next=distant?request('appIcon',{key:batch[0][0],small:true}).then(r=>({icons:{[batch[0][0]]:r.icon}})):
        request('appIcons',{keys:batch.map(item=>item[0])});
      next.then(r=>{
        for(const [key,el] of batch){
          if(!Object.hasOwn(r.icons||{},key)){if(el.isConnected)queued.set(key,el);continue;}
          const value=r.icons[key],img=typeof value==='string'&&value.length<=32000?value:null;icons.set(key,img);
          if(img&&el.isConnected)showIcon(el,key,img);
        }
      }).catch(()=>{}).finally(()=>{iconsInFlight--;drain();});
    }
  }
  const visible=new IntersectionObserver(changes=>{
    for(const change of changes){const el=change.target,k=el.dataset.key;if(!change.isIntersecting){queued.delete(k);continue;}
      if(!icons.has(k))queued.set(k,el);else if(icons.get(k))showIcon(el,k,icons.get(k));
    }
    drain();
  },{root:grid,rootMargin:'28px'});
  function render(){
    visible.disconnect();queued.clear();grid.replaceChildren();
    const term=search.value.trim().toLocaleLowerCase(),matches=apps.filter(item=>item.name.toLocaleLowerCase().includes(term));
    let recent=[];try{recent=JSON.parse(localStorage.getItem('diannow.recent-apps')||'[]');}catch{}
    if(Array.isArray(recent))matches.sort((a,b)=>(recent.includes(b.key)?recent.length-recent.indexOf(b.key):0)-(recent.includes(a.key)?recent.length-recent.indexOf(a.key):0));
    if(!loading)hint.textContent=matches.length?(term?'找到 '+matches.length+' 个应用':''):(term?'未找到匹配的应用':'电脑没有返回可打开的应用');
    for(const item of matches){
      const button=make('button','glass-app'),image=make('span','glass-app-icon',Array.from(item.name)[0]);
      image.dataset.key=item.key;image.style.setProperty('--h',String(parseInt(item.key.slice(0,4),16)%360));image.setAttribute('aria-hidden','true');
      button.title=item.name;button.type='button';button.setAttribute('aria-label',item.name);button.append(image,make('span','',item.name));grid.append(button);
      if(icons.get(item.key))showIcon(image,item.name,icons.get(item.key));else if(!icons.has(item.key))visible.observe(image);
      button.onclick=async()=>{
        if(launching)return;
        launching=true;hint.textContent='正在打开 '+item.name;
        const generation=pickerGeneration,extended=Boolean(window.diannowExtendedActive?.());
        const changeWindow=extended?null:window.diannowQuickAppSwitch?.();
        const trackWindow=Boolean(changeWindow||extended);
        try{
          const reply=await request('appOpen',{key:item.key,...(trackWindow?{trackWindow:true}:{})});
          try{localStorage.setItem('diannow.recent-apps',JSON.stringify([item.key,...(Array.isArray(recent)?recent:[]).filter(k=>k!==item.key)].slice(0,8)));}catch{}
          if(!dialog.open||generation!==pickerGeneration)return;
          dialog.close();
          if(!extended)await changeWindow?.(reply.windowKey,item.name);
        }catch(e){
          if(dialog.open&&generation===pickerGeneration)hint.textContent=e.message;
        }finally{launching=false;}
      };
    }
  }
  async function load(){
    if(loading)return loading;
    const fetchPage=async offset=>{
      const reply=await request('appsList',{offset});
      if(!Array.isArray(reply.items)||!Number.isInteger(reply.total)||reply.total<0||reply.total>10000)throw Error('应用列表无效');
      return {items:reply.items.filter(i=>typeof i.name==='string'&&/^[a-f0-9]{24}$/.test(i.key)),total:reply.total};
    };
    loading=(async()=>{
      hint.textContent='正在读取电脑应用…';
      const first=await fetchPage(0);
      apps=first.items;
      if(!dialog.open)return;
      render();
      const size=first.items.length;
      if(!size&&first.total)throw Error('电脑未返回应用');
      for(let offset=size;offset<first.total&&dialog.open;offset+=2*size){
        const offsets=[offset];if(offset+size<first.total)offsets.push(offset+size);
        const pages=await Promise.all(offsets.map(fetchPage));
        apps.push(...pages.flatMap(page=>page.items));if(dialog.open)render();
      }
      if(apps.length>=first.total)loadedAt=Date.now();
    })();
    try{await loading;loading=null;attempts=0;if(dialog.open){render();drain();}}
    catch(e){loading=null;if(!dialog.open)return;hint.textContent=e.message;
      if(++attempts<=2)retryTimer=setTimeout(()=>{if(dialog.open)load();},700*attempts);
    }
  }
  dialog.addEventListener('close',()=>{clearTimeout(retryTimer);attempts=0;visible.disconnect();queued.clear();if(window.diannowWindowActive)window.diannowFocusWindowInput?.();else appsButton.focus({preventScroll:true});});
  search.oninput=render;
  appsButton.onclick=()=>{if(!openDialog(dialog))return;pickerGeneration++;search.value='';if(!matchMedia('(pointer:coarse)').matches)search.focus({preventScroll:true});
    if(apps.length)render();if(Date.now()-loadedAt>90000||!apps.length)load();};
  function attachLiquidLens(rail){
    if(!rail)return;
    const lens=make('span','glass-lens');
    lens.setAttribute('aria-hidden','true');
    rail.prepend(lens);
    let lastButton=null,hideTimer=0,releaseFrame=0;
    function hide(){
      clearTimeout(hideTimer);
      if(releaseFrame)cancelAnimationFrame(releaseFrame);
      releaseFrame=0;
      lens.dataset.active='false';
      lens.dataset.pressed='false';
      lastButton=null;
    }
    function move(event,pressed=false){
      const button=event.target.closest?.('button');
      if(!button||!rail.contains(button)||button.disabled)return;
      clearTimeout(hideTimer);
      if(releaseFrame)cancelAnimationFrame(releaseFrame);
      releaseFrame=0;
      const moving=lastButton&&lastButton!==button;
      lens.dataset.moving=String(Boolean(moving));
      lens.style.setProperty('--lens-x',button.offsetLeft+'px');
      lens.style.setProperty('--lens-y',button.offsetTop+'px');
      lens.style.setProperty('--lens-w',button.offsetWidth+'px');
      lens.style.setProperty('--lens-h',button.offsetHeight+'px');
      if(pressed){
        const rect=button.getBoundingClientRect();
        lens.style.setProperty('--light-x',100*Math.max(0,Math.min(1,(event.clientX-rect.left)/Math.max(1,rect.width)))+'%');
        lens.style.setProperty('--light-y',100*Math.max(0,Math.min(1,(event.clientY-rect.top)/Math.max(1,rect.height)))+'%');
      }else{
        lens.style.removeProperty('--light-x');
        lens.style.removeProperty('--light-y');
      }
      lens.dataset.active='true';
      lens.dataset.pressed=String(pressed);
      lastButton=button;
    }
    function release(event){
      if(!lastButton)return;
      const isTouch=event.pointerType==='touch';
      // Let short taps show the compressed lens before the restore transition.
      releaseFrame=requestAnimationFrame(()=>{
        releaseFrame=0;
        lens.dataset.pressed='false';
        if(isTouch)hideTimer=setTimeout(hide,220);
      });
    }
    rail.addEventListener('pointerover',event=>{
      if(event.pointerType!=='touch'&&lastButton!==event.target.closest?.('button'))move(event);
    },{passive:true});
    rail.addEventListener('pointerdown',event=>move(event,true),{passive:true});
    rail.addEventListener('pointerup',release,{passive:true});
    rail.addEventListener('pointercancel',hide,{passive:true});
    rail.addEventListener('pointerleave',event=>{
      if(event.pointerType!=='touch')hide();
    },{passive:true});
    rail.addEventListener('focusin',event=>{
      if(lens.dataset.pressed!=='true'&&event.target.matches(':focus-visible'))move(event);
    });
    rail.addEventListener('focusout',event=>{
      if(!rail.contains(event.relatedTarget))hide();
    });
  }

  function installGlassOptics(clear,regular){
    // Each bevel resamples the same cached wallpaper from its screen position.
    // Layout changes update alignment. Input and video never start a raster loop.
    function attach(element,material){
      if(!element)return null;
      element.dataset.glassMaterial=material;
      const edge=make('span','glass-refraction');
      edge.setAttribute('aria-hidden','true');
      edge.append(make('span','glass-refraction-image'));
      element.prepend(edge);
      return element;
    }
    const surfaces=[...clear.map(el=>attach(el,'clear')),...regular.map(el=>attach(el,'regular'))].filter(Boolean);
    const workspace=$('glassWorkspace');
    const holders=[$('leftRail'),$('glassFooter')].filter(Boolean);
    let frame=0,viewportSize='';
    function align(){
      frame=0;
      const viewport=body.getBoundingClientRect();
      const size=viewport.width+'x'+viewport.height;
      const positions=surfaces.map(element=>[element,element.getBoundingClientRect()]);
      if(size!==viewportSize){
        viewportSize=size;
        body.style.setProperty('--optics-width',viewport.width+'px');
        body.style.setProperty('--optics-height',viewport.height+'px');
      }
      for(const [element,rect] of positions){
        element.style.setProperty('--optics-x',rect.left-viewport.left+'px');
        element.style.setProperty('--optics-y',rect.top-viewport.top+'px');
        element.style.setProperty('--optics-center-x',(rect.left-viewport.left+rect.width/2)+'px');
        element.style.setProperty('--optics-center-y',(rect.top-viewport.top+rect.height/2)+'px');
      }
    }
    function schedule(){
      if(!frame)frame=requestAnimationFrame(align);
    }
    const observer=new ResizeObserver(schedule);
    for(const element of [body,workspace,...surfaces])if(element)observer.observe(element);
    for(const holder of holders)holder.addEventListener('scroll',schedule,{passive:true});
    window.addEventListener('resize',schedule,{passive:true});
    schedule();
  }
})();
