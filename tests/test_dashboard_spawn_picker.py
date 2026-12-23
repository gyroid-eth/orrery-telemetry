"""Run the actual standalone picker projection and payload with synthetic controls."""
import json
import re
import subprocess
from pathlib import Path

import pytest

HTML = (Path(__file__).resolve().parents[1] / 'dashboard/index.html').read_text()


def function(name):
    return re.search(r'function '+name+r'\([^\n]*\)\{.*?\n\}', HTML, re.S).group()


def run(body):
    picker = re.search(r'/\* Catalog-only model choices.*?\n\}\);', HTML, re.S).group()
    functions = ['normalizeSpawnProviders', 'spawnSelectedModel', 'spawnSelectedHarness',
                 'spawnEffortInfo', 'resolveSpawnEffort', 'spawnEffectiveEffort',
                 'spawnSelectedProviderCapabilities', 'spawnProviderStandalone', 'spawnProviderRequirementsMissing',
                 'spawnProviderAcceptsResources', 'spawnProviderHasFixedEffort', 'buildSpawnPayload',
                 'spawnBrowserTools', 'spawnBrowserStatus', 'renderSpawnBrowser', 'spawnBrowserBlocked',
                 'renderSpawnDshApproval', 'spawnDshApprovalMode', 'spawnBrowserHarness', 'spawnEgoUnavailableReason',
                 'renderSpawnHarnesses', 'updateSpawnButton', 'spawnProviderRequirementsMet']
    script = picker + '\nconst SpawnPicker=module.exports;\n' + '\n'.join(function(n) for n in functions)
    script += """
let spmSelectedProvider='deepseek',spmSelectedModel='fixture',spmSelectedHarness='hermes';
let spmSelectedEffort='',spmEffortExplicit=false,spmTerminalExplicit=false;
let spmSelectedName='',spmSuggestedName='',spmIdentityState='auto',spmNameStatus=new Map();
const controls={};const SPM=id=>controls[id]||(controls[id]={value:'',checked:false,disabled:false});
let spmBrowserCatalog=null;
const dashboardBrowserNames={chrome:'Google Chrome',brave:'Brave Browser'};
const dashboardDemo=true;
function Option(text,value){this.value=value;this.text=text;}
controls['spm-browser-mode']={value:'',dataset:{},replaceChildren(...choices){this.choices=choices;}};
controls['spm-browser-row']={hidden:true};
controls['spm-task']={value:'Fixture task'};controls['spm-dir']={value:'/fixture'};
controls['spm-helper']={value:'same',disabled:true};
controls['spm-dsh-approval-mode']={value:'',disabled:true};
controls['spm-dsh-approval-hint']={classList:{toggle(name,on){this[name]=on;}}};
controls['spm-hermes-permission-field']={hidden:true};
controls['spm-hermes-permission']={value:'',disabled:true,options:[{value:''}]};
controls['spm-hermes-permission-hint']={textContent:'',classList:{toggle(name,on){this[name]=on;},remove(name){this[name]=false;}}};
let spmProviders=normalizeSpawnProviders({providers:[{id:'deepseek',models:[{id:'fixture',harnesses:[
{id:'hermes',available:true,default:true,efforts:['none','high'],default_effort:'high',helper_models:[{id:'same'},{id:'small'}]}]}]}]});
"""
    result = subprocess.run(['node', '-e', script + '\n' + body], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_ego_picker_reacts_to_parent_and_dsh_approval():
    hermes, dsh = run('''
spmBrowserCatalog={browser_modes:{hermes:['off'],dsh:['off','temporary']},browser:{
 public_profile:{id:'public-profile'},login_profiles:[{id:'login-profile'}],
 personal:{id:'brave',status_by_harness:{dsh:{state:'ready'}}},ego:{
 harness_reasons:{hermes:'requires a managed local terminal',dsh:'requires full access'},
 parented_harness_reasons:{dsh:'requires full access'},dsh_full_access_reason:''}}};
const select=SPM('spm-browser-mode');
const state=()=>{
  renderSpawnBrowser();
  return [select.choices.map(option=>option.value),SPM('spm-browser-notice').textContent];
};
const standalone=state();
SPM('spm-parent').value='FixtureParent';
const parented=state();select.value='ego-public';
const hermes=buildSpawnPayload();SPM('spm-parent').value='';
const cleared=[state(),buildSpawnPayload()];
spmSelectedHarness='dsh';const defaultDsh=state();
SPM('spm-dsh-approval-mode').value='danger-full-access';
const full=state();select.value='ego-login-0';const dsh=buildSpawnPayload();
console.log(JSON.stringify([[standalone,parented,hermes,cleared],[defaultDsh,full,dsh]]));
''')
    assert hermes[:2] == [
        [['', 'off'], 'requires a managed local terminal'],
        [['', 'off', 'ego-public', 'ego-login-0'], ''],
    ]
    assert hermes[2]['parent'] == 'FixtureParent'
    assert hermes[2]['tools'] == {'browser_mode': 'ego', 'browser_auth': 'public'}
    assert hermes[3][0] == hermes[0]
    assert 'tools' not in hermes[3][1]
    assert dsh[:2] == [
        [['', 'off', 'temporary', 'personal'], 'requires full access'],
        [['', 'off', 'temporary', 'personal', 'ego-public', 'ego-login-0'], ''],
    ]
    assert dsh[2]['dsh_approval_mode'] == 'danger-full-access'
    assert dsh[2]['tools'] == {
        'browser_mode': 'ego', 'browser_auth': 'login', 'browser_profile': 'login-profile',
    }
    assert 'id="spm-ego-auth"' not in HTML


def test_harness_chip_refreshes_browser_choices_and_submit_state():
    result = run('''
function renderSpawnEfforts() {}
function updateSpawnProviderRequirementStatus() {}
const esc = value => value;
const spmBusy = false, spmReady = true;
const provider = spmProviders[0];
provider.models[0].harnesses.push({id:'dsh',available:true});
const root = controls['spm-harnesses'] = {
  set innerHTML(html){
    this.buttons = Array.from(html.matchAll(/data-harness="([^"]+)"/g), ([,harness]) => ({
      dataset:{harness},click(){this.onclick();}
    }));
  },
  querySelectorAll(){return this.buttons;}
};
const clickHarness = harness => root.buttons.find(button => button.dataset.harness === harness).click();
const select = SPM('spm-browser-mode'), submit = SPM('spm-spawn');
spmBrowserCatalog = {browser_modes:{dsh:['off','ego'],hermes:['off']},browser:{
  public_profile:{id:'public-profile'},ego:{
    harness_reasons:{hermes:'requires a managed local terminal'},parented_harness_reasons:{}
  },
  personal:{id:'brave',status_by_harness:{
    dsh:{state:'ready',unavailable:false},hermes:{state:'stopped',unavailable:true}
  }}
}};
spmSelectedHarness = 'dsh';
renderSpawnHarnesses(provider);
select.value = 'ego-public';
const initial = buildSpawnPayload();
clickHarness('hermes');
const hermes = {payload:buildSpawnPayload(),value:select.value,
  choices:select.choices.map(option => option.value),notice:SPM('spm-browser-notice').textContent};
select.value = 'personal';
updateSpawnButton();
const blocked = submit.disabled;
clickHarness('dsh');
console.log(JSON.stringify({initial,hermes,blocked,
  returned:{disabled:submit.disabled,choices:select.choices.map(option => option.value)}}));
''')
    assert result['initial']['tools'] == {'browser_mode': 'ego', 'browser_auth': 'public'}
    assert result['hermes']['payload']['harness'] == 'hermes'
    assert 'tools' not in result['hermes']['payload']
    assert result['hermes']['value'] == ''
    assert result['hermes']['choices'] == ['', 'off', 'personal']
    assert result['hermes']['notice'] == 'requires a managed local terminal'
    assert result['blocked'] is True
    assert result['returned'] == {'disabled': False, 'choices': ['', 'off', 'personal', 'ego-public']}


@pytest.mark.parametrize('default,value,explicit,expected', [
    ('high','',False,'high'), (None,'',False,None), ('invented','',False,None),
    ('high','none',True,'none'), ('high','invented',True,None),
    ('none','',False,'none'), ('high','high',False,'high'),
])
def test_pair_effort_default_explicit_and_reset(default,value,explicit,expected):
    result=run('''
const h=spmProviders[0].models[0].harnesses[0];h.default_effort=DEFAULT;
spmSelectedEffort=VALUE;spmEffortExplicit=EXPLICIT;
console.log(JSON.stringify(buildSpawnPayload()));
'''.replace('DEFAULT',json.dumps(default)).replace('VALUE',json.dumps(value)).replace('EXPLICIT',json.dumps(explicit)))
    assert result.get('effort') == expected
    assert ('effort' in result) == (expected is not None)
    assert result['harness'] == 'hermes' and result['standalone'] is True
    assert 'helper_model' not in result and 'headless' not in result


def test_same_model_on_two_local_connections_keeps_exact_payload_selector():
    result=run('''
spmProviders=normalizeSpawnProviders({providers:['strata','strata-epyc'].map(id=>({
 id,kind:'strata',label:id==='strata'?'workstation':'EPYC',locality:'local',models:[
 {id:'same-wire-model',harnesses:[{id:'dsh',available:true},{id:'hermes',available:true}]}]}))});
const payloads=[];
for(const p of spmProviders)for(const h of ['dsh','hermes']){
 spmSelectedProvider=p.id;spmSelectedModel=p.models[0].id;spmSelectedHarness=h;
 payloads.push(buildSpawnPayload());
}
console.log(JSON.stringify(payloads));
''')
    assert [(p['provider'],p['model'],p['harness']) for p in result] == [
        (connection,'same-wire-model',harness)
        for connection in ('strata','strata-epyc') for harness in ('dsh','hermes')]


@pytest.mark.parametrize("browser,expected", [
    ({"temporary_browser_name": "Brave"}, "Temporary Brave"),
    ({"temporary_browser_name": "Edge"}, "Temporary Edge"),
    ({"temporary_browser_name": ""}, "Temporary Chrome"),
    ({}, "Temporary Chrome"),
])
def test_temporary_picker_displays_the_catalog_name_and_override_warning(browser, expected):
    result = run("""
spmBrowserCatalog={browser_modes:{hermes:['off','temporary']},browser:BROWSER};
renderSpawnBrowser();
const select=SPM('spm-browser-mode');
const label=select.choices.find(choice=>choice.value==='temporary').text;
select.value='temporary';
console.log(JSON.stringify({label,notice:SPM('spm-browser-notice').textContent,tools:spawnBrowserTools()}));
""".replace("BROWSER", json.dumps({**browser, "temporary": {"override_reason": "Use an absolute path."}})))
    assert result == {"label": expected, "notice": "Use an absolute path.", "tools": {"browser_mode": "temporary"}}


def test_my_browser_payload_shares_tools_and_demo_never_prints_backend_details():
    result=run('''
spmBrowserCatalog={browser_modes:{hermes:['off','temporary','personal']},
  browser:{personal:{id:'brave',status_by_harness:{hermes:{state:'approval',unavailable:false,
    reason:'Unexpected fixture /private/path Person https://test.invalid'}}}}};
SPM('spm-browser-mode').value='personal';
SPM('spm-computer-use').value='operate';
renderSpawnBrowser();
const payload=buildSpawnPayload();
const notice=SPM('spm-browser-notice').textContent;
const approved=spawnBrowserBlocked();
spmBrowserCatalog.browser.personal.status_by_harness.hermes.unavailable=true;
const blocked=spawnBrowserBlocked();
spmSelectedHarness='unknown';renderSpawnBrowser();
console.log(JSON.stringify({payload,notice,approved,blocked,hidden:SPM('spm-browser-row').hidden}));
''')
    assert result['payload']['tools'] == {
        'browser_mode':'personal', 'personal_browser':'brave',
        'screen':{'access':'operate','server':'orrery-screen'},
    }
    assert result['notice'] == 'Brave Browser · Choose Allow when the browser asks to debug.'
    assert result['approved'] is False and result['blocked'] is True and result['hidden'] is True
    assert 'id="spm-browser-settings">Browser Settings ↗' in HTML


def test_dsh_approvals_are_explained_and_reset_when_the_harness_changes():
    results = run('''
spmProviders[0].models[0].harnesses.push({id:'dsh',available:true});
const select=SPM('spm-dsh-approval-mode'),hint=SPM('spm-dsh-approval-hint');
function state(harness){
  spmSelectedHarness=harness;renderSpawnDshApproval(harness);
  return {mode:buildSpawnPayload().dsh_approval_mode, hidden:SPM('spm-dsh-approval-field').hidden,
    disabled:select.disabled, hint:hint.textContent, warning:hint.classList['spm-approval-warning']};
}
const base=state('dsh');select.value='auto-review';const auto=state('dsh');
select.value='danger-full-access';const full=state('dsh');
console.log(JSON.stringify([base,auto,full,state('hermes'),state('dsh')]));
''')
    default, auto, full, hermes, returned = results
    assert default == returned and 'mode' not in default
    assert "machine's dsh default" in default['hint']
    assert auto['mode'] == 'auto-review' and '/permission auto' in auto['hint']
    assert full['mode'] == 'danger-full-access' and full['warning']
    assert 'OS user permissions' in full['hint'] and 'approval prompts' in full['hint']
    assert hermes['hidden'] and hermes['disabled'] and 'mode' not in hermes
    control = re.search(r'<select id="spm-dsh-approval-mode".*?</select>', HTML, re.S).group()
    assert 'aria-describedby="spm-dsh-approval-hint"' in control
    assert re.findall(r'<option value="([^"]*)"', control) == [
        '', 'workspace-write', 'auto-review', 'danger-full-access']


def test_dsh_use_setting_resolves_the_catalog_default():
    result = run('''
spmBrowserCatalog={dsh_approval_default:'auto-review'};spmSelectedHarness='dsh';
const select=SPM('spm-dsh-approval-mode');
const resolved=spawnDshApprovalMode();
select.value='danger-full-access';
console.log(JSON.stringify([resolved,spawnDshApprovalMode()]));
''')
    assert result == ['auto-review', 'danger-full-access']


def test_dynamic_same_model_three_urls_keeps_url_index_and_display_name():
    result=run('''
let spmSelectedUrlIndex=2,spmSelectedUrlKey='2'.repeat(64);
spmSelectedProvider='local-workstation';spmSelectedModel='same-wire-model';spmSelectedHarness='hermes';
spmProviders=normalizeSpawnProviders({providers:[{id:'local-workstation',kind:'strata',dynamic_models:true,label:'Workstation',
 models:[0,1,2].map(url_index=>({id:'same-wire-model',display_name:'Readable model',url_index,url_key:String(url_index).repeat(64),
  harnesses:[{id:'hermes',available:true,efforts:null,effort_source:'unknown'}]}))}]});
const p=spmProviders[0];
const before=buildSpawnPayload();
Object.assign(spawnSelectedModel(p).harnesses[0],{efforts:['low','high'],default_effort:'high',effort_source:'config'});
const payload=buildSpawnPayload();
spmSelectedEffort='low';spmEffortExplicit=true;
console.log(JSON.stringify({before,payload,explicit:buildSpawnPayload(),keys:SpawnPicker.entries({providers:spmProviders}).map(e=>e.key),
 selected:spawnSelectedModel(p)}));
''')
    assert result['before']==result['payload']
    assert result['explicit']['effort']=='low'
    assert result['payload']['provider']=='local-workstation'
    assert result['payload']['model']=='same-wire-model' and result['payload']['url_index']==2
    assert result['payload']['url_key']=='2'*64
    assert 'effort' not in result['payload']
    assert len(set(result['keys']))==3 and result['selected']['display_name']=='Readable model'


def test_fresh_hides_the_hermes_permission_choice():
    result = run('''
spmBrowserCatalog={supports_hermes_permission:false};
renderSpawnDshApproval('hermes');
const hidden=SPM('spm-hermes-permission-field').hidden;
const payload=buildSpawnPayload();
console.log(JSON.stringify([hidden,payload]));
''')
    assert result[0] is True
    assert 'hermes_permission' not in result[1]


def test_required_effort_with_a_declared_default_launches_without_a_manual_choice():
    assert run('''
spmProviders[0].capabilities={effort_required:true};
const untouched=spawnProviderRequirementsMissing();const initial=buildSpawnPayload();
spmSelectedEffort='none';spmEffortExplicit=true;
console.log(JSON.stringify([untouched,initial,spawnProviderRequirementsMissing(),buildSpawnPayload()]));
''') == ['',
        dict(task='Fixture task',dir='/fixture',provider='deepseek',model='fixture',role='',group='',standalone=True,harness='hermes',effort='high'),
        '',dict(task='Fixture task',dir='/fixture',provider='deepseek',model='fixture',role='',group='',standalone=True,harness='hermes',effort='none')]


def test_invalid_pair_unknown_effort_and_explicit_options_do_not_leak_previous_choice():
    result=run('''
const h=spmProviders[0].models[0].harnesses[0];h.efforts=null;h.default_effort=null;
const unknown=buildSpawnPayload();h.available=false;const unavailable=spawnProviderRequirementsMissing();
h.available=true;SPM('spm-parent').value='FixtureParent';controls['spm-helper']={value:'small',disabled:false};
spmTerminalExplicit=true;SPM('spm-terminal').checked=true;
SPM('spm-worktree').checked=true;SPM('spm-worktree-base').value='HEAD';
console.log(JSON.stringify([unknown,unavailable,buildSpawnPayload()]));
''')
    assert 'effort' not in result[0]
    assert result[1] == 'Choose an available model and Harness'
    assert result[2]['parent']=='FixtureParent' and 'standalone' not in result[2]
    assert result[2]['helper_model']=='small' and result[2]['headless'] is False
    assert result[2]['worktree'] is True and result[2]['worktree_base']=='HEAD'


@pytest.mark.parametrize('provider,program', [('claude','claude-code'),('codex','codex-cli')])
def test_native_payload_keeps_legacy_harness_omission_and_chrome_boundary(provider,program):
    result=run('''
spmSelectedProvider=PROVIDER;spmSelectedHarness=PROGRAM;
spmProviders=normalizeSpawnProviders({providers:[{id:PROVIDER,program:PROGRAM,models:['fixture'],efforts:['high'],effort_default:'high'}]});
SPM('spm-chrome').checked=true;SPM('spm-chrome-device').value='fixture-device';
console.log(JSON.stringify(buildSpawnPayload()));
'''.replace('PROVIDER',json.dumps(provider)).replace('PROGRAM',json.dumps(program)))
    assert result['effort']=='high' and 'harness' not in result and 'helper_model' not in result
    assert ('claude_chrome' in result) == (provider=='claude')
    assert ('claude_chrome_device' in result) == (provider=='claude')


def test_model_own_default_is_respected_independently_of_level_source():
    result=run('''
spmSelectedProvider='codex';spmSelectedHarness='codex-cli';
spmProviders=normalizeSpawnProviders({providers:[{id:'codex',program:'codex-cli',
  models:[{id:'fixture',effort_default:null}],efforts:['low','high'],effort_default:'high'}]});
const p=spmProviders[0],m=p.models[0];
const initial=buildSpawnPayload();
delete m.effort_default;const inherited=buildSpawnPayload();
m.effort_default='low';const concrete=buildSpawnPayload();
m.effort_default=null;spmSelectedEffort='low';spmEffortExplicit=true;const explicit=buildSpawnPayload();
spmEffortExplicit=false;p.modelEfforts={fixture:['low','high']};p.modelEffortDefaults={fixture:'high'};
const mapped=buildSpawnPayload();
p.capabilities.effort_required=true;const required=spawnProviderRequirementsMissing();const requiredPayload=buildSpawnPayload();
spmEffortExplicit=true;const chosen=spawnProviderRequirementsMissing();const chosenPayload=buildSpawnPayload();
p.capabilities.effort_required=false;spmEffortExplicit=false;
m.harnesses=[{id:'codex-cli',available:true,efforts:['low','high'],default_effort:'high'}];
const harness=buildSpawnPayload();
console.log(JSON.stringify({initial,inherited,concrete,explicit,mapped,required,requiredPayload,chosen,chosenPayload,harness}));
''')
    for name in ('initial','mapped','requiredPayload'):
        assert 'effort' not in result[name]
    assert result['inherited']['effort']=='high'
    assert result['concrete']['effort']=='low'
    assert result['explicit']['effort']=='low'
    assert result['required']=='select an effort for this provider'
    assert result['chosen']=='' and result['chosenPayload']['effort']=='low'
    assert result['harness']['effort']=='high'


def test_ego_picker_follows_the_hermes_terminal_backend():
    result = run('''
spmBrowserCatalog={browser_modes:{hermes:['off']},browser:{ego:{
 harness_reasons:{hermes:'requires a parent'},
 parented_harness_reasons:{hermes:'requires the local backend'},
 hermes_workspace_reason:'workspace backend',hermes_full_access_reason:''}}};
spmSelectedHarness='hermes';
const state=()=>spawnEgoUnavailableReason(spmBrowserCatalog,'hermes',
  Boolean(SPM('spm-parent').value.trim()),SPM('spm-dsh-approval-mode').value,
  SPM('spm-hermes-permission').value);
SPM('spm-parent').value='FixtureParent';const unset=state();
SPM('spm-hermes-permission').value='workspace-write';const workspace=state();
SPM('spm-hermes-permission').value='danger-full-access';const full=state();
SPM('spm-parent').value='';const parentless=state();
console.log(JSON.stringify([unset,workspace,full,parentless]));
''')
    assert result == ['requires the local backend', 'workspace backend', '', 'requires a parent']


def test_folder_discovery_preserves_edits_and_uses_launch_home():
    modal = function('openSpawnModal')
    assert modal.index('initSpawnDir()') < modal.index('loadSpawnCatalog(')
    script = '\n'.join(function(n) for n in (
        'initSpawnDir', 'renderSpawnDirs', 'splitSpawnDirQuery', 'spawnDirRows',
        'spawnTaskDraftKey', 'saveSpawnTaskDraft', 'restoreSpawnTaskDraft', 'setSpawnDir',
        'closeSpawnDirOptions', 'renderSpawnDirOptions', 'setSpawnDirActive',
        'chooseSpawnDirOption', 'scheduleSpawnDirOptions'))
    script += '\nasync ' + function('fetchSpawnDirOptions') + r"""
const assert=require('node:assert/strict');
const dashboardDemo=false,SPM_DIR_KEY='dir',SPM_TASK_DRAFT_KEY='task';
const store=new Map(),localStorage={getItem:k=>store.get(k),setItem:(k,v)=>store.set(k,v),
  removeItem:k=>store.delete(k)};
const input={value:'',classList:{toggle(){}},setAttribute(){},removeAttribute(){},focus(){}};
const task={},root={querySelectorAll:()=>[]},options={querySelectorAll:()=>[]};
const SPM=id=>({'spm-dir':input,'spm-dir-chips':root,'spm-task':task,'spm-dir-options':options})[id];
const esc=s=>s,setTimeout=()=>1,clearTimeout=()=>{};
let spmDraftDir='',spmDraftRestored=false,spmReady=false,spmDirSeq=0,spmDirTimer=null;
let spmDirOptions=[],spmDirActive=-1;
for(const event of ['onchange','onblur']){
  store.set('dir','/A');
  saveSpawnTaskDraft('/A','original A');
  saveSpawnTaskDraft('/B','original B');
  initSpawnDir();
  assert.equal(task.value,'original A');
  input.value='/B';input.oninput();input[event]();
  assert.equal(task.value,'original B');
  task.value='edited B';task.oninput();
  renderSpawnDirs(['/preset']);
  assert.equal(store.get(spawnTaskDraftKey('/A')),'original A');
  assert.equal(store.get(spawnTaskDraftKey('/B')),'edited B');
  assert.equal(task.value,'edited B');
}
renderSpawnDirOptions([{path:'/old',name:'old'}]);
input.onkeydown({key:'ArrowDown',preventDefault(){}});
assert.equal(spmDirActive,0);
input.value='/new';input.oninput();
input.onkeydown({key:'Enter',preventDefault(){}});
renderSpawnDirs(['/preset']);
assert.equal(input.value,'/new');
assert.equal(options.hidden,true);
store.clear();initSpawnDir();renderSpawnDirs(['/preset']);
assert.equal(input.value,'/preset');
const paths=[],resolveSpawnDirRoot=async()=>'/other';
const fetch=async url=>{
  paths.push(decodeURIComponent(url.split('path=')[1]));
  return {ok:true,json:async()=>({path:null,dirs:[]})};
};
fetchSpawnDirOptions('~/code/repo').then(()=>
  assert.deepEqual(paths,['~/code/repo','~/code']));
"""
    subprocess.run(['node', '-e', script], check=True, timeout=10)
