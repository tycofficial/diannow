/* Confirm that the Windows input worker processed a message on this exact stream. */
(() => {
  'use strict';
  const streams = new WeakMap();
  let sequence = 0;
  function observe(channel) {
    if (!channel || streams.has(channel)) return;
    const record = {lastSent: -Infinity, confirmed: -Infinity, rtt: null, pending: new Map()};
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
      record.rtt = record.confirmed - sent;
      if (!wasReady) channel.dispatchEvent(new Event('diannowinputready'));
    });
    channel.addEventListener('close', () => record.pending.clear(), {once: true});
  }
  function ready(channel) {
    return channel?.readyState === 'open' && performance.now() - (streams.get(channel)?.confirmed ?? -Infinity) < 5200;
  }
  function probe(channel) {
    if (channel?.readyState !== 'open' || channel.bufferedAmount > 4096) return;
    observe(channel);
    const record = streams.get(channel), now = performance.now();
    if (now - record.lastSent < (ready(channel) ? 1800 : 700)) return;
    const id = 'input-probe-' + (++sequence);
    record.lastSent = now;
    record.pending.set(id, now);
    for (const [key, at] of record.pending) if (now - at > 8000) record.pending.delete(key);
    try { channel.send(JSON.stringify({type: 'relative', dx: 0, dy: 0, id})); }
    catch { record.pending.delete(id); }
  }
  window.diannowInputHealth = {ready, probe, rtt: channel => ready(channel) ? streams.get(channel).rtt : null};
})();
