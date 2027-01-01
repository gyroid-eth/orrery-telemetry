"""Real Chrome/SW/permission and real local store; only Push service is fake."""
import base64
import json
import os
from pathlib import Path
import subprocess
import time
from types import SimpleNamespace

import pytest

import mobile_reader_browser as browser
from test_mobile_push import env, DEMO_NAME_CASES  # Local receiver and private temp store.
from dashboard.mobile_push import demo_name

ROOT=Path(__file__).resolve().parents[1]


@pytest.fixture
def phone_push(monkeypatch,env):
    if not os.environ.get('ORRERY_CDP_URL'):pytest.skip('ORRERY_CDP_URL required')
    env.service.call('remove',{'subscription':env.sub})
    original=browser.ThreadingHTTPServer
    calls=[]
    def server(address,parent):
        class Handler(parent):
            def do_GET(self):
                if self.path=='/view/push':return self.send(env.service.capability())
                return super().do_GET()
            def do_POST(self):
                if self.path.startswith('/view/push/'):
                    value=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                    op=self.path.rsplit('/',1)[-1];calls.append(op)
                    return self.send(env.service.call(op,value))
                return super().do_POST()
        return original(address,Handler)
    monkeypatch.setattr(browser,'ThreadingHTTPServer',server)
    fixture=browser.phone.__wrapped__(SimpleNamespace(param=(390,844)))
    client,js,wait,state=next(fixture)
    origin=js('location.origin')
    try:
        client.call('Browser.setPermission',permission={'name':'notifications'},setting='granted',origin=origin)
        # Real permission and SW registration; synthetic provider avoids any FCM
        # registration or publication. The real backend validates/stores it.
        js("window.testSubJSON="+json.dumps(env.sub))
        js("""(()=>{window.pushPermissionCalls=0;window.pushSubscribeCalls=0;window.pushUnsubscribed=0;
          const original=Notification.requestPermission.bind(Notification);
          Notification.requestPermission=(...args)=>{pushPermissionCalls++;return original(...args)};
          window.testPushSub=null;
          PushManager.prototype.getSubscription=async()=>window.testPushSub;
          PushManager.prototype.subscribe=async()=>{pushSubscribeCalls++;return window.testPushSub={toJSON:()=>window.testSubJSON,unsubscribe:async()=>{window.testPushSub=null;pushUnsubscribed++;return true}};};
        })()""")
        def click(selector):
            if selector == '.reader-push-bell':
                click('.reader-more')
                wait("document.querySelector('.reader-push-bell').offsetWidth>0")
            point=js("(()=>{const r=document.querySelector("+json.dumps(selector)+").getBoundingClientRect();return {x:r.x+r.width/2,y:r.y+r.height/2}})()")
            client.call('Input.dispatchMouseEvent',type='mousePressed',button='left',clickCount=1,**point)
            client.call('Input.dispatchMouseEvent',type='mouseReleased',button='left',clickCount=1,**point)
        env.browser_state=state
        yield client,js,wait,click,env,calls
    finally:
        client.call('Browser.setPermission',permission={'name':'notifications'},setting='prompt',origin=origin)
        js("navigator.serviceWorker.getRegistration('/').then(r=>r?.unregister())")
        fixture.close()


def capture(client,name):
    directory=os.environ.get('MOBILE_PUSH_CAPTURE_DIR')
    if directory:
        target=Path(directory);target.mkdir(parents=True,exist_ok=True)
        (target/(name+'.png')).write_bytes(base64.b64decode(client.call('Page.captureScreenshot',format='png')['data']))


@pytest.mark.parametrize('theme',['dark','light'])
def test_reader_bell_permission_local_subscription_options_and_remove(phone_push,theme):
    client,js,wait,click,env,calls=phone_push
    js("document.documentElement.dataset.colorTheme="+json.dumps(theme))
    if theme=='light':
        js((ROOT/'dashboard/theme_core.js').read_text())
        js("Object.entries(AgentStackColorThemeCore.deriveWarmPaperLightTheme().cssVariables).forEach(([k,v])=>document.documentElement.style.setProperty(k,v))")
    assert js('pushPermissionCalls')==0
    click('.reader-push-bell');wait("document.querySelector('.push-enable')&&!document.querySelector('.push-enable').disabled")
    assert js('pushPermissionCalls')==0 and not env.service.devices
    capture(client,theme+'-before-enable')
    click('.push-enable');wait("document.querySelector('.push-enabled')!==null")
    assert js('pushPermissionCalls')==js('pushSubscribeCalls')==1 and len(env.service.devices)==1
    assert not js("document.querySelector('[data-setting=previews]').checked")
    click('[data-setting=finished]');wait("document.querySelector('.push-message').textContent==='Saved for this phone.'")
    assert js("document.querySelector('.reader-push-bell').getAttribute('aria-pressed')")=='true'
    click('[data-setting=previews]');wait("document.querySelector('[data-setting=previews]').checked&&!document.querySelector('[data-setting=previews]').disabled")
    assert next(iter(env.service.devices.values()))['previews'] is True
    capture(client,theme+'-enabled')
    click('.push-head button');wait("document.querySelector('.push-sheet')===null")
    capture(client,theme+'-bell-on')
    click('.reader-push-bell');wait("document.querySelector('.push-disable')&&!document.querySelector('.push-disable').disabled")
    click('.push-disable');wait("document.querySelector('.push-enable')!==null")
    assert not env.service.devices and js('pushUnsubscribed')==1
    assert calls.count('save')==3 and calls.count('remove')==1 and not env.state['calls']


@pytest.mark.parametrize('roster_problem',['missing','duplicate','retired','stale'])
def test_notification_waits_for_fresh_unique_nonretired_roster(roster_problem):
    fixture=browser.phone.__wrapped__(SimpleNamespace(param=(390,844)))
    client,js,wait,state=next(fixture)
    try:
        js('OrreryMobileTerminal.close(true);sessionStorage.clear()')
        original=state['snapshot']['agents'];source=state['snapshot']['sources']['agents']
        if roster_problem=='missing':state['snapshot']['agents']=[]
        elif roster_problem=='duplicate':state['snapshot']['agents']=original*2
        elif roster_problem=='retired':original[0]['retired']=True
        else:source['status']='stale'
        # Use the normal snapshot entry point, not a synthetic notification
        # dispatcher that bypasses Reader startup/identity validation.
        js("location.hash='notify=SampleAgent';document.querySelector('#time-window').dispatchEvent(new Event('input'))")
        wait("document.querySelector('#observed').textContent!=='Unknown'")
        # Poll completion is observed via its graph data, including stale source.
        wait("OrreryMobileIdentity.roster()===null" if roster_problem=='stale' else
             "document.querySelector('#graph-reader-status').textContent==='That agent is no longer available.'")
        assert not js("document.querySelector('#terminal-sheet').open")
        assert js('location.hash')=='#notify=SampleAgent'
        state['snapshot']['agents']=original;original[0]['retired']=False;source['status']='available'
        js("document.querySelector('#time-window').dispatchEvent(new Event('input'))")
        wait("document.querySelector('#terminal-sheet').open&&location.hash===''")
        js('history.back()');wait("!document.querySelector('#terminal-sheet').open")
        js('OrreryMobileTerminal.restore()');assert not js("document.querySelector('#terminal-sheet').open")
        assert js('location.hash')==''
    finally:fixture.close()


@pytest.mark.parametrize('delayed',['capabilities','roster'])
@pytest.mark.parametrize('theme',['dark','light'])
def test_notification_cold_open_waits_for_reader_and_roster(monkeypatch,delayed,theme):
    # Review proof: a fast roster used to consume the hash before capability
    # checks completed; also cover the reverse response order.
    original=browser.ThreadingHTTPServer;gate={'delay':False}
    def server(address,parent):
        class Handler(parent):
            def do_GET(self):
                paths={'/view/history','/view/terminal'} if delayed=='capabilities' else {'/view/snapshot'}
                if gate['delay'] and self.path.split('?')[0] in paths:time.sleep(1.5)
                return super().do_GET()
        return original(address,Handler)
    monkeypatch.setattr(browser,'ThreadingHTTPServer',server)
    fixture=browser.phone.__wrapped__(SimpleNamespace(param=(390,844)))
    client,js,wait,state=next(fixture)
    try:
        js('OrreryMobileTerminal.close(true);sessionStorage.clear()');gate['delay']=True
        client.call('Page.navigate',url=js('location.origin')+'/?cold=1#notify=SampleAgent')
        wait("typeof OrreryMobileTerminal!=='undefined'")
        assert js('location.hash')=='#notify=SampleAgent' and not js("document.querySelector('#terminal-sheet').open")
        wait("document.querySelector('#terminal-sheet').open&&location.hash===''")
        wait("document.querySelector('[data-id=question]')!==null")
        js('document.fonts.ready')
        js('document.documentElement.dataset.colorTheme='+json.dumps(theme))
        if theme=='light':
            js((ROOT/'dashboard/theme_core.js').read_text())
            js("Object.entries(AgentStackColorThemeCore.deriveWarmPaperLightTheme().cssVariables).forEach(([k,v])=>document.documentElement.style.setProperty(k,v))")
        capture(client,theme+'-cold-'+delayed+'-reader-open')
        wait("document.querySelector('#terminal-text')?.disabled===false",8)  # the delayed target check has answered
        assert sum(op=='targets' for op,_ in state['calls'])==2  # initial fixture + notification
    finally:fixture.close()


def test_notification_reload_discards_existing_input_draft():
    # Preserve the review's documented existing navigation behavior. The worker
    # navigates to a URL, so this does not persist a private draft in storage.
    fixture=browser.phone.__wrapped__(SimpleNamespace(param=(390,844)))
    client,js,wait,state=next(fixture)
    try:
        js("document.querySelector('.reader-input-bar button').click()")
        wait("document.querySelector('#terminal-text')!==null&&!document.querySelector('#terminal-text').disabled")
        js("(()=>{const e=document.querySelector('#terminal-text');e.value='Unsaved review draft';e.dispatchEvent(new Event('input',{bubbles:true}));})()")
        assert js("document.querySelector('#terminal-text').value")=='Unsaved review draft'
        client.call('Page.navigate',url=js('location.origin')+'/#notify=SampleAgent')
        wait("document.querySelector('#terminal-sheet').open&&location.hash===''",timeout=12)
        assert not js("document.body.textContent.includes('Unsaved review draft')")
        assert js("document.querySelector('#terminal-text')?.value||''")!='Unsaved review draft'
    finally:fixture.close()


def test_notification_opens_the_reader_without_waiting_for_the_next_snapshot():
    fixture=browser.phone.__wrapped__(SimpleNamespace(param=(390,844)))
    client,js,wait,state=next(fixture)
    try:
        js("OrreryMobileTerminal.close()")
        wait("!document.querySelector('#terminal-sheet').open&&history.state?.orreryConversation!==true")
        # Put the next regular snapshot 13 seconds away.
        js("OrreryMobileAgents.refresh()")
        client.call('Page.navigate',url=js('location.origin')+'/#notify=SampleAgent')
        wait("document.querySelector('#terminal-sheet').open&&location.hash===''",timeout=4)
        assert js("OrreryMobileTerminal.current()")=='SampleAgent'
    finally:fixture.close()


def test_service_worker_only_notifies_and_clicks_same_origin(tmp_path):
    # Exercise the actual worker handlers without publishing or OS delivery.
    script="""const fs=require('fs'),vm=require('vm'),assert=require('assert');
    const handlers={},shown=[],opened=[],navigation=[];
    const self={location:{origin:'https://fixture.example.ts.net:9443'},addEventListener:(n,h)=>handlers[n]=h,
      registration:{showNotification:async(t,o)=>shown.push([t,o])},clients:{matchAll:async()=>[],openWindow:async u=>opened.push(u)}};
    const context=vm.createContext(Object.assign(self,{self,URL,importScripts(url){
      assert.equal(url,'/demo-mask.js');
      if(process.env.ORRERY_DEMO_BRIDGE_ROOT)
        vm.runInContext(fs.readFileSync(process.env.ORRERY_DEMO_BRIDGE_ROOT+'/demo_mask.js','utf8'),context);
      else self.OrreryDemoMask={create:({words})=>({mask:s=>words.includes(s)?'*'.repeat(s.length):s})};
    }}));
    vm.runInContext(fs.readFileSync(process.argv[2],'utf8'),context);
    (async()=>{let pending;handlers.push({data:{json:()=>({title:'Agent — Reply needed',body:'Question',tag:'a'.repeat(32),agent:'SampleAgent',url:'https://evil.test'})},waitUntil:p=>pending=p});await pending;
      assert.equal(shown.length,1);handlers.notificationclick({notification:{data:shown[0][1].data,close(){}},waitUntil:p=>pending=p});await pending;
      assert.equal(opened[0],'https://fixture.example.ts.net:9443/#notify=SampleAgent');
      self.clients.matchAll=async()=>[{url:'https://fixture.example.ts.net:9443/',navigate:async u=>navigation.push(u),focus:async()=>{}}];
      handlers.notificationclick({notification:{data:{agent:'SampleAgent'},close(){}},waitUntil:p=>pending=p});await pending;
      assert.equal(navigation.length,1);assert(!handlers.fetch);
      handlers.notificationclick({notification:{data:{agent:'https://evil.test'},close(){}},waitUntil:p=>pending=p});
      assert.equal(opened.length,1);
      handlers.push({data:{json:()=>({title:'Agent@laptop',kind:'sticker',body:'Question',tag:'c'.repeat(32),agent:'SampleAgent',machine:'laptop'})},waitUntil:p=>pending=p});await pending;
      handlers.notificationclick({notification:{data:shown.pop()[1].data,close(){}},waitUntil:p=>pending=p});await pending;
      assert.equal(navigation.pop(),'https://fixture.example.ts.net:9443/#notify=SampleAgent@laptop');
      handlers.push({data:{json:()=>({title:'Agent',body:'',tag:'d'.repeat(32),agent:'SampleAgent',machine:'x/y'})},waitUntil:p=>pending=p});
      assert.equal(shown.length,1);
      handlers.push({data:{json:()=>({title:'Agent',body:'😀'.repeat(600),tag:'b'.repeat(32),agent:'SampleAgent'})},waitUntil:p=>pending=p});await pending;
      assert.equal(shown.length,2);
      handlers.push({data:{json:()=>({title:'Machine resources',kind:'model',body:'Loaded · verified',tag:'f'.repeat(32)})},waitUntil:p=>pending=p});await pending;
      const data=shown.pop()[1].data;assert.equal(data.kind,'model');assert(!data.agent);
      handlers.notificationclick({notification:{data,close(){}},waitUntil:p=>pending=p});await pending;
      assert.equal(navigation.length,1); // No navigation away from a draft.
      self.clients.matchAll=async()=>[];
      handlers.notificationclick({notification:{data,close(){}},waitUntil:p=>pending=p});await pending;
      assert.equal(opened.pop(),'https://fixture.example.ts.net:9443/');
      const rules={hosts:[],words:[]};
      self.caches={has:async key=>key==='orrery.mobile.demo-on',match:async()=>({json:async()=>rules})};
      async function notify(extra,title,body){
        handlers.push({data:{json:()=>({title:'SampleAgent — Reply needed',body:'Private text',agent:'SampleAgent',tag:'e'.repeat(32),...extra})},waitUntil:p=>pending=p});
        await pending;
        const [heading,opts]=shown.pop();assert.equal(heading,title);assert.equal(opts.body,body);
        assert.equal(opts.data.agent,'SampleAgent'+(extra.machine?'@'+extra.machine:''));
      }
      await notify({},'SampleAgent — Reply needed','Question');
      await notify({body:'Approval requested'},'SampleAgent — Reply needed','Approval requested');
      await notify({machine:'lab',kind:'sticker',title:'SampleAgent@lab — Work finished'},'SampleAgent@*** — Work finished','Work finished');
      await notify({title:'SampleAgent — Work finished'},'SampleAgent — Work finished','');
      await notify({title:'******Agent — Reply needed'},'******Agent — Reply needed','Question');
      rules.words.push('SampleAgent');
      await notify({},'*********** — Reply needed','Question');
      vm.runInContext('self.OrreryDemoMask=undefined',context);
      await notify({},'ORRERY','New notification');
      self.caches.has=async()=>false;
      await notify({},'SampleAgent — Reply needed','Private text');
      console.log('worker delivery and same-origin click PASS');
    })().catch(e=>{console.error(e);process.exit(1)});
    """
    path=tmp_path/'worker-check.cjs';path.write_text(script)
    done=subprocess.run(['node',str(path),str(ROOT/'dashboard/mobile/push-sw.js')],capture_output=True,text=True)
    assert done.returncode==0,done.stderr


def set_demo(env,js,wait,on,words=None):
    if not os.environ.get('ORRERY_DEMO_BRIDGE_ROOT'):
        pytest.skip('paired desktop scripts required')
    env.browser_state['demo']=dict(version=1,supported=True,on=on,words=(words or ['Orchid']) if on else [],
                                   identity=dict(users=['viewer'],hosts=['viewer-host']) if on else None)
    env.state['demo']=on
    js('OrreryMobileDemo.refresh()')
    wait("document.documentElement.dataset.demoSync==='ready'&&window.OrreryDemo?.on==="+str(on).lower())


@pytest.mark.parametrize('theme',['dark','light'])
def test_demo_changes_no_setting(phone_push,theme):
    client,js,wait,click,env,calls=phone_push
    if theme=='light':
        js((ROOT/'dashboard/theme_core.js').read_text())
        js("document.documentElement.dataset.colorTheme='light';Object.entries(AgentStackColorThemeCore.deriveWarmPaperLightTheme().cssVariables).forEach(([k,v])=>document.documentElement.style.setProperty(k,v))")
    set_demo(env,js,wait,True)
    assert js("document.querySelector('#terminal-title').textContent")=='SampleAgent'
    click('.reader-push-bell');wait("document.querySelector('.push-enable:not([disabled])')!==null")
    assert js('pushPermissionCalls')==0
    assert not js("document.querySelector('.push-sheet').textContent.includes('paused in Demo')")
    click('.push-enable');wait("document.querySelector('.push-enabled')!==null")
    assert js('pushPermissionCalls')==js('pushSubscribeCalls')==1
    click('[data-setting=reply_needed]');wait("document.querySelector('.push-message').textContent==='Saved for this phone.'")
    click('[data-setting=finished]');wait("document.querySelector('.reader-push-bell').getAttribute('aria-pressed')==='true'")
    assert next(iter(env.service.devices.values()))['reply_needed'] is False
    # The setting works as it does without Demo. Only its description differs.
    preview="document.querySelector('[data-setting=previews]')"
    note=lambda:js(preview+".closest('label').querySelector('small').textContent")
    for on in (True,False):
        set_demo(env,js,wait,on)
        wait(preview+".closest('label').querySelector('small').textContent.includes('Demo')==="+str(on).lower())
        assert note()==('Not shown while Demo is on.' if on else 'Show a short part of questions and replies')
        for checked in (True,False):
            click('[data-setting=previews]');wait(preview+".checked==="+str(checked).lower()+"&&!"+preview+".disabled")
            assert next(iter(env.service.devices.values()))['previews'] is checked
            capture(client,theme+('-demo' if on else '')+'-preview-'+str(checked).lower())
    click('[data-setting=previews]');wait(preview+".checked&&!"+preview+".disabled")
    saves=calls.count('save');set_demo(env,js,wait,True)
    assert js(preview+".checked") and calls.count('save')==saves
    assert not env.state['calls']


def test_demo_notification_name_matches_phone_mask_and_keeps_raw_route(phone_push):
    client,js,wait,click,env,calls=phone_push
    set_demo(env,js,wait,True,['SampleAgent'])
    wait("document.querySelector('#terminal-title').textContent==='***********'")
    click('.reader-push-bell');wait("document.querySelector('.push-agent').textContent==='***********'")
    wait("document.querySelector('.push-enable:not([disabled])')!==null")
    click('.push-enable');wait("document.querySelector('.push-enabled')!==null")
    device=next(iter(env.service.devices.values()))
    click('[data-setting=finished]');wait("document.querySelector('.reader-push-bell').getAttribute('aria-pressed')==='true'")
    assert list(device['agents'].values())==['SampleAgent']
    for name,settings,expected in DEMO_NAME_CASES:
        identity={**settings.get('identity',{}),'words':settings.get('words',[])}
        shown=js('OrreryDemoMask.create('+json.dumps(identity)+').mask('+json.dumps(name)+')')
        assert shown==expected==demo_name(name,dict(on=True,**settings))
    capture(client,'demo-name-masked')
    assert not env.state['calls']


def test_bell_waits_while_this_computer_gets_the_parts(phone_push):
    client,js,wait,click,env,calls=phone_push
    ready,env.service.ready=env.service.ready,lambda:False
    env.service.preparing=lambda:True
    click('.reader-push-bell')
    wait("document.querySelector('.push-message')?.textContent.startsWith('Getting notifications ready')")
    assert js("document.querySelector('.push-enable').disabled")
    capture(client,'preparing')
    env.service.ready=ready
    wait("!document.querySelector('.push-enable').disabled")
    assert js("document.querySelector('.push-message').textContent")=='' and js('pushPermissionCalls')==0
    js("document.querySelector('.push-head button').click()")
    env.service.ready,env.service.preparing=lambda:False,lambda:False
    click('.reader-push-bell')
    wait("document.querySelector('.push-message')?.textContent.startsWith('Notifications are not ready on this computer.')")
    capture(client,'not-ready')
    env.service.ready=ready


@pytest.mark.parametrize('demo',[False,True])
def test_notification_opens_an_agent_on_another_computer(demo):
    if demo and not os.environ.get('ORRERY_DEMO_BRIDGE_ROOT'):pytest.skip('paired desktop demo script required')
    fixture=browser.phone.__wrapped__(SimpleNamespace(param=(390,844)))
    client,js,wait,state=next(fixture)
    machine=lambda slug,local:dict(id='m-'+slug,slug=slug,name=slug,peer_id=slug,isLocal=local,state='connected',color='#888888',shareable=True)
    try:
        if demo:state['demo']=dict(version=1,supported=True,on=True,words=['Remote'],identity=dict(users=[],hosts=['laptop']))
        # The same name also runs here: the machine decides.
        state['peer_snapshot']=dict(configured=True,version=1,machines=[machine('here',True),machine('laptop',False)],messages=[],
            agents=[dict(name='SampleAgent',isLocal=False,machine_id='m-laptop',machine_slug='laptop',qualified_name='SampleAgent@laptop',
                         running=True,state='run',act_state='question',retired=False,shareable=True)])
        js("OrreryMobileTerminal.close(true);sessionStorage.clear()")
        client.call('Page.navigate',url=js('location.origin')+'/?cold=1#notify=SampleAgent@laptop')
        wait("typeof OrreryMobileTerminal!=='undefined'&&document.querySelector('#terminal-sheet').open&&location.hash===''",timeout=15)
        assert js("OrreryMobileTerminal.current()")=='SampleAgent@laptop'
        wait_until=time.monotonic()+5
        while time.monotonic()<wait_until and not any('/view/peer-relay/laptop/view/conversation' in p for p in state['get_calls']):time.sleep(.05)
        assert any('/view/peer-relay/laptop/view/conversation' in p for p in state['get_calls'])
    finally:fixture.close()


def test_late_roster_of_another_computer_does_not_replace_what_was_opened_since():
    fixture=browser.phone.__wrapped__(SimpleNamespace(param=(390,844)))
    client,js,wait,state=next(fixture)
    machine=lambda slug,local:dict(id='m-'+slug,slug=slug,name=slug,peer_id=slug,isLocal=local,state='connected',color='#888888',shareable=True)
    page=lambda machines,agents:dict(configured=True,version=1,machines=machines,agents=agents,messages=[])
    try:
        state['peer_snapshot']=page([machine('here',True)],[])
        js("OrreryMobileTerminal.close(true);sessionStorage.clear()")
        client.call('Page.navigate',url=js('location.origin')+'/?cold=1#notify=Remote@laptop')
        wait("typeof OrreryMobileTerminal!=='undefined'&&OrreryMobileTerminal.inputAvailable()&&OrreryMobileAgent.forName('SampleAgent')",timeout=15)
        js("OrreryMobileTerminal.open('SampleAgent')")
        wait("document.querySelector('#terminal-text')?.disabled===false")
        js("(()=>{const e=document.querySelector('#terminal-text');e.value='Unsent words';e.dispatchEvent(new Event('input',{bubbles:true}));})()")
        state['peer_snapshot']=page([machine('here',True),machine('laptop',False)],
            [dict(name='Remote',isLocal=False,machine_id='m-laptop',machine_slug='laptop',qualified_name='Remote@laptop',
                  running=True,state='run',act_state='question',retired=False,shareable=True)])
        js("OrreryMobileAgents.refresh()")
        wait("OrreryMobileProfile.target('Remote@laptop')?.isRemote",timeout=20)
        time.sleep(.5)
        assert js("OrreryMobileTerminal.current()")=='SampleAgent' and js("document.querySelector('#terminal-text').value")=='Unsent words'
    finally:fixture.close()


def test_settings_notifications_share_reader_subscription(phone_push):
    _,js,wait,click,env,calls=phone_push
    js("""OrreryMobileTerminal.close();window.q=s=>document.querySelector(s);
        q('#home-more').click();q('[data-home=settings]').click();
        q('[data-page=notifications]').click()""")
    wait("q('.push-inline .push-enable:not(:disabled)')!==null")
    assert js("q('#preferences select').value")=='SampleAgent'
    click('.push-enable')
    wait("q('.push-enabled')!==null")
    assert js("[...q('.push-inline').querySelectorAll('input,select')].map(x=>x.dataset.setting||'agent')")==[
        'reply_needed','previews','finished','agent']
    js("""window.oldFetch=fetch;window.fetch=(url,...args)=>url==='/view/push/save'?
        new Promise(resolve=>window.finishSave=()=>resolve(oldFetch(url,...args))):oldFetch(url,...args)""")
    click('[data-setting=finished]')
    assert js("q('#preferences select').disabled")
    js('finishSave();window.fetch=oldFetch')
    wait("!q('#preferences select').disabled&&q('.push-message').textContent==='Saved for this phone.'")
    js("q('#home-settings-back').click();q('#home-shade').click();OrreryMobileTerminal.open('SampleAgent')")
    wait("q('.reader-push-bell')?.ariaPressed==='true'")
    assert calls.count('save')==2
