// Only presentation timings are retained. A browser lacking either RTP
// timestamp interface falls back to the measured source and receiver delays.
const quantile = (xs, q) => xs.sort((a,b)=>a-b)[Math.floor((xs.length-1)*q)]
const delta = (a,b) => (a-b)|0

export class PlayoutClock {
  constructor() {
    this.frames = new Map()
    this.reset()
  }

  reset() {
    this.frames.clear()
    this.last = -Infinity
    this.offset = null
    this.matches = 0
    this.spread = null
    this.audioAge = null
    this.videoAge = null
    this.unavailable = false
  }

  frame(metadata, receiver) {
    if (this.unavailable || !Number.isFinite(metadata?.rtpTimestamp) ||
        !Number.isFinite(metadata.expectedDisplayTime) || !receiver?.getSynchronizationSources) return
    let audio
    try {
      audio = receiver.getSynchronizationSources()[0]
    } catch {
      this.unavailable = true
      return
    }
    if (!Number.isFinite(audio?.rtpTimestamp) || !Number.isFinite(audio.timestamp)) return
    // Some WebViews report receiver time relative to the Unix epoch while
    // animation callbacks are relative to the navigation time origin.
    const ref = audio.timestamp>1e11 ? audio.timestamp-performance.timeOrigin : audio.timestamp
    const age = metadata.expectedDisplayTime-ref
    if (Math.abs(age)>180) return
    this.audioAge = age
    const displayed = metadata.expectedDisplayTime-metadata.receiveTime
    if (Number.isFinite(displayed) && displayed>=0 && displayed<1800) this.videoAge = displayed
    this.frames.set(metadata.rtpTimestamp,{audio:audio.rtpTimestamp,age,at:metadata.expectedDisplayTime})
    if (this.frames.size>240) this.frames.delete(this.frames.keys().next().value)
  }

  estimate(now) {
    if (!Number.isFinite(this.offset) || now-this.last>=4500 || this.spread>=185) return null
    return Math.round(this.offset)
  }

  observe(anchor, now) {
    if (!Array.isArray(anchor?.video) || !Number.isFinite(anchor.audio)) return null
    const offsets = []
    let newest = this.last
    for (const pair of anchor.video.slice(-64)) {
      if (!Array.isArray(pair)) continue
      const [rtp,relative] = pair
      const f = this.frames.get(rtp)
      if (!f || f.at<=this.last || now-f.at>3400 || !Number.isFinite(relative)) continue
      // Audio clock is 48 kHz. Signed modular subtraction covers wrap-around
      // even when the state packet and displayed picture are out of order.
      const diff = relative - delta(f.audio,anchor.audio)/48 - f.age
      if (Math.abs(diff)<900) {
        offsets.push(diff)
        newest = Math.max(newest,f.at)
      }
    }
    if (offsets.length<3) return null
    this.last = newest
    this.matches += offsets.length
    this.spread = quantile(offsets,.85)-quantile(offsets,.15)
    this.offset = quantile(offsets,.5)
    return this.offset
  }
}
