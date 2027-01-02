import { button, node } from './graphics.js'

const PINNED_SEARCH_TERMS = 'chatgpt / codex chatgpt codex 工作空间'
const MANUAL_SWITCH_HINT = '打开后请在原生账号菜单里选择已登录工作空间'

let workspaceBusy = false

export function matchesWorkspaceSearch(query) {
  const needle = String(query || '').trim().toLocaleLowerCase()
  if (!needle) return true
  if (PINNED_SEARCH_TERMS.includes(needle)) return true
  const tokens = needle.split(/\s+/).filter(Boolean)
  return tokens.length > 0 && tokens.every(part => PINNED_SEARCH_TERMS.includes(part))
}

export async function openChatGPTWorkspace(app, { focus = false, trigger = null } = {}) {
  if (workspaceBusy) return
  const owner = app.link
  if (!owner?.ready || !app.online || app.access !== 'control') {
    app.toast('仅在已授权的控制会话中可打开工作空间')
    return
  }
  if (app.switching) {
    app.toast('正在切换画面，请稍后重试')
    return
  }
  workspaceBusy = true
  if (trigger) trigger.disabled = true
  app.toast('正在查找 ChatGPT / Codex 窗口…', 2400)
  try {
    const res = await owner.call('aiWorkspace', {}, 12500)
    if (app.link !== owner || !owner.ready || app.access !== 'control') return
    if (res?.status === 'found' && res.ref) {
      await app.switch({ mode: 'window', ref: res.ref, viewport: app.viewport() }, focus)
      if (app.link === owner && app.mode === 'window') {
        app.toast(res.hint || '已进入 ChatGPT / Codex 窗口，请在原生账号菜单中选择已登录的工作空间', 5200)
      }
      return
    }
    if (res?.status === 'pending') {
      app.toast(res.message || '已请求打开 ChatGPT / Codex，暂未检测到图形窗口，请稍后刷新窗口列表', 4800)
      return
    }
    app.toast(res?.message || '暂无法打开 ChatGPT / Codex 窗口', 4200)
  } finally {
    workspaceBusy = false
    if (trigger && trigger.isConnected) trigger.disabled = false
  }
}

const PROVIDERS = { codex: 'Codex', antigravity: 'Antigravity' }
const COLORS = { 银灰:'#d8dcdf', 薄荷:'#74dfb3', 天蓝:'#87c5ff', 丁香:'#c6a4ff', 粉红:'#ffa3c5', 杏橙:'#ffbd84' }
const THEME_KEY = 'pro.aiUsageTheme.'
const REFRESH_MS = 300000
const statusOf = (app, link) => Boolean(link && app.link === link && link.ready && !link.stopped &&
  app.online && app.access === 'control' && !app.parked && !document.hidden)

function readColor(id) {
  try {
    const name = localStorage.getItem(THEME_KEY + id)
    if (Object.prototype.hasOwnProperty.call(COLORS, name)) return name
  } catch {}
  return id === 'codex' ? '银灰' : '薄荷'
}

function windowsOf(provider) {
  if (provider?.status !== 'ok') return []
  const rows = []
  for (const group of provider.groups || []) {
    for (const w of group.windows || []) {
      if (!Number.isFinite(w.remainingPercent)) continue
      const weekly = w.windowMins === 10080 || /week/i.test(w.label)
      const five = w.windowMins === 300 || /five hour|5.hour/i.test(w.label)
      const label = weekly ? '每周限额' : five ? '5 小时限额' : w.label || '当前周期'
      rows.push({ group:group.name === 'Gemini Models' ? 'Gemini' : group.name,
        label, pct:Math.min(100, Math.max(0, w.remainingPercent)), resetAt:w.resetAt })
    }
  }
  return rows
}

function dateLabel(iso) {
  if (!iso) return '暂未公布'
  const t = new Date(iso)
  return Number.isFinite(t.getTime()) ? t.toLocaleString('zh-CN', {
    month:'numeric', day:'numeric', hour:'2-digit', minute:'2-digit', hour12:false
  }) : '暂未公布'
}

function ringButton(id, toggle) {
  const el = button(PROVIDERS[id] + ' 额度', () => toggle(id), null, 'ai-ring')
  el.dataset.provider = id
  el.setAttribute('aria-haspopup','dialog')
  el.setAttribute('aria-expanded','false')
  el.setAttribute('aria-controls','usageCard')
  const meter = node('i', 'ai-meter-fill')
  meter.setAttribute('aria-hidden','true')
  el.replaceChildren(meter, node('b', '', id === 'codex' ? '◆' : '✦'))
  return el
}

export function openUsage(app) {
  app.usage?.toggle('codex')
}

export function installUsage(app) {
  const footer = document.querySelector('#bottom')
  const studio = document.querySelector('#studio')
  if (!footer || !studio) return
  const dock = node('div','ai-dock')
  const card = node('section','ai-usage')
  const rail = app.buttons.usage[0]
  card.id = 'usageCard'
  card.setAttribute('role','dialog')
  card.setAttribute('aria-modal','false')
  dock.hidden = card.hidden = true
  footer.prepend(dock)
  studio.append(card)
  const rings = {}, colors = {}
  let selected, managing = false, session, data, busy, timer, failed = false, nextRead = 0
  for (const id of Object.keys(PROVIDERS)) {
    colors[id] = readColor(id)
    rings[id] = ringButton(id,toggle)
    dock.append(rings[id])
  }
  const lookup = id => data?.providers?.find(p => p.id === id)
  function close() {
    if (!selected) return
    rings[selected].setAttribute('aria-expanded','false')
    selected = null
    card.hidden = true
    card.replaceChildren()
  }
  function toggle(id) {
    if (!statusOf(app,app.link)) return
    if (selected === id) return close()
    close()
    selected = id
    managing = false
    rings[id].setAttribute('aria-expanded','true')
    card.hidden = false
    draw()
    if (!data || Date.now() >= nextRead) load(false)
  }
  function draw() {
    for (const [key, el] of Object.entries(rings)) {
      const limit = windowsOf(lookup(key)).sort((a,b) => a.pct - b.pct)[0]
      const inside = limit ? [limit.group, limit.label, '剩余 ' + limit.pct + '%'].filter(Boolean).join(' · ')
        : busy ? '正在读取' : failed || data ? '暂不可用' : '点按查看'
      el.title = PROVIDERS[key] + ' · ' + inside
      el.setAttribute('aria-label', el.title)
      el.style.setProperty('--accent', COLORS[colors[key]])
      el.style.setProperty('--amount', (limit?.pct ?? 0) + '%')
      el.classList.toggle('unread',!limit)
    }
    const id = selected
    if (!id) return
    const name = PROVIDERS[id], provider = lookup(id)
    const rows = windowsOf(provider)
    card.dataset.provider = id
    card.setAttribute('aria-label',name + ' 用量')
    card.style.setProperty('--accent',COLORS[colors[id]])
    const source = provider?.planLabel ? '你的 ' + provider.planLabel + ' 套餐' : name
    const header = node('header','ai-header')
    const refresh = button('手动刷新',() => load(true),'refresh','icon-only')
    refresh.disabled = Boolean(busy)
    refresh.title = '手动刷新 · ' + dateLabel(provider?.sampledAt || data?.sampledAt)
    header.append(node('span','','额度来源：' + source),refresh)
    const list = node('div','ai-rows')
    let previous = ''
    for (const w of rows) {
      if (w.group && w.group !== previous) list.append(node('small','ai-group-title',w.group))
      previous = w.group
      const item = node('div','ai-row')
      item.title = '重置时间 ' + dateLabel(w.resetAt)
      item.append(node('span','',w.label),node('strong','','剩余 ' + w.pct + '%'))
      list.append(item)
      if (managing) list.append(node('small','ai-reset','重置时间 ' + dateLabel(w.resetAt)))
    }
    if (!rows.length) list.append(node('div','ai-row',busy ? '正在读取…' : '暂时读不到用量，请点刷新'))
    if (rows.length && Number.isFinite(provider.creditBalance)) {
      const balance = node('div','ai-row')
      balance.append(node('span','','额度'),node('span','','额度：' + provider.creditBalance))
      list.append(balance)
    }
    const extras = node('div','ai-extras')
    if (managing) {
      extras.append(node('small','',name + ' 颜色'))
      const palette = node('div','ai-colors')
      for (const [key, color] of Object.entries(COLORS)) {
        const swatch = button(key,() => {
          colors[id] = key
          try { localStorage.setItem(THEME_KEY + id,key) } catch {}
          draw()
          card.querySelector('[aria-pressed=true]')?.focus({preventScroll:true})
        },null,'ai-swatch')
        swatch.replaceChildren()
        swatch.style.setProperty('--tone',color)
        swatch.setAttribute('aria-pressed',String(key === colors[id]))
        palette.append(swatch)
      }
      extras.append(palette)
      if (provider?.sampledAt) extras.append(node('small','','更新于 ' + dateLabel(provider.sampledAt)))
    }
    const actions = node('div','ai-actions')
    const manage = button(managing ? '收起' : '管理用量', () => {
      managing = !managing
      draw()
      if (managing) card.querySelector('.ai-colors')?.scrollIntoView({block:'nearest'})
    })
    manage.setAttribute('aria-expanded',String(managing))
    actions.append(manage)
    if (id === 'codex') {
      const jump = button('切换工作空间',() => {
        close()
        app.run(() => openChatGPTWorkspace(app))
      })
      jump.title = MANUAL_SWITCH_HINT
      actions.append(jump)
    }
    if (getComputedStyle(dock).display === 'none' || !dock.getClientRects().length) {
      const other = id === 'codex' ? 'antigravity' : 'codex'
      header.prepend(button(PROVIDERS[other],() => toggle(other),null,'ai-other'))
    }
    card.replaceChildren(header,list,...(managing ? [extras] : []),actions)
  }
  function schedule() {
    clearTimeout(timer)
    if (statusOf(app,session) && !app.focused && !busy)
      timer = setTimeout(() => load(false),Math.max(0,nextRead - Date.now()))
  }
  async function load(refresh) {
    const owner = session
    if (busy || !statusOf(app,owner)) return
    clearTimeout(timer)
    const ticket = busy = {}
    draw()
    try {
      const reply = await owner.call('aiUsage', { refresh: Boolean(refresh) }, 20000)
      if (busy !== ticket || !statusOf(app,owner)) return
      data = reply
      failed = false
    } catch {
      if (busy !== ticket) return
      failed = true
      data = null
    } finally {
      if (busy === ticket) {
        busy = null
        nextRead = Date.now() + REFRESH_MS
        draw()
        schedule()
      }
    }
  }
  let focused = false
  function sync() {
    const owner = statusOf(app,app.link) ? app.link : null
    const focus = Boolean(app.focused)
    if (owner === session && focus === focused) return
    focused = focus
    if (owner !== session) {
      session = owner
      data = busy = null
      failed = false
      nextRead = Date.now() + 1600
      dock.hidden = !owner
      close()
      draw()
    }
    if (focus) close()
    schedule()
  }
  document.addEventListener('visibilitychange',sync)
  document.addEventListener('pointerdown',e => {
    if (selected && !dock.contains(e.target) && !card.contains(e.target) && !rail.contains(e.target)) close()
  },true)
  document.addEventListener('keydown',e => {
    if (!selected || e.key !== 'Escape') return
    e.stopImmediatePropagation()
    e.preventDefault()
    close()
  },true)
  window.addEventListener('resize',close)
  return { sync, toggle, close, get open() { return Boolean(selected) } }
}

export function mountPinnedWorkspace(app, kind) {
  if (kind !== 'windows' && kind !== 'apps') return
  const panel = app.panel
  if (panel.current !== kind) return
  const body = panel.body
  if (!body || body.querySelector('.ai-pinned')) return
  const search = body.querySelector('input[type="search"]')
  if (!search) return
  const items = search.nextElementSibling

  const pinned = node('div', 'stack ai-pinned')
  const title = 'ChatGPT / Codex'
  if (kind === 'windows') {
    const line = node('div', 'button-row')
    const row = panel.row(
      title,
      'windows',
      '已固定 · 切换到应用窗口',
      () => openChatGPTWorkspace(app, { focus: false })
    )
    row.classList.add('ai-pinned-row')
    const full = button(
      '全屏打开 ' + title,
      () => app.run(() => openChatGPTWorkspace(app, { focus: true })),
      'expand',
      'icon-only fixed'
    )
    line.append(row, full)
    pinned.append(line)
  } else {
    const row = panel.row(
      title,
      'apps',
      '已固定 · 打开应用窗口',
      () => openChatGPTWorkspace(app, { focus: false })
    )
    row.classList.add('ai-pinned-row')
    pinned.append(row)
  }
  search.insertAdjacentElement('afterend', pinned)

  const sync = () => {
    if (!pinned.isConnected) return
    const raw = search.value.trim()
    const hit = matchesWorkspaceSearch(raw)
    pinned.hidden = !hit
    if (items && items.isConnected) {
      const onlyEmpty = items.children.length === 1 && items.firstElementChild?.classList?.contains('empty')
      if (onlyEmpty) items.firstElementChild.hidden = Boolean(raw && hit)
    }
  }
  search.addEventListener('input', sync)
  let observer = null
  if (items && typeof MutationObserver === 'function') {
    observer = new MutationObserver(sync)
    observer.observe(items, { childList: true })
  }
  const prevTeardown = panel.teardown
  panel.teardown = () => {
    search.removeEventListener('input', sync)
    observer?.disconnect()
    prevTeardown?.()
  }
  sync()
}
