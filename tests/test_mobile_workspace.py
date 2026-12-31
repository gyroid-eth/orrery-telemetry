"""The responsive layout and theme use the packaged mobile page."""
import json

import pytest

from mobile_reader_browser import phone  # noqa: F401


def tap_attachment_input(client, js, wait, input_id, frame=None):
    client.call('Page.setInterceptFileChooserDialog', enabled=True)
    client.call('Emulation.setTouchEmulationEnabled', enabled=True)
    origin = f'workspaceFrame({frame!r})' if frame else 'null'
    if frame:
        wait(f"""(() => {{
            const frame = {origin}, doc = frame.contentDocument;
            return !frame.getAnimations().some(animation => animation.playState === 'running')
                && parseFloat(frame.style.getPropertyValue('--workspace-compose-height')) ===
                   doc.querySelector('.reader-bar').offsetHeight + doc.querySelector('.reader-input-bar').offsetHeight;
        }})()""")
    point = js(f"""(() => {{
        const frame = {origin}, doc = frame?.contentDocument ?? document;
        const input = doc.getElementById({input_id!r}), bounds = input.getBoundingClientRect();
        const x = bounds.x + bounds.width / 2, y = bounds.y + bounds.height / 2;
        if (input.disabled || doc.elementFromPoint(x, y) !== input) return null;
        input.addEventListener('click', event => {{
            input.dataset.activated = String(event.isTrusted && doc.defaultView.navigator.userActivation.isActive);
        }}, {{once:true}});
        const offset = frame?.getBoundingClientRect() ?? {{x:0, y:0}};
        return {{x:x + offset.x, y:y + offset.y}};
    }})()""")
    assert point is not None
    client.call('Input.dispatchTouchEvent', type='touchStart', touchPoints=[point])
    client.call('Input.dispatchTouchEvent', type='touchEnd', touchPoints=[])
    wait(f"(({origin})?.contentDocument ?? document).getElementById({input_id!r})?.dataset.activated === 'true'")


def test_phone_activity_and_tablet_split_use_the_same_views(phone):
    client, js, wait, state = phone
    js('OrreryMobileTerminal.close()')
    wait("!document.querySelector('#terminal-sheet').open")
    first_minute = 1_790_400_000
    state['snapshot']['timeline']['mail'] = [
        dict(key=f'{index:032x}', source='SampleAgent', target='Peer', kind='to', event_at=stamp)
        for index, stamp in enumerate((first_minute + 2, first_minute + 1, first_minute - 1), 1)
    ]
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("document.querySelectorAll('.activity-mail').length === 3")
    assert js("""(() => {
        const graph = document.querySelector('#net').getBoundingClientRect();
        const sidebar = document.querySelector('.mobile-sidebar').getBoundingClientRect();
        return graph.height > innerHeight * .9 && !sidebar.height &&
            document.querySelector('#activity').hidden &&
            document.querySelector('#net').contains(document.querySelector('#summary'));
    })()""")

    js("document.querySelector('#home-activity').click()")
    assert js("!document.querySelector('#activity').hidden && document.querySelector('#graph-panel').hidden")
    assert js("document.querySelector('#home-activity').ariaPressed") == 'true'
    js("window.timeVisibility = () => Array.from(document.querySelectorAll('.activity-mail time'), "
       "stamp => getComputedStyle(stamp).visibility)")
    assert js('timeVisibility()') == ['visible', 'visible', 'visible']
    js("""window.recipientOnSameLine = () => {
        const people = document.querySelector('.activity-mail').querySelectorAll('.person');
        const [from, to] = Array.from(people, person => person.getBoundingClientRect());
        return Math.abs(from.top + from.height / 2 - to.top - to.height / 2) < 1;
    };""")
    assert js('recipientOnSameLine()')
    assert js("""(() => {
        const row = document.querySelector('.activity-mail');
        const sender = row.querySelector('.person .name').getBoundingClientRect();
        const arrow = row.querySelector('.mail-forward').getBoundingClientRect();
        const recipient = row.querySelector('.route-to .face').getBoundingClientRect();
        return Math.abs(arrow.left + arrow.width / 2 - (sender.right + recipient.left) / 2) < 3;
    })()""")

    for width, height in [(820, 1180), (1180, 820)]:
        client.call('Emulation.setDeviceMetricsOverride', width=width, height=height,
                    deviceScaleFactor=2, mobile=True)
        wait(f"innerWidth === {width} && innerHeight === {height}")
        js("window.dispatchEvent(new Event('resize'))")
        wait("""(() => {
            const panel = document.querySelector('#graph-panel').getBoundingClientRect();
            const toolbar = document.querySelector('.graph-toolbar').getBoundingClientRect();
            const graph = document.querySelector('#net').getBoundingClientRect();
            const sidebar = document.querySelector('.mobile-sidebar').getBoundingClientRect();
            return !document.querySelector('#activity').hidden &&
                document.querySelector('.sidebar-head > .activity-head') !== null &&
                graph.width > 480 && graph.height > 0 && toolbar.height === 0 &&
                (innerWidth < innerHeight ? graph.bottom <= sidebar.top :
                    graph.right <= sidebar.left && Math.abs(sidebar.top - panel.top) < 1) &&
                sidebar.right <= innerWidth && sidebar.bottom <= innerHeight &&
                document.documentElement.scrollWidth <= innerWidth;
        })()""")
        assert js('timeVisibility()') == ['visible', 'hidden', 'visible']
        assert not js('recipientOnSameLine()')
        assert js("getComputedStyle(document.querySelector('.activity-head .period-trigger')).display") == 'none'
        assert js("""(() => {
            const stamp = document.querySelector('.activity-mail .repeat-minute');
            return stamp.closest('button').getAttribute('aria-label').endsWith(stamp.textContent);
        })()""")

    client.call('Emulation.setDeviceMetricsOverride', width=390, height=844,
                deviceScaleFactor=2, mobile=True)
    wait("innerWidth === 390 && innerHeight === 844")
    js("window.dispatchEvent(new Event('resize'))")
    wait("document.querySelector('#graph-panel').hidden && !document.querySelector('#activity').hidden")
    assert js("document.querySelector('#activity > .activity-head') !== null")
    assert js('timeVisibility()') == ['visible', 'visible', 'visible']
    assert js('recipientOnSameLine()')
    assert js("getComputedStyle(document.querySelector('.activity-head .period-trigger')).display") != 'none'
    js("document.querySelector('button[data-view=graph]').click()")
    assert js("!document.querySelector('#graph-panel').hidden && document.querySelector('#activity').hidden")


def test_dark_default_and_explicit_light_persist_across_reload(phone):
    client, js, wait, _ = phone
    js('OrreryMobileTerminal.close()')
    client.call('Emulation.setEmulatedMedia', features=[dict(name='prefers-color-scheme', value='light')])
    client.call('Page.reload', ignoreCache=True)
    wait("document.readyState === 'complete' && document.querySelector('#mobile-theme')?.getAttribute('aria-label') === 'Use light theme'")
    assert js("matchMedia('(prefers-color-scheme: light)').matches")
    assert js("document.documentElement.dataset.colorTheme") == 'dark'
    assert js("getComputedStyle(document.documentElement).colorScheme") == 'dark'

    js("document.querySelector('#mobile-theme').click()")
    assert js("getComputedStyle(document.documentElement).colorScheme") == 'light'
    assert js("document.querySelector('meta[name=theme-color]').content") == '#f8f6f1'
    assert js("document.querySelector('.mobile-brand img').getAttribute('src')") == '/assets/orbit-light.svg'
    origin = js('performance.timeOrigin')
    client.call('Page.reload', ignoreCache=True)
    wait(f"performance.timeOrigin !== {origin} && "
         "document.querySelector('#mobile-theme')?.getAttribute('aria-label') === 'Use dark theme'")
    assert js("document.documentElement.dataset.colorTheme") == 'light'

    js("document.querySelector('#mobile-theme').click()")
    assert js("getComputedStyle(document.documentElement).colorScheme") == 'dark'
    assert js("document.querySelector('.mobile-brand img').getAttribute('src')") == '/assets/orbit.svg'


def test_light_phone_composer_keeps_paper_fill_when_input_is_ready(phone):
    _, js, wait, _ = phone
    wait("document.querySelector('#terminal-review')?.disabled")
    appearance = """(()=>{const style=getComputedStyle(document.querySelector('#terminal-review'));
        return [style.backgroundColor,style.borderColor,style.color];})()"""
    dark_idle = js(appearance)
    js("document.querySelector('#mobile-theme').click()")
    assert js(appearance) == ['rgb(253, 252, 248)', 'rgb(131, 129, 121)', 'rgb(97, 94, 85)']
    js("""const field=document.querySelector('#terminal-text');
        field.value='Review the release notes';field.dispatchEvent(new Event('input'));""")
    wait("document.querySelector('#terminal-review')?.disabled===false")
    assert js(appearance) == ['rgb(253, 252, 248)', 'rgb(172, 117, 0)', 'rgb(137, 92, 0)']
    js("field.value='';field.dispatchEvent(new Event('input'));document.querySelector('#mobile-theme').click()")
    assert js(appearance) == dark_idle


def test_workspace_keeps_the_same_reader_and_private_draft_across_layouts(phone):
    from dashboard.mobile_history import project_page
    from test_mobile_steps import fixtures

    client, js, wait, state = phone
    peer = dict(state['snapshot']['agents'][0], name='Peer', act_state='ask')
    state['snapshot']['agents'].append(peer)
    state['snapshot']['graph']['nodes'].append(peer)
    state['snapshot']['graph']['edges'] = [dict(source='SampleAgent', target='Peer', kind='to', count=4)]
    state['workspace'] = True
    state['images'] = True
    state['provider'] = 'codex'
    steps, *_ = project_page(dict(ok=True, provider='codex', events=fixtures('codex')[:-1]))
    state['events'].extend(steps)
    state['targets'] = [
        dict(name=name, choice=choice, pane_label='Window 0 · pane 0', revision='fixture-revision')
        for name, choice in [('SampleAgent', 'fixture-choice'), ('Peer', 'peer-choice')]
    ]

    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("!!document.querySelector('#gsvg [data-name=Peer]')")
    wait("document.querySelector('.conversation-steps-heading')?.textContent === 'Working…'")
    # Inline includes the unmatched tool in the active tail as an observed step.
    assert js("document.querySelector('.conversation-steps-count').textContent") == '3 steps'
    assert js("document.querySelector('.workspace-home-divider').offsetHeight") == 0
    # Enter from the single Reader with this agent preselected and continue on Graph.
    js("document.querySelector('#terminal-sheet [aria-label=\"Add SampleAgent to the workspace\"]').click()")
    wait("document.querySelector('.workspace-picker').open")
    assert js("document.querySelector('.workspace-roster [data-agent=SampleAgent]').checked")
    js("document.querySelector('[aria-label=\"Select from the graph\"]').click()")
    wait("document.querySelector('#mobile-main').classList.contains('workspace-picking')")
    js("document.querySelector('#gsvg [data-name=Peer]').dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}))")
    assert js("document.querySelector('#gsvg [data-name=Peer]').getAttribute('aria-pressed') === 'true'")
    js("document.querySelector('.workspace-toolbar .workspace-commit').click()")
    js("""window.workspaceFrame = name => document.querySelector('.workspace-card[data-name='+name+'] iframe');
       window.paneDoc = name => workspaceFrame(name)?.contentDocument;""")
    wait("""['SampleAgent','Peer'].every(name => paneDoc(name)?.querySelector('.conversation-mode [data-id=question]')
        && paneDoc(name).querySelector('#terminal-title').textContent===name
        && paneDoc(name).documentElement.dataset.workspaceComposer==='collapsed')""", timeout=12)
    assert js("paneDoc('SampleAgent').querySelector('.conversation-steps-count').textContent") == '3 steps'
    assert js("paneDoc('SampleAgent').querySelector('.conversation-steps-heading').textContent") == 'Working…'
    assert js("paneDoc('Peer').querySelector('.conversation-steps-heading').textContent") == 'Waiting for you'
    assert js("Array.from(document.querySelectorAll('.workspace-reader-frame'), f=>new URL(f.src).search).every(s=>!s)")
    assert js("sessionStorage.getItem('orrery-mobile-view-v1')") is None

    js("paneDoc('SampleAgent').querySelector('.workspace-compose-button').click()")
    wait("workspaceFrame('SampleAgent').dataset.composerOverlay === 'true' && workspaceFrame('SampleAgent').getBoundingClientRect().width > 350")
    assert js("""(() => {
        const doc=paneDoc('SampleAgent'),header=doc.querySelector('.reader-bar .reader-person');
        return header.getClientRects().length>0 && header.querySelector('h2').textContent==='SampleAgent'
            && header.querySelector('.reader-initials').getClientRects().length>0
            && !doc.querySelector('.reader-input-target')
            && !doc.querySelector('.reader-input-bar').innerText.includes('SampleAgent');
    })()""")
    assert js("""(() => {
        const frame=workspaceFrame('SampleAgent');
        return {width:frame.offsetWidth, position:getComputedStyle(frame).position, viewport:innerWidth};
    })()""") == {'width':366,'position':'fixed','viewport':390}
    wait("paneDoc('SampleAgent').querySelector('#terminal-image-add').disabled === false")
    js("""(() => {
        const doc=paneDoc('SampleAgent'),field=doc.querySelector('#terminal-text');
        field.value='Private draft for SampleAgent';field.dispatchEvent(new Event('input',{bubbles:true}));
        doc.querySelector('#terminal-image-add').click();
    })()""")
    wait("!paneDoc('SampleAgent').querySelector('.reader-attachment-sources').hidden")
    assert js("""Array.from(paneDoc('SampleAgent').querySelectorAll('.reader-attachment-sources label'),
        label=>[label.textContent,label.querySelector('use').getAttribute('href'),label.control.id])""") == [
            ['', '#icon-photo', 'terminal-image-file'], ['', '#icon-file', 'terminal-file-image']]
    assert js("paneDoc('SampleAgent').querySelector('#terminal-image-file').accept") == 'image/jpeg,image/png,image/webp'
    assert js("paneDoc('SampleAgent').querySelector('#terminal-file-image').accept") == '.jpg,.jpeg,.png,.webp'
    assert js("paneDoc('Peer').querySelector('#terminal-text').value === ''")
    tap_attachment_input(client, js, wait, 'terminal-image-file', frame='SampleAgent')
    js("paneDoc('SampleAgent').getElementById('terminal-image-file').dispatchEvent(new Event('cancel',{bubbles:true}))")
    assert js("""workspaceFrame('SampleAgent').dataset.composerOverlay === 'true'
        && paneDoc('SampleAgent').querySelector('.reader-attachment-sources').hidden
        && paneDoc('SampleAgent').activeElement.id === 'terminal-image-add'""")
    # The image uses the existing upload and review operations of this pane.
    js("""(() => {
        const doc=paneDoc('SampleAgent'), picker=doc.getElementById('terminal-image-file');
        const clip=new DataTransfer();clip.items.add(new File([new Uint8Array([137,80,78,71])],'example.png',{type:'image/png'}));
        picker.files=clip.files;picker.dispatchEvent(new Event('change'));
    })()""")
    wait("!!paneDoc('SampleAgent').querySelector('.reader-image-thumb')")
    assert not js("!!paneDoc('Peer').querySelector('.reader-image-thumb')")
    js("paneDoc('SampleAgent').querySelector('.workspace-collapse-button').click()")
    wait("!workspaceFrame('SampleAgent').hasAttribute('data-composer-overlay')")
    assert js("paneDoc('SampleAgent').querySelector('.workspace-compose-button').dataset.draft === 'true'")

    # Separator endpoints keep the same Reader and draft alive.
    js("document.querySelector('#graph-panel+.workspace-divider').dispatchEvent(new KeyboardEvent('keydown',{key:'End'}))")
    wait("document.querySelector('#mobile-main').classList.contains('workspace-graph-only')")
    assert js("document.querySelector('.workspace-panes').hidden && paneDoc('SampleAgent').querySelector('#terminal-text').value === 'Private draft for SampleAgent'")
    js("document.querySelector('[aria-label=\"Open agent workspace\"]').click()")
    wait("!document.querySelector('.workspace-panes').hidden")
    js("document.querySelector('#graph-panel+.workspace-divider').dispatchEvent(new KeyboardEvent('keydown',{key:'Home'}))")
    wait("document.querySelector('#mobile-main').dataset.terminalLayout === 'full'")
    assert js("getComputedStyle(document.querySelector('#graph-panel')).display === 'none'")
    js("document.querySelector('[aria-label=\"Graph and agent panes\"]').click()")
    client.call('Emulation.setDeviceMetricsOverride', width=1180, height=820, deviceScaleFactor=2, mobile=True,
                screenOrientation={'type':'landscapePrimary','angle':90})
    wait("innerWidth === 1180 && matchMedia('(orientation: landscape)').matches")
    js("window.dispatchEvent(new Event('resize'))")
    wait("document.querySelector('#mobile-main').dataset.splitAxis === 'x'")
    js("document.querySelector('#graph-panel+.workspace-divider').dispatchEvent(new KeyboardEvent('keydown',{key:'Home'}))")
    wait("document.querySelector('#mobile-main').dataset.terminalLayout === 'full'")

    # The Reader's own preview binds a send to this frame's verified target.
    js("paneDoc('SampleAgent').querySelector('.workspace-compose-button').click()")
    wait("paneDoc('SampleAgent').querySelector('#terminal-review').disabled === false")
    state['commit_state']='refused'
    js("paneDoc('SampleAgent').querySelector('#terminal-review').click()")
    wait("!!paneDoc('SampleAgent').querySelector('.reader-receipt.refused')")
    assert state['prepared_target']['name'] == 'SampleAgent'
    assert state['prepared_target']['choice'] == 'fixture-choice'
    assert state['draft'].startswith('Private draft for SampleAgent [image: ')
    assert js("!!paneDoc('SampleAgent').querySelector('.reader-image-thumb')")
    assert sum(op == 'commit' for op, _ in state['calls']) == 1
    assert js("!paneDoc('Peer').querySelector('.reader-receipt')")
    js("paneDoc('SampleAgent').querySelector('.workspace-collapse-button').click()")
    wait("!workspaceFrame('SampleAgent').hasAttribute('data-composer-overlay')")
    js("paneDoc('Peer').querySelector('.reader-bar .terminal-close').click()")
    wait("!workspaceFrame('Peer')&&paneDoc('SampleAgent').documentElement.dataset.workspaceComposer==='standard'")
    assert js("""(() => {
        const doc=paneDoc('SampleAgent');
        return !doc.querySelector('.reader-input-target')
            && !doc.querySelector('.reader-input-bar').innerText.includes('SampleAgent')
            && doc.querySelector('#terminal-text').value==='Private draft for SampleAgent';
    })()""")


def test_two_workspace_readers_send_in_turn_after_one_refreshes_its_choice(phone):
    _, js, wait, state = phone
    peer = dict(state['snapshot']['agents'][0], name='Peer', act_state='ask')
    state['snapshot']['agents'].append(peer)
    state['snapshot']['graph']['nodes'].append(peer)
    state['snapshot']['graph']['edges'] = [dict(source='SampleAgent', target='Peer', kind='to', count=4)]
    first = dict(name='SampleAgent', choice='fixture-choice', pane_label='Window 0 · pane 0',
                 revision='fixture-revision')
    second = dict(first, name='Peer', choice='peer-choice')
    state.update(workspace=True, reject_stale_terminal=True, targets=[first, second])
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("!!document.querySelector('#gsvg [data-name=Peer]')")
    js("document.querySelector('#terminal-sheet [aria-label=\"Add SampleAgent to the workspace\"]').click()")
    wait("document.querySelector('.workspace-picker').open&&!!document.querySelector('.workspace-roster [data-agent=Peer]')")
    js("""document.querySelector('.workspace-roster [data-agent=Peer]').click();
    document.querySelector('.workspace-picker .workspace-commit').click();
    window.reader = name => document.querySelector('.workspace-card[data-name='+name+'] iframe')?.contentDocument;""")
    wait("['SampleAgent','Peer'].every(name=>reader(name)?.querySelector('.workspace-compose-button'))")

    def send(name, draft):
        js(f"reader({name!r}).querySelector('.workspace-compose-button').click()")
        # The composer may expand before the new pane preview is verified.
        wait(f"""reader({name!r}).documentElement.dataset.workspaceComposer==='expanded'
            && !!reader({name!r}).querySelector('#terminal-text:enabled')
            && !!reader({name!r}).querySelector('#terminal-image-add:enabled')""", 12)
        js(f"""(() => {{
            const field=reader({name!r}).querySelector('#terminal-text');
            field.value={draft!r};field.dispatchEvent(new Event('input',{{bubbles:true}}));
        }})()""")
        wait(f"reader({name!r}).querySelector('#terminal-review')?.disabled===false",12)
        js(f"reader({name!r}).querySelector('#terminal-review').click()")
        wait(f"!!reader({name!r}).querySelector('.reader-receipt.accepted')")
        assert state['draft']==draft and state['prepared_target']['name']==name
        js(f"reader({name!r}).querySelector('.workspace-collapse-button')?.click()")
        wait(f"reader({name!r}).documentElement.dataset.workspaceComposer==='collapsed'")

    send('SampleAgent','First from SampleAgent')
    send('Peer','First from Peer')
    state['targets']=[dict(first, choice='renewed-choice'), second]
    js("""const doc=reader('SampleAgent');
    Object.defineProperty(doc,'hidden',{configurable:true,get:()=>true});
    doc.dispatchEvent(new Event('visibilitychange'));
    delete doc.hidden;doc.dispatchEvent(new Event('visibilitychange'));""")
    send('SampleAgent','Second from SampleAgent')
    send('Peer','Second from Peer')
    assert [p['choice'] for op,p in state['calls'] if op=='prepare']==[
        'fixture-choice','peer-choice','renewed-choice','peer-choice'
    ]
    assert sum(op=='commit' for op,_ in state['calls'])==4


def test_successful_receipt_disappears_but_unknown_waits_for_a_status_check(phone):
    _, js, wait, state = phone

    def send(text):
        wait("!document.querySelector('#terminal-text')?.disabled")
        js("""(() => {
            const input=document.getElementById('terminal-text');
            input.value=%r;input.dispatchEvent(new Event('input',{bubbles:true}));
        })()""" % text)
        wait("document.querySelector('#terminal-review')?.disabled === false")
        js("document.getElementById('terminal-review').click()")
        assert js("!document.querySelector('.reader-send-confirm')")

    send('Check the test result.')
    wait("!!document.querySelector('.reader-receipt.accepted')")
    assert js("!document.querySelector('.conversation-pending .pending-sent').offsetHeight")
    wait("!document.querySelector('.reader-receipt')", timeout=5)
    assert js("document.querySelector('.conversation-pending .pending-sent').offsetHeight>0")

    state['commit_state'] = 'unknown'
    send('Check another test result.')
    wait("!!document.querySelector('.reader-receipt.unknown')")
    js('new Promise(resolve=>setTimeout(resolve,3200))')
    assert js("document.querySelector('.reader-receipt.unknown button').textContent") == 'Check receipt'
    state['receipt_state'] = 'accepted'
    js("document.querySelector('.reader-receipt.unknown button').click()")
    wait("!!document.querySelector('.reader-receipt.accepted')")
    wait("!document.querySelector('.reader-receipt')", timeout=5)
    assert [op for op, _ in state['calls'] if op in {'commit','status'}] == ['commit','commit','status']


@pytest.mark.parametrize('phone', [(820, 1180), (1180, 820)], indirect=True)
def test_model_list_opens_inside_tablet_sheet(phone):
    client, js, wait, state = phone
    harnesses = [
        dict(id='codex', key='codex', label='Codex', efforts=['low', 'medium', 'high'],
             default_effort='medium', default=True, effort_required=False),
        dict(id='dsh', key='dsh', label='DSH', efforts=[], default_effort='', default=False),
    ]
    state['spawn_catalog'] = dict(
        configurable=True,
        models=[dict(provider='fixture', provider_label='Fixture', model=f'Model {i}',
                     default=i == 1, harnesses=harnesses) for i in range(1, 13)],
        directories=[dict(path='/workspace/projects/design/', label='/workspace/projects/design/'),
                     dict(path='~', label='Home directory')],
    )
    js("OrreryMobileTerminal.close();document.getElementById('mobile-new-agent').click()")
    wait("!document.getElementById('spawn-editor').hidden")
    assert js("document.getElementById('spawn-folder-name').textContent") == 'design'
    js("document.getElementById('spawn-folder-chip').click()")
    js("document.querySelector('#spawn-folder-list [data-folder-index=\"1\"]').click()")
    assert js("document.getElementById('spawn-folder-name').textContent") == '~'
    js("document.getElementById('spawn-model-chip').click()")
    wait("""(() => {
        const sheet = document.getElementById('spawn-settings');
        const menu = document.getElementById('spawn-model-list');
        const listBounds = menu.getBoundingClientRect();
        const bounds = sheet.getBoundingClientRect(), viewport = visualViewport;
        const row = menu.querySelectorAll('.spawn-model-choice')[2].getBoundingClientRect();
        const hit = document.elementFromPoint(row.x + row.width/2, row.y + row.height/2);
        return bounds.top >= viewport.offsetTop && bounds.bottom <= viewport.offsetTop + viewport.height
            && listBounds.top >= bounds.top && listBounds.bottom <= bounds.bottom
            && menu.scrollHeight > menu.clientHeight
            && hit?.closest('.spawn-model-choice')?.textContent === 'Model 3';
    })()""")
    point = js("""(() => {
        const row = document.querySelectorAll('#spawn-model-list .spawn-model-choice')[2].getBoundingClientRect();
        return {x: row.x + row.width/2, y: row.y + row.height/2};
    })()""")
    client.call('Emulation.setTouchEmulationEnabled', enabled=True)
    client.call('Input.dispatchTouchEvent', type='touchStart', touchPoints=[point])
    client.call('Input.dispatchTouchEvent', type='touchEnd', touchPoints=[])
    wait("document.getElementById('spawn-model-name').textContent === 'Model 3'")
    assert js("document.getElementById('spawn-directory').value") == '1'


def test_model_picker_search_and_local_connections_preserve_exact_launch_selection(phone):
    _, js, wait, state = phone
    claude = dict(id='claude-code', key='claude-code', label='Claude Code', efforts=[], default=True)
    codex = dict(id='codex-cli', key='codex', label='Codex', efforts=[], default=True)
    dsh = dict(id='dsh', key='dsh', label='DSH', efforts=[], default=True)
    hermes = dict(id='hermes', key='hermes', label='Hermes', efforts=[], default=False)
    agy = dict(id='antigravity', key='antigravity', label='Antigravity', efforts=['medium'],
               default=True, effort_required=True, launch_blocked=True)
    state['spawn_catalog'] = dict(
        catalog='a'*32, configurable=True,
        models=[
            dict(provider='claude', provider_label='Claude', model='claude-fixture', default=True, harnesses=[claude]),
            dict(provider='codex', provider_label='Codex', model='codex-fixture', harnesses=[codex]),
            dict(provider='gemini', provider_label='Antigravity', model='gemini-fixture', harnesses=[agy]),
            dict(provider='deepseek', provider_label='DeepSeek', model='deepseek-fixture', harnesses=[dsh, hermes]),
            dict(provider='cache-local', provider_label='Cache lab', locality='local', model='code-fixture',
                 url_index=0, harnesses=[dsh, hermes]),
            dict(provider='search-local', provider_label='Search lab', locality='local', model='code-fixture',
                 url_index=0, harnesses=[dsh, hermes]),
            dict(provider='custom', provider_label='Custom', model='custom-fixture', harnesses=[hermes]),
        ],
        directories=[dict(path='/workspace', label='Workspace')],
    )
    state['spawn_receipt'] = dict(state='ready', name='SampleAgent')
    js("OrreryMobileTerminal.close();document.getElementById('mobile-new-agent').click()")
    wait("!document.getElementById('spawn-editor').hidden")
    js("const task=document.getElementById('spawn-task');task.value='Review the sample';task.dispatchEvent(new Event('input'))")
    js("document.getElementById('spawn-model-chip').click()")
    tabs = "#spawn-provider-tabs button"
    assert js(f"[...document.querySelectorAll('{tabs}')].map(tab=>tab.getAttribute('aria-label'))") == [
        'Claude', 'Codex', 'Antigravity', 'DeepSeek', 'Custom', 'Local']
    for provider in ('Claude', 'Codex', 'DeepSeek', 'Custom', 'Antigravity'):
        js(f"document.querySelector('{tabs}[aria-label={provider}]').click()")
        assert js("document.querySelectorAll('#spawn-model-list input').length") == 1
        expected = ('gemini' if provider == 'Antigravity' else provider.lower())+'-fixture'
        assert js("document.getElementById('spawn-model-name').textContent") == expected
    assert js("!document.getElementById('spawn-model-notice').hidden&&document.getElementById('spawn-review-button').disabled")
    js(f"document.querySelector('{tabs}[aria-label=Local]').click()")
    assert js("document.querySelectorAll('#spawn-model-list input').length") == 2
    def search(query):
        js(f"""(() => {{
          const search=document.getElementById('spawn-model-search');
          search.value={json.dumps(query)};
          search.dispatchEvent(new Event('input'));
        }})()""")
    search('no-match')
    assert js("!document.getElementById('spawn-model-empty').hidden")
    search('SEARCH LAB')
    assert js("[...document.querySelectorAll('#spawn-model-list input')].map(input=>input.value)") == ['5']
    js("document.querySelector('#spawn-model-list input').click()")
    assert js("!document.getElementById('spawn-harness-field').hidden")
    js("const h=document.getElementById('spawn-harness');h.value='hermes';h.dispatchEvent(new Event('change'))")
    js("document.getElementById('spawn-settings-close').click()")
    wait("document.activeElement===document.getElementById('spawn-model-chip')")
    js("document.getElementById('spawn-review-button').click()")
    wait("document.getElementById('spawn-notice').textContent==='SampleAgent is ready.'")
    [sent] = [payload for op,payload in state['calls'] if op=='spawn']
    assert (sent['model'], sent['harness'], sent['directory']) == (5, 'hermes', 0)


@pytest.mark.parametrize('phone', [(390, 844), (820, 1180), (1180, 820)], indirect=True)
def test_file_picker_adds_a_binary_file_to_existing_input(phone):
    client, js, wait, state = phone
    state['files'] = True
    recipient = dict(name='SampleAgent', pane_label='Window 0 · pane 0', choice='a'*64,
                     revision='b'*64, mail_instance_id='12345678-1234-1234-1234-123456789abc', mail_agent_id=42)
    identity = {key: recipient.pop(key) for key in ('mail_instance_id', 'mail_agent_id')}
    state['targets'] = [recipient]
    js("OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent'," + json.dumps(identity) + ")")
    wait("""document.querySelector('#terminal-image-add')?.disabled === false
        && document.querySelector('#terminal-file-image')?.ariaLabel === 'Choose a file'""")
    assert js("""(() => {
        const file = document.querySelector('#terminal-file-image');
        const photo = document.querySelector('#terminal-image-file');
        return !file.hasAttribute('accept') && !file.hasAttribute('capture')
            && photo.accept === 'image/jpeg,image/png,image/webp';
    })()""")
    js("document.querySelector('#terminal-image-add').click()")
    assert js("document.querySelector('label[for=terminal-file-image]').textContent") == ''
    assert js("document.querySelector('label[for=terminal-image-file]').hidden")
    tap_attachment_input(client, js, wait, 'terminal-file-image')
    js("document.getElementById('terminal-file-image').dispatchEvent(new Event('cancel',{bubbles:true}))")
    assert js("""document.getElementById('terminal-sheet').open
        && document.querySelector('.reader-attachment-sources').hidden
        && document.activeElement.id === 'terminal-image-add'""")

    js("document.querySelector('#terminal-image-add').click()")
    tap_attachment_input(client, js, wait, 'terminal-file-image')
    js("window.openPicker=document.getElementById('terminal-file-image')")

    def choose_file():
        js("""(() => {
            const input=document.getElementById('terminal-file-image'), selection=new DataTransfer();
            selection.items.add(new File([new Uint8Array([1,0,255])],'Screen recording 1.02.MOV',{type:'video/quicktime'}));
            input.files=selection.files; input.dispatchEvent(new Event('change'));
        })()""")

    if js('innerWidth') > 720:
        target = next(payload for op,payload in state['calls'] if op == 'preview')
        state['targets'] = [dict(recipient, choice='c'*64)]
        assert target['choice'] != 'c'*64
        js("""Object.defineProperty(document,'hidden',{configurable:true,value:true});
              document.dispatchEvent(new Event('visibilitychange'));""")
    # Force two Reader redraws while the native chooser owns the original input.
    js("""document.querySelector('.reader-icon[aria-label="Terminal"]').click();
          document.querySelector('.reader-icon[aria-label="Conversation"]').click();""")
    assert js("openPicker===document.getElementById('terminal-file-image')")
    choose_file()
    if js('document.hidden'):
        assert not any(op=='file' and payload.get('file') for op,payload in state['calls'])
        js("""delete document.hidden;document.dispatchEvent(new Event('visibilitychange'));""")
    wait("document.querySelector('.reader-attachment-label')?.textContent === 'Screen recording 1.02.MOV'")
    wait("document.querySelector('#terminal-review')?.disabled === false")
    uploads = [payload for op,payload in state['calls'] if op=='file' and payload.get('file')]
    assert [payload['file'] for payload in uploads] == [
        {'format':'mov','data':'AQD/'},
    ]
    if js('innerWidth') > 720:
        assert uploads[0]['choice'] == 'c'*64
    assert not any(op=='prepare' or op=='commit' for op,_ in state['calls'])
    state['commit_state']='refused'
    js("document.querySelector('#terminal-review').click()")
    wait("!!document.querySelector('.reader-receipt.refused')")
    assert js("document.querySelector('.reader-attachment-label')?.textContent === 'Screen recording 1.02.MOV'")
    assert state['draft'] == "[file: '/workspace/.orrery-input-files/"+'b'*32+".mov']"
    assert sum(op=='commit' for op,_ in state['calls'])==1
    wait("!!document.querySelector('button[aria-label=\"Remove Screen recording 1.02.MOV\"]')")
    js("document.querySelector('button[aria-label=\"Remove Screen recording 1.02.MOV\"]').click()")
    assert js("!document.querySelector('.reader-file-mark') && document.querySelector('#terminal-review').disabled")

    if js('innerWidth') > 720:
        js("""Object.defineProperty(document,'hidden',{configurable:true,value:true});
              document.dispatchEvent(new Event('visibilitychange'));""")
        choose_file()
        state['targets'][0]['revision'] = 'b'*32+'d'*32
        js("""delete document.hidden;document.dispatchEvent(new Event('visibilitychange'));""")
        # The same pane after a resize still receives the chosen file.
        wait("document.querySelector('.reader-attachment-label')?.textContent === 'Screen recording 1.02.MOV'")
        assert [payload['revision'] for op,payload in state['calls'] if op=='file' and payload.get('file')] == [
            'b'*64, 'b'*32+'d'*32]


@pytest.mark.parametrize('outcome', ['accepted', 'refused'])
def test_picker_keeps_same_recipient_after_send_and_resize(phone, outcome):
    client, js, wait, state = phone
    recipient = dict(name='SampleAgent', pane_label='Window 0 · pane 0', choice='a'*64,
                     revision='b'*64, mail_instance_id='12345678-1234-1234-1234-123456789abc', mail_agent_id=42)
    state.update(files=True, targets=[recipient], commit_state=outcome)
    js("OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent'," + json.dumps(recipient) + ")")
    wait("document.querySelector('#terminal-image-add')?.disabled===false")
    js("""const field=document.querySelector('#terminal-text');field.value='Earlier message';
          field.dispatchEvent(new Event('input'));document.querySelector('#terminal-review').click()""")
    assert js("!document.querySelector('.terminal-confirm')")
    wait(f"!!document.querySelector('.reader-receipt.{outcome}')")
    js("document.querySelector('#terminal-image-add').click()")
    tap_attachment_input(client, js, wait, 'terminal-file-image')
    js("""Object.defineProperty(document,'hidden',{configurable:true,value:true});
          document.dispatchEvent(new Event('visibilitychange'));
          const picker=document.querySelector('#terminal-file-image'), dt=new DataTransfer();
          dt.items.add(new File(['test'],'note.md'));picker.files=dt.files;
          picker.dispatchEvent(new Event('change'))""")
    state['targets'] = [dict(recipient, choice='c'*64, revision='b'*32+'d'*32)]
    js("delete document.hidden;document.dispatchEvent(new Event('visibilitychange'))")
    wait("document.querySelector('.reader-attachment-label')?.textContent==='note.md'")
    uploads = [body for op, body in state['calls'] if op == 'file' and body.get('file')]
    assert [(body['choice'], body['revision']) for body in uploads] == [('c'*64, 'b'*32+'d'*32)]


def test_workspace_history_periods_and_selection_are_independent_of_graph(phone):
    _, js, wait, state = phone
    import time
    now = time.time()
    agent = state['snapshot']['agents'][0]
    state['snapshot']['agents'].extend(
        dict(agent, name=name, running=False, state='gone', last_active=now - days * 86400)
        for name, days in [('Recent', 1), ('Earlier', 10), ('Old', 45)]
    )
    js("""OrreryMobileTerminal.close();OrreryMobileGraph.show();
      window.pick = s => document.querySelector('.workspace-picker '+s);
      document.querySelector('[aria-label="Open agent workspace"]').click()""")
    wait("pick('.workspace-scopes button:last-child span').textContent==='2'")
    assert js("document.querySelectorAll('.workspace-agent-choice').length") == 1
    js("pick('[data-agent=SampleAgent]').click();pick('.workspace-scopes button:last-child').click()")
    assert js("document.querySelectorAll('.workspace-agent-choice').length") == 2
    js("pick('[data-agent=Earlier]').click();pick('[data-days=\"7\"]').click()")
    assert js("!pick('[data-agent=Earlier]') && !!pick('[data-agent=Recent]')")
    js("pick('[data-days=\"0\"]').click()")
    assert js("pick('[data-agent=Earlier]').checked && !!pick('[data-agent=Old]')")
    js("pick('.workspace-scopes button').click()")
    assert js("pick('[data-agent=SampleAgent]').checked && pick('.workspace-commit').textContent==='Open 2'")
    assert state['get_calls'].count('/view/snapshot?window=all') == 1


@pytest.mark.parametrize('phone', [{'session': True, 'resume': True}], indirect=True)
def test_workspace_past_opens_reader_before_confirming_resume(phone):
    _, js, wait, state = phone
    js("""OrreryMobileTerminal.close();OrreryMobileGraph.show();
        document.querySelector('[aria-label="Open agent workspace"]').click();
        document.querySelector('.workspace-scopes button:last-child').click();
        document.querySelector('.workspace-periods button:last-child').click()""")
    wait("!!document.querySelector('.workspace-roster [data-agent=SampleAgent]')")
    js("""document.querySelector('.workspace-roster [data-agent=SampleAgent]').click();
        document.querySelector('.workspace-picker .workspace-commit').click();
        window.inPane = s => document.querySelector('.workspace-reader-frame')?.contentDocument?.querySelector(s)""")
    wait("!!inPane('.reader-session-trigger')")
    js("inPane('.reader-session-trigger').click()")
    wait("inPane('.reader-session-submit')?.textContent==='Resume'")
    js("inPane('.reader-session-submit').click()")
    wait("inPane('#reader-session-title')?.textContent==='Resume SampleAgent?'")
    assert not [p for op, p in state['calls'] if op == 'session' and p['action'] != 'view']


@pytest.mark.parametrize("field,key,code", [
    ("agent-search", "Escape", 27),
    ("agent-search", "ArrowDown", 40),
    ("terminal-text", "Escape", 27),
    ("terminal-text", "Enter", 13),
])
@pytest.mark.parametrize("android", [False, True])
def test_ime_keys_stay_in_field(phone, field, key, code, android):
    client, js, wait, state = phone
    if field == "agent-search":
        state["snapshot"]["agents"][0]["role"] = "日本語"
        js("OrreryMobileTerminal.close(); document.dispatchEvent(new Event('visibilitychange'))")
        wait("!document.querySelector('#terminal-sheet').open")
        js("document.querySelector('#graph-search-toggle').click()")
    elif key == "Enter":
        state["question"] = dict(token="a" * 32, kind="question", harness="hermes", mode="other",
                                 body="Which report?", choices=[], draft_empty=True)
        wait("document.querySelector('.reader-question-prompt')?.textContent==='Which report?'")
    wait(f"document.getElementById('{field}')?.disabled===false")
    js(f"""window.imeField=document.getElementById('{field}'); imeField.focus();
        window.addEventListener('keydown', e=>window.imeKey=e,true)""")
    client.call("Input.insertText", text="日")
    client.call("Input.imeSetComposition", text="本", selectionStart=1, selectionEnd=1)
    if key == "ArrowDown":
        wait("!!document.querySelector('.agent-result-open')")

    def press():
        for action in ("keyDown" if key == "Enter" else "rawKeyDown", "keyUp"):
            client.call("Input.dispatchKeyEvent", type=action, key=key, code=key, windowsVirtualKeyCode=code,
                        text="\r" if action == "keyDown" else "")

    press()
    assert js("[imeKey.key,imeKey.isComposing]") == [key, True]
    assert js("[document.activeElement.id,imeField.value]") == [field, "日本"]
    client.call("Input.insertText", text="本")
    if android:
        code = 229
    press()
    assert js("[imeKey.key,imeKey.isComposing,imeKey.keyCode]") == [key, False, code]
    if field == "agent-search":
        if android:
            assert js("document.activeElement===imeField && imeField.value==='日本'")
            code = 27 if key == "Escape" else 40
            press()
        if key == "Escape":
            assert js("document.querySelector('#graph-search').hidden && !imeField.value")
        else:
            assert js("document.activeElement.matches('.agent-result-open')")
    elif key == "Escape":
        assert js("document.activeElement!==imeField")
    else:
        assert js("imeKey.defaultPrevented && document.activeElement===imeField && imeField.value==='日本'")
