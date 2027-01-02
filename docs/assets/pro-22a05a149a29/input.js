import { node, button } from './graphics.js'

const bound = (n, lo = 0, hi = 1) => Math.max(lo, Math.min(hi, n))
const distance = (x, y) => Math.hypot(x, y)

export function picture(video) {
  const box = video.getBoundingClientRect()
  const ratio = (video.videoWidth || box.width) / Math.max(1, video.videoHeight || box.height)
  const width = Math.min(box.width, box.height * ratio)
  const height = Math.min(box.height, box.width / ratio)
  return { x: box.x + (box.width - width) / 2, y: box.y + (box.height - height) / 2, width, height }
}

// Movement and wheel distance in CSS pixels, independent of stream resolution.
const SLOP = 8, STEP = 46

export class Pointer {
  constructor(stage, video, marker, send, onRight, cancelMove = () => {}) {
    this.stage = stage
    this.video = video
    this.marker = marker
    this.send = (action, data = {}) => send('pointer', { do: action, ...data })
    this.point = { u: .5, v: .5 }
    this.contacts = new Map()
    this.right = this.pad = false
    this.local = this.released = this.blurred = false
    this.cancelMove = cancelMove
    this.speed = 1
    this.done = () => { if (this.right) onRight(false) }
    this.drag = false
    this.pending = 0
    stage.addEventListener('contextmenu', e => e.preventDefault())
    stage.addEventListener('pointerdown', e => this.begin(e))
    stage.addEventListener('pointermove', e => this.move(e))
    stage.addEventListener('pointerup', e => this.end(e))
    stage.addEventListener('pointercancel', () => this.reset())
    stage.addEventListener('lostpointercapture',e => {
      if (this.contacts.has(e.pointerId)) this.reset()
    })
    stage.addEventListener('wheel', e => {
      if (this.free || this.blurred) return
      e.preventDefault()
      const point = this.pad ? this.point : this.locate(e, false)
      const delta = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : -e.deltaY
      this.send('wheel', { ...point, delta: Math.round(delta * (e.deltaMode === 1 ? 40 : 1.2)),
        horizontal: Math.abs(e.deltaX) > Math.abs(e.deltaY) })
    }, { passive: false })
    window.addEventListener('blur', () => {
      this.blurred = true
      this.reset()
      this.paintMode()
    })
    window.addEventListener('focus', () => {
      this.blurred = false
      this.paintMode()
    })
  }

  get free() { return this.local && this.released && !this.pad }

  paintMode() {
    this.stage.classList.toggle('local-mouse',this.local && !this.pad && !this.free && !this.blurred)
    this.stage.classList.toggle('released',this.local && this.free)
  }

  setLocal(enabled) {
    if (this.local === enabled) return
    this.local = enabled
    this.paintMode()
  }

  releaseMouse() {
    if (!this.local || this.pad || this.released) return false
    this.reset()
    this.released = true
    this.paintMode()
    return true
  }

  locate(e, strict) {
    const b = picture(this.video)
    const u = (e.clientX - b.x) / b.width
    const v = (e.clientY - b.y) / b.height
    if (strict && (u < 0 || u > 1 || v < 0 || v > 1)) return null
    return { u: bound(u), v: bound(v) }
  }

  cursor(point, show = true) {
    this.point = { u: point.u, v: point.v }
    this.marker.hidden = !show
    if (!show) return
    const box = picture(this.video), frame = this.stage.getBoundingClientRect()
    this.marker.style.left = (box.x - frame.x + point.u * box.width) + 'px'
    this.marker.style.top = (box.y - frame.y + point.v * box.height) + 'px'
  }

  setPad(mode) {
    this.reset()
    this.pad = mode
    this.stage.classList.toggle('pad', mode)
    this.cursor(this.point, mode)
    this.paintMode()
  }

  reset() {
    this.cancelMove()
    if (this.drag) this.send('release', { ...this.point, button: this.button || 'left' })
    clearTimeout(this.holdTimer)
    const ids = [...this.contacts.keys()]
    this.contacts.clear()
    this.drag = this.multi = false
    this.resetScroll()
    for (const id of ids) {
      if (this.stage.hasPointerCapture(id)) this.stage.releasePointerCapture(id)
    }
    cancelAnimationFrame(this.pending)
    this.pending = 0
  }

  resetScroll() {
    cancelAnimationFrame(this.wheelFrame)
    this.axis = null
    this.wheelFrame = this.ticks = this.scrollX = this.scrollY = this.residue = 0
  }

  flushScroll() {
    cancelAnimationFrame(this.wheelFrame)
    this.wheelFrame = 0
    if (!this.ticks) return
    // A full Windows wheel detent also works in controls that discard partial deltas.
    this.send('wheel', { ...this.anchor, delta: 120 * bound(this.ticks, -20, 20), horizontal: this.axis === 'x' })
    this.ticks = 0
  }

  scroll(dx, dy) {
    // Keep the target under the initial finger, even when moving across panes.
    // Count the centroid only once when both fingers move in the same direction.
    if (!this.axis) {
      this.scrollX += dx
      this.scrollY += dy
      if (distance(this.scrollX, this.scrollY) < SLOP) return
      clearTimeout(this.holdTimer)
      this.tapBlocked = true
      this.axis = Math.abs(this.scrollX) > Math.abs(this.scrollY) ? 'x' : 'y'
      const initial = this.axis === 'x' ? -this.scrollX : this.scrollY
      this.ticks = Math.sign(initial)
      this.residue = this.ticks * Math.max(0, Math.abs(initial) - SLOP)
    } else {
      this.residue += this.axis === 'x' ? -dx : dy
    }
    const more = Math.trunc(this.residue / STEP)
    this.residue -= more * STEP
    this.ticks += more
    if (this.ticks && !this.wheelFrame) this.wheelFrame = requestAnimationFrame(() => this.flushScroll())
  }

  begin(e) {
    if (this.blurred) return
    if (this.free && e.pointerType === 'mouse') {
      // The re-entry click belongs to the browser, including its button-up.
      e.preventDefault()
      if (this.local && e.button === 0 && this.locate(e, true)) {
        this.released = false
        this.paintMode()
      }
      return
    }
    if (e.button > 2 || this.contacts.has(e.pointerId)) return
    const first = !this.contacts.size
    const point = this.pad || !first ? this.point : this.locate(e, true)
    if (!point) return
    e.preventDefault()
    this.stage.setPointerCapture(e.pointerId)
    cancelAnimationFrame(this.pending)
    this.pending = 0
    this.contacts.set(e.pointerId, { x: e.clientX, y: e.clientY, originX:e.clientX, originY:e.clientY })
    if (!first) {
      clearTimeout(this.holdTimer)
      this.tapBlocked ||= this.multi || this.drag || this.travel >= SLOP
      if (this.drag) this.send('release', { ...this.point, button: this.button })
      this.drag = false
      this.flushScroll()
      this.resetScroll()
      this.multi = true
      return
    }
    this.resetScroll()
    this.started = performance.now()
    this.button = this.right || e.button === 2 ? 'right' : e.button === 1 ? 'middle' : 'left'
    this.point = this.anchor = point
    this.travel = 0
    this.tapBlocked = this.multi = false
    this.directTouch = !this.pad && e.pointerType === 'touch'
    if (e.pointerType === 'mouse' && !this.pad) {
      this.send('press', { ...point, button: this.button })
      this.drag = true
    } else {
      this.holdTimer = setTimeout(() => {
        if (this.travel >= SLOP || this.multi || this.axis || !this.contacts.size) return
        this.send('press', { ...this.point, button: this.button })
        this.drag = true
      }, 340)
    }
  }

  move(e) {
    if (this.blurred || (e.pointerType === 'mouse' && this.free)) return
    const prev = this.contacts.get(e.pointerId)
    if (!prev && (e.pointerType !== 'mouse' || this.pad || this.contacts.size)) return
    const dx = prev ? e.clientX - prev.x : 0, dy = prev ? e.clientY - prev.y : 0
    if (prev) {
      prev.x = e.clientX
      prev.y = e.clientY
      this.travel = Math.max(this.travel, distance(e.clientX - prev.originX, e.clientY - prev.originY))
    }
    if (this.multi && prev) {
      if (this.contacts.size === 2) this.scroll(dx / 2, dy / 2)
      return
    }
    if (prev && this.directTouch && !this.drag) {
      this.scroll(dx, dy)
      return
    }
    if (this.pad) {
      const size = picture(this.video)
      const gain = this.speed * Math.min(2.2, .85 + distance(dx, dy) / 18)
      this.cursor({ u: bound(this.point.u + gain * dx / size.width), v: bound(this.point.v + gain * dy / size.height) })
    } else {
      if (prev && !this.drag && this.travel > 5) {
        clearTimeout(this.holdTimer)
        this.send('press', { ...this.point, button: this.button })
        this.drag = true
      }
      const next = this.locate(e, !prev)
      if (!next) return
      this.point = next
    }
    // Real mice already get a local OS-composited cursor. Do not wait a
    // second animation frame before sending the first hover or drag sample.
    if (e.pointerType === 'mouse' && !this.pad) {
      this.send('move', this.point)
      return
    }
    if (!this.pending) this.pending = requestAnimationFrame(() => {
      this.pending = 0
      this.send('move', this.point)
    })
  }

  end(e) {
    const prev = this.contacts.get(e.pointerId)
    if (!prev) return
    clearTimeout(this.holdTimer)
    // Fast swipes can end between two browser animation frames.
    if (prev.x !== e.clientX || prev.y !== e.clientY) this.move(e)
    this.flushScroll()
    if (this.pending) {
      cancelAnimationFrame(this.pending)
      this.pending = 0
      this.send('move', this.point)
    }
    this.contacts.delete(e.pointerId)
    if (this.contacts.size) return
    if (this.drag) {
      this.send('release', { ...this.point, button: this.button })
    } else if (!this.tapBlocked && this.travel < SLOP && performance.now() - this.started < 550) {
      this.send('tap', { ...this.point, button: this.multi ? 'right' : this.button })
    }
    this.multi = this.drag = false
    this.done()
  }
}

const special = {
  Backspace: '⌫', Enter: '回车', Space: '空格', Tab: 'Tab', Escape: 'Esc', Delete: 'Del',
  ShiftLeft: 'Shift', ControlLeft: 'Ctrl', AltLeft: 'Alt', MetaLeft: 'Win', CapsLock: 'Caps',
  ArrowLeft: '←', ArrowDown: '↓', ArrowUp: '↑', ArrowRight: '→',
  Backquote: '`', Equal: '=', Minus: '-', BracketLeft: '[', BracketRight: ']', Backslash: '\\',
  Quote: "'", Semicolon: ';', Comma: ',', Period: '.', Slash: '/',
  Language: '中英', Text: '文字', Dismiss: '收起', More: '符号', Keys: '字母',
  PageUp: 'PgUp', PageDown: 'PgDn', Insert: 'Ins'
}
const modifiers = ['ShiftLeft', 'AltLeft', 'MetaLeft', 'ControlLeft']
const letters = row => [...row].map(l => 'Key' + l)
const numbers = [...'1234567890'].map(n => 'Digit' + n)
const arrows = ['ArrowLeft', 'ArrowUp', 'ArrowDown', 'ArrowRight']
const fkeys = Array.from({length:12},(_,n)=>'F'+(n+1))
const shifted = {
  ...Object.fromEntries(numbers.map((key,i)=>[key,'!@#$%^&*()'[i]])),
  Backquote:'~', Equal:'+', Minus:'_', BracketLeft:'{', BracketRight:'}', Backslash:'|',
  Quote:'"', Semicolon:':', Comma:'<', Period:'>', Slash:'?'
}

export class Keyboard {
  constructor(root, send, edit, hide, allow) {
    this.root = root
    this.send = send
    this.edit = edit
    this.hide = hide
    this.allow = allow
    this.sticky = new Set()
    this.held = new Set()
    this.pressed = new Map()
    this.symbols = false
    this.visible = false
    window.addEventListener('keydown', e => this.physical(e, true))
    window.addEventListener('keyup', e => this.physical(e, false))
    window.addEventListener('blur', () => this.reset())
    document.addEventListener('visibilitychange', () => { if (document.hidden) this.reset() })
  }

  physical(e, down) {
    if (!down && this.held.delete(e.code)) {
      this.send('key', { do:'up',code:e.code })
      return
    }
    if (!down || e.defaultPrevented || !this.allow() || e.isComposing || e.keyCode === 229 || e.target?.matches?.('textarea,input,[contenteditable]')) return
    if (!e.code || e.code === 'Unidentified') return
    if (e.code === 'Escape' && document.fullscreenElement) return
    if (e.target?.tagName === 'BUTTON' && ['Space', 'Enter'].includes(e.code) && e.target.matches(':focus-visible') && !this.held.has(e.code)) return
    if (/^(Media|Browser|Audio|Launch|Power|Sleep|WakeUp)/.test(e.code)) return
    e.preventDefault()
    // Repeats from a key first held on the previous desktop must not type
    // into a newly selected application.
    if (e.repeat && !this.held.has(e.code)) return
    this.held.add(e.code)
    this.send('key', { do: 'down', code: e.code })
  }

  reset() {
    this.held.clear()
    this.sticky.clear()
    this.legend()
    for (const clear of [...this.pressed.values()]) clear()
    this.pressed.clear()
    this.root.querySelectorAll('.sticky').forEach(el => el.classList.remove('sticky'))
    this.send('key', { do: 'clear' })
  }

  show(active) {
    this.visible = active
    this.root.hidden = !active
    document.body.classList.toggle('keys', active)
    if (active) { this.symbols=false; this.draw() }
    else this.reset()
  }

  legend() {
    const upper = this.sticky.has('ShiftLeft')
    if (this.upper === upper) return
    this.upper = upper
    for (const el of this.root.querySelectorAll('[data-normal]')) {
      el.textContent = upper ? shifted[el.dataset.code] : el.dataset.normal
    }
  }

  draw() {
    this.reset()
    const slim = window.innerWidth < 640
    if (!slim) this.symbols=false
    const functionRow = slim
      ? ['Escape','Tab','Delete','Home','End','F5','F8','F11','Text','Dismiss']
      : ['Escape',...fkeys,'Home','End','PageUp','PageDown','Language','Text','Dismiss']
    const specials = ['ControlLeft', 'MetaLeft', 'AltLeft', ...(slim ? ['Language'] : []), 'Space', ...arrows]
    let rows = [
      functionRow, ['Backquote',...numbers,'Minus','Equal','Backspace'],
      ['Tab', ...letters('QWERTYUIOP'), 'BracketLeft','BracketRight','Backslash'],
      ['CapsLock',...letters('ASDFGHJKL'),'Semicolon','Quote','Enter'],
      ['ShiftLeft',...letters('ZXCVBNM'),'Comma','Period','Slash','Delete'],
      specials
    ]
    if (slim) rows = [functionRow,numbers,letters('QWERTYUIOP'), [...letters('ASDFGHJKL'),'Backspace'],
        ['ShiftLeft',...letters('ZXCVBNM'),'Enter'],['More',...specials]]
    if (this.symbols) rows = [
      ['Escape','Tab','Delete','Insert','PageUp','PageDown','F11','F12','Text','Dismiss'],
      fkeys.slice(0,10),
      ['Minus','Equal','BracketLeft','BracketRight','Backslash','Quote','Semicolon','Comma','Period','Slash'],
      ['Backquote','CapsLock','ShiftLeft','Backspace','Enter'],['Keys',...specials]]
    this.root.replaceChildren()
    for (const row of rows) {
      const group = node('div','key-row')
      for (const code of row) {
        const short = window.innerWidth < 750 && ({Home:'行首',End:'行尾',PageUp:'上页',PageDown:'下页'})[code]
        const title = short || special[code] || code.replace(/^(Key|Digit)/, '')
        const el = button(title, () => {}, null, code.length > 1 && !/^(Key[A-Z]|Digit[0-9])$/.test(code) ? 'special' : '')
        el.dataset.code = code
        if (shifted[code]) el.dataset.normal = title
        if (short) el.setAttribute('aria-label',short+' '+code)
        if (['Language','Text','Dismiss','More','Keys'].includes(code)) el.classList.add('action')
        if (code === 'Language') {
          el.title = '切换电脑输入法（Win + 空格）'
          el.setAttribute('aria-label','中英切换')
        }
        el.style.flexGrow = code === 'Space' ? '5' : ['Backspace','Enter','ShiftLeft','CapsLock','Tab'].includes(code) ? '1.6' : '1'
        const press = () => {
          if (code === 'Dismiss') return this.hide()
          if (!this.allow()) return
          if (code === 'Text') return this.edit()
          if (code === 'More' || code === 'Keys') { this.symbols = !this.symbols; return this.draw() }
          if (modifiers.includes(code)) {
            if (this.sticky.has(code)) this.sticky.delete(code)
            else this.sticky.add(code)
            el.classList.toggle('sticky', this.sticky.has(code))
            this.legend()
            return
          }
          const codes = code === 'Language' ? ['MetaLeft','Space'] : [...this.sticky, code]
          this.send('key', { do:'combo', codes })
          this.sticky.clear()
          this.legend()
          this.root.querySelectorAll('.sticky').forEach(k => k.classList.remove('sticky'))
        }
        el.addEventListener('pointerdown', e => {
          e.preventDefault()
          if (code !== 'Dismiss' && !this.allow()) return
          el.setPointerCapture(e.pointerId)
          el.classList.add('down')
          let timer, repeat
          const finish = () => {
            el.classList.remove('down')
            clearTimeout(timer)
            clearInterval(repeat)
            this.pressed.delete(e.pointerId)
          }
          this.pressed.set(e.pointerId, finish)
          if (['Backspace', 'Delete', ...arrows].includes(code)) {
            timer = setTimeout(() => {
              if (!this.allow()) return finish()
              repeat = setInterval(() => this.allow() ? press() : finish(), 58)
            }, 405)
          }
          press()
        })
        for (const type of ['pointerup','pointercancel','lostpointercapture']) el.addEventListener(type, e => this.pressed.get(e.pointerId)?.())
        el.addEventListener('click', e => { if (e.detail === 0) press() })
        group.append(el)
      }
      this.root.append(group)
    }
  }
}

const floatGroups = new WeakMap()

function floatingLayout(parent) {
  if (floatGroups.has(parent)) return floatGroups.get(parent)
  const items = []
  function arrange(moved) {
    const w = parent.clientWidth, h = parent.clientHeight
    if (!w || !h) return
    const placed = []
    // Keep stationary controls in place. Constrain the dragged control only
    // after pointer-up so moving across another control never triggers it.
    const list = moved ? [...items.filter(slot => slot !== moved),moved] : items
    for (const item of list) {
      const { el } = item
      const width = el.offsetWidth, height = el.offsetHeight
      const xmax = Math.max(6,w-width-6), ymax = Math.max(6,h-height-6)
      const [u,v] = item.point()
      const x = Math.round(6+u*(xmax-6)), y = Math.round(6+v*(ymax-6))
      const xs = [x,6,xmax], ys = [y,6,ymax]
      for (const box of placed) {
        xs.push(box.x-width-6,box.x+box.w+6)
        ys.push(box.y-height-6,box.y+box.h+6)
      }
      let left=x, top=y, best=Infinity
      for (const a of xs) for (const b of ys) {
        if (a<6 || a>xmax || b<6 || b>ymax) continue
        const cost = (x-a)**2+(y-b)**2
        if (cost>=best || placed.some(r => a<r.x+r.w+6 && r.x<a+width+6 && b<r.y+r.h+6 && r.y<b+height+6)) continue
        best = cost
        left = a
        top = b
      }
      el.style.left = left+'px'
      el.style.top = top+'px'
      // Remember the actual location as drag origin after a rotation. Persist
      // preferences only on an intentional drag, never during orientation changes.
      item.place((left-6)/Math.max(1,xmax-6),(top-6)/Math.max(1,ymax-6))
      placed.push({x:left,y:top,w:width,h:height})
    }
  }
  const group = { items,arrange }
  floatGroups.set(parent,group)
  new ResizeObserver(() => arrange()).observe(parent)
  return group
}

export function draggable(parent, name, label, icon, defaultPosition, click) {
  const el = button(label, e => { if (e.detail === 0) click() }, icon, 'icon-only')
  parent.append(el)
  let [u, v] = defaultPosition
  try {
    const saved = JSON.parse(localStorage.getItem('pro.float.' + name))
    if (Array.isArray(saved) && saved.length === 2 && saved.every(x => Number.isFinite(x) && x >= 0 && x <= 1)) [u,v] = saved
  } catch {}
  const group = floatingLayout(parent)
  const item = { el,point:()=>[u,v],place:(x,y)=>{u=x;v=y} }
  group.items.push(item)
  function position() {
    el.style.left = Math.round(6 + u * Math.max(0, parent.clientWidth - el.offsetWidth - 12)) + 'px'
    el.style.top = Math.round(6 + v * Math.max(0, parent.clientHeight - el.offsetHeight - 12)) + 'px'
  }
  let drag = null
  el.addEventListener('pointerdown', e => {
    e.preventDefault()
    el.setPointerCapture(e.pointerId)
    drag = { id: e.pointerId, x: e.clientX, y: e.clientY, u, v, moved: false }
  })
  el.addEventListener('pointermove', e => {
    if (drag?.id !== e.pointerId) return
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y
    if (!drag.moved && distance(dx, dy) < 5) return
    drag.moved = true
    el.classList.add('dragged')
    u = bound(drag.u + dx / Math.max(1, parent.clientWidth - el.offsetWidth - 12))
    v = bound(drag.v + dy / Math.max(1, parent.clientHeight - el.offsetHeight - 12))
    position()
  })
  const finish = e => {
    if (drag?.id !== e.pointerId) return
    el.classList.remove('dragged')
    const moved = drag.moved
    drag = null
    if (moved) {
      group.arrange(item)
      try { localStorage.setItem('pro.float.' + name, JSON.stringify([u,v])) } catch {}
    } else if (e.type === 'pointerup') click()
  }
  el.addEventListener('pointerup', finish)
  el.addEventListener('pointercancel', finish)
  el.addEventListener('lostpointercapture', finish)
  group.arrange()
  return el
}
