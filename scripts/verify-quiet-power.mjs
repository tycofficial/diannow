// Offline paired signaling test. No real socket, browser profile, machine state or audio device.
import assert from 'node:assert/strict';
import {webcrypto} from 'node:crypto';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

const script=readFileSync(new URL('../wifi/signal.js',import.meta.url),'utf8');
const utf8=new TextEncoder(),text=new TextDecoder();
const base64=bytes=>Buffer.from(bytes).toString('base64url');
const bytes=value=>Buffer.from(value,'base64url');
const aad=(direction,from,to,id)=>utf8.encode(['DIANNOW/1',direction,from,to,id].join('|'));
const host='synthetic-host',pageId='page_1234567890abcdef';
const confirmation=base64(webcrypto.getRandomValues(new Uint8Array(24)));
const prepare='shutdown_prepare',confirm='shutdown_confirm';

async function fixture(scenario='primary',lid={}){
  const key=await webcrypto.subtle.generateKey({name:'HMAC',hash:'SHA-256'},false,['sign']);
  const device={host,key,handle:'d-synthetic',authEpoch:'a'.repeat(32)};
  const derive=async(label,usage)=>webcrypto.subtle.importKey('raw',
    await webcrypto.subtle.sign('HMAC',key,utf8.encode('DIANNOW/1/'+label)),'AES-GCM',false,[usage]);
  const inbound=await derive('offer','decrypt'),outbound=await derive('answer','encrypt');
  const events=[],notices=[],sockets=[],timers=new Set();
  let mode='normal';
  class FakeSocket {
    static OPEN=1;
    constructor(url){
      this.id=new URL(url).searchParams.get('id');
      this.readyState=0;sockets.push(this);
      queueMicrotask(()=>{if(this.readyState===0){this.readyState=1;this.deliver({type:'OPEN'});}});
    }
    close(){this.readyState=3;this.onclose?.();}
    deliver(data){return this.onmessage({data:JSON.stringify(data)});}
    send(raw){
      const packet=JSON.parse(raw);
      if(packet.type==='OFFER')this.reply(packet,raw).catch(error=>{queueMicrotask(()=>{throw error;});});
    }
    async reply({dst,payload},raw){
      const {connectionId:id,metadata}=payload;
      assert.equal(metadata.key,device.handle);
      assert(!raw.includes(pageId));
      assert(!raw.includes(confirmation));
      const plain=await webcrypto.subtle.decrypt({name:'AES-GCM',iv:bytes(metadata.iv),
        additionalData:aad('OFFER',this.id,host,id)},inbound,bytes(metadata.box));
      const {value}=JSON.parse(text.decode(plain));
      events.push({type:value.type,action:value.action,dst});
      if(scenario==='rolling'&&dst===host){
        return this.deliver({type:'EXPIRE',src:dst,payload:{connectionId:id}});
      }
      let outcome;
      if(value.type==='runtime-query'){
        outcome={value:scenario==='old'?{type:'runtime',build:92}:{type:'runtime',build:95,quietPower:1,lidAccess:lid.runtime}};
      }else if(value.type==='pad-config'||value.type==='ice-config'){
        outcome={value:{type:'ice-config',build:95,iceServers:[],lidAccess:lid.ice}};
      }else if(value.type==='offer'){
        assert.equal(value.autoReconnect,true);
        assert.equal(value.pageId,pageId);
        outcome=lid.error?{error:lid.error}:{error:'host-in-light-sleep',power:{mode:'light_sleep'}};
      }else{
        assert.equal(value.pageId,pageId);
        assert.equal(value.type,value.action==='status'?'power-state':'power-set');
        const shutdown=[prepare,confirm].includes(value.action);
        if(shutdown)assert.equal(dst,host);
        if(value.action===confirm)assert(value.confirmation===confirmation,'Missing or incorrect confirmation');
        else assert(!Object.hasOwn(value,'confirmation'));
        if(scenario==='timeout'){
          const timer=[...timers].find(t=>t.ms<90000);
          assert(timer&&(shutdown||timer.ms>=45000),'Power mode changes require a hardware setup timeout');
          timer.run();return;
        }
        if(scenario==='disconnect'){this.close();return;}
        if(!shutdown&&value.type==='power-set')mode=value.action==='wake'?'fake_off':value.action;
        const reply={type:'power-state',supported:true,ok:true,state:{mode,lidAccess:lid.power}};
        if(value.type==='power-set')reply.action=value.action;
        if(value.action===prepare)Object.assign(reply,{confirmation,expiresIn:60});
        if(scenario==='missingAction')delete reply.action;
        if(scenario==='wrongAction')reply.action=value.action===prepare?confirm:prepare;
        if(scenario==='badConfirmation')reply.confirmation='!'.repeat(32);
        if(scenario==='badExpiry')reply.expiresIn='60';
        if(scenario==='unsupported')reply.supported=false;
        if(scenario==='expired')Object.assign(reply,{ok:false,error:'关机确认已过期。'});
        if(scenario==='echo')Object.assign(reply,{ok:false,error:confirmation,confirmation,expiresIn:60});
        if(scenario==='uncertain')Object.assign(reply,{ok:false,uncertain:true,error:'主机执行超时。'});
        if(scenario==='failure')Object.assign(reply,{ok:false,error:'电源方案切换失败',state:{mode:'normal'}});
        if(scenario==='invalid')reply.state={mode:'unknown'};
        outcome={value:scenario==='clockSync'?{type:'clock-sync',serverAt:Date.now()}:reply};
      }
      const iv=webcrypto.getRandomValues(new Uint8Array(12));
      const box=await webcrypto.subtle.encrypt({name:'AES-GCM',iv,additionalData:aad('ANSWER',host,this.id,id)},
        outbound,utf8.encode(JSON.stringify({at:Date.now(),...outcome})));
      await this.deliver({type:'ANSWER',src:dst,payload:{connectionId:id,metadata:{v:1,iv:base64(iv),box:base64(box)}}});
    }
  }
  const window={
    diannowMode:{isPad:Boolean(lid.pad)},
    diannowAccess:{get:async()=>device},diannowQuiet:{receive:state=>notices.push(state.mode)},
    diannowRoute:{stun:[],directOnly:true,description:value=>value},addEventListener(){}
  };
  let storedConfirmation=false;
  const storage={getItem:()=>null,setItem(key,value){
    storedConfirmation||=String(key).includes(confirmation)||String(value).includes(confirmation);
  }};
  vm.runInNewContext(script,{
    window,TextEncoder,TextDecoder,atob,btoa,URL,URLSearchParams,Response,performance,
    sessionStorage:storage,localStorage:storage,
    WebSocket:FakeSocket,crypto:webcrypto,navigator:{onLine:true},document:{hidden:false},
    setTimeout(run,ms){const timer={run,ms};timers.add(timer);return timer;},
    clearTimeout(timer){timers.delete(timer);},setInterval(){},clearInterval(){}
  },{filename:'wifi/signal.js'});
  const api=window.diannowWifi;
  return {api,events,notices,sockets,device,lid:window.diannowLid,close(){
    api.resetTransport(device);
    assert(!storedConfirmation,'Confirmation persisted to browser storage');
  }};
}

async function verify(){
  const f=await fixture();
  assert.equal((await f.api.quietPower('unknown',pageId)).ok,false);
  assert.equal((await f.api.quietPower('normal','bad page')).ok,false);
  assert.equal(f.sockets.length,0);
  for(const [action,expected] of [
    ['status','normal'],['fake_off','fake_off'],['light_sleep','light_sleep'],
    ['status','light_sleep'],['wake','fake_off'],['normal','normal']
  ]){
    const reply=await f.api.quietPower(action,pageId);
    assert(reply.ok&&reply.supported);
    assert.equal(reply.state.mode,expected);
    if(action==='light_sleep')f.close(); // Simulate an idle tab losing its signaling socket.
  }
  assert.equal(f.sockets.length,2);
  assert.equal(f.events.filter(e=>e.type==='power-set').length,4);
  assert(f.events.every(e=>e.dst===host));
  assert.deepEqual(f.notices,[]);
  const body=JSON.stringify({type:'offer',sdp:'v=0',pageId,autoReconnect:true});
  await assert.rejects(f.api.api('/api/offer',{method:'POST',body},f.device),/轻休眠/);
  assert.deepEqual(f.notices,['light_sleep']);
  assert.equal(f.lid.message(),'','Version 96 does not send lid metadata');
  f.close();

  // Use the real paired envelope with synthetic credentials. Runtime and ICE
  // are advisory, only the foreground offer rejection requests a slow retry.
  const hints={runtime:'locked',ice:'readonly',power:'control'};
  const view=await fixture('primary',hints);
  await view.api.padServers(view.device);
  assert.equal(view.lid.readonly(),true);
  assert.equal(view.lid.retryIn(),0);
  await view.api.quietPower('status',pageId);
  assert.equal(view.lid.restricted(),false);
  delete hints.power;
  await view.api.quietPower('status',pageId);
  assert.match(view.lid.message(),/本机解锁/);
  view.close();
  for(const [error,message] of [['host-session-locked',/本机解锁/],['host-view-unavailable',/独立虚拟屏暂不可用/],['host-pad-readonly',/暂不支持触控板/]]){
    const g=await fixture('primary',{error,pad:error==='host-pad-readonly'});
    await assert.rejects(g.api.api('/api/offer',{method:'POST',body},g.device),reason=>{
      assert.match(reason.message,message);
      assert.equal(g.lid.retryIn(),0);
      assert.equal(g.lid.defer(reason),15000);
      assert(g.lid.retryIn()>14000);
      assert.match(g.lid.message(),message);
      g.lid.observe('control');
      assert.equal(g.lid.retryIn(),0);
      assert.equal(g.lid.restricted(),false);
      return true;
    });
    assert.deepEqual(g.notices,[]);
    g.close();
  }

  for(const scenario of ['old','rolling','timeout','invalid','failure']){
    const g=await fixture(scenario);
    const reply=await g.api.quietPower('fake_off',pageId);
    assert.equal(reply.ok,scenario==='rolling',scenario);
    assert.equal(reply.supported,scenario!=='old',scenario);
    assert.equal(g.events.filter(e=>e.type==='power-set').length,scenario==='old'?0:1,scenario);
    if(scenario==='rolling')assert.equal(g.events.at(-1).dst,host+'-media95');
    if(scenario==='timeout')assert.match(reply.error,/操作确认/);
    if(scenario==='failure')assert.equal(reply.error,'电源方案切换失败');
    g.close();
  }

  const h=await fixture();
  for(const action of [prepare,confirm]){
    for(const page of [undefined,null,'','bad page','x'.repeat(65),42]){
      assert.equal((await h.api.quietPower(action,page,confirmation)).ok,false);
    }
  }
  for(const code of [undefined,null,'','x'.repeat(31),'x'.repeat(33),'!'.repeat(32),42]){
    assert.equal((await h.api.quietPower(confirm,pageId,code)).ok,false);
  }
  assert.equal(h.sockets.length,0);
  const challenge=await h.api.quietPower(prepare,pageId);
  assert(challenge.ok&&challenge.supported&&challenge.action===prepare);
  assert(challenge.confirmation===confirmation&&challenge.expiresIn===60);
  const accepted=await h.api.quietPower(confirm,pageId,challenge.confirmation);
  assert(accepted.ok&&accepted.supported&&accepted.action===confirm);
  assert.equal(accepted.state.mode,'normal');
  assert(!Object.hasOwn(accepted,'confirmation')&&!Object.hasOwn(accepted,'expiresIn'));
  assert.deepEqual(h.events.filter(e=>e.type==='power-set').map(e=>e.action),[prepare,confirm]);
  assert.deepEqual(h.notices,[]);
  h.close();

  for(const handle of [undefined,null,'','d-','r-test','i-test']){
    const g=await fixture();
    g.device.handle=handle;
    for(const action of [prepare,confirm]){
      const reply=await g.api.quietPower(action,pageId,confirmation);
      assert(!reply.ok&&!reply.supported);
    }
    assert.equal(g.sockets.length,0);
  }
  for(const action of [prepare,confirm]){
    for(const scenario of ['old','rolling','timeout','disconnect','clockSync','invalid','missingAction','wrongAction',
      'unsupported','expired','echo','uncertain',...(action===prepare?['badConfirmation','badExpiry']:[])]){
      const g=await fixture(scenario);
      const reply=await g.api.quietPower(action,pageId,action===confirm?confirmation:undefined);
      assert(!reply.ok&&reply.error&&!JSON.stringify(reply).includes(confirmation),scenario);
      assert(g.events.every(e=>e.dst===host),scenario);
      const sent=!['old','rolling'].includes(scenario);
      assert.equal(g.events.filter(e=>e.type==='power-set').length,sent?1:0,scenario);
      if(scenario==='expired')assert.match(reply.error,/过期/);
      assert(!Object.hasOwn(reply,'confirmation')&&!Object.hasOwn(reply,'expiresIn'),scenario);
      if(['expired','echo'].includes(scenario)){
        assert.equal(reply.action,action,scenario);
        assert.equal(reply.state?.mode,'normal',scenario);
      }else assert.equal(reply.state,null,scenario);
      if(action===confirm&&sent&&!['unsupported','expired','echo'].includes(scenario)){
        assert.match(reply.error,/结果未知.*切勿重复提交/,scenario);
      }
      g.close();
    }
  }
}
let timeout;
try{
  await Promise.race([verify(),new Promise((_,reject)=>{
    timeout=setTimeout(()=>reject(Error('Offline power signaling test stalled')),15000);
  })]);
  console.log('PASS offline power signaling: five modes/actions, standby reconnect, authenticated sleep notice, primary-only shutdown challenge and confirm, failure handling without replay');
}finally{clearTimeout(timeout);}
