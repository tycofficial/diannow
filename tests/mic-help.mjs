import { strict as assert } from 'node:assert'

class FakeElement {
  constructor(tag) {
    this.tagName = String(tag).toUpperCase()
    this.className = ''
    this.textContent = ''
    this.title = ''
    this.type = ''
    this.attributes = new Map()
    this.children = []
    this.listeners = new Map()
    this.style = { setProperty() {} }
    this.dataset = {}
  }

  setAttribute(name, value) {
    this.attributes.set(name, String(value))
  }

  getAttribute(name) {
    return this.attributes.get(name) ?? null
  }

  append(...nodes) {
    for (const item of nodes) this.children.push(item)
  }

  addEventListener(type, handler) {
    const list = this.listeners.get(type) || []
    list.push(handler)
    this.listeners.set(type, list)
  }

  click() {
    for (const handler of this.listeners.get('click') || []) handler({ detail: 1 })
  }

  text() {
    if (this.textContent) return this.textContent
    return this.children.map(child => (typeof child === 'string' ? child : child.text())).join('')
  }
}

const fakeDocument = {
  body: new FakeElement('body'),
  documentElement: new FakeElement('html'),
  querySelector: () => null,
  createElement: tag => new FakeElement(tag),
  createElementNS: (_ns, tag) => new FakeElement(tag)
}

globalThis.document = fakeDocument
globalThis.window = globalThis

function setBrowserEnv({ userAgent = '', isSecureContext = true, mediaDevices, permissions } = {}) {
  const nav = { userAgent }
  if (mediaDevices !== undefined) nav.mediaDevices = mediaDevices
  if (permissions !== undefined) nav.permissions = permissions
  Object.defineProperty(globalThis, 'navigator', {
    value: nav,
    configurable: true,
    writable: true
  })
  Object.defineProperty(globalThis, 'isSecureContext', {
    value: isSecureContext,
    configurable: true,
    writable: true
  })
}

const ANDROID_WPS_UA = 'Mozilla/5.0 (Linux; Android 13; StudyPad Build/TP1A; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/116.0.0.0 Safari/537.36 WpsOffice/14.1'
const ANDROID_DOUBAO_UA = 'Mozilla/5.0 (Linux; Android 14; StudyPad Build/UP1A; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/120.0.0.0 Safari/537.36 Doubao/5.2.0'
const ANDROID_WEBVIEW_UA = 'Mozilla/5.0 (Linux; Android 13; StudyPad Build/TP1A; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/116.0.0.0 Safari/537.36'
const DESKTOP_CHROME_UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36'

const forbiddenMediaDevices = {
  getUserMedia() {
    throw new Error('diagnosis must not call getUserMedia')
  },
  enumerateDevices() {
    throw new Error('diagnosis must not call enumerateDevices')
  }
}

const forbiddenPermissions = {
  query() {
    throw new Error('diagnosis must not call permissions.query')
  }
}

setBrowserEnv({
  userAgent: ANDROID_WPS_UA,
  isSecureContext: true,
  mediaDevices: forbiddenMediaDevices,
  permissions: forbiddenPermissions
})

const { Studio, diagnoseMic, micErrorToast } = await import('../client/main.js')

function makeApp(micImpl) {
  const pending = []
  const toasts = []
  let copyCalls = 0
  let reflectCalls = 0
  const micCalls = []

  const panel = {
    current: null,
    title: '',
    end: false,
    items: [],
    hints: [],
    openCalls: 0,
    closeCalls: 0,
    open(name, title, end = false) {
      this.current = name
      this.title = title
      this.end = end
      this.items = []
      this.hints = []
      this.openCalls++
    },
    close() {
      this.current = null
      this.closeCalls++
    },
    add(...els) {
      this.items.push(...els)
    },
    explain(text) {
      this.hints.push(text)
    }
  }

  const app = Object.create(Studio.prototype)
  app.online = true
  app.micActive = false
  app.lastMicError = null
  app.playback = false
  app.options = { sound: true, mic: true, movie: false }
  app.panel = panel
  app.tools = {
    stopSpeaker: async () => {}
  }
  app.toast = message => toasts.push(message)
  app.reflect = () => { reflectCalls++ }
  app.copyAddress = async () => { copyCalls++ }
  app.run = task => {
    const promise = Studio.prototype.run.call(app, task)
    pending.push(promise)
    return promise
  }
  app.link = {
    requesting: false,
    call() {
      throw new Error('helpMic/micError must not invoke host RPC directly')
    },
    async mic(enable) {
      micCalls.push(enable)
      return await micImpl(enable, app)
    }
  }

  return {
    app,
    panel,
    toasts,
    micCalls,
    get copyCalls() { return copyCalls },
    get reflectCalls() { return reflectCalls },
    buttons() {
      return panel.items.filter(el => el.tagName === 'BUTTON')
    },
    summaryText() {
      return panel.items.filter(el => el.tagName === 'P').map(el => el.text()).join('\n')
    },
    hintsText() {
      return panel.hints.join('\n')
    },
    async flush() {
      while (pending.length) {
        const batch = pending.splice(0)
        await Promise.all(batch)
      }
    }
  }
}

// 1. Host disabled ("这台设备已被主机停用麦克风") and host occupied (2-device cap / duplicate / legacy)
{
  for (const ua of [ANDROID_WPS_UA, ANDROID_DOUBAO_UA, DESKTOP_CHROME_UA]) {
    setBrowserEnv({
      userAgent: ua,
      isSecureContext: true,
      mediaDevices: forbiddenMediaDevices,
      permissions: forbiddenPermissions
    })
    const disabledErr = new Error('这台设备已被主机停用麦克风')
    const disabledHarness = makeApp(async () => { throw disabledErr })

    disabledHarness.app.handle('micError', disabledErr)
    assert.equal(disabledHarness.app.options.mic, false)
    assert.equal(disabledHarness.app.lastMicError, disabledErr)
    assert.equal(disabledHarness.toasts.length, 1)
    assert.match(disabledHarness.toasts[0], /这台设备已被主机停用麦克风/)
    assert.match(disabledHarness.toasts[0], /不影响桌面画面和电脑声音/)
    assert.doesNotMatch(disabledHarness.toasts[0], /权限|授权|重试|系统设置|Chrome|WPS|豆包/)

    disabledHarness.app.helpMic()
    assert.equal(disabledHarness.panel.current, 'mic')
    assert.match(disabledHarness.summaryText(), /这台设备已被主机停用麦克风/)
    const disabledHints = disabledHarness.hintsText()
    assert.match(disabledHints, /已被主机停用/)
    assert.match(disabledHints, /不影响桌面画面和电脑声音/)
    assert.doesNotMatch(disabledHints, /权限|授权|重试|重新请求|系统设置|Chrome|WPS|豆包/)
    const disabledBtns = disabledHarness.buttons()
    assert.equal(disabledBtns.length, 1)
    assert.equal(disabledBtns[0].text(), '复制原网址')
  }

  for (const err of [
    new DOMException('这台设备已被主机停用麦克风', 'NotAllowedError'),
    new DOMException('这台设备已被主机停用麦克风', 'NotReadableError')
  ]) {
    const diag = diagnoseMic(err, { hasApi: false, isSecure: false, userAgent: ANDROID_WPS_UA })
    assert.equal(diag.kind, 'hostDisabled', err.name)
    assert.equal(diag.canRetry, false)
    assert.equal(diag.retryLabel, '')
    assert.match(diag.summary, /这台设备已被主机停用麦克风/)
    assert.match(diag.hints.join('\n'), /不影响桌面画面和电脑声音/)
    assert.doesNotMatch(diag.hints.join('\n'), /权限|授权|重试|重新请求|系统设置|Chrome|WPS|豆包/)
  }

  const hostBusyMessages = [
    '已有两台设备正在使用麦克风',
    '两路远程麦克风已占满',
    '同一设备已在另一个标签页使用麦克风',
    '同一浏览器重复占用麦克风',
    '另一台设备正在使用麦克风'
  ]

  for (const ua of [ANDROID_WPS_UA, ANDROID_DOUBAO_UA, DESKTOP_CHROME_UA]) {
    setBrowserEnv({
      userAgent: ua,
      isSecureContext: true,
      mediaDevices: forbiddenMediaDevices,
      permissions: forbiddenPermissions
    })
    for (const text of hostBusyMessages) {
      const hostBusyErr = new Error(text)
      const harness = makeApp(async () => { throw hostBusyErr })

      harness.app.handle('micError', hostBusyErr)
      assert.equal(harness.app.options.mic, false)
      assert.equal(harness.app.lastMicError, hostBusyErr)
      assert.equal(harness.toasts.length, 1)
      assert.ok(harness.toasts[0].includes(text), text)
      assert.match(harness.toasts[0], /关闭/)
      assert.match(harness.toasts[0], /重试/)
      assert.doesNotMatch(harness.toasts[0], /权限|授权|系统设置|Chrome|WPS|豆包/)

      harness.app.helpMic()
      assert.equal(harness.panel.current, 'mic')
      assert.ok(harness.summaryText().includes(text), text)
      const hints = harness.hintsText()
      assert.match(hints, /浏览器已取得录音输入/)
      assert.match(hints, /主机最多.*两台不同设备/)
      assert.match(hints, /关闭.*旧标签页.*麦克风/)
      assert.match(hints, /重试/)
      assert.match(hints, /无需修改/)
      assert.doesNotMatch(hints, /仅支持一路|仅允许一路|系统设置|应用权限|Chrome|WPS|豆包/)

      const btns = harness.buttons()
      assert.equal(btns.length, 2)
      assert.equal(btns[0].text(), '复制原网址')
      assert.equal(btns[1].text(), '重试麦克风')
      assert.doesNotMatch(btns[1].text(), /授权|权限/)
    }
  }

  assert.equal(
    diagnoseMic(new Error('本机麦克风被其他程序占用'), { hasApi: true, isSecure: true, userAgent: DESKTOP_CHROME_UA }).kind,
    'localBusy'
  )
}

// 2. Host virtual audio device unavailable
{
  setBrowserEnv({
    userAgent: ANDROID_WPS_UA,
    isSecureContext: true,
    mediaDevices: forbiddenMediaDevices,
    permissions: forbiddenPermissions
  })
  const hostErrors = [
    '未找到对应的虚拟音频线，已保持原设备',
    '找不到支持 48 kHz 的指定音频设备',
    '无法切换系统音频设备',
    '系统音频服务不可用'
  ]
  for (const text of hostErrors) {
    const diag = diagnoseMic(new Error(text), { hasApi: true, isSecure: true, userAgent: ANDROID_WPS_UA })
    assert.equal(diag.kind, 'hostAudio', text)
    assert.match(diag.summary, /电脑虚拟音频设备不可用/)
    assert.match(diag.hints.join('\n'), /浏览器已取得录音输入/)
    assert.match(diag.hints.join('\n'), /VB-Audio Virtual Cable/)
    assert.doesNotMatch(diag.hints.join('\n'), /应用权限|Chrome|WPS|豆包/)
    assert.equal(diag.canRetry, true)
    assert.match(micErrorToast(new Error(text), { hasApi: true, isSecure: true }), /电脑虚拟音频设备不可用/)
  }
}

// 3. Insecure page vs missing recording API
{
  // Plain HTTP hides navigator.mediaDevices; must be diagnosed as insecure rather than noApi.
  const httpDiag = diagnoseMic(
    new Error('此内置浏览器不提供麦克风，请用系统浏览器打开原网址'),
    { hasApi: false, isSecure: false, userAgent: ANDROID_WPS_UA }
  )
  assert.equal(httpDiag.kind, 'insecure')
  assert.match(httpDiag.summary, /安全页面|HTTPS/)
  assert.equal(httpDiag.canRetry, false)
  assert.match(micErrorToast(null, { hasApi: false, isSecure: false }), /HTTPS|安全页面/)

  // HTTPS without getUserMedia -> noApi
  const wpsNoApi = diagnoseMic(
    new Error('此内置浏览器不提供麦克风，请用系统浏览器打开原网址'),
    { hasApi: false, isSecure: true, userAgent: ANDROID_WPS_UA }
  )
  assert.equal(wpsNoApi.kind, 'noApi')
  assert.match(wpsNoApi.summary, /WPS.*缺少网页录音接口/)
  assert.match(wpsNoApi.hints.join('\n'), /Chrome/)
  assert.equal(wpsNoApi.canRetry, false)

  const doubaoNoApi = diagnoseMic(null, { hasApi: false, isSecure: true, userAgent: ANDROID_DOUBAO_UA })
  assert.equal(doubaoNoApi.kind, 'noApi')
  assert.match(doubaoNoApi.summary, /豆包.*缺少网页录音接口/)
  assert.equal(doubaoNoApi.canRetry, false)

  // Panel still retains Copy button even when API is missing
  setBrowserEnv({ userAgent: ANDROID_WPS_UA, isSecureContext: true, mediaDevices: undefined })
  const harness = makeApp(async () => {})
  harness.app.helpMic(new Error('此内置浏览器不提供麦克风，请用系统浏览器打开原网址'))
  const btns = harness.buttons()
  assert.equal(btns.length, 1)
  assert.equal(btns[0].text(), '复制原网址')
}

// 4. Browser refused (NotAllowedError / SecurityError) on Android WPS, Doubao, generic WebView, Desktop
{
  const notAllowed = new DOMException('Permission denied', 'NotAllowedError')
  const notAllowedWithGetUserMediaText = new DOMException('getUserMedia permission denied', 'NotAllowedError')
  const httpsSecurityErr = new DOMException('The request is not allowed in this context.', 'SecurityError')
  const insecureOriginErr = new DOMException('Only secure origins are allowed', 'SecurityError')

  const wpsRefused = diagnoseMic(notAllowed, { hasApi: true, isSecure: true, userAgent: ANDROID_WPS_UA })
  assert.equal(wpsRefused.kind, 'refused')
  assert.match(wpsRefused.summary, /WPS.*拒绝/)
  assert.match(wpsRefused.hints.join('\n'), /系统「麦克风」总开关/)
  assert.match(wpsRefused.hints.join('\n'), /允许 WPS 使用麦克风/)
  assert.match(wpsRefused.hints.join('\n'), /已允许麦克风的 Chrome 打开同一原网址测试/)
  assert.equal(wpsRefused.canRetry, true)

  const doubaoRefused = diagnoseMic(notAllowed, { hasApi: true, isSecure: true, userAgent: ANDROID_DOUBAO_UA })
  assert.equal(doubaoRefused.kind, 'refused')
  assert.match(doubaoRefused.summary, /豆包.*拒绝/)
  assert.match(doubaoRefused.hints.join('\n'), /系统「麦克风」总开关/)
  assert.match(doubaoRefused.hints.join('\n'), /允许 豆包 使用麦克风/)
  assert.match(doubaoRefused.hints.join('\n'), /Chrome/)

  const genericAndroidRefused = diagnoseMic(notAllowedWithGetUserMediaText, {
    hasApi: true,
    isSecure: true,
    userAgent: ANDROID_WEBVIEW_UA
  })
  assert.equal(genericAndroidRefused.kind, 'refused')
  assert.match(genericAndroidRefused.hints.join('\n'), /系统「麦克风」总开关/)
  assert.match(genericAndroidRefused.hints.join('\n'), /WPS 或豆包/)
  assert.match(genericAndroidRefused.hints.join('\n'), /Chrome/)

  const httpsSecDiag = diagnoseMic(httpsSecurityErr, { hasApi: true, isSecure: true, userAgent: ANDROID_WPS_UA })
  assert.equal(httpsSecDiag.kind, 'refused')
  assert.equal(httpsSecDiag.canRetry, true)

  const originSecDiag = diagnoseMic(insecureOriginErr, { hasApi: true, isSecure: true, userAgent: ANDROID_WPS_UA })
  assert.equal(originSecDiag.kind, 'insecure')

  const desktopRefused = diagnoseMic(notAllowed, { hasApi: true, isSecure: true, userAgent: DESKTOP_CHROME_UA })
  assert.equal(desktopRefused.kind, 'refused')
  assert.doesNotMatch(desktopRefused.hints.join('\n'), /Android/)
  assert.match(desktopRefused.hints.join('\n'), /Safari|Chrome|Edge/)
}

// 5. Device not found vs locally occupied/unreadable vs host view-only
{
  const notFound = diagnoseMic(new DOMException('Requested device not found', 'NotFoundError'), {
    hasApi: true,
    isSecure: true,
    userAgent: ANDROID_WEBVIEW_UA
  })
  assert.equal(notFound.kind, 'notFound')
  assert.match(notFound.summary, /没有找到可用的麦克风/)
  assert.equal(notFound.canRetry, true)

  for (const err of [
    new DOMException('Could not start audio source', 'NotReadableError'),
    new DOMException('Track start failed', 'TrackStartError'),
    new Error('麦克风已断开'),
    new DOMException('Constraint failed', 'OverconstrainedError')
  ]) {
    const diag = diagnoseMic(err, { hasApi: true, isSecure: true, userAgent: ANDROID_DOUBAO_UA })
    assert.equal(diag.kind, 'localBusy', err.name + ':' + err.message)
    assert.equal(diag.canRetry, true)
  }

  const viewOnly = diagnoseMic(new Error('当前仅能查看，无法执行此操作'), {
    hasApi: true,
    isSecure: true,
    userAgent: ANDROID_WPS_UA
  })
  assert.equal(viewOnly.kind, 'hostPermission')
  assert.doesNotMatch(viewOnly.hints.join('\n'), /应用权限|Chrome|WPS|豆包/)
}

// 6. Manual case 'mic' saves lastMicError, Retry really enters link.mic(true), and success never falsely reports failure
{
  setBrowserEnv({
    userAgent: ANDROID_WPS_UA,
    isSecureContext: true,
    mediaDevices: forbiddenMediaDevices,
    permissions: forbiddenPermissions
  })

  const refusedErr = new DOMException('Permission denied', 'NotAllowedError')
  const busyErr = new Error('另一台设备正在使用麦克风')
  let attempt = 0

  const harness = makeApp(async (enable, app) => {
    if (!enable) {
      app.handle('mic', false)
      return
    }
    attempt++
    if (attempt === 1) throw refusedErr
    if (attempt === 2) throw busyErr
    app.handle('mic', true)
  })

  // Manual click #1 -> NotAllowedError
  await harness.app.tool('mic')
  assert.deepEqual(harness.micCalls, [true])
  assert.equal(harness.app.options.mic, false)
  assert.equal(harness.app.lastMicError, refusedErr)
  assert.equal(harness.panel.current, 'mic')
  assert.match(harness.summaryText(), /WPS.*拒绝/)

  // Close panel and reopen helpMic() without arguments -> remembers manual lastMicError
  harness.panel.close()
  harness.app.helpMic()
  assert.equal(harness.panel.current, 'mic')
  assert.match(harness.summaryText(), /WPS.*拒绝/)

  // Copy button still works
  let btns = harness.buttons()
  assert.equal(btns.length, 2)
  assert.equal(btns[0].text(), '复制原网址')
  assert.equal(btns[1].text(), '重新请求授权')
  btns[0].click()
  await harness.flush()
  assert.equal(harness.copyCalls, 1)

  // Retry button #1 while panel is open -> closes drawer and REALLY enters link.mic(true), updates lastMicError to hostBusy
  const closeBefore = harness.panel.closeCalls
  btns[1].click()
  await harness.flush()
  assert.equal(harness.panel.closeCalls, closeBefore + 1)
  assert.deepEqual(harness.micCalls, [true, true])
  assert.equal(harness.app.options.mic, false)
  assert.equal(harness.app.lastMicError, busyErr)
  assert.equal(harness.panel.current, 'mic')
  assert.match(harness.summaryText(), /另一台设备正在使用麦克风/)
  assert.doesNotMatch(harness.hintsText(), /应用权限|Chrome|WPS|豆包/)

  // Retry button #2 -> succeeds!
  btns = harness.buttons()
  assert.equal(btns[1].text(), '重试麦克风')
  const toastsBefore = harness.toasts.length
  btns[1].click()
  await harness.flush()
  assert.deepEqual(harness.micCalls, [true, true, true])
  assert.equal(harness.app.micActive, true)
  assert.equal(harness.app.lastMicError, null)
  assert.equal(harness.panel.current, null)
  assert.equal(harness.toasts.length, toastsBefore)

  // Opening helpMic() after success never falsely reports failure
  harness.app.helpMic()
  assert.equal(harness.panel.current, 'mic')
  assert.equal(harness.summaryText(), '已连接电脑麦克风。')
  assert.doesNotMatch(harness.summaryText() + harness.hintsText(), /拒绝|失败|缺少|占用|Chrome/)
  btns = harness.buttons()
  assert.equal(btns.length, 2)
  assert.equal(btns[0].text(), '复制原网址')
  assert.equal(btns[1].text(), '关闭麦克风')

  // Even with a stale error object or missing API flag, micActive: true never falsely reports failure
  const activeDiag = diagnoseMic(refusedErr, {
    micActive: true,
    hasApi: false,
    isSecure: false,
    userAgent: ANDROID_WPS_UA
  })
  assert.equal(activeDiag.kind, 'active')
  assert.equal(activeDiag.summary, '已连接电脑麦克风。')

  // Clicking "关闭麦克风" enters link.mic(false), then helpMic() reports idle (not failure)
  btns[1].click()
  await harness.flush()
  assert.deepEqual(harness.micCalls, [true, true, true, false])
  assert.equal(harness.app.micActive, false)
  assert.equal(harness.app.lastMicError, null)
  harness.app.helpMic()
  assert.equal(harness.summaryText(), '麦克风未开启。')
}

console.log('mic-help tests passed')
