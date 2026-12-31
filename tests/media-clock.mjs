/** Browser state-machine tests, without opening a screen or contacting a host. */
import assert from 'node:assert/strict'
import { PlayoutClock } from '../client/playout.js'
import { Link } from '../client/session.js'

globalThis.document = { hidden:false }

const probe = new PlayoutClock()
const ref = 700
const receiver = {getSynchronizationSources:()=>[{rtpTimestamp:0xfffff010,timestamp:ref}]}
for (let k=0;k<4;k++) probe.frame({rtpTimestamp:k,expectedDisplayTime:ref+10+k,receiveTime:ref-200},receiver)
const anchor = {audio:0x000002d0,video:[[0,-150],[1,-149],[2,-148],[3,-147]]}
assert.equal(probe.observe(anchor,1000),-60)
assert.equal(probe.estimate(1350),-60)
assert.equal(probe.estimate(5600),null)
assert.equal(probe.observe(anchor,1200),null)
probe.reset()
assert.equal(probe.matches,0)
probe.frame({rtpTimestamp:2,expectedDisplayTime:ref+8},{})
assert.equal(probe.frames.size,0)
const epoch = {getSynchronizationSources:()=>[{rtpTimestamp:301,timestamp:performance.timeOrigin+ref}]}
probe.frame({rtpTimestamp:400,expectedDisplayTime:ref+12},epoch)
assert.ok(Math.abs(probe.audioAge-12)<.01)
probe.frame({rtpTimestamp:401,expectedDisplayTime:ref+280},epoch)
assert.equal(probe.frames.has(401),false,'stalled audio cannot anchor a fresh picture')
const screen = {play:async()=>{},readyState:2}
const l = new Link(screen,{},()=>{},null,{sound:true,movie:true})
l.permission='control'
l.hold=false
l.streaming=true
const req=[]
l.ctl = {send:x=>req.push(x)}
l.picture = {receiver:{jitterBufferTarget:null}}
l.voice = {receiver:{jitterBufferTarget:null}}
l.movie(true)
const original = l.appliedLead
const readings = new Map([['recv',{type:'inbound-rtp',kind:'video',freezeCount:3,totalFreezesDuration:.4816}]])
const report = await l.telemetry.report({getStats:async()=>readings},true)
assert.equal(report.freezeTotal,3)
assert.equal(report.freezeMs,482)
const missing = await l.telemetry.report({getStats:async()=>new Map()},false)
assert(!('freezeTotal' in missing))
assert(!('freezeMs' in missing))
l.playout.observe = ()=>-110
l.playout.spread = 35
l.adjustMovie(null,l.lastPlayout+3000)
assert.equal(l.appliedLead,Math.max(5,original-90))
const next = l.appliedLead
l.adjustMovie(null,l.lastPlayout+200)
assert.equal(l.appliedLead,next)
l.playout.observe = ()=>9
l.adjustMovie(null,l.lastPlayout+4000)
assert.equal(l.appliedLead,next)
l.playout.observe = ()=>95
l.adjustMovie(null,l.lastPlayout+4100)
assert(l.appliedLead>next && l.appliedLead<=220)
const held=l.appliedLead
l.playout.observe=()=>null
l.markBias=-63
l.motionHz=10
l.encodeAge=203
l.changeSourceTiming(3000)
assert.equal(l.appliedLead,held)
assert.equal(l.markBias,null)
assert.equal(l.playout.estimate(3001),null)
assert.equal(l.motionHz,60)
assert.equal(l.encodeAge,25)
l.adjustMovie(null,25000,false)
assert.equal(l.appliedLead,held,'static screen must not shift audio')
l.captureMs=210
l.adjustMovie(null,30000,true)
assert.equal(l.appliedLead,Math.min(220,held+40))
let adjustments=0
l.adjustMovie=()=>adjustments++
const state={event:'state',data:{access:'control',audio:{queueMs:85},video:{sourceState:'motion',newFrameFps:60,sourceAgeMs:13}}}
l.hold=true
l.control(state)
l.hold=false
l.control({event:'fitting',active:true})
l.control({...state,data:{...state.data,switching:true}})
assert.equal(adjustments,0)
l.control({event:'fitting',active:false})
l.control(state)
assert.equal(adjustments,1)
l.movie(false)
assert.equal(l.voice.receiver.jitterBufferTarget,155)
assert.equal(l.picture.receiver.jitterBufferTarget,0)

let park=0
l.videoIssue = ()=>{park++}
l.mediaRepair(true,4000)
l.recoverVideo({age:4000},4010)
l.recoverVideo({age:11000},11010)
l.recoverVideo({age:13200},13210)
assert.deepEqual(req,[{op:'refresh'}])
assert.equal(park,0)
l.mediaRepair(false,13400)
l.recoverVideo({age:14000},14010)
assert.equal(park,0)
l.recoverVideo({age:16000},16010)
assert.deepEqual(req[1],{op:'refresh',restart:true})
l.mediaRepair(true,16040)
l.recoverVideo({age:19000},19010)
assert.equal(park,1,'a missing recovery reply has a hard deadline')
document.hidden=true
l.recoverVideo({age:21900},21910)
assert.equal(park,1)
document.hidden=false
l.permission='locked'
l.recoverVideo({age:23900},23910)
assert.equal(park,1)
console.log('OK: clock rollover, feedback, normal-mode reset, overlap, timeout, lock and background')
