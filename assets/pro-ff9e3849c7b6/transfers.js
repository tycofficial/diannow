import { button, node, glyph } from './graphics.js'
import { deadline, defer } from './portal.js'

const part = 12288
const wait = ms => new Promise(resolve => setTimeout(resolve, ms))
export function size(value) {
  if (value < 1024) return value + ' B'
  if (value < 1048576) return (value / 1024).toFixed(1) + ' KB'
  if (value < 1073741824) return (value / 1048576).toFixed(1) + ' MB'
  return (value / 1073741824).toFixed(2) + ' GB'
}

export class Transfers {
  constructor(ui) {
    this.ui = ui
    this.choice = document.getElementById('chooser')
    this.choice.addEventListener('change', () => {
      const files = [...this.choice.files]
      this.choice.value = ''
      if (files.length) this.ui.run(() => this.upload(files))
    })
    this.active = null
  }

  get lane() { return this.ui.link?.files }
  begin(title, total) {
    if (this.active) throw new Error('已有文件正在传输')
    if (!this.lane?.open) throw new Error('文件通道还没准备好')
    const transfer = { title, total, count: 0, channel: this.lane, started: Date.now() }
    this.active = transfer
    this.update(0)
    return transfer
  }

  update(count) {
    if (!this.active) { if (this.row) this.row.hidden = true; return }
    this.active.count = count
    if (!this.row) return
    const { title, total } = this.active
    this.row.hidden = false
    this.label.textContent = title + ' · ' + size(count) + ' / ' + size(total)
    this.bar.value = count
    this.bar.max = Math.max(1, total)
  }

  async upload(files) {
    const total = files.reduce((n, file) => n + file.size, 0)
    if (files.length > 128 || total > 2 * 1024 ** 3) throw new Error('每批最多 128 项，总大小不超过 2 GB')
    const job = this.begin('发送 ' + files.length + ' 项', total)
    const lane = job.channel
    try {
      await lane.call('begin', { items: files.map(f => ({ name: f.name, size: f.size })) })
      let sent = 0, checked = 0
      for (const file of files) {
        for (let start = 0; start < file.size; start += part * 12) {
          const bytes = new Uint8Array(await file.slice(start, start + part * 12).arrayBuffer())
          for (let i = 0; i < bytes.length; i += part) {
            const data = bytes.subarray(i, i + part)
            while (lane.open && job === this.active && lane.channel.bufferedAmount > part * 6) await wait(24)
            if (this.active !== job) throw new Error('已取消发送')
            if (!lane.send(data)) throw new Error('文件通道已关闭')
            sent += data.byteLength
            if (sent - checked >= part * 22) {
              const reply = await lane.call('check', { size: sent }, 25000)
              checked = reply.bytes
              this.update(checked)
            }
          }
          await wait(12)
        }
      }
      if (job !== this.active) return
      const result = await lane.call('commit', {}, 30000)
      this.update(total)
      this.ui.toast('已保存到「DIANNOW 文件」中的 ' + result.name, 4400)
    } catch (error) {
      if (job === this.active) lane.send({ op: 'cancel' })
      throw error
    } finally {
      if (job === this.active) { this.active = null; this.update(0); this.refresh() }
    }
  }

  async download(file) {
    if (file.size > 480 * 1024 ** 2) throw new Error('当前浏览器单次接收上限为 480 MB')
    const job = this.begin('接收文件', file.size)
    job.received = []
    job.done = defer()
    job.done.promise.catch(() => {})
    try {
      await job.channel.call('get', { file: file.id })
      this.touch(job)
      await job.done.promise
      if (job.count !== job.total) throw new Error('接收的文件不完整')
      const source = URL.createObjectURL(new Blob(job.received, { type: 'application/octet-stream' }))
      const a = node('a')
      a.download = file.name
      a.href = source
      document.body.append(a)
      a.click()
      a.remove()
      setTimeout(() => URL.revokeObjectURL(source), 60000)
      this.ui.toast('已接收 ' + file.name)
    } finally {
      clearTimeout(job.timer)
      if (this.active === job) { this.active = null; this.update(0) }
    }
  }

  touch(job) {
    clearTimeout(job.timer)
    job.timer = setTimeout(() => this.cancel('接收超时'), 35000)
  }

  event(data) {
    const job = this.active
    if (!job) return
    if (data.ok === false) return this.cancel(data.error || '传输失败')
    if (data.event === 'bytes' && job.received) {
      const bytes = data.data
      if (bytes.byteLength + job.count > job.total) return this.cancel('接收大小异常')
      job.received.push(bytes)
      this.update(job.count + bytes.byteLength)
      this.touch(job)
    }
    if (data.event === 'complete') job.done?.resolve()
  }

  cancel(message = '已取消传输') {
    const job = this.active
    if (!job) return
    job.channel.send({ op: 'cancel' })
    job.done?.reject(new Error(message))
    this.active = null
    this.update(0)
  }

  async refresh() {
    const list = this.list
    if (!list?.isConnected || this.active || !this.lane) return
    try {
      await deadline(this.lane.ready.promise, 5000, '文件通道未就绪')
      const files = await this.lane.call('list')
      if (!list.isConnected) return
      list.replaceChildren()
      let group
      for (const file of files) {
        const name = file.folder || 'DIANNOW 文件'
        if (group !== name) list.append(node('h3', '', name))
        group = name
        const row = button(file.name, () => this.ui.run(() => this.download(file)), 'file', 'link-row')
        row.querySelector('span').append(node('small', '', size(file.size)))
        row.append(glyph('download', 17))
        list.append(row)
      }
      if (!files.length) list.append(node('small', '', '这里会列出电脑「DIANNOW 文件」中的文件'))
    } catch (e) { list.replaceChildren(node('small', 'warning', e.message)) }
  }

  display(panel) {
    panel.add(button('发送文件到电脑', () => this.choice.click(), 'upload', 'primary'),
      node('small', '', '可多选，同一批文件会按电脑时间和文件数量自动归档。'))
    this.label = node('small')
    this.bar = node('progress')
    this.row = node('div', 'stack')
    this.row.append(this.label, this.bar, button('取消传输', () => this.cancel(), null, 'flat'))
    panel.add(this.row)
    this.update(this.active?.count || 0)
    this.list = node('div', 'stack')
    panel.add(this.list)
    panel.tool('刷新文件', 'refresh', () => this.refresh())
    this.refresh()
  }
}
