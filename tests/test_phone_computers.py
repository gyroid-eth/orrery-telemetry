"""Switching the Android host must not silently discard a draft or interrupt a send."""
import subprocess
from pathlib import Path
from mobile_reader_browser import phone


def test_android_switch_guard():
    html = (Path(__file__).parents[1] / 'dashboard/mobile/mobile.js').read_text()
    guard = html[html.index('function computerState('):html.index('function computerState(') + 3000].split('\n}', 1)[0] + '\n}'
    subprocess.run(['node', '-e', guard + """
      const assert=require('node:assert/strict'),window={},document={querySelectorAll:()=>[]};
      let draft=false;
      const hasUnsentLoss=()=>draft;
      window.OrreryMobileTerminal={computerState:()=> 'clear'};
      assert.equal(computerState(), 'clear');
      draft=true;
      assert.equal(computerState(), 'draft');
      window.OrreryMobileTerminal.computerState=()=> 'sending';
      assert.equal(computerState(), 'sending');
      window.OrreryMobileTerminal.computerState=()=> 'voice';
      assert.equal(computerState(), 'voice');
      window.OrreryStickers={sending:()=>true};
      assert.equal(computerState(), 'sending');
    """], check=True)


def test_only_bound_apps_offer_the_switch(phone):
    client, js, wait, _ = phone
    js("OrreryMobileTerminal.close()")
    wait("!document.querySelector('#terminal-sheet').open")
    assert not js("!!document.querySelector('#switch-computer')")
    js("""window.requests=[];window.prompt=(...args)=>requests.push(args);
          OrreryComputers.bind();OrreryComputers.bind()""")
    assert js("document.querySelectorAll('#switch-computer').length") == 1
    assert js("OrreryComputers.state()") == 'clear'
    js("document.querySelector('#spawn-task').value='draft'")
    assert js("OrreryComputers.state()") == 'draft'
    js("document.documentElement.dataset.demo='on'")
    wait("document.querySelector('#switch-computer').title==='Switch computer'")
    x, y = js("""(()=>{const r=document.querySelector('#switch-computer').getBoundingClientRect();
                       return [r.x+r.width/2,r.y+r.height/2]})()""")
    for kind in ('mousePressed', 'mouseReleased'):
        client.call('Input.dispatchMouseEvent', type=kind, x=x, y=y, button='left', clickCount=1)
    assert js("requests.some(([what])=>what==='orrery:computers')")
    assert js("document.querySelector('.mobile-header-actions').getBoundingClientRect().right<=innerWidth")
