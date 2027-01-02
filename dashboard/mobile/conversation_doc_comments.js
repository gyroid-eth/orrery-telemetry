/* Lazy-loaded bottom-docked document/PDF/image comment controller for Phone Reader. */
(function(root){
  'use strict';

  const STORAGE_PREFIX='orrery.mobile.doc-notes.v1:';
  const MAX_TOTAL_ATTACHMENTS=10;
  const make=(tag,cls,text)=>{const el=document.createElement(tag);if(cls)el.className=cls;if(text!==undefined)el.textContent=text;return el;};
  const decorate=(el,icon,label)=>{
    el.title=label;el.setAttribute('aria-label',label);
    el.replaceChildren(svgUse('icon-'+icon));
  };
  const btn=(cls,icon,label,onclick)=>{
    const el=make('button','icon-button '+cls);el.type='button';
    if(icon)decorate(el,icon,label);
    else if(label){el.title=label;el.setAttribute('aria-label',label);}
    if(onclick)el.onclick=onclick;
    return el;
  };
  const svgUse=id=>{
    const ns='http://www.w3.org/2000/svg',svg=document.createElementNS(ns,'svg'),u=document.createElementNS(ns,'use');
    svg.setAttribute('viewBox','0 0 24 24');svg.setAttribute('class','mobile-icon');svg.setAttribute('aria-hidden','true');
    u.setAttribute('href','#'+id);svg.append(u);return svg;
  };
  const revokeUrl=att=>{if(att?.url)try{URL.revokeObjectURL(att.url);}catch(_){}};
  const syncBack=()=>root.OrreryMobileBack?.sync?.();
  const safeKey=({agent,incarnation,storagePath})=>STORAGE_PREFIX+encodeURIComponent(String(agent||''))+':'+
    encodeURIComponent(String(incarnation||''))+':'+encodeURIComponent(String(storagePath||''));

  const renderAttChips=(row,list,onRemove)=>{
    row.replaceChildren();row.hidden=!list.length;
    list.forEach((att,idx)=>{
      const chip=make('span','doc-comment-att');
      if(att.kind==='image'&&att.url){const img=make('img','doc-comment-att-thumb');img.src=att.url;img.alt='';chip.append(img);}
      chip.append(make('span','',att.label||att.kind),btn('doc-comment-att-rm','close','Remove attachment '+(att.label||att.kind),()=>onRemove(idx)));
      row.append(chip);
    });
  };

  function humanHeading(note){
    if(note?.cellVersion&&note.around)return 'Previous version · '+note.heading;
    const h=String(note?.heading||'').replace(/\s*·\s*TeX location unverified/gu,'').trim();
    if(note?.kind==='area'&&/^PDF area\b/u.test(h))return h.replace(/^PDF area\b/u,'PDF');
    return h||(note?.kind==='area'?(note?.page?'PDF · page '+note.page:'Selected area'):'Document note');
  }
  function humanQuote(note){
    if(note?.kind==='area'){
      if(/^PDF area:/u.test(note.text||''))return note.page?'Selected area on page '+note.page:'Selected area in PDF';
      if(/^Image area:/u.test(note.text||'')){
        const m=/(\d+,\d+–\d+,\d+\s*px)/u.exec(note.heading||'');
        return m?'Selected area ('+m[1]+')':'Selected area in image';
      }
      return 'Selected area';
    }
    return note?.text||'';
  }

  const unsaved=new Map();
  const warning='Draft not saved. Keep this window open and check device storage.';
  const durable=key=>key.startsWith('orrery.mobile.pins.v1:');
  function readDraft(key){
    if(unsaved.has(key))return unsaved.get(key);
    try{
      const value=JSON.parse((durable(key)?root.localStorage:root.sessionStorage).getItem(key)||'null');
      if(!value)return {notes:[]};
      const draft=Array.isArray(value)?{notes:value}:value;
      if(!Array.isArray(draft.notes))throw Error();
      return draft;
    }catch(_){return {notes:[],unreadable:true};}
  }
  function writeDraft(key,draft,keepInMemory=true){
    const before=draft.version;
    let previous;
    const keep=draft.notes.length||draft.summary||draft.attachments?.length||draft.pending;
    try{
      if(draft.unreadable)throw Error();
      const storage=durable(key)?root.localStorage:root.sessionStorage;
      if(durable(key)){
        const stored=JSON.parse(storage.getItem(key)||'{}');
        if(stored.version!==draft.version)return false;
        previous=stored.notes;
        draft.version=Date.now()+'-'+Math.random();
      }
      // Files already live on the agent's computer. Never persist a File or blob URL.
      if(keep)storage.setItem(key,JSON.stringify(durable(key)?draft:draft.notes,
        (k,v)=>k==='attachments'?v?.map(({kind,marker,label,uploaded})=>({kind,marker,label,uploaded})):v));
      else storage.removeItem(key);
      root.OrreryMobileVisual?.prune(previous,draft.notes);
      unsaved.delete(key);
      return true;
    }catch(_){
      draft.version=before;
      if(keepInMemory)unsaved.set(key,draft);
      return false;
    }
  }
  function removeStoredIds(key,ids){
    if(!key||!Array.isArray(ids))return;
    const drop=new Set(ids),draft=readDraft(key);
    draft.notes=draft.notes.filter(n=>!drop.has(n.id));
    writeDraft(key,draft);
  }

  function bindRegionDraw(layer,{isActive,onCommit,onSmall}){
    let activeId=null,start=null,draftEl=null;
    const toUnit=(cx,cy)=>{
      const r=layer.getBoundingClientRect();
      return [
        Math.max(0,Math.min(10000,Math.round(((cx-r.left)/Math.max(1,r.width))*10000))),
        Math.max(0,Math.min(10000,Math.round(((cy-r.top)/Math.max(1,r.height))*10000))),
      ];
    };
    const clear=()=>{
      if(activeId!==null)try{layer.releasePointerCapture?.(activeId);}catch(_){}
      activeId=null;start=null;draftEl?.remove();draftEl=null;
    };
    // Keep a fast box drag from consuming the next tap in Chrome.
    layer.addEventListener('touchstart',ev=>{
      if(ev.target===layer&&isActive()&&ev.cancelable)ev.preventDefault();
    },{passive:false});
    layer.addEventListener('pointerdown',ev=>{
      if(!isActive()||ev.target!==layer||activeId!==null)return;
      if(ev.button!==undefined&&ev.button!==0&&ev.pointerType==='mouse')return;
      ev.preventDefault();activeId=ev.pointerId;
      try{layer.setPointerCapture?.(ev.pointerId);}catch(_){}
      start=toUnit(ev.clientX,ev.clientY);
      draftEl=make('div','doc-comment-box is-draft');layer.append(draftEl);
    });
    layer.addEventListener('pointermove',ev=>{
      if(ev.pointerId!==activeId||!start||!draftEl)return;
      const [cx,cy]=toUnit(ev.clientX,ev.clientY);
      const x0=Math.min(start[0],cx),x1=Math.max(start[0],cx),y0=Math.min(start[1],cy),y1=Math.max(start[1],cy);
      draftEl.style.left=(x0/100)+'%';draftEl.style.top=(y0/100)+'%';
      draftEl.style.width=((x1-x0)/100)+'%';draftEl.style.height=((y1-y0)/100)+'%';
    });
    layer.addEventListener('pointerup',ev=>{
      if(ev.pointerId!==activeId||!start)return;
      const [cx,cy]=toUnit(ev.clientX,ev.clientY);
      const x0=Math.min(start[0],cx),x1=Math.max(start[0],cx),y0=Math.min(start[1],cy),y1=Math.max(start[1],cy);
      const rect=draftEl?.getBoundingClientRect()||layer.getBoundingClientRect();
      clear();
      if(x1-x0<200||y1-y0<200)return onSmall?.();
      onCommit?.([x0,y0,x1,y1],rect);
    });
    layer.addEventListener('pointercancel',ev=>{if(ev.pointerId===activeId)clear();});
    layer.addEventListener('lostpointercapture',ev=>{if(ev.pointerId===activeId)clear();});
    return {cancel:clear};
  }

  // Match the desktop offset convention even before the changes module loads.
  function* documentNodes(doc){
    if(root.OrreryDocumentChanges){
      for(const {node} of root.OrreryDocumentChanges.texts(doc))yield node;
      return;
    }
    const walk=document.createTreeWalker(doc,NodeFilter.SHOW_TEXT);
    for(let node;(node=walk.nextNode());)
      if(!node.parentElement.closest('button,[role=status],[data-document-embed],.markdown-image'))yield node;
  }
  function locateRangeOffsets(doc,range){
    const offset=(container,index)=>{
      const before=document.createRange();before.selectNodeContents(doc);before.setEnd(container,index);
      let pos=0;
      for(const node of documentNodes(doc)){
        if(node===container)return pos+index;
        if(!before.intersectsNode(node))break;
        pos+=node.length;
      }
      return pos;
    };
    return {start:offset(range.startContainer,range.startOffset),end:offset(range.endContainer,range.endOffset)};
  }

  function restoreRange(doc,start,end){
    if(!Number.isInteger(start)||!Number.isInteger(end)||end<=start)return null;
    let pos=0,sn=null,so=0,en=null,eo=0;
    for(const node of documentNodes(doc)){
      const next=pos+node.length;
      if(!sn&&start>=pos&&start<next){sn=node;so=start-pos;}
      if(!en&&end>=pos&&end<=next){en=node;eo=end-pos;break;}
      pos=next;
    }
    if(!sn||!en)return null;
    try{const r=document.createRange();r.setStart(sn,so);r.setEnd(en,eo);return r;}catch(_){return null;}
  }

  function commentTools(callbacks,input,change,saveBtn,afterAttach){
    const voicePill=make('span','doc-comment-voice-pill');voicePill.hidden=true;
    voicePill.append(make('span','doc-comment-voice-dot'),make('span','','Starting'));
    const attRow=make('div','doc-comment-att-row');attRow.hidden=true;
    const status=make('div','doc-comment-status');status.setAttribute('role','status');
    const micBtn=btn('doc-comment-ico','mic','Dictation');
    const clipBtn=btn('doc-comment-ico','attachment','Attach photo or file');
    if(callbacks.paste)clipBtn.hidden=true;
    let draft=null,dictating=false,uploads=null;
    const setDictatingUI=on=>{
      dictating=Boolean(on);micBtn.classList.toggle('is-active',dictating);
      micBtn.disabled=false;
      saveBtn?.removeAttribute('aria-busy');
      micBtn.setAttribute('aria-label',dictating?'End dictation':'Dictation');voicePill.hidden=!dictating;
    };
    const stopDictation=()=>{if(!dictating)return;setDictatingUI(false);callbacks.stopDictation?.();};
    const finishDictation=(save=false)=>{
      if(!dictating)return false;
      if(save)saveBtn.setAttribute('aria-busy','true');
      if(micBtn.disabled)return true;
      micBtn.disabled=true;
      voicePill.lastChild.textContent='Transcribing';
      if(!callbacks.finishDictation?.()){stopDictation();return false;}
      return true;
    };
    const renderAtts=()=>{
      renderAttChips(attRow,draft?.attachments||[],idx=>{
        const [gone]=draft.attachments.splice(idx,1);revokeUrl(gone);renderAtts();change();
      });
      clipBtn.disabled=!!uploads;
      if(uploads){attRow.hidden=false;uploads.rows(attRow);}
    };
    micBtn.addEventListener('click',()=>{
      if(!draft)return;
      if(callbacks.isInCall?.()){status.textContent='End call to dictate into this comment.';return;}
      if(finishDictation())return;
      const owner=draft;
      let complete=false;
      const report=(state,note)=>{
        if(draft!==owner)return;
        if(state==='Finished')complete=true;
        if(micBtn.disabled)return;
        voicePill.lastChild.textContent=state==='Ready'?'Listening':state;
        status.textContent=state==='Starting'?[note,'Wait for Listening before speaking.'].filter(Boolean).join(' · '):note||'';
      };
      let ended=false;
      report('Starting');
      const ok=callbacks.startDictation?.(value=>{
        if(draft!==owner)return false;
        input.value+=(input.value&&!/\s$/.test(input.value)?' ':'')+value;
        input.dispatchEvent(new Event('input'));return true;
      },reason=>{
        if(draft!==owner)return;
        ended=true;
        const save=complete&&saveBtn?.hasAttribute('aria-busy');
        status.textContent=complete?'':micBtn.disabled?'Dictation interrupted. Check the last words.':reason||'';
        setDictatingUI(false);
        if(save)saveBtn.click();
      },report);
      if(ok!==true){if(!ended)status.textContent='Dictation unavailable right now.';return;}
      setDictatingUI(true);
    });
    clipBtn.addEventListener('click',()=>{
      if(!draft)return;
      const remaining=MAX_TOTAL_ATTACHMENTS-callbacks.totalAttachments(draft);
      if(remaining<=0){status.textContent='Up to '+MAX_TOTAL_ATTACHMENTS+' attachments per batch.';return;}
      status.textContent='';
      const owner=draft;
      callbacks.pickAttachment?.(att=>{
        if(draft!==owner){revokeUrl(att);return;}
        status.textContent='';draft.attachments.push(att);renderAtts();change();afterAttach?.();
      },reason=>{if(draft===owner)status.textContent=reason||'Could not attach file.';},remaining,batch=>{
        if(draft!==owner){batch?.dismiss();return;}
        uploads=batch;renderAtts();
      });
    });
    return {voicePill,attRow,status,micBtn,clipBtn,finishDictation,holdUploads:()=>uploads?.explain(),
      bind(value){draft=value;renderAtts();},
      close(){draft=null;stopDictation();uploads?.dismiss();uploads=null;}
    };
  }

  function mountPopover(host,callbacks){
    const pop=make('section','doc-comment-popover');
    pop.hidden=true;pop.setAttribute('role','dialog');pop.setAttribute('aria-label','Comment on selection');
    const meta=make('div','doc-comment-pop-meta');
    const headingEl=make('span','doc-comment-pop-title');
    const closeX=btn('doc-comment-close-x','close','Cancel');
    const input=make('textarea','doc-comment-input');
    input.rows=1;input.maxLength=4096;input.placeholder='Add a comment…';input.setAttribute('aria-label','Comment text');
    const bar=make('div','doc-comment-pop-bar');
    const quoteBtn=btn('doc-comment-act','reply','Reply with quote');
    const saveBtn=btn('doc-comment-act is-primary','pin','Save pin');
    let draft=null,videoNote;
    const tools=commentTools(callbacks,input,()=>change(),saveBtn,()=>ensureVisible(draft.getRect?.()||draft.rect));
    const {voicePill,attRow,status,micBtn,clipBtn,finishDictation,holdUploads}=tools;
    meta.append(voicePill,headingEl,closeX);
    bar.append(micBtn,clipBtn,make('span','doc-comment-spacer'),quoteBtn,saveBtn);
    pop.append(meta,input,attRow,status,bar);host.append(pop);

    const autoGrow=()=>{input.style.height='auto';if(input.scrollHeight)input.style.height=Math.min(132,Math.max(36,input.scrollHeight))+'px';};
    const syncSaveLabel=()=>{
      if(draft?.editingId)decorate(saveBtn,'check','Save');
      else if(input.value.trim()&&!videoNote)decorate(saveBtn,'plus','Add');
      else decorate(saveBtn,'pin','Save pin');
    };
    const setKbOffset=()=>{
      const vv=root.visualViewport;
      // Measure from the same edge as the popover's CSS bottom.
      const bottom=root.getComputedStyle(pop).position==='fixed'?root.innerHeight:host.getBoundingClientRect().bottom;
      pop.style.setProperty('--doc-kb-offset',(vv?Math.max(0,Math.round(bottom-vv.height-vv.offsetTop)):0)+'px');
    };
    const ensureVisible=rect=>{
      const sh=callbacks.getScrollHost?.();if(!sh||!rect?.height)return;
      const popTop=pop.getBoundingClientRect().top;
      if(rect.bottom>popTop-12)sh.scrollTop+=Math.round(rect.bottom-(popTop-24));
      else if(rect.top<sh.getBoundingClientRect().top+8)sh.scrollTop+=Math.round(rect.top-(sh.getBoundingClientRect().top+20));
    };

    const change=()=>{
      if(!draft)return;
      draft.comment=input.value;quoteBtn.hidden=true;
      draft.editingId=callbacks.onSave(draft);
    };
    input.addEventListener('input',()=>{syncSaveLabel();autoGrow();change();});
    for(const type of ['pointerdown','mousedown','touchstart'])pop.addEventListener(type,e=>e.stopPropagation());
    const close=()=>{
      tools.close();
      const wasOpen=!!draft;pop.hidden=!videoNote;draft=null;
      if(videoNote){
        input.value='';input.blur();closeX.hidden=true;status.textContent='';
        attRow.hidden=true;syncSaveLabel();pop.removeAttribute('data-editing');
      }
      if(wasOpen){root.OrreryStickers?.avoidComment?.(null);syncBack();}
    };
    decorate(closeX,'close','Close');
    closeX.onclick=()=>{if(!root.OrreryMobilePane?.sticker||!holdUploads())close();};
    quoteBtn.onclick=()=>{if(!draft||holdUploads()||finishDictation())return;const chosen={...draft};close();callbacks.onQuote?.(chosen);};
    saveBtn.onclick=()=>{
      if(!draft||holdUploads()||finishDictation(true))return;
      const saved={...draft,comment:input.value.trim(),attachments:[...draft.attachments]};
      close();callbacks.onSave?.(saved);
    };
    function dockVideo(controls,note){
      videoNote=note;pop.hidden=false;quoteBtn.hidden=closeX.hidden=true;
      controls.dock(pop,bar);
      const begin=()=>{
        if(draft)return;
        const target=note();
        if(!target){input.blur();return;}
        open({kind:'text',heading:target.heading,text:target.text,videoRange:target.range},false);
      };
      input.addEventListener('focus',begin);
      for(const button of [micBtn,clipBtn,saveBtn])button.addEventListener('click',begin,true);
    }
    function open(next,focus=true){
      if(holdUploads())return;
      if(draft)close();
      draft={...next,attachments:Array.isArray(next.attachments)?[...next.attachments]:[]};
      headingEl.textContent=next.selectionTitle||humanHeading(next);input.value=next.comment||'';status.textContent='';
      quoteBtn.hidden=!callbacks.canQuickQuote?.(next);
      if(next.box&&!next.editingId)change();
      tools.bind(draft);syncSaveLabel();pop.hidden=false;autoGrow();setKbOffset();
      if(videoNote){closeX.hidden=false;pop.dataset.editing='';}
      root.OrreryStickers?.avoidComment?.(pop);
      if(focus)input.focus({preventScroll:true});
      if(!videoNote)ensureVisible(next.getRect?.()||next.rect);
      syncBack();
    }
    const reposition=()=>{if(!videoNote&&draft&&!pop.hidden){setKbOffset();ensureVisible(draft.getRect?.()||draft.rect);}};
    const size=root.ResizeObserver&&new root.ResizeObserver(reposition);
    size?.observe(host);
    root.visualViewport?.addEventListener('resize',reposition);
    root.visualViewport?.addEventListener('scroll',reposition);
    function canResume(){
      if(!draft)return true;
      if(holdUploads()||finishDictation()||!draft.editingId&&(!videoNote||input.value||draft.attachments.length))return false;
      close();return true;
    }
    return {open,close,canResume,holdUploads,dockVideo,isOpen:()=>!!draft,destroy:()=>{
      close();
      size?.disconnect();
      root.visualViewport?.removeEventListener('resize',reposition);
      root.visualViewport?.removeEventListener('scroll',reposition);
      pop.remove();
    }};
  }

  function createSession({paste,agent,source,incarnation='',path,storagePath=path,host,head,getScrollHost,getDocEl,getMarksHost,getPageMarksHost,getPageDocEl,onSend,onQuote,onJump,onChange,visible,meshVersion,terminal}){
    const legacy=safeKey({agent,incarnation,storagePath});
    let storageKey=paste?legacy:terminal?.pinKey?.()||legacy;
    const warningEl=make('div','doc-comment-status pin-warning');
    warningEl.setAttribute('role','alert');host.append(warningEl);
    let batch=paste?{notes:paste.notes}:readDraft(storageKey);
    // Never paint old marks over a replacement at the same path.
    const belongs=n=>n.storagePath===storagePath&&(!source?.imageVersion||n.imageVersion===source.imageVersion);
    let notes=durable(storageKey)?batch.notes.filter(belongs):batch.notes;
    let sheetEl=null,edits=0;
    const store=()=>{
      edits++;
      if(paste)return paste.save(notes);
      if(durable(storageKey)&&terminal.pinKey()!==storageKey){warningEl.textContent='Recipient changed. Draft not saved.';return false;}
      if(batch.pending){warningEl.textContent="Check the previous send before editing.";return false;}
      if(durable(storageKey)){
        const index=batch.notes.findIndex(belongs);
        batch.notes=batch.notes.filter(n=>!belongs(n));
        batch.notes.splice(index<0?batch.notes.length:index,0,...notes);
      }else batch.notes=notes;
      const ok=writeDraft(storageKey,batch);
      warningEl.textContent=!ok?warning:durable(storageKey)?'':'Mail identity unavailable. Saved for this tab only.';
      return ok;
    };
    if(!paste&&durable(storageKey)&&!notes.length){
      const old=readDraft(legacy);
      if(old.notes.length&&old.notes.every(n=>!source?.imageVersion||source.imageVersion===n.imageVersion)){
        notes=old.notes.map(n=>({...n,storagePath}));
        if(store())writeDraft(legacy,{notes:[]});
      }
    }
    if(batch.unreadable||unsaved.has(storageKey))warningEl.textContent=warning;

    // A fresh card can replace an expired reference only for the same revision.
    if(meshVersion&&source?.ref&&!batch.pending){
      const renewed=notes.filter(n=>n.visual?.version===meshVersion&&n.path===path&&n.source?.ref!==source.ref);
      for(const note of renewed)note.source=source;
      if(renewed.length)store();
    }
    let latestCells;
    const cellContext=version=>version&&latestCells&&version!==latestCells?
      'Address from a previous version. Locate the cells by the quoted contents.':undefined;
    function checkCells(version){
      if(!version||batch.pending)return;
      latestCells=version;
      let changed=false;
      for(const note of notes){
        if(!note.cellVersion||note.around===cellContext(note.cellVersion))continue;
        note.around=cellContext(note.cellVersion);changed=true;
      }
      if(!changed)return;
      store();
      sheetEl?.querySelectorAll('.doc-comment-meta').forEach((el,i)=>{el.textContent=humanHeading(notes[i]);});
    }
    const badge=head?.querySelector('.doc-comment-badge:disabled')||btn('doc-comment-badge','');
    badge.disabled=false;
    const draft=root.OrreryMobilePane?.sticker&&head
      ?make('button','doc-comment-act is-primary sticker-return-draft','Return to draft'):null;
    if(draft){
      draft.type='button';
      draft.onclick=()=>root.OrreryMobilePane.close();
      head.after(draft);
    }
    const syncBadge=()=>{
      if(draft)draft.hidden=!durable(storageKey)||!batch.notes.length;
      onChange?.(notes,durable(storageKey)?batch.notes:notes);
      decorate(badge,'comments',notes.length+' staged comments. Open list.');
      if(notes.length)badge.append(make('span','',String(notes.length)));
    };
    syncBadge();
    if(head&&!badge.parentNode)head.insertBefore(badge,head.querySelector('strong')?.nextSibling??null);

    const totalAttachments=draft=>{
      const staged=(durable(storageKey)?batch.notes:notes).reduce((s,n)=>s+(n.attachments?.length||0)+(n.ink|| (n.imageVersion||n.visual)&&n.kind==='area'?1:0),0);
      const draftExtra=draft?draft.attachments.filter(a=>!(notes.find(n=>n.id===draft.editingId)?.attachments||[]).includes(a)).length+((!draft.editingId&&(draft.imageVersion||draft.visual)&&draft.kind==='area')?1:0):0;
      const extra=terminal?.composerAttachmentCount?.()||0;
      return extra+staged+draftExtra;
    };
    const persist=()=>{store();syncBadge();paintMarks();terminal?.invalidateDocNotes?.(storageKey);};

    // One note per written page. The ordinary storage path and review queue own its lifetime.
    const inkLife=new AbortController();
    let ink,inkOptions,restoreShot,drawOnLoad=false;
    // A status row changes the viewport and clears HTML area markers.
    function penUnavailable(button=host.querySelector('.conversation-preview-add-video-note,.conversation-preview-add-mesh-note')){
      if(!button||inkLife.signal.aborted)return;
      const message='Pen unavailable.';
      button.title=[button.title,message].filter(Boolean).join(' · ');
      function explain(){
        const toast=make('div','reader-toast on',message);
        toast.setAttribute('role','status');
        toast.style.pointerEvents='none';
        host.append(toast);
        setTimeout(()=>toast.remove(),2200);
      }
      if(button.getAttribute('aria-pressed')==='true')explain();
      else button.addEventListener('click',explain,{once:true,signal:inkLife.signal});
    }
    async function enablePaper(view,grab,feedback,current,button){
      await import('/view/visual/conversation_ink.js');
      if(inkLife.signal.aborted||ink)return;
      const paper=root.OrreryInk.paper(host,view,grab,feedback);
      const surface=make('div','ink-still');
      paper.image.replaceWith(surface);surface.append(paper.image);
      inkLife.signal.addEventListener('abort',paper.dispose,{once:true});
      await enableInk({paper,current,version:'still',zoom:paper.zoom,button});
      button.disabled=false;
      if(restoreShot)jump(restoreShot);
    }
    const pages=new Map();
    async function enableInk(options){
      inkOptions=options;
      await import('/view/visual/conversation_ink.js');
      if(inkLife.signal.aborted||ink)return;
      // The grant expires independently of the file. Renew every matching page, even off screen.
      if(options.media&&options.current()&&!batch.pending){
        let renewed=false;
        for(const n of notes){
          if(n.agent!==agent||n.ink?.version!==options.version||!n.ink.media||n.ink.media===options.media)continue;
          n.ink.media=options.media;renewed=true;
        }
        if(renewed){store();terminal?.invalidateDocNotes?.(storageKey);}
      }
      const version=()=>options.scene?options.scene():options.version;
      const draft={
        find:page=>notes.find(n=>n.ink?.page===page&&n.ink.version===version()),
        write(page,items,files,restored){
          let note=draft.find(page);
          const changed=!note||!items.length;
          if(!items.length){
            if(!note)return true;
            notes.splice(notes.indexOf(note),1);
          }else{
            if(!note){
              note={id:'dn-'+crypto.randomUUID(),agent,path,storagePath,source,kind:'ink',page,
                heading:'Ink · '+(options.paper?.shot.kind||page),text:options.paper?.shot.label||'Annotated page '+page,comment:restored||'',attachments:[],
                ...(options.capture?options.capture():!options.media&&!options.paper?{imageVersion:options.version,box:[0,0,10000,10000]}:{})};
              if(options.scene)delete note.page;
              notes.push(note);
            }
            const shot=note.ink?.shot||options.paper?.shot;
            note.ink={version:version(),media:options.media,page,items,...(shot?{shot}:{})};
            if(files)note.attachments=files;
          }
          store();
          if(changed)syncBadge();
          terminal?.invalidateDocNotes?.(storageKey);
          ink.sync();
          return true;
        },
      };
      ink=root.OrreryInk.mount({host,paper:options.paper,scroller:options.paper?.body||getScrollHost(),signal:inkLife.signal,draft,zoom:options.zoom,
        share:()=>{
          if(!options.share)return
          const {name,...target}=options.share
          return {name,target:{...target,version:options.version},current:options.current}
        },
        onMode:options.onMode?enabled=>{
          ink.clear();pages.clear();
          options.onMode(enabled,(node,height)=>inkPage(node,1,height));
        }:undefined,
        ready:()=>{
          if(!options.current())return false;
          if(!batch.pending&&popover.canResume())return true;
          options.notify?.(batch.pending?'Check the previous send before drawing.':'Finish the open note or voice input first.');
          return false;
        },
        edit(page,box,comment,attachments,inkEdit){
          const note=draft.find(page);
          const getRect=()=>{
            const r=(options.paper?.image||pages.get(page).node).getBoundingClientRect();
            return new DOMRect(r.left+box[0]*r.width/10000,r.top+box[1]*r.height/10000,1,1);
          };
          popover.open({editingId:note.id,selectionTitle:note.heading,comment,attachments,inkEdit,getRect});
        },
      });
      for(const [page,p] of pages)ink.bind(p.node,page,p.height);
      ink.show(!!options.active);
      if(drawOnLoad&&options.active)ink.mode(true);
    }
    function drawInk(){if(ink)ink.mode(true);else drawOnLoad=true;}
    function inkPage(node,page,height){
      if(!node||pages.get(page)?.node===node)return;
      pages.set(page,{node,height});ink?.bind(node,page,height);
    }
    function showInk(active){
      if(!active)drawOnLoad=false;
      if(inkOptions)inkOptions.active=active;
      ink?.show(active);
    }
    if(paste){
      paste.refresh=next=>{
        const drafts=new Map();
        for(const [id,{ed,n}] of sheetFields){
          const focused=document.activeElement===ed;
          if(focused||ed.value!==(n.comment||''))drafts.set(id,{
            focused,value:ed.value,original:n.comment||'',start:ed.selectionStart,end:ed.selectionEnd,
          });
        }
        notes=batch.notes=next;
        let changed=false;
        for(const [id,draft] of drafts){
          if(draft.value===draft.original)continue;
          const note=notes.find(n=>n.id===id);
          if(note&&note.comment===draft.original){
            note.comment=draft.value;
            changed=true;
          }else if(!note||note.comment!==draft.value){
            paste.conflicts.add({id,value:draft.value});
          }
        }
        if(changed)store();
        syncBadge();paintMarks();ink?.sync();
        if(sheetEl)openSheet(drafts);
      };
      inkLife.signal.addEventListener('abort',paste.detach,{once:true});
    }
    const commentCallbacks={paste,
      getScrollHost,
      isInCall:()=>terminal?.isInCall?.()===true,
      startDictation:(...args)=>terminal?.startCommentDictation?.(...args)??false,
      stopDictation:()=>terminal?.stopCommentDictation?.(),
      finishDictation:()=>terminal?.finishCommentDictation?.(),
      pickAttachment:(...args)=>terminal?.pickCommentAttachment?.(...args),
      totalAttachments,
    };
    const popover=mountPopover(host,{
      ...commentCallbacks,
      canQuickQuote:next=>!next.editingId&&typeof onQuote==='function',
      onQuote:chosen=>onQuote?.(chosen),
      onSave(saved){
        if(saved.inkEdit){saved.inkEdit(saved.comment,saved.attachments);return saved.editingId;}
        if(saved.editingId){
          const t=notes.find(n=>n.id===saved.editingId);
          if(t){t.comment=saved.comment;t.attachments=saved.attachments;store();terminal?.invalidateDocNotes?.(storageKey);return t.id;}
        }else{
          notes.push({
            id:'dn-'+Date.now()+'-'+Math.random().toString(36).slice(2,7),
            agent,path,storagePath,source,kind:saved.kind||'text',heading:saved.heading||'',text:saved.text,
            comment:saved.comment,page:saved.page,box:saved.box,offsets:saved.offsets||null,cellVersion:saved.cellVersion,around:cellContext(saved.cellVersion),
            visual:saved.visual,videoRange:saved.videoRange,imageVersion:saved.imageVersion||undefined,htmlScene:saved.htmlScene,attachments:saved.attachments,
          });
        }
        persist();return notes.at(-1)?.id;
      },
    });

    function clearAllMarks(){
      const single=getMarksHost?.();if(single){single.replaceChildren();single.classList.remove('has-tags');}
      const docRoot=getDocEl?.();
      if(getPageMarksHost&&docRoot)for(const m of docRoot.querySelectorAll('.doc-comment-marks')){m.replaceChildren();m.classList.remove('has-tags');}
    }

    // Screen positions only. Keep the saved quote and offsets intact for review and send.
    const moved=new Map();
    const position=n=>moved.has(n.id)?moved.get(n.id):n.offsets;
    function relocate(changes,fresh){
      const pending=notes.filter(n=>position(n)&&!n.page);
      if(!pending.length||!changes)return;
      if(root.OrreryDemo?.on)root.OrreryDemo.maskContent(fresh);
      const was=changes.print(getDocEl()),now=changes.print(fresh);
      for(const n of pending){
        const {start,end}=position(n),raw=was.text.slice(start,end);
        const hit=raw.trim()===n.text?.trim()&&changes.placeAgain({start,raw},was,now);
        moved.set(n.id,hit?{start:hit.start,end:hit.start+hit.raw.length}:null);
      }
    }
    function paintMarks(){
      clearAllMarks();
      const docEl=getDocEl?.();if(!docEl)return;
      const makeTag=(n,idx,pos,rect,getRect)=>{
        const tag=btn('doc-comment-tag',null,'Open comment '+(idx+1),e=>{
          e.stopPropagation();
          popover.open({editingId:n.id,heading:n.heading,comment:n.comment,attachments:n.attachments,rect,getRect});
        });
        tag.dataset.pin=n.id;
        tag.append(make('span','doc-comment-num',String(idx+1)));
        Object.assign(tag.style,pos);return tag;
      };
      const usedPinY=new Map();
      // Reserve the Markdown right gutter before measuring rects so highlights match wrapped lines.
      const single=getMarksHost?.();
      if(single&&!getPageMarksHost&&notes.some(n=>!n.ink&&n.kind!=='area'&&(!visible||visible(n))&&position(n)))single.classList.add('has-tags');
      notes.forEach((n,idx)=>{
        if(durable(storageKey))idx=batch.notes.indexOf(n);
        if(n.ink)return;
        if(visible&&!visible(n))return;
        const layer=getPageMarksHost&&n.page?getPageMarksHost(n.page):getMarksHost?.();
        if(!layer)return;
        if(n.kind==='area'&&Array.isArray(n.box)){
          const [x0,y0,x1,y1]=n.box,b=make('div','doc-comment-box');
          b.style.left=(x0/100)+'%';b.style.top=(y0/100)+'%';
          b.style.width=((x1-x0)/100)+'%';b.style.height=((y1-y0)/100)+'%';
          b.append(makeTag(n,idx,{left:'-2px',top:'-2px'},b.getBoundingClientRect(),()=>b.getBoundingClientRect()));
          layer.append(b);return;
        }
        const scope=getPageDocEl&&n.page?getPageDocEl(n.page):docEl;
        const offsets=position(n);
        if(!scope||!offsets)return;
        const range=restoreRange(scope,offsets.start,offsets.end);
        if(!range||moved.has(n.id)&&range.toString().trim()!==n.text.trim())return;
        const base=layer.getBoundingClientRect();
        const rects=[...range.getClientRects()].filter(r=>r.width>0&&r.height>0);if(!rects.length)return;
        for(const r of rects){
          const hl=make('div','doc-comment-hl');
          hl.style.left=(r.left-base.left)+'px';hl.style.top=(r.top-base.top)+'px';
          hl.style.width=r.width+'px';hl.style.height=r.height+'px';layer.append(hl);
        }
        const first=rects[0];
        let pinY=Math.max(22,Math.round(first.top-base.top+first.height/2));
        const ys=usedPinY.get(layer)||[];
        while(ys.some(y=>Math.abs(y-pinY)<48))pinY+=48;
        ys.push(pinY);usedPinY.set(layer,ys);
        layer.append(makeTag(n,idx,{left:'auto',right:'2px',top:pinY+'px'},first,()=>range.getBoundingClientRect()));
      });
      if(single&&!getPageMarksHost){
        const hasTags=Boolean(single.querySelector(':scope > .doc-comment-tag'));
        single.classList.toggle('has-tags',hasTags);
      }
    }

    let sheetTools=[];
    const sheetFields=new Map();
    function openSheet(drafts=new Map()){
      if(sheetEl)closeSheet();
      let active;
      const bd=make('div','doc-comment-sheet-backdrop'),sh=make('section','doc-comment-sheet');
      sh.setAttribute('role','dialog');sh.setAttribute('aria-label','Staged document notes');
      const headRow=make('div','doc-comment-sheet-head'),titleBox=make('div');
      titleBox.append(make('h3','','Notes ('+notes.length+')'),make('small','',path));
      headRow.append(titleBox,btn('doc-comment-mini','close','Close',closeSheet));
      const list=make('div','doc-comment-sheet-list'),sheetStatus=make('div','doc-comment-status');
      sheetStatus.setAttribute('role','status');
      if(!notes.length)list.append(make('p','','No notes yet. Select text or frame an area to add comments.'));
      notes.forEach((n,idx)=>{
        if(durable(storageKey))idx=batch.notes.indexOf(n);
        const card=make('div','doc-comment-card'),top=make('div','doc-comment-card-top');
        top.append(make('span','doc-comment-num',String(idx+1)),make('span','doc-comment-meta',humanHeading(n)));
        if(onJump)top.append(btn('doc-comment-mini','forward','Jump to comment',()=>{closeSheet();onJump(n);}));
        // The sheet instance identifies the revision that rendered these controls.
        const id=n.id;
        const currentIndex=()=>sheetEl===bd?notes.findIndex(item=>item.id===id&&item===n):-1;
        top.append(btn('doc-comment-mini','trash','Remove note '+(idx+1),()=>{
          if(currentIndex()<0)return;
          // Rebuilding the sheet would cancel work in every surviving editor.
          if(sheetTools.some(t=>t!==tools&&(t.holdUploads()||t.finishDictation()))){
            sheetStatus.textContent='Finish dictation or uploads in other notes, then try removing this note again.';
            return;
          }
          const index=currentIndex();
          if(index<0)return;
          const [gone]=notes.splice(index,1);for(const att of gone?.attachments||[])revokeUrl(att);persist();ink?.sync();openSheet();
        }));
        card.append(top,make('blockquote','doc-comment-quote',humanQuote(n)));
        const ed=make('textarea','doc-comment-edit');
        ed.rows=2;ed.value=n.comment||'';ed.placeholder='Optional instruction…';ed.setAttribute('aria-label','Instruction for note '+(idx+1));
        if(paste)sheetFields.set(n.id,{ed,n});
        ed.oninput=()=>{if(currentIndex()<0)return;n.comment=ed.value;store();terminal?.invalidateDocNotes?.(storageKey);};
        const tools=commentTools(commentCallbacks,ed,ed.oninput);
        sheetTools.push(tools);
        tools.bind({editingId:n.id,attachments:n.attachments??=[]});
        const bar=make('div','doc-comment-pop-bar');
        bar.append(tools.micBtn,tools.clipBtn,tools.voicePill);bar.hidden=true;
        // A tap can blur the textarea before the tool receives its click.
        ed.onfocus=()=>{
          if(active&&active.tools!==tools){
            active.tools.finishDictation();
            active.bar.hidden=true;
          }
          active={tools,bar};bar.hidden=false;
        };
        card.append(tools.attRow,ed,bar,tools.status);list.append(card);
      });
      for(const draft of paste?.conflicts||[]){
        const index=notes.findIndex(n=>n.id===draft.id);
        const card=make('div','doc-comment-card doc-comment-conflict');
        const copy=make('textarea');
        copy.readOnly=true;copy.value=draft.value;
        card.append(make('div','doc-comment-meta',index<0?'Note removed elsewhere · Local draft':
          'Note '+(index+1)+' changed elsewhere · Local draft'),copy);
        function resolve(useLocal){
          if(sheetEl!==bd||!paste.conflicts.has(draft))return;
          if(useLocal){
            const note=notes.find(n=>n.id===draft.id);
            if(!note)return;
            note.comment=draft.value;
            if(!store())return;
          }
          paste.conflicts.delete(draft);
          paste.refreshLabel();
          openSheet();
        }
        if(index>=0)card.append(btn('doc-comment-act','check','Use local draft',()=>resolve(true)));
        card.append(btn('doc-comment-act','trash','Discard local draft',()=>resolve(false)));
        list.prepend(card);
      }
      const actions=make('div','doc-comment-sheet-actions');
      const rev=btn('doc-comment-act is-primary',notes.length?'forward':'check',durable(storageKey)||notes.length?'Return to draft':'Done',async()=>{
        if(sheetTools.some(t=>t.holdUploads()||t.finishDictation()))return;
        if(paste||durable(storageKey)){closeSheet();root.OrreryMobileConversation.closePreview();return;}
        if(!notes.length){closeSheet();return;}
        rev.disabled=true;sheetStatus.textContent='';
        const version=edits;
        const ok=await onSend?.([...notes],{agent,path,storageKey,unchanged:()=>rev.isConnected&&edits===version,onError:reason=>{sheetStatus.textContent=reason||'Could not prepare notes.';}});
        if(ok)closeSheet();else rev.disabled=false;
      });
      actions.append(rev);sh.append(headRow,list,sheetStatus,actions);bd.append(sh);
      bd.addEventListener('click',e=>{if(e.target===bd)closeSheet();});
      host.append(bd);sheetEl=bd;syncBack();
      for(const [id,draft] of drafts){
        const field=sheetFields.get(id);
        if(field&&draft.focused){
          field.ed.focus();
          field.ed.setSelectionRange(draft.start,draft.end);
        }
      }
    }

    function closeSheet(){
      if(!sheetEl)return;
      const previous=sheetEl;sheetEl=null;sheetFields.clear();
      for(const tools of sheetTools)tools.close();
      sheetTools=[];previous.remove();syncBack();
    }
    badge.onclick=()=>{if(popover.holdUploads())return;popover.close();openSheet();};

    function openForRange({range,heading,text,page}){
      const scope=getPageDocEl&&page?getPageDocEl(page):getDocEl?.();
      popover.open({kind:'text',heading,text,page,offsets:scope?locateRangeOffsets(scope,range):null,rect:range.getBoundingClientRect(),getRect:()=>range.getBoundingClientRect()});
    }
    function openForArea({box,heading,text,page,rect,imageVersion,visual}){
      popover.open({kind:'area',box,heading,text,page,rect,imageVersion,visual,getRect:()=>rect});
    }
    function dismissLayer(){if(sheetEl){closeSheet();return true;}if(popover.isOpen()){popover.close();return true;}return false;}
    function destroy(){inkLife.abort();popover.destroy();closeSheet();draft?.remove();badge.remove();warningEl.remove();for(const n of notes)for(const att of n.attachments||[])revokeUrl(att);syncBack();}
    paintMarks();
    function jump(id){
      const note=notes.find(n=>n.id===id);
      if(!note)return;
      onJump?.(note);
      if(note.ink?.shot){
        if(!ink){restoreShot=id;return;}
        if(inkOptions.button.getAttribute('aria-pressed')!=='true')inkOptions.button.click();
        ink.openShot(note.ink.shot);return;
      }
      if(note.ink)return;
      const tag=Array.from(host.querySelectorAll('[data-pin]')).find(el=>el.dataset.pin===id);
      tag?.scrollIntoView({block:'center'});
      popover.open({...note,editingId:id,rect:tag?.getBoundingClientRect()});
    }
    function identify(key){
      if(paste||!key||durable(storageKey))return;
      storageKey=key;batch=readDraft(key);
      const existing=batch.notes.filter(belongs);
      const local=notes;
      notes=existing.concat(local.filter(n=>!existing.some(old=>old.id===n.id)));
      if(local.length&&store())writeDraft(legacy,{notes:[]});
      syncBadge();paintMarks();
    }
    const openForSelection=({heading,text,rect,htmlScene,cellVersion,videoRange})=>{
      if(popover.isOpen()||sheetEl)return false;
      popover.open({kind:'text',heading,text,htmlScene,cellVersion,videoRange,selectionTitle:videoRange?heading:text,rect,getRect:()=>rect});
      return popover.isOpen();
    };
    return {dockVideo(controls,note){
      if(draft){
        draft.classList.add('icon-button');
        decorate(draft,'reply','Return to draft');
        head.insertBefore(draft,badge);
      }
      popover.dockVideo(controls,note);
    },penUnavailable,enablePaper,enableInk,inkPage,showInk,drawInk,identify,canResume:popover.canResume,openForRange,openForArea,openForHtml:openForSelection,openForSelection,checkCells,paintMarks,relocate,dismissLayer,destroy,jump,
      hasDraft:()=>popover.isOpen()||!!sheetEl||notes.length>0};
  }

  function expiredAttachment(draft){
    for(const [index,note] of [draft,...draft.notes].entries()){
      if(note.attachments?.some(a=>!a.uploaded||Date.now()-a.uploaded>=7*86400000))
        return (index?'Note '+index:'Overall')+': attachment may have expired. Remove or reattach it.';
    }
    return '';
  }
  async function discardInk(notes){
    const shared=notes.filter(n=>n.ink?.items?.some(a=>a.uid&&!a.foreign));
    if(!shared.length)return;
    try{
      await import('/view/visual/conversation_ink.js');
      root.OrreryInk.discard(shared,shared[0].agent);
    }catch{}
  }
  function renderCard({key,list,terminal,open,thumbnail,refresh,send}){
    const batch=readDraft(key);
    const {notes}=batch;
    if(!notes.length&&!batch.summary&&!batch.attachments?.length&&!batch.pending&&!batch.unreadable)return;
    const card=make('section','pin-card'),header=make('div','pin-head'),body=make('div','pin-body');
    card.setAttribute('aria-label','Comment draft');
    const error=make('div','doc-comment-status');error.setAttribute('role','status');
    const report=(msg,withoutImages)=>{
      error.textContent=msg;
      if(typeof withoutImages!=='function')return;
      const b=make('button','doc-comment-act','Send comments and positions without images');
      b.type='button';
      b.onclick=async()=>{
        if(b.disabled)return;
        if(!current())return report('Draft changed. Check again.');
        b.disabled=true;
        try{await withoutImages();}finally{b.disabled=false;}
      };
      error.append(b);
    };
    const current=()=>card.isConnected&&key===terminal.pinKey()&&readDraft(key).version===batch.version;
    const save=()=>{
      if(!card.isConnected||key!==terminal.pinKey()||!writeDraft(key,batch)){report(warning);return false;}
      report('');return true;
    };
    const trash=btn('pin-icon','trash','Discard draft',()=>{
      if(!current()||!root.confirm('Discard this draft and all its pins?'))return;
      if(writeDraft(key,{version:batch.version,notes:[]})){
        discardInk(notes);refresh();
      }else report(warning);
    });
    const fold=btn('pin-icon','chevron-up','Collapse draft',()=>{
      batch.collapsed=!batch.collapsed;
      if(!save()){batch.collapsed=!batch.collapsed;return;}
      toggle();
      root.document.querySelector('.reader-input-bar')?.refreshPrimary?.();
      if(!body.hidden)for(const field of body.querySelectorAll('textarea'))grow(field);
    });
    const title=make('strong','','Draft');
    function toggle(){
      body.hidden=!!batch.collapsed;
      title.textContent=(batch.pending?'Unconfirmed':'Draft')+' · '+notes.length;
      if(body.hidden&&!batch.pending)title.append(make('small','','Not attached'));
      card.classList.toggle('is-folded',body.hidden);
      decorate(fold,body.hidden?'chevron':'chevron-up',body.hidden?'Expand draft':'Collapse draft');
      fold.setAttribute('aria-expanded',String(!body.hidden));
    }
    toggle();header.append(title,trash,fold);card.append(header,body,error);list.append(card);
    if(batch.unreadable||unsaved.has(key))report(warning);
    if(batch.pending){
      if(batch.summary)body.append(make('p','',batch.summary));
      notes.forEach((n,i)=>body.append(make('p','',(i+1)+'. '+n.path+' · '+(n.comment||humanQuote(n)))));
      const canCheck=terminal.canCheckPins(batch.pending);
      if(canCheck)void terminal.checkPins(key,batch.pending,report,true);
      report(canCheck?'Delivery unconfirmed. Check the receipt before sending again.':'Check the terminal before restoring this draft.');
      const action=canCheck?'Check receipt':'Restore draft';
      const check=btn(canCheck?'pin-check':'pin-check pin-restore',null,action,()=>{
        if(!current())return;
        if(canCheck)return terminal.checkPins(key,batch.pending,report);
        if(root.confirm('Checked the terminal? Restoring a delivered draft could lead to a duplicate send.'))
          terminal.restorePins(key,batch.pending);
      });
      check.textContent=action;body.append(check);return card;
    }
    function grow(field){field.style.height='auto';field.style.height=Math.min(138,field.scrollHeight+2)+'px';}
    if(notes.length){
      const first=notes[0],mini=btn('pin-mini',null,'Open first pin',()=>{if(current())open(first);});
      mini.append(make('span','pin-file',first.path.split('/').pop()));
      header.insertBefore(mini,trash);
    }
    const groups=new Map();
    notes.forEach((note,index)=>{
      const number=index+1;
      const groupKey=JSON.stringify([note.storagePath,note.imageVersion]);
      let group=groups.get(groupKey);
      const jump=()=>{if(current())open(note);};
      const t=note.visual?.seconds;
      const hint=Number.isFinite(t)?Math.floor(t/60)+':'+String(Math.floor(t%60)).padStart(2,'0'):note.ink?.media?'Page '+note.page:'';
      if(!group||note.visual||note.videoRange||note.ink||group.ink){
        const row=make('div','pin-group'),items=make('div','pin-items');
        const preview=btn('pin-preview',null,note.ink?hint||'Open '+note.path:note.visual?note.heading:'Open '+note.path,jump);
        const label=btn('pin-file',null,'Open '+note.path,jump);
        label.textContent=note.path.split('/').pop();
        if(!group)body.append(label);
        if(note.visual){
          if(note.ink&&note.visual.mesh)preview.classList.add('mesh-mini');
          row.append(preview);root.OrreryMobileVisual.thumbnail(preview,note);
        }else if(note.imageVersion||note.ink?.shot){
          row.append(preview);thumbnail(preview,note);
        }else row.classList.add('text-only');
        row.append(items);body.append(row);
        group={items,preview,ink:!!note.ink};groups.set(groupKey,group);
      }
      if(!note.ink&&note.imageVersion&&note.box){
        const [x,y,x1,y1]=note.box,box=make('span','pin-box');
        Object.assign(box.style,{left:x/100+'%',top:y/100+'%',width:(x1-x)/100+'%',height:(y1-y)/100+'%'});
        box.append(make('span','',number));group.preview.append(box);
      }
      const row=make('div','pin-line'),badge=btn('pin-number',null,'Open note '+number,jump);
      badge.append(make('span','doc-comment-num',number));
      const field=make('textarea','pin-text');field.rows=1;
      field.placeholder=note.ink?[hint,...note.ink.items.filter(a=>a.point&&a.note.trim()).map((a,i)=>'#'+(i+1)+' '+a.note)].filter(Boolean).join(' · '):humanHeading(note);
      field.setAttribute('aria-label','Note '+number);field.value=note.comment||'';
      field.oninput=()=>{note.comment=field.value;grow(field);save();};
      const remove=btn('pin-remove','trash','Remove note '+number,()=>{
        notes.splice(notes.indexOf(note),1);
        if(save()){discardInk([note]);refresh();}
      });
      row.append(badge,field,remove);group.items.append(row);
      if(note.attachments?.length){
        const chips=make('div','doc-comment-att-row');group.items.append(chips);
        renderAttChips(chips,note.attachments,i=>{note.attachments.splice(i,1);if(save())refresh();});
      }
    });
    card.hidden=!notes.length&&!batch.unreadable; // Only legacy composer data remains.
    card.draft=batch;
    card.takeLegacy=()=>{
      const {summary='',attachments=[]}=batch;
      if(!summary&&!attachments.length)return;
      delete batch.summary;delete batch.attachments;
      if(!save()){Object.assign(batch,{summary,attachments});card.hidden=false;return;}
      if(!notes.length)card.remove();
      return {summary,attachments};
    };
    card.sendPins=async(mode=null)=>{
      if(!current())return report('Draft changed. Reopen the conversation.');
      report('Preparing…');
      try{await send(batch,report,mode);}finally{if(error.textContent==='Preparing…')report('');}
    };
    if(!body.hidden)for(const field of body.querySelectorAll('textarea'))grow(field);
    return card;
  }

  function hasUnsentDraft(){
    const pop=root.document?.querySelector?.('.doc-comment-popover:not([hidden])');
    return unsaved.size>0||Boolean(pop&&(pop.querySelector('.doc-comment-input')?.value?.trim()||pop.querySelector('.doc-comment-att')));
  }

  root.OrreryMobileDocComments=Object.freeze({createSession,bindRegionDraw,renderCard,expiredAttachment,readDraft,writeDraft,removeStoredIds,hasUnsentDraft,hasUnsavedPins:key=>!!unsaved.get(key)?.notes.length,humanHeading,humanQuote});
})(typeof window==='undefined'?globalThis:window);
