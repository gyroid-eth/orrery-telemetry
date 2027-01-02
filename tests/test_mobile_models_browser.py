"""Real phone controls against synthetic inventory and roster replies."""
import json
import os

import pytest

from mobile_reader_browser import phone


def tap(client, js, selector):
    if selector in ('#model-open', '#mobile-theme') and js("!document.querySelector('#phone-home').hidden"):
        if js("document.querySelector('#home-menu').hidden"):
            tap(client, js, '#home-more')
            js("Promise.all(document.querySelector('#home-menu').getAnimations().map(a=>a.finished))")
        if selector == '#mobile-theme':
            tap(client, js, '[data-home=settings]')
            tap(client, js, '[data-page=display]')
            selector = '[data-choice=light]'
        else:
            if js("document.querySelector('[data-choice=light]')?.offsetWidth"):
                tap(client, js, '#home-settings-back')
            if not js("document.querySelector('#home-settings').hidden"):
                tap(client, js, '#home-settings-back')
            selector = '[data-home=resources]'
    x, y = js("""(()=>{
      const el=document.querySelector(%s);
      el.scrollIntoView({block:'nearest'});
      const box=el.getBoundingClientRect();
      return [box.x+box.width/2, box.y+box.height/2];
    })()""" % json.dumps(selector))
    for event in ('mousePressed', 'mouseReleased'):
        client.call('Input.dispatchMouseEvent', type=event, x=x, y=y, button='left', clickCount=1)


def inventory():
    models = [
        dict(id='Ripple', phase='ready', slots=[0], users=[dict(name='Vega', state='working')],
             review=dict(operation='unload', blocked='Agent working or activity unknown.')),
        dict(id='Alder', phase='ready', slots=[1], users=[dict(name='Luna',state='waiting')],
             review=dict(operation='unload', token='a'*64, drops=['Alder'], restore=True)),
        dict(id='架空の長いモデル名と長い文脈を持つ日本語モデル・試験用', phase='loading',
             slots=[2], users=[], elapsed=32),
        dict(id='Kite', phase='idle', slots=[], users=[], review=dict(operation='load', token='d'*64,drops=[])),
    ]+[dict(id='Dune-'+str(i),phase='idle',slots=[],users=[],no_action_reason='manual_load_unsupported') for i in range(8)]
    return dict(inventory=[dict(label='Loft',provider='test',url_index=0,inflight=0,models=models,
               gpus=[dict(label='Cobalt',total=24576,used=n*1024,util=n*3) for n in [18,12,9,0]])])


def prepare(phone):
    client, js, wait, state = phone
    js('OrreryMobileTerminal.close()')
    wait("!document.querySelector('#terminal-sheet').open")
    assert js('document.querySelector("#model-open").hidden')
    assert not any('/model-inventory' in p or 'machine-resources.js' in p for p in state['get_calls'])
    state['inventory']=inventory()
    return client,js,wait,state


def refresh(js):
    js('OrreryMobileAgents.refresh()')


@pytest.mark.parametrize('mode',['light','dark'])
def test_phone_inventory(phone,mode):
    client,js,wait,state=prepare(phone)
    state['snapshot']['model_inventory']=True
    refresh(js)
    wait("!document.querySelector('#model-open').hidden",12)
    if js('document.documentElement.dataset.colorTheme')!=mode:
        tap(client,js,'#mobile-theme')
    wait('document.documentElement.dataset.colorTheme==='+repr(mode))
    assert not any('/model-inventory' in p for p in state['get_calls'])
    tap(client,js,'#model-open')
    wait("document.querySelectorAll('.model-gpu').length===4")
    assert js("document.querySelectorAll('.model-item').length")==12
    assert js("document.querySelectorAll('.model-row button').length")==2
    assert js("document.querySelector('#model-sheet').scrollWidth<=390")
    assert 'Agent working' not in js("document.querySelector('#model-list').textContent")
    assert 'Vega · working' in js("document.querySelector('#model-list').textContent")
    assert js("[...document.querySelectorAll('#model-sheet button,#model-open')].every(b=>!b.offsetWidth||Math.min(b.offsetWidth,b.offsetHeight)>=44)")
    tap(client,js,'#model-list summary')
    wait("document.querySelector('details[open] .model-row button')!==null")
    js("document.fonts.ready")
    tap(client,js,'.model-row button')
    wait("document.querySelector('.model-review')?.innerText.includes('Luna · waiting')")
    assert not state.get('controls')
    if mode=='light':
        js("Promise.all(document.getAnimations().filter(a=>a.animationName==='model-reveal').map(a=>a.finished))")
    tap(client,js,'.model-actions button:last-child')
    wait("document.querySelector('#model-list').innerText.includes('Checking activity')")
    tap(client,js,'#model-close')
    wait("!document.querySelector('#model-sheet').open")
    state['snapshot']['model_results']=[dict(ticket='b'*32,message='Unloaded · verified',phase='done')]
    refresh(js)
    wait("document.querySelector('#model-result').textContent.includes('verified')",12)
    assert state['controls']==[('/view/model-control',{'token':'a'*64})]


def reopen_immediately(js):
    # Reopen before the browser dispatches the previous dialog's close event.
    js("""new Promise(resolve=>{
        const sheet=document.querySelector('#model-sheet');
        sheet.addEventListener('close',()=>resolve(true),{once:true});
        document.querySelector('#model-close').click();
        document.querySelector('#model-open').click();
    })""")


def test_reopen_discards_unconfirmed_load(phone):
    client,js,wait,state=prepare(phone)
    state['snapshot']['model_inventory']=True
    refresh(js)
    wait("!document.querySelector('#model-open').hidden")
    tap(client,js,'#model-open')
    wait("!!document.querySelector('#model-list summary')")
    tap(client,js,'#model-list summary')
    tap(client,js,'#model-list details button')
    wait("!!document.querySelector('.model-review')")
    reopen_immediately(js)
    assert js("document.querySelector('#model-sheet').open && !!document.querySelector('#model-list summary')")
    assert js("!document.querySelector('.model-review')")
    assert not state.get('controls')


@pytest.mark.parametrize('remote',[False,True])
@pytest.mark.parametrize('stage',['open','review','loading','submit','progress'])
def test_model_sheet_survives_roster_gap(phone,remote,stage):
    client,js,wait,state=prepare(phone)
    snap=state['snapshot']
    machine=dict(id='peer-harbor',slug='harbor',name='Harbor',isLocal=False,shareable=True)
    if remote:
        state['peer_snapshot']=dict(configured=True,version=1,machines=[machine],agents=[],messages=[])
        state['peer_inventory']=state['inventory']

    def roster(status,enabled=True):
        source=machine if remote else snap
        if enabled and status=='available':
            source['model_inventory']=True
        else:
            source.pop('model_inventory',None)
        # Advance the ordinary inventory and peer polls without sleeping between snapshots.
        js("window.realNow??=Date.now;window.offset=(window.offset||0)+6000;Date.now=()=>realNow()+offset")
        if remote:
            machine.update(name=status,connection=dict(state='offline' if status=='unavailable' else 'connected',
                                                        directory_stale=status=='stale'))
            refresh(js)
            wait(f"OrreryMobileProfile.machines()[0]?.machine==='{status}'")
        else:
            snap['sources']['agents']=dict(snap['sources']['agents'],status=status)
            refresh(js)
            wait(f"OrreryMobileProfile.rosterObservation().status==='{status}'")

    roster('available')
    wait("!document.querySelector('#model-open').hidden")
    tap(client,js,'#model-open')
    wait("!!document.querySelector('.model-host')")
    if stage!='open':
        tap(client,js,'#model-list summary')
        tap(client,js,'#model-list details button')
        wait("!!document.querySelector('.model-review')")
    if stage=='loading':
        state['inventory']['job']=dict(ticket='b'*32,model='Kite',phase='load',message='Loading',elapsed=12)
        tap(client,js,'.model-actions button:last-child')
        wait("document.querySelector('#model-list').innerText.includes('Loading · 12s')")
    for status in ('unavailable','stale','available'):
        roster(status)
        assert js("document.querySelector('#model-sheet').open && !document.querySelector('#model-open').hidden")
        assert js("!!document.querySelector('.model-host')")
        assert js("!!document.querySelector('#model-list .model-stale')")==(status!='available')
        if stage=='progress' and status=='unavailable':
            job=state['inventory']['job']=dict(ticket='b'*32,model='Kite',phase='load',message='Loading',elapsed=12)
            tap(client,js,'.model-actions button:last-child')
            wait("document.querySelector('.model-stale')?.innerText.includes('Loading · 12s')")
            job.update(elapsed=18)
            roster('stale')
            wait("document.querySelector('.model-stale')?.innerText.includes('Loading · 18s')")
            job.update(phase='done',message='Loaded · verified')
            roster('unavailable')
            wait("document.querySelector('.model-stale')?.innerText.includes('Kite · Loaded · verified')")
            assert 'Kite · Loaded · verified' in js("document.querySelector('#model-result').textContent")
            reopen_immediately(js)
            wait("document.querySelector('.model-stale')?.innerText.includes('Kite · Loaded · verified')")
        if stage=='submit':
            if status=='unavailable':
                state['control_status']=503
                tap(client,js,'.model-actions button:last-child')
            wait("document.querySelector('#model-list').innerText.includes('Result unknown.')")
        if stage=='review':
            assert js("!!document.querySelector('.model-review')")
        if stage=='loading':
            assert 'Loading · 12s' in js("document.querySelector('#model-list').innerText")
    if stage=='review':
        tap(client,js,'.model-actions button:last-child')
        wait("document.querySelector('#model-list').innerText.includes('Checking activity')")
    if stage=='loading':
        result=dict(ticket='b'*32,model='Kite',phase='done',message='Loaded · verified')
        state['inventory']['job']=result
        (machine if remote else snap)['model_results']=[result]
        roster('available')
        wait("document.querySelector('#model-list').innerText.includes('Kite · Loaded · verified')")
    path='/view/peer-relay/harbor/api/model-control' if remote else '/view/model-control'
    assert state.get('controls',[])==([] if stage=='open' else [(path,{'token':'d'*64})])
    roster('available',enabled=False)
    wait("document.querySelector('#model-open').hidden && !document.querySelector('#model-sheet').open")


def test_ready_without_controls(phone):
    client,js,wait,state=prepare(phone)
    server=state['inventory']['inventory'][0]
    server.update(users_unknown=True,models=server['models'][:2])
    for model in server['models']:
        del model['review']
    server['models'][0]['users']=[]
    state['snapshot']['model_inventory']=True
    refresh(js)
    wait("!document.querySelector('#model-open').hidden",12)
    tap(client,js,'#model-open')
    wait("document.querySelector('.model-host')?.textContent.includes('Users unknown')")
    assert js("[...document.querySelectorAll('.model-row strong + div')].map(el=>el.textContent)")==[
        'Ready','Ready · Luna · waiting']


def test_phone_empty_and_back(phone):
    client,js,wait,state=prepare(phone)
    state['inventory']['inventory'][0].update(models=[],gpus=[])
    state['snapshot']['model_inventory']=True
    refresh(js)
    wait("!document.querySelector('#model-open').hidden",12)
    tap(client,js,'#model-open')
    wait("document.querySelector('#model-list').textContent.includes('Unknown')")
    js('history.back()')
    wait("!document.querySelector('#model-sheet').open")
    tap(client,js,'#model-open')
    for event in ('mousePressed','mouseReleased'):
        client.call('Input.dispatchMouseEvent',type=event,x=35,y=35,button='left',clickCount=1)
    wait("!document.querySelector('#model-sheet').open")


def test_peer_load_unknown_no_retry(phone):
    client,js,wait,state=prepare(phone)
    state['peer_snapshot']=dict(configured=True,version=1,machines=[
        dict(id='peer-harbor',slug='harbor',name='Harbor',isLocal=False,model_inventory=True,
             shareable=True,connection=dict(state='connected')),
        dict(id='peer-mail',slug='mail',name='Post',isLocal=False,shareable=True)
    ],agents=[],messages=[])
    state['control_status']=503
    js('location.reload()')
    wait("document.querySelector('#model-open')?.hidden===false",15)
    tap(client,js,'#model-open')
    wait("document.querySelector('.model-host')?.textContent.includes('harbor')")
    tap(client,js,'#model-list summary')
    tap(client,js,'#model-list details button')
    wait("document.querySelector('.model-actions')!==null")
    tap(client,js,'.model-actions button:last-child')
    wait("document.querySelector('#model-result').textContent.includes('unknown')")
    tap(client,js,'#model-close')
    wait("!document.querySelector('#model-sheet').open")
    tap(client,js,'#model-open')
    wait("document.querySelector('.model-host')!==null")
    assert state['controls']==[('/view/peer-relay/harbor/api/model-control',{'token':'d'*64})]
    assert not any('/mail/api/model-inventory' in p for p in state['get_calls'])


def test_changed_while_reviewing_and_demo(phone):
    if not os.environ.get('ORRERY_DEMO_BRIDGE_ROOT'):
        pytest.skip('paired desktop scripts required')
    client,js,wait,state=prepare(phone)
    state['snapshot']['model_inventory']=True
    state['demo']=dict(version=1,supported=True,on=True,words=['Alder','Luna'],identity=dict(users=['demo'],hosts=[]))
    state.update(control_status=409,control={'message':'Activity or impact changed. Review again.'})
    refresh(js)
    js("OrreryMobileDemo.refresh().then(()=>true)")
    wait("!document.querySelector('#model-open').hidden&&window.OrreryDemo?.on&&document.documentElement.dataset.demoSync==='ready'",12)
    tap(client,js,'#model-open')
    wait("document.querySelector('.model-row button')!==null")
    tap(client,js,'.model-row button')
    wait("document.querySelector('.model-review')?.innerText.includes('waiting')")
    text=js("document.querySelector('.model-review').innerText")
    assert 'Alder' not in text and 'Luna' not in text
    model=state['inventory']['inventory'][0]['models'][1]
    model.update(users=[dict(name='Luna',state='working')],
                 review=dict(operation='unload',blocked='Agent working or activity unknown.'))
    tap(client,js,'.model-actions button:last-child')
    wait("document.querySelector('#model-list').innerText.includes('Review again.')&&!document.querySelector('.model-row button:not(details button)')")
    assert len(state['controls'])==1


def test_draft_survives_model_sheet(phone):
    client,js,wait,state=phone
    state.update(inventory=inventory(),workspace=True)
    state['snapshot']['model_inventory']=True
    refresh(js)
    wait("!document.querySelector('#model-open').hidden",12)
    tap(client,js,'#terminal-sheet .reader-more')
    tap(client,js,'#terminal-sheet [aria-label="Add SampleAgent to the workspace"]')
    wait("document.querySelector('.workspace-picker').open")
    tap(client,js,'.workspace-picker .workspace-commit')
    wait("document.querySelector('.workspace-reader-frame')?.contentDocument?.querySelector('[data-id=question]')&&document.querySelector('.workspace-reader-frame').contentDocument.querySelector('#terminal-text')?.disabled===false",12)
    js("""window.field=document.querySelector('.workspace-reader-frame').contentDocument.querySelector('#terminal-text');
       field.value='Unsent';field.dispatchEvent(new Event('input',{bubbles:true}))""")
    client.call('Emulation.setTouchEmulationEnabled', enabled=True, maxTouchPoints=1)

    def tap_reader(target):
        point = js("""(() => {
            const frame=document.querySelector('.workspace-reader-frame'), doc=frame.contentDocument;
            const button=%s;
            button.scrollIntoView({block:'nearest'});
            const box=button.getBoundingClientRect(), origin=frame.getBoundingClientRect();
            return {x:origin.left+box.left+box.width/2,y:origin.top+box.top+box.height/2};
        })()""" % target)
        client.call('Input.dispatchTouchEvent', type='touchStart', touchPoints=[point])
        client.call('Input.dispatchTouchEvent', type='touchEnd', touchPoints=[])

    tap_reader("doc.querySelector('.reader-more')")
    wait("document.querySelector('.workspace-reader-frame').contentDocument.querySelector('.reader-tools:popover-open')?.offsetWidth>0")
    tap_reader("[...doc.querySelectorAll('.reader-tools button')].find(b=>b.textContent==='Graph and agent panes')")
    wait("document.querySelector('.workspace-options').offsetWidth>0")
    tap(client,js,'.workspace-options')
    js("[...document.querySelectorAll('.workspace-menu button')].find(b=>b.textContent==='Machine resources').click()")
    wait("document.querySelector('.model-row')!==null")
    js('history.back()')
    wait("!document.querySelector('#model-sheet').open")
    assert js("document.querySelector('.workspace-reader-frame').contentDocument.querySelector('#terminal-text').value")=='Unsent'


@pytest.mark.parametrize('phone',[(360,800)],indirect=True)
def test_two_machines_and_invalid_review(phone):
    client,js,wait,state=prepare(phone)
    state['snapshot']['model_inventory']=True
    state['peer_snapshot']=dict(configured=True,version=1,machines=[
        dict(id='peer-harbor',slug='harbor',name='Harbor',isLocal=False,model_inventory=True,
             shareable=True,connection=dict(state='connected'))],agents=[],messages=[])
    local=state['inventory']['inventory'][0]
    local.update(models=[local['models'][i] for i in (0,1,3)],gpus=local['gpus'][:2])
    local['models'][1]['review']['drops']=['Missing']
    state['peer_inventory']=dict(
        job=dict(phase='load',model='Reed',server=['test',0],message='Loading',elapsed=32),
        inventory=[dict(label='Studio',provider='test',url_index=0,inflight=0,
                        models=[dict(id='Reed',phase='loading',users=[],slots=[0],elapsed=32)],
                        gpus=[dict(label='Onyx',total=24576,used=9216,util=34)])])
    js('location.reload()')
    wait("document.querySelector('#model-open')?.hidden===false",15)
    wait("document.querySelector('#terminal-sheet')?.open===false")
    tap(client,js,'#model-open')
    wait("document.querySelectorAll('.model-host').length===2",12)
    tap(client,js,'#model-list summary')
    js('document.fonts.ready')
    assert js("document.querySelector('#model-sheet').scrollWidth<=360")
    assert js("document.querySelector('#model-list').innerText.includes('Loading 32s')")
    tap(client,js,'.model-row button')
    assert js("!document.querySelector('.model-review')")
    local['models'][1]['review']['drops']=['Alder']
    local['models'][1]['users'][0]['name']='Birch'
    refresh(js)
    wait("document.querySelector('#model-list').textContent.includes('Birch')",12)
    assert not state.get('controls')


def test_review_identifies_each_server_and_uses_its_token(phone):
    client,js,wait,state=prepare(phone)
    state['snapshot']['model_inventory']=True
    state['peer_snapshot']=dict(configured=True,version=1,machines=[
        dict(id='peer-harbor',slug='harbor',name='Harbor',isLocal=False,model_inventory=True,
             shareable=True,connection=dict(state='connected'))],agents=[],messages=[])
    for key,tokens in [('inventory','ab'),('peer_inventory','cd')]:
        state[key]=dict(inventory=[dict(label='Studio',provider='test',url_index=i,gpus=[],
            models=[dict(id='Alder',phase='idle',users=[],slots=[],
                         review=dict(operation='load',token=t*64,drops=[]))]) for i,t in enumerate(tokens)])
    js('location.reload()')
    wait("document.querySelector('#model-open')?.hidden===false",15)
    tap(client,js,'#model-open')
    wait("document.querySelectorAll('.model-host').length===4",12)
    titles=[]
    for pc in (1,2):
        for server in (1,2):
            selector=f'#model-list>div:nth-child({pc}) section:nth-of-type({server})'
            tap(client,js,selector+' summary')
            tap(client,js,selector+' .model-row button')
            wait("!!document.querySelector('.model-review')")
            heading=js(f"document.querySelector('{selector} .model-host b').textContent")
            title=js("document.querySelector('.model-review strong').textContent")
            assert title=='Load Alder on '+heading+'?'
            titles.append(title)
            if len(titles)<4:
                tap(client,js,'.model-actions button:first-child')
                tap(client,js,selector+' summary')
    assert len(set(titles))==4
    tap(client,js,'.model-actions button:last-child')
    wait("document.querySelector('#model-list').textContent.includes('Checking activity')")
    assert state['controls']==[('/view/peer-relay/harbor/api/model-control',{'token':'d'*64})]


@pytest.mark.parametrize('lost',[False,True])
def test_own_receipt_and_current_job_are_distinct(phone,lost):
    client,js,wait,state=prepare(phone)
    state['snapshot']['model_inventory']=True
    refresh(js)
    wait("!document.querySelector('#model-open').hidden",12)
    tap(client,js,'#model-open')
    wait("!!document.querySelector('.model-host')")
    tap(client,js,'#model-list summary')
    tap(client,js,'#model-list details button')
    state['control_status']=503 if lost else 202
    state['inventory']['job']=dict(ticket='b'*32,model='Kite',phase='done',message='Loaded · verified')
    tap(client,js,'.model-actions button:last-child')
    wait("document.querySelector('#model-result').textContent.includes("+repr('unknown' if lost else 'verified')+")")
    if lost:
        wait("document.querySelector('#model-list').innerText.includes('verified')")
    assert 'Kite' in js("document.querySelector('#model-result').textContent")
    state['inventory']['job']=dict(ticket='c'*32,model='Alder',phase='error',message='Activity or impact changed. Review again.')
    js("""Object.defineProperty(document,'hidden',{value:true,configurable:true});
        document.dispatchEvent(new Event('visibilitychange'));
        delete document.hidden;
        document.dispatchEvent(new Event('visibilitychange'));""")
    wait("document.querySelector('#model-list').innerText.includes('Review again.')",12)
    text=js("document.querySelector('#model-list').innerText")
    assert 'Alder · Activity or impact changed.' in text and 'verified' not in text
    assert ('Kite · Controller unavailable. Result unknown.' in text)==lost
    if not lost:
        assert not js("document.querySelector('#model-result').matches(':popover-open')")
    assert len(state['controls'])==1


def test_unreadable_gpu_slot_shows_dash(phone):
    client, js, wait, state = prepare(phone)
    state['snapshot']['model_inventory'] = True
    state['inventory'] = dict(inventory=[
        dict(label='Loft', provider='test', url_index=0, inflight=0,
             models=[dict(id='Oak', phase='ready', slots=[2], users=[])],
             gpus=[dict(label='Cobalt', total=24576, used=12288, util=50)]),
        dict(label='Empty', provider='test', url_index=1, inflight=0,
             models=[dict(id='Pine', phase='ready', slots=[0, 1], users=[])],
             gpus=[]),
    ])
    refresh(js)
    wait("!document.querySelector('#model-open').hidden", 12)
    tap(client, js, '#model-open')
    wait("document.querySelectorAll('.model-item').length===2", 12)
    items = js("[...document.querySelectorAll('.model-item')].map(el=>el.innerText)")
    assert 'GPU 2' in items[0] and '—' in items[0]
    assert '2 GPUs' in items[1] and not js("document.querySelectorAll('.model-item')[1].querySelector('.model-gpu')")
