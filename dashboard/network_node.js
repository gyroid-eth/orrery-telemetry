/* Shared medallion renderer for the legacy and global network. */
(function(){
'use strict';
const NR=13,SVGNS='http://www.w3.org/2000/svg';
function svgEl(t,attrs){const e=document.createElementNS(SVGNS,t);for(const [k,v] of Object.entries(attrs||{}))e.setAttribute(k,v);return e;}
const SCIENTISTS=["Leeuwenhoek","Boltzmann","Arrhenius","Ramanujan",
  "Langmuir","Guericke","Vesalius","Faraday","Feynman","Einstein","Pasteur",
  "Linnaeus","Ostwald","Maxwell","Pascal","Newton","Planck","Kepler",
  "Mendel","Turing","Hubble","Darwin","Tesla","Curie","Euler","Gauss",
  "Hooke","Bohr","Fabre",
  // Added 2026-06-26 (round 2) — keep in sync with SCIENTIST_NOUNS in utils.py
  "Copernicus","Archimedes","Mendeleev","Franklin","Galileo","Edison",
  "Dirac","Fermi","Koch","Bell",
  // Added 2026-06-26 (round 3)
  "Somerville","Lavoisier","Lovelace","Goodall","Pauling","Noether",
  "Yukawa","Hopper","Lamarr","Bose","Watt"].sort((a,b)=>b.length-a.length);
function scientistOf(name){
  const base=String(name||'').split('@')[0].toLowerCase();
  for(const s of SCIENTISTS)
    if(base.endsWith(s.toLowerCase()))return s;
  return null;
}
function sameAgentName(left,right){
  // ORRERY Mail may drop separators or change case while granting a name.
  const norm=value=>String(value==null?'':value).replace(/[\s-]+/g,'').toLowerCase();
  return norm(left)===norm(right);
}
// The words and colours of a declared wait (#1080), for the label and the panel.
function declaredWait({until,overdue}){
  const at=new Date(until*1000).toTimeString().slice(0,5);
  return overdue?{label:'WAIT OVERDUE '+at,detail:'overdue since '+at,fill:'var(--alert)'}
    :{label:'WAIT UNTIL '+at,detail:'until '+at,fill:'var(--ink-dim)'};
}
function peerSlugFor(name,g){
  if(!g||!g.isRemote)return '';
  const raw=String(g.machineSlug||g.machine_slug||g.peer_id||g.machineName||'').trim();
  if(raw)return raw;
  const nm=String(name||'');
  const at=nm.lastIndexOf('@');
  if(at>0&&at<nm.length-1)return nm.slice(at+1).trim();
  const mid=String(g.machineId||'').trim();
  return mid.startsWith('peer-')?mid.slice(5):mid;
}
function baseNameFor(name,g){
  const raw=String((g&&g.displayName)||name||'').trim();
  if(!g||!g.isRemote)return raw;
  const at=raw.lastIndexOf('@');
  return at>0?raw.slice(0,at):raw;
}
function peerPortraitURL(slug,baseName,prefix='/api/peer-relay/'){
  return `${prefix}${encodeURIComponent(slug)}/view/portrait?name=${encodeURIComponent(baseName)}`;
}
function portURL(sci,hi){
  /* Portraits come from the server, which resolves a name to a file. A
     static build has no server, and <img src> never reaches the demo's
     fetch shim, so without this hook every face falls back to initials —
     the page still works and quietly looks like a different product. */
  if(window.AGENTSTACK_DEMO&&window.AGENTSTACK_DEMO.portraitURL)
    return window.AGENTSTACK_DEMO.portraitURL(sci,hi);
  return `/portrait?name=${encodeURIComponent(sci)}${hi?'&hi=1':''}`;
}
function hidePortraitToDisc(el){
  if(!el)return;
  el.hidden=true;
  if(el.style)el.style.display='none';
  const grp=el.parentNode;
  if(!grp||!grp.querySelector)return;
  const dot=grp.querySelector('.dot');
  if(dot){
    if(dot.style)dot.style.display='';
    if(dot.removeAttribute)dot.removeAttribute('style');
  }
  for(const cls of ['.portrait-shade','.prole']){
    const ring=grp.querySelector(cls);
    if(ring&&ring.style)ring.style.display='none';
  }
}
function portraitFallback(el){
  const done=(el&&el.dataset&&el.dataset.portraitFallback==='1')
    ||(el&&el.getAttribute&&el.getAttribute('data-portrait-fallback')==='1');
  if(!el||done){
    hidePortraitToDisc(el);
    return true;
  }
  if(el.dataset)el.dataset.portraitFallback='1';
  else if(el.setAttribute)el.setAttribute('data-portrait-fallback','1');
  const fallbackUrl=(el.dataset&&el.dataset.portraitFallbackUrl)
    ||(el.getAttribute&&el.getAttribute('data-portrait-fallback-url'))||'';
  if(fallbackUrl){
    if(el.dataset)delete el.dataset.portraitFallbackUrl;
    if(el.removeAttribute)el.removeAttribute('data-portrait-fallback-url');
    if(el.tagName&&el.tagName.toLowerCase()==='image')el.setAttribute('href',fallbackUrl);
    else el.src=fallbackUrl;
    return false;
  }
  const u=new URL(el.getAttribute('src')||el.getAttribute('href')||'',location.href);
  if(!u.searchParams.has('hi')){
    hidePortraitToDisc(el);
    return true;
  }
  u.searchParams.delete('hi');
  if(el.tagName&&el.tagName.toLowerCase()==='image')el.setAttribute('href',u.pathname+u.search);
  else el.src=u.pathname+u.search;
  return false;
}
// provider (AI 提供元) をメダリオン右下の丸座金に載せる。
// 公式ロゴ SVG（bone カラーで再着色済み）は /assets/ から配信。
// 不明 provider は null（呼び出し側で skip）。
const _PROVIDER_ASPECT = {
  // 公式 SVG の viewBox から: w/h
  // anthropic key は Claude ブランドロゴ（24x24 正方形）を表示
  anthropic: 1,         // 24x24 正方形（Claude logo）
  openai:    256/260,   // ~0.98 (ほぼ正方形)
  google:    1,         // 24x24 正方形（Gemini logo）
  dot:       1,         // 16x16 正方形（OpenAI dot）
  chatgpt:   1,
  muse:      1,         // 16x16 正方形（Meta Muse）
  'opencode-go': 4/5,
  ...Object.fromEntries(Object.entries(window.OrreryLocalModelMakers).map(
    ([maker,{aspect}])=>[maker,aspect])),
};
// asset の更新が SVG <image> 要素のキャッシュに引っかかるため、ページごとに
// 一意な version 文字列を付けて確実に最新を取得する（page load ごとに 1 回）。
const _ASSET_V = Date.now().toString(36);
// Asset paths are absolute so the dashboard works wherever the server maps
// it. A static demo build has no server and may sit in a subdirectory, so it
// is allowed to resolve them itself — same hook shape as portURL.
function assetURL(name){
  if(window.AGENTSTACK_DEMO&&window.AGENTSTACK_DEMO.assetURL)
    return window.AGENTSTACK_DEMO.assetURL(name,_ASSET_V);
  return `/assets/${name}.svg?v=${_ASSET_V}`;
}
function providerKeyFor(g){
  const raw=String((g&&g.provider)||'').toLowerCase();
  const prog=String((g&&g.program)||'').toLowerCase();
  if(raw==='chatgpt'||prog==='orrery-chatgpt')return 'chatgpt';
  if(raw==='dot'||prog==='orrery-dot')return 'dot';
  if(raw==='muse'||prog==='orrery-muse')return 'muse';
  // Localは公開backend/localityだけから判定し、engine名やURLから推測しない。
  if(raw==='local'||raw==='strata'||String((g&&g.locality)||'').toLowerCase()==='local'){
    const maker=window.orreryLocalModelMaker(String(g.model_raw||g.model||''),
      key=>key!=='deepseek'||window.AGENTSTACK_DSH_ENABLED===true);
    return maker?'local:'+maker:'local';
  }
  if(Object.hasOwn(_PROVIDER_ASPECT,raw)&&(!Object.hasOwn(window.OrreryLocalModelMakers,raw)||raw==='deepseek')&&
     (raw!=='deepseek'||window.AGENTSTACK_DSH_ENABLED===true))return raw;
  const model=String((g&&(g.model||g.model_raw))||'').toLowerCase();
  if(/claude|opus|sonnet|haiku|fable|mythos/.test(model)||prog==='claude-code')return 'anthropic';
  if(/codex|gpt/.test(model)||prog==='codex-cli')return 'openai';
  if(/gemini/.test(model)||prog==='antigravity')return 'google';
  if((/deepseek/.test(model)||prog==='deepseek')&&window.AGENTSTACK_DSH_ENABLED===true)return 'deepseek';
  return '';
}
// Keep one filter per document, outside graph layers cleared during redraws.
let providerDefs;
function ensureProviderFilter(){
  if(providerDefs || !document.body)return;
  providerDefs=svgEl('svg',{width:0,height:0,'aria-hidden':'true',style:'position:absolute'});
  const filter=svgEl('filter',{id:'orrery-provider-black'});
  filter.appendChild(svgEl('feColorMatrix',{values:'0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 1 0'}));
  providerDefs.appendChild(svgEl('defs')).appendChild(filter);
  document.body.appendChild(providerDefs);
}
function providerBadge(provider,x,y,size=14){
  const local=provider==='local'||provider.startsWith('local:');
  const maker=local?provider.split(':')[1]:provider;
  const ar=_PROVIDER_ASPECT[maker];
  if(!ar&&!local)return null;
  const badge=svgEl('g',{class:'provider-badge'+(local?' provider-local':''),
    transform:`translate(${x.toFixed(2)} ${y.toFixed(2)})`});
  if(local){
    const r=size/2;
    const points=Array.from({length:6},(_,i)=>{
      const a=Math.PI*i/3;return `${(r*Math.cos(a)).toFixed(2)},${(r*Math.sin(a)).toFixed(2)}`;
    }).join(' ');
    badge.appendChild(svgEl('polygon',{class:'provider-seat provider-local-ring',points}));
  }else badge.appendChild(svgEl('circle',{class:'provider-seat',r:(size/2).toFixed(2)}));
  if(!ar)return badge;
  ensureProviderFilter();
  const h=size*.58,w=h*ar;
  const image=svgEl('image',{class:'provider-logo','data-provider':maker,
    href:assetURL(maker==='opencode-go'?'opencode-go-dark':maker),
    x:(-w/2).toFixed(2), y:(-h/2).toFixed(2),
    width:w.toFixed(2), height:h.toFixed(2),
    preserveAspectRatio:'xMidYMid meet'});
  const label=({dot:'OpenAI dot',muse:'Meta Muse',chatgpt:'ChatGPT'})[maker];
  if(label){
    image.setAttribute('title',label);
    image.setAttribute('aria-label',label);
    const caption=svgEl('title');
    caption.textContent=label;
    image.appendChild(caption);
  }
  badge.appendChild(image);
  return badge;
}

// WebKit repaints the graph for an animated SVG text transform. Animate a
// pointer-transparent HTML wrapper instead, keeping the labelled ring in SVG.
const stateLayers=new WeakMap();
function mountStateGlyph(glyph){
  const graph=glyph.ownerSVGElement;
  if(!glyph.isConnected||!graph?.matches('#gsvg, #orrery.telemetry-physics'))return;
  if(!glyph.closest('.node.act-ask,.node.act-question'))return;
  const existing=stateLayers.get(graph);
  if(existing){existing.add(glyph);return;}
  const doc=graph.ownerDocument,items=new Map();
  const layer=doc.createElement('div');
  layer.className='miniorrery telemetry-physics state-layer';
  layer.setAttribute('aria-hidden','true');
  graph.after(layer);
  function add(text){
    const anchor=doc.createElement('div'),motion=doc.createElement('div');
    const copy=svgEl('svg',{viewBox:'-48 -48 96 96'});
    const bubble=text.parentNode.cloneNode(false);
    bubble.removeAttribute('role');
    bubble.removeAttribute('aria-label');
    bubble.appendChild(text.cloneNode(true));
    copy.appendChild(bubble);
    motion.className=text.classList.contains('bx')?'state-ask':'state-question';
    motion.appendChild(copy);
    anchor.appendChild(motion);
    layer.appendChild(anchor);
    items.set(text,{anchor,motion});
    text.classList.add('state-source');
  }
  function sync(){
    const positions=[];
    for(const [text,item] of items){
      if(!graph.contains(text)){
        text.classList.remove('state-source');
        item.anchor.remove();
        items.delete(text);
        continue;
      }
      // Mobile moves the entire layer during touch. Only the base view
      // and paint()'s translate/scale belong in each anchor, even on rebase.
      if(graph.previewView){
        const {vx,vy,k}=graph.previewView,parts=text.parentNode.parentNode.transform.baseVal;
        if(parts.numberOfItems){
          const p=parts.getItem(0).matrix,s=k*(parts.numberOfItems>1?parts.getItem(1).matrix.a:1);
          const transform='matrix('+[s,0,0,s,(p.e-vx)*k,(p.f-vy)*k]+')';
          if(item.transform!==transform)item.anchor.style.transform=item.transform=transform;
        }
        continue;
      }
      const m=text.parentNode.getCTM();
      if(!m)continue;
      const [x,y]=doc.defaultView.getComputedStyle(text).transformOrigin.split(' ').map(parseFloat);
      const opacity=doc.defaultView.getComputedStyle(text.parentNode.parentNode).opacity;
      positions.push([item,opacity,'matrix('+[m.a,m.b,m.c,m.d,m.e,m.f]+')',(48+x)+'px '+(48+y)+'px']);
    }
    if(!items.size){
      changes.disconnect();
      resize.disconnect();
      stateLayers.delete(graph);
      layer.remove();
      return;
    }
    for(const key of ['width','height']){
      if(layer.style[key]!==graph.style[key])layer.style[key]=graph.style[key];
    }
    for(const [item,opacity,transform,origin] of positions){
      if(item.anchor.style.opacity!==opacity)item.anchor.style.opacity=opacity;
      if(item.transform!==transform)item.anchor.style.transform=item.transform=transform;
      if(item.origin!==origin)item.motion.style.transformOrigin=item.origin=origin;
    }
  }
  const changes=new MutationObserver(sync),resize=new ResizeObserver(sync);
  changes.observe(graph,{subtree:true,childList:true,attributeFilter:['transform','viewBox','class','style']});
  if(graph.id==='gsvg')changes.observe(graph.parentElement,{attributeFilter:['class']});
  resize.observe(graph);
  stateLayers.set(graph,{add});
  add(glyph);
}

// The working ring repaints the graph the same way. Its copies turn below the graph, so names and
// badges stay on top. iOS uses this layer because foreignObject can paint at the origin.
const RING_PAINT=['stroke','stroke-width','stroke-opacity','stroke-linecap','stroke-dasharray','fill','opacity','filter'];
const ringGraphs=new WeakSet();
function mountWorkRings(ring){
  const graph=ring.ownerSVGElement;
  if(!ring.isConnected||!graph?.matches('#gsvg')||ringGraphs.has(graph))return;
  const doc=graph.ownerDocument,view=doc.defaultView,items=new Map();
  const mobile=doc.body.classList.contains('mobile');
  if(mobile&&!view.CSS.supports('-webkit-touch-callout','none'))return;
  ringGraphs.add(graph);
  const layer=doc.createElement('div');
  layer.className='miniorrery telemetry-physics state-layer ring-layer';
  layer.setAttribute('aria-hidden','true');
  graph.before(layer);
  if(mobile){
    const visibility=()=>layer.classList.toggle('backgrounded',doc.hidden);
    doc.addEventListener('visibilitychange',visibility);
    visibility();
  }
  function sync(){
    // A replay tones the whole graph down; its rings stay in the graph.
    const live=new Set(doc.body.classList.contains('replay-on')?[]:graph.querySelectorAll('.node.act-work .motion-ring'));
    for(const [source,item] of items){
      if(live.has(source))continue;
      source.classList.remove('state-source');
      if(mobile)delete source.workMotion;
      item.anchor.remove();
      items.delete(source);
    }
    // A ring fades in when its agent starts to work. Hidden, it is at the end of that fade at once: the
    // paint read below is the one that stays, and the copy fades in from where the ring was.
    const starts=new Map();
    for(const source of live){
      if(!items.has(source)&&source.parentNode.getCTM()?.a)starts.set(source,view.getComputedStyle(source).opacity);
    }
    const times=new Map();
    for(const source of starts.keys()){
      if(mobile)times.set(source,source.getAnimations().find(a=>a.animationName==='motion-spin')?.currentTime);
      source.classList.add('state-source');
    }
    const placed=[];
    for(const source of live){
      const group=source.parentNode,m=group.getCTM();
      if(!m?.a)continue;
      const key=[group.getAttribute('class'),group.getAttribute('style'),doc.documentElement.getAttribute('data-color-theme')].join('|');
      const css=items.get(source)?.key===key?null:view.getComputedStyle(source);
      placed.push([source,key,css&&RING_PAINT.map(name=>[name,css.getPropertyValue(name)]),
        view.getComputedStyle(group).opacity,m.a,`translate(${m.e}px,${m.f}px)`]);
    }
    for(const name of ['width','height']){
      if(layer.style[name]!==graph.style[name])layer.style[name]=graph.style[name];
    }
    for(const [source,key,paint,opacity,scale,transform] of placed){
      let item=items.get(source);
      if(!item){
        const anchor=doc.createElement('div'),motion=doc.createElement('div');
        const svg=svgEl('svg',{}),copy=source.cloneNode(false);
        copy.removeAttribute('class');
        motion.className='work-ring';
        svg.appendChild(copy);motion.appendChild(svg);anchor.appendChild(motion);layer.appendChild(anchor);
        if(mobile){
          source.workMotion=motion;
          motion.dataset.ringAgentKey=source.parentNode.dataset.ringAgentKey;
          motion.style.animationDuration=source.parentNode.style.getPropertyValue('--decode-spin')||'2.8s';
          const time=times.get(source),spin=motion.getAnimations()[0];
          if(spin&&Number.isFinite(time))spin.currentTime=time;
        }
        items.set(source,item={anchor,svg,copy});
      }
      if(item.scale!==scale){
        // Drawn at its size on screen: a ring enlarged as a layer has soft edges.
        const half=Math.ceil(48*scale),side=half/scale;
        item.scale=scale;
        item.svg.setAttribute('viewBox',[-side,-side,2*side,2*side].join(' '));
        item.anchor.style.setProperty('--ring',2*half+'px');
      }
      if(paint){item.key=key;for(const [name,value] of paint)item.copy.style.setProperty(name,value);}
      const start=starts.get(source),end=item.copy.style.opacity;
      if(start&&start!==end)item.copy.animate({opacity:[start,end]},{duration:150,easing:'ease'});
      if(item.opacity!==opacity)item.anchor.style.opacity=item.opacity=opacity;
      if(item.transform!==transform)item.anchor.style.transform=item.transform=transform;
    }
  }
  const changes=new MutationObserver(sync);
  changes.observe(graph,{subtree:true,childList:true,attributeFilter:['transform','viewBox','class','style']});
  for(const part of [graph.parentElement,doc.body])changes.observe(part,{attributeFilter:['class']});
  changes.observe(doc.documentElement,{attributeFilter:['data-color-theme']});
  new ResizeObserver(sync).observe(graph);
  sync();
}

function renderLiveStateBubble(grp,actState){
  // buildEls normally creates a fresh node group, but explicit removal keeps
  // the helper correct if a caller ever updates one group in place.
  grp.querySelectorAll('.askbub,.qbub').forEach(n=>n.remove());
  const question=actState==='question';
  const ask=actState==='ask';
  if(!question&&!ask)return null;
  const bubble=svgEl('g',{
    class:question?'qbub':'askbub',
    role:'img',
    'aria-label':question?'agent question':'approval requested'
  });
  // 軌道環はノードを囲む。字はその右上、環の外周に載せる。
  //
  // This ring sits at NR*1.18 = 15.3, inside the context arc at NR+5 = 18,
  // and that is correct. It was moved out to NR+8 for a while on the theory
  // that the gauge was burying it; the theory was wrong. The ring was hard
  // to see because it was dashed and drew 24% of its circumference, not
  // because anything covered it. Drawn as a full circle it reads clearly
  // from inside the gauge, so the radius came back.
  //
  // The lesson is the cheap test that was skipped: remove the dash and look.
  // Two numbers agreeing with a story is not the same as the story being
  // true.
  bubble.appendChild(svgEl('circle',{
    class:'bubo',cx:0,cy:0,r:(NR*1.18).toFixed(2),pathLength:'100'
  }));
  const glyph=svgEl('text',{
    class:question?'bq':'bx',
    x:(NR*.84).toFixed(2),y:(-NR*.84).toFixed(2),'text-anchor':'middle'
  });
  glyph.textContent=question?'?':'!';
  bubble.appendChild(glyph);
  // Live updates can add the ring after the provider badge already exists.
  const badge=grp.querySelectorAll('.provider-badge')[0];
  if(badge)grp.insertBefore(bubble,badge);
  else grp.appendChild(bubble);
  // Both renderers assemble detached groups before mounting them in this turn.
  if(typeof ResizeObserver!=='undefined'&&typeof MutationObserver!=='undefined')
    queueMicrotask(()=>mountStateGlyph(glyph));
  return bubble;
}

const REMOTE_TONE_COLOR={local:'#f2b65a','peer-a':'#68b6d6','peer-b':'#b48ef0','peer-c':'#63c98a','peer-d':'#e87f9a'};
function explicitMachineColor(g){
  const core=typeof window!=='undefined'&&window.OrreryNetworkCore;
  if(core&&core.normalizeHexColor)return core.normalizeHexColor(g&&g.machineColor);
  const raw=g&&typeof g.machineColor==='string'?g.machineColor.trim():'';
  return /^#[0-9a-fA-F]{6}$/.test(raw)?raw.toLowerCase():null;
}
function remoteMachineColor(g){
  const core=typeof window!=='undefined'&&window.OrreryNetworkCore;
  if(core&&core.resolveMachineColor)return core.resolveMachineColor(g&&g.machineColor,g&&g.machineTone,false);
  const explicit=explicitMachineColor(g);
  if(explicit)return explicit;
  const tone=g&&g.machineTone;
  return (tone&&Object.hasOwn(REMOTE_TONE_COLOR,tone))?REMOTE_TONE_COLOR[tone]:'#68b6d6';
}
function hexToRgb(hex){
  const core=typeof window!=='undefined'&&window.OrreryNetworkCore;
  if(core&&core.hexToRgbString)return core.hexToRgbString(hex);
  if(typeof hex!=='string'||!/^#[0-9a-fA-F]{6}$/.test(hex))return null;
  return `${parseInt(hex.slice(1,3),16)}, ${parseInt(hex.slice(3,5),16)}, ${parseInt(hex.slice(5,7),16)}`;
}

function render(name,g,{selected=false,avatar=scientistOf,peerPortraitPrefix='/api/peer-relay/',localPortraitURL=portURL,onPortraitExhausted=null}={}){
    const st=g.retired?'retired'
      :(g.state||(g.running?'run':g.present?'finished':'gone'));
    const selCls=selected?' selnode':'';
    const isRemote=Boolean(g&&g.isRemote);
    const remoteCls=isRemote?' remote-node':'';
    const cls=`node ${st} sp-${g.role}${selCls}${remoteCls}`;
    const remoteColor=isRemote?remoteMachineColor(g):null;
    const machineColor=remoteColor||explicitMachineColor(g);
    const machineRgb=machineColor?hexToRgb(machineColor):null;
    const grpAttrs={class:cls};
    if(machineColor)grpAttrs['data-machine-color']=machineColor;
    const grp=svgEl('g',grpAttrs);
    if(machineColor&&grp.style){
      grp.style.setProperty('--machine-color',machineColor);
      if(machineRgb)grp.style.setProperty('--machine-rgb',machineRgb);
    }
    grp.appendChild(svgEl('circle',{class:'node-halo',r:NR+11}));
    const ringAttrs={class:'ring',r:NR+1};
    if(remoteColor){ringAttrs.stroke=remoteColor;ringAttrs['stroke-opacity']='0.55';}
    grp.appendChild(svgEl('circle',ringAttrs));
    if(st==='run'){
      const aw=g.actState||'wait';
      grp.classList.add('act-'+aw);
    }
    if(typeof g.ctxUsed==='number'){
      const CTXR=NR+5,C=2*Math.PI*CTXR,maxArc=C*.75;
      const rem=Math.max(0,Math.min(1,(100-g.ctxUsed)/100));
      const gap=C-maxArc;
      const track=svgEl('circle',{class:'ctx-track',r:CTXR});
      track.setAttribute('stroke-dasharray',
        `${maxArc.toFixed(2)} ${gap.toFixed(2)}`);
      grp.appendChild(track);
      const arcClass=rem<.2?' ctx-low':'';
      const arcDash=
        `${(maxArc*rem).toFixed(2)} ${(C-maxArc*rem).toFixed(2)}`;
      const arcGlow=svgEl('circle',{
        class:'ctx-arc-glow'+arcClass,r:CTXR,
        'data-remaining':Math.round(rem*100)});
      arcGlow.setAttribute('stroke-dasharray',arcDash);
      grp.appendChild(arcGlow);
      const arc=svgEl('circle',{
        class:'ctx-arc'+arcClass,r:CTXR,
        'data-remaining':Math.round(rem*100)});
      arc.setAttribute('stroke-dasharray',arcDash);
      grp.appendChild(arc);
    }
    const motionAttrs={class:'motion-ring',r:NR+9,pathLength:100};
    if(remoteColor)motionAttrs.stroke=remoteColor;
    const motionRing=svgEl('circle',motionAttrs);
    grp.appendChild(motionRing);
    if(typeof ResizeObserver!=='undefined'&&typeof MutationObserver!=='undefined')
      queueMicrotask(()=>mountWorkRings(motionRing));
    const labelName=(g&&g.displayName)||name;
    const baseName=baseNameFor(name,g);
    const pkey=avatar(labelName);
    if(pkey){
      const slug=peerSlugFor(name,g);
      const localUrl=localPortraitURL(isRemote?baseName:pkey,true);
      const primaryUrl=slug?peerPortraitURL(slug,baseName,peerPortraitPrefix):localUrl;
      const rad=g.running?8:g.deg>3?7:6;
      // The dot is the fallback. An <image> with a broken href paints for the
      // length of the failed request and then disappears, which reads as a
      // flash on every redraw. Keep the image invisible and reveal it only
      // after it loads; the existing error path restores the dot/initials.
      const dot=svgEl('circle',{class:'dot',r:rad,style:'display:none'});
      const img=svgEl('image',{class:'pimg',
        x:-NR,y:-NR,width:2*NR,height:2*NR,
        'clip-path':'url(#pclip)',
        preserveAspectRatio:'xMidYMid slice'});
      if(img.style)img.style.visibility='hidden';
      const showPortrait=()=>{
        if(img.style)img.style.removeProperty('visibility');
        if(dot.style)dot.style.display='none';
      };
      img.addEventListener('load',showPortrait);
      if(slug&&localUrl&&localUrl!==primaryUrl){
        img.setAttribute('data-portrait-fallback-url',localUrl);
      }
      img.addEventListener('error',()=>{
        if(portraitFallback(img)&&typeof onPortraitExhausted==='function'){
          onPortraitExhausted(img,grp,dot);
        }
      });
      grp.appendChild(dot);
      grp.appendChild(img);
      grp.appendChild(svgEl('circle',{class:'portrait-shade',r:NR}));
      grp.appendChild(svgEl('circle',{class:'prole',r:NR,fill:'none'}));
      img.setAttribute('href',primaryUrl);
    }else{
      const rad=g.running?8:g.deg>3?7:6;
      grp.appendChild(svgEl('circle',{class:'dot',r:rad}));
    }
    renderLiveStateBubble(grp,g.actState);
    const engineProvider=providerKeyFor(g);
    if(engineProvider){
      const badge=providerBadge(engineProvider,NR*.72,NR*.72,14);
      if(badge)grp.appendChild(badge);
    }
    // The shared core lifts this text into the label layer, above every
    // medallion. Keep the normal label class-free so existing typography
    // selectors stay valid; the amber mark is reserved for a real identity
    // change. A requested `Aaa-Bbb` granted as `AaaBbb` is the same agent.
    const requestedName=String(g.requested_name||'').trim();
    const substituted=Boolean(requestedName)&&!sameAgentName(requestedName,labelName);
    const tx=svgEl('text',{x:0,y:NR+16,'text-anchor':'middle'});
    tx.__orreryName=true;
    tx.textContent=labelName;
    if(substituted){
      tx.setAttribute('class','nlab-subst');
      const st=svgEl('title');
      st.textContent='requested '+requestedName+', registered as '+labelName;
      grp.appendChild(st);
    }
    grp.appendChild(tx);
    const annotLab=g.annot?String(g.annot.role||'').trim():'';
    const hasAnnot=!!annotLab;
    if(hasAnnot){
      const lab=annotLab;
      const ay=NR+29;
      const at=svgEl('text',{class:'annot-lab',x:0,y:ay,'text-anchor':'middle'});
      at.textContent=lab;
      grp.appendChild(at);
      const tw=at.getComputedTextLength()||(lab.length*6.2);
      const padX=5;
      const ar=svgEl('rect',{class:'annot-pill',
        x:(-tw/2-padX).toFixed(1),y:(ay-9.5).toFixed(1),
        width:(tw+padX*2).toFixed(1),height:12.5,rx:6.2,ry:6.2});
      grp.insertBefore(ar,at);   // pill を text の後ろ（下層）へ
    }
    if(g.mail_status==='unavailable'){
      const mailLabel=svgEl('text',{x:0,y:NR+(hasAnnot?43:30),'text-anchor':'middle',
        style:'font-family:var(--mono);font-size:8.5px;fill:var(--ink-dim)'});
      mailLabel.__orreryNote=true;
      mailLabel.textContent='MAIL UNAVAILABLE';
      const mailTitle=svgEl('title');
      mailTitle.textContent=(g.mail_message||'This agent cannot send or receive ORRERY Mail')+' · '+(g.mail_reason||'');
      mailLabel.appendChild(mailTitle);grp.appendChild(mailLabel);
    }else if(g.declared_wait){
      const {label,fill}=declaredWait(g.declared_wait);
      const waitLabel=svgEl('text',{x:0,y:NR+(hasAnnot?43:30),'text-anchor':'middle',
        style:'font-family:var(--mono);font-size:8.5px;fill:'+fill});
      waitLabel.__orreryNote=true;
      waitLabel.textContent=label;
      grp.appendChild(waitLabel);
    }
    if(g.provider_stall){
      const label=svgEl('text',{x:0,y:-NR-16,
        'text-anchor':'middle',style:'font-family:var(--mono);font-size:8.5px;fill:var(--alert)'});
      label.__orreryNote=true;
      label.textContent='CAPACITY';
      const title=svgEl('title');
      title.textContent=g.provider_stall.error+' · '+g.provider_stall.notification_status;
      label.appendChild(title);grp.appendChild(label);
    }
    return grp;
}
function providerMark(a,size=18){
  const provider=providerKeyFor(a);if(!provider)return null;
  const badge=providerBadge(provider,0,0,size);if(!badge)return null;
  const svg=svgEl('svg',{class:'badge node',viewBox:'-10 -10 20 20','aria-hidden':'true'});
  svg.append(badge);return svg;
}
window.OrreryNetworkNode={render,declaredWait,scientistOf,sameAgentName,portURL,portraitFallback,peerSlugFor,peerPortraitURL,providerKeyFor,providerBadge,providerMark,assetURL,renderLiveStateBubble};
})();
