import assert from 'node:assert/strict';
import { createHash, randomBytes } from 'node:crypto';
import { once } from 'node:events';
import { createSignalingServer } from './serve-signaling.mjs';

const agent = randomBytes(32).toString('hex'), viewer = randomBytes(32).toString('hex');
const hash = key => createHash('sha256').update(key).digest('hex');
const config = {PUBLIC_ORIGIN:'http://127.0.0.1', AGENT_KEY_SHA256:hash(agent), VIEWER_KEY_SHA256:hash(viewer)};
assert.throws(() => createSignalingServer({...config, VIEWER_KEY_SHA256:config.AGENT_KEY_SHA256}));
const server = createSignalingServer(config);
server.listen(0,'127.0.0.1'); await once(server,'listening');
const base = 'http://127.0.0.1:' + server.address().port;
const vh = {authorization:'Bearer '+viewer,'content-type':'application/json'}, ah = {'x-agent-key':agent,'content-type':'application/json'};
try {
  assert.equal((await fetch(base+'/api/ice')).status,401);
  assert.equal((await fetch(base+'/api/offer',{method:'POST',headers:ah,body:'{}'})).status,401);
  const page = await fetch(base+'/');
  assert.match(await page.text(), /id="pairBox"/);
  const waiting = fetch(base+'/api/agent/poll',{headers:ah});
  const posted = await fetch(base+'/api/offer',{method:'POST',headers:vh,body:JSON.stringify({type:'offer',sdp:'synthetic offer'})});
  const {id,answerWaitMs} = await posted.json();
  assert.equal(answerWaitMs,4000);
  assert.equal((await (await waiting).json()).id,id);
  const path = base+'/api/answer/'+id;
  const answer = fetch(path+'?wait=1',{headers:vh});
  assert.equal((await fetch(path,{method:'POST',headers:vh,body:'{}'})).status,403);
  const now = performance.now();
  const reply = await fetch(path,{method:'POST',headers:ah,body:JSON.stringify({type:'answer',sdp:'synthetic answer'})});
  assert.equal(reply.status,200);
  assert.equal((await (await answer).json()).sdp,'synthetic answer');
  console.log('Authenticated loopback offer and answer passed. Reply observed after '+Math.round(performance.now()-now)+' ms.');
} finally {
  server.closeAllConnections(); server.close();
}
