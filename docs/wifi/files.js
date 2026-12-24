(() => {
  const tools = window.diannowWindowTools;
  if (!tools) return;
  const CHUNK = 32 * 1024, WINDOW = 2 * 1024 * 1024, ACK_EVERY = 256 * 1024;
  const make = (tag, text) => {
    const el = document.createElement(tag);
    if (text) el.textContent = text;
    return el;
  };
  const panel = tools.modal('文件互传');
  panel.id = 'fileTransfer';
  const toolbar = make('div'), status = make('p'), list = make('div');
  toolbar.className = 'transfer-tools'; status.setAttribute('role','status'); list.className = 'transfer-list';
  const pick = make('input'); pick.type = 'file'; pick.hidden = true; pick.multiple = true;
  const upload = make('button','从此设备上传'), reload = make('button','刷新电脑文件');
  const cancel = make('button','取消传输'); cancel.hidden = true;
  const meter = make('progress'); meter.hidden = true; meter.setAttribute('aria-label','传输进度');
  const exportLink = make('a','保存到此设备'); exportLink.hidden = true;
  toolbar.append(upload,reload,cancel,exportLink);
  panel.append(pick,toolbar,status,meter,list);
  const tab = make('button');
  tools.decorate(tab,'files','文件互传',true);
  document.getElementById('workspaceTools').append(tab);

  let channel, transfer, pendingFiles = [], readyFile, files = [], openTimer, wake;
  const formatBytes = bytes => bytes < 1024 ? bytes + ' B' :
    new Intl.NumberFormat('zh-CN',{style:'unit',unit:bytes < 2**20 ? 'kilobyte' : bytes < 2**30 ? 'megabyte' : 'gigabyte',
      maximumFractionDigits:1}).format(bytes / (bytes < 2**20 ? 1024 : bytes < 2**30 ? 2**20 : 2**30));
  function update(){
    const open = channel?.readyState === 'open';
    upload.disabled = reload.disabled = !open || !!transfer;
    cancel.hidden = !transfer;
    meter.hidden = !transfer;
    meter.max = transfer?.size || 1;
    meter.value = transfer?.offset || 0;
    for (const row of list.querySelectorAll('button')) row.disabled = !open || !!transfer;
  }
  function progress(current,offset){
    current.offset = offset;
    if (performance.now()-(current.painted||0) < 160 && offset !== current.size) return;
    current.painted = performance.now();
    const elapsed = Math.max(.15,(current.painted-current.started)/1000);
    meter.value = offset;
    status.textContent = (current.prefix || "") + current.name + ' · ' + formatBytes(offset) + ' / ' + formatBytes(current.size)
      + ' · ' + formatBytes(offset/elapsed) + '/秒';
  }
  function render(page={}){
    list.replaceChildren();
    function browse(title,request,hint){
      const row=make('button');
      row.type='button';
      row.append(make('span',title),make('small',hint));
      row.onclick=()=>{if(!transfer)send('list',request);};
      list.append(row);
    }
    if(page.batch){
      browse(page.folder,{},'返回目录');
      if(page.offset)browse('上一页',{batch:page.batch,offset:Math.max(0,page.offset-32)},'‹');
    }else{
      for(const folder of page.folders||[])browse(folder.name,{batch:folder.id},'打开文件夹 ›');
    }
    if (!files.length && !page.folders?.length) list.append(make('p','暂无可下载文件。'));
    for (const item of files){
      const row = make('button'), title = make('span',item.name), details = make('small',item.group+' · '+formatBytes(item.size));
      row.type = 'button'; row.append(title,details);
      row.onclick = () => download(item);
      list.append(row);
    }
    if(page.more)browse('下一页',{batch:page.batch,offset:page.offset+32},'›');
    update();
  }
  function send(type,details={}){
    if (channel?.readyState !== 'open') throw Error('文件连接已断开');
    channel.send(JSON.stringify({type,...details}));
  }
  function end(){
    const current = transfer;
    transfer = null;
    wake?.();
    update();
    return current;
  }
  async function clearReady(){
    const old = readyFile;
    readyFile = null;
    exportLink.hidden = true;
    exportLink.removeAttribute('href');
    if (old){
      URL.revokeObjectURL(old.url);
      await old.folder.removeEntry(old.temp).catch(()=>{});
    }
  }
  function fail(message){
    const stopped = end();
    pendingFiles = [];
    status.textContent = message;
    if (channel?.readyState !== 'closed') channel?.close();
    if (stopped?.sink){
      stopped.sink.abort().catch(()=>{}).then(()=>stopped.folder?.removeEntry(stopped.temp)).catch(()=>{});
    }
  }
  function connect(){
    if (channel && ['connecting','open'].includes(channel.readyState)) return;
    const peer = window.diannowAccessoryPeer?.('fileTransfer');
    if (!peer){
      status.textContent = '等待电脑连接并加载文件互传功能。';
      update();
      return;
    }
    let current;
    try{current = peer.createDataChannel('diannow-files-v1',{ordered:true});}
    catch{status.textContent = '暂时无法打开文件通道。';return;}
    channel = current;
    current.binaryType = 'arraybuffer';
    current.bufferedAmountLowThreshold = WINDOW / 4;
    current.onbufferedamountlow = () => wake?.();
    current.onopen = () => {
      clearTimeout(openTimer);
      status.textContent = '可一次选多个文件，电脑会按时间和件数自动建文件夹。也可从电脑下载。';
      send('list');update();
    };
    let sequence = Promise.resolve();
    current.onmessage = event => {
      sequence = sequence.then(()=>channel === current && handle(event.data))
        .catch(error=>{if(channel === current) fail(error.message || '文件传输中断。');});
    };
    current.onclose = () => {
      if (channel !== current) return;
      clearTimeout(openTimer);
      channel = null;
      if (transfer) fail('文件连接断开，未完成的文件已取消。');
      else update();
    };
    openTimer = setTimeout(()=>{
      if (channel === current && current.readyState !== 'open') fail('电脑未打开文件通道，请重新连接后再试。');
    },3500);
    update();
  }
  async function capacity(current,limit){
    while (channel?.readyState === 'open' && transfer === current
      && (channel.bufferedAmount > WINDOW/2 || current.sent-current.offset >= limit)){
      await new Promise(resolve=>{
        const timer = setTimeout(done,35);
        function done(){clearTimeout(timer);if(wake===done)wake=null;resolve();}
        wake = done;
      });
    }
    if (transfer !== current || channel?.readyState !== 'open') throw Error('文件传输已取消。');
  }
  async function push(current){
    while (current.sent < current.size){
      await capacity(current,WINDOW);
      const end = Math.min(current.sent+CHUNK,current.size);
      const bytes = await current.file.slice(current.sent,end).arrayBuffer();
      if (transfer !== current) return;
      if (bytes.byteLength !== end-current.sent) throw Error('本地文件尚未完整读取。');
      channel.send(bytes);
      current.sent = end;
    }
    send('finish');
  }
  function nextUpload(batchCount = pendingFiles.length, folder = ""){
    const file = pendingFiles.shift();
    if (!file) return;
    transfer = {direction:'upload',name:file.name,size:file.size,offset:0,sent:0,file,started:performance.now()};
    const batchIndex = batchCount - pendingFiles.length;
    const prefix = batchCount > 1 ? batchIndex + '/' + batchCount + ' · ' : '';
    Object.assign(transfer,{batchCount,batchIndex,prefix,folder});
    status.textContent = prefix + '准备上传 ' + file.name;
    send('upload',{name:file.name,size:file.size,...(batchCount > 1 ? {batchCount,batchIndex} : {})});
    update();
  }
  pick.onchange = () => {
    if (transfer) return;
    pendingFiles = Array.from(pick.files);
    pick.value = '';
    if (!transfer && pendingFiles.length) {
      try{nextUpload();}catch(error){fail(error.message);}
    }
  };
  upload.onclick = () => pick.click();
  reload.onclick = () => send('list');
  cancel.onclick = () => fail('已取消传输。');

  async function download(item){
    if (transfer) return;
    const current = {direction:'download',...item,offset:0,acked:0,parts:[],bytes:0,started:performance.now()};
    transfer = current;update();
    status.textContent = '准备保存 ' + item.name;
    try{
      if (typeof window.showSaveFilePicker === 'function'){
        current.handle = await window.showSaveFilePicker({suggestedName:item.name});
      }else{
        if (!navigator.storage?.getDirectory) throw Error('这个浏览器没有可用的文件保存空间。');
        const root = await navigator.storage.getDirectory();
        current.folder = await root.getDirectoryHandle('diannow-files',{create:true});
        current.temp = Math.floor(Date.now()/1000)+'-'+crypto.randomUUID();
        current.handle = await current.folder.getFileHandle(current.temp,{create:true});
      }
      if (!current.handle.createWritable) throw Error('请使用支持文件分块保存的 Safari 26 或更新版本。');
      const writer = await current.handle.createWritable();
      if (transfer !== current){
        await writer.abort();await current.folder?.removeEntry(current.temp).catch(()=>{});return;
      }
      current.sink = writer;
      send('download',{id:item.id});
    }catch(error){
      if (transfer === current && error.name === 'AbortError'){
        end();status.textContent = '已取消保存。';
      }else if (transfer === current) fail(error.message);
      if (current.folder && current.temp && !current.sink) await current.folder.removeEntry(current.temp).catch(()=>{});
    }
  }
  async function write(current){
    if (!current.bytes) return;
    const count = current.bytes, data = new Blob(current.parts);
    current.parts = [];current.bytes = 0;
    await current.sink.write(data);
    progress(current,current.offset+count);
    if (current.offset-current.acked >= ACK_EVERY && transfer === current){
      current.acked = current.offset;
      send('ack',{offset:current.offset});
    }
  }
  async function handle(data){
    const current = transfer;
    if (data instanceof ArrayBuffer){
      if (current?.direction !== 'download'||!current.sink||!data.byteLength||data.byteLength>CHUNK
          || current.offset+current.bytes+data.byteLength>current.size) throw Error('收到无效的文件分块。');
      current.parts.push(data);current.bytes+=data.byteLength;
      if (current.bytes>=ACK_EVERY) await write(current);
      return;
    }
    const value = JSON.parse(data);
    if (value.type === 'error') throw Error(value.message);
    if (value.type === 'list'){
      files = value.files;render(value);return;
    }
    if (!current) return;
    if (current.direction === 'upload'){
      if (value.type === 'ready' && !current.pushing){
        if (current.batchCount > 1){
          if (!value.folder || (current.folder && current.folder !== value.folder))
            throw Error('电脑端尚未准备好批量接收，请更新电脑端并刷新网页。');
          current.folder = value.folder;
        }
        current.pushing = true;
        push(current).catch(error=>{if(transfer===current)fail(error.message);});
      }else if (value.type === 'ack' && Number.isSafeInteger(value.offset) && current.offset < value.offset && value.offset <= current.sent){
        progress(current,value.offset);wake?.();
      }else if (value.type === 'saved'){
        if (current.batchCount > 1 && (!current.folder || current.folder !== value.folder))
          throw Error('未能确认接收文件夹，请检查电脑端。');
        end();
        status.textContent = '已保存到电脑桌面 · DIANNOW 文件 · '+(current.folder || value.name);
        if (pendingFiles.length) nextUpload(current.batchCount,current.folder);
        else send('list');
      }
    }else if (value.type === 'download' && current.id===value.id && current.size===value.size && current.sink){
      send('ready');
    }else if (value.type === 'finish'){
      await write(current);
      if (current.offset !== current.size || value.size !== current.size) throw Error('下载文件不完整。');
      await current.sink.close();
      current.sink = null;
      if (transfer !== current) return;
      if (current.folder){
        const file = await current.handle.getFile();
        if (file.size !== current.size) throw Error('浏览器保存的文件不完整。');
        await clearReady();
        readyFile = {url:URL.createObjectURL(file),folder:current.folder,temp:current.temp};
        exportLink.href = readyFile.url;exportLink.download = current.name;exportLink.hidden = false;
      }
      send('saved');end();
      status.textContent = current.folder ? '已接收 '+current.name+'，点「保存到此设备」。' : '已保存 '+current.name;
    }
  }
  tab.onclick = () => {
    if (tools.openDialog(panel)){
      connect();
      if (channel?.readyState === 'open' && !transfer) send('list');
    }
  };
  window.addEventListener('pagehide',()=>{
    channel?.close();
    if (readyFile) clearReady();
  });
  update();
})();
