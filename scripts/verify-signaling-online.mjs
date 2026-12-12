import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import vm from 'node:vm';

const read=name=>readFile(new URL('../wifi/'+name+'.js',import.meta.url),'utf8');
const [signal,mode]=await Promise.all([read('signal'),read('mode')]);
const handlers=signal.slice(signal.indexOf('  let sawOffline='),signal.indexOf('  function response('));
const publish=mode.slice(mode.indexOf('  function forgetPreviousNetwork('),mode.indexOf('  // Throughput'));
assert(handlers&&publish);
const window=new EventTarget();
const storage={removeItem(){}};
const env=vm.createContext({window,dispatchEvent:e=>window.dispatchEvent(e),Event,CustomEvent,
  WebSocket:{OPEN:1},active:null,sessionStorage:storage,localStorage:storage,
  retireTransport(){env.active=null;}
});
let detail;
window.addEventListener('diannow-network-change',e=>{detail=e.detail;});
vm.runInContext(handlers+'\n'+publish+'\nwindow.diannowWifi={authenticatedAfterOffline};',env);
function active(authenticated=true,state=1){
  return {socket:{readyState:state},closed:false,...(authenticated?{setupRtt:0}:{})};
}
function offline(){window.dispatchEvent(new Event('offline'));assert.equal(env.active,null);}
function changed(type){env.forgetPreviousNetwork(new Event(type));}
const before=env.active=active();
offline();
const current=env.active=active();
changed('online');
assert.equal(env.active,current);
assert.deepEqual([detail.reason,detail.authenticatedAfterOffline],['online',true]);
assert(Object.isFrozen(detail));
assert.notEqual(current,before);
changed('online');assert.equal(env.active,null); // The previous offline transition was consumed.
// Wi-Fi -> cellular may report one or more interface changes before the
// browser delivers online. Each change retires the then current socket.
offline();
env.active=active();changed('change');assert.equal(env.active,null);
env.active=active(false);changed('change');assert.equal(env.active,null);
const cellular=env.active=active();
changed('online');
assert.equal(env.active,cellular);
assert.equal(detail.authenticatedAfterOffline,true);
changed('online');assert.equal(env.active,null);
// An interface change alone is not proof of an offline/online transition.
env.active=active();changed('change');env.active=active();changed('online');
assert.equal(env.active,null);
for(const [type,authenticated,state] of [['change',true,1],['online',false,1],['online',true,3]]){
  offline();env.active=active(authenticated,state);changed(type);
  assert.equal(detail.authenticatedAfterOffline,false);
  assert.equal(env.active,null);
}
console.log('Fresh authenticated signalling survives its delayed online notification once; changed, closed and unproven paths are retired.');
