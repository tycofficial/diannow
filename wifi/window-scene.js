(() => {
  'use strict';
  const ui=window.diannowWindowTools;if(!ui)return;
  const $=id=>document.getElementById(id);
  const make=(tag,cls,text)=>{const el=document.createElement(tag);if(cls)el.className=cls;if(text)el.textContent=text;return el;};
  const main=$('glassScreen'),button=make('button');button.id='windowWorkspace';button.type='button';ui.decorate(button,'screen','应用窗口',true);
  $('quickApps').after(button);
  const dialog=ui.modal('应用窗口');dialog.id='windowPicker';
  const back=make('button','window-return','返回原桌面'),list=make('div','window-list'),hint=make('p','glass-hint');
  const zoom=make('button','window-return','放大到可用空间');let fill=false;
  back.type='button';zoom.type='button';back.hidden=true;zoom.hidden=true;dialog.append(back,zoom,hint,list);
  zoom.onclick=()=>{fill=!fill;zoom.textContent=fill?'使用原窗口尺寸':'放大到可用空间';fit();ui.closePanel();};
  const viewport=make('div','window-viewport'),paper=make('div','window-paper'),canvas=make('canvas'),widgets=make('div','window-widgets');
  const feed=make('video','window-feed');feed.muted=true;feed.playsInline=true;feed.autoplay=true;feed.hidden=true;
  const cursor=make('div','window-cursor');cursor.hidden=true;cursor.setAttribute('aria-hidden','true');
  cursor.append($('remoteCursor').querySelector('svg').cloneNode(true));
  viewport.id='windowSurface';viewport.hidden=true;viewport.tabIndex=0;viewport.setAttribute('aria-label','Windows 应用窗口');
  paper.append(canvas,widgets,feed);viewport.append(paper,cursor);main.append(viewport);
  const ctx=canvas.getContext('2d'),nodes=new Map(),buttons=new Map();
  const info=make('span','window-state');info.id='windowState';$('status').after(info);
  let token='',selected=null,connection=null,renderChannel=null,size=null,serial=0,mutation=0,processing=Promise.resolve(),recovering=false,lastSceneAt=-Infinity;
  let nativeTrack=null,resizeTimer=0,requestedSize='',frameRequest;
  window.diannowWindowAlive=(ch,age)=>ch===connection&&!!token&&
    ((nativeTrack?.readyState==='live'&&feed.readyState>=2)||performance.now()-lastSceneAt<age);
  let targetPoint=null,lastPointer={x:.5,y:.5},firstFrameTimer=0,selecting=false;
  let relativeSeq=0,padDown=null;
  let pendingScroll=null,scrollBusy=false,scrollFrame=0,suppressTapUntil=0;
  function remember(key){try{if(key)sessionStorage.setItem('diannow.selected-window',key);else sessionStorage.removeItem('diannow.selected-window');}catch{}}
  const editor=ui.modal('编辑文本'),field=make('textarea'),commit=make('button','window-return','提交到 Windows');
  field.setAttribute('aria-label','窗口控件文本');field.maxLength=2048;editor.append(field,commit);
  function status(text){if(info.textContent!==text)info.textContent=text;}
  function fit(){
    if(!size||viewport.hidden)return;
    const r=viewport.getBoundingClientRect(),scale=Math.min(nativeTrack||fill?Infinity:1,r.width/size[0],r.height/size[1]);if(!scale)return;
    paper.style.width=size[0]+'px';paper.style.height=size[1]+'px';paper.style.left=(r.width-size[0]*scale)/2+'px';paper.style.top=(r.height-size[1]*scale)/2+'px';paper.style.transform='scale('+scale+')';
    paintPointer();
  }
  function pixelSize(){
    const r=main.getBoundingClientRect(),scale=Math.min(4,window.devicePixelRatio||1);
    return {width:Math.max(2,2*Math.round(r.width*scale/2)),height:Math.max(2,2*Math.round(r.height*scale/2))};
  }
  function resizeNative(){
    if(!nativeTrack||selecting||!token)return;
    clearTimeout(resizeTimer);
    const active=token;
    resizeTimer=setTimeout(()=>{
      if(token!==active||!nativeTrack)return;
      const pixels=pixelSize(),signature=pixels.width+'×'+pixels.height;
      if(requestedSize===signature)return;
      requestedSize=signature;
      ui.request('winFit',{window:active,...pixels}).catch(error=>{
        if(token===active){requestedSize='';status(error.message);}
      });
    },180);
  }
  new ResizeObserver(()=>{fit();resizeNative();}).observe(main);
  function clear(){
    clearTimeout(resizeTimer);
    if(frameRequest!==undefined)feed.cancelVideoFrameCallback?.(frameRequest);
    frameRequest=undefined;nativeTrack=null;requestedSize='';feed.hidden=true;feed.onloadeddata=null;feed.onresize=null;
    feed.pause();feed.srcObject=null;canvas.hidden=false;widgets.hidden=false;
    pendingScroll=null;cancelAnimationFrame(scrollFrame);scrollFrame=0;targetPoint=null;
    relativeSeq=0;padDown=null;cursor.hidden=true;
    size=null;nodes.clear();buttons.clear();widgets.replaceChildren();ctx.clearRect(0,0,canvas.width,canvas.height);serial=0;processing=Promise.resolve();
  }
  function mode(on){
    document.body.classList.toggle('window-view',on);viewport.hidden=!on;back.hidden=!on;zoom.hidden=!on||!!nativeTrack;window.diannowSetWindowView(on);
  }
  function desktop(message=''){
    ++mutation;clearTimeout(firstFrameTimer);selecting=false;selected=null;token='';connection=null;renderChannel=null;
    $('desktopInput').inert=false;
    remember(null);mode(false);clear();status(message);
    ui.request('winEnd',{anchor:window.diannowWindowPadAnchor?.()}).catch(()=>{});$('desktopInput').focus({preventScroll:true});
  }
  window.diannowReturnToDesktop=desktop;
  async function act(data){
    const active=token;if(!active)return false;
    const now=performance.now();status('等待 Windows 回执');
    try{await ui.request('winAct',{window:active,...data});if(token===active){lastSceneAt=performance.now();status('Windows 已响应 · '+Math.round(performance.now()-now)+' ms');}return token===active;}
    catch(e){if(token===active)status(e.message);return false;}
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
  async function apply(packet,ch){
    if(packet.window!==token||(ch!==connection&&ch!==renderChannel)||packet.seq<=serial)return;
    const pieces=await Promise.all((packet.tiles||[]).map(async ([x,y,w,h,data])=>[x,y,w,h,data.startsWith('#')?data:await tileImage(data)]));
    if(packet.window!==token||(ch!==connection&&ch!==renderChannel))return;
    if(packet.size){
      size=packet.size;
      if(canvas.width!==size[0]||canvas.height!==size[1]){
        const previous=document.createElement('canvas');previous.width=canvas.width;previous.height=canvas.height;
        previous.getContext('2d').drawImage(canvas,0,0);
        canvas.width=size[0];canvas.height=size[1];ctx.drawImage(previous,0,0,size[0],size[1]);
      }
      fit();
    }
    for(const key of packet.remove||[]){buttons.get(key)?.remove();buttons.delete(key);nodes.delete(key);}
    for(const [key,node] of Object.entries(packet.nodes||{}))place(key,node);
    for(const [x,y,w,h,img] of pieces){
      if(typeof img==='string'){ctx.fillStyle=img;ctx.fillRect(x,y,w,h);}else ctx.drawImage(img,x,y,w,h);
    }
    serial=packet.seq;
    if(connection?.readyState==='open')connection.send(JSON.stringify({type:'winConsumed',window:token,seq:serial}));
    if(selecting){
      clearTimeout(firstFrameTimer);
      if(packet.moreTiles){firstFrameTimer=setTimeout(()=>desktop('窗口画面超时，已返回桌面'),10000);return;}
      selecting=false;$('desktopInput').inert=false;mode(true);fit();viewport.focus({preventScroll:true});
    }
    if(!info.textContent||info.textContent==='正在读取窗口…')status(selected?.name||'应用窗口');
  }
  const watched=new WeakSet();
  function observe(ch){
    if(!ch||watched.has(ch))return;watched.add(ch);
    ch.addEventListener('close',()=>{
      if(ch===renderChannel&&token&&selected){token='';status('正在恢复窗口图块');}
    },{once:true});
    ch.addEventListener('message',event=>{
      if(typeof event.data!=='string'||!event.data.includes('"windowDelta"'))return;
      let p;try{p=JSON.parse(event.data);}catch{return;}
      if(p.type!=='windowDelta'||p.window!==token||(ch!==connection&&ch!==renderChannel))return;
      lastSceneAt=performance.now();
      if(p.ended){desktop('窗口已关闭，已返回桌面');return;}
      processing=processing.then(()=>apply(p,ch)).catch(()=>{if(p.window===token)desktop('窗口画面未能显示，已返回桌面');});
    });
  }
  function presentNative(track,id){
    nativeTrack=track;feed.hidden=false;canvas.hidden=true;widgets.hidden=true;
    function sizeChanged(){
      if(id!==mutation||!feed.videoWidth||!feed.videoHeight)return;
      size=[feed.videoWidth,feed.videoHeight];fit();
    }
    function presented(){
      frameRequest=undefined;
      if(id!==mutation||!selecting||!feed.videoWidth||!feed.videoHeight)return;
      clearTimeout(firstFrameTimer);
      selecting=false;$('desktopInput').inert=false;sizeChanged();mode(true);fit();
      status((selected?.name||'应用窗口')+' · '+size.join(' × '));viewport.focus({preventScroll:true});
      resizeNative();
    }
    feed.onresize=sizeChanged;
    if(feed.requestVideoFrameCallback)frameRequest=feed.requestVideoFrameCallback(presented);
    else feed.onloadeddata=presented;
    feed.srcObject=new MediaStream([track]);
    feed.play().catch(()=>{if(id===mutation)desktop('浏览器未能播放窗口画面，已返回桌面');});
  }
  async function select(item){
    const id=++mutation,ch=window.diannowAppChannel?.();if(!ch){status('等待电脑连接');return;}
    const track=window.diannowNativeWindowTrack?.(),pixels=pixelSize();
    observe(ch);connection=ch;renderChannel=track?null:window.diannowRenderChannel?.();if(renderChannel)observe(renderChannel);
    clearTimeout(firstFrameTimer);token='';selected=item;clear();selecting=true;
    document.body.classList.remove('window-view');viewport.hidden=true;back.hidden=false;zoom.hidden=true;$('desktopInput').inert=true;
    status('正在读取窗口…');
    try{
      const reply=await ui.request('winSelect',{key:item.key,renderProtocol:track?3:2,...pixels});
      if(id!==mutation||ch!==connection)return;
      token=reply.window;window.diannowSetWindowView(true);lastSceneAt=performance.now();item.name=reply.name;remember(item.key);
      firstFrameTimer=setTimeout(()=>desktop('窗口首帧超时，已返回桌面'),10000);
      if(reply.video&&track){requestedSize=pixels.width+'×'+pixels.height;presentNative(track,id);}
      if(ch.readyState==='open')ch.send(JSON.stringify({type:'winConsumed',window:token,seq:0}));
    }catch(e){if(id===mutation)desktop(e.message+'，已返回桌面');}
  }
  back.onclick=()=>{ui.closePanel();desktop();};
  button.onclick=async()=>{
    if(!ui.openDialog(dialog))return;
    list.replaceChildren();hint.textContent='正在读取打开的 Windows 窗口…';
    try{
      const reply=await ui.request('winList');if(!dialog.open)return;
      hint.textContent=reply.items.length?'':'电脑上没有打开的应用窗口';
      for(const item of reply.items){
        const row=make('button','window-option',item.name);row.type='button';
        row.onclick=()=>{ui.closePanel();select(item);};list.append(row);
      }
    }catch(e){hint.textContent=e.message;}
  };
  function point(e){
    const r=paper.getBoundingClientRect();if(!r.width||!r.height)return null;
    const x=(e.clientX-r.x)/r.width,y=(e.clientY-r.y)/r.height;return x>=0&&x<=1&&y>=0&&y<=1?{x,y}:null;
  }
  function paintPointer(point=lastPointer){
    lastPointer=point;
    if(viewport.hidden||!size)return;
    const r=paper.getBoundingClientRect(),area=viewport.getBoundingClientRect();
    cursor.style.left=(r.left-area.left+point.x*r.width)+'px';
    cursor.style.top=(r.top-area.top+point.y*r.height)+'px';
    cursor.hidden=false;
  }
  function scheduleScroll(p,delta){
    if(!delta||!token)return;
    pendingScroll={p,delta:Math.max(-960,Math.min(960,(pendingScroll?.delta||0)+delta)),window:token};
    if(!scrollBusy&&!scrollFrame)scrollFrame=requestAnimationFrame(flushScroll);
  }
  async function flushScroll(){
    scrollFrame=0;const next=pendingScroll;pendingScroll=null;
    if(!next||next.window!==token)return;
    scrollBusy=true;try{await act({kind:'scroll',...next.p,delta:Math.round(next.delta)});}
    finally{scrollBusy=false;if(pendingScroll&&!scrollFrame)scrollFrame=requestAnimationFrame(flushScroll);}
  }
  viewport.addEventListener('pointerdown',e=>{
    const p=point(e);if(!p||!e.isPrimary)return;
    paintPointer(p);suppressTapUntil=0;targetPoint={id:e.pointerId,x:e.clientX,y:e.clientY,lastY:e.clientY,p,moved:false};
  });
  function travel(e){
    const start=targetPoint;if(!start||start.id!==e.pointerId)return;
    if(!start.moved&&Math.hypot(e.clientX-start.x,e.clientY-start.y)<=6)return;
    start.moved=true;const delta=(e.clientY-start.lastY)*3;start.lastY=e.clientY;
    if(e.pointerType==='touch'||e.pointerType==='pen'){e.preventDefault();scheduleScroll(start.p,delta);}
  }
  viewport.addEventListener('pointermove',e=>{const p=point(e);if(p&&e.pointerType!=='touch')paintPointer(p);travel(e);});
  viewport.addEventListener('pointerup',e=>{
    const start=targetPoint;if(!start||start.id!==e.pointerId)return;
    travel(e);targetPoint=null;
    if(start.moved){suppressTapUntil=performance.now()+650;return;}
    paintPointer(start.p);if(!e.target.closest('button'))act({kind:e.button===2?'right':'click',...start.p});
  });
  viewport.addEventListener('click',e=>{
    if(e.detail&&performance.now()<suppressTapUntil){e.preventDefault();e.stopImmediatePropagation();}
  },true);
  viewport.onpointercancel=()=>targetPoint=null;viewport.oncontextmenu=e=>e.preventDefault();
  viewport.addEventListener('wheel',e=>{const p=point(e);if(!p)return;e.preventDefault();scheduleScroll(p,-e.deltaY*(e.deltaMode===1?16:e.deltaMode===2?viewport.clientHeight:1));},{passive:false});
  window.diannowWindowInput=(event,ack)=>{
    if(!token||selecting)return false;
    let operation;const p=lastPointer;
    if(event.type==='release'){padDown=null;return true;}
    if(event.type==='relative'){
      if(event.seq&&event.seq<=relativeSeq)return true;
      if(event.seq)relativeSeq=event.seq;
      const rect=paper.getBoundingClientRect(),clamp=x=>Math.max(0,Math.min(1,x));
      if(event.dx||event.dy){
        if(padDown){padDown.travel+=Math.hypot(event.dx||0,event.dy||0);padDown.moved=padDown.travel>4;}
        paintPointer({x:clamp(p.x+(event.dx||0)/Math.max(1,rect.width)),y:clamp(p.y+(event.dy||0)/Math.max(1,rect.height))});
      }
      return true;
    }
    if(event.type==='move')return true;
    if(event.type==='text')operation={kind:'insert',text:event.text};
    else if(event.type==='button'){
      if(event.down){padDown={button:event.button,travel:0};return true;}
      const pressed=padDown;padDown=null;
      if(!pressed||pressed.moved||pressed.button!==event.button)return true;
      operation={kind:event.button===2?'right':'click',...p};
    }
    else if(event.type==='wheel')operation={kind:'scroll',...p,delta:event.delta};
    else if(event.type==='keyState')operation={kind:'key',code:event.code,down:event.down};
    else if(event.type==='key'&&!event.modifiers?.length){
      if(event.key.length===1)operation={kind:'insert',text:event.key};
      else{act({kind:'key',code:event.key,down:true}).then(ok=>ok&&act({kind:'key',code:event.key,down:false})).then(ok=>ack(!ok));return true;}
    }else{return false;}
    act(operation).then(ok=>ack(!ok));return true;
  };
  viewport.addEventListener('keydown',e=>{
    if(e.isComposing||e.metaKey||e.ctrlKey||e.altKey||e.key.length!==1)return;
    e.preventDefault();e.stopPropagation();act({kind:'insert',text:e.key});
  });
  viewport.addEventListener('keyup',e=>{if(!e.ctrlKey&&!e.altKey&&!e.metaKey&&e.key.length===1)e.stopPropagation();});
  document.addEventListener('visibilitychange',()=>{
    if(document.hidden&&selected&&connection){
      ++mutation;clearTimeout(firstFrameTimer);selecting=false;connection=null;token='';status('窗口已暂停');
      clear();
      ui.request('winEnd',{resume:false,anchor:window.diannowWindowPadAnchor?.()}).catch(()=>{});
    }
  });
  if(window.diannowWindowActive){
    try{const key=sessionStorage.getItem('diannow.selected-window');if(key){selected={key};mode(true);status('正在找回上次的应用窗口');}}catch{}
  }
  // A replacement reliable channel starts a fresh snapshot for this window.
  setInterval(async()=>{
    if(!selected||selecting||recovering||document.hidden)return;
    const ch=window.diannowAppChannel?.();if(!ch||ch===connection&&token||!window.diannowInputHealth.ready(ch))return;
    if(ch===connection&&info.textContent==='正在读取窗口…')return;
    recovering=true;try{await select(selected);}finally{recovering=false;}
  },800);
})();
