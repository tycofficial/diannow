import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

const signal=readFileSync(new URL('../wifi/signal.js',import.meta.url),'utf8');
const html=readFileSync(process.argv[2]||'wifi/index.html','utf8');
const probes=signal.slice(signal.indexOf('if(canCopy){'),signal.indexOf('}catch(e){finish(reject,e);'));
const start=html.indexOf('function onAnswerPreparing(){');
const grace=html.slice(start,html.indexOf('\n  }',start)+4);
assert(probes.includes('openInbox'));assert(grace.includes('armDeadline'));

// Run the real viewer scheduler and deadline callback against the host's
// four-primary-status budget. Any copy over the inbox sees only a final SDP.
function run({rtt=300,budget=9000,dropFirst=true,complete=Infinity,stop=Infinity,blackhole=false,register=0,desktop=true}={}){
 let now=0,until=budget,permits=4,inboxes=0,gotAnswer=null,finished=false;
 const timers=[],reads=[],progress=[],key='original',entry={};
 const pending=new Map([[key,entry]]);
 const later=(fn,ms)=>timers.push({time:now+ms,fn});
 const finish=(from)=>{if(!pending.delete(key))return;gotAnswer=from;finished=true;};
 const context={
  waitingForAnswer:true,missedAnswers:0,window:{desktopBoot:{stage:s=>assert.equal(s,'answer-preparing')}},
  current:()=>!finished,connecting:true,attemptConnected:false,fullGather:false,active:{},offerDeadline:budget,attemptUntil:budget,
  Date:{now:()=>now},armDeadline(ms){until=now+ms;context.attemptUntil=until;},
  entry,state:{pending,setupRtt:rtt,registrationMs:100},canCopy:true,inbox:'answer-inbox',offer:{sdp:'v=0'},sentAt:0,
  id:key,fingerprint:'test',destination:'host',checks:[],hooks:{},registeredInbox:false,receiver:null,latePrimarySent:false,
  answerSignals:{inboxOpened:0},setTimeout:later,performance:{now:()=>now},wsUrl:()=>'',WebSocket:class{
   constructor(){inboxes++;later(()=>this.onmessage({data:'{"type":"OPEN"}'}),register);}
  },
  async exchange(_state,query){
   assert.equal(query.type,'answer-copy');assert.equal(query.original,key);
   const sent=now,side=query.viaInbox?'inbox':'primary';reads.push([sent,side]);
   // Half an RTT to the host and half back. No progress on an inbox-only query.
   later(()=>{
    if(now>=complete){
     if(side==='inbox'||!blackhole)later(()=>finish(side),rtt/2);
    }else if(side==='primary'&&permits>0){
     permits--;
     if(blackhole||(dropFirst&&permits===3))return;
     later(()=>{
      if(!pending.has(key))return;
      entry.preparingAt=now;progress.push(now);if(entry.onPreparing?.())entry.graceApplied=true;
     },rtt/2);
    }
   },rtt/2);
  }
 };
 vm.createContext(context);vm.runInContext(grace,context);
 if(desktop)context.hooks.onAnswerPreparing=entry.onPreparing=context.onAnswerPreparing;
 vm.runInContext(probes,context);
 if(Number.isFinite(stop))later(()=>{pending.delete(key);finished=true;},stop);
 if(Number.isFinite(complete)&&!blackhole)later(()=>finish('original'),complete+rtt/2);
 while(timers.length){
  timers.sort((a,b)=>a.time-b.time);const event=timers.shift();
  if(event.time>=until){pending.clear();break;}now=event.time;event.fn();
 }
 return {until,reads,progress,inboxes,gotAnswer};
}

// The viewer can open a rescue inbox after all progress replies go silent.
// A timely final answer still needs no extra websocket.
const regular=run({dropFirst:false,complete:7600});assert.equal(regular.inboxes,0);
assert.equal(regular.until,10500);assert.deepEqual(regular.progress,[1300,2900,5200,7100]);
assert(!regular.reads.some(([t])=>t===6550));

for(const [rtt,budget,expected] of [[30,7500,6580],[300,9000,6850],[1250,9000,7800]]){
 const result=run({rtt,budget});
 assert.equal(result.until,budget+1500);assert(result.progress.includes(expected));
 assert.equal(result.reads.filter(([t,side])=>t===6550&&side==='primary').length,1);
 assert(result.reads.some(([t,side])=>t===6800&&side==='inbox'));
}
const delayed=run({rtt:30,register:4200,budget:7500}); // registered at 6.55–6.8 s
assert.equal(delayed.until,9000);
assert.deepEqual(delayed.reads.filter(([t])=>t===6800),[[6800,'primary'],[6800,'inbox']]);
const already=run({rtt:300,budget:7500});assert.equal(already.until,9000);
assert(!already.reads.some(([t])=>t===6550)); // 4.9 s reply already granted grace
const laterAnswer=run({rtt:300,blackhole:true,complete:7350});
assert.equal(laterAnswer.gotAnswer,'inbox');
assert(laterAnswer.reads.some(([t,side])=>t===8200&&side==='inbox'));
assert.equal(laterAnswer.until,9000);
const quiet=run({desktop:false});assert(!quiet.reads.some(([t])=>t===6550));
for(const cfg of [{complete:6000},{stop:6100}]){
 const ended=run(cfg);assert(!ended.reads.some(([t])=>t>=6550));
}
console.log('Verified progress budgets at 30, 300 and 1250 ms RTT, both deadline windows, late inbox registration, cancellation and recovery of a late final answer via the 8.2 s inbox read.');
