import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {fileURLToPath} from 'node:url';
const {chromium}=await import(process.env.PLAYWRIGHT_MODULE||'playwright');
const browser=await chromium.launch(process.env.CHROME_PATH?{executablePath:process.env.CHROME_PATH}:{});
try{
  const page=await browser.newPage({viewport:{width:320,height:600}});
  page.setDefaultTimeout(5000);
  const local='https://accessory-fixture.test/';
  await page.route(local,route=>route.fulfill({contentType:'text/html',body:'<meta charset="utf-8"><body class="glass-desktop"><dialog open><button id="owner">摄像头</button></dialog></body>'}));
  await page.goto(local);
  await page.addStyleTag({path:fileURLToPath(new URL('../wifi/glass.css',import.meta.url))});
  const bind=()=>page.evaluate(()=>{
    window.newChannel=()=>Object.assign(new EventTarget(),{readyState:'open'});
    window.current=newChannel();window.locked=true;
    window.diannowAppChannel=()=>window.current;
    window.diannowAccessoryProtectionActive=()=>window.locked;
    window.commands=[];window.remoteKeys=0;window.results={};
    window.addEventListener('keydown',()=>window.remoteKeys++);
    window.diannowWindowTools={request(type,{scope,password,browserGrant}){
      commands.push({type,scope,hasPassword:typeof password==='string'&&password.length>0,
        ...(browserGrant?{hasGrant:true}:{})});
      return new Promise((resolve,reject)=>{window.reply=resolve;window.fail=reject;});
    }};
    window.clock=1000;
    Object.defineProperty(performance,'now',{value:()=>window.clock});
  });
  const bindScript=()=>page.addScriptTag({path:fileURLToPath(new URL('../wifi/accessory-lock.js',import.meta.url))});
  await bind();await bindScript();
  const dialog=page.locator('#accessoryPasswordDialog');
  const password=dialog.locator('input[type=password]');
  const begin=async(scope,key)=>page.evaluate(([scope,key])=>{
    window.diannowUnlockAccessory(scope).then(result=>window.results[key]=result);
  },[scope,key]);
  const result=async(key,expected)=>page.waitForFunction(([key,expected])=>window.results[key]===expected,[key,expected]);
  const submit=async()=>{
    await password.fill(randomUUID());
    await dialog.getByRole('button',{name:'解锁',exact:true}).click();
    assert.equal(await password.inputValue(),'');
  };
  await page.focus('#owner');await begin('camera','camera1');await dialog.waitFor();
  assert.equal(await password.evaluate(e=>document.activeElement===e),true);
  assert.equal(await page.locator('dialog[open]').count(),2);
  await begin('camera','same');await begin('speaker','other');await result('other',false);
  await password.pressSequentially('sample');assert.equal(await page.evaluate(()=>remoteKeys),0);
  await submit();
  await page.evaluate(()=>fail(Error('验证失败')));await dialog.getByText('验证失败').waitFor();
  await submit();await page.evaluate(()=>reply({ok:true,ttl:2,scope:'camera'}));
  await result('camera1',true);await result('same',true);
  assert.deepEqual(await page.evaluate(()=>commands),Array.from({length:2},()=>({type:'accessoryUnlock',scope:'camera',hasPassword:true})));
  assert.equal(await page.evaluate(()=>document.activeElement.id),'owner');
  await begin('camera','cached');await result('cached',true);
  await begin('speaker','separate');await password.press('Escape');await result('separate',false);
  await page.evaluate(()=>{clock+=2001;});
  await begin('camera','expired');await submit();
  await dialog.getByRole('button',{name:'取消'}).click();await result('expired',false);
  await page.evaluate(()=>reply({ok:true,ttl:120}));
  await begin('camera','retry');await submit();
  await page.evaluate(()=>{window.current=newChannel();reply({ok:true,ttl:120});});
  await result('retry',false);
  await begin('camera','newChannel');await submit();
  await page.evaluate(()=>reply({ok:true,ttl:120}));await result('newChannel',true);
  await page.evaluate(()=>window.dispatchEvent(new PageTransitionEvent('pagehide')));
  await begin('camera','afterReturn');await dialog.waitFor();
  await page.evaluate(()=>{current.readyState='closed';current.dispatchEvent(new Event('close'));});
  await result('afterReturn',false);
  await page.evaluate(()=>{window.locked=false;});
  await begin('camera','offline');await result('offline',false);
  await page.evaluate(()=>{window.current=newChannel();});
  await begin('speaker','legacy');await result('legacy',true);
  assert.equal(await dialog.count(),0);
  assert.equal(await page.locator('dialog[open]').count(),1);
  await page.evaluate(()=>{
    window.locked=true;window.current=newChannel();window.diannowCanRememberAccessory=()=>true;
  });
  for(const scope of ['camera','speaker']){
    await begin(scope,'first-'+scope);await submit();
    await page.evaluate(scope=>reply({ok:true,ttl:2,browserGrant:(scope==='camera'?'a':'b').repeat(64)}),scope);
    await result('first-'+scope,true);
  }
  await page.reload();
  await bind();await bindScript();
  await page.evaluate(()=>{window.diannowCanRememberAccessory=()=>true;});
  for(const scope of ['camera','speaker']){
    await begin(scope,'saved-'+scope);
    assert.equal(await dialog.count(),0);
    assert.deepEqual(await page.evaluate(()=>commands.at(-1)),{type:'accessoryUnlock',scope,hasPassword:false,hasGrant:true});
    await page.evaluate(()=>reply({ok:true,ttl:2}));
    await result('saved-'+scope,true);
  }
  await page.evaluate(()=>{window.current=newChannel();});
  await begin('camera','rotated');
  await page.evaluate(()=>reply({ok:false,discardGrant:true}));
  await dialog.waitFor();
  await dialog.getByRole('button',{name:'取消'}).click();
  await result('rotated',false);
  assert.equal(await page.evaluate(()=>localStorage.getItem('diannow.accessory-grant.camera')),null);
  assert.equal(await page.evaluate(()=>localStorage.getItem('diannow.accessory-grant.speaker')),'b'.repeat(64));
  console.log('Verified accessory focus, expiry, reconnect, browser reload without either password, and independent revoked grants.');
}finally{await browser.close();}
