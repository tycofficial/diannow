import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import {fileURLToPath} from 'node:url';

const files=process.argv[2]||fileURLToPath(new URL('../wifi/',import.meta.url));
const html=fs.readFileSync(path.join(files,'index.html'),'utf8');
let now=50;
const win=new EventTarget(),doc=new EventTarget();
const env={window:win,document:doc,performance:{now:()=>now},Event,console};
vm.createContext(env);
vm.runInContext(fs.readFileSync(path.join(files,'input-health.js'),'utf8'),env);
const health=win.diannowInputHealth,stat=health.recovery;
const channel=()=>Object.assign(new EventTarget(),{readyState:'open'});
let id=0;
function send(ch,time){now=time;const n=++id;health.track(ch,n);return n;}
function reply(ch,n,time,type='inputAck',error){now=time;ch.dispatchEvent(Object.assign(new Event('message'),{data:JSON.stringify({type,id:n,error})}));}
const ack=(ch,sent,received)=>reply(ch,send(ch,sent),received);
const a=channel(),b=channel(),c=channel(),d=channel();

stat.begin(null,false);stat.bind(a);ack(a,55,60);stat.ready();stat.presented();assert.equal(stat.duration,null,'first connection');
ack(a,800,900);const pending=send(a,920);reply(a,send(a,950),1050,'appsReply');
a.readyState='closed';now=3000;stat.begin(a,true);stat.bind(b);
reply(a,pending,3100); // An ACK from a retired PC cannot move the saved origin.
ack(b,3150,3200);stat.ready();assert.equal(stat.duration,null,'still no new frame');
now=3400;stat.begin(b,true); // A failed retry must not count its ACK or replace the 900ms origin.
stat.bind(c);now=3900;stat.presented();
const n=send(c,3920);reply(c,n,3960,'inputSuperseded');
reply(c,send(c,3970),3990,'inputAck','denied');reply(c,123456,4010);
reply(c,send(c,4020),4030,'appsReply');stat.ready();assert.equal(stat.duration,null);
ack(c,4050,4100);assert.equal(stat.duration,3200,'late new Windows ACK completes the gap');
now=4500;stat.presented();stat.ready();assert.equal(stat.duration,3200);
ack(c,5010,5020);const warm=send(d,5100);now=5500;stat.begin(c,true);stat.bind(d);
reply(d,warm,5530);stat.ready();assert.equal(stat.duration,null,'old warm-channel probe');
ack(d,5550,5600);now=6000;stat.presented();assert.equal(stat.duration,980,'frame was last across the second outage');

const docNodes=new Map();
doc.getElementById=id=>docNodes.get(id);
doc.createElement=()=>({remove(){docNodes.delete(this.id);}});
const stats={append(el){assert(!docNodes.has(el.id));docNodes.set(el.id,el);}};
env.statsEl=stats;env.firstFrameMs=200;env.sessionConnectMs=350;env.inputHealth=health;doc.hidden=false;
const statsCode=html.slice(html.indexOf('if(!document.hidden&&Number.isFinite(firstFrameMs)&&Number.isFinite(sessionConnectMs))'),html.indexOf('}previousStats=inbound;'));
function redraw(){stats.textContent='统计';docNodes.clear();vm.runInContext(statsCode,env);}
redraw();redraw();assert.match(stats.textContent,/首帧 0.20 秒，操作就绪 0.35 秒/);
assert.equal(docNodes.get('lastRecoveryInterval').textContent,' · 上次操作回执至恢复 0.98 秒');
vm.runInContext(html.slice(html.indexOf('function resetRecoveryInterval()'),html.indexOf('function resetInputRepair()')),env);
const late=send(d,6100);now=6200;doc.hidden=true;doc.dispatchEvent(new Event('visibilitychange'));assert.equal(docNodes.size,0);assert.equal(stat.duration,null);
now=6700;doc.hidden=false;doc.dispatchEvent(new Event('visibilitychange'));reply(d,late,6750);now=6900;stat.begin(d,true);stat.bind(c);ack(c,6910,6920);stat.ready();stat.presented();
assert.equal(stat.duration,null,'an acknowledgement from the previous foreground period cannot start a gap');
now=7000;stat.begin(c,true);stat.bind(b);now=7100;win.dispatchEvent(new Event('pagehide'));ack(b,7200,7300);stat.ready();stat.presented();redraw();assert.equal(docNodes.size,0);
assert.match(html,/onclick=async\(\)=>\{intentional=true;resetRecoveryInterval\(\)/);
assert.match(html,/recovery\?\.begin\(control,!!pc&&primed&&!intentional\)/);
assert.match(html,/if\(channel===control\)\{\s*quietQuality\.reset\(\);inputHealth.recovery\?\.bind\(channel\)/);
assert.match(html,/recordFirstDesktopFrame[\s\S]*?window.diannowInputHealth\?\.recovery\?\.presented\(\)/);
assert.match(html,/outageAt=null;inputHealth.recovery\?\.ready\(\)/);
assert.match(html,/recoveryGapMs:document.hidden\?null:inputHealth.recovery.duration/);
console.log('Desktop visible reconnect gap verified across both milestone orders, retry generations, receipt types, first connection, visibility, stop and repeated rendering.');
