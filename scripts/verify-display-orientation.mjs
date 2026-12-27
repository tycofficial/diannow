import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

const html = readFileSync(new URL('../wifi/index.html', import.meta.url), 'utf8');
const begin = html.indexOf('function displayName(');
const end = html.indexOf('function commandInput(', begin);
assert.ok(begin >= 0 && end > begin);

function client(orientation) {
  const events = [], timers = new Map(), listeners = {}, nodes = {};
  let serial = 0;
  const scope = vm.createContext({
    screen: { orientation: { type: orientation, addEventListener(name, listener) { listeners.rotate = listener; } } },
    window: { addEventListener() {} }, document: { hidden: false, addEventListener(name,cb) {listeners[name]=cb;},
      getElementById(id) { return nodes[id] ||= {}; } },
    sessionStorage: { getItem() { return null; }, setItem() {} },
    matchMedia() { return { matches: false, addEventListener() {} }; },
    setTimeout(fn, ms) { timers.set(++serial, { fn, ms }); return serial; },
    clearTimeout(id) { timers.delete(id); }, writeInput(_channel, e) { events.push(e); return true; },
    applyQuality() {}, notice() {}, performance: { now: () => 0 },
    connected: true, intentional: false, chosenDisplay: false, desiredDisplay: 'original', actualDisplay: null,
    displayProtocol: true, displayPending: null, displayRequestId: 0, displayError: '',
    pc: {}, stateChannel: { readyState: 'open', bufferedAmount: 0 }, control: {}, motion: {},
    video: {}, lastPresentedFrame: Date.now() + 10000, qualitySelect: { value: '1440' },
  });
  vm.runInContext(html.slice(begin, end), scope);
  function tick() {
    for (const [id, t] of [...timers]) if (t.ms === 400) { timers.delete(id); t.fn(); }
  }
  function pong(width, height, decodedWidth=width, decodedHeight=height) {
    Object.assign(scope.video, { videoWidth: decodedWidth, videoHeight: decodedHeight });
    scope.displayPong({ displayProtocol: 1, display: { virtual: true, adaptive: true, width, height } });
    tick();
  }
  const requests = () => events.filter(e => e.type === 'display');
  return { scope, pong, tick, requests,
    choose(value) { scope.requestDisplay(value); const e = requests().at(-1);
      scope.displayAck({ ...e, type:'displayAck', stage:'applied' }); },
    queuedRotation(type) {scope.screen.orientation.type=type;listeners.rotate();},
    hidden(value) {scope.document.hidden=value;listeners.visibilitychange?.();},
    rotate(type) { scope.screen.orientation.type=type; listeners.rotate();tick(); } };
}

const originalClick=html.split('\n').find(line=>line.startsWith("document.getElementById('originalDesktop').onclick="));
assert.ok(originalClick,'Original desktop shortcut must be wired.');
for (const mode of ['active','selecting','desktop','pending-frame','unknown','headless']) {
  const {scope,requests}=client('portrait-primary');
  const w=scope.window, el=id=>scope.document.getElementById(id);
  if(mode==='headless')scope.displayPong({displayProtocol:1,display:{virtual:true,adaptive:true,width:800,height:600}});
  else if(mode!=='unknown')scope.displayPong({displayProtocol:1,display:{virtual:false,width:1024,height:768}});
  let ended=0,recovered=0,changing=mode==='pending-frame';
  w.diannowWindowActive=mode==='active'||mode==='headless';
  w.diannowWindowSelecting=()=>mode==='selecting'&&!ended;
  w.diannowViewChanging=()=>changing;
  w.diannowReturnToDesktop=()=>{ended++;w.diannowWindowActive=false;changing=true;};
  w.diannowRetryDesktopFrame=()=>recovered++;
  vm.runInContext(originalClick,scope);
  el('displayMode').value='extend4k';
  el('originalDesktop').onclick();
  assert.equal(ended,['active','selecting','headless'].includes(mode)?1:0,mode);
  assert.equal(recovered,['desktop','unknown'].includes(mode)?1:0,mode);
  if(changing)el('originalDesktop').onclick();
  assert.ok(ended<=1,'A second tap during handoff cannot restart winEnd.');
  assert.equal(requests().length,0,'Returning from '+mode+' should not reconfigure Windows.');
}
{
  const {scope,requests}=client('portrait-primary');
  scope.displayPong({displayProtocol:1,display:{virtual:true,mirrored:true,width:1280,height:720}});
  vm.runInContext(originalClick,scope);
  const back=scope.document.getElementById('originalDesktop');
  back.onclick();back.onclick();
  assert.equal(requests().length,1,'A real display change should be sent exactly once.');
  assert.equal(requests()[0].mode,'original');
  assert.equal(scope.displayPending.event.requestId,requests()[0].requestId);
}
const left=client('landscape-primary'), right=client('portrait-primary');
left.choose('adaptive');left.pong(2560,1440);
assert.equal(left.requests()[0].resolution,'fit1440l');
right.choose('adaptive4k');right.pong(2160,3840);
for (let i=0;i<4;i++) {left.pong(2160,3840);right.pong(2160,3840);}
assert.deepEqual([left.requests().length,right.requests().length],[1,1],
  'The other device selected a portrait display. Passive host reports must never restart it.');
right.rotate('landscape-primary');
assert.equal(right.requests().at(-1).resolution,'fit2160l');
right.pong(3840,2160);left.pong(3840,2160);
right.rotate('landscape-primary');
assert.equal(right.requests().length,2,'Duplicate orientation notifications must be idempotent.');
right.rotate('portrait-primary');
const moving=right.requests().at(-1);
right.scope.displayAck({...moving,type:'displayAck',stage:'applied'});
right.pong(2160,3840,3840,2160);
assert.ok(right.scope.displayPending,'A host ACK and old-size frame cannot confirm the new display.');
right.rotate('landscape-primary');
right.pong(2160,3840);
assert.equal(right.requests().at(-1).resolution,'fit2160l','Preserve rotation during an in-flight display change.');
const active=right.requests().at(-1);
right.scope.displayAck({...active,type:'displayAck',stage:'applied',error:'Windows refused display mode'});
right.pong(2160,3840);
assert.match(right.scope.displayError,/Windows refused display mode/);
const passive=client('portrait-primary');
passive.pong(3840,2160);passive.rotate('landscape-primary');passive.rotate('portrait-primary');
assert.equal(passive.requests().length,0,'An observer who did not opt in cannot change the display.');
left.scope.connected=false;left.rotate('portrait-primary');
assert.equal(left.requests().length,1);
left.scope.connected=true;left.pong(3840,2160);
assert.equal(left.requests().length,1,'A stale orientation change while disconnected must not seize the screen on reconnect.');
left.queuedRotation('landscape-primary');left.scope.connected=false;
left.scope.resetDisplayConnection();left.scope.pc={};left.scope.connected=true;left.tick();left.pong(2160,3840);
assert.equal(left.requests().length,1,'A pending debounce from the prior peer cannot run after a quick reconnect.');
left.queuedRotation('portrait-primary');left.hidden(true);left.hidden(false);left.tick();left.pong(3840,2160);
assert.equal(left.requests().length,1,'Hiding and showing within the debounce window cannot replay a stale rotation.');
for (const [requested,w,h] of [['adaptive',1280,720],['adaptive4k',4096,2160]]) {
  const exact=client('landscape-primary');exact.scope.requestDisplay(requested);
  exact.pong(w,h);
  assert.ok(exact.scope.displayPending,'A different Windows size plus an old frame cannot confirm '+requested);
  assert.notEqual(exact.scope.actualDisplay,requested,'A custom virtual desktop must display its actual size.');
  assert.match(exact.scope.document.getElementById('mirrorInfo').textContent,new RegExp(w+' × '+h));
  exact.pong(requested==='adaptive'?2560:3840,requested==='adaptive'?1440:2160,w,h);
  assert.ok(exact.scope.displayPending,'Even with the correct source, an old decoded frame cannot confirm the switch.');
  exact.pong(requested==='adaptive'?2560:3840,requested==='adaptive'?1440:2160);
  assert.equal(exact.scope.displayPending,null);
}
const legacy=client('landscape-primary');
{
  const view=client('portrait-primary');
  const selector=view.scope.document.getElementById('displayMode');
  const extStarts=[];
  let extEnds=0,extActive=null,extQuality=null;
  view.scope.window.diannowExtendedActive=()=>Boolean(extActive);
  view.scope.window.diannowExtendedBusy=()=>false;
  view.scope.window.diannowExtendedScreen=()=>extActive;
  view.scope.window.diannowExtendedQuality=()=>extQuality;
  view.scope.window.diannowExtendedPendingQuality=()=>null;
  view.scope.window.diannowStartExtendedDesktop=quality=>{
    extStarts.push(quality);
    extQuality=quality==='4k'?'2160':'1440';
    extActive={id:quality==='4k'?'ext-4k':'ext-2k',label:quality==='4k'?'扩展屏 4K':'扩展屏 2K',width:quality==='4k'?3840:2560,height:quality==='4k'?2160:1440,refresh:60};
    view.scope.renderDisplay();
    return true;
  };
  view.scope.window.diannowEndExtendedDesktop=()=>{
    extEnds++;extActive=null;extQuality=null;
    view.scope.renderDisplay();
    return true;
  };
  selector.value='extend2k';view.scope.chooseDisplayMode();
  assert.deepEqual(extStarts,['2k'],'extend2k dropdown must delegate to per-session extended flow');
  assert.equal(view.requests().length,0,'extend2k must never send a global fit display request');
  assert.equal(selector.value,'extend2k');
  assert.equal(selector.disabled,false);
  selector.value='extend4k';view.scope.chooseDisplayMode();
  assert.deepEqual(extStarts,['2k','4k'],'switching extend2k -> extend4k must use per-session extended flow');
  assert.equal(view.requests().length,0,'extend4k must never send a global fit display request');
  assert.equal(selector.value,'extend4k');
  selector.value='virtual';view.scope.chooseDisplayMode();
  assert.equal(view.requests().length,0,'global display switch must be blocked while extended desktop is active');
  assert.equal(selector.value,'extend4k');
  selector.value='original';view.scope.chooseDisplayMode();
  assert.equal(extEnds,1,'selecting original while extended active must call extEnd');
  assert.equal(view.requests().length,0,'exiting extended desktop must never send a global display request');
  assert.equal(selector.value,'original');

  const noExt=client('portrait-primary');
  const noExtSelector=noExt.scope.document.getElementById('displayMode');
  noExtSelector.value='extend2k';noExt.scope.chooseDisplayMode();
  assert.equal(noExt.requests().length,0,'missing extended module must not fall back to global fit');
  assert.equal(noExtSelector.value,'original');
}
legacy.scope.displayPong({display:{virtual:true},source:{width:1280,height:720}});
assert.equal(legacy.scope.actualDisplay,'virtual','Legacy hosts without an adaptive flag keep their reported mode.');
console.log('Verified independent follow-mode devices, passive reports, rotation during a switch, persistent driver errors, and per-session extended dropdown routing.');
