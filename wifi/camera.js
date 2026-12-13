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
  const canvas=make('canvas');canvas.className='camera-canvas';canvas.hidden=true;canvas.setAttribute('aria-hidden','true');
  const stallHint=make('button','画面暂未更新，轻点画面恢复');stallHint.type='button';stallHint.className='camera-stall-hint';stallHint.hidden=true;
  const bar=make('div'), details=make('div'),live=make('span'),sound=make('small'),close=make('button','关闭摄像头');
  const actions=make('div'),night=make('button','夜视: 自动'),light=make('button','屏幕补光'),lightStatus=make('small');
  actions.className='camera-actions';night.type='button';night.hidden=true;light.type='button';light.hidden=true;lightStatus.setAttribute('role','status');
  bar.className='camera-toolbar';live.setAttribute('role','status');close.type='button';
  details.append(live,sound,lightStatus);actions.append(night,light,close);bar.append(details,actions);
  stage.append(video,canvas,stallHint,bar);document.getElementById('glassScreen').append(stage);
  controls.append(host,viewer);panel.append(controls,status);
  const tab=make('button');tools.decorate(tab,'camera','摄像头',true);
  document.getElementById('workspaceTools').append(tab);

  let connection=null,request=0,capture=null,hostOn=false,viewerOn=false,watching=null;
  let cameraRequestId=0,openingHost=null,lightRequested=false,nightMode='auto';
  let hostWaiting=false,hostProgress='',hostStartedAt=0,hostTimeoutMs=0,extendHostWatchdog=null;
  const hostFirstFrameTimeoutMs=23000,hostRecoveryTimeoutMs=54000;
  const hostRecoveryDetail='Windows 正在恢复摄像头服务…';
  const nightOrder=['auto','night','off'];
  const nightLabels={auto:'夜视: 自动',night:'夜视: 黑白',off:'夜视: 原画'};
  const usedTracks=new WeakSet();
  let frameCallback=null,firstFrameTimer=0,statsTimer=0;
  let mirrorTimer=0,mirrorToken=0,mirrorActive=false,mirrorShown=false,mirrorFailed=false,mirrorCtx=null;
  let syncMirror=null,manualRecover=null,afterLight=null,lightTimer=0,lightSettled=false;
  let cameraSample=null;
  const stallHintText='画面暂未更新，轻点画面恢复';
  const touchTapMaxDurationMs=300,touchDoubleTapMaxIntervalMs=360;
  const touchTapMoveTolerancePx=24,touchDoubleTapDistancePx=40,touchSynthesisSuppressMs=500;
  let activeTap=null,lastTap=null,lastTouchDoubleTapAt=-Infinity;
  function resetTapHistory(clearSuppress=false){
    activeTap=null;lastTap=null;
    if(clearSuppress)lastTouchDoubleTapAt=-Infinity;
  }
  function clearCanvas(){
    canvas.hidden=true;
    if(canvas.width||canvas.height){canvas.width=0;canvas.height=0;}
    mirrorCtx=null;
  }
  function stopMirror(){
    mirrorToken++;
    clearTimeout(mirrorTimer);mirrorTimer=0;
    mirrorActive=false;mirrorShown=false;
    clearCanvas();
  }
  function setStallHint(visible,text){
    stallHint.hidden=!visible;
    if(text)stallHint.textContent=text;
    stage.dataset.stalled=visible?'true':'false';
  }
  const suppressedByTouchDoubleTap=()=>performance.now()-lastTouchDoubleTapAt<touchSynthesisSuppressMs;
  const triggerManualRecovery=()=>{
    if(suppressedByTouchDoubleTap())return;
    manualRecover?.(false);
  };
  const triggerLightRecovery=(fromTouch=false)=>{
    if(!lightRequested)return;
    if(!fromTouch&&suppressedByTouchDoubleTap())return;
    manualRecover?.(true);
  };
  function canTrackTouchTap(event){
    if(!hostOn||!lightRequested||document.hidden||stage.hidden)return false;
    const target=event?.target;
    return !target||target===video||target===canvas;
  }
  function findTouch(list,id){
    if(!list||!list.length)return null;
    if(id===undefined)return list[0];
    for(let i=0;i<list.length;i++){
      if(list[i]?.identifier===id)return list[i];
    }
    return null;
  }
  function finishTouchTap(x,y){
    const tap=activeTap;
    activeTap=null;
    if(!tap)return;
    const now=performance.now();
    const duration=now-tap.startAt;
    if(duration<0||duration>touchTapMaxDurationMs||
      Math.hypot(x-tap.startX,y-tap.startY)>touchTapMoveTolerancePx){
      lastTap=null;
      return;
    }
    if(lastTap&&now-lastTap.at>=0&&now-lastTap.at<=touchDoubleTapMaxIntervalMs&&
      Math.hypot(x-lastTap.x,y-lastTap.y)<=touchDoubleTapDistancePx){
      lastTap=null;
      lastTouchDoubleTapAt=now;
      triggerLightRecovery(true);
      return;
    }
    lastTap={at:now,x,y};
  }
  function onPointerDown(event){
    if(event?.pointerType!=='touch')return;
    if(!canTrackTouchTap(event)||event.isPrimary===false){resetTapHistory();return;}
    if(activeTap){
      if(activeTap.source==='pointer')resetTapHistory();
      return;
    }
    if(!Number.isFinite(event.clientX)||!Number.isFinite(event.clientY))return;
    activeTap={source:'pointer',id:event.pointerId,startX:event.clientX,startY:event.clientY,startAt:performance.now()};
  }
  function onPointerMove(event){
    if(event?.pointerType!=='touch')return;
    if(!canTrackTouchTap(event)||event.isPrimary===false){resetTapHistory();return;}
    if(!activeTap||activeTap.source!=='pointer'||activeTap.id!==event.pointerId)return;
    if(!Number.isFinite(event.clientX)||!Number.isFinite(event.clientY))return;
    if(Math.hypot(event.clientX-activeTap.startX,event.clientY-activeTap.startY)>touchTapMoveTolerancePx){
      resetTapHistory();
    }
  }
  function onPointerUp(event){
    if(event?.pointerType!=='touch')return;
    if(!canTrackTouchTap(event)||event.isPrimary===false){resetTapHistory();return;}
    if(!activeTap||activeTap.source!=='pointer'||activeTap.id!==event.pointerId)return;
    if(!Number.isFinite(event.clientX)||!Number.isFinite(event.clientY)){resetTapHistory();return;}
    finishTouchTap(event.clientX,event.clientY);
  }
  function onPointerCancel(event){
    if(event?.pointerType!=='touch')return;
    resetTapHistory();
  }
  function onTouchStart(event){
    if(!canTrackTouchTap(event)){resetTapHistory();return;}
    if(event.touches&&event.touches.length>1){resetTapHistory();return;}
    if(activeTap){
      if(activeTap.source==='touch')resetTapHistory();
      return;
    }
    const point=event.changedTouches?.[0]||event.touches?.[0];
    if(!point||!Number.isFinite(point.clientX)||!Number.isFinite(point.clientY))return;
    activeTap={source:'touch',id:point.identifier,startX:point.clientX,startY:point.clientY,startAt:performance.now()};
  }
  function onTouchMove(event){
    if(!canTrackTouchTap(event)||(event.touches&&event.touches.length>1)){resetTapHistory();return;}
    if(!activeTap||activeTap.source!=='touch')return;
    const point=findTouch(event.changedTouches,activeTap.id)||findTouch(event.touches,activeTap.id);
    if(!point||!Number.isFinite(point.clientX)||!Number.isFinite(point.clientY))return;
    if(Math.hypot(point.clientX-activeTap.startX,point.clientY-activeTap.startY)>touchTapMoveTolerancePx){
      resetTapHistory();
    }
  }
  function onTouchEnd(event){
    if(!canTrackTouchTap(event)||(event.touches&&event.touches.length>0)){resetTapHistory();return;}
    if(!activeTap||activeTap.source!=='touch')return;
    const point=findTouch(event.changedTouches,activeTap.id);
    if(!point||!Number.isFinite(point.clientX)||!Number.isFinite(point.clientY)){resetTapHistory();return;}
    finishTouchTap(point.clientX,point.clientY);
  }
  function onTouchCancel(){
    resetTapHistory();
  }
  video.onclick=triggerManualRecovery;
  canvas.onclick=triggerManualRecovery;
  stallHint.onclick=()=>{resetTapHistory();triggerManualRecovery();};
  video.ondblclick=()=>triggerLightRecovery(false);
  canvas.ondblclick=()=>triggerLightRecovery(false);
  for(const surface of [video,canvas]){
    surface.addEventListener?.('pointerdown',onPointerDown);
    surface.addEventListener?.('pointermove',onPointerMove);
    surface.addEventListener?.('pointerup',onPointerUp);
    surface.addEventListener?.('pointercancel',onPointerCancel);
    surface.addEventListener?.('touchstart',onTouchStart,{passive:true});
    surface.addEventListener?.('touchmove',onTouchMove,{passive:true});
    surface.addEventListener?.('touchend',onTouchEnd,{passive:true});
    surface.addEventListener?.('touchcancel',onTouchCancel,{passive:true});
  }
  window.diannowCameraMetrics=()=>hostOn&&cameraSample?cameraSample:{};
  function buttons(){
    host.textContent=hostOn?'关闭电脑摄像头':'开启电脑摄像头';
    viewer.textContent=viewerOn?'停止共享此设备':'共享此设备摄像头';
    host.setAttribute('aria-pressed',String(hostOn));
    viewer.setAttribute('aria-pressed',String(viewerOn));
  }
  function send(direction,enabled){
    if(connection?.channel.readyState!=='open')return false;
    const message={type:'cameraState',direction,enabled};
    if(direction==='host')message.cameraRequestId=cameraRequestId;
    try{connection.channel.send(JSON.stringify(message));return true;}catch{return false;}
  }
  function showNight(mode){
    nightMode=nightLabels[mode]?mode:'auto';
    night.textContent=nightLabels[nightMode];
    night.setAttribute('aria-pressed',String(nightMode!=='off'));
    night.title=nightMode==='auto'?'自动日夜清晰与彩色夜视增强（点击切换黑白夜视）':
      nightMode==='night'?'高清晰黑白夜视模式（点击切换原画）':'摄像头原画输出（点击开启自动夜视）';
  }
  night.onclick=()=>{
    resetTapHistory();
    if(night.hidden||!hostOn||!connection?.withNight||document.hidden)return;
    const next=nightOrder[(nightOrder.indexOf(nightMode)+1)%nightOrder.length];
    try{
      if(connection.channel.readyState!=='open')throw Error();
      connection.channel.send(JSON.stringify({type:'cameraNight',mode:next,cameraRequestId}));
      showNight(next);
    }catch{lightStatus.textContent='夜视模式未切换，请检查连接。';}
  };
  function showLight(state,detail){
    lightRequested=state==='starting'||state==='on';
    if(!lightRequested){
      resetTapHistory();
      clearTimeout(lightTimer);lightTimer=0;lightSettled=false;
    }else if(state==='on'&&!lightSettled){
      // A compositor can hold the old surface through the panel fade even
      // while decoded and presented frame counters continue to advance.
      lightSettled=true;
      const refresh=afterLight,id=cameraRequestId;
      lightTimer=setTimeout(()=>{
        lightTimer=0;
        if(hostOn&&lightRequested&&id===cameraRequestId&&!document.hidden&&refresh===afterLight)refresh?.();
      },320);
    }
    light.disabled=state==='stopping';
    light.textContent=lightRequested?'关闭补光':'屏幕补光';
    light.setAttribute('aria-pressed',String(lightRequested));
    lightStatus.dataset.state=state;
    const base=detail||({starting:'正在开启屏幕补光…',on:'屏幕补光已开启',
      stopping:'正在关闭屏幕补光…',off:'屏幕补光已关闭',error:'屏幕补光暂不可用。'})[state]||'';
    lightStatus.textContent=state==='on'?base+' · 双击画面可恢复':base;
    if(syncMirror)syncMirror();
    else if(!lightRequested)stopMirror();
  }
  light.onclick=()=>{
    resetTapHistory();
    if(light.hidden||light.disabled||!hostOn||!connection?.withLight||document.hidden)return;
    const enabled=!lightRequested,id=cameraRequestId;
    if(enabled&&!window.confirm('开启屏幕补光？电脑屏幕将逐渐全屏亮白。\n在电脑上按 Esc 键、点击屏幕或关闭摄像头即可退出。'))return;
    if(!hostOn||id!==cameraRequestId||document.hidden)return;
    try{
      if(connection.channel.readyState!=='open')throw Error();
      connection.channel.send(JSON.stringify({type:'cameraLight',enabled,cameraRequestId}));
      showLight(enabled?'starting':'stopping');
    }catch{lightStatus.textContent='补光指令未发送，请检查连接。';}
  };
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
    if(reply?.type!=='cameraStatus')return;
    if(reply.direction!=='viewer'&&reply.cameraRequestId!==undefined&&reply.cameraRequestId!==cameraRequestId)return;
    if(reply.direction==='host'){
      if(!hostOn)return;
      // Legacy hosts can still be acknowledging a previous close.
      if(reply.state==='off'&&reply.cameraRequestId===cameraRequestId){stopHost();return;}
      if(reply.state==='starting'&&reply.cameraRequestId===cameraRequestId&&hostWaiting&&reply.detail){
        hostProgress=reply.detail;
        if(reply.detail===hostRecoveryDetail)extendHostWatchdog?.(reply.cameraRequestId);
        if(hostOn&&hostWaiting){
          live.textContent=hostTimeoutMs>hostFirstFrameTimeoutMs?
            waitingStatus(Math.max(0,performance.now()-hostStartedAt)):reply.detail;
        }
        return;
      }
      if(reply.state==='error'){
        stopHost(reply.detail||'电脑摄像头暂不可用。');
      }
    }else if(reply.direction==='night'&&hostOn&&reply.cameraRequestId===cameraRequestId&&nightLabels[reply.state]){
      showNight(reply.state);
    }else if(reply.direction==='light'&&hostOn&&!light.hidden&&reply.cameraRequestId===cameraRequestId){
      if(reply.state==='off'||reply.state==='error'||lightRequested&&(reply.state==='on'||reply.state==='starting')){
        showLight(reply.state,reply.detail);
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
    openingHost=null;
    resetTapHistory(true);
    if(!hostOn){
      syncMirror=null;manualRecover=null;mirrorFailed=false;stopMirror();setStallHint(false,stallHintText);
      return;
    }
    send('host',false);hostOn=false;hostWaiting=false;hostProgress='';hostStartedAt=0;hostTimeoutMs=0;extendHostWatchdog=null;cameraSample=null;
    syncMirror=null;manualRecover=null;mirrorFailed=false;stopMirror();setStallHint(false,stallHintText);
    close.textContent='关闭摄像头';
    night.hidden=true;showNight('auto');
    light.hidden=true;showLight('');
    clearTimeout(firstFrameTimer);firstFrameTimer=0;
    clearInterval(statsTimer);statsTimer=0;
    if(frameCallback!==null)video.cancelVideoFrameCallback?.(frameCallback);
    frameCallback=null;video.onloadeddata=video.ontimeupdate=null;video.pause();video.srcObject=null;
    stage.hidden=true;window.diannowSetCameraView?.(false);
    if(connection?.withAudio)window.diannowCameraSound?.(false);
    buttons();
    status.textContent=message||'电脑摄像头已关闭。';
    if(message&&!document.hidden)document.getElementById('notice').textContent=message;
  }
  window.diannowStopHostCamera=()=>stopHost();
  function waitingStatus(elapsedMs){
    const seconds=Math.max(0,Math.floor(elapsedMs/1000));
    const limit=Math.round((hostTimeoutMs||hostFirstFrameTimeoutMs)/1000);
    if(hostProgress){
      if(hostTimeoutMs>hostFirstFrameTimeoutMs){
        return hostProgress+(seconds>0?' 已等待 '+seconds+' 秒（最长 '+limit+' 秒），可点击取消':'（最长 '+limit+' 秒，可点击取消）');
      }
      return hostProgress+(seconds>0?'（已等待 '+seconds+' 秒）':'');
    }
    if(seconds<4)return '正在打开电脑摄像头…'+(seconds>0?'（已等待 '+seconds+' 秒）':'');
    if(seconds<10)return '正在等待电脑摄像头首帧… 已等待 '+seconds+' 秒，可点击取消';
    return '电脑摄像头可能正在重新初始化… 已等待 '+seconds+' 秒（最长 '+limit+' 秒），可点击取消';
  }
  function watchFrames(stream,receiver,requestId){
    resetTapHistory(true);
    const started=performance.now();
    hostStartedAt=started;hostTimeoutMs=hostFirstFrameTimeoutMs;
    let currentStream=stream,bindToken=0;
    let presentedCount=0,lastFrameAt=null,sampled=started,sampledFrames=0,lastPresentedFrames=null,lastMediaTime=null;
    let lastRvfcAt=0,lastVideoTime=Number.isFinite(video.currentTime)?video.currentTime:0;
    let displayStallTicks=0,playTriedForStall=false,displayPlayAttempts=0,displayRebindAttempts=0,lastDisplayRecovery=-Infinity;
    let manualPlayTried=false,manualRecoveryAttempts=0,lastManualRecovery=-Infinity;
    const displayRecoveryCooldownMs=4000,maxDisplayPlayAttempts=3,maxDisplayRebindAttempts=2;
    const manualRecoveryCooldownMs=1000,maxManualRecoveryAttempts=4;
    const mirrorPollMs=100,rvfcSilentMs=250;
    const relayed=()=>connection?.relayed?.()===true;
    let delay=relayed()?30:8,readingStats=false,previous=null,lastRepair=-Infinity,timerToken=0;
    const active=()=>hostOn&&cameraRequestId===requestId&&video.srcObject===currentStream;
    function failMirror(){clearTimeout(lightTimer);lightTimer=0;
      mirrorFailed=true;
      stopMirror();
    }
    function drawMirrorFrame(){
      if(!mirrorActive||mirrorFailed||!active()||document.hidden)return false;
      const width=video.videoWidth,height=video.videoHeight;
      if(!width||!height)return false;
      if(video.readyState!==undefined&&video.readyState<2)return false;
      if(!mirrorCtx){
        try{mirrorCtx=canvas.getContext?.('2d',{alpha:false})||null;}catch{mirrorCtx=null;}
      }
      if(!mirrorCtx||typeof mirrorCtx.drawImage!=='function'){
        failMirror();
        return false;
      }
      try{
        if(canvas.width!==width||canvas.height!==height){
          canvas.width=width;
          canvas.height=height;
        }
        mirrorCtx.drawImage(video,0,0,width,height);
      }catch{
        failMirror();
        return false;
      }
      if(!mirrorShown){
        mirrorShown=true;
        canvas.hidden=false;
      }
      return true;
    }
    function scheduleMirrorFallback(){
      clearTimeout(mirrorTimer);mirrorTimer=0;
      if(!mirrorActive||mirrorFailed||!active()||document.hidden)return;
      const token=++mirrorToken;
      function poll(){
        if(token!==mirrorToken||!mirrorActive||mirrorFailed||!active()||document.hidden)return;
        const now=performance.now();
        const rvfcAlive=Boolean(video.requestVideoFrameCallback)&&lastRvfcAt>0&&now-lastRvfcAt<rvfcSilentMs;
        if(!rvfcAlive&&!video.ended){
          const added=consumePlaybackCount();
          const ready=Boolean(video.videoWidth&&video.videoHeight&&
            (video.readyState===undefined||video.readyState>=2));
          const currentTime=video.currentTime;
          const timeAdvanced=ready&&Number.isFinite(currentTime)&&currentTime>lastVideoTime;
          if(timeAdvanced)lastVideoTime=currentTime;
          if(added>0||timeAdvanced)drawMirrorFrame();
          if(added>0&&active())picture(now,added);
        }
        if(token===mirrorToken&&mirrorActive&&!mirrorFailed&&active()&&!document.hidden){
          mirrorTimer=setTimeout(poll,mirrorPollMs);
        }
      }
      mirrorTimer=setTimeout(poll,mirrorPollMs);
    }
    syncMirror=()=>{
      if(!active()||document.hidden||!lightRequested){
        mirrorFailed=false;
        stopMirror();
        return;
      }
      if(mirrorActive||mirrorFailed)return;
      mirrorActive=true;
      mirrorShown=false;
      canvas.hidden=true;
      if(Number.isFinite(video.currentTime)&&video.currentTime>lastVideoTime){
        lastVideoTime=video.currentTime;
      }
      scheduleMirrorFallback();
    };
    function armFirstFrameTimer(delayMs){
      clearTimeout(firstFrameTimer);
      const token=++timerToken;
      firstFrameTimer=setTimeout(()=>{
        if(token===timerToken&&active()&&lastFrameAt===null)stopHost('电脑摄像头首帧超时，已返回桌面。');
      },delayMs);
    }
    armFirstFrameTimer(hostTimeoutMs);
    extendHostWatchdog=id=>{
      if(!active()||id!==requestId||lastFrameAt!==null||!hostWaiting||hostTimeoutMs>=hostRecoveryTimeoutMs)return;
      hostTimeoutMs=hostRecoveryTimeoutMs;
      const remaining=hostTimeoutMs-Math.max(0,performance.now()-started);
      if(remaining<=0){stopHost('电脑摄像头首帧超时，已返回桌面。');return;}
      armFirstFrameTimer(remaining);
    };
    function setDelay(ms){
      try{
        if(receiver&&'jitterBufferTarget' in receiver)receiver.jitterBufferTarget=ms;
        else if(receiver&&'playoutDelayHint' in receiver)receiver.playoutDelayHint=ms/1000;
      }catch{}
    }
    setDelay(delay);
    // Reattaching a receiver can present its cached last picture once.
    // Require another presentation on reopen before declaring the stream live.
    const firstCount=usedTracks.has(receiver.track)?2:1;
    usedTracks.add(receiver.track);
    function picture(now,count=1){
      if(!active()||!video.videoWidth||!video.videoHeight)return;
      presentedCount+=count;
      if(lastFrameAt===null){
        if(presentedCount<firstCount)return;
        timerToken++;
        clearTimeout(firstFrameTimer);firstFrameTimer=0;
        extendHostWatchdog=null;hostWaiting=false;hostProgress='';hostStartedAt=0;hostTimeoutMs=0;
        close.textContent='关闭摄像头';
        live.textContent='电脑摄像头 · '+video.videoWidth+' × '+video.videoHeight;
        night.hidden=connection.withNight!==true;
        light.hidden=connection.withLight!==true;
      }
      lastFrameAt=now;
      displayStallTicks=0;
      playTriedForStall=false;
      manualPlayTried=false;
      setStallHint(false,stallHintText);
    }
    function playbackFrames(){
      const quality=video.getVideoPlaybackQuality?.();
      return quality&&quality.totalVideoFrames-quality.droppedVideoFrames;
    }
    let playbackCount;
    function consumePlaybackCount(){
      if(!Number.isFinite(playbackCount))return 0;
      const count=playbackFrames();
      if(!Number.isFinite(count))return 0;
      const added=count<playbackCount?count:count-playbackCount;
      playbackCount=count;
      return added;
    }
    function attachFrameWatcher(){
      if(frameCallback!==null){
        video.cancelVideoFrameCallback?.(frameCallback);
        frameCallback=null;
      }
      video.onloadeddata=video.ontimeupdate=null;
      lastPresentedFrames=null;
      lastMediaTime=null;
      lastRvfcAt=0;
      playbackCount=playbackFrames();
      const token=++bindToken,boundStream=currentStream;
      const bound=()=>active()&&bindToken===token&&video.srcObject===boundStream;
      if(video.requestVideoFrameCallback){
        function presented(now,metadata){
          if(!bound())return;
          const frames=metadata?.presentedFrames,mediaTime=metadata?.mediaTime;
          const fresh=Number.isFinite(frames)?frames!==lastPresentedFrames:
            !Number.isFinite(mediaTime)||mediaTime!==lastMediaTime;
          if(fresh){
            if(Number.isFinite(frames))lastPresentedFrames=frames;
            if(Number.isFinite(mediaTime))lastMediaTime=mediaTime;
            lastRvfcAt=now;
            const played=playbackFrames();
            if(Number.isFinite(played))playbackCount=played;
            if(Number.isFinite(video.currentTime)&&video.currentTime>lastVideoTime){
              lastVideoTime=video.currentTime;
            }
            if(mirrorActive)drawMirrorFrame();
            picture(now);
          }
          if(bound())frameCallback=video.requestVideoFrameCallback(presented);
        }
        frameCallback=video.requestVideoFrameCallback(presented);
      }else if(!Number.isFinite(playbackCount)){
        let time=-1;
        video.onloadeddata=video.ontimeupdate=()=>{
          if(!bound())return;
          if(video.currentTime>time){
            time=video.currentTime;
            if(Number.isFinite(video.currentTime)&&video.currentTime>lastVideoTime){
              lastVideoTime=video.currentTime;
            }
            if(mirrorActive)drawMirrorFrame();
            picture(performance.now());
          }
        };
      }
    }
    function resumePlayback(){
      try{Promise.resolve(video.play()).catch(()=>{});}catch{}
    }
    function rebindTrack(){
      const track=receiver?.track;
      if(!active()||!track||track.readyState==='ended')return false;
      const wasMirror=mirrorActive;
      if(wasMirror)stopMirror();
      const nextStream=new MediaStream([track]);
      currentStream=nextStream;
      video.srcObject=null;
      video.srcObject=nextStream;
      lastVideoTime=Number.isFinite(video.currentTime)?video.currentTime:0;
      attachFrameWatcher();
      resumePlayback();
      if(wasMirror&&lightRequested){
        mirrorFailed=false;
        syncMirror?.();
      }
      return true;
    }
    afterLight=()=>{
      const now=performance.now();
      if(!active()||lastFrameAt===null||now-lastManualRecovery<1200||now-lastDisplayRecovery<1200)return;
      if(rebindTrack())lastDisplayRecovery=now;
    };
    manualRecover=(force=false)=>{
      if(!active()||document.hidden||lastFrameAt===null)return;
      const now=performance.now();
      const stalled=!stallHint.hidden||now-lastFrameAt>=2000;
      if(!stalled&&!(force&&lightRequested))return;
      if(now-lastManualRecovery<manualRecoveryCooldownMs||manualRecoveryAttempts>=maxManualRecoveryAttempts)return;
      manualRecoveryAttempts++;
      lastManualRecovery=now;
      lastDisplayRecovery=Math.max(lastDisplayRecovery,now);
      displayStallTicks=0;
      setStallHint(true,'正在恢复画面…');
      if(!force&&!manualPlayTried){
        manualPlayTried=true;
        if(lightRequested&&mirrorFailed){
          mirrorFailed=false;
          syncMirror?.();
        }
        resumePlayback();
      }else{
        manualPlayTried=true;
        if(lightRequested&&mirrorFailed)mirrorFailed=false;
        rebindTrack();
        if(lightRequested&&!mirrorActive&&!mirrorFailed)syncMirror?.();
      }
    };
    attachFrameWatcher();
    statsTimer=setInterval(async()=>{
      if(!active()||readingStats)return;
      const now=performance.now();
      if(!video.requestVideoFrameCallback){
        const added=consumePlaybackCount();
        if(added>0)picture(now,added);
      }
      const beforeStatsPresented=presentedCount;
      const rate=Math.max(0,Math.round((presentedCount-sampledFrames)*1000/Math.max(1,now-sampled)));
      sampledFrames=presentedCount;sampled=now;
      if(lastFrameAt===null){
        if(now-started>=hostTimeoutMs){
          stopHost('电脑摄像头首帧超时，已返回桌面。');
          return;
        }
        live.textContent=waitingStatus(now-started);
      }else{
        const stalled=now-lastFrameAt>2000;
        live.textContent='电脑摄像头 · '+video.videoWidth+' × '+video.videoHeight+
          (stalled?' · 画面暂未更新':' · '+rate+' fps');
        setStallHint(stalled,stallHintText);
      }
      if(!receiver?.getStats)return;
      readingStats=true;
      try{
        const stats=await receiver.getStats();
        if(!active())return;
        const inbound=Array.from(stats.values()).find(row=>row.type==='inbound-rtp'&&(row.kind||row.mediaType)==='video'&&
          (!row.trackIdentifier||row.trackIdentifier===receiver.track.id)&&
          !/\/(rtx|red|ulpfec|flexfec-03)$/i.test(stats.get(row.codecId)?.mimeType||''));
        if(!inbound)return;
        const delta=key=>previous&&previous.id===inbound.id&&Number.isFinite(previous[key])&&Number.isFinite(inbound[key])?
          Math.max(0,inbound[key]-previous[key]):null;
        const elapsed=delta('timestamp'),bytes=delta('bytesReceived'),decoded=delta('framesDecoded'),loss=delta('packetsLost'),
          emitted=delta('jitterBufferEmittedCount'),held=delta('jitterBufferDelay');
        const mbps=elapsed>0&&bytes!==null?Math.round(bytes*8/elapsed/10)/100:null;
        const buffer=emitted>0&&held!==null?Math.round(1000*held/emitted):null;
        if(lastFrameAt!==null){
          cameraSample={cameraWidth:video.videoWidth,cameraHeight:video.videoHeight,cameraFps:rate,
            cameraBufferMs:buffer,cameraMbps:mbps,cameraLoss:loss};
          if(now-lastFrameAt<2000&&mbps!==null)live.textContent+=' · '+mbps.toFixed(1)+' Mbps';
        }
        // A lost first keyframe can stall decoding before any picture appears.
        // Ask for an IDR only while compressed video is actually arriving.
        if(bytes>0&&decoded===0&&now-(lastFrameAt??started)>1500&&now-lastRepair>4500){
          lastRepair=now;
          if(connection?.channel.readyState==='open')connection.channel.send(JSON.stringify({type:'cameraRefresh'}));
        }
        // Safari can freeze <video> presentation after host display/exposure changes
        // while WebRTC keeps decoding. Confirm the stall, try play(), then rebind the same track.
        if(lastFrameAt!==null&&decoded>0&&presentedCount===beforeStatsPresented&&now-lastFrameAt>=1000){
          displayStallTicks++;
          if(displayStallTicks>=2&&now-lastFrameAt>=2000&&!document.hidden){
            setStallHint(true,stallHintText);
            if(now-lastDisplayRecovery>=displayRecoveryCooldownMs){
              if(!playTriedForStall&&displayPlayAttempts<maxDisplayPlayAttempts){
                playTriedForStall=true;
                displayPlayAttempts++;
                displayStallTicks=0;
                lastDisplayRecovery=now;
                lastRepair=Math.max(lastRepair,now);
                resumePlayback();
              }else if(displayRebindAttempts<maxDisplayRebindAttempts&&rebindTrack()){
                playTriedForStall=true;
                displayRebindAttempts++;
                displayStallTicks=0;
                lastDisplayRecovery=now;
                lastRepair=Math.max(lastRepair,now);
              }
            }
          }
        }else{
          displayStallTicks=0;
        }
        const late=loss>1||delta('framesDropped')>1;
        previous=inbound;
        if(!Number.isFinite(inbound.jitter))return;
        const floor=relayed()?26:8,ceil=relayed()?96:64;
        const target=Math.round(Math.min(ceil,Math.max(floor,4+inbound.jitter*1600)+(late?18:0)));
        delay=target>=delay?target:Math.max(target,delay-14);
        setDelay(delay);
      }catch{}finally{readingStats=false;}
    },1000);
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
  async function unlockCamera(){
    if(!load())return false;
    const active=connection.channel;
    if(window.diannowUnlockAccessory&&!await window.diannowUnlockAccessory('camera'))return false;
    return panel.open&&!document.hidden&&watching===active&&window.diannowAppChannel?.()===active;
  }
  host.onclick=async()=>{
    if(hostOn){stopHost();return;}
    const pending=unlockCamera();
    openingHost=pending;
    if(!await pending||openingHost!==pending||hostOn)return;
    openingHost=null;
    const receiver=connection.camera.receiver,track=receiver.track;
    cameraRequestId++;
    if(!send('host',true)){status.textContent='电脑操作通道还未就绪。';return;}
    hostOn=true;hostWaiting=true;hostProgress='';buttons();
    sound.dataset.state='starting';sound.textContent=connection.withAudio?'正在开启电脑麦克风…':'';
    if(connection.withAudio)window.diannowCameraSound?.(true);
    panel.close();stage.hidden=false;window.diannowSetCameraView?.(true);
    close.textContent='取消打开';close.focus({preventScroll:true});live.textContent='正在打开电脑摄像头…';
    const stream=new MediaStream([track]),id=cameraRequestId;video.srcObject=stream;watchFrames(stream,receiver,id);
    video.play().catch(()=>{if(hostOn&&cameraRequestId===id&&video.srcObject===stream)stopHost('浏览器未能播放摄像头画面，已返回桌面。');});
  };
  close.onclick=()=>{stopHost(hostWaiting?'已取消打开电脑摄像头。':undefined);tab.focus({preventScroll:true});};
  async function configureUpload(sender,track){
    // Keep the captured dimensions. Leave congestion control and the actual
    // bitrate to WebRTC; Safari may reject unsupported optional parameters.
    if(!sender.getParameters||!sender.setParameters)return;
    try{
      const settings=sender.getParameters();
      if(settings.encodings?.length!==1)return;
      settings.encodings[0].scaleResolutionDownBy=1;
      settings.degradationPreference='maintain-resolution';
      await sender.setParameters(settings);
    }catch{
      if(sender.track!==track)return;
      try{
        const current=sender.getParameters();
        if(current.encodings?.length===1&&current.encodings[0].scaleResolutionDownBy>1){
          current.encodings[0].scaleResolutionDownBy=1;
          await sender.setParameters(current);
        }
      }catch{}
    }
  }
  viewer.onclick=async()=>{
    if(viewerOn){stopViewer();status.textContent='此设备摄像头已关闭。';return;}
    if(!await unlockCamera())return;
    if(viewerOn)return;
    const to=connection,serial=++request;
    viewerOn=true;buttons();status.textContent='等待此设备的摄像头权限…';
    let stream;
    try{
      stream=await navigator.mediaDevices.getUserMedia({video:{facingMode:{ideal:'environment'},width:{ideal:3840},height:{ideal:2160},resizeMode:{ideal:'none'},frameRate:{ideal:30,max:60}},audio:false});
      if(request!==serial||connection!==to||!panel.open){
        stopTrack(stream);if(request===serial)stopViewer();return;
      }
      capture=stream;const track=stream.getVideoTracks()[0];
      try{
        await to.camera.sender.replaceTrack(track);
      }catch(error){
        // Some negotiated encoders reject the native 4K dimensions. Reuse
        // the already-authorized track and retry once within HD bounds.
        if(error.name!=='InvalidModificationError'||!track.applyConstraints||
          request!==serial||connection!==to||!panel.open)throw error;
        const {width,height}=track.getSettings?.()||{};
        const portrait=height>width;
        if(Math.max(width,height)<=1920&&Math.min(width,height)<=1080)throw error;
        await track.applyConstraints({width:{max:portrait?1080:1920},height:{max:portrait?1920:1080},
          frameRate:{ideal:30,max:60}});
        if(request!==serial||connection!==to||!panel.open)throw error;
        await to.camera.sender.replaceTrack(track);
      }
      if(request!==serial||connection!==to||!panel.open){
        stopTrack(stream);if(request===serial)stopViewer();return;
      }
      void configureUpload(to.camera.sender,track);
      track.addEventListener('ended',()=>{if(capture===stream){stopViewer();status.textContent='设备摄像头已停止。';}},{once:true});
      if(!send('viewer',true))throw Error('连接已关闭');
      const {width,height}=track.getSettings?.()||{};
      status.textContent='正在向电脑共享摄像头'+(width&&height?' · 采集 '+width+' × '+height:'')+'…';
    }catch(error){
      stopTrack(stream);
      if(request!==serial)return;
      stopViewer();status.textContent=error.name==='NotAllowedError'?'摄像头权限未开启。':'暂时无法打开此设备的摄像头。';
    }
  };
  tab.onclick=()=>{if(tools.openDialog(panel)&&load()){openingHost=null;status.textContent='请选择摄像头。';}};
  document.addEventListener('visibilitychange',()=>{if(document.hidden)stopAll();});
  window.addEventListener('pagehide',stopAll);
  buttons();showNight('auto');showLight('');
})();
