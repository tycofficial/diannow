import assert from 'node:assert/strict'
import {FrameGuard,greenSurface,fitsScreen} from '../client/display.js'
const uniform = (g,r=0,b=0) => Uint8ClampedArray.from(Array(48).fill([r,g,b,255]).flat())
for (const y of [135,154,255]) assert(greenSurface(uniform(y)))
for (const y of [0,78,200]) assert(!greenSurface(uniform(y)))
const chart=uniform(136)
chart[8]=200
assert(!greenSurface(chart))
assert(!greenSurface(uniform(135,56,70)))
assert(fitsScreen({width:1280,height:800},1024,640))
assert(!fitsScreen({width:1280,height:800},800,600))
const el={videoWidth:800,videoHeight:600,dataset:{},readyState:3}
const jobs=[]
const g=new FrameGuard(el,reset=>jobs.push(reset))
let fault=false
g.green=()=>fault
g.begin({frameWidth:1230,frameHeight:898},20,true)
assert(!g.accept({presentationTime:12},21))
assert(!g.accept({presentationTime:26},28))
el.videoWidth=1230
el.videoHeight=898
assert(!g.accept({},33))
assert(g.accept({},38))
g.begin({},performance.now(),true)
fault=true
assert(!g.accept({},performance.now()))
assert.equal(el.dataset.repair,'1')
await new Promise(f=>setTimeout(f,280))
assert.deepEqual(jobs,[false,true])
fault=false
g.accept({},performance.now())
assert(g.accept({},performance.now()+70))
assert(!el.dataset.repair)
fault=true
g.begin(null,performance.now(),true)
assert(!g.accept({},performance.now()))
g.clear()
await new Promise(f=>setTimeout(f,270))
assert.deepEqual(jobs,[false,true,false])
assert(!el.dataset.repair)
const actions=[]
const guard=new FrameGuard(el,(op,token)=>actions.push([op,token]))
guard.green=()=>true
guard.begin({},performance.now(),false)
assert(!guard.accept({},performance.now()))
await new Promise(f=>setTimeout(f,290))
const token=actions.at(-1)[1]
assert(token>0 && guard.blocked)
guard.confirm(token+1,true)
assert(guard.blocked)
guard.confirm(token,false)
assert(guard.blocked)
await new Promise(f=>setTimeout(f,1500))
assert.equal(actions.at(-1)[0],'source')
assert(guard.blocked)
assert(!guard.accept({},performance.now()))
guard.green=()=>false
assert(guard.accept({},performance.now()+150))
assert(!guard.blocked)
guard.green=()=>true
guard.begin({},performance.now(),false)
assert(!guard.accept({},performance.now()))
await new Promise(f=>setTimeout(f,280))
assert.notEqual(actions.at(-1)[1],token)
guard.confirm(actions.at(-1)[1],true)
assert(!guard.blocked)
assert(guard.accept({},performance.now()+80),'confirmed green content must play')
guard.clear()
console.log('PASS: stale output, wrong size, no click recovery, confirmed green, stuck decoder, cancellation')
