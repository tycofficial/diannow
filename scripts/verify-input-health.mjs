import assert from 'node:assert/strict';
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
health.track(other, 71);
channel.ack(71);
assert.equal(health.ready(other), false, 'An action acknowledgement must belong to its channel');
other.ack(71);
assert.equal(health.ready(other), true, 'A delivered user action also confirms the input path');
result = health.confirm(channel, 25);
health.probe(other, true);
other.ack(other.last);
assert.equal(await result, false);
result = health.confirm(channel, 100);
channel.dispatchEvent(new Event('close'));
assert.equal(await result, false);
console.log('Fresh Windows input acknowledgements, delayed packets, other channels, errors and closure verified.');
const states=[],checks=[];
const feedback=health.actionFeedback((state,detail)=>states.push([state,detail]),ch=>checks.push(ch));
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
