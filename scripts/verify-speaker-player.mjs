import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';

// Run with Playwright and its Chromium installed. Optional executable for system Chrome.
const {chromium}=await import(process.env.PLAYWRIGHT_MODULE||'playwright');
const browser=await chromium.launch({
  ...(process.env.CHROME_PATH&&{executablePath:process.env.CHROME_PATH}),
  args:['--use-fake-device-for-media-stream','--use-fake-ui-for-media-stream']
});
try{
  const page=await browser.newPage({viewport:{width:320,height:640}});
  page.setDefaultTimeout(5000);
  const errors=[];
  page.on('pageerror',error=>errors.push(error.message));
  await page.route('http://localhost/speaker-test',route=>route.fulfill({
    contentType:'text/html',
    body:'<meta charset="utf-8"><body class="glass-desktop"><div id="workspaceTools"></div><main class="glass-pane"></main>'
  }));
  await page.goto('http://localhost/speaker-test');
  await page.addStyleTag({path:fileURLToPath(new URL('../wifi/glass.css',import.meta.url))});
  await page.evaluate(async()=>{
    window.diannowWindowTools={
      modal(title){
        const dialog=document.createElement('dialog');
        dialog.className='glass-dialog';dialog.setAttribute('aria-label',title);
        document.querySelector('main').append(dialog);return dialog;
      },
      decorate(){},openDialog(panel){panel.show();}
    };
    const local=new RTCPeerConnection({iceServers:[]}),remote=new RTCPeerConnection({iceServers:[]});
    window.diannowAccessoryPeer=()=>local;
    const seed=local.createDataChannel('negotiate');
    function gathered(pc){
      if(pc.iceGatheringState==='complete')return;
      return new Promise(resolve=>pc.addEventListener('icegatheringstatechange',()=>{
        if(pc.iceGatheringState==='complete')resolve();
      }));
    }
    window.host={channels:0,closed:0,uploads:0,bytes:0,commands:[],legacy:false};
    remote.ondatachannel=({channel})=>{
      if(channel.label!== 'diannow-speaker-v1')return;
      const h=window.host;
      h.channels++;channel.binaryType='arraybuffer';channel.onclose=()=>h.closed++;
      h.disconnect=()=>channel.close();
      let position=0,state='playing',gain=1;
      const send=(type,data={})=>channel.send(JSON.stringify({type,...data}));
      const report=(extra={})=>send('playerState',{position,state,duration:95,volume:gain,canReplay:true,...extra});
      h.report=report;
      h.end=()=>{state='ended';position=95;report();send('played');};
      channel.onmessage=({data})=>{
        if(typeof data!=='string'){h.bytes+=data.byteLength;return;}
        const m=JSON.parse(data);
        h.commands.push(m);
        switch(m.type){
          case 'playAudio':
            h.uploads++;gain=m.volume;state='ready';position=0;
            send('ready',h.legacy?{}:{player:true});break;
          case 'finish':
            state='playing';send('playing');if(!h.legacy)report();break;
          case 'pause':state='paused';report();break;
          case 'resume':state='playing';report();break;
          case 'replay':position=0;state='playing';report();break;
          case 'stop':state='stopped';position=0;report();break;
          case 'seek':position=m.position;report();break;
          case 'volume':gain=m.volume;report();break;
        }
      };
    };
    const open=new Promise(resolve=>seed.onopen=resolve);
    await local.setLocalDescription(await local.createOffer());await gathered(local);
    await remote.setRemoteDescription(local.localDescription);
    await remote.setLocalDescription(await remote.createAnswer());await gathered(remote);
    await local.setRemoteDescription(remote.localDescription);await open;
  });
  await page.addScriptTag({path:fileURLToPath(new URL('../wifi/speaker.js',import.meta.url))});
  const button=name=>page.getByRole('button',{name,exact:true});
  await button('发送音频').click();
  const choose=async(name,bytes,mimeType)=>{
    await page.locator('input[type=file]').setInputFiles({name,mimeType,buffer:Buffer.alloc(bytes)});
  };
  const state=async(label)=>page.waitForFunction(label=>document.querySelector('.speaker-now span').textContent===label,label);
  const waitCommand=async(type,field,value)=>page.waitForFunction(([type,field,value])=>
    window.host.commands.some(m=>m.type===type&&m[field]===value),[type,field,value]);
  await choose('first.wav',70000,'audio/wav');
  await button('发送并播放').click();await state('正在播放');
  assert.deepEqual(await page.evaluate(()=>[host.uploads,host.channels,host.bytes]),[1,1,70000]);
  assert.equal(await page.getByLabel('电脑播放进度').getAttribute('aria-valuetext'),'0:00 / 1:35');
  await button('暂停').click();await state('已暂停');
  await button('播放').click();await state('正在播放');
  await page.getByLabel('电脑播放进度').fill('31.5');await waitCommand('seek','position',31.5);
  const volume=page.getByLabel('电脑播放音量');
  await volume.fill('31');await waitCommand('volume','volume',0.31);
  await page.evaluate(()=>host.report({duration:null}));
  await page.waitForFunction(()=>document.querySelector('[aria-label=电脑播放进度]').disabled);
  await page.evaluate(()=>host.end());await state('播放完毕');
  await button('重播').click();await state('正在播放');
  await button('停止').click();await state('已停止');
  await button('重播').click();await state('正在播放');
  assert.deepEqual(await page.evaluate(()=>[host.channels,host.uploads,host.bytes]),[1,1,70000]);
  await choose('second.mov',191,'video/quicktime');
  await button('发送并播放').click();
  await page.waitForFunction(()=>document.querySelector('.speaker-now strong').textContent==='second.mov');await state('正在播放');
  assert.deepEqual(await page.evaluate(()=>[host.channels,host.uploads,host.bytes,host.commands.filter(c=>c.type==='playAudio').at(-1).volume]),[1,2,70191,0.31]);
  const overflow=await page.locator('.speaker-player').evaluate(e=>e.scrollWidth>e.clientWidth);
  assert.equal(overflow,false,'player fits the narrow viewport');
  // Browser-generated audio can replace the current media on the same open channel.
  await button('网页录音').click();
  await page.waitForFunction(()=>document.querySelector('[role=status]').textContent.startsWith('正在录音'));
  await page.waitForFunction(()=>document.querySelector('[role=status]').textContent==='正在录音 · 0:02');
  await button('停止录音').click();
  await page.waitForFunction(()=>document.querySelector('button[aria-pressed]').getAttribute('aria-pressed')==='false');
  assert.match(await page.getByRole('status').innerText(),/录音已完成/);
  await button('发送并播放').click();
  await page.waitForFunction(()=>document.querySelector('.speaker-now strong').textContent==='网页录音');
  assert.deepEqual(await page.evaluate(()=>[host.channels,host.uploads,host.bytes>70191]),[1,3,true]);
  // A disconnect must expose the local selection for retry, including with a legacy host.
  await page.evaluate(()=>{host.legacy=true;host.disconnect();});
  await page.waitForFunction(()=>document.querySelector('.speaker-player').hidden);
  assert.equal(await button('发送并播放').isEnabled(),true);
  await choose('legacy.wav',223,'audio/wav');await button('发送并播放').click();
  await button('停止电脑播放').waitFor();assert.equal(await page.locator('.speaker-player').isVisible(),false);
  await page.evaluate(()=>host.end());
  await page.waitForFunction(()=>host.closed===2);
  assert.equal(await button('发送并播放').isEnabled(),true);
  assert.deepEqual(errors,[]);
  console.log('Chromium loopback verified playback, pause/resume, seek, volume, retained replay, same-channel MOV and microphone recording replacement, disconnect and legacy cleanup.');
}finally{await browser.close();}
