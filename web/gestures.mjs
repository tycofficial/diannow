export class MotionQueue {
  constructor(send){this.send=send;this.reset()}
  reset(){this.touchId=0;this.touchSeq=0;this.relativeX=0;this.relativeY=0;this.relativeSeq=0;this.relativeCheckpointSeq=0;this.pendingTouch=null;this.pendingMove=null;this.pendingRelative=null}
  discardPending(){if(this.pendingRelative){this.relativeX-=this.pendingRelative.dx;this.relativeY-=this.pendingRelative.dy}this.relativeCheckpointSeq=this.relativeSeq;this.pendingTouch=null;this.pendingMove=null;this.pendingRelative=null}
  checkpointRelative(){
    if(this.relativeSeq<=this.relativeCheckpointSeq)return true;
    // The unordered channel can lose the last move. Commit cumulative totals
    // on the reliable channel without replaying deltas already sent there.
    const event={type:'relative',totalX:this.relativeX,totalY:this.relativeY,seq:this.relativeSeq,dx:this.pendingRelative?.dx||0,dy:this.pendingRelative?.dy||0,checkpoint:true};
    if(this.send(event,false)===false)return false;
    this.relativeCheckpointSeq=this.relativeSeq;this.pendingRelative=null;return true;
  }
  emit(event){
    if(event.type==='touch'){
      if(event.phase==='down'){this.touchId++;this.touchSeq=0}
      event={...event,gesture:this.touchId,touchSeq:++this.touchSeq};
      if(event.phase==='move'){this.pendingTouch=event;return}
      this.pendingTouch=null;this.send(event);return;
    }
    if(event.type==='relative'){
      this.relativeX+=event.dx;this.relativeY+=event.dy;
      this.pendingRelative={type:'relative',totalX:this.relativeX,totalY:this.relativeY,dx:(this.pendingRelative?.dx||0)+event.dx,dy:(this.pendingRelative?.dy||0)+event.dy,seq:++this.relativeSeq};return;
    }
    if(event.type==='move'){this.pendingMove=event;return}
    if(event.type==='button'&&event.x!==undefined&&event.y!==undefined)this.pendingMove=null;
    if(event.type==='button'&&this.relativeSeq){this.flush();event={...event,relativeSnapshot:{totalX:this.relativeX,totalY:this.relativeY,seq:this.relativeSeq}}}
    const accepted=this.send(event);
    if(event.type==='button'&&event.relativeSnapshot&&accepted!==false){this.relativeCheckpointSeq=this.relativeSeq;this.pendingRelative=null}
    return accepted;
  }
  flush(){
    if(this.pendingTouch&&this.send(this.pendingTouch,true)!==false)this.pendingTouch=null;
    if(this.pendingMove&&this.send(this.pendingMove,true)!==false)this.pendingMove=null;
    if(this.pendingRelative&&this.send(this.pendingRelative,true)!==false)this.pendingRelative=null;
  }
}

export class TouchGestures {
  constructor({emit,point,mode=()=> 'native',clock=()=>performance.now()}){this.emit=emit;this.point=point;this.mode=mode;this.clock=clock;this.pointers=new Map();this.gesture=null}
  down(event){
    if(this.pointers.has(event.pointerId))return;
    this.pointers.set(event.pointerId,event);
    if(this.pointers.size===1){
      const start=this.point(event);this.gesture={mode:this.mode(),started:this.clock(),start,startClientX:event.clientX,startClientY:event.clientY,last:event,multi:false,moved:false,lastY:event.clientY};
      if(this.gesture.mode==='native'){
        this.gesture.nextUpdate=this.gesture.started+50;
        this.emit({type:'touch',phase:'down',...start});
      }
    }else if(this.gesture){
      const g=this.gesture;
      if(!g.multi){
        if(g.mode==='native')this.emit({type:'touch',phase:'cancel',...(g.moved?this.point(g.last):g.start)});
        if(g.mode==='drag'&&g.dragStarted)this.emit({type:'button',button:0,down:false,...this.point(g.last)});
        const pair=[...this.pointers.values()];g.mid=this.point({clientX:(pair[0].clientX+pair[1].clientX)/2,clientY:(pair[0].clientY+pair[1].clientY)/2});
        g.origins=new Map(pair.map(p=>[p.pointerId,{x:p.clientX,y:p.clientY}]));g.lastY=this.averageY();g.multi=true;
      }
      g.origins.set(event.pointerId,{x:event.clientX,y:event.clientY});g.lastY=this.averageY();
      if(this.pointers.size>2)g.moved=true;
    }
  }
  averageY(){return [...this.pointers.values()].reduce((sum,event)=>sum+event.clientY,0)/this.pointers.size}
  nativeUpdate(gesture,point,now){
    gesture.nextUpdate=now+50;
    this.emit({type:'touch',phase:'move',...point});
  }
  keepAlive(now=this.clock()){
    const gesture=this.gesture;
    if(gesture?.mode!=='native'||gesture.multi||now<gesture.nextUpdate)return;
    // A stationary Win32 contact still needs UPDATE frames during a hold.
    this.nativeUpdate(gesture,gesture.moved?this.point(gesture.last):gesture.start,now);
  }
  move(event){
    if(!this.pointers.has(event.pointerId)||!this.gesture)return;
    this.pointers.set(event.pointerId,event);const g=this.gesture;
    if(g.multi){
      const origin=g.origins.get(event.pointerId);if(origin&&Math.hypot(event.clientX-origin.x,event.clientY-origin.y)>8)g.moved=true;
      if(this.pointers.size===2){
        const y=this.averageY(),delta=Math.round((y-g.lastY)*3);
        if(g.moved&&delta){this.emit({type:'wheel',delta,...g.mid});g.lastY+=delta/3;}
        else if(!g.moved)g.lastY=y;
      }
    }else{
      if(Math.hypot(event.clientX-g.startClientX,event.clientY-g.startClientY)>8)g.moved=true;
      if(Math.hypot(event.clientX-g.last.clientX,event.clientY-g.last.clientY)>0){
        if(g.mode==='native'&&g.moved)this.nativeUpdate(g,this.point(event),this.clock());
        else if(g.mode==='drag'&&g.moved){
          if(!g.dragStarted){g.dragStarted=true;this.emit({type:'button',button:0,down:true,...g.start});}
          this.emit({type:'move',...this.point(event)});
        }
        else if(g.mode==='scroll'&&g.moved){
          const delta=(event.clientY-(g.scrolled?g.lastY:g.startClientY))*3;g.scrolled=true;
          if(delta)this.emit({type:'wheel',delta:Math.round(delta),...g.start});
        }
      }
      g.last=event;g.lastY=event.clientY;
    }
  }
  up(event){
    if(!this.pointers.has(event.pointerId))return;this.move(event);const g=this.gesture;
    if(g&&!g.multi){
      if(g.mode==='native')this.emit({type:'touch',phase:'up',...(g.moved?this.point(event):g.start)});
      else if(g.mode==='drag'&&g.dragStarted)this.emit({type:'button',button:0,down:false,...this.point(event)});
      else if(!g.moved){this.emit({type:'button',button:0,down:true,...g.start});this.emit({type:'button',button:0,down:false,...g.start})}
    }
    this.pointers.delete(event.pointerId);
    if(!this.pointers.size){
      if(g?.multi&&!g.moved&&this.clock()-g.started<450){this.emit({type:'button',button:2,down:true,...g.mid});this.emit({type:'button',button:2,down:false,...g.mid})}
      this.gesture=null;
    }
  }
  cancel(){const g=this.gesture;if(g&&!g.multi){if(g.mode==='native')this.emit({type:'touch',phase:'cancel',...(g.moved?this.point(g.last):g.start)});if(g.mode==='drag'&&g.dragStarted)this.emit({type:'button',button:0,down:false,...this.point(g.last)})}this.pointers.clear();this.gesture=null}
}

export class TrackpadGestures {
  constructor({emit,haptic=()=>{},showHold=()=>{},speed=()=>1.5,clock=()=>performance.now()}) {
    this.emit=emit;this.haptic=haptic;this.showHold=showHold;this.speed=speed;this.clock=clock;
    this.pointers=new Map();this.gesture=null;this.dragging=false;
  }
  down(event){
    if(this.pointers.has(event.pointerId))return;
    this.pointers.set(event.pointerId,event);
    if(this.pointers.size===1){
      this.gesture={started:this.clock(),moved:false,multi:false,holding:false,
        lastX:event.clientX,lastY:event.clientY,origins:new Map([[event.pointerId,{x:event.clientX,y:event.clientY}]])};
    }else if(this.gesture){
      const g=this.gesture;
      this.endHold(g);
      g.multi=true;g.lastY=this.averageY();g.origins.set(event.pointerId,{x:event.clientX,y:event.clientY});
      if(this.pointers.size>2)g.moved=true;
    }
  }
  averageY(){return [...this.pointers.values()].reduce((sum,e)=>sum+e.clientY,0)/this.pointers.size}
  endHold(gesture){
    if(!gesture?.holding)return;
    gesture.holding=false;
    this.emit({type:'button',button:0,down:false});this.showHold(false);
  }
  move(event){
    if(!this.pointers.has(event.pointerId)||!this.gesture)return;
    this.pointers.set(event.pointerId,event);
    const g=this.gesture,origin=g.origins.get(event.pointerId);
    if(!g.moved&&origin&&Math.hypot(event.clientX-origin.x,event.clientY-origin.y)>(g.multi?5:8)){
      g.moved=true;
      // A finger usually reports a synthetic pressure of 0.5. A pen with
      // actual pressure can start the drag before the finger hold threshold.
      const firmPen=event.pointerType==='pen'&&event.pressure>=.7;
      if(!g.multi&&!this.dragging&&(this.clock()-g.started>=210||firmPen)){
        g.holding=true;
        this.emit({type:'button',button:0,down:true});this.showHold(true);this.haptic();
      }
    }
    if(g.multi){
      if(this.pointers.size===2){
        const y=this.averageY(),delta=Math.round((y-g.lastY)*3);
        if(g.moved&&delta){this.emit({type:'wheel',delta});g.lastY+=delta/3;}
        else if(!g.moved)g.lastY=y;
      }
    }
    else if(g.moved){
      const speed=this.speed();
      const dx=(event.clientX-g.lastX)*(speed.x??speed),dy=(event.clientY-g.lastY)*(speed.y??speed);
      if(dx||dy)this.emit({type:'relative',dx,dy});
      g.lastX=event.clientX;g.lastY=event.clientY;
    }
  }
  click(button=0){this.emit({type:'button',button,down:true});this.emit({type:'button',button,down:false});this.haptic()}
  up(event){
    if(!this.pointers.has(event.pointerId))return;
    const g=this.gesture;
    if(g&&(g.moved||g.multi||this.clock()-g.started<210))this.move(event);
    this.pointers.delete(event.pointerId);
    if(!this.pointers.size){
      this.endHold(g);
      if(g&&!g.moved&&!this.dragging&&this.clock()-g.started<(g.multi?400:210))this.click(g.multi?2:0);
      this.gesture=null;
    }
  }
  toggleDrag(){this.endHold(this.gesture);this.dragging=!this.dragging;this.emit({type:'button',button:0,down:this.dragging});this.haptic();return this.dragging}
  cancel(){
    this.endHold(this.gesture);
    if(this.dragging)this.emit({type:'button',button:0,down:false});
    this.dragging=false;this.pointers.clear();this.gesture=null;
  }
}
