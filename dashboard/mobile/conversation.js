/**
 * @author: @kokonutui
 * @description: AI Loading State
 * @version: 2.0.0
 * @date: 2026-10-14
 * @license: MIT
 * @website: https://kokonutui.com
 * @github: https://github.com/kokonut-labs/kokonutui
 *
 * ORRERY: bounded recorded operations, vanilla DOM, no tool execution.
 */
/*
MIT License

Copyright (c) 2025 kokonutUI

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
*/
(function(root){
  'use strict';
  const time=value=>typeof value==='number'&&Number.isFinite(value)?value:
    typeof value==='string'&&value?Date.parse(value):NaN;
  const key=value=>typeof value==='string'&&/^[a-f0-9]{32}$/.test(value);
  const text=value=>typeof value==='string'?value:'';
  function duration(seconds){
    seconds=Math.max(0,Math.floor(seconds));
    const h=Math.floor(seconds/3600),m=Math.floor(seconds%3600/60),s=seconds%60;
    return (h?h+'h ':'')+(m||h?m+'m ':'')+(m||h?String(s).padStart(2,'0'):s)+'s';
  }
  function elapsed(value){
    if(typeof value!=='string')return null;
    const match=/^\s*(?:(\d+)h\s*)?(?:(\d+)m\s*)?(?:(\d+)s)?\s*$/.exec(value);
    return match&&match.slice(1).some(Boolean)?Number(match[1]||0)*3600+Number(match[2]||0)*60+Number(match[3]||0):null;
  }
  const doingWork=context=>context?.running===true&&context.act_state==='work';
  function collect(events,provider,{working=false,native=true,activeCalls=new Set()}={}){
    const recorded=native&&['dsh','Hermes','Antigravity'].includes(provider);
    const paired=provider==='Claude'||recorded;
    const enabled=recorded||native&&['Claude','Codex'].includes(provider)&&events.some(e=>e.step||e.step_turn||e.step_boundary);
    const pending=new Set();
    if(!enabled&&!working)return {groups:[],consumed:new Set(),pending};
    const groups=[],consumed=new Set(),calls=new Map(),results=new Map(),completions=new Map();
    const codexCalls=new Map(),recordOrder=new Map();
    let current=null,segment='partial',turn=null;
    let tail=[];
    function cut(event){
      if(current)current.closed=true;
      current=null;segment='after:'+event.id;
    }
    function startTurn(event,id,started){
      cut(event);segment='turn:'+event.id;turn={id,started,groups:[]};
    }
    function active(){
      if(!current){
        current={id:segment,steps:new Map(),started:NaN,ended:NaN,duration:null,
          closed:false,anchor:null,orphans:0,eventIds:new Set()};
        groups.push(current);turn?.groups.push(current);
      }
      return current;
    }
    for(const [index,event] of events.entries()){
      recordOrder.set(event.id,index);
      const separator=event.step_boundary||event.kind==='text'||event.kind==='mail'||event.mail?.length;
      const boundary=event.step_turn;
      if(working){
        if(!separator&&!boundary&&event.kind==='tool')tail.push(event);
        else tail=[];
      }
      if(!enabled)continue;
      if(provider==='Codex'&&boundary&&key(boundary.id)){
        consumed.add(event.id);
        if(boundary.phase==='start'){
          startTurn(event,boundary.id,boundary.started??event.ts);
        }else if(!turn||turn.id===boundary.id){
          // Native elapsed time describes the whole turn.
          if(turn?.groups.length===1){
            const [only]=turn.groups;
            only.started=time(boundary.started??turn.started);
            only.ended=time(boundary.ended??event.ts);
            if(typeof boundary.duration==='number')only.duration=boundary.duration/1000;
          }
          cut(event);turn=null;
        }
        continue;
      }
      if(provider==='Codex'&&event.step_wrapper===true)consumed.add(event.id);
      const step=event.step;
      if(provider==='Codex'&&event.kind==='tool'&&key(event.tool_call_id)&&!step&&!event.step_wrapper)
        codexCalls.set(event.tool_call_id,event);
      if(step&&key(step.id)){
        if(step.phase==='call'&&paired){
          const owner=active();owner.anchor??=event.id;
          calls.set(step.id,{step,event,owner});
        }else if(step.phase==='result'&&paired){
          consumed.add(event.id);
          results.set(step.id,{step,event,owner:calls.has(step.id)?null:active()});
        }else if(step.phase==='complete'&&provider==='Codex'){
          consumed.add(event.id);
          const request=codexCalls.get(event.tool_call_id||step.id);
          if(request)consumed.add(request.id);
          const id=key(step.turn)?step.turn:turn?.id;
          const completionKey=(id||'')+':'+step.id;
          let completion=completions.get(completionKey);
          if(!completion){
            if(id&&turn?.id!==id)startTurn(request||event,id);
            const owner=active();owner.anchor??=request?.id||event.id;
            completion={owner,eventId:request?.id||event.id,stepId:request?'record:'+request.id:step.id};
            completions.set(completionKey,completion);
          }
          completion.owner.steps.set(completion.stepId,{...step,id:completion.stepId,eventId:completion.eventId});
        }else if(recorded&&step.phase==='complete'){
          const owner=active(),id='record:'+event.id;owner.anchor??=event.id;
          owner.steps.set(id,{...step,id,eventId:event.id});
          consumed.add(event.id);
        }
      }else if(recorded&&event.kind==='tool'&&!event.step_boundary&&!event.step_wrapper){
        const owner=active(),id='record:'+event.id;owner.anchor??=event.id;
        owner.steps.set(id,{id,tool:event.text,status:'observed',started:event.ts,eventId:event.id});
        consumed.add(event.id);
      }else if(recorded&&(event.kind==='tool_result'||event.step_wrapper===true)){
        // An unlinked result has no operation identity or reliable verdict.
        consumed.add(event.id);
      }
      // A tool can also emit a visible Mail card. Assign the step first.
      if(separator)cut(event);
    }
    for(const [id,call] of calls){
      const result=results.get(id);
      if(result){
        consumed.add(call.event.id);
        call.owner.steps.set(id,{...call.step,...result.step,phase:'complete',
          eventId:call.event.id,resultId:result.event.id});
      }else if(recorded||working&&call.owner===current||activeCalls.has(id)){
        // Keep an already displayed request in its original run when an idle
        // observation arrives before the matching result.
        if(!recorded||call.owner===current)pending.add(id);
        consumed.add(call.event.id);
        call.owner.steps.set(id,{...call.step,status:working&&(!recorded||call.owner===current)?'running':'observed',eventId:call.event.id});
      }
    }
    for(const [id,result] of results)if(!calls.has(id)){
      result.owner.orphans++;result.owner.anchor??=result.event.id;result.owner.eventIds.add(result.event.id);
    }
    if(working){
      for(const event of tail){
        if(consumed.has(event.id)||event.step?.phase==='call')continue;
        const owner=active(),id='record:'+event.id;
        consumed.add(event.id);owner.anchor??=event.id;
        owner.steps.set(id,{id,tool:event.text,status:'observed',started:event.ts,eventId:event.id});
      }
    }
    if(enabled&&!current&&(provider==='Claude'||turn))active();
    for(const g of groups){
      g.steps=[...g.steps.values()].sort((a,b)=>recordOrder.get(a.eventId)-recordOrder.get(b.eventId));
      for(const step of g.steps){g.eventIds.add(step.eventId);if(step.resultId)g.eventIds.add(step.resultId);}
      const starts=g.steps.map(s=>time(s.started)).filter(Number.isFinite);
      const ends=g.steps.map(s=>time(s.ended)).filter(Number.isFinite);
      if(!Number.isFinite(g.started)&&starts.length)g.started=Math.min(...starts);
      if(!Number.isFinite(g.ended)&&ends.length)g.ended=Math.max(...ends);
      if(g.duration===null&&Number.isFinite(g.started)&&Number.isFinite(g.ended)&&g.ended>=g.started)
        g.duration=(g.ended-g.started)/1000;
    }
    return {groups,consumed,pending};
  }

  function mount({host,mutate=fn=>fn(),onFocusLost=()=>{},loadDetail,previewImage}){
    const cards=new Map();let model={groups:[],consumed:new Set()},current={},visible=false,timer=0,serial=0,workingModel=false;
    const make=(tag,cls,value)=>{const node=root.document.createElement(tag);node.className=cls;if(value!==undefined)node.textContent=value;return node;};
    function changed(node,value){if(node.textContent!==value)node.textContent=value;}
    function glyph(cls,path){
      const node=make('span',cls);node.setAttribute('aria-hidden','true');
      const svg=root.document.createElementNS('http://www.w3.org/2000/svg','svg');svg.setAttribute('viewBox','0 0 16 16');
      const shape=root.document.createElementNS('http://www.w3.org/2000/svg','path');shape.setAttribute('d',path);
      svg.append(shape);node.append(svg);return node;
    }
    function icon(status){
      const node=make('span','conversation-step-icon '+status);node.setAttribute('aria-hidden','true');
      const svg=root.document.createElementNS('http://www.w3.org/2000/svg','svg');svg.setAttribute('viewBox','0 0 16 16');
      const open=status==='observed'||status==='running';
      const shape=root.document.createElementNS('http://www.w3.org/2000/svg',open?'circle':'path');
      if(open){for(const [k,v] of Object.entries({cx:8,cy:8,r:4.5}))shape.setAttribute(k,v);}
      else{shape.setAttribute('d',status==='failed'?'M4.5 4.5 11.5 11.5M11.5 4.5 4.5 11.5':'M3.5 8.5 6.5 11.5 12.5 4.5');
        if(status==='done'){shape.setAttribute('class','conversation-step-check');shape.setAttribute('pathLength','1');}}
      svg.append(shape);node.append(svg);
      return node;
    }
    function setOpen(card,open){
      if(!open&&card.body.contains(root.document.activeElement))card.button.focus({preventScroll:true});
      if(!open)for(const record of card.rows.values())closeDetail(record);
      card.open=open;card.node.classList.toggle('is-open',open);card.button.setAttribute('aria-expanded',String(open));
      card.body.inert=!open;
    }
    function create(id){
      const node=make('section','conversation-steps');node.dataset.stepsGroup=id;node.setAttribute('aria-label','Agent steps');
      const button=make('button','conversation-steps-toggle');button.type='button';
      const symbol=glyph('conversation-steps-symbol','M5 4h8M5 8h8M5 12h8M2.5 4h.01m-.01 4h.01m-.01 4h.01');
      const heading=make('span','conversation-steps-heading'),clock=make('span','conversation-steps-time');
      const summary=make('span','conversation-steps-summary'),count=make('span','conversation-steps-count');
      summary.append(count,clock);button.append(symbol,heading,summary,glyph('conversation-steps-chevron','m4 6 4 4 4-4'));
      const body=make('div','conversation-steps-expansion'),inner=make('div','conversation-steps-inner');
      body.id='conversation-steps-'+(++serial)+'-'+Math.random().toString(36).slice(2);button.setAttribute('aria-controls',body.id);
      const list=make('ol','conversation-steps-list');
      const notice=make('p','conversation-steps-notice','Load earlier to see the matching tool requests.');notice.hidden=true;
      inner.append(list,notice);body.append(inner);node.append(button,body);
      const card={node,button,heading,clock,count,body,list,notice,rows:new Map(),open:false,working:false,waiting:false,
        clockValue:null,clockAt:0,lastWork:null,lastInput:null};
      button.addEventListener('click',()=>mutate(()=>setOpen(card,!card.open),button));
      setOpen(card,false);return card;
    }
    function createRow(animate){
      const node=make('li','conversation-step'+(animate?' is-new':''));
      const copy=make('div','conversation-step-copy'),top=make('div','conversation-step-top');
      const tool=make('span','conversation-step-tool'),outcome=make('span','conversation-step-outcome');
      const clock=make('span','conversation-step-duration'),detail=make('div','conversation-step-target');
      const toggle=make('button','conversation-step-detail-toggle conversation-step-diff-toggle');
      const panel=make('div','conversation-step-detail conversation-step-diff');
      const added=make('span','conversation-diff-added'),removed=make('span','conversation-diff-removed');
      const disclosure=glyph('conversation-step-command-chevron','m4 6 4 4 4-4');
      const exit=make('span','conversation-step-exit');exit.hidden=disclosure.hidden=true;
      toggle.type='button';toggle.hidden=panel.hidden=true;
      panel.id='conversation-step-detail-'+(++serial)+'-'+Math.random().toString(36).slice(2);
      toggle.setAttribute('aria-controls',panel.id);toggle.setAttribute('aria-expanded','false');
      toggle.append(added,removed,disclosure);
      const imageButton=make('button','conversation-step-image');imageButton.type='button';imageButton.hidden=true;
      top.append(tool,toggle,outcome,clock,exit);copy.append(top,detail,panel);node.append(copy,imageButton);
      const record={node,top,tool,outcome,clock,exit,detail,toggle,panel,added,removed,disclosure,
        kind:'',ref:null,imageButton,image:null,request:null,
        icon:null,status:'',fingerprint:''};
      toggle.addEventListener('click',()=>mutate(()=>toggleDetail(record),toggle));
      node.addEventListener('click',event=>{
        if(record.ref&&!event.target.closest('button,a,.conversation-step-detail'))
          mutate(()=>toggleDetail(record),toggle);
      });
      imageButton.addEventListener('click',()=>{if(record.image)previewImage(record.image);});
      return record;
    }
    function closeDetail(record){
      if(record.panel.hidden)return;
      if(record.panel.contains(root.document.activeElement)&&record.toggle.isConnected)
        record.toggle.focus({preventScroll:true});
      record.request?.abort();record.request=null;
      record.panel.hidden=true;record.panel.replaceChildren();
      record.toggle.setAttribute('aria-expanded','false');
    }
    function showMore(panel,content,count,expand){
      const more=make('button','conversation-step-detail-more','Show '+count+' more lines');
      more.type='button';
      more.addEventListener('click',()=>{expand();panel.tabIndex=-1;panel.focus({preventScroll:true});});
      content.append(more);
      return more;
    }
    function revealDetail(panel,content){
      if(root.OrreryDemo?.on)root.OrreryDemo.maskContent?.(content);
      panel.replaceChildren(content);
    }
    function diffContent(panel,diff,stepPath){
      const total=diff.hunks.reduce((count,hunk)=>count+hunk.lines.length,0);
      const initialLines=8;
      function paintDiff(limit){
        const content=make('div','conversation-step-diff-content');
        const path=diff.path===stepPath?'':diff.path;
        if(diff.new_file||path){
          const caption=make('div','conversation-step-diff-caption',diff.new_file?'New file':path);
          if(diff.new_file&&path)caption.append(make('span','conversation-step-diff-path',' · '+path));
          content.append(caption);
        }
        let remaining=limit;
        for(const hunk of diff.hunks){
          if(remaining<=0)break;
          const group=make('div','conversation-step-diff-hunk');
          if(hunk.header&&(!diff.new_file||diff.hunks.length>1))
            group.append(make('div','conversation-step-diff-header',hunk.header));
          for(const line of hunk.lines.slice(0,remaining)){
            const row=make('div','conversation-step-diff-line');
            row.dataset.op=line.op;
            row.append(make('span','conversation-step-diff-mark',line.op==='-'?'−':line.op),
              make('span','conversation-step-diff-text',line.text));
            group.append(row);remaining--;
          }
          content.append(group);
        }
        if(diff.truncated)content.append(make('p','conversation-step-diff-note','Too long to show here'));
        else if(total>limit)showMore(panel,content,total-limit,()=>paintDiff(total)).classList.add('conversation-step-diff-more');
        revealDetail(panel,content);
      }
      paintDiff(initialLines);
    }
    function commandContent(panel,value){
      const tool=value.kind==='tool';
      const lines=value.output?value.output.replace(/\n$/,'').split('\n'):[];
      function paintCommand(limit){
        const content=make('div','conversation-step-command-content');
        content.append(make('pre','conversation-step-command-code',tool?'Input\n'+value.input:'$ '+value.command));
        if(lines.length)content.append(make('pre','conversation-step-command-output',
          (tool?'Output\n':'')+lines.slice(0,limit).join('\n')));
        else if(!value.truncated)
          content.append(make('p','conversation-step-detail-note',
            value.output===null||value.output_recorded===false?'Output not recorded':'No output'));
        if(lines.length>limit)showMore(panel,content,lines.length-limit,()=>paintCommand(lines.length));
        if(value.truncated)content.append(make('p','conversation-step-detail-note','Too long to show here'));
        revealDetail(panel,content);
      }
      paintCommand(8);
    }
    async function toggleDetail(record){
      if(!record.panel.hidden){closeDetail(record);return;}
      if(!record.ref)return;
      const request=new AbortController();record.request=request;
      const {panel,toggle,kind}=record;
      const command=kind==='detail';
      const tool=record.detailKind==='tool';
      panel.hidden=false;toggle.setAttribute('aria-expanded','true');
      const notice=make('p',command?'conversation-step-detail-note':'conversation-step-diff-note',
        'Loading details…');
      notice.setAttribute('role','status');panel.append(notice);
      try{
        const value=await loadDetail(kind,record.ref,request.signal);
        if(record.request===request){
          if(command)commandContent(panel,value);else diffContent(panel,value,record.detailText);
        }
      }catch(error){
        if(record.request===request)notice.textContent=error.message||
          (tool?'Details unavailable':command?'Command unavailable':'Diff unavailable');
      }finally{
        if(record.request===request)record.request=null;
      }
    }
    function detailControl(record,step){
      const stat=step.diff_stat;
      const diff=loadDetail&&step.status==='done'&&key(step.diff_ref)&&stat&&typeof stat.new_file==='boolean'&&
        Number.isSafeInteger(stat.added)&&stat.added>=0&&Number.isSafeInteger(stat.removed)&&stat.removed>=0;
      const fallbackKind=['command','tool'].includes(step.detail_kind)?step.detail_kind:
        ['Bash','Shell'].includes(step.tool)?'command':null;
      const detailKind=!diff&&loadDetail&&key(step.detail_ref)?fallbackKind:null;
      const command=Boolean(detailKind);
      const nextKind=diff?'diff':command?'detail':'';
      const nextRef=diff?step.diff_ref:command?step.detail_ref:null;
      if(nextRef!==record.ref||nextKind!==record.kind||detailKind!==record.detailKind){
        closeDetail(record);record.ref=nextRef;record.kind=nextKind;record.detailKind=detailKind;record.toggle.hidden=!nextRef;
        if(nextRef)record.toggle.prepend(record.tool);else record.top.prepend(record.tool);
      }
      record.toggle.classList.toggle('conversation-step-diff-toggle',!command);
      record.panel.classList.toggle('conversation-step-diff',!command);
      record.toggle.classList.toggle('conversation-step-command-toggle',command);
      if(command)record.toggle.setAttribute('aria-label',step.tool+(detailKind==='tool'?' tool details':' command and output'));
      else record.toggle.removeAttribute('aria-label');
      record.disclosure.hidden=!command;
      record.added.hidden=!diff;
      record.removed.hidden=!diff||stat.new_file;
      if(!diff)return;
      changed(record.added,'+'+stat.added);
      changed(record.removed,stat.new_file?'':'−'+stat.removed);
    }
    function updateRow(record,step){
      const exit=Number.isSafeInteger(step.exit_code)&&step.exit_code!==0?step.exit_code:null;
      const status=exit!==null?'failed':['done','failed','running'].includes(step.status)?step.status:'observed';
      if(status!==record.status){
        const symbol=icon(status);
        if(record.icon)record.icon.replaceWith(symbol);else record.node.prepend(symbol);
        record.icon=symbol;record.status=status;
      }
      changed(record.tool,text(step.tool).split('__').at(-1));
      changed(record.outcome,status==='failed'?(exit===null?'Failed':''):
        step.image_unavailable===true?'Image unavailable':status==='running'?'Running…':status==='observed'?'Observed':'');
      record.exit.hidden=exit===null;changed(record.exit,exit===null?'':'exit '+exit);
      const start=time(step.started),end=time(step.ended);
      changed(record.clock,Number.isFinite(start)&&Number.isFinite(end)&&end>=start?duration((end-start)/1000):'');
      record.detailText=text(step.detail);
      changed(record.detail,record.detailText);record.detail.hidden=!step.detail;
      const image=step.image;
      record.image=previewImage&&step.phase==='complete'&&['done','observed'].includes(status)
        &&image?.kind==='image'&&key(image.ref)&&text(image.label)?image:null;
      record.imageButton.hidden=!record.image;
      record.node.classList.toggle('has-step-image',Boolean(record.image));
      if(record.image)record.imageButton.setAttribute('aria-label','Preview '+image.label);
      detailControl(record,step);
    }
    function title(card,value,working){
      if(card.title===value&&card.wave===working)return;
      card.title=value;card.wave=working;card.heading.replaceChildren();
      if(working){
        Array.from('Working…').forEach((char,index)=>{
          const span=make('span','conversation-steps-letter',char);span.style.animationDelay=(index*.05)+'s';card.heading.append(span);
        });
      }else card.heading.textContent=value;
    }
    function paint(){
      const last=model.groups.at(-1);let ticking=false;
      for(const g of model.groups){
        const card=cards.get(g.id);if(!card)continue;
        const working=g===last&&!g.closed&&current.running===true&&current.act_state==='work';
        const waiting=g===last&&!g.closed&&current.running===true&&['ask','question'].includes(current.act_state);
        const seconds=elapsed(current.work_disp);
        if(working){
          if(card.lastInput!==current.work_disp||!card.working){
            card.clockValue=seconds;card.clockAt=Date.now();card.lastInput=current.work_disp;
          }
          card.lastWork=card.clockValue===null?null:card.clockValue+(Date.now()-card.clockAt)/1000;
        }
        const was=card.working||card.waiting,now=working||waiting;
        if(was&&!now&&card.open)setOpen(card,false);
        card.working=working;card.waiting=waiting;
        const compacting=working&&current.reader_phase==='compacting';
        const finished=g.closed?(g.duration??card.lastWork):(card.lastWork??g.duration);
        const status=working&&!compacting?'Working…':waiting?'Waiting for you':'';
        const unit=now?'step':'tool call';
        const count=g.steps.length+' '+unit+(g.steps.length===1?'':'s');
        const secondsShown=working?(compacting?null:card.lastWork):finished;
        const clock=secondsShown===null?'':', '+duration(secondsShown);
        title(card,status,working&&!compacting);card.heading.hidden=!status;
        changed(card.count,count);changed(card.clock,clock);
        const label=(status?status+' ':'')+count+clock;
        if(card.button.title!==label){card.button.title=label;card.button.setAttribute('aria-label',label);}
        card.node.classList.toggle('is-paused',!visible);
        card.node.hidden=!g.steps.length&&!g.orphans&&(!now||compacting);
        ticking=ticking||working&&visible;
      }
      if(ticking&&!timer)timer=root.setInterval(paint,500);
      if(!ticking&&timer){root.clearInterval(timer);timer=0;}
    }
    function sync({events,provider,mode,rows,context,isVisible}){
      current=context||{};visible=isVisible;
      workingModel=doingWork(current);
      model=collect(events,provider,{working:workingModel,native:mode!=='fresh_tail'&&(mode!=='snapshot'||provider==='Hermes'),activeCalls:model.pending});
      const wanted=new Set(model.groups.map(g=>g.id)),byId=new Map(rows.map(r=>[r.dataset.id,r]));
      // An earlier page can show where a run really began, which renames its
      // group. Keep the card, and what the person opened in it.
      for(const g of model.groups)if(!cards.has(g.id)){
        const kept=[...cards].find(([id,card])=>!wanted.has(id)&&[...g.eventIds].some(id=>card.eventIds.has(id)));
        if(kept){cards.delete(kept[0]);cards.set(g.id,kept[1]);kept[1].node.dataset.stepsGroup=g.id;}
      }
      for(const [id,card] of cards)if(!wanted.has(id)){
        if(card.node.contains(root.document.activeElement))onFocusLost();
        for(const record of card.rows.values())closeDetail(record);
        card.node.remove();cards.delete(id);
      }
      for(const g of model.groups){
        const existed=cards.has(g.id),card=cards.get(g.id)||create(g.id);cards.set(g.id,card);card.eventIds=g.eventIds;
        const ids=new Set(g.steps.map(s=>s.id));
        for(const [id,record] of card.rows)if(!ids.has(id)){
          if(record.node.contains(root.document.activeElement))card.button.focus({preventScroll:true});
          closeDetail(record);record.node.remove();card.rows.delete(id);
        }
        for(const [index,step] of g.steps.entries()){
          const fingerprint=JSON.stringify(step),record=card.rows.get(step.id)||createRow(existed);
          if(record.fingerprint!==fingerprint){updateRow(record,step);record.fingerprint=fingerprint;}
          card.rows.set(step.id,record);
          const node=record.node;
          if(card.list.children[index]!==node)card.list.insertBefore(node,card.list.children[index]||null);
        }
        card.notice.hidden=!g.orphans;
        const anchor=byId.get(g.anchor);
        if(anchor){if(card.node.nextSibling!==anchor)anchor.before(card.node);}
        else if(card.node.parentElement!==host)host.append(card.node);
      }
      paint();return model.consumed;
    }
    function closeDetails(){for(const card of cards.values())for(const record of card.rows.values())closeDetail(record);}
    return Object.freeze({sync,closeDetails,needsSync:context=>workingModel!==doingWork(context),
      activity(context,isVisible){current=context||{};visible=isVisible;paint();return [...cards.values()].some(c=>!c.node.hidden&&(c.working||c.waiting));},
      reset(){closeDetails();if(timer)root.clearInterval(timer);timer=0;for(const card of cards.values())card.node.remove();cards.clear();model={groups:[],consumed:new Set()};workingModel=false;},
    });
  }
  const api={collect,duration,elapsed,mount};
  root.OrreryMobileSteps=Object.freeze(api);
  if(typeof module!=='undefined')module.exports=api;
})(typeof window==='undefined'?globalThis:window);

/* Opt-in, read-only conversation history. File previews show plain text,
   inert Markdown from the bundled renderer, or a PNG the relay checked.
   Save downloads the previewed content, including local Markdown source edits,
   through one object URL revoked on close. Nothing is kept in storage or URLs; unmount clears the
   DOM, the preview, requests, timers and pending rows. */
(()=>{'use strict';
const make=(t,c,txt)=>{const e=document.createElement(t);if(c)e.className=c;if(txt!==undefined)e.textContent=txt;return e;};
const MAX_BYTES=768*1024,MAX_KEPT=200,POLL=5000;
const MAX_PREVIEW_BYTES=6*1024*1024,MAX_SIDE=8192,MAX_PIXELS=8000000,REF=/^[a-f0-9]{32}$/;
// Repeating a capture group per quartet can exhaust the regexp stack on large PNGs.
const BASE64=/^[A-Za-z0-9+/]+={0,2}$/;
let capability=null,gen=0,timer=0,name='',baseName='',relayPrefix='',machineSlug='',root=null,list=null,status=null,olderButton=null,retryButton=null;
/* Longer than the relay's 15-second wait for cockpit, so its own answer arrives first. */
const WAIT=20000;
/* Poll and Show older each own a controller, so neither aborts the other. */
const controllers={poll:null,older:null,preview:null};
let panel=null,saveUrl='',previewFocus=null,previewRequest=null,previewRetry=false,documentReading=null,documentQuoting=null;
let events=[],seen=new Set(),older=null,pending=[],failures=0,olderLoad=null,following=true,savedTop=0;
const pendingRows=new WeakMap(),matchedSends=new Set();
const eventRows=new Map(),shownBoxes=new Map(),renderedFiles=new Map();
const replyMotion=()=>window.OrreryReaderReplyMotion;
let lastRecordPoll=null;
let recordVersion=0,recordConfirmed=false,replySelection=null;
let latestPage=[];
let spoken=null;  // The prompt whose replies are being read aloud.
const referenceCards=new WeakMap();
const referenceClock=new Intl.DateTimeFormat('en-GB',{hour:'2-digit',minute:'2-digit',hourCycle:'h23'});
const missingReference='The quoted message is not in the loaded part of this conversation.';
let referenceSerial=0,referenceJump=null,referenceFlash=null,referenceTimer=0;
function dismissReferenceSelection(){replySelection?.remove();replySelection=null;}
function selectionInRecord(){const selection=window.getSelection?.();return !!(selection?.toString()&&list?.contains(selection.anchorNode));}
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
 return {running,act_state:a?.state,work_disp:a?.workDisplay,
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
 agent_unavailable:'This agent is not in the current record list.',
 provider_unavailable:'History is not available for this kind of agent.',
 dashboard_upgrade_required:'Update Telemetry to read this agent’s history.',
 claude_next_phase:'History is not available for this agent yet.',
 invalid_binding:'The record could not be verified.',
 history_unreadable:'The record could not be read.',
 record_too_large:'The latest record is too large to show.',
 page_expired:'Older page expired. Showing the latest page.',
 history_slow:'Taking longer than usual: the computer is busy. Retrying, or tap Retry.',
 older_slow:'Older messages are taking longer than usual. Tap Show older again.',
 omitted:'Some messages are omitted here: too long to show or not loadable.',
 kept_limit:'Showing the latest 200 messages. Older messages are not loaded.',
};
const previewMessages={
 preview_expired:'This preview link expired. Reopen the conversation and tap the file again.',
 preview_too_large:'Too large to preview on the phone. Open it on the computer.',
 preview_type_denied:'This kind of file cannot be previewed.',
 preview_not_text:'This kind of file cannot be previewed.',
 preview_text_too_large:'Too large to preview on the phone. Open it on the computer.',
 preview_not_found:'This file is no longer there.',
 preview_path_denied:'Not previewable: outside the agent’s folders.',
 preview_permission_denied:'OS permissions do not allow reading this file.',
 preview_changed:'The file changed while it was read. Tap again.',
 history_slow:'Taking longer than usual: the computer is busy. Tap the file again.',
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
  const v=r.ok?await r.json():null;const ok=!!(v&&v.enabled===true);
  if(!prefix)capability=ok;
  return ok;
 }catch(_){if(!prefix)capability=false;return false;}
}
async function request(token,slot){
 controllers[slot]?.abort();const c=new AbortController();controllers[slot]=c;let late=false;const t=setTimeout(()=>{late=true;c.abort();},WAIT);
 try{
  const r=await fetch(relayPrefix+'/view/conversation?name='+encodeURIComponent(baseName)+(token?'&page='+token:''),
   {credentials:'same-origin',cache:'no-store',referrerPolicy:'no-referrer',signal:c.signal});
  const raw=await r.text();if(new TextEncoder().encode(raw).length>MAX_BYTES)throw Error('unavailable');
  const v=JSON.parse(raw);if(r.status===410)return {ok:false,error:'page_expired'};
  if(relayPrefix&&r.status===404&&v?.error==='not_found'){
   try{
    const hr=await fetch(relayPrefix+'/view/history',{credentials:'same-origin',cache:'no-store',referrerPolicy:'no-referrer',signal:c.signal});
    const hv=hr.ok?await hr.json():null;
    if(hv&&hv.enabled===false)return {ok:false,error:'remote_history_disabled'};
   }catch(_){}
  }
  if(!v||typeof v!=='object')throw Error('unavailable');
  if(v.ok===true&&(v.agent!==baseName||!Array.isArray(v.events)||v.events.length>40))throw Error('unavailable');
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
  const route=relayPrefix+(command?'/view/conversation/detail':'/view/conversation/diff');
  const messages=command?commandMessages:diffMessages;
  const response=await fetch(route+'?name='+encodeURIComponent(baseName)+'&ref='+ref,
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
 const face=window.OrreryMobileProfile?.face(name,recorded);head.querySelector('.conversation-avatar')?.remove();
 if(face){face.classList.add('conversation-avatar');head.prepend(face);}
 head.querySelector('.conversation-speaker-name').textContent=baseName||name;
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
function body(text,assistant=false,images){
 const box=make('div','conversation-text'),m=markdown();
 if(m&&assistant){
  m.renderDocument(text,box,{codeControls:true});
  inlineCodePaths(box);
  renderMarkdownImages(box,images,m,{barePaths:true});
  if(m.observePaths){
   m.observePaths(box,{probePaths:async texts=>(await pathRequest({texts})).paths});
   box.addEventListener('click',event=>{
    const link=event.target.closest?.('a[data-local-path]');
    if(!link||!box.contains(link))return;
    event.preventDefault();event.stopPropagation();
    const path=link.dataset.localPath;
    openPreview({path,label:path.split('/').pop()});
   });
  }
 }
 else if(m)m.renderText(text,box);else box.textContent=text;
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
 clearTimeout(referenceTimer);referenceFlash?.classList.remove('conversation-reference-target');referenceFlash=null;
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
 ref.label='quoted message from '+ref.agent+(at?' at '+at+' JST':'');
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
function fileIdentity(x){return (x.kind==='image'?'image':'file')+'\0'+String(x.label??'');}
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
   const id=side+'\0'+fileIdentity(x),rank=fileRank(x,e),prior=best.get(id);
   if(!prior||rank>prior.rank)best.set(id,{event:e.id,index,rank});
  });
 }
 const visible=new Map();
 for(const e of list){
  if(!Array.isArray(e.files)){visible.set(e.id,[]);continue;}
  const side=turns.get(e.id)+'\0'+(e.role==='user'?'user':'assistant'),out=[];
  e.files.forEach((x,index)=>{
   if(!x||typeof x!=='object')return;
   const id=side+'\0'+fileIdentity(x),chosen=best.get(id);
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
  const current=row.querySelector('.conversation-files'),next=fileListBox(e,files);
  if(next){
   if(current){parentOf(current).insertBefore(next,current);current.remove();}
   else insertFilesBox(e,row,next);
  }else current?.remove();
  const oldShown=shownBoxes.get(e.id)||null,nextShown=shownFilesBox(e,files);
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
// The recorded text of one reply, with the code Copy's face and words.
function replyCopy(text){
 const holder=make('div','conversation-reply-copy'),button=make('button','conversation-code-copy','Copy');let timer=0;
 button.type='button';button.setAttribute('aria-label','Copy reply');
 button.onclick=async()=>{
  clearTimeout(timer);
  try{await navigator.clipboard.writeText(text);button.textContent='Copied';}
  catch(_){button.textContent='Copy unavailable';}
  timer=setTimeout(()=>{button.textContent='Copy';},1800);
 };
 holder.append(button);return holder;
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
  const text=sticker?null:body(presentation.body,e.role==='assistant',e.markdown_images);
  let wash=r;
  if(sticker)paintSticker(r,sticker);
  else if(reference){
   r.classList.add('conversation-has-reference');
   wash=make('div','conversation-reference-body');wash.append(text);
   r.append(referenceCard(reference),wash);
  }else r.append(text);
  if(presentation.voice)markVoice(r,wash,e.ts);
 }
 // A progress update is no reply, and copying a shortened one would look complete.
 if(e.role==='assistant'&&e.variant!=='update'&&!e.truncated)r.append(replyCopy(e.text));
 if(command||e.role==='assistant')window.OrreryReaderReplyMotion?.enhanceCopies?.(r);

 if(Array.isArray(e.mail))e.mail.forEach(m=>r.append(mailCard(m,e.ts,e.markdown_images)));
 const meta=[human||e.role==='assistant'&&!command?'':time,e.truncated?'shortened':''].filter(Boolean).join(' · ');if(meta)r.append(make('small','conversation-time',meta));
 return r;
}
function chip(x){
 const label=(x.kind==='image'?'Image · ':'File · ')+x.label;
 if(typeof x.ref!=='string'||!REF.test(x.ref))return make('span','conversation-chip '+x.kind,label);
 if(x.format==='html'&&!relayPrefix){
  const link=make('a','conversation-chip file previewable',label);
  link.href='/view/conversation/html?'+new URLSearchParams({name:baseName,ref:x.ref});
  link.target='_blank';link.rel='noopener noreferrer';
  link.title='Open in browser';link.setAttribute('aria-label','Open '+x.label+' in browser');
  return link;
 }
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
function thumbnailFailed(item){
 if(!item.image.hidden){clearImage(item.image);item.image.hidden=true;}
 item.label.textContent=item.fallback;item.hint.hidden=false;
 item.hint.textContent=item.x.markdown?'Image unavailable':'画像を取得できません。タップして開く';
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
  const response=await fetch(relayPrefix+'/view/conversation/preview?name='+encodeURIComponent(baseName)+'&ref='+item.x.ref+'&thumbnail=1',
   {credentials:'same-origin',cache:'no-store',referrerPolicy:'no-referrer',signal:c.signal});
  const raw=await response.text();if(raw.length>MAX_PREVIEW_BYTES)throw Error('unavailable');
  if(response.ok)value=JSON.parse(raw);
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
 }else thumbnailFailed(item);
 // Keep only a small number of decoded thumbnails as the reader scrolls.
 const loaded=[...thumbnails.values()].filter(x=>x.state==='done');
 for(const old of loaded){if(loaded.filter(x=>x.state==='done').length<=24)break;if(!old.visible){clearImage(old.image);old.image.hidden=true;old.state='waiting';}}
 if(follow)list.scrollTop=list.scrollHeight;
 loadThumbnails();
}
/* Checked again here: a PNG data URL from strict base64 within the relay's
   side and pixel limits. */
function pngSource(v){
 return v&&v.kind==='image'&&(v.mime===undefined||v.mime==='image/png')&&typeof v.data==='string'&&v.data.length<=MAX_PREVIEW_BYTES&&v.data.length%4===0&&BASE64.test(v.data)&&v.data.startsWith('iVBORw0KGgo')
  &&Number.isInteger(v.width)&&Number.isInteger(v.height)&&v.width>0&&v.height>0&&v.width<=MAX_SIDE&&v.height<=MAX_SIDE&&v.width*v.height<=MAX_PIXELS
  ?'data:image/png;base64,'+v.data:null;
}
function stopPreviewMedia(host){
 for(const img of host.querySelectorAll('img'))clearImage(img);
 for(const media of host.querySelectorAll('iframe,video')){
  media.removeAttribute('src');if(media.tagName==='VIDEO')media.load();
 }
 for(const pdf of host.querySelectorAll('.conversation-pdf-viewer'))pdf.close?.();
}
function closePreview(restoreFocus=false){
 controllers.preview?.abort();controllers.preview=null;documentReading?.abort();documentReading=null;dropSave();
 documentQuoting?.abort();documentQuoting=null;
 if(previewPdfAbort){previewPdfAbort.abort();previewPdfAbort=null;}
 previewRequest=null;previewRetry=false;
 if(panel){stopPreviewMedia(panel);panel.replaceChildren();panel.remove();window.OrreryMobileBack?.sync();}
 panel=null;
 if(restoreFocus&&previewFocus?.isConnected)previewFocus.focus?.({preventScroll:true});previewFocus=null;
}
function dismissPreview(){
 if(!panel)return false;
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
/* Saves the bytes this preview already holds; no further request is made. */
function saveButton(head,close,label,blob){
 const b=make('button','conversation-preview-save','Save');b.type='button';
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
  const response=await fetch(relayPrefix+'/view/conversation/document',{
   method:'POST',credentials:'same-origin',cache:'no-store',referrerPolicy:'no-referrer',signal:abort.signal,
   headers:{'Content-Type':'application/json'},body:JSON.stringify({name:baseName,document:reference,...body}),
  });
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
  const response=await fetch(relayPrefix+'/view/conversation/path',{
   method:'POST',credentials:'same-origin',cache:'no-store',referrerPolicy:'no-referrer',signal:abort.signal,
   headers:{'Content-Type':'application/json'},body:JSON.stringify({name:baseName,...body}),
  });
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
function mountPdfInto(container,{url,label,page,signal}){
 const loading=make('p','conversation-preview-status','Loading PDF…');loading.setAttribute('role','status');
 container.replaceChildren(loading);
 loadPdfViewer().then(mod=>{
  if(signal?.aborted||!container.isConnected)return;
  loading.remove();
  mod.mountPdfViewer(container,{url,label,page,signal});
 }).catch(err=>{
  if(signal?.aborted||!container.isConnected)return;
  loading.textContent=err?.name==='SyntaxError'
   ?'This device is too old to show PDFs here. Open it on the computer.'
   :'PDF unavailable right now.';
 });
}
function openPdfViewer({url,label,page,host,signal}){
 if(signal?.aborted)return;
 ensurePdfStyles();
 const returnFocus=document.activeElement;
 const dialog=make('dialog','conversation-pdf-viewer');
 dialog.setAttribute('aria-label',label||'PDF preview');
 const head=make('div','pdf-viewer-head');
 const title=make('strong','pdf-viewer-title',label||'PDF');
 const close=make('button','conversation-preview-close','Close');close.type='button';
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
 mountPdfInto(bodyHost,{url,label,page,signal:viewerAbort.signal});
}
function nativeDocumentMedia(value,label,page,{prefix=relayPrefix,targetName=baseName,signal,host}={}){
 if(!REF.test(value.media_ref??''))return null;
 const url=prefix+'/view/conversation/document-media?name='+encodeURIComponent(targetName)+'&ref='+value.media_ref;
 if(value.kind==='video'&&/^video\/(?:mp4|quicktime|webm)$/.test(value.mime)){
  const video=window.OrreryConversationDocument.mediaElement('video',label);video.src=url;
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
  const close=make('button','conversation-preview-close','Close');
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
    if(!content)throw Error('preview_unavailable');
    documentView.sizeMedia(content,embed);
    node.replaceChildren(content);node.style.minHeight='';
   }).catch(()=>{if(!signal.aborted)node.textContent=embed.alt+' · Preview unavailable';})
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

function markdownPreview(text,head,close,view,{reference,follow,saved,heading,wiki,documentPath,status}={}){
 const source=make('textarea','conversation-preview-text conversation-preview-source');
 source.setAttribute('aria-label','Markdown source');
 source.autocapitalize='off';source.spellcheck=false;source.value=text;
 // A textarea normalizes line endings. Keep the original bytes for an unchanged download.
 const original=source.value,read=()=>source.value===original?text:source.value;
 const documentView=window.OrreryConversationDocument;
 const heldRoot=root,version=recordVersion,agent=name;
 const current=()=>root===heldRoot&&recordConfirmed&&recordVersion===version&&name===agent;
 const canQuote=()=>current()&&window.OrreryMobileTerminal?.canReference?.();
 let mediaObserver=null;
 function draw(value){
  if(!REF.test(reference??'')){
   const doc=body(value,true);doc.classList.add('conversation-preview-markdown');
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
  if(value===text&&typeof documentPath==='string'&&window.OrreryMobileTerminal?.inputAvailable?.()&&documentView){
   documentQuoting?.abort();documentQuoting=new AbortController();
   documentView.quoteSelection({doc,view,host:panel,path:documentPath,signal:documentQuoting.signal,canReply:canQuote,
    reply:(value,clearSelection)=>window.OrreryMobileTerminal.reference({...value,agent,kind:'document',isCurrent:current,
     onError:reason=>{status.textContent=reason;}},()=>{
     clearSelection();closePreview();
    })});
   // Room beside the text from the start, so it does not move under a finger that is selecting it.
   view.classList.add('can-quote');
   documentQuoting.signal.addEventListener('abort',()=>view.classList.remove('can-quote'),{once:true});
   const ns='http://www.w3.org/2000/svg',icon=document.createElementNS(ns,'svg'),arrow=document.createElementNS(ns,'path');
   for(const [key,value] of Object.entries({viewBox:'0 0 16 16',fill:'none',stroke:'currentColor',
    'stroke-width':'1.5','stroke-linecap':'round','stroke-linejoin':'round','aria-hidden':'true'}))icon.setAttribute(key,value);
   arrow.setAttribute('d','M6.5 3.5l-4 4 4 4M2.5 7.5h6a5 5 0 0 1 5 5');icon.append(arrow);
   panel.querySelector('.document-quote-button').replaceChildren(icon);
  }
 }
 let rendered=text,doc=draw(text);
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
  toggle.title=editing?'Show rendered Markdown':'Edit Markdown source';
  toggle.setAttribute('aria-label',toggle.title);
  toggle.classList.toggle('active',editing);
 }
 label(false);
 toggle.onclick=()=>{
  const editing=!source.isConnected;
  const value=read();
  if(editing){documentQuoting?.abort();documentQuoting=null;}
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
async function openPreview(x,options={}){
 const {trail=[],saved,heading,wiki,focus=document.activeElement}=options;
 closePreview();if(!root)return;
 previewRequest={x,options};
 previewFocus=focus;
 const g=gen,box=make('div','conversation-preview');panel=box;box.setAttribute('role','dialog');box.setAttribute('aria-label','Preview of '+x.label);
 const head=make('div','conversation-preview-head'),close=make('button','conversation-preview-close','Close');close.type='button';close.onclick=()=>closePreview(true);
 const title=make('strong','',x.label);
 if(trail.length){
  const back=make('button','conversation-preview-back','Back');back.type='button';
  back.onclick=()=>{
   const previous=trail.at(-1);
   openPreview(previous.ref,{trail:trail.slice(0,-1),saved:previous,focus});
  };
  head.append(back);
 }
 head.append(title,close);
 const state=make('p','conversation-preview-status','Loading preview…');state.setAttribute('role','status');
 const view=make('div','conversation-preview-body');box.append(head,state,view);root.append(box);window.OrreryMobileBack?.sync();
 close.focus?.({preventScroll:true});
 const c=new AbortController();controllers.preview=c;let late=false;const t=setTimeout(()=>{late=true;c.abort();},WAIT);
 let v=null,status=0;
 try{
  if(saved)v=saved.data;
  else if(x.note){
   const {target,wiki}=x.note;
   v=await documentRequest(x.note.reference,wiki===false?{target,wiki}:{target},c.signal);
  }
  else if(x.path)v=await pathRequest({path:x.path},c.signal);
  else{
   const r=await fetch(relayPrefix+'/view/conversation/preview?name='+encodeURIComponent(baseName)+'&ref='+x.ref,
    {credentials:'same-origin',cache:'no-store',referrerPolicy:'no-referrer',signal:c.signal});
   status=r.status;const raw=await r.text();if(raw.length>MAX_PREVIEW_BYTES)throw Error('unavailable');v=JSON.parse(raw);
  }
 }catch(error){v={ok:false,error:late?'history_slow':error.message};}
 finally{clearTimeout(t);if(controllers.preview===c)controllers.preview=null;}
 if(g!==gen||panel!==box)return;
 previewRequest=null;
 if(status===410)v={ok:false,error:'preview_expired'};
 const label=(x.note||x.path)&&v?.label?v.label:x.label;
 title.textContent=label;box.setAttribute('aria-label','Preview of '+label);
 if(v?.ok===true&&v.kind==='text'&&typeof v.text==='string'&&!x.markdown){
  state.textContent=v.truncated===true?'Showing the start of the file.':'';
  const text=v.text;
  let read=()=>text;
  if(/\.(?:md|markdown)$/i.test(label)&&markdown()){
   const follow=(link,source,layout)=>{
    const previous={ref:x,data:{...v,text:source,document_path:source===v.text?v.document_path:undefined},...layout};
    const next={trail:[...trail,previous].slice(-32),heading:link.heading,wiki:link.wiki,focus};
    if(link.target)openPreview({label:link.label,note:{reference:v.document,target:link.target,wiki:link.wiki}},next);
    else openPreview(x,{...next,saved:{data:previous.data,...layout}});
   };
   read=markdownPreview(text,head,close,view,{reference:v.document,follow,saved,heading,wiki,documentPath:v.document_path,status:state});
  }else view.append(make('pre','conversation-preview-text',text));
  saveButton(head,close,label,()=>new Blob([read()],{type:'text/plain;charset=utf-8'}));
 }else if(v?.ok===true&&pngSource(v)){
  const img=make('img','conversation-preview-image');img.alt=label;img.width=v.width;img.height=v.height;
  paintImage(img,v);state.textContent='';view.append(img);
  const data=v.data,blob=()=>new Blob([pngBytes(data)],{type:'image/png'});blob.image=true;saveButton(head,close,label,blob);
 }else if(v?.ok===true&&v.kind==='pdf'&&v.mime==='application/pdf'&&REF.test(v.media_ref??'')&&useInAppPdf()){
  const url=relayPrefix+'/view/conversation/document-media?name='+encodeURIComponent(baseName)+'&ref='+v.media_ref;
  const page=heading?.startsWith('page=')&&/^[1-9]\d{0,8}$/.test(heading.slice(5))?heading.slice(5):undefined;
  state.textContent='';view.classList.add('is-pdf-preview');
  previewPdfAbort=new AbortController();
  mountPdfInto(view,{url,label,page,signal:previewPdfAbort.signal});
 }else if(v?.ok===true&&['pdf','video'].includes(v.kind)){
  const native=nativeDocumentMedia(v,label,heading?.startsWith('page=')?heading.slice(5):undefined);
  if(native){state.textContent='';view.append(native);}
  else state.textContent='Preview unavailable right now.';
 }else{
  if(x.markdown)for(const item of thumbnails.values())if(item.x.markdown&&item.x.ref===x.ref){
   item.controller?.abort();thumbnailFailed(item);
  }
  state.textContent=previewMessages[v?.error]||messages[v?.error]||'Preview unavailable right now.';return;
 }
 if(typeof v.notice==='string'&&v.notice)box.append(make('small','conversation-preview-notice',v.notice));
}
function atBottom(){return !list||replyMotion()?.followingReply()||(list.isConnected?list.scrollHeight-list.clientHeight-list.scrollTop<=24:following);}
/* The sheet rebuilds its children; detaching resets scrollTop. Restore the
   reader's place (or the tail) after each reattachment. */
function showLatest(){
 closePreview();following=true;restore();
 if(!controllers.poll)void poll();
}
function restore(){
 if(!list||!list.isConnected)return;
 stepView?.activity(stepContext(),stepsVisible());
 if(!replyMotion()?.keepReplyInView())list.scrollTop=following?list.scrollHeight:savedTop;
 loadThumbnails();
}
function setStatus(text){if(!status)return;status.textContent=text;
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
 const a=window.OrreryMobileAgent?.forName(name),context=stepContext(a);
 const stepActivity=stepView?.activity(context,stepsVisible()),compacting=context.reader_phase==='compacting';
 list.querySelector('.conversation-activity')?.remove();
 const load=loadWatch.load,box=make('div','conversation-activity');
 waitingForModel=context.running&&a.state==='work'&&!stepActivity&&!compacting&&!relayPrefix&&['dsh','hermes'].includes(a.harness)&&
  window.OrreryMobileProfile?.agent?.(name)?.locality==='local'&&!window.OrreryMobileTerminal?.switchingModel?.(name);
 loadWatch.kick();
 if(waitingForModel&&load){
  box.className+=' loading-model';box.append(load.mark);
  box.append(make('span','',loadText(load)));
 }else if(compacting){
  const elapsed=context.reader_phase_elapsed;
  box.textContent='Compacting context…'+(elapsed?' · '+elapsed:'');
 }else if(context.running&&a.state==='work'&&!stepActivity)box.textContent='Working'+(a.workDisplay?' · '+a.workDisplay:'');
 else{if(context.running&&['ask','question'].includes(a.state)&&!stepActivity){box.className+=' reply-needed';box.textContent=a.state==='ask'?'Reply needed · approval':'Reply needed · question';}else if(a?.stale)box.textContent='Activity observation unavailable';}
 if(box.textContent)list.append(box);
 const dot=document.querySelector?.('.reader-state');if(dot&&root?.isConnected){dot.dataset.state=a?.stale?'unknown':a?.state||'unknown';dot.title=a?.stale?'Activity observation unavailable':a?.state==='work'?'Working':a?.state==='ask'?'Approval needed':a?.state==='question'?'Reply needed':'Waiting';dot.setAttribute('aria-label',dot.title);}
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
   else if(visibleText)wash.append(body(visibleText));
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
   if(images.childElementCount)wash.append(images);
   if(files.childElementCount)wash.append(files);
   wash.append(label,dismiss);
   entry={row,label,dismiss,urls};pendingRows.set(p,entry);
  }
  const {row,label,dismiss}=entry;
  kept.add(row);
  const status=p.queueResult||(p.queueHint?'Queued · check in Terminal':p.queueProved?'Queued':
    p.accepted?'Sent to terminal · not yet in the record':'Sending…');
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
function settlePending(){
 const now=Date.now();
 keepPending(p=>now-p.at<180000||p===pending.at(-1)&&p.queueAction&&p.queueProved);
 const landings=[];
 for(const event of events){
  if(!pending.length)break;
  if(event.role!=='user'||event.kind!=='text'||matchedSends.has(event.id))continue;
  const text=(markdown()?.submissionText(event.text)||event.text).trim();
  const item=pending.find(p=>!p.before.has(event.id)&&text===p.text.trim());
  if(!item)continue;
  const from=replyMotion()?.promptPosition(pendingRows.get(item)?.row);
  const record=list.querySelector('[data-id="'+CSS.escape(event.id)+'"]');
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
 // The rendered list appends newly discovered rows, even when a later
 // snapshot backfills them before a known prompt. Keep the wire order.
 latestPage=page;
 const follow=atBottom()&&!selectionInRecord(),fresh=page.filter(e=>!seen.has(e.id));
 const lastKnown=page.findLastIndex(e=>seen.has(e.id));
 for(const item of pending){
  // A refresh can fill holes before the old tail. They were never new sends.
  for(let i=0;i<lastKnown;i++)if(!seen.has(page[i].id))item.before.add(page[i].id);
  if(!item.awaitingBaseline)continue;
  // When sending from a detached Terminal, the first Reader page can
  // include an older submission with exactly the same text.
  const earliest=Math.floor(item.at/1000)*1000;
  for(const event of page)if(!(Date.parse(event.ts)>=earliest))item.before.add(event.id);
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
 else if(fresh.length){following=false;setStatus('New messages below · paused while you read');}
 flyLandings(landings);
 loadThumbnails();
}
/* An older page is oldest-first. At the kept limit keep its newest part, the
   part next to what is shown, and stop offering older pages so no gap opens. */
/* Marks a gap at the old edge of the rows just added. */
function gap(){const n=make('div','conversation-omitted',messages.omitted);n.setAttribute('role','note');return n;}
function prepend(page,omitted){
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
function reset(){
 replyMotion()?.finishReplies();matchedSends.clear();
 stepView?.reset();provider='';lastRecordPoll=null;recordVersion++;
 controllers.older?.abort();abortMailFull();olderLoad=null;referenceJump=null;clearReferenceFlash();
 dismissReferenceSelection();closePreview();forgetThumbnails();clearToolGroups();
 playbackButton=null;latestPage=[];events=[];seen.clear();older=null;eventRows.clear();shownBoxes.clear();renderedFiles.clear();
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
 setStatus((messages[code]||'History is unavailable right now.')+reason);
}
async function poll(){
 const g=gen;clearTimeout(timer);timer=0;
 if(!root||document.hidden)return;
 const started=Date.now();
 try{
  if(window.OrreryMobileTerminal?.switchingModel?.(name))leftAt=started;
  const v=await request(null,'poll');if(g!==gen)return;
  const moving=events.length>0&&started-leftAt<30000;
  if(v.ok!==true){
   // A hidden, stale or changed record also hides any file opened from it;
   // a slow answer is only a delay and leaves it open.
   if(v.error!=='history_slow'){recordConfirmed=false;lastRecordPoll=null;recordVersion++;dismissReferenceSelection();window.OrreryMobileTerminal?.refreshReference?.();closePreview();stepView?.closeDetails();}
    if(moving&&v.error!=='history_slow')carried=true; // Closed for the switch.
    else{showError(v);if(v.error==='history_changed'){carried||=events.length>0;reset();}}
   }
  else{
   recordConfirmed=true;provider=({claude:'Claude',codex:'Codex',dsh:'dsh',hermes:'Hermes',antigravity:'Antigravity'})[v.provider]||'';
   failures=0;slow(false);if(!events.length&&v.omitted===true)list.insertBefore(gap(),list.querySelector(':scope > .conversation-pending'));
   const replySince=lastRecordPoll===null?null:Math.max(lastRecordPoll,started-2*POLL)-POLL;
   // What was said before a model switch stays until it can be shown above the new record.
   // The switch can also end between two reads, and the new record can use the same ids again.
   if(moving&&!v.events.some(e=>events.some(x=>x.id===e.id&&x.ts===e.ts&&x.text===e.text)))carried=true;
   const kept=carried&&events.length>0,top0=events[0];
   let earlier=kept&&v.older?await request(v.older,'older').catch(()=>null):null;
   // One page ends at the previous switch. Read on until everything that was shown is back.
   while(earlier?.ok===true&&earlier.older&&earlier.events.length+v.events.length<MAX_KEPT&&
     !earlier.events.some(e=>e.ts===top0.ts&&e.role===top0.role&&e.text===top0.text)){
    const more=await request(earlier.older,'older').catch(()=>null);
    if(more?.ok!==true||!more.events.length)break;
    earlier={...more,events:more.events.concat(earlier.events)};
   }
   const page=await joinedPage(v);if(g!==gen)return;
   if(kept&&moving&&(v.older?earlier?.ok!==true:!v.events.length)){timer=setTimeout(poll,window.OrreryMobileTerminal?.switchingModel?.(name)?POLL:1500);return;}
   const top=kept&&!atBottom()&&list.getBoundingClientRect().top;
   const reading=kept&&top!==false&&events.find(e=>{const node=eventRows.get(e.id);return node.getClientRects().length&&node.getBoundingClientRect().bottom>top;});
   const was=reading&&eventRows.get(reading.id).getBoundingClientRect().top;
   if(kept){const now=provider;carried=false;reset();provider=now;for(const item of pending){item.before.clear();item.awaitingBaseline=true;}}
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
  }
  updateReferenceCards();
 }catch(e){if(g!==gen||e?.superseded)return;failures++;if(e?.slow)slow(true);else setStatus(relayPrefix?'Remote machine unavailable. Retrying.':'History unavailable. Retrying.');}
 // Just after a switch the first words on the new model are worth a closer look.
 const soon=started-leftAt<30000&&(carried||pending.length)&&!window.OrreryMobileTerminal?.switchingModel?.(name);
 if(g===gen&&root&&!document.hidden)timer=setTimeout(poll,failures?Math.min(30000,POLL*2**failures):soon?1500:POLL);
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
function mount(n,options={}){
 unmount();name=n;
 const target=window.OrreryMobileProfile?.target?.(n)||null;
 const useRemote=target?.isRemote===true;
 loadWatch.stop();baseName=(typeof options?.baseName==='string'&&options.baseName)?options.baseName:(useRemote?target.baseName:n);
 relayPrefix=(typeof options?.relayPrefix==='string'&&options.relayPrefix)?options.relayPrefix:(useRemote?target.relayPrefix:'');
 machineSlug=(typeof options?.machine?.slug==='string'&&options.machine.slug)?options.machine.slug:(typeof options?.machineSlug==='string'&&options.machineSlug)?options.machineSlug:(useRemote?target.machineSlug:'');
 root=make('div','conversation');root.id='conversation';
 status=make('p','conversation-status','Loading the record…');status.setAttribute('role','status');
 olderButton=make('button','conversation-older','Show older');olderButton.type='button';olderButton.hidden=true;olderButton.onclick=loadOlder;
 list=make('div','conversation-list');list.tabIndex=-1;list.setAttribute('aria-label','Conversation record for '+baseName);
 list.addEventListener('scroll',()=>{if(!list.isConnected)return;following=atBottom();savedTop=list.scrollTop;if(following&&/paused/.test(status.textContent))setStatus('Read-only record · updating');selectionReply();},{passive:true});
 // Opening a Mail or a long output grows the list below without a scroll event.
 list.addEventListener('click',()=>setTimeout(()=>{if(list?.isConnected)following=atBottom();}),true);
 for(const type of ['touchstart','wheel'])list.addEventListener(type,()=>replyMotion()?.stopFollowing(),{passive:true});
 list.addEventListener('keydown',event=>{
  if(['ArrowUp','ArrowDown','PageUp','PageDown','Home','End',' '].includes(event.key))replyMotion()?.stopFollowing();
 });
 retryButton=make('button','conversation-retry','Retry');retryButton.type='button';retryButton.hidden=true;
 retryButton.onclick=()=>{retryButton.hidden=true;setStatus('Loading the record…');return poll();};
 list.append(olderButton);root.append(status,retryButton,list);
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
 const g=gen;document.fonts?.ready?.then(()=>{if(g===gen)layoutMailRoutes();});poll();return root;
}
function element(){return root;}
function beginPending(text,origin,display,accepted=false,at=Date.now()){
 if(!root||typeof text!=='string'||!text.trim())return null;
 const item={text,displayText:display?.text??text,attachments:(display?.attachments||[]).slice(0,8),
  at,before:new Set(seen),tailId:latestPage.at(-1)?.id,owner:root,accepted,awaitingBaseline:!recordConfirmed};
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
  ((markdown()?.submissionText(e.text)||e.text).trim()===asked||marked&&e.text.includes(asked)||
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
function voiceTyped(item){typedAsks.add(item.text.trim());}
// More events than one page holds can arrive between two refreshes. While
// replies are read aloud, fetch the pages between the last one and this one.
async function joinedPage(v){
 const item=spoken,known=new Set(latestPage.map(e=>e.id));
 let page=v.events,token=v.older;
 const apart=()=>page.length&&!page.some(e=>known.has(e.id));
 if(!known.size||!item||item.owner!==root||item.voiceTurn?.ended)return page;
 for(let i=0;i<5&&token&&apart();i++){
  const more=await request(token,'spoken').catch(()=>null);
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
function addPending(text,origin,display,at,queueAction){
 const item=beginPending(text,origin,display,true,at);if(item)finishPending(item,true,queueAction);
}
function unmount(){
 carried=false;leftAt=-Infinity;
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
  if(previewRetry&&previewRequest&&panel){const {x,options}=previewRequest;openPreview(x,{...options,focus:previewFocus});}
  restore();poll();
 }
});window.addEventListener('pagehide',unmount);
window.OrreryMobileConversation={pngSource,nativeDocumentMedia,zoomImage:enableDocumentZoom,previewError:code=>previewMessages[code]||messages[code]||'Preview unavailable right now.',enabled,mount,element,unmount,addPending,beginPending,finishPending,voiceRecord,voiceReply,voiceTyped,voiceHistoryAt:()=>lastRecordPoll,setVoicePlayback,restore,showLatest,dismissPreview,refreshActivity:activity,refreshProfiles,dismissReferenceSelection,refresh:()=>{if(timer)void poll();}};
})();
