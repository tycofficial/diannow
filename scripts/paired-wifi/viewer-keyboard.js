const oskPanel=document.getElementById('oskPanel'),oskHeld=new Set();
const oskGrid=document.getElementById('oskRows');
const oskHeldKeys=new Map();
const oskMods=new Set(['ShiftLeft','ControlLeft','AltLeft','AltRight','MetaLeft']);
const oskNames={
 Escape:['esc','退出'],Backspace:['⌫','退格'],Delete:['del','删除'],Tab:['⇥','制表'],
 CapsLock:['⇪','大写锁定'],Enter:['↵','回车'],ShiftLeft:['⇧','Shift'],ControlLeft:['ctrl','Ctrl'],
 MetaLeft:['win','Windows'],AltLeft:['alt','Alt'],AltRight:['alt','右 Alt'],Space:['空格','空格'],
 ArrowLeft:['←','向左'],ArrowRight:['→','向右'],ArrowUp:['↑','向上'],ArrowDown:['↓','向下'],
 PageUp:['PgUp','上翻页'],PageDown:['PgDn','下翻页'],Insert:['ins','插入'],NumLock:['num','数字锁定'],
 Minus:['-','_'],Equal:['=','+'],Backquote:['`','~'],BracketLeft:['[','{'],BracketRight:[']','}'],
 Backslash:['\\','|'],Semicolon:[';',':'],Quote:["'",'"'],Comma:[',','<'],Period:['.','>'],Slash:['/','?'],
 NumpadAdd:['+','数字加'],NumpadSubtract:['−','数字减'],NumpadDivide:['/','数字除'],NumpadMultiply:['×','数字乘'],NumpadDecimal:['.','数字点']
};
const oskNumbers=Array.from('1234567890',(n,i)=>{
 oskNames['Digit'+n]=[n,'!@#$%^&*()'[i]];oskNames['Numpad'+n]=[n,'小键盘 '+n];return 'Digit'+n;
});
const oskLetters=s=>Array.from(s,n=>'Key'+n);
const oskFn=Array.from({length:12},(_,i)=>'F'+(i+1));
const oskArrows=['ArrowLeft','ArrowUp','ArrowDown','ArrowRight'];
const oskPages=[
 ['Escape',...oskFn,'Delete'],
 ['Backquote',...oskNumbers,'Minus','Equal','Backspace'],
 ['Tab',...oskLetters('QWERTYUIOP'),'BracketLeft','BracketRight','Backslash'],
 ['CapsLock',...oskLetters('ASDFGHJKL'),'Semicolon','Quote','Enter'],
 ['ShiftLeft',...oskLetters('ZXCVBNM'),'Comma','Period','Slash','ArrowUp'],
 ['ControlLeft','MetaLeft','AltLeft','Space','AltRight','ArrowLeft','ArrowDown','ArrowRight']
];
const oskAux=[
 ['Escape','F1','F2','F3','F4','F5','F6','Delete'],
 ['Tab','F7','F8','F9','F10','F11','F12','Backspace'],
 ['Home','End','PageUp','PageDown','Insert','CapsLock','NumLock'],
 ['Backquote','Minus','Equal','BracketLeft','BracketRight','Backslash','Semicolon','Quote'],
 ['ShiftLeft','Comma','Period','Slash','ControlLeft','AltLeft','MetaLeft','Enter'],
 oskArrows
];
const oskPad=[
 ['Home','End','PageUp','PageDown','Insert','Delete'],
 ['NumLock','NumpadDivide','NumpadMultiply','NumpadSubtract','Backspace'],
 ['Numpad7','Numpad8','Numpad9','NumpadAdd','ArrowUp'],
 ['Numpad4','Numpad5','Numpad6','ArrowLeft','ArrowRight'],
 ['Numpad1','Numpad2','Numpad3','Enter','ArrowDown'],
 ['Numpad0','NumpadDecimal','Space','ControlLeft','AltLeft']
];
const oskBar=oskPanel.querySelector('.panelTitle');
const oskTabs=document.createElement('div');
oskTabs.className='key-tabs';oskTabs.setAttribute('role','group');oskTabs.setAttribute('aria-label','键盘布局');
oskBar.querySelector('span').textContent='网页键盘';
const oskClose=document.getElementById('closeOsk');
oskClose.type='button';oskClose.textContent='收起';oskClose.setAttribute('aria-label','收起网页键盘');
oskClose.before(oskTabs);
let oskPage=0,oskLayout='';
function oskTarget(){return window.diannowWindowActive?window.diannowWindowTypingTarget?.():null}
function finishOsk(code){
 const h=oskHeldKeys.get(code);
 if(!h)return;
 clearTimeout(h.timer);oskHeldKeys.delete(code);oskHeld.delete(code);
 h.button.classList.remove('down');
 if(h.sticky)h.button.setAttribute('aria-pressed','false');
 if(h.target===oskTarget()&&h.bus===control){
  if(!send({type:'keyState',code,down:false})&&connected&&!window.diannowLid?.restricted?.())notice('请检查键盘连接');
 }
 if(code==='ShiftLeft')oskGrid.classList.remove('shifted');
}
function releaseOsk(){for(const code of [...oskHeld])finishOsk(code)}
function oskPress(code,button,pointer){
 const held=oskHeldKeys.get(code);
 if(held){if(held.sticky)finishOsk(code);return;}
 if(!requireInput())return;
 const target=oskTarget();
 if(window.diannowWindowActive&&!target)return;
 const sticky=oskMods.has(code);
 if(!send({type:'keyState',code,down:true})){notice('按键未发送，请稍后重试');return;}
 const heldKey={code,button,pointer,sticky,target,bus:control};
 oskHeld.add(code);oskHeldKeys.set(code,heldKey);
 button.classList.add('down');
 if(sticky)button.setAttribute('aria-pressed','true');
 if(code==='ShiftLeft')oskGrid.classList.add('shifted');
 if(sticky||['CapsLock','NumLock','Insert','Escape'].includes(code))return;
 function repeat(){
  if(oskHeldKeys.get(code)!==heldKey)return;
  if(!connected||document.hidden||oskPanel.hidden||target!==oskTarget()||control!==heldKey.bus){finishOsk(code);return;}
  // Do not accumulate repeat traffic behind the real press and release.
  const ready=control?.readyState==='open'&&control.bufferedAmount<512&&!reliableInputs.length;
  const rtt=inputHealth.rtt?.(control)||0;
  if(ready&&inputHealth.recent(control,1800)&&(!window.diannowWindowActive||window.diannowWindowRepeatReady?.()))
   send({type:'keyState',code,down:true,repeat:true});
  heldKey.timer=setTimeout(repeat,Math.max(50,Math.min(200,rtt*.65)));
 }
 heldKey.timer=setTimeout(repeat,420);
}
function renderOsk(){
 const width=oskPanel.clientWidth,height=oskPanel.clientHeight;
 if(!width||!height)return;
 const small=width<670,short=height<201;
 const layout=[oskPage,small,short].join('/');
 if(layout===oskLayout)return;
 releaseOsk();oskLayout=layout;
 const mobile=[
  oskNumbers,oskLetters('QWERTYUIOP'),[...oskLetters('ASDFGHJKL'),'Enter'],
  ['ShiftLeft',...oskLetters('ZXCVBNM'),'Backspace'],
  ['ControlLeft','MetaLeft','AltLeft','Space','Comma','Period',...oskArrows]
 ];
 let rows=oskPage===2?oskPad:oskPage===1?oskAux:small?mobile:oskPages;
 if(short&&oskPage===0)rows=rows.slice(1);
 oskGrid.style.setProperty('--rows',rows.length);
 oskPanel.classList.toggle('keys-small',small);
 oskPanel.classList.toggle('keys-short',short);
 for(const [idx,t] of [...oskTabs.children].entries())t.setAttribute('aria-pressed',String(idx===oskPage));
 const frag=document.createDocumentFragment();
 for(const row of rows){
  const line=document.createElement('div');line.className='oskRow';
  for(const code of row){
   const button=document.createElement('button');button.type='button';button.dataset.code=code;
   const [base,alt]=oskNames[code]||[code.replace(/^Key/,'')];
   const pair=alt&&alt.length===1&&!code.startsWith('Numpad');
   button.setAttribute('aria-label',pair?base+' '+alt:alt||base);
   const legend=document.createElement('span');legend.textContent=base;button.append(legend);
   if(pair){const shift=document.createElement('span');shift.className='key-shift';shift.textContent=alt;button.append(shift);}
   if(oskMods.has(code))button.setAttribute('aria-pressed','false');
   if(code==='Space')button.className='space';
   else if(['Enter','ShiftLeft','Backspace','CapsLock','Tab'].includes(code))button.className='wide';
   const finish=e=>{const held=oskHeldKeys.get(code);if(held&&!held.sticky&&held.pointer===e.pointerId)finishOsk(code)};
   button.onpointerdown=e=>{
    if(e.button!==0)return;
    e.preventDefault();e.stopPropagation();capturePointer(button,e);oskPress(code,button,e.pointerId);
   };
   button.onpointerup=button.onpointercancel=button.onlostpointercapture=finish;
   button.oncontextmenu=e=>e.preventDefault();
   button.onclick=e=>{
    if(e.detail||e.pointerType||!e.isTrusted)return;
    oskPress(code,button,-1);if(!oskMods.has(code))finishOsk(code);
   };
   line.append(button);
  }
  frag.append(line);
 }
 oskGrid.replaceChildren(frag);
}
for(const [idx,label] of ['ABC','fn / 符号','数字区'].entries()){
 const b=document.createElement('button');b.type='button';b.textContent=label;
 b.onclick=()=>{oskPage=idx;renderOsk();b.blur()};oskTabs.append(b);
}
new ResizeObserver(renderOsk).observe(oskPanel);
function changeOsk(open){
 if(!open)releaseOsk();
 oskPanel.hidden=!open;
 if(open){typing.blur();requestAnimationFrame(renderOsk);}
}
document.getElementById('webKeyboard').onclick=()=>changeOsk(oskPanel.hidden);
oskClose.onclick=()=>changeOsk(false);
window.addEventListener('blur',releaseOsk);
window.addEventListener('pagehide',releaseOsk);
document.addEventListener('visibilitychange',()=>{if(document.hidden)releaseOsk()});
