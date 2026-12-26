"""Drive the real mobile Terminal IIFE with finite previews and a fake clock.

The DOM model clamps scrollTop when content shrinks, as a browser does. No
real backend, identity, terminal input or wall-clock polling is involved.
"""
import json
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]

HARNESS = r'''
const vm=require('node:vm'),assert=require('node:assert/strict');
const staticElements=new Map(),timers=new Map(),calls=[],frames=[];let seq=0,lines=40,shift=0,updates=0,failPreview=false,truncated=false,controls=false;
let viewHeight=200,viewWidth=350,rowHeight=20,holdPreview=false,releasePreview=null,emptyPreview=false,paged=false,total=0,pagedEmpty=false,pagedClipped=false,tailHistory=true,holdPage=false,releasePage=null,snapshotSeq=0,snapshotId=null,snapshotRows=null,choiceSuffix='',failTail=false;
class Element{
 constructor(tag='div',cls=''){this.tag=tag;this.className=cls;this.children=[];this.dataset={};this.style={setProperty(key,value){this[key]=value;}};this.events={};this.classList={add:(...v)=>{const s=new Set((this.className||'').split(' ').filter(Boolean));v.forEach(x=>s.add(x));this.className=[...s].join(' ');},remove:(...v)=>{const d=new Set(v),s=new Set((this.className||'').split(' ').filter(x=>x&&!d.has(x)));this.className=[...s].join(' ');},toggle:(v,f)=>{const s=new Set((this.className||'').split(' ').filter(Boolean)),on=f===undefined?!s.has(v):Boolean(f);if(on)s.add(v);else s.delete(v);this.className=[...s].join(' ');return on;},contains:v=>(this.className||'').split(' ').includes(v)};this.isConnected=true;this.open=false;this._text='';this._top=0;this.attrs={};}
 get textContent(){return this._text+this.children.map(c=>c.textContent).join('');}
 set textContent(value){this._text=String(value);this.children=[];this.scrollTop=this._top;}
 get clientHeight(){return this.tag==='pre'?viewHeight:0;}get clientWidth(){return viewWidth;}
 get scrollHeight(){return this.tag==='pre'?Math.max(viewHeight,this.textContent.split('\n').length*rowHeight):0;}
 get scrollTop(){return this._top;}set scrollTop(value){this._top=Math.max(0,Math.min(value,this.scrollHeight-this.clientHeight));}
 append(...values){this.children.push(...values);}replaceChildren(...values){this._text='';this.children=[...values];}
 prepend(...values){this.children.unshift(...values);}
 contains(node){return this===node||this.children.some(child=>child?.contains?.(node));}
 setAttribute(key,value){this.attrs[key]=String(value);}getAttribute(key){return this.attrs[key]??null;}addEventListener(kind,fn){this.events[kind]=fn;}focus(){}querySelectorAll(){return [];}querySelector(){return null;}closest(){return null;}after(){}remove(){}
 getBoundingClientRect(){return {top:0,right:viewWidth,width:viewWidth,height:80};}
 showModal(){this.open=true;}close(){this.open=false;}
}
for(const s of ['#terminal-sheet','#selected-name','#agent-picker','.selected-agent','#attention','#events','body>header>span'])staticElements.set(s,new Element());
staticElements.get('#selected-name').textContent='ScrollFixture';
staticElements.get('#agent-picker').value='ScrollFixture';
function find(selector,root=staticElements.get('#terminal-sheet')){
 const match=selector[0]==='#'?root.id===selector.slice(1):(root.className||'').split(' ').includes(selector.slice(1));
 if(match)return root;for(const child of root.children){const got=find(selector,child);if(got)return got;}return null;
}
const q=s=>staticElements.get(s)||find(s);
const doc={querySelector:q,querySelectorAll:()=>[],createElement:t=>new Element(t),createElementNS:(ns,t)=>new Element(t),events:{},addEventListener(kind,fn){this.events[kind]=fn;},hidden:false,activeElement:new Element()};
const target=c=>({name:'ScrollFixture',pane_label:'Pane '+c,choice:(String(c).repeat(64).slice(0,64-choiceSuffix.length)+choiceSuffix),revision:'d'.repeat(64)});
const context={document:doc,console,TextEncoder,AbortController,MutationObserver:class{observe(){}},innerHeight:844,
 requestAnimationFrame:fn=>{frames.push(fn);return frames.length;},
 setTimeout(fn,ms){timers.set(++seq,{fn,ms});return seq;},clearTimeout(id){timers.delete(id);},
 fetch:async(url,options)=>{
  const op=url.split('/').pop(),payload=options.body?JSON.parse(options.body):null;
  calls.push({op,payload});
  let value={contract:'orrery-mobile-pane-v1',epoch:'b'.repeat(32)};
  if(!payload)value={...value,api:31,supported:'legacy-managed-pane',enabled:true,ack:'tmux-command-accepted'};
  else if(op==='targets')value={...value,targets:[target(1),target(2)],truncated:false};
  else if(op==='preview'){
   if(failPreview)throw Error('fixture offline');
   if(failTail&&!Number.isInteger(payload.offset))throw Error('fixture offline');
   if(holdPreview)await new Promise(resolve=>releasePreview=resolve);
   if(paged){
    const take=Number.isInteger(payload.lines)?payload.lines:lines;
    if(Number.isInteger(payload.offset)){
     if(payload.offset===0||!payload.snapshot||payload.snapshot!==snapshotId){
      snapshotRows=Array.from({length:total},(_,i)=>'row '+i);
      snapshotId='snap'+(++snapshotSeq);
     }
     if(holdPage)await new Promise(resolve=>releasePage=resolve);
     const offset=payload.offset;
     if(pagedEmpty&&offset>0&&take>22){
      value={...value,target:{...target(payload.choice[0]),choice:payload.choice},text:'',observed_at:1+updates,truncated:true,controls_removed:false,max_lines:take,max_bytes:16384,snapshot:snapshotId,offset,at_top:false,clipped:false};
      return {ok:true,text:async()=>JSON.stringify(value)};
     }
     const start=Math.max(0,snapshotRows.length-offset-take);
     const end=Math.max(0,snapshotRows.length-offset);
     const text=snapshotRows.slice(start,end).join('\n');
     const next=Math.min(snapshotRows.length,offset+(end-start));
     value={...value,target:{...target(payload.choice[0]),choice:payload.choice},text,observed_at:1+updates,truncated:false,controls_removed:false,max_lines:take,max_bytes:16384,snapshot:snapshotId,offset:next,at_top:start===0,clipped:pagedClipped};
    }else{
     const start=Math.max(0,total-take);
     value={...value,target:target(payload.choice[0]),text:Array.from({length:total-start},(_,i)=>'row '+(start+i)).join('\n'),observed_at:1+updates,truncated:false,controls_removed:false,max_lines:take,max_bytes:16384,history:tailHistory};
    }
   }else value={...value,target:target(payload.choice[0]),text:emptyPreview?'':Array.from({length:lines},(_,i)=>'line '+(i+shift)).join('\n')+'\nupdate '+updates,observed_at:1+updates,truncated,controls_removed:controls};
  }else value={...value,target:target(1),intent:'e'.repeat(64),state:op==='prepare'?'prepared':op==='commit'?'accepted':'cancelled',text:payload.text,expires_in:30,confirmation:'f'.repeat(64)};
  return {ok:true,text:async()=>JSON.stringify(value)};
 }};
context.window=context;context.addEventListener=()=>{};context.scrollTo=()=>{};context.AGENTSTACK_DEMO={portraitURL:()=>'/fixture.svg'};context.getComputedStyle=()=>({lineHeight:rowHeight+'px',paddingTop:'0px',paddingBottom:'0px'});
vm.runInNewContext(SOURCE,context);
const settle=async()=>{for(let i=0;i<15;i++)await new Promise(r=>setImmediate(r));};
function flushFrames(){frames.splice(0).forEach(fn=>fn());}
const previewCalls=()=>calls.filter(c=>c.op==='preview');
function button(label,root=q('#terminal-sheet')){if(root.tag==='button'&&root.textContent===label)return root;for(const child of root.children){const got=button(label,child);if(got)return got;}}
async function tick(){const entry=[...timers].find(([,t])=>t.ms===3000);assert.ok(entry,'preview poll scheduled');timers.delete(entry[0]);await entry[1].fn();await settle();}
async function open(c=1){await context.OrreryMobileTerminal.open('ScrollFixture');await settle();button('Pane '+c+'ScrollFixture').onclick();await settle();}
const bottom=p=>p.scrollHeight-p.clientHeight;
(async()=>{await settle();await open();BODY;context.OrreryMobileTerminal.close();console.log('ok');})().catch(e=>{console.error(e);process.exitCode=1;});
'''


def run(body):
    node = shutil.which('node')
    if not node:
        pytest.skip('node is unavailable')
    source = (ROOT / 'dashboard/mobile/mobile.js').read_text()
    source = '/* Common, opt-in pane terminal.' + source.split('/* Common, opt-in pane terminal.', 1)[1]
    script = HARNESS.replace('SOURCE', json.dumps(source)).replace('BODY', body)
    result = subprocess.run([node, '-'], input=script, text=True, capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == 'ok'


@pytest.mark.parametrize('changed', [False, True])
def test_preview_polls_preserve_the_readers_scroll_position(changed):
    run("""
      const p=q('#terminal-output');assert.equal(p.scrollTop,bottom(p));p.scrollTop=100;
      for(let i=0;i<4;i++){
        CHANGE;await tick();assert.equal(q('#terminal-output'),p);
        assert.equal(p.scrollTop,100,'poll must not move a reader');
      }
    """.replace('CHANGE', 'updates++;lines++;' if changed else ''))


@pytest.mark.parametrize('distance', [0, 1, 2, 3, 20])
def test_only_a_view_at_the_bottom_follows_new_output(distance):
    run("""
      const p=q('#terminal-output');const top=bottom(p)-DISTANCE;p.scrollTop=top;
      lines+=3;updates++;await tick();
      assert.equal(p.scrollTop,DISTANCE<=2?bottom(p):top);
    """.replace('DISTANCE', str(distance)))


def test_review_rerenders_keep_the_reading_position():
    run("""
      q('#terminal-output').scrollTop=100;
      const reading=q('#terminal-output').textContent;shift+=3;await tick();
      const field=q('#terminal-text');field.value='synthetic one line';field.oninput();
      await button('Review input').onclick();await settle();
      assert.equal(q('#terminal-output').scrollTop,100,'review must keep reader position');
      assert.equal(q('#terminal-output').textContent,reading);
      button('Edit').onclick();await settle();assert.equal(q('#terminal-output').scrollTop,100);
    """)


def test_rolling_tail_keeps_the_visible_text_until_the_reader_returns_to_bottom():
    run("""
      const p=q('#terminal-output');p.scrollTop=100;const reading=p.textContent;
      for(let i=0;i<3;i++){
        shift+=3;updates++;await tick();
        assert.equal(p.scrollTop,100);assert.equal(p.textContent,reading,'rolling tail must not replace the line being read');
      }
      assert.equal(q('.terminal-stream').textContent,'New output · paused');
      p.scrollTop=bottom(p);assert.equal(typeof p.events.scroll,'function');p.events.scroll();
      assert.notEqual(p.textContent,reading);
      assert.ok(p.textContent.startsWith('line 9\\n'));assert.equal(p.scrollTop,bottom(p));
      assert.equal(q('.terminal-stream').textContent,'Updating every 3s');
    """)


def test_returning_to_bottom_resumes_follow_even_when_latest_content_is_shorter():
    run("""
      const p=q('#terminal-output');p.scrollTop=100;await tick();assert.equal(p.scrollTop,100);
      p.scrollTop=bottom(p);lines+=3;await tick();assert.equal(p.scrollTop,bottom(p));
      p.scrollTop=400;lines=15;await tick();assert.equal(p.scrollTop,400);
      p.scrollTop=bottom(p);await tick();assert.equal(p.scrollTop,bottom(p));
    """)


def test_pane_switch_and_reopen_start_at_the_new_tail():
    run("""
      q('#terminal-output').scrollTop=100;
      await button('Pane 1 ⌄').onclick();await settle();button('Pane 2ScrollFixture').onclick();await settle();
      assert.equal(q('#terminal-output').scrollTop,bottom(q('#terminal-output')));
      q('#terminal-output').scrollTop=100;context.OrreryMobileTerminal.close();await open();
      assert.equal(q('#terminal-output').scrollTop,bottom(q('#terminal-output')));
    """)


def test_missed_preview_keeps_the_last_tail_and_reading_position():
    run("""
      const p=q('#terminal-output'),shown=p.textContent,age=q('.terminal-age').textContent;
      p.scrollTop=100;failPreview=true;await tick();
      assert.equal(p.textContent,shown);assert.equal(p.scrollTop,100);
      assert.equal(q('.terminal-age').textContent,age);
      assert.equal(q('.terminal-stream').textContent,'Preview delayed');
      failPreview=false;shift=100;await tick();
      assert.equal(p.textContent,shown);assert.equal(p.scrollTop,100);
      assert.equal(q('.terminal-stream').textContent,'New output · paused');
      p.scrollTop=bottom(p);p.events.scroll();
      assert.match(p.textContent,/^line 100/);
    """)


def test_held_text_and_its_timestamp_and_notes_stay_on_the_same_snapshot():
    run("""
      const p=q('#terminal-output'),shown=p.textContent,age=q('.terminal-age').textContent;
      p.scrollTop=100;updates=10;shift=100;truncated=true;controls=true;await tick();
      assert.equal(p.textContent,shown);assert.equal(q('.terminal-age').textContent,age);
      assert.equal(q('.terminal-age').textContent.startsWith('Shown '),true);
      assert.ok(!q('.terminal-preview-note').textContent.includes('Control sequences removed'));
      assert.equal(q('.terminal-stream').textContent,'New output · paused');
      assert.match(q('.terminal-preview-note').textContent,/Scroll to bottom/);
      assert.match(q('.terminal-preview-note').textContent,/200 lines.*16 KiB.*may be missing/);
      const field=q('#terminal-text');field.value='literal test input';field.oninput();
      await button('Review input').onclick();await settle();
      assert.equal(q('.terminal-age').textContent,age);assert.equal(q('#terminal-output').textContent,shown);
      button('Edit').onclick();await settle();const current=q('#terminal-output');
      current.scrollTop=bottom(current);current.events.scroll();
      assert.notEqual(current.textContent,shown);assert.notEqual(q('.terminal-age').textContent,age);
      assert.match(q('.terminal-preview-note').textContent,/Tail shortened to fit the snapshot limits/);
      assert.match(q('.terminal-preview-note').textContent,/Control sequences removed/);
      assert.ok(!q('.terminal-preview-note').textContent.includes('may be missing'));
      assert.ok(current.textContent.startsWith('line 100\\n'));
      assert.ok(!current.textContent.includes('line 40\\n'),'intervening lines are not a retained history');
    """)


@pytest.mark.parametrize('reading', [False, True])
def test_keyboard_and_rotation_geometry_changes_keep_follow_or_reading_intent(reading):
    run("""
      const p=q('#terminal-output');READ;
      const shown=p.textContent;
      for(const [height,width,row]of [[112,350,17],[218,350,20.35],[150,750,20.35]]){
        viewHeight=height;viewWidth=width;rowHeight=row;updates++;shift+=3;
        await tick();
        if(READING){assert.equal(p.scrollTop,100);assert.equal(p.textContent,shown);}
        else{assert.equal(p.scrollTop,bottom(p));assert.ok(p.textContent.startsWith('line '+shift+'\\n'));}
      }
    """.replace('READ;', 'p.scrollTop=100;p.events.scroll();' if reading else '')
         .replace('READING', 'true' if reading else 'false'))


def test_input_review_send_keeps_the_exact_text_and_sends_once_while_output_is_held():
    run("""
      const p=q('#terminal-output');p.scrollTop=100;updates++;shift+=3;await tick();
      const field=q('#terminal-text');field.value='literal selected input';field.oninput();
      await button('Review input').onclick();await settle();
      assert.equal(q('.terminal-exact').textContent,'literal selected input');
      assert.equal(calls.filter(c=>c.op==='commit').length,0);
      await button('Send once').onclick();await settle();
      assert.equal(calls.filter(c=>c.op==='commit').length,1);
      assert.equal(calls.find(c=>c.op==='prepare').payload.text,'literal selected input');
      assert.equal(q('.terminal-result').textContent,'Received by terminal');
      assert.equal(q('#terminal-output').scrollTop,100);
    """)


def test_backgrounding_keeps_held_output_and_draft_and_ignores_late_preview():
    run("""
      const p=q('#terminal-output');p.scrollTop=100;updates++;await tick();
      const field=q('#terminal-text');field.value='private fixture draft';field.oninput();
      holdPreview=true;const pending=tick();await settle();assert.equal(typeof releasePreview,'function');
      const shown=p.textContent;
      doc.hidden=true;doc.events.visibilitychange();
      assert.equal(q('#terminal-sheet').open,true);assert.equal(q('#terminal-output'),p);
      releasePreview();await pending;assert.equal(p.textContent,shown);
      assert.equal([...timers.values()].filter(t=>t.ms===3000||t.ms===6000).length,0);
      doc.hidden=false;holdPreview=false;doc.events.visibilitychange();await settle();
      assert.equal(q('#terminal-text').value,'private fixture draft');
      assert.equal(q('#terminal-output'),p);assert.equal(p.scrollTop,100);
      context.OrreryMobileTerminal.close();
      assert.equal(q('#terminal-sheet').children.length,0);
      await open();assert.equal(q('#terminal-text').value,'');
    """)


def test_background_resize_preserves_held_snapshot_until_the_pane_is_rechecked():
    run("""
      const p=q('#terminal-output');p.scrollTop=100;p.events.scroll();const shown=p.textContent;
      updates++;shift+=3;await tick();assert.equal(p.textContent,shown);
      doc.hidden=true;doc.events.visibilitychange();
      // Mobile viewport callbacks may arrive while the app is suspended.
      p.events.scroll();assert.equal(p.textContent,shown);assert.equal(p.scrollTop,100);
      doc.hidden=false;doc.events.visibilitychange();await settle();
      assert.equal(p.textContent,shown);assert.equal(p.scrollTop,100);
    """)


@pytest.mark.parametrize('rerender', [False, True])
def test_successful_empty_preview_is_held_until_the_reader_returns_to_bottom(rerender):
    run("""
      const p=q('#terminal-output'),shown=p.textContent,age=q('.terminal-age').textContent;
      p.scrollTop=100;emptyPreview=true;updates++;await tick();
      assert.equal(p.textContent,shown);assert.equal(p.scrollTop,100);assert.equal(q('.terminal-age').textContent,age);
      assert.equal(q('.terminal-stream').textContent,'New output · paused');
      RERENDER;
      const current=q('#terminal-output');assert.equal(current.textContent,shown);assert.equal(current.scrollTop,100);
      assert.equal(q('.terminal-age').textContent,age);
      current.scrollTop=bottom(current);current.events.scroll();
      assert.equal(current.textContent,'');assert.equal(current.scrollTop,0);
      assert.notEqual(q('.terminal-age').textContent,age);
      assert.equal(q('.terminal-stream').textContent,'Updating every 3s');
    """.replace('RERENDER;', "const field=q('#terminal-text');field.value='safe fixture input';field.oninput();await button('Review input').onclick();await settle();button('Edit').onclick();await settle();" if rerender else ''))


def test_resize_clamp_cannot_resume_a_reader_on_the_next_scroll_or_poll():
    run("""
      let p=q('#terminal-output');viewHeight=218;rowHeight=20.35;await tick();
      p.scrollTop=bottom(p)-20;p.events.scroll();const shown=p.textContent,age=q('.terminal-age').textContent;
      viewHeight=112;rowHeight=17;p.scrollTop=p.scrollTop;p.events.scroll();
      assert.equal(p.scrollTop,bottom(p),'browser clamp puts the DOM at bottom');
      for(let i=0;i<3;i++){
        updates++;shift+=3;await tick();p.events.scroll();
        assert.equal(p.textContent,shown);assert.equal(q('.terminal-age').textContent,age);
      }
      assert.equal(q('.terminal-stream').textContent,'New output · paused');
      const field=q('#terminal-text');field.value='safe fixture input';field.oninput();
      await button('Review input').onclick();await settle();button('Edit').onclick();await settle();
      p=q('#terminal-output');assert.equal(p.textContent,shown);assert.equal(q('.terminal-age').textContent,age);
      assert.equal(typeof p.events.touchmove,'function');
      p.events.touchstart?.({touches:[{identifier:1,clientX:100,clientY:200}]});
      p.events.touchmove({touches:[{identifier:1,clientX:100,clientY:100}]});flushFrames();
      assert.notEqual(p.textContent,shown);assert.equal(p.scrollTop,bottom(p));
      assert.equal(q('.terminal-stream').textContent,'Updating every 3s');
    """)


@pytest.mark.parametrize('gesture', [
    "p.events.wheel({deltaX:100,deltaY:0})",
    "p.events.wheel({deltaX:0,deltaY:-100})",
    "p.events.wheel({deltaX:0,deltaY:100,ctrlKey:true})",
    "p.events.wheel({deltaX:0,deltaY:100,shiftKey:true})",
    "p.events.touchmove({touches:[{identifier:1,clientX:200,clientY:200}]})",
    "p.events.touchmove({touches:[{identifier:1,clientX:100,clientY:300}]})",
    "p.events.touchmove({touches:[{identifier:1,clientX:200,clientY:190}]})",
    "p.events.keydown({key:'ArrowUp'})",
    "p.events.keydown({key:'PageUp'})",
    "p.events.keydown({key:'Home'})",
    "p.events.keydown({key:' ',shiftKey:true})",
])
def test_non_downward_gestures_do_not_release_a_resize_clamp(gesture):
    run("""
      const p=q('#terminal-output');viewHeight=218;rowHeight=20.35;await tick();
      p.scrollTop=bottom(p)-20;p.events.scroll();const shown=p.textContent;
      viewHeight=112;rowHeight=17;p.scrollTop=p.scrollTop;p.events.scroll();
      updates++;shift+=3;await tick();
      p.events.touchstart?.({touches:[{identifier:1,clientX:100,clientY:200}]});
      GESTURE;flushFrames();await tick();
      assert.equal(p.textContent,shown);assert.equal(p._scrollView.following,false);
      assert.equal(q('.terminal-stream').textContent,'New output · paused');
    """.replace('GESTURE', gesture))


@pytest.mark.parametrize('gesture', [
    "p.events.wheel({deltaX:0,deltaY:100})",
    "p.events.touchmove({touches:[{identifier:1,clientX:110,clientY:100}]})",
    "p.events.keydown({key:'ArrowDown'})",
    "p.events.keydown({key:'PageDown'})",
    "p.events.keydown({key:'End'})",
    "p.events.keydown({key:' '})",
])
def test_downward_gestures_release_a_resize_clamp_on_the_next_frame(gesture):
    run("""
      const p=q('#terminal-output');viewHeight=218;rowHeight=20.35;await tick();
      p.scrollTop=bottom(p)-20;p.events.scroll();const shown=p.textContent;
      viewHeight=112;rowHeight=17;p.scrollTop=p.scrollTop;p.events.scroll();
      updates++;shift+=3;await tick();
      p.events.touchstart?.({touches:[{identifier:1,clientX:100,clientY:200}]});
      GESTURE;assert.equal(p.textContent,shown,'gesture must wait for native default scrolling');
      flushFrames();assert.notEqual(p.textContent,shown);assert.equal(p._scrollView.following,true);
    """.replace('GESTURE', gesture))


def test_gesture_frame_samples_the_position_after_native_default_scrolling():
    run("""
      const p=q('#terminal-output');p.scrollTop=100;p.events.scroll();const shown=p.textContent;
      updates++;shift+=3;await tick();
      p.events.wheel({deltaX:0,deltaY:1000});
      assert.equal(p.textContent,shown);assert.equal(frames.length,1);
      p.scrollTop=bottom(p); // browser default scroll, before its event/frame
      flushFrames();assert.notEqual(p.textContent,shown);assert.equal(p._scrollView.following,true);
    """)


@pytest.mark.parametrize('sequence,release', [
    ('start(200);move(190);move(210);', False),
    ('start(200);move(190);move(210);move(200);', True),
    ('start(200);move(190);p.events.touchstart({touches:[point(190),{identifier:2,clientX:130,clientY:190}]});', False),
    ('start(200);move(190);p.events.touchcancel();', False),
    ('p.events.wheel({deltaY:120});p.events.wheel({deltaY:-120});', False),
    ('p.events.wheel({deltaY:120});p.events.wheel({deltaX:120,deltaY:0});', False),
    ("p.events.wheel({deltaY:120});p.events.keydown({key:'ArrowUp'});", False),
])
def test_one_frame_uses_only_the_latest_input_direction(sequence, release):
    run("""
      const p=q('#terminal-output');viewHeight=218;rowHeight=20.35;await tick();
      p.scrollTop=bottom(p)-20;p.events.scroll();const shown=p.textContent,age=q('.terminal-age').textContent;
      viewHeight=112;rowHeight=17;p.scrollTop=p.scrollTop;p.events.scroll();
      updates++;shift+=3;await tick();
      const point=y=>({identifier:1,clientX:100,clientY:y});
      const start=y=>p.events.touchstart({touches:[point(y)]});
      const move=y=>p.events.touchmove({touches:[point(y)]});
      SEQUENCE;
      assert.equal(p.textContent,shown);assert.equal(frames.length,1,'only one pending input decision per frame');
      flushFrames();
      if(RELEASE){assert.notEqual(p.textContent,shown);assert.equal(p._scrollView.following,true);}
      else{assert.equal(p.textContent,shown);assert.equal(q('.terminal-age').textContent,age);assert.equal(p._scrollView.following,false);}
    """.replace('SEQUENCE', sequence).replace('RELEASE', 'true' if release else 'false'))


def test_downward_intent_does_nothing_if_native_scroll_is_not_at_bottom_at_the_frame():
    run("""
      const p=q('#terminal-output');p.scrollTop=100;p.events.scroll();const shown=p.textContent;
      updates++;shift+=3;await tick();
      const state=p._scrollView;p.events.wheel({deltaY:20});p.scrollTop=120;
      flushFrames();assert.equal(p.textContent,shown);assert.equal(p._scrollView,state);
    """)


def test_tail_uses_the_measured_height_and_follows_the_history_flag():
    run("""
      paged=true;total=24;tailHistory=false;viewHeight=400;rowHeight=20;
      context.OrreryMobileTerminal.close();await open();
      const p=q('#terminal-output'),older=q('.terminal-older');
      assert.equal(older.hidden,true);
      let tail=previewCalls().at(-1);
      assert.equal(tail.payload.lines,44,'ceil(400/20)+24');
      assert.equal(tail.payload.offset,undefined);
      assert.equal(tail.payload.history_size,undefined);
      total=300;tailHistory=true;await tick();
      tail=previewCalls().at(-1);
      assert.equal(tail.payload.lines,44);
      assert.equal(older.hidden,false,'each tail reply decides whether history exists');
    """)


def test_history_button_opens_a_snapshot_pages_up_and_latest_returns_to_tail():
    run("""
      paged=true;total=300;tailHistory=true;viewHeight=400;rowHeight=20;
      context.OrreryMobileTerminal.close();await open();
      const p=q('#terminal-output'),older=q('.terminal-older');
      assert.equal(older.hidden,false);
      await older.onclick();await settle();
      let page=previewCalls().at(-1);
      assert.equal(page.payload.offset,0);
      assert.equal(page.payload.snapshot,undefined);
      assert.equal(p.textContent.split(String.fromCharCode(10))[0],'row 256','the first page is the bottom of the copy');
      assert.equal(q('.terminal-latest').hidden,false);
      const firstTop=p.scrollTop;
      await older.onclick();await settle();
      page=previewCalls().at(-1);
      assert.equal(page.payload.offset,44);
      assert.equal(typeof page.payload.snapshot,'string');
      assert.equal(p.textContent.split(String.fromCharCode(10))[0],'row 212');
      assert.ok(p.textContent.endsWith('row 299'));
      assert.equal(p.scrollTop,firstTop+44*rowHeight,'the first visible row stays under the reader');
      await q('.terminal-latest').onclick();await settle();
      assert.equal(q('.terminal-latest').hidden,true);
      assert.equal(p.textContent.split(String.fromCharCode(10))[0],'row 256','Latest returns to the live tail');
    """)


def test_history_pages_stop_at_the_top_and_show_the_oldest_rows():
    run("""
      paged=true;total=250;tailHistory=true;viewHeight=400;rowHeight=20;
      context.OrreryMobileTerminal.close();await open();
      const p=q('#terminal-output'),older=q('.terminal-older');
      assert.equal(older.hidden,false);
      for(let i=0;i<10&&!older.hidden;i++){await older.onclick();await settle();}
      assert.equal(p.textContent.split(String.fromCharCode(10))[0],'row 0');
      assert.equal(older.hidden,true,'no earlier rows remain');
      assert.equal(q('.terminal-latest').hidden,false,'Latest remains available');
    """)


def test_empty_byte_limited_page_retries_once_with_the_same_snapshot_and_offset():
    run("""
      paged=true;pagedEmpty=true;total=300;tailHistory=true;viewHeight=400;rowHeight=20;
      context.OrreryMobileTerminal.close();await open();
      await q('.terminal-older').onclick();await settle();
      await q('.terminal-older').onclick();await settle();
      const pages=previewCalls().filter(c=>c.payload.offset>0);
      assert.equal(pages.length,2);
      assert.equal(pages[0].payload.lines,44);
      assert.equal(pages[1].payload.lines,22);
      assert.equal(pages[1].payload.offset,pages[0].payload.offset);
      assert.equal(pages[1].payload.snapshot,pages[0].payload.snapshot);
      assert.ok(q('#terminal-output').textContent.split(String.fromCharCode(10)).length>44);
    """)


def test_preview_rows_follow_the_measured_height_and_stay_bounded():
    run("""
      paged=true;total=300;tailHistory=true;
      viewHeight=400;rowHeight=20;context.OrreryMobileTerminal.close();await open();
      assert.equal(previewCalls().at(-1).payload.lines,44);
      viewHeight=600;await tick();
      assert.equal(previewCalls().at(-1).payload.lines,54);
      viewHeight=5000;await tick();
      assert.equal(previewCalls().at(-1).payload.lines,200);
    """)


def test_history_keeps_tail_polls_running_without_drawing():
    run("""
      paged=true;total=300;tailHistory=true;viewHeight=400;rowHeight=20;
      context.OrreryMobileTerminal.close();await open();
      await q('.terminal-older').onclick();await settle();
      const p=q('#terminal-output'),shown=p.textContent;
      const before=previewCalls().filter(c=>c.payload.offset===undefined).length;
      total=310;updates++;await tick();
      assert.ok(previewCalls().filter(c=>c.payload.offset===undefined).length>before,'the tail poll continues');
      assert.equal(p.textContent,shown,'the history view stays put');
      await q('.terminal-latest').onclick();await settle();
      assert.ok(p.textContent.endsWith('row 309'));
    """)


def test_clipped_history_keeps_the_older_output_notice():
    run("""
      paged=true;pagedClipped=true;total=300;tailHistory=true;viewHeight=400;rowHeight=20;
      context.OrreryMobileTerminal.close();await open();
      await q('.terminal-older').onclick();await settle();
      assert.equal(q('.terminal-clipped').hidden,false);
      await q('.terminal-older').onclick();await settle();
      assert.equal(q('.terminal-clipped').hidden,false);
      assert.equal(q('.terminal-clipped').textContent,'Older output omitted');
    """)


def test_a_page_is_discarded_when_the_history_view_was_left_meanwhile():
    run("""
      paged=true;total=300;tailHistory=true;viewHeight=400;rowHeight=20;
      context.OrreryMobileTerminal.close();await open();
      await q('.terminal-older').onclick();await settle();
      const p=q('#terminal-output');
      holdPage=true;
      const pending=q('.terminal-older').onclick();
      await settle();
      total=310;updates++;await tick();
      await q('.terminal-latest').onclick();await settle();
      const latest=p.textContent;
      assert.ok(latest.startsWith('row 266'));
      holdPage=false;releasePage();await pending;await settle();
      assert.equal(p.textContent,latest,'a page from the old history view is not added');
    """)


def test_background_clears_a_page_fetch_and_resume_polls_again():
    run("""
      paged=true;total=300;tailHistory=true;viewHeight=400;rowHeight=20;
      context.OrreryMobileTerminal.close();await open();
      await q('.terminal-older').onclick();await settle();
      const p=q('#terminal-output'),shown=p.textContent;
      holdPage=true;
      const pending=q('.terminal-older').onclick();
      await settle();
      doc.hidden=true;doc.events.visibilitychange();
      holdPage=false;releasePage();await pending;await settle();
      const before=previewCalls().length;
      doc.hidden=false;doc.events.visibilitychange();await settle();
      assert.ok(previewCalls().length>before,'resume polls again');
      assert.equal(p.textContent,shown,'the aborted page did not change the view');
    """)


def test_a_legacy_reply_disables_paging_for_that_pane():
    run("""
      paged=false;viewHeight=400;rowHeight=20;
      context.OrreryMobileTerminal.close();await open();
      assert.equal(q('.terminal-older').hidden,true);
      await tick();
      const request=previewCalls().at(-1).payload;
      assert.equal(request.lines,undefined);
      assert.equal(request.bytes,undefined);
      assert.deepEqual(Object.keys(request).sort(),['choice','epoch']);
    """)


def test_latest_fetches_a_fresh_tail_immediately():
    run("""
      paged=true;total=300;tailHistory=true;viewHeight=400;rowHeight=20;
      context.OrreryMobileTerminal.close();await open();
      await q('.terminal-older').onclick();await settle();
      total=310;
      await q('.terminal-latest').onclick();await settle();
      assert.ok(q('#terminal-output').textContent.endsWith('row 309'),'Latest must not wait for the next poll');
      assert.equal(q('.terminal-latest').hidden,true);
    """)


def test_history_text_survives_review_and_edit_rerenders():
    run("""
      paged=true;total=300;tailHistory=true;viewHeight=400;rowHeight=20;
      context.OrreryMobileTerminal.close();await open();
      await q('.terminal-older').onclick();await settle();
      const p=q('#terminal-output'),shown=p.textContent,rows=shown.split(String.fromCharCode(10)).length;
      const field=q('#terminal-text');field.value='history draft';field.oninput();
      await button('Review input').onclick();await settle();
      assert.equal(q('#terminal-output').textContent,shown,'Review keeps the history body');
      button('Edit').onclick();await settle();
      assert.equal(q('#terminal-output').textContent,shown,'Edit keeps the history body');
      await q('.terminal-older').onclick();await settle();
      assert.ok(q('#terminal-output').textContent.endsWith('row 299'));
      assert.ok(q('#terminal-output').textContent.split(String.fromCharCode(10)).length>rows,'the next page continues from the first');
    """)


def test_a_changed_choice_tries_the_new_shape_again():
    run("""
      paged=false;viewHeight=400;rowHeight=20;
      context.OrreryMobileTerminal.close();await open();
      assert.equal(q('.terminal-older').hidden,true);
      paged=true;total=300;tailHistory=true;choiceSuffix='zzzz';
      doc.hidden=true;doc.events.visibilitychange();
      doc.hidden=false;doc.events.visibilitychange();await settle();
      const tail=previewCalls().at(-1);
      assert.equal(tail.payload.lines,44,'a new choice starts with the new shape');
      assert.equal(q('.terminal-older').hidden,false);
    """)


def test_a_first_page_from_the_old_choice_is_discarded_after_reconnect():
    run("""
      paged=true;total=300;tailHistory=true;viewHeight=400;rowHeight=20;
      context.OrreryMobileTerminal.close();await open();
      holdPage=true;
      const pending=q('.terminal-older').onclick();
      await settle();
      assert.equal(typeof releasePage,'function');
      failTail=true;await tick();await tick();
      failTail=false;total=310;choiceSuffix='zzzz';await tick();await settle();
      const p=q('#terminal-output'),shown=p.textContent,rows=shown.split(String.fromCharCode(10)).length;
      assert.ok(shown.endsWith('row 309'),'the new choice tail is shown');
      assert.equal(q('.terminal-latest').hidden,true);
      holdPage=false;releasePage();await pending;await settle();
      assert.equal(p.textContent,shown,'the old choice page is dropped');
      assert.equal(p.textContent.split(String.fromCharCode(10)).length,rows);
    """)


def test_latest_works_while_a_page_is_pending_and_does_not_jump_first():
    run("""
      paged=true;total=300;tailHistory=true;viewHeight=400;rowHeight=20;
      context.OrreryMobileTerminal.close();await open();
      await q('.terminal-older').onclick();await settle();
      const p=q('#terminal-output'),older=q('.terminal-older'),latest=q('.terminal-latest');
      p.scrollTop=120;p.events.scroll();
      const top=p.scrollTop,shown=p.textContent;
      holdPage=true;
      const page=older.onclick();
      await settle();
      assert.equal(latest.disabled,false,'Latest stays available during a page');
      holdPreview=true;
      await latest.onclick();await settle();
      assert.equal(p.scrollTop,top,'Latest must not jump to the old history bottom');
      assert.equal(p.textContent,shown);
      holdPage=false;releasePage();await page;await settle();
      holdPreview=false;releasePreview();await settle();
      assert.ok(p.textContent.endsWith('row 299'));
      assert.equal(latest.hidden,true);
    """)
