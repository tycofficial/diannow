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
  function modal(title){
    const dialog=make('dialog','glass-dialog');
    const heading=make('div','glass-heading'),h=make('h2','',title),close=make('button','glass-close');
    h.id='glass-title-'+document.querySelectorAll('.glass-dialog').length;dialog.setAttribute('aria-labelledby',h.id);
    close.type='button';decorate(close,'close','关闭');close.onclick=()=>dialog.close();
    heading.append(h,close);dialog.append(heading);document.body.append(dialog);
    dialog.addEventListener('click',e=>{if(e.target===dialog){
      const a=dialog.getBoundingClientRect();if(e.clientX<a.left||e.clientX>a.right||e.clientY<a.top||e.clientY>a.bottom)dialog.close();
    }});
    for(const event of ['keydown','keyup'])dialog.addEventListener(event,e=>e.stopPropagation());
    return dialog;
  }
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
      try{ch.send(JSON.stringify({type,id,...data}));}catch{done(Error('电脑未连接'));}
    });
  }
  const isPad=window.diannowMode.isPad,body=document.body;
  body.classList.add(isPad?'glass-pad':'glass-desktop');
  if(matchMedia('(hover:hover) and (prefers-reduced-motion:no-preference)').matches){
    let pendingLight=false,target,x,y;
    body.addEventListener('pointermove',e=>{
      target=e.target.closest?.('.glass-button,.glass-app');if(!target||e.pointerType==='touch')return;
      x=e.clientX;y=e.clientY;if(pendingLight)return;pendingLight=true;
      requestAnimationFrame(()=>{pendingLight=false;if(!target)return;const r=target.getBoundingClientRect();
        target.style.setProperty('--glint-x',(x-r.left)+'px');target.style.setProperty('--glint-y',(y-r.top)+'px');
      });
    },{passive:true});
  }
  const side=make('nav','glass-side');side.setAttribute('aria-label','快捷操作');
  const appsButton=make('button');appsButton.type='button';appsButton.id='quickApps';decorate(appsButton,'apps','应用',true);
  side.append(appsButton);body.append(side);
  if(!isPad){
    const video=$('screen'),main=video.closest('main'),emblem=make('div','glass-wait-mark');
    emblem.append(icon('screen'));emblem.setAttribute('aria-hidden','true');main.append(emblem);main.classList.add('glass-wait');
    const presented=()=>main.classList.remove('glass-wait');
    if(video.requestVideoFrameCallback)video.requestVideoFrameCallback(presented);
    else video.addEventListener('loadeddata',presented,{once:true});
    const b=$('leftRail').querySelector('header>div'),title=b.querySelector('h1'),wrap=make('div');
    title.textContent='DIANNOW';wrap.append(title,$('status'));b.classList.add('glass-brand');b.replaceChildren(logo(),wrap);
    const spot=$('status'),online=()=>{spot.dataset.ready=String(spot.textContent.includes('操作可用'));};
    new MutationObserver(online).observe(spot,{subtree:true,childList:true,characterData:true});online();
    for(const [id,label] of [['audio','声音'],['fullscreen','全屏'],['connect','重连'],['settings','设置'],['compact','收起工具']])decorate($(id),id,label);
    for(const [id,key,label] of [['keyboard','keyboard','键盘'],['microphone','microphone','麦克风'],['right','pointer','右键'],['more','more','更多']])decorate($(id),key,label,true);
    const extra=modal('更多操作'),actions=make('div','glass-other');extra.append(actions);
    for(const el of Array.from($('tools').children)){
      if(!['keyboard','microphone','right','more'].includes(el.id))actions.append(el);
    }
    $('more').onclick=()=>extra.showModal();
    actions.addEventListener('click',e=>{const target=e.target.closest('button');if(target&&!target.hasAttribute('data-mod'))extra.close();});
    $('tools').classList.add('glass-dock');
    const settings=$('settingsPanel');settings.insertBefore($('qualitybar'),settings.querySelector('label'));settings.append($('stats'));
    const displayButton=make('button');displayButton.type='button';decorate(displayButton,'screen','屏幕',true);
    displayButton.onclick=()=>{$('settings').click();$('displayMode').focus();};side.append(displayButton);
    const cursor=$('remoteCursor').querySelector('path');
    if(cursor){cursor.setAttribute('d','M2.6 1.8c-.6-.4-1.2.1-1.1.8l3.3 17.1c.1.8 1.1 1 1.5.3l3.1-5.3 5.4-.7c.8-.1 1.1-1 .4-1.5Z');cursor.setAttribute('fill','#242830');cursor.setAttribute('stroke','#fff');cursor.setAttribute('stroke-width','1.2');cursor.setAttribute('stroke-linejoin','round');}
  }else{
    const h=body.querySelector('header h1'),brand=make('div','glass-brand');h.before(brand);h.textContent='触控板';brand.append(logo(),h);
    decorate($('desktop'),'screen','桌面',true);
  }
  const dialog=modal('快速打开应用');dialog.id='appPicker';
  const searchLabel=make('label','glass-search'),search=make('input');search.type='search';search.placeholder='搜索电脑上的应用';search.setAttribute('aria-label','搜索电脑上的应用');search.autocomplete='off';
  searchLabel.append(icon('search'),search);const hint=make('p','glass-hint'),grid=make('div','glass-grid');
  hint.setAttribute('role','status');grid.setAttribute('aria-label','电脑应用');dialog.append(searchLabel,hint,grid);
  let apps=[],loadedAt=0,loading=null,launching=false,iconsInFlight=0,retryTimer,attempts=0;
  const icons=new Map(),queued=new Map();
  function showIcon(el,name,img){const node=make('img');node.alt='';node.src='data:image/png;base64,'+img;el.replaceChildren(node);}
  async function drain(){
    if(!dialog.open||loading)return;
    while(iconsInFlight<2&&queued.size){const batch=[];
      for(const [key,el] of queued){queued.delete(key);if(el.isConnected)batch.push([key,el]);if(batch.length===4)break;}
      if(!batch.length)continue;
      iconsInFlight++;
      request('appIcons',{keys:batch.map(item=>item[0])}).then(r=>{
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
        if(launching)return;launching=true;hint.textContent='正在打开 '+item.name;
        try{await request('appOpen',{key:item.key});try{localStorage.setItem('diannow.recent-apps',JSON.stringify([item.key,...(Array.isArray(recent)?recent:[]).filter(k=>k!==item.key)].slice(0,8)));}catch{}dialog.close();}
        catch(e){hint.textContent=e.message;}
        finally{launching=false;}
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
  dialog.addEventListener('close',()=>{clearTimeout(retryTimer);attempts=0;visible.disconnect();queued.clear();appsButton.focus({preventScroll:true});});
  search.oninput=render;
  appsButton.onclick=()=>{dialog.showModal();search.value='';search.focus({preventScroll:true});
    if(apps.length)render();if(Date.now()-loadedAt>90000||!apps.length)load();};
})();
