(() => {
  const tools=window.diannowWindowTools;
  if(!tools)return;
  const make=(tag,text)=>{
    const node=document.createElement(tag);
    if(text)node.textContent=text;
    return node;
  };
  const panel=tools.modal('摄像头');
  const controls=make('div');controls.className='transfer-tools';
  const host=make('button','开启电脑摄像头'),viewer=make('button','共享此设备摄像头');
  const status=make('p','请选择摄像头。');status.setAttribute('role','status');
  const stage=make('section');stage.id='hostCameraView';stage.hidden=true;stage.setAttribute('aria-label','电脑摄像头');
  const video=make('video');video.muted=true;video.playsInline=true;video.autoplay=true;
  video.className='camera-preview';video.setAttribute('aria-label','电脑摄像头画面');
  const bar=make('div'), details=make('div'),live=make('span'),sound=make('small'),close=make('button','关闭摄像头');
  bar.className='camera-toolbar';live.setAttribute('role','status');close.type='button';
  details.append(live,sound);bar.append(details,close);stage.append(video,bar);document.getElementById('glassScreen').append(stage);
  controls.append(host,viewer);panel.append(controls,status);
  const tab=make('button');tools.decorate(tab,'camera','摄像头',true);
  document.getElementById('workspaceTools').append(tab);

  let connection=null,request=0,capture=null,hostOn=false,viewerOn=false,watching=null;
  let frameCallback=null,firstFrameTimer=0;
  function buttons(){
    host.textContent=hostOn?'关闭电脑摄像头':'开启电脑摄像头';
    viewer.textContent=viewerOn?'停止共享此设备':'共享此设备摄像头';
    host.setAttribute('aria-pressed',String(hostOn));
    viewer.setAttribute('aria-pressed',String(viewerOn));
  }
  function send(direction,enabled){
    if(connection?.channel.readyState!=='open')return false;
    try{connection.channel.send(JSON.stringify({type:'cameraState',direction,enabled}));return true;}catch{return false;}
  }
  function stopTrack(stream){stream?.getTracks().forEach(track=>track.stop());}
  function stopViewer(){
    request++;
    if(viewerOn)send('viewer',false);
    viewerOn=false;stopTrack(capture);capture=null;
    if(connection)Promise.resolve(connection.camera.sender.replaceTrack(null)).catch(()=>{});
    buttons();
  }
  function stopAll(){
    stopHost();
    stopViewer();
    if(watching){
      watching.removeEventListener('message',onMessage);
      watching.removeEventListener('close',onClose);
      watching=null;
    }
    connection=null;
  }
  function onMessage(event){
    let reply;
    try{reply=JSON.parse(event.data);}catch{return;}
    if(reply.type!=='cameraStatus')return;
    if(reply.direction==='host'){
      if(!hostOn)return;
      if(reply.state==='error'){
        stopHost(reply.detail||'电脑摄像头暂不可用。');
      }
    }else if(reply.direction==='hostAudio'&&hostOn){
      sound.textContent=reply.state==='on'?'电脑麦克风已连接':reply.detail||'等待电脑麦克风';
      sound.dataset.state=reply.state;
    }else if(reply.direction==='viewer'){
      if(reply.state==='on'&&viewerOn)status.textContent='电脑已打开此设备的摄像头预览。';
      if((reply.state==='off'||reply.state==='error')&&viewerOn){
        stopViewer();
        status.textContent=reply.detail||'电脑已关闭远程摄像头预览。';
      }
    }
  }
  function onClose(){stopAll();status.textContent='连接断开，摄像头已停止。';}
  function stopHost(message){
    if(!hostOn)return;
    send('host',false);hostOn=false;
    clearTimeout(firstFrameTimer);
    if(frameCallback!==null)video.cancelVideoFrameCallback?.(frameCallback);
    frameCallback=null;video.onloadeddata=null;video.pause();video.srcObject=null;
    stage.hidden=true;window.diannowSetCameraView?.(false);
    if(connection?.withAudio)window.diannowCameraSound?.(false);
    buttons();
    status.textContent=message||'电脑摄像头已关闭。';
    if(message&&!document.hidden)document.getElementById('notice').textContent=message;
  }
  function watchFrames(){
    let start=null,count=0;
    const info=rate=>live.textContent='电脑摄像头 · '+video.videoWidth+' × '+video.videoHeight+(rate?' · '+rate+' fps':'');
    function first(){if(hostOn){clearTimeout(firstFrameTimer);if(video.videoWidth)info();}}
    video.onloadeddata=first;
    if(!video.requestVideoFrameCallback)return;
    function presented(now,frame){
      if(!hostOn)return;
      if(start===null){first();start=now;count=frame.presentedFrames;}
      else if(now-start>=1000){
        const rate=Math.round((frame.presentedFrames-count)*1000/(now-start));
        info(rate);start=now;count=frame.presentedFrames;
      }
      frameCallback=video.requestVideoFrameCallback(presented);
    }
    frameCallback=video.requestVideoFrameCallback(presented);
  }
  function load(){
    const next=window.diannowCameraConnection?.();
    if(!next){status.textContent='等待电脑连接并加载摄像头功能。';return false;}
    if(watching!==next.channel){
      if(watching)stopAll();
      watching=next.channel;
      watching.addEventListener('message',onMessage);
      watching.addEventListener('close',onClose);
    }
    connection=next;
    return true;
  }
  host.onclick=()=>{
    if(hostOn){stopHost();return;}
    if(!load())return;
    const track=connection.camera.receiver.track;
    if(!send('host',true)){status.textContent='电脑操作通道还未就绪。';return;}
    hostOn=true;buttons();
    sound.dataset.state='starting';sound.textContent=connection.withAudio?'正在开启电脑麦克风…':'';
    if(connection.withAudio)window.diannowCameraSound?.(true);
    panel.close();stage.hidden=false;window.diannowSetCameraView?.(true);
    close.focus({preventScroll:true});live.textContent='正在打开电脑摄像头…';
    const stream=new MediaStream([track]);video.srcObject=stream;watchFrames();
    firstFrameTimer=setTimeout(()=>stopHost('电脑摄像头首帧超时，已返回桌面。'),12000);
    video.play().catch(()=>{if(video.srcObject===stream)stopHost('浏览器未能播放摄像头画面，已返回桌面。');});
  };
  close.onclick=()=>{stopHost();tab.focus({preventScroll:true});};
  viewer.onclick=async()=>{
    if(viewerOn){stopViewer();status.textContent='此设备摄像头已关闭。';return;}
    if(!load())return;
    const to=connection,serial=++request;
    viewerOn=true;buttons();status.textContent='等待此设备的摄像头权限…';
    let stream;
    try{
      stream=await navigator.mediaDevices.getUserMedia({video:{facingMode:{ideal:'environment'},width:{ideal:1920},height:{ideal:1080},frameRate:{ideal:30,max:60}},audio:false});
      if(request!==serial||connection!==to||!panel.open){stopTrack(stream);return;}
      capture=stream;const track=stream.getVideoTracks()[0];
      await to.camera.sender.replaceTrack(track);
      if(request!==serial||connection!==to||!panel.open)return;
      track.addEventListener('ended',()=>{if(capture===stream){stopViewer();status.textContent='设备摄像头已停止。';}},{once:true});
      send('viewer',true);
      status.textContent='正在向电脑共享摄像头…';
    }catch(error){
      stopTrack(stream);
      if(request!==serial)return;
      stopViewer();status.textContent=error.name==='NotAllowedError'?'摄像头权限未开启。':'暂时无法打开此设备的摄像头。';
    }
  };
  tab.onclick=()=>{if(tools.openDialog(panel)&&load())status.textContent='请选择摄像头。';};
  document.addEventListener('visibilitychange',()=>{if(document.hidden)stopAll();});
  window.addEventListener('pagehide',stopAll);
  buttons();
})();
