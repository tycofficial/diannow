import { button, node, glyph } from './graphics.js'
import { defer, unbinary } from './portal.js'

export const $ = selector => document.querySelector(selector)

export class Popups {
  constructor() {
    this.box = $('#modal')
    this.contents = $('#dialogContent')
    this.box.addEventListener('cancel', e => { e.preventDefault(); this.finish(null) })
    this.box.addEventListener('click', e => {
      if (e.target !== this.box) return
      const b = this.box.getBoundingClientRect()
      if (e.clientX < b.left || e.clientX > b.right || e.clientY < b.top || e.clientY > b.bottom) this.finish(null)
    })
  }

  finish(value) {
    this.job?.resolve(value)
    this.job = null
    if (this.box.open) this.box.close()
    this.contents.replaceChildren()
  }

  async show(title, nodes, initial, signal) {
    if (signal?.aborted) throw new DOMException('已取消','AbortError')
    if (this.job) this.finish(null)
    const job = this.job = defer()
    const cancel = () => { if (this.job === job) this.finish(null) }
    signal?.addEventListener('abort', cancel, { once: true })
    this.contents.replaceChildren(node('h2', '', title), ...nodes)
    this.box.showModal()
    this.box.scrollTop = 0
    initial?.focus({ preventScroll: true })
    try { return await job.promise } finally { signal?.removeEventListener('abort', cancel) }
  }

  pair(text, submit, style = 'primary') {
    const row = node('div','button-row')
    const confirm = button(text, submit, null, style)
    row.append(button('取消', () => this.finish(null)), confirm)
    return row
  }

  async confirm(title, detail, label, danger = false) {
    const row = this.pair(label, () => this.finish(true), danger ? 'danger' : 'primary')
    return this.show(title, [node('p','',detail),row], row.firstChild)
  }

  async preLogin(warning, signal) {
    const form = node('form')
    form.noValidate = true
    const hint = node('p', warning ? 'warning' : '', warning || '请先输入电脑的远控密码，再联系电脑获取验证码。')
    const password = node('input')
    Object.assign(password, { type: 'password', name: 'password', placeholder: '远控密码', required: true, autocomplete: 'current-password' })
    password.setAttribute('aria-label', '远控密码')
    const row = node('div', 'button-row')
    const cancel = button('取消', () => this.finish(null))
    const okay = button('下一步', () => {}, null, 'primary')
    okay.type = 'submit'
    row.append(cancel, okay)
    form.append(password, row)
    form.onsubmit = e => {
      e.preventDefault()
      if (okay.disabled) return
      if (!password.value || !password.value.trim()) {
        hint.textContent = '请输入远控密码'
        hint.className = 'warning'
        password.focus({ preventScroll: true })
        return
      }
      const value = password.value
      password.value = ''
      this.finish(value)
    }
    try {
      const result = await this.show('连接 Diannow Pro', [hint, form], password, signal)
      if (!result) {
        const error = new DOMException('已取消配对', 'AbortError')
        if (!signal?.aborted) error.cancelledByUser = true
        throw error
      }
      return result
    } finally { password.value = '' }
  }

  async login(question, warning, signal, refresh, options = {}) {
    let useStored = Boolean(options?.hasPassword)
    const form = node('form')
    form.noValidate = true
    const hint = node('p', warning ? 'warning' : '',
      warning || (useStored ? '已输入远控密码，请输入电脑验证码完成配对。' : '使用电脑的远控密码配对此浏览器。'))
    const password = node('input')
    Object.assign(password, { type: 'password', name: 'password', placeholder: '远控密码', required: true, autocomplete: 'current-password' })
    password.setAttribute('aria-label', '远控密码')
    const row = node('div', 'button-row'), code = node('input')
    Object.assign(code, { required: true, name: 'code', maxLength: 4, placeholder: '验证码', autocomplete: 'off' })
    code.setAttribute('aria-label', '验证码')
    code.setAttribute('autocapitalize','characters')
    let url
    const image = node('img')
    const replacement = q => {
      if (url) URL.revokeObjectURL(url)
      url = URL.createObjectURL(new Blob([unbinary(q.image)], { type: 'image/png' }))
      image.src = url
    }
    replacement(question)
    const captcha = button('换一张验证码', async () => {
      if (captcha.disabled) return
      captcha.disabled = okay.disabled = true
      try {
        const next = await refresh()
        if (!form.isConnected || signal?.aborted) return
        replacement(next)
        code.value = ''
        code.focus({preventScroll:true})
        hint.textContent = '验证码已更新'
        hint.className = ''
      } catch (e) {
        if (form.isConnected) { hint.textContent = e.message; hint.className='warning' }
      } finally { captcha.disabled = okay.disabled = false }
    }, null, 'captcha')
    image.alt = '点击更换验证码'
    captcha.replaceChildren(image)
    row.append(code,captcha)
    const okay = button('连接电脑', () => {}, null, 'primary')
    okay.type = 'submit'
    const cancel = button('取消', () => {
      options?.clearPassword?.()
      this.finish(null)
    })
    const actions = node('div', 'button-row')
    const reenter = button('重新输入密码', () => {
      if (!useStored) return
      useStored = false
      options?.clearPassword?.()
      password.value = ''
      form.insertBefore(password, row)
      actions.replaceChildren(cancel, okay)
      hint.textContent = '已清除原密码，请重新输入远控密码和验证码。'
      hint.className = ''
      password.focus({ preventScroll: true })
    })
    if (useStored) {
      actions.append(cancel, reenter)
      form.append(row, okay, actions)
    } else {
      actions.append(cancel, okay)
      form.append(password, row, actions)
    }
    form.onsubmit = e => {
      e.preventDefault()
      if (okay.disabled) return
      if (!useStored && (!password.value || !password.value.trim())) {
        hint.textContent = '请输入远控密码'
        hint.className = 'warning'
        password.focus({ preventScroll: true })
        return
      }
      if (!/^[a-zA-Z]{4}$/.test(code.value)) {
        hint.textContent = '请输入图中的四个字母'
        hint.className = 'warning'
        code.focus({ preventScroll: true })
        return
      }
      const result = useStored ? { code: code.value } : { password: password.value, code: code.value }
      password.value = ''
      this.finish(result)
    }
    try {
      const result = await this.show('连接 Diannow Pro', [hint,form],useStored ? code : password,signal)
      if (!result) {
        options?.clearPassword?.()
        const error = new DOMException('已取消配对', 'AbortError')
        if (!signal?.aborted) error.cancelledByUser = true
        throw error
      }
      return result
    } finally { password.value = ''; if (url) URL.revokeObjectURL(url) }
  }

  async password(reason) {
    const input = node('input')
    Object.assign(input, { type: 'password', autocomplete: 'off', placeholder: '附加功能密码' })
    const row = this.pair('验证', () => this.finish(input.value))
    input.onkeydown = e => { if (e.key === 'Enter') this.finish(input.value) }
    return this.show(reason, [input,row],input)
  }

  async type() {
    const area = node('textarea')
    area.placeholder = '在这里输入或粘贴，可使用本机输入法'
    area.maxLength = 4096
    area.setAttribute('aria-label', '要输入的文字')
    const row = this.pair('发送文字', () => this.finish(area.value))
    area.onkeydown = e => {
      if (!e.isComposing && e.key === 'Enter' && (e.metaKey || e.ctrlKey)) this.finish(area.value)
    }
    return this.show('输入文字', [area, row],area)
  }
}

export class Progress {
  constructor() {
    this.value = this.target = 0
    this.frame = 0
    this.container = $('#connect')
    this.bar = $('#bar')
    this.caption = $('#percent')
    this.state = $('#phase')
    this.title = $('#connectionTitle')
    this.actions = $('#recovery')
    this.reduced = matchMedia('(prefers-reduced-motion: reduce)').matches
  }

  render(value) {
    this.value = value
    const pct = Math.round(value)
    this.bar.firstElementChild.style.width = value + '%'
    this.bar.setAttribute('aria-valuenow', String(pct))
    this.caption.textContent = pct + '%'
  }

  begin(attempt) {
    cancelAnimationFrame(this.frame)
    clearTimeout(this.dismiss)
    this.container.className = ''
    this.container.hidden = false
    this.actions.hidden = true
    this.actions.replaceChildren()
    this.title.textContent = attempt > 1 ? '重新连接 · 第 ' + attempt + ' 次' : '正在连接电脑'
    $('#progressRow').hidden = false
    this.target = 0
    this.render(0)
  }

  advance({ value, text }) {
    if (value < this.target) return
    cancelAnimationFrame(this.frame)
    this.target = value
    const start = this.value
    const at = performance.now()
    const duration = this.reduced || value===100 ? 0 : Math.min(570, 145 + (value - start) * 10)
    this.state.textContent = text
    const step = now => {
      // A callback can share its timestamp with a frame that began before this phase.
      const amount = duration ? Math.max(0, Math.min(1, (now - at) / duration)) : 1
      this.render(start + (value - start) * (1 - (1 - amount) ** 2))
      if (amount < 1) this.frame = requestAnimationFrame(step)
    }
    step(at)
    if (value === 100) {
      this.title.textContent = '已连接'
      this.hide()
    }
  }

  switch(text) {
    clearTimeout(this.dismiss)
    this.container.className = 'transition'
    this.actions.hidden = true
    this.title.textContent = text
    this.container.hidden = false
  }

  hide() {
    cancelAnimationFrame(this.frame)
    clearTimeout(this.dismiss)
    this.container.hidden = true
    this.container.className = ''
  }

  pause(title, message, actions = [], busy = false) {
    this.hide()
    this.container.hidden = false
    this.container.className = busy ? '' : 'still'
    this.title.textContent = title
    this.state.textContent = message
    $('#progressRow').hidden = true
    this.actions.replaceChildren(...actions)
    this.actions.hidden = !actions.length
  }
}

export class Drawer {
  constructor(ui) {
    this.ui = ui
    this.body = $('#panel')
    this.root = $('#drawer')
    this.shade = $('#shade')
    this.shade.onclick = () => this.close()
    this.tools = $('#panelTools')
    this.closeKey = button('关闭面板', () => this.close(), 'exit', 'icon-only')
    window.addEventListener('keydown', e => {
      if (!this.current || $('#modal').open) return
      if (e.key === 'Escape') { this.close(); e.preventDefault() }
      if (e.key === 'Tab') {
        const nodes = [...this.root.querySelectorAll('button:not([disabled]),input,textarea')].filter(el => el.offsetParent)
        if (!nodes.length) return
        const first = nodes[0], last = nodes[nodes.length - 1]
        if ((!e.shiftKey && document.activeElement === last) || (e.shiftKey && document.activeElement === first)) {
          e.preventDefault()
          ;(e.shiftKey ? last : first).focus()
        }
      }
    })
  }

  open(name, title, end = false) {
    this.teardown?.()
    this.teardown = null
    this.current = name
    this.tick = null
    this.root.hidden = this.shade.hidden = false
    this.root.classList.toggle('end', end)
    $('#panelTitle').textContent = title
    this.body.replaceChildren()
    this.tools.replaceChildren(this.closeKey)
    this.body.scrollTop = 0
    this.closeKey.focus({ preventScroll: true })
    this.ui.keys.reset()
  }

  close() {
    this.teardown?.()
    this.teardown = null
    this.tick = this.current = null
    this.root.hidden = this.shade.hidden = true
    this.body.replaceChildren()
    this.ui.reflect()
  }

  tool(label, icon, fn) {
    this.tools.insertBefore(button(label, () => this.ui.run(fn), icon, 'icon-only'), this.closeKey)
  }

  add(...els) { this.body.append(...els) }
  caption(label) { this.add(node('h3','',label)) }
  explain(label) { this.add(node('small','',label)) }

  row(label, icon, detail, fn, selected = false) {
    const row = button(label, () => this.ui.run(fn), icon, 'link-row' + (selected ? ' on' : ''))
    if (detail) row.querySelector('span').append(node('small','',detail))
    row.append(glyph(selected ? 'check' : 'forward',16))
    return row
  }

  choices(options, value, pick) {
    const box = node('div','row-group')
    for (const [id,label] of options) {
      const active = value === id
      const b = button(label, () => this.ui.run(async () => {
        await pick(id)
        for (const item of box.children) {
          item.classList.toggle('on', b === item)
          item.setAttribute('aria-pressed',String(b === item))
        }
      }), null, active ? 'on' : '')
      b.setAttribute('aria-pressed',String(active))
      box.append(b)
    }
    this.add(box)
  }

  slider(label, min, max, step, current, transform, changed) {
    const heading = node('div','setting')
    const value = node('b','',transform(current))
    const input = node('input')
    Object.assign(input, { type:'range', min, max, step, value: current })
    input.setAttribute('aria-label',label)
    input.oninput = () => { value.textContent = transform(input.valueAsNumber) }
    input.onchange = () => this.ui.run(() => changed(input.valueAsNumber))
    heading.append(node('h3','',label),value)
    this.add(heading,input)
  }

  summary(values) {
    const el = node('div','summary')
    const draw = () => {
      el.replaceChildren()
      for (const [key, value] of values()) {
        const row = node('div')
        row.append(node('span','',key),node('strong','',value))
        el.append(row)
      }
    }
    draw()
    this.tick = draw
    this.add(el)
    return el
  }
}
