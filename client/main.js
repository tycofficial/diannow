import { Link, clearDirectRetry, markDirectRetry } from './session.js'
import { fitsScreen } from './display.js'
import { button, glyph, node } from './graphics.js'
import { Keyboard, Pointer, draggable } from './input.js'
import { $, Drawer, Popups, Progress } from './panels.js'
import { Transfers } from './transfers.js'
import { Tools, qualityName } from './tools.js'
import { installUsage, openUsage } from './usage.js'

const finite = (n, lo, hi) => Number.isFinite(n) && n >= lo && n <= hi
const names = { desktop:'电脑桌面', window:'应用窗口', isolated:'独立虚拟屏', camera:'摄像头', off:'电脑桌面' }
const view = document.body
const root = document.documentElement
const frame = () => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))
const decimal = n => Math.round(n || 0).toString()
const setting = key => { try { return JSON.parse(localStorage.getItem(key)) || {} } catch { return {} } }

function visualBounds() {
  const size = window.visualViewport
  for (const [key, pixels] of [['vw',size?.width || innerWidth],['vh',size?.height || innerHeight],
      ['dx',size?.offsetLeft || 0],['dy',size?.offsetTop || 0]]) root.style.setProperty('--'+key, pixels + 'px')
}

const HOST_MIC_DISABLED_RE = /这台设备已被主机停用麦克风|(?:已被主机停用|主机已停用).*麦克风|麦克风.*(?:已被主机停用|被主机停用)/
const HOST_MIC_BUSY_RE = /(?:另一台|其他|其它)设备.*(?:使用|占用).*麦克风|[两双2]\s*[台路].*(?:麦克风|已满|占满|正在使用|已在使用|在用|上限|不同设备)|麦克风.*(?:[两双2]\s*[台路]|已满|占满|上限|名额|重复(?:占用|开启|使用))|重复(?:占用|开启|使用).*麦克风|(?:同一台?|同)(?:设备|浏览器).*(?:麦克风|重复|正在使用|已经?在使用|已经?开启|占用|标签页|一路)|麦克风.*(?:同一台?|同)(?:设备|浏览器)|(?:这台|这个|该|本|当前|此)(?:设备|浏览器).*(?:正在使用|已经?在使用|已经?开启|重复|同时.*(?:多|[两2])|(?:另一(?:个)?|其他|其它|旧)(?:标签页|页面|连接|会话)|只能(?:同时)?(?:开启|使用)?一路|仅(?:同时)?(?:支持|允许)一路|(?:已经?|正在)占用).*麦克风|(?:另一(?:个)?|其他|其它|旧)(?:标签页|页面|连接|会话).*(?:使用|开启|占用).*麦克风|麦克风.*(?:另一(?:个)?|其他|其它|旧)(?:标签页|页面|连接|会话)/
const HOST_AUDIO_UNAVAILABLE_RE = /未找到对应的虚拟音频线|找不到支持\s*48\s*kHz\s*的指定音频设备|无法切换系统音频设备|系统音频服务不可用|虚拟音频|虚拟麦克风|vb-audio|cable\s*(?:input|output)/i
const HOST_VIEW_ONLY_RE = /当前仅能查看/
const INSECURE_MIC_RE = /请.*HTTPS|非安全|不安全页面|only secure origins|insecure\s+origin/i
const NO_MIC_API_RE = /不提供麦克风|缺少.*录音接口|没有提供.*录音接口|getUserMedia.*(?:is not a function|undefined|not supported)|reading ['"]getUserMedia['"]/i
const REFUSED_MIC_RE = /permission\s*denied|not\s*allowed|拒绝.*麦克风|麦克风.*拒绝/i
const NOT_FOUND_MIC_RE = /requested device not found|no.*microphone|没有找到麦克风|找不到麦克风/i
const LOCAL_BUSY_MIC_RE = /could not start audio source|device in use|hardware error|麦克风已断开|被.*占用|无法启动.*麦克风/i
const LINK_WAIT_RE = /连接尚未就绪|主机响应超时|请等待电脑连接|连接已结束|等待超时/
const MEDIA_ERROR_NAMES = new Set([
  'NotAllowedError', 'PermissionDeniedError', 'SecurityError',
  'NotFoundError', 'DevicesNotFoundError',
  'NotReadableError', 'TrackStartError', 'AbortError',
  'OverconstrainedError', 'ConstraintNotSatisfiedError'
])

function micEnvironment() {
  const nav = typeof navigator === 'object' && navigator ? navigator : null
  const isSecure = typeof globalThis.isSecureContext === 'boolean'
    ? globalThis.isSecureContext
    : (typeof globalThis.window?.isSecureContext === 'boolean' ? globalThis.window.isSecureContext : true)
  return {
    hasApi: typeof nav?.mediaDevices?.getUserMedia === 'function',
    isSecure,
    userAgent: typeof nav?.userAgent === 'string' ? nav.userAgent : ''
  }
}

function detectMicBrowser(userAgent = '') {
  const ua = String(userAgent || '')
  const android = /Android/i.test(ua)
  const wps = /\b(?:wps|wpsoffice|kingsoft|moffice)\b|wps\s*office|cn\.wps\./i.test(ua)
  const doubao = /doubao|豆包|com\.larus\.nova/i.test(ua)
  const webview = wps || doubao || /;\s*wv\)|\bwebview\b|bytedancewebview/i.test(ua)
  const app = wps ? 'wps' : doubao ? 'doubao' : ''
  const appName = wps ? 'WPS' : doubao ? '豆包' : ''
  return { android, wps, doubao, webview, app, appName }
}

const finishSentence = text => (text && /[。！？.]$/.test(text) ? text : text + '。')

export function diagnoseMic(error, options = {}) {
  const micActive = Boolean(options?.micActive)
  const env = { ...micEnvironment(), ...options }
  const browser = detectMicBrowser(env.userAgent)
  const appTarget = browser.appName || 'WPS 或豆包'

  if (micActive) {
    return {
      kind: 'active',
      summary: '已连接电脑麦克风。',
      hints: ['当前麦克风已正常工作，无需修改权限。如需暂停，可点击下方按钮关闭。'],
      canRetry: true,
      retryLabel: '关闭麦克风',
      toast: ''
    }
  }

  const name = typeof error?.name === 'string' ? error.name : ''
  const message = typeof error === 'string'
    ? error.trim()
    : (typeof error?.message === 'string' ? error.message.trim() : '')

  if (HOST_MIC_DISABLED_RE.test(message)) {
    const reason = message.replace(/[。！？.]+$/, '') || '这台设备已被主机停用麦克风'
    return {
      kind: 'hostDisabled',
      summary: finishSentence(reason),
      hints: ['这台设备的远程麦克风已被主机停用，不影响桌面画面和电脑声音。如需恢复，请在主机端重新启用。'],
      canRetry: false,
      retryLabel: '',
      toast: /桌面画面|电脑声音/.test(reason) ? reason : reason + '，不影响桌面画面和电脑声音'
    }
  }

  if (HOST_MIC_BUSY_RE.test(message)) {
    const reason = message.replace(/[。！？.]+$/, '') || '当前无法占用主机麦克风'
    return {
      kind: 'hostBusy',
      summary: finishSentence(reason),
      hints: ['浏览器已取得录音输入，主机最多同时允许两台不同设备使用麦克风。请先关闭不用的那台设备或旧标签页的麦克风，再回到此处点击下方重试，无需修改系统或浏览器权限。'],
      canRetry: true,
      retryLabel: '重试麦克风',
      toast: /关闭/.test(reason) && /重试/.test(reason)
        ? reason
        : reason + '，请先关闭不用的设备或旧标签页的麦克风再重试'
    }
  }

  if (HOST_AUDIO_UNAVAILABLE_RE.test(message)) {
    const summary = message && message !== '电脑虚拟音频设备不可用'
      ? '电脑虚拟音频设备不可用：' + finishSentence(message)
      : '电脑虚拟音频设备不可用。'
    return {
      kind: 'hostAudio',
      summary,
      hints: ['浏览器已取得录音输入，问题出在电脑端虚拟音频设备。请检查电脑的 VB-Audio Virtual Cable 是否已安装、启用并设为 48 kHz，恢复后回到此处点击下方重试，无需修改本机权限。'],
      canRetry: true,
      retryLabel: '重试麦克风',
      toast: '电脑虚拟音频设备不可用，可在右侧「快捷键」查看帮助'
    }
  }

  if (HOST_VIEW_ONLY_RE.test(message)) {
    return {
      kind: 'hostPermission',
      summary: '当前仅可查看，暂无法开启麦克风。',
      hints: ['等待恢复控制权限后再点击下方重试，无需修改系统或浏览器权限。'],
      canRetry: true,
      retryLabel: '重试麦克风',
      toast: '当前仅可查看，暂无法开启麦克风'
    }
  }

  if (env.isSecure === false || (name === 'SecurityError' && /https|secure|insecure|安全/i.test(message)) || INSECURE_MIC_RE.test(message)) {
    return {
      kind: 'insecure',
      summary: '当前不是安全页面（HTTPS），浏览器禁止网页访问麦克风。',
      hints: [browser.android
        ? '网页麦克风只能在 HTTPS 安全页面使用。请确认原网址以 https:// 开头，复制原网址后用已允许麦克风的 Chrome 打开测试。'
        : '网页麦克风只能在 HTTPS 安全页面使用。请确认原网址以 https:// 开头，在 Safari、Chrome 或 Edge 中打开。'],
      canRetry: false,
      retryLabel: '',
      toast: '非 HTTPS 安全页面无法使用麦克风，可在右侧「快捷键」查看帮助'
    }
  }

  if (!env.hasApi || (!MEDIA_ERROR_NAMES.has(name) && NO_MIC_API_RE.test(message))) {
    const prefix = browser.appName ? browser.appName + '内置浏览器' : browser.webview ? '当前内置浏览器' : '当前浏览器'
    return {
      kind: 'noApi',
      summary: prefix + '缺少网页录音接口，无法直接调用麦克风。',
      hints: browser.android
        ? [
          '这是内置页面本身未提供网页录音接口，仅改权限通常无法解决。',
          '请点击下方「复制原网址」，改用已允许麦克风的 Chrome 打开同一原网址测试。'
        ]
        : ['请点击下方「复制原网址」，改用 Safari、Chrome 或 Edge 打开同一原网址。'],
      canRetry: false,
      retryLabel: '',
      toast: '当前浏览器缺少录音接口，可在右侧「快捷键」查看帮助'
    }
  }

  if (['NotAllowedError', 'PermissionDeniedError', 'SecurityError'].includes(name) || REFUSED_MIC_RE.test(message)) {
    const prefix = browser.appName ? browser.appName + '内置浏览器' : browser.webview ? '当前内置浏览器' : '浏览器'
    const summary = name === 'SecurityError'
      ? prefix + '的页面安全策略阻止了麦克风请求。'
      : prefix + '拒绝了网站的麦克风请求。'
    return {
      kind: 'refused',
      summary,
      hints: browser.android
        ? [
          'Android 排查：请先打开系统「麦克风」总开关，再到系统设置 → 应用权限中允许 ' + appTarget + ' 使用麦克风（系统权限与网页权限分开管理）。',
          '若内置页无法弹出授权框，请点击下方「复制原网址」，用已允许麦克风的 Chrome 打开同一原网址测试。'
        ]
        : ['应用系统权限与网页权限分开管理。请检查系统麦克风权限与当前网站权限；若内置页无法弹出授权框，请复制原网址改用 Safari、Chrome 或 Edge 打开。'],
      canRetry: true,
      retryLabel: '重新请求授权',
      toast: '浏览器拒绝了麦克风请求，可在右侧「快捷键」查看帮助'
    }
  }

  if (['NotFoundError', 'DevicesNotFoundError'].includes(name) || NOT_FOUND_MIC_RE.test(message)) {
    return {
      kind: 'notFound',
      summary: '没有找到可用的麦克风设备。',
      hints: browser.android
        ? [
          '请确认本机麦克风或外接耳麦正常，并检查系统「麦克风」总开关与 ' + appTarget + ' 的应用麦克风权限。',
          '若内置页仍无法识别，请复制原网址用已允许麦克风的 Chrome 测试同一原网址。'
        ]
        : ['请检查本机麦克风或外接耳麦是否已连接且未被系统禁用，确认后再点击下方重试。'],
      canRetry: true,
      retryLabel: '重新请求麦克风',
      toast: '未找到可用麦克风，可在右侧「快捷键」查看帮助'
    }
  }

  if (['NotReadableError', 'TrackStartError', 'AbortError', 'OverconstrainedError', 'ConstraintNotSatisfiedError'].includes(name)
      || LOCAL_BUSY_MIC_RE.test(message)) {
    const constrained = name === 'OverconstrainedError' || name === 'ConstraintNotSatisfiedError'
    return {
      kind: 'localBusy',
      summary: constrained
        ? '本机麦克风不支持当前录音参数或暂时不可用。'
        : '本机麦克风可能被其他程序独占，或录音硬件暂时无法启动。',
      hints: browser.android
        ? [
          '请先关闭本机正在使用麦克风的其他应用（如语音助手、录音、通话或豆包语音），并确认系统「麦克风」总开关与 ' + appTarget + ' 应用权限已开启。',
          '若内置页仍失败，请复制原网址用已允许麦克风的 Chrome 测试同一原网址。'
        ]
        : ['请先关闭本机正在占用麦克风的其他程序（如会议、语音或录音软件），确认未被独占后再点击下方重试。'],
      canRetry: true,
      retryLabel: '重新请求麦克风',
      toast: '本机麦克风可能被其他程序独占，可在右侧「快捷键」查看帮助'
    }
  }

  if (!name && !message) {
    return {
      kind: 'idle',
      summary: '麦克风未开启。',
      hints: browser.android
        ? ['需要语音输入时可点击下方按钮开启。如在内置页中无法弹出授权框，请检查系统「麦克风」总开关与 ' + appTarget + ' 应用权限，或复制原网址用已允许麦克风的 Chrome 测试同一原网址。']
        : ['需要向电脑发送语音时，可点击下方按钮开启麦克风。'],
      canRetry: true,
      retryLabel: '重新请求授权',
      toast: ''
    }
  }

  return {
    kind: 'other',
    summary: message ? finishSentence(message) : '麦克风未能开启。',
    hints: LINK_WAIT_RE.test(message)
      ? ['当前与电脑的连接尚未就绪或响应超时，请稍后点击下方重试。']
      : browser.android
        ? [
          '请检查系统「麦克风」总开关及 ' + appTarget + ' 应用麦克风权限。',
          '若内置页无法弹出授权框，请点击下方「复制原网址」，用已允许麦克风的 Chrome 打开同一原网址测试。'
        ]
        : ['请检查麦克风权限或电脑连接状态；若内置浏览器受限，可复制原网址改用 Safari、Chrome 或 Edge 打开。'],
    canRetry: true,
    retryLabel: '重新请求麦克风',
    toast: '麦克风未连接，可在右侧「快捷键」查看帮助'
  }
}

export function micErrorToast(error, options = {}) {
  return diagnoseMic(error, { ...options, micActive: false }).toast || '麦克风未连接，可在右侧「快捷键」查看帮助'
}

export class Studio {
  constructor() {
    this.screen = $('#screen')
    this.stage = $('#stage')
    this.mode = 'off'
    this.rate = 60
    this.tier = 'auto'
    this.pixels = false
    this.compact = true
    this.zoom = matchMedia('(min-width: 760px)').matches ? 1.2 : 1.1
    this.options = { sound: true, mic: true, movie:false, profile: () => this.profile() }
    this.access = 'locked'
    this.online = false
    this.attempt = 0
    this.fails = 0
    this.focused = false
    this.combined = false
    this.paused = false
    this.right = false
    this.micActive = false
    this.buttons = {}
    this.popups = new Popups()
    this.progress = new Progress()
    this.panel = new Drawer(this)
    this.tools = new Tools(this)
    this.files = new Transfers(this)
    const input = (op,data) => this.link?.input(op,data)
    this.pointer = new Pointer(this.stage,this.screen,$('#pointer'),input,v => this.rightClick(v),
      () => this.link?.cancelMotion?.())
    this.keys = new Keyboard($('#keyboard'), input, () => this.run(() => this.text()),
      () => this.keyboard(false), () => this.online && !this.pointer.free && !this.panel.current && !this.usage?.open && !$('#modal').open &&
        !document.hidden && !this.switching && !this.resuming && !this.paused && this.link?.ready &&
        !this.link.hold && !this.link.stopped && this.access === 'control' && this.progress.container.hidden)
    const saved = setting('pro.preferences')
    if (saved.compact === false) this.compact = false
    if (finite(saved.zoom,.75,1.65)) this.zoom = saved.zoom
    if (finite(saved.speed,.4,2.4)) this.pointer.speed = saved.speed
    if ([15,30,60,120].includes(saved.rate)) this.rate = saved.rate
    this.initTools()
    this.events()
    this.render('connecting','连接中')
    this.connect()
  }

  remember() {
    try { localStorage.setItem('pro.preferences',JSON.stringify({
      speed:this.pointer.speed,zoom:this.zoom,rate:this.rate,compact:this.compact })) } catch {}
  }

  initTools() {
    const make = (target,id,label,icon,style='') => {
      const b = button(label, e => {
        if (e.detail) b.blur()
        this.run(() => this.tool(id))
      },icon,style)
      b.dataset.tool = id
      target.append(b)
      ;(this.buttons[id] ||= []).push(b)
    }
    const left = $('#left'), right = $('#right')
    make($('#switcher'),'desktop','桌面','desktop')
    make($('#switcher'),'windows','应用窗口','windows')
    make($('#headerTools'),'peers','在线设备','peers','peer-count')
    make($('#headerTools'),'focus','无干扰模式','focus','icon-only')
    make($('#headerTools'),'full','网页全屏','expand','icon-only')
    $('#health').onclick = () => this.tools.diagnostics()

    make(left,'desktop','桌面','desktop')
    make(left,'windows','窗口','windows')
    make(left,'apps','应用','apps')
    make(left,'display','显示器','desktop')
    left.append(node('div','line'))
    make(left,'quality','画质','quality')
    make(left,'files','文件','file')
    make(left,'camera','摄像头','camera')
    make(left,'usage','AI 额度','signal')
    left.append(node('div','spacer'))
    make(left,'power','电源','power')
    make(left,'settings','设置','settings')

    make(right,'immersive','全屏无干扰','immersive')
    this.buttons.immersive[0].querySelector('span').replaceChildren('全屏',document.createElement('br'),'无干扰')
    make(right,'movie','视频模式','movie')
    right.append(node('div','line'))
    make(right,'pad','触控板','trackpad')
    make(right,'right','右键','right')
    make(right,'text','文字','text')
    make(right,'keys','键盘','keyboard')
    make(right,'shortcuts','快捷键','more')
    right.append(node('div','spacer'))
    make(right,'sound','声音','sound')
    make(right,'mic','麦克风','micOff')
    make(right,'focus','无干扰','focus')

    const floats = $('#float')
    const drag = (id,name,icon,location) => {
      const key = draggable(floats,id,name,icon,location,() => this.run(() => this.tool(id)))
      key.dataset.tool = id
      this.buttons[id].push(key)
    }
    drag('focus','退出无干扰','exit',[0,0])
    drag('peers','在线设备','peers',[1,0])
    drag('movie','视频模式','movie',[1,1])
    drag('keys','网页键盘','keyboard',[0,1])
    drag('full','网页全屏','expand',[.08,0])
    this.usage = installUsage(this)
  }

  events() {
    visualBounds()
    const releaseMouse = () => {
      if (!this.pointer.releaseMouse()) return
      this.keys.reset()
      if (this.right) this.rightClick(false)
    }
    window.addEventListener('keydown',e => {
      if (e.key !== 'Escape' || e.isComposing || this.panel.current || this.usage?.open || $('#modal').open ||
          !this.pointer.local || this.pointer.pad) return
      // Do not send the physical escape to the target. Leave the browser's
      // native exit-fullscreen action available. The on-screen Esc is remote.
      e.stopImmediatePropagation()
      if (!this.inFullscreen()) e.preventDefault()
      if (!e.repeat) releaseMouse()
    },true)
    let wasFull = this.inFullscreen()
    let priorSlim = window.innerWidth < 640
    const update = () => {
      visualBounds()
      const slim = window.innerWidth < 640
      if (slim !== priorSlim && this.keys.visible) this.keys.draw()
      priorSlim = slim
    }
    window.addEventListener('resize',update)
    window.visualViewport?.addEventListener('resize',update)
    window.visualViewport?.addEventListener('scroll',visualBounds)
    const fullscreenChanged = () => {
      update()
      const full = this.inFullscreen()
      // A browser can reserve Esc and never deliver its keydown.
      if (wasFull && !full && !this.exitingFull) releaseMouse()
      this.exitingFull = false
      wasFull = full
      if (this.combined && !this.inFullscreen()) {
        this.combined = false
        this.focus(false)
      } else this.reflect()
    }
    document.addEventListener('fullscreenchange',fullscreenChanged)
    document.addEventListener('webkitfullscreenchange',fullscreenChanged)
    document.addEventListener('visibilitychange',() => {
      if (document.hidden) {
        this.pointer.reset()
        clearTimeout(this.timer)
        this.timer = 0
        clearTimeout(this.parkTimer)
        this.parkTimer = setTimeout(() => {
          if (document.hidden && this.link?.ready && this.online) {
            this.paused = true
            this.link.portal?.close()
            this.tools.stopSpeaker(false).catch(() => {})
            this.link.park().catch(() => {})
          }
        }, 9000)
      } else {
        clearTimeout(this.parkTimer)
        if (this.link) this.link.lastControl = performance.now()
        if (this.paused && this.link?.ready) this.run(() => this.resume())
        else if (this.shouldRestart()) this.reconnect(!!this.forcing,'resume')
        else if (this.online) {
          this.screen.play().catch(() => this.cue('video'))
          this.link?.ctl?.send({op:'refresh'})
        }
      }
    })
    window.addEventListener('online',() => {
      if (this.shouldRestart()) this.reconnect(!!this.forcing,'resume')
    })
    window.addEventListener('pagehide',() => {
      if (this.link?.answerReceived && !this.link.controlOpened) markDirectRetry()
      this.dispose()
    })
    window.addEventListener('pageshow',e => { if (e.persisted && this.shouldRestart()) this.reconnect(!!this.forcing,'resume') })
    const refit = () => {
      clearTimeout(this.fitTimer)
      this.fitTimer = setTimeout(() => {
        if (!this.online || this.switching || this.paused || document.hidden || $('#modal').open) return
        this.run(async () => {
          if (this.tier === 'auto') await this.apply()
          await this.fit()
          this.checkWindow()
        })
      }, 205)
    }
    new ResizeObserver(() => {
      if (this.pointer.pad) this.pointer.cursor(this.pointer.point)
      refit()
    }).observe(this.stage)
    $('#modal').addEventListener('close',refit)
    $('#modal').addEventListener('focusin',() => {
      if (this.keys.held.size || this.keys.pressed.size) this.keys.reset()
      if (this.pointer.contacts.size) this.pointer.reset()
    })
    this.refit = refit
    this.screen.addEventListener('resize',() => {
      this.reflect()
      this.checkWindow()
      if (this.pointer.pad && !this.pointer.contacts.size) this.pointer.cursor(this.pointer.point)
    })
    $('#music').addEventListener('change',e => {
      const file = e.target.files[0]
      e.target.value = ''
      this.run(() => this.tools.broadcast(file))
    })
  }

  async run(task) {
    try { return await task() } catch (err) {
      if (!['AbortError','MediaPaused'].includes(err?.name)) this.toast(err?.message || '没有完成操作，请重试')
    }
  }

  toast(message, ms = 2950) {
    const el = $('#toast')
    el.textContent = message
    el.hidden = false
    clearTimeout(this.toastHide)
    this.toastHide = setTimeout(() => { el.hidden = true },ms)
  }

  render(state,label) {
    view.dataset.state = state
    $('#health span').textContent = label
    this.online = state === 'ready'
    this.reflect()
  }

  reflect() {
    this.usage?.sync()
    const state = this.host || {}
    const label = names[this.mode] || '电脑桌面'
    const width = this.screen.videoWidth, height = this.screen.videoHeight
    $('#viewTitle').textContent = this.mode === 'window' ? state.window || label : label
    $('#dimension').textContent = this.online && width ? width + ' × ' + height : ''
    $('#currentQuality').textContent = this.tier === 'auto' ? '自动' : qualityName(this.tier)
    const still = this.online && state.video?.sourceState === 'still' && this.sample?.age < 1350
    $('#frameRate').textContent = still ? '画面静止' : this.online && this.sample?.fps != null ? decimal(this.sample.fps) + ' fps' : '— fps'
    const lag = this.sample?.ice ?? this.sample?.latency
    $('#latency').textContent = this.online && lag != null ? decimal(lag) + ' ms' : '— ms'
    const count = state.devices?.length || 0
    if (this.peerCount!==count) {
      this.peerCount=count
      for (const b of this.buttons.peers) {
        b.hidden = !count
        b.dataset.count = count
        b.title = '在线设备 · '+count+' 台'
        b.setAttribute('aria-label',b.title)
        b.classList.toggle('multiple',count>1)
        const label=b.querySelector('span')
        if (label) label.textContent=count+' 台在线'
      }
    }
    this.panel.tick?.()
    const canView = this.link?.ready && this.access !== 'locked'
    const canOperate = this.online && this.access === 'control'
    this.pointer.setLocal(Boolean(canOperate && this.link?.localCursor &&
      (this.mode === 'desktop' || this.mode === 'window')))
    const active = {
      desktop:this.mode === 'desktop' || this.mode === 'isolated',
      windows:this.mode === 'window',settings:false,pad:this.pointer.pad,right:this.right,
      keys:this.keys.visible, mic:this.micActive, sound:this.options.sound && !$('#sound').paused,
      movie:this.options.movie, camera:this.mode === 'camera',power:state.power?.mode && state.power.mode !== 'normal'
    }
    for (const [id,buttons] of Object.entries(this.buttons)) {
      const always = ['settings','focus','full','immersive','peers'].includes(id)
      const viewOnly = ['power','quality','movie'].includes(id)
      for (const el of buttons) {
        const enabled = always || Boolean(viewOnly ? canView : canOperate)
        el.disabled = !enabled
        el.classList.toggle('on',!!active[id] || this.panel.current===id)
        el.classList.toggle('live',!!active[id] && ['movie','sound','mic','keys','power'].includes(id))
        if (id in active) el.setAttribute('aria-pressed',String(!!active[id]))
      }
    }
    for (const [id,icon] of [['mic',this.micActive ? 'mic':'micOff'],['sound',active.sound ? 'sound':'mute'],
      ['full',document.fullscreenElement || document.webkitFullscreenElement ? 'collapse':'expand']]) {
      for (const el of this.buttons[id]) {
        if (el.dataset.icon !== icon) {
          el.querySelector('svg')?.replaceWith(glyph(icon))
          el.dataset.icon = icon
        }
        if (id === 'full') {
          el.title = icon === 'expand' ? '网页全屏' : '退出网页全屏'
          el.setAttribute('aria-label',el.title)
        }
      }
    }
  }

  viewport() {
    const rect = this.stage.getBoundingClientRect()
    const size = { width:Math.max(72,Math.round(rect.width)), height:Math.max(64,Math.round(rect.height)), zoom:this.zoom }
    if (this.pixels) size.pixels = this.profile().tier
    else if (this.compact && size.width < size.height) size.compact = true
    return size
  }

  profile() {
    const { width, height } = this.stage.getBoundingClientRect()
    const reach = Math.max(width,height)*Math.min(2,window.devicePixelRatio || 1)
    const tier = reach <= 810 ? '480' : reach <= 1060 ? '576' : reach <= 2060 ? '1080' : '1440'
    return { tier:this.tier === 'auto' ? tier : this.tier, hz:this.rate, explicit:this.tier !== 'auto' }
  }

  async prepareWindow(owner, viewport) {
    // The same selection can remove the toolbars and cross an automatic
    // resolution boundary. Set that tier first, without fitting the old app.
    if (viewport.pixels && owner.quality?.tier!==viewport.pixels) {
      await owner.setQuality({...this.profile(),tier:viewport.pixels},true)
    }
  }

  async apply(resize = true) {
    const request = this.profile()
    const owner = this.link
    if (JSON.stringify(owner?.quality) !== JSON.stringify(request)) await owner.setQuality(request)
    if (this.link !== owner) return
    if (resize && this.pixels && this.mode === 'window') {
      try { await this.fit() }
      catch (e) {
        this.pixels = false
        this.toast(e.message || '无法展开窗口，已恢复字号优先')
        this.refit()
      }
    }
    this.remember()
    this.reflect()
  }

  checkWindow() {
    const selected = this.selection
    if (!selected || this.mode!=='window' || selected.owner!==this.link) return
    clearTimeout(this.checkTimer)
    this.checkTimer = setTimeout(() => {
      if (this.selection!==selected || this.link!==selected.owner || this.mode!=='window' ||
          this.switching || this.paused || !this.online || !this.link?.ready || document.hidden) return
      visualBounds()
      const view = this.viewport()
      const key = JSON.stringify(view)
      if (key!==this.lastFit) return this.refit()
      // One verification per settled size, even without a resize event.
      if (selected.checked===key) return
      // Matching proportions alone cannot prove the requested pixel count.
      // Let the host compare the native bounds before the encoder's scaling.
      if (!view.pixels && fitsScreen(view,this.screen.videoWidth,this.screen.videoHeight)) return
      selected.checked=key
      this.run(() => this.fit(true))
    },140)
  }

  async fit(verify = false) {
    if (this.mode !== 'window' || !this.online || this.paused || !this.link?.ready) return
    // At most one resize in flight. If the keyboard closes or the tablet
    // rotates back, re-read the viewport *after* the previous reply.
    if (this.fitJob?.owner === this.link) {
      this.fitJob.again = true
      this.fitJob.verify ||= verify
      return this.fitJob.done
    }
    if (!verify && JSON.stringify(this.viewport()) === this.lastFit) return
    const job = { owner:this.link, again:true, verify }
    this.fitJob = job
    job.done = this.resizeWindow(job).finally(() => {
      if (this.fitJob === job) this.fitJob = null
    })
    return job.done
  }

  async resizeWindow(job) {
    const valid = () => this.fitJob === job && this.link === job.owner && this.mode === 'window'
      && this.online && !this.paused && job.owner.ready
    while (job.again && valid()) {
      job.again = false
      const viewport = this.viewport()
      const key = JSON.stringify(viewport)
      const verify = job.verify
      job.verify = false
      if (!verify && key === this.lastFit) break
      let result
      try {
        await this.prepareWindow(job.owner,viewport)
        if (!valid()) return
        if (key!==JSON.stringify(this.viewport())) { job.again=true; continue }
        result = await job.owner.call('fit',verify ? {viewport,verify:true} : {viewport})
      } catch (e) {
        if (!valid()) return
        this.lastFit = ''
        if (key !== JSON.stringify(this.viewport())) { job.again = true; continue }
        throw e
      }
      if (!valid()) return
      this.lastFit = key
      if (key !== JSON.stringify(this.viewport())) job.again = true
      else if (verify && result.tip) this.toast(result.tip)
      else if (!verify) {
        if (this.selection) this.selection.checked=''
        this.checkWindow()
      }
    }
  }

  async tool(id) {
    if (this.panel.current === id) return this.panel.close()
    switch (id) {
      case 'desktop': return this.switch({mode:'desktop'})
      case 'windows': case 'apps': return this.tools.list(id)
      case 'peers': return this.tools.peers()
      case 'display': return this.tools.display()
      case 'quality': return this.tools.quality()
      case 'settings': return this.tools.settings()
      case 'power': return this.tools.power()
      case 'camera': return this.tools.camera()
      case 'usage': return openUsage(this)
      case 'shortcuts': return this.tools.shortcuts()
      case 'files':
        this.panel.open('files','文件互传')
        return this.files.display(this.panel)
      case 'focus': {
        const both = this.focused && this.combined
        this.combined = false
        this.focus(!this.focused)
        if (both && this.inFullscreen()) return this.fullscreen()
        return
      }
      case 'immersive':
        this.focus(true)
        if (this.inFullscreen()) return
        this.combined = true
        return this.fullscreen()
      case 'full':
        this.combined = false
        return this.fullscreen()
      case 'pad':
        this.pointer.setPad(!this.pointer.pad)
        this.toast(this.pointer.pad ? '触控板 · 单指移动，双指滚动' : '直接触控 · 单指滚动，长按拖动，双指轻点右键')
        break
      case 'right': this.rightClick(!this.right); break
      case 'keys': return this.keyboard(!this.keys.visible)
      case 'text': return this.text()
      case 'movie': return this.movie()
      case 'mic': {
        if (this.playback) await this.tools.stopSpeaker(false)
        if (!this.link) break
        const enable = !this.micActive && !this.link.requesting
        this.options.mic = enable
        try {
          await this.link.mic(enable)
          if (!enable || this.micActive) this.lastMicError = null
        } catch (e) {
          this.options.mic = false
          this.lastMicError = e
          this.helpMic(e)
        }
        break
      }
      case 'sound': {
        const enable = !this.options.sound || $('#sound').paused
        this.options.sound = enable
        await this.link.sound(enable)
        if (!enable) this.clearCue('audio')
        break
      }
    }
    this.reflect()
  }

  rightClick(enabled) {
    this.pointer.right = this.right = enabled
    if (enabled) this.toast('下一次点击使用鼠标右键')
    this.reflect()
  }

  keyboard(show) {
    this.panel.close()
    this.keys.show(show)
    this.reflect()
  }

  focus(active) {
    this.panel.close()
    this.focused = active
    view.classList.toggle('focus',active)
    $('#float').hidden = !active
    this.reflect()
  }

  inFullscreen() {
    return Boolean(document.fullscreenElement || document.webkitFullscreenElement)
  }

  async fullscreen() {
    if (this.inFullscreen()) {
      this.exitingFull = true
      try {
        if (document.exitFullscreen) await document.exitFullscreen()
        else document.webkitExitFullscreen()
      } catch (error) { this.exitingFull = false; throw error }
      return
    }
    try {
      if (root.requestFullscreen) await root.requestFullscreen({ navigationUI: 'hide' })
      else if (root.webkitRequestFullscreen) root.webkitRequestFullscreen()
      else throw new Error()
    } catch {
      this.combined = false
      this.focus(true)
      this.toast('浏览器限制了系统全屏，已铺满网页可用区域')
    }
  }

  movie() {
    this.options.movie = !this.options.movie
    this.link?.movie(this.options.movie)
    this.toast(this.options.movie ? '已开启视频模式 · 增加音画缓冲' : '已切回低延迟操作')
    this.reflect()
  }

  async text() {
    this.panel.close()
    const value = await this.popups.type()
    if (value && this.online) this.link.input('key',{do:'text',text:value})
  }

  async copyAddress() {
    const url = new URL('./',location.href).href
    try {
      await navigator.clipboard.writeText(url)
      this.toast('已复制原网址')
    } catch {
      const address = node('input')
      address.readOnly = true
      address.value = url
      address.setAttribute('aria-label','原网址')
      const done = button('完成',() => this.popups.finish(true),null,'primary')
      const dialog = this.popups.show('长按复制网址',[address,done],address)
      address.select()
      address.setSelectionRange(0,url.length)
      await dialog
    }
  }

  helpMic(error = this.micActive ? null : this.lastMicError) {
    this.panel.open('mic','麦克风',true)
    const diag = diagnoseMic(error, { ...micEnvironment(), micActive: this.micActive })
    this.panel.add(node('p','',diag.summary))
    for (const hint of diag.hints) this.panel.explain(hint)
    this.panel.add(button('复制原网址',() => this.run(() => this.copyAddress()),'file'))
    if ((this.micActive || diag.canRetry) && this.online) {
      this.panel.add(button(this.micActive ? '关闭麦克风' : diag.retryLabel,() => {
        this.panel.close()
        this.run(() => this.tool('mic'))
      },'mic','primary'))
    }
  }

  cue(kind) {
    const el = $('#cues')
    if (el.querySelector('[data-cue="'+kind+'"]')) return
    const audio = kind === 'audio'
    const action = button(audio ? '点一下开启声音' : '点一下显示画面',() => this.run(async () => {
      if (audio) await $('#sound').play()
      else await this.screen.play()
      this.clearCue(kind)
      this.reflect()
    }),audio ? 'sound':'movie')
    action.dataset.cue = kind
    el.append(action)
    el.hidden = false
  }

  clearCue(kind) {
    const el = $('#cues')
    el.querySelector('[data-cue="'+kind+'"]')?.remove()
    el.hidden = !el.children.length
  }

  async switch(spec, focus = false) {
    if (this.switching || !this.link?.ready) return
    this.panel.close()
    this.fitJob = null
    this.pointer.reset()
    if (this.right) this.rightClick(false)
    this.switching = true
    const current = this.link
    const previousError = this.sourceError
    clearTimeout(this.resumeTimer)
    this.keys.reset()
    try {
      if (focus) this.focus(true)
      if (spec.mode==='window') {
        visualBounds()
        await frame()
        if (current !== this.link || !current.ready) return
        spec.viewport = this.viewport()
        await this.prepareWindow(current,spec.viewport)
      }
      if (current !== this.link || !current.ready) return
      await current.view(spec)
      if (current !== this.link || !current.active) return
      this.render('ready',this.access === 'view' ? '仅查看' : '已连接')
      if (previousError && this.access === 'control') current.enableDevices()
      this.sourceError = null
      if (spec.mode === 'window') await this.fit()
    } catch (e) {
      if (previousError && current === this.link && this.access === 'control' && !this.parked && !this.online) {
        this.noSource({text:e.message,revision:this.accessRevision})
        return
      }
      throw e
    } finally { if (this.link === current) { this.switching = false; this.refit() } }
  }

  noSource(detail) {
    if (detail.revision !== this.accessRevision || this.parked || this.access === 'locked') return
    this.clearMedia()
    if (this.access === 'view') return this.unavailable(detail.text)
    this.render('idle','画面暂停')
    this.sourceError = detail
    const retry = detail.retry && (this.sourceRetries || 0) < 2
    const start = spec => this.run(() => this.switch(spec))
    const actions = [
      button('选择其他窗口',() => {
        clearTimeout(this.resumeTimer)
        this.run(() => this.tools.list('windows'))
      },'windows'),
      button('返回桌面',() => start({mode:'desktop'}),'desktop','primary')
    ]
    if (detail.retry && !retry) actions.unshift(button('重新获取',() => this.run(() => this.resume()),'refresh'))
    this.progress.pause(retry ? '正在重新获取画面' : '当前画面已暂停', detail.text,actions,retry)
    if (retry) {
      this.sourceRetries = (this.sourceRetries || 0)+1
      this.scheduleResume(850*this.sourceRetries)
    }
  }

  unavailable(message) {
    this.render('idle','仅查看')
    this.progress.pause('当前仅可查看',message,[button('重新检测',() => this.run(() => this.resume()),'refresh')])
  }

  locked() {
    this.clearMedia()
    this.render('idle','已锁定')
    this.progress.pause('Windows 已锁定','请在原电脑解锁，解锁后会自动恢复。')
  }

  clearMedia() {
    this.panel.close()
    this.popups.finish(null)
    this.keys.show(false)
    this.pointer.reset()
    this.files.cancel()
    this.tools.grants.clear()
    this.tools.stopSpeaker(false).catch(() => {})
    this.link?.releaseMic()
    $('#sound').pause()
    this.clearCue('audio')
    this.clearCue('video')
    if (this.link) {
      this.link.stopped = true
      this.link.streaming = false
    }
    this.fitJob = null
    this.selection = null
    clearTimeout(this.checkTimer)
    this.mode = 'off'
    this.pixels = false
    this.lastFit = ''
    this.screen.pause()
  }

  onPower(power) {
    if (power.audioWarning) this.toast(power.audioWarning,5500)
    const wasParked = this.parked
    this.parked = power.mode === 'deep'
    if (power.mode !== 'normal' && this.playback) this.tools.stopSpeaker(false).catch(() => {})
    if (this.host) this.host.power = power
    if (power.mode === 'deep') {
      this.clearMedia()
      this.render('idle','待命')
      this.progress.pause('深度伪关机','已暂停画面、声音和操作。',[
        button('唤醒远控',() => this.run(async () => {
          const result = await this.link.call('power',{mode:'quiet'})
          this.onPower(result)
        }),'power','accent')
      ])
    } else if (wasParked && !this.online) this.scheduleResume()
    else this.reflect()
  }

  scheduleResume(ms = 40) {
    clearTimeout(this.resumeTimer)
    const current = this.link
    this.resumeTimer = setTimeout(() => {
      if (!current?.ready || current !== this.link || this.access==='locked' || this.parked) return
      if (document.hidden) { this.paused = true; return }
      this.run(() => this.resume())
    },ms)
  }

  permission(detail, initial = false) {
    const revision = detail.revision ?? 0
    if (revision < (this.accessRevision ?? 0)) return
    const changed = this.access !== detail.access || this.accessRevision !== revision
    const settled = this.accessPending && !detail.pending
    this.access = detail.access
    this.accessRevision = revision
    this.accessPending = !!detail.pending
    if (initial && !this.accessPending) return
    if (!changed && !settled && !this.accessPending) return
    if (this.access === 'locked') {
      clearTimeout(this.resumeTimer)
      if (changed || this.online) this.locked()
      return
    }
    if (changed || initial) {
      this.clearMedia()
      this.render('idle','权限变化')
      this.progress.pause('正在核对显示权限','已暂停本机操作')
    }
    // A state report also completes a transition when the separate access
    // notification was missed. A later revision supersedes a queued resume.
    this.scheduleResume(this.accessPending ? 1650 : 40)
  }

  async resume() {
    if (!this.link?.ready) return this.reconnect(false,'resume')
    if (this.resuming) { this.resumeAgain = true; return }
    const owner = this.resuming = this.link
    const alive = () => this.link === owner && owner.active
    this.paused = false
    try {
      const state = await owner.call('state')
      if (!alive()) return
      if (state.pending || state.revision < this.accessRevision) return this.scheduleResume(300)
      this.host = state
      owner.permission = state.access
      this.access = state.access
      this.accessRevision = state.revision
      this.accessPending = false
      const revision = state.revision
      if (state.access === 'locked') return this.locked()
      if (state.power.mode === 'deep') return this.onPower(state.power)
      if (state.chooseSource && state.access==='control') {
        this.noSource({text:'原窗口不可用，请选择其他窗口或返回桌面。',revision})
        return
      }
      await this.apply(false)
      if (!alive() || this.accessRevision !== revision || this.parked) return
      const viewport = this.viewport()
      await this.prepareWindow(owner,viewport)
      if (!alive() || this.accessRevision !== revision || this.parked) return
      owner.stopped = false
      await owner.view({mode:'resume',viewport})
      if (!alive() || owner.stopped || this.accessRevision !== revision) return
      if (state.access === 'control') owner.enableDevices()
      this.render('ready',state.access === 'view' ? '仅查看' : '已连接')
      this.progress.hide()
    } catch (e) {
      if (!alive() || this.accessPending || this.parked || this.access==='locked' || e.name==='MediaPaused') return
      if (this.access === 'view') this.unavailable(e.message)
      else if (owner.ready && !owner.stopped) await owner.videoIssue(e)
      else this.retry(e)
    } finally {
      if (owner === this.resuming) {
        this.resuming = null
        this.refit()
        if (this.resumeAgain) { this.resumeAgain = false; this.scheduleResume() }
      }
    }
  }

  handle(name, detail) {
    switch (name) {
      case 'progress': this.progress.advance(detail); break
      case 'directReady':
        if (!this.link?.active) break
        clearDirectRetry()
        break
      case 'authenticated':
        if (!this.link?.active) break
        clearDirectRetry()
        this.forcing = false
        this.preWarning = ''
        break
      case 'state': {
        this.forcing = false
        this.preWarning = ''
        if (detail.revision < this.accessRevision) break
        const initial = !this.host
        const prior = this.host?.devices || []
        this.host = detail
        if (detail.devices?.some(d=>!d.mine && !prior.some(p=>p.visit===d.visit))) {
          this.toast('有其他设备正在访问 · 共 '+detail.devices.length+' 台在线',3500)
        }
        this.permission(detail,initial)
        if (!initial && (detail.power.mode === 'deep') !== !!this.parked) this.onPower(detail.power)
        if (detail.view !== 'off' && !detail.switching && !detail.pending) {
          this.mode = detail.view
          if (this.mode !== 'window' && !this.switching) this.pixels = false
        }
        this.reflect()
        break
      }
      case 'channel':
        if (detail.access === 'locked') this.locked()
        else if (detail.power.mode === 'deep') this.onPower(detail.power)
        break
      case 'access': this.permission(detail); break
      case 'power': this.onPower(detail.power); break
      case 'transition':
        this.keys.reset()
        this.progress.switch(detail.mode === 'window' ? '切换到应用窗口' : detail.mode === 'desktop' ? '返回电脑桌面' : '正在准备画面')
        break
      case 'switch':
        if (detail.step==='repair' && this.online) {
          this.keys.reset()
          this.pointer.reset()
          this.progress.switch('正在重新获取画面')
          clearTimeout(this.repairEnd)
          const owner = this.link
          const seen = owner.latestAppearance
          this.repairEnd = setTimeout(() => {
            if (owner!==this.link || !this.online || this.switching || document.hidden ||
                owner.hold || owner.stopped || !owner.ready) return
            if (owner.latestAppearance>seen && performance.now()-owner.latestAppearance<1350) this.progress.hide()
            else this.run(()=>owner.videoIssue(new Error('画面仍未恢复，正在重试')))
          },18500)
        }
        break
      case 'selected':
        this.fitJob = null
        this.mode = detail.mode
        if (this.mode !== 'window') this.pixels = false
        this.lastFit = detail.spec.viewport ? JSON.stringify(detail.spec.viewport) : ''
        this.selection = this.mode==='window' ? {owner:this.link,checked:''} : null
        if (this.selection) this.checkWindow()
        else if (detail.tip) this.toast(detail.tip)
        this.reflect()
        break
      case 'settled':
        if (view.dataset.state === 'ready' || this.progress.container.classList.contains('transition')) this.progress.hide()
        break
      case 'repairShown':
        clearTimeout(this.repairEnd)
        if (this.online) this.progress.hide()
        break
      case 'frame':
        clearDirectRetry()
        if (this.disruption) {
          this.disruption = null
          this.toast('连接曾中断，画面已自动恢复')
        }
        this.sourceRetries = 0
        this.sourceError = null
        this.fails = 0
        this.render('ready',this.access === 'view' ? '仅查看' : '已连接')
        break
      case 'telemetry': this.sample = detail; this.reflect(); break
      case 'file': this.files.event(detail); break
      case 'cursor': if (this.pointer.pad && !this.pointer.contacts.size) this.pointer.cursor(detail); break
      case 'notice': this.toast(detail.text); break
      case 'mic':
        this.micActive = detail
        if (detail) this.lastMicError = null
        this.reflect()
        break
      case 'micError':
        this.options.mic = false
        this.lastMicError = detail
        this.toast(micErrorToast(detail, micEnvironment()))
        break
      case 'audioError': this.toast(detail.message || '未获取电脑声音'); break
      case 'tapAudio': this.cue('audio'); break
      case 'tapVideo': this.cue('video'); break
      case 'sourceLost': this.noSource(detail); break
      case 'unavailable': this.unavailable(detail); break
      case 'error': this.retry(detail); break
    }
  }

  dispose(preserveSignal = false, carry = false) {
    clearTimeout(this.timer)
    this.timer = 0
    clearTimeout(this.fitTimer)
    this.fitTimer = 0
    clearTimeout(this.repairEnd)
    this.repairEnd = 0
    clearTimeout(this.parkTimer)
    this.parkTimer = 0
    clearTimeout(this.resumeTimer)
    this.resumeTimer = 0
    const current = this.link
    const canCarry = carry && current?.ready && !current.stopped
    this.clearMedia()
    this.link = null
    this.handoff?.close()
    this.handoff = current?.close(preserveSignal && !document.hidden && navigator.onLine!==false,canCarry)
    this.sample = this.host = this.sourceError = null
    if (this.panel.current==='peers') this.panel.close()
    this.sourceRetries = 0
    this.attempt++
    this.switching = false
    this.resuming = null
    this.parked = this.resumeAgain = this.accessPending = false
    this.accessRevision = undefined
    this.paused = false
    this.tier = 'auto'
    this.access = 'locked'
  }

  stop(title, message) {
    this.manual = true
    this.forcing = false
    this.preWarning = ''
    this.dispose()
    this.render('idle','未连接')
    this.progress.pause(title,message,[button('连接电脑',() => this.reconnect(),'refresh','primary')])
  }

  shouldRestart() {
    return !this.manual && !$('#modal').open && (!this.link?.active || this.link.staleNegotiation)
  }

  retry(error) {
    if (this.manual || !this.link) return
    if (error?.name === 'MediaPaused') return
    if (error?.needsPairing) return this.reconnect(true)
    if (error?.cancelledByUser) return this.stop('已取消连接','点击下方按钮重新配对。')
    this.fails++
    const established = this.link.authorized
    const authenticated = Boolean(this.link.authenticated || established)
    const askedPassword = this.link.askedPassword
    const postAnswerUnopened = Boolean(this.link.answerReceived && !this.link.controlOpened)
    const mediaFailure = error?.connectionCause === 'video' || error?.connectionCause === 'media'
    if (postAnswerUnopened && !mediaFailure) markDirectRetry()
    const forced = Boolean(this.forcing)
    if (established && (this.link.streaming || this.link.everShown)) {
      this.disruption = error?.connectionCause || 'media'
    }
    this.nextConnection = this.disruption ? 'automatic' : 'retry'
    // A dead mobile route can still look OPEN to the socket for minutes.
    // Never send the retries for an unexpected loss down that same route.
    this.dispose()
    this.preWarning = !authenticated && askedPassword ? (error?.message || '') : ''
    this.render('error','重连中')
    // Retry the loss of a live channel immediately. Repeated failures back off.
    const ms = established && this.fails===1 ? 0 : Math.min(5200,650 * 1.75 ** Math.min(this.fails - 1,4))
    const title = error?.directStage === 'answer' ? '未收到电脑应答'
      : error?.directStage === 'ice' ? 'ICE 直连未通'
      : error?.directStage === 'channel' ? '控制通道未打开'
      : '正在等待重连'
    this.progress.pause(title, error?.message || '电脑暂时未响应',[
      button('立即重试',() => this.reconnect(forced),'refresh','primary'),
      button('重新配对',() => this.reconnect(true))
    ],true)
    if (!document.hidden) {
      clearTimeout(this.timer)
      this.timer = setTimeout(() => {
        this.timer = 0
        this.connect(forced)
      },ms)
    }
  }

  reconnect(force = false, kind = 'manual') {
    if (this.link?.answerReceived && !this.link.controlOpened) markDirectRetry()
    if (force || kind==='manual') this.disruption = null
    this.nextConnection = force ? 'pair' : (this.disruption ? 'automatic' : kind)
    const carry = !force && kind==='manual' && this.link?.ready && !this.link.stopped &&
      this.link.peer?.connectionState==='connected' && performance.now()-this.link.lastControl<3300
    this.dispose(!!carry,!!carry)
    this.fails = 0
    this.manual = false
    this.forcing = Boolean(force)
    this.preWarning = ''
    this.connect(force)
  }

  async connect(force = false) {
    if (this.manual || this.link?.active) return
    clearTimeout(this.timer)
    this.timer = 0
    if (!window.crypto?.subtle || typeof window.RTCPeerConnection !== 'function'
        || typeof window.RTCPeerConnection.prototype?.addTransceiver !== 'function'
        || typeof window.WebSocket !== 'function') {
      this.manual = true
      this.render('idle','浏览器受限')
      this.progress.pause('当前浏览器不支持远控','请用 Safari、Chrome 或 Edge 打开原网址。',[
        button('复制原网址',() => this.run(() => this.copyAddress()),'file','primary')
      ])
      return
    }
    this.forcing = Boolean(force)
    const preWarning = this.preWarning || ''
    this.preWarning = ''
    this.render('connecting','连接中')
    this.progress.begin(this.fails + 1)
    const attempt = ++this.attempt
    let current
    const emit = (name, detail) => { if (this.attempt === attempt && current === this.link) this.handle(name,detail) }
    const login = {
      password: (warning, signal) => this.popups.preLogin(warning, signal),
      captcha: (...args) => this.popups.login(...args)
    }
    current = this.link = new Link(this.screen,$('#sound'),emit,login,this.options)
    current.connectionKind = this.nextConnection || (performance.getEntriesByType('navigation')[0]?.type==='reload' ? 'reload' : 'open')
    current.connectionCause = this.disruption || (this.fails ? 'handshake' : undefined)
    this.nextConnection = null
    const previous = this.handoff
    this.handoff = null
    try { await current.connect(force,previous,preWarning) } catch (error) {
      if (attempt === this.attempt && current === this.link) this.retry(error)
    }
  }
}

if (document.querySelector('#screen')) new Studio()
