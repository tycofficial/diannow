// Inspect only a few tiny samples locally at decoder transitions. A decoded
// buffer of zero YUV planes is flat green even though its frame count advances.
export function greenSurface(pixels) {
  const green = pixels[1]
  if (!(green >= 108 && green <= 166 || green >= 248)) return false
  for (let i=0; i<pixels.length; i+=4) {
    if (pixels[i]>8 || pixels[i+2]>8 || pixels[i+3]<248 || Math.abs(pixels[i+1]-green)>3) return false
  }
  return true
}

export function fitsScreen(view, w, h) {
  return w>0 && h>0 && Math.abs(w*view.height/(h*view.width)-1) <= .016+2/Math.min(w,h)
}

export class FrameGuard {
  constructor(screen, repair) {
    this.screen = screen
    this.repair = repair
    this.serial = 0
    this.clear()
  }

  clear() {
    this.reveal()
    this.ack = this.deadline = -Infinity
    this.expected = null
    this.width = this.height = this.checks = 0
    this.attempted = -Infinity
    this.stable = 0
  }

  reveal() {
    clearTimeout(this.timer)
    this.timer = null
    this.probe = 0
    this.sourceGreen = null
    this.blocked = false
    if (this.screen.dataset) delete this.screen.dataset.repair
  }

  begin(video, now, switched) {
    this.clear()
    this.ack = now
    this.expected = video
    this.stable = switched ? 2 : 0
    this.deadline = now+1700
  }

  green() {
    try {
      if (!this.ctx) {
        const canvas = document.createElement('canvas')
        canvas.width=8
        canvas.height=6
        this.ctx = canvas.getContext('2d',{willReadFrequently:true})
      }
      this.ctx.drawImage(this.screen,0,0,8,6)
      return greenSurface(this.ctx.getImageData(0,0,8,6).data)
    } catch { return false }
  }

  confirm(probe, green) {
    if (!this.blocked || !this.probe || probe!==this.probe || typeof green!=='boolean') return
    this.sourceGreen = green
    if (green) this.reveal()
  }

  retrySource() {
    if (!this.blocked) return
    if (this.screen.readyState>=2 && !this.green()) return this.reveal()
    // Older hosts cannot distinguish a real green slide from a bad decoder.
    if (this.sourceGreen==null) return this.reveal()
    this.repair('source')
    this.timer = setTimeout(() => {
      if (this.blocked && this.sourceGreen===false) this.repair('resume')
    },5000)
  }

  recover() {
    if (this.blocked) return
    this.blocked = true
    if (this.screen.dataset) this.screen.dataset.repair = '1'
    this.repair(false)
    // Independent of future callbacks: one bad picture may be the last one.
    this.timer = setTimeout(() => {
      if (!this.blocked) return
      if (!this.green() && this.screen.readyState>=2) { this.reveal(); return }
      this.attempted = performance.now()
      this.probe = ++this.serial
      this.timer = setTimeout(() => this.retrySource(),1450)
      this.repair(true,this.probe)
    },220)
  }

  accept(meta, now) {
    const w = this.screen.videoWidth, h = this.screen.videoHeight
    if (meta?.presentationTime!=null && meta.presentationTime<this.ack && now-this.ack<500) return false
    if (this.expected?.frameWidth && this.expected?.frameHeight && now-this.ack<620 &&
        (Math.abs(this.expected.frameWidth-w)>2 || Math.abs(this.expected.frameHeight-h)>2)) return false
    if (this.width!==w || this.height!==h) {
      this.width=w
      this.height=h
      this.checks=0
      this.deadline=now+1550
      this.nextCheck=now
    }
    if (this.blocked && now<this.nextCheck) return false
    if (this.blocked || (this.checks<8 && now<=this.deadline && now>=this.nextCheck)) {
      this.nextCheck=now+(this.blocked ? 70 : ++this.checks<3 ? 0 : 185)
      if (this.green() && (this.blocked || now-this.attempted>10000)) {
        this.recover()
        return false
      }
      this.reveal()
    }
    if (this.stable>1 && now-this.ack<360) {
      this.stable--
      return false
    }
    this.stable=0
    this.expected=null
    return true
  }
}
