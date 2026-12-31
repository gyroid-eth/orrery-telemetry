/* Shared PC/mobile NETWORK primitives. No network, storage or operation APIs. */
(function(root){
'use strict';
const SVGNS='http://www.w3.org/2000/svg',NR=13;
const defaults=Object.freeze({
 NSIZE:13,L:110,LWMUL:1,KR:2600,GR:.012,KS:.012,FRAME:.25,
 MGAP:72,MREPEL:.008,MCOHESION:.14,XLEN:1.6,XSPRING:.25
});
const parameters=Object.freeze({
 NSIZE:{label:'Node size',min:6,max:28,step:1,apply:'repaint'},
 L:{label:'Link distance',min:40,max:400,step:5,apply:'force'},
 LWMUL:{label:'Link width',min:.5,max:3,step:.1,apply:'rebuild'},
 KR:{label:'Repel force',min:500,max:10000,step:100,apply:'force'},
 GR:{label:'Center gravity',min:0,max:.05,step:.001,apply:'force'},
 KS:{label:'Link spring',min:0,max:.15,step:.005,apply:'force'},
 FRAME:{label:'Frame repel',min:0,max:1.5,step:.05,apply:'force',mobileDefault:.35},
 MGAP:{label:'Machine gap',min:0,max:240,step:4,apply:'force',multiMachine:true},
 MREPEL:{label:'Machine repel',min:0,max:.03,step:.001,apply:'force',multiMachine:true},
 MCOHESION:{label:'Cloud cohesion',min:0,max:.5,step:.01,apply:'force',multiMachine:true},
 XLEN:{label:'Cross link length',min:.8,max:3.5,step:.1,apply:'force',multiMachine:true},
 XSPRING:{label:'Cross link spring',min:0,max:1,step:.05,apply:'force',multiMachine:true}
});
const FMT_DECIMALS=Object.freeze({
 NSIZE:0,L:0,KR:0,MGAP:0,MCOHESION:2,XSPRING:2,FRAME:2,GR:3,KS:3,MREPEL:3
});
function tuning(bindings){
 const out={};
 for(const[k,p]of Object.entries(parameters))out[k]={...bindings[k],apply:p.apply,
  multiMachine:Boolean(p.multiMachine),
  fmt:v=>(k==='LWMUL'||k==='XLEN')?'×'+v.toFixed(1):v.toFixed(FMT_DECIMALS[k]??0)};
 return out;
}
function svgEl(t,attrs){const e=document.createElementNS(SVGNS,t);for(const k in attrs)e.setAttribute(k,attrs[k]);return e;}
const LABEL_CHAR_WIDTH=6.4;
// Estimate in font units (including tracking), independent of webfont loading.
const WIDE_GLYPH=/[\u2e80-\u9fff\uac00-\ud7af\uf900-\ufaff\uff01-\uff60]|\p{Extended_Pictographic}/u;
function textWidth(text,ascii,wide){
  let width=0;
  for(const c of text)width+=WIDE_GLYPH.test(c)?wide:ascii;
  return width;
}
function labelBounds(name,g,scale){
  const text=String(g.displayName||name),role=String(g.roleLabel??g.annot?.role??'');
  let m=g._labelMetrics;
  if(!m||m.text!==text||m.role!==role){
    const mobile=g.roleLabel!=null;
    const width=textWidth(text,LABEL_CHAR_WIDTH,11)+14;
    const pill=mobile?Math.min(110,textWidth(role,5.5,9)+10):textWidth(role,5.2,8)+10;
    m=g._labelMetrics={text,role,width:Math.max(24,width),pill};
  }
  const visible=role&&g._rolesVisible!==false;
  g._labelWidth=(visible?Math.max(m.width,m.pill):m.width)*scale;
  // Pill bottom at y=45, plus the next portrait's outer ring and clearance.
  g._labelHeight=visible?70*scale:0;
}

function detachNodeLabels(grp,layer,name){
  if(!grp||!grp.children||!layer)return null;
  // network_node.js marks the text it owns; the medallion and the role pill
  // stay in the group (and keep the selectors other views rely on).
  const els=[];
  for(const child of grp.children)
    if(child.__orreryName||child.__orreryNote)els.push(child);
  if(!els.length)return null;
  const box=svgEl('g',{class:(grp.getAttribute&&grp.getAttribute('class'))||'node'});
  if(name)box.setAttribute('data-label-for',name);
  for(const el of els)box.appendChild(el);
  layer.appendChild(box);
  grp.__orreryLabelsDetached=true;
  return box;
}
function syncNodeLabel(o,layer,name){
  if(!o||!o.grp||!layer)return;
  if(o.lbl&&o.grp.__orreryLabelsDetached===true)return;
  if(o.lbl&&o.lbl.parentNode)o.lbl.parentNode.removeChild(o.lbl);
  o.lbl=detachNodeLabels(o.grp,layer,name);
}
function raiseLabelLayer(layer){
  // Labels are readable only above every medallion. The attention glyphs
  // (?/!) were already given the topmost slot, so labels go immediately below
  // them rather than covering the one signal a person must not miss.
  const parent=layer&&layer.parentNode;
  if(!parent)return;
  let attn=null;
  for(const child of parent.children||[]){
    if(child.__orreryAttention){attn=child;break;}
  }
  if(attn){
    if(layer.nextSibling!==attn)parent.insertBefore(layer,attn);
  }else if(parent.lastElementChild!==layer){
    parent.appendChild(layer);
  }
}
function createDefs(gsvg){
  const d=svgEl('defs');
  for(const[id,c]of[['mk-c','var(--amber)'],['mk-s','var(--amber)']]){
    const m=svgEl('marker',{id,viewBox:'0 0 10 10',refX:9,refY:5,
      markerWidth:6.5,markerHeight:6.5,orient:'auto-start-reverse'});
    m.appendChild(svgEl('path',{d:'M0 0L10 5L0 10z',fill:c,opacity:.85}));
    d.appendChild(m);
  }
  const halo=svgEl('radialGradient',{
    id:'node-halo-grad',cx:'50%',cy:'50%',r:'50%'});
  for(const[offset,opacity]of[['0%',.28],['50%',.2],['76%',.08],['100%',0]])
    halo.appendChild(svgEl('stop',{
      offset,'stop-color':'#ece5d6','stop-opacity':opacity}));
  d.appendChild(halo);
  const cometTail=svgEl('linearGradient',{
    id:'comet-tail-grad',gradientUnits:'userSpaceOnUse',
    x1:-29,y1:0,x2:0,y2:0});
  for(const[offset,color,opacity]of[
    ['0%','#f2b65a',0],['68%','#f2b65a',.3],['100%','#ece5d6',.88]])
    cometTail.appendChild(svgEl('stop',{
      offset,'stop-color':color,'stop-opacity':opacity}));
  d.appendChild(cometTail);
  const cometCore=svgEl('radialGradient',{
    id:'comet-core-grad',cx:'50%',cy:'50%',r:'50%'});
  for(const[offset,color,opacity]of[
    ['0%','#ece5d6',.75],['45%','#f2b65a',.32],['100%','#f2b65a',0]])
    cometCore.appendChild(svgEl('stop',{
      offset,'stop-color':color,'stop-opacity':opacity}));
  d.appendChild(cometCore);
  const cp=svgEl('clipPath',{id:'pclip'});
  cp.appendChild(svgEl('circle',{cx:0,cy:0,r:13}));
  d.appendChild(cp);
  gsvg.appendChild(d);
}
const mailPairKey=(source,target)=>source<target?source+'|'+target:target+'|'+source;
function mailTotals(edges){
  const totals=new Map();
  for(const {source,target,count} of edges){
    const key=mailPairKey(source,target);
    totals.set(key,(totals.get(key)||0)+(count||0));
  }
  return totals;
}
function mailStroke(count,multiplier){
  return (multiplier*Math.max(1,Math.min(6,1+Math.log2((count||1)+1)))).toFixed(2);
}
function paintMailCounts(elements,previous,edges,multiplier){
  edges.forEach(({count},index)=>{
    if(count!==previous[index].count){
      elements.edge[index].ln.setAttribute('stroke-width',mailStroke(count,multiplier));
    }
  });
  const totals=mailTotals(edges);
  for(const {tx,s,t} of elements.badge){
    const count=String(totals.get(mailPairKey(s,t))||0);
    if(tx.textContent!==count)tx.textContent=count;
  }
}
const PEER_TONE_COLOR=Object.freeze({
  local:'#f2b65a',
  'peer-a':'#68b6d6',
  'peer-b':'#b48ef0',
  'peer-c':'#63c98a',
  'peer-d':'#e87f9a',
});
const PEER_TONE_RGB=Object.freeze({
  local:'242, 182, 90',
  'peer-a':'104, 182, 214',
  'peer-b':'180, 142, 240',
  'peer-c':'99, 201, 138',
  'peer-d':'232, 127, 154',
});
const GLYPH_ID_BY_CHAR=Object.freeze({
  '◆':'diamond',
  '▲':'triangle',
  '●':'circle',
  '■':'square',
  '⬢':'hexagon',
});
const CHAR_BY_GLYPH_ID=Object.freeze({
  diamond:'◆',
  triangle:'▲',
  circle:'●',
  square:'■',
  hexagon:'⬢',
});
const EMOJI_FONT_STACK='"Apple Color Emoji","Segoe UI Emoji","Noto Color Emoji",sans-serif';
const escHtml=s=>String(s==null?'':s)
  .replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;')
  .replace(/"/g,'&quot;').replace(/'/g,'&#39;');
function normalizeHexColor(raw){
  if(typeof raw!=='string')return null;
  const s=raw.trim();
  return /^#[0-9a-fA-F]{6}$/.test(s)?s.toLowerCase():null;
}
function hexToRgbString(hex){
  const norm=normalizeHexColor(hex);
  if(!norm)return null;
  return `${parseInt(norm.slice(1,3),16)}, ${parseInt(norm.slice(3,5),16)}, ${parseInt(norm.slice(5,7),16)}`;
}
function resolveToneToken(tone,isLocal){
  return Object.hasOwn(PEER_TONE_COLOR,tone)?tone:(isLocal?'local':'peer-a');
}
function resolveMachineColor(rawColor,tone,isLocal){
  return normalizeHexColor(rawColor)||PEER_TONE_COLOR[resolveToneToken(tone,isLocal)];
}
function resolveMachineStyle(raw,isLocal){
  const src=raw&&typeof raw==='object'?raw:{};
  const tone=resolveToneToken(src.tone_token??src.machineTone??src.tone,isLocal);
  const color=resolveMachineColor(src.color??src.machineColor,tone,isLocal);
  const rawEmojiVal=src.emoji??src.machineEmoji;
  const rawEmoji=typeof rawEmojiVal==='string'&&rawEmojiVal.length>0?rawEmojiVal:null;
  const rawGlyphId=src.glyph_id??src.machineGlyphId;
  const rawGlyph=src.glyph??src.machineGlyph;
  const isEmoji=Boolean(rawEmoji||(rawGlyphId==='emoji'&&rawGlyph));
  let emoji=null,glyph,glyphId;
  if(isEmoji){
    emoji=rawEmoji||(rawGlyph?String(rawGlyph):'');
    glyph=emoji;
    glyphId='emoji';
  }else{
    const validShape=typeof rawGlyphId==='string'&&Object.hasOwn(CHAR_BY_GLYPH_ID,rawGlyphId)?rawGlyphId:null;
    const inferredShape=rawGlyph&&Object.hasOwn(GLYPH_ID_BY_CHAR,String(rawGlyph))?GLYPH_ID_BY_CHAR[String(rawGlyph)]:null;
    glyphId=validShape||inferredShape||(isLocal?'diamond':'triangle');
    glyph=rawGlyph?String(rawGlyph):CHAR_BY_GLYPH_ID[glyphId];
  }
  return {
    glyph,
    glyph_id:glyphId,
    emoji,
    color,
    tone,
    tone_token:tone,
    isEmoji,
    customColor:color!==PEER_TONE_COLOR[tone],
  };
}
function machineShapeSpec(glyphId,r=4.1){
  switch(glyphId){
    case 'diamond':
      return {tag:'polygon',attrs:{points:`0,${-r} ${r},0 0,${r} ${-r},0`}};
    case 'circle':
      return {tag:'circle',attrs:{cx:'0',cy:'0',r:(r*0.82).toFixed(2)}};
    case 'square':{
      const s=(r*1.58).toFixed(2),h=(-s/2).toFixed(2);
      return {tag:'rect',attrs:{x:h,y:h,width:s,height:s,rx:'0.8'}};
    }
    case 'hexagon':{
      const pts=Array.from({length:6},(_,i)=>{
        const a=Math.PI/3*i-Math.PI/2;
        return `${(r*Math.cos(a)).toFixed(2)},${(r*Math.sin(a)).toFixed(2)}`;
      }).join(' ');
      return {tag:'polygon',attrs:{points:pts}};
    }
    case 'triangle':
    default:
      return {tag:'polygon',attrs:{points:`0,${-r} ${(r*0.95).toFixed(2)},${(r*0.78).toFixed(2)} ${(-r*0.95).toFixed(2)},${(r*0.78).toFixed(2)}`}};
  }
}
function machineShapeEl(glyphId,color,r=4.1,cls='peer-cloud-shape'){
  const spec=machineShapeSpec(glyphId,r);
  return svgEl(spec.tag,{class:cls,'data-glyph-id':glyphId,fill:color,...spec.attrs});
}
function machineBadgeHtml(raw,isLocal=false){
  const src=raw&&typeof raw==='object'?raw:{};
  const name=String(src.name||src.machineName||src.id||src.machineId||'');
  const style=resolveMachineStyle(src,isLocal);
  // Default shapes are no longer drawn; only a machine's own emoji is shown.
  const glyphPart=style.isEmoji
    ?`<span class="machine-badge-emoji" style="font-family:${escHtml(EMOJI_FONT_STACK)}">${escHtml(style.emoji||style.glyph)}</span>`
    :'';
  return `<span class="machine-badge" title="${escHtml(name)}" style="--machine-color:${style.color};color:${style.color}" data-glyph-id="${style.glyph_id}">${glyphPart}<span class="machine-badge-name">${escHtml(name)}</span></span>`;
}
function machineBadgeNode(raw,isLocal=false){
  const src=raw&&typeof raw==='object'?raw:{};
  const name=String(src.name||src.machineName||src.id||src.machineId||'');
  const style=resolveMachineStyle(src,isLocal);
  const badge=document.createElement('span');
  badge.className='machine-badge';
  badge.dataset.glyphId=style.glyph_id;
  badge.title=name;
  if(badge.style){
    badge.style.setProperty('--machine-color',style.color);
    badge.style.color=style.color;
  }
  if(style.isEmoji){
    const em=document.createElement('span');
    em.className='machine-badge-emoji';
    if(em.style)em.style.fontFamily=EMOJI_FONT_STACK;
    em.textContent=style.emoji||style.glyph;
    badge.appendChild(em);
  }
  const label=document.createElement('span');
  label.className='machine-badge-name';
  label.textContent=name;
  badge.appendChild(label);
  return badge;
}
function mergePeerSnapshot(nodes,edges,spawn,peerSnap){
  const srcNodes=Array.isArray(nodes)?nodes:[];
  const srcEdges=Array.isArray(edges)?edges:[];
  const srcSpawn=Array.isArray(spawn)?spawn:[];
  if(!peerSnap||peerSnap.configured!==true||!Array.isArray(peerSnap.machines)||!peerSnap.machines.length){
    return {active:false,nodes:srcNodes,edges:srcEdges,spawn:srcSpawn};
  }
  const localMachine=peerSnap.machines.find(m=>m&&m.isLocal===true)
    ||peerSnap.machines.find(m=>m&&m.isLocal!==false&&(m.tone_token==='local'||m.tone==='local'))
    ||null;
  const localId=localMachine?String(localMachine.id||localMachine.machineId||localMachine.slug||localMachine.name||'local'):'';
  const localName=localMachine?String(localMachine.name||localMachine.machineName||localMachine.slug||localId):'';
  const localSlug=localMachine?String(localMachine.slug||localMachine.peer_id||localName):'';
  const remoteBySlug=new Map(), remoteById=new Map();
  for(const m of peerSnap.machines){
    if(!m||m.isLocal||m.shareable===false)continue;
    const slug=String(m.slug||m.name||'').toLowerCase();
    if(slug)remoteBySlug.set(slug,m);
    if(m.id)remoteById.set(m.id,m);
  }
  const parseShadow=(nm)=>{
    if(!nm)return null;
    const at=nm.lastIndexOf('@');
    if(at<=0||at>=nm.length-1)return null;
    const slug=nm.slice(at+1).toLowerCase();
    const rm=remoteBySlug.get(slug);
    return rm?{base:nm.slice(0,at),slug,machine:rm}:null;
  };
  const mergedNodes=[], nodeByKey=new Map(), shadowKeyMap=new Map(), localKeyByLower=new Map();
  for(const n of srcNodes){
    if(!n||!n.name)continue;
    const sh=parseShadow(n.name);
    let entry;
    if(sh){
      const ms=resolveMachineStyle(sh.machine,false);
      shadowKeyMap.set((sh.base+'@'+sh.slug).toLowerCase(),n.name);
      entry={...n,machineId:sh.machine.id,machineName:sh.machine.name,
        machineSlug:String(sh.machine.slug||sh.slug||sh.machine.peer_id||sh.machine.name||''),
        machineGlyph:ms.glyph,machineGlyphId:ms.glyph_id,machineEmoji:ms.emoji,
        machineColor:ms.color,machineTone:ms.tone_token,
        isRemote:true,displayName:sh.base};
    }else if(localMachine){
      const ms=resolveMachineStyle(localMachine,true);
      localKeyByLower.set(n.name.toLowerCase(),n.name);
      entry={...n,machineId:localId,machineName:localName,machineSlug:localSlug,
        machineGlyph:ms.glyph,machineGlyphId:ms.glyph_id,machineEmoji:ms.emoji,
        machineColor:ms.color,machineTone:ms.tone_token,
        isRemote:false,displayName:n.name};
    }else{
      entry={...n};
    }
    mergedNodes.push(entry);
    nodeByKey.set(n.name,entry);
  }
  const remoteKeyByMachineAndName=new Map();
  if(Array.isArray(peerSnap.agents)){
    for(const agent of peerSnap.agents){
      if(!agent||agent.isLocal!==false||agent.shareable===false)continue;
      const machine=remoteById.get(agent.machine_id)||
        remoteBySlug.get(String(agent.machine_slug||agent.peer_id||'').toLowerCase());
      if(!machine)continue;
      const ms=resolveMachineStyle(machine,false);
      const qual=agent.qualified_name||`${agent.name}@${machine.slug}`;
      const key=shadowKeyMap.get(qual.toLowerCase())||qual;
      const role=String(agent.role||(agent.annot&&agent.annot.role)||'');
      const existing=nodeByKey.get(key);
      const patch={
        name:key,displayName:agent.name,role,
        model:agent.model||'',model_raw:agent.model_raw||'',
        provider:agent.provider||'',program:agent.program||'',
        locality:agent.locality||null,
        running:!!agent.running,present:!!agent.running,retired:false,display_only:false,
        state:agent.running?'run':'gone',
        act_state:agent.act_state||'',act_disp:agent.act_disp||agent.act_state||'',
        ctx_used:(typeof agent.ctx_used==='number'?agent.ctx_used:null),
        ctx_window:agent.ctx_window||'',
        work_disp:agent.work_disp||'',last_disp:agent.last_disp||'',
        annot:agent.annot||(role?{role}:null),
        task:(agent.annot&&agent.annot.task)||agent.task||'',
        rel:(existing&&existing.rel&&existing.rel!=='—')?existing.rel:(agent.running?'live':'—'),
        machineId:machine.id,machineName:machine.name,
        machineSlug:String(machine.slug||agent.machine_slug||agent.peer_id||machine.name||''),
        machineGlyph:ms.glyph,machineGlyphId:ms.glyph_id,machineEmoji:ms.emoji,
        machineColor:ms.color,machineTone:ms.tone_token,
        isRemote:true,
      };
      if(existing){
        Object.assign(existing,patch);
      }else{
        mergedNodes.push(patch);
        nodeByKey.set(key,patch);
      }
      remoteKeyByMachineAndName.set(`${machine.id}\0${String(agent.name||'').toLowerCase()}`,key);
    }
  }
  const mergedEdges=srcEdges.filter(e=>nodeByKey.has(e.source)&&nodeByKey.has(e.target)).map(e=>({...e}));
  const mergedSpawn=srcSpawn.filter(e=>nodeByKey.has(e.source)&&nodeByKey.has(e.target)).map(e=>({...e}));
  const resolvePartyKey=(p)=>{
    if(!p||!p.name)return null;
    if(p.isLocal){
      if(nodeByKey.has(p.name))return p.name;
      return localKeyByLower.get(String(p.name).toLowerCase())||null;
    }
    const byLive=remoteKeyByMachineAndName.get(`${p.machine_id}\0${String(p.name).toLowerCase()}`);
    if(byLive&&nodeByKey.has(byLive))return byLive;
    const rm=remoteById.get(p.machine_id);
    if(rm){
      const cand=`${p.name}@${rm.slug}`;
      const shKey=shadowKeyMap.get(cand.toLowerCase())||cand;
      if(nodeByKey.has(shKey))return shKey;
    }
    return null;
  };
  if(Array.isArray(peerSnap.messages)){
    const existingEdges=new Set(mergedEdges.map(e=>`${e.source}\0${e.target}`));
    const peerEdgeCounts=new Map();
    for(const msg of peerSnap.messages){
      if(!msg||msg.delivery_state!=='delivered'||msg.shareable===false)continue;
      const src=resolvePartyKey(msg.sender_party);
      if(!src)continue;
      for(const rec of (msg.recipients||[])){
        const dst=resolvePartyKey(rec);
        if(!dst||dst===src)continue;
        const ek=`${src}\0${dst}`;
        if(existingEdges.has(ek))continue;
        let entry=peerEdgeCounts.get(ek);
        if(!entry){entry={source:src,target:dst,count:0};peerEdgeCounts.set(ek,entry);}
        entry.count++;
      }
    }
    for(const e of peerEdgeCounts.values())mergedEdges.push(e);
  }
  if(Array.isArray(peerSnap.agents)){
    const existingSpawn=new Set(mergedSpawn.map(e=>`${e.source}\0${e.target}`));
    for(const child of peerSnap.agents){
      if(!child||child.shareable===false)continue;
      const machine=child.isLocal?localMachine:remoteById.get(child.machine_id)||
        remoteBySlug.get(String(child.machine_slug||child.peer_id||'').toLowerCase());
      if(!machine)continue;
      // The snapshot resolves qualified parents even before the first Mail.
      // Keep local lineage from /api/graph and legacy remote names as-is.
      const party=child.parent_party;
      const cross=party?.machine_id&&party.machine_id!==machine.id;
      if(cross&&child.parent_state==='top')continue;
      if(!cross&&(child.isLocal!==false||!child.parent_agent))continue;
      const ck=child.isLocal?resolvePartyKey(child)
        :remoteKeyByMachineAndName.get(`${machine.id}\0${String(child.name||'').toLowerCase()}`);
      const pk=cross?resolvePartyKey({...party,isLocal:party.machine_id===localId})
        :remoteKeyByMachineAndName.get(`${machine.id}\0${String(child.parent_agent).trim().toLowerCase()}`);
      if(!pk||!ck||pk===ck||!nodeByKey.has(pk)||!nodeByKey.has(ck))continue;
      const sk=`${pk}\0${ck}`;
      if(!existingSpawn.has(sk)){
        existingSpawn.add(sk);
        mergedSpawn.push({source:pk,target:ck,count:1});
      }
    }
  }
  return {active:true,nodes:mergedNodes,edges:mergedEdges,spawn:mergedSpawn};
}
function collectMachines(gmap){
  const byId=new Map();
  for(const g of gmap.values()){
    if(!g||!g.machineId)continue;
    const id=String(g.machineId);
    if(!byId.has(id)){
      const isLocal=g.isRemote===false||(g.isRemote!==true&&g.machineTone==='local');
      const ms=resolveMachineStyle(g,isLocal);
      byId.set(id,{
        id,
        name:String(g.machineName||id),
        glyph:ms.glyph,
        glyph_id:ms.glyph_id,
        emoji:ms.emoji,
        color:ms.color,
        tone:ms.tone_token,
        tone_token:ms.tone_token,
        customColor:ms.customColor,
        isEmoji:ms.isEmoji,
        isLocal,
      });
    }
  }
  return [...byId.values()].sort((a,b)=>{
    if(a.isLocal!==b.isLocal)return a.isLocal?-1:1;
    return a.id.localeCompare(b.id);
  });
}
const cloudRasters=new Map();
let cloudRasterFrame=Promise.resolve();
const CLOUD_BLUR_REGION={x:'-40%',y:'-40%',width:'180%',height:'180%'};
const CLOUD_MIN_RASTER_DENSITY=.4;

function cloudBlur(id){
  const blur=svgEl('filter',{id,...CLOUD_BLUR_REGION,'data-peer-cloud-def':'1'});
  blur.appendChild(svgEl('feGaussianBlur',{stdDeviation:'16'}));
  return blur;
}

function cloudBox(shape){
  const n=name=>Number(shape.getAttribute(name));
  if(shape.localName==='ellipse'){
    const rx=n('rx'),ry=n('ry');
    return {x:n('cx')-rx,y:n('cy')-ry,w:2*rx,h:2*ry,r:0};
  }
  return {x:n('x'),y:n('y'),w:n('width'),h:n('height'),r:n('rx')};
}

function discardCloudRaster(shape){
  const raster=shape.cloudRaster;
  if(!raster)return;
  delete shape.cloudRaster;
  raster.image?.remove();
  shape.removeAttribute('display');
}

function cloudRasterDensity(raster,w,h){
  return raster.density/Math.max(w/raster.w,h/raster.h);
}

function invalidateCloudRastersForZoom(gEls,zoom){
  if(!gEls?.clouds?.length)return;
  const minDensity=gEls.minCloudRasterDensity=zoom*(root.devicePixelRatio||1)*CLOUD_MIN_RASTER_DENSITY;
  for(const {veil,core} of gEls.clouds){
    for(const shape of [veil,core]){
      const raster=shape.cloudRaster;
      if(!raster)continue;
      if(cloudRasterDensity(raster,raster.displayW??raster.w,raster.displayH??raster.h)<minDensity)discardCloudRaster(shape);
    }
  }
}

function positionCloudRaster(shape,stretch=false,minDensity=0){
  const raster=shape.cloudRaster;
  if(!raster)return;
  const {x,y,w,h,r}=cloudBox(shape);
  const displayW=raster.displayW??raster.w, displayH=raster.displayH??raster.h;
  const canStretch=stretch&&raster.ready;
  if(canStretch
    ? (w>displayW||h>displayH)&&cloudRasterDensity(raster,w,h)<minDensity
    : w!==raster.w||h!==raster.h||r!==raster.r){
    discardCloudRaster(shape);
  }else if(raster.image){
    const widthChanged=w!==displayW;
    const heightChanged=h!==displayH;
    if(widthChanged){raster.displayW=w;raster.image.setAttribute('width',w*1.8);}
    if(heightChanged){raster.displayH=h;raster.image.setAttribute('height',h*1.8);}
    if(widthChanged||x!==raster.x){raster.x=x;raster.image.setAttribute('x',x-w*.4);}
    if(heightChanged||y!==raster.y){raster.y=y;raster.image.setAttribute('y',y-h*.4);}
  }
}

// Mail can rebuild the graph before starting physics. Carry only loaded
// images whose machine, color and complete membership survived the rebuild.
function carryCloudRasters(previous,next){
  if(!previous?.clouds?.length||previous.clouds.length!==next.clouds.length)return;
  const oldByMachine=new Map(previous.clouds.map(cloud=>[cloud.machineId,cloud]));
  if(next.clouds.some(cloud=>!oldByMachine.has(cloud.machineId)))return;
  next.minCloudRasterDensity=previous.minCloudRasterDensity;
  for(const cloud of next.clouds){
    const old=oldByMachine.get(cloud.machineId);
    if(old.color!==cloud.color||old.members.size!==cloud.members.size||
       [...old.members].some(name=>!cloud.members.has(name)))continue;
    for(const name of ['veil','core']){
      const raster=old[name].cloudRaster;
      if(!raster?.ready)continue;
      delete old[name].cloudRaster;
      const shape=cloud[name];
      shape.cloudRaster=raster;
      shape.setAttribute('display','none');
      shape.parentNode.insertBefore(raster.image,shape.nextSibling);
    }
  }
}

function cloudRasterSource(shape,gradient,{w,h,r},pixelW,pixelH,needed){
  const art=svgEl('svg',{xmlns:SVGNS,width:pixelW,height:pixelH,
    viewBox:`${-w*.4} ${-h*.4} ${w*1.8} ${h*1.8}`,preserveAspectRatio:'none'});
  const defs=svgEl('defs');
  const fill=gradient.cloneNode(true);
  fill.id='gradient';
  defs.append(fill,cloudBlur('blur'));
  const geometry=shape.localName==='ellipse'?{cx:w/2,cy:h/2,rx:w/2,ry:h/2}
    :{x:0,y:0,width:w,height:h,rx:r,ry:r};
  art.append(defs,svgEl(shape.localName,{...geometry,fill:'url(#gradient)',filter:'url(#blur)'}));

  const vector=new root.Image();
  vector.src='data:image/svg+xml;charset=utf-8,'+encodeURIComponent(new XMLSerializer().serializeToString(art));
  return vector.decode().then(async()=>{
    // Canvas readback can block the main thread even with asynchronous encoding.
    const frame=cloudRasterFrame=cloudRasterFrame.then(()=>
      needed()?new Promise(resolve=>root.requestAnimationFrame(resolve)):null);
    if(await frame===null||!needed())return undefined;
    const canvas=document.createElement('canvas');
    canvas.width=pixelW;canvas.height=pixelH;
    canvas.getContext('2d').drawImage(vector,0,0,pixelW,pixelH);
    const blob=await new Promise(resolve=>canvas.toBlob(resolve));
    if(!blob)return null;
    return new Promise(resolve=>{
      const reader=new root.FileReader();
      reader.onloadend=()=>resolve(reader.result);
      reader.readAsDataURL(blob);
    });
  }).catch(()=>null);
}

// Use the exact two SVG paints as image sources, leaving opacity and stacking
// to the live CSS. A settled paint replaces any stretched image.
function rasterizeClouds(gEls,zoom){
  if(!gEls?.clouds?.length||document.hidden)return;
  const dpr=root.devicePixelRatio||1;
  const displayScale=zoom*dpr;
  const minDensity=gEls.minCloudRasterDensity=displayScale*CLOUD_MIN_RASTER_DENSITY;
  let scale=displayScale;
  // The clouds are already blurred. Keep denser textures as their projected
  // size grows, while leaving the SVG display size and filter bounds alone.
  if(dpr>=2){
    if(scale<=1.2)scale*=.5;
    else if(scale<=1.6)scale*=.625;
    else if(scale<=2)scale*=.75;
  }
  for(const cloud of gEls.clouds){
    if(cloud.grp.getAttribute('display')==='none')continue;
    for(const [shape,gradient] of [[cloud.veil,cloud.veilGradient],[cloud.core,cloud.coreGradient]]){
      if(!shape.isConnected)continue;
      const box=cloudBox(shape);
      const {w,h,r}=box;
      let pixelW=Math.ceil(w*1.8*scale),pixelH=Math.ceil(h*1.8*scale);
      const area=pixelW*pixelH;
      if(!(pixelW>0&&pixelH>0&&Number.isFinite(area))){
        discardCloudRaster(shape);
        continue;
      }
      // Fit large clouds inside the texture budget while keeping their SVG bounds.
      if(Math.max(pixelW,pixelH)>4096||area>2e6){
        const cappedScale=Math.min(scale,4096/(Math.max(w,h)*1.8),Math.sqrt(2e6/(w*h))/1.8);
        pixelW=Math.max(1,Math.floor(w*1.8*cappedScale));
        pixelH=Math.max(1,Math.floor(h*1.8*cappedScale));
      }
      const density=Math.min(pixelW/(w*1.8),pixelH/(h*1.8));
      if(density<minDensity){
        discardCloudRaster(shape);
        continue;
      }
      const key=[shape.localName,cloud.color,w,h,r,pixelW,pixelH].join(',');
      if(shape.cloudRaster?.key===key)continue;
      discardCloudRaster(shape);
      const raster=shape.cloudRaster={key,w,h,r,density};
      const current=()=>shape.cloudRaster===raster&&shape.isConnected;
      if(!cloudRasters.has(key)){
        if(cloudRasters.size>=24)cloudRasters.delete(cloudRasters.keys().next().value);
        const waiters=new Set();
        const promise=cloudRasterSource(shape,gradient,box,pixelW,pixelH,()=>[...waiters].some(active=>active()));
        cloudRasters.set(key,{promise,waiters});
      }
      const {promise,waiters}=cloudRasters.get(key);
      waiters.add(current);
      promise.then(source=>{
        waiters.delete(current);
        if(source===undefined){
          if(cloudRasters.get(key)?.promise===promise)cloudRasters.delete(key);
          if(shape.cloudRaster===raster)delete shape.cloudRaster;
        }
        if(!source||!current())return;
        const image=svgEl('image',{class:shape.getAttribute('class'),width:w*1.8,height:h*1.8,
          preserveAspectRatio:'none',display:'none'});
        raster.image=image;
        positionCloudRaster(shape);
        image.addEventListener('load',()=>{
          if(shape.cloudRaster!==raster)return;
          raster.ready=true;
          shape.setAttribute('display','none');
          image.removeAttribute('display');
        },{once:true});
        shape.parentNode.insertBefore(image,shape.nextSibling);
        image.setAttribute('href',source);
      });
    }
  }
}

function buildElements(gsvg,gmap,gedges,gspawn,options){
  const LWMUL=options.widthMultiplier;
  [...gsvg.querySelectorAll('.edge,.edge-hit,.edge-count,.node,.node-roles-layer,.node-labels-layer,.peer-clouds-layer,[data-peer-cloud-def="1"]')].forEach(n=>n.remove());
  const gEls={node:new Map(),edge:[],badge:[],clouds:[]};
  const machines=collectMachines(gmap);
  if(machines.length>0){
    const membersByMachine=new Map(machines.map(m=>[m.id,new Set()]));
    for(const [name,g] of gmap)membersByMachine.get(String(g?.machineId))?.add(name);
    let defsEl=(gsvg.querySelector&&gsvg.querySelector('defs'))||
      [...(gsvg.children||[])].find(c=>(c.tagName||c.tag||'').toLowerCase()==='defs')||null;
    if(!defsEl){
      defsEl=svgEl('defs',{'data-peer-cloud-def':'1'});
      if(gsvg.firstChild&&gsvg.insertBefore)gsvg.insertBefore(defsEl,gsvg.firstChild);
      else gsvg.appendChild(defsEl);
    }
    defsEl.appendChild(cloudBlur('peer-cloud-blur'));
    const layer=svgEl('g',{class:'peer-clouds-layer'});
    if(defsEl.nextSibling&&gsvg.insertBefore)gsvg.insertBefore(layer,defsEl.nextSibling);
    else gsvg.appendChild(layer);
    machines.forEach((m,idx)=>{
      const tone=resolveToneToken(m.tone_token||m.tone,m.isLocal);
      const color=resolveMachineColor(m.color,tone,m.isLocal);
      const rgb=hexToRgbString(color)||PEER_TONE_RGB[tone];
      const veilGradId=`peer-cloud-veil-${idx}`;
      const coreGradId=`peer-cloud-core-${idx}`;
      const vg=svgEl('radialGradient',{id:veilGradId,cx:'50%',cy:'50%',r:'50%','data-peer-cloud-def':'1'});
      for(const[offset,opacity]of[['0%',.40],['48%',.17],['78%',.05],['100%',0]])
        vg.appendChild(svgEl('stop',{offset,'stop-color':`rgb(${rgb})`,'stop-opacity':opacity}));
      defsEl.appendChild(vg);
      const cg=svgEl('radialGradient',{id:coreGradId,cx:'50%',cy:'50%',r:'50%','data-peer-cloud-def':'1'});
      for(const[offset,opacity]of[['0%',.28],['62%',.10],['100%',0]])
        cg.appendChild(svgEl('stop',{offset,'stop-color':`rgb(${rgb})`,'stop-opacity':opacity}));
      defsEl.appendChild(cg);
      const grpAttrs={class:`peer-cloud tone-${tone}`,'data-machine-id':m.id,'data-tone':tone,'data-color':color,'data-glyph-id':m.glyph_id};
      if(m.customColor)grpAttrs['data-custom-color']='1';
      const grp=svgEl('g',grpAttrs);
      if(grp.style){
        grp.style.setProperty('--cloud-rgb',rgb);
        grp.style.setProperty('--cloud-ink',color);
        grp.style.setProperty('--cloud-color',color);
      }
      const veil=svgEl('ellipse',{class:'peer-cloud-veil',fill:`url(#${veilGradId})`,filter:'url(#peer-cloud-blur)'});
      const core=svgEl('rect',{class:'peer-cloud-core',fill:`url(#${coreGradId})`,filter:'url(#peer-cloud-blur)'});
      const labelGrp=svgEl('g',{class:'peer-cloud-label'});
      const pill=svgEl('rect',{class:'peer-cloud-pill',height:'18',rx:'9',ry:'9',stroke:color});
      const labelText=m.name;
      let shape=null,emojiEl=null;
      labelGrp.appendChild(pill);
      if(m.isEmoji){
        emojiEl=svgEl('text',{class:'peer-cloud-emoji','text-anchor':'middle','dominant-baseline':'central',style:`font-family:${EMOJI_FONT_STACK};font-size:11px`});
        emojiEl.textContent=m.emoji||m.glyph;
        labelGrp.appendChild(emojiEl);
      }
      const text=svgEl('text',{class:'peer-cloud-text','text-anchor':'start','dominant-baseline':'central',fill:color});
      text.textContent=m.name;
      labelGrp.appendChild(text);
      grp.appendChild(veil);
      grp.appendChild(core);
      grp.appendChild(labelGrp);
      layer.appendChild(grp);
      gEls.clouds.push({
        machineId:m.id,name:m.name,glyph:m.glyph,glyph_id:m.glyph_id,emoji:m.emoji,
        color,tone,tone_token:tone,isEmoji:m.isEmoji,members:membersByMachine.get(m.id),
        grp,veil,core,veilGradient:vg,coreGradient:cg,labelGrp,pill,shape,emojiEl,text,labelText,isLocal:m.isLocal,
      });
    });
  }
  // kind 別 (to/cc/bcc) かつ方向別 (A→B / B→A) に分かれて来る gedges を
  // pair 単位 (向き非依存) で合計し、各 pair に 1 個だけバッジを出す。
  // /api/edge-messages も双方向集計なので、これで drawer の count と一致する。
  const pairTotal=mailTotals(gedges);
  const mk=(e,cls,mid)=>{
    // hit-line: 透明・太め・先に append（z-order で可視 line の下に置く）
    const hit=svgEl('line',{class:'edge-hit'});
    hit.dataset.s=e.source; hit.dataset.t=e.target;
    hit.dataset.kind=cls.includes('spawn')?'spawn':'comm';
    if(options.onEdgeClick)hit.addEventListener('click',options.onEdgeClick);
    gsvg.appendChild(hit);
    const attrs={class:cls};
    if(mid)attrs['marker-end']=`url(#${mid})`;   // 通信のみ矢印
    const ln=svgEl('line',attrs);
    if(cls==='edge')ln.setAttribute('stroke-width',mailStroke(e.count,LWMUL));
    gsvg.appendChild(ln);
    gEls.edge.push({ln,hit,s:e.source,t:e.target,cls});
  };
  gedges.forEach(e=>mk(e,'edge','mk-c'));        // 通信: シアン+矢印
  gspawn.forEach(e=>mk(e,'edge spawn',null));    // 親子: 破線・矢印なし
  // 通信 edge の中点に件数バッジを 1 pair 1 個だけ出す（向き非依存）
  const badgeSeen=new Set();
  for(const e of gedges){
    const k=mailPairKey(e.source,e.target);
    if(badgeSeen.has(k))continue;
    badgeSeen.add(k);
    const total=pairTotal.get(k);
    if(!total)continue;
    const tx=svgEl('text',{class:'edge-count'});
    tx.textContent=total;
    gsvg.appendChild(tx);
    gEls.badge.push({tx,s:e.source,t:e.target});
  }
  // 系統(role): 親=spawn.source / 子=spawn.target / 両方=中間
  const PAR=new Set(gspawn.map(s=>s.source));
  const CHI=new Set(gspawn.map(s=>s.target));
  const runGrps=[];   // 稼働中ノードは最後に再appendして前面化（CK P2）
  // 介入待ち (?/!) はさらにその上へ。SVG に z-index は無く描画順=DOM順なので、
  // 後から描かれた隣接ノードの ctx-arc-glow やラベルが人間を呼ぶ合図を覆い隠す
  // 事故が実在した（Swift-Noether の `!` が Quiet-Franklin に塗り潰され、
  // 「昔は出ていたのに消えた」ように見えていた）。レイアウトは force-directed で
  // 毎回変わるため、この事故は再現したりしなかったりして目視検査をすり抜ける。
  const attnGrps=[];
  gEls.roles=svgEl('g',{class:'node-roles-layer','pointer-events':'none','aria-hidden':'true'});
  for(const[name,g]of gmap){
    g.role=PAR.has(name)&&CHI.has(name)?'both':
      PAR.has(name)?'parent':CHI.has(name)?'child':'none';
    const st=g.retired?'retired':(g.state||(g.running?'run':g.present?'finished':'gone'));
    labelBounds(name,g,1);
    const grp=options.render(name,g);
    if(st==='run'){
      runGrps.push(grp);
      if(g.actState==='ask'||g.actState==='question')attnGrps.push(grp);
    }
    for(const [event,callback] of Object.entries(options.events||{}))
      grp.addEventListener(event,ev=>callback(ev,name));
    gsvg.appendChild(grp);
    gEls.node.set(name,{grp,machineId:g.machineId});
  }
  // 稼働中ノードを最後に再append＝最前面（密グラフで埋もれない CK P2）
  runGrps.forEach(el=>gsvg.appendChild(el));
  // Names used to live inside each node group, so a later group's medallion
  // covered them; in a dense mini map that clipped the label in half. Lift the
  // text-bearing children into one layer above every medallion instead.
  let labelLayer=null;
  const pendingLabels=svgEl('g',{class:'node-labels-layer'});
  for(const [name,o] of gEls.node){
    const box=detachNodeLabels(o.grp,pendingLabels,name);
    if(!box)continue;
    if(!labelLayer){
      // Appended only when there is text to lift: no empty layer otherwise.
      labelLayer=pendingLabels;
      gsvg.appendChild(labelLayer);
    }
    o.lbl=box;
  }
  gEls.labelLayer=labelLayer;
  // 人間を呼ぶ合図は常に最前面。どんな配置でも ?/! が隠れないことを保証する。
  attnGrps.forEach(el=>{
    el.__orreryAttention=true;
    gsvg.appendChild(el);
  });
  return gEls;
}

// Repulsion has an exact finite radius (300). Reuse a sorted neighborhood
// per occupied cell, preserving the original (i,j) accumulation order.
// Small/dense graphs use the original scan rather than pay indexing overhead.
function repulsionNeighborhoods(arr){
  const n=arr.length;
  if(n<1024||n>0xffffffff/9)return null;
  const cells=new Map(),membership=[];
  // Pack two bounded signed cell coordinates into an exact integer key.
  // Leave room for adjacent-cell lookups; out-of-range inputs use the scan.
  const stride=2**26,bound=2**25-1;
  const key=(col,row)=>col*stride+row;
  for(let i=0;i<n;i++){
    const {x,y}=arr[i];
    // A power-of-two cell size avoids rounding at grid boundaries.
    const col=Math.floor(x/512),row=Math.floor(y/512);
    if(!Number.isSafeInteger(col)||!Number.isSafeInteger(row)||
       Math.abs(col)>=bound||Math.abs(row)>=bound)return null;
    const id=key(col,row);
    let cell=cells.get(id);
    if(!cell){cell={col,row,count:0};cells.set(id,cell);}
    if(++cell.count>n/2)return null;
    membership.push(cell);
  }
  let visits=0,total=0;
  for(const cell of cells.values()){
    cell.near=[];
    let count=0;
    for(let dy=-1;dy<=1;dy++)for(let dx=-1;dx<=1;dx++){
      const other=cells.get(key(cell.col+dx,cell.row+dy));
      if(other){cell.near.push(other);count+=other.count;}
    }
    visits+=cell.count*count;
    // Avoid expensive traversal when much of the graph is nearby.
    if(visits>n*n/4)return null;
    cell.start=cell.end=total;
    total+=count;
  }
  // Each node belongs to at most nine neighborhoods. Fill one compact index
  // buffer in input order: no per-cell sort or per-node candidate allocation.
  const indices=new Uint32Array(total);
  for(let i=0;i<n;i++){
    for(const cell of membership[i].near)indices[cell.end++]=i;
  }
  return {membership,indices};
}

function framePush(pos,lo,hi,band,frame){
  if(!Number.isFinite(pos))return 0;
  let f=0;
  if(pos<lo){
    f+=Math.min(6,frame*(4.2+5.0*Math.min(1,(lo-pos)/band)));
  }else if(pos<lo+band){
    const u=(lo+band-pos)/band;
    f+=Math.min(4.5,frame*4.2*u*(0.3+0.7*u));
  }
  if(pos>hi){
    f-=Math.min(6,frame*(4.2+5.0*Math.min(1,(pos-hi)/band)));
  }else if(pos>hi-band){
    const u=(pos-(hi-band))/band;
    f-=Math.min(4.5,frame*4.2*u*(0.3+0.7*u));
  }
  return f;
}

function step(gmap,gedges,gspawn,dims,params,simCool=1){
  const {w,h}=dims;
  const {L,KR,GR,KS}=params;
  const FRAME=Number.isFinite(params?.FRAME)?params.FRAME:0;
  const MGAP=Number.isFinite(params.MGAP)?params.MGAP:defaults.MGAP;
  const MREPEL=Number.isFinite(params.MREPEL)?params.MREPEL:defaults.MREPEL;
  const MCOHESION=Number.isFinite(params.MCOHESION)?params.MCOHESION:defaults.MCOHESION;
  const XLEN=Number.isFinite(params.XLEN)?params.XLEN:defaults.XLEN;
  const XSPRING=Number.isFinite(params.XSPRING)?params.XSPRING:defaults.XSPRING;
  const useFrame=FRAME>0&&w>0&&h>0;
  const minX=useFrame?Math.min(76,w*0.20):76, maxX=w-minX;
  const minY=useFrame?Math.min(36,h*0.15):36, maxY=h-Math.min(66,h*0.20);
  const bandX=useFrame?Math.max(1,Math.min(120,w*0.22,(maxX-minX)*0.45)):1;
  const bandY=useFrame?Math.max(1,Math.min(110,h*0.22,(maxY-minY)*0.45)):1;
  const arr=[...gmap.values()];
  const SP=.026;   // spawn spring（調整対象外）。KR/KS/L/GR は可変グローバル
  const neighborhoods=repulsionNeighborhoods(arr);
  if(neighborhoods){
    for(let i=0;i<arr.length;i++){
      const a=arr[i];
      const cell=neighborhoods.membership[i],indices=neighborhoods.indices;
      for(let k=cell.start;k<cell.end;k++){
        const j=indices[k];
        if(j<=i)continue;
        const b=arr[j];
        let dx=a.x-b.x,dy=a.y-b.y,d2=dx*dx+dy*dy||1;
        if(d2<90000){
          const f=KR/d2, d=Math.sqrt(d2),
            ux=dx/d*f,uy=dy/d*f;
          if(!a.fixed){a.vx+=ux;a.vy+=uy;}
          if(!b.fixed){b.vx-=ux;b.vy-=uy;}
        }
      }
    }
  }else{
    for(let i=0;i<arr.length;i++){
      const a=arr[i];
      for(let j=i+1;j<arr.length;j++){
        const b=arr[j];
        let dx=a.x-b.x,dy=a.y-b.y,d2=dx*dx+dy*dy||1;
        if(d2<90000){
          const f=KR/d2, d=Math.sqrt(d2),
            ux=dx/d*f,uy=dy/d*f;
          if(!a.fixed){a.vx+=ux;a.vy+=uy;}
          if(!b.fixed){b.vx-=ux;b.vy-=uy;}
        }
      }
    }
  }
  const machines=collectMachines(gmap);
  let clusters=null;
  if(machines.length>1){
    clusters=new Map();
    const list=[];
    machines.forEach((m,idx)=>{
      const fx=machines.length===2?(idx===0?0.30:0.70):(0.25+0.50*(idx/(machines.length-1)));
      const st={id:m.id,anchor:{x:w*fx,y:h*0.5},sumX:0,sumY:0,minX:Infinity,maxX:-Infinity,minY:Infinity,maxY:-Infinity,count:0,cx:w*fx,cy:h*0.5,radius:72,rx:0,ry:0,nodes:[]};
      clusters.set(m.id,st);
      list.push(st);
    });
    for(const g of arr){
      if(!g||!g.machineId)continue;
      const st=clusters.get(String(g.machineId));
      if(!st)continue;
      st.sumX+=g.x;st.sumY+=g.y;st.count++;
      st.nodes.push(g);
      if(g.x<st.minX)st.minX=g.x;if(g.x>st.maxX)st.maxX=g.x;
      if(g.y<st.minY)st.minY=g.y;if(g.y>st.maxY)st.maxY=g.y;
    }
    for(const st of list){
      if(!st.count)continue;
      st.cx=st.sumX/st.count;st.cy=st.sumY/st.count;
      st.radius=Math.max(72,Math.hypot(st.maxX-st.minX,st.maxY-st.minY)*0.5+56);
    }
    for(let i=0;i<list.length;i++){
      const A=list[i];if(!A.count)continue;
      for(let j=i+1;j<list.length;j++){
        const B=list[j];if(!B.count)continue;
        let dx=A.cx-B.cx,dy=A.cy-B.cy,d=Math.hypot(dx,dy);
        const minDist=A.radius+B.radius+MGAP;
        if(d<minDist){
          if(d<40){dx=A.anchor.x-B.anchor.x||-1;dy=0;d=Math.abs(dx);}
          const push=Math.min(1.4,(minDist-d)*MREPEL);
          const ux=(dx/d)*push,uy=(dy/d)*push;
          A.rx+=ux;A.ry+=uy;B.rx-=ux;B.ry-=uy;
        }
      }
    }
    // Gentle elliptical intra-cloud separation keeps sibling 12-16 char labels
    // clear without inflating cloud radii or altering single-machine graphs.
    const minSepX=118;
    for(const st of list){
      const sn=st.nodes;
      if(sn.length<2||sn.length>256)continue;
      for(let i=0;i<sn.length;i++){
        const a=sn[i];
        for(let j=i+1;j<sn.length;j++){
          const b=sn[j];
          const dx=a.x-b.x,dy=a.y-b.y;
          // A long pair of names needs more horizontal room than the default.
          const pairSepX=(a._labelWidth&&b._labelWidth)
            ?Math.max(minSepX,(a._labelWidth+b._labelWidth)/2+8):minSepX;
          const minSepY=Math.max(56,a._labelHeight||0,b._labelHeight||0);
          const ex=dx/pairSepX,ey=dy/minSepY,e2=ex*ex+ey*ey;
          if(e2>=1)continue;
          const ed=Math.sqrt(e2);
          let gx=ex/pairSepX,gy=ey/minSepY,gm=Math.hypot(gx,gy);
          if(gm<1e-6){gx=1;gy=0;gm=1;}
          const push=Math.min(0.75,(1-ed)*1.5);
          const ux=(gx/gm)*push,uy=(gy/gm)*push;
          if(!a.fixed){a.vx+=ux;a.vy+=uy;}
          if(!b.fixed){b.vx-=ux;b.vy-=uy;}
        }
      }
    }
  }
  const spring=(s,t,k)=>{
    const a=gmap.get(s),b=gmap.get(t);if(!a||!b)return;
    const cross=clusters&&a.machineId&&b.machineId&&a.machineId!==b.machineId;
    const targetL=cross?L*XLEN:L;
    const effK=cross?k*XSPRING:k;
    let dx=b.x-a.x,dy=b.y-a.y,d=Math.hypot(dx,dy)||1,
      f=(d-targetL)*effK,ux=dx/d*f,uy=dy/d*f;
    if(!a.fixed){a.vx+=ux;a.vy+=uy;}
    if(!b.fixed){b.vx-=ux;b.vy-=uy;}
  };
  gedges.forEach(e=>spring(e.source,e.target,KS));
  gspawn.forEach(e=>spring(e.source,e.target,SP));
  let maxMove=0;
  for(const g of arr){
    if(g.fixed)continue;
    const ox=g.x,oy=g.y;
    const st=clusters&&g.machineId?clusters.get(String(g.machineId)):null;
    if(st){
      g.vx+=(st.cx-g.x)*GR*MCOHESION+(st.anchor.x-g.x)*GR*0.16+st.rx;
      g.vy+=(st.cy-g.y)*GR*MCOHESION+(st.anchor.y-g.y)*GR*0.10+st.ry;
    }else{
      g.vx+=(w/2-g.x)*GR*0.04;
      g.vy+=(h/2-g.y)*GR*0.04;
    }
    if(useFrame){
      g.vx+=framePush(g.x,minX,maxX,bandX,FRAME);
      g.vy+=framePush(g.y,minY,maxY,bandY,FRAME);
    }
    g.vx*=.86*simCool;g.vy*=.86*simCool;
    g.x+=Math.max(-18,Math.min(18,g.vx));
    g.y+=Math.max(-18,Math.min(18,g.vy));
    if(useFrame){
      // Relax hard clamp while an out-of-frame node smoothly returns inward.
      const loX=ox<minX?Math.min(ox,minX):minX;
      const hiX=ox>maxX?Math.max(ox,maxX):maxX;
      const loY=oy<minY?Math.min(oy,minY):minY;
      const hiY=oy>maxY?Math.max(oy,maxY):maxY;
      g.x=Math.max(loX,Math.min(hiX,g.x));
      g.y=Math.max(loY,Math.min(hiY,g.y));
    }else{
      // 名前＋role pill まで含めて viewport 内に残すための安全余白。
      g.x=Math.max(76,Math.min(w-76,g.x));
      g.y=Math.max(36,Math.min(h-66,g.y));
    }
    maxMove=Math.max(maxMove,Math.hypot(g.x-ox,g.y-oy));
  }
  return maxMove;
}

function setCloudAttribute(node,name,value){
  if(node.getAttribute(name)!==value)node.setAttribute(name,value);
}

// Keep the originals measurable in their node for the desktop and mobile
// fitters. SVG instances track truncation and font changes without copying text.
let roleId=0;
function syncRole(o,layer,transform){
  if(o.roleSource?.parentNode!==o.grp){
    o.role?.remove();
    o.role=null;
    const label=o.grp.querySelector?.('text.annot-lab');
    o.roleSource=label;
    if(label){
      const svg=o.grp.parentNode;
      if(!layer.parentNode&&svg)svg.insertBefore(layer,svg.querySelector(':scope > .node'));
      o.roleState=null;
      o.role=svgEl('g',{class:'node'});
      for(const el of [o.grp.querySelector('.annot-pill'),label]){
        if(!el)continue;
        el.id='orrery-role-'+(++roleId);
        el.style.transition='none';
        el.style.opacity='var(--role-instance,0)';
        o.role.appendChild(svgEl('use',{href:'#'+el.id,class:el.getAttribute('class'),style:'--role-instance:1'}));
      }
      layer.appendChild(o.role);
    }
  }
  if(o.role){
    // Never copy selection/interaction classes onto a non-interactive layer.
    const state=o.grp.getAttribute('class');
    if(o.roleState!==state){
      o.roleState=state;
      const flags=state.split(/\s+/).filter(c=>['finished','gone','retired','hl','has-mail-arrival'].includes(c));
      o.role.setAttribute('class',['node',...flags].join(' '));
    }
    if(o.role.getAttribute('transform')!==transform)o.role.setAttribute('transform',transform);
  }
}

function paint(gmap,gEls,NSIZE=13,stretchClouds=false){
  for(const o of gEls.edge){
    const a=gmap.get(o.s),b=gmap.get(o.t);if(!a||!b)continue;
    o.ln.setAttribute('x1',a.x);o.ln.setAttribute('y1',a.y);
    o.ln.setAttribute('x2',b.x);o.ln.setAttribute('y2',b.y);
    if(o.hit){
      o.hit.setAttribute('x1',a.x);o.hit.setAttribute('y1',a.y);
      o.hit.setAttribute('x2',b.x);o.hit.setAttribute('y2',b.y);
    }
  }
  for(const o of gEls.badge||[]){
    const a=gmap.get(o.s),b=gmap.get(o.t);if(!a||!b)continue;
    o.tx.setAttribute('x',(a.x+b.x)/2);
    o.tx.setAttribute('y',(a.y+b.y)/2);
  }
  const nsc=NSIZE/NR;   // ノード一括拡縮（リング/バッジ/ラベルごと <g> 全体に適用）
  let changedMachines;
  for(const[nm,o]of gEls.node){
    const g=gmap.get(nm);
    if(stretchClouds&&g?.machineId!==o.machineId){
      changedMachines??=new Set();
      changedMachines.add(String(o.machineId)).add(String(g?.machineId));
    }
    if(!g)continue;
    labelBounds(nm,g,nsc);
    const transform=`translate(${g.x.toFixed(1)} ${g.y.toFixed(1)})`
      +(nsc!==1?` scale(${nsc.toFixed(3)})`:'');
    o.grp.setAttribute('transform',transform);
    if(gEls.roles&&g._labelMetrics.role)syncRole(o,gEls.roles,transform);
    else if(o.role){o.role.remove();o.role=null;o.roleSource=null;}
    if(gEls.labelLayer){
      // Mobile replaces a node group in place when metadata changes; that new
      // group brings its label children back inside the medallion. Re-lift
      // them (and drop the previous wrapper) before positioning the label.
      syncNodeLabel(o,gEls.labelLayer,nm);
      if(o.lbl){
        const cls=o.grp.getAttribute('class')||'node';
        if(o.lbl.getAttribute('class')!==cls)o.lbl.setAttribute('class',cls);
        o.lbl.setAttribute('transform',transform);
      }
    }
  }
  if(gEls.labelLayer)raiseLabelLayer(gEls.labelLayer);
  if(gEls.clouds&&gEls.clouds.length){
    const byMachine=new Map();
    for(const g of gmap.values()){
      if(!g||!g.machineId)continue;
      const id=String(g.machineId);
      let list=byMachine.get(id);
      if(!list){list=[];byMachine.set(id,list);}
      list.push(g);
    }
    const padCoreX=Math.max(58,52*nsc), padCoreY=Math.max(54,48*nsc);
    const labelGap=Math.max(46,38*nsc)+14;
    const sameMachineCount=byMachine.size===gEls.clouds.length;
    for(const cl of gEls.clouds){
      const list=byMachine.get(cl.machineId);
      const stretch=stretchClouds&&sameMachineCount&&list?.length===cl.members.size&&!changedMachines?.has(cl.machineId);
      if(stretchClouds&&!stretch){
        discardCloudRaster(cl.veil);
        discardCloudRaster(cl.core);
      }
      if(!list||!list.length){
        setCloudAttribute(cl.grp,'display','none');
        continue;
      }
      if(cl.grp.getAttribute('display')){
        if(cl.grp.removeAttribute)cl.grp.removeAttribute('display');
        else cl.grp.setAttribute('display','');
      }
      let minX=Infinity,maxX=-Infinity,minY=Infinity,maxY=-Infinity;
      for(const g of list){
        if(g.x<minX)minX=g.x; if(g.x>maxX)maxX=g.x;
        if(g.y<minY)minY=g.y; if(g.y>maxY)maxY=g.y;
      }
      const cx=(minX+maxX)/2, cy=(minY+maxY)/2;
      const hw=(maxX-minX)/2, hh=(maxY-minY)/2;
      const coreW=(hw+padCoreX)*2, coreH=(hh+padCoreY)*2;
      const coreR=Math.min(coreW,coreH)*0.48;
      setCloudAttribute(cl.veil,'cx',cx.toFixed(1));
      setCloudAttribute(cl.veil,'cy',cy.toFixed(1));
      setCloudAttribute(cl.veil,'rx',(hw+padCoreX+44).toFixed(1));
      setCloudAttribute(cl.veil,'ry',(hh+padCoreY+38).toFixed(1));
      setCloudAttribute(cl.core,'x',(cx-coreW/2).toFixed(1));
      setCloudAttribute(cl.core,'y',(cy-coreH/2).toFixed(1));
      setCloudAttribute(cl.core,'width',coreW.toFixed(1));
      setCloudAttribute(cl.core,'height',coreH.toFixed(1));
      setCloudAttribute(cl.core,'rx',coreR.toFixed(1));
      setCloudAttribute(cl.core,'ry',coreR.toFixed(1));
      positionCloudRaster(cl.veil,stretch,gEls.minCloudRasterDensity);
      positionCloudRaster(cl.core,stretch,gEls.minCloudRasterDensity);
      // getBBox forces layout. The label is fixed text in a fixed style, so
      // measure it once and again only when that text or the font changes.
      const labelText=cl.text.textContent||'';
      const fontStatus=typeof document!=='undefined'&&document.fonts?document.fonts.status:'';
      const widthKey=labelText+'|'+(cl.text.getAttribute('class')||'')+'|'+fontStatus;
      let tw=cl._widthKey===widthKey&&cl._width>0?cl._width:0;
      if(!(tw>0)){
       try{if(cl.text.getBBox)tw=cl.text.getBBox().width;}catch(_){tw=0;}
       if(tw>0){cl._width=tw;cl._widthKey=widthKey;}
      }
      if(!(tw>0))tw=String(cl.name||labelText||'').length*6.2;
      const glyphW=cl.isEmoji?12:0,gap=cl.isEmoji?4:0,padX=8;
      const contentW=glyphW+gap+tw;
      const pw=Math.max(46,contentW+padX*2), ph=18;
      const leftX=-contentW/2,glyphX=leftX+glyphW/2,textX=leftX+glyphW+gap;
      setCloudAttribute(cl.pill,'x',(-pw/2).toFixed(1));
      setCloudAttribute(cl.pill,'y',(-ph/2).toFixed(1));
      setCloudAttribute(cl.pill,'width',pw.toFixed(1));
      setCloudAttribute(cl.pill,'height',String(ph));
      if(cl.emojiEl){
        setCloudAttribute(cl.emojiEl,'x',glyphX.toFixed(1));
        setCloudAttribute(cl.emojiEl,'y','0');
      }
      if(cl.shape){
        setCloudAttribute(cl.shape,'transform',`translate(${glyphX.toFixed(1)} 0)`);
      }
      setCloudAttribute(cl.text,'x',textX.toFixed(1));
      setCloudAttribute(cl.text,'y','0');
      setCloudAttribute(cl.labelGrp,'transform',`translate(${cx.toFixed(1)} ${(minY-labelGap).toFixed(1)})`);
    }
  }
}

// Resolve portrait collisions after the spring step. A local grid limits
// comparisons to the adjacent cells, and each pass uses the new positions.
//
// A node is a medallion plus a name (and sometimes a role pill) below it, so
// separating by the portrait radius alone still overlaps the labels. When the
// caller has labeled the nodes, require a box wide enough for both names (and
// role pills) and tall enough that one medallion cannot cover the other's label.
function separateNodes(gmap,spacing,passes=6){
  const nodes=[...gmap.values()];
  const labeled=nodes.some(node=>Number.isFinite(node._labelWidth));
  const cellSize=labeled?Math.max(spacing,...nodes.map(node=>Math.max(node._labelWidth||0,node._labelHeight||0)))+8:spacing;
  const limit=spacing*spacing;
  let maxMove=0;
  for(let pass=0;pass<passes;pass++){
    const cells=new Map();
    let moved=false;
    for(const node of nodes){
      const column=Math.floor(node.x/cellSize),row=Math.floor(node.y/cellSize);
      for(let y=row-1;y<=row+1;y++)for(let x=column-1;x<=column+1;x++){
        for(const other of cells.get(x+','+y)||[]){
          if(node.fixed&&other.fixed)continue;
          let dx=node.x-other.x,dy=node.y-other.y;
          if(!dx&&!dy)dx=1;
          const free=(!node.fixed?1:0)+(!other.fixed?1:0);
          let sx=0,sy=0,shift=0;
          if(labeled){
            const rx=Math.max(spacing,((node._labelWidth||0)+(other._labelWidth||0))/2+8);
            // Tall enough that a medallion cannot sit on the neighbour's label,
            // which starts at NR+16 and can carry a role pill below that.
            const ry=Math.max(spacing,54,node._labelHeight||0,other._labelHeight||0);
            const needX=rx-Math.abs(dx),needY=ry-Math.abs(dy);
            if(needX<=0||needY<=0)continue;
            if(needX<needY){
              shift=Math.min(6,needX/free);
              sx=shift*(dx?Math.sign(dx):1);
            }else{
              shift=Math.min(6,needY/free);
              sy=shift*(dy?Math.sign(dy):1);
            }
          }else{
            const squared=dx*dx+dy*dy;
            if(squared>=limit-.01)continue;
            const distance=Math.sqrt(squared);
            shift=(spacing-distance)/free;
            sx=shift*dx/(distance||1);sy=shift*dy/(distance||1);
          }
          if(!node.fixed){node.x+=sx;node.y+=sy;}
          if(!other.fixed){other.x-=sx;other.y-=sy;}
          maxMove=Math.max(maxMove,shift);
          moved=true;
        }
      }
      const key=Math.floor(node.x/cellSize)+','+Math.floor(node.y/cellSize);
      if(!cells.has(key))cells.set(key,[]);
      cells.get(key).push(node);
    }
    if(!moved)break;
  }
  return maxMove;
}

function fit(gmap,dims,{minK=0.3,maxK=2,pad=64,insetX=0,insetY=0,insetTop,insetBottom,nsize,clouds}={}){
  const K_MIN=minK,FIT_K_MAX=maxK,FIT_PAD=pad;
  const arr=[...gmap.values()];
  if(!arr.length)return;
  let x0=Infinity,y0=Infinity,x1=-Infinity,y1=-Infinity,hasClouds=false;
  const byMachine=new Map();
  for(const g of arr){
    if(g.x<x0)x0=g.x; if(g.x>x1)x1=g.x;
    if(g.y<y0)y0=g.y; if(g.y>y1)y1=g.y;
    if(g.machineId){
      hasClouds=true;
      const id=String(g.machineId);
      let box=byMachine.get(id);
      if(!box){box={minX:g.x,maxX:g.x,minY:g.y,maxY:g.y,name:String(g.machineName||id)};byMachine.set(id,box);}
      else{
        if(g.x<box.minX)box.minX=g.x; if(g.x>box.maxX)box.maxX=g.x;
        if(g.y<box.minY)box.minY=g.y; if(g.y>box.maxY)box.maxY=g.y;
      }
    }
  }
  const padX=hasClouds?Math.max(FIT_PAD,110):FIT_PAD;
  const padY=hasClouds?Math.max(FIT_PAD,98):FIT_PAD;
  x0-=padX;y0-=padY;x1+=padX;y1+=padY;
  if(hasClouds){
    const nsc=(Number.isFinite(nsize)&&nsize>0?nsize:defaults.NSIZE)/NR;
    const labelGap=Math.max(46,38*nsc)+14;
    const cloudById=new Map();
    if(Array.isArray(clouds)){
      for(const cl of clouds)if(cl&&cl.machineId)cloudById.set(String(cl.machineId),cl);
    }
    for(const[id,box]of byMachine){
      const cl=cloudById.get(id);
      const pillTop=box.minY-labelGap-12;
      if(pillTop<y0)y0=pillTop;
      const cx=(box.minX+box.maxX)/2;
      let pw=0;
      if(cl&&cl.pill&&cl.pill.getAttribute){
        const rawW=parseFloat(cl.pill.getAttribute('width'));
        if(Number.isFinite(rawW)&&rawW>0)pw=rawW;
      }
      if(!(pw>0))pw=Math.max(46,16+String(cl?.name||box.name||'').length*6.2+16);
      const halfPill=pw/2+12;
      if(cx-halfPill<x0)x0=cx-halfPill;
      if(cx+halfPill>x1)x1=cx+halfPill;
    }
  }
  const topPad=Number.isFinite(insetTop)?insetTop:insetY;
  const botPad=Number.isFinite(insetBottom)?insetBottom:insetY;
  const {w,h}=dims;
  const bw=Math.max(1,x1-x0), bh=Math.max(1,y1-y0);
  const k=Math.max(K_MIN,Math.min(FIT_K_MAX,Math.min(Math.max(1,w-2*insetX)/bw,Math.max(1,h-topPad-botPad)/bh)));
  // bbox 中心を画面中心に置く
  return {k,vx:(x0+x1)/2-w/(2*k),vy:(y0+y1)/2-(h+topPad-botPad)/(2*k)};
}

function isAgentLive(agent){
  if(!agent||typeof agent!=='object'||agent.retired===true)return false;
  if(agent.running===true)return true;
  if(agent.running===false)return false;
  return agent.working===true||agent.state==='run'||agent.category==='agent';
}

function isAgentWorking(agent){
  if(!isAgentLive(agent))return false;
  const act=agent.act_disp??agent.act_state??agent.actState??'';
  return act==='work'||agent.working===true||(agent.state==='run'&&act==='work');
}

function summarizeAgentCounts(localAgents,peerSnapshot){
  const localList=Array.isArray(localAgents)?localAgents:[];
  const snap=peerSnapshot&&typeof peerSnapshot==='object'?peerSnapshot:null;
  const rawMachines=snap&&snap.configured===true&&Array.isArray(snap.machines)?snap.machines:[];
  const canMulti=rawMachines.length>1;
  const localMachines=rawMachines.filter(m=>m&&m.isLocal===true);
  const remoteMachines=canMulti?rawMachines.filter(m=>m&&m.isLocal!==true&&m.shareable!==false):[];
  const remoteSlugs=new Set();
  for(const m of remoteMachines){
    const slug=String(m.slug||m.name||m.id||'').toLowerCase();
    if(slug)remoteSlugs.add(slug);
  }
  const localByLower=new Map();
  for(const a of localList){
    if(!a||typeof a!=='object'||!a.name)continue;
    if(a.isRemote===true||a.isLocal===false)continue;
    const rawName=String(a.name);
    if(canMulti){
      const at=rawName.lastIndexOf('@');
      if(at>0&&at<rawName.length-1&&remoteSlugs.has(rawName.slice(at+1).toLowerCase()))continue;
    }
    const key=rawName.toLowerCase();
    const prev=localByLower.get(key);
    if(!prev||(!isAgentLive(prev)&&isAgentLive(a)))localByLower.set(key,a);
  }
  const makeGroup=(rawMachine,isLocal)=>{
    const ms=resolveMachineStyle(rawMachine,isLocal);
    const slug=String(rawMachine?.slug||rawMachine?.name||rawMachine?.id||(isLocal?'local':'')).toLowerCase();
    return {
      machineId:String(rawMachine?.id||rawMachine?.machineId||(isLocal?'local':slug)),
      machineName:String(rawMachine?.name||rawMachine?.machineName||rawMachine?.id||(isLocal?'local':slug)),
      slug,
      glyph:ms.glyph,
      emoji:ms.emoji,
      color:ms.color,
      tone_token:ms.tone_token,
      isLocal:Boolean(isLocal),
      working:0,
      waiting:0,
      agents:[],
    };
  };
  const localGroup=makeGroup(localMachines[0]||null,true);
  for(const a of localByLower.values()){
    if(!isAgentLive(a))continue;
    const working=isAgentWorking(a);
    const waiting=!working;
    if(working)localGroup.working++;
    else localGroup.waiting++;
    localGroup.agents.push({
      ...a,
      displayName:a.displayName||a.name,
      isRemote:false,
      machineId:localGroup.machineId,
      machineName:localGroup.machineName,
      machineSlug:localGroup.slug,
      working,
      waiting,
    });
  }
  const groups=[localGroup];
  if(remoteMachines.length>0){
    const remoteById=new Map(),remoteBySlug=new Map(),remoteSeenByMachine=new Map();
    for(const m of remoteMachines){
      const grp=makeGroup(m,false);
      // Count the last observation without putting stale agents in the target menus.
      const last=m.connection?.last_counts;
      if(last&&m.connection.state==='connected'&&m.connection.directory_stale){
        grp.working=last.working;
        grp.waiting=last.waiting;
      }
      groups.push(grp);
      if(m.id)remoteById.set(m.id,grp);
      if(grp.slug)remoteBySlug.set(grp.slug,grp);
      remoteSeenByMachine.set(grp,new Set());
    }
    const peerAgents=Array.isArray(snap.agents)?snap.agents:[];
    for(const a of peerAgents){
      if(!a||typeof a!=='object'||!a.name||a.isLocal!==false||a.shareable===false||!isAgentLive(a))continue;
      const grp=remoteById.get(a.machine_id)||
        remoteBySlug.get(String(a.machine_slug||a.peer_id||'').toLowerCase());
      if(!grp)continue;
      const seen=remoteSeenByMachine.get(grp);
      const lowerName=String(a.name).toLowerCase();
      if(seen.has(lowerName))continue;
      seen.add(lowerName);
      const working=isAgentWorking(a);
      const waiting=!working;
      if(working)grp.working++;
      else grp.waiting++;
      const qual=a.qualified_name||`${a.name}@${grp.slug}`;
      grp.agents.push({
        ...a,
        name:qual,
        baseName:a.name,
        displayName:a.displayName||a.name,
        qualified_name:qual,
        isRemote:true,
        machineId:grp.machineId,
        machineName:grp.machineName,
        machineSlug:grp.slug,
        machineGlyph:grp.glyph,
        machineEmoji:grp.emoji,
        machineColor:grp.color,
        machineTone:grp.tone_token,
        working,
        waiting,
      });
    }
  }
  let totalWorking=0,totalWaiting=0;
  for(const g of groups){
    totalWorking+=g.working;
    totalWaiting+=g.waiting;
  }
  return {multiMachine:groups.length>1,totalWorking,totalWaiting,groups};
}

// One per view. The server owns text and cosine computation. Preserve the
// last applied force for comparison so successive small edits can accumulate.
function workSimilarity(){
  let links=[],applied=new Map(),scores=new Map(),eligible=new Set(),undo=[],expires=0,pending,version;
  function update(data){
    expires=Date.now()+10000;
    if(data?.version&&data.version===version)return false;
    version=data?.version;
    eligible=new Set(data?.eligible||[]);
    scores=new Map();
    const next=[],mass=new Map();
    for(const [a,b,s] of data?.pairs||[]){
      if(!scores.has(a))scores.set(a,new Map());
      if(!scores.has(b))scores.set(b,new Map());
      scores.get(a).set(b,s);scores.get(b).set(a,s);
      const weight=1/(1+(.22/s)**4);
      // Even at maximum strength this contributes <0.01px per 1000px.
      if(weight<.00001)continue;
      next.push({a,b,weight});
      for(const id of [a,b])mass.set(id,(mass.get(id)||0)+weight);
    }
    // Bound the net spring for a large set of identical descriptions.
    for(const e of next)e.weight/=Math.max(1,mass.get(e.a)/2,mass.get(e.b)/2);
    // Changes below the force tolerance, including a newly nonzero pair,
    // still update drag scores but do not restart a settled graph.
    const current=new Map(next.map(e=>[e.a+'\0'+e.b,e.weight]));
    const differs=(a,b)=>{for(const [key,w] of a)if(Math.abs(w-(b.get(key)||0))>=.005)return true;return false;};
    links=next;
    if(!differs(current,applied)&&!differs(applied,current))return false;
    applied=current;
    return true;
  }
  function refresh(load,done){
    if(Date.now()<expires)return Promise.resolve();
    if(!pending)pending=load().then(data=>{if(update(data))done();})
      .catch(()=>{expires=Date.now()+3000;}).finally(()=>{pending=null;});
    return pending;
  }
  function pull(map,strength){
    let linked=false;
    for(const {a,b,weight} of links){
      const u=map.get(a),v=map.get(b);
      if(!u||!v)continue;
      linked=true;
      const dx=v.x-u.x,dy=v.y-u.y,d=Math.hypot(dx,dy);
      if(d<=48)continue;
      const k=.38*strength*weight*(1-48/d);
      if(!u.fixed){u.vx+=dx*k;u.vy+=dy*k;}
      if(!v.fixed){v.vx-=dx*k;v.vy-=dy*k;}
    }
    return linked;
  }
  function clear(){
    for(const restore of undo)restore();
    undo=[];
  }
  function opacity(el,value){
    if(!el)return;
    const old=el.style.opacity;
    el.style.opacity=value;
    undo.push(()=>{el.style.opacity=old;});
  }
  function highlight(els,name,show,minimum){
    clear();
    if(!eligible.has(name)||!els?.node)return false;
    const related=scores.get(name);
    for(const [key,{grp,lbl}] of els.node){
      if(!eligible.has(key))continue;
      const s=key===name?1:related?.get(key)||0;
      const q=1-Math.exp(-((s/.155)**2));
      // Override adjacency dimming only. Never fade the status layers.
      opacity(grp,1);
      for(const face of grp.querySelectorAll('.pimg,.dot'))opacity(face,.19+.81*q);
      opacity(lbl,.36+.64*q);
      if(!show||name===key)continue;
      const value=(Math.round(s*100)/100).toFixed(2);
      if(+value===0||+value<minimum)continue;
      // Read paint's translate/scale once. Keep this offset for the drag,
      // even if a neighbour moves across it. Reserve 12 units above the baseline.
      const transforms=grp.transform.baseVal,view=grp.ownerSVGElement.viewBox.baseVal;
      const pos=transforms.numberOfItems?transforms.getItem(0).matrix:null;
      const scale=transforms.numberOfItems>1?transforms.getItem(1).matrix.a:1;
      const room=pos&&view.height?(pos.f-view.y)/scale:Infinity;
      const marked=grp.querySelector('.askbub,.qbub');
      // Normalize the fixed curve so 1.00 shows the unmodified theme amber.
      const square=Number(value)**2,k=.225**2;
      const strength=square*(1+k)/(square+k);
      const text=svgEl('text',{class:'work-score','pointer-events':'none',
        'text-anchor':'middle',x:marked?-16:0,y:Math.max(-29,12-room),
        textLength:28,lengthAdjust:'spacingAndGlyphs',opacity:.62+.38*strength,
        style:`font:700 12px system-ui;letter-spacing:0;fill:var(--amber);--score-light-opacity:${.82+.18*strength}`});
      text.textContent=value;
      grp.appendChild(text);
      undo.push(()=>text.remove());
    }
    return true;
  }
  return {update,refresh,pull,highlight,clear};
}

const api={workSimilarity,defaults,parameters,tuning,svgEl,createDefs,PEER_TONE_COLOR,PEER_TONE_RGB,EMOJI_FONT_STACK,normalizeHexColor,hexToRgbString,resolveToneToken,resolveMachineColor,resolveMachineStyle,machineShapeEl,machineBadgeHtml,machineBadgeNode,mergePeerSnapshot,collectMachines,summarizeAgentCounts,buildElements,paintMailCounts,mailPairKey,mailTotals,mailStroke,detachNodeLabels,syncNodeLabel,raiseLabelLayer,step,paint,carryCloudRasters,rasterizeClouds,invalidateCloudRastersForZoom,separateNodes,fit};
root.OrreryNetworkCore=api;
if(typeof module!=='undefined'&&module.exports)module.exports=api;
})(typeof window!=='undefined'?window:globalThis);
