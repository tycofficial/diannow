import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

const source=readFileSync(new URL('../wifi/access.js',import.meta.url),'utf8');
const host='dn24-'+ 'a'.repeat(32),device={host,handle:'fixture-device',key:{}};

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
