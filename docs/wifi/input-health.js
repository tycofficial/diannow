/* Confirm that the Windows input worker processed a message on this exact stream. */
(() => {
  'use strict';
  const streams = new WeakMap();
  let sequence = 0;
  function observe(channel) {
    if (!channel || streams.has(channel)) return;
    const record = {lastSent: -Infinity, confirmed: -Infinity, confirmedSent: -Infinity, rtt: null, pending: new Map()};
    streams.set(channel, record);
    channel.addEventListener('message', event => {
      let ack;
      try { ack = JSON.parse(event.data); } catch { return; }
      if (ack.type !== 'inputAck' || !record.pending.has(ack.id)) return;
      const sent = record.pending.get(ack.id);
      record.pending.delete(ack.id);
      if (ack.error) return;
      const wasReady = ready(channel);
      record.confirmed = performance.now();
      record.confirmedSent = Math.max(record.confirmedSent, sent);
      record.rtt = record.confirmed - sent;
      if (!wasReady) channel.dispatchEvent(new Event('diannowinputready'));
    });
    channel.addEventListener('close', () => record.pending.clear(), {once: true});
  }
  function recent(channel, milliseconds) {
    return channel?.readyState === 'open' && performance.now() - (streams.get(channel)?.confirmed ?? -Infinity) < milliseconds;
  }
  function ready(channel) { return recent(channel, 5200); }
  function probe(channel, force=false) {
    if (channel?.readyState !== 'open' || channel.bufferedAmount > 4096) return;
    observe(channel);
    const record = streams.get(channel), now = performance.now();
    if (!force && now - record.lastSent < (ready(channel) ? 1800 : 700)) return;
    const id = 'input-probe-' + (++sequence);
    record.lastSent = now;
    record.pending.set(id, now);
    for (const [key, at] of record.pending) if (now - at > 8000) record.pending.delete(key);
    try { channel.send(JSON.stringify({type: 'relative', dx: 0, dy: 0, id})); return id; }
    catch { record.pending.delete(id); }
  }
  function confirm(channel, timeout) {
    if(channel?.readyState!=='open')return Promise.resolve(false);
    observe(channel);
    const since=performance.now();
    return new Promise(resolve=>{
      let id,timer;
      const finish=success=>{
        clearTimeout(timer);
        channel.removeEventListener('message',receive);
        channel.removeEventListener('close',closed);
        resolve(success);
      };
      const closed=()=>finish(false);
      function receive(event){
        let data;
        try{data=JSON.parse(event.data);}catch{return;}
        if(data.type!=='inputAck')return;
        if(data.id===id)finish(!data.error);
        else if(!data.error&&streams.get(channel).confirmedSent>=since)finish(true);
      }
      channel.addEventListener('message',receive);
      channel.addEventListener('close',closed);
      timer=setTimeout(closed,timeout);
      id=probe(channel,true);
      if(!id)finish(false);
    });
  }
  window.diannowInputHealth = {ready, recent, probe, confirm, rtt: channel => ready(channel) ? streams.get(channel).rtt : null};
})();
