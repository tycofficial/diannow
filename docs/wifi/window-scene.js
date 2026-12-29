(() => {
  'use strict';
  const ui=window.diannowWindowTools;if(!ui)return;
  const $=id=>document.getElementById(id);
  const make=(tag,cls,text)=>{const el=document.createElement(tag);if(cls)el.className=cls;if(text)el.textContent=text;return el;};
  const main=$('glassScreen'),video=$('screen'),button=make('button');button.id='windowWorkspace';button.type='button';ui.decorate(button,'appWindow','选择程序',true);
  button.setAttribute('aria-controls','windowPicker');button.setAttribute('aria-haspopup','dialog');
  $('quickApps').after(button);
  const dialog=ui.modal('应用窗口');dialog.id='windowPicker';
  // Put the same action before the quality controls, even in a compact settings drawer.
  const shortcut=make('button','window-chooser-shortcut','选择程序');
  shortcut.type='button';shortcut.id='pickWindowNow';shortcut.setAttribute('aria-controls','windowPicker');
  shortcut.setAttribute('aria-haspopup','dialog');
  shortcut.append(make('span','','全屏应用窗口 ›'));
  shortcut.onclick=()=>button.click();
  function mountShortcut(){
    $('settingsPanel')?.querySelector?.('.panelTitle')?.after?.(shortcut);
  }
  if(document.readyState==='loading'||document.readyState==='interactive')document.addEventListener('DOMContentLoaded',mountShortcut,{once:true});
  else mountShortcut();
  const build=document.currentScript?.src?.match(/[?&]v=([0-9]+)/)?.[1];
  const brand=document.querySelector?.('.glass-brand h1');
  if(build&&brand)brand.dataset.build=build;
  let requestedPicker=window.diannowMode?.pickWindows===true;
  if(requestedPicker){
    try{
      const here=new URL(location.href);
      here.searchParams.delete('windows');history.replaceState(history.state,'',here.href);
    }catch{}
  }
  let listChannel=null;
  const back=make('button','window-return','返回原桌面'),list=make('div','window-list'),hint=make('p','glass-hint');
  const workspaceHint=make('p','glass-hint');workspaceHint.hidden=true;
  const zoom=make('button','window-return','放大到可用空间');let fill=false;
  const refresh=make('button','window-return','刷新窗口画面');
  const rendering=make('select'),renderLabel=make('label','window-render-label','窗口画面');
  const quality=make('select'),qualityLabel=make('label','window-render-label','窗口清晰度');
  const rate=make('select'),rateLabel=make('label','window-render-label','窗口目标帧率');
  const qualityKey='diannow.window-quality',rateKey='diannow.window-fps';
  for(const [value,label] of [['video','连续画面'],['tiles','控件和图块']]){
    const option=make('option','',label);option.value=value;rendering.append(option);
  }
  for(const [value,label] of [['2k','2K · 2560 × 1440'],['4k','4K · 3840 × 2160']]){
    const option=make('option','',label);option.value=value;quality.append(option);
  }
  for(const value of ['120','60']){
    const option=make('option','',value+' fps');option.value=value;rate.append(option);
  }
  quality.value='2k';rate.value='60';
  try{
    const saved=sessionStorage.getItem(qualityKey),fps=sessionStorage.getItem(rateKey);
    if(saved==='4k')quality.value='4k';
    if(fps==='120')rate.value='120';
    if(saved&&saved!==quality.value)sessionStorage.setItem(qualityKey,quality.value);
    if(fps&&fps!==rate.value)sessionStorage.setItem(rateKey,rate.value);
  }catch{}
  qualityLabel.append(quality);rateLabel.append(rate);
  const profileHint=make('p','glass-hint','按窗口比例适配，实际帧率受源屏刷新率和浏览器限制。');
  renderLabel.append(rendering);back.type=zoom.type=refresh.type='button';back.hidden=zoom.hidden=refresh.hidden=true;
  const body=make('div','window-picker-body'),library=make('section','window-library'),options=make('section','window-settings');
  const toolbar=make('div','window-picker-actions');
  const full=make('button','window-return','全屏应用窗口'),reload=make('button','window-reload','刷新列表');
  const heading=make('div','window-section-title'),count=make('strong','','选择程序');
  const phoneLayout=window.diannowMode?.clientKind==='phone';
  let fullNext=false,listRequest=0;
  function markFullscreen(active){
    fullNext=active;
    full.setAttribute('aria-pressed',String(active));
    full.textContent=active?'✓ 全屏应用窗口':'全屏应用窗口';
  }
  full.type=reload.type='button';full.id='windowFull';full.setAttribute('aria-pressed','false');
  full.onclick=()=>{
    if(window.diannowLid?.restricted?.())return;
    if(token&&!selecting){ui.closePanel();$('compact')?.click();return;}
    markFullscreen(!fullNext);
  };
  const fontLabel=make('label','window-render-label','窗口字号'),fontScale=make('select');
  const fontKey='diannow.window-text.'+(window.diannowMode?.touchTablet?'tablet':window.diannowMode?.clientKind||'desktop');
  const textSteps=[100,115,125,135,150,175,200];
  fontScale.id='windowTextScale';fontScale.setAttribute('aria-label','窗口字号');
  for(const value of ['auto',...textSteps.map(String)]){
    const label=value==='auto'?'自动 · '+Math.round(defaultTextZoom()*100)+'%':value+'%';
    const option=make('option','',label);option.value=value;fontScale.append(option);
  }
  fontScale.value='auto';
  try{
    const saved=localStorage.getItem(fontKey);
    if(textSteps.some(n=>String(n)===saved))fontScale.value=saved;
  }catch{}
  fontLabel.append(fontScale);
  const railPicker=make('button'),scaleGroup=make('div','window-scale-group');
  railPicker.type='button';railPicker.id='quickWindowPicker';
  ui.decorate(railPicker,'appWindow','窗口',true);
  railPicker.title='选择应用窗口';railPicker.setAttribute('aria-label',railPicker.title);
  railPicker.setAttribute('aria-controls','windowPicker');railPicker.setAttribute('aria-haspopup','dialog');
  railPicker.onclick=()=>button.click();
  scaleGroup.setAttribute('role','group');scaleGroup.setAttribute('aria-label','窗口字号');
  const effectiveSize=()=>fontScale.value==='auto'?Math.round(defaultTextZoom()*100):Number(fontScale.value);
  function scaleControl(id,label,title,direction){
    const control=make('button','',label);control.id=id;control.type='button';
    control.title=title;control.setAttribute('aria-label',title);
    control.onclick=()=>{
      const current=effectiveSize();
      const next=direction===0?'auto':(direction>0?textSteps.find(n=>n>current):[...textSteps].reverse().find(n=>n<current));
      if(next==null||String(next)===fontScale.value)return;
      fontScale.value=String(next);fontScale.onchange();
    };
    scaleGroup.append(control);
    return control;
  }
  const larger=scaleControl('windowTextPlus','A＋','调大窗口字号',1);
  const sizeReadout=scaleControl('windowTextAuto','','恢复自动字号',0);
  const smaller=scaleControl('windowTextMinus','A−','调小窗口字号',-1);
  function showTextScale(){
    const value=effectiveSize(),auto=fontScale.value==='auto';
    larger.disabled=value>=textSteps[textSteps.length-1];smaller.disabled=value<=textSteps[0];
    sizeReadout.textContent=value+'%';
    sizeReadout.setAttribute('aria-label','窗口字号 '+value+'%，点按恢复自动');
    sizeReadout.setAttribute('aria-pressed',String(auto));
    fontScale.options[0].textContent='自动 · '+Math.round(defaultTextZoom()*100)+'%';
  }
  // This anchor stays in the right rail when the movie button floats.
  $('pointerMode')?.before(railPicker,scaleGroup);
  showTextScale();
  window.addEventListener('resize',showTextScale,{passive:true});
  fontScale.onchange=()=>{
    showTextScale();
    try{localStorage.setItem(fontKey,fontScale.value);}catch{}
    lastFullViewportPixels=null;correctedFit=null;
    if(native&&token&&!selecting){
      ui.closePanel();requestFit();
      window.diannowNotice?.('窗口重新排版，画质保持不变');
    }
  };
  const fitLabel=make('label','window-render-label','屏幕适配'),fitChoice=make('select');
  for(const [value,text] of [['contain','完整显示 · 不裁切'],['cover','铺满 · 可能裁边']]){
    const option=make('option','',text);option.value=value;fitChoice.append(option);
  }
  fitLabel.append(fitChoice);fitLabel.hidden=!window.diannowMediaLayout?.setFit;
  fitChoice.onchange=()=>window.diannowMediaLayout?.setFit?.(fitChoice.value);
  hint.setAttribute('role','status');hint.hidden=true;list.setAttribute('aria-label','正在运行的程序');
  const jump=make('button','window-return window-jump','画质与适配');jump.type='button';
  function settingsVisible(active){
    dialog.dataset.settings=String(active);
    jump.textContent=active?'选择程序':'画质与适配';
    jump.setAttribute('aria-pressed',String(active));
    body.scrollTop=0;
  }
  jump.onclick=()=>settingsVisible(dialog.dataset.settings!=='true');
  toolbar.append(full,jump,back,zoom,refresh);
  const readTip=make('p','window-read-tip','点「手机适配」按手机比例排版，临时使用独立竖屏。返回桌面后自动还原。');
  function showReading(){
    const show=phoneLayout&&isQuiet()&&window.diannowQuietQuality?.cap?.()==='480'&&
      rendering.value==='video'&&!window.diannowLid?.restricted?.()&&innerHeight>innerWidth;
    readTip.hidden=!show;
    library.classList.toggle('with-reading',!!show);
  }
  heading.append(count,reload);library.append(heading,readTip,hint,list);
  window.addEventListener('resize',showReading,{passive:true});
  window.addEventListener('diannow-quiet-quality',showReading);
  options.append(make('strong','','画面与适配'),fontLabel,fitLabel,renderLabel,qualityLabel,rateLabel,profileHint,workspaceHint);
  body.append(library,options);dialog.append(toolbar,body);
  const quietProfile=window.diannowQuietQuality?.mount(qualityLabel);
  rendering.onchange=()=>{
    showReading();
    const continuous=rendering.value==='video';
    fontLabel.hidden=!continuous;
    qualityLabel.hidden=rateLabel.hidden=profileHint.hidden=!continuous||isQuiet();
    if(quietProfile)quietProfile.hidden=!isQuiet();
  };
  rendering.onchange();
  window.addEventListener('diannow-quiet-mode',()=>{
    rendering.onchange();window.diannowWindowPresentation('');requestFit();
  });
  zoom.onclick=()=>{fill=!fill;zoom.textContent=fill?'使用原窗口尺寸':'放大到可用空间';fit();ui.closePanel();};
  const viewport=make('div','window-viewport'),paper=make('div','window-paper'),canvas=make('canvas'),widgets=make('div','window-widgets');
  viewport.id='windowSurface';viewport.hidden=true;viewport.tabIndex=0;viewport.setAttribute('aria-label','Windows 应用窗口');
  const cursor=make('div','window-cursor');cursor.hidden=true;cursor.setAttribute('aria-hidden','true');
  cursor.append($('remoteCursor').querySelector('svg').cloneNode(true));
  const candidate=make('img','window-ime-candidate');
  candidate.hidden=true;candidate.draggable=false;candidate.alt='Windows 输入法候选';
  paper.append(canvas,widgets);viewport.append(paper,candidate);main.append(viewport,cursor);
  const ctx=canvas.getContext('2d'),nodes=new Map(),buttons=new Map();
  const info=make('span','window-state');info.id='windowState';$('status').after(info);
  let token='',selected=null,connection=null,renderChannel=null,size=null,serial=0,mutation=0,processing=Promise.resolve(),recovering=false,lastSceneAt=-Infinity;
  window.diannowWindowAlive=(ch,age)=>ch===connection&&!!token&&performance.now()-lastSceneAt<age;
  let targetPoint=null,firstFrameTimer=0,firstFrameRetry=0,firstFramePoll=0,selecting=false;
  let heartbeat=false;
  window.diannowWindowHeartbeat=()=>native&&!selecting&&!!token&&heartbeat;
  let pendingScroll=null,scrollBusy=false,scrollTimer=null,scrollEndTimer=0,lastScrollSent=-Infinity;
  let scrollCommit=null,scrollTail=null,scrollCheckpointAt=0;
  let scrollTotal=0,scrollSequence=0,suppressTapUntil=0;
  let native=false,resizeTimer=0,frameCallback=null,layoutSignature='';
  let lastFullViewportPixels=null,fitFlight=null,fitOwner=false,correctionTimer=0,correctedFit=null;
  let workspace='',workspaceDetails='',quietSource='';
  let cachedMainRect=null,cachedPaperRect=null;
  let refreshAvailable=false,refreshPending=null;
  let cursorPoint={x:.5,y:.5},padAnchor=null,drag=null,gestureSequence=0;
  let imeRect=null,imeRevision=0;
  let pendingDrag=null,dragFrame=0;
  let pendingHover=null,hoverTimer=0,hoverSequence=0;
  const touches=new Map();
  window.diannowWindowPointerRange=()=>window.diannowWindowActive?paper.getBoundingClientRect():null;
  let savedWindow=null;
  try{
    const key=sessionStorage.getItem('diannow.selected-window');
    if(/^[a-f0-9]{20}$/.test(key||''))savedWindow=key;
  }catch{}
  function remember(key){try{if(key)sessionStorage.setItem('diannow.selected-window',key);else sessionStorage.removeItem('diannow.selected-window');}catch{}}
  const editor=ui.modal('编辑文本'),field=make('textarea'),commit=make('button','window-return','提交到 Windows');
  field.setAttribute('aria-label','窗口控件文本');field.maxLength=2048;editor.append(field,commit);
  function status(text){if(info.textContent!==text)info.textContent=text;}
  function windowStatus(){
    return (selected?.name||'应用窗口')+(size?' · '+size.join(' × '):'')+(workspace?' · '+workspace:'');
  }
  function isQuiet(){return window.diannowQuiet?.mode?.()==='fake_off';}
  window.diannowWindowTargetFps=()=>isQuiet()?window.diannowQuietQuality?.targetFps?.():Number(rate.value);
  window.diannowWindowPresentation=value=>{
    workspaceHint.textContent=[isQuiet()?(typeof quietSource==='string'&&quietSource?quietSource:workspace):workspaceDetails,value].filter(Boolean).join(' · ');
  };
  function updateWorkspace(reply){
    const label=reply?.monitor==='virtual'?'独立屏':reply?.monitor==='desktop'?'主屏':'';
    const pixels=reply?.monitorSize,fps=reply?.targetFps;
    const dimensions=Array.isArray(pixels)&&pixels.length===2&&pixels.every(n=>Number.isSafeInteger(n)&&n>0)?pixels.join(' × '):'';
    const limit=Number.isFinite(fps)&&fps>0&&Math.round(fps)<Number(rate.value)?'源端上限 '+Math.round(fps)+' fps':'';
    const changed=workspace!==label;workspace=label;
    window.diannowQuietQuality?.windowSource?.(reply);
    quietSource=[label,dimensions,reply?.modeNote].filter(Boolean).join(' · ');
    workspaceHint.hidden=!workspace;
    workspaceDetails=workspace?[label,dimensions,limit].filter(Boolean).join(' · '):'';
    window.diannowWindowPresentation('');
    if(changed&&size&&!selecting&&!refreshPending)status(windowStatus());
  }
  function clearRefresh(){
    if(refreshPending)clearTimeout(refreshPending.timer);
    refreshPending=null;refresh.disabled=false;
  }
  function finishRefresh(request,message){
    if(refreshPending!==request)return;
    clearRefresh();status(message);
    const active=token;
    setTimeout(()=>{if(active===token&&size&&!refreshPending&&info.textContent===message)status(windowStatus());},2600);
  }
  refresh.onclick=async()=>{
    if(refresh.hidden||refreshPending||!token||connection!==window.diannowAppChannel?.())return;
    const request={started:performance.now(),presented:false,acknowledged:false,timer:0};
    refreshPending=request;refresh.disabled=true;ui.closePanel();status('正在刷新窗口画面…');
    try{
      const reply=await ui.request('winRefresh',{window:token});
      if(refreshPending!==request)return;
      if(reply.ok!==true)throw Error('电脑未能刷新窗口画面');
      request.acknowledged=true;
      if(request.presented)finishRefresh(request,'已收到新的窗口画面');
      else if(typeof video.requestVideoFrameCallback!=='function')finishRefresh(request,'电脑已提交窗口画面刷新');
      else request.timer=setTimeout(()=>finishRefresh(request,'已请求刷新，暂未收到新的窗口画面'),4000);
    }catch(error){finishRefresh(request,error.message);}
  };
  function placeWindowPicture(){
    if(!size||viewport.hidden)return false;
    const r=viewport.getBoundingClientRect();
    if(!r.width||!r.height)return false;
    const layout=window.diannowMediaLayout,frame=layout?.rect(r,size[0],size[1]);
    const scale=frame?frame.width/size[0]:Math.min(native||fill?Infinity:1,r.width/size[0],r.height/size[1]);
    const left=frame?frame.left-r.left:(r.width-size[0]*scale)/2;
    const top=frame?frame.top-r.top:(r.height-size[1]*scale)/2;
    paper.style.width=size[0]+'px';paper.style.height=size[1]+'px';
    paper.style.left=left+'px';paper.style.top=top+'px';
    paper.style.transform='scale('+scale+')';
    cachedMainRect=main.getBoundingClientRect();
    cachedPaperRect={left:r.left+left,top:r.top+top,width:size[0]*scale,height:size[1]*scale};
    return true;
  }
  function followWindowPicture(p){
    if(size&&window.diannowMediaLayout?.follow(viewport.getBoundingClientRect(),...size,p)){
      placeWindowPicture();fitCandidate();
    }
  }
  function fit(){
    if(!placeWindowPicture())return;
    paintCursor();
    fitCandidate();
    checkWindowFit();
  }
  function targetPixels(){
    const mainBox=main.getBoundingClientRect(),client=window.diannowMode?.clientKind;
    const box=native&&!selecting&&!viewport.hidden?viewport.getBoundingClientRect():null;
    const r=box?.width>0&&box.height>0?box:mainBox;
    const mobile=client==='phone'||client==='iPad'||window.diannowMode?.touchTablet;
    // Size the Windows layout in CSS pixels. A new stream cap must not shrink
    // text or move controls. A narrow phone needs room for desktop app chrome.
    const density=mobile?Math.min(1.2,Math.max(1,window.devicePixelRatio||1)):1;
    const textZoom=fontScale.value==='auto'?defaultTextZoom():Number(fontScale.value)/100;
    const base=Math.max(density,client==='phone'&&r.width>0?440/r.width:1);
    const scale=base/textZoom;
    const even=n=>Math.max(2,2*Math.round(n*scale/2));
    const dimensions={width:even(r.width),height:even(r.height)};
    const orientation=window.screen?.orientation?.type?.split('-')[0];
    if(r.width>0&&r.height>0&&!main.closest('.with-panel'))lastFullViewportPixels={...dimensions,orientation};
    // Measure immediately after focus mode expands the canvas. A docked
    // keyboard changes the visible box only, never the remote window layout.
    const sameOrientation=!orientation||!lastFullViewportPixels?.orientation||orientation===lastFullViewportPixels.orientation;
    const pixels=sameOrientation&&main.closest('.with-panel:not(.with-window-picker)')?(lastFullViewportPixels??dimensions):dimensions;
    const limit=isQuiet()?Math.min(1,2560/Math.max(pixels.width,pixels.height),1440/Math.min(pixels.width,pixels.height)):1;
    const fit=n=>Math.max(2,2*Math.floor(n*limit/2));
    return {width:fit(pixels.width),height:fit(pixels.height),phone:client==='phone',matchAspect:true,browserFit:true,
      ...(isQuiet()&&fontScale.value!=='auto'?{windowZoom:Number(fontScale.value)}:{}),
      quality:!isQuiet()&&quality.value==='4k'?'4k':'2k',fps:window.diannowWindowTargetFps()===120?120:60};
  }
  function defaultTextZoom(){
    const mode=window.diannowMode;
    if(mode?.clientKind!=='desktop'||mode.touchTablet)return 1;
    // The browser reports logical screen pixels, not physical inches. Use
    // the screen so opening a side panel cannot change the selected zoom.
    const width=window.screen?.width||window.innerWidth||1440;
    return width<=1680?1.35:width<=1920?1.25:1.1;
  }
  function fitSignature({width,height,quality,fps,windowZoom}){
    return quality+' '+fps+' '+width+'×'+height+' '+(window.diannowQuietQuality?.cap?.()||'normal')+
      ' '+(windowZoom||0)+' '+(window.diannowQuietQuality?.revision?.()||0);
  }
  function canFit(){
    return native&&!selecting&&token&&!document.hidden&&!main.closest('.with-panel:not(.with-window-picker)');
  }
  function needsCorrection(pixels){
    if(!fitOwner||!size||layoutSignature!==fitSignature(pixels))return false;
    const error=Math.abs(size[0]*pixels.height/(size[1]*pixels.width)-1);
    if(correctedFit&&Math.abs(pixels.width-correctedFit.width)<=12&&Math.abs(pixels.height-correctedFit.height)<=12){
      if(error<=.04)correctedFit.aligned=true;
      // If Windows replaces a landscape fit with an unrelated portrait
      // surface after focus, repair that new shape too. Ignore codec jitter.
      const changed=Math.abs(size[0]/size[1]/correctedFit.aspect-1)>.18;
      if(!correctedFit.aligned&&(!changed||correctedFit.attempts>=2))return false;
    }
    return error>.08;
  }
  function checkWindowFit(){
    clearTimeout(correctionTimer);
    if(!canFit()||fitFlight)return;
    const pixels=targetPixels();
    if(!needsCorrection(pixels))return;
    const active=token,signature=fitSignature(pixels);
    correctionTimer=setTimeout(()=>{
      if(active===token&&canFit()&&fitSignature(targetPixels())===signature)requestFit(signature);
    },Math.max(1000,(correctedFit?.at??-Infinity)+6000-performance.now()));
  }
  function requestFit(correction=''){
    clearTimeout(resizeTimer);
    if(!canFit())return;
    const active=token;
    resizeTimer=setTimeout(async()=>{
      if(active!==token||!canFit()||fitFlight)return;
      const pixels=targetPixels(),signature=fitSignature(pixels);
      const repairing=signature===correction&&needsCorrection(pixels);
      if(signature===layoutSignature&&!repairing)return;
      if(repairing)correctedFit={...pixels,at:performance.now(),aligned:false,aspect:size[0]/size[1],
        attempts:correctedFit?.signature===signature&&!correctedFit.aligned?correctedFit.attempts+1:1,signature};
      else correctedFit=null;
      const flight={};fitFlight=flight;layoutSignature=signature;
      try{
        const reply=await ui.request('winFit',{window:active,...pixels});
        if(fitFlight!==flight)return;
        fitOwner=reply.fitOwner===true;
        if(fitSignature(targetPixels())!==signature)return;
        updateWorkspace(reply);
      }catch{
        if(fitFlight===flight)layoutSignature='';
      }finally{
        if(fitFlight===flight){
          fitFlight=null;
          if(canFit()&&fitSignature(targetPixels())!==signature)requestFit();
          else checkWindowFit();
        }
      }
    },correction?0:300);
  }
  quality.onchange=rate.onchange=()=>{
    if(isQuiet())return;
    try{sessionStorage.setItem(qualityKey,quality.value);sessionStorage.setItem(rateKey,rate.value);}catch{}
    if(native&&!selecting&&token){
      ui.closePanel();requestFit();
    }
  };
  function updateViewportLayout(){
    targetPixels();
    fit();
    requestFit();
  }
  let viewportFrame=0;
  function viewportChanged(){
    if(viewportFrame)return;
    viewportFrame=requestAnimationFrame(()=>{
      viewportFrame=0;
      updateViewportLayout();
    });
  }
  const windowLayoutObserver=new ResizeObserver(viewportChanged);
  windowLayoutObserver.observe(main);
  windowLayoutObserver.observe(viewport);
  window.addEventListener('resize',viewportChanged,{passive:true});
  window.visualViewport?.addEventListener('resize',viewportChanged,{passive:true});
  screen.orientation?.addEventListener?.('change',viewportChanged);
  window.addEventListener('orientationchange',viewportChanged,{passive:true});
  window.addEventListener('diannow-media-fit',fit);
  function clear(){
    window.diannowQuietQuality?.clearFrame?.();
    clearTimeout(firstFrameRetry);firstFrameRetry=0;
    clearTimeout(firstFramePoll);firstFramePoll=0;heartbeat=false;
    targetPoint=null;
    clearTimeout(scrollEndTimer);scrollEndTimer=0;scrollTotal=0;scrollSequence=0;
    scrollCommit=null;scrollTail=null;pendingScroll=null;scrollCheckpointAt=0;
    clearTimeout(scrollTimer);scrollTimer=null;lastScrollSent=-Infinity;
    window.diannowReleaseWindowPad?.(viewport);
    pendingHover=null;clearTimeout(hoverTimer);hoverTimer=0;
    hoverSequence=0;
    pendingDrag=null;cancelAnimationFrame(dragFrame);dragFrame=0;
    clearTimeout(resizeTimer);
    clearTimeout(correctionTimer);
    cachedMainRect=cachedPaperRect=null;
    fitFlight=null;fitOwner=false;correctedFit=null;
    if(frameCallback!==null)video.cancelVideoFrameCallback?.(frameCallback);
    frameCallback=null;native=false;layoutSignature='';drag=null;touches.clear();cursor.hidden=true;
    clearRefresh();refreshAvailable=false;refresh.hidden=true;hideCandidate();
    canvas.hidden=false;widgets.hidden=false;
    clearTileFrame();tileRevision=null;serial=0;processing=Promise.resolve();
    updateWorkspace(null);
  }
  function mode(on){
    document.body.classList.toggle('window-view',on);
    document.body.classList.toggle('window-video',on&&native);
    viewport.hidden=!on;back.hidden=!on;zoom.hidden=!on||native||!!window.diannowMediaLayout;
    window.diannowMediaLayout?.setWindowView?.(on);
    refresh.hidden=!on||!native||!refreshAvailable;
    if(on){
      padAnchor=window.diannowWindowPadAnchor?.();
      window.diannowUpdateWindowPointerMode($('pointerMode')?.getAttribute('aria-pressed')==='true');
    }else cursor.hidden=true;
    video.setAttribute('aria-label',on&&native?'Windows 应用窗口画面':'远程电脑完整桌面，支持点击和拖动');
    window.diannowSetWindowView(on,native);
  }
  // One shared media track carries both views. Keep the handoff local to
  // that view, independent of connection progress and its retry button.
  let handoff=null,switchScene,switchCaption,switchDetail,switchAction;
  function finishSwitch(turn=handoff){
    if(!turn||turn!==handoff)return;
    handoff=null;
    clearInterval(turn.tick);clearTimeout(turn.poll);clearTimeout(turn.retry);
    if(turn.frame!=null)video.cancelVideoFrameCallback?.(turn.frame);
    switchScene.hidden=true;
    switchAction.onclick=null;
    main.setAttribute('aria-busy','false');
  }
  function updateSwitch(turn,step){
    if(!turn||turn!==handoff)return;
    if(step)turn.step=step;
    if(document.hidden||turn.ch.readyState!=='open'||window.diannowCameraActive){
      finishSwitch(turn);return;
    }
    const seconds=Math.floor((performance.now()-turn.start)/1000);
    switchDetail.textContent=turn.step+(seconds>=1?' · '+seconds+' 秒':'');
    switchAction.hidden=seconds<3||turn.mode==='desktop';
    switchScene.hidden=/轻点画面|点击画面/.test($('overlay')?.textContent||'');
  }
  function startSwitch(mode,ch){
    finishSwitch();
    if(!ch||ch.readyState!=='open'||document.hidden)return null;
    if(!switchScene){
      switchScene=make('div','link-scene view-transition');switchScene.id='viewTransition';
      const block=make('div','link-content'),orbit=make('div','link-orbit');
      orbit.setAttribute('aria-hidden','true');
      orbit.append(make('i','link-halo'),make('i','link-ribbon'),make('i','link-ribbon link-inner'),make('i','view-symbol'));
      switchCaption=make('div','link-caption');switchCaption.setAttribute('role','status');
      switchDetail=make('div','link-detail');
      switchAction=make('button','link-retry','返回桌面');switchAction.type='button';
      block.append(orbit,switchCaption,switchDetail,switchAction);switchScene.append(block);
      main.append(switchScene);
    }
    const turn=handoff={mode,ch,start:performance.now()};
    switchScene.dataset.mode=mode;
    switchCaption.textContent=mode==='desktop'?'返回电脑桌面':mode==='reading'?'切换到阅读模式':'切换到应用窗口';
    switchAction.onclick=()=>{if(turn===handoff)desktop();};
    main.setAttribute('aria-busy','true');
    updateSwitch(turn,mode==='desktop'?'正在恢复桌面':'正在调整窗口');
    turn.tick=setInterval(()=>updateSwitch(turn),500);
    return turn;
  }
  window.diannowViewChanging=()=>!!handoff;
  window.diannowSwitchGrace=ch=>!!handoff&&handoff.ch===ch&&ch?.readyState==='open'&&
    performance.now()-handoff.start<8000;
  const playedFrames=()=>{
    const q=video.getVideoPlaybackQuality?.();
    return q?q.totalVideoFrames-(q.droppedVideoFrames||0):video.webkitDecodedFrameCount;
  };
  function watchDesktop(turn,previous){
    if(!turn||turn!==handoff)return;
    let count=playedFrames(),time=video.currentTime,lastKey='',observations=0;
    const current=()=>handoff===turn&&!document.hidden&&!window.diannowCameraActive;
    function accept(width,height){
      if(!current()||!(width>0&&height>0))return;
      const age=performance.now()-turn.start;
      // winEnd is ordered on the input channel, but media can still have
      // pictures from the previous window in flight when the reply arrives.
      if(!turn.ack&&age<1800)return;
      const key=width+'x'+height;
      observations=key===lastKey?observations+1:1;lastKey=key;
      const changed=width!==previous[0]||height!==previous[1];
      const expected=turn.ack?.desktopSize;
      if(expected&&(width!==expected[0]||height!==expected[1])){
        if(!changed||age<1500||observations<2)return;
      }
      if(!changed&&(age<90||observations<2&&age<600))return;
      if(!turn.ack&&observations<2)return;
      finishSwitch(turn);
    }
    function observe(){
      if(!current()||!video.requestVideoFrameCallback)return;
      try{turn.frame=video.requestVideoFrameCallback((_,meta)=>{
        turn.frame=null;
        if(!current())return;
        accept(meta?.width||video.videoWidth,meta?.height||video.videoHeight);
        observe();
      });}catch{turn.frame=null;}
    }
    function poll(){
      if(!current())return;
      const age=performance.now()-turn.start,now=playedFrames();
      const advanced=Number.isFinite(now)&&Number.isFinite(count)?now>count:video.currentTime>time;
      count=now;time=video.currentTime;
      if(video.readyState>=2&&advanced&&(turn.frame==null||age>1100))accept(video.videoWidth,video.videoHeight);
      if(!current())return;
      if(age>=8000){
        // Hand a genuinely stalled desktop back to normal playback recovery.
        finishSwitch(turn);status('桌面画面尚未更新，正在重试');return;
      }
      turn.poll=setTimeout(poll,160);
    }
    observe();turn.poll=setTimeout(poll,160);
    turn.retry=setTimeout(()=>{
      if(!current())return;
      if(!turn.ack&&turn.ch===window.diannowAppChannel?.())sendWinEnd(true,turn.ch,turn);
      window.diannowRetryDesktopFrame?.();
      updateSwitch(turn,'正在重新请求画面');
    },1800);
  }
  let endSeq=0;
  function sendWinEnd(resume,ch,turn=null){
    const payload={resume,anchor:window.diannowWindowPadAnchor?.()};
    const current=window.diannowAppChannel?.();
    if(current?.readyState==='open'&&(!ch||ch===current)){
      ui.request('winEnd',payload).then(reply=>{
        if(!turn||turn!==handoff||!reply?.ok)return;
        turn.ack=reply;
        updateSwitch(turn,'正在接收桌面画面');
      }).catch(()=>{});
      return true;
    }
    const target=ch?.readyState==='open'?ch:current?.readyState==='open'?current:null;
    if(!target)return false;
    try{
      target.send(JSON.stringify({type:'winEnd',id:'win-end-'+(++endSeq),...payload}));
      return true;
    }catch{return false;}
  }
  function desktop(message=''){
    const activeChannel=connection;
    const previous=native&&size?size.slice():[video.videoWidth,video.videoHeight];
    const resume=!document.hidden&&!window.diannowCameraActive;
    const returning=resume&&!!(selected||token||selecting||window.diannowWindowActive);
    finishSwitch();
    const turn=returning?startSwitch('desktop',activeChannel):null;
    savedWindow=null;
    ++mutation;clearTimeout(firstFrameTimer);selecting=false;selected=null;token='';connection=null;renderChannel=null;
    $('desktopInput').inert=false;
    remember(null);
    sendWinEnd(resume,activeChannel,turn);
    mode(false);clear();status(message);
    if(turn)watchDesktop(turn,previous);
    if(document.body.classList.contains('focusMode'))$('restoreTools')?.click();
    if(!window.diannowCameraActive)$('desktopInput').focus({preventScroll:true});
  }
  function leavePage(){
    finishSwitch();
    const activeChannel=connection,hadWindow=Boolean(selected||token||selecting);
    savedWindow=null;
    remember(null);
    if(!hadWindow)return;
    ++mutation;clearTimeout(firstFrameTimer);selecting=false;selected=null;token='';connection=null;renderChannel=null;
    $('desktopInput').inert=false;
    sendWinEnd(false,activeChannel);
    clear();mode(false);status('');
  }
  window.diannowReturnToDesktop=(keepCamera=false)=>{
    if(!keepCamera)window.diannowStopHostCamera?.();
    desktop();
  };
  function pauseWindow(){
    finishSwitch();
    if(!selected)return;
    savedWindow=selected.key;
    ++mutation;clearTimeout(firstFrameTimer);selecting=false;selected=null;token='';connection=null;renderChannel=null;
    $('desktopInput').inert=false;clear();mode(false);status('');
  }
  let keyboardError=false,receiptNumber=0,receiptTimer;
  const hardwareKeys=()=>window.diannowWindowHardwareKeys?.()===true;
  window.diannowWindowSelecting=()=>selecting;
  async function act(data,quiet=false){
    const active=token;if(!active)return false;
    const now=performance.now(),keyboard=data.kind==='keyState';
    const receipt=quiet?0:++receiptNumber;
    // scrollBy only acknowledges queueing. Keep it out of real action times.
    const timed=!quiet||['keyState','insert','down','up','scroll','imeClick'].includes(data.kind);
    const finish=timed&&data.kind!=='scrollBy'?window.diannowWindowActionTiming?.():null;
    if(!quiet){clearTimeout(receiptTimer);status('等待 Windows 回执');}
    try{
      await ui.request('winAct',{window:active,...data});
      finish?.(token===active);
      if(token!==active)return false;
      lastSceneAt=performance.now();
      if(keyboard&&data.down&&keyboardError){keyboardError=false;status(selected?.name||'应用窗口');}
      if(!quiet&&receipt===receiptNumber){
        const text='Windows 已响应 · '+Math.round(lastSceneAt-now)+' ms';
        status(text);
        receiptTimer=setTimeout(()=>{
          if(token===active&&receipt===receiptNumber&&info.textContent===text)status(windowStatus());
        },5200);
      }
      return true;
    }catch(e){
      finish?.(false);
      if(token===active&&data.kind!=='releaseKeys'){if(keyboard)keyboardError=true;status(e.message);}
      return false;
    }
  }
  function place(key,model){
    nodes.set(key,model);let el=buttons.get(key);
    const interactive=model.role!=='text';
    if(!model.paint&&!interactive){el?.remove();buttons.delete(key);return;}
    if(!el){
      el=make(interactive?'button':'span','window-widget');el.dataset.node=key;
      if(interactive){el.type='button';el.onclick=e=>{
        e.stopPropagation();const n=nodes.get(key);if(!n||!n.enabled)return;
        if(n.role==='edit'&&Object.hasOwn(n,'value')){
          ui.openDialog(editor);field.value=n.value;field.focus();commit.onclick=async()=>{if(await act({kind:'text',node:key,value:field.value}))editor.close();};
        }else{
          if(typeof n.checked==='number'){
            if(el.dataset.changing==='true')return;
            el.dataset.changing='true';el.dataset.checked=n.checked===1?'0':'1';
            act({kind:'activate',node:key}).then(ok=>{
              if(!ok)el.dataset.checked=String(nodes.get(key)?.checked??n.checked);
              delete el.dataset.changing;
            });
          }else act({kind:'activate',node:key});
        }
      };}
      buttons.set(key,el);widgets.append(el);
    }
    const [x,y,w,h]=model.r;Object.assign(el.style,{left:x+'px',top:y+'px',width:w+'px',height:h+'px'});
    el.dataset.paint=model.paint?'yes':'no';el.dataset.role=model.role;el.setAttribute('aria-label',model.name||model.role);
    if(interactive)el.disabled=!model.enabled;
    if(model.paint){
      el.textContent=model.role==='edit'?(model.value||''):model.name;const rgb=(model.bg||'#eeeeee').slice(1).match(/../g).map(v=>parseInt(v,16));
      el.style.setProperty('--window-bg',model.bg||'#eee');el.style.setProperty('--window-fg',model.fg||(rgb[0]*.21+rgb[1]*.72+rgb[2]*.07>134?'#161616':'#f6f6f6'));
      el.style.fontSize=(model.font||Math.max(10,Math.min(17,Math.round(h*.48))))+'px';
      el.style.setProperty('--window-indent',(model.indent||0)+'px');
    }else el.textContent='';
    if(typeof model.checked==='number'){el.dataset.checked=String(model.checked);el.setAttribute('aria-pressed',String(model.checked===1));}
  }
  function tileImage(data){
    return new Promise((resolve,reject)=>{const img=new Image();img.onload=()=>resolve(img);img.onerror=()=>reject(Error('图块读取失败'));img.src='data:image/webp;base64,'+data;});
  }
  // ACKs and tiles have independent delivery order. Accept a newer tile
  // batch before its ACK, but never draw an older one over a newer frame.
  let tileRevision=null;
  function clearTileFrame(){
    size=null;nodes.clear();buttons.clear();widgets.replaceChildren();
    ctx.clearRect(0,0,canvas.width,canvas.height);
  }
  function advanceTileRevision(revision){
    if(!Number.isSafeInteger(revision)||revision<0)return;
    if(tileRevision!==null&&revision<=tileRevision)return;
    if(tileRevision!==null){
      clearTileFrame();
      window.diannowQuietQuality?.clearFrame?.();
    }
    tileRevision=revision;
  }
  window.addEventListener('diannow-quiet-quality',()=>{
    if(token&&!native)advanceTileRevision(window.diannowQuietQuality?.revision?.());
    if(token&&native)requestFit();
  });
  function consumeTile(packet){
    serial=packet.seq;
    if(connection?.readyState==='open')connection.send(JSON.stringify({type:'winConsumed',window:token,seq:serial}));
  }
  async function apply(packet,ch){
    const active=()=>packet.window===token&&(ch===connection||ch===renderChannel)&&packet.seq>serial;
    const stale=()=>Number.isSafeInteger(packet.quietRevision)&&
      packet.quietRevision<Math.max(tileRevision??0,window.diannowQuietQuality?.revision?.()??0);
    if(!active())return;
    if(stale()){consumeTile(packet);return;}
    advanceTileRevision(packet.quietRevision);
    let pieces;
    try{
      pieces=await Promise.all((packet.tiles||[]).map(async ([x,y,w,h,data])=>[x,y,w,h,data.startsWith('#')?data:await tileImage(data)]));
    }catch(error){
      if(!active())return;
      if(stale()){consumeTile(packet);return;}
      throw error;
    }
    if(!active())return;
    if(stale()){consumeTile(packet);return;}
    if(packet.size){
      size=packet.size;
      if(canvas.width!==size[0]||canvas.height!==size[1]){
        canvas.width=size[0];canvas.height=size[1];
      }
      fit();
    }
    for(const key of packet.remove||[]){buttons.get(key)?.remove();buttons.delete(key);nodes.delete(key);}
    for(const [key,node] of Object.entries(packet.nodes||{}))place(key,node);
    for(const [x,y,w,h,img] of pieces){
      if(typeof img==='string'){ctx.fillStyle=img;ctx.fillRect(x,y,w,h);}else ctx.drawImage(img,x,y,w,h);
    }
    consumeTile(packet);
    if(selecting){
      clearTimeout(firstFrameTimer);
      if(packet.moreTiles){const active=token;firstFrameTimer=setTimeout(()=>{if(token===active)desktop('窗口画面超时，已返回桌面');},10000);return;}
      selecting=false;$('desktopInput').inert=false;mode(true);fit();finishSwitch();viewport.focus({preventScroll:true});
    }
    if(!packet.moreTiles&&size)window.diannowQuietQuality?.tileFrame?.(connection,canvas.width,canvas.height);
    if(!info.textContent||info.textContent==='正在读取窗口…')status(selected?.name||'应用窗口');
  }
  const watched=new WeakSet();
  function observe(ch){
    if(!ch||watched.has(ch))return;watched.add(ch);
    ch.addEventListener('close',()=>{
      if(handoff?.ch===ch)finishSwitch();
      if(ch===connection){pauseWindow();return;}
      if(ch===renderChannel&&token&&selected){token='';status('正在恢复窗口图块');}
    },{once:true});
    ch.addEventListener('message',event=>{
      if(typeof event.data!=='string'||!event.data.includes('"windowDelta"')&&!event.data.includes('"windowIme"'))return;
      let p;try{p=JSON.parse(event.data);}catch{return;}
      if(!token||p.window!==token||(ch!==connection&&ch!==renderChannel))return;
      if(p.type==='windowIme'){if(ch===connection&&token&&!selecting)showCandidate(p);return;}
      if(p.type!=='windowDelta')return;
      lastSceneAt=performance.now();
      if(p.ended){desktop(typeof p.reason==='string'&&p.reason.length<=160?p.reason:'窗口已关闭，已返回桌面');return;}
      processing=processing.then(()=>apply(p,ch)).catch(()=>{if(token&&p.window===token&&(ch===connection||ch===renderChannel))desktop('窗口画面未能显示，已返回桌面');});
    });
  }
  function setNativeSize(width,height){
    if(!(width>0&&height>0)||(size?.[0]===width&&size?.[1]===height))return;
    window.diannowQuietQuality?.videoFrame?.(width,height);
    size=[width,height];fit();status(windowStatus());
  }
  function showNative(reply,id,previous){
    native=true;canvas.hidden=true;widgets.hidden=true;
    const started=performance.now(),selectedToken=token,ch=connection;
    const current=()=>id===mutation&&native&&token===selectedToken&&!!token&&connection===ch&&!document.hidden;
    let expected=reply.size;
    let lastCount=playedFrames(),lastTime=video.currentTime,hadData=video.readyState>=2;
    let candidate='',observations=0,usingCallbacks=typeof video.requestVideoFrameCallback==='function';
    function present(now,metadata,observed=true){
      if(!current())return;
      const width=metadata?.width??video.videoWidth,height=metadata?.height??video.videoHeight;
      if(!(width>0&&height>0))return;
      if(selecting){
        const elapsed=now-started,key=width+'x'+height;
        if(observed){observations=key===candidate?observations+1:1;candidate=key;}
        const same=width===previous[0]&&height===previous[1];
        const hasExpected=expected?.[0]>0&&expected?.[1]>0;
        const match=hasExpected&&width===expected[0]&&height===expected[1];
        // A shared track still has desktop frames in flight. Do not use
        // one old frame, a resize event or a wall-clock timeout as proof.
        if(same&&hasExpected&&!match)return;
        if(same&&reply.heartbeat===true&&(elapsed<90||observations<2&&elapsed<600))return;
        if(hasExpected&&!match&&(elapsed<1600||observations<2))return;
        clearTimeout(firstFrameTimer);clearTimeout(firstFrameRetry);clearTimeout(firstFramePoll);
        selecting=false;$('desktopInput').inert=false;
        mode(true);setNativeSize(width,height);finishSwitch();
        viewport.focus({preventScroll:true});requestFit();
      }else setNativeSize(width,height);
      lastSceneAt=now;
      const request=refreshPending;
      if(request&&now>=request.started){
        request.presented=true;
        if(request.acknowledged)finishRefresh(request,'已收到新的窗口画面');
      }
    }
    function observeFrame(){
      if(!usingCallbacks||!current())return;
      try{frameCallback=video.requestVideoFrameCallback((now,metadata)=>{
        if(!current())return;
        frameCallback=null;present(now,metadata);observeFrame();
      });}catch{usingCallbacks=false;}
    }
    function poll(){
      if(!current()||!selecting)return;
      const now=performance.now(),count=playedFrames();
      const advanced=Number.isFinite(count)&&Number.isFinite(lastCount)?count>lastCount:video.currentTime>lastTime;
      const resized=video.videoWidth!==previous[0]||video.videoHeight!==previous[1];
      if(video.readyState>=2&&(!usingCallbacks||now-started>1100)&&
          (advanced||!hadData||(!usingCallbacks&&resized&&observations===0))){
        present(now);
      }
      hadData=video.readyState>=2;lastCount=count;lastTime=video.currentTime;
      if(selecting&&now-started<10000)firstFramePoll=setTimeout(poll,160);
    }
    function retry(reveal){
      if(!current()||!selecting||ch?.readyState!=='open')return;
      if(video.paused)window.diannowResumeWindowPlayback?.();
      if(refreshAvailable&&!(ch.bufferedAmount>=4096)){
        // The host starts the shared track only after this idempotent
        // acknowledgement. A refresh alone cannot start a pending track.
        try{ch.send(JSON.stringify({type:'winConsumed',window:selectedToken,seq:0}));}catch{return;}
        ui.request('winRefresh',{window:selectedToken,...(reveal?{reveal:true}:{})}).then(result=>{
          // An app can finish laying out at a new size after the initial reply.
          if(current()&&selecting&&result?.ok&&result.size?.[0]>0&&result.size?.[1]>0){
            expected=result.size;
            // A layout update can arrive after several compositor callbacks
            // at the final size. Recheck that evidence, never count the ACK
            // itself as an additional frame.
            if(observations>=2&&candidate===expected[0]+'x'+expected[1]){
              present(performance.now(),{width:expected[0],height:expected[1]},false);
            }
          }
        }).catch(()=>{});
      }
      if(!reveal)firstFrameRetry=setTimeout(()=>retry(true),3300);
    }
    observeFrame();
    if(selecting){
      if(video.paused)window.diannowResumeWindowPlayback?.();
      firstFramePoll=setTimeout(poll,160);
      firstFrameRetry=setTimeout(()=>retry(false),900);
    }
  }
  video.addEventListener('resize',()=>{
    if(native&&!selecting&&typeof video.requestVideoFrameCallback!=='function')setNativeSize(video.videoWidth,video.videoHeight);
  });
  let preparingSwitch=false;
  async function select(item,focus=false,replacement,mobileRead=false){
    if(preparingSwitch)return;
    savedWindow=null;
    const ch=window.diannowAppChannel?.();if(!ch){status('等待电脑连接');return;}
    if(window.diannowLid?.restricted?.()){status(window.diannowLid.message());return;}
    const wantNative=rendering.value==='video'&&window.diannowSharedWindow?.()===true;
    const pixels=targetPixels(),previous=[video.videoWidth,video.videoHeight];
    const options={key:item.key,renderProtocol:wantNative?3:2,focus,ime:window.diannowSupportsWindowIme?.()===true,...pixels};
    if(mobileRead&&wantNative&&pixels.phone&&pixels.height>pixels.width)options.mobileRead=true;
    let prepared,turn;
    if(replacement){
      turn=startSwitch('window',ch);
      preparingSwitch=true;
      status('正在切换到 '+item.name+'…');
      try{prepared=await ui.request('winSelect',{...options,replaceWindow:token});}
      catch(e){finishSwitch(turn);if(replacement())status(e.message+'，已保留当前窗口');return;}
      finally{preparingSwitch=false;}
      if(!replacement()){finishSwitch(turn);return;}
    }
    window.diannowStopHostCamera?.();
    if(!replacement)turn=startSwitch(options.mobileRead?'reading':'window',ch);
    const id=++mutation;
    observe(ch);connection=ch;renderChannel=wantNative?null:window.diannowRenderChannel?.();if(renderChannel)observe(renderChannel);
    clearTimeout(firstFrameTimer);token='';selected=item;clear();selecting=true;
    mode(false);back.hidden=false;zoom.hidden=true;
    keyboardError=false;status('正在读取窗口…');
    try{
      const reply=prepared??await ui.request('winSelect',options);
      if(id!==mutation||ch!==connection)return;
      token=reply.window;lastSceneAt=performance.now();item.name=reply.name;remember(item.key);
      updateSwitch(turn,'正在接收窗口画面');
      // Share a 14s budget with winSelect instead of adding another 10s.
      const age=turn?performance.now()-turn.start:0;
      firstFrameTimer=setTimeout(()=>{if(id===mutation)desktop('窗口首帧超时，已返回桌面');},Math.max(900,Math.min(10000,14000-age)));
      if(reply.video==='shared'){
        fitOwner=reply.fitOwner===true;
        updateWorkspace(reply);
        heartbeat=reply.heartbeat===true;
        refreshAvailable=reply.refresh===true;layoutSignature=fitSignature(pixels);showNative(reply,id,previous);
      }
      if(ch.readyState==='open')ch.send(JSON.stringify({type:'winConsumed',window:token,seq:0}));
    }catch(e){if(id===mutation)desktop(e.message+'，已返回桌面');}
  }
  window.diannowQuickAppSwitch=()=>{
    if(!selected||!token||selecting||preparingSwitch||!window.diannowWindowActive)return;
    const generation=mutation,current=token,ch=connection;
    const stillCurrent=()=>mutation===generation&&token===current&&connection===ch&&
      ch===window.diannowAppChannel?.()&&ch.readyState==='open'&&!selecting&&!document.hidden;
    return async(key,name)=>{
      if(!stillCurrent())return;
      if(typeof key!=='string'||!/^[a-f0-9]{20}$/.test(key)){
        status('应用已打开，尚未找到窗口，已保留当前画面。');
        return;
      }
      if(key===selected.key){viewport.focus({preventScroll:true});return;}
      await select({key,name},true,stillCurrent);
    };
  };
  back.onclick=()=>{ui.closePanel();window.diannowReturnToDesktop();};
  function unavailable(){
    if(!window.diannowLid?.restricted?.())return false;
    showReading();
    listRequest++;list.replaceChildren();hint.hidden=false;hint.textContent=window.diannowLid.message();
    count.textContent='暂时无法选择程序';full.disabled=true;reload.disabled=true;
    return true;
  }
  async function loadWindows(){
    if(unavailable())return;
    const seq=++listRequest;
    listChannel=window.diannowAppChannel?.()||null;
    showReading();full.disabled=false;reload.disabled=true;
    count.textContent='选择程序';hint.hidden=false;hint.textContent='正在读取打开的窗口…';
    list.replaceChildren();
    try{
      const reply=await ui.request('winList');
      if(!dialog.open||seq!==listRequest||unavailable())return;
      count.textContent='选择程序 · '+reply.items.length;
      hint.hidden=!!reply.items.length;
      hint.textContent=hint.hidden?'':'电脑上没有打开的窗口，请先打开应用。';
      for(const item of reply.items){
        const row=make('button','window-option',item.name);row.type='button';
        row.setAttribute('aria-current',String(selected?.key===item.key));
        const choose=async (reading,event)=>{
          if(unavailable()||seq!==listRequest)return;
          if(reading&&window.diannowSharedWindow?.()!==true){
            hint.hidden=false;hint.textContent='正在确认连续画面，请稍后再点「手机适配」。';return;
          }
          const goFull=reading||fullNext;
          ui.closePanel();
          if(goFull)$('compact')?.click();
          if(event?.isTrusted&&isQuiet()&&rendering.value==='video'){
            window.diannowQuietQuality?.autoForWindow?.(event,reading?null:main.getBoundingClientRect());
          }
          return select(item,true,undefined,reading);
        };
        row.onclick=event=>choose(false,event);
        if(!phoneLayout){list.append(row);continue;}
        const line=make('div','window-row'),read=make('button','window-read','手机适配');
        read.type='button';read.setAttribute('aria-label','手机适配 · '+item.name);
        read.onclick=event=>{
          if(event.isTrusted&&!readTip.hidden&&dialog.open&&!document.hidden)return choose(true,event);
        };
        line.append(row,read);list.append(line);
      }
    }catch(e){if(seq===listRequest){hint.hidden=false;hint.textContent=e.message;}}
    finally{if(seq===listRequest)reload.disabled=false;}
  }
  reload.onclick=loadWindows;
  dialog.addEventListener?.('close',()=>{listRequest++;viewportChanged();});
  window.addEventListener('diannow-lid-change',()=>{if(dialog.open)loadWindows();});
  button.onclick=async()=>{
    requestedPicker=false;
    if(preparingSwitch||!ui.openDialog(dialog))return;
    settingsVisible(false);body.scrollTop=library.scrollTop=options.scrollTop=dialog.scrollTop=0;
    const pane=$('glassPane');if(pane)pane.scrollTop=0;
    markFullscreen(!token);
    if(unavailable())return;
    window.diannowStopHostCamera?.();
    savedWindow=null;
    if(!fitLabel.hidden)fitChoice.value=window.diannowMediaLayout.fit;
    // A missing first pong is not a user preference for the tile renderer.
    rendering.onchange();
    await loadWindows();
  };
  function point(e,clipped=false,rect=null){
    const r=rect||paper.getBoundingClientRect();if(!r.width||!r.height)return null;
    const x=(e.clientX-r.left)/r.width,y=(e.clientY-r.top)/r.height;
    if(clipped)return {x:Math.min(1,Math.max(0,x)),y:Math.min(1,Math.max(0,y))};
    return x>=0&&x<=1&&y>=0&&y<=1?{x,y}:null;
  }
  function hideCandidate(){
    imeRect=null;imeRevision=0;candidate.hidden=true;candidate.removeAttribute('src');
  }
  function fitCandidate(){
    if(!imeRect||viewport.hidden)return;
    const v=viewport.getBoundingClientRect(),r=paper.getBoundingClientRect();
    if(!r.width||!r.height)return;
    const [x,y,w,h]=imeRect;
    const left=Math.max(0,r.left-v.left),top=Math.max(0,r.top-v.top);
    const right=Math.min(v.width,r.right-v.left),bottom=Math.min(v.height,r.bottom-v.top);
    if(right<=left||bottom<=top)return;
    const fit=Math.min(1,(right-left)/(w*r.width),(bottom-top)/(h*r.height));
    const width=w*r.width*fit,height=h*r.height*fit;
    const clamp=(n,low,high)=>Math.max(low,Math.min(n,high));
    candidate.style.left=clamp(r.left-v.left+x*r.width,left,right-width)+'px';
    candidate.style.top=clamp(r.top-v.top+y*r.height,top,bottom-height)+'px';
    candidate.style.width=width+'px';candidate.style.height=height+'px';
    candidate.hidden=false;
  }
  function showCandidate(packet){
    if(packet.hidden){hideCandidate();return;}
    const r=packet.rect;
    if(!Number.isSafeInteger(packet.revision)||packet.revision<=imeRevision||!Array.isArray(r)||r.length!==4||
      !r.every(Number.isFinite)||r[2]<=0||r[3]<=0||typeof packet.image!=='string'||packet.image.length>19000||
      !/^[A-Za-z0-9+/]+={0,2}$/.test(packet.image))return;
    imeRect=r;imeRevision=packet.revision;
    candidate.src='data:image/webp;base64,'+packet.image;
    fitCandidate();
  }
  function tapCandidate(clientX,clientY){
    if(candidate.hidden||!imeRevision)return false;
    const r=candidate.getBoundingClientRect(),x=(clientX-r.left)/r.width,y=(clientY-r.top)/r.height;
    if(!(x>=0&&x<=1&&y>=0&&y<=1))return false;
    void act({kind:'imeClick',revision:imeRevision,x,y},true);
    return true;
  }
  candidate.addEventListener('pointerdown',e=>{e.preventDefault();e.stopPropagation();viewport.focus({preventScroll:true});});
  candidate.addEventListener('pointerup',e=>{
    e.preventDefault();e.stopPropagation();
    if(e.isPrimary&&e.button===0)tapCandidate(e.clientX,e.clientY);
  });
  window.diannowUpdateWindowPointerMode=relative=>{
    viewport.setAttribute('aria-label',relative?'应用窗口触控板，滑动移动光标，轻点点击':'Windows 应用窗口');
  };
  function paintCursor(p=cursorPoint){
    cursorPoint=p;
    if(viewport.hidden||!size)return;
    const r=cachedMainRect||main.getBoundingClientRect(),rect=cachedPaperRect||paper.getBoundingClientRect();
    const screenX=rect.left+p.x*Math.max(0,rect.width-1);
    const screenY=rect.top+p.y*Math.max(0,rect.height-1);
    cursor.style.setProperty('--cx',(screenX-r.left)+'px');
    cursor.style.setProperty('--cy',(screenY-r.top)+'px');
    cursor.hidden=false;
  }
  function queueHover(p){
    if(!token||!window.diannowWindowHover?.())return;
    pendingHover={type:'winMotion',kind:'hover',window:token,seq:++hoverSequence,...p};
    if(!hoverTimer)hoverTimer=setTimeout(()=>{
      hoverTimer=0;
      const sample=pendingHover;pendingHover=null;
      if(sample?.window===token&&!drag)window.diannowWindowMotion?.(sample);
    },28);
  }
  function beginDrag(p){
    if(drag)return;
    pendingHover=null;
    const gesture=++gestureSequence;drag={gesture,seq:0};
    void act({kind:'down',gesture,...p},true);
  }
  function flushDrag(){
    dragFrame=0;
    const next=pendingDrag;pendingDrag=null;
    if(next&&next.window===token&&drag?.gesture===next.gesture)window.diannowWindowMotion?.(next);
  }
  function moveDrag(p){
    if(!drag)return;
    pendingDrag={type:'winMotion',window:token,gesture:drag.gesture,seq:++drag.seq,...p};
    if(!window.diannowDistantRoute?.()){
      if(dragFrame){cancelAnimationFrame(dragFrame);dragFrame=0;}
      flushDrag();
    }else if(!dragFrame)dragFrame=requestAnimationFrame(flushDrag);
  }
  function endDrag(p,cancel=false){
    if(!drag)return false;
    const {gesture}=drag;drag=null;
    pendingDrag=null;cancelAnimationFrame(dragFrame);dragFrame=0;
    void act({kind:cancel?'cancel':'up',gesture,...p},true);
    return true;
  }
  function scheduleScroll(p,delta){
    if(!Number.isFinite(delta)||!delta||!token)return;
    const streaming=window.diannowWindowScrollV2?.();
    if(streaming)scrollTotal+=delta;
    pendingScroll={p,delta:Math.max(-960,Math.min(960,(pendingScroll?.delta||0)+delta)),window:token,at:performance.now()};
    if(streaming){
      // A stalled pointer channel can commit the current total immediately.
      // Set the tail first so the fallback also includes this sample.
      clearTimeout(scrollEndTimer);
      if(!scrollTail)scrollCheckpointAt=pendingScroll.at+120;
      scrollTail={p,window:token,at:pendingScroll.at};
      scrollEndTimer=setTimeout(finishScroll,35);
      // On fast direct routes dispatch every scroll sample immediately with
      // zero artificial timer hold; keep 12 ms coalescing only on distant routes.
      if(scrollTimer===null){
        const cadence=window.diannowDistantRoute?.()?12:0;
        const delay=cadence-(performance.now()-lastScrollSent);
        if(delay<=0)void flushScroll();else scrollTimer=setTimeout(flushScroll,delay);
      }
    }else if(!scrollBusy&&scrollTimer===null)scrollTimer=setTimeout(flushScroll,0);
  }
  function finishScroll(){
    clearTimeout(scrollEndTimer);scrollEndTimer=0;
    if(scrollCommit||!scrollTail)return;
    const tail=scrollTail;scrollTail=null;
    if(tail.window!==token||performance.now()-tail.at>250)return;
    clearTimeout(scrollTimer);scrollTimer=null;pendingScroll=null;
    const flight={window:token};scrollCommit=flight;
    void act({kind:'scrollBy',seq:++scrollSequence,total:Math.round(scrollTotal),...tail.p},true).finally(()=>{
      if(scrollCommit!==flight)return;
      scrollCommit=null;
      if(!scrollEndTimer)finishScroll();
    });
  }
  async function flushScroll(){
    scrollTimer=null;const next=pendingScroll;pendingScroll=null;
    if(!next||next.window!==token||performance.now()-next.at>250)return;
    if(window.diannowWindowScrollV2?.()){
      lastScrollSent=performance.now();
      if(!window.diannowWindowMotion?.({type:'winMotion',kind:'scrollBy',window:token,seq:++scrollSequence,total:Math.round(scrollTotal),...next.p})){
        // Keep scrolling during a gesture when pointer probes stop returning
        // or the unordered buffer fills. Only one reliable total may be in
        // flight. Newer samples can still use pointer as soon as it recovers.
        const ch=window.diannowAppChannel?.();
        if(!scrollCommit&&ch?.readyState==='open'&&ch.bufferedAmount<512){
          finishScroll();return;
        }
        pendingScroll=next;scrollTimer=setTimeout(flushScroll,12);
      }else if(!scrollCommit&&lastScrollSent>=scrollCheckpointAt){
        // A successful unordered SCTP write does not prove delivery. During
        // a long gesture the 35 ms tail keeps moving, and probe health can
        // lag by several seconds. Send a bounded cumulative snapshot on
        // control. The host applies only the delta from its highest sequence.
        const ch=window.diannowAppChannel?.();
        if(ch?.readyState==='open'&&ch.bufferedAmount<512)finishScroll();
      }
      return;
    }
    scrollBusy=true;try{await act({kind:'scroll',...next.p,delta:Math.round(next.delta)},true);}
    finally{scrollBusy=false;if(pendingScroll&&scrollTimer===null)scrollTimer=setTimeout(flushScroll,0);}
  }
  const padGesture=(phase,event)=>event.pointerType==='touch'&&window.diannowWindowPadGesture?.(viewport,phase,event);
  viewport.addEventListener('pointerdown',e=>{
    if(!token)return;
    if(padGesture('down',e)){
      e.preventDefault();window.diannowFocusWindowInput?.();
      try{viewport.setPointerCapture(e.pointerId);}catch{}
      suppressTapUntil=performance.now()+650;
      return;
    }
    const p=point(e);if(!p)return;
    if(!e.target.closest('button')){
      e.preventDefault();
      if(e.isPrimary&&document.activeElement!==viewport)viewport.focus({preventScroll:true});
      try{viewport.setPointerCapture(e.pointerId);}catch{}
    }
    if(e.pointerType==='touch'){
      // A primary touchstart only occurs when no other finger is physically
      // down. Clearing stale entries prevents ghost-touch lockups on Safari.
      if(e.isPrimary)touches.clear();
      touches.set(e.pointerId,e.clientY);
      if(touches.size>1){endDrag(cursorPoint,true);targetPoint=null;suppressTapUntil=performance.now()+650;return;}
    }
    if(!e.isPrimary)return;
    paintCursor(p);
    suppressTapUntil=0;targetPoint={id:e.pointerId,x:e.clientX,y:e.clientY,lastY:e.clientY,p,moved:false,button:e.button,
      started:e.timeStamp,firstMotion:null,dragging:false};
  });
  function travel(e){
    if(touches.has(e.pointerId)){
      const previous=touches.get(e.pointerId);touches.set(e.pointerId,e.clientY);
      if(touches.size>1){e.preventDefault();scheduleScroll(cursorPoint,(e.clientY-previous)*1.5);return;}
    }
    const start=targetPoint;if(!start||start.id!==e.pointerId)return;
    if(!start.moved){
      // Safari can batch moves while decoding video. Use the time the
      // finger first moved, including samples coalesced into this event.
      for(const sample of [...(e.getCoalescedEvents?.()||[]),e]){
        if(Math.hypot(sample.clientX-start.x,sample.clientY-start.y)>2){
          start.firstMotion??=sample.timeStamp;
          break;
        }
      }
      const moveLimit=e.pointerType==='touch'?5:4;
      if(Math.hypot(e.clientX-start.x,e.clientY-start.y)<=moveLimit)return;
      // Never drop a quick click when pointerup lands slightly past the threshold
      // without an intervening pointermove that initiated dragging.
      if(e.type!=='pointermove')return;
    }
    // fit() and followWindowPicture() maintain the transformed rectangle.
    // Avoid a synchronous layout read after each cursor style update.
    const p=point(e,true,cachedPaperRect);if(!p)return;
    if(!start.moved&&native&&start.button===0&&e.type==='pointermove'&&
        (e.pointerType==='mouse'||(start.firstMotion??e.timeStamp)-start.started>=240)){
      start.dragging=true;beginDrag(start.p);
    }
    start.moved=true;paintCursor(p);
    const delta=(e.clientY-start.lastY)*3;start.lastY=e.clientY;
    e.preventDefault();
    if(start.dragging)moveDrag(p);
    else if(e.pointerType==='touch'||e.pointerType==='pen')scheduleScroll(start.p,delta);
  }
  viewport.addEventListener('pointermove',e=>{
    if(padGesture('move',e)){e.preventDefault();return;}
    if(!targetPoint&&e.pointerType!=='touch'){
      const p=point(e,false,cachedPaperRect);if(p){paintCursor(p);queueHover(p);}
    }
    travel(e);
  });
  function finishPointer(e){
    if(padGesture('up',e)){
      e.preventDefault();suppressTapUntil=performance.now()+650;
      if(scrollTail)finishScroll();
      return;
    }
    const start=targetPoint;
    if(start?.id===e.pointerId)travel(e);
    touches.delete(e.pointerId);
    if(e.pointerType==='touch'&&!touches.size&&scrollTail)finishScroll();
    if(!start||start.id!==e.pointerId)return;
    targetPoint=null;
    if(start.dragging)endDrag(point(e,true)||cursorPoint);
    if(start.moved){suppressTapUntil=performance.now()+650;return;}
    paintCursor(start.p);if(!e.target?.closest?.('button'))act({kind:start.button===2?'right':'click',...start.p});
  }
  viewport.addEventListener('pointerup',finishPointer);
  viewport.addEventListener('click',e=>{
    if(e.detail&&performance.now()<suppressTapUntil){e.preventDefault();e.stopImmediatePropagation();}
  },true);
  viewport.addEventListener('selectstart',e=>e.preventDefault());
  viewport.onpointercancel=e=>{
    if(padGesture('cancel',e))return;
    touches.delete(e.pointerId);
    if(targetPoint?.id===e.pointerId){targetPoint=null;endDrag(cursorPoint,true);}
  };
  viewport.onlostpointercapture=e=>{
    // Keep an active drag alive through window-level listeners when capture is
    // transiently lost; cancel ordinary touches immediately so touches never leak.
    if(viewport.hidden||!targetPoint?.dragging)viewport.onpointercancel(e);
  };
  for(const type of ['pointermove','pointerup','pointercancel']){
    window.addEventListener(type,e=>{
      if(viewport.contains(e.target)||viewport.hidden)return;
      if(targetPoint?.id===e.pointerId||touches.has(e.pointerId)){
        if(type==='pointermove')travel(e);
        else if(type==='pointerup')finishPointer(e);
        else viewport.onpointercancel(e);
      }
    });
  }
  viewport.oncontextmenu=e=>e.preventDefault();
  viewport.addEventListener('wheel',e=>{const p=point(e,false,cachedPaperRect);if(!p)return;e.preventDefault();scheduleScroll(p,-e.deltaY*(e.deltaMode===1?16:e.deltaMode===2?viewport.clientHeight:1));},{passive:false});
  function applyRelative(event){
    let dx=event.dx,dy=event.dy;
    if(event.seq&&padAnchor){
      if(event.seq<=padAnchor.seq)return;
      dx=event.totalX-padAnchor.totalX;dy=event.totalY-padAnchor.totalY;
      padAnchor={seq:event.seq,totalX:event.totalX,totalY:event.totalY};
    }
    if(!Number.isFinite(dx)||!Number.isFinite(dy))return;
    const r=paper.getBoundingClientRect();
    if(r.width<2||r.height<2)return;
    const limit=n=>Math.max(0,Math.min(1,n));
    const next={x:limit(cursorPoint.x+dx/(r.width-1)),y:limit(cursorPoint.y+dy/(r.height-1))};
    followWindowPicture(next);
    paintCursor(next);
    if(drag)moveDrag(next);else if(dx||dy)queueHover(next);
  }
  window.diannowFocusWindowInput=()=>{
    if(token&&!selecting&&!viewport.hidden&&document.activeElement!==viewport)viewport.focus({preventScroll:true});
  };
  window.diannowWindowTypingTarget=()=>!selecting&&token||null;
  window.diannowWindowInput=(event,ack)=>{
    if(!token||selecting)return false;
    if(event.type==='button'&&event.relativeSnapshot)applyRelative(event.relativeSnapshot);
    let operation;const p=cursorPoint;
    if(event.type==='release'){
      endDrag(p,true);
      if(hardwareKeys())act({kind:'releaseKeys'},true);
      return true;
    }
    if(event.type==='move'){paintCursor({x:event.x,y:event.y});return true;}
    if(event.type==='relative'){applyRelative(event);return true;}
    if(event.type==='text'){
      operation={kind:'insert',text:event.text};
      if(event.draft!==undefined)Object.assign(operation,{draft:event.draft,offset:event.offset,final:event.final});
    }
    else if(event.type==='button'){
      if(event.button===0&&event.down&&!candidate.hidden){
        const r=paper.getBoundingClientRect();
        if(tapCandidate(r.left+p.x*r.width,r.top+p.y*r.height))return true;
      }
      if(native&&event.button===0){
        if(event.down)beginDrag(p);else endDrag(p);
        return true;
      }
      if(!event.down)return true;
      operation={kind:event.button===2?'right':'click',...p};
    }
    else if(event.type==='wheel'){scheduleScroll(p,event.delta);return true;}
    else if(event.type==='keyState')operation={kind:hardwareKeys()?'keyState':'key',code:event.code,down:event.down};
    else if(event.type==='key'&&!event.modifiers?.length){
      if(event.key.length===1)operation={kind:'insert',text:event.key};
      else{act({kind:'key',code:event.key,down:true}).then(ok=>ok&&act({kind:'key',code:event.key,down:false})).then(ok=>ack(!ok));return true;}
    }else{return false;}
    act(operation,event.type==='keyState'||event.draft!==undefined).then(ok=>ack?.(!ok));return true;
  };
  viewport.addEventListener('keydown',e=>{
    if(hardwareKeys()||e.isComposing||e.metaKey||e.ctrlKey||e.altKey||e.key.length!==1)return;
    e.preventDefault();e.stopPropagation();act({kind:'insert',text:e.key});
  });
  viewport.addEventListener('keyup',e=>{if(!hardwareKeys()&&!e.ctrlKey&&!e.altKey&&!e.metaKey&&e.key.length===1)e.stopPropagation();});
  viewport.addEventListener('focusout',e=>{
    if(token&&hardwareKeys()&&!viewport.contains(e.relatedTarget))act({kind:'releaseKeys'},true);
  });
  document.addEventListener('visibilitychange',()=>{
    if(document.hidden)finishSwitch();
    if(document.hidden&&selected&&connection){
      sendWinEnd(false,connection);
      pauseWindow();
    }
  });
  window.addEventListener('pagehide',leavePage,{capture:true});
  // A remembered window may no longer exist. Keep the desktop usable while
  // looking it up, and ignore a reply from a replaced session or user choice.
  setInterval(async()=>{
    if(selecting||handoff||recovering||document.hidden)return;
    const ch=window.diannowAppChannel?.();if(!ch||!window.diannowInputHealth.ready(ch))return;
    if(dialog.open){
      if(ch!==listChannel&&!window.diannowLid?.restricted?.())await loadWindows();
      return;
    }
    if(requestedPicker){
      if(!$('glassPane')?.hidden||document.body.classList.contains('focusMode'))return;
      button.click();return;
    }
    if(savedWindow){
      if(!window.diannowDesktopFrameReady?.())return;
      const key=savedWindow,id=mutation;recovering=true;
      try{
        const reply=await ui.request('winList');
        if(id!==mutation||savedWindow!==key||ch!==window.diannowAppChannel?.()||document.hidden||dialog.open)return;
        const item=reply.items.find(item=>item.key===key);
        savedWindow=null;
        if(item)await select(item);else remember(null);
      }catch{
        if(id===mutation&&ch===window.diannowAppChannel?.()&&savedWindow===key){savedWindow=null;remember(null);}
      }finally{recovering=false;}
      return;
    }
    if(!selected||ch===connection&&token)return;
    if(ch===connection&&info.textContent==='正在读取窗口…')return;
    recovering=true;try{await select(selected);}finally{recovering=false;}
  },800);
})();
