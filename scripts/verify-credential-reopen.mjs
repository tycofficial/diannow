import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

const source=readFileSync(new URL('../wifi/access.js',import.meta.url),'utf8');
const host='dn24-'+ 'a'.repeat(32),device={host,handle:'fixture-device',key:{}};
const mode=readFileSync(new URL('../wifi/mode.js',import.meta.url),'utf8');
for(const failure of [false,true]){
  const window=new EventTarget(),document=new EventTarget(),location=new URL('https://example.test/diannow/');
  document.currentScript={src:new URL('./wifi/mode.js?v=84',location).href};
  let reads=0;
  const context=vm.createContext({window,document,location,URL,URLSearchParams,DOMException,TextEncoder,performance,
    navigator:{},localStorage:{getItem(){}},sessionStorage:{getItem(){}},
    indexedDB:{open(){const req={};queueMicrotask(()=>{req.result={transaction(){
      const tx={objectStore:()=>({get:()=>({result:device})})};
      queueMicrotask(()=>tx.oncomplete());return tx;
    }};req.onsuccess();});return req;}},
    fetch:async(url,options)=>{
      assert.equal(url.href,'https://example.test/diannow/wifi/host-directory.json?v=84');
      assert.equal(options.credentials,'omit');assert.equal(options.cache,'no-store');
      if(++reads===1&&failure)throw Error('temporary failure');
      return {ok:true,json:async()=>({host,publicKey:'fixture'})};
    }});
  vm.runInContext(mode,context);
  assert.equal(reads,1);
  document.currentScript.src=new URL('./wifi/access.js?v=84',location).href;
  window.diannowWifi={waitForRelay:async()=>null};
  vm.runInContext(source,context);
  assert.equal(await window.diannowAccess.get(),device);
  assert.equal(reads,failure?2:1);
}

for(const fault of ['closed','abort','unavailable']){
  let available=false,opens=0,transactions=0,enrollments=0;
  const indexedDB={open(){
    const request={};
    const db={
      close(){this.closed=true;},
      transaction(){
        transactions++;
        if(fault==='unavailable'&&!available)throw new DOMException('Unavailable','SecurityError');
        if(fault==='closed'&&transactions===1)db.close();
        if(db.closed)throw new DOMException('Closed','InvalidStateError');
        const tx={objectStore:()=>({get:()=>({result:device})})};
        queueMicrotask(()=>fault==='abort'&&transactions===1?tx.onabort():tx.oncomplete());
        return tx;
      }
    };
    opens++;queueMicrotask(()=>{request.result=db;request.onsuccess();});
    return request;
  }};
  const window={diannowMode:{},diannowWifi:{waitForRelay:async()=>null,
    requestBrowser(){enrollments++;throw Error('Unexpected enrollment');}}};
  vm.runInNewContext(source,{window,indexedDB,TextEncoder,URL,URLSearchParams,DOMException,
    fetch:async()=>({ok:true,json:async()=>({host,publicKey:'fixture'})}),
    document:{currentScript:{src:'https://example.test/access.js'}},location:{href:'https://example.test/'},
    sessionStorage:{getItem(){return null;}}});
  if(fault==='unavailable'){
    await assert.rejects(window.diannowAccess.get(),{name:'SecurityError'});
    available=true;
  }
  const [a,b]=await Promise.all([window.diannowAccess.get(),window.diannowAccess.get()]);
  assert.equal(a,device);assert.equal(b.key,device.key);assert.equal(enrollments,0);
  assert.equal(opens,fault==='unavailable'?1:2);
}
console.log('A closed credential store or interrupted read reopens once. A later attempt can recover storage access without enrollment.');
