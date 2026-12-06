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
  const video=make('video');video.muted=true;video.playsInline=true;video.autoplay=true;video.hidden=true;
  video.className='camera-preview';video.setAttribute('aria-label','电脑摄像头画面');
  controls.append(host,viewer);panel.append(controls,status,video);
  const tab=make('button');tools.decorate(tab,'camera','摄像头',true);
  document.getElementById('workspaceTools').append(tab);

  let connection=null,request=0,capture=null,hostOn=false,viewerOn=false,watching=null;
  function buttons(){
    host.textContent=hostOn?'关闭电脑摄像头':'开启电脑摄像头';
    viewer.textContent=viewerOn?'停止共享此设备':'共享此设备摄像头';
    host.setAttribute('aria-pressed',String(hostOn));
    viewer.setAttribute('aria-pressed',String(viewerOn));
  }
  function send(direction,enabled){
    if(connection?.channel.readyState!=='open')return;
    connection.channel.send(JSON.stringify({type:'cameraState',direction,enabled}));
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
    if(hostOn)send('host',false);
    hostOn=false;video.pause();video.srcObject=null;video.hidden=true;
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
    if(reply.type!=='cameraStatus'||!panel.open)return;
    if(reply.direction==='host'){
      if(!hostOn)return;
      if(reply.state==='on')status.textContent='电脑摄像头已共享。';
      if(reply.state==='error'){
        hostOn=false;video.srcObject=null;video.hidden=true;buttons();
        status.textContent=reply.detail||'电脑摄像头暂不可用。';
      }
    }else if(reply.direction==='viewer'){
      if(reply.state==='on'&&viewerOn)status.textContent='电脑已打开此设备的摄像头预览。';
      if((reply.state==='off'||reply.state==='error')&&viewerOn){
        stopViewer();
        status.textContent=reply.detail||'电脑已关闭远程摄像头预览。';
      }
    }
  }
  function onClose(){stopAll();status.textContent='连接断开，摄像头已停止。';}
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
    if(!load())return;
    hostOn=!hostOn;buttons();send('host',hostOn);
    if(hostOn){
      video.srcObject=new MediaStream([connection.camera.receiver.track]);video.hidden=false;
      video.play().catch(()=>{});
    }else{video.pause();video.srcObject=null;video.hidden=true;}
    status.textContent=hostOn?'正在打开电脑摄像头…':'电脑摄像头已关闭。';
  };
  viewer.onclick=async()=>{
    if(viewerOn){stopViewer();status.textContent='此设备摄像头已关闭。';return;}
    if(!load())return;
    const to=connection,serial=++request;
    viewerOn=true;buttons();status.textContent='等待此设备的摄像头权限…';
    let stream;
    try{
      stream=await navigator.mediaDevices.getUserMedia({video:{facingMode:{ideal:'environment'},width:{ideal:640},height:{ideal:360},frameRate:{ideal:20,max:24}},audio:false});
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
  panel.addEventListener('close',()=>{if(!panel.open)stopAll();});
  document.addEventListener('visibilitychange',()=>{if(document.hidden)stopAll();});
  window.addEventListener('pagehide',stopAll);
  buttons();
})();
