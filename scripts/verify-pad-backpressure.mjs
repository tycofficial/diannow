import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

async function exercise(version) {
  const ns={},packets=[],listeners={},pages={},el=id=>pages[id]??={value:'1',addEventListener:(name,fn)=>listeners[name]=fn,setAttribute(){}};
  Object.assign(el('surface'),{onpointerrawupdate:null,setPointerCapture(){}});
  let now=0,channel;
  class Peer {
    iceGatheringState='complete';
    addEventListener(){}
    getStats(){return Promise.resolve(new Map());}
    createDataChannel(){return channel={readyState:'open',bufferedAmount:0,send:p=>packets.push(new DataView(p))};}
    async createOffer(){return {sdp:'a=candidate:1 1 udp 1 127.0.0.1 1 typ host',type:'offer'};}
    async setLocalDescription(d){this.localDescription=d;}
    async setRemoteDescription(){}
  }
  Object.assign(ns,{addEventListener(){},diannowMode:{isPad:true},diannowRoute:{stun:[],directOnly:true},
    diannowAccess:{get:async()=>({})},diannowWifi:{padVersion:()=>version,padServers:async()=>[],padAnswer:async()=>({padProtocol:version})}});
  const env={window:ns,document:{getElementById:el,addEventListener(){}},localStorage:{getItem(){}},navigator:{onLine:true},
    performance:{now:()=>now},RTCPeerConnection:Peer,setTimeout:()=>1,setInterval:()=>1,clearTimeout(){},clearInterval(){},ArrayBuffer,DataView,console};
  vm.createContext(env);
  for(const name of ['pad-gestures','recovery','pad'])vm.runInContext(readFileSync('wifi/'+name+'.js','utf8'),env);
  for(let i=0;i<30;i++)await Promise.resolve();
  assert(channel?.onmessage,'Normal entry opened its input channel');
  const surf=el('surface'),point=(x,id=1)=>({pointerId:id,clientX:x,clientY:10,timeStamp:now,preventDefault(){}}),ack=(id,kind=32)=>{
    const v=new DataView(new ArrayBuffer(8));v.setUint8(0,kind);v.setUint32(4,id);channel.onmessage({data:v.buffer});};
  const isMove=p=>p.getUint8(0)===(version===2?17:1),isButton=p=>p.getUint8(0)===(version===2?18:4);
  surf.onpointerdown(point(0));now+=5;listeners.pointermove(point(3));now+=3;surf.onpointerup(point(2));
  assert.equal(packets.filter(isMove).length,0,'No remote motion for fingertip jitter');
  assert.equal(packets.filter(isButton).length,2);
  packets.length=0;
  surf.onpointerdown(point(0));
  for(let i=1;i<=400;i++){now+=8;const e=point(i);listeners.pointerrawupdate(e);listeners.pointermove(e);}
  let movement=packets.filter(isMove);
  assert.equal(movement.length,4,'Full Windows receipt window bounds both pointer event sources');
  assert(movement.every(p=>(p.getUint32(4)&31)===1));
  now+=40;ack(movement.at(-1).getUint32(4));movement=packets.filter(isMove);
  assert.equal(movement.at(-1).getInt32(version===2?12:8),400,'Latest cumulative coordinate flushes when Windows grants credit');
  now+=25;surf.onpointerup(point(406));assert.equal(packets.filter(isMove).at(-1).getInt32(version===2?12:8),406);
  channel.bufferedAmount=4096;el('drag').onclick();el('drag').onclick();
  assert.deepEqual(packets.filter(isButton).map(p=>p.getUint8(p.byteLength-1)),[1,0],'Blocked motion cannot delay mouse-up');
}
await exercise(1);await exercise(2);
console.log('Standalone phone entry: duplicate raw/move samples, jitter tap, four sampled snapshots, final cursor position and congested drag release passed in both protocols.');
