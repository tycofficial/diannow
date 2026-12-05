window.DiannowPadGestures=class TrackpadGestures {
  constructor({emit,haptic=()=>{},speed=()=>1.5,clock=()=>performance.now()}){this.emit=emit;this.haptic=haptic;this.speed=speed;this.clock=clock;this.pointers=new Map();this.gesture=null;this.dragging=false}
  down(event){
    if(this.pointers.has(event.pointerId))return;
    this.pointers.set(event.pointerId,event);
    if(this.pointers.size===1)this.gesture={started:this.clock(),moved:false,multi:false,lastX:event.clientX,lastY:event.clientY,origins:new Map([[event.pointerId,{x:event.clientX,y:event.clientY}]])};
    else if(this.gesture){const g=this.gesture;g.multi=true;g.lastY=this.averageY();g.origins.set(event.pointerId,{x:event.clientX,y:event.clientY});if(this.pointers.size>2)g.moved=true}
  }
  averageY(){return [...this.pointers.values()].reduce((sum,e)=>sum+e.clientY,0)/this.pointers.size}
  move(event){
    if(!this.pointers.has(event.pointerId)||!this.gesture)return;this.pointers.set(event.pointerId,event);const g=this.gesture,origin=g.origins.get(event.pointerId);
    if(origin&&Math.hypot(event.clientX-origin.x,event.clientY-origin.y)>(g.multi?5:8))g.moved=true;
    if(g.multi){if(this.pointers.size===2){const y=this.averageY(),delta=(y-g.lastY)*3;if(g.moved&&delta)this.emit({type:'wheel',delta:Math.round(delta)});g.lastY=y}}
    else if(g.moved){const dx=(event.clientX-g.lastX)*this.speed(),dy=(event.clientY-g.lastY)*this.speed();if(dx||dy)this.emit({type:'relative',dx,dy});g.lastX=event.clientX;g.lastY=event.clientY}
  }
  click(button=0){this.emit({type:'button',button,down:true});this.emit({type:'button',button,down:false});this.haptic()}
  up(event){if(!this.pointers.has(event.pointerId))return;this.move(event);this.pointers.delete(event.pointerId);if(!this.pointers.size){const g=this.gesture;if(g&&!g.moved&&!this.dragging&&this.clock()-g.started<400)this.click(g.multi?2:0);this.gesture=null}}
  toggleDrag(){this.dragging=!this.dragging;this.emit({type:'button',button:0,down:this.dragging});this.haptic();return this.dragging}
  cancel(){if(this.dragging)this.emit({type:'button',button:0,down:false});this.dragging=false;this.pointers.clear();this.gesture=null}
}
