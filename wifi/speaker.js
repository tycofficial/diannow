(() => {
  'use strict';
  const tools=window.diannowWindowTools;
  if(!tools)return;
  const CHUNK=32*1024, UNACKNOWLEDGED=768*1024, BUFFERED=128*1024;
  const make=(tag,text)=>{
    const element=document.createElement(tag);
    if(text)element.textContent=text;
    return element;
  };
  const button=(text)=>{
    const element=make('button',text);
    element.type='button';
    return element;
  };
  const panel=tools.modal('电脑扬声器');
  panel.id='speakerPanel';
  const tab=button('发送音频');
  tab.id='speakerTool';
  tools.decorate(tab,'audio','发送音频',true);
  document.getElementById('workspaceTools').append(tab);
  const picker=make('input');
  picker.type='file';
  picker.accept='audio/*,.m4a,.mp4,.wav,.flac,.opus,.ogg,.webm,.aiff,.aac,.caf,.wma';
  picker.hidden=true;
  const choose=button('选择音频'),record=button('网页录音'),send=button('发送并播放'),stop=button('取消');
  const controls=make('div');
  controls.className='transfer-tools';
  controls.append(choose,record,send,stop);
  const status=make('p','电脑扬声器将以 100% 音量播放，结束后恢复原音量。');
  status.setAttribute('role','status');
  const details=make('p');
  details.className='glass-hint';
  const preview=make('audio');
  preview.controls=true;
  preview.preload='metadata';
  preview.hidden=true;
  preview.setAttribute('aria-label','预听音频');
  const meter=make('progress');
  meter.hidden=true;
  meter.setAttribute('aria-label','音频发送进度');
  panel.append(picker,controls,details,preview,meter,status);

  let selection=null, previewUrl=null, capture=null, transfer=null;
  function render(){
    const active=Boolean(transfer), playing=transfer?.stage==='playing';
    choose.disabled=active||!!capture;
    record.disabled=active||(!capture&&typeof window.MediaRecorder!=='function');
    record.textContent=capture?'停止录音':'网页录音';
    record.setAttribute('aria-pressed',String(!!capture));
    send.disabled=!selection||active||!!capture;
    stop.hidden=!active;
    stop.textContent=playing?'停止电脑播放':'取消发送';
    meter.hidden=!active||playing;
    meter.max=transfer?.size||1;
    meter.value=transfer?.offset||0;
    tab.textContent=playing?'电脑在播放':'发送音频';
  }
  function setSelection(file,name,format){
    preview.pause();
    if(previewUrl)URL.revokeObjectURL(previewUrl);
    previewUrl=file?URL.createObjectURL(file):null;
    selection=file?{file,format}:null;
    if(previewUrl)preview.src=previewUrl;
    else {preview.removeAttribute('src');preview.load();}
    preview.hidden=!previewUrl;
    details.textContent=file?name+' · '+new Intl.NumberFormat('zh-CN',{maximumFractionDigits:1}).format(file.size/1024)+' KB':'';
    render();
  }
  choose.onclick=()=>picker.click();
  picker.onchange=()=>{
    const file=picker.files?.[0];
    picker.value='';
    if(!file?.size)return;
    const suffix=/\.([a-z0-9]{1,8})$/i.exec(file.name)?.[1]?.toLowerCase();
    setSelection(file,file.name,suffix||file.type.split(';')[0]);
    status.textContent='可先预听，再发送到电脑扬声器。';
  };

  function finishRecording(keep){
    const current=capture;
    if(!current)return;
    current.keep=keep;
    clearInterval(current.clock);
    if(current.recorder?.state==='recording')current.recorder.stop();
    else {capture=null;render();}
    current.stream?.getTracks().forEach(track=>track.stop());
  }
  record.onclick=async()=>{
    if(capture){finishRecording(true);return;}
    if(!navigator.mediaDevices?.getUserMedia||!window.MediaRecorder){
      status.textContent='此浏览器暂时无法录音，可以选择已有的音频文件。';
      return;
    }
    preview.pause();
    const current={stream:null,recorder:null,parts:[],keep:true,clock:null};
    capture=current;
    render();status.textContent='正在打开设备麦克风…';
    try{
      const stream=await navigator.mediaDevices.getUserMedia({audio:{
        sampleRate:{ideal:48000},channelCount:{ideal:2},
        autoGainControl:false,echoCancellation:false,noiseSuppression:false
      }});
      if(capture!==current||!panel.open){stream.getTracks().forEach(track=>track.stop());return;}
      current.stream=stream;
      const selected=['audio/webm;codecs=opus','audio/mp4','audio/ogg;codecs=opus']
        .find(type=>MediaRecorder.isTypeSupported?.(type));
      const options={audioBitsPerSecond:192000,...(selected?{mimeType:selected}:{})};
      try{current.recorder=new MediaRecorder(stream,options);}
      catch{current.recorder=new MediaRecorder(stream);}
      const recorder=current.recorder;
      recorder.ondataavailable=event=>{if(event.data.size)current.parts.push(event.data);};
      recorder.onerror=()=>{if(capture===current){finishRecording(false);status.textContent='录音中断，请重试。';}};
      recorder.onstop=()=>{
        if(capture!==current)return;
        capture=null;
        clearInterval(current.clock);
        stream.getTracks().forEach(track=>track.stop());
        if(current.keep&&current.parts.length){
          const format=(recorder.mimeType||current.parts[0].type||selected||'').split(';')[0];
          setSelection(new Blob(current.parts,{type:format}),'网页录音',format);
          status.textContent='录音已完成，可先预听。';
        }
        render();
      };
      recorder.start(1000);
      const started=Date.now();
      function tick(){
        const seconds=Math.floor((Date.now()-started)/1000);
        status.textContent='正在录音 · '+Math.floor(seconds/60)+':'+String(seconds%60).padStart(2,'0');
      }
      tick();current.clock=setInterval(tick,1000);
    }catch(error){
      if(capture!==current)return;
      finishRecording(false);
      status.textContent=error.name==='NotAllowedError'?'请允许浏览器使用麦克风，或选择已有音频。':'暂时无法开始录音，可选择已有音频。';
    }
  };

  function updateTimeout(job,milliseconds,message){
    clearTimeout(job.timer);
    job.timer=setTimeout(()=>{if(transfer===job)finishTransfer(message);},milliseconds);
  }
  function finishTransfer(message){
    const job=transfer;
    if(!job)return;
    transfer=null;
    clearTimeout(job.timer);
    job.wake?.();
    if(job.channel.readyState!=='closed')job.channel.close();
    status.textContent=message;
    render();
  }
  const holdingCredit=job=>job.channel.bufferedAmount>BUFFERED||job.sent-job.offset>=UNACKNOWLEDGED;
  async function push(job){
    while(transfer===job&&job.sent<job.size){
      while(transfer===job&&holdingCredit(job)){
        await new Promise(resolve=>{
          const timer=setTimeout(wake,35);
          function wake(){clearTimeout(timer);if(job.wake===wake)job.wake=null;resolve();}
          job.wake=wake;
        });
      }
      if(transfer!==job)return;
      const end=Math.min(job.sent+CHUNK,job.size);
      const data=await job.file.slice(job.sent,end).arrayBuffer();
      if(transfer!==job)return;
      if(data.byteLength!==end-job.sent)throw Error('音频文件读取中断。');
      job.channel.send(data);
      job.sent=end;
    }
    if(transfer!==job)return;
    job.channel.send('{"type":"finish"}');
    status.textContent='音频已发送，正在等待电脑扬声器。';
    updateTimeout(job,120000,'电脑扬声器未能开始播放，请重试。');
  }
  send.onclick=()=>{
    if(!selection||transfer||capture)return;
    const peer=window.diannowAccessoryPeer?.('speakerPlayback');
    if(!peer){status.textContent='等待远程电脑连接并启用扬声器。';return;}
    preview.pause();
    let channel;
    try{channel=peer.createDataChannel('diannow-speaker-v1',{ordered:true});}
    catch{status.textContent='暂时无法打开音频发送通道。';return;}
    const job={channel,file:selection.file,size:selection.file.size,offset:0,sent:0,stage:'opening',timer:0,wake:null};
    const format=selection.format;
    transfer=job;render();status.textContent='正在打开音频发送通道…';
    channel.bufferedAmountLowThreshold=BUFFERED/2;
    channel.onbufferedamountlow=()=>job.wake?.();
    channel.onopen=()=>{
      if(transfer!==job)return;
      try{channel.send(JSON.stringify({type:'playAudio',size:job.size,format}));}
      catch{finishTransfer('音频连接已关闭。');return;}
      updateTimeout(job,18000,'电脑未能接收音频，请重试。');
    };
    channel.onclose=()=>{if(transfer===job)finishTransfer('音频连接已断开。');};
    channel.onmessage=event=>{
      if(transfer!==job)return;
      let reply;
      try{reply=JSON.parse(event.data);}catch{return;}
      if(reply.type==='ready'&&job.stage==='opening'){
        job.stage='sending';
        status.textContent='正在发送原始音频…';
        updateTimeout(job,30000,'音频发送超时，请重试。');
        void push(job).catch(error=>{if(transfer===job)finishTransfer(error.message);});
      }else if(reply.type==='ack'&&job.stage==='sending'&&Number.isSafeInteger(reply.offset)&&reply.offset>job.offset&&reply.offset<=job.sent){
        job.offset=reply.offset;
        meter.value=job.offset;
        job.wake?.();
        if(job.sent<job.size)updateTimeout(job,30000,'音频发送超时，请重试。');
      }else if(reply.type==='playing'&&job.stage==='sending'){
        clearTimeout(job.timer);job.stage='playing';job.offset=job.size;
        status.textContent='正在电脑扬声器播放 · 100%';render();
      }else if(reply.type==='played'){
        finishTransfer('电脑已播放完毕。');
      }else if(reply.type==='error'){
        finishTransfer(typeof reply.message==='string'?reply.message:'电脑无法播放此音频。');
      }
    };
    updateTimeout(job,12000,'音频发送通道未打开，请重试。');
  };
  stop.onclick=()=>finishTransfer(transfer?.stage==='playing'?'已请求停止电脑播放。':'已取消音频发送。');
  tab.onclick=()=>tools.openDialog(panel);
  panel.addEventListener('close',()=>{if(!panel.open){finishRecording(false);preview.pause();}});
  document.addEventListener('visibilitychange',()=>{if(document.hidden)finishRecording(false);});
  window.addEventListener('pagehide',()=>{
    finishRecording(false);
    finishTransfer('音频发送已取消。');
    setSelection(null,'','');
  });
  render();
})();
