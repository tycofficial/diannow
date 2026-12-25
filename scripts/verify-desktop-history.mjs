import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const html=fs.readFileSync(process.argv[2]||new URL('../wifi/index.html',import.meta.url),'utf8');
const section=(from,to)=>html.slice(html.indexOf(from),html.indexOf(to,html.indexOf(from)));
const early=section('function checkNetwork(changed){',"setInterval(()=>{if(connected)primeRecovery();}");
const boot=html.split('\n').find(s=>s.startsWith("window.desktopBoot.stage('ready');"));
const late=html.slice(html.indexOf(boot))
  .split('\n').filter(s=>s.startsWith("window.addEventListener('pagehide'")||s.startsWith("window.addEventListener('pageshow'")).join('\n');
function fixture(historyState=null,navType='navigate'){
 let registrations=0,disconnects=0,reloads=0,updateReads=0,releaseReply;
 const doc=new EventTarget(),win=new EventTarget(),timers=new Map(),button={};
 let seq=0;
 const c={readyState:'open',send:s=>{if(JSON.parse(s).type==='disconnect')disconnects++;}};
 const peer={connectionState:'connected'},noop=()=>{};
 const history={state:historyState,replaceState(state){this.state=state;}};
 const env={document:doc,window:win,navigator:{onLine:true},Date,history,performance:{getEntriesByType:()=>[{type:navType}]},
   setInterval:()=>0,
   setTimeout:fn=>{timers.set(++seq,fn);return seq;},clearTimeout:id=>timers.delete(id),
   connected:true,connecting:false,intentional:false,quietPaused:()=>false,pairingKey:{},pc:peer,control:c,connectionGeneration:0,recoveryTimer:0,
   autoRetry:0,resumeProbe:0,outageAt:0,release:noop,resetRecoveryInterval:noop,discardPreviousInput:noop,
   writeInput:(ch,e)=>ch?.send(JSON.stringify(e)),send:e=>c.send(JSON.stringify(e)),
   origin:'',overlay:{},statusEl:{},waitForLink:noop,checkInput:noop,restartPending:noop,backendFeatures:[],lastPresentedFrame:0,
   inputHealth:{confirm:async()=>true},location:{hostname:'localhost',href:'http://localhost/',reload:()=>reloads++,replace:()=>reloads++},URL,
   typing:{value:''},oskHeld:new Set(),touchGestures:null,padGestures:null,VIEWER_BUILD:46,
   api:async()=>{updateReads++;return new Promise(resolve=>{releaseReply=()=>resolve({ok:true,json:async()=>({build:47})});});},
   async closeConnection(){if(env.pc)c.send('{"type":"disconnect"}');env.pc=null;env.control=null;env.connected=false;},
   connect(){if(doc.hidden||env.navigator.onLine===false||env.connecting)return;registrations++;env.connected=true;env.intentional=false;env.pc=peer;env.control=c;}
 };
 doc.hidden=false;doc.getElementById=()=>button;win.diannowRecovery={discard:noop};win.diannowRoute={mobileLink:()=>true};win.diannowWifi={warmForReconnect:noop};win.desktopBoot={stage:noop};
 vm.createContext(env);
 vm.runInContext(section('function queueReconnect(stillNeeded){','let attemptUntil=')+early+late+
    section('let updateRequested=false;',"window.desktopBoot.stage('ready');"),env);
 const stop=html.match(/document\.getElementById\('stop'\)\.onclick=async\(\)=>\{[^\n]+?\};/)[0];
 vm.runInContext(stop,env);
 const nav=(type,persisted=true)=>win.dispatchEvent(Object.assign(new Event(type),{persisted}));
 const visible=value=>{doc.hidden=!value;doc.dispatchEvent(new Event('visibilitychange'));};
 const online=value=>{env.navigator.onLine=value;if(value)env.checkNetwork(true);};
 const tick=()=>{const due=[...timers.values()];timers.clear();for(const cb of due)cb();};
 return {env,nav,visible,online,tick,boot:()=>vm.runInContext(boot,env),stop:()=>button.onclick(),counts:()=>[registrations,disconnects,reloads,updateReads],deliver:()=>releaseReply?.()};
}
for(const order of ['shown first','network first','visibility first']){
 const f=fixture();f.nav('pagehide');f.visible(false);f.online(false);
 if(order==='shown first'){f.nav('pageshow');f.visible(true);f.online(true);}
 if(order==='network first'){f.online(true);f.nav('pageshow');f.visible(true);}
 if(order==='visibility first'){f.visible(true);f.online(true);f.nav('pageshow');}
 f.nav('pageshow');f.tick();
 assert.deepEqual(f.counts(),[1,1,0,0],order);
}
{
 const f=fixture();await f.stop();const before=f.counts();f.nav('pagehide');f.nav('pageshow');f.visible(false);f.visible(true);f.online(false);f.online(true);f.tick();
 assert.equal(before[1],1,'Stop sends one host disconnect');
 assert.deepEqual(f.counts(),before,'stopped page must stay stopped on return');
 await f.env.checkForUpdate();assert.equal(f.counts()[3],0,'stopped page must not start an update');
}
{
 const f=fixture({unrelated:'kept'});await f.stop();
 const restored=fixture(f.env.history.state,'back_forward');restored.env.connected=false;restored.boot();
 assert.deepEqual(restored.counts(),[0,0,0,0]);assert.equal(restored.env.intentional,true);
 assert.match(restored.env.statusEl.textContent,/已断开/);
 const fresh=fixture(f.env.history.state,'reload');fresh.env.connected=false;fresh.boot();
 assert.equal(fresh.counts()[0],1,'an explicit reload connects');
 assert.deepEqual(Object.keys(fresh.env.history.state),['unrelated']);
}
{
 const f=fixture();f.env.connected=false;
 const pending=f.env.checkForUpdate();await f.stop();f.deliver();await pending;
 assert.equal(f.counts()[2],0,'an update already in flight must not navigate after Stop');
}
{
 const f=fixture();f.visible(false);f.visible(true);f.tick();
 assert.deepEqual(f.counts(),[0,0,0,0],'healthy foreground return retains its PC');
 f.nav('pagehide',false);f.nav('pageshow',false);f.tick();assert.deepEqual(f.counts(),[0,1,0,0]);
}
{
 const seen=[],win=new EventTarget();
 win.diannowRecovery={discard(){seen.push('discard');}};
 const ctx=vm.createContext({window:win,fullGatherNext:true,relayNext:true,observedRoute:false,routeDescription:'direct',
   checkNetwork(changed){seen.push(changed);}});
 vm.runInContext(section("window.addEventListener('diannow-network-change'","function usedRelayRecently()"),ctx);
 win.dispatchEvent(Object.assign(new Event('diannow-network-change'),{detail:{authenticatedAfterOffline:true}}));
 assert.deepEqual(seen,[false]);assert.equal(ctx.observedRoute,false);
 win.dispatchEvent(new Event('diannow-network-change'));
 assert.deepEqual(seen,[false,'discard',true]);assert.equal(ctx.observedRoute,null);
}
console.log('Cached desktop resumes once, a late online notification preserves a proven new connection, and Stop survives Back.');

{
 // Reproduce a cached root and a fresh release manifest on GitHub Pages.
 const mode=fs.readFileSync(new URL('../wifi/mode.js',import.meta.url),'utf8');
 async function load({build=103,latest=104,actual=104,block=false,connected=false,storage=new Map(),suffix=''}={}){
  const base='https://test.github.io/diannow/',location=new URL(base+suffix);
  const doc=Object.assign(new EventTarget(),{currentScript:{src:base+'wifi/mode.js?v='+build},hidden:false});
  const win=new EventTarget(),events=[],requests=[];
  let expire,resolve;
  const history={state:{untouched:1},replaceState(state,_,next){this.state=state;if(next)location.href=next;}};
  location.reload=()=>events.push('reload '+location.href);
  const fetch=async(url,opts)=>{
   url=new URL(url);requests.push([url.pathname,opts.cache]);
   if(url.pathname.endsWith('host-directory.json'))return null;
   if(url.pathname.endsWith('version.json')){
    if(block)await new Promise(r=>resolve=r);
    return {ok:true,json:async()=>({build:latest})};
   }
   assert.equal(url.href,base);
   return {ok:true,text:async()=>'const VIEWER_BUILD='+actual+'; window-scene.js?v='+actual+' glass.js?v='+actual};
  };
  vm.runInNewContext(mode,{window:win,document:doc,URL,navigator:{},location,history,performance,fetch,
    clearTimeout(){},setTimeout(fn){expire=fn;return 1;},localStorage:{getItem(){}},
    sessionStorage:{getItem:k=>storage.get(k),setItem:(k,v)=>storage.set(k,v)}});
  const r=win.diannowRelease;
  assert(r);
  if(connected)await r.check(()=>false,version=>events.push('ready '+version));
  else r.beforeConnect(()=>events.push('connect'),()=>true);
  if(block){expire();resolve();}
  await new Promise(done=>setImmediate(done));
  assert.equal(location.href,base);
  assert.equal(history.state.untouched,1);
  return {events,requests};
 }
 const storage=new Map();
 const updated=await load({storage,suffix:'?_release=102'});
 assert.deepEqual(updated.events,['reload https://test.github.io/diannow/']);
 assert.deepEqual(updated.requests.at(-1),['/diannow/','reload']);
 assert.deepEqual((await load({storage})).events,['connect'],'a stale edge cannot create a reload loop');
 assert.deepEqual((await load({actual:103})).events,['connect'],'a partial publish must not be installed');
 assert.deepEqual((await load({build:104})).events,['connect'],'current version starts once');
 assert.deepEqual((await load({block:true})).events,['connect'],'a delayed check must not reload a started viewer');
 assert.deepEqual((await load({connected:true})).events,['ready 104'],'active sessions must not be replaced');
 console.log('Cached desktop reloads on the same root before connecting, with slow-network, active-session and stale-edge guards.');
}
