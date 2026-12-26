// Exercise the right rail without a browser, a native window or a host.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

const scene=readFileSync(new URL('../wifi/window-scene.js',import.meta.url),'utf8');
function section(begin,end){
  const i=scene.indexOf(begin),j=scene.indexOf(end,i+begin.length);
  assert(i>=0&&j>i);
  return scene.slice(i,j);
}
const code=section('  const fontLabel=',"  const fitLabel=")+
  section('  function defaultTextZoom()', '  function fitSignature(');

function fixture(kind,width,saved){
  const buttons={},bar=['channelsMode','pointerMode'],events={},observed=[];
  function make(tag,cls,text){
    return {tag,cls,textContent:text,options:[],attrs:{},
      append(child){this.options.push(child);if(child.id)buttons[child.id]=child;},
      setAttribute(name,value){this.attrs[name]=String(value);},
      click(){if(!this.disabled)this.onclick?.();}};
  }
  const state={window:{diannowMode:{clientKind:kind},screen:{width},
    addEventListener:(name,fn)=>{events[name]=fn;}},
    localStorage:{getItem:()=>saved,setItem:(_key,value)=>{saved=value;}},
    $:key=>{assert.equal(key,'pointerMode');return {before:(picker,group)=>{
      buttons[picker.id]=picker;bar.splice(1,0,picker.id,group.cls);
    }};},
    button:{click:()=>observed.push('select')},make,ui:{decorate(){},closePanel(){}},
    native:true,token:'live',selecting:false,lastFullViewportPixels:{},correctedFit:{},
    requestFit:()=>observed.push('fit')};
  vm.runInNewContext(code,state);
  assert.deepEqual(bar,['channelsMode','quickWindowPicker','window-scale-group','pointerMode']);
  return {buttons,bar,events,observed,state,get saved(){return saved;}};
}

const laptop=fixture('desktop',1440);
const {quickWindowPicker,windowTextAuto,windowTextPlus,windowTextMinus,windowTextScale}=laptop.buttons;
assert.equal(windowTextAuto.textContent,'135%');
quickWindowPicker.click();
assert.deepEqual(laptop.observed,['select']);
windowTextPlus.click();
assert.equal(laptop.saved,'150');
assert.equal(windowTextScale.value,'150');
assert.equal(windowTextAuto.textContent,'150%');
assert.deepEqual(laptop.observed,['select','fit']);
assert.equal(laptop.state.lastFullViewportPixels,null);
windowTextScale.value='200';windowTextScale.onchange();
assert(windowTextPlus.disabled);
windowTextMinus.click();
assert.equal(windowTextAuto.textContent,'175%');
windowTextAuto.click();
assert.equal(laptop.saved,'auto');
assert.equal(windowTextAuto.textContent,'135%');
laptop.state.window.screen.width=2240;laptop.events.resize();
assert.equal(windowTextAuto.textContent,'110%');
windowTextPlus.click();
assert.equal(laptop.saved,'115');
windowTextAuto.click();windowTextMinus.click();
assert.equal(laptop.saved,'100');
assert(windowTextMinus.disabled);
for(const kind of ['phone','iPad']){
  const view=fixture(kind,768,'125');
  assert.equal(view.buttons.windowTextAuto.textContent,'125%');
  view.buttons.windowTextAuto.click();
  assert.equal(view.buttons.windowTextAuto.textContent,'100%');
  assert(view.buttons.windowTextMinus.disabled);
  view.state.native=false;view.buttons.windowTextPlus.click();
  assert.equal(view.saved,'115');
  assert.deepEqual(view.observed,['fit']);
}
console.log('Window text shortcuts, device defaults, saved values and one-step adjustments passed.');
