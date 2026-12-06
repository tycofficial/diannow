import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source=fs.readFileSync(new URL('../wifi/window-scene.js',import.meta.url),'utf8');
const styles=fs.readFileSync(new URL('../wifi/glass.css',import.meta.url),'utf8');
const section=(start,end)=>source.slice(source.indexOf(start),source.indexOf(end,source.indexOf(start)));
const code=section('function fit(', '  new ResizeObserver(')+section('function point(', 'function paintCursor(')+
  section('function setNativeSize(', 'function showNative(');
const near=(actual,expected)=>assert.ok(Math.abs(actual-expected)<1e-8,actual+' ≠ '+expected);
const bounds={x:83,y:167,width:795,height:1090};
const timers=new Map(),sent=[],labels=[];
let panel=false,sequence=0;
const paper={style:{},getBoundingClientRect(){
  const scale=Number(this.style.transform.match(/^scale\(([^,()]+)\)$/)?.[1]);
  return {x:bounds.x+parseFloat(this.style.left),y:bounds.y+parseFloat(this.style.top),
    width:parseFloat(this.style.width)*scale,height:parseFloat(this.style.height)*scale};
}};
const env={paper,size:[1508,1080],native:true,fill:false,viewport:{getBoundingClientRect:()=>bounds},
  main:{getBoundingClientRect:()=>bounds,closest:selector=>selector==='.with-panel'&&panel},
  window:{devicePixelRatio:2},paintCursor(){},selecting:false,token:'window-a',layoutSignature:'',resizeTimer:0,
  ui:{request:async(type,event)=>{sent.push({type,event});}},selected:{name:'Codex'},status:message=>labels.push(message),
  setTimeout:callback=>{const id=++sequence;timers.set(id,callback);return id;},clearTimeout:id=>timers.delete(id)};
vm.createContext(env);vm.runInContext(code,env);
assert.match(styles,/#glassScreen #screen\{[^}]*object-fit:contain/);
assert.doesNotMatch(styles,/\.window-view\.window-video #glassScreen>#screen\{[^}]*object-fit:fill/);

env.fit();
let painted=paper.getBoundingClientRect();
near(painted.x,83);near(painted.y,167+(bounds.height-painted.height)/2);
near(painted.width,bounds.width);near(painted.width/painted.height,1508/1080);
const center=env.point({clientX:painted.x+painted.width/2,clientY:painted.y+painted.height/2});
near(center.x,.5);near(center.y,.5);
assert.equal(env.point({clientX:painted.x+20,clientY:painted.y-5}),null,'The upper gutter cannot click the Windows window');
const drag=env.point({clientX:painted.x+painted.width*1.1,clientY:painted.y-5},true);
near(drag.x,1);near(drag.y,0);

env.setNativeSize(786,1080);
painted=paper.getBoundingClientRect();
near(painted.width/painted.height,786/1080);
assert.ok(painted.height>bounds.height*.99,'The native portrait aspect fills the iPad area');
env.setNativeSize(786,1080);
assert.deepEqual(labels,['Codex · 786 × 1080']);

env.requestFit();
assert.equal(timers.size,1);
bounds.height=700;panel=true;env.fit();env.requestFit();
assert.equal(timers.size,0,'Opening a local panel cancels pending host resize');
near(paper.getBoundingClientRect().height,700);
panel=false;bounds.width=1024;bounds.height=475;env.fit();env.requestFit();
for(const [id,callback] of timers){timers.delete(id);callback();}
assert.equal(sent.length,1);
assert.equal(sent[0].type,'winFit');assert.equal(sent[0].event.window,'window-a');
assert.equal(sent[0].event.width,2048);assert.equal(sent[0].event.height,950);
env.requestFit();
for(const [id,callback] of timers){timers.delete(id);callback();}
assert.equal(sent.length,1,'An unchanged layout does not resize Windows again');

Object.assign(bounds,{width:3,height:11});
env.fit();painted=paper.getBoundingClientRect();
near(painted.width,3);near(painted.width/painted.height,786/1080);
env.native=false;env.size=[300,200];Object.assign(bounds,{width:800,height:800});
env.fit();near(paper.getBoundingClientRect().width,300);
env.fill=true;env.fit();near(paper.getBoundingClientRect().width,800);
console.log('Verified uniform native and tile geometry, aligned input, presented dimensions, and deferred host fitting while using local panels.');
