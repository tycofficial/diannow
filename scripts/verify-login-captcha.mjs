import assert from 'node:assert/strict';
import {createECDH,createHash,createHmac,pbkdf2Sync,randomBytes} from 'node:crypto';
import {readFile} from 'node:fs/promises';

const {chromium,webkit}=await import(process.env.PLAYWRIGHT_MODULE||'playwright');
const useWebKit=process.argv.includes('--webkit');
const browser=useWebKit?await webkit.launch():await chromium.launch(process.env.CHROME_PATH?{executablePath:process.env.CHROME_PATH}:{});
const access=await readFile(new URL('../wifi/access.js',import.meta.url),'utf8');
const style=await readFile(new URL('../wifi/glass.css',import.meta.url),'utf8');
const host='dn24-'+randomBytes(16).toString('hex'),password=randomBytes(24).toString('hex');
const directory={host,publicKey:createECDH('prime256v1').generateKeys().toString('base64url')};
const salt=randomBytes(24),rounds=600000;
const mac=(key,value)=>createHmac('sha256',key).update(value).digest();
const client=mac(pbkdf2Sync(password,salt,rounds,32,'sha256'),'Client Key');
const stored=createHash('sha256').update(client).digest();

async function verify(captcha){
  const context=await browser.newContext({viewport:{width:320,height:600}});
  try{
    const page=await context.newPage();
    page.setDefaultTimeout(6000);
    let generation=0,refreshes=0,submissions=0,nonce,drawing,answer,expire=false,badImage=false,failRefresh=false,throttleRefresh=false;
    async function challenge(error){
      nonce=randomBytes(24).toString('base64url');
      if(captcha){
        answer=['ABCD','WXYZ','PQRS','JKLM'][generation++%4];
        drawing=await page.evaluate(code=>{
          const canvas=document.createElement('canvas');canvas.width=140;canvas.height=48;
          const g=canvas.getContext('2d');g.fillStyle='#fff';g.fillRect(0,0,140,48);
          g.font='bold 30px monospace';g.fillStyle='#000';g.fillText(code,12,35);
          return canvas.toDataURL('image/png').split(',')[1].replace(/\+/g,'-').replace(/\//g,'_').replace(/=+$/,'');
        },answer);
      }
      return {approved:false,error,incorrect:error==='invalidCredentials',challenge:{
        nonce,salt:salt.toString('base64url'),rounds,
        ...(captcha&&{captcha:{image:badImage?'broken':drawing,expiresIn:120}})
      }};
    }
    await page.exposeFunction('hostLogin',async({handle,pub,proof})=>{
      if(!proof)return challenge();
      if(proof.refresh){
        assert.deepEqual(Object.keys(proof).sort(),['nonce','refresh']);
        assert.equal(proof.nonce,nonce);refreshes++;
        if(failRefresh)throw Error('Simulated signaling interruption');
        if(throttleRefresh)return {retryAfter:1};
        return challenge();
      }
      submissions++;
      assert.equal(proof.nonce,nonce);
      if(expire){expire=false;return challenge('expiredChallenge');}
      const message=[captcha?'DIANNOW/password/2':'DIANNOW/password/1',host,handle,pub,nonce];
      if(captcha)message.push(proof.captchaAnswer);
      else assert.equal('captchaAnswer' in proof,false);
      const signature=mac(stored,message.join('|'));
      const expected=Buffer.from(client.map((v,i)=>v^signature[i])).toString('base64url');
      if(expected!==proof.proof||captcha&&proof.captchaAnswer!==answer)return challenge('invalidCredentials');
      return {approved:true};
    });
    await page.route('http://localhost/**',route=>{
      const path=new URL(route.request().url()).pathname;
      if(path==='/access.js')return route.fulfill({contentType:'application/javascript',body:access});
      if(path==='/glass.css')return route.fulfill({contentType:'text/css',body:style});
      if(path==='/host-directory.json')return route.fulfill({json:directory});
      return route.fulfill({contentType:'text/html',body:'<meta charset="utf-8"><link rel="stylesheet" href="/glass.css"><script src="/access.js"></script><body class="glass-desktop"><p id="status"></p>'});
    });
    await page.addInitScript(()=>{
      window.diannowMode={isPad:true};
      window.diannowWifi={async requestBrowser(req,kind,proof){
        const reply=await window.hostLogin({handle:req.handle,pub:req.pub,proof});
        if(!reply.approved)return reply;
        const digest=await crypto.subtle.sign('HMAC',req.key,new TextEncoder().encode('DIANNOW/2/d'));
        const handle=Array.from(new Uint8Array(digest).slice(0,16),v=>v.toString(16).padStart(2,'0')).join('');
        return {...reply,device:'d-'+handle};
      }};
    });
    await page.goto('http://localhost/');
    await page.evaluate(()=>{window.diannowAccess.get().then(device=>window.connected=!!device.handle);});
    const form=page.locator('#devicePassword'),secret=form.getByLabel('连接密码',{exact:true});
    const code=form.locator('input[name=captcha]'),submit=form.getByRole('button',{name:'连接电脑'});
    await secret.fill(password);
    if(captcha){
      const refresh=form.getByRole('button',{name:'换一张'});
      await code.fill('AB');await submit.click();assert.equal(submissions,0);
      await code.fill(answer.toLowerCase());
      failRefresh=true;await refresh.click();await form.getByText('换图失败，可以提交当前验证码或再换一张。').waitFor();
      assert.equal(await submit.isEnabled(),true);assert.equal(await code.inputValue(),answer.toLowerCase());
      failRefresh=false;throttleRefresh=true;await refresh.click();await form.getByText('请稍候再换一张，当前图片仍可提交。').waitFor();
      assert.equal(await submit.isEnabled(),true);assert.equal(await secret.inputValue(),password);
      throttleRefresh=false;
      badImage=true;await refresh.click();await form.getByText('验证码图片无效，请换一张。').waitFor();
      assert.equal(await submit.isDisabled(),true);
      badImage=false;await refresh.click();await page.waitForFunction(()=>!document.querySelector('#devicePassword button[type=submit]').disabled);
      assert.equal(await secret.inputValue(),password);assert.equal(await code.inputValue(),'');
      assert.equal(await form.evaluate(f=>f.scrollWidth<=f.clientWidth),true);
      await page.evaluate(()=>window.dispatchEvent(new PageTransitionEvent('pagehide')));
      assert.equal(await secret.inputValue(),'');await secret.fill(password);
      await code.fill('zzzz');await submit.click();
      await form.getByText('密码或验证码不正确，请重新输入。').waitFor();assert.equal(await secret.inputValue(),'');
      await secret.fill(password+'x');await code.fill(answer);await submit.click();
      await page.waitForFunction(()=>document.querySelector('#devicePassword input[name=password]')?.value==='');
      await secret.fill(password);await code.fill(answer);expire=true;await submit.click();
      await form.getByText('验证码已过期，请使用新图片重新输入。').waitFor();
      await secret.fill(password);await code.fill(answer.toLowerCase());
    }else assert.equal(await code.count(),0);
    await submit.click();await page.waitForFunction(()=>window.connected===true);
    assert.equal(await form.count(),0);
    assert.equal(refreshes,captcha?4:0);assert.equal(submissions,captcha?4:1);
  }finally{await context.close();}
}
try{
  await verify(true);await verify(false);
  console.log('Login UI passed malformed-image refresh, retry, expiry, mixed-case SCRAM /2 and legacy SCRAM /1 in '+browser.browserType().name()+'.');
}finally{await browser.close();}
