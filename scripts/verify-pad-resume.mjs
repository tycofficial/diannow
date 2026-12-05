import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import vm from 'node:vm';

const source=await readFile(new URL('../wifi/pad.js',import.meta.url),'utf8');
const start=source.indexOf('  function resumeLink(){');
const end=source.indexOf("\n  document.addEventListener('visibilitychange'",start);
assert(start>=0&&end>start);
const calls=[];
const context=vm.createContext({
  stopped:false,document:{hidden:false},navigator:{onLine:true},opened:0,
  peer:null,channel:null,attemptUntil:1000,performance:{now:()=>500},
  iceGrace:null,manualProbe:null,clearTimeout,verifyCurrent:()=>calls.push('probe'),
  reconnect:()=>calls.push('reconnect')
});
vm.runInContext(source.slice(start,end),context);
function resume(changes,expected){
  Object.assign(context,changes);calls.length=0;context.resumeLink();
  assert.deepEqual(calls,expected);
}
resume({},[]); // Fetching configuration with an existing deadline.
resume({peer:{remoteDescription:null,connectionState:'new'}},[]); // Awaiting an answer.
resume({peer:{remoteDescription:{},connectionState:'connecting'}},[]);
resume({attemptUntil:499},['reconnect']);
resume({attemptUntil:1000,peer:{connectionState:'failed'}},['reconnect']);
resume({channel:{readyState:'open'}},['probe']);
resume({stopped:true},[]);
resume({stopped:false,navigator:{onLine:false}},[]);
resume({navigator:{onLine:true},document:{hidden:true}},[]);
console.log('Touchpad resume preserves pending negotiations and still checks open, failed and expired channels.');
