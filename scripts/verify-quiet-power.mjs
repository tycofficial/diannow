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

async function fixture(scenario='primary'){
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
      const plain=await webcrypto.subtle.decrypt({name:'AES-GCM',iv:bytes(metadata.iv),
        additionalData:aad('OFFER',this.id,host,id)},inbound,bytes(metadata.box));
      const {value}=JSON.parse(text.decode(plain));
      events.push({type:value.type,dst});
      if(scenario==='rolling'&&dst===host){
        return this.deliver({type:'EXPIRE',src:dst,payload:{connectionId:id}});
      }
      let outcome;
      if(value.type==='runtime-query'){
        outcome={value:scenario==='old'?{type:'runtime',build:92}:{type:'runtime',build:94,quietPower:1}};
      }else if(value.type==='offer'){
        assert.equal(value.autoReconnect,true);
        assert.equal(value.pageId,pageId);
        outcome={error:'host-in-light-sleep',power:{mode:'light_sleep'}};
      }else{
        assert.equal(value.pageId,pageId);
        assert.equal(value.type,value.action==='status'?'power-state':'power-set');
        if(scenario==='timeout'){
          const timer=[...timers].find(t=>t.ms>=45000&&t.ms<90000);
          assert(timer,'Power changes must allow at least 45 seconds for hardware setup');
          timer.run();return;
        }
        if(value.type==='power-set')mode=value.action==='wake'?'fake_off':value.action;
        const reply={type:'power-state',supported:true,ok:true,state:{mode}};
        if(value.type==='power-set')reply.action=value.action;
        if(scenario==='failure')Object.assign(reply,{ok:false,error:'电源方案切换失败',state:{mode:'normal'}});
        if(scenario==='invalid')reply.state={mode:'unknown'};
        outcome={value:reply};
      }
      const iv=webcrypto.getRandomValues(new Uint8Array(12));
      const box=await webcrypto.subtle.encrypt({name:'AES-GCM',iv,additionalData:aad('ANSWER',host,this.id,id)},
        outbound,utf8.encode(JSON.stringify({at:Date.now(),...outcome})));
      await this.deliver({type:'ANSWER',src:dst,payload:{connectionId:id,metadata:{v:1,iv:base64(iv),box:base64(box)}}});
    }
  }
  const window={
    diannowAccess:{get:async()=>device},diannowQuiet:{receive:state=>notices.push(state.mode)},
    diannowRoute:{stun:[],directOnly:true,description:value=>value},addEventListener(){}
  };
  vm.runInNewContext(script,{
    window,TextEncoder,TextDecoder,atob,btoa,URL,URLSearchParams,Response,performance,
    WebSocket:FakeSocket,crypto:webcrypto,navigator:{onLine:true},document:{hidden:false},
    setTimeout(run,ms){const timer={run,ms};timers.add(timer);return timer;},
    clearTimeout(timer){timers.delete(timer);},setInterval(){},clearInterval(){}
  },{filename:'wifi/signal.js'});
  const api=window.diannowWifi;
  return {api,events,notices,sockets,device,close:()=>api.resetTransport(device)};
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
  f.close();

  for(const scenario of ['old','rolling','timeout','invalid','failure']){
    const g=await fixture(scenario);
    const reply=await g.api.quietPower('fake_off',pageId);
    assert.equal(reply.ok,scenario==='rolling',scenario);
    assert.equal(reply.supported,scenario!=='old',scenario);
    assert.equal(g.events.filter(e=>e.type==='power-set').length,scenario==='old'?0:1,scenario);
    if(scenario==='rolling')assert.equal(g.events.at(-1).dst,host+'-media94');
    if(scenario==='timeout')assert.match(reply.error,/操作确认/);
    if(scenario==='failure')assert.equal(reply.error,'电源方案切换失败');
    g.close();
  }
}
let timeout;
try{
  await Promise.race([verify(),new Promise((_,reject)=>{
    timeout=setTimeout(()=>reject(Error('Offline power signaling test stalled')),15000);
  })]);
  console.log('PASS offline power signaling: five actions, standby reconnect, authenticated sleep notice, host selection, errors and no duplicate writes');
}finally{clearTimeout(timeout);}
