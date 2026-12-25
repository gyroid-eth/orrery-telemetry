"""Run real dashboard handlers: attempted/failed actions must not notify a host."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SOURCE = (Path(__file__).resolve().parents[1] / 'dashboard/index.html').read_text()


def function(name):
    return re.search(r'(?:async )?function ' + name + r'\(.*?\n}', SOURCE, re.S).group()


def constant(name):
    return re.search(r'^const ' + name + r'=.*;$', SOURCE, re.M).group()


def run(js, embedded=True):
    if not shutil.which('node'):
        pytest.skip('node unavailable')
    helper = '\n'.join([constant('exitAgain'), constant('EXIT_AGAIN'), *map(function, (
        'notifyTourAction', 'notifyExitSent', 'exitRequest', 'offerExitAgain'))]) + '\n'
    prelude = f"const EMBED_MODE={str(embedded).lower()};" + """
      const events=[];const location={origin:'http://localhost:1234'};
      const window={parent:{postMessage:(message,origin)=>events.push({...message,origin})}};
      const toasts=[];const toast=(...args)=>toasts.push(args);
    """
    result = subprocess.run(['node', '-e', prelude + helper + js],
                            text=True, capture_output=True, timeout=20)
    assert result.returncode == 0, result.stderr
    # The handlers catch every error, so a function missing here would look like a refusal.
    assert 'is not defined' not in result.stdout + result.stderr
    return json.loads(result.stdout)


def actions(events):
    return [e['action'] for e in events if e['type'] == 'orrery-tour-action']


def test_notifications_are_minimal_same_origin_and_embedded_only():
    js = "notifyTourAction('edge');notifyTourAction('unknown');console.log(JSON.stringify(events));"
    assert run(js) == [{'type': 'orrery-tour-action', 'version': 1,
                       'action': 'edge', 'origin': 'http://localhost:1234'}]
    assert run(js, embedded=False) == []
    assert run("window.parent=window;" + js) == []
    assert run("window.parent.postMessage=()=>{throw Error('gone')};" + js) == []


@pytest.mark.parametrize('ok,http_ok,action,expected', [
    (True, True, 'resumed', ['resume', 'return']),
    (True, True, 'already_running', ['return']),
    (False, True, 'resumed', []),
    (True, False, 'resumed', []),
])
def test_resume_and_host_handoff_only_after_success(ok, http_ok, action, expected):
    js = f"async function fetch(){{return {{ok:{str(http_ok).lower()},json:async()=>({json.dumps({'ok': ok, 'action': action})})}};}}"
    js += function('jump') + "jump('Pilot',{stopPropagation(){}}).then(()=>console.log(JSON.stringify(events)));"
    result = run(js)
    assert actions(result) == expected
    assert sum(e['type'] == 'orrery-jump' for e in result) == bool(expected)


def test_resume_transport_failure_never_hands_off():
    js = "async function fetch(){throw Error('offline');}" + function('jump')
    assert run(js + "jump('Pilot',{stopPropagation(){}}).then(()=>console.log(JSON.stringify(events)));") == []


@pytest.mark.parametrize('ok,http_ok,action,expected', [
    (True, True, 'resumed', ['resume']),
    (True, True, 'already_running', []),
    (False, True, 'resumed', []),
    (True, False, 'resumed', []),
])
def test_bulk_resume_only_notifies_completed_resume(ok, http_ok, action, expected):
    js = """
      let bulkBusy=false;const selectedSet=new Set(['Pilot']);
      const btn={classList:{add(){},remove(){}},querySelector:()=>({textContent:''})};
      const refreshSelClasses=()=>{},updateSelBar=()=>{};
    """
    js += f"async function fetch(){{return {{ok:{str(http_ok).lower()},json:async()=>({json.dumps({'ok':ok,'action':action})})}};}}"
    js += function('bulkDispatch') + "bulkDispatch('resume',['Pilot'],btn).then(()=>console.log(JSON.stringify(events)));"
    assert actions(run(js)) == expected


# Each EXIT control handles success and reports server refusals consistently.
EXIT_REFUSAL = "Cannot confirm an empty agent input. Close any selection or approval, clear the draft, and try Exit again."
EXIT_OUTCOMES = [
    ({'ok': True, 'actions': ['exit-sent']}, True, ['exit']),
    ({'ok': True, 'actions': ['warn-attached', 'exit-sent']}, True, ['exit']),
    ({'ok': True, 'actions': ['shell-exit-sent', 'zombie-pane:zsh']}, True, ['exit']),
    ({'ok': True, 'actions': []}, True, []),
    ({'ok': False, 'actions': ['exit-sent']}, True, []),
    ({'ok': False, 'error': EXIT_REFUSAL}, False, []),
    ({'ok': True, 'actions': ['exit-sent']}, False, []),
    # The cockpit around this page answers for Telemetry, without the actions.
    ({'ok': True, 'result': 'sent', 'stopped': False, 'session': 'Pilot'}, True, ['exit']),
    ({'ok': True, 'result': 'sent', 'stopped': False, 'interrupted': 'working'}, True, ['exit']),
    ({'ok': True, 'result': 'exited', 'stopped': True, 'session': 'Pilot'}, True, ['exit']),
    ({'ok': True, 'result': 'booked', 'booked': True, 'stopped': False, 'stop_now': 'working'}, True, []),
    ({'ok': False, 'result': 'sent', 'error': 'x'}, False, []),
]


@pytest.mark.parametrize('payload,http_ok,expected', EXIT_OUTCOMES)
def test_detail_panel_exit_completes_on_a_delivered_exit(payload, http_ok, expected):
    """The detail panel's Exit used to leave the tour's Exit step open."""
    js = """
      let panelName='Pilot';
      const button={textContent:'',disabled:false};
      const TM=()=>button;
    """
    js += f"async function fetch(){{return {{ok:{str(http_ok).lower()},json:async()=>({json.dumps(payload)})}};}}"
    js += function('exitPanelAgent') + "exitPanelAgent().then(()=>console.log(JSON.stringify({events,toasts})));"
    result = run(js)
    assert actions(result['events']) == expected
    if payload.get('error') == EXIT_REFUSAL:
        assert result['toasts'][-1] == ['✕ FAIL', '> ' + EXIT_REFUSAL, True]


WAITING = 'Waiting for your answer. Exit again to decline it and close'


@pytest.mark.parametrize('payload,toast,again', [
    ({'ok': True, 'booked': True, 'actions': ['exit-booked'], 'stop_now': 'working'},
     '> Pilot  ::  Closes when the work is done · Exit again to stop now', 'working'),
    ({'ok': True, 'booked': True, 'actions': ['exit-booked']}, '> Pilot  ::  Closes when the work is done', None),
    ({'ok': True, 'actions': ['warn-attached', 'exit-sent'], 'interrupted': 'working'},
     '> Pilot  ::  /exit sent (attached)', None),
    ({'ok': False, 'error': 'Approval', 'error_code': 'exit_waiting', 'stop_now': 'waiting'}, '> ' + WAITING, 'waiting'),
    ({'ok': False, 'error': 'Approval', 'error_code': 'exit_waiting'}, '> Approval', None),
    ({'ok': False, 'category': 'finished', 'error': EXIT_REFUSAL}, '> ' + EXIT_REFUSAL, None),
])
def test_every_exit_answer_has_words_and_a_second_press(payload, toast, again):
    """What POST /api/exit answers to the page itself, which may wait for the end of the turn."""
    js = """
      let panelName='Pilot';const button={},bodies=[];const TM=()=>button;
    """
    js += f"async function fetch(url,o){{bodies.push(JSON.parse(o.body));return {{ok:{str(payload['ok']).lower()},json:async()=>({json.dumps(payload)})}};}}"
    js += function('exitPanelAgent') + ("(async()=>{await exitPanelAgent();await exitPanelAgent();"
                                        "console.log(JSON.stringify({toasts,bodies}));})();")
    result = run(js, embedded=False)
    first = {'session': 'Pilot', 'after_turn': True}
    assert result['bodies'] == [first, {**first, 'stop_now': again} if again else first]
    assert result['toasts'][0][1] == toast


def test_detail_panel_exit_transport_failure_does_not_complete():
    js = "let panelName='Pilot';const button={textContent:''};const TM=()=>button;"
    js += "async function fetch(){throw Error('offline');}"
    js += function('exitPanelAgent') + "exitPanelAgent().then(()=>console.log(JSON.stringify(events)));"
    assert actions(run(js)) == []


@pytest.mark.parametrize('payload,http_ok,expected', EXIT_OUTCOMES)
def test_bulk_exit_completes_on_a_delivered_exit(payload, http_ok, expected):
    """The bulk EXIT of a selection used to leave the tour's Exit step open."""
    js = """
      let bulkBusy=false;const selectedSet=new Set(['Pilot']);
      const btn={classList:{add(){},remove(){}},querySelector:()=>({textContent:''})};
      const refreshSelClasses=()=>{},updateSelBar=()=>{};
    """
    js += f"async function fetch(){{return {{ok:{str(http_ok).lower()},json:async()=>({json.dumps(payload)})}};}}"
    js += function('bulkDispatch') + "bulkDispatch('exit',['Pilot'],btn).then(()=>console.log(JSON.stringify(events)));"
    assert actions(run(js)) == expected


def test_bulk_resume_never_completes_the_exit_step():
    js = """
      let bulkBusy=false;const selectedSet=new Set(['Pilot']);
      const btn={classList:{add(){},remove(){}},querySelector:()=>({textContent:''})};
      const refreshSelClasses=()=>{},updateSelBar=()=>{};
    """
    js += "async function fetch(){return {ok:true,json:async()=>({ok:true,actions:['exit-sent'],action:'already_running'})};}"
    js += function('bulkDispatch') + "bulkDispatch('resume',['Pilot'],btn).then(()=>console.log(JSON.stringify(events)));"
    assert actions(run(js)) == []


@pytest.mark.parametrize('count,mode,expected', [(0, True, []), (1, True, []),
                                               (2, True, ['select']), (2, False, [])])
def test_selection_requires_two_registered_nodes(count, mode, expected):
    js = f"const selectMode={str(mode).lower()};const selectedSet=new Set(['A','B','not-registered']);"
    js += f"const gmap=new Map({json.dumps([[x, {}] for x in ['A', 'B'][:count]])});"
    result = run(js + function('notifyTourSelection') +
                 "notifyTourSelection();console.log(JSON.stringify(events));")
    assert actions(result) == expected


@pytest.mark.parametrize('value,fail,expected', [(13, False, []), (16, False, ['settings']),
                                               (16, True, [])])
def test_network_parameter_completion_follows_changed_successful_application(value, fail, expected):
    js = f"let value=13;const input={{value:{value},addEventListener:(_,fn)=>input.apply=fn}};"
    js += """
      const cfg={get:()=>value,set:v=>value=v,apply:'repaint'};
      const NC_CFG={NSIZE:cfg};
      const row={dataset:{p:'NSIZE'},querySelector:()=>input};
      const rows={querySelectorAll:()=>[row]};
      const document={getElementById:id=>id==='nctl-rows'?rows:{addEventListener(){}}};
      const ncSyncRow=()=>{};
    """
    js += "const ncApply=()=>{" + ("throw Error('render failed');" if fail else "") + "};"
    js += function('initNetCtl') + "initNetCtl();try{input.apply();}catch(_){}console.log(JSON.stringify(events));"
    assert actions(run(js)) == expected


@pytest.mark.parametrize('ok,http_ok,stale,expected', [
    (True, True, False, ['edge']), (False, True, False, []),
    (True, False, False, []), (True, True, True, []),
])
def test_edge_notification_requires_current_successfully_rendered_response(ok, http_ok, stale, expected):
    js = """
      let _edCur=null,_edSeq=0;
      const gEls={edge:[]},edrawer={querySelector:()=>({textContent:''}),classList:{add(){}},setAttribute(){}};
      const document={getElementById:()=>({innerHTML:''})};
      function renderDrawerThread(){}function renderDrawerError(){}
    """
    js += f"async function fetch(){{{'_edSeq++;' if stale else ''}return {{ok:{str(http_ok).lower()},json:async()=>({json.dumps({'ok':ok,'messages':[]})})}};}}"
    js += function('edgeThreadTarget') + function('openDrawer') + "openDrawer('A','B').then(()=>console.log(JSON.stringify(events)));"
    assert actions(run(js)) == expected


def test_cancelled_rectangle_cannot_notify_and_replay_requires_loaded_events():
    # The browser suite exercises both full handlers; these guards protect their placement.
    assert "if(ev.type==='pointerup'&&(W>=2||H>=2))notifyTourSelection();" in SOURCE
    replay = function('startReplay')
    assert "if(!r.ok)j=null;" in replay
    assert replay.index("if(!j||!j.ok)") < replay.index("notifyTourAction('replay')")
    assert replay.index('_rbPlay();') < replay.index("if(RP.active&&RP.events.length)notifyTourAction('replay');")
