function finishTyping(){
 const job=pendingTyping;
 if(!job)return;
 clearTimeout(job.timer);clearTimeout(job.poll);
 pendingTyping=null;
 sendTyping.disabled=false;sendTyping.textContent='发送';typing.readOnly=false;typingMode.disabled=false;
}

function interruptTyping(message){
 if(!pendingTyping)return;
 const job=pendingTyping;
 typing.value=job.text.slice(job.confirmed);manualDraft=typing.value;
 finishTyping();
 if(message)notice(message);
}

function discardPreviousInput(){
 interruptTyping();
 resetInputQueue();motionQueue?.reset();pendingMove=null;pendingWheel=null;
 if(stateChannel?.readyState==='open')writeInput(stateChannel,{type:'dropPendingInput'});
 else if(control?.readyState==='open'&&control.bufferedAmount<2048)writeInput(control,{type:'dropPendingInput'});
}

function typingTarget(){
 return window.diannowWindowActive?(window.diannowWindowTypingTarget?.()||undefined):null;
}

function setTypingDeadline(job){
 clearTimeout(job.timer);
 job.timer=setTimeout(()=>{
  if(pendingTyping===job)interruptTyping('部分文字未收到回执。剩余草稿已保留，请核对 Windows 后再发送');
 },8000);
}

function typingAck(value){
 const job=pendingTyping;
 const part=job?.parts.find(part=>part.id===value.id);
 if(!part||part.acknowledged)return;
 part.acknowledged=true;part.error=value.error;job.failed||=Boolean(value.error);
 const previous=job.confirmed;
 while(job.parts[0]?.acknowledged){
  const first=job.parts.shift();
  if(first.error){interruptTyping('文字发送中断，已保留未确认的部分。请核对 Windows 后再发送');return;}
  job.confirmed=first.end;
 }
 sendTyping.textContent='已确认 '+Math.floor(100*job.confirmed/job.text.length)+'%';
 if(job.confirmed===job.text.length){
  typing.value='';manualDraft='';finishTyping();notice('已发送');return;
 }
 if(job.confirmed!==previous)setTypingDeadline(job);
 sendTypingParts();
}

function sendTypingParts(){
 const job=pendingTyping;
 if(!job)return;
 clearTimeout(job.poll);
 if(!connected||pc!==job.peer||control!==job.channel||typingTarget()!==job.target||control?.readyState!=='open'){
  interruptTyping('连接或输入位置已变化，剩余草稿已保留');return;
 }
 if(job.failed)return;
 while(job.sent<job.text.length&&job.parts.length<job.credit){
  if(control.bufferedAmount>4096||reliableInputs.length){
   job.poll=setTimeout(sendTypingParts,30);return;
  }
  let end=Math.min(job.sent+job.chunkSize,job.text.length);
  if(end<job.text.length){
   const high=job.text.charCodeAt(end-1),low=job.text.charCodeAt(end);
   const surrogate=high>=0xd800&&high<=0xdbff&&low>=0xdc00&&low<=0xdfff;
   if(surrogate||(high===13&&low===10))end--;
  }
  const id=++inputId;
  const event={type:'text',text:job.text.slice(job.sent,end),id};
  if(job.draft)Object.assign(event,{draft:job.draft,offset:job.sent,final:end===job.text.length});
  job.parts.push({id,end});
  if(!send(event)){interruptTyping('文字未能发出。剩余草稿已保留，请核对 Windows 后再发送');return;}
  job.sent=end;
 }
}

function submitTyping(){
 if(typingMode.value!=='draft'||pendingTyping)return;
 if(composing){notice('请先结束语音输入或选词');return;}
 const value=typing.value;
 if(!value)return;
 if(value.length>4096){notice('内容超过 4096 字，请分次发送');return;}
 const target=typingTarget();
 if(!connected||!inputHealth.ready(control)||target===undefined){
  notice('等待 Windows 操作通道就绪，草稿已保留');return;
 }
 const stream=backendFeatures.includes('textStreaming');
 pendingTyping={
  text:value,confirmed:0,sent:0,parts:[],draft:stream?++inputId:null,
  credit:stream?(target===null?4:3):1,chunkSize:stream?512:192,
  peer:pc,channel:control,target,failed:false,timer:null,poll:null,
 };
 sendTyping.disabled=true;sendTyping.textContent='正在发送…';typing.readOnly=true;typingMode.disabled=true;
 setTypingDeadline(pendingTyping);
 sendTypingParts();
}

sendTyping.onclick=submitTyping;
typingMode.value='draft';
updateTypingMode();

function sendLiveTyping(value){
 if(!value)return;
 if(value.length<=192&&text(value)){typing.value='';return;}
 typing.value=value;manualDraft=value;typingMode.value='draft';updateTypingMode();
 notice('文字已保留为草稿，可点发送分段传输');
}
