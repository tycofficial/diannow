/** Pure-JS Node tests for frequent app & window prioritization in client/tools.js.
 * Does not touch real OS windows, browsers, or network. */
import assert from 'node:assert/strict'

const trackedTimers = new Set()
const origSetTimeout = globalThis.setTimeout
const origClearTimeout = globalThis.clearTimeout
const origDateNow = Date.now

globalThis.setTimeout = (fn, ms, ...args) => {
  const handle = origSetTimeout(() => {
    trackedTimers.delete(handle)
    fn(...args)
  }, ms)
  handle.unref?.()
  trackedTimers.add(handle)
  return handle
}
globalThis.clearTimeout = handle => {
  trackedTimers.delete(handle)
  return origClearTimeout(handle)
}

function clearTrackedTimers() {
  for (const handle of [...trackedTimers]) origClearTimeout(handle)
  trackedTimers.clear()
}

function matchSimple(el, part) {
  if (!part) return false
  if (part.startsWith('#')) return el.id === part.slice(1)
  if (part.startsWith('.')) return el.classList.contains(part.slice(1))
  const attr = part.match(/^\[([^=\]]+)(?:="([^"]*)")?\]$/)
  if (attr) {
    const key = attr[1], want = attr[2]
    const dataKey = key.startsWith('data-') ? key.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase()) : null
    const val = dataKey && dataKey in el.dataset ? String(el.dataset[dataKey]) : el.getAttribute(key)
    return want === undefined ? val !== null : val === want
  }
  return el.tagName === part.toUpperCase()
}

class FakeElement {
  constructor(tag, id = '') {
    this.tagName = tag.toUpperCase()
    this.id = id
    this.className = ''
    this.children = []
    this.parentNode = null
    this.attributes = new Map()
    this.listeners = new Map()
    this.dataset = {}
    this.style = { setProperty() {} }
    this.value = ''
    this.disabled = false
    this.hidden = false
    this.open = false
    this.scrollTop = 0
    this.textContent = ''
    this.type = ''
    this.placeholder = ''
    this.title = ''
    this.offsetParent = null
  }
  get classList() {
    const el = this
    const tokens = () => new Set(el.className ? el.className.trim().split(/\s+/).filter(Boolean) : [])
    const write = set => { el.className = [...set].join(' ') }
    return {
      add(...cls) { const s = tokens(); for (const c of cls) if (c) s.add(c); write(s) },
      remove(...cls) { const s = tokens(); for (const c of cls) s.delete(c); write(s) },
      contains(c) { return tokens().has(c) },
      toggle(c, force) {
        const s = tokens()
        const on = force === undefined ? !s.has(c) : Boolean(force)
        if (on) s.add(c); else s.delete(c)
        write(s)
        return on
      }
    }
  }
  get isConnected() {
    let cur = this
    while (cur) {
      if (cur === rootEl) return true
      cur = cur.parentNode
    }
    return false
  }
  contains(node) {
    let cur = node
    while (cur) {
      if (cur === this) return true
      cur = cur.parentNode
    }
    return false
  }
  get firstChild() { return this.children[0] || null }
  get firstElementChild() { return this.children[0] || null }
  setAttribute(k, v) { this.attributes.set(k, String(v)) }
  getAttribute(k) { return this.attributes.get(k) ?? null }
  append(...nodes) {
    for (const n of nodes) {
      if (typeof n === 'string') { this.textContent += n; continue }
      if (n.parentNode) n.remove()
      n.parentNode = this
      this.children.push(n)
    }
  }
  insertBefore(node, ref) {
    if (node.parentNode) node.remove()
    const idx = this.children.indexOf(ref)
    node.parentNode = this
    if (idx === -1) this.children.push(node)
    else this.children.splice(idx, 0, node)
  }
  replaceChildren(...nodes) {
    for (const c of this.children) c.parentNode = null
    this.children = []
    this.textContent = ''
    this.append(...nodes)
  }
  replaceWith(...nodes) {
    if (!this.parentNode) return
    const parent = this.parentNode
    const idx = parent.children.indexOf(this)
    if (idx < 0) return
    this.parentNode = null
    const items = []
    for (const n of nodes) {
      if (typeof n === 'string') continue
      if (n.parentNode) n.remove()
      n.parentNode = parent
      items.push(n)
    }
    parent.children.splice(idx, 1, ...items)
  }
  remove() {
    if (!this.parentNode) return
    const idx = this.parentNode.children.indexOf(this)
    if (idx >= 0) this.parentNode.children.splice(idx, 1)
    this.parentNode = null
  }
  addEventListener(type, fn, opts) {
    const list = this.listeners.get(type) || []
    list.push({ fn, once: Boolean(opts?.once) })
    this.listeners.set(type, list)
  }
  removeEventListener(type, fn) {
    const list = this.listeners.get(type)
    if (!list) return
    this.listeners.set(type, list.filter(x => x.fn !== fn))
  }
  dispatchEvent(evt) {
    evt.target ??= this
    const list = [...(this.listeners.get(evt.type) || [])]
    for (const item of list) {
      if (item.once) this.removeEventListener(evt.type, item.fn)
      item.fn(evt)
    }
  }
  focus() {}
  blur() {}
  scrollIntoView() {}
  click() {
    if (this.disabled) return
    this.dispatchEvent({ type: 'click', target: this, preventDefault() {}, stopPropagation() {} })
  }
  all() {
    const out = []
    const walk = el => {
      for (const c of el.children) { out.push(c); walk(c) }
    }
    walk(this)
    return out
  }
  find(pred) { return this.all().find(pred) || null }
  findAll(pred) { return this.all().filter(pred) }
  querySelectorAll(sel) {
    const parts = String(sel).trim().split(/\s+/).filter(Boolean)
    if (!parts.length) return []
    let candidates = this.all().filter(el => matchSimple(el, parts[0]))
    for (let i = 1; i < parts.length; i++) {
      const next = []
      for (const c of candidates) {
        for (const d of c.all()) if (matchSimple(d, parts[i]) && !next.includes(d)) next.push(d)
      }
      candidates = next
    }
    return candidates
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null }
}

const rootEl = new FakeElement('body')
const winListeners = new Map()
globalThis.window = globalThis
globalThis.addEventListener = (type, fn, opts) => {
  const list = winListeners.get(type) || []
  list.push({ fn, once: Boolean(opts?.once) })
  winListeners.set(type, list)
}
globalThis.removeEventListener = (type, fn) => {
  const list = winListeners.get(type)
  if (list) winListeners.set(type, list.filter(x => x.fn !== fn))
}
globalThis.document = {
  body: rootEl,
  activeElement: null,
  querySelector: sel => rootEl.querySelector(sel),
  querySelectorAll: sel => rootEl.querySelectorAll(sel),
  getElementById: id => rootEl.find(el => el.id === id),
  createElement: tag => new FakeElement(tag),
  createElementNS: (_ns, tag) => new FakeElement(tag)
}

function makeStorage() {
  const map = new Map()
  return {
    _map: map,
    throwAll: false,
    throwGet: false,
    throwSet: false,
    getItem(k) {
      if (this.throwAll || this.throwGet) throw new Error('SecurityError: storage denied')
      return map.has(String(k)) ? map.get(String(k)) : null
    },
    setItem(k, v) {
      if (this.throwAll || this.throwSet) throw new Error('QuotaExceededError: storage denied')
      map.set(String(k), String(v))
    },
    removeItem(k) {
      if (this.throwAll || this.throwSet) throw new Error('SecurityError: storage denied')
      map.delete(String(k))
    },
    clear() { map.clear() },
    keys() { return [...map.keys()] }
  }
}

let activeStorage = makeStorage()
function setStorage(storage) {
  activeStorage = storage
  Object.defineProperty(globalThis, 'localStorage', {
    configurable: true,
    writable: true,
    value: storage
  })
}
setStorage(activeStorage)

const { Drawer } = await import('../client/panels.js')
const {
  Tools,
  APP_USAGE_KEY,
  normalizeAppName,
  itemAppKey,
  readAppUsage,
  recordAppUsage,
  clearAppUsage,
  matchAppItem,
  sortFrequentItems
} = await import('../client/tools.js')

let fakeNow = 1_700_000_000_000
Date.now = () => fakeNow

function mountDrawerDom() {
  clearTrackedTimers()
  winListeners.clear()
  rootEl.replaceChildren()
  const el = (tag, id, ...kids) => {
    const n = new FakeElement(tag, id)
    n.append(...kids)
    return n
  }
  rootEl.append(
    el('div', 'shade'),
    el('aside', 'drawer', el('h2', 'panelTitle'), el('div', 'panelTools'), el('section', 'panel')),
    el('dialog', 'modal', el('div', 'dialogContent'))
  )
}

function createHarness({ apps = [], windows = [], onOpen = null, onSwitch = null, linkState = {} } = {}) {
  mountDrawerDom()
  const toasts = []
  const calls = []
  const switches = []
  let pending = []
  const app = {
    mode: 'desktop',
    access: 'control',
    switching: false,
    sourceError: null,
    keys: { reset() {} },
    reflect() {},
    focus() {},
    fit: async () => {},
    viewport: () => ({ width: 1280, height: 720, zoom: 1 }),
    toast(msg) { toasts.push(msg) },
    run(task) {
      const p = Promise.resolve().then(task).catch(err => {
        if (!['AbortError', 'MediaPaused'].includes(err?.name)) toasts.push(err?.message || 'failed')
      })
      pending.push(p)
      return p
    },
    async flush() {
      while (pending.length) {
        const batch = pending
        pending = []
        await Promise.all(batch)
      }
    },
    async switch(spec, focus) {
      switches.push({ spec, focus })
      if (onSwitch) return await onSwitch(spec, focus, app)
    },
    link: {
      ready: true,
      active: true,
      ...linkState,
      async call(op, args) {
        calls.push({ op, args })
        if (op === 'apps') return apps.map(item => ({ ...item }))
        if (op === 'windows') return windows.map(item => ({ ...item }))
        if (op === 'open') {
          if (onOpen) return await onOpen(args, app)
          return { ok: true }
        }
        return {}
      }
    }
  }
  app.panel = new Drawer(app)
  app.tools = new Tools(app)
  const stack = () => document.querySelector('#panel .stack')
  const renderedRows = () => stack()?.querySelectorAll('.link-row') || []
  const renderedTitles = () => renderedRows().map(el => el.getAttribute('aria-label'))
  const searchInput = () => document.querySelector('#panel input')
  const setSearch = value => {
    const input = searchInput()
    assert(input, 'search input missing')
    input.value = value
    input.oninput()
  }
  const clickRow = async label => {
    const row = renderedRows().find(el => el.getAttribute('aria-label') === label)
    assert(row, 'row not found: ' + label)
    row.click()
    await app.flush()
  }
  const clickFullscreen = async label => {
    const btn = stack()?.find(el => el.tagName === 'BUTTON' && el.getAttribute('aria-label') === '全屏打开 ' + label)
    assert(btn, 'fullscreen button not found: ' + label)
    btn.click()
    await app.flush()
  }
  return { app, toasts, calls, switches, renderedRows, renderedTitles, searchInput, setSearch, clickRow, clickFullscreen }
}

function resetAll() {
  clearTrackedTimers()
  setStorage(makeStorage())
  clearAppUsage()
  fakeNow = 1_700_000_000_000
}

try {
  // === 1. Cold-start ChatGPT/Codex appropriate priority & stability (without polluting localStorage) ===
  {
    resetAll()
    const apps = [
      { title: 'Notepad', ref: 'a1' },
      { title: 'Google Chrome', ref: 'a2' },
      { title: 'ChatGPT', ref: 'a3' },
      { title: 'Visual Studio Code', ref: 'a4' },
      { title: 'Codex', ref: 'a5' },
      { title: 'WeChat', ref: 'a6' },
      { title: 'K-Lite Codec Pack', ref: 'a7' }
    ]
    const windows = [
      { title: 'Doc 1', app: 'Google Chrome', ref: 'w1' },
      { title: 'app.js', app: 'Code', ref: 'w2' },
      { title: 'Agent Session', app: 'Codex.exe', ref: 'w3' },
      { title: 'notes.txt', app: 'Notepad', ref: 'w4' },
      { title: 'Assistant', app: 'ChatGPT.exe', ref: 'w5' },
      { title: 'Family', app: 'WeChat', ref: 'w6' }
    ]
    const h = createHarness({ apps, windows })

    await h.app.tools.list('apps')
    assert.deepEqual(
      h.renderedTitles(),
      ['ChatGPT', 'Codex', 'Notepad', 'Google Chrome', 'Visual Studio Code', 'WeChat', 'K-Lite Codec Pack'],
      'cold-start apps should prioritize ChatGPT and Codex while keeping original relative order'
    )
    assert.equal(activeStorage.getItem(APP_USAGE_KEY), null, 'cold-start display must not write fake usage')

    await h.app.tools.list('windows')
    assert.deepEqual(
      h.renderedTitles(),
      ['Agent Session', 'Assistant', 'Doc 1', 'app.js', 'notes.txt', 'Family'],
      'cold-start windows should prioritize Codex and ChatGPT stably by original order'
    )
    assert.equal(activeStorage.getItem(APP_USAGE_KEY), null)
    h.app.panel.close()
  }

  // === 2. Count desc -> recency desc -> priority tie-break -> stable order (apps & windows) ===
  {
    resetAll()
    const apps = [
      { title: 'Notepad', ref: 'a1' },
      { title: 'Google Chrome', ref: 'a2' },
      { title: 'ChatGPT', ref: 'a3' },
      { title: 'Codex', ref: 'a4' },
      { title: 'Visual Studio Code', ref: 'a5' }
    ]
    const h = createHarness({ apps })

    // Open Notepad once at t=1000 -> actual usage (count 1) beats unused ChatGPT/Codex (count 0)
    await h.app.tools.list('apps')
    fakeNow = 1000
    await h.clickRow('Notepad')
    await h.app.tools.list('apps')
    assert.deepEqual(
      h.renderedTitles(),
      ['Notepad', 'ChatGPT', 'Codex', 'Google Chrome', 'Visual Studio Code'],
      'actual usage count 1 must beat unused ChatGPT/Codex, which stay above other unused apps'
    )

    // Open Google Chrome once at t=2000 -> same count (1), more recent than Notepad (1000)
    fakeNow = 2000
    await h.clickRow('Google Chrome')
    await h.app.tools.list('apps')
    assert.deepEqual(
      h.renderedTitles(),
      ['Google Chrome', 'Notepad', 'ChatGPT', 'Codex', 'Visual Studio Code'],
      'equal usage counts must tie-break by most recent timestamp'
    )

    // Open Notepad again at t=3000 -> count 2 beats Chrome count 1
    fakeNow = 3000
    await h.clickRow('Notepad')
    await h.app.tools.list('apps')
    assert.deepEqual(
      h.renderedTitles(),
      ['Notepad', 'Google Chrome', 'ChatGPT', 'Codex', 'Visual Studio Code'],
      'higher usage count must rank first'
    )

    // Open ChatGPT twice (t=2500, t=2600) -> same count (2) as Notepad (t=3000), Notepad is more recent
    fakeNow = 2500
    await h.clickRow('ChatGPT')
    fakeNow = 2600
    await h.clickRow('ChatGPT')
    await h.app.tools.list('apps')
    assert.deepEqual(
      h.renderedTitles(),
      ['Notepad', 'ChatGPT', 'Google Chrome', 'Codex', 'Visual Studio Code'],
      'same count tie-break must still honor recency before ChatGPT priority'
    )

    // Exact same count and same timestamp: ChatGPT beats non-priority, equal non-priority stays stable
    resetAll()
    recordAppUsage('Alpha', false, 5000)
    recordAppUsage('Beta', false, 5000)
    recordAppUsage('ChatGPT', false, 5000)
    assert.deepEqual(
      sortFrequentItems([{ title: 'Alpha' }, { title: 'Beta' }, { title: 'ChatGPT' }], false).map(x => x.title),
      ['ChatGPT', 'Alpha', 'Beta']
    )
    assert.deepEqual(
      sortFrequentItems([{ title: 'Beta' }, { title: 'Alpha' }], false).map(x => x.title),
      ['Beta', 'Alpha'],
      'equal count and timestamp must remain stable'
    )

    // Multiple windows of the same app preserve original relative order
    const sameAppWindows = [
      { title: 'Tab 1', app: 'Alpha', ref: 'w1' },
      { title: 'Tab 2', app: 'Alpha', ref: 'w2' },
      { title: 'Tab 3', app: 'Alpha', ref: 'w3' }
    ]
    assert.deepEqual(
      sortFrequentItems(sameAppWindows, true).map(x => x.title),
      ['Tab 1', 'Tab 2', 'Tab 3']
    )
    h.app.panel.close()
  }

  // === 3. Only successful open and successful pick (normal & fullscreen) record usage ===
  {
    resetAll()
    let shouldFailOpen = true
    let shouldFailSwitch = true
    const apps = [
      { title: 'Notepad', ref: 'a1' },
      { title: 'Calculator', ref: 'a2' }
    ]
    const windows = [
      { title: 'Notes', app: 'Notepad', ref: 'w1' },
      { title: 'Calc', app: 'Calculator', ref: 'w2' }
    ]
    const h = createHarness({
      apps,
      windows,
      onOpen: async () => { if (shouldFailOpen) throw new Error('open failed') },
      onSwitch: async () => { if (shouldFailSwitch) throw new Error('switch failed') }
    })

    // Failed open must NOT record
    await h.app.tools.list('apps')
    fakeNow = 1000
    await h.clickRow('Notepad')
    assert.equal(readAppUsage().size, 0, 'failed open must not record usage')

    // Successful open records count 1
    shouldFailOpen = false
    fakeNow = 1100
    await h.clickRow('Notepad')
    assert.deepEqual(readAppUsage().get('notepad'), { count: 1, lastUsed: 1100 })

    // Failed pick (both normal and fullscreen) must NOT record
    await h.app.tools.list('windows')
    fakeNow = 1200
    await h.clickRow('Calc')
    await h.clickFullscreen('Calc')
    assert.equal(readAppUsage().has('calculator'), false, 'failed window pick must not record usage')

    // Blocked pick (switching=true or link.ready=false) must NOT record
    shouldFailSwitch = false
    h.app.switching = true
    await h.clickRow('Calc')
    h.app.switching = false
    h.app.link.ready = false
    await h.clickRow('Calc')
    h.app.link.ready = true
    assert.equal(readAppUsage().has('calculator'), false, 'no-op pick while switching/not-ready must not record')

    // Successful normal pick AND fullscreen pick BOTH record usage
    await h.app.tools.list('windows')
    fakeNow = 1300
    await h.clickRow('Calc')
    assert.deepEqual(readAppUsage().get('calculator'), { count: 1, lastUsed: 1300 })
    fakeNow = 1400
    await h.clickFullscreen('Calc')
    assert.deepEqual(readAppUsage().get('calculator'), { count: 2, lastUsed: 1400 })
    assert.equal(h.switches.at(-1).focus, true)

    await h.app.tools.list('windows')
    assert.deepEqual(h.renderedTitles(), ['Calc', 'Notes'])
    h.app.panel.close()

    // Switch resolving after setting app.sourceError (noSource fallback) must NOT record
    const hErr = createHarness({
      windows: [{ title: 'Paint Doc', app: 'Paint', ref: 'w3' }],
      onSwitch: async (_spec, _focus, app) => { app.sourceError = { text: 'capture lost' } }
    })
    await hErr.app.tools.list('windows')
    await hErr.clickRow('Paint Doc')
    assert.equal(readAppUsage().has('paint'), false, 'switch ending in sourceError must not record')
    hErr.app.panel.close()
  }

  // === 4. Search finds ChatGPT and Codex by either name without over-matching unrelated apps ===
  {
    resetAll()
    // 4a. Only ChatGPT present
    const hChatOnly = createHarness({
      apps: [
        { title: 'Notepad', ref: 'a1' },
        { title: 'ChatGPT', ref: 'a2' },
        { title: 'Visual Studio Code', ref: 'a3' },
        { title: 'WeChat', ref: 'a4' }
      ]
    })
    await hChatOnly.app.tools.list('apps')
    for (const q of ['ChatGPT', 'chatgpt', 'Chat GPT', 'Codex', 'codex', 'Ｃｏｄｅｘ', 'OpenAI Codex']) {
      hChatOnly.setSearch(q)
      assert.deepEqual(hChatOnly.renderedTitles(), ['ChatGPT'], `query "${q}" must find ChatGPT`)
    }
    hChatOnly.setSearch('code')
    assert.deepEqual(hChatOnly.renderedTitles(), ['Visual Studio Code'], 'query "code" must not match ChatGPT')
    hChatOnly.setSearch('chat')
    assert.deepEqual(hChatOnly.renderedTitles(), ['ChatGPT', 'WeChat'])
    hChatOnly.app.panel.close()

    // 4b. Only Codex present
    const hCodexOnly = createHarness({
      apps: [
        { title: 'Notepad', ref: 'a1' },
        { title: 'Codex', ref: 'a2' },
        { title: 'Visual Studio Code', ref: 'a3' },
        { title: 'WeChat', ref: 'a4' }
      ]
    })
    await hCodexOnly.app.tools.list('apps')
    for (const q of ['Codex', 'codex', 'ChatGPT', 'chatgpt', 'Chat GPT', 'ＣｈａｔＧＰＴ', 'ChatGPT Desktop']) {
      hCodexOnly.setSearch(q)
      assert.deepEqual(hCodexOnly.renderedTitles(), ['Codex'], `query "${q}" must find Codex`)
    }
    hCodexOnly.setSearch('chat')
    assert.deepEqual(hCodexOnly.renderedTitles(), ['WeChat'], 'query "chat" must not match Codex')
    hCodexOnly.setSearch('code')
    assert.deepEqual(hCodexOnly.renderedTitles(), ['Codex', 'Visual Studio Code'])
    hCodexOnly.app.panel.close()

    // 4c. Both ChatGPT & Codex present in apps + windows (and usage order applies within search results)
    recordAppUsage('Codex', false, 2000)
    const hBoth = createHarness({
      apps: [
        { title: 'Notepad', ref: 'a1' },
        { title: 'ChatGPT', ref: 'a2' },
        { title: 'Codex', ref: 'a3' }
      ],
      windows: [
        { title: 'Daily Notes', app: 'ChatGPT.exe', ref: 'w1' },
        { title: 'Spec Review', app: 'Codex.exe', ref: 'w2' },
        { title: 'ChatGPT - Docs', app: 'Google Chrome', ref: 'w3' },
        { title: 'todo.txt', app: 'Notepad', ref: 'w4' }
      ]
    })
    await hBoth.app.tools.list('apps')
    hBoth.setSearch('chatgpt')
    assert.deepEqual(hBoth.renderedTitles(), ['Codex', 'ChatGPT'])
    hBoth.setSearch('codex')
    assert.deepEqual(hBoth.renderedTitles(), ['Codex', 'ChatGPT'])
    hBoth.setSearch('notepad')
    assert.deepEqual(hBoth.renderedTitles(), ['Notepad'])
    hBoth.setSearch('')
    assert.deepEqual(hBoth.renderedTitles(), ['Codex', 'ChatGPT', 'Notepad'])

    await hBoth.app.tools.list('windows')
    hBoth.setSearch('chatgpt')
    assert.deepEqual(hBoth.renderedTitles(), ['Spec Review', 'Daily Notes', 'ChatGPT - Docs'])
    hBoth.setSearch('codex')
    assert.deepEqual(hBoth.renderedTitles(), ['Spec Review', 'Daily Notes'])
    assert.equal(matchAppItem({ title: 'ChatGPT - Docs', app: 'Google Chrome' }, 'codex', true), false)
    hBoth.app.panel.close()
  }

  // === 5. App name normalization, cross-list sharing, and persistence after reload ===
  {
    resetAll()
    for (const variant of [
      'ChatGPT', '  chatgpt.EXE ', 'Chat GPT', 'Chat-GPT', 'Chat_GPT',
      'ChatGPT Desktop', 'OpenAI ChatGPT', 'ＣｈａｔＧＰＴ',
      'C:\\Program Files\\OpenAI\\ChatGPT\\ChatGPT.exe', '/Applications/ChatGPT.app/'
    ]) {
      assert.equal(normalizeAppName(variant), 'chatgpt', 'failed normalizing: ' + variant)
    }
    for (const variant of [
      'Codex', 'CODEX.exe', 'OpenAI Codex', 'Codex Desktop', 'Codex App',
      'Codex - 快捷方式.lnk', 'Ｃｏｄｅｘ', 'C:\\Users\\dev\\Codex\\Codex.exe'
    ]) {
      assert.equal(normalizeAppName(variant), 'codex', 'failed normalizing: ' + variant)
    }
    assert.equal(normalizeAppName('  Google   Chrome (64-bit).exe  '), 'google chrome')
    assert.equal(normalizeAppName('Visual Studio Code - Shortcut.lnk'), 'visual studio code')
    assert.equal(normalizeAppName('微信.exe'), '微信')
    assert.equal(normalizeAppName('https://chatgpt.com/c/secret'), '')
    assert.equal(normalizeAppName('alice@example.com'), '')
    assert.equal(normalizeAppName('C:\\Users\\alice\\'), '')

    // Open in apps, pick normalized variant in windows, then simulate browser refresh (fresh DOM/Tools, same localStorage)
    const h1 = createHarness({
      apps: [
        { title: 'Notepad', ref: 'a1' },
        { title: 'ChatGPT Desktop', ref: 'a2' },
        { title: 'Google Chrome', ref: 'a3' }
      ],
      windows: [
        { title: 'Draft', app: 'ChatGPT.exe', ref: 'w1' },
        { title: 'Tab', app: 'google   chrome.EXE', ref: 'w2' },
        { title: 'Readme', app: 'Notepad', ref: 'w3' }
      ]
    })
    await h1.app.tools.list('apps')
    fakeNow = 1000
    await h1.clickRow('ChatGPT Desktop')
    fakeNow = 1100
    await h1.clickRow('Notepad')
    await h1.app.tools.list('windows')
    fakeNow = 1200
    await h1.clickRow('Draft')
    fakeNow = 1300
    await h1.clickRow('Tab')
    h1.app.panel.close()

    // Simulate reload: brand-new harness reading persisted localStorage
    const savedRaw = activeStorage.getItem(APP_USAGE_KEY)
    assert(savedRaw, 'usage must be persisted in localStorage')
    const h2 = createHarness({
      apps: [
        { title: 'Notepad', ref: 'a1' },
        { title: 'ChatGPT', ref: 'a2' },
        { title: 'Google Chrome', ref: 'a3' }
      ],
      windows: [
        { title: 'Readme', app: 'Notepad', ref: 'w3' },
        { title: 'Tab', app: 'Google Chrome', ref: 'w2' },
        { title: 'Draft', app: 'ChatGPT', ref: 'w1' }
      ]
    })
    await h2.app.tools.list('apps')
    assert.deepEqual(h2.renderedTitles(), ['ChatGPT', 'Google Chrome', 'Notepad'])
    await h2.app.tools.list('windows')
    assert.deepEqual(h2.renderedTitles(), ['Draft', 'Tab', 'Readme'])
    assert.equal(readAppUsage().get('chatgpt').count, 2)
    assert.equal(readAppUsage().get('google chrome').count, 1)
    assert.equal(readAppUsage().get('notepad').count, 1)
    h2.app.panel.close()
  }

  // === 6. Max 48 items cap ===
  {
    resetAll()
    for (let i = 0; i < 5; i++) recordAppUsage('Frequent App', false, 100 + i)
    for (let i = 1; i <= 60; i++) recordAppUsage('App ' + String(i).padStart(2, '0'), false, 200 + i)
    const stored = JSON.parse(activeStorage.getItem(APP_USAGE_KEY))
    assert.equal(stored.length, 48, 'stored list must never exceed 48 items')
    assert.equal(stored[0].name, 'frequent app')
    assert.equal(stored[0].count, 5)
    assert(stored.some(x => x.name === 'app 60'), 'most recent item must be kept')
    assert(stored.some(x => x.name === 'app 14'), '47th most recent count-1 item must be kept')
    assert(!stored.some(x => x.name === 'app 13'), 'oldest count-1 items beyond 48 must be evicted')

    // Same-timestamp burst also caps cleanly at 48 and retains newest
    resetAll()
    for (let i = 1; i <= 55; i++) recordAppUsage('Burst ' + String(i).padStart(2, '0'), false, 9000)
    const burst = JSON.parse(activeStorage.getItem(APP_USAGE_KEY))
    assert.equal(burst.length, 48)
    assert(burst.some(x => x.name === 'burst 55'))
    assert(burst.some(x => x.name === 'burst 08'))
    assert(!burst.some(x => x.name === 'burst 07'))
  }

  // === 7. Privacy: store ONLY app name, count, lastUsed; zero titles, paths, inputs, or accounts ===
  {
    resetAll()
    const h = createHarness({
      apps: [
        { title: 'C:\\Users\\bob\\AppData\\Local\\Programs\\Codex\\Codex.exe', ref: 'C:\\Users\\bob\\secret\\launch.lnk' }
      ],
      windows: [
        { title: '2027薪资机密-alice@corp.com.xlsx - Excel', app: 'EXCEL.EXE', ref: 'C:\\Users\\alice\\Documents\\2027薪资机密.xlsx' },
        { title: 'Private Inbox', app: 'Outlook (charlie@example.com)', ref: 'win:77' },
        { title: 'MySecretPasswordList.txt', app: '', ref: 'win:88' }
      ]
    })

    await h.app.tools.list('apps')
    h.setSearch('secret-search-input-david@corp.com')
    h.setSearch('')
    fakeNow = 3000
    await h.clickRow('C:\\Users\\bob\\AppData\\Local\\Programs\\Codex\\Codex.exe')

    await h.app.tools.list('windows')
    h.setSearch('another-private-query-eve@corp.com')
    h.setSearch('')
    fakeNow = 3100
    await h.clickRow('2027薪资机密-alice@corp.com.xlsx - Excel')
    fakeNow = 3200
    await h.clickRow('Private Inbox')
    fakeNow = 3300
    await h.clickRow('MySecretPasswordList.txt')

    assert.deepEqual(activeStorage.keys(), [APP_USAGE_KEY], 'must only write the dedicated localStorage key')
    const raw = activeStorage.getItem(APP_USAGE_KEY)
    const parsed = JSON.parse(raw)
    assert.deepEqual(parsed.map(x => x.name).sort(), ['codex', 'excel', 'outlook'])
    for (const entry of parsed) {
      assert.deepEqual(Object.keys(entry).sort(), ['count', 'lastUsed', 'name'], 'entry must contain ONLY name, count, lastUsed')
      assert.equal(typeof entry.name, 'string')
      assert.equal(typeof entry.count, 'number')
      assert.equal(typeof entry.lastUsed, 'number')
    }
    for (const forbidden of [
      '薪资', '机密', 'alice', 'bob', 'charlie', 'david', 'eve',
      'corp.com', 'example.com', 'Users', 'Documents', 'launch.lnk',
      'MySecretPasswordList', 'Private Inbox', 'secret-search-input', 'another-private-query', 'C:'
    ]) {
      assert(!raw.includes(forbidden), 'sensitive data leaked into localStorage: ' + forbidden)
    }
    assert.equal(itemAppKey({ title: 'MySecretPasswordList.txt', app: '' }, true), '')
    h.app.panel.close()
  }

  // === 8. Resilience: corrupted storage data & storage denied / quota exceeded ===
  {
    // 8a. Corrupted payloads must never crash and must heal on next valid write
    const corruptedPayloads = [
      '{broken json',
      'null',
      '123',
      '{}',
      '"hello"',
      JSON.stringify([
        null, 42, 'bad', {},
        { name: '', count: 5, lastUsed: 10 },
        { name: 'neg', count: -1, lastUsed: 10 },
        { name: 'zero', count: 0, lastUsed: 10 },
        { name: 'nan', count: 'abc', lastUsed: 10 },
        { name: 'badtime', count: 2, lastUsed: -5 }
      ])
    ]
    for (const payload of corruptedPayloads) {
      resetAll()
      activeStorage.setItem(APP_USAGE_KEY, payload)
      const h = createHarness({
        apps: [{ title: 'Notepad', ref: 'a1' }, { title: 'ChatGPT', ref: 'a2' }]
      })
      await h.app.tools.list('apps')
      assert.deepEqual(h.renderedTitles(), ['ChatGPT', 'Notepad'])
      fakeNow = 4000
      await h.clickRow('Notepad')
      const healed = JSON.parse(activeStorage.getItem(APP_USAGE_KEY))
      assert.deepEqual(healed, [{ name: 'notepad', count: 1, lastUsed: 4000 }])
      h.app.panel.close()
    }

    // 8b. Partially valid corrupted data: merges normalized duplicates, drops extra fields & >48, safe with __proto__
    resetAll()
    const mixed = [
      { name: 'ChatGPT.exe', count: 2, lastUsed: 100, title: 'leak', path: 'C:\\x' },
      { name: 'Chat GPT', count: 3, lastUsed: 250, account: 'a@b.com' },
      { name: '__proto__', count: 1, lastUsed: 50 },
      { name: 'constructor', count: 1, lastUsed: 60 },
      { name: 'broken', count: null, lastUsed: 70 }
    ]
    for (let i = 1; i <= 55; i++) mixed.push({ name: 'Extra ' + i, count: 1, lastUsed: 10 + i })
    activeStorage.setItem(APP_USAGE_KEY, JSON.stringify(mixed))
    const parsedMap = readAppUsage()
    assert.equal(parsedMap.size, 48)
    assert.deepEqual(parsedMap.get('chatgpt'), { count: 5, lastUsed: 250 })
    assert.equal(({}).count, undefined, 'must not pollute Object.prototype')

    // 8c. Storage completely denied (getItem & setItem throw) -> no crash + in-memory fallback works
    resetAll()
    activeStorage.throwAll = true
    const hBlocked = createHarness({
      apps: [
        { title: 'Notepad', ref: 'a1' },
        { title: 'ChatGPT', ref: 'a2' },
        { title: 'Calculator', ref: 'a3' }
      ]
    })
    await hBlocked.app.tools.list('apps')
    assert.deepEqual(hBlocked.renderedTitles(), ['ChatGPT', 'Notepad', 'Calculator'])
    fakeNow = 5000
    await hBlocked.clickRow('Calculator')
    await hBlocked.app.tools.list('apps')
    assert.deepEqual(hBlocked.renderedTitles(), ['Calculator', 'ChatGPT', 'Notepad'])
    hBlocked.app.panel.close()

    // 8d. localStorage getter itself throws SecurityError -> no crash + in-memory fallback works
    resetAll()
    Object.defineProperty(globalThis, 'localStorage', {
      configurable: true,
      get() { throw new Error('SecurityError: localStorage getter denied') }
    })
    const hGetterThrow = createHarness({
      windows: [
        { title: 'Doc', app: 'Notepad', ref: 'w1' },
        { title: 'Session', app: 'Codex', ref: 'w2' }
      ]
    })
    await hGetterThrow.app.tools.list('windows')
    assert.deepEqual(hGetterThrow.renderedTitles(), ['Session', 'Doc'])
    fakeNow = 6000
    await hGetterThrow.clickRow('Doc')
    await hGetterThrow.app.tools.list('windows')
    assert.deepEqual(hGetterThrow.renderedTitles(), ['Doc', 'Session'])
    hGetterThrow.app.panel.close()

    // 8e. QuotaExceededError on setItem while getItem works -> no crash + in-memory fallback works
    resetAll()
    activeStorage.throwSet = true
    const hQuota = createHarness({
      apps: [
        { title: 'Notepad', ref: 'a1' },
        { title: 'ChatGPT', ref: 'a2' }
      ]
    })
    await hQuota.app.tools.list('apps')
    fakeNow = 7000
    await hQuota.clickRow('Notepad')
    await hQuota.app.tools.list('apps')
    assert.deepEqual(hQuota.renderedTitles(), ['Notepad', 'ChatGPT'])
    hQuota.app.panel.close()
  }

  console.log('PASS: frequent app/window ordering, ChatGPT/Codex priority & dual-name search, normalization, persistence, 48-item cap, privacy, and storage fault tolerance')
} finally {
  clearTrackedTimers()
  Date.now = origDateNow
  setStorage(makeStorage())
}
