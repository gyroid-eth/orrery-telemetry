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
