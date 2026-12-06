(() => {
  'use strict';
  const labels={camera:'摄像头',speaker:'电脑扬声器'};
  let channel=null, prompt=null;
  const grants=new Map(),restoring=new Map();
  const storedKey=scope=>'diannow.accessory-grant.'+scope;
  const validGrant=value=>typeof value==='string'&&/^[0-9a-f]{64}$/.test(value);

  function remember(scope,reply,started){
    if(Number.isFinite(reply.ttl)&&reply.ttl>0)grants.set(scope,started+reply.ttl*1000);
    if(validGrant(reply.browserGrant)){
      try{localStorage.setItem(storedKey(scope),reply.browserGrant);}catch{}
    }
  }
  function remembered(scope){
    if(!window.diannowCanRememberAccessory?.())return null;
    try{
      const value=localStorage.getItem(storedKey(scope));
      return validGrant(value)?value:null;
    }catch{return null;}
  }
  function restore(scope,current,token){
    const existing=restoring.get(scope);
    if(existing)return existing;
    const started=performance.now();
    const request=window.diannowWindowTools.request('accessoryUnlock',{scope,browserGrant:token}).then(reply=>{
      if(window.diannowAppChannel?.()!==current||current.readyState!=='open')return false;
      if(reply?.ok===true){remember(scope,reply,started);return true;}
      if(reply?.discardGrant===true){
        try{if(localStorage.getItem(storedKey(scope))===token)localStorage.removeItem(storedKey(scope));}catch{}
        return prompt?(prompt.scope===scope?prompt.result:false):ask(scope,current);
      }
      return false;
    }).catch(()=>{
      if(window.diannowAppChannel?.()===current)window.diannowNotice?.('授权暂未确认，请重试。');
      return false;
    }).finally(()=>{if(restoring.get(scope)===request)restoring.delete(scope);});
    restoring.set(scope,request);
    return request;
  }

  function reset(){
    if(channel)channel.removeEventListener('close',reset);
    channel=null;
    grants.clear();restoring.clear();
    prompt?.finish(false);
  }
  window.addEventListener('pagehide',reset);

  function ask(scope,current){
    const dialog=document.createElement('dialog');
    dialog.id='accessoryPasswordDialog';
    dialog.setAttribute('aria-labelledby','accessoryPasswordTitle');
    const form=document.createElement('form');
    form.autocomplete='off';
    const title=document.createElement('h2');
    title.id='accessoryPasswordTitle';title.textContent='解锁'+labels[scope];
    const label=document.createElement('label');
    label.htmlFor='accessoryPasswordInput';label.textContent=labels[scope]+'密码';
    const input=document.createElement('input');
    input.id=label.htmlFor;input.type='password';input.required=true;input.autocomplete='off';
    input.autocapitalize='none';input.spellcheck=false;input.enterKeyHint='go';input.autofocus=true;
    const status=document.createElement('p');
    status.setAttribute('role','status');
    const buttons=document.createElement('div');
    const cancel=document.createElement('button'),unlock=document.createElement('button');
    cancel.type='button';cancel.textContent='取消';unlock.type='submit';unlock.textContent='解锁';
    buttons.append(cancel,unlock);form.append(title,label,input,status,buttons);dialog.append(form);
    for(const event of ['keydown','keyup','keypress'])dialog.addEventListener(event,e=>e.stopPropagation());

    let settle;
    const result=new Promise(resolve=>{settle=resolve;});
    const attempt={scope,result,finish};
    prompt=attempt;
    function finish(ok){
      if(prompt!==attempt)return;
      prompt=null;input.value='';
      if(dialog.open)dialog.close();
      dialog.remove();settle(ok);
    }
    cancel.onclick=()=>finish(false);
    dialog.oncancel=e=>{e.preventDefault();finish(false);};
    dialog.onclose=()=>finish(false);
    form.onsubmit=async e=>{
      e.preventDefault();
      if(unlock.disabled||!input.value)return;
      if(window.diannowAppChannel?.()!==current||current.readyState!=='open'){finish(false);return;}
      unlock.disabled=input.disabled=true;status.textContent='正在验证…';
      const started=performance.now();
      try{
        const request=window.diannowWindowTools.request('accessoryUnlock',{scope,password:input.value});
        input.value='';
        const reply=await request;
        if(prompt!==attempt)return;
        if(window.diannowAppChannel?.()!==current||current.readyState!=='open'){finish(false);return;}
        if(reply?.ok!==true||reply.scope&&reply.scope!==scope)throw Error('验证未通过，请重试。');
        remember(scope,reply,started);
        finish(true);
      }catch(error){
        if(prompt!==attempt)return;
        input.value='';
        if(window.diannowAppChannel?.()!==current||current.readyState!=='open'){finish(false);return;}
        status.textContent=error.message||'验证未通过，请重试。';
        unlock.disabled=input.disabled=false;input.focus();
      }
    };
    document.body.append(dialog);
    try{dialog.showModal();input.focus({preventScroll:true});}
    catch{finish(false);}
    return result;
  }

  window.diannowInvalidateAccessory=scope=>grants.delete(scope);
  window.diannowUnlockAccessory=async scope=>{
    if(!Object.hasOwn(labels,scope))return false;
    const current=window.diannowAppChannel?.();
    if(current!==channel)reset();
    if(current?.readyState!=='open')return false;
    if(!channel){channel=current;channel.addEventListener('close',reset,{once:true});}
    if(typeof window.diannowAccessoryProtectionActive!=='function')return false;
    if(!window.diannowAccessoryProtectionActive())return true;
    if(!window.diannowWindowTools?.request)return false;
    if(grants.get(scope)>performance.now())return true;
    if(prompt)return prompt.scope===scope?prompt.result:false;
    const saved=remembered(scope);
    return saved?restore(scope,current,saved):ask(scope,current);
  };
})();
