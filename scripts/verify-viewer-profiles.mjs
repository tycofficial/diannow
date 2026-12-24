import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

const html=readFileSync(process.argv[2]||'wifi/index.html','utf8');
function section(start,end){
  const i=html.indexOf(start),j=html.indexOf(end,i);
  assert(i>=0&&j>i,start);
  return html.slice(i,j);
}
for(const [id,values] of [['quality',['1440','2160']],['framerate',['120','60']]]){
  const options=section('<select id="'+id+'">','</select>');
  assert.deepEqual([...options.matchAll(/<option value="([^"]+)"/g)].map(m=>m[1]),values);
  assert(options.includes('value="'+values[0]+'" selected'));
}
assert(!html.includes('recordQuality('));
assert.equal(html.match(/preferences:\{display:desiredDisplay,\.\.\.desktopProfile\(\)/g)?.length,2,
  'The primary offer and standby route must use the same profile');
const setup=section("qualitySelect.value='1440';fpsSelect.value='120';","window.addEventListener('diannow-network-change'")+
  section('function desktopProfile()','function formatMs(');
for(const [old,oldFps,next,fps] of [[null,null,'1440',120],['auto','30','1440',120],['480','30','1440',120],
  ['720','60','1440',60],['1080','120','1440',120],['2160','60','2160',60]]){
  const prefs=new Map([['diannow.wifi.quality',old],['diannow.wifi.fps',oldFps]]);
  const sent=[],label={};
  const env={window:new EventTarget(),quietDesktopProfile:{},sourceHeight:1080,sourceWidth:1920,sourceRefresh:60,mirrorFitChoice:'',
    document:{getElementById:()=>label},displayPending:null,actualDisplay:'original',adaptiveMode:()=>false,
    qualitySelect:{parentElement:{}},fpsSelect:{parentElement:{}},send:event=>sent.push(event),
    sessionStorage:{getItem:key=>prefs.get(key),setItem:(key,value)=>prefs.set(key,value)}};
  vm.runInNewContext(setup,env);
  assert.equal(env.desktopProfile().quality,next);
  assert.equal(env.desktopProfile().fps,fps);
  if(old)assert.equal(prefs.get('diannow.wifi.quality'),next);
  if(oldFps)assert.equal(prefs.get('diannow.wifi.fps'),String(fps));
  assert.equal(sent.length,0,'Loading or migrating does not issue a display change');
  env.qualitySelect.value='2160';env.qualitySelect.onchange();
  env.fpsSelect.value='120';env.fpsSelect.onchange();
  assert.deepEqual({...sent.at(-1)},{type:'settings',quality:'2160',fps:120,fixedProfile:true});
  assert.match(label.textContent,/4K · 120 fps.*1920 × 1080 · 60 Hz.*浏览器/);
  assert.equal(prefs.get('diannow.wifi.fps'),'120');
  assert.equal(prefs.get('diannow.wifi.quality'),'2160');
}
const display=section('const goal=wantsWindowVideo()', 'statsEl.textContent=routeDescription');
function rate(sample,app=false){
  const env={presentation:sample,wantsWindowVideo:()=>app,desktopProfile:()=>({fps:120}),
    window:{diannowWindowTargetFps:()=>60}};
  return vm.runInNewContext(display+'rateLabel',env);
}
assert.equal(rate({source:1,fps:53.64}),'目标 120 fps · 实显 53.6 fps');
assert.equal(rate({source:1,fps:0},true),'目标 60 fps · 实显 0.0 fps');
assert.doesNotMatch(rate({source:2,fps:49}),/49/,'Playback estimates cannot be labelled as measured display FPS');
assert.match(html,/frameWidth:.*presentedWidth/);
assert.match(html,/frameHeight:.*presentedHeight/);
assert.match(html,/videoGapP95Ms:presentation\.source===1/);
console.log('Verified paired viewer profiles, legacy migration, fixed 2K/4K offers and source-independent rVFC labels.');
