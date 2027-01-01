/** A dropped data route and a stalled decoder are distinct recovery paths. */
import assert from 'node:assert/strict'
import { Link } from '../client/session.js'
import { directory } from '../client/portal.js'

let overlay=false
globalThis.document={hidden:false,getElementById:id=>id==='connect'?{hidden:!overlay}:null}
const callbacks=[]
globalThis.requestAnimationFrame=cb=>callbacks.push(cb)
const paint=()=>callbacks.shift()()
const now=()=>performance.now()
const sent=[],events=[]
const screen={play:async()=>{},readyState:2,videoWidth:800,videoHeight:600,paused:false,getClientRects:()=>[{}]}
const l=new Link(screen,{pause(){}},(name,value)=>events.push([name,value]),null,{sound:true,movie:false})
l.authorized=true
l.ctl={open:true,send:value=>{sent.push(value);return true}}
l.peer={connectionState:'connected',iceConnectionState:'connected'}
l.permission='control'
l.hold=false
l.streaming=true
l.beganAt=now()-950
l.receipt=17
l.frameVerified=true
l.frameReady()
overlay=true
paint()
assert.equal(sent.length,0)
overlay=false
for(const change of [() => {document.hidden=true},() => {l.hold=true},
    () => {screen.paused=true},() => {l.permission='locked'},() => {l.receipt++}]) {
  l.frameReady()
  change()
  paint()
  assert.equal(sent.length,0)
  document.hidden=l.hold=screen.paused=false
  l.permission='control'
}
l.frameReady()
l.frameReady()
assert.equal(callbacks.length,1)
paint()
l.frameReady()
assert.equal(callbacks.length,0)
assert.deepEqual(sent.map(r=>[r.op,r.ticket]),[['visible',18]])
assert(sent[0].browserMs>=950)
sent.length=0
l.telemetry.presented=now()-2200
l.telemetry.report=async()=>{throw Error('stats unavailable')}
await l.pulse()
assert.deepEqual(sent.map(r=>r.op),['ping','refresh'])
assert.equal(l.probing,false)
l.probing=true
l.telemetry.presented=now()-4200
await l.pulse()
assert.deepEqual(sent.at(-1),{op:'refresh',restart:true})
l.probing=false
l.fix=0
l.telemetry.report=async()=>{l.telemetry.presented=now();return {op:'stats',age:7700}}
await l.pulse()
assert.equal(l.fix,0)
assert.equal(sent.at(-1).op,'stats')
l.lastControl=l.lastPulse=l.telemetry.presented=now()-9200
sent.length=events.length=0
await l.pulse()
assert.equal(events.length,0)
assert.deepEqual(sent.map(r=>r.op),['ping'])
l.lastPulse=now()-6500
l.probeDeadline=now()-10
await l.pulse()
assert.equal(events[0][0],'error')
assert.equal(events[0][1].connectionCause,'timeout')
l.lastControl=now()
events.length=0
l.audioEnded()
l.audioEnded()
assert.deepEqual(events.map(r=>r[0]),['audioError'])
assert(l.ready)
l.awaitRepairFrame=0
l.control({event:'resumed',frameTicket:22})
assert(l.awaitRepairFrame)
assert(!events.some(([k])=>k==='repairShown'))
globalThis.isSecureContext=true
let aborted=0
globalThis.fetch=(_,{signal})=>new Promise((_,reject)=>{
  signal.addEventListener('abort',()=>{aborted++;reject(Error('cancelled'))})
})
const abandoned=new AbortController()
const pending=directory(abandoned.signal)
abandoned.abort()
await assert.rejects(pending)
assert.equal(aborted,1)
console.log('OK: display proof, cancelled attempt, delayed heartbeat, failed stats and isolated audio')
