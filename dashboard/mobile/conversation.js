/* Opt-in, read-only conversation history. File previews show plain text,
   inert Markdown from the bundled renderer, or a PNG the relay checked.
   Save downloads the previewed content, including local Markdown source edits,
   through one object URL revoked on close. Nothing is kept in storage or URLs; unmount clears the
   DOM, the preview, requests, timers and pending rows. */
(()=>{'use strict';
const make=(t,c,txt)=>{const e=document.createElement(t);if(c)e.className=c;if(txt!==undefined)e.textContent=txt;return e;};
// Sent notes. Keep in sync between conversation.js and conversation_view.js.
function noteIcon(d){
 const ns='http://www.w3.org/2000/svg',svg=document.createElementNS(ns,'svg'),path=document.createElementNS(ns,'path');
 svg.setAttribute('aria-hidden','true');svg.setAttribute('viewBox','0 0 24 24');
 svg.setAttribute('fill','none');svg.setAttribute('stroke','currentColor');svg.setAttribute('stroke-width','1.7');
 svg.setAttribute('stroke-linejoin','round');svg.setAttribute('stroke-linecap','round');
 path.setAttribute('d',d);svg.append(path);return svg;
}
// Early mobile builds interleaved one marker per note. Accept only their exact
// pasted-image grammar. Keep raw unchanged for Original and never open paths.
function legacyPaste(source){
 const marker=/\[image: '[^'\n]+\/\.orrery-input-images\/[a-f0-9]{32}\.\w+'\]/y;
 const note=/Note 1: File: "Image (\d+)" \| Heading: "(Image area|Ink · 1)" \| Quote: "(\d{1,5}, \d{1,5}, \d{1,5}, \d{1,5}|Annotated image)"(?: \| Instruction: ("(?:[^"\\\n]|\\.)*"))?/y;
 let pos=source.indexOf("[image: '");
 if(pos<0||pos>0&&source[pos-1]!==' ')return;
 const summary=source.slice(0,pos).trim(),files=[],parts=[];
 const take=re=>{re.lastIndex=pos;const m=re.exec(source);if(m)pos=re.lastIndex+(source[re.lastIndex]===' '?1:0);return m;};
 while(take(marker))files.push('"Image '+(files.length+1)+'"');
 while(pos<source.length&&parts.length<10){
  const m=take(note);
  // A recorded caption can omit the final verified attachment trailer.
  if(!m||!files[m[1]-1]||pos<source.length&&!take(marker))return;
  const ink=m[2]==='Ink · 1';
  if(ink!==(m[3]==='Annotated image'))return;
  const [x,y,r,b]=m[3].split(', ').map(Number);
  const label=ink?'Annotated image':r-x===1&&b-y===1?'Image point':'Image comment';
  parts.push('Note '+(parts.length+1)+': File: "Image '+m[1]+'" | Quote: "'+label+'"'+(m[4]?' | Instruction: '+m[4]:''));
 }
 if(parts.length&&pos===source.length)return [...(summary?['Overall: '+JSON.stringify(summary)]:[]),'Overall attachments: '+files.join(', '),...parts].join(' | ');
}
function sentNotes(source,raw=source,expanded=null,identity=null,layout=change=>change(),onParts=null){
 if(typeof source!=='string'||source.length>65536)return null;
 const legacy=source.includes('] Note 1: File: "Image ')&&legacyPaste(source);
 if(legacy)source=legacy;
 if(!/^(?:Document notes[:\r\n]|Overall(?: attachments)?: "|(?:\r?\n)?Note 1: File: ")/.test(source))return null;
 const multiline=/^(?:Document notes\r?\n|\r?\n|Overall: "(?:[^"\\]|\\.)*"\r?\n|Note 1: File: "(?:[^"\\]|\\.)*"\r?\n)/.test(source);
 let s=source.replace(/\r\n/g,'\n').trimStart();
 if(pinsTrailer(s))s=s.slice(0,s.lastIndexOf('\n\n'));
 function pinsTrailer(text){
  const at=text.lastIndexOf('\n\n');
  return at>0&&text.slice(at+2).trim().split('\n').every(line=>/^@?\.\/\.orrery-input-images\/[a-f0-9]{32}\.png$/.test(line));
 }
 const sep=multiline?'\n':' | ';
 function take(value){
  if(!s.startsWith(value))return false;
  s=s.slice(value.length);return true;
 }
 function field(){
  const token=/^"(?:[^"\\\n]|\\.)*"/.exec(s)?.[0];
  if(!token)throw Error();
  s=s.slice(token.length);
  return JSON.parse(token);
 }
 const rows=[];
 let reply='',path='';
 const overall=[];
 try{
  const pins=!s.startsWith('Document notes');
  if(pins){
   if(take('Overall: ')){reply=field();if(s.trim()&&(!take(multiline?'\n\n':sep)||!s.trim()))return null;}
   if(take('Overall attachments: ')){
    do{overall.push(field());}while(take(', '));
    if(take(sep)&&!s.startsWith('Note '))return null;
   }
  }else{
   if(!multiline){if(!take('Document notes: ')||!field()||!take(sep))return null;}
   else if(!take('Document notes\n'))return null;
   if(!take('File: ')||!(path=field())||!take(multiline?'\n\n':sep))return null;
  }
  if(!pins||s.startsWith('Note '))do{
   if(rows.length>=256||!take('Note '+(rows.length+1)+':'))return null;
   if(pins&&(!take(' File: ')||!(path=field())))return null;
   if(!take(pins||multiline?sep:' '))return null;
   const heading=take('Heading: ')?field():null;
   if(heading!==null&&(!heading||!take(sep)))return null;
   if(!take('Quote: '))return null;
   const quote=field();
   if(!quote.trim())return null;
   take(' (shortened)');
   if(take(sep+'Around: '))field();
   const comment=take(sep+'Instruction: ')?field():'';
   const files=[];
   if(take(sep+'Attachments: ')){do{files.push(field());}while(take(', '));}
   rows.push({path,quote,comment,files,ink:sentInk({heading,quote,comment})});
  }while(s.startsWith((multiline?'\n\n':sep)+'Note ')&&take(multiline?'\n\n':sep));
  if(!pins&&take((multiline?'\n\n':sep)+'Reply: ')){
   if(!s.trim())return null;
   if(multiline)reply=field();
   else{reply=s;s='';}
  }
  const trailer=/^(?:\s*\[(?:image|file): '[^'\n]+'\])+\s*$/;
  // Antigravity can join the sends that waited behind one-line notes to the same record.
  if(!pins&&!multiline&&/^ *\n[^\n]*\S/.test(s)&&!trailer.test(s)){reply=s.slice(s.indexOf('\n')+1);s='';}
  if(s.trim()&&!trailer.test(s))return null;
  if(!pins&&!multiline){
   const at=reply.search(/ \[(?:image|file): '/);
   if(at>=0&&trailer.test(reply.slice(at)))reply=reply.slice(0,at);
  }
  if(!(pins&&rows.length)&&!reply.trim()&&!overall.length&&!rows.some(r=>r.comment.trim()||r.files.length))return null;
 }catch{return null;}
 // Include the comments in the collapsed part as well. Original still owns the wire text.
 onParts?.([...rows.map(row=>row.ink?.words??row.comment),reply]);
 const box=document.createElement('div');box.className='sent-notes';
 function add(parent,type,value,css=''){
  const el=document.createElement(type);el.textContent=value;el.style.cssText=css;parent.append(el);return el;
 }
 const base=p=>p.split(/[\\/]/).pop();
 const attachmentName=value=>base(value.replace(/ \([^()\n]+\)$/u,''));
 // Image N indexes all overall attachments. The Reader only supplies image
 // tiles, ordered as originals, then each note's attachments and crop.
 const imageFile=file=>/\.(?:png|jpe?g|webp|gif)\)$/i.test(file);
 const originals=new Map();
 overall.forEach((file,index)=>{
  if(legacy||imageFile(file))originals.set(index,originals.size);
 });
 for(const r of rows){
  if(!/^Image [1-9]\d*$/.test(r.path)||!(legacy||r.ink||r.quote.startsWith('Image area: pixels ')))continue;
  const index=Number(r.path.slice(6))-1;
  if(originals.has(index))r.original=index;
 }
 const pasted=rows.some(r=>r.original!==undefined);
 if(pasted&&reply)add(box,'div',reply,'white-space:pre-wrap;overflow-wrap:anywhere;margin-bottom:8px');
 let previous='',group=box;
 for(const [i,r] of rows.entries()){
  if(i===3){
   const key=JSON.stringify(identity);
   const more=add(box,'button','','font:inherit;color:inherit;text-decoration:underline;text-underline-offset:3px;background:none;border:0;padding:8px;cursor:pointer');
   more.type='button';
   group=add(box,'div','');group.className='sent-extra';
   function show(open){
    group.hidden=!open;
    more.textContent=open?'Show less':'+'+(rows.length-3)+' more';
    more.setAttribute('aria-expanded',String(open));
   }
   show(expanded?.has(key)??false);
   box.setExpanded=open=>{
    show(open);
    if(open)expanded?.add(key);else expanded?.delete(key);
   };
   more.onclick=e=>{
    e.stopPropagation();
    layout(()=>box.setExpanded(group.hidden),false);
   };
  }
  if(r.original===undefined&&previous!==r.path)add(group,'small',base(r.path),'opacity:.76');
  previous=r.path;
  const card=add(group,'div','','display:flex;gap:9px;margin:6px 0;padding:9px;border-radius:12px;background:color-mix(in srgb,currentColor 7%,transparent)');
  add(card,'b',i+1,'border-radius:50%;background:color-mix(in srgb,currentColor 12%,transparent);text-align:center;width:24px;height:24px;line-height:24px;flex:none');
  const crop=/^(Image area: pixels x0,y0,x1,y1=|Video frame at \d+\.\d+ s, top-left |Model XYZ \()/.test(r.quote);
  const body=add(card,'div','','min-width:0;white-space:pre-wrap;overflow-wrap:anywhere');
  if(crop||legacy){
   card.dataset.crop='';
   if(r.quote.startsWith('Video'))add(body,'small',r.quote.split(',')[0],'opacity:.75');
  }else if(/^PDF area: physical page \d+; rotated CropBox /.test(r.quote)){
   add(body,'small',r.quote.split(' PDF text wholly inside: ')[1]||'PDF · p. '+r.quote.split(' ')[4].split(';')[0],
    'opacity:.75;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden');
  }
  else add(body,'small',r.quote,'opacity:.75;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden');
  // Keep the section coordinates visible alongside its recorded image.
  if(/^(?:(?:Section plane |Slice )[XYZ] = |Orthographic view from )/.test(r.quote)&&r.quote.includes(' Frame: '))card.dataset.crop='';
  if(r.comment)add(body,'div',r.comment);
  for(const f of r.files)add(body,'small',attachmentName(f),'display:block');
  // Leave the original card intact until the image count agrees with the notes.
  const ink=r.ink||(legacy&&r.quote==='Annotated image'?{words:r.comment,ratio:'4/3'}:null);
  if(ink){
   card.dataset.crop='';
   card.showInk=()=>{
    card.style.cssText+=';display:grid;grid-template-columns:24px minmax(0,1fr);align-items:center;gap:8px';
    if(ink.time)card.insertBefore(add(card,'small',ink.time,'opacity:.75'),body);
    body.style.gridColumn='1/-1';
    let words=ink.words;
    if(r.original!==undefined){
     const pins=rows.filter(p=>p.path===r.path&&p.quote.includes('; point x,y=')&&p.comment);
     const labels=pins.map((p,i)=>'#'+(i+1)+' '+p.comment).join('\n');
     if(labels&&(words===labels||words.startsWith(labels+'\n')))words=words.slice(labels.length+1);
    }
    body.textContent=words;body.hidden=!words;
    card.showInk=null;
   };
   card.inkRatio=ink.ratio;
   if(r.original!==undefined){
    card.showInk();
    card.placeholder=add(card,'small','Annotated image','grid-column:1/-1;opacity:.75');
   }
  }
  r.crop=card.dataset.crop!==undefined;
 }
 if(!pasted&&reply)add(box,'div',reply,'margin-top:12px;padding-top:8px;border-top:1px solid color-mix(in srgb,currentColor 20%,transparent);white-space:pre-wrap;overflow-wrap:anywhere');
 overall.forEach((file,i)=>{
  if(!pasted||!originals.has(i))add(box,'small',attachmentName(file),'display:block');
 });
 const originalKey='original:'+JSON.stringify(identity);
 const details=add(box,'details','');
 const toggle=add(details,'summary','');
 toggle.title='Original';toggle.setAttribute('aria-label','Original');
 toggle.append(noteIcon('M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8ZM14 2v6h6M8 12h8M8 16h6'), 'Original',noteIcon('M5 9l7 7 7-7'));
 details.open=expanded?.has(originalKey)??false;
 details.onclick=e=>e.stopPropagation();
 details.ontoggle=()=>{
  if(!details.isConnected)return;
  if(details.open)expanded?.add(originalKey);else expanded?.delete(originalKey);
 };
 const bar=add(details,'span','Sent text');
 const copy=add(bar,'button','');copy.type='button';copy.title='Copy original message';
 copy.append(noteIcon('M10 8h9a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2h-9a2 2 0 0 1-2-2v-9a2 2 0 0 1 2-2ZM15 5V4a1 1 0 0 0-1-1H5a2 2 0 0 0-2 2v9a1 1 0 0 0 1 1h1'));
 const label=add(copy,'span','Copy');
 copy.onclick=async()=>{try{await navigator.clipboard.writeText(raw);label.textContent='Copied';}catch{label.textContent='Select text below';}};
 add(details,'div',raw,'white-space:pre-wrap;overflow-wrap:anywhere;user-select:text');
 box.placeCrops=tiles=>{
  if(pasted){
   let slot=originals.size;
   const crops=[];
   for(const r of rows){
    slot+=r.files.filter(imageFile).length;
    if(r.crop)crops.push(tiles[slot++]);
   }
   if(slot!==tiles.length){
    if(legacy&&tiles.length===1&&rows.at(-1).quote==='Image point')tiles[0].style.display='none';
    return;
   }
   for(const [index,i] of originals)if(rows.some(r=>r.original===index))details.append(tiles[i]);
   placeCrops(box,crops);
   if(legacy)crops.forEach((tile,i)=>{
    if(rows[i].quote==='Image point')tile.style.display='none';
   });
  }else if(!overall.length&&!rows.some(r=>r.files.length))placeCrops(box,tiles);
 };
 return box;
}
// Match the complete generated line AND the annotated page or full-frame receipt.
// The receipt is never used to fetch an image.
function sentInk({heading,quote,comment}){
 const intro='Read the handwritten marks and numbered comments. List the edits by number before revising. Highlights may be for emphasis only. Ask about unclear marks.';
 if(!heading||comment!==intro&&!comment.startsWith(intro+'\n'))return;
 const page=heading.startsWith('Ink · '),sep=page?' · ':' Frame: ',at=quote.lastIndexOf(sep);
 if(at<0||!page&&!quote.endsWith('.'))return;
 const receipt=quote.slice(at+sep.length,page?undefined:-1);
 if(!/^(?:@?(?:\.|\/[^\n]*)\/\.orrery-input-images\/)?[a-f0-9]{32}\.png$/.test(receipt))return;
 const text=quote.slice(0,at),words=comment.slice(intro.length+1);
 if(page){
  if(/^Ink · \d+$/.test(heading)&&text==='Annotated page '+heading.slice(6)||
     heading==='Ink · HTML'&&/^HTML(?: slide \d+)? · step \d+ · \d+×\d+ · scroll -?\d+,-?\d+$/.test(text)||
     heading==='Ink · Markdown'&&/^Markdown · .+ · width \d+ · scroll \d+$/s.test(text))return {words,ratio:'4/3'};
 }else{
  const frame=/^Video frame at (\d+\.\d+) s, top-left x0,y0,x1,y1=0,0,(\d+),(\d+) px of \2x\3\.(?: Video range .+)?$/.exec(text);
  if(frame&&heading.startsWith('Video · ')){
   const t=Math.floor(Number(frame[1]));
   return {words,time:Math.floor(t/60)+':'+String(t%60).padStart(2,'0'),ratio:frame[2]+'/'+frame[3]};
  }
  if(/^(?:Slice [XYZ] = .+ · )?3D view(?: · [+-][XYZ])?$/.test(heading)&&
     /^(?:Slice [XYZ] = .+ )?(?:Orthographic|Solid) view from \(/.test(text))return {words,ratio:'4/3'};
 }
}
// Carry already decoded local previews across the receipt transition.
// No transcript path is ever used as a URL.
function carryCrops(pending,record){
 const original=record?.querySelector('.sent-notes details');
 if(original&&pending?.querySelector('.sent-notes details[open]'))original.open=true;
 if(pending?.querySelector('.sent-notes button[aria-expanded="true"]'))record?.querySelector('.sent-notes')?.setExpanded?.(true);
 const images=pending?.querySelectorAll('.sent-crop img');
 if(!images?.length)return;
 const cards=record?.querySelectorAll('.sent-notes [data-crop]');
 if(cards?.length!==images.length)return;
 cards.forEach((card,i)=>{
  if(!images[i].naturalWidth)return;
  const tile=card.querySelector('.sent-crop');
  if(tile)holdCrop(tile,images[i]);
  else{card.showInk?.();card.insertBefore(images[i].parentElement,card.lastChild);}
 });
}
function holdCrop(tile,old){
 const image=tile.querySelector('img');
 if(!image||image.naturalWidth)return;
 old.style.cssText+=';position:absolute;inset:0';
 tile.style.position='relative';tile.append(old);
 image.addEventListener('load',()=>old.remove(),{once:true});
}
function placeCrops(box,tiles){
 const cards=box?.querySelectorAll('[data-crop]');
 if(!cards?.length||cards.length!==tiles.length)return;
 cards.forEach((card,i)=>{
  const tile=tiles[i];
  card.placeholder?.remove();
  const previous=card.querySelector('.sent-crop');
  previous?.remove();
  tile.classList.add('sent-crop');
  tile.style.cssText='display:block;flex:none;width:54px;height:54px;padding:0;overflow:hidden;border-radius:8px';
  if(card.inkRatio){
   card.showInk?.();
   tile.style.cssText+=';grid-column:1/-1;width:100%;height:auto;aspect-ratio:'+card.inkRatio+';max-height:230px';
  }
  const img=tile.querySelector('img');
  if(img)img.style.cssText='width:100%;height:100%;object-fit:contain';
  if(previous?.querySelector('img')?.naturalWidth)holdCrop(tile,previous.querySelector('img'));
  card.insertBefore(tile,card.lastChild);
 });
}
// End sent notes.
const MAX_BYTES=768*1024,MAX_KEPT=200,PAGE_EVENTS=40,POLL=5000;
const MAX_PREVIEW_BYTES=6*1024*1024,MAX_SIDE=8192,MAX_PIXELS=8000000,REF=/^[a-f0-9]{32}$/;
// Repeating a capture group per quartet can exhaust the regexp stack on large PNGs.
const BASE64=/^[A-Za-z0-9+/]+={0,2}$/;
let capability=null,gen=0,timer=0,name='',baseName='',relayPrefix='',machineSlug='',root=null,list=null,status=null,olderButton=null,retryButton=null;
/* Longer than the relay's 15-second wait for cockpit, so its own answer arrives first. */
const WAIT=20000;
/* Poll and Show older each own a controller, so neither aborts the other. */
const controllers={poll:null,older:null,newer:null,preview:null};
let panel=null,saveUrl='',previewFocus=null,previewRequest=null,previewRetry=false,documentReading=null,documentQuoting=null;
let events=[],seen=new Set(),older=null,pending=[],failures=0,olderLoad=null,following=true,savedTop=0;
const pendingRows=new WeakMap(),matchedSends=new Set(),expandedNotes=new Set();
const eventRows=new Map(),shownBoxes=new Map(),renderedFiles=new Map();
const replyMotion=()=>window.OrreryReaderReplyMotion;
let lastRecordPoll=null;
let displayedPoll=null;
let recordVersion=0,recordConfirmed=false,replySelection=null;
let latestPage=[];
let finder=null,detached=false,newer=null,newerLoad=null; // An older part opened by Find. New messages wait in latestPage.
let record=null; // An ended conversation, or one on another computer, read in place of this one's rows.
let spoken=null;  // The prompt whose replies are being read aloud.
const referenceCards=new WeakMap();
const referenceClock=new Intl.DateTimeFormat('en-GB',{hour:'2-digit',minute:'2-digit',hourCycle:'h23'});
const missingReference='The quoted message is not in the loaded part of this conversation.';
let referenceSerial=0,referenceJump=null,referenceFlash=null,referenceTimer=0;
function dismissReferenceSelection(){replySelection?.remove();replySelection=null;}
function selectionInRecord(){const selection=window.getSelection?.();return !!(selection?.toString()&&list?.contains(selection.anchorNode));}
let reading=null,readChoice=null;
// A workspace and its same-origin Reader panes share one playback owner.
// workspace.js binds the pane after this script has loaded.
const playbackHost=()=>window.OrreryMobilePane?.parent||window;
document.addEventListener('reader-voice-start',()=>playbackHost().readerPlayback?.abort());
function stopReading(){
 reading?.abort();reading=null;
}
function readButton(label){
 const b=make('button','icon-button read-choice');b.type='button';b.title=label;b.setAttribute('aria-label',label);
 const ns='http://www.w3.org/2000/svg',svg=document.createElementNS(ns,'svg'),path=document.createElementNS(ns,'path');
 svg.setAttribute('viewBox','0 0 24 24');svg.setAttribute('class','mobile-icon');svg.setAttribute('aria-hidden','true');
 path.setAttribute('d','M3 9h4l5-4v14l-5-4H3zM16 8q4 4 0 8M19 5q7 7 0 14');
 svg.append(path);b.append(svg);
 return b;
}
async function listen(host,source,getViewer,range,reply){
 stopReading();
 const audioHost=playbackHost();
 audioHost.readerPlayback?.abort();
 const control=new AbortController(),signal=control.signal;
 if(!reply)reading=control;
 else{
  reply.paint(true);reply.onclick=()=>control.abort();
  signal.addEventListener('abort',()=>reply.paint(false));
 }
 audioHost.readerPlayback=control;
 const bar=make('div','read-bar'),note=make('span','','Preparing…'),exit=previewButton('','close','Stop reading');
 if(reply)control.replyBar=bar;
 note.setAttribute('role','status');
 exit.title='Stop reading';exit.setAttribute('aria-label',exit.title);exit.onclick=()=>control.abort();
 bar.append(note,exit);host.prepend(bar);
 const observer=new MutationObserver(()=>{if(!source.isConnected||!bar.isConnected)control.abort();});
 if(!reply){
  observer.observe(host,{childList:true,subtree:true});
  host.addEventListener('close',()=>control.abort(),{signal});
 }
 signal.addEventListener('abort',()=>{
  if(audioHost.readerPlayback===control)delete audioHost.readerPlayback;
  if(reading===control)reading=null;
  observer.disconnect();bar.remove();
 });
 if(audioHost.readerVoiceBusy?.()||[...audioHost.document.querySelectorAll('.workspace-reader-frame')].some(f=>f.contentWindow?.readerVoiceBusy?.())){
  note.textContent='Finish voice input or Converse first.';return;
 }
 if(range&&CSS.highlights){
  CSS.highlights.set('reader-passage',new Highlight(range));
  signal.addEventListener('abort',()=>CSS.highlights.delete('reader-passage'));
 }
 try{
  const {play}=await import('/read_aloud.js');
  if(!signal.aborted)await play({bar,note,exit,signal,getViewer,selection:!!range||!!reply,agent:name,reply:!!reply});
 }catch{
  if(signal.aborted)return;
  CSS.highlights?.delete('reader-passage');
  note.textContent='Reading unavailable. Check the computer’s voice setup.';
  bar.replaceChildren(note,exit);
 }
}
function selectionReading(){
 const s=getSelection(),parent=n=>n?.nodeType===1?n:n?.parentElement;
 const scope=n=>parent(n)?.closest('.pdf-viewer-pages,.conversation-preview-markdown,[data-id] .conversation-text');
 const source=scope(s?.anchorNode);
 if(!source||(!root?.contains(source)&&!source.closest('.conversation-pdf-viewer'))||s.isCollapsed||source!==scope(s.focusNode)||!window.OrreryMobileTerminal?.inputAvailable?.()||!s.toString().trim()){
  readChoice?.remove();readChoice=null;return;
 }
 const host=source.closest('.conversation-pdf-viewer,.conversation-preview,.conversation');
 if(!host)return;
 const text=s.toString().trim();
 const button=readChoice??=readButton('Read selection');
 button.classList.add('read-selection');
 button.onpointerdown=e=>e.preventDefault();
 button.onmousedown=e=>e.preventDefault();
 button.onclick=()=>{
  if(!source.isConnected||!s.rangeCount)return;
  const range=s.getRangeAt(0).cloneRange();
  s.removeAllRanges();
  listen(host,source,api=>api.textViewer([{text}]),range);
 };
 if(button.parentElement!==host)host.append(button);
 const box=s.getRangeAt(0).getBoundingClientRect();
 button.style.left=Math.max(8,Math.min(box.left,innerWidth-52))+'px';
 button.style.top=Math.min(box.bottom+20,innerHeight-52)+'px';
}
document.addEventListener('selectionchange',selectionReading);
function selectionReply(){
 const selection=window.getSelection?.(),terminal=window.OrreryMobileTerminal;
 if(!root?.isConnected||!recordConfirmed||!terminal?.canReference?.()||!selection?.rangeCount||!selection.toString().trim()){dismissReferenceSelection();return;}
 const range=selection.getRangeAt(0),parent=node=>node?.nodeType===1?node:node?.parentElement;
 const start=parent(range.startContainer)?.closest('.conversation-text'),end=parent(range.endContainer)?.closest('.conversation-text');
 if(!start||start!==end||!list.contains(start)){dismissReferenceSelection();return;}
 if([...start.querySelectorAll('button,.conversation-code-head')].some(node=>range.intersectsNode(node))){dismissReferenceSelection();return;}
 const row=start.closest('[data-id]'),event=events.find(e=>e.id===row?.dataset.id);
 if(!event||event.kind!=='text'||!['user','assistant'].includes(event.role)){dismissReferenceSelection();return;}
 const box=range.getBoundingClientRect(),viewport=window.visualViewport;
 const top=box.bottom+10,bottom=(viewport?.offsetTop||0)+(viewport?.height||innerHeight);
 if(box.bottom<=list.getBoundingClientRect().top||top+44>bottom-8){dismissReferenceSelection();return;}
 const heldRoot=root,version=recordVersion,agent=name;
 const value={agent,role:event.role,ts:event.ts,eventId:event.id,text:selection.toString(),
  isCurrent:()=>root===heldRoot&&recordConfirmed&&recordVersion===version&&events.includes(event)};
 const button=replySelection||make('button','reader-selection-reference','Reply with reference');button.type='button';
 button.style.left=Math.max(12,Math.min(box.left,innerWidth-238))+'px';button.style.top=top+'px';
 button.onpointerdown=event=>event.preventDefault();button.onmousedown=event=>event.preventDefault();
 button.onclick=()=>terminal.reference(value,()=>{
  selection.removeAllRanges();dismissReferenceSelection();
 });
 if(!replySelection)document.querySelector('#terminal-sheet').append(button);replySelection=button;
 if(readChoice?.parentElement===root){
  const rect=button.getBoundingClientRect();
  readChoice.style.left=rect.right+4+'px';readChoice.style.top=rect.top+'px';
 }
}
document.addEventListener('selectionchange',selectionReply);
window.addEventListener('resize',selectionReply);
window.visualViewport?.addEventListener('resize',selectionReply);
let mailResize=null,mailWidth=0,recordHeight=0;
let toolGroups=[],toolGroupFor=new Map(),toolSerial=0;
let stepView=null,provider='';
function stepContext(a=window.OrreryMobileAgent?.forName(name)){
 const running=a?.running===true&&!a.stale;
 const compacting=running&&a.readerPhase==='compacting';
 return {running,act_state:a?.displayState??a?.state,work_disp:a?.workDisplay,
  reader_phase:compacting?'compacting':'',reader_phase_elapsed:compacting?a.readerPhaseElapsed:''};
}
function stepsVisible(){return !!root?.isConnected&&!document.hidden;}
const thumbnails=new Map();let thumbnailObserver=null;
const mailFullControllers=new Set();
function abortMailFull(){for(const c of mailFullControllers)c.abort();mailFullControllers.clear();}
const messages={
 peer_relay_unavailable:'Remote machine is offline or unreachable.',
 remote_history_disabled:'History is disabled on the remote machine.',
 history_unconfirmed:'This agent’s record is not verified as its own, so history stays hidden.',
 history_stale:'The verified record predates this launch, so history stays hidden.',
 find_busy:'Another search is running. Try again in a moment.',
 agent_unavailable:'This agent is not in the current record list.',
 provider_unavailable:'History is not available for this kind of agent.',
 dashboard_upgrade_required:'Update Telemetry to read this agent’s history.',
 claude_next_phase:'History is not available for this agent yet.',
 invalid_binding:'The record could not be verified.',
 history_unreadable:'The record could not be read.',
 record_too_large:'The latest record is too large to show.',
 page_expired:'Older page expired. Showing the latest page.',
 history_slow:'Taking longer than usual. Retrying, or tap Retry.',
 older_slow:'Older messages are taking longer than usual. Tap Show older again.',
 omitted:'Some messages are omitted here: too long to show or not loadable.',
 kept_limit:'Showing the latest 200 messages. Older messages are not loaded.',
};
const previewMessages={
 preview_expired:'This preview link expired. Reopen the conversation and tap the file again.',
 preview_pixel_limit:'Preview exceeds the 8-megapixel limit.',
 preview_too_large:'Too large to preview on the phone. Open it on the computer.',
 office_missing:'Install LibreOffice on the computer that holds this file.',
 office_timeout:'Conversion timed out. Open LibreOffice once on that computer, then try again.',
 office_locked:'Save a copy without a password to preview this file.',
 office_failed:'LibreOffice could not convert this file. Check that it opens without a password.',
 office_pending:'Preparing PDF with LibreOffice…',
 preview_type_denied:'This kind of file cannot be previewed.',
 preview_not_text:'This kind of file cannot be previewed.',
 preview_text_too_large:'Too large to preview on the phone. Open it on the computer.',
 preview_not_found:'This file is no longer there.',
 preview_unavailable:'Could not open this file. Check that it still exists and is accessible on the computer.',
 preview_card_missing:'No matching file card here. Load earlier messages or ask the agent to share this file.',
 preview_path_denied:'Not previewable: outside the agent’s folders.',
 preview_permission_denied:'OS permissions do not allow reading this file.',
 preview_changed:'The file changed while it was read. Tap again.',
 history_slow:'Taking longer than usual. Tap the file again.',
};
const diffMessages={
 diff_expired:'Diff expired. Reopen the conversation and try again.',
 diff_too_large:'Too long to show here',
 diff_changed:'The record changed. Reopen the conversation.',
 history_slow:'Taking longer than usual. Tap again to retry.',
};
const commandMessages={
 detail_expired:'Command link expired. Reopen the conversation and try again.',
 detail_too_large:'Too long to show here',
 detail_changed:diffMessages.diff_changed,
 history_slow:diffMessages.history_slow,
};
async function enabled(prefix=''){
 if(!prefix&&capability!==null)return capability;
 try{
  const r=await fetch((prefix||'')+'/view/history',{credentials:'same-origin',cache:'no-store',referrerPolicy:'no-referrer'});
  if(!r.ok&&![401,403,404,405,410].includes(r.status))return false;
  const v=r.ok?await r.json():null;
  if(r.ok&&typeof v?.enabled!=='boolean')return false;
  const ok=v?.enabled===true;
  if(!prefix)capability=ok;
  return ok;
 }catch(_){return false;}
}
const source=()=>record||{prefix:relayPrefix,key:baseName};
async function fetch(url,options){
 const owner=root,response=await window.fetch(url,options);
 if(owner===root&&!options?.signal?.aborted&&[401,403].includes(response.status)){closePreview();forgetPreview();}
 return response;
}
const temporaryFailure=code=>['history_slow','history_unavailable','dashboard_unavailable','peer_relay_unavailable'].includes(code);
async function request(token,slot,external){
 controllers[slot]?.abort();const c=new AbortController();controllers[slot]=c;let late=false;const t=setTimeout(()=>{late=true;c.abort();},WAIT);
 try{
  const from=slot==='poll'||slot==='imageRenew'?{prefix:relayPrefix,key:baseName}:source();
  const r=await fetch(from.prefix+'/view/conversation?name='+encodeURIComponent(from.key)+(token?'&page='+token:''),
   {credentials:'same-origin',cache:'no-store',referrerPolicy:'no-referrer',signal:external?AbortSignal.any([external,c.signal]):c.signal});
  if(r.status===401||r.status===403)return {ok:false,error:'denied'};
  const raw=await r.text();if(new TextEncoder().encode(raw).length>MAX_BYTES)throw Error('unavailable');
  const v=JSON.parse(raw);if(r.status===410)return {ok:false,error:'page_expired'};
  if(slot!=='imageRenew'&&relayPrefix&&r.status===404&&v?.error==='not_found'){
   try{
    const hr=await fetch(relayPrefix+'/view/history',{credentials:'same-origin',cache:'no-store',referrerPolicy:'no-referrer',signal:c.signal});
    const hv=hr.ok?await hr.json():null;
    if(hv&&hv.enabled===false)return {ok:false,error:'remote_history_disabled'};
   }catch(_){}
  }
  if(!v||typeof v!=='object')throw Error('unavailable');
  if(v.ok===true&&v.agent!==from.key)return {ok:false,error:'invalid_agent'};
  if(v.ok===true&&(!Array.isArray(v.events)||v.events.length>PAGE_EVENTS))throw Error('unavailable');
  // Search can open another agent's record, so each page answers for its own messages.
  if(v.ok===true)for(const e of v.events)e.oneSend=['claude','codex','dsh','hermes'].includes(v.provider);
  // Compare the bounded response as received, including edits under existing IDs.
  if(slot==='poll'&&v.ok===true)v.wire=raw;
  return v;
 }catch(e){
  // A request replaced by a newer one of the same kind is not a failure;
  // the newer one owns the retry timer.
  if(c.signal.aborted&&!late)e.superseded=true;if(late)e.slow=true;throw e;
 }finally{clearTimeout(t);if(controllers[slot]===c)controllers[slot]=null;}
}
async function loadStepDetail(kind,ref,signal){
 const command=kind==='detail',unavailable=command?'Command unavailable':'Diff unavailable';
 if(!recordConfirmed||!REF.test(ref))throw Error(unavailable);
 const controller=new AbortController(),abort=()=>controller.abort();
 signal.addEventListener('abort',abort,{once:true});
 const timer=setTimeout(abort,WAIT);
 try{
  const route=source().prefix+(command?'/view/conversation/detail':'/view/conversation/diff');
  const messages=command?commandMessages:diffMessages;
  const response=await fetch(route+'?name='+encodeURIComponent(source().key)+'&ref='+ref,
   {credentials:'same-origin',cache:'no-store',referrerPolicy:'no-referrer',signal:controller.signal});
  const raw=await response.text();
  const maxBytes=command?(8+64)*1024*6+1024:64*1024;
  if(new TextEncoder().encode(raw).length>maxBytes)throw Error(messages[kind+'_too_large']);
  const value=JSON.parse(raw);
  if(!response.ok||value?.ok!==true){
   const code=value?.error;
   throw Error(Object.hasOwn(messages,code)?messages[code]:unavailable);
  }
  const valid=command?
    (value.kind==='command'&&typeof value.command==='string'&&typeof value.output==='string')||
    (value.kind==='tool'&&typeof value.input==='string'&&(value.output===null||typeof value.output==='string')):
    typeof value.path==='string'&&typeof value.new_file==='boolean'&&Array.isArray(value.hunks);
  if(!valid||typeof value.truncated!=='boolean')throw Error(unavailable);
  return value;
 }finally{clearTimeout(timer);signal.removeEventListener('abort',abort);}
}
function clock(ts){const d=new Date(ts);return Number.isFinite(d.getTime())?d.toLocaleTimeString('en-GB',{hour:'2-digit',minute:'2-digit'}):'';}
const markdown=()=>window.OrreryConversationMarkdown;
function paintSpeaker(head){
 const recorded=head.dataset.model||'',profile=window.OrreryMobileProfile?.forName(name,recorded),model=recorded||profile?.model||'';
 const key=JSON.stringify([name,model,profile?.provider,profile?.locality]);if(head.dataset.profile===key)return;head.dataset.profile=key;
 const face=window.OrreryMobileProfile?.face(record?.agent||name,recorded);head.querySelector('.conversation-avatar')?.remove();
 if(face){face.classList.add('conversation-avatar');head.prepend(face);}
 head.querySelector('.conversation-speaker-name').textContent=record?.agent||baseName||name;
}
let playbackButton=null;
const playableReplies=new WeakMap();
function paintPlayback(head){
 head.querySelector('.voice-button')?.remove();
 const text=playableReplies.get(head);
 if(text&&playbackButton)head.append(playbackButton(text));
}
function setVoicePlayback(factory){
 if(playbackButton===factory)return;
 playbackButton=factory;
 list?.querySelectorAll('.conversation-byline').forEach(paintPlayback);
}
function speaker(e){
 const head=make('div','conversation-byline');head.dataset.model=typeof e.model==='string'?e.model:'';
 head.append(make('span','conversation-speaker-name'));
 const at=clock(e.ts);if(at){const time=make('time','conversation-speaker-time',at);time.dateTime=e.ts;head.append(time);}
 if(e.variant!=='update'&&e.text?.trim())playableReplies.set(head,e.text.trim());
 paintSpeaker(head);paintPlayback(head);return head;
}
function refreshProfiles(){
 if(!list)return;
 let mailChanged=false;
 list.querySelectorAll('.conversation-byline').forEach(paintSpeaker);
 for(const mark of list.querySelectorAll('.conversation-mail-mark')){
  const peer=mark.closest?.('.conversation-mail-peer');if(peer)peer.disabled=!window.OrreryMobileProfile?.forName(mark.dataset.peerName);
  const p=window.OrreryMobileProfile?.forName(mark.dataset.peerName),key=JSON.stringify(p)||'';if(mark.dataset.profile===key)continue;mark.dataset.profile=key;mailChanged=true;
  const face=p&&window.OrreryMobileProfile?.face(mark.dataset.peerName);mark.replaceChildren();mark.hidden=!face;if(face){face.classList.add('conversation-avatar');mark.append(face);}
 }
 if(mailChanged)layoutMailRoutes();
}
function peerWidth(peer){
 const mark=peer.querySelector('.conversation-mail-mark'),label=peer.querySelector('.conversation-mail-peer-name');
 return label.scrollWidth+(mark.hidden?0:mark.getBoundingClientRect().width+5);
}
function layoutMailThread(card){
 const line=card.querySelector('.conversation-mail-thread'),avatar=card.querySelector('.conversation-mail-sender .conversation-avatar');
 if(card.getAttribute('aria-expanded')!=='true'||!avatar){
  if(!line.hidden)line.hidden=true;
  if(card.classList.contains('is-threaded'))card.classList.remove('is-threaded');
  return;
 }
 // Keep the body's inset while measuring: removing it can clamp scrollTop.
 const box=card.getBoundingClientRect(),face=avatar.getBoundingClientRect();
 if(!face.width)return;
 const x=face.left+face.width/2-box.left,inset=(x+16)+'px',left=(x-.5)+'px',top=(face.bottom-box.top+3)+'px';
 if(card.style.getPropertyValue('--mail-thread-inset')!==inset)card.style.setProperty('--mail-thread-inset',inset);
 if(line.style.left!==left)line.style.left=left;
 if(line.style.top!==top)line.style.top=top;
 if(!card.classList.contains('is-threaded'))card.classList.add('is-threaded');
 if(line.hidden)line.hidden=false;
}
function layoutMailRoutes(){
 if(!list?.isConnected)return;
 for(const route of list.querySelectorAll('.conversation-mail-route')){
  const head=route.parentElement,recipients=head.querySelector('.conversation-mail-recipients'),peers=[...recipients.querySelectorAll('.conversation-mail-peer')];
  recipients.dataset.mode=peers.length===1?'single':'names';peers.forEach(p=>p.hidden=false);
  if(peers.length<=1)continue;
  const sender=route.querySelector('.conversation-mail-sender'),chevron=route.querySelector('.conversation-mail-chevron').getBoundingClientRect().width,arrow=route.querySelector('.conversation-mail-arrow').getBoundingClientRect().width,time=head.querySelector('.conversation-mail-time'),gap=parseFloat(getComputedStyle(head).columnGap)||0;
  const needed=peers.reduce((sum,p)=>sum+peerWidth(p),0)+(peers.length-1)*6;
  const inline=peerWidth(sender)+chevron+arrow+12+needed+(time?2:1)*gap+(time?time.getBoundingClientRect().width:0);
  if(inline>head.clientWidth)recipients.dataset.mode='wrap';
 }
 for(const card of list.querySelectorAll('.conversation-mail'))layoutMailThread(card);
}
// The bundled renderer ends a bare path at Japanese punctuation. Backticks
// bound an inline code span, so the whole value is one path candidate: the
// server links the longest prefix that exists and a trailing argument stays
// text. Fenced code and link labels keep their previous text.
function inlineCodePaths(host){
 for(const node of host.children||[]){
  if(node.tagName==='PRE'||node.tagName==='A')continue;
  if(node.tagName!=='CODE'){inlineCodePaths(node);continue;}
  const value=node.textContent;
  if(!/^(?:~\/|\/(?!\/))/.test(value)||value.length<=1||value.length>2000||/[\x00-\x1f\x7f]/.test(value))continue;
  const candidate=make('span');candidate.dataset.pathCandidate=value;candidate.textContent=value;
  node.replaceChildren(candidate);
 }
}
function body(text,assistant=false,images,user=false,renderOptions={}){
 const box=make('div','conversation-text'),m=markdown();
 if(m&&assistant){
  m.renderDocument(text,box,{codeControls:true,...renderOptions});
  inlineCodePaths(box);
  renderMarkdownImages(box,images,m,{barePaths:true});
  if(m.observePaths){
   m.observePaths(box,{probePaths:async texts=>(await pathRequest({texts})).paths});
   box.addEventListener('click',event=>{
    const link=event.target.closest?.('a[data-local-path]');
    if(!link||!box.contains(link))return;
    event.preventDefault();event.stopPropagation();
    const path=link.dataset.localPath;
    const id=link.closest('[data-id]')?.dataset.id;
    openPreview({path,label:path.split('/').pop(),event:id,format:!source().prefix&&/\.html$/i.test(path)?'html':undefined});
   });
  }
 }
 else if(m)m.renderText(text,box,user);else box.textContent=text;
 return box;
}
function replyReference(text,withAttachments=false){
 if(typeof text!=='string'||!text.startsWith('Reference: '))return null;
 // A passage of a document. formatQuote leaves no bar in a field, so the first marker starts the reply.
 const passage=/^Reference: [^|\n]+? · document \| File: ("[^|]+")(?: \| Heading: "[^|]+")? \| Quote: ("[^|]+")(?: \(shortened\))? \| Reply:(?: ([^]*)|(\r?\n[^]*))?$/.exec(text);
 if(passage){
  const reply=passage[3]??passage[4]??'';
  try{return reply.trim()||withAttachments?{path:JSON.parse(passage[1]),quote:JSON.parse(passage[2]),reply}:null;}catch(_){return null;}
 }
 const lines=text.replace(/\r\n?/g,'\n').split('\n');
 // The mobile prepare/confirm contract carries a single-line header with a JSON string for the quote; its reply may contain newlines.
 const oneLine=/^Reference: (.+?) \| Recorded message: (\S+) \| Quote: ("(?:[^"\\\x00-\x1f]|\\.)*") \| Reply:(?: (.*))?$/.exec(lines[0]);
 const fields=(oneLine?oneLine[1]:lines[0].slice(11)).split(' · '),[agent,role,ts]=fields;
 const id=oneLine?oneLine[2]:/^Recorded message: (\S+)$/.exec(lines[1]||'')?.[1];
 if(!id||!agent||agent.trim()!==agent||!/^\S+$/.test(role||'')||fields.length<2||fields.length>3)return null;
 if(ts!==undefined&&(!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/.test(ts)||!Number.isFinite(Date.parse(ts))))return null;
 let quote,reply;
 if(oneLine){
  try{quote=JSON.parse(oneLine[3]);}catch(_){return null;}
  reply=[oneLine[4]??'',...lines.slice(1)].join('\n');
 }else{
  let end=2;
  while(lines[end]?.startsWith('> '))end++;
  if(end===2||lines[end]!=='')return null;
  quote=lines.slice(2,end).map(line=>line.slice(2)).join('\n');
  reply=lines.slice(end+1).join('\n');
 }
 return quote.trim()&&(reply.trim()||oneLine&&withAttachments)?{agent,ts,id,quote,reply}:null;
}
function referenceRow(id){
 const target=list?.querySelector('[data-id="'+CSS.escape(id)+'"]');
 return target&&(!target.closest('[hidden]')||toolGroupFor.has(id))?target:null;
}
function updateReferenceCards(){
 for(const card of list.querySelectorAll('.conversation-reply-reference')){
  const ref=referenceCards.get(card);
  if(!ref)continue;
  const available=recordConfirmed&&(referenceRow(ref.id)||older&&events.length<MAX_KEPT&&older!==ref.failedCursor);
  card.setAttribute('aria-disabled',String(!available));
  card.title=ref.label+'\n'+ref.quote+(available?'':'\n\n'+missingReference);
  card.setAttribute('aria-label',available?'Jump to '+ref.label:ref.label+'. '+missingReference);
 }
}
function clearReferenceFlash(){
 clearTimeout(referenceTimer);referenceFlash?.classList.remove('conversation-reference-target','conversation-find-landed');referenceFlash=null;
}
async function jumpReference(card,ref){
 if(referenceJump||card.getAttribute('aria-disabled')==='true')return;
 const g=gen,version=recordVersion,cursors=new Set();
 const current=()=>g===gen&&version===recordVersion&&recordConfirmed&&list?.isConnected&&list.contains(card);
 referenceJump=card;card.setAttribute('aria-busy','true');
 try{
  let target=referenceRow(ref.id);
  while(!target&&older&&events.length<MAX_KEPT&&!cursors.has(older)&&cursors.size<MAX_KEPT){
   cursors.add(older);
   const loaded=await loadOlder();
   if(!current())return;
   target=referenceRow(ref.id);
   if(!loaded)break;
  }
  if(!current())return;
  if(!target){ref.failedCursor=older;return;}
  const group=toolGroupFor.get(ref.id);if(group&&!group.open)setToolGroupOpen(group,true);
  const inset=parseFloat(getComputedStyle(list).scrollPaddingTop)||0;
  list.scrollTop+=target.getBoundingClientRect().top-list.getBoundingClientRect().top-inset;
  following=atBottom();savedTop=list.scrollTop;
  target.tabIndex=-1;target.focus({preventScroll:true});
  clearReferenceFlash();referenceFlash=target;target.classList.add('conversation-reference-target');
  referenceTimer=setTimeout(clearReferenceFlash,1550);
 }finally{
  if(referenceJump===card)referenceJump=null;
  card.removeAttribute('aria-busy');if(current())updateReferenceCards();
 }
}
function resolvePeerName(raw){
 const value=typeof raw==='string'?raw.trim():'';
 if(!value||value==='unknown')return '';
 const at=value.lastIndexOf('@');
 if(at>0){
  const base=value.slice(0,at),label=value.slice(at+1).toLowerCase();
  const local=window.OrreryMobileProfile?.localMachine?.();
  const localLabel=local?String(local.slug||local.name||local.peer_id||'').toLowerCase():'';
  if(localLabel&&label===localLabel&&base&&window.OrreryMobileProfile?.forName(base))return base;
  return window.OrreryMobileProfile?.forName(value)?value:'';
 }
 // In another machine's conversation, an unqualified Mail peer belongs to
 // that machine first; a same-name local agent is only the fallback.
 if(machineSlug){
  const qualified=value+'@'+machineSlug;
  if(window.OrreryMobileProfile?.forName(qualified))return qualified;
 }
 return window.OrreryMobileProfile?.forName(value)?value:'';
}
// A line like a quoted message, with nothing to jump to.
function referenceLine(name,text){
 const line=make('div','conversation-reply-reference');line.setAttribute('aria-disabled','true');line.title=name+'\n'+text;
 line.append(make('span','conversation-reply-reference-agent',name),
  make('span','conversation-reply-reference-quote',text.trimStart().split('\n',1)[0].trimEnd()));
 return line;
}
function referenceCard(ref){
 if(ref.path)return referenceLine(ref.path.split(/[\\/]/).pop(),ref.quote);
 const card=make('button','conversation-reply-reference');
 card.type='button';
 const at=ref.ts?referenceClock.format(Date.parse(ref.ts)):'';
 const resolvedRefAgent=(ref.agent===name||ref.agent===baseName)?name:resolvePeerName(ref.agent);
 const portrait=resolvedRefAgent
  ?window.OrreryMobileProfile?.face(resolvedRefAgent)
  :(/^[A-Za-z0-9_-]{1,64}$/.test(ref.agent)&&window.OrreryMobileProfile?.face(ref.agent));
 const avatar=portrait||make('span','face');
 if(!portrait)avatar.append(make('span','initials',Array.from(ref.agent)[0]));
 avatar.classList.add('conversation-avatar');avatar.setAttribute('aria-hidden','true');
 const agentLabel=make('span','conversation-reply-reference-agent',ref.agent);
 const quote=make('span','conversation-reply-reference-quote',ref.quote.trimStart().split('\n',1)[0].trimEnd());
 quote.id='reader-reply-quote-'+(++referenceSerial);card.setAttribute('aria-describedby',quote.id);
 const arrow=make('span','conversation-reply-reference-icon','↗');arrow.setAttribute('aria-hidden','true');
 ref.label='quoted message from '+ref.agent+(at?' at '+at:'');
 referenceCards.set(card,ref);card.append(avatar,agentLabel,quote,arrow);card.onclick=()=>jumpReference(card,ref);
 return card;
}
const MAIL_PREVIEW_PREFIX=/^\s*Body preview:\s*/;
const MAIL_PREVIEW_TRAILER=/\s*(?:(?:\.{3}|…)\s*)?(?:Call the ORRERY Mail fetch_inbox tool to read the rest\.|Fetch inbox to read the rest\.)\s*$/;
const MAIL_FETCH_ONLY=/^\s*(?:Please call the ORRERY Mail fetch_inbox tool to read it\.|Please call fetch_inbox to read it\.)\s*$/;
function normalizeMailCard(m){
 let coverage=typeof m?.coverage==='string'?m.coverage:'unavailable';
 let text=typeof m?.body==='string'?m.body:'';
 const truncated=m?.truncated===true||m?.body_truncated===true;
 if(MAIL_FETCH_ONLY.test(text)){text='';coverage='unavailable';}
 else{
  let hit=false;
  if(MAIL_PREVIEW_PREFIX.test(text)){text=text.replace(MAIL_PREVIEW_PREFIX,'');hit=true;}
  if(MAIL_PREVIEW_TRAILER.test(text)){text=text.replace(MAIL_PREVIEW_TRAILER,'');hit=true;}
  if(hit||(m?.body_truncated===true&&coverage==='complete'))coverage='preview';
 }
 const incomplete=coverage==='preview'||coverage==='unavailable'||truncated;
 return {...m,coverage,body:text,truncated,incomplete};
}
function normMailText(value){return String(value||'').replace(/\s*⏎\s*/g,' ').replace(/\s+/g,' ').trim();}
function mailSubjectMatches(recorded,fetched){
 const a=normMailText(recorded),b=normMailText(fetched);
 if(!a||a==='(no subject)')return true;
 return b===a||b.startsWith(a)||a.startsWith(b);
}
function splitMailAddress(value){
 const s=String(value||'').trim(),at=s.lastIndexOf('@');
 return at>0?{base:s.slice(0,at),label:s.slice(at+1)}:{base:s,label:''};
}
function mailLookupRoute(m){
 const local=window.OrreryMobileProfile?.localMachine?.()||null;
 const localSlug=local?String(local.slug||local.peer_id||local.name||''):'';
 const localLabels=local?[local.slug,local.name,local.peer_id].filter(Boolean).map(x=>String(x).toLowerCase()):[];
 const ownSlug=machineSlug||localSlug;
 const isOwnLabel=label=>{
  if(!label)return true;
  const low=label.toLowerCase();
  return machineSlug?low===machineSlug.toLowerCase():localLabels.includes(low);
 };
 const stripOwn=raw=>{
  const p=splitMailAddress(raw);
  if(!p.base||p.base==='unknown')return '';
  return isOwnLabel(p.label)?p.base:(p.base+'@'+p.label);
 };
 const rawSender=m.sender||(m.direction==='sent'?baseName:'');
 if(m.direction==='received'){
  const a=stripOwn(rawSender),b=baseName;
  if(!a||!b)return null;
  return {prefix:relayPrefix,a,b,direction:a===b?'both':'forward'};
 }
 const targets=(Array.isArray(m.recipients)?m.recipients:[]).filter(r=>typeof r==='string'&&r.trim()&&r.trim()!=='unknown');
 if(!targets.length)return null;
 const sameTarget=targets.find(r=>isOwnLabel(splitMailAddress(r).label));
 const chosen=sameTarget||targets[0],tp=splitMailAddress(chosen),sp=splitMailAddress(rawSender);
 if(!sp.base||sp.base==='unknown'||!tp.base)return null;
 if(isOwnLabel(tp.label)){
  const a=stripOwn(rawSender),b=tp.base;
  return {prefix:relayPrefix,a,b,direction:a===b?'both':'forward'};
 }
 const qualifiedSender=ownSlug?(sp.base+'@'+ownSlug):sp.base;
 if(localLabels.includes(tp.label.toLowerCase())){
  return {prefix:'',a:qualifiedSender,b:tp.base,direction:qualifiedSender===tp.base?'both':'forward'};
 }
 const remoteSlug=window.OrreryMobileProfile?.target?.(chosen)?.machineSlug||tp.label;
 return {prefix:'/view/peer-relay/'+encodeURIComponent(remoteSlug),a:qualifiedSender,b:tp.base,
  direction:qualifiedSender===tp.base?'both':'forward'};
}
// The Mail id the notification carried (#949). Only it identifies the Mail:
// a nearby Mail with the same subject or preview is never a substitute.
function mailMessageId(m){
 const id=m?.message_id;
 return Number.isSafeInteger(id)&&id>0?String(id):'';
}
async function fetchFullMail(m,ts,signal){
 const route=mailLookupRoute(m),id=mailMessageId(m);
 if(!route||!id)throw Error('Full Mail unavailable.');
 const tsSec=typeof ts==='string'&&ts?Date.parse(ts)/1000:NaN;
 if(!Number.isFinite(tsSec))throw Error('Full Mail unavailable.');
 const windows=(Date.now()/1000-tsSec>82800)?['all']:['day','all'];
 const readJson=async url=>{
  const response=await fetch(url,{credentials:'same-origin',cache:'no-store',referrerPolicy:'no-referrer',signal});
  let data=null;
  try{data=await response.json();}catch(_){}
  if(response.status===503&&data?.error==='peer_relay_unavailable')throw Error('Other machine unavailable.');
  return {status:response.status,ok:response.ok,data};
 };
 for(const win of windows){
  const query=new URLSearchParams({window:win,a:route.a,b:route.b,direction:route.direction});
  const listed=await readJson(route.prefix+'/view/mail?'+query);
  if(listed.status===404&&win==='day'&&windows.length>1)continue;
  if(!listed.ok||!Array.isArray(listed.data?.events))throw Error(route.prefix?'Other machine unavailable.':'Full Mail unavailable.');
  if(listed.data.next_cursor){
   const oldest=listed.data.events.reduce((min,ev)=>{
    const at=Number(ev?.event_at);
    return Number.isFinite(at)&&(min===null||at<min)?at:min;
   },null);
   if(oldest!==null&&oldest>=tsSec-600)throw Error('Full Mail unavailable.');
  }
  let candidates=listed.data.events.filter(ev=>ev&&typeof ev.key==='string'
   &&Math.abs((ev.event_at||0)-tsSec)<=600);
  if(candidates.length>20)throw Error('Full Mail unavailable.');
  candidates=candidates.slice().sort((x,y)=>{
   const dx=Math.abs((x.event_at||0)-tsSec),dy=Math.abs((y.event_at||0)-tsSec);
   if(dx!==dy)return dx-dy;
   const xPrior=(x.event_at||0)<=tsSec+60?0:1,yPrior=(y.event_at||0)<=tsSec+60?0:1;
   return xPrior-yPrior;
  });
  for(const ev of candidates){
   // The relay returns a body only when this event is the claimed Mail; any
   // other event answers mail_message_mismatch without its body.
   const msgQuery=new URLSearchParams({window:win,event:ev.key,message:id});
   const msg=await readJson(route.prefix+'/view/message?'+msgQuery);
   if(msg.status===404&&msg.data?.error==='mail_message_mismatch')continue;
   if(!msg.ok||typeof msg.data?.body!=='string'||typeof msg.data?.subject!=='string'
    ||!mailSubjectMatches(m.subject,msg.data.subject))throw Error('Full Mail unavailable.');
   return {subject:msg.data.subject,body:msg.data.body,body_truncated:msg.data.body_truncated===true};
  }
  if(win==='day'&&windows.length>1)break;
 }
 throw Error('Full Mail unavailable.');
}
function mailFullIcon(){
 const ns='http://www.w3.org/2000/svg';
 const svg=document.createElementNS(ns,'svg'),path=document.createElementNS(ns,'path');
 svg.setAttribute('class','mobile-icon');svg.setAttribute('viewBox','0 0 24 24');svg.setAttribute('aria-hidden','true');
 path.setAttribute('d','M9 5H5v4m10-4h4v4M5 15v4h4m10-4v4h-4');
 svg.append(path);return svg;
}
function mailCard(raw,ts,images){
 const m=normalizeMailCard(raw);
 const card=make('div','conversation-mail '+m.direction);
 const head=make('div','conversation-mail-head'),route=make('div','conversation-mail-route');
 const peer=(value,strong)=>{const resolved=resolvePeerName(value);const p=make('button','conversation-mail-peer'+(strong?' is-counterpart':'')),mark=make('span','conversation-mail-mark');p.type='button';mark.dataset.peerName=resolved||value||'';mark.hidden=true;p.title=value||'unknown';p.setAttribute('aria-label','Open '+(value||'unknown')+' conversation');p.disabled=!resolved;p.onclick=e=>{e.stopPropagation();if(resolved&&resolved!==name)window.OrreryMobileTerminal?.open(resolved,window.OrreryMobileIdentity?.forName(resolved),'conversation');};p.append(mark,make('span','conversation-mail-peer-name',value||'unknown'));return p;};
 const sender=peer(m.sender||(m.direction==='sent'?name:'recorded sender unavailable'),m.direction==='received');sender.classList.add('conversation-mail-sender');
 const targets=m.recipients.length?m.recipients:[m.direction==='received'?name:'recorded recipient unavailable'];
 const recipients=make('span','conversation-mail-recipients');recipients.title=targets.join(', ');recipients.setAttribute('role','group');recipients.setAttribute('aria-label','Recipients: '+targets.join(', '));
 for(const recipient of targets)recipients.append(peer(recipient,m.direction==='sent'));
 route.append(make('span','conversation-mail-chevron','▸'),sender,make('span','conversation-mail-arrow','→'));
 head.append(route,recipients);const at=clock(ts);if(at){const time=make('time','conversation-mail-time',at);time.dateTime=ts;head.append(time);}
 const subject=make('span','conversation-mail-subject-row');
 if(['high','urgent'].includes(m.importance)){const dot=make('span','conversation-mail-importance');dot.dataset.importance=m.importance;dot.title=dot.ariaLabel=m.importance==='high'?'High importance':'Urgent importance';dot.setAttribute('role','img');subject.append(dot);}
 subject.append(make('strong','conversation-mail-subject',m.subject||'(no subject)'));
 card.append(make('div','conversation-mail-label','Mail · '+(m.direction==='received'?'Received':'Sent')),head);
 const detail=make('div','conversation-mail-body');detail.hidden=true;
 const note=make('small','conversation-mail-note',m.coverage==='preview'?'Recorded preview only':m.coverage==='unavailable'?'Body not in the record':m.truncated?'Shortened':'Tap to show the recorded body');
 const line=make('span','conversation-mail-thread');line.hidden=true;line.setAttribute('aria-hidden','true');
 const toggle=make('button','conversation-mail-toggle');toggle.type='button';toggle.append(subject,note);toggle.setAttribute('aria-expanded','false');
 card.append(toggle,detail,line);card.setAttribute('aria-expanded','false');
 let closedNote=note.textContent,fullState=null,fullLoading=false,bodyNode=null,actions=null;
 const openNote=()=>fullState?(fullState.body_truncated?'Full Mail (shortened) · tap to hide':'Full Mail · tap to hide'):(m.coverage==='preview'?'Recorded preview · tap to hide':m.coverage==='unavailable'?'Body not in the record · tap to hide':'Recorded body · tap to hide');
 function attachFullAction(){
  if(!m.incomplete||fullState||actions||!mailMessageId(m))return;
  actions=make('div','conversation-mail-actions');
  const fullBtn=make('button','icon-button conversation-mail-full');
  fullBtn.type='button';fullBtn.title='Show full Mail';fullBtn.setAttribute('aria-label','Show full Mail');
  fullBtn.append(mailFullIcon());
  const fullStatus=make('small','conversation-mail-full-status');fullStatus.setAttribute('role','status');fullStatus.hidden=true;
  fullBtn.onclick=async event=>{
   event.stopPropagation();
   if(fullLoading||fullState)return;
   const g=gen,controller=new AbortController();let late=false;
   const timeout=setTimeout(()=>{late=true;controller.abort();},WAIT);
   mailFullControllers.add(controller);
   fullLoading=true;fullBtn.disabled=true;fullBtn.setAttribute('aria-busy','true');
   fullBtn.title='Loading full Mail…';fullBtn.setAttribute('aria-label','Loading full Mail…');
   fullStatus.hidden=true;fullStatus.textContent='';
   try{
    const result=await fetchFullMail(m,ts,controller.signal);
    if(g!==gen||!card.isConnected)return;
    fullState=result;
    const nextBody=body(result.body,true,images);
    if(bodyNode&&bodyNode.parentNode===detail)detail.replaceChild(nextBody,bodyNode);
    else detail.prepend(nextBody);
    bodyNode=nextBody;
    actions?.remove();actions=null;
    closedNote='Tap to show the full Mail';
    if(!detail.hidden)note.textContent=openNote();
    loadThumbnails();
    layoutMailThread(card);following=atBottom();
   }catch(err){
    if(g!==gen||!card.isConnected||(controller.signal.aborted&&!late))return;
    fullBtn.disabled=false;fullBtn.removeAttribute('aria-busy');
    fullBtn.title='Retry loading full Mail';fullBtn.setAttribute('aria-label','Retry loading full Mail');
    fullStatus.textContent=late?'Taking longer than usual. Tap again to retry.':(err?.message||'Full Mail unavailable.');
    fullStatus.hidden=false;
    layoutMailThread(card);
   }finally{
    clearTimeout(timeout);mailFullControllers.delete(controller);fullLoading=false;
    if(card.isConnected&&!fullState&&fullBtn.disabled){fullBtn.disabled=false;fullBtn.removeAttribute('aria-busy');fullBtn.title='Show full Mail';fullBtn.setAttribute('aria-label','Show full Mail');}
   }
  };
  actions.append(fullBtn,fullStatus);
  detail.append(actions);
 }
 card.onclick=event=>{
  if(detail.contains(event.target))return;
  if(detail.hidden&&!detail.hasChildNodes()){
   bodyNode=body(fullState?fullState.body:m.body,true,images);
   detail.append(bodyNode);
   attachFullAction();
  }
  detail.hidden=!detail.hidden;
  if(!detail.hidden)loadThumbnails();
  card.setAttribute('aria-expanded',String(!detail.hidden));
  toggle.setAttribute('aria-expanded',String(!detail.hidden));
  card.querySelector('.conversation-mail-chevron').textContent=detail.hidden?'▸':'▾';
  note.textContent=detail.hidden?closedNote:openNote();
  layoutMailThread(card);
 };
 return card;
}
// The cockpit puts file references on the file tool calls (Read, Write,
// Edit, apply_patch, SendUserFile...), so a tool row carries chips too.
function fileIdentity(x,e){
 // Several originals and crops may all be labelled "Image" in one user turn.
 if(e.role==='user'&&e.shown&&x.kind==='image'&&typeof x.ref==='string'&&REF.test(x.ref))return 'input\0'+x.ref;
 return (x.kind==='image'?'image':'file')+'\0'+String(x.label??'');
}
function fileRank(x,e){return (typeof x.ref==='string'&&REF.test(x.ref)?2:0)+(e.shown===true?1:0);}
function eventTurns(list){
 const turns=new Map();let implicit=0,implicitKey='implicit:0',explicitKey=null;
 const nextImplicit=()=>{implicit++;implicitKey='implicit:'+implicit;return implicitKey;};
 for(const e of list){
  const boundary=e.step_turn;let key;
  if(boundary&&typeof boundary==='object'&&typeof boundary.id==='string'&&REF.test(boundary.id)){
   const turn='turn:'+boundary.id;
   if(boundary.phase==='start'){explicitKey=turn;key=turn;}
   else if(boundary.phase==='end'){key=explicitKey||turn;explicitKey=null;nextImplicit();}
   else key=explicitKey||turn;
  }else if(e.step&&typeof e.step.turn==='string'&&REF.test(e.step.turn)){
   key='turn:'+e.step.turn;
  }else if(e.step_boundary===true||(e.kind==='text'&&e.role==='user')){
   key=nextImplicit();
  }else key=explicitKey||implicitKey;
  turns.set(e.id,key);
 }
 return turns;
}
// One chip per file per turn. The show_files chip wins when present (it stays
// visible outside folded tools); otherwise the first previewable tool chip
// stays so every file still opens. A new turn gets its own chip again.
function dedupeFiles(list){
 const turns=eventTurns(list),best=new Map();
 for(const e of list){
  if(!Array.isArray(e.files))continue;
  const side=turns.get(e.id)+'\0'+(e.role==='user'?'user':'assistant');
  e.files.forEach((x,index)=>{
   if(!x||typeof x!=='object')return;
   const id=side+'\0'+fileIdentity(x,e),rank=fileRank(x,e),prior=best.get(id);
   if(!prior||rank>prior.rank)best.set(id,{event:e.id,index,rank});
  });
 }
 const visible=new Map();
 for(const e of list){
  if(!Array.isArray(e.files)){visible.set(e.id,[]);continue;}
  const side=turns.get(e.id)+'\0'+(e.role==='user'?'user':'assistant'),out=[];
  e.files.forEach((x,index)=>{
   if(!x||typeof x!=='object')return;
   const id=side+'\0'+fileIdentity(x,e),chosen=best.get(id);
   if(chosen&&chosen.event===e.id&&chosen.index===index)out.push(x);
  });
  visible.set(e.id,out);
 }
 return visible;
}
function sameFiles(a,b){return a&&a.length===b.length&&a.every((x,index)=>x===b[index]);}
const parentOf=node=>node?.parentNode||node?.parent;
function fileListBox(e,files){
 if(!files.length||(e.kind==='tool'&&e.shown===true))return null;
 const box=make('div','conversation-files');files.forEach(x=>box.append(chip(x)));return box;
}
function shownFilesBox(e,files){
 if(e.shown!==true||!files.length)return null;
 const box=make('div','conversation-shown-files');box.dataset.shownFor=e.id;
 box.dataset.role=e.role==='user'?'user':'assistant';
 for(const x of files){
  if(typeof x.ref!=='string'||!REF.test(x.ref)){
   if(e.role!=='user')box.append(make('span','conversation-chip',x.label));
   continue;
  }
  if(x.kind==='image'){box.append(thumbnail(x));continue;}
  if(e.role!=='user')box.append(chip(x));
 }
 return box.childElementCount?box:null;
}
function insertFilesBox(e,row,box){
 const anchor=e.kind==='tool'?row.querySelector('.conversation-mail'):row.querySelector('.conversation-time');
 if(anchor)row.insertBefore(box,anchor);else row.append(box);
}
function syncFileChips(){
 const visible=dedupeFiles(events);
 for(const e of events){
  const files=visible.get(e.id)||[],prior=renderedFiles.get(e.id);
  if(prior&&sameFiles(prior,files))continue;
  const row=eventRows.get(e.id);if(!row)continue;
  const notes=e.role==='user'&&files.length&&row.querySelector('.sent-notes');
  const current=row.querySelector('.conversation-files'),next=fileListBox(e,notes&&e.shown?files.filter(x=>x.kind!=='image'||!REF.test(x.ref)):files);
  if(next){
   if(current){parentOf(current).insertBefore(next,current);current.remove();}
   else insertFilesBox(e,row,next);
  }else current?.remove();
  const oldShown=shownBoxes.get(e.id)||null,nextShown=shownFilesBox(e,files);
  if(notes&&nextShown){
   forgetThumbnails(notes);
   notes.placeCrops([...nextShown.children]);
  }
  if(nextShown){
   if(oldShown){forgetThumbnails(oldShown);parentOf(oldShown).insertBefore(nextShown,oldShown);oldShown.remove();}
   else parentOf(row).insertBefore(nextShown,row.nextSibling);
   shownBoxes.set(e.id,nextShown);
  }else if(oldShown){forgetThumbnails(oldShown);oldShown.remove();shownBoxes.delete(e.id);}
  renderedFiles.set(e.id,files);
 }
}
const terminalCSI=/(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]/g;
const VOICE_TAG=/ \[Voice [a-f0-9]{8} · Reply briefly in spoken language\.(?: Converse mode: reply in 1-3 spoken sentences of plain text with no markdown, lists, symbols, or code, using natural spoken phrasing such as katakana for English terms in Japanese\. Before searching or running tools, say a short phrase like "Let me check\." in the user's language first so the user does not wait in silence\.)?(?: Previous spoken reply was interrupted; treat any unplayed part as unheard\.)?\]$/;
// Presentation only. Receipt reconciliation and voice matching need the wire text.
function stripVoiceTag(raw,hasReference){
 const tag=VOICE_TAG.exec(raw);
 if(!tag||!tag.index||(!hasReference&&raw.startsWith('Reference: ')))return {body:raw,voice:false};
 const clean=raw.slice(0,tag.index);
 if(!clean.trim()||clean.startsWith('[Sticker]')||markdown()?.commandRecord(clean))return {body:raw,voice:false};
 return {body:clean,voice:true};
}
// The answer to a sticker is recorded as "[Sticker] question", an empty line and the answer.
// The same reading as the cockpit's parseSticker: anything else stays as it was written.
function stickerReply(shown,wire,withFiles){
 const read=text=>{
  if(typeof text!=='string'||!text.startsWith('[Sticker] '))return null;
  const value=text.replace(/\r\n?/g,'\n'),end=value.indexOf('\n\n'),question=value.slice(10,end);
  return end<0||!question.trim()||question.includes('\n')?null:{question,answer:value.slice(end+2)};
 };
 const reply=read(shown);
 if(reply&&(reply.answer.trim()||withFiles))return reply;
 // Only files were sent: their paths are in the sent text, not in the shown one.
 const sent=shown===wire?null:read(wire);
 return sent&&(sent.answer.trim()||withFiles)?{question:sent.question,answer:''}:null;
}
function paintSticker(row,{question,answer}){
 row.classList.add('conversation-sticker-reply');
 const ask=make('button','conversation-sticker-question'),ns='http://www.w3.org/2000/svg';
 const svg=document.createElementNS(ns,'svg'),path=document.createElementNS(ns,'path');
 svg.setAttribute('viewBox','0 0 16 16');svg.setAttribute('aria-hidden','true');
 path.setAttribute('d','M2.5 2.5h11v7.5L10 13.5H2.5zM9.5 13.5V9.5h4');
 svg.append(path);ask.append(svg,make('span','',question));
 ask.type='button';ask.title='Sticker question';ask.setAttribute('aria-label','Sticker question: '+question);
 ask.setAttribute('aria-expanded','false');
 ask.onclick=()=>ask.setAttribute('aria-expanded',String(ask.getAttribute('aria-expanded')!=='true'));
 row.append(ask);
 if(!answer.trim())return;
 const text=body(answer);
 if(answer.length>40||answer.includes('\n'))text.classList.add('conversation-sticker-long');
 row.append(text);
}
function markVoice(row,content,at){
 row.dataset.demoCopyMasked='';
 content.classList.add('conversation-voice');
 const button=make('button','conversation-voice-source');button.type='button';
 button.title='Voice input';button.setAttribute('aria-label',button.title);
 button.setAttribute('aria-expanded','false');
 const time=clock(at);
 button.dataset.detail=button.title+(time?' · '+time:'');
 const ns='http://www.w3.org/2000/svg';
 const svg=document.createElementNS(ns,'svg'),path=document.createElementNS(ns,'path');
 svg.setAttribute('viewBox','0 0 24 24');svg.setAttribute('aria-hidden','true');
 path.setAttribute('d','M9 5a3 3 0 0 1 6 0v7a3 3 0 0 1-6 0z M5 11a7 7 0 0 0 14 0M12 18v4M9 22h6');
 svg.append(path);button.append(svg);
 const show=open=>{
  button.setAttribute('aria-expanded',String(open));
  button.setAttribute('aria-label',open?button.dataset.detail:'Voice input');
 };
 button.onclick=()=>{button.focus({preventScroll:true});show(button.getAttribute('aria-expanded')!=='true');};
 button.onblur=()=>show(false);
 button.onkeydown=e=>{if(e.key==='Escape'){e.stopPropagation();show(false);}};
 content.append(button);
}
function localCommand(e){
 const text=e.input_display_text??e.text,command=markdown()?.commandRecord(text);
 const localOutput=command&&!command.shell&&command.outputs.length>0;
 const output=localOutput?text.replace(terminalCSI,''):text;
 const compact=provider==='Claude'&&!e.truncated&&command&&(
  command.command==='/compact'||command.command?.startsWith('/compact ')||
  command.outputs.length===1&&command.outputs[0].label==='output'&&
   command.outputs[0].text.replace(terminalCSI,'').trimStart().split(/\r?\n/,1)[0].trimEnd()==='Compacted (ctrl+o to see full summary)');
 return {command,output,compact};
}
const compactRecord=e=>e?.kind==='tool'&&e.step_boundary===true&&e.text==='Context compacted';
// A desktop recipient notice and identical typed text leave the same record.
const recipientNotice=/^Also (?:sent|addressed) to [^\r\n]+\. You can contact each other via ORRERY Mail\.(?:\r?\n\r?\n|$)/;
// How a send with a quote, notes, a sticker answer or a generated packet starts.
const composedStart=/^(?:Reference:|Document notes[:\r\n]|Overall(?: attachments)?: "|Note \d+: File:|\[Sticker\]|Read the attached document review notes and follow each instruction in order:)/u;
// Antigravity records everything that waited in its queue as one text, a newline
// apart. When a line starts like a send of its own, nothing marks where the words
// before it end. Rows of an earlier conversation do not name their provider.
function joinedSends(e,parts){
 return (!e.oneSend||e.id.startsWith('past.'))&&parts.some(part=>
  part.split('\n').some(line=>composedStart.test(line+'\n')||recipientNotice.test(line)));
}
// A numbered comment can itself contain a blank line and "Message:".
// Only a later quote or "Message:" at a field boundary makes that split ambiguous.
function laterField(reply){
 const blocks=reply.split('\n\n');
 return blocks.some((block,i)=>{
  if(!i)return false;
  if(/^Message:(?:\n|$)/.test(block))return true;
  const next=blocks[i+1];
  return /^Reference: [^\n]+\nRecorded message: /.test(block)&&
   (!next||/^Comment on quote \d+:(?:\n|$)/.test(next))&&replyReference(block+'\n\nx');
 });
}
function desktopComments(reply,paths){
 const parts=[],typed=reply;
 for(let n=1;reply;n++){
  if(reply.startsWith('Comment on quote ')){
   const label='Comment on quote '+n+':\n';
   if(!reply.startsWith(label))return null;
   reply=reply.slice(label.length);
   const end=reply.search(/\n\n(?=Reference: [^\n]+\nRecorded message: \S+\n> |Message:(?:\n|$))/);
   const lines=(end<0?reply:reply.slice(0,end)).split('\n');
   reply=end<0?'':reply.slice(end+2);
   // The supplied labels must match paths removed by the attachment reader.
   if(lines.at(-1).startsWith('Attachments: ')){
    const list=lines.pop().slice('Attachments: '.length);
    let files;
    try{files=JSON.parse('['+list+']');}catch{return null;}
    if(!files.length||!files.every(file=>typeof file==='string'&&paths.some(path=>file===path||file.endsWith(' ('+path+')')))||
       window.OrreryDocumentQuote?.attachmentListField?.(files)!==list)return null;
   }
   if(lines.some(line=>line.startsWith('Attachments:')))return null;
   parts.push(lines.join('\n'));
   if(!reply)break;
  }
  if(reply==='Message:'||reply.startsWith('Message:\n')){
   const message=reply.slice('Message:\n'.length);
   if(recipientNotice.test(message)||parts.length&&laterField(reply))return null;
   return [...parts,message];
  }
  const next=/^(Reference: [^\n]+\nRecorded message: \S+\n(?:> [^\n]*\n)+)\n/.exec(reply+'\n\n');
  // Without a comment or "Message:", the quote was pasted into a single reply.
  if(!next||!replyReference(next[1]+'\nx'))return parts.length?null:[typed];
  reply=reply.slice(next[0].length);
 }
 return parts;
}
function myMessage(e,reference,sticker,presentation,notes){
 if(e.truncated!==false||e.mail?.length||e.queued_notice||e.queue_fallback||e.variant==='update')return '';
 const shown=e.input_display_text??e.text;
 if(typeof shown!=='string'||!shown.trim())return '';
 // The phone receives no count or positions for native image placeholders.
 if(/^\s*\[Image #\d+\]|\[(?:image )?attachment\]\s*$/u.test(shown))return '';
 let paths=[];
 if(e.input_display_text!==undefined){
  if(!e.files?.length||!e.text.startsWith(shown))return '';
  const tail=e.text.slice(shown.length);
  if(tail){
   if(/^(?:\n\n@?\.\/\.orrery-input-(?:images|files)\/)/.test(tail)){
    paths=tail.trim().split('\n').map(path=>path.replace(/^@/,''));
    if(!paths.every(path=>/^\.\/\.orrery-input-(?:images|files)\/[a-f0-9]{32}(?:\.[a-z0-9]{1,32})?$/.test(path)))return '';
   }else if(!/^(?: \[(?:image|file): '(?:[^'\n]|'\\'')+'\])+\s*$/.test(tail))return '';
  }
 }
 let parts=notes;
 if(sticker)parts=[sticker.answer];
 else if(reference){
  const desktop=/^Reference: [^\n]+\r?\nRecorded message: /.test(shown);
  if(recipientNotice.test(presentation.body))return '';
  parts=desktop&&/^(?:Comment on quote |Reference: [^\n]+\nRecorded message: )/.test(reference.reply)
   ?desktopComments(presentation.body,paths):[presentation.body];
 }else if(!notes){
  // Document quotes can also carry Around, which is absent from the display card.
  const passage=window.OrreryDocumentQuote?.parseQuote?.(shown);
  if(passage)parts=[stripVoiceTag(passage.reply,true).body];
  else{
   const start=shown.trimStart();
   if(composedStart.test(start))return '';
   if(/^(?:You are \S+\. The parent agent is \S+\. The child name |あなたは \S+（親: \S+）。この起動は --embed-task mode)/u.test(start))return '';
   parts=[presentation.body];
  }
  if(recipientNotice.test(parts[0]))return '';
 }
 // A partly resolved caption must not leak a path or offer an incomplete copy.
 // A file sent from another computer is recorded with its full path.
 if(!parts||parts.some(part=>/\/\.orrery-input-(?:files|images)\/|(?:^|\s)\[(?:image|file): '|ORRERY Mail notification: message | \[Voice [a-f0-9]{8} · |<(?:task-notification|system-reminder)>/u.test(part))||joinedSends(e,parts))return '';
 return parts.filter(part=>part.trim()).join('\n\n');
}
function messageCopy(text,owner=null){
 const holder=make('div',owner?'conversation-message-copy':'conversation-reply-copy'),button=make('button','conversation-code-copy','Copy');let timer=0;
 button.type='button';button.setAttribute('aria-label',owner?'Copy my message':'Copy reply');
 button.onclick=async()=>{
  if(owner&&(!recordConfirmed||eventRows.get(owner.dataset.id)!==owner))return;
  clearTimeout(timer);
  try{
   const masked=owner?.hasAttribute('data-demo-copy-masked')&&window.OrreryDemo?.on;
   await navigator.clipboard.writeText(masked?window.OrreryDemo.mask(text):text);button.textContent='Copied';
  }
  catch(_){button.textContent='Copy unavailable';}
  timer=setTimeout(()=>{button.textContent='Copy';},1800);
 };
 holder.append(button);return holder;
}
function replySpeaker(e){
 const b=readButton('Read reply'),path=b.querySelector('path'),speaker=path.getAttribute('d');
 const start=()=>{
  const {prefix,key}=source();
  listen(root,null,async(api,signal)=>{
   let text=e.text;
   if(e.truncated){
    if(!e.reply_ref)return null;
    const res=await fetch(prefix+'/view/conversation/preview?name='+encodeURIComponent(key)+'&ref='+encodeURIComponent(e.reply_ref),{signal,cache:'no-store'});
    const full=res.ok&&await res.json();
    if(!full.ok||full.kind!=='reply'||!full.text?.startsWith(text))return null;
    text=full.text;
   }
   const doc=make('div');
   markdown().renderDocument(text,doc);
   return api.textViewer(api.markdownBlocks(doc).map(({text})=>({text})));
  },null,b);
 };
 b.className='read-reply';b.onclick=start;
 b.paint=active=>{
  b.title=active?'Stop reading':'Read reply';b.setAttribute('aria-label',b.title);
  path.setAttribute('d',active?'M5 5h14v14H5z':speaker);
  b.style.color=active?'var(--amber)':'';
  path.style.fill=active?'currentColor':'';
  if(!active)b.onclick=start;
 };
 return b;
}
function row(e){
 if(e.kind==='tool'){const r=make('div','conversation-tool');r.append(make('span','conversation-tool-label',e.text));r.dataset.id=e.id;if(Array.isArray(e.mail))e.mail.forEach(m=>r.append(mailCard(m,e.ts,e.markdown_images)));return r;}
 if(e.kind==='mail'){const r=make('div','conversation-mails');r.dataset.id=e.id;e.mail.forEach(m=>r.append(mailCard(m,e.ts,e.markdown_images)));return r;}
 const record=e.role==='user'?localCommand(e):null,command=record?.command;
 if(record?.compact){
  const r=make('div','conversation-compact-envelope');r.dataset.id=e.id;r.hidden=true;return r;
 }
 const visibleText=e.input_display_text??e.text;
 const human=e.kind==='text'&&e.role==='user'&&!command;
 const r=make('div',command?.shell?'conversation-shell':'conversation-bubble '+(e.role==='user'?'user':'assistant'));r.dataset.id=e.id;
 const time=clock(e.ts);
 if(human)r.title=time?'You · '+time:'You';
 if(command){if(command.shell)r.append(make('small','conversation-speaker','SHELL'));markdown().renderCommand(record.output,r);}
 else{
  const reference=human&&!e.truncated&&replyReference(visibleText,e.input_display_text!==undefined&&Boolean(e.files?.length));
  const sticker=human&&!e.truncated&&!reference&&stickerReply(visibleText,e.text,Boolean(e.files?.length));
  const presentation=human&&!e.truncated
   ?stripVoiceTag(reference?reference.reply:visibleText,Boolean(reference))
   :{body:reference?reference.reply:visibleText,voice:false};
  if(e.role==='assistant')r.append(speaker(e));
  let notes;
  const text=sticker?null:(human&&!e.truncated&&!reference&&sentNotes(
   e.shown?presentation.body.replace(/^(?:\[Image #\d+\]\s*)+/,'').replace(/\n\[image attachment\]$/,''):presentation.body,
   e.text,expandedNotes,[source().prefix,source().key,e.id,e.ts],undefined,parts=>{notes=parts;}
  ))||body(presentation.body,e.role==='assistant',e.markdown_images,human);
  let wash=r;
  if(sticker)paintSticker(r,sticker);
  else if(reference){
   r.classList.add('conversation-has-reference');
   wash=make('div','conversation-reference-body');wash.append(text);
   r.append(referenceCard(reference),wash);
  }else r.append(text);
  if(presentation.voice)markVoice(r,wash,e.ts);
  const words=human&&myMessage(e,reference,sticker,presentation,notes);
  if(words){
   const copy=messageCopy(words,r);r.append(copy);
   window.OrreryReaderReplyMotion?.enhanceCopies?.(copy);
  }
 }
 // A progress update is no reply, and copying a shortened one would look complete.
 if(e.role==='assistant'&&e.variant!=='update'){
  const actions=make('div','conversation-reply-actions');
  if(!e.truncated)actions.append(messageCopy(e.text));
  actions.append(replySpeaker(e));r.append(actions);
 }
 if(command||e.role==='assistant')window.OrreryReaderReplyMotion?.enhanceCopies?.(r);

 if(Array.isArray(e.mail))e.mail.forEach(m=>r.append(mailCard(m,e.ts,e.markdown_images)));
 const meta=[human||e.role==='assistant'&&!command?'':time,e.truncated?'shortened':''].filter(Boolean).join(' · ');if(meta)r.append(make('small','conversation-time',meta));
 return r;
}
function chip(x){
 const label=(x.kind==='image'?'Image · ':'File · ')+x.label;
 if(typeof x.ref!=='string'||!REF.test(x.ref))return make('span','conversation-chip '+x.kind,label);
 const b=make('button','conversation-chip '+x.kind+' previewable',label);b.type='button';
 b.setAttribute('aria-label','Preview '+x.label);b.onclick=()=>openPreview(x);return b;
}
/* 表示済み画像は tool を閉じても会話に残す。人の入力画像は吹き出しと
   同じ側に置き、参照と画像は既存の preview の許可を使う。 */
function thumbnail(x,alt=x.label,fallback=alt){
 const button=make('button','conversation-thumbnail'+(x.markdown?' conversation-markdown-image':''));
 button.type='button';button.setAttribute('aria-label',(x.markdown?'Open image: ':'画像を拡大: ')+alt);
 if(x.markdown)button.title='Open image';
 const image=make('img','conversation-thumbnail-image');image.alt=alt;image.hidden=true;
 const label=make('span','conversation-thumbnail-label',fallback);
 const hint=make('small','conversation-thumbnail-status',x.markdown?'Loading image…':'画像を読み込み中…');
 button.append(image,label,hint);button.onclick=()=>openPreview(x);
 const item={button,image,label,hint,x,alt,fallback,state:'waiting',visible:typeof IntersectionObserver!=='function',observed:false,controller:null};
 thumbnails.set(button,item);
 return button;
}
function observeThumbnail(button){
 if(typeof IntersectionObserver==='function'){
  if(!thumbnailObserver)thumbnailObserver=new IntersectionObserver(entries=>{
   for(const entry of entries){const item=thumbnails.get(entry.target);if(item)item.visible=entry.isIntersecting;}
   loadThumbnails();
  },{root:list,rootMargin:'160px'});
  thumbnailObserver.observe(button);
 }
}
function renderMarkdownImages(host,images,renderer,{barePaths=false}={}){
 const refs=new Map();
 if(Array.isArray(images))for(const item of images.slice(0,8)){
  if(typeof item?.target==='string'&&typeof item.ref==='string'&&REF.test(item.ref))refs.set(item.target,item.ref);
 }
 // The bundled renderer already recognizes images and keeps raw HTML literal.
 // Only the Reader can resolve its image markers against this event's IDs.
 for(const marker of host.querySelectorAll('a[data-markdown-image],span.markdown-image[title]')){
  if(marker.parentElement.closest('a,[data-path-label],.markdown-link-text'))continue;
  const target=marker.dataset.localPath||marker.title,text=marker.textContent;
  const alt=marker.dataset.markdownImage??(text.startsWith('[image: ')?text.slice(8,-1):'');
  const caption=alt?alt+' ('+target+')':target;
  if(/^https?:\/\//i.test(target)){
   const destination=/[<>]/.test(target)?target:'<'+target+'>';
   const fragment=document.createDocumentFragment();
   renderer.renderDocument('[Image]('+destination+')',fragment);
   const link=fragment.querySelector('a');
   if(!link)continue;
   link.className='markdown-image';link.textContent=caption;
   marker.replaceWith(link);continue;
  }
  if(!/^(?:\/(?!\/)|~\/)[^\x00-\x1f\x7f<>]*\.(?:png|jpe?g|gif|webp)$/i.test(target))continue;
  const ref=refs.get(target),label=target.split('/').pop();
  if(ref){
   marker.replaceWith(thumbnail({ref,label,markdown:true},alt||label,caption));
  }else{
   const label=make('span','markdown-image',caption);label.title=target;
   marker.replaceWith(label);
  }
 }
 if(!barePaths||!refs.size)return;
 // Use the same path candidates as the desktop. Match a whole line of
 // assistant prose, even when Markdown combines it with adjacent lines.
 for(const marker of host.querySelectorAll(':scope > p > span[data-path-candidate]')){
  const target=marker.dataset.pathCandidate,ref=refs.get(target);
  if(!ref||marker.dataset.pathLabel||!target.startsWith('/')||target.startsWith('//'))continue;
  let before=marker.previousSibling,after=marker.nextSibling;
  while(before&&/^[ \t]*$/.test(before.textContent))before=before.previousSibling;
  while(after&&/^[ \t]*$/.test(after.textContent))after=after.nextSibling;
  if((before&&!/\n[ \t]*$/.test(before.textContent))||(after&&!/^[ \t]*\n/.test(after.textContent)))continue;
  const label=target.split('/').pop();
  const button=make('button','conversation-path-preview',target);
  button.type='button';button.setAttribute('aria-label','Preview image: '+label);
  button.onclick=()=>openPreview({ref,label,markdown:true});
  marker.replaceWith(button);
 }
}
function forgetThumbnails(node){
 for(const [button,item] of thumbnails)if(!node||node.contains(button)){
  item.controller?.abort();thumbnailObserver?.unobserve(button);clearImage(item.image);thumbnails.delete(button);
 }
 if(!node){thumbnailObserver?.disconnect();thumbnailObserver=null;}
}
function clearImage(img){img.src='';}
function paintImage(img,v){img.src=pngSource(v);}
function thumbnailFailed(item,reason){
 if(!item.image.hidden){clearImage(item.image);item.image.hidden=true;}
 item.label.textContent=item.fallback;item.hint.hidden=false;
 item.hint.textContent=reason|| (item.x.markdown?'Image unavailable':'画像を取得できません。タップして開く');
 item.state='failed';
}
function loadThumbnails(){
 if(!root||document.hidden)return;
 let active=[...thumbnails.values()].filter(x=>x.state==='loading').length;
 for(const item of thumbnails.values()){
  if(!item.button.isConnected)continue;
  if(!item.observed){item.observed=true;observeThumbnail(item.button);}
  if(active>=2||item.state!=='waiting'||!item.visible)continue;
  active++;loadThumbnail(item);
 }
}
async function loadThumbnail(item){
 const g=gen,c=new AbortController();item.controller=c;item.state='loading';
 const t=setTimeout(()=>c.abort(),WAIT);let value=null;
 try{
  const response=await fetch(source().prefix+'/view/conversation/preview?name='+encodeURIComponent(source().key)+'&ref='+item.x.ref+'&thumbnail=1',
   {credentials:'same-origin',cache:'no-store',referrerPolicy:'no-referrer',signal:c.signal});
  const raw=await response.text();if(raw.length>MAX_PREVIEW_BYTES)throw Error('unavailable');
  if(response.ok||response.status===400)value=JSON.parse(raw);
 }catch(_){}finally{clearTimeout(t);item.controller=null;}
 if(!thumbnails.has(item.button)||item.state!=='loading')return;
 if(g!==gen||document.hidden){item.state='waiting';loadThumbnails();return;}
 const follow=item.x.markdown&&atBottom()&&!selectionInRecord();
 if(value?.ok===true&&pngSource(value)){
  if(item.x.markdown){item.image.width=value.width;item.image.height=value.height;}
  paintImage(item.image,value);item.image.hidden=false;item.label.textContent=item.alt;
  if(item.x.markdown)item.hint.hidden=true;
  else item.hint.textContent='タップして拡大';
  item.state='done';
 }else thumbnailFailed(item,(pixelLimit(value)||value?.error==='preview_pixel_limit')&&previewMessages.preview_pixel_limit);
 // Keep only a small number of decoded thumbnails as the reader scrolls.
 const loaded=[...thumbnails.values()].filter(x=>x.state==='done');
 for(const old of loaded){if(loaded.filter(x=>x.state==='done').length<=24)break;if(!old.visible){clearImage(old.image);old.image.hidden=true;old.state='waiting';}}
 if(follow)list.scrollTop=list.scrollHeight;
 loadThumbnails();
}
/* Checked again here: a PNG data URL from strict base64 within the relay's
   side and pixel limits. */
function validImage(v){
 return v&&v.kind==='image'&&(v.mime===undefined||v.mime==='image/png')&&typeof v.data==='string'&&v.data.length<=MAX_PREVIEW_BYTES&&v.data.length%4===0&&BASE64.test(v.data)&&v.data.startsWith('iVBORw0KGgo')
  &&Number.isInteger(v.width)&&Number.isInteger(v.height)&&v.width>0&&v.height>0&&v.width<=MAX_SIDE&&v.height<=MAX_SIDE;
}
function pixelLimit(v){
 if(!validImage(v)||v.width*v.height<=MAX_PIXELS)return false;
 const bytes=atob(v.data.slice(0,44));
 if(bytes.length<33||bytes.slice(12,16)!=='IHDR')return false;
 const view=new DataView(Uint8Array.from(bytes,c=>c.charCodeAt(0)).buffer);
 let crc=-1;
 for(let i=12;i<29;i++){
  crc^=view.getUint8(i);
  for(let j=0;j<8;j++)crc=(crc>>>1)^((crc&1)?0xedb88320:0);
 }
 return (~crc>>>0)===view.getUint32(29)&&view.getUint32(8)===13&&view.getUint32(16)===v.width&&view.getUint32(20)===v.height;
}
function pngSource(v){
 return validImage(v)&&v.width*v.height<=MAX_PIXELS
  ?'data:image/png;base64,'+v.data:null;
}
function imageDelivery(event,ref){
 const groups={files:event.files,markdown_images:event.markdown_images,step:[event.step?.image]};
 for(const [group,items] of Object.entries(groups)){
  const index=items?.findIndex(f=>f?.ref===ref);
  if(!(index>=0))continue;
  const digest=items[index].image_origin;
  if(typeof digest!=='string'||!/^[a-f0-9]{64}$/.test(digest))return;
  return {id:event.id,ts:event.ts,role:event.role,kind:event.kind,step:event.step?.id||'',group,index,count:items.length,digest};
 }
}
function deliveryFor(ref){
 if(!REF.test(ref))return;
 for(const event of events){
  const proof=imageDelivery(event,ref);
  if(proof)return proof;
 }
}
function imageOwner(){
 return {prefix:relayPrefix,name:baseName,owner:window.OrreryMobileTerminal?.pinKey?.()||''};
}
function ownsImage(origin){
 const here=imageOwner();
 return !!here.owner&&here.owner===origin?.owner&&here.prefix===origin.prefix&&here.name===origin.name&&!record;
}
async function pendingImage(origin,signal){
 signal=AbortSignal.any([signal,AbortSignal.timeout(WAIT)]);
 const sticker=origin.sticker;
 if(!ownsImage(origin)||!REF.test(sticker.key)||!REF.test(sticker.instance)||
    typeof sticker.digest!=='string'||!/^[a-f0-9]{64}$/.test(sticker.digest))return;
 let before;
 for(let i=0;i<MAX_KEPT/PAGE_EVENTS&&ownsImage(origin);i++){
  const response=await fetch(origin.prefix+'/view/stickers'+(before?'?before='+before:''),{cache:'no-store',signal});
  if(!response.ok)throw Error('unavailable');
  const page=await response.json();
  if(page.origin_instance!==sticker.instance||!Array.isArray(page.items)||page.items.length>50)return;
  const row=page.items.find(r=>r.key===sticker.key);
  if(row)return row.origin_instance===sticker.instance&&row.name===origin.name&&row.revision===sticker.revision&&row.image_origin===sticker.digest&&
    REF.test(row.file?.ref)?row.file.ref:null;
  if(!Number.isSafeInteger(page.before)||page.before<=0||page.before===before)return;
  before=page.before;
 }
}
async function renewImage(origin,signal){
 if(!ownsImage(origin))return;
 signal=AbortSignal.any([signal,AbortSignal.timeout(WAIT)]);
 const preview=async ref=>{
  if(!ownsImage(origin)||!REF.test(ref))return;
  const r=await fetch(origin.prefix+'/view/conversation/preview?name='+encodeURIComponent(origin.name)+'&ref='+ref,
   {cache:'no-store',referrerPolicy:'no-referrer',signal});
  const value=await r.json();
  if(!r.ok||!value.ok)throw Error(value.error||'unavailable');
  return value;
 };
 if(origin.sticker){
  const ticket=await pendingImage(origin,signal);
  if(!ticket)throw Error('sticker_closed');
  const file=await preview(ticket);
  const grant=await preview(file?.expand);
  if(grant?.image_origin!==origin.sticker.digest||!REF.test(grant.ref)||
     'orrery.mobile.pins.v1:'+grant.mail_instance_id?.replaceAll('-','')+':'+grant.mail_agent_id!==origin.owner.replaceAll('-',''))
    throw Error('sticker_closed');
  return {name:origin.name,ref:grant.ref};
 }
 const d=origin.delivery;
 if(!d?.id||!d.ts||!d.role||!d.digest||!['step','files','markdown_images'].includes(d.group))return;
 let cursor=null;
 for(let i=0;i<MAX_KEPT/PAGE_EVENTS&&ownsImage(origin)&&!signal.aborted;i++){
  const page=await request(cursor,'imageRenew',signal);
  if(!page.ok)throw Error(page.error);
  if(!ownsImage(origin)||signal.aborted)return;
  const rows=page.events.filter(e=>e.id===d.id);
  if(rows.length){
   if(rows.length!==1)return;
   const e=rows[0],items=d.group==='step'?[e.step?.image]:e[d.group];
   const ref=items?.[d.index]?.ref;
   if(!REF.test(ref))return;
   const actual=imageDelivery(e,ref);
   if(!actual||!Object.keys(actual).every(k=>actual[k]===d[k]))return;
   if(!origin.document)return {name:origin.name,ref};
   const doc=await preview(ref), {target,wiki,hash}=origin.document;
   if(!REF.test(doc?.document)||doc.truncated||!target||await documentHash(doc.text)!==hash)return;
   return {name:origin.name,document:doc.document,target,wiki};
  }
  if(!REF.test(page.older)||page.older===cursor)return;
  cursor=page.older;
 }
}
async function documentHash(text){
 if(typeof text!=='string'||!crypto.subtle)return '';
 return Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',new TextEncoder().encode(text))),
   b=>b.toString(16).padStart(2,'0')).join('');
}
function stopPreviewMedia(host){
 for(const img of host.querySelectorAll('img'))clearImage(img);
 for(const media of host.querySelectorAll('iframe,video')){
  media.removeAttribute('src');if(media.tagName==='VIDEO')media.load();
 }
 for(const pdf of host.querySelectorAll('.conversation-pdf-viewer'))pdf.close?.();
}
let docCommentSession=null,docCommentsPromise=null,pinJump=null;
function openDocCommentSession({paste,agent,path,source,storagePath=path,host,head,getScrollHost,getDocEl,getMarksHost,getPageMarksHost,getPageDocEl,onQuote,onJump,onChange,visible,meshVersion,isCurrent,onError,imageRegionTarget,pngBytesFn}){
 return loadDocComments().then(api=>{
  if(!host?.isConnected)return null;
  if(!docCommentSession){
   docCommentSession=api.createSession({paste,
    agent,source:source&&{origin:source.origin,imageVersion:source.imageVersion,label:source.label,path:source.path,ref:source.ref,expand:source.expand,note:source.note,format:source.format},incarnation:window.OrreryMobileTerminal?.currentIncarnation?.()||'',path,storagePath,
    host,head,getScrollHost,getDocEl,getMarksHost,getPageMarksHost,getPageDocEl,
    terminal:window.OrreryMobileTerminal,onQuote,onJump,onChange,visible,meshVersion,
    onSend:(notes,meta)=>window.OrreryMobileTerminal?.sendDocNotes?.(notes,{agent,path,storageKey:meta?.storageKey,unchanged:meta?.unchanged,isCurrent,imageRegionTarget,pngBytes:pngBytesFn,onError:meta?.onError||onError}),
   });
  }
  if(pinJump){docCommentSession.jump(pinJump);pinJump=null;}
  return docCommentSession;
 }).catch(()=>null);
}
function loadDocComments(){
 if(!document.querySelector('link[data-doc-comments-css]')){
  const link=make('link');link.rel='stylesheet';link.href='/conversation_doc_comments.css';
  link.dataset.docCommentsCss='1';document.head.append(link);
 }
 if(window.OrreryMobileDocComments)return Promise.resolve(window.OrreryMobileDocComments);
 if(!docCommentsPromise){
  docCommentsPromise=new Promise((resolve,reject)=>{
   const s=make('script');s.src='/conversation_doc_comments.js';s.async=true;
   s.onload=()=>{
    if(window.OrreryMobileDocComments)resolve(window.OrreryMobileDocComments);
    else{docCommentsPromise=null;reject(Error('comments_unavailable'));}
   };
   s.onerror=()=>{docCommentsPromise=null;reject(Error('comments_unavailable'));};
   document.head.append(s);
  });
 }
 return docCommentsPromise;
}
let pinOwner='';
window.addEventListener('storage',event=>{
 if(list&&pinOwner&&event.key===pinOwner)refreshPins();
});
function syncPinOwner(){
 if(!list)return;
 const owner=window.OrreryMobileTerminal?.pinKey?.();
 // A missing roster is inconclusive. A different identity under the
 // same name is conclusive even when it makes pinKey() unavailable.
 const live=relayPrefix?window.OrreryMobileProfile?.agent?.(name):window.OrreryMobileIdentity?.forName(name);
 const id=typeof live?.mail_instance_id==='string'&&live.mail_agent_id?
  'orrery.mobile.pins.v1:'+live.mail_instance_id.replaceAll('-','')+':'+live.mail_agent_id:owner;
 if(id&&previewOwner&&id!==previewOwner){forgetPreview();closePreview();}
 if(id)previewOwner=id;
 if(pinOwner!==owner)refreshPins();
}
function refreshPins(reveal=false){
 const terminal=window.OrreryMobileTerminal,key=terminal?.pinKey?.(),owner=list;
 if(!owner)return;
 if(!pinOwner&&key)docCommentSession?.identify(key);
 const previous=owner.querySelector('.pin-card');
 pinOwner=key;previous?.remove();
 window.OrreryStickers?.avoidDraft?.(null);
 const update=()=>document.querySelector('.reader-input-bar')?.refreshPrimary?.();
 if(previous)update();
 if(!key)return;
 // One key lookup at mount. Keep the controller lazy for conversations without pins.
 if(!terminal.hasPins(key)&&!window.OrreryMobileDocComments)return;
 loadDocComments().then(api=>{
  if(owner!==list||key!==terminal.pinKey()||owner.querySelector('.pin-card'))return;
  const card=api.renderCard({key,list,terminal,refresh:()=>refreshPins(true),
   open:note=>{
    if(note.imageVersion&&(!note.source||note.source.origin?.owner&&!ownsImage(note.source.origin)))return;
    const source=note.source||{label:note.path.split('/').pop(),path:note.path};
    openPreview(source,{pin:note.id,pinImage:note.imageVersion,pinPath:note.path,scene:note.htmlScene,heading:note.page?'page='+note.page:undefined});
   },
   thumbnail:async(button,note)=>{
    const source=note.source;
    if(!source&&!note.ink?.shot||source?.origin?.owner&&!ownsImage(source.origin))return;
    try{
     let value=note.ink?.shot?null:source.ref?await fetch(relayPrefix+'/view/conversation/preview?name='+encodeURIComponent(baseName)+'&ref='+encodeURIComponent(source.ref)+'&thumbnail=1',
      {credentials:'same-origin',cache:'no-store',referrerPolicy:'no-referrer'}).then(r=>r.json()):
      source.path?await pathRequest({path:source.path}):null;
     if(note.imageVersion&&value?.image_version!==note.imageVersion)return;
     if(!note.ink?.shot&&!pngSource(value))return;
     const img=make('img');img.alt='';
     if(note.ink){
      await import('/view/visual/conversation_ink.js');
      await window.OrreryInk.thumbnail(img,note.ink,value&&pngSource(value));
     }else paintImage(img,value);
     if(!button.isConnected)return;
     button.prepend(img);
     const card=button.closest('.pin-card'),mini=card?.querySelector('.pin-mini');
     if(mini&&card.querySelector('.pin-preview')===button){
      const thumb=make('span','pin-mini-image');thumb.append(img.cloneNode(),make('b','','1'));mini.prepend(thumb);
     }
     if(following)restore();
    }catch(_){}
   },
   send:(batch,onError,mode)=>{
    batch=JSON.parse(JSON.stringify(batch));
    const version=recordVersion,revision=batch.version;
    const isCurrent=()=>owner===list&&key===terminal.pinKey()&&recordConfirmed&&version===recordVersion&&
     api.readDraft(key).version===revision;
    const notes=batch.notes.map(n=>{
     const x=n.source||{},body=x.ref?{name:baseName,ref:x.ref}:x.note?
      {name:baseName,document:x.note.reference,target:x.note.target,wiki:x.note.wiki!==false}:x.path?{name:baseName,path:x.path}:null;
     return {...n,region:{prefix:relayPrefix,body}};
    });
    return terminal.sendDocNotes(notes,{agent:name,storageKey:key,pins:batch,isCurrent,pngBytes,onError,mode});
   }});
  if(card)window.OrreryStickers?.avoidDraft?.(card);
  update();
  if(card&&(reveal||following)){following=true;list.scrollTop=list.scrollHeight;}
 }).catch(()=>setStatus('Could not open the draft. Reopen the conversation.'));
}
// One bounded preview response and, for a PDF, the already fetched bytes.
// Never persist it or consult it until a fresh request failed in transit.
let recent=null,previewOwner='';
function forgetPreview(){
 recent?.worker?.destroy();
 if(recent?.video){recent.video.removeAttribute('src');recent.video.load();}
 recent=null;
}
function closePreview(restoreFocus=false){
 if(panel&&recent?.video&&panel.contains(recent.video)){recent.video.pause();recent.video.remove();}
 panel?.visual?.dispose();
 panel?.stopFollowing?.();
 if(panel)stopReading();
 const edited=!!docCommentSession;pinJump=null;
 controllers.preview?.abort();controllers.preview=null;controllers.reissue?.abort();documentReading?.abort();documentReading=null;dropSave();
 documentQuoting?.abort();documentQuoting=null;
 docCommentSession?.destroy?.();docCommentSession=null;
 if(previewPdfAbort){previewPdfAbort.abort();previewPdfAbort=null;}
 previewRequest=null;previewRetry=false;
 if(panel){stopPreviewMedia(panel);panel.replaceChildren();panel.remove();window.OrreryStickers?.mount?.();window.OrreryMobileBack?.sync();}
 panel=null;
 if(restoreFocus&&window.OrreryMobilePane?.sticker)window.OrreryMobilePane.close();
 if(edited&&root?.isConnected)refreshPins(true);
 if(restoreFocus&&previewFocus?.isConnected)previewFocus.focus?.({preventScroll:true});previewFocus=null;
}
function dismissPreview(){
 if(!panel)return false;
 if(window.OrreryMobilePane?.sticker&&window.OrreryMobileTerminal?.attachmentBusy()){window.OrreryMobilePane.close();return true;}
 if(docCommentSession?.dismissLayer?.())return true;
 const pdf=panel.querySelector('.conversation-pdf-viewer');
 if(pdf){pdf.close();return true;}
 const zoom=panel.querySelector('.conversation-image-zoom');
 if(zoom)zoom.close();else closePreview(true);
 return true;
}
/* A plain file name: the last path part, without control or bidi-override
   characters, at most 120 characters. Images are saved as the PNG cockpit
   re-drew, so they end in .png; text that a viewer could render as markup
   (.html, .htm, .xhtml, .svg, .xml) gets .txt, matching the plain-text bytes. */
function fileName(label,image){
 let n=String(label||'').split(/[\\/]/).pop().replace(/[\u0000-\u001f\u007f-\u009f\u200e\u200f\u202a-\u202e\u2066-\u2069]/g,'').trim().slice(0,120);
 if(!n||n==='.'||n==='..')n=image?'image':'file.txt';
 if(image)return /\.png$/i.test(n)?n:n+'.png';
 return /\.(?:html?|xhtml|svg|xml)$/i.test(n)?n+'.txt':n;
}
function dropSave(){if(saveUrl){URL.revokeObjectURL(saveUrl);saveUrl='';}}
function previewIcon(button,icon){
 button.classList.add('icon-button');
 const ns='http://www.w3.org/2000/svg',svg=document.createElementNS(ns,'svg'),use=document.createElementNS(ns,'use');
 svg.setAttribute('viewBox','0 0 24 24');svg.setAttribute('class','mobile-icon');svg.setAttribute('aria-hidden','true');
 use.setAttribute('href','#icon-'+icon);svg.append(use);button.replaceChildren(svg);
}
function previewButton(cls,icon,label){
 const button=make('button',cls);
 button.type='button';button.title=label;button.setAttribute('aria-label',label);
 previewIcon(button,icon);
 return button;
}
/* Saves the bytes this preview already holds; no further request is made. */
function saveButton(head,close,label,blob){
 const b=previewButton('conversation-preview-save','download','Download file');
 b.onclick=()=>{
  if(!panel)return;dropSave();saveUrl=URL.createObjectURL(blob());
  const a=make('a');a.download=fileName(label,blob.image);a.href=saveUrl;a.hidden=true;
  panel.append(a);a.click();a.remove();
 };
 head.insertBefore(b,close);
}
async function documentRequest(reference,body,signal){
 const abort=new AbortController(),stop=()=>abort.abort();
 if(signal.aborted)stop();else signal.addEventListener('abort',stop,{once:true});
 const timer=setTimeout(stop,WAIT);
 try{
  const response=await fetch(source().prefix+'/view/conversation/document',{
   method:'POST',credentials:'same-origin',cache:'no-store',referrerPolicy:'no-referrer',signal:abort.signal,
   headers:{'Content-Type':'application/json'},body:JSON.stringify({name:source().key,document:reference,...body}),
  });
  if(response.status===401||response.status===403)throw Error('denied');
  const raw=await response.text();
  if(raw.length>MAX_PREVIEW_BYTES)throw Error('preview_too_large');
  const value=JSON.parse(raw);
  if(!response.ok||value?.ok!==true)throw Error(value?.error||'preview_unavailable');
  return value;
 }finally{signal.removeEventListener('abort',stop);clearTimeout(timer);}
}

async function pathRequest(body,signal){
 const abort=new AbortController(),stop=()=>abort.abort();
 if(signal?.aborted)stop();else signal?.addEventListener('abort',stop,{once:true});
 const timer=setTimeout(stop,WAIT);
 try{
  const response=await fetch(source().prefix+'/view/conversation/path'+(body.event?'?click=1':''),{
   method:'POST',credentials:'same-origin',cache:'no-store',referrerPolicy:'no-referrer',signal:abort.signal,
   headers:{'Content-Type':'application/json'},body:JSON.stringify({name:source().key,...body}),
  });
  if(response.status===401||response.status===403)throw Error('denied');
  const raw=await response.text();
  if(raw.length>MAX_PREVIEW_BYTES)throw Error('preview_too_large');
  const value=JSON.parse(raw);
  if(!response.ok||value?.ok!==true)throw Error(value?.error||'preview_unavailable');
  return value;
 }finally{signal?.removeEventListener('abort',stop);clearTimeout(timer);}
}

let previewPdfAbort=null,pdfModulePromise=null;
function useInAppPdf(){
 const ua=navigator.userAgent||'';
 return /\b(?:Android|iPhone|iPad|iPod)\b/i.test(ua)||(/\bMacintosh\b/i.test(ua)&&(navigator.maxTouchPoints||0)>1);
}
function ensurePdfStyles(){
 if(document.querySelector('link[data-pdf-viewer-css]'))return;
 const link=make('link');link.rel='stylesheet';link.href='/pdf_viewer.css';
 link.dataset.pdfViewerCss='1';document.head.append(link);
}
function loadPdfViewer(){
 ensurePdfStyles();
 if(!pdfModulePromise){
  pdfModulePromise=import('/pdf_viewer.js').catch(err=>{pdfModulePromise=null;throw err;});
 }
 return pdfModulePromise;
}
function mountPdfInto(container,{url,page,resume,signal,onRegion,onTextSelect,onQuote,bindRegionDraw,onPageRendered,onReady,onFrame,cache}){
 const loading=make('p','conversation-preview-status','Loading PDF…');loading.setAttribute('role','status');
 container.replaceChildren(loading);
 loadPdfViewer().then(mod=>{
  if(signal?.aborted||!container.isConnected)return;
  loading.remove();
  const handle=mod.mountPdfViewer(container,{url,page,resume,signal,onRegion,onTextSelect,onQuote,bindRegionDraw,onPageRendered,onFrame,cache,fetch});
  const host=container.closest('.conversation-preview,.conversation-pdf-viewer');
  const head=host?.querySelector('.conversation-preview-head,.pdf-viewer-head');
  if(head&&window.OrreryMobileTerminal?.inputAvailable?.()){
   const b=readButton('Read aloud');b.classList.add('read-document');
   b.onclick=()=>listen(host,container,(_,signal)=>handle.speechViewer(signal));
   head.insertBefore(b,head.lastElementChild);
   signal?.addEventListener('abort',()=>b.remove(),{once:true});
  }
  onReady?.(handle);
 }).catch(err=>{
  if(signal?.aborted||!container.isConnected)return;
  loading.textContent=err?.name==='SyntaxError'
   ?'This device is too old to show PDFs here. Open it on the computer.'
   :'PDF unavailable right now.';
 });
}
function openPdfViewer({url,label,page,host,signal}){
 if(signal?.aborted)return;
 stopReading();
 ensurePdfStyles();
 const returnFocus=document.activeElement;
 const dialog=make('dialog','conversation-pdf-viewer');
 dialog.setAttribute('aria-label',label||'PDF preview');
 const head=make('div','pdf-viewer-head');
 const title=make('strong','pdf-viewer-title',label||'PDF');
 const close=previewButton('conversation-preview-close','close','Close');
 const viewerAbort=new AbortController();
 const closeDialog=()=>{if(dialog.open)dialog.close();else dialog.remove();};
 close.onclick=closeDialog;
 const onAbort=()=>closeDialog();
 dialog.onclose=()=>{
  viewerAbort.abort();
  signal?.removeEventListener('abort',onAbort);
  dialog.remove();
  if(returnFocus?.isConnected)returnFocus.focus?.({preventScroll:true});
 };
 signal?.addEventListener('abort',onAbort,{once:true});
 head.append(title,close);
 const bodyHost=make('div','pdf-viewer-body');
 dialog.append(head,bodyHost);
 (host||panel||document.body).append(dialog);
 dialog.showModal();
 close.focus?.({preventScroll:true});
 mountPdfInto(bodyHost,{url,page,signal:viewerAbort.signal});
}
function nativeDocumentMedia(value,label,page,{prefix=source().prefix,targetName=source().key,signal,host,firstFrame=false}={}){
 if(!REF.test(value.media_ref??''))return null;
 const url=prefix+'/view/conversation/document-media?name='+encodeURIComponent(targetName)+'&ref='+value.media_ref;
 if(value.kind==='video'&&/^video\/(?:mp4|quicktime|webm)$/.test(value.mime)){
  const video=window.OrreryConversationDocument.mediaElement('video',label);
  // Ask WebKit for a paused frame only when opening the video, never for inline embeds.
  video.src=url+(firstFrame?'#t=0.001':'');
  return video;
 }
 if(value.kind!=='pdf'||value.mime!=='application/pdf')return null;
 const safePage=/^[1-9]\d{0,8}$/.test(page??'')?page:undefined;
 const holder=make('span','conversation-markdown-embed-pdf');
 if(useInAppPdf()){
  const open=make('button','conversation-pdf-link','Open PDF'+(label?' · '+label:''));
  open.type='button';
  open.onclick=event=>{
   event.preventDefault();event.stopPropagation();
   openPdfViewer({url,label,page:safePage,host,signal});
  };
  holder.append(open);
  return holder;
 }
 /* Desktop browsers keep the native PDF viewer for text selection, copy, search, and print. */
 const destination=url+(safePage?'#page='+safePage:'');
 const frame=window.OrreryConversationDocument.mediaElement('pdf',label);frame.loading='lazy';
 const expand=make('a','conversation-markdown-expand','Full screen PDF');
 expand.href=destination;expand.target='_blank';expand.rel='noopener noreferrer';
 frame.src=destination;holder.append(expand,frame);
 return holder;
}
function enableDocumentZoom(image,signal,host){
 image.tabIndex=0;image.setAttribute('role','button');
 image.setAttribute('aria-label','Enlarge image'+(image.alt?' · '+image.alt:''));
 function enlarge(event){
  if(signal.aborted||!(host||panel)||!image.naturalWidth)return;
  event.preventDefault();
  const dialog=make('dialog','conversation-image-zoom');
  dialog.setAttribute('aria-label',image.alt||'Image preview');
  const close=previewButton('conversation-preview-close','close','Close');
  const scroll=make('div','conversation-image-scroll'),copy=image.cloneNode();
  copy.className='';copy.removeAttribute('style');copy.removeAttribute('aria-label');
  copy.removeAttribute('width');copy.removeAttribute('height');
  copy.setAttribute('aria-label','Actual size');copy.setAttribute('aria-pressed','false');
  const toggle=()=>{
   const actual=copy.classList.toggle('actual');
   copy.setAttribute('aria-pressed',String(actual));
   scroll.scrollTo((scroll.scrollWidth-scroll.clientWidth)/2,(scroll.scrollHeight-scroll.clientHeight)/2);
  };
  copy.onclick=toggle;
  copy.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();toggle();}};
  close.type='button';close.onclick=()=>dialog.close();
  const remove=()=>dialog.remove();
  dialog.onclose=()=>{signal.removeEventListener('abort',remove);remove();};
  signal.addEventListener('abort',remove,{once:true});
  scroll.append(copy);dialog.append(close,scroll);(host||panel).append(dialog);dialog.showModal();
 }
 image.onclick=enlarge;
 image.onkeydown=e=>{if(e.key==='Enter'||e.key===' ')enlarge(e);};
}
function showDocumentImages(doc,reference,signal){
 const documentView=window.OrreryConversationDocument;
 documentView.showRemoteImages(doc);
 const queue=[];let active=0;
 function pump(){
  while(active<4&&queue.length&&!signal.aborted){
   const node=queue.shift(),embed=node.documentMedia;
   if(!node.isConnected)continue;
   active++;
   documentRequest(reference,{target:embed.target,wiki:embed.wiki,media:embed.kind},signal).then(value=>{
    if(!node.isConnected||signal.aborted)return;
    let content;
    if(pngSource(value)){
     content=documentView.mediaElement('image',embed.alt);
     content.width=value.width;content.height=value.height;paintImage(content,value);
     enableDocumentZoom(content,signal);
    }else content=nativeDocumentMedia(value,embed.alt,embed.page,{signal});
    if(!content)throw Error(pixelLimit(value)?'preview_pixel_limit':'preview_unavailable');
    documentView.sizeMedia(content,embed);
    node.replaceChildren(content);node.style.minHeight='';
   }).catch(error=>{if(!signal.aborted)node.textContent=error.message==='preview_pixel_limit'?previewMessages.preview_pixel_limit:embed.alt+' · Preview unavailable';})
     .finally(()=>{active--;pump();});
  }
 }
 const observer=new IntersectionObserver(entries=>{
  for(const entry of entries)if(entry.isIntersecting){observer.unobserve(entry.target);queue.push(entry.target);}
  pump();
 },{root:doc.closest('.conversation-preview-body'),rootMargin:'160px'});
 for(const node of doc.querySelectorAll('[data-document-embed]')){
  if(node.documentMedia)observer.observe(node);
 }
 signal.addEventListener('abort',()=>observer.disconnect(),{once:true});
 return observer;
}

function markdownPreview(text,head,close,view,{source:origin,reference,follow,saved,heading,wiki,documentPath,status,updated}={}){
 const source=make('textarea','conversation-preview-text conversation-preview-source');
 source.setAttribute('aria-label','Markdown source');
 source.autocapitalize='off';source.spellcheck=false;source.value=text;
 // A textarea normalizes line endings. Keep the original bytes for an unchanged download.
 let original=source.value;
 const read=()=>source.value===original?text:source.value;
 const documentView=window.OrreryConversationDocument;
 const heldRoot=root,version=recordVersion,agent=name;
 const current=()=>root===heldRoot&&recordConfirmed&&recordVersion===version&&name===agent;
 const canQuote=()=>current()&&window.OrreryMobileTerminal?.canReference?.();
 let mediaObserver=null;
 function draw(value){
  if(!REF.test(reference??'')){
   const doc=body(value,true,undefined,false,{obsidian:true});doc.classList.add('conversation-preview-markdown');
   documentView?.showRemoteImages(doc);
   return doc;
  }
  documentReading?.abort();
  const controller=new AbortController();documentReading=controller;
  const doc=make('div','conversation-text conversation-preview-markdown');
  markdown().renderDocument(value,doc,{obsidian:true,wikiLink:documentView.wikiLink,relativeLink:documentView.relativeLink,
   media:spec=>documentView.embed(reference,spec),codeControls:true});
  const open=link=>follow(link,read(),documentView.captureLayout(doc,view));
  documentView.resolveLinks(doc,reference,
   (id,links,signal)=>documentRequest(id,{links},signal),open,controller.signal);
  return doc;
 }
 function show(doc,value=text){
  if(REF.test(reference??''))mediaObserver ||= showDocumentImages(doc,reference,documentReading.signal);
  if(!record&&value===text&&typeof documentPath==='string'&&window.OrreryMobileTerminal?.inputAvailable?.()&&documentView){
   documentQuoting?.abort();documentQuoting=new AbortController();
   const marksHost=make('div','doc-comment-marks');
   doc.style.position='relative';
   doc.append(marksHost);
   const signal=documentQuoting.signal;
   const ensureMdSession=()=>openDocCommentSession({
    agent,source:origin,path:documentPath,host:panel,head,pngBytesFn:pngBytes,getScrollHost:()=>view,getDocEl:()=>doc,getMarksHost:()=>marksHost,
    onQuote:chosen=>window.OrreryMobileTerminal?.reference?.({...chosen,agent,kind:'document',isCurrent:current,onError:reason=>{status.textContent=reason;}},()=>closePreview()),
    isCurrent:current,onError:reason=>{status.textContent=reason;},
   }).then(s=>{
    if(signal.aborted||!doc.isConnected){s?.destroy?.();if(docCommentSession===s)docCommentSession=null;return null;}
    signal.addEventListener('abort',()=>{docCommentSession?.destroy?.();docCommentSession=null;marksHost.remove();},{once:true});
    return s;
   });
   // Reserve both positions before the first paint, even on a cold script load.
   const badge=previewButton('doc-comment-badge','comments','Open staged comments');
   badge.disabled=true;
   head.insertBefore(badge,head.querySelector('strong').nextSibling);
   const edit=previewButton('conversation-preview-frame','pencil','Add notes');
   edit.setAttribute('aria-pressed','false');edit.disabled=true;
   head.insertBefore(edit,close);
   signal.addEventListener('abort',()=>{edit.remove();badge.remove();},{once:true});
   void ensureMdSession().then(async s=>{
    if(!s||!s.enablePaper)return;
    edit.onclick=()=>{
     const on=edit.getAttribute('aria-pressed')!=='true';
     edit.setAttribute('aria-pressed',String(on));edit.classList.toggle('is-active',on);s.showInk(on);
    };
    await s.enablePaper(view,()=>window.OrreryInk.markdown(doc,view),t=>{status.textContent=t;},current,edit)
     .catch(()=>{edit.disabled=false;s.penUnavailable(edit);});
   }).catch(()=>edit.remove());
   documentView.quoteSelection({doc,view,host:panel,path:documentPath,signal,canReply:canQuote,
    onComment:(chosen,clearSelection)=>{
     ensureMdSession().then(s=>{
      if(!s){status.textContent='Comments unavailable right now.';return;}
      s.openForRange(chosen);
      clearSelection();
     });
    },
    reply:(value,clearSelection)=>window.OrreryMobileTerminal.reference({...value,agent,kind:'document',isCurrent:current,
     onError:reason=>{status.textContent=reason;}},()=>{
     clearSelection();closePreview();
    })});
   // Place Quote beside Comment and Read below (or above) the selection so no right gutter is reserved.
   const quoteBtn=panel.querySelector('.document-quote-button');
   const commentBtn=panel.querySelector('.doc-comment-trigger');
   previewIcon(quoteBtn,'reply');
   if(commentBtn)previewIcon(commentBtn,'pencil');
   const placeSelectionBar=()=>{
    if(signal.aborted||!quoteBtn)return;
    const speaker=panel.querySelector('.read-selection');
    const sel=getSelection();
    if(quoteBtn.hidden){
     if(speaker&&sel&&!sel.isCollapsed&&sel.rangeCount){
      const b=sel.getRangeAt(0).getBoundingClientRect(),a=view.getBoundingClientRect();
      if(b.bottom<=a.top||b.top>=a.bottom){if(!speaker.hidden)speaker.hidden=true;}
     }
     return;
    }
    if(!sel||sel.isCollapsed||!sel.rangeCount)return;
    const bounds=sel.getRangeAt(0).getBoundingClientRect(),area=view.getBoundingClientRect();
    if(!bounds.width&&!bounds.height)return;
    if(speaker?.hidden)speaker.hidden=false;
    const items=[commentBtn&&!commentBtn.hidden?commentBtn:null,quoteBtn,speaker].filter(Boolean);
    const sizes=items.map(el=>[el.offsetWidth||44,el.offsetHeight||44]);
    const gap=4,total=sizes.reduce((w,[ew])=>w+ew,0)+gap*(items.length-1);
    const h=Math.max(...sizes.map(([,eh])=>eh));
    const below=bounds.bottom+22,above=bounds.top-h-22;
    let top,left;
    if(below+h<=area.bottom-4){
     top=Math.round(below);left=Math.max(area.left+8,Math.min(bounds.left,area.right-total-8));
    }else if(above>=area.top){
     top=Math.round(above);left=Math.max(area.left+8,Math.min(bounds.left,area.right-total-8));
    }else{
     const hr=head.getBoundingClientRect();
     top=Math.round(hr.top);left=hr.left;
    }
    items.forEach((el,i)=>{
     const l=Math.round(left)+'px',t=top+'px';
     if(el.style.left!==l)el.style.left=l;
     if(el.style.top!==t)el.style.top=t;
     left+=sizes[i][0]+gap;
    });
   };
   const barObserver=new MutationObserver(placeSelectionBar);
   for(const el of [quoteBtn,commentBtn].filter(Boolean))barObserver.observe(el,{attributes:true,attributeFilter:['style','hidden']});
   signal.addEventListener('abort',()=>{
    barObserver.disconnect();
    const sp=panel.querySelector('.read-selection');if(sp?.hidden)sp.hidden=false;
   },{once:true});
  }
 }
 let rendered=text,doc=draw(text);
 const owner=head.parentElement;
 // Reuse conversation observations. A deferred check runs after selection or editing ends.
 const scope=new AbortController(),{signal}=scope;
 let due=false,checking=null,baseline=null,stopped=false,revision=0;
 const visible=()=>!signal.aborted&&owner===panel&&current()&&!document.hidden&&owner.getClientRects().length&&
  (!window.frameElement||window.frameElement.getClientRects().length);
 const touches=new Set();
 const busy=()=>touches.size||!doc?.isConnected||rendered!==text||read()!==text||
  owner.querySelector('.doc-comment-popover:not([hidden]),.doc-comment-sheet,dialog[open]')||
  (!getSelection().isCollapsed&&owner.contains(getSelection().anchorNode));
 async function latest(signal){
  if(origin.note)return documentRequest(origin.note.reference,{target:origin.note.target,wiki:origin.note.wiki},signal);
  if(origin.path)return pathRequest({path:origin.path},signal);
  const response=await fetch((record?.prefix??relayPrefix)+'/view/conversation/preview?name='+encodeURIComponent(record?.key??baseName)+'&ref='+origin.ref,
   {cache:'no-store',referrerPolicy:'no-referrer',signal});
  if(!response.ok)return;
  const raw=await response.text();
  if(raw.length<=MAX_PREVIEW_BYTES)return JSON.parse(raw);
 }
 // Older cockpits only offer synchronous marking on a copy. Splitting displayed text nodes
 // would break Demo's reversible masks across words and selection copying.
 function highlight(changes,before){
  if(changes.markRanges){
   const saved=revision;
   void changes.markRanges(doc,before,()=>!signal.aborted&&revision===saved);
   return;
  }
  const demo=window.OrreryDemo;
  if(demo?.on){demo.maskContent(doc);demo.maskContent(before);}
  const copy=doc.cloneNode(true);
  changes.remember(copy);
  changes.mark(copy,before);
  const ranges=new Highlight(),original=changes.texts(doc);
  let part=original.next().value;
  for(const {node,at} of changes.texts(copy)){
   if(!node.parentElement.hasAttribute('data-changed-words'))continue;
   while(part&&part.at+part.node.length<=at)part=original.next().value;
   if(!part||at+node.length>part.at+part.node.length)continue;
   const range=document.createRange();
   range.setStart(part.node,at-part.at);range.setEnd(part.node,at-part.at+node.length);
   ranges.add(range);
  }
  CSS.highlights.set('document-changed',ranges);
 }
 function redraw(value,changes){
  revision++;
  const next=value.text;
  // Keep the document root, its selection listeners and the pending comment session.
  const marks=doc.querySelector(':scope > .doc-comment-marks');
  const top=view.getBoundingClientRect().top;
  const blocks=[];
  if(view.scrollTop){
   let lo=0,hi=doc.children.length-(marks?1:0);
   const count=hi;
   while(lo<hi){
    const mid=(lo+hi)>>1;
    if(doc.children[mid].getBoundingClientRect().bottom<=top)lo=mid+1;else hi=mid;
   }
   for(const i of [lo,lo+1,lo-1,lo+2])if(i>=0&&i<count){
    const n=doc.children[i];blocks.push([n,n.getBoundingClientRect().top]);
   }
  }
  // Bound the word comparison, including the original version kept for later saves.
  const compare=changes&&CSS.highlights&&Math.max(text.length,baseline?.size||0)+next.length<=200000;
  if(compare&&!baseline){
   baseline={size:text.length,doc:make('div')};
   markdown().renderDocument(text,baseline.doc,{obsidian:true,codeControls:true});
  }
  reference=value.document;
  const fresh=draw(next);
  marks?.remove();
  docCommentSession?.relocate(changes,fresh);
  if(compare){
   if(!doc.hasAttribute('data-renewed'))changes.remember(doc);
   changes.renew(doc,fresh);
   highlight(changes,baseline.doc);
   doc.dataset.renewed='1';
  }else{
   baseline=null;delete doc.dataset.renewed;CSS.highlights?.delete('document-changed');
   doc.replaceChildren(...fresh.childNodes);
  }
  if(marks)doc.append(marks);
  if(documentReading)mediaObserver=showDocumentImages(doc,reference,documentReading.signal);
  text=rendered=next;source.value=next;original=source.value;
  updated(value);
  if(!stopped)status.textContent=value.truncated?'Showing the start of the file.':'';
  const kept=blocks.find(([n])=>n.isConnected);
  if(kept)view.scrollTop+=kept[0].getBoundingClientRect().top-kept[1];
  docCommentSession?.paintMarks();
 }
 async function run(){
  if(!due||checking||!visible()||busy())return;
  due=false;
  const request=checking=new AbortController(),timeout=setTimeout(()=>request.abort(),WAIT);
  try{
   const value=await latest(request.signal);
   if(request.signal.aborted||!visible()||!value?.ok||typeof value.text!=='string'||value.text===text)return;
   if(busy()){due=true;return;}
   if(owner.querySelector('.read-bar')){
    stopReading();stopped=true;status.textContent='Reading stopped. The file changed.';
   }
   if(value.kind!=='text'||value.document_path!==documentPath)return;
   if(!window.OrreryDocumentChanges)await import('/view/conversation/document-changes.js').catch(()=>{});
   if(request.signal.aborted||!visible())return;
   if(busy()||owner.querySelector('.read-bar')){due=true;return;}
   redraw(value,window.OrreryDocumentChanges);
  }catch{/* The next file or activity observation can retry. */}
  finally{clearTimeout(timeout);checking=null;if(due)void run();}
 }
 owner.look=()=>{due=true;queueMicrotask(run);};
 owner.resumeCheck=run;
 owner.working=window.OrreryMobileAgent?.forName(name)?.state==='work';
 owner.stopFollowing=()=>{scope.abort();checking?.abort();CSS.highlights?.delete('document-changed');};
 document.addEventListener('visibilitychange',()=>{
  if(document.hidden){touches.clear();checking?.abort();}
 },{signal});
 view.addEventListener('pointerdown',event=>touches.add(event.pointerId),{signal});
 for(const type of ['pointerup','pointercancel'])window.addEventListener(type,event=>{
  if(touches.delete(event.pointerId)&&due)requestAnimationFrame(run);
 },{signal,capture:true});
 document.addEventListener('selectionchange',run,{signal});
 owner.addEventListener('click',event=>{
  if(stopped&&event.target.closest('.read-choice')){stopped=false;status.textContent='';}
  queueMicrotask(run);
 },{signal});
 const listenAll=readButton('Read aloud');
 listenAll.classList.add('read-document');
 listenAll.onclick=()=>listen(head.parentElement,doc,api=>api.textViewer(api.markdownBlocks(doc)));
 if(window.OrreryMobileTerminal?.inputAvailable?.())head.insertBefore(listenAll,close);
 view.append(doc);
 show(doc);
 documentView?.restoreLayout(doc,saved);
 if(saved?.scrollTop)view.scrollTop=saved.scrollTop;
 if(heading)documentView?.jump(doc,heading,view,wiki);
 const toggle=make('button','icon-button conversation-preview-toggle');toggle.type='button';
 const namespace='http://www.w3.org/2000/svg';
 const svg=document.createElementNS(namespace,'svg'),path=document.createElementNS(namespace,'path');
 svg.setAttribute('class','mobile-icon');svg.setAttribute('viewBox','0 0 24 24');svg.setAttribute('aria-hidden','true');
 path.setAttribute('d','m8 6-6 6 6 6m8-12 6 6-6 6');
 svg.append(path);toggle.append(svg);
 function label(editing){
  listenAll.hidden=editing;
  toggle.title=editing?'Show rendered Markdown':'Edit Markdown source';
  toggle.setAttribute('aria-label',toggle.title);
  toggle.classList.toggle('active',editing);
 }
 label(false);
 toggle.onclick=()=>{
  const editing=!source.isConnected;
  const value=read();
  if(editing){revision++;documentQuoting?.abort();documentQuoting=null;CSS.highlights?.delete('document-changed');}
  if(editing&&REF.test(reference??'')){
   documentReading?.abort();documentReading=null;
   stopPreviewMedia(doc);mediaObserver=null;doc=null;
  }
  if(!editing&&(!doc||rendered!==value)){rendered=value;doc=draw(value);}
  view.replaceChildren(editing?source:doc);
  if(!editing)show(doc,value);
  view.scrollTop=0;
  label(editing);
  if(editing)source.focus({preventScroll:true});
 };
 head.insertBefore(toggle,close);
 return read;
}
function pngBytes(data){const raw=atob(data),out=new Uint8Array(raw.length);for(let i=0;i<raw.length;i++)out[i]=raw.charCodeAt(i);return out;}
async function openPreview(x,options={},renewed=null){
 stopReading();
 const {trail=[],saved,heading,wiki,focus=document.activeElement}=options;
 closePreview();if(!root)return;
 syncPinOwner();
 pinJump=options.pin||null;
 previewRequest={x,options};
 const html=x.format==='html',key=JSON.stringify([source().prefix,source().key,x.ref,x.path,x.note,html?null:options.pinPath]);
 previewFocus=focus;
 const g=gen,box=make('div','conversation-preview');panel=box;box.setAttribute('role','dialog');box.setAttribute('aria-label','Preview of '+x.label);
 const head=make('div','conversation-preview-head'),close=previewButton('conversation-preview-close','close','Close');
 close.onclick=()=>window.OrreryMobilePane?.sticker?window.OrreryMobilePane.close():closePreview(true);
 const title=make('strong','',x.label);
 if(trail.length){
  const back=previewButton('conversation-preview-back','chevron','Back');
  back.onclick=()=>{
   const previous=trail.at(-1);
   openPreview(previous.ref,{trail:trail.slice(0,-1),saved:previous,focus});
  };
  head.append(back);
 }
 head.append(title,close);
 const office=/\.(docx|pptx)$/i.test(x.path||x.label);
 const state=make('p','conversation-preview-status',office?'Preparing PDF with LibreOffice…':'Loading preview…');state.setAttribute('role','status');
 const view=make('div','conversation-preview-body');box.append(head,state,view);root.append(box);window.OrreryMobileBack?.sync();
 window.OrreryStickers?.mount?.();
 close.focus?.({preventScroll:true});
 const c=new AbortController();controllers.preview=c;let late=false;const t=setTimeout(()=>{late=true;c.abort();},office?100000:WAIT);
 let v=null,card;
 try{
  if(saved)v=saved.data;
  else if(x.note){
   const {target,wiki}=x.note;
   v=await documentRequest(x.note.reference,wiki===false?{target,wiki}:{target},c.signal);
  }
  else{
   const target=source(),url=target.prefix+'/view/conversation/preview?name='+encodeURIComponent(target.key)+'&ref=';
   const once=async (ref,asHtml=html,signal=c.signal)=>{
    const r=await fetch(url+ref+(asHtml?'&html=1':''),
     {credentials:'same-origin',cache:'no-store',referrerPolicy:'no-referrer',signal});
    if(r.status===401||r.status===403)throw Error('denied');
    const raw=await r.text();if(raw.length>(asHtml?16*1024*1024:MAX_PREVIEW_BYTES))throw Error('preview_too_large');
    const value=r.status===410?{error:'preview_expired'}:JSON.parse(raw);
    if(asHtml&&target.prefix&&((r.status===400&&value.error==='invalid_preview_query')||
       (r.ok&&value.error==='html_update_required'))){
     const plain=await once(ref,false);
     if(plain.ok&&plain.kind==='text')plain.notice='Update ORRERY on the other PC to comment on HTML.';
     return plain;
    }
    return value;
   };
   const lookup=async (ref,signal=c.signal)=>{
    let value=await once(ref,html&&!x.expand,signal);
    while(value.error==='office_pending'&&!signal.aborted){
     await new Promise(resolve=>setTimeout(resolve,400));
     value=await once(ref,html&&!x.expand,signal);
    }
    return value;
   };
   card=async signal=>{
    const data=await lookup(x.ref,signal);
    if(data?.error==='preview_expired'&&!options.pinPath){
     // Relay restart: only the same recorded delivery may replace this phone token.
     const old=events.find(e=>e.shown&&e.files?.includes(x));
     if(old){
      // A visible delivery can be older than the latest 40 events. Never
      // append these pages or change the Reader's own scroll cursor.
      let cursor=null,event;
      for(let i=0;i<MAX_KEPT/PAGE_EVENTS&&!signal.aborted&&panel===box;i++){
       if(source().key!==target.key||source().prefix!==target.prefix)break;
       const page=await request(cursor,'reissue');
       if(!page?.ok)break;
       event=page.events.find(e=>e.id===old.id);
       if(event||!REF.test(page.older)||page.older===cursor)break;
       cursor=page.older;
      }
      const file=event?.shown&&event.ts===old.ts&&event.role===old.role&&event.kind===old.kind&&
       event.step?.id===old.step?.id&&event.files?.[old.files.indexOf(x)];
      if(!signal.aborted&&panel===box&&file&&file.label===x.label&&file.kind===x.kind&&
         event.files.length===old.files.length&&event.files.filter(f=>f.label===x.label).length===1&&
         REF.test(file.ref)&&file.ref!==x.ref){
       return {data:await lookup(file.ref,signal),ref:file.ref};
      }
     }
    }
    return {data,ref:x.ref};
   };
   let expiredRef;
   if(!x.path){
    const found=renewed??await card(c.signal);
    v=found.data;
    if(v?.ok&&!c.signal.aborted&&panel===box)x.ref=found.ref;
    if(!x.expand&&!options.pinImage&&options.pinPath&&v?.error==='preview_expired'){
     expiredRef=x.ref;
     x={label:x.label,path:options.pinPath};v=null;
    }
   }
   if(x.path&&!html&&!/\.(?:pdf|docx|pptx|xlsx|mp4|mov|webm|stl|obj)$/i.test(x.path))v=await pathRequest({path:x.path},c.signal);
   else if(x.path){
    // Prefer a recorded card with the same full path.
    const tried=new Set(),label=Array.from(x.path.split('/').pop()).slice(0,160).join('');
    if(expiredRef)tried.add(expiredRef);
    for(const file of events.flatMap(e=>e.files||[]).reverse()){
     if(file.label!==label||!REF.test(file.ref)||tried.has(file.ref))continue;
     tried.add(file.ref);
     const data=await lookup(file.ref);
     if(!data.ok){v=data;continue;}
     if(data.document_path===x.path){v=data;x=file;break;}
    }
    if(x.path&&x.event&&!target.prefix&&!c.signal.aborted&&panel===box){
     let issued;
     try{
      issued=await pathRequest({path:x.path,event:x.event},c.signal);
     }catch(error){
      if(error.message==='denied'||c.signal.aborted)throw error;
      // Older relays and cockpits can only open recorded cards.
     }
     if(REF.test(issued?.ref)){
      x={ref:issued.ref,label,kind:'file',format:x.format};
      v=await lookup(x.ref);
     }
    }
    if(!v)throw Error('preview_card_missing');
   }
  }
 }catch(error){v={ok:false,error:late||error.name==='AbortError'?'history_slow':error instanceof TypeError?'history_unavailable':error.message};}
 finally{clearTimeout(t);if(controllers.preview===c)controllers.preview=null;}
 if(g!==gen||panel!==box)return;
 previewRequest=null;
 const offline=recent?.key===key&&temporaryFailure(v?.error);
 if(offline)v=recent.data;
 else if(!saved&&(v?.ok===true||recent?.key===key))forgetPreview();
 if(!saved&&!offline&&v?.ok===true)recent={key,data:v};
 if(options.pinImage&&v?.ok&&v.image_version!==options.pinImage)v={ok:false,error:'preview_changed'};
 const cache=saved?null:recent;
 if(renewed&&cache)cache.bytes=renewed.bytes;
 const label=(x.note||x.path)&&v?.label?v.label:x.label;
 const visualOptions=()=>{
  const version=recordVersion,agent=name;
  return {box,head,close,view,state,x,v,label,agent,pngBytes,loadDocComments,previewButton,openDocCommentSession,
   editable:!record&&window.OrreryMobileTerminal?.inputAvailable?.(),current:()=>panel===box&&gen===g,
   recipient:()=>gen===g&&name===agent&&recordConfirmed&&recordVersion===version,
   region:{prefix:relayPrefix,body:{name:baseName,ref:x.ref}}};
 };
 title.textContent=label;box.setAttribute('aria-label','Preview of '+label);
 if(offline)title.title='Offline copy';
 if(html&&x.ref&&!source().prefix&&v?.error==='html_update_required'){
  state.textContent='Update cockpit on this PC to comment on HTML.';
  const link=make('a','conversation-chip file previewable','Open in browser');
  link.href='/view/conversation/html?'+new URLSearchParams({name:source().key,ref:x.ref});
  link.target='_blank';link.rel='noopener noreferrer';view.append(link);
 }else if(html&&x.ref&&v?.ok===true&&v.kind==='html'&&typeof v.text==='string'){
  const held=name,owner=root,version=recordVersion,live=()=>panel===box;
  try{
   const viewer=await import('/html_view.js');
   if(!live())return;
   const edit=!record&&window.OrreryMobileTerminal?.inputAvailable?.()?previewButton('conversation-preview-frame','pencil','Add notes'):null;
   const session=edit&&openDocCommentSession({agent:held,source:x,path:v.document_path,host:box,head,pngBytesFn:pngBytes,getScrollHost:()=>view,
    isCurrent:()=>root===owner&&name===held&&recordConfirmed&&recordVersion===version,onError:reason=>{state.textContent=reason;}});
   box.stopFollowing=viewer.mount({view,head,close,state,edit,session,data:v,ref:x.ref,target:x.expand?null:source(),scene:options.scene,live,fetch});
  }catch{state.textContent='Could not load HTML preview.';}
 }else if(v?.ok===true&&v.kind==='workbook'&&x.ref){
  const held=name,owner=root,version=recordVersion,current=()=>root===owner&&name===held&&recordConfirmed&&recordVersion===version;
  try{
   const book=await import('/view/conversation/workbook.js');
   if(panel!==box)return;
   state.textContent='';
   const edit=!record&&window.OrreryMobileTerminal?.inputAvailable?.()?previewButton('conversation-preview-frame','pencil','Comment on cells'):null;
   if(edit)head.insertBefore(edit,close);
   const quote=chosen=>window.OrreryMobileTerminal?.reference?.({...chosen,path:v.document_path,agent:held,kind:'document',
    isCurrent:current,onError:reason=>{state.textContent=reason;}},()=>closePreview());
   const workbook=book.mount({body:view,data:v,edit,live:()=>panel===box&&!document.hidden,
    read:async signal=>{
     const r=await fetch(source().prefix+'/view/conversation/preview?name='+encodeURIComponent(source().key)+'&ref='+x.ref,
      {cache:'no-store',referrerPolicy:'no-referrer',signal});
     const data=await r.json();
     if(cache&&data.kind==='workbook')cache.data=data;
     if(panel===box&&data.kind==='workbook'&&data.document_path===v.document_path)
      (await comments)?.checkCells?.(data.version);
     return data;
    },
    stage:async({heading,text})=>{
     const cellVersion=workbook.version,rect=view.querySelector('td[aria-selected=true]')?.getBoundingClientRect();
     const session=await comments;
     if(panel!==box||cellVersion!==workbook.version)return;
     if(session?.openForSelection)session.openForSelection({heading,text,rect,cellVersion});
     else quote({heading,text});
    }});
   const comments=edit&&workbook.markNotes&&openDocCommentSession({
    agent:held,source:x,path:v.document_path,host:box,head,isCurrent:current,getScrollHost:()=>view.querySelector('.workbook section'),
    onQuote:quote,onChange:workbook.markNotes,onError:reason=>{state.textContent=reason;},
    onJump:note=>{
     if(note.cellVersion===workbook.version)workbook.jump(note);
     else state.textContent='This comment refers to an earlier version of the workbook.';
    },
   }).then(session=>{session?.checkCells?.(v.version);return session;});
   box.look=workbook.look;box.resumeCheck=workbook.free;box.stopFollowing=workbook.stop;
   box.working=window.OrreryMobileAgent?.forName(name)?.state==='work';
  }catch{state.textContent='Could not load the spreadsheet viewer.';}
 }else if(v?.ok===true&&v.kind==='text'&&typeof v.text==='string'&&!x.markdown){
  state.textContent=v.truncated===true?'Showing the start of the file.':'';
  const text=v.text;
  let read=()=>text;
  if(/\.(?:md|markdown)$/i.test(label)&&markdown()){
   const follow=(link,source,layout)=>{
    const previous={ref:x,data:{...v,text:source,document_path:source===v.text?v.document_path:undefined},...layout};
    const next={trail:[...trail,previous].slice(-32),heading:link.heading,wiki:link.wiki,focus};
    if(link.target){
     const child={label:link.label,note:{reference:v.document,target:link.target,wiki:link.wiki}};
     if(!v.truncated&&source===v.text)child.parentImage={delivery:deliveryFor(x.ref),text:source};
     openPreview(child,next);
    }
    else openPreview(x,{...next,saved:{data:previous.data,...layout}});
   };
   read=markdownPreview(text,head,close,view,{source:x,reference:v.document,follow,saved,heading,wiki,documentPath:v.document_path,status:state,updated:data=>{v=data;if(cache)cache.data=data;}});
  }else view.append(make('pre','conversation-preview-text',text));
  saveButton(head,close,label,()=>new Blob([read()],{type:'text/plain;charset=utf-8'}));
 }else if(v?.ok===true&&pngSource(v)){
  const stageWrap=make('div','doc-image-stage');
  stageWrap.style.cssText='position:relative;display:inline-block;max-width:100%;margin:0 auto';
  const img=make('img','conversation-preview-image');img.alt=label;img.width=v.width;img.height=v.height;
  paintImage(img,v);state.textContent='';stageWrap.append(img);
  view.style.textAlign='center';view.append(stageWrap);
  const data=v.data,blob=()=>new Blob([pngBytes(data)],{type:'image/png'});blob.image=true;saveButton(head,close,label,blob);
  if(!record&&window.OrreryMobileTerminal?.inputAvailable?.()&&v.animated!==true){
   const heldAgent=name,heldRoot=root,heldVersion=recordVersion;
   // Keep internal ref tokens out of outgoing File: headers; isolate drafts by storagePath.
   const imgPath=v.document_path||x.path||v.label||x.label||label;
   const origin=x.origin||{...imageOwner(),delivery:x.parentImage?.delivery||deliveryFor(x.ref),sticker:x.sticker,
    width:v.orig_width||v.width,height:v.orig_height||v.height};
   if(x.parentImage&&origin.delivery){
    const hash=await documentHash(x.parentImage.text);
    if(panel!==box||c.signal.aborted)return;
    if(hash)origin.document={hash,target:x.note.target,wiki:x.note.wiki!==false};
    else delete origin.delivery;
   }
   const imgStorage=options.paste?.id||v.document_path||x.path||(x.ref?'ref:'+x.ref:label);
   const origW=v.orig_width||v.width,origH=v.orig_height||v.height;
   const currentImg=()=>root===heldRoot&&(options.paste?options.paste.current():recordConfirmed)&&recordVersion===heldVersion&&name===heldAgent;
   const imgSha=typeof v.image_version==='string'&&/^[0-9a-f]{64}$/.test(v.image_version)?v.image_version:'';
   const regionBody=x.ref&&REF.test(x.ref)?{name:baseName,ref:x.ref}:
    x.note?.reference&&x.note?.target?{name:baseName,document:x.note.reference,target:x.note.target,wiki:x.note.wiki!==false}:
    x.path?{name:baseName,path:x.path}:null;
   const imageRegionTarget=regionBody?{prefix:relayPrefix,body:regionBody}:null;
   let imgFraming=false,regionBound=false;
   const marksLayer=make('div','doc-comment-marks'),regionLayer=make('div','doc-region-layer');
   stageWrap.append(marksLayer,regionLayer);
   const frameBtn=previewButton('conversation-preview-frame','pencil','Frame image region');
   frameBtn.setAttribute('aria-pressed','false');
   const toggleFrame=next=>{
    imgFraming=next===undefined?!imgFraming:Boolean(next);
    frameBtn.setAttribute('aria-pressed',String(imgFraming));
    frameBtn.classList.toggle('is-active',imgFraming);
    regionLayer.classList.toggle('is-active',imgFraming);
    docCommentSession?.showInk?.(imgFraming);
    state.textContent=imgFraming?'Drag one finger across the image to frame a region.':'';
   };
   const ensureSession=()=>openDocCommentSession({
    paste:options.paste,agent:heldAgent,source:{...x,origin,imageVersion:imgSha},path:imgPath,storagePath:imgStorage,host:panel,head,
    getScrollHost:()=>view,getDocEl:()=>stageWrap,getMarksHost:()=>marksLayer,
    isCurrent:currentImg,imageRegionTarget,pngBytesFn:pngBytes,onError:reason=>{state.textContent=reason;},
   }).then(s=>{
    if(!s||!panel||panel!==box)return null;
    if(!regionBound&&window.OrreryMobileDocComments){
     regionBound=true;
     if(imgSha&&(options.paste||regionBody)){
      let scale=1;
      s.inkPage(stageWrap,1,760*origH/origW);
      s.enableInk({share:!options.paste&&!relayPrefix&&!source().prefix&&!regionBody.document&&regionBody,
       version:imgSha,current:currentImg,active:imgFraming,zoom(ratio){
       scale=Math.min(5,Math.max(1,scale*ratio));
       stageWrap.style.maxWidth='none';stageWrap.style.width=scale*100+'%';img.style.width='100%';
      }}).catch(()=>s.penUnavailable(frameBtn));
     }
     window.OrreryMobileDocComments.bindRegionDraw(regionLayer,{
      isActive:()=>imgFraming,
      onCommit:(box,rect)=>{
       const [x0,y0,x1,y1]=box;
       if(!imgSha){state.textContent='Image version unavailable. Cannot frame this image.';return;}
       const px0=Math.min(origW-1,Math.max(0,Math.round((x0/10000)*origW)));
       const py0=Math.min(origH-1,Math.max(0,Math.round((y0/10000)*origH)));
       const px1=Math.max(px0+1,Math.min(origW,Math.round((x1/10000)*origW)));
       const py1=Math.max(py0+1,Math.min(origH,Math.round((y1/10000)*origH)));
       const formatted=window.OrreryDocumentQuote?.formatImageAreaNote?.({x0:px0,y0:py0,x1:px1,y1:py1,width:origW,height:origH,sha256:imgSha});
       if(!formatted){state.textContent='Could not frame this region.';return;}
       s.openForArea({box,heading:formatted.heading,text:formatted.text,rect,imageVersion:imgSha});
      },
     });
    }
    return s;
   });
   frameBtn.onclick=async()=>{if(!await ensureSession()){state.textContent='Comments unavailable right now.';return;}toggleFrame();};
   head.insertBefore(frameBtn,head.querySelector('.conversation-preview-save')||close);
   void ensureSession();
  }else if(v.animated===true){
   state.textContent='Animated images cannot be framed.';
  }
 }else if(v?.ok===true&&v.kind==='pdf'&&v.mime==='application/pdf'&&REF.test(v.media_ref??'')&&useInAppPdf()){
  const mediaBase=source().prefix+'/view/conversation/document-media?name='+encodeURIComponent(source().key)+'&ref=';
  const url=mediaBase+v.media_ref;
  const page=heading?.startsWith('page=')&&/^[1-9]\d{0,8}$/.test(heading.slice(5))?heading.slice(5):undefined;
  state.textContent='';view.classList.add('is-pdf-preview');
  previewPdfAbort=new AbortController();
  const canComment=!record&&window.OrreryMobileTerminal?.inputAvailable?.()===true;
  let pdfHandle=null;
  const resume=options.pdfResume;
  if(x.ref&&!saved){
   const {signal}=previewPdfAbort;
   let due=false,checking=false;
   const ready=()=>!signal.aborted&&box===panel&&!document.hidden&&box.getClientRects().length&&
    (!canComment||docCommentSession?.hasDraft?.()===false)&&!box.querySelector('.read-bar,dialog[open]')&&
    (getSelection().isCollapsed||!box.contains(getSelection().anchorNode));
   box.look=()=>{due=true;void box.resumeCheck();};
   box.working=window.OrreryMobileAgent?.forName(name)?.state==='work';
   box.resumeCheck=async()=>{
    if(!due||checking||!ready())return;
    due=false;checking=true;
    try{
     const response=await fetch(url,{method:'HEAD',cache:'no-store',signal});
     if(response.status!==400&&response.status!==410)return;
     if(!ready()){due=true;return;}
     let fresh;
     // Keep the current pages through conversion and download, including expired media.
     const controller=new AbortController(),stop=()=>controller.abort();
     const timer=setTimeout(stop,office?100000:WAIT);
     signal.addEventListener('abort',stop,{once:true});
     try{
      const {data,ref}=await card(controller.signal);
      if(!data.ok||data.kind!=='pdf'||data.mime!=='application/pdf'||!REF.test(data.media_ref??'')||
         !v.document_path||data.document_path!==v.document_path)throw Error('preview_expired');
      const viewer=await loadPdfViewer();
      const bytes=await viewer.fetchPdfBytes(mediaBase+data.media_ref,controller.signal,null,fetch);
      fresh={data,ref,bytes};
     }finally{clearTimeout(timer);signal.removeEventListener('abort',stop);}
     if(!window.OrreryDocumentChanges)await import('/view/conversation/document-changes.js').catch(()=>{});
     if(!ready()){due=true;return;}
     const pdfResume=pdfHandle?.snapshot?.();
     void openPreview(x,{...options,focus:previewFocus,pdfResume,heading:'page='+(pdfResume?.page||1)},fresh);
    }catch{if(!signal.aborted)state.textContent='Could not refresh. Still showing the earlier file.';}
    finally{checking=false;}
   };
  }
  if(!canComment){
   mountPdfInto(view,{url,page,resume,signal:previewPdfAbort.signal,cache,onReady:h=>{pdfHandle=h;}});
  }else{
   const pdfPath=v.document_path||x.path||v.label||x.label||label;
   const pdfStorage=v.document_path||x.path||(x.ref?'ref:'+x.ref:label);
   const heldAgent=name,heldRoot=root,heldVersion=recordVersion;
   const currentPdf=()=>root===heldRoot&&recordConfirmed&&recordVersion===heldVersion&&name===heldAgent;
   const ensureSession=()=>openDocCommentSession({
    agent:heldAgent,source:x,path:pdfPath,storagePath:pdfStorage,host:panel,head,
    imageRegionTarget:{prefix:source().prefix,body:{name:source().key}},pngBytesFn:pngBytes,
    getScrollHost:()=>view.querySelector('.pdf-viewer-scroll')||view,
    getDocEl:()=>view.querySelector('.pdf-viewer-pages'),
    getPageMarksHost:n=>view.querySelector('.pdf-page[data-page="'+n+'"] .doc-comment-marks'),
    getPageDocEl:n=>view.querySelector('.pdf-page[data-page="'+n+'"] .pdf-text-layer'),
    onQuote:chosen=>window.OrreryMobileTerminal?.reference?.({...chosen,path:pdfPath,agent:heldAgent,kind:'document',isCurrent:currentPdf,onError:reason=>{state.textContent=reason;}},()=>closePreview()),
    onJump:n=>{if(n.page)pdfHandle?.jumpToPage?.(n.page);},
    isCurrent:currentPdf,onError:reason=>{state.textContent=reason;},
   });
   ensureSession().then(s=>{
    if(previewPdfAbort?.signal.aborted||!panel)return;
    mountPdfInto(view,{
     url,page,resume,signal:previewPdfAbort.signal,cache,
     bindRegionDraw:window.OrreryMobileDocComments?.bindRegionDraw,
     onFrame:active=>s?.showInk(active),
     onPageRendered:number=>{
      s?.paintMarks();
      const node=view.querySelector('.pdf-page[data-page="'+number+'"]'),paper=node?.querySelector(':scope > canvas');
      const version=pdfHandle?.version();
      if(!version||!paper?.width||!s)return;
      s.inkPage(node,number,760*paper.height/paper.width);
      if(!view.dataset.inkReady){
       view.dataset.inkReady='1';
       s.enableInk({share:!source().prefix&&{name:source().key,media:v.media_ref},
        version,media:v.media_ref,current:currentPdf,zoom:pdfHandle.zoomBy,
        active:view.querySelector('.pdf-viewer-frame')?.getAttribute('aria-pressed')==='true'})
        .catch(()=>s.penUnavailable(view.querySelector('.pdf-viewer-frame')));
      }
     },
     onReady:h=>{pdfHandle=h;docCommentSession?.paintMarks?.();},
     onRegion:info=>{s?.openForArea({box:info.box,heading:info.heading,text:info.text,page:info.page,rect:info.rect});},
     onTextSelect:info=>{s?.openForRange({range:info.range,heading:info.heading,text:info.text,page:info.page});},
     onQuote:info=>window.OrreryMobileTerminal?.reference?.({path:pdfPath,heading:info.heading,text:info.text,agent:heldAgent,kind:'document',isCurrent:currentPdf,onError:reason=>{state.textContent=reason;}},()=>closePreview()),
    });
   });
  }
 }else if(v?.ok===true&&v.kind==='mesh'){
  state.textContent='';
  box.visual=window.OrreryMobileVisual.mount(visualOptions());
 }else if(v?.ok===true&&['pdf','video'].includes(v.kind)){
  const native=cache?.video||nativeDocumentMedia(v,label,heading?.startsWith('page=')?heading.slice(5):undefined,{firstFrame:true});
  if(cache&&native?.tagName==='VIDEO')cache.video=native;
  if(native){
   state.textContent='';view.append(native);
   if(v.kind==='video'&&!record&&window.OrreryMobileTerminal?.inputAvailable?.()){
    native.playsInline=true;
    const visual=window.OrreryMobileVisual;
    box.visual=visual?.mount({...visualOptions(),viewer:native});
   }
  }
  else state.textContent='Preview unavailable right now.';
 }else{
  if(x.markdown)for(const item of thumbnails.values())if(item.x.markdown&&item.x.ref===x.ref){
   item.controller?.abort();thumbnailFailed(item);
  }
  state.textContent=previewMessages[pixelLimit(v)?'preview_pixel_limit':v?.error]||messages[v?.error]||'Preview unavailable right now.';return;
 }
 if(typeof v.notice==='string'&&v.notice)box.append(make('small','conversation-preview-notice',v.notice));
}
function atBottom(){return !list||replyMotion()?.followingReply()||(list.isConnected?list.scrollHeight-list.clientHeight-list.scrollTop<=24:following);}
/* The sheet rebuilds its children; detaching resets scrollTop. Restore the
   reader's place (or the tail) after each reattachment. */
function showLatest(){
 closePreview();finder?.close({focus:false});leaveOlder();following=true;restore();
 if(!controllers.poll)void poll();
}
function restore(){
 if(!list||!list.isConnected)return;
 stepView?.activity(stepContext(),stepsVisible());
 if(!replyMotion()?.keepReplyInView())list.scrollTop=following?list.scrollHeight:savedTop;
 loadThumbnails();
}
function setStatus(text,unconfirmed=false){if(!status)return;status.textContent=text;
 if(unconfirmed)status.setAttribute('data-unconfirmed','');
 else status.removeAttribute('data-unconfirmed');
 // Routine explanations live in Information; failures remain on the surface.
 status.hidden=/^(?:Read-only record · updating|Latest record · updating|New messages below · paused while you read)$/.test(text);
}
let waitingForModel=false;
const loadText=load=>{const time=window.OrreryModelLoad.time(load);return window.OrreryModelLoad.label(load)+(time?' · '+time:'');};
const loadWatch=window.OrreryModelLoad?.watch({
 read:async()=>{const r=await fetch('/view/model-load?name='+encodeURIComponent(baseName),{credentials:'same-origin',cache:'no-store',referrerPolicy:'no-referrer'});return r.ok?r.json():{supported:false};},
 active:()=>waitingForModel&&stepsVisible()&&!window.OrreryMobileAgent.forName(name)?.stale,
 paint:()=>{
  const row=list?.querySelector('.conversation-activity'),load=loadWatch.load;
  if(load&&row&&load.mark.parentNode===row&&row.lastElementChild)row.lastElementChild.textContent=loadText(load);else activity();
 },
})||{load:null,kick(){},stop(){}};
function activity(){
 if(list&&events.length&&stepView?.needsSync(stepContext()))regroupTools();
 if(!list)return;
 const a=window.OrreryMobileAgent?.forName(name),context=stepContext(a),shown=context.act_state;
 if(panel?.look){
  if(panel.working&&a&&a.state!=='work')panel.look();
  else panel.resumeCheck();
  panel.working=a?.state==='work';
 }
 const stepActivity=stepView?.activity(context,stepsVisible()),compacting=context.reader_phase==='compacting';
 list.querySelector('.conversation-activity')?.remove();
 const load=loadWatch.load,box=make('div','conversation-activity');
 // Model-load telemetry belongs to this machine and has no peer relay.
 waitingForModel=!relayPrefix&&context.running&&a.state==='work'&&!stepActivity&&!compacting&&['dsh','hermes'].includes(a.harness)&&
  window.OrreryMobileProfile?.agent?.(name)?.locality==='local'&&!window.OrreryMobileTerminal?.switchingModel?.(name);
 loadWatch.kick();
 if(waitingForModel&&load){
  box.className+=' loading-model';box.append(load.mark);
  box.append(make('span','',loadText(load)));
 }else if(compacting){
  const elapsed=context.reader_phase_elapsed;
  box.textContent='Compacting context…'+(elapsed?' · '+elapsed:'');
 }else if(context.running&&shown==='work'&&!stepActivity)box.textContent='Working'+(a.workDisplay?' · '+a.workDisplay:'');
 else{if(context.running&&['ask','question'].includes(shown)&&!stepActivity){box.className+=' reply-needed';box.textContent=shown==='ask'?'Reply needed · approval':'Reply needed · question';}else if(a?.stale)box.textContent='Activity observation unavailable';}
 if(box.textContent)list.append(box);
 const dot=document.querySelector?.('.reader-state');if(dot&&root?.isConnected){dot.dataset.state=a?.stale?'unknown':shown||'unknown';dot.title=a?.stale?'Activity observation unavailable':shown==='work'?'Working':shown==='ask'?'Approval needed':shown==='question'?'Reply needed':'Waiting';dot.setAttribute('aria-label',dot.title);}
}

function releasePendingRow(item){
 const entry=pendingRows.get(item);
 if(!entry)return;
 for(const url of entry.urls)URL.revokeObjectURL(url);
 pendingRows.delete(item);
}
function keepPending(keep){
 pending=pending.filter(item=>{
  if(keep(item))return true;
  releasePendingRow(item);return false;
 });
}
function paintQueueAction(p,row,anchor){
 const previous=row.querySelector('.conversation-queue-promote');
 if(!p.queueAction||p!==pending.at(-1)){
  if(previous===document.activeElement)list.focus({preventScroll:true});
  previous?.remove();
  return;
 }
 if(previous)return;
 const label='Send queued message to the current turn';
 const button=make('button','conversation-queue-promote');
 button.type='button';button.title=label;button.setAttribute('aria-label',label);button.hidden=true;
 const ns='http://www.w3.org/2000/svg';
 const svg=document.createElementNS(ns,'svg'),path=document.createElementNS(ns,'path');
 svg.setAttribute('class','mobile-icon');svg.setAttribute('viewBox','0 0 24 24');svg.setAttribute('aria-hidden','true');
 path.setAttribute('d','m14 3-8 11h6l-2 7 8-11h-6z');
 svg.append(path);button.append(svg);
 let inspection=null;
 button.onclick=async()=>{
  button.disabled=true;
  await inspection;
  if(!button.isConnected||p!==pending.at(-1))return;
  const result=await p.queueAction('promote');
  p.queueHint=false;
  p.queueAction=null;
  p.queueResult=result==='accepted'?'Sent to the current turn':result==='refused'?'Queued message changed':'Could not confirm. Check the terminal.';
  renderPending();
 };
 async function inspect(){
  if(!button.isConnected||button.disabled)return;
  if(!document.hidden){
   inspection=Promise.resolve(p.queueAction('queue-status'));
   const result=await inspection;
   inspection=null;
   if(button.isConnected&&!button.disabled){
    p.queueProved=result==='accepted';
    button.hidden=!p.queueProved;
    p.queueHint=button.hidden;
    const label=row.querySelector('.conversation-time');
    const text=p.queueHint?'Queued · check in Terminal':'Queued';
    if(label)label.title=p.queueHint?"Can't verify which message will be sent.":'';
    if(label&&label.textContent!==text)label.textContent=text;
   }
  }
  if(button.isConnected&&!button.disabled)setTimeout(inspect,2000);
 }
 anchor.before(button);
 queueMicrotask(inspect);
}
function renderPending(){
 if(!list)return;
 const kept=new Set();
 let addedReference=false;
 for(const p of pending){
  let entry=pendingRows.get(p);
  if(!entry){
   const row=make('div','conversation-bubble user conversation-pending');
   const reference=replyReference(p.displayText,p.attachments.length>0);
   let wash=row;
   if(reference){
    row.classList.add('conversation-has-reference');wash=make('div','conversation-reference-body');
    row.append(referenceCard(reference),wash);
    addedReference=true;
   }
   const label=make('small','conversation-time'),dismiss=make('button','conversation-dismiss','Dismiss');
   label.setAttribute('role','status');dismiss.type='button';
   dismiss.onclick=()=>{list.focus({preventScroll:true});keepPending(x=>x!==p);renderPending();activity();};
   const {body:visibleText,voice}=stripVoiceTag(reference?.reply??p.displayText,Boolean(reference));
   const sticker=!reference&&stickerReply(p.displayText,p.text,p.attachments.length>0);
   if(sticker)paintSticker(row,sticker);
   else if(visibleText)wash.append((!reference&&sentNotes(visibleText,p.text))||body(visibleText,false,null,true));
   if(voice)markVoice(row,wash,p.at);
   const images=make('div','conversation-shown-files'),files=make('div','conversation-files'),urls=[];
   images.dataset.role='user';
   for(const attachment of p.attachments){
    if(attachment.kind==='image'&&attachment.file instanceof File){
     const url=URL.createObjectURL(attachment.file),tile=make('span','conversation-thumbnail');
     const img=make('img','conversation-thumbnail-image');img.src=url;img.alt=attachment.label;
     urls.push(url);tile.append(img);images.append(tile);
    }else files.append(chip(attachment));
   }
   if(images.childElementCount)wash.querySelector(".sent-notes")?.placeCrops([...images.children]);
   if(images.childElementCount)wash.append(images);
   if(files.childElementCount)wash.append(files);
   wash.append(label,dismiss);
   entry={row,label,dismiss,urls};pendingRows.set(p,entry);
  }
  const {row,label,dismiss}=entry;
  kept.add(row);
  const status=p.queueResult||(p.queueHint?'Queued · check in Terminal':p.queueProved?'Queued':
    p.accepted?(p.direct?'Sent to terminal':'Sent to terminal · not yet in the record'):'Sending…');
  label.classList.toggle('pending-sent',p.direct&&status==='Sent to terminal');
  if(label.textContent!==status)label.textContent=status;
  row.dataset.state=p.accepted?'accepted':'sending';dismiss.hidden=!p.accepted;
  if(row.parentElement!==list)list.insertBefore(row,list.querySelector(':scope > .conversation-activity'));
  paintQueueAction(p,row,dismiss);
 }
 for(const row of list.querySelectorAll(':scope > .conversation-pending')){
  if(!kept.has(row)){if(row.contains(document.activeElement))list.focus({preventScroll:true});row.remove();}
 }
 if(addedReference)updateReferenceCards();
}
let pendingOrder=0;
function settleJoinedImages(event){
 let group;
 if(relayPrefix||provider!=='Antigravity'||event.truncated||event.mail?.length||event.id.startsWith('past.'))return;
 const ts=Date.parse(event.ts);
 if(!Number.isFinite(ts)||!event.text.includes('[image: '))return;
 for(const [i,first] of pending.entries()){
  // A joined record can keep the first send's timestamp.
  if(!first.choice||first.attachments.length||ts<Math.floor((first.commitMs??first.at)/1000)*1000)continue;
  let text='',images=false;
  for(let j=i;j<pending.length;j++){
   const p=pending[j],files=p.attachments;
   if(!p.accepted||p.choice!==first.choice||p.order!==first.order+j-i||p.before.has(event.id))break;
   if(files.length){
    if(files.some(f=>f.kind!=='image'||!f.marker)||!p.text.endsWith(files.map(f=>f.marker).join(' ')))break;
    images=true;
   }
   text+=(j===i?'':'\n')+p.text;
   if(!event.text.startsWith(text))break;
   if(images&&event.text===text){
    if(group){matchedSends.add(event.id);return;}
    group=pending.slice(i,j+1);
    break;
   }
  }
 }
 if(!group)return;
 matchedSends.add(event.id);
 if(pending.some(other=>!group.includes(other)&&group.some(row=>row.text===other.text)))return;
 for(const p of group)p.recorded=true;
 keepPending(p=>!group.includes(p));
}
function settlePending(){
 const now=Date.now();
 keepPending(p=>now-p.at<180000||p===pending.at(-1)&&p.queueAction&&p.queueProved);
 const landings=[];
 for(const event of events){
  if(!pending.length)break;
  if(event.role!=='user'||event.kind!=='text'||matchedSends.has(event.id))continue;
  const text=(markdown()?.submissionText(event.text)||event.text).trim();
  const item=pending.find(p=>!p.before.has(event.id)&&text===p.text.trim())||
   (!event.truncated&&text.startsWith('$')&&pending.find(p=>!p.before.has(event.id)&&text===markdown()?.skillEcho?.(p.text.trim(),provider)));
  if(!item){settleJoinedImages(event);continue;}
  const from=replyMotion()?.promptPosition(pendingRows.get(item)?.row);
  const record=list.querySelector('[data-id="'+CSS.escape(event.id)+'"]');
  carryCrops(pendingRows.get(item)?.row,record);
  if(from&&record)landings.push({record,from});
  item.recorded=true;matchedSends.add(event.id);keepPending(p=>p!==item);
 }
 return landings;
}
function flyLandings(landings){
 for(const {record,from} of landings)replyMotion()?.flyPrompt(record,from,from.remaining);
}
function groupShellRows(){
 let owner=null;
 for(const e of events){
  const command=e.role==='user'&&markdown()?.commandRecord(e.text);
  if(!command?.shell){owner=null;continue;}
  const node=list.querySelector('[data-id="'+CSS.escape(e.id)+'"]');if(!node)continue;
  if(command.command!==null||!owner){owner=node;continue;}
  if(node.parentElement===owner)continue;
  const focus=document.activeElement,held=node.contains?.(focus);
  if(held)list.focus?.({preventScroll:true});
  node.className='conversation-shell-part';node.querySelector('.conversation-speaker')?.remove();owner.append(node);
  if(held&&focus.isConnected)focus.focus({preventScroll:true});
 }
}
function setToolGroupOpen(group,open){
 const top=group.button.getBoundingClientRect().top;
 group.open=open;group.button.setAttribute('aria-expanded',String(open));
 group.button.querySelector('.conversation-tool-arrow').textContent=open?'▾':'▸';
 for(const row of group.rows){if(!open&&row.contains?.(document.activeElement))group.button.focus?.({preventScroll:true});row.hidden=!open;}
 list.scrollTop+=group.button.getBoundingClientRect().top-top;
 following=atBottom();savedTop=list.scrollTop;
}
function regroupTools(focused=toolGroups.find(g=>g.button===document.activeElement)){
 const stepRows=stepView?.sync({events,provider,rows:[...list.children].filter(r=>r.dataset.id!==undefined),context:stepContext(),isVisible:stepsVisible()})||new Set();
 const previous=toolGroups,used=new Set(),groups=[],byId=new Map(events.map(e=>[e.id,e]));let run=[];
 const finish=()=>{
  if(!run.length)return;
  const matches=[...new Set(run.map(r=>toolGroupFor.get(r.dataset.id)).filter(Boolean))];
  let group=matches.find(g=>g===focused&&!used.has(g))||matches.find(g=>!used.has(g));
  const open=matches.some(g=>g.open);
  if(!group){
   const button=make('button','conversation-tool-group');button.type='button';button.dataset.toolGroup=String(++toolSerial);
   const arrow=make('span','conversation-tool-arrow','▸');arrow.setAttribute('aria-hidden','true');
   button.append(arrow,make('span','conversation-tool-count'),make('span','conversation-tool-names'),make('span','conversation-tool-times'));
   group={button,open:false,rows:[]};button.onclick=()=>setToolGroupOpen(group,!group.open);
  }
  used.add(group);group.rows=run;group.open=open;
  const calls=run.map(r=>byId.get(r.dataset.id)),counts=new Map();
  for(const event of calls)counts.set(event.text,(counts.get(event.text)||0)+1);
  const names=[...counts].sort((a,b)=>b[1]-a[1]||a[0].localeCompare(b[0])).map(([n,count])=>(n||'Tool')+' ×'+count).join(', ');
  const label=calls.length+' tool call'+(calls.length===1?'':'s'),dates=calls.map(e=>new Date(e.ts)).filter(d=>Number.isFinite(d.getTime())).sort((a,b)=>a-b);
  const times=dates.length?clock(dates[0])+(dates.length>1?'–'+clock(dates[dates.length-1]):''):'';
  const full=label+(names?' · '+names:'')+(dates.length?' · '+dates[0].toLocaleString()+(dates.length>1?' – '+dates[dates.length-1].toLocaleString():''):'');
  const button=group.button;button.title=full;button.setAttribute('aria-label',full);button.setAttribute('aria-expanded',String(open));
  button.querySelector('.conversation-tool-arrow').textContent=open?'▾':'▸';
  button.querySelector('.conversation-tool-count').textContent=label;
  button.querySelector('.conversation-tool-names').textContent=names?'· '+names:'';
  button.querySelector('.conversation-tool-times').textContent=times;
  if(button.nextElementSibling!==run[0])list.insertBefore(button,run[0]);
  for(const row of run)row.hidden=!open;
  groups.push(group);run=[];
 };
 for(const row of [...list.children]){
  if(row.className==='conversation-shown-files'){finish();continue;}
  if(row.dataset.id===undefined)continue;
  const e=byId.get(row.dataset.id);
  if(row.className==='conversation-compact-envelope'||compactRecord(e)){finish();continue;}
  if(e&&stepRows.has(e.id)){finish();row.classList.add('conversation-step-record');row.hidden=!row.querySelector('.conversation-files')&&!row.querySelector('.conversation-mail');continue;}
  if(row.className.includes('conversation-step-record'))row.className=row.className.replace(' conversation-step-record','');
  if(e?.kind==='tool'&&!e.mail?.length)run.push(row);else{finish();row.hidden=false;}
 }
 finish();
 for(const g of previous)if(!used.has(g)){if(g.button===document.activeElement)list.focus?.({preventScroll:true});g.button.remove();}
 toolGroups=groups;toolGroupFor.clear();for(const g of groups)for(const r of g.rows)toolGroupFor.set(r.dataset.id,g);
 if(focused&&(document.activeElement===document.body||document.activeElement===list))(groups.includes(focused)?focused.button:list).focus?.({preventScroll:true});
}
function clearToolGroups(){
 for(const g of toolGroups){if(g.button===document.activeElement)list?.focus?.({preventScroll:true});g.button.remove();}
 toolGroups=[];toolGroupFor.clear();toolSerial=0;
}
function dropEvent(id){
 const shown=shownBoxes.get(id)||list.querySelector('[data-shown-for="'+CSS.escape(id)+'"]');
 if(shown){forgetThumbnails(shown);shown.remove();}
 shownBoxes.delete(id);
 const node=eventRows.get(id)||list.querySelector('[data-id="'+CSS.escape(id)+'"]');
 eventRows.delete(id);renderedFiles.delete(id);
 if(!node)return;
 // A group can outlive its oldest member at the 200-event limit. Promote
 // retained output before removing that member, so its text is not lost.
 for(const part of [...node.children].filter(x=>x.dataset.id!==undefined)){
  part.className='conversation-shell';part.insertBefore(make('small','conversation-speaker','SHELL'),part.firstChild);parentOf(node).insertBefore(part,node);
 }
 forgetThumbnails(node);
 if(node.contains?.(document.activeElement))list.focus?.({preventScroll:true});node.remove();
}
function append(page,replySince){
 if(detached)for(const item of pending)for(const e of page)item.before.add(e.id);
 // The rendered list appends newly discovered rows, even when a later
 // snapshot backfills them before a known prompt. Keep the wire order.
 if(!detached)latestPage=page;
 const follow=!detached&&atBottom()&&!selectionInRecord(),fresh=page.filter(e=>!seen.has(e.id));
 if(!detached&&fresh.some(e=>e.shown&&e.files?.length))panel?.look?.();
 const lastKnown=page.findLastIndex(e=>seen.has(e.id));
 for(const item of pending){
  // A queued prompt can arrive behind tool output seen since this send.
  // Only accept backfills after the send-time tail with a fresh timestamp.
  const tail=page.findIndex(e=>e.id===item.tailId);
  // The destination relay stamps the send before paste, on the history clock.
  const sent=item.commitMs??item.at;
  const current=e=>Date.parse(e.ts)>=(/\.\d+/.test(e.ts)?sent:Math.floor(sent/1000)*1000);
  for(let i=0;i<lastKnown;i++){
   const e=page[i];
   if(!seen.has(e.id)&&(tail<0||i<=tail||!current(e)))item.before.add(e.id);
  }
  if(!item.awaitingBaseline)continue;
  // When sending from a detached Terminal, the first Reader page can
  // include an older submission with exactly the same text.
  for(const event of page)if(!current(event))item.before.add(event.id);
  item.awaitingBaseline=false;
 }
 const motion=follow&&replySince!==null&&replyMotion();
 // Use the known tail and the poll time to avoid animating backfilled records.
 const arrivals=motion?new Set(page.slice(lastKnown+1)
  .filter(e=>Date.parse(e.ts)>=replySince)):null;
 const animations=[];
 for(const e of fresh){
  seen.add(e.id);events.push(e);
  const anchor=list.querySelector(':scope > .conversation-pending'),node=row(e);
  eventRows.set(e.id,node);list.insertBefore(node,anchor);
  if(arrivals?.has(e))animations.push({event:e,node});
 }
 syncFileChips();
 let dropped=false;
 while(events.length>MAX_KEPT){const gone=events.shift();seen.delete(gone.id);matchedSends.delete(gone.id);dropEvent(gone.id);older=null;dropped=true;}
 if(dropped)syncFileChips();
 groupShellRows();
 regroupTools();
 refreshProfiles();markSwitches();
 // An omitted marker belongs to its page's old edge. Only when that edge's
 // messages are dropped at the kept limit does a marker above them go too.
 if(dropped)for(const n of [...list.children]){if(n.dataset?.id!==undefined)break;if(n.className==='conversation-omitted')n.remove();}
 const landings=settlePending();renderPending();activity();
 for(const {event,node} of animations){
  if(event.kind==='text'&&event.role==='assistant'&&event.variant!=='update')motion.revealReply(node.querySelector('.conversation-text'),list);
  if(event.mail?.length)motion.revealMail(node);
 }
 if(follow){following=true;if(!replyMotion()?.keepReplyInView())list.scrollTop=list.scrollHeight;}
 else if(fresh.length&&!detached){following=false;setStatus('New messages below · paused while you read');}
 flyLandings(landings);
 loadThumbnails();
}
/* An older page is oldest-first. At the kept limit keep its newest part, the
   part next to what is shown, and stop offering older pages so no gap opens. */
/* Marks a gap at the old edge of the rows just added. */
function gap(){const n=make('div','conversation-omitted',messages.omitted);n.setAttribute('role','note');return n;}
function prepend(page,omitted){
 displayedPoll=null;
 const before=list.scrollHeight,first=[...list.children].find(x=>x!==olderButton)||null;
 let fresh=page.filter(e=>!seen.has(e.id));const room=Math.max(0,MAX_KEPT-events.length);
 if(fresh.length>room){fresh=room?fresh.slice(-room):[];older=null;setStatus(messages.kept_limit);}
 if(omitted)list.insertBefore(gap(),first);
 for(const item of pending)for(const e of fresh)item.before.add(e.id);
 for(const e of fresh){seen.add(e.id);const node=row(e);eventRows.set(e.id,node);list.insertBefore(node,first);}
 events=fresh.concat(events);
 syncFileChips();
 groupShellRows();
 regroupTools();
 refreshProfiles();markSwitches();
 list.scrollTop+=list.scrollHeight-before;following=false;savedTop=list.scrollTop;
 loadThumbnails();
}
// Where the agent went on with another model: a line above the first message on the new one.
let carried=false,leftAt=-Infinity;
function markSwitches(){
 list.querySelectorAll(':scope > .conversation-switched').forEach(n=>n.remove());
 const owner=e=>/^past\.([^.]+)\./.exec(e.id)?.[1]||'';
 if(!events.some(owner))return;
 const model=(from,step)=>{
  for(let at=from,own=owner(events[from]);events[at]&&owner(events[at])===own;at+=step)if(events[at].model)return events[at].model;
  return '';
 };
 events.forEach((e,i)=>{
  const node=eventRows.get(e.id);if(!node||!i||owner(events[i-1])===owner(e))return;
  const from=model(i-1,-1),to=model(i,1)||(owner(e)?'':window.OrreryMobileProfile?.forName(name)?.model);
  if(from&&to)list.insertBefore(make('div','conversation-switched',from+' → '+to),node);
 });
}
function reset(keepPreview=false){
 provider='';lastRecordPoll=null;recordVersion++;latestPage=[];finder?.close({focus:false});clearRows(keepPreview);
}
function clearRows(keepPreview=false){
 displayedPoll=null;
 replyMotion()?.finishReplies();matchedSends.clear();stepView?.reset();
 controllers.older?.abort();controllers.newer?.abort();abortMailFull();olderLoad=newerLoad=null;detached=false;newer=null;referenceJump=null;clearReferenceFlash();
 dismissReferenceSelection();if(!keepPreview){forgetPreview();closePreview();}forgetThumbnails();clearToolGroups();
 playbackButton=null;events=[];seen.clear();older=null;eventRows.clear();shownBoxes.clear();renderedFiles.clear();
 list.querySelectorAll(':scope > .conversation-shown-files').forEach(x=>x.remove());
 list.querySelectorAll(':scope > [data-id]').forEach(x=>x.remove());
 list.querySelectorAll(':scope > .conversation-omitted').forEach(x=>x.remove());
 window.OrreryMobileTerminal?.refreshReference?.();
}
function slow(on){if(retryButton)retryButton.hidden=!on;if(on)setStatus(messages.history_slow);}
function showError(v){
 const code=typeof v?.error==='string'?v.error:'history_unavailable';
 if(code==='history_slow'){slow(true);return;}
 const reason=typeof v?.reason_code==='string'&&/^[a-z0-9_]{1,64}$/.test(v.reason_code)?' ('+v.reason_code+')':'';
 setStatus((messages[code]||'History is unavailable right now.')+reason,code==='history_unconfirmed');
}
// All workspace panes share the shell's connection and snapshot. A snapshot
// recovery also wakes a stalled GET when the browser sent no online event.
function reconnect(event){
 if(!root||document.hidden)return;
 if(event.type==='reader-recovered'&&timer&&!failures&&retryButton.hidden)return;
 void poll();
}
let pollSerial=0;
async function poll(){
 // Follow-up pages can outlive the first GET, including across a reconnect.
 const g=gen,serial=++pollSerial,current=()=>g===gen&&serial===pollSerial;
 clearTimeout(timer);timer=0;
 if(!root||document.hidden)return;
 if(window.OrreryStickers?.previewing?.()){timer=setTimeout(poll,POLL);return;}
 const started=Date.now();
 try{
  if(window.OrreryMobileTerminal?.switchingModel?.(name))leftAt=started;
  const v=await request(null,'poll');if(!current())return;
  const previous=displayedPoll;displayedPoll=null;
  const moving=events.length>0&&started-leftAt<30000;
  if(v.ok!==true){
   const switching=moving&&['history_changed','history_unconfirmed'].includes(v.error);
   if(!temporaryFailure(v.error)){
    recordConfirmed=false;lastRecordPoll=null;recordVersion++;dismissReferenceSelection();window.OrreryMobileTerminal?.refreshReference?.();
    if(!switching&&v.error!=='agent_unavailable'){forgetPreview();closePreview();stepView?.closeDetails();}
   }
   if(moving&&v.error!=='history_slow')carried=true;
   else{showError(v);if(v.error==='history_changed'){carried||=events.length>0;reset();}}
  }
  else{
   recordConfirmed=true;provider=({claude:'Claude',codex:'Codex',dsh:'dsh',hermes:'Hermes',antigravity:'Antigravity'})[v.provider]||'';
   if(failures)playbackHost().OrreryMobileAgents?.historyRecovered?.();
   failures=0;slow(false);if(!events.length&&v.omitted===true)list.insertBefore(gap(),list.querySelector(':scope > .conversation-pending'));
   const replySince=lastRecordPoll===null?null:Math.max(lastRecordPoll,started-2*POLL)-POLL;
   // What was said before a model switch stays until it can be shown above the new record.
   // The switch can also end between two reads, and the new record can use the same ids again.
   if(moving&&!v.events.some(e=>events.some(x=>x.id===e.id&&x.ts===e.ts&&x.text===e.text)))carried=true;
   const kept=carried&&events.length>0,top0=events[0];
   let earlier=kept&&v.older?await request(v.older,'older').catch(()=>null):null;
   if(!current())return;
   // One page ends at the previous switch. Read on until everything that was shown is back.
   while(earlier?.ok===true&&earlier.older&&earlier.events.length+v.events.length<MAX_KEPT&&
     !earlier.events.some(e=>e.ts===top0.ts&&e.role===top0.role&&e.text===top0.text)){
    const more=await request(earlier.older,'older').catch(()=>null);
    if(!current())return;
    if(more?.ok!==true||!more.events.length)break;
    earlier={...more,events:more.events.concat(earlier.events)};
   }
   const page=await joinedPage(v,current);if(!current())return;
   if(record||detached&&!kept){latestPage=page;lastRecordPoll=started;timer=setTimeout(poll,POLL);return;}
   const html=document.documentElement;
   const layout=[mailWidth,recordHeight,html?.dataset?.colorTheme,html?.style?.fontSize].join('/');
   if(previous?.wire===v.wire&&previous.layout===layout&&lastRecordPoll!==null&&!kept&&!moving&&
      !pending.length&&!olderLoad&&!detached&&page===v.events&&events.length&&status.hidden){
    displayedPoll=previous;lastRecordPoll=started;timer=setTimeout(poll,POLL);return;
   }
   if(kept&&moving&&(v.older?earlier?.ok!==true:!v.events.length)){timer=setTimeout(poll,window.OrreryMobileTerminal?.switchingModel?.(name)?POLL:1500);return;}
   const top=kept&&!atBottom()&&list.getBoundingClientRect().top;
   const reading=kept&&top!==false&&events.find(e=>{const node=eventRows.get(e.id);return node.getClientRects().length&&node.getBoundingClientRect().bottom>top;});
   const was=reading&&eventRows.get(reading.id).getBoundingClientRect().top;
   if(kept){const now=provider;carried=false;reset(moving);provider=now;for(const item of pending){item.before.clear();item.awaitingBaseline=true;}}
   append(earlier?.ok===true?earlier.events.concat(page):page,replySince);lastRecordPoll=started;
   if(earlier?.ok===true)older=earlier.older;
   const same=reading&&events.find(e=>(e.id===reading.id||e.id.endsWith('.'+reading.id))&&e.text===reading.text);
   if(same){list.scrollTop+=eventRows.get(same.id).getBoundingClientRect().top-was;following=false;savedTop=list.scrollTop;}
   // The latest page's older token stays valid only while the oldest shown
   // message is still in that page; it is renewed on every such poll.
   if(events.length&&v.events.some(e=>e.id===events[0].id))older=v.older;
   if(atBottom())setStatus(v.events.length?(v.tail_only?'Latest record · updating':'Read-only record · updating'):'No messages in the record yet.');
   if(v.limited&&!events.length)setStatus('The latest record was shortened.');
   olderButton.hidden=!older||Boolean(olderLoad);
   // After a model switch the record starts anew. Bring the conversation that was on screen back above it.
   if(carried&&events.length){carried=false;void loadOlder();}
   selectionReply();window.OrreryMobileTerminal?.refreshReference?.();
   if(!kept&&!pending.length&&!olderLoad&&page===v.events)displayedPoll={wire:v.wire,layout};
  }
  updateReferenceCards();
 }catch(e){if(!current()||e?.superseded)return;displayedPoll=null;failures++;if(e?.slow)slow(true);else setStatus(relayPrefix?'Remote machine unavailable. Retrying.':'History unavailable. Retrying.');}
 // Just after a switch the first words on the new model are worth a closer look.
 const soon=started-leftAt<30000&&(carried||pending.length)&&!window.OrreryMobileTerminal?.switchingModel?.(name);
 if(current()&&root&&!document.hidden)timer=setTimeout(poll,failures?Math.min(30000,POLL*2**failures):soon?1500:POLL);
}
function loadOlder(){
 if(olderLoad||!older)return olderLoad;
 const g=gen,version=recordVersion,token=older;olderButton.hidden=true;
 const current=()=>g===gen&&version===recordVersion;
 const load=(async()=>{
  try{
   const v=await request(token,'older');if(!current())return false;
   if(v.ok!==true&&v.error==='page_expired'){
    // Start again from the latest page, which brings a fresh token.
    reset();await poll();if(g===gen)setStatus(messages.page_expired);return false;
   }
   // A slow answer keeps the token, so Show older can simply be tapped again.
   if(v.ok===true){older=v.older;prepend(v.events,v.omitted===true);return true;}
   if(v.error==='history_slow')setStatus(messages.older_slow);
   else{showError(v);older=null;}
  }catch(e){if(current()&&!e?.superseded)setStatus(e?.slow?messages.older_slow:'Older messages unavailable.');}
  finally{if(olderLoad===load){olderLoad=null;olderButton.hidden=!older;updateReferenceCards();}}
  return false;
 })();
 olderLoad=load;return load;
}
// Find opens the page that ends with a message and the page after it.
async function openAround(hit){
 const g=gen,version=recordVersion;
 const [page,next]=await Promise.all([request(hit.page,'older'),request(hit.next,'newer')]);
 if(g!==gen||version!==recordVersion||page.ok!==true||next.ok!==true)return;
 clearRows();detached=true;newer=next.newer;if(page.omitted)list.insertBefore(gap(),list.querySelector(':scope > .conversation-pending'));
 append(page.events.concat(next.events.filter(e=>!page.events.some(x=>x.id===e.id))),null);older=page.older;
 olderButton.hidden=!older;following=false;
}
function loadNewer(){
 if(!detached||newerLoad)return newerLoad;
 if(!newer){if(!record){detached=false;void poll();}return null;} // The end: follow the record again.
 const g=gen,version=recordVersion,token=newer;let more=false;
 const load=newerLoad=(async()=>{
  try{
   const page=await request(token,'newer');if(g!==gen||version!==recordVersion||newerLoad!==load)return;
   if(page.ok===true){newer=page.newer;more=page.events.length>0;if(page.omitted)list.insertBefore(gap(),list.querySelector(':scope > .conversation-pending'));const top=[...list.children].find(n=>n.dataset.id!==undefined&&n.getBoundingClientRect().bottom>0),was=top?.getBoundingClientRect().top;append(page.events,null);if(top?.isConnected)list.scrollTop+=top.getBoundingClientRect().top-was;}
  }catch(_){/* Scrolling on asks again. */}
  finally{if(newerLoad===load){newerLoad=null;if(detached&&(newer?more&&list.scrollHeight-list.clientHeight-list.scrollTop<600:!record))loadNewer();}}
 })();
 return load;
}
function leaveOlder(){
 if(!detached||record)return;
 const page=latestPage;clearRows();append(page,null);following=true;void poll();
}
async function post(url,body,signal){
 const response=await fetch(url,{method:'POST',credentials:'same-origin',cache:'no-store',referrerPolicy:'no-referrer',signal,
  headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
 const value=await response.json().catch(()=>null);
 if(!response.ok||value?.ok!==true||!Array.isArray(value.hits))throw Object.assign(Error(messages[value?.error]||'Search is unavailable right now.'),{code:value?.error});
 return value;
}
const findWords=({words,before},{signal})=>post(source().prefix+'/view/conversation/find',{name:source().key,words,...(before&&{page:before})},signal);
function showRecord(hit){
 stopReading();
 const bar=root.querySelector('.conversation-record-bar');record=hit;
 if(hit)window.OrreryMobileTerminal?.stopVoice?.();
 bar.hidden=!hit;if(!hit)return;
 bar.replaceChildren(make('b','',hit.agent),make('small','',[hit.live?'read only':'ended, read only',hit.machine].filter(Boolean).join(' · ')));
}
function mountFind(){
 const top=node=>node.getBoundingClientRect().top;
 finder?.dispose();finder=window.OrreryConversationFind?.mount({touch:true,key:node=>node.dataset.id,thread:root,rows:list,scroll:list,
  agent:()=>record?.agent||baseName||name,search:findWords,row:referenceRow,
  searchAll:({words,next},{signal})=>window.OrreryConversationFind.everywhere({words,next,signal,
   machines:window.OrreryMobileProfile?.machines?.()||[],ask:(prefix,body,stop)=>post(prefix+'/view/find',body,stop)}),
  here:()=>relayPrefix,
  openHit(hit,words){
   // Find never changes the recipient of the draft, even for a live local agent.
   const asked={words,ts:hit.ts,excerpt:hit.excerpt};
   clearRows();detached=true;showRecord({...hit,prefix:hit.prefix||'',key:hit.record||hit.agent});
   void finder.enter(asked,()=>{showRecord(null);leaveOlder();window.OrreryMobileTerminal?.flushAttachmentSelection?.();});
  },
  renderAvatar(who){const face=window.OrreryMobileProfile?.face(who===baseName?name:who);face?.classList.add('conversation-avatar');return face;},
  place(){
   const row=!atBottom()&&[...list.children].find(n=>n.dataset.id!==undefined&&n.getClientRects().length&&n.getBoundingClientRect().bottom>top(list)+60);
   return row?{id:row.dataset.id,at:top(row)}:{};
  },
  async restore({id,at}){
   if(record&&!(id&&referenceRow(id)))return;
   if(!id||!referenceRow(id))leaveOlder();
   for(let n=0;id&&!referenceRow(id)&&n<5&&(older||await poll(),older);n++)await loadOlder();
   const row=id&&referenceRow(id);if(!list)return;
   if(row)list.scrollTop+=top(row)-at;else list.scrollTop=list.scrollHeight;
   following=atBottom();savedTop=list.scrollTop;
  },
  async reveal(hit,{travel,noteTarget}){
   if(!referenceRow(hit.id)&&hit.page)await openAround(hit);
   const row=list&&referenceRow(hit.id);if(!row)return null;
   const offset=top(noteTarget(row))-top(list)-list.clientHeight*.34;
   const before=list.scrollTop;list.scrollTop+=offset;const moved=list.scrollTop-before;
   following=!detached&&atBottom();savedTop=list.scrollTop;
   clearReferenceFlash();referenceFlash=row;row.classList.add('conversation-find-landed');referenceTimer=setTimeout(clearReferenceFlash,1550);
   if(travel&&moved)for(const node of list.children)node.animate?.([{transform:'translateY('+Math.max(-240,Math.min(240,moved))+'px)',opacity:Math.abs(moved)>400?.2:1},{transform:'none',opacity:1}],{duration:340,easing:'cubic-bezier(.22,1,.36,1)'});
   return row;
  }});
}
function mount(n,options={}){
 unmount();name=n;
 const target=window.OrreryMobileProfile?.target?.(n)||null;
 const useRemote=target?.isRemote===true;
 loadWatch.stop();baseName=(typeof options?.baseName==='string'&&options.baseName)?options.baseName:(useRemote?target.baseName:n);
 relayPrefix=(typeof options?.relayPrefix==='string'&&options.relayPrefix)?options.relayPrefix:(useRemote?target.relayPrefix:'');
 machineSlug=(typeof options?.machine?.slug==='string'&&options.machine.slug)?options.machine.slug:(typeof options?.machineSlug==='string'&&options.machineSlug)?options.machineSlug:(useRemote?target.machineSlug:'');
 root=make('div','conversation');root.id='conversation';
 // The reply belongs to the player, not the row or the open agent.
 const bar=playbackHost().readerPlayback?.replyBar;
 if(bar?.ownerDocument===document)root.append(bar);
 status=make('p','conversation-status','Loading the record…');status.setAttribute('role','status');
 olderButton=make('button','conversation-older','Show older');olderButton.type='button';olderButton.hidden=true;olderButton.onclick=loadOlder;
 list=make('div','conversation-list');list.tabIndex=-1;list.setAttribute('aria-label','Conversation record for '+baseName);
 list.addEventListener('scroll',()=>{if(!list.isConnected)return;following=!detached&&atBottom();savedTop=list.scrollTop;if(detached&&list.scrollHeight-list.clientHeight-list.scrollTop<600)loadNewer();if(following&&/paused/.test(status.textContent))setStatus('Read-only record · updating');selectionReply();},{passive:true});
 // Opening a Mail or a long output grows the list below without a scroll event.
 list.addEventListener('click',()=>setTimeout(()=>{if(list?.isConnected)following=!detached&&atBottom();}),true);
 for(const type of ['touchstart','wheel'])list.addEventListener(type,()=>replyMotion()?.stopFollowing(),{passive:true});
 list.addEventListener('keydown',event=>{
  if(['ArrowUp','ArrowDown','PageUp','PageDown','Home','End',' '].includes(event.key))replyMotion()?.stopFollowing();
 });
 retryButton=make('button','conversation-retry','Retry');retryButton.type='button';retryButton.hidden=true;
 retryButton.onclick=()=>{retryButton.hidden=true;setStatus('Loading the record…');return poll();};
 list.append(olderButton);const recordBar=make('div','conversation-record-bar');recordBar.hidden=true;root.append(status,retryButton,recordBar,list);mountFind();
 stepView=window.OrreryMobileSteps.mount({host:list,loadDetail:loadStepDetail,previewImage:openPreview,
  mutate:(fn,button)=>{const top=button.getBoundingClientRect().top;fn();list.scrollTop+=button.getBoundingClientRect().top-top;following=atBottom();savedTop=list.scrollTop;},
  onFocusLost:()=>list.focus?.({preventScroll:true})});
 if(typeof ResizeObserver==='function'){mailResize=new ResizeObserver(([{contentRect:{height}}])=>{
  if(!list)return;
  const turned=list.clientWidth!==mailWidth;if(turned){mailWidth=list.clientWidth;layoutMailRoutes();}
  // The keyboard makes the list shorter and a taller input bar its bottom padding
  // longer, both without a scroll event. Keep the tail only if it was in view before.
  const lost=recordHeight-height;recordHeight=height;
  // A new width wraps every row again, so only the place from before it counts.
  const tail=turned?following:list.scrollHeight-list.clientHeight-list.scrollTop-lost<=24;
  if(tail&&!selectionInRecord()&&!replyMotion()?.keepReplyInView())list.scrollTop=list.scrollHeight;
 });mailResize.observe(list);}
 refreshPins();
 playbackHost().addEventListener('reader-reconnect',reconnect);
 playbackHost().addEventListener('reader-recovered',reconnect);
 const g=gen;document.fonts?.ready?.then(()=>{if(g===gen)layoutMailRoutes();});poll();return root;
}
function element(){return root;}
function beginPending(text,origin,display,accepted=false,at=Date.now()){
 if(!root||typeof text!=='string'||!text.trim())return null;
 leaveOlder();
 const item={text,direct:!!display?.direct,displayText:display?.text??text,attachments:(display?.attachments||[]).slice(0,8),
  choice:display?.choice,order:++pendingOrder,at,before:new Set(seen),tailId:latestPage.at(-1)?.id,owner:root,accepted,awaitingBaseline:!recordConfirmed};
 pending.push(item);renderPending();following=true;restore();
 if(origin)replyMotion()?.flyPrompt(pendingRows.get(item)?.row,origin);
 return item;
}
function voiceRecord(){
 return recordConfirmed?[recordVersion,provider]:null;
}
// Every reply to one spoken prompt, oldest first. An agent often answers, runs
// tools and answers again. A page holds only its latest events, so those
// replies can come together, one by one, or after the prompt has left the page.
function voiceReply(item,promptExpired=false){
 spoken=item;
 if(!item||item.owner!==root||!recordConfirmed)return {lost:'reader_changed'};
 // The random marker identifies a spoken prompt, even when the agent took it
 // together with a queued notice, or filled the page before it took it.
 const marked=/ \[Voice [a-f0-9]{8} · /.test(item.text),asked=item.text.trim();
 const ours=e=>e.kind==='text'&&e.role==='user'&&
  ((markdown()?.submissionText(e.text)||e.text).trim()===asked||!e.truncated&&e.text.trim()===markdown()?.skillEcho?.(asked,provider)||marked&&e.text.includes(asked)||
   typedAsks.has(asked)&&('\n'+e.text+'\n').includes('\n'+asked+'\n'));
 const turn=item.voiceTurn??={prompt:'',at:0,id:null,seen:new Set(),replies:[],ended:false,tools:false};
 if(!turn.prompt){
  if(!item.tailId||!Number.isSafeInteger(item.commitMs)||item.commitMs<=0)return {lost:'reply_unverified'};
  const tail=latestPage.findIndex(e=>e.id===item.tailId);
  if(tail<0&&!marked&&!typedAsks.has(asked))return {lost:'reply_boundary'};
  // Pending-row animation matches text alone. Independently verify the turn
  // against the destination clock. The adapter supplies no transcript ID.
  const prompts=[];
  for(const event of latestPage.slice(tail+1)){
   if(item.before.has(event.id)||!ours(event))continue;
   const at=/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)$/.test(event.ts)?Date.parse(event.ts):NaN;
   if(!Number.isFinite(at))return {lost:'reply_undated'};
   // Antigravity records whole seconds.
   if(at>=(event.ts.includes('.')?item.commitMs:Math.floor(item.commitMs/1000)*1000))prompts.push([event,at]);
  }
  if(!prompts.length)return promptExpired?{lost:'prompt_missing'}:null;
  if(prompts.length>1)return {lost:'prompt_ambiguous'};
  [[{id:turn.prompt},turn.at]]=prompts;
  const open=latestPage.slice(0,latestPage.findIndex(e=>e.id===turn.prompt)).findLast(e=>e.step_turn)?.step_turn;
  if(open?.phase==='start')turn.id=open.id;
 }
 // A rewritten record can give the same events new IDs.
 let from=latestPage.findIndex(e=>e.id===turn.prompt||ours(e)&&Date.parse(e.ts)===turn.at);
 if(from<0)from=latestPage.findLastIndex(e=>turn.seen.has(e.id));
 for(const e of latestPage.slice(from+1)){
  if(turn.ended)break;
  if(turn.seen.has(e.id)||from<0&&!(Date.parse(e.ts)>=turn.at))continue;
  turn.seen.add(e.id);
  if(e.step_turn){
   const {phase,id}=e.step_turn;
   if(phase==='start'){
    if(turn.id===null&&!turn.replies.length)turn.id=id;
    else if(id!==turn.id)turn.ended=true;
   }else if(turn.id===null||!id||id===turn.id)turn.ended=true;
  }else if(e.kind==='text'&&e.role==='user'){
   // Words that the agent takes while it works do not end its turn: the reply
   // that follows still answers the speech. A sticker's answer never starts
   // another conversation. Only one more spoken question takes over.
   // These three record neither a turn nor a mark on such words. Words right
   // after a tool, before the reply to it, came while the agent worked.
   const during=turn.tools&&['dsh','Hermes','Antigravity'].includes(provider);
   if(/ \[Voice [a-f0-9]{8} · /.test(e.text)||e.id!==turn.prompt&&typedAsks.has(e.text.trim())||
      !(e.text.startsWith('[Sticker] ')||e.joined===true||turn.id!==null||during))turn.ended=true;
  }
  // A system notice is shown as a tool, but carries a boundary.
  else if(e.kind==='tool'&&!e.step_boundary||e.kind==='mail'&&e.role==='assistant')turn.tools=true;
  else if(e.kind==='text'&&e.variant!=='update'&&e.text?.trim()&&!item.before.has(e.id)){
   turn.tools=false;
   const copy=e.ts+'\n'+e.text;
   if(!turn.seen.has(copy))turn.replies.push(e.text.trim());
   turn.seen.add(copy);
  }
 }
 return {replies:turn.replies,ended:turn.ended,prompt:turn.prompt,...item.voiceGap&&{gap:true}};
}
// Messages sent by hand in Converse. Their replies are read as well, each one once.
const typedAsks=new Set();
function voiceTyped(item){
 const asked=item.text.trim(),echo=markdown()?.skillEcho?.(asked,provider);
 typedAsks.add(asked);if(echo)typedAsks.add(echo);
}
// More events than one page holds can arrive between two refreshes. While
// replies are read aloud, fetch the pages between the last one and this one.
async function joinedPage(v,current){
 const item=spoken,known=new Set(latestPage.map(e=>e.id));
 let page=v.events,token=v.older;
 const apart=()=>page.length&&!page.some(e=>known.has(e.id));
 if(!known.size||!item||item.owner!==root||item.voiceTurn?.ended)return page;
 for(let i=0;i<5&&token&&apart();i++){
  const more=await request(token,'spoken').catch(()=>null);
  if(!current())return;
  if(more?.ok!==true)break;
  page=more.events.concat(page);token=more.older;
 }
 if(apart())item.voiceGap=true;
 return page;
}
function finishPending(item,accepted,queueAction=null){
 if(!item||item.owner!==root||item.recorded)return;
 if(accepted){
  if(!pending.includes(item))pending.push(item);
  item.accepted=true;
  item.queueAction=queueAction;
 }else keepPending(p=>p!==item);
 const landings=settlePending();renderPending();restore();flyLandings(landings);
}
function addPending(text,origin,display,at,queueAction,commitMs){
 const item=beginPending(text,origin,display,true,at);
 if(item){item.commitMs=commitMs;finishPending(item,true,queueAction);}
}
function unmount(){
 displayedPoll=null;
 expandedNotes.clear();
 playbackHost().removeEventListener?.('reader-reconnect',reconnect);
 playbackHost().removeEventListener?.('reader-recovered',reconnect);
 forgetPreview();previewOwner='';
 stopReading();readChoice?.remove();readChoice=null;
 window.OrreryStickers?.avoidDraft?.(null);
 carried=false;leftAt=-Infinity;finder?.dispose();finder=record=null;detached=false;newer=newerLoad=null;
 typedAsks.clear();
 replyMotion()?.finishReplies();matchedSends.clear();
 stepView?.reset();stepView=null;provider='';
 recordVersion++;recordConfirmed=false;lastRecordPoll=null;referenceJump=null;clearReferenceFlash();dismissReferenceSelection();
 gen++;clearTimeout(timer);timer=0;closePreview();forgetThumbnails();abortMailFull();for(const k in controllers){controllers[k]?.abort();controllers[k]=null;}
 mailResize?.disconnect();mailResize=null;mailWidth=recordHeight=0;
 clearToolGroups();
 root?.replaceChildren();root?.remove();root=list=status=olderButton=retryButton=null;
 loadWatch.stop();waitingForModel=false;playbackButton=null;latestPage=[];events=[];seen=new Set();older=null;eventRows.clear();shownBoxes.clear();renderedFiles.clear();keepPending(()=>false);failures=0;olderLoad=null;following=true;savedTop=0;name='';baseName='';relayPrefix='';machineSlug='';
}
document.addEventListener('visibilitychange',()=>{
 if(document.hidden){
  lastRecordPoll=null;
  stepView?.activity(stepContext(),false);
  stepView?.closeDetails();
  gen++;clearTimeout(timer);timer=0;
  if(controllers.preview&&previewRequest)previewRetry=true;
  for(const item of thumbnails.values())item.controller?.abort();
  abortMailFull();
  for(const k in controllers){controllers[k]?.abort();controllers[k]=null;}
  referenceJump=null;clearReferenceFlash();olderLoad=null;if(olderButton)olderButton.hidden=!older;
 }else if(root){
  panel?.look?.();
  if(previewRetry&&previewRequest&&panel){const {x,options}=previewRequest;openPreview(x,{...options,focus:previewFocus});}
  restore();poll();
 }
});window.addEventListener('pagehide',unmount);
function stickerPreview(x,data){
 if(!root?.isConnected||!window.OrreryMobilePane?.sticker)return false;
 void openPreview(x,{saved:{data}});
 return true;
}
function pastedPreview(paste,data){
 if(!root?.isConnected||record||!paste.current())return;
 return openPreview({label:'Pasted image'},{saved:{data},paste});
}
window.OrreryMobileConversation={pastedPreview,pixelLimit,renewImage,pendingImage,ownsImage,stickerPreview,find:()=>finder?.show(),reading:()=>Boolean(record),follow:asked=>finder?.follow(asked),findBox:()=>finder?.box,refreshPins,syncPinOwner,pngSource,pngBytes,nativeDocumentMedia,zoomImage:enableDocumentZoom,previewError:code=>previewMessages[code]||messages[code]||'Preview unavailable right now.',enabled,mount,element,unmount,addPending,beginPending,finishPending,voiceRecord,voiceReply,voiceTyped,voiceHistoryAt:()=>lastRecordPoll,setVoicePlayback,restore,showLatest,dismissPreview,closePreview,refreshActivity:activity,refreshProfiles,dismissReferenceSelection,refresh:()=>{if(timer)void poll();}};
})();
