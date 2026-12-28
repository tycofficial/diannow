// Offline DOM and signal doubles only. No real host, credentials or Windows calls.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {webcrypto,randomBytes} from 'node:crypto';
import {Script,createContext} from 'node:vm';

const code=new Script(readFileSync(new URL('../wifi/quiet-power.js',import.meta.url),'utf8'));
const tick=()=>new Promise(resolve=>setImmediate(resolve));
async function page(mode,options={}){
  let focus,now=1000,idx=0;
  const timers=new Map(),elements=[],storage=new Map(),calls=[];
  if(options.stale){
    storage.set('diannow.quiet.standby','1');
    storage.set('diannow.quiet.resuming',String(now+30000));
  }
  const token=randomBytes(24).toString('base64url');
  const state={mode,emergencyShutdown:options.authorized!==false,nightEnabled:true,nightWeekly:true,nightSchedule:'测试周计划',nightHistory:options.history};
  if(options.noSleep)Object.assign(state,{sleepDisabled:true,nightEnabled:false,nightWeekly:false});
  class Element{
    constructor(){this.dataset={};this.children=[];this.style={setProperty(k,v){this[k]=v;},removeProperty(k){delete this[k];}};this.events={};elements.push(this);}
    append(...items){this.children.push(...items);for(const e of items)if(typeof e==='object')e.parent=this;}
    get isConnected(){return !!this.parent;}
    remove(){if(this.parent)this.parent.children=this.parent.children.filter(e=>e!==this);this.parent=null;}
    prepend(...items){this.children.unshift(...items);}
    get lastElementChild(){return this.children.at(-1);}
    replaceWith(){} before(){}
    after(...items){
      if(!this.parent)return;
      const siblings=this.parent.children;
      siblings.splice(siblings.indexOf(this)+1,0,...items);
      for(const e of items)if(typeof e==='object')e.parent=this.parent;
    }
    setAttribute(k,v){this[k]=v;}
    addEventListener(name,fn){(this.events[name]??=[]).push(fn);}
    emit(name,e={}){for(const fn of this.events[name]||[])fn(e);}
    click(){if(!this.disabled&&!this.hidden)this.emit('click',{target:this,stopPropagation(){}});}
    showModal(){this.open=true;}
    close(){this.open=false;this.emit('close');}
    focus(){focus=this;}
  }
  const doc=new Element(),body=new Element(),anchor=new Element(),settings=new Element();
  body.append(settings);settings.append(anchor);
  Object.assign(doc,{body,hidden:false,readyState:'complete',createElement:()=>new Element(),
    createElementNS:()=>new Element(),getElementById:()=>anchor,querySelector:()=>anchor});
  const env=new Element();
  Object.assign(env,{window:env,document:doc,crypto:webcrypto,Date:{now:()=>now},Event,
    setTimeout(fn,ms){timers.set(++idx,{fn,at:now+ms});return idx;},
    clearTimeout(id){timers.delete(id);},
    sessionStorage:{getItem:k=>storage.get(k),setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)},
    dispatchEvent(){},location:{reload(){throw Error('unexpected navigation');}},
    diannowMode:{isPad:!!options.pad},
    diannowWifi:{async quietPower(action,pageId,confirmation){
      assert.equal(pageId,env.diannowQuiet.pageId);
      calls.push(action);
      if(action==='shutdown_confirm'){
        assert(confirmation===token);
        if(options.fail)throw Error('simulated connection loss');
        if(options.refused)return {ok:false,supported:true,state:{...state},error:'模拟拒绝'};
      }else assert(confirmation===undefined);
      const reply={ok:true,supported:true,state:{...state}};
      if(action==='shutdown_prepare'){
        if(options.delay)await options.delay;
        Object.assign(reply,{confirmation:options.invalid?'invalid':token,expiresIn:60});
      }
      return reply;
    }}});
  code.runInContext(createContext(env));
  const el=name=>elements.find(e=>e.className===name||e.id===name||e.dataset.mode===name);
  if(options.stale){
    assert.equal(storage.size,0);
    assert.equal(env.diannowQuiet.standby(),false);
    assert.equal(el('quietSleepNow').isConnected,false);
  }
  const advance=ms=>{now+=ms;for(const [id,t] of timers)if(t.at<=now){timers.delete(id);t.fn();}};
  function privateOnly(){
    assert(!JSON.stringify(Array.from(storage)).includes(token));
    for(const e of elements)for(const v of Object.values(e))if(typeof v==='string')assert(!v.includes(token));
  }
  assert(el('qp-emergency').hidden);
  if(mode==='light_sleep')env.diannowQuiet.receive({mode});else el('quietPower').click();
  await tick();
  assert.deepEqual(calls,['status']);
  assert.equal(el('qp-emergency').hidden,options.authorized===false);
  return {el,advance,privateOnly,doc,env,calls,focused:()=>focus};
}
{
  for(const pad of [false,true]){
    const {env,el,calls}=await page('fake_off',{noSleep:true,stale:true,pad});
    assert.equal(el('quietSleepNow').isConnected,false);
    assert.equal(el('light_sleep').hidden,true);
    assert.equal(el('light_sleep').style.display,'none');
    assert.equal(el('normal').disabled,false);
    assert.match(el('qp-message').textContent,/已停用/);
    el('light_sleep').emit('click');
    assert.equal(env.diannowQuiet.receive({mode:'light_sleep'}),false);
    assert.equal(env.diannowQuiet.standby(),false);
    env.diannowQuiet.receive({mode:'normal',supported:true});
    assert.equal(el('quietSleepNow').isConnected,false);
    assert.deepEqual(calls,['status']);
  }
  const legacy=await page('normal');
  assert.equal(legacy.el('quietSleepNow').isConnected,true);
  assert.equal(legacy.el('quietSleepNow').parent,legacy.el('quietPower').parent);
  assert.equal(legacy.el('light_sleep').hidden,false);
}
{
  const history={slept:'2026-01-02 23:00:00',planned:'2026-01-03 08:00:00',resumed:'2026-01-03 08:42:19'};
  const {el,env}=await page('fake_off',{history});
  assert.match(el('qp-history').textContent,/计划唤醒.*08:00:00\n实际恢复.*08:42:19/);
  env.diannowQuiet.receive({mode:'fake_off',supported:true});
  assert.match(el('qp-history').textContent,/唤醒方式未确认/);
  el('qp-emergency').click();await tick();assert(el('qp-history').hidden);
  const partial=await page('fake_off',{history:{...history,planned:null}});
  assert.match(partial.el('qp-history').textContent,/无匹配记录/);
  const empty=await page('fake_off');assert(empty.el('qp-history').hidden);
}
for(const mode of ['normal','fake_off','light_sleep']){
  const {el,advance,privateOnly,calls,focused}=await page(mode,{pad:mode==='light_sleep'});
  el('qp-emergency').click();el('qp-emergency').click();await tick();
  assert.deepEqual(calls,['status','shutdown_prepare']);
  assert.equal(focused(),el('qp-abort'));
  assert.match(el('qp-warning').textContent,/保存.*定时唤醒.*手动开机/);
  assert(el('qp-confirm').disabled);
  el('qp-confirm').click();
  advance(700);
  let prevented=false;
  el('quietPowerPanel').emit('keydown',{key:'Enter',target:el('qp-confirm'),stopPropagation(){},preventDefault(){prevented=true;}});
  assert(prevented);privateOnly();
  el('qp-confirm').click();el('qp-confirm').click();await tick();
  assert.deepEqual(calls,['status','shutdown_prepare','shutdown_confirm']);
  assert.equal(el('qp-message').textContent,'已提交关机请求。');privateOnly();
}
for(const action of ['cancel','hide','pagehide','close','expire','escape','revoke']){
  const {el,advance,privateOnly,doc,env,calls}=await page('fake_off');
  el('qp-emergency').click();await tick();
  if(action==='cancel')el('qp-abort').click();
  if(action==='hide'){doc.hidden=true;doc.emit('visibilitychange');}
  if(action==='pagehide')env.emit('pagehide');
  if(action==='close')el('quietPowerPanel').close();
  if(action==='expire')advance(60000);
  if(action==='escape')el('quietPowerPanel').emit('cancel',{preventDefault(){}});
  if(action==='revoke')env.diannowQuiet.receive({mode:'fake_off',emergencyShutdown:false});
  advance(800);el('qp-confirm').emit('click');await tick();
  assert(!calls.includes('shutdown_confirm'));privateOnly();
}
for(const options of [{authorized:false},{invalid:true},{fail:true},{refused:true}]){
  const {el,advance,calls}=await page('normal',options);
  el('qp-emergency').click();await tick();advance(800);el('qp-confirm').click();await tick();
  if(options.fail)assert.match(el('qp-message').textContent,/结果未知.*不会自动重发/);
  if(options.refused)assert.match(el('qp-message').textContent,/电脑未接受关机请求/);
  assert.equal(calls.filter(c=>c==='shutdown_confirm').length,options.fail||options.refused?1:0);
}
{
  let unlock;
  const delay=new Promise(resolve=>{unlock=resolve;});
  const {el,advance,calls}=await page('fake_off',{delay});
  el('qp-emergency').click();el('qp-abort').click();unlock();await tick();advance(700);
  el('qp-confirm').click();await tick();
  assert(!calls.includes('shutdown_confirm'));
}
console.log('PASS offline emergency panel: capability, modes, cancellation, expiration, token privacy, no replay, unknown outcome');
