import assert from 'node:assert/strict'
import { mkdir,writeFile } from 'node:fs/promises'
import { lab,delay } from './browser.mjs'

const seconds = Math.min(300,Math.max(8,+process.env.PRO_AUDIO_SECONDS||17))
await lab(['--generated','--calibrate','--width','828','--height','470','--seconds',String(2*seconds+80)],
  async ({page,status,base})=>{
    await page.goto(base+'/empty')
    await page.evaluate(async sync=>{
      const { Link } = await import('/session.js')
      const v = document.querySelector('video')
      const a = document.querySelector('audio')
      a.muted = true
      a.volume = 0
      window.faults = []
      window.lastStats = {}
      window.peerLink = new Link(v,a,(event,value)=>{
        if (['error','micError','audioError'].includes(event)) faults.push(event)
        if (event==='telemetry') window.lastStats = value
      },async()=>{
        const {code,password} = await window.lab()
        return {code,password}
      },{profile:()=>({tier:'1080',hz:60,explicit:false}),mic:true,sound:true,movie:false})
      await peerLink.connect()
      // Measure the received track, independently of the muted HTML element.
      // The only signal is the generated calibration tone. The test context
      // feeds a zero-gain sink and the browser process has muted output.
      const pipeline = window.analysis = new AudioContext({sampleRate:48000})
      const source = pipeline.createMediaStreamSource(new MediaStream([peerLink.voice.receiver.track]))
      const meter = pipeline.createAnalyser()
      meter.fftSize = 4096
      meter.smoothingTimeConstant = 0
      const sink = pipeline.createGain()
      sink.gain.value = 0
      source.connect(meter).connect(sink).connect(pipeline.destination)
      await pipeline.resume()
      const waveform = new Float32Array(meter.fftSize)
      const spectrum = new Float32Array(meter.frequencyBinCount)
      window.edges = []
      if (sync) {
        const canvas = document.createElement('canvas')
        canvas.width=canvas.height=1
        const ctx = canvas.getContext('2d',{willReadFrequently:true})
        // Inspect both ends of the same 4096-sample ring. A short destination
        // may copy the oldest 768 samples. Validate that in the same browser
        // before comparing audio edges against presented video.
        const short = new Float32Array(768)
        const ring = new Float32Array(meter.fftSize)
        const recent = ring.subarray(ring.length-short.length)
        const probe = window.edgeProbe = { first:0, last:0, changed:0 }
        const energy = values => values.reduce((sum,s)=>sum+s*s,0)/values.length
        const last = {}
        function note(kind,high,at) {
          if (last[kind] !== undefined && last[kind] !== high) edges.push([kind,high,Math.round(at)])
          last[kind]=high
        }
        function hear(){
          meter.getFloatTimeDomainData(ring)
          meter.getFloatTimeDomainData(short)
          const at = Date.now()
          const power = energy(recent)
          const before = energy(short)
          if (power>.000025) {
            if (short.every((x,i)=>x===ring[i])) probe.first++
            else if (short.every((x,i)=>x===recent[i])) probe.last++
            else probe.changed++
            note('audio',power>.00096,at)
          }
          if (before>.000025) note('shortBuffer',before>.00096,at)
          window.meterTick=requestAnimationFrame(hear)
        }
        function see(at,meta){
          if (v.readyState>=2) {
            if (!probe.timing || probe.timing.some(v=>v===null)) {
              const receiver = peerLink.voice.receiver
              const sync = receiver.getSynchronizationSources?.()[0]
              const age = meta.expectedDisplayTime-sync?.timestamp
              probe.timing = [Number.isFinite(meta.rtpTimestamp),Number.isFinite(sync?.rtpTimestamp),
                Number.isFinite(age)?Math.round(Math.abs(age)>86400000?age+performance.timeOrigin:age):null,
                Number.isFinite(age)&&Math.abs(age)>86400000,
                Number.isFinite(meta.receiveTime),!!peerLink.playout?.unavailable]
            }
            ctx.drawImage(v,12,28,8,12,0,0,1,1)
            const bright = ctx.getImageData(0,0,1,1).data[1]>128
            note('video',bright,Date.now()+meta.expectedDisplayTime-performance.now())
          }
          window.screenTick=v.requestVideoFrameCallback(see)
        }
        hear()
        window.screenTick=v.requestVideoFrameCallback(see)
      }
      window.sense = async()=>{
        let audio
        ;(await peerLink.peer.getStats()).forEach(s=>{
          if (s.type==='inbound-rtp' && s.kind==='audio') audio = s
        })
        if (!audio) return {}
        meter.getFloatTimeDomainData(waveform)
        meter.getFloatFrequencyData(spectrum)
        const energy = waveform.reduce((total,n)=>total+n*n,0)
        const peak = spectrum.indexOf(Math.max(...spectrum))
        return {time:performance.now(),samples:audio.totalSamplesReceived,
          level:Math.sqrt(energy/waveform.length),dominantHz:Math.round(peak*pipeline.sampleRate/meter.fftSize),
          running:pipeline.state==='running',energy:audio.totalAudioEnergy,
          concealed:audio.concealedSamples, silent:audio.silentConcealedSamples,
          concealments:audio.concealmentEvents,loss:audio.packetsLost,received:audio.packetsReceived,
          reportedLevel:audio.audioLevel,jitterMs:Math.round(audio.jitter*1000),
          jitterDelay:audio.jitterBufferDelay,jitterCount:audio.jitterBufferEmittedCount,
          audioTarget:peerLink.voice.receiver.jitterBufferTarget,
          videoTarget:peerLink.picture.receiver.jitterBufferTarget,
          videoBufferMs:lastStats.buffer,videoFrameRate:lastStats.fps,arrival:peerLink.captureMs,
          encoderAge:peerLink.encodeAge,lead:peerLink.appliedLead,active:peerLink.ready,
          wall:Date.now(),skew:peerLink.playout?.offset,marks:peerLink.playout?.matches,
          audioMarkAge:peerLink.playout?.audioAge,displayDelay:peerLink.playout?.videoAge,
          skewSpread:peerLink.playout?.spread,videoDecode:lastStats.decode,
          connection:peerLink.peer.connectionState,ice:peerLink.peer.iceConnectionState}
      }
    },!!process.env.PRO_SYNC)
    await delay(3800)
    const reports = []
    await mkdir('reports/sound',{recursive:true})
    const stamp = Date.now()
    const partial = async (movie,samples,reason)=>{
      const host = await status()
      const trace = {reason,movie,samples,reports,joins:host.joins,registered:host.registered,
        media:host.metrics,paths:host.paths,clientCount:host.clients}
      await writeFile('reports/sound/interrupted-'+stamp+'.json',JSON.stringify(trace))
      throw new Error(reason)
    }
    for(const movie of process.env.PRO_MOVIE_ONLY==='1'?[true]:[false,true]){
      await page.evaluate(active=>{peerLink.options.movie=active;peerLink.movie(active)},movie)
      await delay(movie?3500:800)
      await page.evaluate(()=>{window.edges=[]})
      const samples = [await page.evaluate(()=>sense())]
      for(let n=0;n<seconds;n++) {
        await delay(1000)
        const sample = await page.evaluate(()=>sense())
        samples.push(sample)
        if (sample.connection==='failed' || sample.ice==='failed' || sample.active===false ||
            (n>5 && samples.slice(-5).every(s=>!s.samples))) {
          await partial(movie,samples,'media disconnected')
        }
      }
      const a = samples[0], b = samples.at(-1)
      const change = k=>(b[k]||0)-(a[k]||0)
      const time = change('time')/1000
      const host = await status()
      if (process.env.PRO_REFLECT && !host.paths[0]?.globalRemote) {
        await partial(movie,samples,'gateway reflection not active')
      }
      const summary = {movie,route:host.paths[0],timed:samples.at(-1).marks,elapsed:+time.toFixed(2),samples:change('samples'),
        receivedPerSecond:+(change('received')/time).toFixed(2),
        lost:change('loss'),concealed:change('concealed'),silent:change('silent'),
        events:change('concealments'),minLevel:Math.min(...samples.map(s=>s.level||0)),
        peakLevel:Math.max(...samples.map(s=>s.level||0)),
        matching:samples.filter(s=>s.running && Math.abs(s.dominantHz-997)<16 && s.level>.008).length,
        measured:samples.length,totalEnergy:+change('energy').toFixed(3),
        videoMs:Math.round(samples.reduce((t,s)=>t+(s.videoBufferMs||0),0)/samples.length),
        audioMs:Math.round(change('jitterDelay')*1000/Math.max(1,change('jitterCount'))),
        target:[b.audioTarget,b.videoTarget],host:host.audio[0]}
      const edges = await page.evaluate(()=>window.edges)
      if (process.env.PRO_SYNC) {
        const values = []
        for (const [kind,up,t] of edges) {
          if (kind!=='video') continue
          const a = edges.find(([channel,high,at])=>channel==='audio' && up===high && Math.abs(t-at)<950)
          const old = edges.find(([channel,high,at])=>channel==='shortBuffer' && up===high && Math.abs(t-at)<950)
          if (a) values.push({offset:a[2]-t,audio:a[2]%2000,video:t%2000,
            shortOffset:old ? old[2]-t : null, bias:old ? old[2]-a[2] : null})
        }
        const mid = key=>values.map(v=>v[key]).sort((a,b)=>a-b)[Math.floor(values.length/2)]
        summary.readback=await page.evaluate(()=>edgeProbe)
        const abs = values.map(v=>Math.abs(v.offset)).sort((a,b)=>a-b)
        summary.edgeMs={matches:values.length,absoluteMs:abs[Math.floor(abs.length/2)],p90:abs[Math.floor(abs.length*.9)],offset:mid('offset'),audio:mid('audio'),video:mid('video'),
          shortOffset:mid('shortOffset'),bias:mid('bias'),
          maximum:Math.max(...values.map(v=>Math.abs(v.offset)))}
      }
      console.log(JSON.stringify(summary))
      reports.push({summary,samples,edges})
    }
    const muted = await page.evaluate(async()=>{
      peerLink.options.mic = false
      await peerLink.mic(false)
      await peerLink.sound(false)
      if (window.meterTick) cancelAnimationFrame(window.meterTick)
      if (window.screenTick) document.querySelector('video').cancelVideoFrameCallback(window.screenTick)
      await analysis.close()
      return {errors:faults,local:!!peerLink.microphone}
    })
    const stopped = (await status()).audio[0]
    await page.evaluate(()=>peerLink.close())
    await writeFile('reports/sound/rtc-'+Date.now()+'.json',JSON.stringify({reports,muted,stopped}))
    assert.deepEqual(muted,{errors:[],local:false})
    assert.deepEqual(stopped,{audio:null,microphone:null})
    for(const {summary:s} of reports){
      assert(s.peakLevel>.008 && s.peakLevel<.3 && s.receivedPerSecond>45)
      assert(s.samples>44000*s.elapsed && s.concealed<.02*s.samples)
      assert(s.matching>=.92*s.measured,'decoded PCM must contain the calibration frequency')
      assert(s.host.microphone && s.host.audio && s.host.audio.overruns<3)
      if (process.env.PRO_SYNC) assert(s.edgeMs.matches>=Math.floor(.39*s.elapsed),'missing paired changes')
      if (!s.movie && Number.isFinite(s.target[0])) {
        assert.deepEqual(s.target,[155,0],'ordinary mode buffers only audio')
      }
      if (s.movie && Number.isFinite(s.target[0])) {
        assert.equal(s.target[0],230)
        assert(s.target[1]>230 && s.target[1]<=450)
      }
      if (process.env.PRO_SYNC && s.movie) {
        assert(Math.abs(s.edgeMs.offset)<80,'audio/video median gap')
        assert(s.edgeMs.absoluteMs<80,'absolute median audio/video gap')
        if (s.readback?.timing?.slice(0,2).every(Boolean)) assert(s.timed>0,'missing RTP feedback')
      }
    }
  })
