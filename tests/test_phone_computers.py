"""Switching the Android host must not silently discard a draft or interrupt a send."""
import subprocess
import pytest
from pathlib import Path
from mobile_reader_browser import phone
from test_sticker_swipe_browser import Deck


@pytest.mark.parametrize('outage', ['lost', 'asleep', 'timeout'])
def test_unconfirmed_sticker_allows_confirmed_switch(phone, outage):
    deck = Deck(phone, answer=0)
    deck.rest()
    deck.js("""(()=>{
        const send=window.fetch;
        window.fetch=(url,opts)=>{
          if(url!=='/view/stickers/reply')return send(url,opts);
          return new Promise((resolve,reject)=>{
            window.disconnect=()=>reject(new TypeError('offline'));
            opts.signal.onabort=()=>reject(opts.signal.reason);
          });
        };
        const timeout=AbortSignal.timeout.bind(AbortSignal);
        AbortSignal.timeout=ms=>timeout(ms===18000?1200:ms);
    })()""")
    deck.tap('.sticker-ok')
    deck.wait('!!window.disconnect')
    assert deck.js('OrreryComputers.state()') == 'draft'
    if outage == 'lost':
        deck.js('disconnect()')
    elif outage == 'asleep':
        deck.js("window.fetch=async()=>{throw Error('asleep')};disconnect()")
    deck.wait("document.querySelector('.sticker-notice')?.textContent.includes('Unconfirmed')")
    assert deck.js('OrreryComputers.state()') == 'draft'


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
      assert.equal(computerState(), 'draft');
      window.OrreryMobileTerminal.computerState=()=> 'voice';
      assert.equal(computerState(), 'draft');
      draft=false;
      window.OrreryMobileTerminal.computerState=()=> 'clear';
      window.orreryLaunching=()=>true;
      assert.equal(computerState(), 'draft');
    """], check=True)


@pytest.mark.parametrize('app', ['browser', 'old', 'current'])
def test_computer_request_before_deferred_scripts(phone, app):
    client, js, wait, _ = phone
    client.call('Page.addScriptToEvaluateOnNewDocument', source="""
        window.prompts=[];
        window.prompt=what=>prompts.push(what);
        if('%s'!=='browser')window.__orreryPush={};
        document.addEventListener('readystatechange',()=>{
          if(document.readyState!=='interactive')return;
          window.beforeMobile=!window.OrreryComputers?.state;
          if('%s'==='current')window.OrreryComputers?.bind();
        });
    """ % (app, app))
    client.call('Page.reload')
    wait("window.beforeMobile && !!window.OrreryComputers?.state")
    assert js("document.querySelectorAll('#switch-computer').length") == int(app == 'current')
    assert js("prompts.includes('orrery:maskComputers')") == (app == 'current')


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
    wait("document.querySelector('#switch-computer').title.startsWith('Switch computer')")
    for selector in ('#home-more', '[data-home=computer]'):
        wait(f"document.querySelector('{selector}')?.offsetWidth>0")
        x, y = js(f"""(()=>{{const r=document.querySelector('{selector}').getBoundingClientRect();
                            return [r.x+r.width/2,r.y+r.height/2]}})()""")
        assert js(f"document.querySelector('{selector}').getBoundingClientRect().right<=innerWidth")
        for kind in ('mousePressed', 'mouseReleased'):
            client.call('Input.dispatchMouseEvent', type=kind, x=x, y=y, button='left', clickCount=1)
    assert js("""(()=>{const pos=JSON.parse(requests.find(([what])=>what==='orrery:computers')[1]);
      return pos.right>0 && pos.right<1 && pos.top>0 && pos.top<1 && pos.theme===document.documentElement.dataset.colorTheme})()""")
