// Keep WebKit's inline video controls and compositing layer out of hit testing.
const inputSurface=document.getElementById('desktopInput');
const pointerModeButton=document.getElementById('pointerMode');
let relativeMode=false;
let relativeSurface=null;
function usePadSurface(surface){
 if(padGestures.pointers.size&&relativeSurface!==surface)return false;
 relativeSurface=surface;
 return true;
}
window.diannowWindowPadGesture=(surface,phase,event)=>{
 if(phase==='down'){
  if(!relativeMode||!usePadSurface(surface))return false;
 }else if(relativeSurface!==surface||!padGestures.pointers.has(event.pointerId))return false;
 if(phase==='cancel')padGestures.cancel();
 else padGestures[phase](event);
 if(!padGestures.pointers.size)relativeSurface=null;
 return true;
};
window.diannowReleaseWindowPad=surface=>{
 if(relativeSurface===surface){padGestures.cancel();relativeSurface=null;}
};
window.diannowReleaseScreenPad=()=>{
 if(relativeSurface===pad){padGestures.cancel();relativeSurface=null;}
};
function showPointerMode(){
 pointerModeButton.setAttribute('aria-pressed',String(relativeMode));
 pointerModeButton.textContent=relativeMode?'触控板模式':'直接指向';
 const action=document.getElementById('touchMode').value;
 inputSurface.setAttribute('aria-label',relativeMode?'远程触控板，轻点点击，长按后拖动':action==='scroll'?'远程桌面，单指上下滚动，轻点点击':action==='drag'?'远程桌面，按住并移动可拖动窗口或选中文字':'远程桌面，Windows 原生触控');
}
document.getElementById('touchMode').addEventListener('change',showPointerMode);
pointerModeButton.onclick=()=>{
 release();relativeMode=!relativeMode;showPointerMode();
 if(window.diannowWindowActive){
  window.diannowFocusWindowInput?.();
  window.diannowUpdateWindowPointerMode?.(relativeMode);
 }else inputSurface.focus({preventScroll:true});
};
showPointerMode();
function previewPointer(p){cursorMovedAt=performance.now();paintCursor(p);}
// Send the first sample immediately. Keep the latest coordinates locally
// between updates, including on high-rate touchscreens and slow routes.
let lastMotionFlush=-Infinity,motionTimer=0,wheelStreamSeq=0,wheelStreamTotal=0;
let wheelTail=null,wheelTailTimer=null;
function discardWheelTail(){
 clearTimeout(wheelTailTimer);wheelTailTimer=null;wheelTail=null;
}
function resetWheelStream(){discardWheelTail();wheelStreamSeq=0;wheelStreamTotal=0;}
window.diannowResetWheelStream=resetWheelStream;
window.diannowDiscardWheelTail=discardWheelTail;
function wheelCheckpointReady(){
 return control?.readyState==='open'&&control.bufferedAmount<512&&!reliableInputs.length&&gestureReceipts.canSend(control,'wheelStream');
}
function writeWheelStream(channel,wheel,checkpoint=false){
 const total=wheelStreamTotal+wheel.delta;
 const packet={type:'wheelStream',seq:wheelStreamSeq+1,total:Math.round(total)};
 if(wheel.x!==undefined&&wheel.y!==undefined){packet.x=wheel.x;packet.y=wheel.y;}
 if(checkpoint){packet.id=++inputId;packet.checkpoint=true;}
 if(!writeInput(channel,packet))return false;
 wheelStreamSeq=packet.seq;wheelStreamTotal=total;
 discardWheelTail();
 if(!checkpoint){
  // The latest cumulative sample is sufficient if any fast packet was lost,
  // including the final sample when a scroll ends.
  wheelTail={...wheel,delta:0};wheelTailTimer=setTimeout(flushWheelTail,35);
 }
 return true;
}
function flushWheelTail(){
 wheelTailTimer=null;
 if(!wheelTail||!connected||window.diannowWindowActive||performance.now()-wheelTail.at>250){discardWheelTail();return;}
 if(wheelCheckpointReady()&&writeWheelStream(control,wheelTail,true))return;
 wheelTailTimer=setTimeout(flushWheelTail,25);
}
function flushMotion(){
 motionTimer=0;lastMotionFlush=performance.now();
 motionQueue.flush();
 if(pendingMove&&send(pendingMove,true))pendingMove=null;
 if(pendingWheel){
  if(performance.now()-pendingWheel.at>400){pendingWheel=null;}
  else if(backendFeatures.includes('wheelStream')&&!window.diannowWindowActive){
   if(inputHealth.ready(motion)&&motion.bufferedAmount<512){
    if(writeWheelStream(motion,pendingWheel))pendingWheel=null;
   }else if(wheelCheckpointReady()&&writeWheelStream(control,pendingWheel,true))pendingWheel=null;
  }else if(send(pendingWheel))pendingWheel=null;
 }
}
function queueWheel(event){
 const at=performance.now(),previous=pendingWheel&&at-pendingWheel.at<=400?pendingWheel.delta:0;
 pendingWheel={...event,delta:Math.max(-1200,Math.min(1200,previous+event.delta)),at};
}
function scheduleMotion(){
 if(motionTimer)return;
 const rtt=inputHealth.rtt(motion)||inputHealth.rtt(control)||0;
 const interval=rtt>120?24:rtt>45?8:0;
 const remaining=interval-(performance.now()-lastMotionFlush);
 if(remaining<=0)flushMotion();else motionTimer=setTimeout(flushMotion,remaining);
}
function touchHandler(){return relativeMode?padGestures:touchGestures;}
inputSurface.onpointerdown=e=>{
 if(!requireInput())return;
 if(e.pointerType==='touch'&&relativeMode&&!usePadSurface(inputSurface))return;
 e.preventDefault();typing.blur();inputSurface.focus({preventScroll:true});capturePointer(inputSurface,e);
 pendingMove=null;
 if(e.pointerType==='touch'){
  if(!relativeMode){lastPoint=point(e);previewPointer(lastPoint);}
  touchHandler().down(e);return;
 }
 lastPoint=point(e);previewPointer(lastPoint);mouseControlActive=true;
 const button=e.button===2?2:e.button===1?1:0;
 pointers.set(e.pointerId,button);mouseDown=true;send({type:'button',button,down:true,...lastPoint});
};
inputSurface.onpointermove=e=>{
 if(!connected)return;
 if(e.pointerType==='touch'){
  const gestures=touchHandler();if(!gestures.pointers.has(e.pointerId))return;
  e.preventDefault();
  gestures.move(e);
  if(!relativeMode&&gestures.pointers.size===1&&(gestures.gesture?.mode==='native'||gestures.gesture?.mode==='drag'&&gestures.gesture.moved)){
   lastPoint=point(e);previewPointer(lastPoint);
  }
  scheduleMotion();return;
 }
 lastPoint=point(e);previewPointer(lastPoint);
 if(!mouseControlActive&&!pointers.has(e.pointerId))return;
 e.preventDefault();pendingMove={type:'move',...lastPoint};scheduleMotion();
};
inputSurface.onpointerup=e=>{
 if(e.pointerType==='touch'){
  touchHandler().up(e);if(relativeMode)motionQueue.checkpointRelative();scheduleMotion();return;
 }
 if(!pointers.has(e.pointerId))return;
 lastPoint=point(e);previewPointer(lastPoint);
 pendingMove=null;send({type:'button',button:pointers.get(e.pointerId),down:false,...lastPoint});
 pointers.delete(e.pointerId);mouseDown=!!pointers.size;
};
function captured(id){
 return pointers.has(id)||touchGestures.pointers.has(id)||
  (relativeSurface===inputSurface&&padGestures.pointers.has(id));
}
inputSurface.onpointercancel=e=>{if(captured(e.pointerId))release();};
inputSurface.onlostpointercapture=inputSurface.onpointercancel;
inputSurface.oncontextmenu=e=>e.preventDefault();
inputSurface.onwheel=e=>{
 e.preventDefault();const scale=e.deltaMode===1?16:e.deltaMode===2?video.clientHeight:1;
 queueWheel({type:'wheel',delta:-e.deltaY*scale,...point(e)});scheduleMotion();
};
for(const type of ['pointerup','pointermove','pointercancel']){
 window.addEventListener(type,e=>{
  if(e.target!==inputSurface&&captured(e.pointerId))inputSurface['on'+type](e);
 });
}
new ResizeObserver(()=>{if(connected)paintCursor(remoteCursorPoint);}).observe(inputSurface);
// WebKit may synthesize proprietary pinch events alongside Pointer Events.
for(const type of ['gesturestart','gesturechange','gestureend']){
 document.addEventListener(type,e=>e.preventDefault(),{passive:false});
}
