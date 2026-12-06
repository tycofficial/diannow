import assert from 'node:assert/strict';
import {MotionQueue,TouchGestures,TrackpadGestures} from '../web/gestures.mjs';

const event=(x,y,id=1)=>({pointerId:id,pointerType:'touch',clientX:x,clientY:y});
const point=e=>({x:e.clientX/15000,y:e.clientY/15000});

{
 const wire=[],queue=new MotionQueue((packet,fast)=>{if(!fast)wire.push(packet);return !fast;});
 const touch=new TouchGestures({emit:e=>queue.emit(e),point});
 touch.down(event(10,10));
 for(let i=20;i<12000;i++){touch.move(event(i,i));queue.flush();}
 assert.equal(wire.length,1,'Congestion must not accumulate replacement motion');
 assert.equal(queue.pendingTouch.x,11999/15000);
 touch.up(event(12000,12000));queue.flush();
 assert.deepEqual(wire.map(e=>e.phase),['down','up']);
 assert.equal(wire[1].x,12000/15000);
 assert.equal(queue.pendingTouch,null);
}

{
 const sent=[],queue=new MotionQueue((packet,fast)=>{if(!fast)sent.push(packet);return !fast;});
 let now=0;
 const pad=new TrackpadGestures({emit:e=>queue.emit(e),speed:()=>1,clock:()=>now});
 pad.down(event(0,0));now=240;
 for(let i=9;i<10000;i++)pad.move(event(i,i/2));
 assert.equal(sent.length,1);
 assert.equal(sent[0].down,true);
 pad.up(event(10000,5000));
 assert.deepEqual(sent.map(e=>e.down),[true,false]);
 assert.deepEqual(sent[1].relativeSnapshot,{totalX:10000,totalY:5000,seq:9992});
 assert.equal(queue.pendingRelative,null,'Release owns the final pointer even if every fast sample was lost');
}

{
 const scroll=[];
 const pad=new TrackpadGestures({emit:e=>scroll.push(e)});
 pad.down(event(0,0));pad.down(event(0,0,2));
 pad.move(event(0,6));
 scroll.length=0;
 for(let i=1;i<=1000;i++)pad.move(event(0,6+i/10));
 assert.equal(scroll.reduce((sum,e)=>sum+e.delta,0),150,'Fractional wheel movement must add up across fine samples');
}

console.log('Long contact replacements, final release coordinates, trackpad anchor and fractional wheel verified.');
