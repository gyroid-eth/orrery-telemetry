import json
import time
import pytest
from mobile_reader_browser import phone

HIDE="window.pwaHidden=true;Object.defineProperty(document,'hidden',{configurable:true,get:()=>pwaHidden});document.dispatchEvent(new Event('visibilitychange'))"
SHOW="pwaHidden=false;document.dispatchEvent(new Event('visibilitychange'))"


def test_loading_preview_resumes_after_background(phone):
    _,js,wait,state=phone
    state['events'].append(dict(id='file-extra',kind='tool',role='assistant',text='Read',files=[dict(ref='a'*32,kind='file',label='notes.md')],ts=''))
    wait("document.querySelector('.previewable')!==null",8)
    js("window.realFetch=fetch;window.releasePreview=null;window.fetch=async(...a)=>{const r=await realFetch(...a);if(String(a[0]).startsWith('/view/conversation/preview'))await new Promise((resolve,reject)=>{releasePreview=resolve;a[1].signal.addEventListener('abort',()=>reject(new DOMException('Aborted','AbortError')),{once:true})});return r};document.querySelector('.previewable').click()")
    wait('releasePreview!==null')
    js(HIDE)
    js("window.fetch=realFetch;"+SHOW)
    wait("document.querySelector('#terminal-text')?.disabled===false")
    state['events'].append(dict(id='after-resume',kind='text',role='assistant',text='Healthy record after resume',ts=''))
    wait("document.querySelector('[data-id=after-resume]')!==null",8)
    value=js("document.querySelector('.conversation-preview-status').textContent")
    print('PREVIEW_AFTER_HEALTHY_POLL',value)
    assert value!='Loading preview…','aborted preview still looks busy and is never restarted'
    assert js("document.querySelector('.conversation-preview-markdown')?.textContent")=='File contents'
    assert len([url for url in state['get_calls'] if url.startswith('/view/conversation/preview')])==2


def test_reload_does_not_silently_replace_fresh_identity_with_same_name(phone):
    client,js,wait,state=phone
    identity=dict(mail_instance_id='a'*32,mail_agent_id=7)
    state['snapshot']['agents'][0].update(identity)
    state['targets']=[dict(choice='legacy-choice',name='SampleAgent',pane_label='Window 0 · pane 0',revision='fixture-revision')]
    client.call('Page.reload',ignoreCache=True)
    wait("typeof OrreryMobileTerminal!=='undefined'&&document.querySelector('body>header>span').textContent==='History · Terminal'&&OrreryMobileIdentity.forName('SampleAgent')!==null")
    # Select the original fresh identity explicitly before testing a reload.
    js("OrreryMobileTerminal.open('SampleAgent',OrreryMobileIdentity.forName('SampleAgent'))")
    wait("document.querySelector('#terminal-text')?.disabled===false")
    assert js("JSON.parse(sessionStorage.getItem('orrery-mobile-view-v1')).mail_agent_id")==7
    identity2=dict(mail_instance_id='b'*32,mail_agent_id=8)
    state['snapshot']['agents'][0].update(identity2)
    state['targets']=[dict(choice='different-agent-choice',name='SampleAgent',pane_label='Window 0 · pane 0',revision='different-agent-revision',**identity2)]
    before=len(state['calls'])
    client.call('Page.reload',ignoreCache=True)
    wait("typeof OrreryMobileTerminal!=='undefined'&&document.querySelector('body>header>span').textContent==='History · Terminal'")
    time.sleep(.4)
    requests=[p for op,p in state['calls'][before:] if op=='targets']
    print('AUTO_REOPEN_TARGETS',requests)
    assert not requests,'reload opened a new I/A using only the old display name'


def test_pagehide_clears_draft_and_receipt_but_close_removes_resume_key(phone):
    _,js,wait,state=phone
    js("document.querySelector('#terminal-text').value='Ephemeral text';document.querySelector('#terminal-text').dispatchEvent(new Event('input'));dispatchEvent(new PageTransitionEvent('pagehide'))")
    wait("!document.querySelector('#terminal-sheet').open")
    assert js("document.querySelector('#terminal-sheet').textContent===''&&sessionStorage.getItem('orrery-mobile-view-v1')!==null")
    js("OrreryMobileTerminal.open('SampleAgent')")
    wait("document.querySelector('#terminal-text')!==null")
    assert js("document.querySelector('#terminal-text').value==='' ")
    js('OrreryMobileTerminal.close()')
    assert js("sessionStorage.getItem('orrery-mobile-view-v1')===null")


def test_fresh_saved_identity_is_not_reopened_as_legacy_by_name(phone):
    client,js,wait,state=phone
    # A prior fresh launch's persisted selection; this page now serves legacy API31.
    js("dispatchEvent(new PageTransitionEvent('pagehide'));sessionStorage.setItem('orrery-mobile-view-v1',JSON.stringify({agent:'SampleAgent',tab:'terminal',mail_instance_id:'a'.repeat(32),mail_agent_id:7}))")
    before=len(state['calls'])
    client.call('Page.reload',ignoreCache=True)
    wait("typeof OrreryMobileTerminal!=='undefined'&&document.querySelector('body>header>span').textContent==='History · Terminal'")
    time.sleep(.3)
    requests=[p for op,p in state['calls'][before:] if op=='targets']
    print('FRESH_TO_LEGACY',requests)
    assert not requests,'fresh I/A was discarded and the same name was reopened through legacy'


@pytest.mark.parametrize('which',['instance','agent'])
def test_one_changed_fresh_identity_field_prevents_restore(phone,which):
    client,js,wait,state=phone
    saved=dict(agent='SampleAgent',tab='conversation',mail_instance_id='a'*32,mail_agent_id=7)
    current=dict(mail_instance_id='b'*32 if which=='instance' else 'a'*32,mail_agent_id=8 if which=='agent' else 7)
    state['snapshot']['agents'][0].update(current)
    state['targets']=[dict(choice='legacy-choice',name='SampleAgent',pane_label='Window 0 · pane 0',revision='fixture-revision')]
    js('dispatchEvent(new PageTransitionEvent("pagehide"));sessionStorage.setItem("orrery-mobile-view-v1",'+json.dumps(json.dumps(saved))+')')
    before=len(state['calls']);client.call('Page.reload',ignoreCache=True)
    wait("typeof OrreryMobileTerminal!=='undefined'&&OrreryMobileIdentity?.forName('SampleAgent')!==null&&document.querySelector('body>header>span').textContent==='History · Terminal'")
    time.sleep(.2)
    assert not js("document.querySelector('#terminal-sheet').open")
    assert not any(op=='targets' for op,p in state['calls'][before:])
    assert js("sessionStorage.getItem('orrery-mobile-view-v1')===null")


@pytest.mark.parametrize('close',['preview','unmount'])
def test_retried_preview_late_response_cannot_restore_after_close(phone,close):
    _,js,wait,state=phone
    state['events'].append(dict(id='edge-file',kind='tool',role='assistant',text='Read',files=[dict(ref='a'*32,kind='file',label='edge.md')],ts=''))
    wait("document.querySelector('.previewable')!==null",8)
    js("document.querySelector('.conversation-tool-group')?.click();window.realFetch=fetch;window.previewReleases=[];window.fetch=async(...a)=>{const r=await realFetch(...a);if(String(a[0]).startsWith('/view/conversation/preview'))await new Promise(resolve=>previewReleases.push(resolve));return r};document.querySelector('.previewable').focus();document.querySelector('.previewable').click()")
    wait('previewReleases.length===1');js(HIDE);js(SHOW);wait('previewReleases.length===2')
    if close=='preview':js("document.querySelector('.conversation-preview-close').click()")
    else:js('OrreryMobileTerminal.close()')
    js('previewReleases.forEach(f=>f());new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))')
    assert js("document.querySelector('.conversation-preview')===null")
    if close=='preview':assert js("document.activeElement.classList.contains('previewable')")
    else:assert js("document.querySelector('#terminal-sheet').textContent===''")


def test_stale_snapshot_before_capability_does_not_open_targets_for_reassigned_name(phone):
    client, js, wait, state = phone
    old_id = dict(mail_instance_id='a'*32, mail_agent_id=7)
    new_id = dict(mail_instance_id='b'*32, mail_agent_id=8)
    # Stale snapshot still carries the OLD identity matching sessionStorage,
    # while the server has already reassigned the name to new_id.
    state['snapshot']['agents'][0].update(old_id)
    state['snapshot']['sources']['agents'] = dict(status='stale', observed_at=time.time() - 60, age_seconds=60)
    state['targets'] = [dict(choice='new-choice', name='SampleAgent', pane_label='Window 0 · pane 0',
                             revision='new-revision', **new_id)]
    # Delay /view/terminal so the stale /view/snapshot arrives before capability resolves.
    client.call('Page.addScriptToEvaluateOnNewDocument', source="""
      const _origFetch = window.fetch.bind(window);
      window.fetch = async (u, o) => {
        if (String(u) === '/view/terminal') await new Promise(r => setTimeout(r, 350));
        return _origFetch(u, o);
      };
    """)
    js("dispatchEvent(new PageTransitionEvent('pagehide'));sessionStorage.setItem('orrery-mobile-view-v1',"+json.dumps(json.dumps(dict(agent='SampleAgent', tab='conversation', **old_id)))+")")
    before = len(state['calls'])
    client.call('Page.reload', ignoreCache=True)
    wait("typeof OrreryMobileTerminal!=='undefined'&&document.querySelector('body>header>span').textContent==='History · Terminal'")
    time.sleep(0.5)
    assert not any(op == 'targets' for op, _ in state['calls'][before:])
    assert not js("document.querySelector('#terminal-sheet')?.open && document.querySelector('#terminal-text')?.disabled === false")


def test_completed_preview_stays_and_checks_the_file_at_most_once(phone):
    _,js,wait,state=phone
    state['events'].append(dict(id='completed-file',kind='tool',role='assistant',text='Read',files=[dict(ref='a'*32,kind='file',label='done.md')],ts=''))
    wait("document.querySelector('.previewable')!==null",8)
    js("document.querySelector('.previewable').click()")
    wait("document.querySelector('.conversation-preview-markdown')!==null")
    js("window.keptPreview=document.querySelector('.conversation-preview')")
    before=len([u for u in state['get_calls'] if u.startswith('/view/conversation/preview')])
    js(HIDE);js(SHOW)
    wait("document.querySelector('#terminal-text')?.disabled===false")
    assert js("document.querySelector('.conversation-preview')===keptPreview&&keptPreview.querySelector('.conversation-preview-markdown').textContent==='File contents'")
    # Returning may look once for a newer file. The same text keeps the open page.
    time.sleep(1)
    assert len([u for u in state['get_calls'] if u.startswith('/view/conversation/preview')])<=before+1
    assert js("document.querySelector('.conversation-preview')===keptPreview")


def test_fresh_saved_identity_is_checked_when_phone_sending_is_disabled(phone):
    client,js,wait,state=phone
    state['snapshot']['agents'][0].update(mail_instance_id='b'*32,mail_agent_id=8)
    js("dispatchEvent(new PageTransitionEvent('pagehide'));sessionStorage.setItem('orrery-mobile-view-v1',JSON.stringify({agent:'SampleAgent',tab:'conversation',mail_instance_id:'a'.repeat(32),mail_agent_id:7}))")
    client.call('Page.addScriptToEvaluateOnNewDocument',source="""const realFetch=fetch;window.fetch=async(u,o)=>{const r=await realFetch(u,o);if(u!=='/view/terminal')return r;const d=await r.json();d.api=31;d.supported='legacy-managed-pane';d.enabled=false;return new Response(JSON.stringify(d),{headers:{'Content-Type':'application/json'}})};""")
    client.call('Page.reload',ignoreCache=True)
    wait("typeof OrreryMobileTerminal!=='undefined'&&document.querySelector('body>header>span').textContent==='History enabled'&&OrreryMobileIdentity.forName('SampleAgent')!==null")
    time.sleep(.3)
    print('READ_ONLY_RESTORED',js("document.querySelector('#terminal-sheet').open"),'CURRENT_ID',js("OrreryMobileIdentity.forName('SampleAgent')"))
    assert not js("document.querySelector('#terminal-sheet').open"),'disabling phone input bypassed the saved fresh identity check'


@pytest.mark.parametrize('mode',['disabled','legacy'])
@pytest.mark.parametrize('roster',['same','other','no_identity'])
def test_saved_identity_rule_survives_mode_changes_and_repeated_reload(phone,mode,roster):
    client,js,wait,state=phone
    saved=dict(agent='SampleAgent',tab='conversation',mail_instance_id='a'*32,mail_agent_id=7)
    if roster!='no_identity':
        state['snapshot']['agents'][0].update(mail_instance_id=('a' if roster=='same' else 'b')*32,mail_agent_id=7 if roster=='same' else 8)
    js('dispatchEvent(new PageTransitionEvent("pagehide"));sessionStorage.setItem("orrery-mobile-view-v1",'+json.dumps(json.dumps(saved))+')')
    if mode=='disabled':
        client.call('Page.addScriptToEvaluateOnNewDocument',source="""const realFetch=fetch;window.fetch=async(u,o)=>{const r=await realFetch(u,o);if(u!=='/view/terminal')return r;const d=await r.json();d.api=31;d.supported='legacy-managed-pane';d.enabled=false;return new Response(JSON.stringify(d),{headers:{'Content-Type':'application/json'}})};""")
    for _ in range(2):
        before=len(state['calls'])
        client.call('Page.reload',ignoreCache=True)
        wait("typeof OrreryMobileTerminal!=='undefined'&&document.querySelector('body>header>span').textContent==="+json.dumps('History enabled' if mode=='disabled' else 'History · Terminal')+"&&document.querySelector('#snapshot-note').textContent.startsWith('Snapshot observed')")
        if roster=='same':
            wait("document.querySelector('#terminal-sheet').open")
            assert js("JSON.parse(sessionStorage.getItem('orrery-mobile-view-v1'))")==saved,'re-saving must retain I/A even with sending off or legacy API'
        else:
            time.sleep(.2)
            assert not js("document.querySelector('#terminal-sheet').open")
            assert not any(op=='targets' for op,_ in state['calls'][before:])


def test_live_identity_unlocks_before_slow_snapshot_and_closes_if_full_snapshot_disagrees(phone):
    client, js, wait, state = phone
    old_id = dict(mail_instance_id='a'*32, mail_agent_id=7)
    new_id = dict(mail_instance_id='a'*32, mail_agent_id=9)
    state['snapshot']['agents'][0].update(new_id)
    state['targets'] = [dict(choice='old-choice', name='SampleAgent', pane_label='Window 0 · pane 0',
                             revision='old-revision', **old_id)]
    client.call('Page.addScriptToEvaluateOnNewDocument', source="""
      window.__snapRelease = null;
      window.__idCalls = 0;
      const _origFetch = window.fetch.bind(window);
      window.fetch = async (u, o) => {
        const s = String(u);
        if (s.startsWith('/view/snapshot')) {
          if (!window.__snapGate) {
            window.__snapGate = new Promise(r => { window.__snapRelease = r; });
          }
          await window.__snapGate;
          return _origFetch(u, o);
        }
        if (s.startsWith('/view/agent-identity?')) {
          window.__idCalls += 1;
          return new Response(JSON.stringify({ok:true, found:true, name:'SampleAgent',
            mail_instance_id:""" + json.dumps(old_id['mail_instance_id']) + """, mail_agent_id:7}),
            {status:200, headers:{'Content-Type':'application/json'}});
        }
        return _origFetch(u, o);
      };
    """)
    js("dispatchEvent(new PageTransitionEvent('pagehide'));sessionStorage.setItem('orrery-mobile-view-v1',"+json.dumps(json.dumps(dict(agent='SampleAgent', tab='conversation', **old_id)))+")")
    before = len(state['calls'])
    client.call('Page.reload', ignoreCache=True)
    # Sending unlocks while /view/snapshot is STILL blocked!
    wait("document.querySelector('#terminal-sheet')?.open && document.querySelector('#terminal-text')?.disabled === false", 8)
    assert js("window.__idCalls") == 1
    assert any(op == 'targets' for op, _ in state['calls'][before:])
    # When the full snapshot arrives with a different mail_agent_id for the same name, close conversation too.
    js("window.__snapRelease()")
    wait("document.querySelector('#terminal-sheet')?.open === false", 8)


@pytest.mark.parametrize('case', ['found_false', 'error_503', 'mismatch'])
def test_live_identity_failure_or_mismatch_keeps_sending_closed(phone, case):
    client, js, wait, state = phone
    old_id = dict(mail_instance_id='a'*32, mail_agent_id=7)
    state['snapshot']['agents'][0].update(old_id)
    state['snapshot']['sources']['agents'] = dict(status='stale', observed_at=time.time() - 60, age_seconds=60)
    state['targets'] = [dict(choice='old-choice', name='SampleAgent', pane_label='Window 0 · pane 0',
                             revision='old-revision', **old_id)]
    if case == 'found_false':
        resp_js = "new Response(JSON.stringify({ok:true, found:false}), {status:200, headers:{'Content-Type':'application/json'}})"
    elif case == 'error_503':
        resp_js = "new Response(JSON.stringify({ok:false, error:'identity_unavailable'}), {status:503, headers:{'Content-Type':'application/json'}})"
    else:
        resp_js = "new Response(JSON.stringify({ok:true, found:true, name:'SampleAgent', mail_instance_id:'" + 'b'*32 + "', mail_agent_id:99}), {status:200, headers:{'Content-Type':'application/json'}})"
    client.call('Page.addScriptToEvaluateOnNewDocument', source=f"""
      window.__idCalls = 0;
      const _origFetch = window.fetch.bind(window);
      window.fetch = async (u, o) => {{
        if (String(u).startsWith('/view/agent-identity?')) {{
          window.__idCalls += 1;
          return {resp_js};
        }}
        return _origFetch(u, o);
      }};
    """)
    js("dispatchEvent(new PageTransitionEvent('pagehide'));sessionStorage.setItem('orrery-mobile-view-v1',"+json.dumps(json.dumps(dict(agent='SampleAgent', tab='conversation', **old_id)))+")")
    before = len(state['calls'])
    client.call('Page.reload', ignoreCache=True)
    wait("typeof OrreryMobileTerminal!=='undefined'&&window.__idCalls>=1", 8)
    time.sleep(0.4)
    assert js("window.__idCalls") == 1
    assert not any(op == 'targets' for op, _ in state['calls'][before:])
    assert not js("document.querySelector('#terminal-sheet')?.open && document.querySelector('#terminal-text')?.disabled === false")
    if case == 'mismatch':
        assert js("document.querySelector('#terminal-sheet')?.open") is False


@pytest.mark.parametrize('case', ['verified', 'reassigned', 'duplicate', 'hidden_during_verify'])
def test_terminal_tab_fast_identity_guards(phone, case):
    client, js, wait, state = phone
    old_id = dict(mail_instance_id='a'*32, mail_agent_id=7)
    state['snapshot']['agents'][0].update(old_id)
    state['snapshot']['sources']['agents'] = dict(status='stale', observed_at=time.time() - 60, age_seconds=60)
    state['targets'] = [dict(choice='old-choice', name='SampleAgent', pane_label='Window 0 · pane 0',
                             revision='old-revision', **old_id)]
    if case == 'verified':
        body_js = f"JSON.stringify({{ok:true, found:true, name:'SampleAgent', mail_instance_id:'{old_id['mail_instance_id']}', mail_agent_id:7}})"
        delay_js = ""
    elif case == 'reassigned':
        body_js = f"JSON.stringify({{ok:true, found:true, name:'SampleAgent', mail_instance_id:'{'b'*32}', mail_agent_id:99}})"
        delay_js = ""
    elif case == 'duplicate':
        body_js = "JSON.stringify({ok:true, found:false})"
        delay_js = ""
    else:
        body_js = f"JSON.stringify({{ok:true, found:true, name:'SampleAgent', mail_instance_id:'{old_id['mail_instance_id']}', mail_agent_id:7}})"
        delay_js = "await new Promise(r => { window.__releaseId = r; });"
    client.call('Page.addScriptToEvaluateOnNewDocument', source=f"""
      window.__idCalls = 0;
      const _origFetch = window.fetch.bind(window);
      window.fetch = async (u, o) => {{
        if (String(u).startsWith('/view/agent-identity?')) {{
          window.__idCalls += 1;
          {delay_js}
          return new Response({body_js}, {{status:200, headers:{{'Content-Type':'application/json'}}}});
        }}
        return _origFetch(u, o);
      }};
    """)
    js("dispatchEvent(new PageTransitionEvent('pagehide'));sessionStorage.setItem('orrery-mobile-view-v1',"+json.dumps(json.dumps(dict(agent='SampleAgent', tab='terminal', **old_id)))+")")
    before = len(state['calls'])
    client.call('Page.reload', ignoreCache=True)
    wait("typeof OrreryMobileTerminal!=='undefined'&&window.__idCalls>=1", 8)
    if case == 'verified':
        wait("document.querySelector('#terminal-sheet')?.open && document.querySelector('#terminal-text')?.disabled === false", 8)
        assert js("window.__idCalls") == 1
        assert any(op == 'targets' for op, _ in state['calls'][before:])
    elif case == 'hidden_during_verify':
        js(HIDE)
        js("window.__releaseId && window.__releaseId()")
        time.sleep(0.3)
        assert not any(op == 'targets' for op, _ in state['calls'][before:])
        assert not js("document.querySelector('#terminal-sheet')?.open && document.querySelector('#terminal-text')?.disabled === false")
    else:
        time.sleep(0.35)
        assert js("window.__idCalls") == 1
        assert not any(op == 'targets' for op, _ in state['calls'][before:])
        assert not js("document.querySelector('#terminal-sheet')?.open && document.querySelector('#terminal-text')?.disabled === false")
        if case == 'reassigned':
            assert js("document.querySelector('#terminal-sheet')?.open") is False
