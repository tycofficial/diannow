/* Confirm that the Windows input worker processed a message on this exact stream. */
(() => {
  'use strict';
  const streams = new WeakMap();
  const readyWindowMs = 5200;
  let sequence = 0;
  // Only matched Windows input acknowledgements count. App replies and
  // heartbeat packets can arrive while Windows input is unavailable.
  function recoveryTiming(){
    let visibleFrom=0,origin=null,attempt=0,channel=null;
    let frameAt=null,readyAt=null,ackAt=null,duration=null;
    function complete(){
      if(origin!==null&&frameAt!==null&&readyAt!==null&&ackAt!==null&&duration===null)
        duration=Math.max(frameAt,readyAt,ackAt)-origin;
    }
    return {
      reset(){
        visibleFrom=performance.now();origin=null;channel=null;duration=null;
        frameAt=readyAt=ackAt=null;
      },
      begin(previous,established){
        if(origin===null||duration!==null){
          const receipt=established&&streams.get(previous)?.lastWindows;
          origin=receipt&&receipt.sent>=visibleFrom?receipt.at:null;
        }
        attempt=performance.now();channel=null;duration=null;frameAt=readyAt=ackAt=null;
      },
      bind(next){channel=next;},
      receipt(source,sent,at){
        if(sent<visibleFrom)return;
        streams.get(source).lastWindows={sent,at};
        if(origin!==null&&source===channel&&sent>=attempt&&ackAt===null){ackAt=at;complete();}
      },
      presented(){if(origin!==null&&frameAt===null){frameAt=performance.now();complete();}},
      ready(){if(origin!==null&&readyAt===null){readyAt=performance.now();complete();}},
      get duration(){return duration;}
    };
  }
  const recovery=recoveryTiming();
  function observe(channel) {
    if (!channel || streams.has(channel)) return;
    const record = {lastSent: -Infinity, confirmed: -Infinity, confirmedSent: -Infinity,
      probeSent: -Infinity, probeAt: -Infinity, probeRtt: null, probes: [], pending: new Map()};
    streams.set(channel, record);
    channel.addEventListener('message', event => {
      let ack;
      try { ack = JSON.parse(event.data); } catch { return; }
      if (ack.type==='inputSuperseded'){record.pending.delete(ack.id);return;}
      if (!['inputAck','appsReply'].includes(ack.type) || !record.pending.has(ack.id)) return;
      const {at:sent,probe} = record.pending.get(ack.id);
      record.pending.delete(ack.id);
      const now=performance.now();
      if(!ack.error&&ack.type==='inputAck'){
        recovery.receipt(channel,sent,now);
        // Only a matched probe measures the operation channel. User actions
        // and app callbacks can spend additional time in the Windows queue.
        if(probe&&sent>=record.probeSent){
          record.probeSent=sent;record.probeAt=now;record.probeRtt=now-sent;
          record.probes.push({at:now,elapsed:now-sent});
          if(record.probes.length>80)record.probes.shift();
        }
      }
      if (ack.error || sent < record.confirmedSent) return;
      const wasReady = ready(channel);
      record.confirmed = now;
      record.confirmedSent = Math.max(record.confirmedSent, sent);
      channel.dispatchEvent(new Event('diannowinputconfirmed'));
      if (!wasReady) channel.dispatchEvent(new Event('diannowinputready'));
    });
    channel.addEventListener('close', () => record.pending.clear(), {once: true});
  }
  function recent(channel, milliseconds) {
    return channel?.readyState === 'open' && performance.now() - (streams.get(channel)?.confirmed ?? -Infinity) < milliseconds;
  }
  function confirmedSince(channel,since) {
    return channel?.readyState==='open' && (streams.get(channel)?.confirmedSent??-Infinity)>=since;
  }
  function missedProbe(channel,other,wait) {
    const mine=streams.get(channel), peer=streams.get(other);
    if (!mine || !peer || channel.readyState!=='open' || other.readyState!=='open') return false;
    const now=performance.now();
    // A fresh probe must not erase an older unanswered one. Only ask for
    // confirmation when the other stream has made progress past that probe.
    for (const {at,probe} of mine.pending.values()) {
      if (!probe || at<=mine.confirmedSent || at>peer.confirmedSent || now-at<wait) continue;
      // Do not start a second wait on an older probe if normal input-loss
      // recovery will already run sooner. Long relay paths keep their budget.
      if (at<mine.lastSent && now+wait>mine.confirmed+readyWindowMs) continue;
      return true;
    }
    return false;
  }
  function ready(channel) { return recent(channel, readyWindowMs); }
  function probe(channel, force=false) {
    if (channel?.readyState !== 'open' || channel.bufferedAmount > (force ? 16384 : 4096)) return;
    observe(channel);
    const record = streams.get(channel), now = performance.now();
    if (!force && now - record.lastSent < (ready(channel) ? 1800 : 700)) return;
    const id = 'input-probe-' + (++sequence);
    record.lastSent = now;
    track(channel,id,true);
    try { channel.send(JSON.stringify({type: 'relative', dx: 0, dy: 0, id})); return id; }
    catch { record.pending.delete(id); }
  }
  function confirm(channel, timeout) {
    if(channel?.readyState!=='open')return Promise.resolve(false);
    observe(channel);
    const since=performance.now();
    return new Promise(resolve=>{
      let id,timer,retryTimer;
      const finish=success=>{
        clearTimeout(timer);clearTimeout(retryTimer);
        channel.removeEventListener('message',receive);
        channel.removeEventListener('close',closed);
        resolve(success);
      };
      const closed=()=>finish(false);
      function receive(event){
        let data;
        try{data=JSON.parse(event.data);}catch{return;}
        if(data.type!=='inputAck')return;
        if(id&&data.id===id)finish(!data.error);
        else if(!data.error&&streams.get(channel).confirmedSent>=since)finish(true);
      }
      function sendProbe(){
        if(channel.readyState!=='open'){finish(false);return;}
        id=probe(channel,true);
        if(!id){
          // A healthy channel streaming long text can temporarily exceed the
          // probe buffer watermark; wait for drain or an in-flight ACK instead
          // of failing in 0 ms and triggering a reconnect loop.
          retryTimer=setTimeout(sendProbe,50);
        }
      }
      channel.addEventListener('message',receive);
      channel.addEventListener('close',closed);
      timer=setTimeout(closed,timeout);
      sendProbe();
    });
  }
  function track(channel,id,probe=false) {
    observe(channel);
    const pending=streams.get(channel).pending, now=performance.now();
    pending.set(id,{at:now,probe});
    for(const [key,{at}] of pending){
      if(now-at<=10000&&pending.size<=256)break;
      pending.delete(key);
    }
  }
  function actionFeedback(display,checkPath) {
    const pending=new Map();
    let timer=null,expiry=null,lastPaint=-Infinity,lastState='',lastCheck=-Infinity,lastCritical=-Infinity,order=0,latest=0,lastSlow=false;
    function paint(state,detail){
      const now=performance.now();
      const slow=state==='applied'&&detail>=500;
      if(state===lastState&&(state!=='applied'||now-lastPaint<450&&slow===lastSlow))return;
      clearTimeout(expiry);
      if(state==='applied')expiry=setTimeout(()=>paint(''),5200);
      lastSlow=slow;lastState=state;lastPaint=now;display(state,detail);
    }
    function inspect(){
      const now=performance.now();
      for(const [id,p] of pending){
        if(now-p.at>9000){
          pending.delete(id);
          if(p.reliable)paint('unconfirmed');
        }
      }
      const outstanding=Array.from(pending.values()).find(p=>p.reliable);
      if(!outstanding){clearInterval(timer);timer=null;return;}
      const age=now-outstanding.at;
      if(age>650)paint('waiting');
      const checkThreshold=outstanding.type==='text'?4500:1600;
      if(age>checkThreshold&&now-lastCheck>3500){
        lastCheck=now;checkPath(outstanding.channel);
      }
    }
    return {
      sent(channel,event){
        if(!Number.isInteger(event.id)||!['key','keyState','text','button','touch','move','relative','wheel'].includes(event.type))return;
        if(event.type==='relative'&&!event.dx&&!event.dy)return;
        const reliable=channel.ordered!==false&&(['key','keyState','text','button','wheel'].includes(event.type)||event.type==='touch'&&event.phase!=='move');
        const at=performance.now();
        if(reliable)lastCritical=at;
        pending.set(event.id,{channel,reliable,type:event.type,at,order:++order});
        if(pending.size>192)pending.delete(pending.keys().next().value);
        if(reliable&&timer===null)timer=setInterval(inspect,250);
      },
      ack(channel,reply){
        const p=pending.get(reply.id);if(!p||p.channel!==channel)return;
        pending.delete(reply.id);
        if(reply.superseded)return;
        if(reply.error)paint('error',String(reply.error));
        else if(p.at>=lastCritical&&p.order>latest){latest=p.order;paint('applied',Math.round(performance.now()-p.at));}
        if(!pending.size&&timer!==null){clearInterval(timer);timer=null;}
      },
      reset(){
        clearInterval(timer);timer=null;pending.clear();lastCheck=lastCritical=-Infinity;paint('');
      }
    };
  }
  function latencyPercentiles(samples, after) {
    const values=samples.filter(sample=>sample.at>=after).map(sample=>sample.elapsed).sort((a,b)=>a-b);
    if(!values.length)return null;
    return {count:values.length,p50:values[Math.ceil(values.length*.50)-1],p95:values[Math.ceil(values.length*.95)-1]};
  }
  function probeStats(channel) {
    const latest=rtt(channel);
    if(latest===null)return {};
    const stats=latencyPercentiles(streams.get(channel).probes,performance.now()-60000);
    return stats?{controlProbeSamples:stats.count,controlProbeP50Ms:stats.p50,controlProbeP95Ms:stats.p95}:{};
  }

  function actionTiming(now=()=>performance.now()){
    let origins=new WeakMap(),order=0,latest=null;
    const pending=new Map(), buckets=new Map(), samples=[];
    function start(event){
      if(!origins.has(event))origins.set(event,now());
    }
    function copy(event){
      const copy={...event};
      origins.set(copy,origins.get(event)??now());
      return copy;
    }
    function sent(event,channel){
      if(!Number.isInteger(event.id)||!['button','wheel','wheelStream','move','relative','touch','key','keyState','text'].includes(event.type))return;
      const sentAt=now();
      pending.set(event.id,{sentAt,at:origins.get(event)??sentAt,channel,order:++order});
      if(pending.size>256)pending.delete(pending.keys().next().value);
    }
    function ack(reply,channel){
      const mark=pending.get(reply.id);if(!mark||mark.channel!==channel)return;
      pending.delete(reply.id);if(reply.error||reply.superseded||reply.type==='inputSuperseded')return;
      const at=now(),second=Math.floor(at/1000);
      const bucket=buckets.get(second)||{count:0,peak:null};
      bucket.count++;
      const elapsed=at-mark.at;
      // An older motion reply can arrive after a newer click. It belongs
      // in the historical peak, never in the current operation readout.
      if(!latest||mark.order>latest.order)latest={at,order:mark.order,elapsed,
        apply:Number.isFinite(reply.hostQueueApplyMs)?reply.hostQueueApplyMs:null,
        dispatch:Number.isFinite(reply.hostReplyWaitMs)?reply.hostReplyWaitMs:null};
      samples.push({at,elapsed});
      if(samples.length>120)samples.shift();
      if(!bucket.peak||elapsed>bucket.peak.actionPeakMs){
        bucket.peak={actionPeakMs:elapsed,actionLocalQueueMs:mark.sentAt-mark.at};
        if(Number.isFinite(reply.hostQueueApplyMs))bucket.peak.actionHostApplyMs=reply.hostQueueApplyMs;
        if(Number.isFinite(reply.hostReplyWaitMs))bucket.peak.actionHostReplyMs=reply.hostReplyWaitMs;
      }
      buckets.set(second,bucket);
      for(const key of buckets.keys())if(key<second-14)buckets.delete(key);
    }
    function report(){
      const at=now(),first=Math.floor(at/1000)-14;
      let peak,count=0;
      for(const [second,bucket] of buckets){
        if(second<first){buckets.delete(second);continue;}
        count+=bucket.count;
        if(!peak||bucket.peak.actionPeakMs>peak.actionPeakMs)peak=bucket.peak;
      }
      if(!peak)return {};
      const distribution=latencyPercentiles(samples,first*1000);
      return {...peak,actionSamples:count,actionPercentileSamples:distribution.count,
        actionP50Ms:distribution.p50,actionP95Ms:distribution.p95};
    }
    function windowAction(){
      const id=Symbol(),at=now();
      pending.set(id,{at,sentAt:at,order:++order});
      if(pending.size>256)pending.delete(pending.keys().next().value);
      return success=>ack({id,error:!success});
    }
    function recent(){return latest&&now()-latest.at<5200?latest:null;}
    function reset(){origins=new WeakMap();pending.clear();buckets.clear();samples.length=0;latest=null;}
    return {start,copy,sent,ack,report,reset,windowAction,recent};
  }
  function gestureReceipts(){
    const channels=new WeakMap();
    return {
      canSend(channel,kind){
        const pending=channels.get(channel);
        if(!pending)return true;
        let count=0;
        for(const value of pending.values())if(value===kind)count++;
        return count<(kind==='wheel'?2:1);
      },
      sent(channel,event,kind=event.type){
        if(!event.id||!(kind==='fallbackMotion'||kind==='wheel'||(kind==='relative'||kind==='wheelStream')&&event.checkpoint))return;
        let pending=channels.get(channel);
        if(!pending){pending=new Map();channels.set(channel,pending);}
        pending.set(event.id,kind);
      },
      ack(channel,reply){channels.get(channel)?.delete(reply.id);}
    };
  }
  function rtt(channel){
    const record=streams.get(channel);
    return channel?.readyState==='open'&&record&&performance.now()-record.probeAt<5200?record.probeRtt:null;
  }
  window.diannowInputHealth = {gestureReceipts, actionTiming, recovery, ready, recent, confirmedSince, missedProbe, probe, confirm, track, actionFeedback, rtt, probeStats};
})();
