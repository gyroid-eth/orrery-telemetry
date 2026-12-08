// Run in separate Node processes, passing the baseline or candidate JS file:
// node scripts/measure-network-repulsion.cjs /path/to/network_core.js
const {resolve}=require('node:path');
const {performance}=require('node:perf_hooks');
const core=require(resolve(process.argv[2]||'dashboard/network_core.js'));
const params={L:100,KR:35000,GR:.1,KS:.04};
const median=a=>a[Math.floor(a.length/2)];
const percentile=(a,p)=>a[Math.ceil(a.length*p)-1];
function setup(n,kind){
  let seed=12345;
  const rand=()=>((seed=(Math.imul(seed,1664525)+1013904223)>>>0)/4294967296);
  const width=kind==='dense'?100:kind==='sparse'?Math.sqrt(n)*600:600*Math.sqrt(n/18);
  const height=width*.8;
  const map=new Map();
  for(let i=0;i<n;i++)map.set(String(i),{x:rand()*width,y:rand()*height,
    vx:rand()-.5,vy:rand()-.5,fixed:i%17===0});
  return {map,dims:{w:width+150,h:height+100}};
}
for(const n of [48,256,512,1024,2048,4096])for(const kind of ['normal','sparse','dense']){
  const run=()=>{
    const {map,dims}=setup(n,kind);
    const cpu=process.cpuUsage(),start=performance.now();
    core.step(map,[],[],dims,params,1);
    const elapsed=performance.now()-start,usage=process.cpuUsage(cpu);
    return {elapsed,cpu:(usage.user+usage.system)/1000,heap:process.memoryUsage().heapUsed};
  };
  for(let i=0;i<15;i++)run();
  const samples=Array.from({length:50},run);
  const times=samples.map(s=>s.elapsed).sort((a,b)=>a-b);
  const cpu=samples.map(s=>s.cpu).sort((a,b)=>a-b);
  console.log(JSON.stringify({n,kind,samples:samples.length,medianMs:median(times),
    p95Ms:percentile(times,.95),medianCpuMs:median(cpu),
    heapMaxSampleBytes:Math.max(...samples.map(s=>s.heap)),
    processMaxRSSKiB:process.resourceUsage().maxRSS}));
}
