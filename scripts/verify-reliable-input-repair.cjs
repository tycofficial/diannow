const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const html=fs.readFileSync(process.argv[2]||require('node:path').join(__dirname,'../wifi/index.html'),'utf8'),start=html.indexOf('function checkInput(){'),end=html.indexOf('async function closeConnection()',start);
const code=html.slice(start,end);
const noop=()=>{};
function scenario(fenced,newerA,newerB){
const stream=id=>({readyState:'open',id,close(){this.readyState='closed';}}),A=stream(1),B=stream(3),C=stream(5),sent=new Map([[A,newerA],[B,newerB]]),ready=new Set([A,B]);let clock=1400;
const e={connected:true,intentional:false,connecting:false,document:{hidden:false},pc:{connectionState:'connected'},performance:{now:()=>clock},Date:{now:()=>clock},inputConnectedAt:1100,inputOpenedAt:1150,primed:true,checkingInputPath:null,lastReceivedFrame:0,lastDecodedFrame:0,backendFeatures:['inputStreamRetirement'],window:{diannowRecovery:{healthy:()=>false}},
 inputHealth:{probe:noop,rtt:()=>10,missedProbe:()=>false,readiness:noop,confirmedSince:(c,t)=>(sent.get(c)??-Infinity)>=t,ready:c=>ready.has(c)},
 pingRtt:10,control:A,repairChannel:B,motion:C,repairStarted:1000,statusEl:{},checkReliablePath:noop,video:{videoWidth:10},lastPresentedFrame:0,
 writeInput:(ch,ev)=>{if(ev.type==='retireInputStream')ops.push([ch.id,ev.previousId]);return true;},resetInputQueue:noop,release:noop,clearModifiers:noop,bindChannel:ch=>ch.onopen=noop,microphoneStream:null,send:noop,
 startInputRepair:()=>{e.repairStarted=clock;},queueReconnect:noop};
if(!fenced)e.backendFeatures=[];
const ops=[];vm.createContext(e);vm.runInContext(code,e);e.checkInput();
return {e,A,B,ops,age(){clock=8000;ready.clear();e.checkInput();}};
}
const originalWins=scenario(true,1200,1150);
assert.equal(originalWins.e.control,originalWins.A);assert.equal(originalWins.e.repairChannel,null);
assert.equal(originalWins.B.readyState,'closed');originalWins.age();
assert.equal(originalWins.e.control,originalWins.A);assert.equal(originalWins.e.repairStarted,8000);assert.deepEqual(originalWins.ops,[]);
const candidateWins=scenario(true,900,1100);
assert.equal(candidateWins.e.control,candidateWins.B);assert.deepEqual(candidateWins.ops,[[3,1]]);
const stale=scenario(true,900,900);assert.equal(stale.e.control,stale.A);assert.deepEqual(stale.ops,[]);
const legacy=scenario(false,1200,1150);assert.equal(legacy.e.control,legacy.A);assert.equal(legacy.B.readyState,'open');assert.deepEqual(legacy.ops,[]);
for(const receipt of ['control','repairChannel']){
  const handoff=scenario(true,900,900);
  const {e}=handoff;
  let queued;
  e.queueReconnect=check=>{queued=check};
  e.window.diannowSwitchGrace=()=>true;
  handoff.age();
  assert.equal(queued,undefined,'keep probing during a bounded handoff');
  e.window.diannowSwitchGrace=()=>false;
  e.checkInput();
  assert(queued(),'an expired handoff cannot hide a failed input path');
  e.inputHealth.confirmedSince=stream=>stream===e[receipt];
  assert(!queued(),'an input receipt won the race with the reconnect timer');
}
console.log('PASS: fresh post-repair acknowledgement, both recovery outcomes, stale timestamps and old host compatibility');
