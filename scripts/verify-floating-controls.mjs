import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const glass=fs.readFileSync(new URL('../wifi/glass.js',import.meta.url),'utf8');
const source=glass.slice(glass.indexOf('function floatingTools('),glass.indexOf('const toggleFloating='));
const viewport={width:375,height:700,offsetLeft:0,offsetTop:0,addEventListener(){}};
let resize;
const tools=vm.runInNewContext('('+source+')',{
  ResizeObserver:class{constructor(callback){resize=callback}observe(){}},
  window:{visualViewport:viewport},
  getComputedStyle:()=>({getPropertyValue:key=>key==='--float-top'?'19px':'0px'})
});
function control(){
  const handlers={};
  return {
    offsetWidth:44,offsetHeight:44,
    style:{removeProperty(key){delete this[key]}},
    addEventListener(type,fn){handlers[type]=fn},
    setPointerCapture(id){this.id=id},
    position(){const [y,,,x]=this.style.inset.split(' ');return [parseFloat(x),parseFloat(y)]},
    fire(type,x=0,y=0,detail=1){
      let blocked=false;
      handlers[type]({button:0,isPrimary:true,pointerId:4,clientX:x,clientY:y,detail,
        stopPropagation(){},preventDefault(){},stopImmediatePropagation(){blocked=true}});
      return blocked;
    }
  };
}
const exit=control(),movie=control();
const enable=tools({getBoundingClientRect:()=>({left:0,top:0,width:viewport.width,height:viewport.height})},[exit,movie]);
enable(true);
assert.deepEqual(exit.position(),[6,19]);
assert.deepEqual(movie.position(),[325,650]);
exit.fire('pointerdown',22,32);
exit.fire('pointermove',335,665);
exit.fire('pointerup',335,665);
assert.equal(exit.id,4);
assert.equal(exit.fire('click'),true);
assert.equal(exit.fire('click',0,0,0),false,'keyboard and scripted restore stay usable');
const apart=()=>assert(exit.position().some((n,i)=>Math.abs(n-movie.position()[i])>=44));
apart();
movie.fire('pointerdown',330,663);
movie.fire('pointermove',-5,-5);
movie.fire('pointercancel');
assert.deepEqual(movie.position(),[6,19]);
assert.equal(movie.fire('click'),true);
movie.fire('pointerdown',15,31);
movie.fire('pointerup',18,33);
assert.equal(movie.fire('click'),false,'a small tap still activates');
Object.assign(viewport,{width:700,height:375});
resize();
apart();
for(const button of [movie,exit]){
  const [x,y]=button.position();
  assert(x>=6&&x<=650&&y>=19&&y<=325,'rotation keeps button reachable');
}
enable(false);
assert.equal(movie.style.inset,undefined);
assert.equal(exit.style.inset,undefined);
assert.equal(movie.fire('click'),false,'toolbar is unaffected');
console.log('Floating controls passed');
