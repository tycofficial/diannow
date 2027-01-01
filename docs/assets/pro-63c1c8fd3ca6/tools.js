import { node, button, glyph } from './graphics.js'
import { $ } from './panels.js'

const tiers = [['auto','自动'],['480','480p'],['576','1K'],['1080','1080p'],['1440','2K'],['2160','4K']]
export const qualityName = tier => tiers.find(pair => pair[0] === tier)?.[1] || tier + 'p'
const rates = [15,30,60,120].map(x => [x, x + ' 帧'])
const percent = n => Math.round(n * 100) + '%'
const decimal = value => value == null ? '—' : Number(value).toFixed(1)
const shape = (w,h) => w && h ? w + ' × ' + h : '等待画面'

function videoValues(app) {
  const input = app.host?.video || {}
  const stats = app.sample || {}
  const el = app.screen
  return [
    ['源画面', shape(input.sourceWidth,input.sourceHeight)],
    ['浏览器实收', shape(el.videoWidth, el.videoHeight)],
    ['新画面 / 显示', decimal(input.newFrameFps) + ' / ' + decimal(stats.fps) + ' fps'],
    ['设置上限', qualityName(app.profile().tier) + ' · ' + app.rate + ' 帧'],
    ...(input.localLimit ? [['主机降载', '临时目标 15 帧']] : []),
    ['自适应', input.sourceState === 'still' && stats.age < 1350 ? '静止节能' : input.adaptive || '准备中']
  ]
}

export class Tools {
  constructor(app) {
    this.app = app
    this.panel = app.panel
    this.grants = new Map()
  }

  async list(kind) {
    const app = this.app, panel = this.panel
    const windows = kind === 'windows'
    panel.open(kind, windows ? '选择窗口' : '打开应用')
    const search = node('input')
    search.type = 'search'
    search.placeholder = windows ? '查找已打开的窗口' : '查找电脑上的应用'
    search.setAttribute('aria-label',search.placeholder)
    const items = node('div','stack')
    const loading = node('div','empty',windows ? '正在读取窗口' : '正在读取应用')
    items.append(loading)
    if (windows) {
      const header = node('div','button-row')
      header.append(button('返回原桌面', () => app.run(() => app.switch({ mode: 'desktop' })), 'desktop'))
      if (app.mode === 'window') header.append(button('全屏当前窗口', () => {
        panel.close()
        app.focus(true)
      }, 'expand', 'primary'))
      panel.add(header)
      if (app.mode === 'window') {
        const adjust = node('div','button-row')
        adjust.append(...[['focus','激活'],['restore','还原'],['minimize','最小化']].map(([action,label]) =>
          button(label, () => app.run(async () => {
            await app.link.call('windowAction',{ action })
            if (action !== 'minimize') await app.fit()
            panel.close()
          }))))
        panel.add(adjust)
        if (app.link?.popupOpen) {
          const mark = app.link.layerMark
          panel.add(button('关闭当前弹窗',() => app.run(async () => {
            await app.link.call('windowAction',{action:'closePopup',mark})
            panel.close()
          })))
        }
      }
    }
    panel.add(search,items)
    let choices = []
    const show = () => {
      items.replaceChildren()
      const needle = search.value.trim().toLocaleLowerCase()
      const matches = choices.filter(item => (item.title + ' ' + (item.app || '')).toLocaleLowerCase().includes(needle))
      if (!matches.length) {
        items.append(node('div','empty',needle ? '没有匹配的结果' : windows ? '当前没有可选窗口' : '暂未找到应用'))
        return
      }
      for (const item of matches) {
        if (windows) {
          const line = node('div','button-row')
          const pick = focus => app.switch({ mode:'window', ref:item.ref, viewport:app.viewport() },focus)
          const name = item.title || item.app
          const info = item.app + (item.minimized ? ' · 已最小化' : '') + (item.selected ? ' · 当前窗口' : '')
          const normal = panel.row(name,'windows',info,() => pick(false),item.selected)
          const full = button('全屏打开 '+name, () => app.run(() => pick(true)), 'expand', 'icon-only fixed')
          line.append(normal,full)
          items.append(line)
        } else {
          items.append(panel.row(item.title,'apps','',async () => {
            await app.link.call('open',{ ref:item.ref })
            app.toast('已请求打开 ' + item.title)
            setTimeout(() => {
              if (panel.current === kind) app.run(() => this.list('windows'))
            }, 920)
          }))
        }
      }
    }
    const load = async refresh => {
      try {
        const data = await app.link.call(kind,{ refresh })
        if (!items.isConnected) return
        choices = data
        show()
      } catch (e) {
        items.replaceChildren(node('small','warning',e.message),button('重新读取', () => load(true), 'refresh'))
      }
    }
    search.oninput = show
    panel.tool('刷新列表','refresh',() => load(true))
    await load(false)
    if (windows && items.isConnected) {
      panel.explain('选择窗口后自动适配。点击右侧箭头，直接进入无干扰全屏。')
    }
  }

  async display() {
    const app = this.app, panel = this.panel
    panel.open('display','显示器')
    panel.add(panel.row('原电脑桌面','desktop','退出应用窗口，恢复原有布局',() => app.switch({mode:'desktop'})))
    const list = node('div','stack')
    panel.add(list)
    panel.caption('窗口显示')
    panel.add(panel.row('选择应用窗口','windows','按当前设备比例适配',() => this.list('windows')))
    panel.explain('只有选择应用时才尝试启用独立虚拟屏，退出后归还。')
    const monitors = await app.link.call('monitors')
    for (const screen of monitors) {
      const title = (screen.primary ? '主显示器' : screen.virtual ? '虚拟显示器' : '显示器') + ' ' + screen.number
      list.append(panel.row(title,'desktop',shape(screen.width,screen.height) + ' · ' + screen.hz + ' Hz',
        () => app.switch({ mode:'desktop',screen:screen.number })))
    }
  }

  quality() {
    const app = this.app, panel = this.panel
    panel.open('quality','画面与帧率')
    panel.caption('清晰度')
    panel.choices(tiers,app.tier,async tier => {
      const previous = app.tier
      app.tier = tier
      try { await app.apply() } catch (e) { app.tier = previous; throw e }
    })
    panel.explain('1K 为 1024 × 576。实际清晰度取决于源画面和网络。')
    panel.caption('目标帧率')
    panel.choices(rates,app.rate,async rate => {
      const previous = app.rate
      app.rate = rate
      try { await app.apply() } catch (e) { app.rate = previous; throw e }
    })
    if (app.mode === 'window') {
      panel.caption('窗口大小')
      panel.choices([[false,'字号优先'],[true,'按画质展开']],app.pixels,async flag => {
        const before = app.pixels
        app.pixels = flag
        try { await app.fit() }
        catch (e) { app.pixels = before; throw e }
        if (panel.current === 'quality') this.quality()
      })
      if (app.pixels) panel.explain('仅临时调整所选窗口，最长边 2560 像素。字可能变小，退出后还原。')
      else {
        panel.explain('切换清晰度时保持字号。想看到更多内容，可选按画质展开。')
        if (app.viewport().width < app.viewport().height) {
          panel.add(panel.row('窄屏排版','windows',app.compact ? '已开启 · 内容挤压时可切回常规宽度' : '已关闭 · 保留应用原有的最小宽度',async () => {
            app.compact = !app.compact
            try { await app.fit() } catch (e) { app.compact = !app.compact; throw e }
            app.remember()
            if (panel.current === 'quality') this.quality()
          },app.compact))
        }
      }
    }
    if (!app.pixels) panel.slider('窗口字号与界面大小',.75,1.65,.05,app.zoom,percent,async n => {
      app.zoom = n
      app.remember()
      if (app.mode === 'window') await app.fit()
      else app.toast('切换到应用窗口时生效')
    })
    panel.summary(() => videoValues(app))
    panel.add(panel.row('视频模式','movie',app.options.movie ? '已同步增加音画缓冲' : '增加缓冲以减少卡顿',() => {
      app.movie()
      this.quality()
    },app.options.movie))
  }

  peers() {
    const app=this.app, panel=app.panel
    panel.open('peers','在线设备',true)
    const names={iphone:'iPhone',ipad:'iPad',android:'安卓手机',tablet:'平板',win:'Windows 电脑',
      mac:'Mac',computer:'电脑',phone:'手机'}
    const modes={desktop:'电脑桌面',window:'应用窗口',camera:'摄像头',isolated:'仅查看',ready:'已连接',background:'后台待命',waiting:'等待心跳'}
    const list=node('div','peer-list')
    list.setAttribute('aria-live','polite')
    const name=node('input')
    name.type='text'
    name.maxLength=24
    name.autocomplete='off'
    name.placeholder='例如 我的手机'
    name.setAttribute('aria-label','本机名称')
    name.value=app.link?.localLabel || ''
    const form=node('form','peer-name')
    const save=button('保存',()=>{},null,'primary')
    save.type='submit'
    form.append(name,save)
    form.onsubmit=e=>{
      e.preventDefault()
      const owner=app.link
      if (save.disabled || !owner?.ready) return
      save.disabled=true
      app.run(async()=>{
        try {
          await owner.nameDevice(name.value)
          if (app.link===owner) {
            name.blur()
            app.toast(name.value.trim()?'本机名称已更新':'已恢复自动名称')
          }
        } finally { save.disabled=false }
      })
    }
    let last=''
    panel.tick=()=>{
      const devices=app.host?.devices || []
      const stamp=JSON.stringify(devices.map(d=>[d.number,d.name,d.kind,d.mode,d.mine,Math.floor(d.seconds/60)]))
      if (last===stamp) return
      last=stamp
      $('#panelTitle').textContent='在线设备 · '+devices.length+' 台'
      list.replaceChildren(...devices.map(d=>{
        const kind=names[d.kind] || '设备'
        const item=node('div','peer-item')
        const icon=['iphone','android','phone'].includes(d.kind)?'phone':
          ['ipad','tablet'].includes(d.kind)?'tablet':d.kind?'desktop':'peers'
        const label=node('div')
        const duplicate=d.name && devices.some(x=>x.number!==d.number && x.name===d.name)
        const title=node('strong','',d.name ? d.name+(duplicate?' · '+d.number:'') : kind+' '+d.number)
        const minutes=Math.floor(d.seconds/60)
        const age=minutes<1?'刚刚连接':minutes<60?'已连接 '+minutes+' 分钟':'已连接 '+Math.floor(minutes/60)+' 小时 '+minutes%60+' 分钟'
        label.append(title,node('small','',(d.name?kind+' · ':'')+(modes[d.mode] || '已连接')+' · '+age))
        item.append(glyph(icon,21),label,node('span',d.mine?'self':d.mode==='waiting'?'pending':'other',d.mine?'本机':d.mode==='waiting'?'确认中':'在线'))
        return item
      }))
    }
    panel.add(list)
    panel.caption('本机名称')
    panel.add(form)
    panel.explain('其他已连接的设备可以看到这个名称。清空后保存即可恢复自动名称。同一浏览器的多个标签页只计一次。')
    panel.tick()
  }

  diagnostics() {
    const app = this.app, panel = this.panel
    panel.open('health','连接状态',true)
    panel.summary(() => {
      const v = app.host?.video || {}, st = app.sample || {}
      const clock = app.link?.playout
      const measured = clock?.estimate?.(performance.now())
      return [
        ...videoValues(app),
        ['网络往返', decimal(st.ice) + ' ms'],
        [st.measuredInput ? '操作往返' : '控制通道往返', decimal(st.latency) + ' ms'],
        ['发送 / 解码', decimal(v.deliveryFps) + ' / ' + decimal(st.received) + ' fps'],
        st.freezeTotal == null ? ['本次采样卡顿',String(st.freeze ?? '—')]
          : ['本次连接停顿',st.freezeTotal+' 次'+(st.freezeMs == null ? '' : ' · 共 '+decimal(st.freezeMs/1000)+' 秒')],
        ['编码 / 解码', decimal(v.encodeMs) + ' / ' + decimal(st.decode) + ' ms'],
        ['接收速率',decimal(st.bitrate) + ' Mbps'],
        ['接收缓冲',st.buffer == null ? '暂无样本' : decimal(st.buffer) + ' ms'],
        ['距上次显示', st.age == null ? '等待画面' : decimal(st.age) + ' ms'],
        ['采集进程重启', String(v.workerRestarts ?? '—')],
        ['原位恢复',String(v.sameSourceRefresh ?? '—')],
        ['备用编码',v.previewActive ? '正在接替' : v.previewCount!=null ? v.previewCount+' 次' : '—'],
        ...(app.options?.movie && app.options.sound ? [['音画偏差估计', measured!=null
          ? (Math.abs(measured)<5 ? '小于 5 ms' : '声音'+(measured<0?'早':'晚')+Math.abs(measured)+' ms')
          : '暂无样本']] : []),
        ['远控进程优先级', app.host?.highPriority ? '高' : '系统默认'],
        ['本次采样丢包',String(st.loss ?? '—')],
        ['采集 / 编码器',(v.backend || '—') + ' / ' + (v.encoder || '—')],
        ['媒体路径', app.host?.link?.route ? '直连 · ' + app.host.link.route : '协商中'],
        ['处理器上限', app.host?.power?.cpuMaxPercent ? app.host.power.cpuMaxPercent + '%' : '—']
      ]
    })
    panel.add(button('重新请求画面',() => {
      app.link?.ctl?.send({ op:'refresh', restart:true })
      panel.close()
    },'refresh'),button('重新连接电脑',() => app.reconnect(),'signal','primary'))
  }

  settings() {
    const app = this.app, panel = this.panel
    panel.open('settings','设置')
    panel.add(panel.row('画面与帧率','quality',qualityName(app.tier) + ' · ' + app.rate + ' 帧',() => this.quality()))
    panel.slider('触控板灵敏度',.4,2.4,.1,app.pointer.speed,percent,speed => {
      app.pointer.speed = speed
      app.remember()
    })
    panel.explain(app.pointer.pad
      ? '触控板模式下，单指移动鼠标，双指滑动滚动页面。双指轻点是右键。'
      : '单指滑动滚动页面，长按再移动可拖动。双指轻点是右键。')
    panel.add(panel.row('连接状态','signal','查看实际分辨率、帧率和延迟',() => this.diagnostics()))
    panel.add(panel.row('电源与静音','power','伪关机、待命与紧急关机',() => this.power()))
    panel.add(panel.row('重新连接','refresh','重新与这台电脑建立直连',() => app.reconnect()))
    panel.add(button('重新配对此浏览器',() => app.run(async () => {
      if (await app.popups.confirm('重新配对','需要再次输入远控密码。原授权会保留到新配对完成。','重新配对')) app.reconnect(true)
    }),null,'flat'))
    panel.explain('Diannow Pro · 直连桌面')
  }

  async power() {
    const app = this.app, panel = this.panel
    const current = app.host?.power || {}
    panel.open('power','电源与静音')
    const set = mode => app.run(async () => {
      const result = await app.link.call('power',{mode})
      panel.close()
      app.onPower(result)
    })
    panel.add(panel.row('正常运行','desktop','保留当前电源计划',() => set('normal'),current.mode==='normal'))
    panel.add(panel.row('静音伪关机','moon','请求关闭屏幕，保持可操作',() => set('quiet'),current.mode==='quiet'))
    panel.add(panel.row('深度伪关机','power','暂停音视频与控制，保留连接等待唤醒',() => set('deep'),current.mode==='deep'))
    panel.explain('待命不会让 Windows 休眠。开盖时需要先在本机解锁。')
    if (current.audioWarning) panel.explain(current.audioWarning)
    else if (current.mutedSpeakers) panel.explain('内置扬声器已静音，远端声音由网页单独控制。')
    if (current.error) panel.explain(current.error)
    if (current.scheduled) panel.explain('工作日 22:30 至次日 08:00 处理器上限为 5%，其他时间为 25%。')
    panel.add(button('紧急关机',() => app.run(async () => {
      const request = await app.link.call('powerOffPrepare')
      const confirm = await app.popups.confirm('确定关闭这台电脑？','关机后将无法远程连接或唤醒，未保存的工作可能丢失。请在 18 秒内确认。','确认关机',true)
      if (!confirm) return
      await app.link.call('powerOffConfirm',{token:request.token})
      app.stop('电脑正在关机','重新开机后才能连接')
    }),'power','danger'))
  }

  async grant(purpose) {
    if (this.grants.get(purpose) > performance.now()) return true
    const app = this.app
    const password = await app.popups.password(purpose === 'camera' ? '验证后查看摄像头' : '验证后向电脑播放音频')
    if (!password) return false
    const { validFor } = await app.link.call('grant',{purpose,password})
    this.grants.set(purpose,performance.now() + (validFor-3) * 1000)
    return true
  }

  async camera() {
    const app = this.app,panel = this.panel
    panel.open('camera','摄像头')
    if (app.mode==='camera') {
      panel.add(button('返回桌面并关闭摄像头',() => app.run(() => app.switch({mode:'desktop'})),'desktop','primary'))
      panel.add(panel.row('低光增强','moon','仅提高画面亮度',async () => {
        const state = await app.link.call('enhance',{value:!app.night})
        app.night = state.enhanced
        this.camera()
      },app.night))
    } else {
      panel.explain('验证附加功能密码后才能打开摄像头。离开摄像头画面时会释放设备。')
      panel.add(button('打开摄像头',() => app.run(async () => {
        if (await this.grant('camera')) await app.switch({mode:'camera'})
      }),'camera','primary'))
    }
  }

  shortcuts() {
    const app = this.app, panel = this.panel
    panel.open('shortcuts','快捷操作',true)
    const shortcuts = [['复制',['ControlLeft','KeyC']],['粘贴',['ControlLeft','KeyV']],
      ['剪切',['ControlLeft','KeyX']],['全选',['ControlLeft','KeyA']],['撤销',['ControlLeft','KeyZ']],
      ['切换窗口',['AltLeft','Tab']],['显示桌面',['MetaLeft','KeyD']],['任务管理器',['ControlLeft','ShiftLeft','Escape']],
      ['切换输入法',['MetaLeft','Space']],['按下 Esc',['Escape']],['按下 F11',['F11']]]
    for (let n=0;n<shortcuts.length;n+=2) {
      const row = node('div','button-row')
      for (const [label,codes] of shortcuts.slice(n,n+2)) row.append(button(label,() => {
        app.link.input('key',{do:'combo',codes})
        panel.close()
      }))
      panel.add(row)
    }
    panel.add(panel.row('输入文字','text','使用当前设备的输入法或粘贴文字',() => app.text()))
    panel.add(panel.row('文件互传','file','选择多个文件一次发送',() => app.tool('files')))
    panel.add(panel.row('发送音频','note','向电脑实体扬声器播放本地音频',() => this.speaker()))
    panel.add(panel.row('麦克风帮助','mic','检查当前浏览器权限',() => app.helpMic()))
  }

  async speaker() {
    const app = this.app,panel = this.panel
    panel.open('speaker','发送音频',true)
    if (app.playback) {
      panel.add(button('停止播放',() => app.run(async () => { await this.stopSpeaker(); this.speaker() }),'mute','danger'))
      return
    }
    if (app.host?.power?.mode !== 'normal') {
      panel.explain('当前为静音模式，不能使用实体扬声器。')
      return
    }
    panel.explain('播放时会暂停本机麦克风共享，所选文件会在远程电脑上发出声音。')
    panel.add(button('选择本地音频文件',() => $('#music').click(),'note','primary'))
  }

  async broadcast(file) {
    const app = this.app, connection = app.link
    if (!file || app.playback || !await this.grant('speaker')) return
    if (!await app.popups.confirm('在电脑上播放？',file.name + ' 将通过实体扬声器播放，请确认周围环境允许。','开始播放')) return
    const allowed = () => connection === app.link && connection.ready && app.online && !app.paused &&
      app.access === 'control' && app.host?.power?.mode === 'normal'
    if (!allowed() || app.playback) return
    const ctx = new AudioContext()
    const url = URL.createObjectURL(file)
    const media = new Audio(url)
    const item = app.playback = { ctx,media,url,connection }
    connection.playing = true
    try {
      const destination = ctx.createMediaStreamDestination()
      ctx.createMediaElementSource(media).connect(destination)
      item.track = destination.stream.getAudioTracks()[0]
      if (connection.microphone || connection.requesting) await connection.mic(false)
      if (!allowed() || app.playback !== item) throw new Error('已停止播放')
      await ctx.resume()
      if (!allowed() || app.playback !== item) throw new Error('已停止播放')
      await connection.call('audio',{role:'speaker',enabled:true})
      if (!allowed() || app.playback !== item) throw new Error('已停止播放')
      await connection.voice.sender.replaceTrack(item.track)
      media.onended = () => { if (app.playback === item) app.run(() => this.stopSpeaker()) }
      media.onerror = media.onended
      if (!allowed() || app.playback !== item) throw new Error('已停止播放')
      await media.play()
      if (app.playback === item) this.speaker()
    } catch (e) {
      if (app.playback !== item) return
      await this.stopSpeaker()
      throw e
    }
  }

  async stopSpeaker(restore = true) {
    const app = this.app
    if (!app.playback) return
    const { ctx,media,url,connection,track } = app.playback
    app.playback = null
    connection.playing = false
    media.onended = media.onerror = null
    media.pause()
    track?.stop()
    URL.revokeObjectURL(url)
    const close = ctx.close().catch(() => {})
    if (connection.voice?.sender.track === track && track) {
      connection.voice.sender.replaceTrack(null).catch(() => {})
    }
    if (connection.ready) await connection.call('audio',{role:'speaker',enabled:false}).catch(() => {})
    await close
    if (restore && app.link === connection && connection.ready && app.online && !app.paused &&
      app.options.mic && !app.playback && app.access === 'control') await connection.mic(true)
  }
}
