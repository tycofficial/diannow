import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';

const {chromium,webkit}=await import(process.env.PLAYWRIGHT_MODULE||'playwright');
const browser=await (process.argv.includes('--webkit')?webkit.launch():chromium.launch(
  process.env.CHROME_PATH?{executablePath:process.env.CHROME_PATH}:{}));
const read=name=>readFileSync(new URL('../'+name,import.meta.url),'utf8');
const pageSource=read('wifi/index.html');
const markup=pageSource.replace(/<script\b[^>]*>[\s\S]*?<\/script>|<link\b[^>]*>/gi,'');
const keyboard=pageSource.slice(pageSource.indexOf('const oskPanel='),pageSource.indexOf('const typingMode='));
try{
  for(const [kind,w,h] of [['phone',390,844],['iPad',820,1180]]){
    const page=await browser.newPage({viewport:{width:w,height:h},offline:true,hasTouch:true,isMobile:true});
    const errors=[];
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',route=>route.abort());
    await page.setContent(markup);
    await page.addStyleTag({content:read('wifi/glass.css')});
    await page.evaluate(clientKind=>{
      const bus=Object.assign(new EventTarget(),{readyState:'open',send(){}});
      Object.assign(window,{diannowMode:{clientKind},diannowAppChannel:()=>bus,
        diannowSharedWindow:()=>true,diannowInputHealth:{ready:()=>true},
        diannowSetWindowView:active=>{window.diannowWindowActive=active;}});
      const video=document.getElementById('screen');
      Object.defineProperties(video,{videoWidth:{value:2560},videoHeight:{value:1440}});
      video.requestVideoFrameCallback=fn=>{window.nextFrame=fn;return 1;};
      video.cancelVideoFrameCallback=()=>{};
    },kind);
    await page.addScriptTag({content:"const typing=document.getElementById('typing');"+keyboard});
    // Scope media APIs to fakes. No native permission or device is accessed.
    await page.addScriptTag({content:`(()=>{
      const pc=new EventTarget(),connected=true,microphoneSender={async replaceTrack(){}};
      let microphoneGeneration=0,microphoneStream=null,microphoneBusy=false;
      const stopMicrophoneTracks=()=>{},send=()=>true;
      const notes=globalThis.micNotes=[],calls=globalThis.micRequests=[];
      const window={isSecureContext:true,diannowNotice:message=>notes.push(message)};
      const navigator={mediaDevices:{getUserMedia:async()=>{
        calls.push(globalThis.navigator.userActivation.isActive);
        if(calls.length===1)throw new DOMException('mock refusal','NotAllowedError');
        const input=Object.assign(new EventTarget(),{readyState:'live'});
        return {getAudioTracks:()=>[input]};
      }}};
      ${read('scripts/paired-wifi/viewer-microphone.js')}
    })();`});
    await page.addScriptTag({content:read('wifi/glass.js')});
    await page.evaluate(()=>{
      window.diannowWindowTools.request=async type=>type==='winList'?{items:[{name:'Test',key:'mock'}]}:
        {window:'mock',name:'Test',video:'shared',size:[2560,1440],monitor:'virtual'};
    });
    await page.addScriptTag({content:read('wifi/window-scene.js')});
    const click=id=>page.locator('#'+id).evaluate(el=>el.click());
    const settle=()=>page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve()))));
    const mic=page.locator('#microphone');
    await mic.tap();await settle();
    assert.equal(await mic.getAttribute('data-state'),'denied');
    assert.match(await page.evaluate(()=>window.micNotes[0]),/重试/);
    await mic.tap();await settle();
    assert.equal(await mic.getAttribute('data-state'),'sending');
    assert.deepEqual(await page.evaluate(()=>window.micRequests),[true,true]);
    await mic.tap();await settle();assert.equal(await mic.getAttribute('data-state'),'off');
    for(const native of [false,true]){
      if(native){
        await click('windowWorkspace');
        await click('windowFull'); // Exercise the deliberately docked keyboard controls.
        await page.locator('.window-option').first().evaluate(el=>el.click());
        await page.evaluate(()=>window.nextFrame(performance.now(),{width:2560,height:1440}));
      }
      assert.equal(await page.locator('#glassScreen').getAttribute('data-media-fit'),'contain');
      await page.evaluate(()=>window.diannowMediaLayout.setFit('cover'));
      await click('webKeyboard');
      for(const [width,height] of [[w,h],[h,w]]){
        await page.setViewportSize({width,height});await settle();
        const s=await page.evaluate(()=>{
          const get=id=>document.getElementById(id);
          const rect=el=>el.getBoundingClientRect();
          const box=rect(get('glassScreen')),layout=window.diannowMediaLayout;
          const frame=layout.rect(box,2560,1440);
          return {box,frame,pane:rect(get('glassPane')),keyboard:rect(get('oskPanel')),pad:rect(get('trackpad')),
            paper:rect(document.querySelector('.window-paper')),fit:getComputedStyle(get('screen')).objectFit};
        });
        assert(s.box.height>0&&s.box.bottom<=s.pane.top+1&&s.pane.bottom<=height+1,JSON.stringify(s));
        assert(s.pad.height>20&&s.keyboard.height>20&&s.keyboard.bottom<=s.pane.bottom+1);
        assert.equal(s.fit,'contain');
        assert(s.frame.left>=s.box.left-1&&s.frame.top>=s.box.top-1&&
          s.frame.left+s.frame.width<=s.box.right+1&&s.frame.top+s.frame.height<=s.box.bottom+1);
        assert(Math.abs(s.frame.width/s.frame.height-16/9)<1e-5);
        if(native)for(const field of ['left','top','width','height'])assert(Math.abs(s.frame[field]-s.paper[field])<1,field);
      }
      await click('webKeyboard');await settle();
      assert.equal(await page.locator('#glassScreen').getAttribute('data-media-fit'),'contain');
      await click('screenTrackpad');await settle();
      assert.equal(await page.locator('#glassScreen').getAttribute('data-media-fit'),native||kind==='phone'?'cover':'contain');
      await page.evaluate(()=>window.diannowMediaLayout.setFit('contain'));
    }
    assert.deepEqual(errors,[]);await page.close();
  }
  console.log('Verified microphone gesture activation and retry, and full desktop / window fit with keyboard and trackpad in both phone and iPad orientations.');
}finally{await browser.close();}
