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
  picker.accept='audio/*,video/quicktime,video/mp4,.mov,.m4a,.mp4,.wav,.flac,.opus,.ogg,.webm,.aiff,.aac,.caf,.wma';
  picker.hidden=true;
  const choose=button('选择音频或录像'),record=button('网页录音'),send=button('发送并播放'),stop=button('取消');
  const controls=make('div');
  controls.className='transfer-tools';
  controls.append(choose,record,send,stop);
  const status=make('p','选择音频、录像或网页录音，在电脑扬声器上播放。');
  status.setAttribute('role','status');
  const details=make('p');
  details.className='glass-hint';
  const preview=make('audio');
  preview.controls=true;
  preview.preload='metadata';
  preview.hidden=true;
  const previewLabel=make('label','在此设备预听');
  previewLabel.className='glass-hint';
  preview.id='speakerPreview';
  previewLabel.htmlFor=preview.id;
  preview.setAttribute('aria-label',previewLabel.textContent);
  const meter=make('progress');
  meter.hidden=true;
  meter.setAttribute('aria-label','音频发送进度');
  const player=make('section');
  player.className='speaker-player';
  player.setAttribute('aria-label','电脑播放控制');
  const heading=make('div'),trackName=make('strong'),playbackState=make('span');
  heading.className='speaker-now';
  heading.append(trackName,playbackState);
  const timeline=make('div'),seek=make('input'),time=make('span');
  seek.type='range';seek.min=0;seek.step='any';
  seek.setAttribute('aria-label','电脑播放进度');
  timeline.className='speaker-slider';
  timeline.append(seek,time);
  function transportButton(action,path){
    const control=button(''),caption=make('span',action);
    const icon=document.createElementNS('http://www.w3.org/2000/svg','svg');
    icon.setAttribute('viewBox','0 0 24 24');
    icon.setAttribute('class','glass-icon');icon.setAttribute('aria-hidden','true');
    const shape=document.createElementNS(icon.namespaceURI,'path');
    shape.setAttribute('d',path);icon.append(shape);control.append(icon,caption);
    return control;
  }
  const transport=make('div'),play=transportButton('播放','M7 4.5 20 12 7 19.5z'),
    pause=transportButton('暂停','M8 5v14 M16 5v14'),replay=transportButton('重播','M4 10a8 8 0 1 1 1 7 M4 4v6h6'),
    halt=transportButton('停止','M6 6h12v12H6z');
  transport.className='transfer-tools speaker-transport';
  transport.append(play,pause,replay,halt);
  const level=make('label'),volume=make('input'),percentage=make('span');
  level.className='speaker-volume speaker-slider';
  volume.type='range';volume.min=0;volume.max=100;volume.step=1;
  volume.setAttribute('aria-label','电脑播放音量');
  level.append(make('span','播放音量'),volume,percentage);
  player.append(heading,timeline,transport,level);
  panel.append(picker,controls,details,previewLabel,preview,meter,status,player);

  let selection=null, previewUrl=null, capture=null, transfer=null, extraction=null, preferredVolume=1;
  const AudioContextClass=window.AudioContext||window.webkitAudioContext;
  const OfflineAudioContextClass=window.OfflineAudioContext||window.webkitOfflineAudioContext;
  function render(){
    const retained=transfer?.stage==='retained', busy=!!transfer&&!retained;
    const same=retained&&transfer.file===selection?.file;
    const playing=retained?transfer.playback.state==='playing':transfer?.stage==='playing';
    choose.disabled=busy||!!capture||!!extraction;
    record.disabled=busy||!!extraction||!!capture?.stopping||(!capture&&typeof window.MediaRecorder!=='function'&&!AudioContextClass);
    record.textContent=capture?.stopping?'保存录音…':capture?'停止录音':'网页录音';
    record.setAttribute('aria-pressed',String(!!capture));
    send.disabled=!selection||busy||same||!!capture||!!extraction;
    send.hidden=same;
    stop.hidden=!busy;
    stop.textContent=playing?'停止电脑播放':'取消发送';
    meter.hidden=!busy||playing;
    meter.max=transfer?.size||1;
    meter.value=transfer?.offset||0;
    const tabLabel=playing?'电脑在播放':'发送音频';
    if(tab.textContent!==tabLabel)tab.textContent=tabLabel;
    preview.hidden=previewLabel.hidden=!previewUrl||same;
    player.hidden=!retained;
    if(retained)renderPlayer(transfer);
  }
  const states={ready:'准备播放',playing:'正在播放',paused:'已暂停',ended:'播放完毕',stopped:'已停止'};
  function stamp(seconds){
    const whole=Math.floor(seconds);
    return Math.floor(whole/60)+':'+String(whole%60).padStart(2,'0');
  }
  function showPosition(position,duration){
    time.textContent=stamp(position)+' / '+(duration===null?'—:—':stamp(duration));
    seek.setAttribute('aria-valuetext',time.textContent);
  }
  function showVolume(value){
    percentage.textContent=Math.round(value)+'%';
    volume.setAttribute('aria-valuetext',percentage.textContent);
  }
  function renderPlayer(job){
    const {state,position,duration,volume:gain,canReplay}=job.playback;
    trackName.textContent=job.name;playbackState.textContent=states[state];
    const active=state==='playing'||state==='ready';
    play.hidden=active;pause.hidden=!active;
    replay.disabled=!canReplay;halt.disabled=state==='stopped'||state==='ended';
    seek.disabled=duration===null||duration<=0;
    seek.max=duration||1;
    if(!job.seeking){seek.value=position;showPosition(position,duration);}
    if(!job.adjustingVolume){volume.value=Math.round(gain*100);showVolume(volume.value);}
  }
  async function command(type,fields={}){
    const job=transfer;
    if(job?.stage!=='retained')return;
    if(['resume','replay','seek'].includes(type)&&window.diannowUnlockAccessory){
      if(!await window.diannowUnlockAccessory('speaker')||transfer!==job)return;
    }
    try{job.channel.send(JSON.stringify({type,...fields}));}
    catch{finishTransfer('音频连接已断开。');}
  }
  play.onclick=()=>command(transfer?.playback?.state==='ended'?'replay':'resume');
  pause.onclick=()=>command('pause');
  replay.onclick=()=>command('replay');
  halt.onclick=()=>command('stop');
  seek.oninput=()=>{
    if(transfer?.stage!=='retained'||seek.disabled)return;
    transfer.seeking=true;showPosition(Number(seek.value),transfer.playback.duration);
  };
  seek.onchange=()=>{
    if(transfer?.stage!=='retained'||seek.disabled)return;
    transfer.seeking=false;command('seek',{position:Number(seek.value)});
  };
  seek.onpointercancel=()=>{if(transfer?.seeking){transfer.seeking=false;renderPlayer(transfer);}};
  function sendVolume(job){
    if(transfer!==job)return;
    const gain=Number(volume.value)/100;
    if(job.sentVolume!==gain){
      job.sentVolume=gain;preferredVolume=gain;command('volume',{volume:gain});
    }
  }
  volume.oninput=()=>{
    const job=transfer;
    if(job?.stage!=='retained')return;
    job.adjustingVolume=true;showVolume(volume.value);
    if(!job.volumeTimer){
      sendVolume(job);
      job.volumeTimer=setTimeout(()=>{job.volumeTimer=0;if(job.adjustingVolume)sendVolume(job);},65);
    }
  };
  volume.onchange=volume.onpointercancel=()=>{
    const job=transfer;
    if(job?.stage!=='retained')return;
    clearTimeout(job.volumeTimer);job.volumeTimer=0;
    sendVolume(job);job.adjustingVolume=false;
  };
  function cancelExtraction(){
    if(extraction){extraction=null;render();}
  }
  function setSelection(file,name,format){
    preview.pause();
    if(previewUrl)URL.revokeObjectURL(previewUrl);
    previewUrl=file?URL.createObjectURL(file):null;
    selection=file?{file,name,format}:null;
    if(previewUrl)preview.src=previewUrl;
    else {preview.removeAttribute('src');preview.load();}
    preview.hidden=!previewUrl;
    details.textContent=file?name+' · '+new Intl.NumberFormat('zh-CN',{maximumFractionDigits:1}).format(file.size/1024)+' KB':'';
    render();
  }
  choose.onclick=()=>picker.click();
  picker.onchange=async()=>{
    const file=picker.files?.[0];
    picker.value='';
    if(!file?.size)return;
    const suffix=/\.([a-z0-9]{1,8})$/i.exec(file.name)?.[1]?.toLowerCase();
    if(suffix==='mov'||suffix==='mp4'&&(file.type.startsWith('video/')||!file.type)){
      const current={};
      extraction=current;setSelection(null,'','');
      status.textContent='正在从录像提取音轨…';
      try{
        if(file.size>32*1024*1024||!OfflineAudioContextClass)throw Error('use host decoder');
        const bytes=await file.arrayBuffer();
        if(extraction!==current||!panel.open)return;
        const decoder=new OfflineAudioContextClass(1,1,48000);
        const audio=await decoder.decodeAudioData(bytes);
        if(extraction!==current||!panel.open)return;
        if(audio.length*audio.numberOfChannels>8*1024*1024)throw Error('use host decoder');
        const channels=Array.from({length:audio.numberOfChannels},(_,i)=>audio.getChannelData(i));
        setSelection(wave(channels,audio.sampleRate),file.name+' · 音轨','wav');
        status.textContent='已在本机提取音轨，可以预听再发送。';
      }catch{
        if(extraction!==current||!panel.open)return;
        setSelection(file,file.name,suffix||'mov');
        status.textContent='此录像将由电脑提取并播放音轨。';
      }finally{if(extraction===current){extraction=null;render();}}
      return;
    }
    setSelection(file,file.name,suffix||file.type.split(';')[0]);
    status.textContent='可先预听，再发送到电脑扬声器。';
  };

  function wave(channels,rate){
    const count=channels[0].length,block=channels.length*4,bytes=count*block;
    const buffer=new ArrayBuffer(44+bytes),view=new DataView(buffer);
    function tag(offset,value){for(let i=0;i<value.length;i++)view.setUint8(offset+i,value.charCodeAt(i));}
    tag(0,'RIFF');view.setUint32(4,36+bytes,true);tag(8,'WAVE');tag(12,'fmt ');
    view.setUint32(16,16,true);view.setUint16(20,3,true);view.setUint16(22,channels.length,true);
    view.setUint32(24,rate,true);view.setUint32(28,rate*block,true);view.setUint16(32,block,true);
    view.setUint16(34,32,true);tag(36,'data');view.setUint32(40,bytes,true);
    for(let i=0,offset=44;i<count;i++)for(const samples of channels){view.setFloat32(offset,samples[i],true);offset+=4;}
    return new Blob([buffer],{type:'audio/wav'});
  }
  function completeRecording(current,file,format){
    if(capture!==current)return;
    capture=null;clearInterval(current.clock);clearTimeout(current.stopTimer);clearTimeout(current.pcmTimer);
    current.stream?.getTracks().forEach(track=>track.stop());
    current.context?.close().catch(()=>{});
    if(current.keep&&file?.size){
      setSelection(file,'网页录音',format);status.textContent='录音已完成，可先预听。';
    }else if(current.keep)status.textContent='没有录到声音，请重试。';
    render();
  }
  function recordPCM(current){
    const context=current.context;
    if(!context?.createScriptProcessor)throw Error('audio format unavailable');
    const source=context.createMediaStreamSource(current.stream),reader=context.createScriptProcessor(2048,1,1);
    const mute=context.createGain();
    mute.gain.value=0;
    let count=0;
    reader.onaudioprocess=event=>{
      if(capture!==current)return;
      clearTimeout(current.pcmTimer);
      const samples=event.inputBuffer.getChannelData(0).slice();
      current.parts.push(samples);count+=samples.length;
      if(count>=context.sampleRate*600)finishRecording(true);
    };
    source.connect(reader);reader.connect(mute);mute.connect(context.destination);
    current.stopPCM=()=>{
      source.disconnect();reader.disconnect();mute.disconnect();
      reader.onaudioprocess=null;
      if(!current.keep||!count){completeRecording(current,null,'wav');return;}
      const captured=new Float32Array(count);
      let offset=0;for(const part of current.parts){captured.set(part,offset);offset+=part.length;}
      completeRecording(current,wave([captured],context.sampleRate),'wav');
    };
    void context.resume().catch(()=>{});
    current.pcmTimer=setTimeout(()=>{
      if(capture===current&&!count){finishRecording(false);status.textContent='麦克风未提供录音信号，请重试。';}
    },5000);
  }
  function finishRecording(keep){
    const current=capture;
    if(!current)return;
    if(keep&&current.stopping)return;
    current.keep=keep;
    clearInterval(current.clock);
    if(!keep){
      if(current.stopPCM){current.stopPCM();return;}
      try{if(current.recorder&&current.recorder.state!=='inactive')current.recorder.stop();}catch{}
      completeRecording(current,null,'');
      return;
    }
    if(current.stopPCM)current.stopPCM();
    else if(current.recorder&&current.recorder.state!=='inactive'){
      current.stopping=true;render();
      current.stopTimer=setTimeout(()=>completeRecording(current,null,''),2500);
      try{current.recorder.stop();}catch{completeRecording(current,null,'');}
      current.stream?.getTracks().forEach(track=>track.stop());
    }else completeRecording(current,null,'');
  }
  record.onclick=async()=>{
    if(capture){finishRecording(true);return;}
    if(!navigator.mediaDevices?.getUserMedia||(!window.MediaRecorder&&!AudioContextClass)){
      status.textContent='此浏览器暂时无法录音，可以选择已有的音频文件。';
      return;
    }
    preview.pause();
    const current={stream:null,recorder:null,parts:[],keep:true,clock:null,context:null};
    capture=current;
    render();status.textContent='正在打开设备麦克风…';
    try{
      if(AudioContextClass){try{current.context=new AudioContextClass();void current.context.resume().catch(()=>{});}catch{}}
      const stream=await navigator.mediaDevices.getUserMedia({audio:true});
      current.stream=stream;
      if(capture!==current||!panel.open){
        stream.getTracks().forEach(track=>track.stop());completeRecording(current,null,'');return;
      }
      if(window.MediaRecorder)for(const format of ['audio/mp4;codecs=mp4a.40.2','audio/mp4','audio/webm;codecs=opus','']){
        if(format&&MediaRecorder.isTypeSupported&&!MediaRecorder.isTypeSupported(format))continue;
        try{
          const recorder=format?new MediaRecorder(stream,{mimeType:format,audioBitsPerSecond:192000}):new MediaRecorder(stream);
          current.recorder=recorder;
          recorder.ondataavailable=event=>{if(capture===current&&current.recorder===recorder&&event.data.size)current.parts.push(event.data);};
          recorder.onerror=()=>{
            if(capture!==current||current.recorder!==recorder||current.stopping)return;
            current.recorder=null;current.parts=[];
            try{recordPCM(current);}
            catch{completeRecording(current,null,'');status.textContent='录音中断，请重试。';}
          };
          recorder.onstop=()=>{
            if(capture!==current||current.recorder!==recorder)return;
            const selected=(recorder.mimeType||current.parts[0]?.type||format).split(';')[0];
            completeRecording(current,current.parts.length?new Blob(current.parts,{type:selected}):null,selected);
          };
          recorder.start();
          break;
        }catch{current.recorder=null;}
      }
      if(!current.recorder)recordPCM(current);
      const started=Date.now();
      function tick(){
        const seconds=Math.floor((Date.now()-started)/1000);
        status.textContent='正在录音 · '+Math.floor(seconds/60)+':'+String(seconds%60).padStart(2,'0');
        if(seconds>=600)finishRecording(true);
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
    clearTimeout(job.volumeTimer);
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
    job.channel.send('{"type":"finish"}');job.dispatched=true;
    status.textContent='音频已发送，正在等待电脑扬声器。';
    updateTimeout(job,120000,'电脑扬声器未能开始播放，请重试。');
  }
  send.onclick=async()=>{
    if(!selection||capture||extraction||transfer&&transfer.stage!=='retained')return;
    if(transfer?.file===selection.file){command('replay');return;}
    const peer=window.diannowAccessoryPeer?.('speakerPlayback');
    if(!peer){status.textContent='等待远程电脑连接并启用扬声器。';return;}
    const chosen=selection,prior=transfer;
    if(window.diannowUnlockAccessory){
      if(!await window.diannowUnlockAccessory('speaker')||!panel.open||selection!==chosen||transfer!==prior||
         window.diannowAccessoryPeer?.('speakerPlayback')!==peer)return;
    }
    preview.pause();
    const previous=transfer;
    const reuse=previous?.peer===peer&&previous.channel.readyState==='open';
    if(previous){
      if(reuse){clearTimeout(previous.volumeTimer);transfer=null;}
      else finishTransfer('');
    }
    let channel;
    try{channel=reuse?previous.channel:peer.createDataChannel('diannow-speaker-v1',{ordered:true});}
    catch{status.textContent='暂时无法打开音频发送通道。';return;}
    const job={channel,peer,file:selection.file,name:selection.name,size:selection.file.size,offset:0,sent:0,stage:'opening',timer:0,wake:null};
    const format=selection.format;
    transfer=job;render();status.textContent='正在打开音频发送通道…';
    channel.bufferedAmountLowThreshold=BUFFERED/2;
    channel.onbufferedamountlow=()=>job.wake?.();
    channel.onopen=()=>{
      if(transfer!==job)return;
      try{channel.send(JSON.stringify({type:'playAudio',size:job.size,format,player:true,volume:preferredVolume}));}
      catch{finishTransfer('音频连接已关闭。');return;}
      updateTimeout(job,18000,'电脑未能接收音频，请重试。');
    };
    channel.onclose=()=>{if(transfer===job)finishTransfer('音频连接已断开。');};
    channel.onmessage=event=>{
      if(transfer!==job)return;
      let reply;
      try{reply=JSON.parse(event.data);}catch{return;}
      if(reply.type==='ready'&&job.stage==='opening'){
        job.stage='sending';job.player=reply.player===true;
        status.textContent='正在发送原始音频…';
        updateTimeout(job,30000,'音频发送超时，请重试。');
        void push(job).catch(error=>{if(transfer===job)finishTransfer(error.message);});
      }else if(reply.type==='ack'&&job.stage==='sending'&&Number.isSafeInteger(reply.offset)&&reply.offset>job.offset&&reply.offset<=job.sent){
        job.offset=reply.offset;
        meter.value=job.offset;
        job.wake?.();
        if(job.sent<job.size)updateTimeout(job,30000,'音频发送超时，请重试。');
      }else if(reply.type==='playerState'&&job.player&&job.dispatched&&Object.hasOwn(states,reply.state)){
        const first=job.stage!=='retained';
        const duration=Number.isFinite(reply.duration)&&reply.duration>=0?reply.duration:null;
        const position=Number.isFinite(reply.position)?Math.max(0,Math.min(reply.position,duration??Infinity)):0;
        const gain=Number.isFinite(reply.volume)?Math.max(0,Math.min(reply.volume,1)):preferredVolume;
        job.playback={state:reply.state,duration,position,volume:gain,canReplay:reply.canReplay===true};
        job.stage='retained';clearTimeout(job.timer);
        if(first){job.offset=job.size;status.textContent='';}
        render();
      }else if(reply.type==='playing'&&job.stage==='sending'&&!job.player){
        clearTimeout(job.timer);job.stage='playing';job.offset=job.size;
        status.textContent='正在电脑扬声器播放。';render();
      }else if(reply.type==='played'&&!job.player&&job.dispatched){
        finishTransfer('电脑已播放完毕。');
      }else if(reply.type==='playerLocked'){
        const message='发送音频授权已到期，请重新验证。';
        window.diannowInvalidateAccessory?.('speaker');
        if(job.stage==='retained')status.textContent=message;else finishTransfer(message);
      }else if(reply.type==='error'){
        finishTransfer(typeof reply.message==='string'?reply.message:'电脑无法播放此音频。');
      }
    };
    updateTimeout(job,12000,'音频发送通道未打开，请重试。');
    if(reuse)channel.onopen();
  };
  stop.onclick=()=>finishTransfer(transfer?.stage==='playing'?'已请求停止电脑播放。':'已取消音频发送。');
  tab.onclick=()=>tools.openDialog(panel);
  panel.addEventListener('close',()=>{if(!panel.open){finishRecording(false);cancelExtraction();preview.pause();}});
  document.addEventListener('visibilitychange',()=>{if(document.hidden){finishRecording(false);cancelExtraction();}});
  window.addEventListener('pagehide',()=>{
    finishRecording(false);
    finishTransfer('音频发送已取消。');
    cancelExtraction();
    setSelection(null,'','');
  });
  render();
})();
