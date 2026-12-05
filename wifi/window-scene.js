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
  viewport.id='windowSurface';viewport.hidden=true;viewport.tabIndex=0;viewport.setAttribute('aria-label','Windows 应用窗口');
  paper.append(canvas,widgets);viewport.append(paper);main.append(viewport);
  const ctx=canvas.getContext('2d'),nodes=new Map(),buttons=new Map();
  const info=make('span','window-state');info.id='windowState';$('status').after(info);
  let token='',selected=null,connection=null,renderChannel=null,size=null,serial=0,mutation=0,processing=Promise.resolve(),recovering=false,lastSceneAt=-Infinity;
  window.diannowWindowAlive=(ch,age)=>ch===connection&&!!token&&performance.now()-lastSceneAt<age;
  let targetPoint=null,flashTimer=null,lastPointer=null;
  function remember(key){try{if(key)sessionStorage.setItem('diannow.selected-window',key);else sessionStorage.removeItem('diannow.selected-window');}catch{}}
  const editor=ui.modal('编辑文本'),field=make('textarea'),commit=make('button','window-return','提交到 Windows');
  field.setAttribute('aria-label','窗口控件文本');field.maxLength=2048;editor.append(field,commit);
  function status(text){if(info.textContent!==text)info.textContent=text;}
  function fit(){
    if(!size||viewport.hidden)return;
    const r=viewport.getBoundingClientRect(),scale=Math.min(fill?Infinity:1,r.width/size[0],r.height/size[1]);if(!scale)return;
    paper.style.width=size[0]+'px';paper.style.height=size[1]+'px';paper.style.left=(r.width-size[0]*scale)/2+'px';paper.style.top=(r.height-size[1]*scale)/2+'px';paper.style.transform='scale('+scale+')';
  }
  new ResizeObserver(fit).observe(viewport);
  function clear(){
    size=null;nodes.clear();buttons.clear();widgets.replaceChildren();ctx.clearRect(0,0,canvas.width,canvas.height);serial=0;processing=Promise.resolve();
  }
  function mode(on){
    document.body.classList.toggle('window-view',on);viewport.hidden=!on;back.hidden=!on;zoom.hidden=!on;window.diannowSetWindowView(on);
  }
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
    if(packet.size){
      size=packet.size;canvas.width=size[0];canvas.height=size[1];fit();
    }
    for(const key of packet.remove||[]){buttons.get(key)?.remove();buttons.delete(key);nodes.delete(key);}
    for(const [key,node] of Object.entries(packet.nodes||{}))place(key,node);
    const pieces=await Promise.all((packet.tiles||[]).map(async ([x,y,w,h,data])=>[x,y,w,h,data.startsWith('#')?data:await tileImage(data)]));
    if(packet.window!==token||(ch!==connection&&ch!==renderChannel))return;
    for(const [x,y,w,h,img] of pieces){
      if(typeof img==='string'){ctx.fillStyle=img;ctx.fillRect(x,y,w,h);}else ctx.drawImage(img,x,y,w,h);
    }
    serial=packet.seq;
    if(connection?.readyState==='open')connection.send(JSON.stringify({type:'winConsumed',window:token,seq:serial}));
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
      if(p.ended){selected=null;token='';remember(null);clear();status('窗口已关闭，点「应用窗口」可重新选择');return;}
      processing=processing.then(()=>apply(p,ch)).catch(()=>{if(p.window===token){token='';status('窗口内容已变化，正在重新同步');}});
    });
  }
  async function select(item){
    const id=++mutation,ch=window.diannowAppChannel?.();if(!ch){status('等待电脑连接');return;}
    observe(ch);connection=ch;renderChannel=window.diannowRenderChannel?.();if(renderChannel)observe(renderChannel);
    token='';selected=item;clear();mode(true);status('正在读取窗口…');
    try{
      const reply=await ui.request('winSelect',{key:item.key,renderProtocol:2});
      if(id!==mutation||ch!==connection)return;
      token=reply.window;lastSceneAt=performance.now();item.name=reply.name;remember(item.key);
      if(ch.readyState==='open')ch.send(JSON.stringify({type:'winConsumed',window:token,seq:0}));
      viewport.focus({preventScroll:true});
    }catch(e){if(id===mutation){selected=null;remember(null);status(e.message);}}
  }
  back.onclick=async()=>{
    ++mutation;selected=null;token='';connection=null;remember(null);clear();ui.closePanel();
    try{await ui.request('winEnd');}catch{}mode(false);status('');$('desktopInput').focus({preventScroll:true});
  };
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
  function flash(e){
    const r=viewport.getBoundingClientRect();viewport.style.setProperty('--tap-x',(e.clientX-r.x)+'px');
    viewport.style.setProperty('--tap-y',(e.clientY-r.y)+'px');viewport.classList.add('pressed');
    clearTimeout(flashTimer);flashTimer=setTimeout(()=>viewport.classList.remove('pressed'),160);
  }
  viewport.addEventListener('pointerdown',e=>{flash(e);lastPointer=point(e);if(!e.target.closest('button'))targetPoint={x:e.clientX,y:e.clientY};});
  viewport.addEventListener('pointerup',e=>{
    const start=targetPoint;targetPoint=null;if(!start||e.target.closest('button'))return;
    const p=point(e);if(!p)return;
    const amount=e.clientY-start.y;
    if(Math.abs(amount)>15)act({kind:'scroll',...p,delta:Math.round(amount*2)});
    else if(Math.abs(e.clientX-start.x)<12)act({kind:e.button===2?'right':'click',...p});
  });
  viewport.onpointercancel=()=>targetPoint=null;viewport.oncontextmenu=e=>e.preventDefault();
  viewport.addEventListener('wheel',e=>{const p=point(e);if(!p)return;e.preventDefault();act({kind:'scroll',...p,delta:-e.deltaY});},{passive:false});
  window.diannowWindowInput=(event,ack)=>{
    if(!token)return false;
    let operation;const p=lastPointer||{x:.5,y:.5};
    if(event.type==='text')operation={kind:'insert',text:event.text};
    else if(event.type==='button'){if(!event.down)return true;operation={kind:event.button===2?'right':'click',...p};}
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
      ++mutation;connection=null;token='';status('窗口已暂停');
      ui.request('winEnd',{resume:false}).catch(()=>{});
    }
  });
  if(window.diannowWindowActive){
    try{const key=sessionStorage.getItem('diannow.selected-window');if(key){selected={key};mode(true);status('正在找回上次的应用窗口');}}catch{}
  }
  // A replacement reliable channel starts a fresh snapshot for this window.
  setInterval(async()=>{
    if(!selected||recovering||document.hidden||!document.body.classList.contains('window-view'))return;
    const ch=window.diannowAppChannel?.();if(!ch||ch===connection&&token||!window.diannowInputHealth.ready(ch))return;
    if(ch===connection&&info.textContent==='正在读取窗口…')return;
    recovering=true;try{await select(selected);}finally{recovering=false;}
  },800);
})();
