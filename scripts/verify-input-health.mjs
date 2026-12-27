import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import {setTimeout as wait} from 'node:timers/promises';

globalThis.window = {};
await import('../wifi/input-health.js');
const health = window.diannowInputHealth;

class Channel extends EventTarget {
  readyState = 'open';
  bufferedAmount = 0;
  send(packet) { this.last = JSON.parse(packet).id; }
  ack(id, error = null) {
    this.dispatchEvent(new MessageEvent('message', {data: JSON.stringify({type: 'inputAck', id, error})}));
  }
}

// Regression: the 400 ms viewer tick sends another probe before comparing
// the two streams. Late replies can make the original channel look ready.
{
  let now=0;
  const context={window:{},performance:{now:()=>now},Event};
  vm.runInNewContext(readFileSync(new URL('../wifi/input-health.js',import.meta.url),'utf8'),context);
  const h=context.window.diannowInputHealth;
  const ordered=new Channel(),motion=new Channel();
  ordered.ack(h.probe(ordered,true));
  motion.ack(h.probe(motion,true));
  now=2000;
  const delayed=h.probe(ordered);
  motion.ack(h.probe(motion));
  now=4000;
  const pending=h.probe(ordered);
  now=4400;
  assert.equal(h.missedProbe(ordered,motion,2200),false,'Do not delay normal loss recovery with a second wait.');
  ordered.ack(delayed);
  now=6000;
  const newer=h.probe(ordered);
  assert.ok(newer&&newer!==pending);
  assert.equal(h.missedProbe(ordered,motion,2200),false,'Motion must confirm a newer packet first.');
  now=6400;
  assert.equal(h.missedProbe(ordered,motion,2200),false,'A shared outage cannot justify replacing input.');
  motion.ack(h.probe(motion));
  assert.equal(h.missedProbe(ordered,motion,2200),true,'New probes must not hide a missed 2.2 second acknowledgement.');
  ordered.ack(newer);
  assert.equal(h.missedProbe(ordered,motion,2200),false,'A fresh receipt supersedes older probes.');
  now=8800;
  h.track(ordered,'long-running-action');
  motion.ack(h.probe(motion));
  now=11200;
  assert.equal(h.missedProbe(ordered,motion,2200),false,'Only dedicated probes can trigger the extra check.');
}

const channel = new Channel();
const previous = health.probe(channel, true);
await wait(4);
let result = health.confirm(channel, 25);
channel.ack(previous);
assert.equal(await result, false);

result = health.confirm(channel, 100);
channel.ack(health.probe(channel, true));
assert.equal(await result, true);
result = health.confirm(channel, 100);
channel.ack(channel.last, 'input was released');
assert.equal(await result, false);

const other = new Channel();
const sampled=new Channel();
health.track(sampled,7);
sampled.dispatchEvent(new MessageEvent('message',{data:JSON.stringify({type:'inputSuperseded',id:7,superseded:true})}));
sampled.ack(7);
assert.equal(health.ready(sampled),false,'Replaced coordinates cannot confirm worker execution');
health.track(other, 71);
channel.ack(71);
assert.equal(health.ready(other), false, 'An action acknowledgement must belong to its channel');
other.ack(71);
assert.equal(health.ready(other), true, 'A delivered user action also confirms the input path');
assert.equal(health.rtt(other),null,'An action receipt alone is not a round-trip probe');
const isolatedProbe=health.probe(other,true);
await wait(4);
health.track(other,72);
other.ack(72);
other.ack(isolatedProbe);
const probeRtt=health.rtt(other);
assert.deepEqual(health.probeStats(other),{controlProbeSamples:1,controlProbeP50Ms:probeRtt,controlProbeP95Ms:probeRtt});
assert.deepEqual(health.probeStats(sampled),{});
assert(Number.isFinite(probeRtt),'A valid probe survives a newer action acknowledgement');
health.track(other,73);
other.ack(73);
assert.equal(health.rtt(other),probeRtt,'A later action cannot replace the dedicated probe RTT');
const windowChannel=new Channel();
health.track(windowChannel,'apps-1');
windowChannel.dispatchEvent(new MessageEvent('message',{data:JSON.stringify({type:'appsReply',id:'apps-2',ok:true})}));
assert.equal(health.ready(windowChannel),false);
windowChannel.dispatchEvent(new MessageEvent('message',{data:JSON.stringify({type:'appsReply',id:'apps-1',ok:true})}));
assert.equal(health.ready(windowChannel),true,'A matching Windows UI action confirms the same control channel');
result = health.confirm(channel, 25);
health.probe(other, true);
other.ack(other.last);
assert.equal(await result, false);
result = health.confirm(channel, 100);
channel.dispatchEvent(new Event('close'));
assert.equal(await result, false);
// A healthy channel temporarily buffered with long draft text must not fail
// confirm() in 0 ms; draining or receiving an in-flight inputAck confirms it.
const busy = new Channel();
busy.bufferedAmount = 24576;
result = health.confirm(busy, 200);
await wait(25);
busy.bufferedAmount = 0;
await wait(65);
assert(busy.last, 'Probe must send once the long-text buffer drains');
busy.ack(busy.last);
assert.equal(await result, true);
console.log('Fresh Windows input acknowledgements, delayed packets, other channels, errors and closure verified.');
const states=[],checks=[];
const feedback=health.actionFeedback((state,detail)=>states.push([state,detail]),ch=>checks.push(ch));
feedback.sent(other,{type:'move',x:.5,y:.5,id:17});
feedback.ack(other,{type:'inputSuperseded',id:17,superseded:true});
feedback.ack(other,{id:17});
assert.equal(states.length,0,'Replacement clears pending feedback without showing an applied badge');
feedback.sent(other,{type:'relative',dx:0,dy:0,id:1});
feedback.ack(other,{id:1});
assert.equal(states.length,0,'A heartbeat must never pose as a user action');
feedback.sent(other,{type:'button',id:2,button:0,down:true});
feedback.ack(channel,{id:2});
assert.equal(states.length,0,'A different channel cannot confirm a click');
await wait(1850);
assert(states.some(([s])=>s==='waiting'));assert.deepEqual(checks,[other]);
feedback.ack(other,{id:2});
assert.equal(states.at(-1)[0],'applied');
feedback.sent(other,{type:'key',id:3});feedback.ack(other,{id:3,error:'Windows error'});
assert.deepEqual(states.at(-1),['error','Windows error']);
feedback.reset();feedback.ack(other,{id:2});assert.equal(states.at(-1)[0],'');

let timer=0;
const timing=health.actionTiming(()=>timer);
const gesture={type:'button',id:73};
timing.start(gesture);
timer=900;
const queued=timing.copy(gesture);
timing.sent(queued);
timer=5030;
timing.ack({id:73,hostQueueApplyMs:14,hostReplyWaitMs:0.6});
assert.deepEqual(timing.report(),{actionPeakMs:5030,actionLocalQueueMs:900,actionHostApplyMs:14,actionHostReplyMs:0.6,actionSamples:1,actionPercentileSamples:1,actionP50Ms:5030,actionP95Ms:5030});
const second={type:'wheel',id:74};
timer=6000;timing.start(second);timing.sent(second);timer=6013;timing.ack({id:74});
assert.equal(timing.report().actionPeakMs,5030);
assert.equal(timing.report().actionSamples,2);
assert.equal(timing.report().actionP50Ms,13);
assert.equal(timing.report().actionP95Ms,5030);
timer=22000;
assert.deepEqual(timing.report(),{});

{
  let now=0;
  const t=health.actionTiming(()=>now);
  const first={type:'move',id:111},second={type:'button',id:112};
  t.sent(first,other);now=1000;t.sent(second,channel);
  t.ack({id:112},other);assert.equal(t.recent(),null);
  now=1012;t.ack({id:112},channel);now=1020;t.ack({id:111},other);
  assert.equal(t.recent().elapsed,12,'A late older ACK must not replace a new click');
  assert.equal(t.report().actionPeakMs,1020,'Do not hide the peak');
  const failed=t.windowAction();now=1025;failed(false);
  assert.equal(t.recent().elapsed,12);
  const accepted=t.windowAction();now=1065;accepted(true);
  assert.equal(t.recent().elapsed,40);assert.equal(t.recent().apply,null);
  assert.equal(t.report().actionSamples,3);
  now=6300;assert.equal(t.recent(),null);
  assert.equal(t.report().actionPeakMs,1020);
  const late=t.windowAction();t.reset();late(true);
  assert.deepEqual(t.report(),{});
}
