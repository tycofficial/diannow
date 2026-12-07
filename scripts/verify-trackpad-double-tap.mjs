import assert from 'node:assert/strict';
import {fileURLToPath} from 'node:url';

const {chromium,webkit}=await import(process.env.PLAYWRIGHT_MODULE||'playwright');
const useWebKit=process.argv.includes('--webkit');
const browser=useWebKit?await webkit.launch():await chromium.launch(process.env.CHROME_PATH?{executablePath:process.env.CHROME_PATH}:{});
try{
  const page=await browser.newPage({viewport:{width:960,height:1100},hasTouch:true,deviceScaleFactor:2});
  await page.setContent('<meta name="viewport" content="width=device-width,initial-scale=1"><div id="trackpad"><span id="pad-label">Label</span></div><div id="windowSurface"></div><div id="surface"></div><button id="other">Other</button>');
  await page.addScriptTag({path:fileURLToPath(new URL('../wifi/mode.js',import.meta.url))});
  const results=await page.evaluate(()=>{
    function event(target,type,at,touches,changedTouches){
      const e=new Event(type,{bubbles:true,cancelable:true});
      Object.defineProperties(e,{timeStamp:{value:at},touches:{value:touches},changedTouches:{value:changedTouches}});
      target.dispatchEvent(e);
      return e.defaultPrevented;
    }
    let pointerUps=0;
    function tap(id,at,dx=0){
      const target=document.getElementById(id);
      const start={identifier:3,clientX:25,clientY:26};
      event(target,'touchstart',at,[start],[]);
      target.dispatchEvent(new PointerEvent('pointerup',{bubbles:true,pointerType:'touch',isPrimary:true}));
      return event(target,'touchend',at+16,[],[{...start,clientX:25+dx}]);
    }
    for(const id of ['trackpad','windowSurface','surface'])document.getElementById(id).addEventListener('pointerup',()=>pointerUps++);
    const screenFirst=tap('pad-label',20),screenSecond=tap('pad-label',250);
    const slow=tap('pad-label',820);
    const drag=tap('pad-label',935,35);
    const afterDrag=tap('pad-label',1030);
    const appFirst=tap('windowSurface',1200),appSecond=tap('windowSurface',1370);
    const padFirst=tap('surface',1700),padSecond=tap('surface',1870);
    const otherFirst=tap('other',2400),otherSecond=tap('other',2500);
    let allowed=0;
    for(const id of ['trackpad','other']){
      const click=new MouseEvent('dblclick',{bubbles:true,cancelable:true});
      if(document.getElementById(id).dispatchEvent(click))allowed++;
    }
    return {screenFirst,screenSecond,slow,drag,afterDrag,appFirst,appSecond,padFirst,padSecond,otherFirst,otherSecond,allowed,pointerUps};
  });
  assert.deepEqual(results,{
    screenFirst:false,screenSecond:true,slow:false,drag:false,afterDrag:false,
    appFirst:false,appSecond:true,padFirst:false,padSecond:true,otherFirst:false,otherSecond:false,allowed:1,pointerUps:9
  });
  console.log('Double taps cannot zoom the remote touchpad or app; both pointer releases still reach the controls.');
}finally{await browser.close();}
