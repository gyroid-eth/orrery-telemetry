"""Split view uses the unified top bar and the folded 1-line Orbit summary."""
import pytest

from mobile_reader_browser import phone  # noqa: F401

SIZES = [(390, 844), (1180, 820)]
FRAME = "document.querySelector('.workspace-card[data-name='+name+'] iframe')"


def key(client, name, code, vk, *, text=''):
    first = 'keyDown' if text else 'rawKeyDown'
    client.call('Input.dispatchKeyEvent', type=first, key=name, code=code,
                windowsVirtualKeyCode=vk, nativeVirtualKeyCode=vk, text=text)
    client.call('Input.dispatchKeyEvent', type='keyUp', key=name, code=code,
                windowsVirtualKeyCode=vk, nativeVirtualKeyCode=vk)


def open_split(phone, layout='graph'):
    client, js, wait, state = phone
    snap = state['snapshot']
    peer = dict(snap['agents'][0], name='Peer', act_state='ask')
    snap['agents'].append(peer)
    snap['graph']['nodes'].append(peer)
    snap['graph']['edges'] = [dict(source='SampleAgent', target='Peer', kind='to', count=4)]
    state['workspace'] = True
    state['targets'] = [
        dict(name=name, choice=name.lower() + '-choice', pane_label='Window 0 · pane 0',
             revision='fixture-revision')
        for name in ('SampleAgent', 'Peer')
    ]
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("!!document.querySelector('#gsvg [data-name=Peer]')")
    js("document.querySelector('#terminal-sheet [aria-label=\"Add SampleAgent to the workspace\"]').click()")
    wait("document.querySelector('.workspace-picker').open")
    js("document.querySelector('.workspace-picker .workspace-commit').click()")
    wait("!document.querySelector('.workspace-loading') && document.querySelectorAll('.workspace-card').length===1")
    js("document.querySelector('[aria-label=\"Add agents\"]').click()")
    wait("document.querySelector('.workspace-picker').open")
    js("document.querySelector('.workspace-roster [data-agent=Peer]').click();"
       "document.querySelector('.workspace-picker .workspace-commit').click()")
    wait("""!document.querySelector('.workspace-loading') &&
        document.querySelectorAll('.workspace-card').length===2 &&
        ['SampleAgent','Peer'].every(name=>document.querySelector(
            '.workspace-card[data-name='+name+'] iframe')?.contentDocument?.querySelector('.reader-bar'))""")
    js("document.querySelector('[aria-label=\"%s\"]').click()" %
       ('Graph and agent panes' if layout == 'graph' else 'Agent panes only'))
    wait("document.querySelector('#mobile-main').dataset.terminalLayout===" + repr(layout))
    js("window.reader = name => document.querySelector('.workspace-card[data-name='+name+'] iframe');"
       "window.keepFrames = () => window.reader('SampleAgent') && window.reader('Peer');")
    return client, js, wait, state


@pytest.mark.parametrize('phone', SIZES, indirect=True)
def test_split_close_keeps_other_reader(phone):
    _, js, wait, _ = open_split(phone, 'full')
    js("""window.kept=reader('SampleAgent');window.doc=kept.contentDocument;
        window.closeButton=d=>d.querySelector('.reader-bar .terminal-close');
        window.splitClose=d=>{
          const b=closeButton(d), more=d.querySelector('.reader-more');
          return b.querySelector('use[href="#icon-close"]')?.getBoundingClientRect().width>0 &&
            b.offsetWidth===44 && b.offsetHeight===44 && b.offsetLeft>more.offsetLeft+more.offsetWidth;
        }""")
    assert js("splitClose(doc) && splitClose(reader('Peer').contentDocument)")
    js("""window.field=doc.querySelector('#terminal-text');field.value='123';
        field.dispatchEvent(new Event('input',{bubbles:true}));
        window.list=doc.querySelector('.conversation-list');list.scrollTop=0""")
    wait("list.scrollTop===0")
    js("""window.peer=reader('Peer').contentWindow;
        window.leave=peer.OrreryMobileTerminal.canLeave;
        peer.OrreryMobileTerminal.canLeave=()=>false;closeButton(peer.document).click()""")
    assert js("peer.document.querySelector('.reader-toast.on')?.offsetWidth>0 && !doc.querySelector('.reader-toast.on')")
    js("peer.OrreryMobileTerminal.canLeave=leave")
    js("closeButton(reader('Peer').contentDocument).click()")
    wait("!reader('Peer') && !doc.documentElement.hasAttribute('data-split-reader')")
    assert js("reader('SampleAgent')===kept && field.value==='123' && list.scrollTop===0")
    if js("document.body.hasAttribute('data-phone-shell')"):
        assert js("closeButton(doc).querySelector('path').getBoundingClientRect().width>0")
        js("doc.querySelector('.reader-add').click()")
    else:
        js("document.querySelector('[aria-label=\"Add agents\"]').click()")
    wait("document.querySelector('.workspace-picker').open")
    js("""document.querySelector('.workspace-roster [data-agent=Peer]').click();
        document.querySelector('.workspace-picker .workspace-commit').click()""")
    wait("!document.querySelector('.workspace-loading') && splitClose(doc)")
    assert js("reader('SampleAgent')===kept && field.value==='123'")


def assert_summary_geometry(js):
    assert js("""(() => {
        const summary=document.querySelector('.workspace-orbit-summary').getBoundingClientRect();
        const graph=document.querySelector('#graph-panel').getBoundingClientRect();
        const divider=document.querySelector('#mobile-main>.workspace-divider').getBoundingClientRect();
        const landscape=matchMedia('(orientation: landscape)').matches && innerWidth>=740;
        const inside=summary.left>=graph.left-1 && summary.right<=graph.right+1 &&
            summary.top>=graph.top-1 && summary.bottom<=graph.bottom+1;
        const clear=landscape ? summary.right<=divider.left+1 : summary.bottom<=divider.top+1;
        return inside && clear && summary.height===44 && summary.width>120;
    })()""")


@pytest.mark.parametrize('phone', SIZES, indirect=True)
def test_split_view_unified_chrome_summary_and_orbit_sheet(phone):
    client, js, wait, state = open_split(phone)
    wait("!document.querySelector('.workspace-orbit-summary').hidden")
    assert js("""(() => {
        const header=document.querySelector('body>header');
        const buttons=[...header.querySelectorAll('button')].filter(b=>b.offsetWidth>0);
        const labels=buttons.map(b=>b.getAttribute('aria-label')||b.title);
        const boxes=buttons.map(b=>b.getBoundingClientRect());
        const oneRow=boxes.every(r=>Math.abs((r.top+r.height/2)-(boxes[0].top+boxes[0].height/2))<2);
        return buttons.length>=5 && oneRow &&
            buttons.every(b=>b.offsetWidth>=44 && b.offsetHeight>=44 && (b.title||b.getAttribute('aria-label'))) &&
            labels.includes('Back to graph') && labels.includes('Graph and agent panes') &&
            labels.includes('Agent panes only') && labels.includes('Add agents') &&
            labels.includes('Workspace actions') &&
            document.querySelector('[aria-label="Back to graph"]').getBoundingClientRect().left<
                document.querySelector('[aria-label="Graph and agent panes"]').getBoundingClientRect().left &&
            getComputedStyle(document.querySelector('.mobile-brand')).display==='none' &&
            getComputedStyle(document.querySelector('#usage-strip')).display==='none' &&
            !document.querySelector('#phone-home').getClientRects().length &&
            document.querySelector('#home-more').offsetWidth===0 &&
            document.querySelector('#home-tabs').offsetWidth===0 &&
            getComputedStyle(document.querySelector('.graph-toolbar')).display==='none' &&
            getComputedStyle(document.querySelector('.graph-status')).display==='none' &&
            getComputedStyle(document.querySelector('.graph-footer')).display==='none' &&
            getComputedStyle(document.querySelector('#net')).borderTopWidth==='0px' &&
            getComputedStyle(document.querySelector('#net')).borderRadius==='0px';
    })()""")
    assert js("document.querySelector('.workspace-orbit-summary').textContent") == '24h · 1 working · 1 waiting ›'
    assert_summary_geometry(js)

    # Counts follow the existing snapshot without a new endpoint.
    state['snapshot']['agents'][0]['act_state'] = 'wait'
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("document.querySelector('.workspace-orbit-summary').textContent==='24h · 0 working · 2 waiting ›'")
    state['snapshot']['agents'][0]['act_state'] = 'work'
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("document.querySelector('.workspace-orbit-summary').textContent==='24h · 1 working · 1 waiting ›'")

    # The same frames keep their drafts across layouts and the Orbit sheet.
    js("""(() => {
        window.draftFrame=window.reader('SampleAgent');
        for(const frame of document.querySelectorAll('.workspace-reader-frame')){
            const field=frame.contentDocument.querySelector('#terminal-text');
            field.value='Keep '+frame.title;
            field.dispatchEvent(new Event('input',{bubbles:true}));
        }
    })()""")
    assert js("""(() => {
        const frame=window.reader('Peer');
        const field=frame.contentDocument.querySelector('#terminal-text');
        return field.value==='Keep '+frame.title;
    })()""")

    # Conversations-only hides the summary and graph but keeps the top bar.
    js("document.querySelector('[aria-label=\"Agent panes only\"]').click()")
    wait("document.querySelector('#mobile-main').dataset.terminalLayout==='full'")
    assert js("""document.querySelector('.workspace-orbit-summary').hidden &&
        getComputedStyle(document.querySelector('#graph-panel')).display==='none' &&
        document.querySelector('[aria-label=\"Agent panes only\"]').getAttribute('aria-pressed')==='true' &&
        document.querySelector('body>header').querySelector('[aria-label=\"Back to graph\"]').offsetWidth>=44""")
    js("document.querySelector('[aria-label=\"Graph and agent panes\"]').click()")
    wait("!document.querySelector('.workspace-orbit-summary').hidden && document.querySelector('#graph-panel').offsetHeight>0")
    assert_summary_geometry(js)

    # Tapping the summary opens the compact Orbit controls with the Expand card motion.
    js("document.querySelector('.workspace-orbit-summary-button').click()")
    wait("!document.querySelector('#orbit-controls').hidden")
    assert js("""(() => {
        const sheet=document.querySelector('#orbit-controls'), anims=sheet.getAnimations();
        return anims.length===1 && anims[0].effect.getTiming().duration===200 &&
            anims[0].effect.getTiming().easing.replace(/\\s/g,'')==='cubic-bezier(0.18,0.82,0.24,1)' &&
            !document.querySelector('#orbit-main').hidden &&
            ['#orbit-range','#orbit-focus','#orbit-all','#orbit-adjust']
              .every(s=>document.querySelector(s).offsetWidth>0) &&
            !document.querySelector('#orbit-work') && !document.querySelector('#orbit-wait') &&
            !document.querySelector('#orbit-usage') && document.querySelector('#orbit-back').hidden &&
            document.querySelector('.workspace-orbit-summary').hidden;
    })()""")
    # Graph parameters closes the workspace sheet immediately and opens Network settings
    # without the delayed close animation stealing focus back to the summary button.
    js("document.querySelector('#orbit-adjust').click()")
    wait("document.querySelector('#orbit-controls').hidden && !document.querySelector('#settings').hidden")
    assert js("document.querySelector('#settings-title').textContent==='Network settings' && "
              "document.querySelector('#orbit-controls').getAnimations().length===0 && "
              "document.activeElement.id==='settings-close'")
    js("new Promise(resolve=>setTimeout(resolve,250))")
    assert js("document.activeElement.id==='settings-close' && !document.querySelector('#settings').hidden")
    js("document.querySelector('#settings-close').click()")
    wait("document.querySelector('#settings').hidden && !history.state?.orreryLayer")
    assert js("""(() => {
        const main=document.querySelector('#mobile-main');
        return main.classList.contains('workspace-active') &&
            !document.querySelector('.workspace-orbit-summary').hidden &&
            document.activeElement===document.querySelector('.workspace-orbit-summary-button');
    })()""")
    # The normal Orbit sheet close animation and focus restoration remain intact.
    js("document.querySelector('.workspace-orbit-summary-button').click()")
    wait("!document.querySelector('#orbit-controls').hidden")
    js("document.querySelector('#orbit-done').click()")
    wait("document.querySelector('#orbit-controls').getAnimations().some(a=>a.effect.getTiming().duration===120 && "
         "a.effect.getTiming().easing==='ease-in')")
    wait("document.querySelector('#orbit-controls').hidden")
    assert js("""(() => {
        const main=document.querySelector('#mobile-main');
        return main.classList.contains('workspace-active') &&
            !document.querySelector('.workspace-orbit-summary').hidden &&
            document.activeElement===document.querySelector('.workspace-orbit-summary-button');
    })()""")

    # Escape and Back close only the topmost sheet.
    js("document.querySelector('.workspace-orbit-summary-button').click()")
    wait("!document.querySelector('#orbit-controls').hidden")
    js("document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}))")
    wait("document.querySelector('#orbit-controls').hidden")
    assert js("document.querySelector('#mobile-main').classList.contains('workspace-active') && "
              "!document.querySelector('.workspace-orbit-summary').hidden")
    js("document.querySelector('.workspace-orbit-summary-button').click()")
    wait("!document.querySelector('#orbit-controls').hidden && history.state?.orreryLayer===1")
    js("history.back()")
    wait("document.querySelector('#orbit-controls').hidden")
    assert js("history.state===null && document.querySelector('#mobile-main').classList.contains('workspace-active') && "
              "!document.querySelector('.workspace-orbit-summary').hidden")

    # Reduced motion removes both animations.
    client.call('Emulation.setEmulatedMedia', features=[dict(name='prefers-reduced-motion', value='reduce')])
    js("document.querySelector('.workspace-orbit-summary-button').click()")
    wait("!document.querySelector('#orbit-controls').hidden")
    assert js("document.querySelector('#orbit-controls').getAnimations().length===0")
    js("document.querySelector('#orbit-done').click()")
    assert js("document.querySelector('#orbit-controls').hidden")
    client.call('Emulation.setEmulatedMedia', features=[dict(name='prefers-reduced-motion', value='no-preference')])

    # Every interaction kept the original pane iframes and their drafts.
    assert js("""window.reader('SampleAgent')===window.draftFrame &&
        ['SampleAgent','Peer'].every(name=>{
            const frame=window.reader(name), field=frame.contentDocument.querySelector('#terminal-text');
            return field.value==='Keep '+frame.title;
        })""")


@pytest.mark.parametrize('phone', SIZES, indirect=True)
def test_split_view_worktrees_picking_and_demo(phone):
    client, js, wait, state = open_split(phone)
    wait("!document.querySelector('.workspace-orbit-summary').hidden")
    assert js("""(() => {
        window.kept=[window.reader('SampleAgent'),window.reader('Peer')];
        for(const frame of document.querySelectorAll('.workspace-reader-frame')){
            const field=frame.contentDocument.querySelector('#terminal-text');
            field.value='Pane '+frame.title;
            field.dispatchEvent(new Event('input',{bubbles:true}));
        }
        return true;
    })()""")

    # Worktrees toggle lives in ⋯; the summary collapses above the table.
    js("document.querySelector('[aria-label=\"Workspace actions\"]').click()")
    wait("document.querySelector('.workspace-menu').open")
    assert js("""(() => {
        const buttons=[...document.querySelectorAll('.workspace-menu button')];
        return ['Worktrees','Orbit controls','Usage','Machine resources','Theme','Done']
            .every(label=>buttons.some(b=>b.textContent.trim().startsWith(label))) &&
            buttons.every(b=>b.offsetHeight>=44);
    })()""")
    js("document.querySelector('[data-workspace-action=worktrees]').click()")
    wait("!document.querySelector('.wt-view').hidden")
    assert js("""document.querySelector('.workspace-orbit-summary').hidden &&
        document.querySelector('#graph-panel').classList.contains('wt-active') &&
        document.querySelector('.wt-view').parentElement===document.querySelector('#graph-panel') &&
        getComputedStyle(document.querySelector('.graph-toolbar')).display==='none' &&
        getComputedStyle(document.querySelector('.graph-status')).display==='none' &&
        getComputedStyle(document.querySelector('.graph-footer')).display==='none'""")
    js("document.querySelector('[aria-label=\"Workspace actions\"]').click()")
    wait("document.querySelector('.workspace-menu').open")
    assert js("document.querySelector('[data-workspace-action=worktrees]').getAttribute('aria-pressed')==='true'")
    js("document.querySelector('[data-workspace-action=orbit]').click()")
    wait("!document.querySelector('#orbit-controls').hidden && document.querySelector('.wt-view').hidden")
    assert js("document.querySelector('.workspace-orbit-summary').hidden")
    js("document.querySelector('#orbit-done').click()")
    wait("document.querySelector('#orbit-controls').hidden")
    assert js("!document.querySelector('.workspace-orbit-summary').hidden && document.querySelector('.wt-view').hidden")

    # workspace-picking keeps search/confirm/cancel and hides legacy chrome.
    js("document.querySelector('[aria-label=\"Add agents\"]').click()")
    wait("document.querySelector('.workspace-picker').open")
    js("document.querySelector('[aria-label=\"Select from the graph\"]').click()")
    wait("document.querySelector('#mobile-main').classList.contains('workspace-picking')")
    assert js("""(() => {
        const main=document.querySelector('#mobile-main');
        const buttons=[...document.querySelectorAll('.workspace-graph-tools button')].filter(b=>b.offsetWidth>0);
        const labels=buttons.map(b=>b.getAttribute('aria-label')||b.title);
        return main.classList.contains('workspace-active') &&
            buttons.length===3 && buttons.every(b=>b.offsetWidth>=44 && b.offsetHeight>=44 &&
                (b.getAttribute('aria-label')||b.title)) &&
            labels.includes('Search the agent list') && labels.includes('Cancel graph selection') &&
            labels.some(l=>l.startsWith('Open ')||l.startsWith('Show ')) &&
            getComputedStyle(document.querySelector('.graph-toolbar')).display==='none' &&
            getComputedStyle(document.querySelector('.graph-status')).display==='none' &&
            getComputedStyle(document.querySelector('.graph-footer')).display==='none' &&
            !document.querySelector('.workspace-orbit-summary').hidden;
    })()""")
    js("document.querySelector('.workspace-graph-tools [aria-label=\"Cancel graph selection\"]').click()")
    wait("!document.querySelector('#mobile-main').classList.contains('workspace-picking')")
    assert js("document.querySelector('#mobile-main').classList.contains('workspace-active') && "
              "!document.querySelector('.workspace-orbit-summary').hidden")

    # Demo mode masks labels while keeping the summary counts and controls usable.
    js("document.documentElement.dataset.demo='on'")
    wait("OrreryPeople.masked()===true")
    assert js("""(() => {
        const summary=document.querySelector('.workspace-orbit-summary');
        return summary.textContent==='24h · 1 working · 1 waiting ›' &&
            !/SampleAgent|Peer/i.test(summary.outerHTML) &&
            !/SampleAgent|Peer/i.test(document.querySelector('body>header').outerHTML);
    })()""")
    js("document.querySelector('.workspace-orbit-summary-button').click()")
    wait("!document.querySelector('#orbit-controls').hidden")
    assert js("""(() => {
        const sheet=document.querySelector('#orbit-controls');
        return !/SampleAgent|Peer/i.test(sheet.outerHTML) &&
            ['#orbit-range','#orbit-focus','#orbit-all','#orbit-adjust'].every(s=>{
                const el=document.querySelector(s);
                return el && el.offsetWidth>0 && !/SampleAgent|Peer/i.test(el.outerHTML);
            }) &&
            !document.querySelector('#orbit-work') && !document.querySelector('#orbit-wait');
    })()""")
    js("document.querySelector('#orbit-done').click()")
    wait("document.querySelector('#orbit-controls').hidden")
    js("document.documentElement.dataset.demo='off'")
    wait("!OrreryPeople.masked()")

    # Worktrees and picking never rebuilt the panes or dropped their drafts.
    assert js("""window.kept.every((frame,i)=>document.querySelectorAll('.workspace-reader-frame')[i]===frame) &&
        ['SampleAgent','Peer'].every(name=>{
            const frame=window.reader(name), field=frame.contentDocument.querySelector('#terminal-text');
            return field.value==='Pane '+frame.title;
        })""")


@pytest.mark.parametrize('phone', SIZES, indirect=True)
def test_split_view_keyboard_navigation(phone):
    client, js, wait, state = open_split(phone)
    wait("!document.querySelector('.workspace-orbit-summary').hidden")
    wait("document.querySelector('[aria-label=\"Workspace actions\"]').offsetWidth>=44")
    js("document.querySelector('[aria-label=\"Back to graph\"]').focus()")
    seen = []
    for _ in range(10):
        label = js("document.activeElement?.getAttribute('aria-label') || document.activeElement?.title")
        if label and label not in seen:
            seen.append(label)
        key(client, 'Tab', 'Tab', 9)
    for expected in ('Back to graph', 'Graph and agent panes', 'Agent panes only', 'Add agents', 'Workspace actions'):
        assert expected in seen, (expected, seen)
    js("document.querySelector('[aria-label=\"Workspace actions\"]').focus()")
    key(client, 'Enter', 'Enter', 13, text='\r')
    wait("document.querySelector('.workspace-menu').open")
    key(client, 'Escape', 'Escape', 27)
    wait("!document.querySelector('.workspace-menu').open")
    assert js("document.querySelector('#mobile-main').classList.contains('workspace-active')")
    js("document.querySelector('.workspace-orbit-summary-button').focus()")
    key(client, 'Enter', 'Enter', 13, text='\r')
    wait("!document.querySelector('#orbit-controls').hidden")
    key(client, 'Escape', 'Escape', 27)
    wait("document.querySelector('#orbit-controls').hidden")
    assert js("document.querySelector('#mobile-main').classList.contains('workspace-active') && "
              "document.activeElement===document.querySelector('.workspace-orbit-summary-button')")
