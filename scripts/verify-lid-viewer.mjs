// Offline checks of the paired viewer source, without building a page or starting a host.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

const read=file=>readFileSync(new URL('../'+file,import.meta.url),'utf8').replaceAll('\r','');
const builder=read('scripts/paired-wifi/build.py'),glass=read('wifi/glass.js'),pad=read('wifi/pad.js');
function between(source,from,to){
  const a=source.indexOf(from),b=source.indexOf(to,a+from.length);
  assert(a>=0&&b>a,from);
  return source.slice(a,b);
}
const control={},stateChannel={},window=new EventTarget(),status={before(node){this.line=node;}};
let now=0,quality=0,release=0,cleanups=0;
const timers=new Map();
const env=vm.createContext({
  window,Event,TextEncoder,TextDecoder,performance:{now:()=>now},control,stateChannel,
  document:{readyState:'complete'},$:id=>{assert.equal(id,'status');return status;},
  make:(tag,cls,text)=>({tag,cls,textContent:text,setAttribute(){},append(node){this.child=node;}}),
  quietQuality:{observe(){quality++;}},quietHadDesktop:false,peer:{},
  statusEl:{},overlay:{},autoRetry:null,retry:null,connecting:true,connectionGeneration:1,generation:1,
  connect(){},start(){},render(){},cleanup(){cleanups++;},async closeConnection(){cleanups++;},
  setTimeout(fn,ms){timers.set(fn,now+ms);return fn;},clearTimeout(fn){timers.delete(fn);}
});
window.diannowMode={isPad:false};
window.diannowRoute={stun:[]};
window.diannowQuiet={receive:()=>true};
window.diannowReleaseInput=()=>release++;
vm.runInContext(read('wifi/signal.js'),env);
vm.runInContext(between(glass,'function mountLidStatus()', 'const dialog=modal('),env);
vm.runInContext(between(builder,"window.addEventListener('diannow-lid-change'", "window.addEventListener('diannow-quiet-sleep'"),env);
const invoke=(args,body)=>vm.runInContext('('+args+'=>{'+body+'})',env);
const receive=invoke('(value,channel)',between(builder,"if(value.type==='quietQualityAck')","if(value.type==='displayAck')"));
const send=invoke('event',between(builder,'if(window.diannowLid?.restricted?.()&&[','if(window.diannowExtendedBusy?.()')+'return true;');
const lid=window.diannowLid,notice=status.line;
const pong={type:'pong',power:{mode:'fake_off',quietQuality:true}};
receive(pong,control);
assert.equal(notice.textContent,'');
assert.equal(send({type:'move'}),true);
receive({...pong,lidViewOnly:true},control);
assert.equal(notice.textContent,'开盖只读 · 独立虚拟屏');
assert.equal(notice.child.textContent,'合盖并解锁后恢复控制');
assert.equal(quality,2);
assert.equal(release,1);
for(const type of ['relative','move','wheel','button','touch','key','keyState','text'])assert.equal(send({type}),false);
for(const type of ['ping','videoState','quietQuality','release','disconnect'])assert.equal(send({type}),true);
receive({...pong,lidViewOnly:'false'},control);
receive({...pong,lidViewOnly:false},{});
receive({...pong,lidViewOnly:true},control);
lid.observe('control',1);
assert(lid.readonly());
assert.equal(release,1);
receive({...pong,lidViewOnly:false},stateChannel);
assert.equal(notice.textContent,'');
assert.equal(send({type:'key'}),true);
receive({type:'powerState',state:{lidAccess:'locked'}},control);
assert.match(notice.textContent,/本机解锁/);
receive({...pong,lidViewOnly:false},control);
assert.equal(lid.restricted(),false);

const denied=invoke('error',between(builder,'const delay=window.diannowLid?.defer?.(error);','if(routeSelected)advanceConnectionRoute()'));
const retryDesktop=invoke('()',between(builder,'const lidDelay=window.diannowLid?.retryIn?.();','"""'));
denied(new Error('network'));
assert.equal(timers.size,0);
denied(lid.rejection('host-view-unavailable'));
assert.equal(cleanups,1);
assert.equal(env.connecting,false);
assert.equal(timers.get(env.connect),15000);
now=7000;retryDesktop();
assert.equal(timers.size,1);
assert.equal(timers.get(env.connect),15000);
now=15000;assert.equal(lid.retryIn(),0);
timers.clear();
window.diannowMode.isPad=true;
const padDenied=invoke('error',between(pad,'const delay=window.diannowLid?.defer?.(error);','clearTimeout(attemptTimer)'));
padDenied(lid.rejection('host-pad-readonly'));
assert.match(notice.textContent,/暂不支持触控板/);
assert.equal(cleanups,2);
assert.equal(timers.get(env.start),30000);
lid.observe('control');
assert.equal(lid.retryIn(),0);
assert.equal(notice.textContent,'');
console.log('PASS v99 lid status, v96 compatibility, input suppression, quality, recovery and bounded retries');
