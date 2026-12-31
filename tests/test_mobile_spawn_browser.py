"""Mobile launch form and failure copy against a private browser fixture."""
import base64
import json
import os
from pathlib import Path

import pytest

from dashboard.mobile_spawn import MobileSpawn
from mobile_reader_browser import phone  # noqa: F401
from test_mobile_spawn import local_catalog


def open_local_editor(phone, source=local_catalog):
    _, js, wait, state = phone
    state['spawn_catalog'] = MobileSpawn(source, None, None).catalog('fixture', configurable=True)
    js("OrreryMobileTerminal.close();document.querySelector('#mobile-new-agent').click()")
    wait("!document.querySelector('#spawn-editor').hidden")
    js("""document.querySelector('#spawn-model-chip').click();
        document.querySelector('#spawn-provider-tabs [aria-label=Local]').click();
        document.querySelector('#spawn-settings-close').click();
        const task=document.querySelector('#spawn-task');
        task.value='Review the cache benchmark and summarize the result.';
        task.dispatchEvent(new Event('input'));""")


def test_fast_disappears_without_moving_launch_or_leaking_speed(phone):
    _, js, wait, state = phone
    source = local_catalog()
    source['providers'] = [dict(id='codex', label='Codex',
        models=[dict(id='quick', default=True), dict(id='regular')],
        harnesses=[dict(id='codex-cli', available=True)],
        model_speeds={'quick':['standard','fast']}, model_speed_defaults={'quick':'standard'})]
    state['spawn_catalog'] = MobileSpawn(lambda: source, None, None).catalog('fixture', configurable=True)
    js("OrreryMobileTerminal.close();document.querySelector('#mobile-new-agent').click()")
    wait("!document.querySelector('#spawn-editor').hidden")
    js("""const el=id=>document.getElementById(id);
        const positions=()=>['launch-access','spawn-review-button'].map(id=>el(id).getBoundingClientRect().x);
        const before=positions();
        el('launch-speed').click()""")
    assert js("el('launch-speed').offsetWidth>0 && el('launch-speed').ariaPressed==='true'")
    js("""el('spawn-model-chip').click();
        document.querySelector('#spawn-model-list [title="regular"] input').click();
        el('spawn-settings-close').click()""")
    assert js("!el('launch-speed').offsetWidth && JSON.stringify(before)===JSON.stringify(positions())")
    state['spawn_receipt'] = {'state': 'failed'}
    js("""el('spawn-task').value='Check the fixture.';
        el('spawn-task').dispatchEvent(new Event('input'));el('spawn-review-button').click()""")
    wait("el('spawn-notice').textContent.startsWith('Launch failed.')")
    posted, = [body for operation, body in state['calls'] if operation == 'spawn']
    assert state['spawn_catalog']['models'][posted['model']]['model'] == 'regular'
    assert not {'speed', 'fast', 'service_tier'} & posted.keys()


@pytest.mark.parametrize("full", [False, True])
def test_last_task_recovery_is_opt_in_and_never_overwrites(phone, full):
    _, js, wait, state = phone
    open_local_editor(phone)
    state['spawn_receipt'] = {'state': 'ready', 'name': 'QuietCurie'}
    initial = js("task.value")
    if full:
        js("document.querySelector('#launch-access').click()")
    js("document.querySelector('#spawn-review-button').click()")
    wait("document.querySelector('#spawn-result button:last-child')?.textContent==='Done'")
    js("""document.querySelector('#spawn-result button:last-child').click();
        document.querySelector('#mobile-new-agent').click()""")
    wait("!document.querySelector('#spawn-editor').hidden")
    js("document.querySelector('#launch-options').click()")
    assert js("const restore=document.querySelector('#launch-restore'); !!restore.offsetWidth") == full
    if full:
        js("document.querySelector('#launch-menu').hidePopover()")
        state['spawn_receipt'] = {'state': 'failed'}
        js("""task.value='Another request';task.dispatchEvent(new Event('input'));
            document.querySelector('#spawn-review-button').click()""")
        wait("document.querySelector('#spawn-notice').textContent.startsWith('Launch failed.')")
        js("document.querySelector('#spawn-result button').click()")
        assert js("task.value='new';restore.click();task.value==='new'")
        js("task.value='';task.dispatchEvent(new Event('input'));restore.click()")
        assert js("task.value") == initial
        assert js("document.querySelector('#launch-access').ariaPressed") == 'false'


def test_direct_launch_double_click_and_failure_retains_editor(phone):
    _, js, wait, state = phone
    open_local_editor(phone)
    state['spawn_receipt'] = {'state': 'failed'}
    assert js("""getComputedStyle(document.getElementById('spawn-task')).resize === 'none' &&
        document.querySelector('#launch-access .lock-link').getClientRects().length === 1""")
    js("""const byId = id => document.getElementById(id);
        byId('launch-access').click();""")
    assert js("""!byId('launch-access').querySelector('.lock-link').getClientRects().length &&
        byId('launch-speed').getBoundingClientRect().right < byId('launch-access').getBoundingClientRect().left""")
    js("""
        byId('spawn-review-button').click();
        byId('spawn-review-button').click();""")
    wait("byId('spawn-notice').textContent.startsWith('Launch failed.')")
    posted, = [body for operation, body in state['calls'] if operation == 'spawn']
    assert posted['access_mode'] == 'full'
    js("byId('spawn-result').querySelector('button').click()")
    assert js("byId('spawn-task').value") == posted['task']
    assert js("byId('spawn-harness').value") == posted['harness']
    assert js("byId('launch-access').getAttribute('aria-pressed')") == 'false'


@pytest.mark.parametrize('phone', [(844, 390)], indirect=True)
def test_landscape_keyboard_keeps_launch_reachable(phone):
    _, js, _, _ = phone
    open_local_editor(phone)
    js("""const launchSheet=document.querySelector('#spawn-sheet');
        launchSheet.style.setProperty('--spawn-visible-height','184px');
        launchSheet.style.setProperty('--spawn-visible-bottom','206px');
        document.querySelector('#spawn-task').focus();
        launchSheet.scrollTop=launchSheet.scrollHeight;""")
    assert js("""launchSheet.scrollWidth <= launchSheet.clientWidth &&
        document.querySelector('#spawn-review-button').getBoundingClientRect().bottom <= 184""")
    js("document.querySelector('#launch-access').click();document.querySelector('#launch-review').click()")
    assert js("!document.querySelector('#spawn-review').hidden")
    assert js("document.querySelector('#spawn-summary').textContent.includes('Full access')")


def test_back_dismisses_only_the_top_launch_menu(phone):
    _, js, wait, _ = phone
    open_local_editor(phone, lambda: {**local_catalog(), 'computer_modes':['off','view','control'],
                                      'browser_modes':{'hermes':['off','temporary','personal']}})
    js("const panel = id => document.getElementById(id)")
    wait("history.state?.orreryLayer===1")
    for trigger, opened in [
        ('spawn-browser', "panel('spawn-browser-menu').matches(':popover-open')"),
        ('spawn-computer', "panel('spawn-computer-menu').matches(':popover-open')"),
        ('launch-options', "panel('launch-menu').matches(':popover-open')"),
        ('spawn-folder-chip', "panel('spawn-folder-chip').ariaExpanded==='true'"),
        ('spawn-model-chip', "panel('spawn-settings').open"),
    ]:
        js(f"panel('{trigger}').click()")
        wait(f"history.state?.orreryLayer===2 && {opened}")
        js("history.back()")
        wait(f"history.state?.orreryLayer===1 && !({opened})")
        assert js("panel('spawn-sheet').open && !!panel('spawn-task').value")
    js("history.back()")
    wait("!panel('spawn-sheet').open")


def browser_choice(label):
    return ("[...document.querySelectorAll('#spawn-browser-menu > button:not([hidden])')]"
            f".find(button => button.textContent === {json.dumps(label)})")


NO_CAUSE = 'No cause was recorded. See dashboard/logs/spawn.log on the computer.\n'


def test_inline_folder_picker_quick_choices_search_and_demo(phone):
    client, js, wait, state = phone
    project = dict(index=0, path='/workspaces/projects', label='Projects')
    archive = dict(index=1, path='/workspaces/archive', label='Archive')
    recent = dict(index=2, path='/workspaces/projects/reports', label='reports')
    package = dict(index=3, path='/workspaces/projects/packages', label='packages')
    match = dict(index=4, path='/workspaces/projects/packages/cache-bench', label='cache-bench')
    state['spawn_dirs'] = {
        0: dict(roots=[project, archive], breadcrumbs=[project], directories=[package, recent], truncated=False),
        1: dict(roots=[project, archive], breadcrumbs=[archive], directories=[], truncated=False),
        3: dict(roots=[project, archive], breadcrumbs=[project, package], directories=[match], truncated=False),
        4: dict(roots=[project, archive], breadcrumbs=[project, package, match], directories=[], truncated=False),
    }
    state['spawn_search'] = {(0, 'cache'): dict(directories=[match], truncated=False)}
    source = {**local_catalog(), 'dirs': [project, archive]}
    state['spawn_catalog'] = dict(MobileSpawn(lambda: source, None, None).catalog('fixture', configurable=True),
                                  folder_picker=True, last_directory=recent)
    js("OrreryMobileTerminal.close();document.querySelector('#mobile-new-agent').click()")
    wait("!document.querySelector('#spawn-editor').hidden")
    js("""const $folder=id=>document.getElementById(id);
      const pickerClosed=()=>$folder('spawn-folder-picker').inert;
      const currentFolder=()=>$folder('spawn-folder-crumbs').querySelector('[aria-current]')?.textContent;
      $folder('spawn-task').value='Review the cache benchmark and summarize the result.';
      $folder('spawn-task').dispatchEvent(new Event('input'));
      $folder('spawn-folder-chip').click();""")
    assert js("$folder('spawn-directory').value") == '0'
    assert js("[...$folder('spawn-folder-quick').children].map(button=>[button.innerText,button.ariaLabel])") == [
        ['reports', 'Last used: ' + recent['path']], ['Projects', 'Default: ' + project['path']],
    ]
    assert js("$folder('spawn-folder-roots').hidden && !$folder('spawn-folder-use').hidden && $folder('spawn-review-button').hidden")
    assert js("getComputedStyle($folder('spawn-folder-picker')).transitionProperty.includes('grid-template-rows')")
    js("$folder('spawn-folder-quick').firstElementChild.click()")
    assert js("$folder('spawn-directory').value === '2' && pickerClosed()")
    assert js("document.activeElement===$folder('spawn-folder-chip') && !$folder('spawn-review-button').hidden")
    assert not any(operation == 'spawn' for operation, _ in state['calls'])

    js("$folder('spawn-folder-chip').click();$folder('spawn-folder-quick').children[1].click();$folder('spawn-folder-chip').click()")
    wait("$folder('spawn-folder-list').children.length===2")
    js("$folder('spawn-folder-list').firstElementChild.click()")
    wait("currentFolder()==='packages'")
    assert js("""(() => {
      const task = $folder('spawn-task').getBoundingClientRect();
      const picker = $folder('spawn-folder-picker').getBoundingClientRect();
      const action = $folder('spawn-folder-use').getBoundingClientRect();
      return task.bottom < picker.top && task.left === picker.left && task.right === picker.right && action.right === task.right;
    })()""")
    client.call('Emulation.setEmulatedMedia', features=[{'name':'prefers-reduced-motion', 'value':'reduce'}])
    assert js("getComputedStyle($folder('spawn-folder-picker')).transitionProperty === 'none'")
    client.call('Emulation.setEmulatedMedia', features=[])
    js("$folder('spawn-folder-use').click()")
    assert js("$folder('spawn-directory').value === '3' && pickerClosed()")
    js("$folder('spawn-folder-chip').click()")
    wait("currentFolder()==='packages'")
    js("$folder('spawn-folder-search').focus()")
    client.call('Input.dispatchKeyEvent', type='rawKeyDown', key='Escape', code='Escape', windowsVirtualKeyCode=27)
    client.call('Input.dispatchKeyEvent', type='keyUp', key='Escape', code='Escape', windowsVirtualKeyCode=27)
    wait("$folder('spawn-sheet').open && pickerClosed()")
    js("$folder('spawn-folder-chip').click()")
    wait("currentFolder()==='packages'")
    js("$folder('spawn-folder-locations').click()")
    assert js("""$folder('spawn-folder-search-field').hidden && $folder('spawn-folder-quick').hidden
      && !$folder('spawn-folder-roots').hidden""")
    js("$folder('spawn-folder-roots').children[1].click()")
    wait("currentFolder()==='archive' && $folder('spawn-folder-status').textContent==='No subfolders.'")
    js("$folder('spawn-folder-locations').click();$folder('spawn-folder-roots').firstElementChild.click()")
    wait("currentFolder()==='projects'")
    js("$folder('spawn-folder-list').firstElementChild.click()")
    wait("currentFolder()==='packages'")
    js("$folder('spawn-folder-crumbs').querySelector('button').click()")
    wait("$folder('spawn-folder-list').children.length===2")
    js("""const searchFolder=$folder('spawn-folder-search');
      searchFolder.value='cache';searchFolder.dispatchEvent(new Event('input'));""")
    wait("$folder('spawn-folder-list').textContent.includes('cache-bench')")
    assert js("$folder('spawn-folder-list').querySelector('small').textContent") == package['path']
    assert js("!$folder('spawn-folder-use').hidden && $folder('spawn-review-button').hidden")

    js("""window.OrreryDemoMask={};
      window.OrreryDemo={on:false,ready:Promise.resolve(),refresh(state){this.on=state.on;}};""")
    state['demo'] = dict(version=1, supported=True, on=True, words=[], identity={'users': ['fixture-user'], 'hosts': []})
    js("window.OrreryMobileDemo.refresh().then(()=>true)")
    wait("window.OrreryDemo.on && document.documentElement.dataset.demoSync === 'ready'")
    assert js("searchFolder.value === 'cache' && $folder('spawn-folder-quick').children.length === 2")
    assert js("$folder('spawn-folder-list').querySelector('small').textContent") == package['path']
    js("$folder('spawn-folder-list').firstElementChild.click()")
    wait("currentFolder()==='cache-bench'")
    assert js("[...$folder('spawn-folder-crumbs').querySelectorAll('button, span')].map(item=>item.textContent)") == [
        'projects', 'packages', 'cache-bench',
    ]
    js("$folder('spawn-folder-use').click();$folder('spawn-editor').requestSubmit()")
    assert js("$folder('spawn-summary').querySelector('.spawn-summary-folder span').firstChild.textContent") == 'cache-bench'
    assert js("$folder('spawn-summary').querySelector('.spawn-summary-folder').title") == 'Launch directory: ' + match['path']
    state['spawn_receipt'] = {'state':'ready','name':'FixtureCurie'}
    js("$folder('spawn-confirm').click()")
    wait("$folder('spawn-notice').textContent.includes('is ready')")
    [posted] = [body for operation, body in state['calls'] if operation == 'spawn']
    assert posted['directory'] == 4 and posted['remember_directory'] is True


def test_open_code_go_icon_and_provider_order(phone):
    _, js, wait, state = phone
    models = [
        ('deepseek', 'DeepSeek', 'dsh'), ('opencode-go', 'OpenCode Go', 'hermes'),
        ('gemini', 'Gemini', 'antigravity'), ('codex', 'Codex', 'codex-cli'),
        ('claude', 'Claude', 'claude-code'),
    ]
    source = local_catalog()
    source['providers'].extend([
        {'id': provider, 'label': label, 'models': [{'id': provider+'-fixture'}],
         'harnesses': [{'id': harness, 'available': True}]}
        for provider, label, harness in models
    ])
    state['spawn_catalog'] = MobileSpawn(lambda: source, None, None).catalog('fixture', configurable=True)
    js("OrreryMobileTerminal.close();document.querySelector('#mobile-new-agent').click()")
    wait("!document.querySelector('#spawn-editor').hidden")
    js("document.querySelector('#spawn-model-chip').click()")
    wait("document.querySelector('#spawn-provider-tabs [aria-label=\"OpenCode Go\"] img')?.naturalWidth>0")
    assert js("[...document.querySelectorAll('#spawn-provider-tabs button')].map(tab=>tab.getAttribute('aria-label'))") == [
        'Claude','Codex','Gemini','OpenCode Go','DeepSeek','Local',
    ]


@pytest.mark.parametrize('current_default', [False, True])
def test_model_picker_folds_old_generations_and_prefers_a_current_default(phone, current_default):
    _, js, wait, state = phone
    source = {
        'dirs':[{'path':'/workspace','label':'Workspace'}],
        'providers':[
            {'id':'codex', 'label':'Codex', 'overflow_models':['gpt-5.5'],
             'harnesses':[{'id':'codex-cli', 'available':True}],
             'models':[{'id':'gpt-6-astra', 'default':current_default}, {'id':'gpt-6.2-sol'},
                       {'id':'gpt-6.1-sol', 'default':True},
                       {'id':'gpt-5.5'}, {'id':'gpt-5.4-preview', 'overflow':True}]},
            {'id':'claude', 'label':'Claude',
             'harnesses':[{'id':'claude-code', 'available':True}],
             'models':[{'id':'claude-4-6-opus'}, {'id':'claude-opus-4-10'},
                       {'id':'claude-opus-4-10-20251001'}, {'id':'claude-opus-4-5'}]},
        ],
    }
    state['spawn_catalog'] = MobileSpawn(lambda: source, None, None).catalog('fixture', configurable=True)
    js("OrreryMobileTerminal.close();document.querySelector('#mobile-new-agent').click()")
    wait("!document.querySelector('#spawn-editor').hidden")
    js("""const launch = id => document.getElementById('spawn-' + id);
      const list = launch('model-list'), search = launch('model-search');
      const names = (selector) => [...list.querySelectorAll(selector)].map(node =>
        node.querySelector('.spawn-model-label').textContent);
      const overflow = () => list.querySelector('.spawn-model-overflow');
      const selectedName = () => launch('model-name').textContent;
      const tab = name => launch('provider-tabs').querySelector('[aria-label="' + name + '"]');
      const findModel = query => { search.value = query; search.dispatchEvent(new Event('input')); };
      launch('model-chip').click();""")
    expected = 'gpt-6-astra' if current_default else 'gpt-6.2-sol'
    assert js('selectedName()') == expected
    assert js("names(':scope > .spawn-model-choice')") == ['gpt-6-astra', 'gpt-6.2-sol']
    assert js("names('details .spawn-model-choice')") == ['gpt-6.1-sol', 'gpt-5.5', 'gpt-5.4-preview']
    assert js("!overflow().open && overflow().querySelector('summary').textContent === 'More models (3)'")
    js("overflow().querySelector('summary').click()")
    assert js('overflow().open')
    js("findModel('sol')")
    assert js("overflow() === null")
    assert js("names('.spawn-model-choice')") == ['gpt-6.2-sol', 'gpt-6.1-sol']
    js("list.querySelector('.spawn-model-choice:last-child input').click();findModel('')")
    assert js("selectedName() === 'gpt-6.1-sol' && overflow().open")
    js("launch('settings-close').click();launch('model-chip').click()")
    assert js("selectedName() === 'gpt-6.1-sol' && overflow().open")
    js("tab('Claude').click()")
    assert js("names(':scope > .spawn-model-choice')") == ['claude-opus-4-10', 'claude-opus-4-10-20251001']
    assert js("names('details .spawn-model-choice')") == ['claude-4-6-opus', 'claude-opus-4-5']
    js("tab('Codex').click()")
    assert js('selectedName()') == expected
    assert js('!overflow().open')


@pytest.mark.parametrize('provider_id', ['local', 'opencode-go'])
def test_local_urls_and_opencode_go_keep_their_full_model_list_and_default(phone, provider_id):
    _, js, wait, state = phone
    models = [{'id':'gpt-6.1-sol', 'default':True}, {'id':'gpt-6.2-sol'}, {'id':'gpt-fixture'}]
    expected = [model['id'] for model in models]
    if provider_id == 'local':
        for index, model in enumerate(models[:2]):
            model['url_index'] = index
            expected[index] += f' (URL {index + 1})'
    provider = {'id':provider_id, 'label':provider_id, 'models':models,
                'overflow_models':['gpt-fixture'], 'harnesses':[{'id':'hermes', 'available':True}]}
    if provider_id == 'local':
        provider.update(id='fixture-connection', locality='local')
    source = {**local_catalog(), 'providers':[provider]}
    state['spawn_catalog'] = MobileSpawn(lambda: source, None, None).catalog('fixture', configurable=True)
    js("OrreryMobileTerminal.close();document.querySelector('#mobile-new-agent').click()")
    wait("!document.querySelector('#spawn-editor').hidden")
    js("document.querySelector('#spawn-model-chip').click()")
    assert js("document.querySelector('#spawn-model-list .spawn-model-overflow') === null")
    assert js("""[...document.querySelectorAll('#spawn-model-list .spawn-model-label')]
                 .map(label=>label.textContent)""") == expected
    assert js("document.querySelector('#spawn-model-name').textContent") == expected[0]
    assert js("""document.querySelector('#spawn-model-list input:checked').nextElementSibling.textContent""") == expected[0]


@pytest.mark.parametrize('reason, message', [
    ('unsupported_tools', NO_CAUSE + 'Turn off optional tools or choose another harness.'),
    ('model_unavailable', NO_CAUSE + 'Choose another model or harness.'),
    ({'failure_reason':'browser_setup', 'failure_stage':'settings',
      'failure_text':'ego lite needs a configured profile in Telemetry Settings for this sign-in choice.'},
     'Launch settings: ego lite needs a configured profile in Telemetry Settings for this sign-in choice.\n'
     'Check Browser settings on your computer or turn off Browser.'),
    ('/fixture/private configuration', NO_CAUSE + 'Check the launch settings and try again.'),
    ({'failure_reason':'check_settings', 'failure_stage':'workspace',
      'failure_text':'agentstack: cannot resolve repository metadata for invocation target'},
     'Working folder: agentstack: cannot resolve repository metadata for invocation target\n'
     'Check the launch settings and try again.'),
    ({'failure_reason':'check_settings', 'failure_stage':'startup'},
     'Agent start: no cause was recorded. See dashboard/logs/spawn.log on the computer.\n'
     'Check the launch settings and try again.'),
])
def test_local_tool_selection_and_launch_failure(phone, reason, message):
    _, js, wait, state = phone
    open_local_editor(phone)
    assert js("document.querySelector('#spawn-model-name').textContent") == 'inkling-2-mini (URL 1)'
    assert js("document.querySelector('#spawn-harness').value") == 'hermes'
    assert js("document.querySelector('#spawn-computer').getAttribute('aria-checked')") == 'true'
    assert js("document.querySelector('#spawn-browser').closest('.spawn-tool').hidden")
    js("const directory=document.querySelector('#spawn-directory');directory.value='1';directory.dispatchEvent(new Event('change'))")
    assert not js("document.querySelector('#spawn-browser').closest('.spawn-tool').hidden")
    assert js("document.querySelector('#spawn-browser').getAttribute('aria-checked')") == 'true'
    js("directory.value='0';directory.dispatchEvent(new Event('change'));document.querySelector('#spawn-editor').requestSubmit()")
    assert js("document.querySelector('#spawn-browser').getAttribute('aria-checked')") == 'false'
    assert not js("Boolean(document.querySelector('#spawn-summary [aria-label^=Browser]'))")
    state['spawn_receipt'] = {'state':'failed', **(reason if isinstance(reason, dict) else {'failure_reason':reason})}
    js("document.querySelector('#spawn-confirm').click()")
    wait("document.querySelector('#spawn-notice').textContent.startsWith('Launch failed.')")
    assert js("document.querySelector('#spawn-notice').innerText") == 'Launch failed.\n' + message
    assert js("document.querySelector('#spawn-result button').textContent") == 'Edit'
    posted = [body for operation, body in state['calls'] if operation == 'spawn']
    assert len(posted) == 1
    assert posted[0]['computer'] and 'browser' not in posted[0]
    js("document.querySelector('#spawn-result button').click()")
    wait("!document.querySelector('#spawn-editor').hidden")
    assert js("document.querySelector('#spawn-task').value") == posted[0]['task']


@pytest.mark.parametrize('temporary_name', [None, 'Brave', 'Edge'], ids=['chrome', 'brave', 'edge'])
@pytest.mark.parametrize('offer_ego', [False, True], ids=['three-modes', 'four-modes'])
def test_browser_icon_opens_offered_modes_and_posts_the_choice(phone, offer_ego, temporary_name):
    _, js, wait, state = phone
    modes = ['off', 'temporary', 'personal']
    temporary_label = 'Temporary ' + (temporary_name or 'Chrome')
    labels = ['Off', temporary_label, 'My Browser']
    if offer_ego:
        modes.append('ego')
        labels.append('ego lite')
    open_local_editor(phone, lambda: {**local_catalog(), 'browser_modes':{'hermes':modes},
        'browser': {'temporary_browser_name': temporary_name} if temporary_name else {}})
    hint = '' if offer_ego else '. Other modes need a compatible Chrome setup.'
    assert js("document.querySelector('#spawn-browser').ariaLabel") == 'Browser: My Browser' + hint
    js("document.querySelector('#spawn-browser').click()")
    wait("document.querySelector('#spawn-browser-menu').matches(':popover-open')")
    assert js("[...document.querySelectorAll('#spawn-browser-menu > button:not([hidden])')].map(b=>b.textContent)") == labels
    assert js("document.querySelector('#spawn-ego-auth').hidden")
    if offer_ego:
        js(f"{browser_choice('ego lite')}.click()")
        assert not js("document.querySelector('#spawn-ego-auth').hidden")
        js("document.querySelector('#spawn-ego-auth [data-ego-auth=public]').click()")
    js(f"{browser_choice(temporary_label)}.click()")
    assert js("document.querySelector('#spawn-browser').dataset.browserMode") == 'temporary'
    assert js("document.querySelector('#spawn-ego-auth').hidden")
    js("document.querySelector('#spawn-editor').requestSubmit()")
    assert temporary_label in js("document.querySelector('#spawn-summary').textContent")
    state['spawn_receipt'] = {'state':'ready','name':'FixtureCurie'}
    js("document.querySelector('#spawn-confirm').click()")
    wait("document.querySelector('#spawn-notice').textContent.includes('is ready')")
    [posted] = [body for operation, body in state['calls'] if operation == 'spawn']
    assert posted['browser_mode'] == 'temporary' and 'browser' not in posted and 'browser_auth' not in posted


def open_ego_profile_choices(js, wait):
    js("document.querySelector('#spawn-browser').click()")
    wait("document.querySelector('#spawn-browser-menu').matches(':popover-open')")
    js(f"{browser_choice('ego lite')}.click()")


@pytest.mark.parametrize(('public', 'login_count', 'available', 'login_hint'), [
    (False, 0, None, 'Configure a login profile in Settings'),
    (False, 1, 'login', 'acts as you'),
    (True, 2, 'public', 'Multiple profiles — use Desktop'),
])
def test_ego_profile_choices_follow_mobile_catalog(phone, public, login_count, available, login_hint):
    _, js, wait, state = phone
    shim_notice = 'On WSL2, ego lite uses a private Windows shim for each managed child.'
    browser = {'public_profile': {'id':'fixture-public'} if public else None, 'login_profile_count': login_count,
               'ego': {'state':'ready', 'reason':shim_notice}}
    open_local_editor(phone, lambda: {**local_catalog(), 'browser_modes':{'hermes':['off', 'ego']},
                                      'browser':browser})
    open_ego_profile_choices(js, wait)
    for auth, disabled, hint in (
        ('public', not public, 'public profile' if public else 'Set public profile in Settings'),
        ('login', login_count != 1, login_hint),
    ):
        button = f"document.querySelector('[data-ego-auth={auth}]')"
        assert js(f"{button}.disabled") is disabled
        assert js(f"{button}.querySelector('small').textContent") == hint
        if disabled:
            js(f"{button}.click()")
    assert js("document.querySelector('#spawn-review-button').disabled")
    if available is None:
        assert js("document.querySelector('#spawn-ego-reason').textContent") == 'Configure an ego lite profile in Settings.'
        js("document.querySelector('#spawn-editor').requestSubmit()")
        assert js("document.querySelector('#spawn-review').hidden")
        assert not [body for operation, body in state['calls'] if operation == 'spawn']
    else:
        assert js("document.querySelector('#spawn-ego-reason').textContent") == shim_notice
        js(f"document.querySelector('[data-ego-auth={available}]').click()")
        assert not js("document.querySelector('#spawn-review-button').disabled")
        js("document.querySelector('#spawn-editor').requestSubmit()")
        state['spawn_receipt'] = {'state':'ready', 'name':'FixtureCurie'}
        js("document.querySelector('#spawn-confirm').click()")
        wait("document.querySelector('#spawn-notice').textContent.includes('is ready')")
        [posted] = [body for operation, body in state['calls'] if operation == 'spawn']
        assert (posted['browser_mode'], posted['browser_auth']) == ('ego', available)
        assert 'browser_profile' not in posted


def test_ego_public_default_and_hints_follow_catalog_reload(phone):
    _, js, wait, state = phone
    source = local_catalog()
    source['providers'][0].update(id='opencode-go', label='OpenCode Go')
    source['browser_modes'] = {'hermes':['off', 'ego']}
    source['browser'] = {'public_profile':None, 'login_profile_count':1}
    public = "document.querySelector('[data-ego-auth=public]')"

    def reload_catalog():
        state['spawn_catalog'] = MobileSpawn(lambda: source, None, None).catalog('fixture', configurable=True)
        js("""new Promise(resolve => {
          const sheet = document.querySelector('#spawn-sheet');
          if (!sheet.open) return resolve(true);
          sheet.addEventListener('close', () => resolve(true), {once:true});
          document.querySelector('#spawn-close').click();
        })""")
        js("OrreryMobileTerminal.close();document.querySelector('#mobile-new-agent').click()")
        wait("!document.querySelector('#spawn-editor').hidden")

    reload_catalog()
    js("""const task=document.querySelector('#spawn-task');task.value='Review the benchmark.';
      task.dispatchEvent(new Event('input'));""")
    open_ego_profile_choices(js, wait)
    assert js(f"{public}.getAttribute('aria-pressed')") == 'false'
    assert js("document.querySelector('#spawn-review-button').disabled")

    source['browser']['public_profile'] = {'id':'fixture-public'}
    reload_catalog()
    open_ego_profile_choices(js, wait)
    assert js(f"{public}.querySelector('small').textContent") == 'public profile'
    assert js(f"{public}.getAttribute('aria-pressed')") == 'true'
    assert not js("document.querySelector('#spawn-review-button').disabled")

    source['browser']['public_profile'] = None
    reload_catalog()
    assert js(f"{public}.getAttribute('aria-pressed')") == 'false'
    assert js(f"{public}.disabled&&document.querySelector('#spawn-review-button').disabled")


@pytest.mark.parametrize(('modes', 'fallback'), [
    (['off','temporary','personal'], 'temporary'),
    (['off','personal'], 'off'),
])
@pytest.mark.parametrize('unavailable', [False, True], ids=['probe-timeout', 'chrome-stopped'])
def test_legacy_my_browser_diagnosis_controls_default_and_manual_choice(phone, modes, fallback, unavailable):
    _, js, wait, _ = phone
    reason = ('Chrome is not running on Windows. Start Google Chrome.' if unavailable else
              'ORRERY cannot check Windows Chrome from WSL. Check Windows interop.')
    open_local_editor(phone, lambda: {**local_catalog(), 'browser_modes':{'hermes':modes},
        'personal_browser_status':{'hermes':{'reason':reason, 'unavailable':unavailable}}})
    assert js("document.querySelector('#spawn-browser').dataset.browserMode") == fallback
    assert js("document.querySelector('#spawn-notice').hidden && document.querySelector('#spawn-browser-note').hidden")
    js("document.querySelector('#spawn-browser').click()")
    wait("document.querySelector('#spawn-browser-menu').matches(':popover-open')")
    personal = browser_choice('My Browser')
    assert js(f"{personal}.disabled") is unavailable
    if not unavailable:
        js(f"{personal}.click()")
        assert js("document.querySelector('#spawn-browser').dataset.browserMode") == 'personal'
    js("document.querySelector('#spawn-editor').requestSubmit()")
    assert js("document.querySelector('#spawn-summary').textContent.includes('My Browser: ')") is not unavailable


@pytest.mark.parametrize('unavailable', [False, True])
def test_my_browser_displays_the_settings_choice_and_its_status(phone, unavailable):
    _, js, wait, _ = phone
    reason = 'Start Brave Browser.' if unavailable else 'Choose Allow in Brave Browser.'
    source = {**local_catalog(), 'browser_modes': {'hermes': ['off', 'temporary']},
              'browser': {'personal': {'id': 'brave', 'status_by_harness': {'hermes': {
                  'state': 'stopped' if unavailable else 'approval', 'reason': reason,
                  'unavailable': unavailable,
              }}}}}
    open_local_editor(phone, lambda: source)
    label = 'My Browser · Brave Browser'
    assert js("document.querySelector('#spawn-browser').dataset.browserMode") == 'temporary'
    assert js("document.querySelector('#spawn-notice').hidden && document.querySelector('#spawn-browser-note').hidden")
    js("document.querySelector('#spawn-browser').click()")
    wait("document.querySelector('#spawn-browser-menu').matches(':popover-open')")
    personal = browser_choice(label)
    assert js(f"{personal}.disabled") is unavailable
    if not unavailable:
        js(f"{personal}.click()")
        assert js("document.querySelector('#spawn-browser-note').textContent") == label + ': ' + reason
        js("document.querySelector('#spawn-editor').requestSubmit()")
        assert label in js("document.querySelector('#spawn-summary').textContent")


@pytest.mark.parametrize('mixed_catalog', [False, True])
def test_switching_to_antigravity_hides_tools_and_labels_effort_choices(phone, mixed_catalog):
    _, js, wait, state = phone
    catalog = local_catalog()
    catalog['browser_modes'] = {'hermes':['off','temporary','personal']}
    base = 'gemini-4-neon'
    models = [{'id':base + '-high'}, {'id':base + '-low', 'default':True}]
    if mixed_catalog:
        models.insert(0, {'id':base})
    catalog['providers'].append({
        'id':'gemini', 'label':'Antigravity', 'efforts':['low','high'],
        'capabilities':{'standalone':True, 'effort_required':True},
        'models':models,
        'harnesses':[{'id':'antigravity', 'available':True, 'default':True}],
    })
    open_local_editor(phone, lambda: catalog)
    js(f"""document.querySelector('#spawn-browser').click();
        {browser_choice('Temporary Chrome')}.click();
        document.querySelector('#spawn-model-chip').click();
        document.querySelector('#spawn-provider-tabs [aria-label=Antigravity]').click();""")
    assert js("document.querySelector('#spawn-tools').hidden")
    assert not js("document.querySelector('#spawn-browser-menu').matches(':popover-open')")
    grouped = base + ' (per-effort)' if mixed_catalog else base
    choices = [base, grouped] if mixed_catalog else [grouped]
    labels = "[...document.querySelectorAll('#spawn-model-list .spawn-model-label')].map(node=>node.textContent)"
    assert js(labels) == choices
    assert js("[...document.querySelectorAll('#spawn-model-list .spawn-model-choice')].map(node=>node.title)") == choices
    assert js("document.querySelector('#spawn-model-name').textContent") == grouped
    js("""const agySearch=document.querySelector('#spawn-model-search');
        const findAgy = query => { agySearch.value=query; agySearch.dispatchEvent(new Event('input')); };""")
    js(f"findAgy({json.dumps(base)})")
    assert js(labels) == choices
    js("findAgy('neon-high')")
    assert js(labels) == [grouped]
    js("""const effort=document.querySelector('#spawn-effort');
        const slider=document.querySelector('#spawn-effort-range');
        slider.value=[...effort.options].findIndex(option=>option.value==='low');
        slider.dispatchEvent(new Event('input'));
        document.querySelector('#spawn-settings-close').click();
        document.querySelector('#spawn-editor').requestSubmit();""")
    assert js("document.querySelector('#spawn-summary [aria-label^=Model]').textContent") == grouped + ' with Antigravity'
    assert not js("Boolean(document.querySelector('#spawn-summary [aria-label^=Browser],#spawn-summary [aria-label^=Computer]'))")
    state['spawn_receipt'] = {'state':'ready','name':'FixtureCurie'}
    js("document.querySelector('#spawn-confirm').click()")
    wait("document.querySelector('#spawn-notice').textContent.includes('is ready')")
    [posted] = [body for operation, body in state['calls'] if operation == 'spawn']
    assert posted['harness'] == 'antigravity' and posted['computer'] is False
    selected = state['spawn_catalog']['models'][posted['model']]
    assert selected['model'] == 'gemini-4-neon-high' and posted['effort'] == 'low'
    assert 'browser' not in posted and 'browser_mode' not in posted


def test_switching_claude_models_uses_the_new_models_default_effort(phone):
    _, js, wait, state = phone
    source = {
        'dirs':[{'path':'/workspace', 'label':'Workspace'}],
        'providers':[{
            'id':'claude', 'label':'Claude', 'efforts':['low', 'medium', 'high', 'xhigh'],
            'models':[
                {'id':'claude-opus-5-5', 'default':True, 'effort_default':'medium'},
                {'id':'claude-fable-5-1', 'effort_default':'high'},
            ],
            'harnesses':[{'id':'claude-code', 'available':True, 'default':True}],
        }],
    }
    launches = []

    def launch(body):
        launches.append(body)
        return {'ok':True, 'child_name':'FixtureCurie'}

    relay = MobileSpawn(lambda: source, launch, None)
    state['spawn_catalog'] = relay.catalog('fixture', configurable=True)
    js("OrreryMobileTerminal.close();document.querySelector('#mobile-new-agent').click()")
    wait("!document.querySelector('#spawn-editor').hidden")
    assert js("document.querySelector('#spawn-model-name').textContent") == 'claude-opus-5-5'
    js("""document.querySelector('#spawn-model-chip').click();
        [...document.querySelectorAll('#spawn-model-list .spawn-model-choice')]
          .find(row => row.title === 'claude-fable-5-1').querySelector('input').click();
        document.querySelector('#spawn-settings-close').click();
        const task=document.querySelector('#spawn-task');task.value='Review the workspace.';
        task.dispatchEvent(new Event('input'));
        document.querySelector('#spawn-editor').requestSubmit();""")
    state['spawn_receipt'] = {'state':'ready', 'name':'FixtureCurie'}
    js("document.querySelector('#spawn-confirm').click()")
    wait("document.querySelector('#spawn-notice').textContent.includes('is ready')")
    [posted] = [body for operation, body in state['calls'] if operation == 'spawn']
    relay.launch('fixture', posted)
    [forwarded] = launches
    assert (forwarded['model'], forwarded['effort']) == ('claude-fable-5-1', 'high')
    assert posted['effort'] is None


@pytest.mark.parametrize('chosen', [None, 'low'])
def test_antigravity_preselects_the_catalog_effort_and_launches(phone, chosen):
    _, js, wait, state = phone
    catalog = local_catalog()
    base = 'gemini-4-neon'
    catalog['providers'].append({
        'id':'gemini', 'label':'Antigravity', 'efforts':['low','medium','high'],
        'effort_default':'high',
        'capabilities':{'standalone':True, 'effort_required':True},
        'models':[{'id':base + '-high'}, {'id':base + '-medium'}, {'id':base + '-low'}],
        'harnesses':[{'id':'antigravity', 'available':True, 'default':True}],
    })
    open_local_editor(phone, lambda: catalog)
    js("""document.querySelector('#spawn-model-chip').click();
        document.querySelector('#spawn-provider-tabs [aria-label=Antigravity]').click();""")
    assert js("document.querySelector('#spawn-effort').value") == 'high'
    assert not js("document.querySelector('#spawn-review-button').disabled")
    if chosen:
        js(f"""const effort=document.querySelector('#spawn-effort');
            const slider=document.querySelector('#spawn-effort-range');
            slider.value=[...effort.options].findIndex(option=>option.value==={json.dumps(chosen)});
            slider.dispatchEvent(new Event('input'));""")
    js("document.querySelector('#spawn-settings-close').click();"
       "document.querySelector('#spawn-editor').requestSubmit();")
    state['spawn_receipt'] = {'state':'ready','name':'FixtureCurie'}
    js("document.querySelector('#spawn-confirm').click()")
    wait("document.querySelector('#spawn-notice').textContent.includes('is ready')")
    [posted] = [body for operation, body in state['calls'] if operation == 'spawn']
    assert posted['harness'] == 'antigravity' and posted['effort'] == (chosen or 'high')
    assert state['spawn_catalog']['models'][posted['model']]['model'] == base + '-high'


@pytest.mark.parametrize('provider,harness', [
    ('claude','claude-code'), ('codex','codex-cli'), ('deepseek','dsh'),
    ('deepseek','hermes'), ('gemini','antigravity'),
])
def test_five_harnesses_offer_the_three_computer_use_modes(phone, provider, harness):
    _, js, wait, state = phone
    source = {
        'dirs':[{'path':'/workspace','label':'Workspace'}],
        'computer_modes':['off','view','control'],
        'browser_modes':{'codex' if harness=='codex-cli' else harness:['off','temporary','personal']},
        'browser':{'personal':{'id':'chrome','status_by_harness':{
            'codex' if harness=='codex-cli' else harness:
                dict(state='approval', reason='Choose Allow in Google Chrome.', unavailable=False)}}},
        'providers':[{'id':provider,'label':provider,'capabilities':{'standalone':True},
                      'models':[{'id':'fixture-model','default':True}],
                      'harnesses':[{'id':harness,'available':True,'default':True}]}],
    }
    state['spawn_catalog'] = MobileSpawn(lambda:source, None, None).catalog('fixture', configurable=True)
    js("OrreryMobileTerminal.close();document.querySelector('#mobile-new-agent').click()")
    wait("!document.querySelector('#spawn-editor').hidden")
    assert js("document.querySelector('#spawn-harness').value") == harness
    assert js("document.querySelector('#spawn-browser').dataset.browserMode === 'temporary'")
    assert js("document.querySelector('#spawn-browser-note').hidden && document.querySelector('#spawn-notice').hidden")
    assert js("""(() => {
        const button=document.querySelector('#spawn-browser'), dot=getComputedStyle(button,'::after');
        const icon=button.querySelector('svg').getBoundingClientRect(), box=button.getBoundingClientRect();
        return dot.content !== 'none' && Math.abs(box.x+parseFloat(dot.left)+2.5-icon.right)<2 &&
            Math.abs(box.y+parseFloat(dot.top)+2.5-icon.top)<2;
    })()""")
    js("document.querySelector('#spawn-model-chip').click()")
    assert js("document.querySelector('#spawn-model-notice').hidden")
    js("document.querySelector('#spawn-settings-close').click();document.querySelector('#spawn-browser').click()")
    js(browser_choice('My Browser · Google Chrome') + '.click()')
    assert js("document.querySelector('#spawn-browser-note').innerText.includes('Choose Allow')")
    assert js("document.querySelector('#launch-speed').disabled && !document.querySelector('#launch-speed').offsetWidth")
    assert js("document.querySelector('#rail-logo').getAttribute('src')") == '/assets/' + {
        'claude-code':'anthropic.svg', 'codex-cli':'openai.svg', 'dsh':'dsh.svg',
        'hermes':'hermes.png', 'antigravity':'google.svg'}[harness]
    for mode, label in [('off','Off'), ('control','Control'), ('view','View')]:
        js("document.querySelector('#spawn-computer').click()")
        wait("document.querySelector('#spawn-computer-menu').matches(':popover-open')")
        assert js("[...document.querySelectorAll('#spawn-computer-menu button:not([hidden])')].map(b=>b.textContent)") == [
            'Off','View','Control']
        js("([...document.querySelectorAll('#spawn-computer-menu button')].find(b=>b.textContent==="+json.dumps(label)+")).click()")
        assert js("document.querySelector('#spawn-computer').dataset.computerMode") == mode
    js(f"""document.querySelector('#spawn-browser').click();
        {browser_choice('Temporary Chrome')}.click();
        const task=document.querySelector('#spawn-task');task.value='Review the workspace.';
        task.dispatchEvent(new Event('input'));document.querySelector('#spawn-editor').requestSubmit();""")
    assert js("document.querySelector('#spawn-summary').textContent.includes('View')")
    state['spawn_receipt'] = {'state':'ready','name':'FixtureCurie'}
    js("document.querySelector('#spawn-confirm').click()")
    wait("document.querySelector('#spawn-notice').textContent.includes('is ready')")
    [posted] = [body for operation, body in state['calls'] if operation == 'spawn']
    assert posted['computer'] == 'view' and posted['browser_mode'] == 'temporary'


@pytest.mark.parametrize('phone', [(412, 860)], indirect=True)
def test_machine_choice_moves_the_spawn_family_to_that_machine(phone):
    client, js, wait, state = phone
    local = dict(MobileSpawn(local_catalog, None, None).catalog('fixture', configurable=True),
                 folder_picker=True)
    remote_source = {
        'providers':[{'id':'beta-gpu', 'label':'Beta connection', 'locality':'local',
                      'models':[{'id':'remote-mini', 'url_index':0, 'url_key':'b' * 64}],
                      'harnesses':[{'id':'hermes', 'label':'Hermes', 'available':True, 'default':True}]}],
        'dirs':[{'path':'/remote/work', 'label':'Remote work'}],
    }
    remote = dict(MobileSpawn(lambda: remote_source, None, None).catalog('fixture', configurable=True),
                  folder_picker=True)
    remote.pop('full_access')
    root = dict(index=0, path='/remote/work', label='Remote work')
    child = dict(index=1, path='/remote/work/projects', label='projects')
    state['spawn_catalog'] = local
    state['peer_snapshot'] = {
        'configured':True, 'version':1, 'agents':[], 'messages':[],
        'machines':[
            {'id':'peer-alpha', 'name':'Alpha', 'slug':'alpha', 'isLocal':True, 'shareable':True,
             'glyph':'◆', 'glyph_id':'diamond', 'color':'#f2b65a',
             'connection':{'state':'connected', 'label':'Connected'}},
            {'id':'peer-beta', 'name':'Beta', 'slug':'beta', 'isLocal':False, 'shareable':True,
             'glyph':'▲', 'glyph_id':'triangle', 'color':'#68b6d6',
             'connection':{'state':'connected', 'label':'Connected'}},
            {'id':'peer-gamma', 'name':'Gamma', 'slug':'gamma', 'isLocal':False, 'shareable':True,
             'glyph':'⚙', 'glyph_id':'emoji', 'emoji':'⚙', 'color':'#b48ef0',
             'connection':{'state':'offline', 'label':'Offline'}},
        ],
    }
    state['peer_relay'] = {'beta':{
        'catalog':remote,
        'dirs':{0:dict(roots=[root], breadcrumbs=[root], directories=[child], truncated=False)},
        'search':{(0, 'proj'):dict(directories=[child], truncated=False)},
        'status':{'state':'ready', 'name':'FixtureCurie'},
        'receipt':{'state':'launching', 'name':'FixtureCurie'},
    }}
    js("OrreryMobileTerminal.close();document.querySelector('#mobile-new-agent').click()")
    wait("!document.querySelector('#spawn-editor').hidden")
    wait("document.querySelectorAll('#spawn-machines .spawn-machine').length===3")

    # The default stays on this machine: the local catalog is used and no
    # peer-relay URL is touched until another machine is chosen.
    assert js("document.querySelector('#spawn-machines .spawn-machine[data-machine-slug=\"\"]').getAttribute('aria-checked')") == 'true'
    assert js("document.querySelector('#spawn-model-name').textContent") == 'inkling-2-mini (URL 1)'
    assert not [call for call in state['get_calls'] if call.startswith('/view/peer-relay/')]
    assert js("document.querySelector('#spawn-machines .spawn-machine[data-machine-slug=gamma]').getAttribute('aria-disabled')") == 'true'
    assert 'Offline' in js("document.querySelector('#spawn-machines .spawn-machine[data-machine-slug=gamma]').title")
    assert js("document.querySelector('#spawn-machines .spawn-machine[data-machine-slug=beta]').getAttribute('aria-label')") == 'Beta'
    # The row is name plus colour only: no shape glyphs. A chosen emoji stays.
    assert js("document.querySelectorAll('#spawn-machines .spawn-machine svg').length") == 0
    assert js("[...document.querySelectorAll('#spawn-machines .spawn-machine')]"
              ".some(button => ['◆','▲','●','■','⬢'].some(glyph => button.textContent.includes(glyph)))") is False
    assert js("document.querySelector('#spawn-machines .spawn-machine[data-machine-slug=gamma]').textContent.includes('⚙')") is True

    js("document.querySelector('#launch-access').click()")
    js("document.querySelector('#spawn-machines .spawn-machine[data-machine-slug=beta]').click()")
    wait("document.querySelector('#spawn-model-name').textContent === 'remote-mini (URL 1)'")
    assert js("document.querySelector('#launch-access').disabled && !!document.querySelector('#launch-access').title")
    assert js("document.querySelector('#launch-access').getAttribute('aria-pressed')") == 'false'
    wait("document.querySelector('#spawn-folder-name').textContent === 'work'")
    assert js("document.querySelector('#spawn-machines .spawn-machine[data-machine-slug=beta]').getAttribute('aria-checked')") == 'true'
    shot = os.environ.get('ORRERY_SPAWN_SHOT')
    if shot:
        Path(shot).parent.mkdir(parents=True, exist_ok=True)
        captured = client.call('Page.captureScreenshot', format='png', captureBeyondViewport=False)
        Path(shot).write_bytes(base64.b64decode(captured['data']))

    js("document.querySelector('#spawn-folder-chip').click()")
    wait("document.querySelector('#spawn-folder-list').children.length===1")
    js("""const search=document.querySelector('#spawn-folder-search');
        search.value='proj';search.dispatchEvent(new Event('input'));""")
    wait("document.querySelector('#spawn-folder-list').textContent.includes('projects')")
    js("""document.querySelector('#spawn-folder-use').click();
        const task=document.querySelector('#spawn-task');
        task.value='Check the remote workspace.';
        task.dispatchEvent(new Event('input'));
        document.querySelector('#spawn-editor').requestSubmit();""")
    wait("!document.querySelector('#spawn-review').hidden")
    assert js("document.querySelector('#spawn-summary .spawn-summary-machine').textContent") == 'Beta'
    assert js("document.querySelectorAll('#spawn-summary .spawn-summary-machine svg').length") == 0

    js("document.querySelector('#spawn-confirm').click()")
    wait("document.querySelector('#spawn-notice').textContent.includes('FixtureCurie is ready on Beta.')", timeout=10)
    peer_gets = [call for call in state['get_calls'] if call.startswith('/view/peer-relay/beta/view/spawn')]
    assert any(call == '/view/peer-relay/beta/view/spawn' for call in peer_gets), peer_gets
    assert any(call.startswith('/view/peer-relay/beta/view/spawn/dirs?') for call in peer_gets), peer_gets
    assert any(call.startswith('/view/peer-relay/beta/view/spawn/dir-search?') for call in peer_gets), peer_gets
    assert any(call.startswith('/view/peer-relay/beta/view/spawn/status?receipt=') for call in peer_gets), peer_gets
    [(path, posted)] = state['peer_posts']
    assert path == '/view/peer-relay/beta/view/spawn'
    assert remote['models'][posted['model']]['model'] == 'remote-mini'
    assert remote['directories'][posted['directory']]['path'] == '/remote/work'

    # The result opens that machine's reader with the qualified name.
    wait("Boolean(OrreryMobileProfile.target('FixtureCurie@beta'))", timeout=16)
    labels = js("[...document.querySelectorAll('#spawn-result button')].map(button=>button.textContent)")
    assert labels == ['Open conversation', 'Open terminal', 'Done']
    js("window.__opened=[];OrreryMobileTerminal.open=(...args)=>window.__opened.push(args)")
    js("document.querySelector('#spawn-result button:nth-of-type(2)').click()")
    wait("window.__opened.length===1")
    assert js("window.__opened[0][0]") == 'FixtureCurie@beta'
    assert js("window.__opened[0][2]") == 'terminal'
    assert js("OrreryMobileProfile.target('FixtureCurie@beta')?.relayPrefix") == '/view/peer-relay/beta'
    # Remote agents carry no local Mail identity; the qualified name is the target.
    assert js("window.__opened[0][1]") is None


@pytest.mark.parametrize("create", [False, True])
def test_worktree_folder(phone, create):
    client, js, wait, state = phone
    client.call('Emulation.setDeviceMetricsOverride', width=390, height=844, deviceScaleFactor=1, mobile=True)
    root = dict(index=0, path='/workspace', label='Workspace')
    actor = dict(name='FixtureAgent', revision='r1', provider='codex')
    active = dict(path='/workspace/feature', index=2, people=[actor], branch='feature', sha='a'*40,
                  title='Active work', merged=False, updated=0)
    old = dict(active, path='/workspace', index=0, people=[], branch='main', title='Earlier work', merged=True)
    listing = dict(roots=[root], breadcrumbs=[root], directories=[], truncated=False,
                   choices=[old, active], source=root['path'], repo='a'*32, create=True,
                   tip='b'*40, base='main', now=500000)
    state['spawn_dirs'] = {0:listing, 2:dict(listing, breadcrumbs=[root, active])}
    state['visual_assets'] = {'/spawn_worktrees.js': (
        Path(__file__).parents[1]/'dashboard/spawn_worktrees.js').read_bytes()}
    state['spawn_receipt'] = dict(state='ready', name='FixtureAgent')
    source = dict(local_catalog(), worktree_picker=True)
    state['spawn_catalog'] = dict(MobileSpawn(lambda:source,None,None).catalog('fixture', configurable=True),
                                  folder_picker=True)
    js("OrreryMobileTerminal.close();document.querySelector('#mobile-new-agent').click()")
    wait("!document.querySelector('#spawn-editor').hidden")
    js("""const el=id=>document.getElementById(id), tree=()=>document.querySelector('.launch-trees');
      el('spawn-task').value='Review this';el('spawn-task').dispatchEvent(new Event('input'));
      el('spawn-folder-chip').click()""")
    wait("!!tree()")
    assert js("tree().firstChild.textContent") == 'Worktrees · 1 ›'
    js("tree().firstChild.click();tree().firstChild.click()")
    assert js("tree().lastChild.hidden")
    js("tree().firstChild.click()")
    assert js("tree().querySelectorAll('.tree-row').length") == 1
    assert js("tree().scrollWidth<=tree().clientWidth && tree().firstChild.offsetHeight===44")
    js("""const lookup=tree().querySelector('input'); lookup.value='feature';
        lookup.dispatchEvent(new Event('input')); document.documentElement.dataset.demo='on'""")
    assert js("lookup.value === ''")
    js("lookup.value='Workspace 1';lookup.dispatchEvent(new Event('input'))")
    assert js("tree().querySelector('.tree-row').innerText.includes('Workspace 1')")
    assert js("!['spawn-directory','spawn-folder-quick'].some(id=>el(id).outerHTML.includes('/workspace'))")
    wait("!tree().innerText.includes('FixtureAgent') && !tree().innerText.includes('Active work')")
    js("document.documentElement.dataset.demo='off'")
    wait("tree().innerText.includes('FixtureAgent')")
    js("""const search=tree().querySelector('input');search.value='earlier';search.dispatchEvent(new Event('input'))""")
    assert js("tree().querySelector('.tree-row').innerText.includes('Merged')")
    js("search.value='';search.dispatchEvent(new Event('input'))")
    if create:
        js("[...tree().querySelectorAll('button')].find(b=>b.textContent.startsWith('New from main')).click()")
    else:
        js("tree().querySelector('.tree-row').click()")
        assert 'Join' in js("el('spawn-folder-use').textContent")
    js("el('spawn-folder-use').click();el('spawn-folder-chip').click()")
    wait("!!tree()")
    assert js("el('spawn-folder-quick').innerText.trim()") == 'Workspace'
    assert js("el('spawn-directory').options[0].textContent") == 'Workspace'
    js("document.documentElement.dataset.demo='on'")
    wait("el('spawn-folder-name').textContent==='Workspace'")
    assert js("!['spawn-directory','spawn-folder-quick'].some(id=>el(id).outerHTML.includes('/workspace'))")
    js("document.documentElement.dataset.demo='off';el('spawn-folder-chip').click();el('spawn-review-button').click()")
    wait("el('spawn-notice').textContent.includes('is ready')")
    posted, = [body for op,body in state['calls'] if op=='spawn']
    assert posted['directory'] == (0 if create else 2)
    assert posted['checkout']['sha'] == ('b' if create else 'a')*40
    assert posted['checkout']['owners'] == ([] if create else ['FixtureAgent:r1'])
