(() => {
  'use strict';
  if(window.diannowMode.alias)return;
  const $=id=>document.getElementById(id);
  const make=(tag,cls,text)=>{const e=document.createElement(tag);if(cls)e.className=cls;if(text)e.textContent=text;return e;};
  const lines={
    logo:'M5 7.5 12 4l7 3.5v6.7L12 18l-7-3.8z M5 7.5 12 11l7-3.5 M12 11v7 M7.5 18.4l4.5 2.2 4.5-2.2',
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
    workspace?.classList.toggle('with-accessories',value&&activePanel?.id==='accessoryPanel');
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
    const ch=window.diannowAppChannel?.();
    if(ch?.readyState!=='open')return Promise.reject(Error('电脑连接后即可读取应用'));
    if(!observed.has(ch)){
      observed.add(ch);
      ch.addEventListener('message',e=>{
        if(typeof e.data!=='string'||!e.data.includes('appsReply'))return;
        let reply;try{reply=JSON.parse(e.data);}catch{return;}
        const p=pending.get(reply.id);
        if(reply.type!=='appsReply'||!p||p.channel!==ch)return;
        reply.error?p.done(Error(reply.error)):p.done(null,reply);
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
  const isPad=window.diannowMode.isPad,body=document.body;
  body.classList.add(isPad?'glass-pad':'glass-desktop');
  if(matchMedia('(hover:hover) and (prefers-reduced-motion:no-preference)').matches){
    let pendingLight=false,target,surface,x,y;
    body.addEventListener('pointermove',e=>{
      if(e.pointerType==='touch')return;
      target=e.target.closest?.('.glass-button,.glass-app');
      surface=e.target.closest?.('.glass-rail,.glass-pane');
      if(!target&&!surface)return;
      x=e.clientX;y=e.clientY;if(pendingLight)return;pendingLight=true;
      requestAnimationFrame(()=>{pendingLight=false;
        for(const el of [target,surface]){
          if(!el)continue;
          const r=el.getBoundingClientRect();
          el.style.setProperty('--glint-x',(x-r.left)+'px');el.style.setProperty('--glint-y',(y-r.top)+'px');
        }
      });
    },{passive:true});
  }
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
    const online=()=>{status.dataset.ready=String(status.textContent.includes('操作可用'));};
    new MutationObserver(online).observe(status,{subtree:true,childList:true,characterData:true});online();
    top.append(brand,summary);body.prepend(workspace);
    const right=$('tools');right.className='glass-rail';right.setAttribute('role','toolbar');right.setAttribute('aria-label','鼠标和键盘');
    nav.className='glass-rail';nav.setAttribute('aria-label','桌面工具');nav.id='workspaceTools';
    const left=$('leftRail'),foot=right.closest('footer'),keys=$('keys');foot.id='glassFooter';
    const restore=$('restoreTools');decorate(restore,'close','退出无干扰');
    workspace.append(top,left,main,foot,pane,restore);
    const settings=$('settingsPanel');settings.insertBefore($('qualitybar'),settings.querySelector('label'));settings.append($('stats'));
    const phone=window.diannowMode.clientKind==='phone';
    if(phone||window.diannowMode.clientKind==='iPad'){
      body.classList.toggle('glass-phone',phone);
      const label=make('label','glass-media-fit',phone?'画面适配':'应用窗口画面适配'),choice=make('select');
      const key=phone?'diannow.phone-media-fit':'diannow.ipad-window-fit';
      for(const [value,text] of [['cover','铺满屏幕'],['contain','显示完整画面']]){
        const option=make('option','',text);option.value=value;choice.append(option);
      }
      try{choice.value=localStorage.getItem(key)==='contain'?'contain':'cover';}catch{choice.value='cover';}
      label.append(choice);settings.insertBefore(label,$('stats'));
      let x=.5,y=.5,windowView=false;
      const cover=()=>choice.value==='cover'&&(phone||windowView);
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
      window.diannowMediaLayout={cover,rect,follow,setWindowView(active){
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
      $('displayMode').focus();
    };
    nav.prepend(appsButton,display);
    for(const [id,label] of [['audio','声音关闭'],['fullscreen','网页全屏'],['connect','重新连接'],['settings','设置'],['compact','无干扰']])decorate($(id),id,label,true);
    $('audio').dataset.state='off';$('audio').setAttribute('aria-pressed','false');
    for(const [id,key,label] of [['pointerMode','pad',$('pointerMode').textContent],['right','pointer','鼠标右键'],['keyboard','keyboard','输入文字'],['webKeyboard','keyboard','屏幕键盘'],['microphone','microphone',$('microphone').textContent],['more','more','更多操作']])decorate($(id),key,label,true);
    const padButton=make('button');padButton.id='screenTrackpad';padButton.type='button';padButton.setAttribute('aria-controls','trackpad');
    decorate(padButton,'pad','触控板',true);right.append(padButton);
    const primaryIds=['pointerMode','right','keyboard','webKeyboard','screenTrackpad','microphone','more'];
    const extra=modal('更多操作'),actions=make('div','glass-other');extra.append(actions);
    for(const el of Array.from(right.children)){
      if(!primaryIds.includes(el.id))actions.append(el);
    }
    if(keys){keys.classList.add('glass-extra-keys');actions.append(keys);}
    // Keep every original button node, including its input handler.
    for(const id of primaryIds)right.append($(id));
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
        else $('notice').textContent='此浏览器未提供网页全屏。可选“无干扰”，或在 Safari 中添加到主屏幕。';
      }catch{$('notice').textContent='浏览器未进入全屏，可再次点按或选择“无干扰”。';}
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
    installGlassOptics(body,[brand,nav,right,pane,restore]);
  }else{
    const h=body.querySelector('header h1'),brand=make('div','glass-brand');h.before(brand);h.textContent='触控板';brand.append(logo(),h);
    const bar=body.querySelector('header');bar.append(side,$('desktop'));$('surface').after(pane);
    decorate($('desktop'),'screen','桌面',true);
    const padNav=body.querySelector('nav[aria-label="鼠标按钮"]');
    installGlassOptics(body,[brand,side,padNav,$('surface'),pane]);
  }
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
        const generation=pickerGeneration,changeWindow=window.diannowQuickAppSwitch?.();
        try{
          const reply=await request('appOpen',{key:item.key,...(changeWindow?{trackWindow:true}:{})});
          try{localStorage.setItem('diannow.recent-apps',JSON.stringify([item.key,...(Array.isArray(recent)?recent:[]).filter(k=>k!==item.key)].slice(0,8)));}catch{}
          if(!dialog.open||generation!==pickerGeneration)return;
          dialog.close();
          await changeWindow?.(reply.windowKey,item.name);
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
    const lens=make('span','glass-lens');lens.setAttribute('aria-hidden','true');
    rail.prepend(lens);
    let current=null,hideTimer=0;
    function move(btn,pressed=false){
      if(!btn||btn.hidden)return;
      clearTimeout(hideTimer);current=btn;
      lens.style.setProperty('--lens-y',btn.offsetTop+'px');
      lens.style.setProperty('--lens-h',btn.offsetHeight+'px');
      lens.dataset.active='true';
      lens.dataset.pressed=pressed?'true':'false';
    }
    function settle(){
      lens.dataset.pressed='false';
      clearTimeout(hideTimer);
      hideTimer=setTimeout(()=>{
        if(!rail.matches(':hover')){lens.dataset.active='false';current=null;}
      },180);
    }
    rail.addEventListener('pointerover',e=>{
      if(e.pointerType==='touch')return;
      const btn=e.target.closest?.('button.glass-button');
      if(btn&&rail.contains(btn))move(btn,false);
    },{passive:true});
    rail.addEventListener('pointerdown',e=>{
      const btn=e.target.closest?.('button.glass-button');
      if(btn&&rail.contains(btn))move(btn,true);
    },{passive:true});
    rail.addEventListener('pointerup',settle,{passive:true});
    rail.addEventListener('pointercancel',settle,{passive:true});
    rail.addEventListener('pointerleave',()=>{
      lens.dataset.pressed='false';lens.dataset.active='false';current=null;
    },{passive:true});
    rail.addEventListener('focusin',e=>{
      const btn=e.target.closest?.('button.glass-button');
      if(btn&&rail.contains(btn))move(btn,false);
    });
    rail.addEventListener('focusout',e=>{
      if(!rail.contains(e.relatedTarget)){lens.dataset.active='false';current=null;}
    });
  }
  function installGlassOptics(host,surfaces){
    const canvas=document.createElement('canvas'),source=document.createElement('canvas');
    const ctx=canvas.getContext('2d'),bg=source.getContext('2d',{willReadFrequently:true});
    if(!ctx||!bg||!ctx.roundRect)return;
    canvas.id='glassOptics';canvas.setAttribute('aria-hidden','true');host.prepend(canvas);
    // Apple's Celosia system wallpapers, sourced from 9to5Mac's iOS 27 gallery.
    const assets=new URL('.',document.currentScript?.src||document.baseURI),images=new Map();
    let width=0,height=0,scale=0,frame=0,previous='',lastLayout='',lastImage,srcPixels=null,srcW=0,srcH=0;
    function wallpaper(w,h){
      const device=Math.min(w,h)>=560?'tablet':'phone';
      const direction=w>h?'landscape':'portrait';
      const layout=device+'-'+direction;
      const asset=device==='phone'?'phone':layout;
      if(!images.has(asset)){
        const image=new Image();
        images.set(asset,image);
        image.addEventListener('load',schedule,{once:true});
        image.src=new URL('wallpaper-'+asset+'.webp',assets);
      }
      const image=images.get(asset);
      return {layout,image:image.naturalWidth?image:null};
    }
    function backdrop(w,h,dpr,layout,image){
      srcW=Math.ceil(w*dpr);srcH=Math.ceil(h*dpr);
      source.width=srcW;source.height=srcH;bg.setTransform(dpr,0,0,dpr,0,0);
      bg.fillStyle='#0d1322';bg.fillRect(0,0,w,h);
      if(image){
        const cover=Math.max(w/image.naturalWidth,h/image.naturalHeight);
        const iw=image.naturalWidth*cover,ih=image.naturalHeight*cover;
        const y=layout==='phone-landscape'?.42:.5;
        bg.drawImage(image,(w-iw)*.5,(h-ih)*y,iw,ih);
        const shade=bg.createLinearGradient(0,0,0,h);
        shade.addColorStop(0,'#04081238');shade.addColorStop(.4,'#04081212');shade.addColorStop(1,'#04081234');
        bg.fillStyle=shade;bg.fillRect(0,0,w,h);
      }
      try{srcPixels=bg.getImageData(0,0,srcW,srcH).data;}catch{srcPixels=null;}
    }
    // Bilinear channel sampler with clamped edges for silky optical refraction.
    function sampleCh(data,sw,sh,fx,fy,ch){
      const cx=fx<0?0:(fx>sw-1.001?sw-1.001:fx);
      const cy=fy<0?0:(fy>sh-1.001?sh-1.001:fy);
      const x0=cx|0,y0=cy|0,tx=cx-x0,ty=cy-y0;
      const i00=((y0*sw+x0)<<2)+ch,i10=i00+4,i01=i00+(sw<<2),i11=i01+4;
      const top=data[i00]+(data[i10]-data[i00])*tx;
      const bot=data[i01]+(data[i11]-data[i01])*tx;
      return top+(bot-top)*ty;
    }
    // Per-pixel 3D capsule SDF Snell's-law refraction + RGB chromatic dispersion
    // + asymmetric Fresnel specular meniscus (Apple iOS 26/27 Liquid Glass).
    function renderLiquidRect(x,y,rw,rh,radius,dpr,isModal){
      if(!srcPixels||rw<8||rh<8)return;
      // Soft ambient floating shadow beneath the liquid capsule.
      ctx.save();
      ctx.beginPath();ctx.roundRect(x,y,rw,rh,radius);
      ctx.shadowColor='rgba(2,6,18,.52)';ctx.shadowBlur=isModal?34:22;ctx.shadowOffsetY=isModal?14:8;
      ctx.fillStyle='rgba(6,12,24,.18)';ctx.fill();
      ctx.restore();
      const px0=Math.max(0,Math.floor(x*dpr));
      const py0=Math.max(0,Math.floor(y*dpr));
      const px1=Math.min(srcW,Math.ceil((x+rw)*dpr));
      const py1=Math.min(srcH,Math.ceil((y+rh)*dpr));
      const bw=px1-px0,bh=py1-py0;
      if(bw<2||bh<2)return;
      const img=ctx.getImageData(px0,py0,bw,bh),out=img.data;
      const cx=(x+rw*.5)*dpr,cy=(y+rh*.5)*dpr;
      const hx=rw*.5*dpr,hy=rh*.5*dpr;
      const R=Math.min(radius*dpr,hx,hy);
      const ihx=hx-R,ihy=hy-R;
      // Thick curved glass meniscus (14-24 CSS px depending on radius).
      const bezel=Math.max(10*dpr,Math.min(24*dpr,R*.96,Math.min(hx,hy)*.52));
      const invBezel=1/bezel;
      const maxBend=(isModal?22:19)*dpr;
      const centerMag=isModal?.045:.055;
      const Lx=-0.62,Ly=-0.78;
      const src=srcPixels,sw=srcW,sh=srcH;
      const invRw=1/Math.max(1,rw*dpr),invRh=1/Math.max(1,rh*dpr);
      for(let ly=0;ly<bh;ly++){
        const py=py0+ly+.5,dy=py-cy,ady=dy<0?-dy:dy,ay=ady-ihy;
        const qy=ay>0?ay:0,rowOff=ly*bw;
        const vNorm=(py-y*dpr)*invRh;
        for(let lx=0;lx<bw;lx++){
          const px=px0+lx+.5,dx=px-cx,adx=dx<0?-dx:dx,ax=adx-ihx;
          const qx=ax>0?ax:0;
          const qlen=(qx>0&&qy>0)?Math.hypot(qx,qy):(qx+qy);
          const m=ax>ay?ax:ay;
          const sdf=qlen+(m<0?m:0)-R;
          if(sdf>=0.75)continue;
          const cov=sdf<=-0.5?1:(sdf>=0.5?0:0.5-sdf);
          if(cov<=0)continue;
          const t=sdf<0?-sdf:0;
          let r,g,b;
          if(t<bezel){
            let nx=0,ny=0;
            if(ax>0&&ay>0&&qlen>1e-4){nx=(dx<0?-qx:qx)/qlen;ny=(dy<0?-qy:qy)/qlen;}
            else if(ax>=ay){nx=dx<0?-1:1;}
            else{ny=dy<0?-1:1;}
            const u=1-t*invBezel,u2=u*u;
            // Steep circular-droplet optical refraction curve near the outer meniscus.
            const slope=(u2*u)/Math.sqrt(1-0.88*u2+0.045);
            const bend=slope*maxBend;
            // Smoothly blend rim lens bend with subtle convex interior magnification.
            const dome=1-u2;
            const bx=dx*centerMag*dome,by=dy*centerMag*dome;
            // True RGB prismatic chromatic dispersion (different glass IOR per wavelength).
            const dispR=bend*0.84,dispG=bend,dispB=bend*1.18;
            r=sampleCh(src,sw,sh,px-nx*dispR-bx,py-ny*dispR-by,0);
            g=sampleCh(src,sw,sh,px-nx*dispG-bx,py-ny*dispG-by,1);
            b=sampleCh(src,sw,sh,px-nx*dispB-bx,py-ny*dispB-by,2);
            // Crystal vibrancy boost (higher optical saturation & clarity, not muddy grey).
            const lum=r*.299+g*.587+b*.114;
            const sat=1.34;
            r=lum+(r-lum)*sat+8;g=lum+(g-lum)*sat+10;b=lum+(b-lum)*sat+15;
            // Asymmetric directional Fresnel specular meniscus (sharp top-left & bottom-right glints).
            const ndotl=nx*Lx+ny*Ly;
            const pDir=ndotl>0?ndotl*ndotl:0;
            const sDir=ndotl<0?ndotl*ndotl:0;
            const u4=u2*u2,u6=u4*u2;
            const rimSpec=u6*(18+225*pDir+130*sDir);
            const caustic=(u2*(1-u2*0.65))*(6+62*pDir+38*sDir);
            const add=rimSpec+caustic;
            r+=add*0.95;g+=add*0.99;b+=add*1.06;
          }else{
            // Crystal-clear convex lens center (zero milky frosted blur).
            const sx=px-dx*centerMag,sy=py-dy*centerMag;
            r=sampleCh(src,sw,sh,sx,sy,0);
            g=sampleCh(src,sw,sh,sx,sy,1);
            b=sampleCh(src,sw,sh,sx,sy,2);
            const lum=r*.299+g*.587+b*.114;
            const sat=1.28;
            const hNorm=(px-x*dpr)*invRw;
            const sheen=Math.max(0,1-(hNorm*1.15+vNorm*1.65));
            const glare=sheen*sheen*26;
            r=lum+(r-lum)*sat+5+glare*0.92;
            g=lum+(g-lum)*sat+8+glare*0.97;
            b=lum+(b-lum)*sat+13+glare*1.04;
          }
          const idx=(rowOff+lx)<<2;
          if(cov>=0.999){
            out[idx]=r>255?255:(r<0?0:r);
            out[idx+1]=g>255?255:(g<0?0:g);
            out[idx+2]=b>255?255:(b<0?0:b);
            out[idx+3]=255;
          }else{
            const ic=1-cov;
            const nr=r>255?255:(r<0?0:r),ng=g>255?255:(g<0?0:g),nb=b>255?255:(b<0?0:b);
            out[idx]=out[idx]*ic+nr*cov;
            out[idx+1]=out[idx+1]*ic+ng*cov;
            out[idx+2]=out[idx+2]*ic+nb*cov;
            out[idx+3]=255;
          }
        }
      }
      ctx.putImageData(img,px0,py0);
    }
    function draw(){
      frame=0;
      const outer=canvas.getBoundingClientRect(),w=outer.width,h=outer.height;
      const dpr=Math.min(1.5,window.devicePixelRatio||1);
      if(!w||!h)return;
      const dynamic=[$('devicePassword'),$('accessoryPasswordDialog')].filter(el=>el&&(el.tagName!=='DIALOG'||el.open));
      const all=[...surfaces,...dynamic].filter(el=>el&&el.getClientRects().length);
      const rects=all.map(el=>{
        const r=el.getBoundingClientRect();
        const isModal=el.id==='devicePassword'||el.id==='accessoryPasswordDialog';
        return [r.x-outer.x,r.y-outer.y,r.width,r.height,parseFloat(getComputedStyle(el).borderTopLeftRadius)||18,isModal?1:0];
      });
      const {layout,image}=wallpaper(w,h);
      const signature=[w,h,dpr,layout,Boolean(image),...rects.flat()].join(',');
      if(signature===previous)return;previous=signature;
      if(w!==width||h!==height||dpr!==scale||layout!==lastLayout||image!==lastImage){
        width=w;height=h;scale=dpr;lastLayout=layout;lastImage=image;
        canvas.width=Math.ceil(w*dpr);canvas.height=Math.ceil(h*dpr);backdrop(w,h,dpr,layout,image);
        if(image)canvas.dataset.wallpaper=layout;else delete canvas.dataset.wallpaper;
      }
      ctx.setTransform(dpr,0,0,dpr,0,0);ctx.drawImage(source,0,0,w,h);
      for(const [x,y,rw,rh,radius,isModal] of rects){
        renderLiquidRect(x,y,rw,rh,radius,dpr,isModal===1);
      }
      host.dataset.glassOptics='refraction';
    }
    function schedule(){if(!frame)frame=requestAnimationFrame(draw);}
    const observer=new ResizeObserver(schedule);observer.observe(host);
    for(const surface of surfaces)if(surface)observer.observe(surface);
    new MutationObserver(schedule).observe(host,{attributes:true,attributeFilter:['class'],childList:true});
    window.addEventListener('resize',schedule,{passive:true});schedule();
  }
})();
