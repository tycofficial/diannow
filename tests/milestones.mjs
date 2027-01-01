/** Test-only milestones. No network addresses, identifiers, SDP, auth or media payloads. */
export async function milestones(page) {
  await page.addInitScript(() => {
    const series = window.timings = {}
    function mark(name) { series[name] ??= Math.round(performance.now()) }
    const Socket = window.WebSocket
    window.WebSocket = class extends Socket {
      constructor(...args) {
        super(...args)
        mark('dial')
        this.addEventListener('open',()=>mark('socket'))
        this.addEventListener('message',m=>{
          const name = JSON.parse(m.data).type
          if (name==='OPEN') mark('signal')
          if (name==='ANSWER') mark('answer')
        })
      }
      send(data) {
        if (typeof data==='string' && JSON.parse(data).type==='OFFER') mark('offer')
        return super.send(data)
      }
    }
    const Peer = window.RTCPeerConnection
    window.RTCPeerConnection = class extends Peer {
      constructor(...args) {
        super(...args)
        mark('peer')
        this.addEventListener('icecandidate',e=>{
          if (e.candidate?.type==='host') mark('local')
          if (e.candidate?.type==='srflx') mark('public')
          if (!e.candidate) mark('complete')
        })
        this.addEventListener('iceconnectionstatechange',()=>{
          if (['connected','completed'].includes(this.iceConnectionState)) mark('ice')
        })
        this.addEventListener('connectionstatechange',()=>{
          if (this.connectionState==='connected') mark('dtls')
        })
      }
      createDataChannel(...args) {
        const lane=super.createDataChannel(...args)
        if (lane.label==='control') lane.addEventListener('open',()=>mark('control'))
        return lane
      }
      async setRemoteDescription(...args) {
        const result = await super.setRemoteDescription(...args)
        mark('remote')
        return result
      }
    }
    document.addEventListener('load',e=>{
      if (e.target?.matches?.('.captcha img')) requestAnimationFrame(()=>mark('captcha'))
    },true)
    const observer = new MutationObserver(()=>{
      if (document.body?.dataset.state==='ready' && document.getElementById('screen')?.videoWidth>0) {
        mark('decoded')
        if (!document.getElementById('connect')?.hidden) return
        requestAnimationFrame(()=>{
          if (document.body?.dataset.state==='ready' && document.getElementById('connect')?.hidden) {
            mark('picture')
            observer.disconnect()
          }
        })
      }
    })
    observer.observe(document,{attributes:true,childList:true,subtree:true})
  })
}

export async function duration(page) {
  return page.evaluate(() => {
    const nav = performance.getEntriesByType('navigation')[0]
    const series = { html:Math.round(nav.responseStart), dom:Math.round(nav.domContentLoadedEventEnd) }
    const res=performance.getEntriesByType('resource')
    for(const [alias,end] of [['directory','/host-directory.json'],['main','/main.js'],['css','/studio.css']]){
      const rec=res.find(r=>new URL(r.name).pathname.endsWith(end))
      if(rec) {
        series[alias+'Start']=Math.round(rec.startTime)
        series[alias+'End']=Math.round(rec.responseEnd)
      }
    }
    return {...series,...window.timings}
  })
}
